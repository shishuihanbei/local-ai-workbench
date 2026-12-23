"""对话生成用例层：上下文组装 + 流式生成，路由只做参数校验与返回。"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any, AsyncIterator

import anyio
import httpx
from fastapi import HTTPException, Request
from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from .. import logbus, pipeline
from ..config import load_config
from ..db import (execute, fetch_all, fetch_one, parse_meta,
                  run_write_transaction_sync)
from ..errors import QUOTA_EXCEEDED, APIError
from ..services import (access, admission, attachments, cluster, collab, custom_tools,
                        docgen, kb, library, llama, mcp_client, memory, model_fit,
                        model_usage, moderation, presets, prompts, quota, routing,
                        skills, stream_diagnostics, stream_errors, upstream, websearch)
from ..services import agent as agent_runtime
from ..services import agent_semi, assist
from . import run_guard
from .schemas import ChatBody

log = logging.getLogger(__name__)

STREAM_IDLE_SECONDS = 180.0


def _stream_idle_seconds() -> float | None:
    """上游空闲读超时；后台关掉保护时返回 None，让慢模型一直等。"""
    try:
        cfg = load_config()
        if not bool(cfg.get("stream_idle_guard", True)):
            return None
        configured = float(cfg.get("stream_idle_seconds") or 200)
    except Exception:
        return STREAM_IDLE_SECONDS
    # 前端比后端多留 20 秒，让后端先返回可读的错误，而不是前端先掐断。
    return max(30.0, min(1800.0, configured - 20.0))


def _idle_timeout_error(who: str) -> str:
    seconds = int(_stream_idle_seconds() or STREAM_IDLE_SECONDS)
    return (f"上游 {who} {seconds} 秒没有任何返回，已判定卡死并中断。"
            "如果模型跑在 NAS 或纯 CPU 机器上，多半是模型进了内存但推理线程卡住："
            "重启该机器上的 Ollama，或换一个更轻/更小的模型再试。"
            "也可以在控制台「通用助手」里关掉「上游空闲超时保护」，让它继续等。")


def _upstream_error(status: int, detail: str, model: str | None = None) -> str:
    """把上游错误翻成人能看懂的一句话，保留原始细节便于排查。"""
    low = (detail or "").lower()
    if upstream.is_rate_limited(status, detail):
        return upstream.rate_limit_message(f"上游 {model or '模型'}", 0)
    if status == 404 and model and ("not found" in low or "not_found" in low):
        return (f"模型 {model} 在该平台已不存在（可能被删除，或模型目录没对上）。"
                "请重新选择模型；或在「模型」页确认平台已启动、模型已拉取。")
    if status in (401, 403):
        return f"上游鉴权失败（{status}），请到供应商或平台设置里检查 API Key。"
    return f"上游返回 {status}: {detail}"



MAX_CONTEXT_CHARS = 24000
PROCESS_STARTED_AT = time.time()

_FILTERED_FINISH_REASONS = {"content_filter", "safety"}
_LENGTH_FINISH_REASONS = {"length", "max_tokens", "token_limit"}

# 协议级「流怎么结束的」标签：完整收到 [DONE]、只收到 finish_reason、
# 两者都没收到就断流，以及连接层四种失败。前端按这个标签决定提示语，
# 不再用「服务端错误」一把覆盖所有缺 [DONE] 的情况。
STREAM_END_COMPLETE = "complete"
STREAM_END_FINISH_WITHOUT_DONE = "finish_without_done"
STREAM_END_EOF_WITHOUT_DONE = "eof_without_done"
STREAM_END_STOPPED = "stopped"
STREAM_END_TIMEOUT = "timeout"
STREAM_END_ABORTED = "aborted"
STREAM_END_SERVER_ERROR = "server_error"


def resolve_terminal_state(*, status: str, content: str, reasoning: str,
                           finish_reason: str, stream_complete: bool) -> tuple[str, str, bool]:
    """把上游结束方式映射成可持久化、可展示的终态。

    返回 ``(status, error, truncated)``。空正文绝不允许沿用 ok；长度截断
    保留 ok 但必须带 truncated，前端据此提示“已截断/可继续”，不能显示“已完成”。
    """
    if status != "ok":
        return status, "", False
    text = (content or "").strip()
    reason_low = (finish_reason or "").strip().lower()
    if not text:
        if (reasoning or "").strip():
            return ("error",
                    f"上游只返回了思考内容，没有生成正文（finish_reason={finish_reason or 'unknown'}）",
                    False)
        return ("error",
                f"上游没有返回任何正文（finish_reason={finish_reason or 'unknown'}）",
                False)
    if reason_low in _FILTERED_FINISH_REASONS:
        return "error", f"上游因内容过滤停止（finish_reason={reason_low}）", True
    if reason_low in _LENGTH_FINISH_REASONS:
        return "ok", "", True
    if not stream_complete:
        return "ok", "", True
    return "ok", "", False


def stream_end_label(*, saw_done: bool, finish_reason: str, status: str,
                     error_code: str = "", failed: bool = False) -> str:
    """把「流是怎么结束的」记成一个协议级标签，供前端与审计区分终态。

    缺 ``[DONE]`` 不是一种终态，而是三种不同事实之一：上游给了 finish_reason
    后收尾（内容可信、协议收尾缺失）、上游没给 finish_reason 就断（内容可能不完整）、
    上游异常关闭/超时（连接层面失败）。把三者混成一个「服务端错误」或混成一个
    「已完成」都是错的，所以这里显式标注，由上层按真实事实展示。
    """
    if status == "stopped":
        return STREAM_END_STOPPED
    if failed:
        code = str(error_code or "")
        if code == stream_errors.UPSTREAM_TIMEOUT:
            return STREAM_END_TIMEOUT
        if code in (stream_errors.UPSTREAM_NETWORK, stream_errors.UPSTREAM_INTERRUPTED):
            return STREAM_END_ABORTED
        return STREAM_END_SERVER_ERROR
    if saw_done:
        return STREAM_END_COMPLETE
    if (finish_reason or "").strip():
        return STREAM_END_FINISH_WITHOUT_DONE
    return STREAM_END_EOF_WITHOUT_DONE


def _node_headers(candidate: dict) -> dict[str, str]:
    """算力池节点的请求头；节点没配 Key 时不发 Authorization。"""
    return upstream.json_headers(candidate.get("key"))


async def _cancel_when_client_gone(request: Request, task, interval: float = 2.0) -> None:
    """看门狗：客户端断开就取消正在跑的流任务。

    「每读一行检查一次」只在流里有数据时才跑得到；上游挂死时永远等不到下一次
    检查，连接和这次 run 就一起悬在那里（T8 的 B-05/B-06）。这里独立轮询，
    断开后取消生成器：`async with client.stream` 会关掉上游 socket，
    取消也会走到 stopped 收尾，留下终态日志。
    """
    while True:
        await asyncio.sleep(max(0.05, float(interval)))
        if task is None or task.done():
            return
        try:
            gone = await request.is_disconnected()
        except Exception:
            return
        if gone:
            task.cancel()
            return


async def _request_gone(request: Request) -> bool:
    """客户端是否已断开；探测失败按“还连着”处理，不能因此误判成用户停止。"""
    try:
        return bool(await request.is_disconnected())
    except Exception:
        return False


def candidate_failure(prefix: str, errors: list[str], failed_excs: list[BaseException],
                      failed_status: "list[int] | tuple[int, ...]" = (),
                      note: str = "") -> RuntimeError:
    """所有候选都失败时的统一异常：文案留给用户看，码留给前端分类。

    以前两条路径各写一份：直连路径带了码，池路径抛的是裸 RuntimeError，
    于是池里的超时/断网最终都显示成“服务端错误 · 可重试”。这里统一口径：
    异常对象能作证就用异常类型，只有 HTTP 状态时按状态码取证，都认不出来保持无码。
    """
    tail = ("：" + "；".join(errors[-5:])) if errors else ""
    failure = RuntimeError(prefix + note + tail)
    # 先认异常对象自己带的码：StreamInterrupt 已经把「上游 4xx 被拒绝」这类
    # 结论算好了，不能因为外层再包一层就退回“未分类”。
    explicit = [str(getattr(e, "code", "") or "") for e in (failed_excs or [])]
    code = ""
    for wanted in (stream_errors.UPSTREAM_REJECTED, stream_errors.UPSTREAM_TIMEOUT,
                   stream_errors.UPSTREAM_NETWORK, stream_errors.UPSTREAM_SERVER):
        if wanted in explicit:
            code = wanted
            break
    if not code:
        code = stream_errors.classify_stream_failures(list(failed_excs or []))
    if not code and failed_status:
        code = (stream_errors.UPSTREAM_SERVER
                if any(stream_errors.upstream_http_code(s) == stream_errors.UPSTREAM_SERVER
                       for s in failed_status)
                else stream_errors.UPSTREAM_REJECTED)
    if code:
        failure.code = code  # type: ignore[attr-defined]
    return failure


async def _explicit_kb(user_id: int, doc_ids: list[int],
                       max_docs: int = 6, max_chunks: int = 3,
                       max_chars: int = 3000) -> tuple[list[dict], str]:
    """@ 提及的指定文档：只取这些文档的前几块原文，不参与标题模糊检索。

    个人库只认自己的，公共库谁都能引用；找不到或没权限的静默跳过。
    """
    ids = [int(x) for x in (doc_ids or [])[:max_docs]]
    if not ids:
        return [], ""
    ph = ",".join("?" * len(ids))
    docs = await fetch_all(
        f"SELECT id,title,scope,user_id FROM kb_docs WHERE id IN ({ph}) AND module='kb'",
        tuple(ids))
    allowed = [int(d["id"]) for d in docs
               if d["scope"] == "global" or int(d["user_id"] or 0) == int(user_id)]
    scopes = {int(d["id"]): str(d["scope"] or "global") for d in docs
              if int(d["id"]) in allowed}
    if not allowed:
        return [], ""
    ph2 = ",".join("?" * len(allowed))
    rows = await fetch_all(
        f"SELECT rowid AS chunk_id,doc_id,title,content FROM kb_fts "
        f"WHERE doc_id IN ({ph2}) ORDER BY rowid", tuple(allowed))
    counted: dict[int, int] = {}
    blocks: list[str] = []
    meta: list[dict] = []
    used = 0
    for r in rows:
        did = int(r["doc_id"])
        if counted.get(did, 0) >= max_chunks:
            continue
        text = str(r["content"] or "").strip()
        if not text:
            continue
        if used + len(text) > max_chars:
            text = text[: max(0, max_chars - used)]
        if not text:
            break
        counted[did] = counted.get(did, 0) + 1
        used += len(text)
        blocks.append(f"【{r['title']}】{text}")
        meta.append({"doc_id": did, "chunk_id": int(r["chunk_id"]),
                     "title": r["title"], "snippet": text[:160],
                     "scope": scopes.get(did, "global"), "chunk_index": counted[did],
                     "chunk_total": 0, "terms": [], "explicit": True})
        if used >= max_chars:
            break
    return meta, "\n\n".join(blocks)


def _tokens(text: str) -> int:
    return max(1, len(text) // 2)


def _content_with_images(text: str, images: list[dict]) -> str | list[dict]:
    """OpenAI 兼容的视觉消息：文字块 + image_url 块。"""
    if not images:
        return text
    parts: list[dict] = [{"type": "text", "text": text or "请查看这张图片。"}]
    parts.extend(images)
    return parts


def _content_text(message: dict) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
    return ""


async def _build_context(user: dict, body: Any, cfg: dict,
                         att_rows: list[dict] | None = None,
                         skill: dict | None = None,
                         semi: dict | None = None) -> tuple[list[dict], int, dict]:
    system_prompt = body.system_prompt or prompts.get(
        "core.system", cfg.get("system_prompt") or "")
    use_kb_default = cfg.get("kb_enabled", False)
    meta: dict[str, Any] = {}
    # 预设助手：只补一段用途约束（可选打开知识库），模型仍是用户选的那个，不换模型
    preset_row = await presets.get(body.preset)
    if preset_row:
        system_prompt = (system_prompt + "\n\n" + preset_row["prompt"]).strip()
        meta["preset"] = {"slug": preset_row["slug"], "name": preset_row["name"]}
    use_kb = body.use_kb
    if use_kb is None:
        use_kb = bool(preset_row and preset_row["use_kb"]) or bool(use_kb_default)
    msgs: list[dict] = []
    if skill is None:
        skill = skills.get(body.skill)
    if att_rows is None:
        att_rows = await attachments.load_many(user["id"], body.attachments) if not body.regenerate else []
    if body.vision:
        current_images, current_image_ids = await attachments.vision_payload(att_rows)
    else:
        current_images, current_image_ids = [], []
    att_text = attachments.context_block(att_rows, skip_image_ids=set(current_image_ids))
    link_unreadable = False
    link_title = ""
    if att_rows:
        link_source = "\n".join(str(r.get("text_content") or "") for r in att_rows)
        if "http://" in link_source or "https://" in link_source:
            try:
                link_block = await websearch.read_links(link_source)
                if link_block:
                    att_text = (att_text + "\n\n" + link_block).strip()
                    link_unreadable = "未取到正文" in link_block
                    m = re.search(r"网页标题：([^\n]+)", link_block)
                    link_title = (m.group(1).strip() if m else "")[:120]
            except Exception:
                pass
    if current_images:
        system_prompt += ("\n\n【图片输入】用户本轮带了 "
                          f"{len(current_images)} 张图片/截图，已直接作为视觉输入发送给你。"
                          "先看图片内容再回答；需要读文字时以图片为准，OCR 文本只作辅助。"
                          "看不清、被裁掉或无法判断的地方要直接说明，不要凭猜测补全。")
        meta["vision_images"] = len(current_images)
    if att_rows:
        meta["attachments"] = [attachments.public(r) for r in att_rows]
    if skill:
        system_prompt = (system_prompt + "\n\n" + skill["prompt"]).strip()
        meta["skill"] = {"id": skill["id"], "name": skill["name"]}
    if use_kb and not (semi and semi.get("handles_kb")):
        try:
            flags = await fetch_one(
                "SELECT kb_personal_enabled,kb_use_public,kb_use_personal "
                "FROM users WHERE id=?", (user["id"],)) or {}
            include_global = bool(cfg.get("kb_enabled")) and int(flags.get("kb_use_public") or 0) == 1
            include_personal = (int(flags.get("kb_personal_enabled") or 0) == 1
                                and int(flags.get("kb_use_personal") or 0) == 1)
            hits = await kb.search(body.message, int(cfg.get("kb_top_k") or 3),
                                   user_id=user["id"],
                                   include_global=include_global,
                                   include_personal=include_personal)
            if hits:
                ctx = "\n\n".join(
                    f"【{h['title']}】{h.get('parent') or h['snippet']}" for h in hits)
                system_prompt += ("\n\n" + prompts.get(
                    "function.kb_hint", "以下是本机知识库中的相关资料，回答时优先参考：")
                    + "\n" + ctx[:3000])
                meta["kb"] = [{"doc_id": h.get("doc_id"), "chunk_id": h.get("chunk_id"),
                               "title": h["title"], "snippet": (h.get("snippet") or "")[:160],
                               "scope": h.get("scope") or "global",
                               "chunk_index": h.get("chunk_index") or 0,
                               "chunk_total": h.get("chunk_total") or 0,
                               "terms": h.get("terms") or []}
                              for h in hits]
        except Exception:
            pass
    if body.kb_doc_ids:
        try:
            forced_meta, forced_text = await _explicit_kb(user["id"], body.kb_doc_ids)
            if forced_text:
                system_prompt += ("\n\n" + prompts.get(
                    "function.kb_hint", "以下是本机知识库中的相关资料，回答时优先参考：")
                    + "\n以下段落是用户本条消息点名引用的，必须据此作答：\n" + forced_text)
                have = {int(x.get("doc_id") or 0) for x in (meta.get("kb") or [])}
                meta["kb"] = list(meta.get("kb") or []) + [
                    x for x in forced_meta if int(x.get("doc_id") or 0) not in have]
                meta["kb_explicit"] = [x.get("doc_id") for x in forced_meta]
        except Exception:
            pass
    if body.library_docs:
        try:
            picked = await library.selected_documents(user["id"], body.library_docs, cfg)
            if picked:
                max_chars = int(cfg.get("library_max_chars") or 12000)
                parts: list[str] = []
                used = 0
                for doc in picked:
                    text = str(doc.get("content") or "").strip()
                    if not text or used >= max_chars:
                        continue
                    remain = max_chars - used
                    piece = text[:remain]
                    parts.append(f"【资料库：{doc['title']}】\n{piece}")
                    used += len(piece)
                if parts:
                    system_prompt += ("\n\n" + prompts.get(
                        "function.library_hint",
                        "以下是用户从资料库中选择、可重复使用的资料，回答时优先参考；"
                        "资料之间相互独立：")
                        + "\n" + "\n\n".join(parts))
                    meta["library"] = {
                        "items": [{"id": d["id"], "title": d["title"], "scope": d["scope"]}
                                  for d in picked],
                        "chars": used,
                    }
                    await kb.mark_used([d["id"] for d in picked])
        except Exception:
            pass
    try:
        mem = await memory.context(user["id"], body.message)
        if mem.get("prompt"):
            system_prompt += "\n\n" + mem["prompt"]
        if mem.get("enabled"):
            meta["memory"] = {
                "enabled": True,
                "count": len(mem.get("items") or []),
                "ids": [x["id"] for x in (mem.get("items") or [])],
            }
    except Exception:
        pass
    fmt = docgen.resolve_format(body.output_format, body.message)
    if fmt:
        system_prompt = (system_prompt + "\n\n" + docgen.prompt_hint(fmt)).strip()
        meta["output_format"] = fmt
        meta["file_mode"] = True
    if body.cont:
        system_prompt = (system_prompt + "\n\n" + prompts.get(
            "function.continue_hint",
            "这是一次续写请求：直接从上一个回答停下的地方接着写下去，"
            "不要重复已经写过的内容，不要重新开头，也不要解释你在续写。")).strip()
        meta["cont"] = True
    if body.web and not (semi and semi.get("handles_web")):
        if not websearch.is_enabled():
            plan = {"query": "", "intent": "general", "skip": "管理后台已关闭联网检索"}
        else:
            plan = websearch.plan_query(
                body.message,
                has_attachments=bool(att_rows),
                has_library=bool(body.library_docs),
            )
        if (plan.get("skip") and websearch.is_enabled() and link_unreadable and link_title):
            plan = {"query": websearch.query_from_doc_title(link_title),
                    "intent": "general", "skip": ""}
        if plan.get("skip"):
            skip = plan["skip"]
            meta["web"] = {"query": "", "sources": [], "error": "", "skipped": skip}
            if plan.get("intent") == "doc":
                text = prompts.get(
                    "function.web_skip_doc",
                    "本次联网已跳过（{reason}）。请只依据附件或资料库回答；"
                    "没有可读内容时直接说明，不要引用外部网页或编造来源。")
            else:
                text = prompts.get(
                    "function.web_skip_general",
                    "本次联网已跳过（{reason}）。按普通对话直接回答，"
                    "不要假装已经联网，也不要编造来源。")
            system_prompt += "\n\n" + text.replace("{reason}", skip)
        else:
            try:
                web = await websearch.research(
                    plan["query"], prefer_news=(plan.get("intent") == "news"))
            except Exception as e:
                web = {"query": plan["query"], "sources": [], "prompt": "",
                       "error": str(e)[:120] or "联网检索失败"}
            sources = [{"title": s["title"], "url": s["url"]}
                       for s in (web.get("sources") or [])]
            meta["web"] = {"query": web.get("query") or plan["query"], "sources": sources,
                           "error": web.get("error") or "", "skipped": "",
                           "intent": plan.get("intent") or "general"}
            if web.get("prompt"):
                system_prompt += "\n\n" + web["prompt"]
                if plan.get("intent") == "news":
                    system_prompt += "\n\n" + prompts.get(
                        "function.web_news_guard",
                        "【新闻事实约束】只能逐条列出本次检索资料“今日新闻条目”中的新闻，"
                        "清单有几条就输出几条，不合并、不拆分、不新增；"
                        "逐条保留原文的人物、机构和编号；不得用模型自身记忆补充资料外的年份、"
                        "人物、飞船编号或背景，也不要添加解释、评论或影响。")
            elif web.get("error"):
                system_prompt += ("\n\n本次联网检索没有成功（" + web["error"] +
                                  "）。请明确告诉用户未能获取实时资料，不要假装已经联网或编造来源。")
    if link_unreadable:
        if (meta.get("web") or {}).get("sources"):
            meta["web_fallback"] = True
            system_prompt += "\n\n" + prompts.get(
                "function.link_fallback",
                "【附件链接说明】原附件链接的正文无法读取（需要登录或只显示在线文档界面）。"
                "下面联网检索到的是按链接标题找到的公开同主题资料，只能作为参考，"
                "不能声称是原文档；回答正文直接给公开资料概要，开头说明由系统补充，不要重复。")
        else:
            system_prompt += "\n\n" + prompts.get(
                "function.link_unreadable",
                "【附件阅读状态】附件正文只是一个网页链接，链接页面没有返回正文"
                "（需要登录或只显示在线文档界面）。不要声称已经阅读，也不要编造总结或给通用建议；"
                "直接说明无法读取这个链接的正文，并请用户粘贴正文或导出 PDF/Word 后再上传。")
    if semi:
        # 半自主编排的成果：材料块按固定顺序拼好，这里只负责注入
        if semi.get("prompt"):
            system_prompt = (system_prompt + "\n\n" + str(semi["prompt"])).strip()
        s_meta = semi.get("meta") or {}
        if s_meta.get("kb"):
            meta["kb"] = s_meta["kb"]
        if s_meta.get("library"):
            meta["library"] = s_meta["library"]
        if s_meta.get("web"):
            meta["web"] = s_meta["web"]
            if body.web and s_meta["web"].get("skipped"):
                system_prompt = (system_prompt + "\n\n【联网状态】" +
                                 str(s_meta["web"]["skipped"]) + "；不要声称已经联网检索。").strip()
    if system_prompt:
        msgs.append({"role": "system", "content": system_prompt})
    cid = body.conversation_id
    if cid:
        history = await fetch_all(
            "SELECT role,content,meta FROM messages WHERE conversation_id=? AND role IN ('user','assistant') "
            "ORDER BY id DESC LIMIT 20", (cid,))
        history.reverse()
        total = 0
        keep: list[dict] = []
        hist_images_left = max(0, attachments.VISION_MAX_IMAGES - len(current_images))
        hist_image_msgs = 0
        for h in reversed(history):
            content = str(h["content"] or "")
            hist_meta = parse_meta(h.get("meta"))
            ids = [a.get("id") for a in hist_meta.get("attachments", []) if isinstance(a, dict)]
            hist_images: list[dict] = []
            hist_ids: list[int] = []
            if body.vision and h["role"] == "user" and ids:
                rows = await attachments.load_many(user["id"], ids)
                if hist_images_left > 0 and hist_image_msgs < 2:
                    hist_images, hist_ids = await attachments.vision_payload(rows, hist_images_left)
                # 只跳过已成功转成视觉输入的图；预算外或坏图继续带 OCR。
                block = attachments.context_block(rows, skip_image_ids=set(hist_ids))
                if block:
                    content += "\n\n" + block
                if hist_images:
                    hist_images_left -= len(hist_images)
                    hist_image_msgs += 1
            elif h["role"] == "user" and ids:
                rows = await attachments.load_many(user["id"], ids)
                block = attachments.context_block(rows)
                if block:
                    content += "\n\n" + block
            total += len(content)
            if total > MAX_CONTEXT_CHARS:
                break
            keep.append({"role": h["role"], "content": _content_with_images(content, hist_images)})
        keep.reverse()
        msgs.extend(keep)
    if not body.regenerate:
        user_content = body.message
        if att_text:
            user_content = f"{user_content}\n\n{att_text}"
        msgs.append({"role": "user", "content": _content_with_images(user_content, current_images)})
    return msgs, (body.max_tokens or 2048), meta


def assistant_write_fn(*, cid: int, display: str, reason: str,
                       tokens: int, meta: dict[str, Any],
                       files: list[dict[str, Any]],
                       message_id: int = 0):
    """构造在线程里执行的同步写事务回调。"""
    def _write(conn) -> int:
        msg_id = int(message_id or 0)
        if msg_id:
            cur = conn.execute(
                "UPDATE messages SET content=?, reasoning=?, tokens=?, meta=?, created_at=? "
                "WHERE id=? AND conversation_id=?",
                (display, reason, tokens, json.dumps(meta, ensure_ascii=False),
                 time.time(), msg_id, cid))
            if not cur.rowcount:
                msg_id = 0
        if not msg_id:
            cur = conn.execute(
                "INSERT INTO messages(conversation_id,role,content,reasoning,tokens,meta,created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (cid, "assistant", display, reason, tokens,
                 json.dumps(meta, ensure_ascii=False), time.time()))
            msg_id = int(cur.lastrowid or 0)
        for f in files:
            try:
                conn.execute("UPDATE generated_files SET message_id=? WHERE id=?",
                             (msg_id, f["id"]))
            except Exception:
                log.exception("关联生成文件失败：message_id=%s file_id=%s", msg_id, f.get("id"))
        conn.execute("UPDATE conversations SET updated_at=? WHERE id=?", (time.time(), cid))
        return msg_id
    return _write


async def persist_assistant_message(*, cid: int, display: str, reason: str,
                                    tokens: int, meta: dict[str, Any],
                                    files: list[dict[str, Any]],
                                    message_id: int = 0) -> int:
    """原子写入助手消息、生成文件关联和会话更新时间。

    助手消息是取消收尾的关键数据，必须和文件/会话时间在同一个事务里提交。
    这里用线程里的同步 SQLite 事务，而不是协程事务：客户端断开时 ASGI 会
    取消请求 cancel scope 里的任务，协程 commit 可能被打断；线程事务不会。
    传入 ``message_id`` 时更新流式开始时创建的 running 占位行，避免刷新前后
    出现两条助手消息。
    """
    with anyio.CancelScope(shield=True):
        return await asyncio.to_thread(
            run_write_transaction_sync,
            assistant_write_fn(cid=cid, display=display, reason=reason, tokens=tokens,
                               meta=meta, files=files, message_id=message_id))


async def snapshot_assistant_message(*, cid: int, display: str, reason: str,
                                     tokens: int, meta: dict[str, Any],
                                     message_id: int,
                                     files: list[dict[str, Any]] | None = None) -> int:
    """取消/异常收尾快照：在线程里提交，shield 保证等待期间不被打断。

    ``run_write_transaction_sync`` 自带 15 秒 busy timeout；如果直接在当前
    协程里调用，会卡住整个事件循环。这里只把等待放到线程池，事务语义不变。
    """
    with anyio.CancelScope(shield=True):
        return await asyncio.to_thread(
            run_write_transaction_sync,
            assistant_write_fn(cid=cid, display=display, reason=reason, tokens=tokens,
                               meta=meta, files=list(files or []), message_id=message_id))


async def reconcile_stale_running_messages(process_started_at: float | None = None) -> int:
    """启动时把上一个进程遗留的 running 助手行收敛成 error。

    只处理 ``created_at`` 早于本进程启动时间的行，绝不碰当前进程正在生成的
    记录，也不删除消息或改 ID。数据库持续不可用时只能等下次启动/恢复后再收敛。
    """
    cutoff = float(process_started_at or PROCESS_STARTED_AT)

    def _reconcile(conn) -> int:
        rows = conn.execute(
            "SELECT id,meta FROM messages WHERE role='assistant' AND created_at < ? "
            "AND meta LIKE ?", (cutoff, "%running%")).fetchall()
        changed = 0
        for row in rows:
            try:
                meta = json.loads(row[1] or "{}")
            except Exception:
                continue
            if not isinstance(meta, dict) or meta.get("status") != "running":
                continue
            meta.update({
                "status": "error",
                "stopped": False,
                "error": "服务在生成完成前退出，已标记为未完成；可重新生成。",
                "reconciled_stale_running": True,
            })
            conn.execute("UPDATE messages SET meta=? WHERE id=?",
                         (json.dumps(meta, ensure_ascii=False), row[0]))
            changed += 1
        return changed

    try:
        changed = await asyncio.to_thread(run_write_transaction_sync, _reconcile)
    except Exception:
        log.exception("启动时收敛遗留 running 消息失败")
        return 0
    if changed:
        log.warning("启动时收敛了 %s 条遗留 running 助手消息", changed)
    return int(changed or 0)


async def _persist_with_terminal_compensation(*, cid: int, display: str, reason: str,
                                              tokens: int, meta: dict[str, Any],
                                              files: list[dict[str, Any]],
                                              message_id: int) -> tuple[int, str, str, dict[str, Any]]:
    """保存助手消息；首次失败时另起线程事务把占位行收敛为 error。

    返回 ``(message_id, persist_error, final_status, effective_meta)``。补偿失败
    不会伪装成成功：persist_error 同时记录首次和补偿失败，message_id 可能为 0，
    由启动 reconciliation 在下次启动时收敛遗留 running 行。
    """
    try:
        msg_id = await persist_assistant_message(
            cid=cid, display=display, reason=reason, tokens=tokens,
            meta=meta, files=files, message_id=message_id)
        return int(msg_id or 0), "", str(meta.get("status") or "ok"), meta
    except Exception as exc:
        persist_error = f"助手消息保存失败：{str(exc)[:160]}"
        log.exception("助手消息持久化失败：conversation_id=%s status=%s",
                      cid, meta.get("status"))
        compensate_meta = {
            **meta,
            "status": "error",
            "stopped": False,
            "error": persist_error,
            "persist_error": persist_error,
        }
        comp_id = 0
        comp_error = ""
        # SQLite 短暂 BUSY/LOCKED 往往几秒内恢复。用短退避重试补偿，
        # 但绝不把“没写进去”包装成成功；三次都失败就明确返回 persist_error。
        for attempt, delay in enumerate((0.0, 0.2, 0.5), start=1):
            if delay:
                await asyncio.sleep(delay)
            try:
                comp_id = await snapshot_assistant_message(
                    cid=cid, display=display, reason=reason, tokens=tokens,
                    meta=compensate_meta, message_id=message_id, files=files)
                if comp_id:
                    break
                comp_error = "补偿事务没有返回可用的消息 ID"
            except Exception as exc2:
                comp_error = str(exc2)[:160]
                log.exception("助手消息终态补偿失败（第 %s/3 次）：conversation_id=%s message_id=%s",
                              attempt, cid, message_id)
        if not comp_id:
            persist_error += f"；终态补偿写入失败（3 次）：{comp_error}"
        return int(comp_id or 0), persist_error, "error", compensate_meta


async def persist_with_terminal_compensation(*, cid: int, display: str, reason: str,
                                             tokens: int, meta: dict[str, Any],
                                             files: list[dict[str, Any]],
                                             message_id: int) -> tuple[int, str, str, dict[str, Any]]:
    """持久化/补偿必须完整跑完，客户端断开的取消不能跳过失败收敛。"""
    with anyio.CancelScope(shield=True):
        return await _persist_with_terminal_compensation(
            cid=cid, display=display, reason=reason, tokens=tokens,
            meta=meta, files=files, message_id=message_id)


async def stream_chat(body: Any, request: Request, user: dict) -> StreamingResponse:
    if not (body.message or "").strip():
        raise HTTPException(400, "消息不能为空")
    if len(body.attachments) > 5:
        raise HTTPException(400, "一条消息最多带 5 个附件")
    ok, reason = await quota.check(user)
    if not ok:
        raise APIError(429, reason, QUOTA_EXCEEDED)
    lease = await run_guard.get_run_registry().acquire(
        user_id=int(user["id"]), conversation_id=body.conversation_id,
        client_request_id=body.client_request_id)
    if lease is None:
        raise HTTPException(409, "同一会话已有生成任务正在运行，请等待完成或先停止当前回答")
    try:
        return await _stream_chat_impl(body, request, user, lease)
    except BaseException:
        with anyio.CancelScope(shield=True):
            await lease.release()
        raise


async def _stream_chat_impl(body: Any, request: Request, user: dict,
                            lease: run_guard.RunLease) -> StreamingResponse:
    cfg = load_config()
    body.model = (body.model or "").strip() or None
    # 「自动 · 按任务」是用户显式选的：只有他把选择器切到这个选项，才允许按任务换模型
    auto_mode = model_fit.wants_auto(body.model)
    if auto_mode:
        body.model = None
    agent: dict[str, Any] | None = None
    if body.agent_id:
        agent = await collab.agent_for_chat(int(body.agent_id), user)
        if not agent:
            raise HTTPException(404, "智能体不存在或无权使用")
        if agent.get("model"):
            body.model = str(agent["model"]).strip() or body.model
            auto_mode = False  # 智能体自带模型，不再按任务挑
        if agent.get("system_prompt"):
            base = (body.system_prompt or cfg.get("system_prompt") or "").strip()
            body.system_prompt = (agent["system_prompt"].strip()
                                  + (("\n\n" + base) if base else ""))
    if body.model and not await access.can_use(user, body.model):
        allowed = (bool(cfg.get("assist_enabled")) and bool(cfg.get("assist_open_to_all"))
                   and await assist.is_assist_model(body.model))
        if not allowed:
            raise HTTPException(403, "该模型未对当前用户开放")
    if body.assist_reason and assist.sensitivity(body.message, cfg):
        raise HTTPException(403, "请求包含敏感信息，不能使用云端补强")
    if not body.model and not auto_mode:
        # 受限用户未指定模型时，自动落到名单里的第一个模型；管理员仍走默认路由
        first = await access.first_model(user)
        if first == "":
            raise HTTPException(403, "管理员尚未给该用户分配可用模型")
        if first:
            body.model = first
    fmt_pre = docgen.resolve_format(body.output_format, body.message)
    auto_info: dict[str, Any] | None = None
    if auto_mode:
        if body.vision:
            # 图片请求要能真看图的模型，不按任务随机挑
            fallback = await access.first_model(user)
            body.model = body.model or (fallback or None)
            auto_info = {"model": body.model or "", "task": "vision",
                         "reason": "图片请求沿用当前模型，自动模式不改视觉模型"}
        else:
            pick = await model_fit.auto_target(cfg, user, body.message, fmt_pre or "")
            if pick:
                body.model = pick["model"]
                auto_info = {"model": pick["model"], "task": pick["task"],
                             "reason": pick["reason"], "score": pick.get("score") or 0}
            else:
                fallback = await access.first_model(user)
                body.model = body.model or (fallback or None)
                auto_info = {"model": body.model or "", "task": "none",
                             "reason": "没有可自动挑选的候选，沿用默认模型"}
    # 视觉模型在会话里时不要再按“任务复杂”切到纯文本大模型，否则图片会被丢掉。
    if body.vision:
        model_switch = None
    else:
        model_switch = await model_fit.maybe_escalate(body, cfg, fmt_pre or "")
        if model_switch and await access.can_use(user, model_switch["to"]):
            body.model = model_switch["to"]
        else:
            model_switch = None
    guard = await moderation.guard_input(
        body.message, user=user, model=body.model or "", conversation_id=body.conversation_id)
    if guard["blocked"]:
        raise HTTPException(
            400, "输入内容包含敏感词：" + "、".join(guard["matches"][:6]))
    body.message = guard["text"]
    decision = await routing.resolve(body, cfg, user=user)
    if decision.get("disabled"):
        raise APIError(503, decision.get("reason") or "本地部署已关闭",
                       decision.get("code") or None)
    local_decision = decision
    assist_target = await assist.target(cfg) if cfg.get("assist_enabled") else None
    cloud_direct = bool(assist_target and decision.get("provider_id")
                        and int(decision.get("provider_id")) == int(assist_target["provider_id"]))
    if cloud_direct:
        why = assist.sensitivity(body.message, cfg)
        if why:
            raise HTTPException(403, "请求包含敏感信息，不能使用云端补强")
        if not await assist.budget_ok(user["id"], len(body.message), cfg):
            raise HTTPException(429, "今日云端补强额度已用完，请改用本地模型")
    assist_info: dict[str, Any] | None = None
    if assist_target and body.assist is not False:
        if decision.get("provider") == "local":
            if body.vision:
                assist_info = {"state": "local", "reason": "图片/视觉请求只在本地处理"}
            elif body.attachments and not bool(cfg.get("assist_allow_attachments")):
                assist_info = {"state": "local", "reason": "带附件的请求默认只在本地处理"}
            else:
                why = assist.sensitivity(body.message, cfg)
                if why:
                    assist_info = {"state": "local", "reason": why}
                elif body.assist_reason:
                    reason = body.assist_reason
                    if await assist.budget_ok(user["id"], len(body.message), cfg):
                        decision = assist.decision(assist_target, reason)
                        assist_info = {"state": "assist", "reason": reason,
                                       "provider": assist_target["provider"],
                                       "model": assist_target["model"]}
                else:
                    threshold = int(cfg.get("assist_auto_threshold") or 0)
                    score = assist.complexity(body.message, fmt_pre or "", len(body.attachments))
                    if threshold > 0 and score >= threshold:
                        if await assist.budget_ok(user["id"], len(body.message), cfg):
                            reason = f"复杂任务（难度 {score}）自动使用云端补强"
                            decision = assist.decision(assist_target, reason)
                            assist_info = {"state": "assist", "reason": reason,
                                           "provider": assist_target["provider"],
                                           "model": assist_target["model"]}
                        else:
                            assist_info = {"state": "local", "reason": "今日云端补强额度已用完"}
    use_agent = bool(cfg.get("agent_mode_enabled", True)) and (
        body.agent_mode if body.agent_mode is not None else True)
    if decision.get("pool_id"):
        use_agent = False
    ctx = pipeline.new_ctx(user, body, cfg)
    await pipeline.run("before_render", ctx)
    now = time.time()

    if body.conversation_id:
        conv = await fetch_one("SELECT * FROM conversations WHERE id=? AND user_id=?",
                               (body.conversation_id, user["id"]))
        if not conv:
            raise HTTPException(404, "会话不存在")
        cid = conv["id"]
    else:
        cid = await execute(
            "INSERT INTO conversations(user_id,title,model,system_prompt,agent_id,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (user["id"], body.message.strip().replace("\n", " ")[:30] or "新对话",
             body.model or "", body.system_prompt, agent["id"] if agent else None, now, now))

    att_rows: list[dict[str, Any]] = []
    skill = None
    if body.regenerate:
        last = await fetch_one(
            "SELECT id,role FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT 1", (cid,))
        if last and last["role"] == "assistant":
            await execute("DELETE FROM messages WHERE id=?", (last["id"],))
    elif body.cont:
        # 续写：沿用上一条回答，不写新的用户消息，也不重复带附件/技能/联网等上下文
        last = await fetch_one(
            "SELECT id,role FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT 1", (cid,))
        if not last or last["role"] != "assistant":
            raise HTTPException(400, "当前没有可续写的回答")
    else:
        att_rows = await attachments.load_many(user["id"], body.attachments)
        if body.attachments and not att_rows:
            raise HTTPException(400, "附件不存在或已删除")
        skill = skills.get(body.skill)
        if body.skill and not skill:
            raise HTTPException(400, "技能不存在")
        user_meta = {}
        if att_rows:
            user_meta["attachments"] = [attachments.public(r) for r in att_rows]
        if skill:
            user_meta["skill"] = {"id": skill["id"], "name": skill["name"]}
        if body.web:
            user_meta["web"] = True
        if agent:
            user_meta["agent"] = {"id": agent["id"], "name": agent["name"], "avatar": agent["avatar"]}
        fmt = docgen.resolve_format(body.output_format, body.message)
        if fmt:
            user_meta["output_format"] = fmt
        await execute(
            "INSERT INTO messages(conversation_id,role,content,tokens,meta,created_at) VALUES(?,?,?,?,?,?)",
            (cid, "user", body.message, _tokens(body.message),
             json.dumps(user_meta, ensure_ascii=False) if user_meta else None, now))
    await execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, cid))

    semi_state: dict[str, Any] = {"result": None}

    async def ensure_semi() -> dict[str, Any] | None:
        """通用助手的不依赖 Function Calling 兜底材料，只跑一次并复用。"""
        if semi_state["result"] is not None:
            return semi_state["result"]
        if not cfg.get("agent_semi_enabled", True):
            return None
        try:
            semi_state["result"] = await agent_semi.run(
                body.message, user=user, cfg=cfg, body=body,
                attachments=[] if body.regenerate else att_rows)
        except Exception as exc:  # 编排失败就退回原来的检索路径，不能挡住对话
            log.warning("半自主检索编排失败，回退默认检索：%s", exc)
            semi_state["result"] = None
        return semi_state["result"]

    agent_ctx: dict[str, Any] = {
        "user": user, "cfg": cfg, "body": body,
        "attachments": att_rows, "extra": {}, "trace_id": ctx.get("trace_id", ""),
    }
    # 通用助手才加载自定义 HTTP 工具，普通对话不去查这张表
    if use_agent and cfg.get("agent_custom_tools", True):
        try:
            agent_ctx["custom_tools"] = await custom_tools.list_rows(
                only_enabled=True, role=str(user.get("role") or "user"))
        except Exception as exc:
            log.warning("读取自定义工具失败，本轮按内置工具处理：%s", exc)
            agent_ctx["custom_tools"] = []
    agent_tools: list[dict[str, Any]] = []
    candidate_agent = use_agent
    # 0.5B/1.5B 这类轻量模型工具调用很不稳定：它可能误调 read_attachments，
    # 拿到“没有附件”后就忽略已经检索到的网页材料。通用助手直接走半自主固定
    # 顺序，把联网/资料库结果作为系统材料注入，回答才不会被工具空转带偏。
    if candidate_agent and model_fit.is_light(str(body.model or decision.get("model") or "")):
        candidate_agent = False
        agent_tools = []
    if candidate_agent:
        if cfg.get("agent_mcp_tools", True):
            try:
                agent_ctx["mcp_tools"] = await asyncio.wait_for(
                    mcp_client.tool_defs(str(user.get("role") or "user")), timeout=12)
            except Exception as exc:
                log.warning("读取 MCP 工具失败，本轮跳过：%s", exc)
                agent_ctx["mcp_tools"] = []
        agent_tools = agent_runtime.build_tools(agent_ctx)
        if not agent_tools:
            candidate_agent = False

    semi_result = await ensure_semi()
    if candidate_agent:
        # 工具闭环路径保留兜底来源/轨迹用于控制台记录。强模型可以把半自主材料
        # 直接并入提示，首轮流式生成；模型调用工具时材料仍可用。
        context_semi: dict[str, Any] | None = semi_result if semi_result else {
            "handles_kb": True, "handles_web": True}
    else:
        context_semi = semi_result

    msgs, max_tokens, extra = await _build_context(
        user, body, cfg, att_rows if not body.regenerate else None,
        skill if not body.regenerate else skills.get(body.skill), context_semi)
    agent_ctx["extra"] = extra

    if candidate_agent:
        agent_rules = prompts.get(
            "function.agent_rules",
            "你现在处于只读工具模式。必要时可以调用系统提供的检索工具；工具结果不足时明确说明，不要编造。")
        if msgs and msgs[0].get("role") == "system":
            msgs[0]["content"] = (str(msgs[0].get("content") or "") + "\n\n" + agent_rules).strip()
        else:
            msgs.insert(0, {"role": "system", "content": agent_rules})
        use_agent = True
        extra["agent_mode"] = True
        extra["agent_tools"] = [t["function"]["name"] for t in agent_tools]
    else:
        use_agent = False
        if semi_result:
            extra["agent_tools"] = [s["tool"] for s in (semi_result.get("steps") or [])]
    if semi_result and not extra.get("agent_plan"):
        extra["agent_plan"] = "semi"
    ctx["decision"] = decision
    # 预升级会改掉 decision 的目标，同步写回 ctx，避免后续钩子仍拿本地 base/model。
    ctx["base"] = decision.get("base") or ""
    ctx["key"] = decision.get("key") or ""
    ctx["model"] = decision.get("model") or ""
    if model_switch:
        extra["model_switch"] = model_switch
    model_name = decision["model"]
    params = {
        "temperature": body.temperature if body.temperature is not None else 0.7,
        "max_tokens": max_tokens,
    }
    prompt_text = "\n".join(_content_text(m) for m in msgs)[:12000]
    # 当前消息已在入口拦过；这里再扫一遍会话历史与系统提示，避免旧消息里的证件号被带去云端。
    if (decision.get("strategy") == "assist" or cloud_direct) and assist_target:
        full_prompt = "\n".join(_content_text(m) for m in msgs)
        why_full = assist.sensitivity(full_prompt, cfg)
        if why_full:
            if cloud_direct:
                raise HTTPException(403, "会话历史包含敏感信息，不能使用云端补强")
            decision = local_decision
            model_name = decision["model"]
            ctx["decision"] = decision
            ctx["base"] = decision.get("base") or ""
            ctx["key"] = decision.get("key") or ""
            ctx["model"] = decision.get("model") or ""
            assist_info = {"state": "local", "reason": "会话历史包含敏感信息，仅本地处理"}
    ctx["prompt"] = prompt_text
    ctx["prompt_hash"] = pipeline.prompt_hash(model_name, prompt_text, params)
    await pipeline.run("before_call", ctx)
    # 钩子可以改写最终调用目标（缓存命中、灰度换模型等），也可以改写提示词
    new_prompt = str(ctx.get("prompt") or prompt_text)
    base = str(ctx.get("base") or decision["base"]).rstrip("/")
    key = str(ctx.get("key") or decision["key"])
    model_name = str(ctx.get("model") or model_name)
    if new_prompt != prompt_text:
        # 插件改了提示词才重算哈希，未改时保持原值，事件里能看出是同一提示词
        prompt_text = new_prompt
        ctx["prompt_hash"] = pipeline.prompt_hash(model_name, prompt_text, params)
    if use_agent and not base:
        use_agent = False
        agent_tools = []
    is_pool = bool(decision.get("pool_id")) and not ctx.get("base")
    pool_candidates: list[dict] = []
    pool_info: dict | None = None
    if is_pool:
        pool_info, pool_candidates = await cluster.candidates(str(decision.get("pool") or ""))
        if not pool_candidates:
            raise HTTPException(503, "模型池还没有可用节点")

    payload = {
        "model": model_name,
        "messages": msgs,
        "stream": True,
        **params,
    }
    smart_fallbacks = await routing.materialize_fallbacks(decision, cfg)
    upstream_started = time.monotonic()
    retrieve_ms = int((upstream_started - ctx["t0"]) * 1000)
    mod_cfg = moderation.settings()
    mod_words = await moderation.active_words() if mod_cfg["enabled"] else []
    output_filter = moderation.StreamFilter(
        action=mod_cfg["output_action"] if mod_cfg["enabled"] else "warn",
        words=mod_words, replacement=mod_cfg["replace_with"], min_chars=mod_cfg["min_chars"])
    reason_filter = moderation.StreamFilter(
        action=mod_cfg["output_action"] if mod_cfg["enabled"] else "warn",
        words=mod_words, replacement=mod_cfg["replace_with"], min_chars=mod_cfg["min_chars"])

    async def event_stream() -> AsyncIterator[bytes]:
        nonlocal assist_info, decision, model_name
        content_buf: list[str] = []
        reason_buf: list[str] = []
        err = ""
        msg_id = 0
        running_msg_id = 0
        ttft_ms = 0
        usage: dict = {}
        first_token = True
        status = "ok"
        mod_blocked = False
        admission_token = None
        agent_result: dict[str, Any] | None = None
        agent_trace: list[dict[str, Any]] = []
        last_checkpoint = 0.0
        finish_reason = ""
        saw_done = False
        stream_complete = False
        truncated = False
        error_code = ""
        stream_end = ""
        # 只有“连接层抛异常”才算传输失败；空正文、内容过滤这类内容级判定
        # 仍然属于“流正常结束但没有可用结果”，不能被标成服务端错误。
        transport_failed = False
        # 一次运行的可观测事实：收尾时写一行脱敏日志，并随 meta 落库，
        # 下次再出现“服务端错误”能直接看出是哪条路径、哪个阶段、什么异常类。
        diag = stream_diagnostics.StreamDiag(
            trace_id=str(ctx.get("trace_id") or ""),
            conversation_id=int(cid or 0),
            run=str(getattr(body, "client_request_id", "") or "")[:40],
            path="agent" if use_agent else ("pool" if is_pool else "direct"))
        retryable = True
        # 每次运行必须留下恰好一条终态日志：正常收尾在 _finalize_stream_core 里写，
        # 客户端断开/请求取消时走不到那里，由 finally 兜底补一条（T8 的 B-06）。
        final_logged = False

        # 客户端断开时，如果上游一直不吐字节，逐行检查就永远等不到机会：
        # 上游 socket 会挂在 CLOSE-WAIT 上直到空闲超时（T8 的 B-05），
        # 这次 run 也没有终态日志（T8 的 B-06）。用一个独立看门狗定时看
        # 客户端是否还在，不在就取消本生成器，走 stopped 收尾。
        stream_task = asyncio.current_task()
        watchdog = asyncio.create_task(_cancel_when_client_gone(request, stream_task))

        async def checkpoint_assistant() -> None:
            """生成中把已收到的正文写进 running 占位行，刷新后能看到部分内容。"""
            nonlocal last_checkpoint
            # 有真实输出就说明运行仍活着：顺手续期单飞租约，长回答不会被 TTL 误回收。
            lease.touch()
            if not running_msg_id:
                return
            if time.monotonic() - last_checkpoint < 2.0:
                return
            if not content_buf and not reason_buf:
                return
            last_checkpoint = time.monotonic()
            try:
                await execute(
                    "UPDATE messages SET content=?, reasoning=?, meta=? "
                    "WHERE id=? AND conversation_id=?",
                    ("".join(content_buf), "".join(reason_buf),
                     json.dumps({"status": "running", "model": model_name,
                                 "agent_mode": bool(use_agent),
                                 "ttft_ms": ttft_ms}, ensure_ascii=False),
                     running_msg_id, cid))
            except Exception:
                log.exception("流式检查点保存失败：conversation_id=%s message_id=%s",
                              cid, running_msg_id)

        async def upstream_lines():
            nonlocal model_name, decision
            if use_agent:
                return
            if not is_pool:
                targets = [{
                    "provider": decision.get("provider"), "provider_id": decision.get("provider_id"),
                    "base": base, "key": key, "model": model_name,
                    "price_in": decision.get("price_in") or 0,
                    "price_out": decision.get("price_out") or 0,
                }]
                for item in smart_fallbacks:
                    if item.get("model") and item.get("base"):
                        targets.append(item)
                errors: list[str] = []
                failed_excs: list[BaseException] = []
                diag.candidates = max(diag.candidates, len(targets))
                timeout = httpx.Timeout(connect=10, read=_stream_idle_seconds(), write=10, pool=10)
                for idx, target in enumerate(targets):
                    tbase = str(target.get("base") or "").rstrip("/")
                    if not tbase:
                        errors.append(f"{target.get('provider') or '上游'} 未配置地址")
                        continue
                    tkey = str(target.get("key") or "")
                    tmodel = str(target.get("model") or model_name)
                    who = f"{target.get('provider') or '上游'} {tmodel}"
                    visible = False
                    rate_hits = 0
                    move_on = False
                    while True:
                        try:
                            headers = upstream.json_headers(tkey)
                            async with httpx.AsyncClient(timeout=timeout) as client:
                                async with client.stream(
                                        "POST", f"{tbase}/chat/completions",
                                        json={**payload, "model": tmodel},
                                        headers=headers) as r:
                                    if r.status_code != 200:
                                        detail = (await r.aread()).decode("utf-8", "replace")[:300]
                                        diag.note(stream_diagnostics.STAGE_UPSTREAM_STATUS,
                                                  upstream_status=r.status_code,
                                                  detail=detail[:120])
                                        # 429 是上游限流（免费模型尤其常见）。同一个模型原地等一会儿再试，
                                        # 不换模型：用户选的就是它，不能在我们这儿被悄悄改掉。
                                        if (upstream.is_rate_limited(r.status_code, detail)
                                                and not visible
                                                and rate_hits < len(upstream.RATE_LIMIT_WAITS)):
                                            await asyncio.sleep(
                                                upstream.RATE_LIMIT_WAITS[rate_hits])
                                            rate_hits += 1
                                            continue
                                        if upstream.is_rate_limited(r.status_code, detail):
                                            errors.append(upstream.rate_limit_message(who, rate_hits))
                                            move_on = True
                                            break
                                        if idx < len(targets) - 1:
                                            errors.append(f"{who} HTTP {r.status_code}")
                                            move_on = True
                                            break
                                        # 最后一个候选也非 200：按状态码分类。
                                        # 4xx（鉴权/模型不存在）重试无用，必须给能区分的码，
                                        # 不能统一变成“服务端错误 · 可重试”。
                                        raise stream_errors.StreamInterrupt(
                                            f"上游 {who}",
                                            code=stream_errors.upstream_http_code(r.status_code),
                                            detail=_upstream_error(r.status_code, detail, tmodel))
                                    if idx > 0:
                                        old_model = model_name
                                        model_name = tmodel
                                        decision.update({
                                            "provider": target.get("provider"),
                                            "provider_id": target.get("provider_id"),
                                            "base": tbase,
                                            "model": tmodel,
                                            "price_in": float(target.get("price_in") or 0),
                                            "price_out": float(target.get("price_out") or 0),
                                        })
                                        smart = decision.setdefault("smart", {})
                                        smart["switched"] = True
                                        smart["fallback_from"] = old_model
                                        smart["fallback_used"] = tmodel
                                        yield ("data: " + json.dumps({
                                            "type": "route_switch", "from": old_model,
                                            "to": tmodel, "provider": target.get("provider"),
                                            "reason": "主模型首包失败，已自动切换备用模型",
                                        }, ensure_ascii=False))
                                    async for line in r.aiter_lines():
                                        if upstream.sse_has_visible_output(line):
                                            visible = True
                                            diag.visible = True
                                            diag.stage = stream_diagnostics.STAGE_STREAMING
                                        yield line
                            return
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:
                            diag.note(stream_diagnostics.STAGE_UPSTREAM_CONNECT, exc=exc)
                            if visible:
                                raise stream_errors.StreamInterrupt(f"上游 {who}", exc)
                            failed_excs.append(exc)
                            if isinstance(exc, httpx.TimeoutException):
                                errors.append(_idle_timeout_error(who))
                            else:
                                # 异常文本里常带上游地址与查询串，落进会展示给用户的
                                # 聚合消息前必须先脱敏，否则 http://host:port 会漏出去。
                                errors.append(f"{who}：{stream_errors.safe_error_detail(exc, 120)}")
                            move_on = True
                            break
                    if move_on:
                        continue
                if errors:
                    raise candidate_failure("所有候选模型都失败", errors, failed_excs)
                return

            attempts = pool_candidates[:max(
                1, min(len(pool_candidates), 1 + int((pool_info or {}).get("retries") or 0)))]
            errors: list[str] = []
            failed_excs: list[BaseException] = []
            failed_status: list[int] = []
            cooled: list[str] = []
            diag.candidates = max(diag.candidates, len(attempts))
            for candidate in attempts:
                if await _request_gone(request):
                    raise asyncio.CancelledError()
                cluster.begin(candidate["node_id"])
                visible = False
                try:
                    node_payload = {**payload, "model": candidate["model"]}
                    timeout = httpx.Timeout(connect=10, read=_stream_idle_seconds(), write=10, pool=10)
                    async with httpx.AsyncClient(timeout=timeout) as client:
                        async with client.stream(
                                "POST", f"{candidate['base']}/chat/completions", json=node_payload,
                                headers=(_node_headers(candidate))) as r:
                            if r.status_code != 200:
                                detail = (await r.aread()).decode("utf-8", "replace")[:300]
                                diag.note(stream_diagnostics.STAGE_UPSTREAM_STATUS,
                                          upstream_status=r.status_code, detail=detail[:120])
                                if r.status_code >= 500:
                                    await cluster.record_failure(candidate["node_id"], detail)
                                if r.status_code == 429 or r.status_code >= 500:
                                    errors.append(f"{candidate['node_name']} HTTP {r.status_code}")
                                    failed_status.append(int(r.status_code))
                                    continue
                                raise stream_errors.StreamInterrupt(
                                    f"上游 {candidate['node_name']}",
                                    code=stream_errors.upstream_http_code(r.status_code),
                                    detail=f"上游 {candidate['node_name']} 返回 {r.status_code}: {detail[:200]}")
                            async for line in r.aiter_lines():
                                if upstream.sse_has_visible_output(line):
                                    visible = True
                                    diag.visible = True
                                    diag.stage = stream_diagnostics.STAGE_STREAMING
                                yield line
                    await cluster.record_success(candidate["node_id"], 0)
                    decision["node"] = candidate["node_name"]
                    decision["remote_model"] = candidate["model"]
                    return
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    hung = isinstance(exc, httpx.TimeoutException)
                    diag.note(stream_diagnostics.STAGE_UPSTREAM_CONNECT, exc=exc)
                    if visible:
                        await cluster.record_failure(candidate["node_id"], str(exc), timeout=hung)
                        raise stream_errors.StreamInterrupt(
                            f"上游 {candidate['node_name']}", exc)
                    # 卡死的节点起步冷却 5 分钟：别让下一条消息又等满 180 秒。
                    await cluster.record_failure(candidate["node_id"], str(exc), timeout=hung)
                    failed_excs.append(exc)
                    if hung:
                        errors.append(_idle_timeout_error(candidate["node_name"]))
                        cooled.append(candidate["node_name"])
                    else:
                        errors.append(f"{candidate['node_name']}："
                                      f"{stream_errors.safe_error_detail(exc, 120)}")
                    continue
                finally:
                    cluster.end(candidate["node_id"])
            note = (f"（{'、'.join(cooled)} 已暂时摘除，冷却期内不会再派活）" if cooled else "")
            # 池路径以前直接把「所有节点都失败」抛成裸 RuntimeError，底层是超时还是
            # 断网全丢了，前端只能显示“服务端错误”。这里与直连路径同一口径带上码。
            raise candidate_failure("所有节点都失败", errors, failed_excs, failed_status, note)

        # 全局并发上限 + 单账号限流：拿不到名额直接在流里返回错误事件，不占用模型。
        admission_token = None
        try:
            admission_token = await admission.get_admission().enter(str(user["id"]))
        except admission.AdmissionRejected as e:
            with anyio.CancelScope(shield=True):
                await lease.release()
            diag.note(stream_diagnostics.STAGE_ADMISSION, detail=e.message)
            diag.set_stage(stream_diagnostics.STAGE_ADMISSION)
            diag.finish(status="error", stream_end=STREAM_END_SERVER_ERROR,
                        code="admission_limited", retryable=True)
            stream_diagnostics.log_stream_end(log, diag)
            yield f"data: {json.dumps({'type':'error','message':e.message,'code':'admission_limited'}, ensure_ascii=False)}\n\n".encode()
            # 与其它早退路径同一个口径：error 之后必须跟 done，
            # 否则浏览器只能等连接关闭，无法区分“服务端已收尾”和“链路断了”。
            yield f"data: {json.dumps({'type':'done','message_id':0,'status':'error','stopped':False,'error':e.message,'error_code':'admission_limited','retryable':True,'chars':0,'finish_reason':'','truncated':False,'stream_complete':False,'stream_end':STREAM_END_SERVER_ERROR}, ensure_ascii=False)}\n\n".encode()
            return
        except Exception as e:
            # 准入实现出现非预期异常时同样不能把租约挂在内存里。
            with anyio.CancelScope(shield=True):
                await lease.release()
            message = f"获取生成名额失败：{str(e)[:160]}"
            log.exception("获取生成名额异常：conversation_id=%s", cid)
            diag.note(stream_diagnostics.STAGE_ADMISSION, exc=e)
            diag.set_stage(stream_diagnostics.STAGE_ADMISSION)
            diag.finish(status="error", stream_end=STREAM_END_SERVER_ERROR,
                        code="admission_failed", retryable=True)
            stream_diagnostics.log_stream_end(log, diag)
            yield f"data: {json.dumps({'type':'error','message':message,'code':'admission_failed'}, ensure_ascii=False)}\n\n".encode()
            yield f"data: {json.dumps({'type':'done','message_id':0,'status':'error','stopped':False,'error':message,'error_code':'admission_failed','retryable':True,'chars':0,'finish_reason':'','truncated':False,'stream_complete':False,'stream_end':STREAM_END_SERVER_ERROR}, ensure_ascii=False)}\n\n".encode()
            return

        # 从这里开始名额和模型占用已经属于本次运行：所有退出路径都必须归还。
        usage_model = ""
        usage_begun = False
        resources_released = False
        running_row_box: dict[str, int] = {"id": 0}

        async def release_run_resources_once() -> None:
            nonlocal resources_released
            if resources_released:
                return
            resources_released = True
            with anyio.CancelScope(shield=True):
                if admission_token is not None:
                    try:
                        await admission_token.release()
                    except Exception:
                        log.exception("释放并发名额失败：conversation_id=%s", cid)
                if usage_begun and usage_model:
                    try:
                        model_usage.end(usage_model, str(user.get("username") or ""))
                    except Exception:
                        log.exception("释放本地模型占用失败：model=%s", usage_model)
                try:
                    await lease.release()
                except Exception:
                    log.exception("释放运行租约失败：conversation_id=%s", cid)

        # 本地 llama.cpp 是全局单模型：这里登记占用，切换模型前会检查。
        if decision.get("provider") == "local" and not is_pool:
            usage_model = str(getattr(llama.server, "model_key", "") or model_name)
            model_usage.begin(usage_model, str(user.get("username") or ""))
            usage_begun = True

        def _insert_running_message(conn) -> int:
            cur = conn.execute(
                "INSERT INTO messages(conversation_id,role,content,reasoning,tokens,meta,created_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (cid, "assistant", "", "", 0,
                 json.dumps({"status": "running", "model": model_name,
                             "agent_mode": bool(use_agent)}, ensure_ascii=False), time.time()))
            row_id = int(cur.lastrowid or 0)
            # 线程里先记住 ID：即使协程在 await 返回前被取消，收尾仍能更新这一行。
            running_row_box["id"] = row_id
            return row_id

        try:
            insert_task = asyncio.create_task(
                asyncio.to_thread(run_write_transaction_sync, _insert_running_message))
            try:
                running_msg_id = await asyncio.shield(insert_task)
            except asyncio.CancelledError:
                # 等待被取消不代表线程没提交；等线程拿到结果后再进入 stopped 收尾。
                with anyio.CancelScope(shield=True):
                    try:
                        await insert_task
                    except BaseException:
                        pass
                raise
            running_row_box["id"] = running_msg_id
        except BaseException as exc:
            if isinstance(exc, asyncio.CancelledError):
                status = "stopped"
                err = "stopped"
            else:
                status = "error"
                err = f"创建回答占位行失败：{str(exc)[:200]}"
            log.exception("运行初始化失败：conversation_id=%s", cid)
            if running_row_box["id"]:
                snap_meta = {
                    "model": model_name,
                    "stopped": status == "stopped",
                    "status": status,
                    "error": err,
                    "trace_id": ctx["trace_id"],
                    "provider": decision["provider"],
                    "agent_mode": bool(use_agent),
                    "agent_plan": extra.get("agent_plan") or None,
                    "tokens_in": 0,
                    "tokens_out": 0,
                }
                with anyio.CancelScope(shield=True):
                    try:
                        await persist_assistant_message(
                            cid=cid, display="", reason="", tokens=0,
                            meta=snap_meta, files=[], message_id=running_row_box["id"])
                    except Exception:
                        log.exception("运行初始化失败时收敛占位行失败：conversation_id=%s message_id=%s",
                                      cid, running_row_box["id"])
            await release_run_resources_once()
            if not isinstance(exc, asyncio.CancelledError):
                diag.note("", exc=exc)
                diag.finish(status="error", stream_end=STREAM_END_SERVER_ERROR,
                            code="run_init_failed", retryable=True)
                diag.elapsed_ms = int((time.monotonic() - upstream_started) * 1000)
                stream_diagnostics.log_stream_end(log, diag)
                yield f"data: {json.dumps({'type':'error','message':err,'code':'run_init_failed'}, ensure_ascii=False)}\n\n".encode()
                yield f"data: {json.dumps({'type':'done','message_id':running_row_box['id'],'status':'error','stopped':False,'error':err,'error_code':'run_init_failed','retryable':True,'chars':0,'finish_reason':'','truncated':False,'stream_complete':False,'stream_end':STREAM_END_SERVER_ERROR}, ensure_ascii=False)}\n\n".encode()
            return

        try:
            yield f"data: {json.dumps({'type':'meta','conversation_id':cid,'kb':extra.get('kb',[]),'web':extra.get('web') or None,'memory':extra.get('memory') or None,'model':model_name,'provider':decision['provider'],'trace_id':ctx['trace_id'],'route':decision['strategy'],'file_mode':bool(extra.get('file_mode')),'output_format':extra.get('output_format') or None,'model_switch':extra.get('model_switch') or None,'auto':auto_info,'agent_mode':bool(use_agent),'agent_plan':extra.get('agent_plan') or None,'agent_tools':extra.get('agent_tools') or [],'assist':assist_info}, ensure_ascii=False)}\n\n".encode()
            if extra.get("web_fallback"):
                note = "原文档链接需要登录，无法直接读取；以下是按文档标题检索到的公开资料概要，并非原文档内容。\n\n"
                content_buf.append(note)
                yield f"data: {json.dumps({'type':'delta','text':note}, ensure_ascii=False)}\n\n".encode()
            if semi_state["result"] and not use_agent:
                # 非工具闭环路径：半自主来源在回答前先算完，这里把每一步摊给前端看
                agent_trace = semi_state["result"].get("steps") or []
                for action in agent_trace:
                    yield f"data: {json.dumps({'type':'agent_action','action':action}, ensure_ascii=False)}\n\n".encode()
            if use_agent:
                agent_queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
                streamed_content = False
                streamed_reason = False

                async def on_agent_delta(kind: str, text: str) -> None:
                    nonlocal first_token, ttft_ms, mod_blocked, err, status
                    nonlocal streamed_content, streamed_reason
                    if mod_blocked or not text:
                        return
                    if kind == "reasoning":
                        safe_rc = reason_filter.feed(text)
                        if reason_filter.blocked:
                            mod_blocked = True
                            err = "回复触发内容安全策略，已拦截"
                            status = "moderation_blocked"
                            await agent_queue.put(("error", err))
                            return
                        if safe_rc:
                            streamed_reason = True
                            await agent_queue.put(("reasoning", safe_rc))
                    elif kind == "content":
                        safe_c = output_filter.feed(text)
                        if output_filter.blocked:
                            mod_blocked = True
                            err = "回复触发内容安全策略，已拦截"
                            status = "moderation_blocked"
                            await agent_queue.put(("error", err))
                            return
                        if safe_c:
                            streamed_content = True
                            await agent_queue.put(("delta", safe_c))

                agent_task = asyncio.create_task(agent_runtime.run_agent(
                    messages=msgs, tools=agent_tools, base=base, key=key,
                    model=model_name, params=params, ctx=agent_ctx,
                    fallback=ensure_semi, fallback_in_context=True,
                    on_delta=on_agent_delta))
                try:
                    while True:
                        if agent_task.done() and agent_queue.empty():
                            break
                        try:
                            kind, text = await asyncio.wait_for(agent_queue.get(), timeout=0.05)
                        except asyncio.TimeoutError:
                            continue
                        if kind == "error":
                            yield f"data: {json.dumps({'type':'error','message':text,'code':'content_blocked'}, ensure_ascii=False)}\n\n".encode()
                        elif kind == "reasoning":
                            if first_token:
                                ttft_ms = int((time.monotonic() - upstream_started) * 1000)
                                first_token = False
                            reason_buf.append(text)
                            await checkpoint_assistant()
                            yield f"data: {json.dumps({'type':'reasoning','text':text}, ensure_ascii=False)}\n\n".encode()
                        elif kind == "delta":
                            if first_token:
                                ttft_ms = int((time.monotonic() - upstream_started) * 1000)
                                first_token = False
                            content_buf.append(text)
                            await checkpoint_assistant()
                            yield f"data: {json.dumps({'type':'delta','text':text}, ensure_ascii=False)}\n\n".encode()
                    agent_result = await agent_task
                finally:
                    if not agent_task.done():
                        agent_task.cancel()
                        try:
                            await agent_task
                        except BaseException:
                            pass
                fallback_result = agent_result.get("fallback")
                if fallback_result:
                    semi_state["result"] = fallback_result
                    s_meta = fallback_result.get("meta") or {}
                    if s_meta.get("kb"):
                        extra["kb"] = s_meta["kb"]
                    if s_meta.get("library"):
                        extra["library"] = s_meta["library"]
                    if s_meta.get("web"):
                        extra["web"] = s_meta["web"]
                baseline_steps = semi_state["result"].get("steps") or [] if semi_state["result"] else []
                tool_trace = agent_result.get("trace") or []
                if agent_result.get("used_tools"):
                    agent_trace = baseline_steps + tool_trace
                else:
                    agent_trace = tool_trace or baseline_steps
                extra["agent_plan"] = agent_result.get("plan") or "direct"
                extra["agent_trace"] = agent_trace
                usage = agent_result.get("usage") or {}
                finish_reason = str(agent_result.get("finish_reason") or "")
                stream_complete = bool(agent_result.get("stream_complete", True))
                for action in agent_trace:
                    yield f"data: {json.dumps({'type':'agent_action','action':action}, ensure_ascii=False)}\n\n".encode()
                agent_reason = str(agent_result.get("reasoning") or "")
                if agent_reason and not streamed_reason and not mod_blocked:
                    safe_rc = reason_filter.feed(agent_reason)
                    if reason_filter.blocked:
                        mod_blocked = True
                        err = "回复触发内容安全策略，已拦截"
                        status = "moderation_blocked"
                        yield f"data: {json.dumps({'type':'error','message':err,'code':'content_blocked'}, ensure_ascii=False)}\n\n".encode()
                    else:
                        if first_token:
                            ttft_ms = int((time.monotonic() - upstream_started) * 1000)
                            first_token = False
                        if safe_rc:
                            reason_buf.append(safe_rc)
                            yield f"data: {json.dumps({'type':'reasoning','text':safe_rc}, ensure_ascii=False)}\n\n".encode()
                agent_content = str(agent_result.get("content") or "")
                if agent_content and not streamed_content and not mod_blocked:
                    safe_c = output_filter.feed(agent_content)
                    if output_filter.blocked:
                        mod_blocked = True
                        err = "回复触发内容安全策略，已拦截"
                        status = "moderation_blocked"
                        yield f"data: {json.dumps({'type':'error','message':err,'code':'content_blocked'}, ensure_ascii=False)}\n\n".encode()
                    else:
                        if first_token:
                            ttft_ms = int((time.monotonic() - upstream_started) * 1000)
                            first_token = False
                        if safe_c:
                            content_buf.append(safe_c)
                            yield f"data: {json.dumps({'type':'delta','text':safe_c}, ensure_ascii=False)}\n\n".encode()
                if not mod_blocked:
                    safe_tail = output_filter.flush()
                    if safe_tail:
                        content_buf.append(safe_tail)
                        yield f"data: {json.dumps({'type':'delta','text':safe_tail}, ensure_ascii=False)}\n\n".encode()
                    safe_reason = reason_filter.flush()
                    if safe_reason:
                        reason_buf.append(safe_reason)
                        yield f"data: {json.dumps({'type':'reasoning','text':safe_reason}, ensure_ascii=False)}\n\n".encode()
            async for line in upstream_lines():
                if await _request_gone(request):
                    raise asyncio.CancelledError()
                if not line or not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    saw_done = True
                    # 重复的结束标记一律幂等：第二个 [DONE] 不会再改变终态。
                    break
                try:
                    obj = json.loads(data)
                except Exception:
                    continue
                if obj.get("type") == "route_switch":
                    yield f"data: {json.dumps(obj, ensure_ascii=False)}\n\n".encode()
                    continue
                if obj.get("usage"):
                    usage = obj["usage"]
                choice = (obj.get("choices") or [{}])[0]
                if choice and choice.get("finish_reason"):
                    finish_reason = str(choice.get("finish_reason") or "")
                delta = choice.get("delta") or {}
                rc = delta.get("reasoning_content") or ""
                if rc:
                    if first_token:
                        ttft_ms = int((time.monotonic() - upstream_started) * 1000)
                        first_token = False
                    safe_rc = reason_filter.feed(rc)
                    if reason_filter.blocked:
                        mod_blocked = True
                        err = "回复触发内容安全策略，已拦截"
                        status = "moderation_blocked"
                        yield f"data: {json.dumps({'type':'error','message':err,'code':'content_blocked'}, ensure_ascii=False)}\n\n".encode()
                        break
                    if safe_rc:
                        reason_buf.append(safe_rc)
                        await checkpoint_assistant()
                        yield f"data: {json.dumps({'type':'reasoning','text':safe_rc}, ensure_ascii=False)}\n\n".encode()
                c = delta.get("content") or ""
                if c:
                    if first_token:
                        ttft_ms = int((time.monotonic() - upstream_started) * 1000)
                        first_token = False
                    safe_c = output_filter.feed(c)
                    if output_filter.blocked:
                        mod_blocked = True
                        err = "回复触发内容安全策略，已拦截"
                        status = "moderation_blocked"
                        yield f"data: {json.dumps({'type':'error','message':err,'code':'content_blocked'}, ensure_ascii=False)}\n\n".encode()
                        break
                    if safe_c:
                        content_buf.append(safe_c)
                        await checkpoint_assistant()
                        yield f"data: {json.dumps({'type':'delta','text':safe_c}, ensure_ascii=False)}\n\n".encode()
            if not mod_blocked:
                # 上游正常结束后，把过滤器里为避免跨块漏检而保留的尾巴吐出来。
                safe_tail = output_filter.flush()
                if safe_tail:
                    content_buf.append(safe_tail)
                    yield f"data: {json.dumps({'type':'delta','text':safe_tail}, ensure_ascii=False)}\n\n".encode()
                safe_reason = reason_filter.flush()
                if safe_reason:
                    reason_buf.append(safe_reason)
                    yield f"data: {json.dumps({'type':'reasoning','text':safe_reason}, ensure_ascii=False)}\n\n".encode()
            # 正常走到流尾也必须做终态判定：只收到 [DONE]、只有 reasoning、
            # 缺 [DONE] 或 finish_reason=length/content_filter 都不能沿用 ok。
            if not use_agent:
                stream_complete = saw_done
            if status == "ok":
                status, terminal_error, truncated = resolve_terminal_state(
                    status=status, content="".join(content_buf),
                    reasoning="".join(reason_buf), finish_reason=finish_reason,
                    stream_complete=stream_complete)
                if terminal_error:
                    err = terminal_error
                    yield f"data: {json.dumps({'type':'error','message':err,'code':'terminal_error'}, ensure_ascii=False)}\n\n".encode()
            stream_end = stream_end_label(
                saw_done=saw_done or stream_complete, finish_reason=finish_reason,
                status=status, error_code=error_code,
                failed=transport_failed and status not in ("ok", "stopped"))
            diag.note(stream_diagnostics.STAGE_FINALIZE)
            diag.saw_done = bool(saw_done or stream_complete)
            diag.finish_reason = str(finish_reason or "")
            diag.finish(status=status, stream_end=stream_end, code=error_code)
            retryable = diag.retryable
        except asyncio.CancelledError:
            err = "stopped"
            status = "stopped"
            stream_end = STREAM_END_STOPPED
            diag.finish(status=status, stream_end=stream_end, code="", retryable=False)
            retryable = diag.retryable
        except Exception as e:
            err = str(e)[:500]
            status = "error"
            transport_failed = True
            # 记下异常类名与上游状态码：字符串里不带正文，便于事后按类名归因。
            diag.note("", exc=e)
            error_code = str(getattr(e, "code", "") or "")
            if not error_code and isinstance(e, (httpx.HTTPError, OSError)):
                # Agent 路径的流异常没有包一层 StreamInterrupt，这里补同样的分类与脱敏，
                # 保证两条路径的 done.error_code 与文案口径一致。
                error_code = stream_errors.classify_stream_failure(e)
                err = stream_errors.describe_interrupt("上游", e)
            fallback_reason = ""
            if (assist_target and not content_buf and not mod_blocked
                    and body.assist is not False):
                why = assist.sensitivity(
                    "\n".join(_content_text(m) for m in msgs), cfg)
                if why:
                    fallback_reason = why
                elif body.vision:
                    fallback_reason = "图片/视觉请求只在本地处理"
                elif body.attachments and not bool(cfg.get("assist_allow_attachments")):
                    fallback_reason = "带附件的请求默认只在本地处理"
                elif await assist.budget_ok(user["id"], len(prompt_text), cfg):
                    fallback_reason = "本地调用失败，云端补强"
                else:
                    fallback_reason = "今日云端补强额度已用完"
            if fallback_reason == "本地调用失败，云端补强":
                try:
                    res = await assist.complete(assist_target, msgs, params)
                    text = str(res.get("content") or "")
                    if text:
                        safe_c = output_filter.feed(text) + output_filter.flush()
                        if output_filter.blocked:
                            raise RuntimeError("云端补强结果触发内容安全策略")
                        assist_info = {"state": "fallback", "reason": fallback_reason,
                                       "provider": assist_target["provider"],
                                       "model": assist_target["model"]}
                        decision.update(assist.decision(assist_target, fallback_reason))
                        yield f"data: {json.dumps({'type':'assist',**assist_info}, ensure_ascii=False)}\n\n".encode()
                        content_buf.append(safe_c)
                        first_token = False
                        ttft_ms = int((time.monotonic() - upstream_started) * 1000)
                        usage = res.get("usage") or {}
                        status = "ok"
                        err = ""
                        error_code = ""
                        finish_reason = "stop"
                        stream_complete = True
                        ptok = int(usage.get("prompt_tokens") or 0) or len(prompt_text) // 2
                        ctok = int(usage.get("completion_tokens") or 0) or len(safe_c) // 2
                        await assist.log(
                            user_id=user["id"], provider=assist_target["provider"],
                            model=assist_target["model"], reason=fallback_reason,
                            conversation_id=cid, prompt_chars=len(prompt_text),
                            tokens_in=ptok, tokens_out=ctok,
                            latency_ms=int(res.get("latency_ms") or 0), task_id=body.task_id)
                        if safe_c:
                            yield f"data: {json.dumps({'type':'delta','text':safe_c}, ensure_ascii=False)}\n\n".encode()
                except Exception as e2:
                    status = "error"
                    err = f"{err}；云端补强失败：{str(e2)[:160]}"
            if fallback_reason and fallback_reason != "本地调用失败，云端补强" and "云端补强失败" not in err:
                err = f"{err}（{fallback_reason}）"
            yield f"data: {json.dumps({'type':'error','message':err,'code':error_code}, ensure_ascii=False)}\n\n".encode()
            if status == "ok":
                if not use_agent:
                    stream_complete = saw_done
                status, terminal_error, truncated = resolve_terminal_state(
                    status=status, content="".join(content_buf),
                    reasoning="".join(reason_buf), finish_reason=finish_reason,
                    stream_complete=stream_complete)
                if terminal_error:
                    err = terminal_error
                    error_code = error_code or "terminal_error"
            stream_end = stream_end_label(
                saw_done=saw_done or stream_complete, finish_reason=finish_reason,
                status=status, error_code=error_code,
                failed=transport_failed and status not in ("ok", "stopped"))
            diag.saw_done = bool(saw_done or stream_complete)
            diag.finish_reason = str(finish_reason or "")
            diag.finish(status=status, stream_end=stream_end, code=error_code)
            retryable = diag.retryable
        finally:
            watchdog.cancel()
            # 请求取消时收尾任务可能还没被调度就被 anyio 取消（刷新尤其常见）。
            # 先在当前栈里同步落一次快照，保证 running 占位行不会永久停在 running。
            # 客户端断开时正常收尾路径可能根本走不到，app.log 里就找不到这次 run 的
            # 终态；这里兜底补一条（与正常收尾互斥，保证每次运行恰好一条终态日志）。
            if not final_logged:
                log.warning("流未走正常收尾（客户端断开或请求取消）：conversation_id=%s "
                            "message_id=%s status=%s chars=%s finish_reason=%s",
                            cid, running_msg_id or 0, status or "-",
                            len("".join(content_buf)), finish_reason or "-")
            if running_msg_id and (status != "ok" or not content_buf):
                snap_full = "".join(content_buf)
                snap_reason = "".join(reason_buf)
                snap_tokens = (int(usage.get("prompt_tokens") or 0)
                               + int(usage.get("completion_tokens") or 0))
                if not snap_tokens:
                    snap_tokens = pipeline.estimate_tokens(snap_full + snap_reason)
                snap_meta = {"model": model_name,
                             "stopped": status in ("stopped", "ok"),
                             "status": "stopped" if status == "ok" else status,
                             "error": (err or None) if status != "ok" else "stopped",
                             "error_code": (error_code or None) if status != "ok" else None,
                             "trace_id": ctx["trace_id"],
                             "provider": decision["provider"],
                             "agent_mode": bool(use_agent),
                             "agent_plan": extra.get("agent_plan") or None,
                             "tokens_in": int(usage.get("prompt_tokens") or 0),
                             "tokens_out": int(usage.get("completion_tokens") or 0)}
                try:
                    await snapshot_assistant_message(
                        cid=cid, display=snap_full, reason=snap_reason,
                        tokens=snap_tokens, meta=snap_meta,
                        message_id=running_msg_id)
                except Exception:
                    log.exception("请求取消时的助手消息快照保存失败：conversation_id=%s", cid)

            async def _finalize_stream_core() -> bytes:
                """在独立任务里完成收尾；外层取消不会打断助手消息提交。"""
                nonlocal msg_id, final_logged
                full = "".join(content_buf)
                reason = "".join(reason_buf)
                display = full
                files: list[dict[str, Any]] = []
                file_error = ""
                file_fmt = extra.get("output_format") or ""
                if file_fmt and status == "ok" and not mod_blocked and len(full.strip()) >= 40:
                    try:
                        made = await docgen.build(user["id"], cid, full, file_fmt)
                        files.append(made)
                        display = docgen.summary(made)
                    except Exception as exc:
                        file_error = f"文件生成失败：{str(exc)[:160]}"
                        log.exception("生成 %s 失败", file_fmt)

                ptok = int(usage.get("prompt_tokens") or 0)
                ctok = int(usage.get("completion_tokens") or 0)
                if not ptok:
                    ptok = pipeline.estimate_tokens(prompt_text)
                if not ctok:
                    ctok = pipeline.estimate_tokens(full + reason)
                elapsed_ms = int((time.monotonic() - upstream_started) * 1000)
                tool_rounds = sum(1 for a in agent_trace if a.get("tool"))
                persist_error = ""
                final_status = status
                if full or reason or status in ("stopped", "error", "moderation_blocked") or running_msg_id:
                    # 落库前把阶段标成 persist：这样即使持久化本身出问题，
                    # meta.diag 也能说明“流已经结束，是写库这一步失败”。
                    # 失败运行时保留“失败发生在哪个阶段”，不要被收尾覆盖成 persist。
                    if status in ("ok", "stopped"):
                        diag.stage = stream_diagnostics.STAGE_PERSIST
                    diag.elapsed_ms = elapsed_ms
                    meta = {"model": model_name, "stopped": final_status == "stopped",
                            "status": final_status, "error": err or None,
                            "error_code": error_code or None,
                            "finish_reason": finish_reason or None,
                            "truncated": bool(truncated),
                            "stream_complete": bool(stream_complete),
                            "stream_end": stream_end or None,
                            "kb": extra.get("kb", []), "trace_id": ctx["trace_id"],
                            "provider": decision["provider"], "web": extra.get("web") or None,
                            "agent": ({"id": agent["id"], "name": agent["name"],
                                       "avatar": agent["avatar"]} if agent else None),
                            "memory": extra.get("memory") or None,
                            "output_format": file_fmt or None, "files": files,
                            "agent_mode": bool(use_agent),
                            "agent_plan": extra.get("agent_plan") or None,
                            "agent_trace": agent_trace,
                            "file_error": file_error or None,
                            "model_switch": extra.get("model_switch") or None,
                            "auto": auto_info,
                            "ttft_ms": ttft_ms, "total_ms": elapsed_ms,
                            "tokens_in": ptok, "tokens_out": ctok,
                            "tool_rounds": tool_rounds,
                            "tool_images": [u for a in agent_trace for u in (a.get("images") or [])][:8],
                            "tool_media": [m for a in agent_trace for m in (a.get("media") or [])][:8],
                            "diag": diag.as_meta()}
                    msg_id, persist_error, final_status, meta = (
                        await persist_with_terminal_compensation(
                            cid=cid, display=display, reason=reason, tokens=ptok + ctok,
                            meta=meta, files=files,
                            message_id=running_msg_id or running_row_box["id"]))
                    if persist_error:
                        # 写库失败不属于“流怎么结束”，但必须能从一个字段看出来。
                        diag.extra["persist_failed"] = True
                        diag.code = diag.code or stream_errors.PERSIST_FAILED
                        diag.retryable = True

                hit_words = list(dict.fromkeys(output_filter.matched + reason_filter.matched))
                if hit_words:
                    try:
                        await moderation.record_hit(
                            user=user, direction="output",
                            action=mod_cfg["output_action"] if mod_cfg["enabled"] else "warn",
                            words=hit_words, text=full or reason, model=model_name,
                            conversation_id=cid)
                    except Exception:
                        log.exception("记录内容安全命中失败")
                if not body.regenerate:
                    try:
                        await memory.maybe_capture(user["id"], body.message, cid)
                    except Exception:
                        log.exception("捕获长期记忆失败")

                if assist_target and not (assist_info or {}).get("state") == "fallback" and (
                        (assist_info or {}).get("state") == "assist"
                        or (body.assist_reason and decision.get("provider_id") == assist_target.get("provider_id"))):
                    assist_reason = ((assist_info or {}).get("reason") or body.assist_reason or "云端补强")
                    try:
                        await assist.log(
                            user_id=user["id"], provider=str(decision.get("provider") or ""),
                            model=model_name, reason=assist_reason, conversation_id=cid,
                            prompt_chars=len(prompt_text), tokens_in=ptok, tokens_out=ctok,
                            latency_ms=elapsed_ms, status=status, error=err, task_id=body.task_id)
                    except Exception:
                        log.exception("写云端补强日志失败")

                try:
                    await pipeline.run("after_call", ctx)
                except Exception:
                    log.exception("after_call 钩子失败")

                tool_spans: list[dict[str, Any]] = []
                tool_cursor = retrieve_ms
                for action in agent_trace:
                    dur = int(action.get("dur_ms") or 0)
                    tool_spans.append({
                        "kind": "tool", "name": str(action.get("tool") or ""),
                        "start_ms": tool_cursor, "dur_ms": dur,
                        "attrs": {
                            "arguments": action.get("arguments") or {},
                            "status": action.get("status") or "ok",
                            "turn": action.get("turn") or 0,
                            "count": action.get("count") or 0,
                            "error": action.get("error") or "",
                            "summary": str(action.get("summary") or "")[:220],
                            "sources": [
                                {"title": s.get("title") or "", "url": s.get("url") or ""}
                                for s in (action.get("sources") or [])[:5]
                            ],
                        },
                    })
                    tool_cursor += dur
                event = {
                    "request": {
                        "trace_id": ctx["trace_id"], "user_id": user["id"], "conversation_id": cid,
                        "route_id": decision.get("route_id"), "provider": decision["provider"],
                        "provider_id": decision.get("provider_id"), "model": model_name, "stream": True,
                        "status": final_status, "error": err or persist_error or None,
                        "prompt_hash": ctx["prompt_hash"], "prompt_rendered": prompt_text,
                        "params_json": json.dumps(params, ensure_ascii=False),
                        "decision_json": json.dumps(
                            {k: v for k, v in decision.items() if k != "key"}, ensure_ascii=False),
                        "prompt_tokens": ptok, "completion_tokens": ctok,
                        "total_tokens": ptok + ctok, "tokens_estimated": False,
                        "cost": round((ptok * float(decision.get("price_in") or 0)
                                       + ctok * float(decision.get("price_out") or 0)) / 1_000_000, 6),
                        "price_in": float(decision.get("price_in") or 0),
                        "price_out": float(decision.get("price_out") or 0),
                        "ttft_ms": ttft_ms, "total_ms": elapsed_ms, "queue_ms": retrieve_ms,
                        "retries": 0, "cache_hit": bool(ctx.get("cache_hit")),
                        "cache_id": ctx.get("cache_id"), "experiment_id": ctx.get("experiment_id"),
                        "bucket": int(ctx.get("bucket") or 0), "shadow_of": ctx.get("shadow_of"),
                        "created_at": time.time(),
                    },
                    "spans": [
                        {"kind": "retrieval", "name": "kb.search", "start_ms": 0,
                         "dur_ms": retrieve_ms,
                         "attrs": {"kb": extra.get("kb", []), "top_k": cfg.get("kb_top_k")}},
                        *tool_spans,
                        {"kind": "llm", "name": model_name, "start_ms": tool_cursor,
                         "dur_ms": elapsed_ms,
                         "attrs": {"provider": decision["provider"], "ttft_ms": ttft_ms,
                                   "tokens": ptok + ctok, "status": final_status,
                                   "agent_mode": bool(use_agent),
                                   "agent_plan": extra.get("agent_plan") or None,
                                   "agent_tools": extra.get("agent_tools") or [],
                                   "agent_turns": len({a.get("turn") for a in agent_trace}),
                                   "reasoning_chars": 0 if mod_blocked else len(reason),
                                   "reasoning_summary": "" if mod_blocked else str(reason)[:600]}},
                    ],
                }
                try:
                    await logbus.put(event)
                except Exception:
                    log.exception("写请求日志失败")
                diag.elapsed_ms = diag.elapsed_ms or elapsed_ms
                stream_diagnostics.log_stream_end(log, diag)
                final_logged = True
                # 持久化失败时对外错误码补成 persist_failed：前端不再显示“可重试的服务端错误”
                # 而能给“结果没保存”的提示；meta 侧由 persist_error 字段承担同一事实。
                done_code = error_code or (stream_errors.PERSIST_FAILED if persist_error else "")
                done_retryable = bool(retryable if not persist_error else True)
                return f"data: {json.dumps({'type':'done','message_id':msg_id,'status':final_status,'stopped':final_status=='stopped','error':err or persist_error or None,'error_code':done_code or None,'retryable':done_retryable,'persist_error':persist_error or None,'chars':len(full),'finish_reason':finish_reason or None,'truncated':bool(truncated),'stream_complete':bool(stream_complete),'stream_end':stream_end or None,'trace_id':ctx['trace_id'],'ttft_ms':ttft_ms,'total_ms':elapsed_ms,'tokens':ptok+ctok,'tokens_in':ptok,'tokens_out':ctok,'tool_rounds':tool_rounds,'files':files,'file_error':file_error or None,'summary':display if files else ''}, ensure_ascii=False)}\n\n".encode()

            async def finalize_stream() -> bytes:
                """单飞租约和并发名额必须覆盖助手消息真正落库，不能在收尾前提前放锁。"""
                try:
                    return await _finalize_stream_core()
                finally:
                    await release_run_resources_once()

            # 请求被 anyio cancel scope 取消时，这个收尾任务本身仍可能被取消；
            # 助手消息通过 asyncio.to_thread 在独立线程里提交，等待被取消也不影响
            # 线程内的事务完成。其余钩子只在正常完成路径执行。
            finalize_task = asyncio.create_task(finalize_stream())
            try:
                done_payload = await asyncio.shield(finalize_task)
            except asyncio.CancelledError:
                try:
                    await finalize_task
                except Exception:
                    log.exception("请求取消后的流收尾失败")
                raise
            except Exception as exc:
                err = f"生成收尾失败：{str(exc)[:200]}"
                log.exception("流收尾失败")
                yield f"data: {json.dumps({'type':'error','message':err}, ensure_ascii=False)}\n\n".encode()
                yield f"data: {json.dumps({'type':'done','message_id':0,'status':'error','stopped':False,'error':err,'chars':len(''.join(content_buf))}, ensure_ascii=False)}\n\n".encode()
            else:
                yield done_payload

    return StreamingResponse(event_stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
                             background=BackgroundTask(lease.release))
