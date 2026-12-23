"""对话：会话/消息管理、SSE 流式生成、语音朗读。

生成链路已下沉到 application/chat_run.py，这里只保留路由与参数模型。
"""
from __future__ import annotations

import logging
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse

from .danger import reject_legacy_danger
from ..errors import (
    error, AUDIO_NOT_FOUND, CONVERSATION_NOT_FOUND, FEEDBACK_TARGET_INVALID,
    MESSAGE_NOT_FOUND, MESSAGE_ROLE_INVALID, TTS_FAILED,
)
from .. import pipeline
from ..application import chat_run
from ..application.schemas import (BatchDeleteBody, ChatBody, ConversationBody,
                                  FeedbackBody, TruncateBody, TTSBody)
from ..config import load_config
from ..db import audit, execute, fetch_all, fetch_one, parse_meta
from ..security import current_user, user_from_any_token
from ..services import docgen, presets, skills, tts

router = APIRouter(prefix="/api", tags=["chat"])
log = logging.getLogger(__name__)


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
            raise error(404, "会话不存在", CONVERSATION_NOT_FOUND)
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
        (user["id"], (body.title or "新对话")[:120], str(body.model or "")[:120],
         body.system_prompt, now, now))
    return {"id": cid, "model": str(body.model or "")[:120]}


@router.post("/chat/conversations/clear-all")
async def clear_all_conversations(request: Request, user: dict = Depends(current_user)):
    reject_legacy_danger("chat.conversations.clear_all")
    await execute("DELETE FROM messages WHERE conversation_id IN "
                  "(SELECT id FROM conversations WHERE user_id=?)", (user["id"],))
    await execute("DELETE FROM conversations WHERE user_id=?", (user["id"],))
    return {"ok": True}


@router.post("/chat/conversations/batch-delete")
async def batch_delete_conversations(body: BatchDeleteBody, request: Request, user: dict = Depends(current_user)):
    """批量删除：只删属于当前用户的会话，返回实际删除数量。"""
    reject_legacy_danger("chat.conversations.batch_delete")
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
        raise error(404, "会话不存在", CONVERSATION_NOT_FOUND)
    if body.title is not None:
        await execute("UPDATE conversations SET title=? WHERE id=?", (body.title[:120], cid))
    if body.system_prompt is not None:
        await execute("UPDATE conversations SET system_prompt=? WHERE id=?", (body.system_prompt, cid))
    if body.pinned is not None:
        await execute("UPDATE conversations SET pinned=? WHERE id=?",
                      (1 if body.pinned else 0, cid))
    if body.model is not None:
        await execute("UPDATE conversations SET model=? WHERE id=?", (str(body.model)[:120], cid))
    return {"ok": True, "pinned": None if body.pinned is None else bool(body.pinned),
            "model": None if body.model is None else str(body.model)[:120]}


@router.delete("/chat/conversations/{cid}")
async def delete_conversation(cid: int, request: Request, user: dict = Depends(current_user)):
    row = await fetch_one("SELECT id FROM conversations WHERE id=? AND user_id=?", (cid, user["id"]))
    if not row:
        raise error(404, "会话不存在", CONVERSATION_NOT_FOUND)
    reject_legacy_danger("chat.conversation.delete")
    await execute("DELETE FROM conversations WHERE id=?", (cid,))
    return {"ok": True}


@router.get("/chat/conversations/{cid}/messages")
async def messages(cid: int, user: dict = Depends(current_user)):
    row = await fetch_one("SELECT * FROM conversations WHERE id=? AND user_id=?", (cid, user["id"]))
    if not row:
        raise error(404, "会话不存在", CONVERSATION_NOT_FOUND)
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
async def clear_messages(cid: int, request: Request, user: dict = Depends(current_user)):
    reject_legacy_danger("chat.messages.clear")
    row = await fetch_one("SELECT id FROM conversations WHERE id=? AND user_id=?", (cid, user["id"]))
    if not row:
        raise error(404, "会话不存在", CONVERSATION_NOT_FOUND)
    await execute("DELETE FROM messages WHERE conversation_id=?", (cid,))
    return {"ok": True}


@router.post("/chat/conversations/{cid}/truncate")
async def truncate_messages(cid: int, body: TruncateBody, request: Request,
                            user: dict = Depends(current_user)):
    """编辑重发：删掉这条消息以及它后面的全部内容，再由前端重新发送。"""
    reject_legacy_danger("chat.message.truncate")
    row = await fetch_one("SELECT id FROM conversations WHERE id=? AND user_id=?", (cid, user["id"]))
    if not row:
        raise error(404, "会话不存在", CONVERSATION_NOT_FOUND)
    hit = await fetch_one(
        "SELECT id,role FROM messages WHERE id=? AND conversation_id=?", (body.message_id, cid))
    if not hit:
        raise error(404, "消息不存在", MESSAGE_NOT_FOUND)
    if hit["role"] != "user":
        raise error(400, "只能从用户消息处重发", MESSAGE_ROLE_INVALID)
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
        raise error(404, "消息不存在", MESSAGE_NOT_FOUND)
    if hit["role"] != "assistant":
        raise error(400, "只能对助手消息反馈", FEEDBACK_TARGET_INVALID)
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


@router.post("/chat/stream")
async def chat_stream(body: ChatBody, request: Request, user: dict = Depends(current_user)):
    """流式对话：校验与鉴权在路由，上下文组装与生成在 application.chat_run。"""
    return await chat_run.stream_chat(body, request, user)


@router.post("/chat/tts")
async def chat_tts(body: TTSBody, user: dict = Depends(current_user)):
    try:
        return await tts.synthesize(body.text, body.voice)
    except Exception as e:
        raise error(400, str(e), TTS_FAILED)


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
        raise error(401, "未登录或令牌已失效", "unauthorized")
    p = tts.audio_path(name)
    if not p:
        raise error(404, "音频不存在", AUDIO_NOT_FOUND)
    return FileResponse(p, media_type="audio/mpeg")


@router.get("/tts/voices")
async def voices():
    return {"items": [{"group": g, "value": v, "label": n} for g, v, n in tts.VOICES]}
