"""本地只读工具 Agent 运行时。

第一版只开放安全的只读工具：知识库检索、资料库检索、联网检索、读取当前附件；
代码执行默认关闭，管理员在控制台打开「代码沙箱」后才额外暴露 run_code（受限子进程）。
不开放本地文件写入、浏览器或软件操作。模型返回工具调用后，后端执行工具、
把结果回灌给模型，再由模型决定是否继续调用，直到给出最终回答或达到最大工具轮次。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx

from ..db import audit, fetch_one
from . import (attachments, code_sandbox, custom_tools, executor, kb, library, mcp_client, media,
               stream_errors, tts, upstream, video_gen, websearch)

log = logging.getLogger(__name__)

MAX_TOOL_RESULT_CHARS = 3000
MAX_TOOL_QUERY_CHARS = 180
# 上游空闲读超时的兜底值，与 chat_run 的非 Agent 路径保持一致。
DEFAULT_STREAM_IDLE_SECONDS = 180.0


def _idle_read_timeout() -> float | None:
    """Agent 流式也要遵守控制台的「上游空闲超时保护」。

    以前这里写死 300 秒：控制台把保护关掉、或者把秒数调小，Agent 路径都不认，
    用户看到的是「界面等 300 秒才报错」，与设置页说的行为不一致。
    返回 None 表示按配置关闭保护，一直等。
    """
    try:
        from ..config import load_config
        cfg = load_config()
        if not bool(cfg.get("stream_idle_guard", True)):
            return None
        configured = float(cfg.get("stream_idle_seconds") or 200)
    except Exception:
        return DEFAULT_STREAM_IDLE_SECONDS
    # 前端比后端多留 20 秒，让后端先返回可读的错误，而不是前端先掐断。
    return max(30.0, min(1800.0, configured - 20.0))

ToolCaller = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
AgentDelta = Callable[[str, str], Awaitable[None]]
AgentFallback = Callable[[], Awaitable[dict[str, Any]]]


def _clean_text(value: Any, limit: int = MAX_TOOL_QUERY_CHARS) -> str:
    return str(value or "").strip()[:limit]


def _args(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    text = str(raw or "").strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _arg_int(args: dict[str, Any], name: str, default: int, lo: int, hi: int) -> int:
    try:
        value = int(args.get(name, default))
    except (TypeError, ValueError):
        value = default
    return max(lo, min(hi, value))


def _truncate(text: str, limit: int = MAX_TOOL_RESULT_CHARS) -> str:
    text = str(text or "").strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n…（结果已截断）"


def _hit_lines(hits: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for i, hit in enumerate(hits, 1):
        title = str(hit.get("title") or "未命名").strip()
        snippet = str(hit.get("parent") or hit.get("snippet") or hit.get("content") or "").strip()
        scope = str(hit.get("scope") or "")
        folder = str(hit.get("folder") or "")
        meta = " · ".join(x for x in (scope, folder) if x)
        lines.append(f"[{i}] {title}" + (f"（{meta}）" if meta else "") + f"\n{snippet[:400]}")
    return lines


async def _search_kb(ctx: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    user = ctx["user"]
    cfg = ctx["cfg"]
    query = _clean_text(args.get("query"))
    if not query:
        return {"ok": False, "error": "检索词不能为空"}
    top_k = _arg_int(args, "top_k", int(cfg.get("kb_top_k") or 3), 1, 5)
    flags = await fetch_one(
        "SELECT kb_personal_enabled,kb_use_public,kb_use_personal "
        "FROM users WHERE id=?", (user["id"],)) or {}
    include_global = bool(cfg.get("kb_enabled")) and int(flags.get("kb_use_public") or 0) == 1
    include_personal = (int(flags.get("kb_personal_enabled") or 0) == 1
                        and int(flags.get("kb_use_personal") or 0) == 1)
    hits = await kb.search(query, top_k, user_id=user["id"],
                           include_global=include_global, include_personal=include_personal)
    if not hits:
        return {"ok": True, "count": 0, "text": "本机知识库没有检索到相关资料。"}
    return {"ok": True, "count": len(hits), "sources": hits,
            "text": "本机知识库检索结果：\n" + "\n\n".join(_hit_lines(hits))}


async def _search_library(ctx: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    user = ctx["user"]
    cfg = ctx["cfg"]
    query = _clean_text(args.get("query"))
    if not query:
        return {"ok": False, "error": "检索词不能为空"}
    top_k = _arg_int(args, "top_k", 3, 1, 5)
    state = await library.user_state(user["id"], cfg)
    include_global = bool(state["global_enabled"] and state["use_global"])
    include_personal = bool(state["personal_enabled"] and state["use_personal"])
    hits = await kb.search(query, top_k, user_id=user["id"],
                           include_global=include_global, include_personal=include_personal,
                           module="library")
    if not hits:
        return {"ok": True, "count": 0, "text": "资料库没有检索到相关资料。"}
    return {"ok": True, "count": len(hits), "sources": hits,
            "text": "资料库检索结果：\n" + "\n\n".join(_hit_lines(hits))}


async def _search_web(ctx: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    body = ctx["body"]
    if not websearch.is_enabled():
        return {"ok": False, "error": "管理员已关闭联网检索"}
    if not getattr(body, "web", False):
        return {"ok": False, "error": "本轮用户没有开启联网，不能主动调用网页检索"}
    query = _clean_text(args.get("query"))
    if not query:
        return {"ok": False, "error": "检索词不能为空"}
    prefer_news = bool(args.get("prefer_news") or False)
    web = await websearch.research(query, prefer_news=prefer_news)
    sources = [{"title": s.get("title") or "", "url": s.get("url") or "",
                "snippet": s.get("snippet") or s.get("text") or ""}
               for s in (web.get("sources") or [])]
    if web.get("error"):
        return {"ok": False, "error": str(web["error"])[:300], "sources": sources}
    if not sources:
        return {"ok": True, "count": 0, "text": "联网没有检索到相关公开资料。"}
    lines = [f"联网检索词：{web.get('query') or query}"]
    for i, src in enumerate(sources, 1):
        lines.append(f"[{i}] {src['title']}\n网址：{src['url']}\n摘要：{src['snippet'][:300]}")
    return {"ok": True, "count": len(sources), "sources": sources,
            "text": "联网检索结果：\n" + "\n\n".join(lines)}


async def _read_attachments(ctx: dict[str, Any], _args: dict[str, Any]) -> dict[str, Any]:
    rows = ctx.get("attachments") or []
    if not rows:
        return {"ok": True, "count": 0, "text": "本轮没有上传附件。"}
    block = attachments.context_block(rows)
    images = [r for r in rows if r.get("kind") == "image"]
    note = ""
    if images:
        note = f"\n（另有 {len(images)} 张图片已作为视觉输入发送给模型；这里只返回 OCR/文件名信息。）"
    return {"ok": True, "count": len(rows), "text": "当前附件内容：\n" + block + note}


def _sandbox_allowed(cfg: dict[str, Any], user: dict[str, Any]) -> bool:
    """沙箱工具的实际授权：默认只给管理员，非管理员即使打开开关也拿不到。"""
    if not code_sandbox.enabled(cfg):
        return False
    if cfg.get("code_sandbox_admin_only", True):
        return str(user.get("role") or "") == "admin"
    return True


async def _generate_video(ctx: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    """视频生成工具：同步等结果（模型要拿到成片才能继续），产出落盘并归档素材库。"""
    cfg = ctx.get("cfg") or {}
    user = ctx.get("user") or {}
    result = await video_gen.generate(
        _clean_text(args.get("prompt"), 2000),
        seconds=int(args.get("seconds") or 0),
        size=_clean_text(args.get("size"), 40),
        image=_clean_text(args.get("image"), 400),
        cfg=cfg)
    if not result.get("ok"):
        return {"ok": False, "media": [], "images": [],
                "error": result.get("error") or "视频生成失败",
                "text": f"视频生成失败：{result.get('error') or '未知原因'}"}
    saved = await media.record(result.get("media") or [], user_id=int(user.get("id") or 0),
                              conversation_id=int(ctx.get("conversation_id") or 0))
    items = saved or result.get("media") or []
    try:
        if user.get("id"):
            await audit(user, "tool.call", "generate_video",
                        f"provider={result.get('provider')} dur={result.get('dur_ms')}ms "
                        f"n={len(items)}", trace_id=ctx.get("trace_id") or "")
    except Exception as exc:
        log.debug("视频工具审计写入失败：%s", exc)
    return {"ok": True, "media": items, "images": [],
            "text": f"{result.get('text') or '视频已生成'}；成片已保存到本机，可直接播放。"}


async def _generate_audio(ctx: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    """语音合成工具：先 Edge TTS，本机没有网络时退到 Windows SAPI，产出落到 media 目录长期可用。"""
    user = ctx.get("user") or {}
    text = _clean_text(args.get("text"), 2000)
    if not text:
        return {"ok": False, "media": [], "error": "文本为空", "text": "文本为空，无法合成语音"}
    provider = "edge-tts"
    try:
        got = await tts.synthesize(text, _clean_text(args.get("voice"), 60) or None)
    except Exception as edge_err:
        try:
            got = await tts.synthesize_local(text, _clean_text(args.get("voice"), 60) or None)
            provider = "sapi"
        except Exception as exc:
            return {"ok": False, "media": [], "error": str(edge_err)[:200],
                    "text": f"语音合成失败：{str(edge_err)[:120]}（本地兜底也没成功：{str(exc)[:80]}）"}
    path = tts.audio_path(str(got.get("file") or ""))
    if not path and got.get("path"):
        path = Path(str(got["path"]))
    if not path or not path.exists():
        return {"ok": False, "media": [], "error": "合成结果已失效", "text": "音频文件没能保存下来"}
    entry = media.save_bytes(path.read_bytes(), hint=str(got.get("file") or "speech.mp3"), kind="audio")
    entry["duration"] = got.get("duration") or 0
    entry["meta"].update({"prompt": text[:200], "provider": provider,
                          "model": str(got.get("voice") or "")})
    saved = await media.record([entry], user_id=int(user.get("id") or 0),
                               conversation_id=int(ctx.get("conversation_id") or 0))
    items = saved or [entry]
    try:
        if user.get("id"):
            await audit(user, "tool.call", "generate_audio",
                        f"voice={got.get('voice')} dur={got.get('duration')}s",
                        trace_id=ctx.get("trace_id") or "")
    except Exception as exc:
        log.debug("语音工具审计写入失败：%s", exc)
    return {"ok": True, "media": items, "images": [],
            "text": f"语音已合成（{got.get('duration') or 0} 秒，{got.get('voice') or '默认音色'}）。"}


async def _run_code(ctx: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    cfg = ctx.get("cfg") or {}
    user = ctx.get("user") or {}
    if not _sandbox_allowed(cfg, user):
        return {"ok": False, "error": "无权限", "text": "当前账号不能使用代码沙箱。"}
    result = await executor.run_blocking(lambda: code_sandbox.run(str(args.get("code") or ""), cfg))
    try:
        if user.get("id"):
            await audit(user, "tool.call", "run_code",
                        f"ok={bool(result.get('ok'))} dur={int(result.get('dur_ms') or 0)}ms "
                        f"len={len(str(args.get('code') or ''))}",
                        trace_id=ctx.get("trace_id") or "")
    except Exception as exc:
        log.debug("代码沙箱审计写入失败：%s", exc)
    return result


def build_tools(ctx: dict[str, Any]) -> list[dict[str, Any]]:
    """按当前用户权限和开关生成可调用工具清单。"""
    cfg = ctx["cfg"]
    body = ctx["body"]
    tools: list[dict[str, Any]] = []
    if cfg.get("kb_enabled") and cfg.get("agent_tool_kb", True):
        tools.append({
            "type": "function",
            "function": {
                "name": "search_knowledge_base",
                "description": "检索本机/个人知识库中与问题相关的条目；只在本地知识可能回答问题时使用。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "简短、具体的检索词或问题"},
                        "top_k": {"type": "integer", "minimum": 1, "maximum": 5, "description": "返回条数，默认 3"},
                    },
                    "required": ["query"],
                },
            },
        })
    if cfg.get("library_enabled") and cfg.get("agent_tool_library", True):
        tools.append({
            "type": "function",
            "function": {
                "name": "search_library",
                "description": "检索用户长期资料库中的文档；优先于模型自身记忆。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "简短、具体的检索词或问题"},
                        "top_k": {"type": "integer", "minimum": 1, "maximum": 5, "description": "返回条数，默认 3"},
                    },
                    "required": ["query"],
                },
            },
        })
    if websearch.is_enabled() and getattr(body, "web", False) and cfg.get("agent_tool_web", True):
        tools.append({
            "type": "function",
            "function": {
                "name": "search_web",
                "description": "联网检索公开网页资料；需要最新、外部事实或新闻时使用。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "检索词"},
                        "prefer_news": {"type": "boolean", "description": "是否按新闻资讯检索"},
                    },
                    "required": ["query"],
                },
            },
        })
    if cfg.get("agent_tool_attachments", True):
        tools.append({
            "type": "function",
            "function": {
                "name": "read_attachments",
                "description": "读取本轮已上传附件的文件名、解析正文和 OCR 摘要；图片以视觉输入为准。",
                "parameters": {"type": "object", "properties": {}, "required": []},
            },
        })
    if code_sandbox.enabled(cfg) and _sandbox_allowed(cfg, ctx.get("user") or {}):
        tools.append({
            "type": "function",
            "function": {
                "name": "run_code",
                "description": ("在受限本机沙箱子进程里跑一段 Python 并返回输出：适合精确计算、"
                                "数据整理、正则校验。不能联网、不能调系统命令、只能读写临时目录；"
                                "默认 8 秒超时，超时会被强杀。"),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "code": {"type": "string", "description": "要执行的 Python 源码，print 输出会回灌"},
                    },
                    "required": ["code"],
                },
            },
        })
    # 媒体生成：视频/语音。图片走自定义工具，这里只补「重型」两类。
    if cfg.get("agent_tool_media", True):
        tools.append({
            "type": "function",
            "function": {
                "name": "generate_video",
                "description": ("按文字描述生成短视频并直接返回可播放的成片。耗时通常十几秒到几分钟，"
                                "一次只跑一段；需要出片、演示、动态素材时使用。"),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "prompt": {"type": "string",
                                   "description": "画面描述：主体、动作、镜头、光线、风格，可写‘无字幕无水印’"},
                        "seconds": {"type": "integer", "minimum": 1, "maximum": 60,
                                    "description": "时长（秒），默认按配置"},
                        "size": {"type": "string", "description": "分辨率，如 1280x720"},
                        "image": {"type": "string",
                                  "description": "参考图地址（选填），用于图生视频"},
                    },
                    "required": ["prompt"],
                },
            },
        })
        tools.append({
            "type": "function",
            "function": {
                "name": "generate_audio",
                "description": ("把一段文字念成语音，返回可直接播放的音频；默认中文女声，"
                                "适合朗读、配音、有声内容。"),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string", "description": "要念的文本，上限 2000 字"},
                        "voice": {"type": "string",
                                  "description": "音色代号（如 zh-CN-XiaoxiaoNeural），不填用默认"},
                    },
                    "required": ["text"],
                },
            },
        })
    # 后台登记的自定义 HTTP 工具（文生图等），由调用方预加载后放进 ctx
    for row in ctx.get("custom_tools") or []:
        try:
            tools.append(custom_tools.tool_def(row))
        except Exception:
            log.warning("自定义工具 %s 的 schema 不合法，已跳过", row.get("name"))
    # MCP 服务器上的工具：调用方探测后放进 ctx，名字已带 mcp<id>_ 前缀
    for item in ctx.get("mcp_tools") or []:
        if isinstance(item.get("function"), dict):
            tools.append({"type": "function", "function": item["function"], "mcp": item.get("mcp") or {}})
    return tools


async def _execute_mcp(name: str, args: dict[str, Any], mcp_def: dict[str, Any],
                       ctx: dict[str, Any]) -> dict[str, Any]:
    """执行 MCP 工具：每次现查服务器配置，防止控制台停用后仍被老旧 schema 调用。"""
    meta = mcp_def.get("mcp") or {}
    sid = int(meta.get("server_id") or 0)
    tool = str(meta.get("tool") or "")
    row = await mcp_client.server_of(sid) if sid else None
    if not row:
        return {"ok": False, "error": "MCP 服务器不存在", "text": "MCP 服务器不存在，可能已被删除"}
    if not int(row.get("enabled") or 0):
        return {"ok": False, "error": "MCP 服务器已停用", "text": "该 MCP 服务器已停用"}
    role = str((ctx.get("user") or {}).get("role") or "user")
    if not custom_tools.role_allowed(row, role):
        return {"ok": False, "error": "当前账号无权调用", "text": "当前账号无权调用该 MCP 工具"}
    result = await mcp_client.call_tool(row, tool, args)
    result["text"] = _truncate(str(result.get("text") or ""))
    result.setdefault("images", [])
    try:
        user = ctx.get("user") or {}
        if user.get("id"):
            await audit(user, "tool.call", name,
                        f"mcp={row.get('name')}/{tool} ok={bool(result.get('ok'))} "
                        f"dur={int(result.get('dur_ms') or 0)}ms",
                        trace_id=ctx.get("trace_id") or "")
    except Exception as exc:
        log.debug("MCP 工具审计写入失败：%s", exc)
    return result


async def _execute_tool(name: str, args: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    handlers = {
        "search_knowledge_base": _search_kb,
        "search_library": _search_library,
        "search_web": _search_web,
        "read_attachments": _read_attachments,
        "run_code": _run_code,
        "generate_video": _generate_video,
        "generate_audio": _generate_audio,
    }
    handler = handlers.get(name)
    if handler:
        try:
            result = await handler(ctx, args)
        except Exception as exc:  # 工具失败要回灌给模型，不能让整条对话崩掉
            log.warning("Agent 工具 %s 执行失败: %s", name, exc)
            return {"ok": False, "error": str(exc)[:300], "text": f"工具执行失败：{str(exc)[:300]}"}
        result.setdefault("text", json.dumps(result, ensure_ascii=False)[:MAX_TOOL_RESULT_CHARS])
        result["text"] = _truncate(result["text"])
        return result

    custom = next((r for r in ctx.get("custom_tools") or [] if r.get("name") == name), None)
    if not custom:
        mcp_def = next((m for m in ctx.get("mcp_tools") or []
                        if (m.get("function") or {}).get("name") == name), None)
        if mcp_def:
            return await _execute_mcp(name, args, mcp_def, ctx)
        return {"ok": False, "error": f"未知工具：{name}", "text": f"未知工具：{name}"}
    try:
        result = await custom_tools.call(custom, args)
    except Exception as exc:
        log.warning("自定义工具 %s 执行失败: %s", name, exc)
        return {"ok": False, "error": str(exc)[:300], "text": f"工具执行失败：{str(exc)[:300]}"}
    result["text"] = _truncate(str(result.get("text") or ""))
    # 图片地址单独带出来，前端据此把图内嵌到气泡里
    result["images"] = [u for u in (result.get("images") or []) if isinstance(u, str) and u][:8]
    # 视频/音频/文件不能只回个外链：先落本机，再顺手归档到素材库
    if result.get("media"):
        try:
            items = await media.stabilize(result["media"])
            result["media"] = items
            user = ctx.get("user") or {}
            if user.get("id"):
                items = await media.record(items, user_id=int(user["id"]),
                                           conversation_id=int(ctx.get("conversation_id") or 0)) or items
                result["media"] = items
        except Exception as exc:
            log.debug("自定义工具媒体落盘失败：%s", exc)
    try:
        user = ctx.get("user") or {}
        if user.get("id"):
            await audit(user, "tool.call", name,
                        f"ok={bool(result.get('ok'))}, status={result.get('status') or 0}, "
                        f"dur={int(result.get('dur_ms') or 0)}ms",
                        trace_id=ctx.get("trace_id") or "")
    except Exception as exc:
        log.debug("工具调用审计写入失败：%s", exc)
    return result


def _tool_calls_of(message: dict[str, Any]) -> list[dict[str, Any]]:
    calls = message.get("tool_calls") or []
    return calls if isinstance(calls, list) else []


def _normalize_call(call: dict[str, Any], index: int) -> dict[str, Any]:
    fn = call.get("function") or {}
    name = str(fn.get("name") or call.get("name") or "").strip()
    raw_args = fn.get("arguments", call.get("arguments") or {})
    args = _args(raw_args)
    call_id = str(call.get("id") or f"call_{index}_{time.time_ns()}")
    return {"id": call_id, "name": name, "args": args}


_TOOL_UNSUPPORTED_HINTS = (
    "does not support tools",
    "doesn't support tools",
    "do not support tools",
    "not support tools",
    "tools are not supported",
    "tool calls are not supported",
    "function calling is not supported",
    "unsupported tools",
    "tools not supported",
)


def _tool_unsupported(exc: Exception) -> bool:
    """上游是否明确拒绝 tools 参数（模型不支持 Function Calling）。"""
    text = str(exc or "").lower()
    if not text:
        return False
    return any(hint in text for hint in _TOOL_UNSUPPORTED_HINTS)


def _add_usage(total: dict[str, Any], usage: dict[str, Any]) -> None:
    if not isinstance(usage, dict):
        return
    total["prompt_tokens"] = int(total.get("prompt_tokens") or 0) + int(usage.get("prompt_tokens") or 0)
    total["completion_tokens"] = (int(total.get("completion_tokens") or 0)
                                   + int(usage.get("completion_tokens") or 0))
    total["total_tokens"] = int(total.get("total_tokens") or 0) + int(usage.get("total_tokens") or 0)


def _merge_tool_call_fragment(acc: dict[int, dict[str, str]],
                              fragments: Any) -> None:
    if not isinstance(fragments, list):
        return
    for frag in fragments:
        if not isinstance(frag, dict):
            continue
        try:
            idx = int(frag.get("index") if frag.get("index") is not None else len(acc))
        except Exception:
            idx = len(acc)
        slot = acc.setdefault(idx, {"id": "", "name": "", "arguments": ""})
        if frag.get("id"):
            slot["id"] = str(frag["id"])
        fn = frag.get("function") or {}
        name = str(fn.get("name") or frag.get("name") or "")
        if name and name != slot["name"]:
            slot["name"] = name if not slot["name"] else slot["name"] + name
        args = fn.get("arguments", frag.get("arguments", ""))
        if isinstance(args, str):
            slot["arguments"] += args
        elif args is not None:
            slot["arguments"] += json.dumps(args, ensure_ascii=False)


async def _consume_openai_stream(lines: Any,
                                 on_delta: AgentDelta | None = None,
                                 stream_reasoning: bool = False) -> dict[str, Any]:
    """把 OpenAI 兼容 SSE 聚合成一条完整 assistant message。

    正文在确认当前轮没有工具调用后逐块回调；reasoning 默认先缓存，避免模型先思考
    再调用工具时，前端把思考内容误当成最终正文。最终回答轮（不带工具）可以
    直接流式回传 reasoning，让推理型模型也有可见增量。工具调用参数按 index 拼接。
    """
    content_parts: list[str] = []
    reason_parts: list[str] = []
    tool_acc: dict[int, dict[str, str]] = {}
    usage: dict[str, Any] = {}
    finish_reason = ""
    saw_done = False
    mode = "unknown"  # unknown | content | tool
    reasoning_emitted = False

    async def flush_reasoning() -> None:
        nonlocal reasoning_emitted
        if on_delta and reason_parts and not reasoning_emitted:
            reasoning_emitted = True
            await on_delta("reasoning", "".join(reason_parts))
    async for raw in lines:
        line = str(raw or "").strip()
        if not line or not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            saw_done = True
            break
        try:
            obj = json.loads(data)
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue
        if obj.get("error"):
            err = obj.get("error")
            if isinstance(err, dict):
                err = err.get("message") or json.dumps(err, ensure_ascii=False)
            # 上游在流里明确报错：归类为上游服务异常，保留原始说明便于排查。
            raise stream_errors.StreamInterrupt.from_server_message(
                "上游流式错误", str(err)[:300])
        if isinstance(obj.get("usage"), dict):
            usage = obj["usage"]
        choices = obj.get("choices") or []
        if not choices:
            continue
        choice = choices[0] or {}
        if choice.get("finish_reason"):
            finish_reason = str(choice["finish_reason"])
        delta = choice.get("delta") or {}
        fragments = delta.get("tool_calls")
        if fragments:
            if mode == "content":
                raise RuntimeError("上游在已输出正文后又返回工具调用，无法保证最终正文一致")
            mode = "tool"
            _merge_tool_call_fragment(tool_acc, fragments)
        rc = delta.get("reasoning_content") or delta.get("reasoning") or ""
        if rc:
            reason_parts.append(str(rc))
            if stream_reasoning and on_delta:
                reasoning_emitted = True
                await on_delta("reasoning", str(rc))
        content = delta.get("content") or ""
        if content:
            if mode == "tool":
                # 工具轮次中模型偶尔会先写一句“我来查一下”，不能当作最终正文。
                content_parts.append(str(content))
            else:
                if mode == "unknown":
                    mode = "content"
                    await flush_reasoning()
                content_parts.append(str(content))
                if on_delta:
                    await on_delta("content", str(content))

    if mode != "tool":
        await flush_reasoning()
    calls = [
        {"id": slot["id"] or f"call_{idx}", "type": "function",
         "function": {"name": slot["name"], "arguments": slot["arguments"] or "{}"}}
        for idx, slot in sorted(tool_acc.items(), key=lambda item: item[0])
        if slot["name"]
    ]
    message: dict[str, Any] = {
        "role": "assistant",
        "content": "".join(content_parts),
    }
    if reason_parts:
        message["reasoning_content"] = "".join(reason_parts)
    if calls:
        message["tool_calls"] = calls
    return {"message": message, "usage": usage, "finish_reason": finish_reason,
            "stream_complete": saw_done}


async def run_agent(*, messages: list[dict[str, Any]], tools: list[dict[str, Any]],
                    base: str, key: str, model: str, params: dict[str, Any],
                    ctx: dict[str, Any], caller: ToolCaller | None = None,
                    fallback: AgentFallback | None = None,
                    fallback_in_context: bool = False,
                    on_delta: AgentDelta | None = None) -> dict[str, Any]:
    """执行通用助手闭环。

    支持 Function Calling 的模型会按需调用工具；模型首轮不调用工具时，
    可由 `fallback` 提供不依赖工具调用的半自主检索材料，再做最终回答。
    """
    cfg = ctx["cfg"]
    max_turns = max(1, min(int(cfg.get("agent_max_turns") or 4), 6))
    usage: dict[str, Any] = {}
    trace: list[dict[str, Any]] = []
    used_tools = False
    fallback_result: dict[str, Any] | None = None
    final_content = ""
    final_reasoning = ""
    final_finish_reason = ""
    final_stream_complete = True

    async def default_caller(payload: dict[str, Any]) -> dict[str, Any]:
        timeout = httpx.Timeout(connect=10, read=300, write=10, pool=10)
        headers = upstream.json_headers(key)
        # 429 是上游限流（智谱的免费模型最常见）。同一个模型原地等一下再试，
        # 不换模型——用户选的模型不能在我们这儿被悄悄改掉。
        rate_hits = 0
        while True:
            async with httpx.AsyncClient(timeout=timeout) as client:
                r = await client.post(f"{base}/chat/completions", json=payload, headers=headers)
            detail = (r.text or "")[:300]
            if (r.status_code != 200
                    and upstream.is_rate_limited(r.status_code, detail)
                    and rate_hits < len(upstream.RATE_LIMIT_WAITS)):
                await asyncio.sleep(upstream.RATE_LIMIT_WAITS[rate_hits])
                rate_hits += 1
                continue
            break
        if r.status_code != 200:
            low = detail.lower()
            if upstream.is_rate_limited(r.status_code, detail):
                raise RuntimeError(upstream.rate_limit_message(
                    f"上游 {payload.get('model') or model}", rate_hits))
            if r.status_code == 404 and ("not found" in low or "not_found" in low):
                raise RuntimeError(
                    f"模型 {payload.get('model')} 在该平台已不存在（可能被删除，或模型目录没对上）。"
                    "请重新选择模型；或在「模型」页确认平台已启动、模型已拉取。")
            raise RuntimeError(f"上游返回 {r.status_code}: {detail}")
        return r.json()

    async def default_stream_caller(payload: dict[str, Any],
                                    stream_reasoning: bool = False) -> dict[str, Any]:
        """真实流式调用：保留 429 原地重试，逐块回调正文。"""
        timeout = httpx.Timeout(connect=10, read=_idle_read_timeout(), write=10, pool=10)
        headers = upstream.json_headers(key)
        rate_hits = 0
        while True:
            async with httpx.AsyncClient(timeout=timeout) as client:
                async with client.stream(
                        "POST", f"{base}/chat/completions", json=payload,
                        headers=headers) as r:
                    if r.status_code != 200:
                        detail = (await r.aread()).decode("utf-8", "replace")[:300]
                        if (upstream.is_rate_limited(r.status_code, detail)
                                and rate_hits < len(upstream.RATE_LIMIT_WAITS)):
                            await asyncio.sleep(upstream.RATE_LIMIT_WAITS[rate_hits])
                            rate_hits += 1
                            continue
                        if upstream.is_rate_limited(r.status_code, detail):
                            raise RuntimeError(upstream.rate_limit_message(
                                f"上游 {payload.get('model') or model}", rate_hits))
                        if r.status_code == 404 and ("not found" in detail.lower()
                                                     or "not_found" in detail.lower()):
                            raise RuntimeError(
                                f"模型 {payload.get('model')} 在该平台已不存在（可能被删除，或模型目录没对上）。"
                                "请重新选择模型；或在「模型」页确认平台已启动、模型已拉取。")
                        raise RuntimeError(f"上游返回 {r.status_code}: {detail}")
                    data = await _consume_openai_stream(
                        r.aiter_lines(), on_delta, stream_reasoning=stream_reasoning)
                    return {
                        "choices": [{"message": data["message"],
                                     "finish_reason": data.get("finish_reason") or ""}],
                        "usage": data.get("usage") or {},
                        "stream_complete": bool(data.get("stream_complete", True)),
                    }

    call_llm = caller or default_caller
    tools_supported = True

    async def call_once(with_tools: bool = True, allow_stream: bool = True) -> dict[str, Any]:
        nonlocal tools_supported
        stream_enabled = bool(on_delta) and caller is None and allow_stream
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": stream_enabled,
            "temperature": params.get("temperature", 0.7),
            "max_tokens": params.get("max_tokens", 2048),
        }
        if with_tools and tools and tools_supported:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if stream_enabled:
            async def call_stream(p: dict[str, Any]) -> dict[str, Any]:
                return await default_stream_caller(
                    p, stream_reasoning=not with_tools)

            call_fn = call_stream
        else:
            call_fn = caller or default_caller
        try:
            data = await call_fn(payload)
        except Exception as exc:
            if payload.get("tools") and _tool_unsupported(exc):
                # 模型不支持 Function Calling：去掉 tools 重试，交给兜底检索继续回答。
                tools_supported = False
                trace.append({
                    "tool": "function_calling",
                    "turn": 0,
                    "arguments": {},
                    "status": "skip",
                    "summary": "当前模型不支持工具调用，改走兜底检索",
                    "count": 0,
                    "sources": [],
                    "error": "",
                    "dur_ms": 0,
                })
                payload.pop("tools", None)
                payload.pop("tool_choice", None)
                data = await call_fn(payload)
            else:
                raise
        _add_usage(usage, data.get("usage") or {})
        choices = data.get("choices") or [{}]
        choice = choices[0] or {}
        message = choice.get("message") or {}
        content = str(message.get("content") or "")
        reasoning = str(message.get("reasoning_content") or message.get("reasoning") or "")
        calls = [_normalize_call(c, i) for i, c in enumerate(_tool_calls_of(message))]
        return {"message": message, "content": content, "reasoning": reasoning,
                "calls": calls,
                "finish_reason": str(choice.get("finish_reason")
                                     or data.get("finish_reason") or ""),
                "stream_complete": bool(data.get("stream_complete", True))}

    async def finish_with(result: dict[str, Any]) -> None:
        nonlocal final_content, final_reasoning
        nonlocal final_finish_reason, final_stream_complete
        final_content = result["content"].strip()
        final_reasoning = result["reasoning"].strip()
        final_finish_reason = str(result.get("finish_reason") or "")
        final_stream_complete = bool(result.get("stream_complete", True))
        final_message: dict[str, Any] = {"role": "assistant", "content": final_content}
        if final_reasoning:
            final_message["reasoning_content"] = final_reasoning
        messages.append(final_message)

    first = await call_once(allow_stream=(fallback is None or fallback_in_context))
    if not first["calls"]:
        if fallback is not None:
            fallback_result = await fallback()
            fallback_steps = fallback_result.get("steps") or fallback_result.get("trace") or []
            trace.extend(fallback_steps)
            if fallback_in_context:
                # 半自主材料已经预置在 system prompt 里，首轮就是最终回答，
                # 不再花一整轮非流式调用重答一次。
                await finish_with(first)
            else:
                fallback_prompt = str(fallback_result.get("prompt") or "").strip()
                if fallback_prompt:
                    system_msg = next((m for m in messages if m.get("role") == "system"), None)
                    existing = str(system_msg.get("content") or "") if system_msg else ""
                    if fallback_prompt not in existing:
                        if system_msg is not None:
                            system_msg["content"] = (existing + "\n\n" + fallback_prompt).strip()
                        else:
                            messages.insert(0, {"role": "system", "content": fallback_prompt})
                final = await call_once(with_tools=False)
                await finish_with(final)
        else:
            await finish_with(first)
    else:
        used_tools = True
        current = first
        for turn in range(1, max_turns + 1):
            assistant_message: dict[str, Any] = {
                "role": "assistant",
                "content": current["content"] or "",
                "tool_calls": [
                    {"id": c["id"], "type": "function",
                     "function": {"name": c["name"],
                                  "arguments": json.dumps(c["args"], ensure_ascii=False)}}
                    for c in current["calls"]
                ],
            }
            if current["reasoning"]:
                assistant_message["reasoning_content"] = current["reasoning"]
            messages.append(assistant_message)

            for call in current["calls"]:
                started = time.monotonic()
                result = await _execute_tool(call["name"], call["args"], ctx)
                dur_ms = int((time.monotonic() - started) * 1000)
                trace.append({
                    "tool": call["name"],
                    "turn": turn,
                    "arguments": call["args"],
                    "status": "ok" if result.get("ok") else "error",
                    "summary": result.get("text", "")[:220],
                    "count": result.get("count") or 0,
                    "sources": result.get("sources") or [],
                    "images": result.get("images") or [],
                    "media": result.get("media") or [],
                    "error": result.get("error") or "",
                    "dur_ms": dur_ms,
                })
                messages.append({
                    "role": "tool",
                    "tool_call_id": call["id"],
                    "name": call["name"],
                    "content": result["text"],
                })

            current = await call_once()
            if not current["calls"]:
                await finish_with(current)
                break
        else:
            messages.append({"role": "system",
                             "content": "已达到本轮最大工具调用次数。请基于已有工具结果直接回答用户，不要再调用工具。"})
            current = await call_once()
            await finish_with(current)

    plan = "tools" if used_tools else ("semi" if fallback_result else "direct")
    return {
        "content": final_content.strip(),
        "reasoning": final_reasoning.strip(),
        "usage": usage,
        "trace": trace,
        "messages": messages,
        "used_tools": used_tools,
        "plan": plan,
        "fallback": fallback_result,
        "finish_reason": final_finish_reason,
        "stream_complete": final_stream_complete,
    }
