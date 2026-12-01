"""对话：会话/消息管理、SSE 流式生成、语音朗读。"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from typing import Any, AsyncIterator

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from ..errors import QUOTA_EXCEEDED, APIError
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field

from .. import logbus, pipeline
from ..config import load_config
from ..db import audit, execute, fetch_all, fetch_one, parse_meta
from ..security import current_user, user_from_any_token
from ..services import (access, admission, attachments, cluster, collab, custom_tools,
                        docgen, kb, library, llama, mcp_client, memory, model_fit,
                        model_usage, moderation, presets, prompts, quota, routing,
                        skills, tts, websearch)
from ..services import agent as agent_runtime
from ..services import agent_semi, assist

# 上游流式生成首字节/两个分片之间最多允许空转多久。原来这里不设读超时，
# NAS 上的模型一旦卡住，SSE 就会一直挂着，前端只能看到「正在思考」无限转。
STREAM_IDLE_SECONDS = 180.0


def _idle_timeout_error(who: str) -> str:
    return (f"上游 {who} {int(STREAM_IDLE_SECONDS)} 秒没有任何返回，已判定卡死并中断。"
            "如果模型跑在 NAS 或纯 CPU 机器上，多半是模型进了内存但推理线程卡住："
            "重启该机器上的 Ollama，或换一个更轻/更小的模型再试。")


def _upstream_error(status: int, detail: str, model: str | None = None) -> str:
    """把上游错误翻成人能看懂的一句话，保留原始细节便于排查。"""
    low = (detail or "").lower()
    if status == 404 and model and ("not found" in low or "not_found" in low):
        return (f"模型 {model} 在该平台已不存在（可能被删除，或模型目录没对上）。"
                "请重新选择模型；或在「模型」页确认平台已启动、模型已拉取。")
    if status in (401, 403):
        return f"上游鉴权失败（{status}），请到供应商或平台设置里检查 API Key。"
    return f"上游返回 {status}: {detail}"


router = APIRouter(prefix="/api", tags=["chat"])
log = logging.getLogger(__name__)

MAX_CONTEXT_CHARS = 24000


def _node_headers(candidate: dict) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if candidate.get("key"):
        headers["Authorization"] = f"Bearer {candidate['key']}"
    return headers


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


class ConversationBody(BaseModel):
    title: str | None = None
    system_prompt: str | None = None
    pinned: bool | None = None


class BatchDeleteBody(BaseModel):
    ids: list[int] = Field(default_factory=list)


class TruncateBody(BaseModel):
    message_id: int = Field(ge=1)


class FeedbackBody(BaseModel):
    score: int = Field(ge=-1, le=1)
    comment: str | None = ""


class ChatBody(BaseModel):
    conversation_id: int | None = None
    message: str
    model: str | None = None
    system_prompt: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    use_kb: bool | None = None
    kb_doc_ids: list[int] = Field(default_factory=list)  # @ 提及的指定文档，强制带原文
    library_docs: list[int] = Field(default_factory=list)
    regenerate: bool = False
    cont: bool = False              # 续写：不插入新的用户消息，只接着上一条回答往下写
    attachments: list[int] = Field(default_factory=list)
    vision: bool = False          # 当前模型是视觉模型，图片以 image_url 直接送入
    skill: str | None = None
    preset: str | None = Field(default=None, max_length=32)  # 预设助手（只加提示词，不换模型）
    web: bool = False
    agent_id: int | None = None
    agent_mode: bool | None = None
    output_format: str | None = None
    assist: bool | None = None       # 单次请求是否允许云端补强，默认跟随全局配置
    assist_reason: str = Field(default="", max_length=80)  # 内部调用标记，用于审计
    task_id: int | None = None       # 定时任务内部调用，用于把云端成本归到任务运行上


class TTSBody(BaseModel):
    text: str
    voice: str | None = None


# ------------------------------------------------------------------ 会话
@router.get("/chat/presets")
async def list_presets():
    """预设助手清单：只改提示词/知识库，不改用户选的模型。"""
    return {"items": await presets.list_public()}


@router.get("/chat/skills")
async def list_skills(user: dict = Depends(current_user)):
    return {"items": skills.list_public()}


@router.get("/chat/context")
async def chat_context(cid: int | None = None, draft: str = "",
                       user: dict = Depends(current_user)):
    """上下文占用估算：按会话最近 20 条消息 + 当前草稿，对照配置的窗口大小。"""
    cfg = load_config()
    ctx = int(cfg.get("ctx") or 8192)
    ctx = max(1024, ctx)
    used = 0
    if cid:
        row = await fetch_one("SELECT id FROM conversations WHERE id=? AND user_id=?",
                              (cid, user["id"]))
        if not row:
            raise HTTPException(404, "会话不存在")
        rows = await fetch_all(
            "SELECT role,content FROM messages WHERE conversation_id=? "
            "AND role IN ('user','assistant') ORDER BY id DESC LIMIT 20", (cid,))
        for r in rows:
            used += pipeline.estimate_tokens(str(r["content"] or ""))
    if draft:
        used += pipeline.estimate_tokens(draft[:4000])
    return {"ctx": ctx, "used": used,
            "percent": round(min(100.0, used * 100.0 / ctx), 1),
            "window": 20}


@router.get("/chat/conversations")
async def list_conversations(user: dict = Depends(current_user), q: str = ""):
    if q:
        rows = await fetch_all(
            "SELECT id,title,model,pinned,created_at,updated_at FROM conversations "
            "WHERE user_id=? AND title LIKE ? ORDER BY pinned DESC, updated_at DESC LIMIT 200",
            (user["id"], f"%{q}%"))
    else:
        rows = await fetch_all(
            "SELECT id,title,model,pinned,created_at,updated_at FROM conversations "
            "WHERE user_id=? ORDER BY pinned DESC, updated_at DESC LIMIT 200", (user["id"],))
    return {"items": rows}


@router.post("/chat/conversations")
async def create_conversation(body: ConversationBody, user: dict = Depends(current_user)):
    now = time.time()
    cid = await execute(
        "INSERT INTO conversations(user_id,title,model,system_prompt,created_at,updated_at) VALUES(?,?,?,?,?,?)",
        (user["id"], (body.title or "新对话")[:120], "", body.system_prompt, now, now))
    return {"id": cid}


@router.post("/chat/conversations/clear-all")
async def clear_all_conversations(user: dict = Depends(current_user)):
    await execute("DELETE FROM messages WHERE conversation_id IN "
                  "(SELECT id FROM conversations WHERE user_id=?)", (user["id"],))
    await execute("DELETE FROM conversations WHERE user_id=?", (user["id"],))
    return {"ok": True}


@router.post("/chat/conversations/batch-delete")
async def batch_delete_conversations(body: BatchDeleteBody, user: dict = Depends(current_user)):
    """批量删除：只删属于当前用户的会话，返回实际删除数量。"""
    ids = [int(x) for x in (body.ids or []) if int(x) > 0][:200]
    if not ids:
        return {"ok": True, "deleted": 0}
    rows = await fetch_all(
        "SELECT id FROM conversations WHERE user_id=? AND id IN (" +
        ",".join("?" for _ in ids) + ")", (user["id"], *ids))
    hit = [int(r["id"]) for r in rows]
    if hit:
        marks = ",".join("?" for _ in hit)
        await execute(f"DELETE FROM messages WHERE conversation_id IN ({marks})", tuple(hit))
        await execute(f"DELETE FROM conversations WHERE id IN ({marks})", tuple(hit))
    return {"ok": True, "deleted": len(hit)}


@router.patch("/chat/conversations/{cid}")
async def patch_conversation(cid: int, body: ConversationBody, user: dict = Depends(current_user)):
    row = await fetch_one("SELECT * FROM conversations WHERE id=? AND user_id=?", (cid, user["id"]))
    if not row:
        raise HTTPException(404, "会话不存在")
    if body.title is not None:
        await execute("UPDATE conversations SET title=? WHERE id=?", (body.title[:120], cid))
    if body.system_prompt is not None:
        await execute("UPDATE conversations SET system_prompt=? WHERE id=?", (body.system_prompt, cid))
    if body.pinned is not None:
        await execute("UPDATE conversations SET pinned=? WHERE id=?",
                      (1 if body.pinned else 0, cid))
    return {"ok": True, "pinned": None if body.pinned is None else bool(body.pinned)}


@router.delete("/chat/conversations/{cid}")
async def delete_conversation(cid: int, user: dict = Depends(current_user)):
    row = await fetch_one("SELECT id FROM conversations WHERE id=? AND user_id=?", (cid, user["id"]))
    if not row:
        raise HTTPException(404, "会话不存在")
    await execute("DELETE FROM conversations WHERE id=?", (cid,))
    return {"ok": True}


@router.get("/chat/conversations/{cid}/messages")
async def messages(cid: int, user: dict = Depends(current_user)):
    row = await fetch_one("SELECT * FROM conversations WHERE id=? AND user_id=?", (cid, user["id"]))
    if not row:
        raise HTTPException(404, "会话不存在")
    rows = await fetch_all(
        "SELECT id,role,content,reasoning,tokens,meta,created_at FROM messages "
        "WHERE conversation_id=? ORDER BY id", (cid,))
    feedback_rows = await fetch_all(
        "SELECT message_id,score,comment FROM message_feedback WHERE user_id=?",
        (user["id"],))
    feedback = {r["message_id"]: r for r in feedback_rows}
    for r in rows:
        r["meta"] = parse_meta(r.get("meta"))
        meta = r["meta"] if isinstance(r["meta"], dict) else {}
        files = meta.get("files")
        if isinstance(files, list) and files:
            try:
                await docgen.enrich_file_list(files, user["id"])
            except Exception:
                pass
        fb = feedback.get(r["id"])
        if fb:
            meta["feedback"] = {"score": int(fb["score"]), "comment": fb["comment"] or ""}
    return {"conversation": row, "items": rows}


@router.post("/chat/conversations/{cid}/clear")
async def clear_messages(cid: int, user: dict = Depends(current_user)):
    row = await fetch_one("SELECT id FROM conversations WHERE id=? AND user_id=?", (cid, user["id"]))
    if not row:
        raise HTTPException(404, "会话不存在")
    await execute("DELETE FROM messages WHERE conversation_id=?", (cid,))
    return {"ok": True}


@router.post("/chat/conversations/{cid}/truncate")
async def truncate_messages(cid: int, body: TruncateBody, user: dict = Depends(current_user)):
    """编辑重发：删掉这条消息以及它后面的全部内容，再由前端重新发送。"""
    row = await fetch_one("SELECT id FROM conversations WHERE id=? AND user_id=?", (cid, user["id"]))
    if not row:
        raise HTTPException(404, "会话不存在")
    hit = await fetch_one(
        "SELECT id,role FROM messages WHERE id=? AND conversation_id=?", (body.message_id, cid))
    if not hit:
        raise HTTPException(404, "消息不存在")
    if hit["role"] != "user":
        raise HTTPException(400, "只能从用户消息处重发")
    await execute("DELETE FROM messages WHERE conversation_id=? AND id>=?", (cid, body.message_id))
    return {"ok": True, "deleted_from": body.message_id}


@router.post("/chat/messages/{message_id}/feedback")
async def feedback_message(message_id: int, body: FeedbackBody,
                           user: dict = Depends(current_user)):
    """👍/👎 反馈；score=0 表示取消。只允许反馈自己会话里的助手消息。"""
    hit = await fetch_one(
        "SELECT m.id,m.role,c.user_id FROM messages m "
        "JOIN conversations c ON c.id=m.conversation_id "
        "WHERE m.id=?", (message_id,))
    if not hit or int(hit["user_id"]) != int(user["id"]):
        raise HTTPException(404, "消息不存在")
    if hit["role"] != "assistant":
        raise HTTPException(400, "只能对助手消息反馈")
    now = time.time()
    score = int(body.score)
    if score == 0:
        await execute("DELETE FROM message_feedback WHERE message_id=? AND user_id=?",
                      (message_id, user["id"]))
        return {"ok": True, "score": 0}
    await execute(
        "INSERT INTO message_feedback(message_id,user_id,score,comment,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(message_id,user_id) DO UPDATE SET score=excluded.score,"
        "comment=excluded.comment,updated_at=excluded.updated_at",
        (message_id, user["id"], score, str(body.comment or "")[:500], now, now))
    await audit(user, "chat.feedback", f"message {message_id} {score:+d}")
    return {"ok": True, "score": score}


# ------------------------------------------------------------------ 生成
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


async def _build_context(user: dict, body: ChatBody, cfg: dict,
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


@router.post("/chat/stream")
async def chat_stream(body: ChatBody, request: Request, user: dict = Depends(current_user)):
    if not (body.message or "").strip():
        raise HTTPException(400, "消息不能为空")
    if len(body.attachments) > 5:
        raise HTTPException(400, "一条消息最多带 5 个附件")
    ok, reason = await quota.check(user)
    if not ok:
        raise APIError(429, reason, QUOTA_EXCEEDED)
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
        raise HTTPException(503, decision.get("reason") or "本地部署已关闭")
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
        # 工具闭环路径保留兜底来源/轨迹用于控制台记录，但首轮不把检索材料塞进系统提示，
        # 避免弱模型被过长预检索材料拖垮；模型不调用工具时再由 fallback 注入材料。
        context_semi: dict[str, Any] | None
        if semi_result:
            context_semi = {**semi_result, "prompt": ""}
        else:
            context_semi = {"handles_kb": True, "handles_web": True}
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
    # 钩子可以改写最终调用目标（缓存命中、灰度换模型等）
    base = str(ctx.get("base") or decision["base"]).rstrip("/")
    key = str(ctx.get("key") or decision["key"])
    model_name = str(ctx.get("model") or model_name)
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
        ttft_ms = 0
        usage: dict = {}
        first_token = True
        status = "ok"
        mod_blocked = False
        admission_token = None
        agent_result: dict[str, Any] | None = None
        agent_trace: list[dict[str, Any]] = []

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
                timeout = httpx.Timeout(connect=10, read=STREAM_IDLE_SECONDS, write=10, pool=10)
                for idx, target in enumerate(targets):
                    tbase = str(target.get("base") or "").rstrip("/")
                    if not tbase:
                        errors.append(f"{target.get('provider') or '上游'} 未配置地址")
                        continue
                    tkey = str(target.get("key") or "")
                    tmodel = str(target.get("model") or model_name)
                    sent = False
                    try:
                        headers = {"Content-Type": "application/json"}
                        if tkey:
                            headers["Authorization"] = f"Bearer {tkey}"
                        async with httpx.AsyncClient(timeout=timeout) as client:
                            async with client.stream(
                                    "POST", f"{tbase}/chat/completions",
                                    json={**payload, "model": tmodel},
                                    headers=headers) as r:
                                if r.status_code != 200:
                                    detail = (await r.aread()).decode("utf-8", "replace")[:300]
                                    if idx < len(targets) - 1:
                                        errors.append(f"{target.get('provider') or '上游'} "
                                                      f"{tmodel} HTTP {r.status_code}")
                                        continue
                                    raise RuntimeError(_upstream_error(
                                        r.status_code, detail, tmodel))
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
                                    sent = True
                                    yield line
                        return
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        if sent:
                            raise RuntimeError(f"上游 {target.get('provider') or ''} "
                                               f"{tmodel} 中断：{str(exc)[:160]}")
                        if isinstance(exc, httpx.TimeoutException):
                            errors.append(_idle_timeout_error(
                                f"{target.get('provider') or '上游'} {tmodel}"))
                            continue
                        if idx < len(targets) - 1:
                            errors.append(f"{target.get('provider') or '上游'} "
                                          f"{tmodel}：{str(exc)[:120]}")
                            continue
                        raise RuntimeError(
                            "所有候选模型都失败"
                            + ("：" + "；".join(errors[-3:]) if errors else ""))
                if errors:
                    raise RuntimeError("所有候选模型都失败：" + "；".join(errors[-3:]))
                return

            attempts = pool_candidates[:max(
                1, min(len(pool_candidates), 1 + int((pool_info or {}).get("retries") or 0)))]
            errors: list[str] = []
            for candidate in attempts:
                if await request.is_disconnected():
                    raise asyncio.CancelledError()
                cluster.begin(candidate["node_id"])
                sent = False
                try:
                    upstream = {**payload, "model": candidate["model"]}
                    timeout = httpx.Timeout(connect=10, read=STREAM_IDLE_SECONDS, write=10, pool=10)
                    async with httpx.AsyncClient(timeout=timeout) as client:
                        async with client.stream(
                                "POST", f"{candidate['base']}/chat/completions", json=upstream,
                                headers=(_node_headers(candidate))) as r:
                            if r.status_code != 200:
                                detail = (await r.aread()).decode("utf-8", "replace")[:300]
                                if r.status_code >= 500:
                                    await cluster.record_failure(candidate["node_id"], detail)
                                if r.status_code == 429 or r.status_code >= 500:
                                    errors.append(f"{candidate['node_name']} HTTP {r.status_code}")
                                    continue
                                raise RuntimeError(
                                    f"上游 {candidate['node_name']} 返回 {r.status_code}: {detail[:200]}")
                            async for line in r.aiter_lines():
                                sent = True
                                yield line
                    await cluster.record_success(candidate["node_id"], 0)
                    decision["node"] = candidate["node_name"]
                    decision["remote_model"] = candidate["model"]
                    return
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    if sent:
                        await cluster.record_failure(candidate["node_id"], str(exc))
                        raise RuntimeError(f"上游 {candidate['node_name']} 中断：{str(exc)[:160]}")
                    await cluster.record_failure(candidate["node_id"], str(exc))
                    if isinstance(exc, httpx.TimeoutException):
                        errors.append(_idle_timeout_error(candidate["node_name"]))
                    else:
                        errors.append(f"{candidate['node_name']}：{str(exc)[:120]}")
                    continue
                finally:
                    cluster.end(candidate["node_id"])
            raise RuntimeError("所有节点都失败" + ("：" + "；".join(errors[-3:]) if errors else ""))

        # 全局并发上限 + 单账号限流：拿不到名额直接在流里返回错误事件，不占用模型。
        try:
            admission_token = await admission.get_admission().enter(str(user["id"]))
        except admission.AdmissionRejected as e:
            yield f"data: {json.dumps({'type':'error','message':e.message,'code':'admission_limited'}, ensure_ascii=False)}\n\n".encode()
            return

        # 本地 llama.cpp 是全局单模型：这里登记占用，切换模型前会检查。
        usage_model = ""
        if decision.get("provider") == "local" and not is_pool:
            usage_model = str(getattr(llama.server, "model_key", "") or model_name)
            model_usage.begin(usage_model, str(user.get("username") or ""))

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
                agent_result = await agent_runtime.run_agent(
                    messages=msgs, tools=agent_tools, base=base, key=key,
                    model=model_name, params=params, ctx=agent_ctx,
                    fallback=ensure_semi)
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
                for action in agent_trace:
                    yield f"data: {json.dumps({'type':'agent_action','action':action}, ensure_ascii=False)}\n\n".encode()
                agent_reason = str(agent_result.get("reasoning") or "")
                if agent_reason:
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
                if agent_content and not mod_blocked:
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
            async for line in upstream_lines():
                if await request.is_disconnected():
                    raise asyncio.CancelledError()
                if not line or not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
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
        except asyncio.CancelledError:
            err = "stopped"
            status = "stopped"
        except Exception as e:
            err = str(e)[:500]
            status = "error"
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
            yield f"data: {json.dumps({'type':'error','message':err}, ensure_ascii=False)}\n\n".encode()
        finally:
            if admission_token:
                try:
                    await admission_token.release()
                except Exception:
                    pass
            if usage_model:
                model_usage.end(usage_model, str(user.get("username") or ""))
            if not body.regenerate:
                try:
                    await memory.maybe_capture(user["id"], body.message, cid)
                except Exception:
                    pass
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

            hit_words = list(dict.fromkeys(output_filter.matched + reason_filter.matched))
            if hit_words:
                await moderation.record_hit(
                    user=user, direction="output",
                    action=mod_cfg["output_action"] if mod_cfg["enabled"] else "warn",
                    words=hit_words, text=full or reason, model=model_name, conversation_id=cid)
            if full or reason:
                ptok = int(usage.get("prompt_tokens") or 0)
                ctok = int(usage.get("completion_tokens") or 0)
                if not ptok:
                    ptok = pipeline.estimate_tokens(prompt_text)
                if not ctok:
                    ctok = pipeline.estimate_tokens(full + reason)
                elapsed_ms = int((time.monotonic() - upstream_started) * 1000)
                tool_rounds = sum(1 for a in agent_trace if a.get("tool"))
                meta = {"model": model_name, "stopped": status == "stopped",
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
                        "tool_images": [u for a in agent_trace for u in (a.get("images") or [])][:8]}
                msg_id = await execute(
                    "INSERT INTO messages(conversation_id,role,content,reasoning,tokens,meta,created_at) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (cid, "assistant", display, reason, ptok + ctok,
                     json.dumps(meta, ensure_ascii=False), time.time()))
                for f in files:
                    try:
                        await execute("UPDATE generated_files SET message_id=? WHERE id=?",
                                     (msg_id, f["id"]))
                    except Exception:
                        pass
                await execute("UPDATE conversations SET updated_at=? WHERE id=?", (time.time(), cid))
            total_ms = int((time.monotonic() - upstream_started) * 1000)
            ptok = int(usage.get("prompt_tokens") or 0)
            ctok = int(usage.get("completion_tokens") or 0)
            estimated = False
            if not ptok:
                ptok = pipeline.estimate_tokens(prompt_text)
                estimated = True
            if not ctok:
                ctok = pipeline.estimate_tokens(full + reason)
                estimated = True
            price_in = float(decision.get("price_in") or 0)
            price_out = float(decision.get("price_out") or 0)
            cost = round((ptok * price_in + ctok * price_out) / 1_000_000, 6)
            if assist_target and not (assist_info or {}).get("state") == "fallback" and (
                    (assist_info or {}).get("state") == "assist"
                    or (body.assist_reason and decision.get("provider_id") == assist_target.get("provider_id"))):
                reason = ((assist_info or {}).get("reason") or body.assist_reason or "云端补强")
                await assist.log(
                    user_id=user["id"], provider=str(decision.get("provider") or ""),
                    model=model_name, reason=reason, conversation_id=cid,
                    prompt_chars=len(prompt_text), tokens_in=ptok, tokens_out=ctok,
                    latency_ms=total_ms, status=status, error=err, task_id=body.task_id)
            await pipeline.run("after_call", ctx)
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
                    "status": status, "error": err or None,
                    "prompt_hash": ctx["prompt_hash"], "prompt_rendered": prompt_text,
                    "params_json": json.dumps(params, ensure_ascii=False),
                    "decision_json": json.dumps(
                        {k: v for k, v in decision.items() if k != "key"}, ensure_ascii=False),
                    "prompt_tokens": ptok, "completion_tokens": ctok,
                    "total_tokens": ptok + ctok, "tokens_estimated": estimated,
                    "cost": cost, "price_in": price_in, "price_out": price_out,
                    "ttft_ms": ttft_ms, "total_ms": total_ms, "queue_ms": retrieve_ms,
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
                     "dur_ms": total_ms,
                     "attrs": {"provider": decision["provider"], "ttft_ms": ttft_ms,
                               "tokens": ptok + ctok, "status": status,
                               "agent_mode": bool(use_agent),
                               "agent_plan": extra.get("agent_plan") or None,
                               "agent_tools": extra.get("agent_tools") or [],
                               "agent_turns": len({a.get("turn") for a in agent_trace}),
                               "reasoning_chars": 0 if mod_blocked else len(reason),
                               "reasoning_summary": "" if mod_blocked else str(reason)[:600]}},
                ],
            }
            await logbus.put(event)
            yield f"data: {json.dumps({'type':'done','message_id':msg_id,'stopped':status=='stopped','chars':len(full),'trace_id':ctx['trace_id'],'ttft_ms':ttft_ms,'total_ms':total_ms,'tokens':ptok+ctok,'tokens_in':ptok,'tokens_out':ctok,'tool_rounds':sum(1 for a in agent_trace if a.get('tool')),'files':files,'file_error':file_error or None,'summary':display if files else ''}, ensure_ascii=False)}\n\n".encode()

    return StreamingResponse(event_stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@router.post("/chat/tts")
async def chat_tts(body: TTSBody, user: dict = Depends(current_user)):
    try:
        return await tts.synthesize(body.text, body.voice)
    except Exception as e:
        raise HTTPException(400, str(e))


@router.get("/tts/audio/{name}")
async def get_audio(name: str, request: Request, token: str | None = None):
    """音频地址可带 ?token=，供 <audio> 标签在前后端分离场景下播放。"""
    user = await user_from_any_token(token) if token else None
    if not user:
        try:
            user = await current_user(request)
        except HTTPException:
            user = None
    if not user:
        raise HTTPException(401, "未登录或令牌已失效")
    p = tts.audio_path(name)
    if not p:
        raise HTTPException(404, "音频不存在")
    return FileResponse(p, media_type="audio/mpeg")


@router.get("/tts/voices")
async def voices():
    return {"items": [{"group": g, "value": v, "label": n} for g, v, n in tts.VOICES]}
