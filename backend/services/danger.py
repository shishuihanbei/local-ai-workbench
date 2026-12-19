"""危险操作确认闭环（T2 / UI-CONFIRM-DANGER）。

设计要点：
- 预览完全由服务端计算：权限、对象是否存在、影响范围、对象版本、风险等级
  和确认方式。前端不能传入影响数量或权限结果。
- 预览凭证（preview_id）绑定用户、操作、目标、上下文摘要、对象版本和有效期。
- 执行时重新做权限、对象存在性、版本和确认条件校验；任何变化都拒绝执行。
- 幂等键与用户、操作、目标绑定，并用 SQLite 部分唯一索引保护，重复/并发
  提交不会产生第二次业务副作用。
- 预览、确认、成功、失败、版本冲突、权限不足、确认不符、重复提交全部写入
  audit_logs；审计内容不包含密码、Token、密钥或业务正文。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable

from starlette.concurrency import run_in_threadpool

from .. import db
from ..db import execute, fetch_one, fetch_all, write_transaction
from ..errors import (
    APIError,
    DANGER_ALREADY_EXECUTED,
    DANGER_AUDIT_FAILED,
    DANGER_CONFIRM_MISMATCH,
    DANGER_CONFIRMATION_REQUIRED,
    DANGER_FORBIDDEN,
    DANGER_IDEMPOTENCY_CONFLICT,
    DANGER_IN_PROGRESS,
    DANGER_PREVIEW_EXPIRED,
    DANGER_PREVIEW_INVALID,
    DANGER_PREVIEW_STALE,
    DANGER_TARGET_MISSING,
    DANGER_TARGET_IN_USE,
    FILE_NOT_FOUND,
    FILE_PROCESS_FAILED,
    DANGER_UNKNOWN_OPERATION,
    DANGER_VERSION_CONFLICT,
    CONVERSATION_NOT_FOUND,
    MODEL_NOT_FOUND,
    KB_DOC_NOT_FOUND,
    LIBRARY_DOC_NOT_FOUND,
    MEMORY_NOT_FOUND,
    APIKEY_NOT_FOUND,
    WORKBENCH_NOT_FOUND,
    MESSAGE_NOT_FOUND,
    MESSAGE_ROLE_INVALID,
    USER_NOT_FOUND,
    USER_GROUP_NOT_FOUND,
    ADMIN_ROLE_NOT_FOUND,
    ADMIN_ROLE_IN_USE,
    ADMIN_ROLE_GRANT_DENIED,
    SYSTEM_ROLE_IMMUTABLE,
    SUPER_ADMIN_ACCOUNT_PROTECTED,
    SELF_OPERATION_DENIED,
    LAST_SUPER_ADMIN_REQUIRED,
)
from ..security import resolve_admin_role_context
from . import apikeys, backup, database_admin as dba, kb, memory

log = logging.getLogger("workbench.danger")

PREVIEW_TTL = int(os.environ.get("WORKBENCH_DANGER_PREVIEW_TTL", "300"))
STALE_EXECUTION_SECONDS = int(os.environ.get("WORKBENCH_DANGER_STALE_SECONDS", "600"))
MAX_IDEMPOTENCY_KEY = 128


@dataclass
class OpSpec:
    key: str
    risk: str
    perm: str  # "user" 或管理模块名，如 kb / library / memory / backup / share
    preview: Callable[[dict, str, dict], Awaitable[dict]]
    execute: Callable[[dict, str, dict, dict, dict], Awaitable[dict]]


def _ver(value: Any) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _context_hash(user_id: int, op_key: str, target_id: str, payload: dict, version: str) -> str:
    raw = json.dumps(
        {"user_id": int(user_id), "op": op_key, "target_id": target_id,
         "payload": payload or {}, "version": version},
        ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


async def _admin_can(user: dict, module: str) -> bool:
    ctx = await resolve_admin_role_context(user)
    if ctx.error:
        return False
    return bool(ctx.is_super or module in (ctx.permissions or []))


async def _require_admin(user: dict, module: str) -> None:
    if not await _admin_can(user, module):
        raise APIError(403, "当前管理员角色没有执行该危险操作的权限", DANGER_FORBIDDEN)


def _audit_detail(**fields: Any) -> str:
    # 只写状态与标识，不写业务正文、密钥或 Token
    clean = {k: v for k, v in fields.items() if v is not None}
    return json.dumps(clean, ensure_ascii=False, sort_keys=True, default=str)[:2000]


async def _audit(user: dict | None, action: str, target: str, detail: dict,
                 status: str = "ok", ip: str = "", trace_id: str = "",
                 required: bool = False) -> bool:
    try:
        await db.audit(user, action, target=target[:200], detail=_audit_detail(**detail),
                       status=status, ip=ip, trace_id=trace_id)
        return True
    except Exception as exc:
        log.exception("危险操作审计写入失败 action=%s", action)
        if required:
            raise APIError(503, "审计记录写入失败，危险操作已中止", DANGER_AUDIT_FAILED) from exc
        return False


async def _audit_rejection(user: dict | None, action: str, op_key: str, target: str,
                           code: str, message: str, preview_id: str = "",
                           request_id: str = "", ip: str = "") -> None:
    await _audit(user, action, target or op_key, {
        "op": op_key, "preview_id": preview_id, "reason": code,
        "message": message[:200], "request_id": request_id,
    }, status="denied", ip=ip, trace_id=request_id, required=False)


# ---------------------------------------------------------------------------
# 预览/执行处理器：全部从数据库或文件系统读取真实对象状态
# ---------------------------------------------------------------------------

async def _preview_workbench_template(user: dict, target_id: str, payload: dict) -> dict:
    try:
        tid = int(target_id)
    except Exception:
        raise APIError(404, "工作台不存在", WORKBENCH_NOT_FOUND)
    row = await fetch_one(
        "SELECT id,user_id,name,description,quick_json,created_at,updated_at "
        "FROM workbench_templates WHERE id=? AND user_id=?", (tid, int(user["id"])))
    if not row:
        raise APIError(404, "工作台不存在", WORKBENCH_NOT_FOUND)
    try:
        quick = json.loads(row.get("quick_json") or "[]")
        n = len(quick) if isinstance(quick, list) else 0
    except Exception:
        n = 0
    version = _ver({"row": row, "quick_count": n})
    return {
        "title": "删除自定义工作台",
        "object_name": row["name"],
        "impact_count": 1,
        "impact_scope": ["删除该自定义工作台模板", f"包含 {n} 个快捷入口",
                         "若当前正在使用，会切回默认工作台"],
        "summary": f"将永久删除自定义工作台「{row['name']}」及其 {n} 个快捷入口。",
        "irreversible_consequence": "工作台模板删除后无法恢复，需要重新创建。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "删除工作台",
        "confirm_hint": "请输入「删除工作台」以确认",
        "object_version": version,
    }


async def _execute_workbench_template(user: dict, target_id: str, payload: dict,
                                      fresh: dict, preview: dict) -> dict:
    tid = int(target_id)
    row = await fetch_one(
        "SELECT id,name FROM workbench_templates WHERE id=? AND user_id=?",
        (tid, int(user["id"])))
    if not row:
        raise APIError(409, "工作台已被删除", DANGER_TARGET_MISSING)
    await execute("DELETE FROM workbench_templates WHERE id=? AND user_id=?", (tid, int(user["id"])))
    await execute(
        "UPDATE workbench_active SET template_key='',updated_at=? "
        "WHERE user_id=? AND template_key=?", (time.time(), int(user["id"]), f"custom-{tid}"))
    return {"ok": True, "deleted": "workbench_template", "id": tid, "name": row["name"]}


async def _preview_conversation_delete(user: dict, target_id: str, payload: dict) -> dict:
    try:
        cid = int(target_id)
    except Exception:
        raise APIError(404, "对话不存在", CONVERSATION_NOT_FOUND)
    row = await fetch_one(
        "SELECT id,user_id,title,model,created_at,updated_at FROM conversations "
        "WHERE id=? AND user_id=?", (cid, int(user["id"])))
    if not row:
        raise APIError(404, "对话不存在", CONVERSATION_NOT_FOUND)
    msg = await fetch_one(
        "SELECT COUNT(*) c, COALESCE(MAX(id),0) mid FROM messages WHERE conversation_id=?", (cid,))
    count = int((msg or {}).get("c") or 0)
    version = _ver({"row": row, "messages": count, "max_message_id": int((msg or {}).get("mid") or 0)})
    return {
        "title": "删除对话",
        "object_name": row.get("title") or "未命名对话",
        "impact_count": 1 + count,
        "impact_scope": ["删除该对话", f"同时删除其中 {count} 条消息", "相关上下文从对话列表移除"],
        "summary": f"将删除对话「{row.get('title') or '未命名对话'}」及其 {count} 条消息。",
        "irreversible_consequence": "对话及消息删除后无法恢复。",
        "risk": "medium",
        "confirm_mode": "ack",
        "confirm_phrase": "",
        "confirm_hint": "请勾选“我已了解后果”后确认",
        "object_version": version,
    }


async def _execute_conversation_delete(user: dict, target_id: str, payload: dict,
                                       fresh: dict, preview: dict) -> dict:
    cid = int(target_id)
    row = await fetch_one("SELECT id FROM conversations WHERE id=? AND user_id=?",
                          (cid, int(user["id"])))
    if not row:
        raise APIError(409, "对话已被删除", DANGER_TARGET_MISSING)
    await execute("DELETE FROM messages WHERE conversation_id=?", (cid,))
    await execute("DELETE FROM conversations WHERE id=? AND user_id=?", (cid, int(user["id"])))
    return {"ok": True, "deleted": "conversation", "id": cid}


def _normalize_ids(payload: dict) -> list[int]:
    raw = (payload or {}).get("ids")
    if not isinstance(raw, list):
        return []
    ids: list[int] = []
    for x in raw:
        try:
            n = int(x)
        except Exception:
            continue
        if n > 0 and n not in ids:
            ids.append(n)
        if len(ids) >= 200:
            break
    return ids


async def _batch_state(user: dict, ids: list[int]) -> dict:
    if not ids:
        raise APIError(400, "请选择要删除的对话", CONVERSATION_NOT_FOUND)
    marks = ",".join("?" for _ in ids)
    rows = await fetch_all(
        f"SELECT id,title,updated_at FROM conversations WHERE user_id=? AND id IN ({marks}) "
        f"ORDER BY id", (int(user["id"]), *ids))
    if not rows:
        raise APIError(404, "所选对话不存在或已删除", CONVERSATION_NOT_FOUND)
    hit = [int(r["id"]) for r in rows]
    hmarks = ",".join("?" for _ in hit)
    msg = await fetch_one(
        f"SELECT COUNT(*) c, COALESCE(MAX(id),0) mid FROM messages "
        f"WHERE conversation_id IN ({hmarks})", tuple(hit))
    count = int((msg or {}).get("c") or 0)
    version = _ver({"rows": rows, "messages": count,
                    "max_message_id": int((msg or {}).get("mid") or 0)})
    return {"rows": rows, "hit": hit, "messages": count, "version": version}


async def _preview_conversation_batch_delete(user: dict, target_id: str, payload: dict) -> dict:
    ids = _normalize_ids(payload)
    state = await _batch_state(user, ids)
    rows, hit, messages = state["rows"], state["hit"], state["messages"]
    titles = [str(r.get("title") or "未命名对话") for r in rows[:5]]
    label = "、".join(titles) + (" 等" if len(rows) > 5 else "")
    return {
        "_target_id": ",".join(str(x) for x in hit),
        "_payload": {"ids": hit},
        "title": "批量删除对话",
        "object_name": f"{len(hit)} 个对话",
        "impact_count": len(hit) + messages,
        "impact_scope": [f"删除 {len(hit)} 个对话", f"同时删除其中 {messages} 条消息",
                         f"涉及：{label}"],
        "summary": f"将删除所选 {len(hit)} 个对话及其中 {messages} 条消息。",
        "irreversible_consequence": "对话与消息删除后无法恢复。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "删除所选对话",
        "confirm_hint": "请输入「删除所选对话」以确认",
        "object_version": state["version"],
    }


async def _execute_conversation_batch_delete(user: dict, target_id: str, payload: dict,
                                             fresh: dict, preview: dict) -> dict:
    ids = _normalize_ids(payload)
    state = await _batch_state(user, ids)
    hit = state["hit"]
    marks = ",".join("?" for _ in hit)
    await execute(f"DELETE FROM messages WHERE conversation_id IN ({marks})", tuple(hit))
    await execute(f"DELETE FROM conversations WHERE id IN ({marks}) AND user_id=?",
                  (*hit, int(user["id"])))
    return {"ok": True, "deleted": len(hit), "ids": hit}


async def _clear_all_state(user: dict) -> dict:
    conv = await fetch_one(
        "SELECT COUNT(*) c, COALESCE(MAX(id),0) max_id FROM conversations WHERE user_id=?",
        (int(user["id"]),))
    count = int((conv or {}).get("c") or 0)
    msg = await fetch_one(
        "SELECT COUNT(*) c, COALESCE(MAX(m.id),0) max_id FROM messages m "
        "JOIN conversations c ON c.id=m.conversation_id WHERE c.user_id=?",
        (int(user["id"]),))
    messages = int((msg or {}).get("c") or 0)
    version = _ver({"conv_count": count, "conv_max": int((conv or {}).get("max_id") or 0),
                    "msg_count": messages, "msg_max": int((msg or {}).get("max_id") or 0)})
    return {"count": count, "messages": messages, "version": version}


async def _preview_conversation_clear_all(user: dict, target_id: str, payload: dict) -> dict:
    st = await _clear_all_state(user)
    return {
        "title": "清空全部对话",
        "object_name": "当前账号的全部对话",
        "impact_count": st["count"] + st["messages"],
        "impact_scope": [f"删除 {st['count']} 个对话", f"删除 {st['messages']} 条消息",
                         "所有对话记录将无法恢复"],
        "summary": f"将清空当前账号的全部 {st['count']} 个对话和 {st['messages']} 条消息。",
        "irreversible_consequence": "全部对话与消息删除后无法恢复；账号、文档和设置不受影响。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "清空全部对话",
        "confirm_hint": "请输入「清空全部对话」以确认",
        "object_version": st["version"],
    }


async def _execute_conversation_clear_all(user: dict, target_id: str, payload: dict,
                                          fresh: dict, preview: dict) -> dict:
    st = await _clear_all_state(user)
    uid = int(user["id"])
    await execute(
        "DELETE FROM messages WHERE conversation_id IN "
        "(SELECT id FROM conversations WHERE user_id=?)", (uid,))
    await execute("DELETE FROM conversations WHERE user_id=?", (uid,))
    return {"ok": True, "deleted_conversations": st["count"], "deleted_messages": st["messages"]}


async def _kb_doc_state(doc_id: int, module: str, personal_user_id: int | None = None) -> dict:
    sql = ("SELECT d.id,d.user_id,d.scope,d.module,d.title,d.source,d.chars,d.created_at,"
           "d.folder,d.tags,u.username FROM kb_docs d "
           "LEFT JOIN users u ON u.id=d.user_id WHERE d.id=? AND d.module=?")
    params: list[Any] = [doc_id, module]
    if personal_user_id is not None:
        sql += " AND d.scope='personal' AND d.user_id=?"
        params.append(personal_user_id)
    row = await fetch_one(sql, tuple(params))
    if not row:
        code = LIBRARY_DOC_NOT_FOUND if module == "library" else KB_DOC_NOT_FOUND
        msg = "资料不存在" if module == "library" else "文档不存在"
        raise APIError(404, msg, code)
    try:
        fts = await fetch_one(
            "SELECT COUNT(*) c, COALESCE(SUM(LENGTH(content)),0) l FROM kb_fts WHERE doc_id=?",
            (doc_id,))
    except Exception:
        fts = {"c": 0, "l": 0}
    version = _ver({"row": row, "fts_count": int((fts or {}).get("c") or 0),
                    "fts_chars": int((fts or {}).get("l") or 0)})
    return {"row": row, "fts": fts, "version": version}


async def _kb_preview(user: dict, target_id: str, payload: dict, *, module: str,
                      personal: bool) -> dict:
    try:
        doc_id = int(target_id)
    except Exception:
        raise APIError(404, "文档不存在", KB_DOC_NOT_FOUND if module == "kb" else LIBRARY_DOC_NOT_FOUND)
    if not personal:
        await _require_admin(user, module)
    state = await _kb_doc_state(doc_id, module,
                                int(user["id"]) if personal else None)
    row, fts = state["row"], state["fts"]
    label = "资料" if module == "library" else "文档"
    owner = ("你的个人库" if personal else
             ("公共库" if (row.get("scope") or "global") == "global" else
              f"个人库（{row.get('username') or '用户 #' + str(row.get('user_id'))}）"))
    chunks = int((fts or {}).get("c") or 0)
    return {
        "title": f"删除{label}",
        "object_name": row.get("title") or f"未命名{label}",
        "impact_count": 1 + chunks,
        "impact_scope": [f"删除{label}《{row.get('title') or '未命名'}》",
                         f"清理对应检索索引 {chunks} 段", f"归属：{owner}",
                         f"原文字数：{int(row.get('chars') or 0)}"],
        "summary": f"将永久删除{label}《{row.get('title') or '未命名'}》及其检索索引。",
        "irreversible_consequence": f"{label}删除后无法恢复，相关回答将不再引用该内容。",
        "risk": "high" if not personal else "medium",
        "confirm_mode": "phrase" if not personal else "ack",
        "confirm_phrase": f"删除{label}" if not personal else "",
        "confirm_hint": (f"请输入「删除{label}」以确认" if not personal
                         else "请勾选“我已了解后果”后确认"),
        "object_version": state["version"],
    }


async def _kb_execute(user: dict, target_id: str, payload: dict, fresh: dict,
                      preview: dict, *, module: str, personal: bool) -> dict:
    doc_id = int(target_id)
    if not personal:
        await _require_admin(user, module)
    row = (fresh or {}).get("row") or {}
    await kb.delete_document(doc_id)
    if module == "library":
        await db.audit(user, "library.my.delete" if personal else "library.delete",
                       row.get("title") or "", f"scope={row.get('scope')} user={row.get('user_id')} id={doc_id}")
    else:
        await db.audit(user, "kb.my.delete" if personal else "kb.delete",
                       row.get("title") or "",
                       f"scope={row.get('scope')} user={row.get('user_id')} id={doc_id}")
    return {"ok": True, "deleted": "library_document" if module == "library" else "kb_document",
            "id": doc_id, "title": row.get("title") or ""}


async def _preview_my_kb(user: dict, target_id: str, payload: dict) -> dict:
    return await _kb_preview(user, target_id, payload, module="kb", personal=True)


async def _execute_my_kb(user: dict, target_id: str, payload: dict, fresh: dict, preview: dict) -> dict:
    return await _kb_execute(user, target_id, payload, fresh, preview, module="kb", personal=True)


async def _preview_admin_kb(user: dict, target_id: str, payload: dict) -> dict:
    return await _kb_preview(user, target_id, payload, module="kb", personal=False)


async def _execute_admin_kb(user: dict, target_id: str, payload: dict, fresh: dict, preview: dict) -> dict:
    return await _kb_execute(user, target_id, payload, fresh, preview, module="kb", personal=False)


async def _preview_my_library(user: dict, target_id: str, payload: dict) -> dict:
    return await _kb_preview(user, target_id, payload, module="library", personal=True)


async def _execute_my_library(user: dict, target_id: str, payload: dict, fresh: dict, preview: dict) -> dict:
    return await _kb_execute(user, target_id, payload, fresh, preview, module="library", personal=True)


async def _preview_admin_library(user: dict, target_id: str, payload: dict) -> dict:
    return await _kb_preview(user, target_id, payload, module="library", personal=False)


async def _execute_admin_library(user: dict, target_id: str, payload: dict, fresh: dict, preview: dict) -> dict:
    return await _kb_execute(user, target_id, payload, fresh, preview, module="library", personal=False)


async def _memory_state(memory_id: int, user_id: int | None = None) -> dict:
    sql = ("SELECT m.id,m.user_id,m.kind,m.content,m.source,m.hits,m.active,m.created_at,"
           "m.updated_at,u.username FROM memories m LEFT JOIN users u ON u.id=m.user_id "
           "WHERE m.id=?")
    params: list[Any] = [memory_id]
    if user_id is not None:
        sql += " AND m.user_id=?"
        params.append(user_id)
    row = await fetch_one(sql, tuple(params))
    if not row:
        raise APIError(404, "记忆不存在", MEMORY_NOT_FOUND)
    # 内容不进入预览/审计日志，只以长度与摘要作为版本依据
    version = _ver({"id": row["id"], "user_id": row["user_id"], "kind": row["kind"],
                    "content_len": len(str(row.get("content") or "")),
                    "content_hash": hashlib.sha256(str(row.get("content") or "").encode()).hexdigest()[:16],
                    "updated_at": row.get("updated_at"), "active": row.get("active")})
    return {"row": row, "version": version}


async def _memory_preview(user: dict, target_id: str, payload: dict, *, admin: bool) -> dict:
    try:
        mid = int(target_id)
    except Exception:
        raise APIError(404, "记忆不存在", MEMORY_NOT_FOUND)
    if admin:
        await _require_admin(user, "memory")
        state = await _memory_state(mid)
    else:
        state = await _memory_state(mid, int(user["id"]))
    row = state["row"]
    preview_content = str(row.get("content") or "").strip().replace("\n", " ")
    excerpt = preview_content[:60] + ("…" if len(preview_content) > 60 else "")
    owner = f"{row.get('username') or '用户 #' + str(row.get('user_id'))}"
    return {
        "title": "删除记忆",
        "object_name": excerpt or f"记忆 #{mid}",
        "impact_count": 1,
        "impact_scope": [f"删除归属账号 {owner} 的一条长期记忆", "后续对话不再使用该条记忆"],
        "summary": f"将删除这条长期记忆：{excerpt or '（空）'}",
        "irreversible_consequence": "记忆条目删除后无法恢复。",
        "risk": "high" if admin else "medium",
        "confirm_mode": "phrase" if admin else "ack",
        "confirm_phrase": "删除记忆" if admin else "",
        "confirm_hint": "请输入「删除记忆」以确认" if admin else "请勾选“我已了解后果”后确认",
        "object_version": state["version"],
        "_admin_row": {"user_id": row.get("user_id"), "username": row.get("username")},
    }


async def _preview_my_memory(user: dict, target_id: str, payload: dict) -> dict:
    return await _memory_preview(user, target_id, payload, admin=False)


async def _execute_my_memory(user: dict, target_id: str, payload: dict, fresh: dict, preview: dict) -> dict:
    mid = int(target_id)
    if not await memory.delete(mid):
        raise APIError(409, "记忆已被删除", DANGER_TARGET_MISSING)
    await db.audit(user, "memory.my.delete", target=str(mid))
    return {"ok": True, "deleted": "memory", "id": mid}


async def _preview_admin_memory(user: dict, target_id: str, payload: dict) -> dict:
    return await _memory_preview(user, target_id, payload, admin=True)


async def _execute_admin_memory(user: dict, target_id: str, payload: dict, fresh: dict, preview: dict) -> dict:
    mid = int(target_id)
    if not await memory.delete(mid):
        raise APIError(409, "记忆已被删除", DANGER_TARGET_MISSING)
    await db.audit(user, "memory.delete", target=str(mid))
    return {"ok": True, "deleted": "memory", "id": mid}


async def _clear_memory_state(user: dict) -> dict:
    row = await fetch_one(
        "SELECT COUNT(*) c, COALESCE(MAX(id),0) max_id, COALESCE(MAX(updated_at),0) last_at "
        "FROM memories WHERE user_id=?", (int(user["id"]),))
    count = int((row or {}).get("c") or 0)
    version = _ver({"count": count, "max_id": int((row or {}).get("max_id") or 0),
                    "last_at": (row or {}).get("last_at")})
    return {"count": count, "version": version}


async def _preview_my_memory_clear(user: dict, target_id: str, payload: dict) -> dict:
    st = await _clear_memory_state(user)
    return {
        "title": "清空我的记忆",
        "object_name": "当前账号的全部长期记忆",
        "impact_count": st["count"],
        "impact_scope": [f"删除 {st['count']} 条长期记忆", "后续对话不再自动带入这些记忆"],
        "summary": f"将清空当前账号保存的 {st['count']} 条长期记忆。",
        "irreversible_consequence": "清空后无法恢复；其他账号的记忆不受影响。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "清空全部记忆",
        "confirm_hint": "请输入「清空全部记忆」以确认",
        "object_version": st["version"],
    }


async def _execute_my_memory_clear(user: dict, target_id: str, payload: dict,
                                   fresh: dict, preview: dict) -> dict:
    st = await _clear_memory_state(user)
    removed = await memory.clear_for_user(int(user["id"]))
    await db.audit(user, "memory.my.clear", detail=f"{removed}")
    return {"ok": True, "removed": removed, "expected": st["count"]}


async def _key_state(key_id: int) -> dict:
    row = await fetch_one(
        "SELECT k.id,k.user_id,k.name,k.prefix,k.created_at,k.revoked,u.username,u.role "
        "FROM api_keys k JOIN users u ON u.id=k.user_id WHERE k.id=?", (key_id,))
    if not row:
        raise APIError(404, "密钥不存在或无权操作", APIKEY_NOT_FOUND)
    version = _ver({"id": row["id"], "user_id": row["user_id"], "name": row["name"],
                    "prefix": row["prefix"], "revoked": row["revoked"]})
    return {"row": row, "version": version}


async def _preview_api_key_revoke(user: dict, target_id: str, payload: dict) -> dict:
    try:
        key_id = int(target_id)
    except Exception:
        raise APIError(404, "密钥不存在或无权操作", APIKEY_NOT_FOUND)
    state = await _key_state(key_id)
    row = state["row"]
    owner = int(row.get("user_id") or 0)
    is_admin_manager = (int(user.get("id") or 0) == owner) or await _admin_can(user, "api")
    if not is_admin_manager:
        raise APIError(404, "密钥不存在或无权操作", APIKEY_NOT_FOUND)
    if int(row.get("revoked") or 0):
        raise APIError(409, "该密钥已经撤销", DANGER_TARGET_MISSING)
    return {
        "title": "撤销 API 密钥",
        "object_name": row.get("name") or f"密钥 #{key_id}",
        "impact_count": 1,
        "impact_scope": [f"撤销密钥「{row.get('name') or key_id}」（{row.get('prefix') or ''}…）",
                         f"归属账号：{row.get('username') or '#' + str(owner)}",
                         "使用该密钥的客户端会立即认证失败"],
        "summary": f"将永久撤销 API 密钥「{row.get('name') or key_id}」。",
        "irreversible_consequence": "密钥明文不会再次显示，撤销后无法恢复，只能重新创建。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "撤销密钥",
        "confirm_hint": "请输入「撤销密钥」以确认",
        "object_version": state["version"],
    }


async def _execute_api_key_revoke(user: dict, target_id: str, payload: dict,
                                  fresh: dict, preview: dict) -> dict:
    key_id = int(target_id)
    can_all = await _admin_can(user, "api")
    ok = await apikeys.revoke(user, key_id, all_users=can_all)
    if not ok:
        raise APIError(409, "密钥已撤销或无权操作", DANGER_TARGET_MISSING)
    await db.audit(user, "api_key.revoke", target=str(key_id))
    return {"ok": True, "revoked": "api_key", "id": key_id}


def _package_state(op: str, name: str) -> dict:
    try:
        path = backup.share_path(name) if op == "system.share.delete" else backup.backup_path(name)
    except backup.BackupError as exc:
        raise APIError(404, str(exc), DANGER_TARGET_MISSING) from exc
    st = path.stat()
    version = _ver({"name": name, "size": st.st_size, "mtime_ns": st.st_mtime_ns})
    return {"name": name, "size": int(st.st_size), "version": version}


def _size_text(n: int) -> str:
    if n >= 1024 * 1024:
        return f"{n / (1024 * 1024):.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n} B"


async def _preview_backup_delete(user: dict, target_id: str, payload: dict) -> dict:
    await _require_admin(user, "backup")
    name = target_id.strip()
    state = await run_in_threadpool(_package_state, "system.backup.delete", name)
    items = await run_in_threadpool(backup.packages)
    target = next((it for it in items if it.get("name") == name), {})
    kind = str(target.get("kind") or "backup")
    same_kind = [it for it in items if it.get("kind") == kind]
    scope = [f"删除{backup.KIND_LABELS.get(kind, '备份/迁移')}包 {name}",
             f"文件大小：{_size_text(state['size'])}",
             f"所在目录：{backup.KIND_DIRS.get(kind, backup.BACKUP_DIR)}",
             "不会影响当前正在运行的数据；已暂存等待确认的恢复包使用独立副本，不受影响"]
    if len(same_kind) <= 1:
        scope.append(("这是当前唯一的整库备份；删除后本地将没有可用整库备份可恢复"
                      if kind == "backup" else
                      "这是当前唯一的该类迁移/分享包；删除后本地无法再次下载该包"))
    else:
        scope.append(f"同类包剩余 {len(same_kind) - 1} 份")
    return {
        "title": "删除备份包",
        "object_name": name,
        "impact_count": 1,
        "impact_scope": scope,
        "summary": f"将永久删除{backup.KIND_LABELS.get(kind, '备份/迁移')}包 {name}（{_size_text(state['size'])}）。",
        "irreversible_consequence": "备份包删除后无法从工作台恢复；如无其他副本将永久丢失。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "删除备份",
        "confirm_hint": "请输入「删除备份」以确认",
        "object_version": state["version"],
    }


async def _execute_backup_delete(user: dict, target_id: str, payload: dict,
                                 fresh: dict, preview: dict) -> dict:
    await _require_admin(user, "backup")
    name = target_id.strip()
    await run_in_threadpool(backup.delete_backup, name)
    await db.audit(user, "system.backup.delete", name)
    return {"ok": True, "deleted": "backup", "name": name}


async def _preview_share_delete(user: dict, target_id: str, payload: dict) -> dict:
    await _require_admin(user, "share")
    name = target_id.strip()
    state = await run_in_threadpool(_package_state, "system.share.delete", name)
    return {
        "title": "删除分享包",
        "object_name": name,
        "impact_count": 1,
        "impact_scope": [f"删除分享包 {name}", f"文件大小：{_size_text(state['size'])}",
                         "已下载的副本不受影响"],
        "summary": f"将永久删除分享包 {name}（{_size_text(state['size'])}）。",
        "irreversible_consequence": "分享包删除后无法恢复，也无法继续从本机下载。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "删除分享包",
        "confirm_hint": "请输入「删除分享包」以确认",
        "object_version": state["version"],
    }


async def _execute_share_delete(user: dict, target_id: str, payload: dict,
                                fresh: dict, preview: dict) -> dict:
    await _require_admin(user, "share")
    name = target_id.strip()
    await run_in_threadpool(backup.delete_share, name)
    await db.audit(user, "system.share.delete", name)
    return {"ok": True, "deleted": "share_package", "name": name}


async def _preview_restore(user: dict, target_id: str, payload: dict) -> dict:
    await _require_admin(user, "backup")
    meta = await run_in_threadpool(backup.get_staged_restore, target_id)
    if not meta:
        raise APIError(404, "恢复暂存包不存在、已过期或内容已变化", DANGER_TARGET_MISSING)
    manifest = meta.get("manifest") or {}
    version = str(meta.get("sha256") or "")
    return {
        "title": "恢复备份并覆盖当前数据",
        "object_name": meta.get("filename") or target_id,
        "impact_count": int(meta.get("size") or 0),
        "impact_scope": [
            f"用备份包 {meta.get('filename')} 覆盖当前工作台数据库",
            "同时替换 secret.key、config.json 等配置文件（如备份中包含）",
            f"备份格式版本 {manifest.get('format_version')}，应用版本 {manifest.get('app_version') or '未知'}",
            "恢复前自动创建安全备份；恢复后需要重启服务",
        ],
        "summary": "将把当前数据库和配置文件替换为该备份包内容，当前业务数据会被覆盖。",
        "irreversible_consequence": "覆盖完成后当前数据只能从恢复前安全备份中找回；恢复中断时会自动回滚到安全备份。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "恢复数据",
        "confirm_hint": "请输入「恢复数据」以确认",
        "object_version": version,
    }


async def _execute_restore(user: dict, target_id: str, payload: dict,
                           fresh: dict, preview: dict) -> dict:
    await _require_admin(user, "backup")
    try:
        result = await run_in_threadpool(backup.restore_staged_backup, target_id)
    except backup.BackupError as exc:
        raise APIError(400, str(exc), DANGER_TARGET_MISSING) from exc
    await run_in_threadpool(backup.discard_staged_restore, target_id)
    await db.audit(user, "system.restore", target_id, str(result.get("safety_backup") or ""))
    return {**result, "stage_id": target_id}


async def _preview_message_truncate(user: dict, target_id: str, payload: dict) -> dict:
    try:
        cid_s, mid_s = target_id.split(":", 1)
        cid, mid = int(cid_s), int(mid_s)
    except Exception:
        raise APIError(400, "消息截断目标不合法", DANGER_TARGET_MISSING)
    conv = await fetch_one("SELECT id,user_id,title FROM conversations WHERE id=? AND user_id=?",
                           (cid, int(user["id"])))
    if not conv:
        raise APIError(404, "对话不存在", CONVERSATION_NOT_FOUND)
    hit = await fetch_one("SELECT id,role FROM messages WHERE id=? AND conversation_id=?", (mid, cid))
    if not hit:
        raise APIError(404, "消息不存在", MESSAGE_NOT_FOUND)
    if hit["role"] != "user":
        raise APIError(400, "只能从用户消息处重发", MESSAGE_ROLE_INVALID)
    cnt = await fetch_one(
        "SELECT COUNT(*) c, COALESCE(MAX(id),0) mx FROM messages WHERE conversation_id=? AND id>=?",
        (cid, mid))
    count = int((cnt or {}).get("c") or 0)
    version = _ver({"cid": cid, "mid": mid, "count": count, "max": int((cnt or {}).get("mx") or 0)})
    return {
        "title": "截断消息并重发",
        "object_name": f"{conv.get('title') or '未命名对话'} / 消息 #{mid}",
        "impact_count": count,
        "impact_scope": [f"删除消息 #{mid} 及其后共 {count} 条消息", "随后由前端重新发送编辑后的内容"],
        "summary": f"将永久删除该会话从消息 #{mid} 起的 {count} 条消息。",
        "irreversible_consequence": "被删除的消息内容无法恢复。",
        "risk": "medium",
        "confirm_mode": "ack",
        "confirm_phrase": "",
        "confirm_hint": "请勾选“我已了解后果”后确认",
        "object_version": version,
    }


async def _execute_message_truncate(user: dict, target_id: str, payload: dict,
                                    fresh: dict, preview: dict) -> dict:
    cid_s, mid_s = target_id.split(":", 1)
    cid, mid = int(cid_s), int(mid_s)
    conv = await fetch_one("SELECT id FROM conversations WHERE id=? AND user_id=?",
                           (cid, int(user["id"])))
    if not conv:
        raise APIError(409, "对话已不存在", CONVERSATION_NOT_FOUND)
    async with write_transaction() as conn:
        cur = await conn.execute(
            "SELECT COUNT(*) c FROM messages WHERE conversation_id=? AND id>=?", (cid, mid))
        row = await cur.fetchone()
        deleted = int(row["c"] if row else 0)
        await conn.execute("DELETE FROM messages WHERE conversation_id=? AND id>=?", (cid, mid))
    return {"ok": True, "deleted_from": mid, "deleted_count": deleted}


async def _preview_messages_clear(user: dict, target_id: str, payload: dict) -> dict:
    try:
        cid = int(target_id)
    except Exception:
        raise APIError(404, "对话不存在", CONVERSATION_NOT_FOUND)
    conv = await fetch_one("SELECT id,user_id,title FROM conversations WHERE id=? AND user_id=?",
                           (cid, int(user["id"])))
    if not conv:
        raise APIError(404, "对话不存在", CONVERSATION_NOT_FOUND)
    title = str(conv.get("title") or "未命名对话")
    cnt = await fetch_one("SELECT COUNT(*) c, COALESCE(MAX(id),0) mx FROM messages WHERE conversation_id=?",
                          (cid,))
    count = int((cnt or {}).get("c") or 0)
    version = _ver({"cid": cid, "count": count, "max": int((cnt or {}).get("mx") or 0)})
    return {
        "title": "清空会话消息",
        "object_name": f"{title}（会话 #{cid}）",
        "impact_count": count,
        "impact_scope": [f"清空会话 #{cid}「{title}」内的全部 {count} 条消息",
                         "会话本身、标题和设置保留在对话列表中",
                         "消息内容永久删除，无法恢复"],
        "summary": f"将永久清空会话「{title}」中的 {count} 条消息。",
        "irreversible_consequence": "清空后消息内容无法恢复；其他会话不受影响。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "清空会话消息",
        "confirm_hint": "请输入「清空会话消息」以确认",
        "object_version": version,
    }


async def _execute_messages_clear(user: dict, target_id: str, payload: dict,
                                  fresh: dict, preview: dict) -> dict:
    cid = int(target_id)
    conv = await fetch_one("SELECT id FROM conversations WHERE id=? AND user_id=?",
                           (cid, int(user["id"])))
    if not conv:
        raise APIError(409, "对话已不存在", CONVERSATION_NOT_FOUND)
    async with write_transaction() as conn:
        cur = await conn.execute("SELECT COUNT(*) c FROM messages WHERE conversation_id=?", (cid,))
        row = await cur.fetchone()
        deleted = int(row["c"] if row else 0)
        await conn.execute("DELETE FROM messages WHERE conversation_id=?", (cid,))
    await db.audit(user, "chat.messages.clear", target=str(cid), detail=f"deleted={deleted}")
    return {"ok": True, "cleared": "messages", "deleted_count": deleted}


async def _preview_revoke_others(user: dict, target_id: str, payload: dict) -> dict:
    row = await fetch_one(
        "SELECT COUNT(*) c FROM sessions WHERE user_id=? AND revoked=0 AND id<>?",
        (int(user["id"]), int(user.get("sid") or 0)))
    count = int((row or {}).get("c") or 0)
    version = _ver({"uid": int(user["id"]), "sid": int(user.get("sid") or 0), "count": count})
    return {
        "title": "退出其他设备",
        "object_name": user.get("username") or "当前账号",
        "impact_count": count,
        "impact_scope": [f"撤销当前账号其他设备上的 {count} 个登录会话", "当前设备会话保持登录"],
        "summary": f"将退出其他设备上的 {count} 个登录会话。",
        "irreversible_consequence": "其他设备需要重新登录；未保存的临时页面状态可能丢失。",
        "risk": "medium",
        "confirm_mode": "ack",
        "confirm_phrase": "",
        "confirm_hint": "请勾选“我已了解后果”后确认",
        "object_version": version,
    }


async def _execute_revoke_others(user: dict, target_id: str, payload: dict,
                                 fresh: dict, preview: dict) -> dict:
    from ..security import revoke_user_sessions
    await revoke_user_sessions(int(user["id"]), keep_sid=user.get("sid"))
    return {"ok": True, "revoked": "other_sessions"}


async def _preview_session_revoke(user: dict, target_id: str, payload: dict) -> dict:
    await _require_admin(user, "users")
    try:
        sid = int(target_id)
    except Exception:
        raise APIError(404, "会话不存在", USER_NOT_FOUND)
    row = await fetch_one(
        "SELECT s.id,s.user_id,s.created_at,s.expires_at,s.ip,s.revoked,"
        "u.username,u.role,u.admin_role_id,u.disabled FROM sessions s "
        "JOIN users u ON u.id=s.user_id WHERE s.id=?", (sid,))
    if not row:
        raise APIError(404, "会话不存在", USER_NOT_FOUND)
    ctx = await resolve_admin_role_context(user)
    if row.get("role") == "admin":
        target_role = await fetch_one(
            "SELECT id,name,permissions,is_super FROM admin_roles WHERE id=?",
            (int(row.get("admin_role_id") or 0),))
        if not ctx.is_super:
            if not row.get("admin_role_id") or not target_role:
                raise APIError(403, "不能操作未绑定有效角色的管理员账号，请联系系统超级管理员",
                               SUPER_ADMIN_ACCOUNT_PROTECTED)
            if target_role.get("is_super"):
                raise APIError(403, "不能操作系统超级管理员账号", SUPER_ADMIN_ACCOUNT_PROTECTED)
            from ..security import effective_role_permissions
            if not set(effective_role_permissions(target_role)).issubset(set(ctx.permissions or [])):
                raise APIError(403, "不能操作权限高于自己的管理员账号", SUPER_ADMIN_ACCOUNT_PROTECTED)
    live = not bool(row.get("revoked"))
    return {
        "title": "强制下线登录会话",
        "object_name": f"{row.get('username') or row.get('user_id')} / 会话 #{sid}",
        "impact_count": 1 if live else 0,
        "impact_scope": [
            f"撤销用户「{row.get('username') or row.get('user_id')}」的登录会话 #{sid}",
            "该会话的登录令牌立即失效，需要重新登录" if live else "该会话已处于退出状态，本次不会产生新的变更",
            "不会删除账号、对话记录或其他业务数据",
            "如果这是当前管理员自己的会话，执行后当前页面也会退出登录",
        ],
        "summary": (f"将强制下线用户「{row.get('username')}」的会话 #{sid}。" if live
                    else f"会话 #{sid} 已退出，无需重复撤销。"),
        "irreversible_consequence": "被撤销的会话需要重新登录；未保存的临时页面状态可能丢失。",
        "risk": "medium",
        "confirm_mode": "ack",
        "confirm_phrase": "",
        "confirm_hint": "请勾选“我已了解后果”后确认",
        "object_version": _ver(row),
    }


async def _execute_session_revoke(user: dict, target_id: str, payload: dict,
                                  fresh: dict, preview: dict) -> dict:
    await _require_admin(user, "users")
    sid = int(target_id)
    async with write_transaction() as conn:
        await conn.execute("UPDATE sessions SET revoked=1 WHERE id=?", (sid,))
    await db.audit(user, "session.revoke", str(sid), f"op=admin.session.revoke preview={preview.get('preview_id', '')}")
    return {"ok": True, "revoked": "session", "session_id": sid}


async def _preview_admin_delete_generic(user: dict, target_id: str, payload: dict,
                                        *, module: str, table: str, title: str, name_col: str) -> dict:
    await _require_admin(user, module)
    try:
        rid = int(target_id)
    except Exception:
        raise APIError(404, f"{title}不存在", DANGER_TARGET_MISSING)
    row = await fetch_one(f"SELECT * FROM {table} WHERE id=?", (rid,))
    if not row:
        raise APIError(404, f"{title}不存在", DANGER_TARGET_MISSING)
    name = str(row.get(name_col) or rid)
    return {
        "title": f"删除{title}",
        "object_name": name,
        "impact_count": 1,
        "impact_scope": [f"永久删除{title}「{name}」", "删除后无法恢复"],
        "summary": f"将永久删除{title}「{name}」。",
        "irreversible_consequence": f"{title}删除后无法恢复，相关引用可能失效。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": f"删除{title}",
        "confirm_hint": f"请输入「删除{title}」以确认",
        "object_version": _ver(row),
    }


async def _execute_admin_delete_generic(user: dict, target_id: str, payload: dict,
                                        *, module: str, table: str, title: str) -> dict:
    await _require_admin(user, module)
    rid = int(target_id)
    await execute(f"DELETE FROM {table} WHERE id=?", (rid,))
    return {"ok": True, "deleted": table, "id": rid}


async def _preview_provider_delete(user, target_id, payload):
    return await _preview_admin_delete_generic(
        user, target_id, payload, module="providers", table="providers",
        title="供应商", name_col="name")


async def _execute_provider_delete(user, target_id, payload, fresh, preview):
    return await _execute_admin_delete_generic(
        user, target_id, payload, module="providers", table="providers", title="供应商")


async def _preview_provider_disable(user: dict, target_id: str, payload: dict) -> dict:
    await _require_admin(user, "providers")
    try:
        rid = int(target_id)
    except Exception:
        raise APIError(404, "供应商不存在", DANGER_TARGET_MISSING)
    row = await fetch_one("SELECT * FROM providers WHERE id=?", (rid,))
    if not row:
        raise APIError(404, "供应商不存在", DANGER_TARGET_MISSING)
    if not int(row.get("enabled") or 0):
        raise APIError(409, "供应商已处于停用状态", DANGER_TARGET_MISSING)
    name = str(row.get("name") or rid)
    return {
        "title": "停用供应商",
        "object_name": name,
        "impact_count": 1,
        "impact_scope": [f"停用供应商「{name}」", "依赖该供应商的模型调用将不可用"],
        "summary": f"将停用供应商「{name}」，其模型调用会失败，直到重新启用。",
        "irreversible_consequence": "停用后需人工重新启用才能恢复该供应商调用。",
        "risk": "medium",
        "confirm_mode": "ack",
        "confirm_phrase": "",
        "confirm_hint": "请勾选“我已了解后果”后确认",
        "object_version": _ver(row),
    }


async def _execute_provider_disable(user, target_id, payload, fresh, preview):
    await _require_admin(user, "providers")
    rid = int(target_id)
    await execute("UPDATE providers SET enabled=0 WHERE id=?", (rid,))
    return {"ok": True, "disabled": "provider", "id": rid}


async def _preview_route_delete(user, target_id, payload):
    return await _preview_admin_delete_generic(
        user, target_id, payload, module="routes", table="routes",
        title="路由规则", name_col="name")


async def _execute_route_delete(user, target_id, payload, fresh, preview):
    return await _execute_admin_delete_generic(
        user, target_id, payload, module="routes", table="routes", title="路由规则")


async def _preview_group_delete(user: dict, target_id: str, payload: dict) -> dict:
    await _require_admin(user, "users")
    try:
        gid = int(target_id)
    except Exception:
        raise APIError(404, "用户组不存在", USER_GROUP_NOT_FOUND)
    row = await fetch_one("SELECT * FROM user_groups WHERE id=?", (gid,))
    if not row:
        raise APIError(404, "用户组不存在", USER_GROUP_NOT_FOUND)
    members = await fetch_one("SELECT COUNT(*) c FROM users WHERE group_id=?", (gid,))
    children = await fetch_one("SELECT COUNT(*) c FROM user_groups WHERE parent_id=?", (gid,))
    mc, cc = int((members or {}).get("c") or 0), int((children or {}).get("c") or 0)
    return {
        "title": "删除用户组",
        "object_name": row.get("name") or gid,
        "impact_count": 1 + mc + cc,
        "impact_scope": [f"删除用户组「{row.get('name')}」", f"{mc} 个用户将变为未分组",
                         f"{cc} 个子组的上级关系将清空"],
        "summary": f"将删除用户组「{row.get('name')}」，影响 {mc} 个用户和 {cc} 个子组。",
        "irreversible_consequence": "用户组删除后无法恢复。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "删除用户组",
        "confirm_hint": "请输入「删除用户组」以确认",
        "object_version": _ver({"row": row, "members": mc, "children": cc}),
    }


async def _execute_group_delete(user: dict, target_id: str, payload: dict,
                                fresh: dict, preview: dict) -> dict:
    await _require_admin(user, "users")
    gid = int(target_id)
    async with write_transaction() as conn:
        await conn.execute("UPDATE users SET group_id=NULL WHERE group_id=?", (gid,))
        await conn.execute("UPDATE user_groups SET parent_id=NULL WHERE parent_id=?", (gid,))
        await conn.execute("DELETE FROM user_groups WHERE id=?", (gid,))
    return {"ok": True, "deleted": "group", "id": gid}


async def _preview_role_delete(user: dict, target_id: str, payload: dict) -> dict:
    await _require_admin(user, "users")
    try:
        rid = int(target_id)
    except Exception:
        raise APIError(404, "管理员角色不存在", ADMIN_ROLE_NOT_FOUND)
    row = await fetch_one("SELECT * FROM admin_roles WHERE id=?", (rid,))
    if not row:
        raise APIError(404, "管理员角色不存在", ADMIN_ROLE_NOT_FOUND)
    if row.get("is_super"):
        raise APIError(403, "系统超级角色只能通过本机 CLI 维护", SYSTEM_ROLE_IMMUTABLE)
    ctx = await resolve_admin_role_context(user)
    if not ctx.is_super:
        from ..security import effective_role_permissions
        if not set(effective_role_permissions(row)).issubset(set(ctx.permissions or [])):
            raise APIError(403, "不能修改权限高于自己的管理员角色", ADMIN_ROLE_GRANT_DENIED)
    members = await fetch_one("SELECT COUNT(*) c FROM users WHERE admin_role_id=?", (rid,))
    mc = int((members or {}).get("c") or 0)
    if mc:
        raise APIError(400, f"还有 {mc} 名管理员绑定该角色，请先移除绑定", ADMIN_ROLE_IN_USE)
    return {
        "title": "删除管理员角色",
        "object_name": row.get("name") or rid,
        "impact_count": 1,
        "impact_scope": [f"删除管理员角色「{row.get('name')}」", "当前没有管理员绑定该角色"],
        "summary": f"将永久删除管理员角色「{row.get('name')}」。",
        "irreversible_consequence": "角色删除后无法恢复，需要重新创建并分配权限。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "删除管理员角色",
        "confirm_hint": "请输入「删除管理员角色」以确认",
        "object_version": _ver(row),
    }


async def _execute_role_delete(user: dict, target_id: str, payload: dict,
                               fresh: dict, preview: dict) -> dict:
    await _require_admin(user, "users")
    rid = int(target_id)
    async with write_transaction() as conn:
        cur = await conn.execute("SELECT COUNT(*) c FROM users WHERE admin_role_id=?", (rid,))
        row = await cur.fetchone()
        if int(row["c"] if row else 0):
            raise APIError(400, "还有管理员绑定该角色，请先在用户页移除", ADMIN_ROLE_IN_USE)
        await conn.execute("DELETE FROM admin_roles WHERE id=?", (rid,))
    return {"ok": True, "deleted": "admin_role", "id": rid}


async def _preview_user_delete(user: dict, target_id: str, payload: dict) -> dict:
    await _require_admin(user, "users")
    try:
        uid = int(target_id)
    except Exception:
        raise APIError(404, "用户不存在", USER_NOT_FOUND)
    if uid == int(user["id"]):
        raise APIError(400, "不能删除自己", SELF_OPERATION_DENIED)
    target = await fetch_one("SELECT * FROM users WHERE id=?", (uid,))
    if not target:
        raise APIError(404, "用户不存在", USER_NOT_FOUND)
    ctx = await resolve_admin_role_context(user)
    target_role = None
    if target.get("role") == "admin":
        target_role = await fetch_one("SELECT * FROM admin_roles WHERE id=?",
                                      (target.get("admin_role_id") or 0,))
        if not ctx.is_super:
            from ..security import effective_role_permissions
            if not target.get("admin_role_id") or not target_role:
                raise APIError(403, "不能操作未绑定有效角色的管理员账号，请联系系统超级管理员",
                               SUPER_ADMIN_ACCOUNT_PROTECTED)
            if target_role.get("is_super"):
                raise APIError(403, "不能操作系统超级管理员账号", SUPER_ADMIN_ACCOUNT_PROTECTED)
            if not set(effective_role_permissions(target_role)).issubset(set(ctx.permissions or [])):
                raise APIError(403, "不能操作权限高于自己的管理员账号", SUPER_ADMIN_ACCOUNT_PROTECTED)
        if target_role and target_role.get("is_super"):
            last = await fetch_one(
                "SELECT COUNT(*) c FROM users u JOIN admin_roles r ON u.admin_role_id=r.id "
                "WHERE u.role='admin' AND u.id<>? AND COALESCE(u.disabled,0)=0 AND r.is_super=1",
                (uid,))
            if int((last or {}).get("c") or 0) == 0:
                raise APIError(400, "至少要保留一个启用的系统超级管理员", LAST_SUPER_ADMIN_REQUIRED)
    convs = await fetch_one("SELECT COUNT(*) c FROM conversations WHERE user_id=?", (uid,))
    keys = await fetch_one("SELECT COUNT(*) c FROM api_keys WHERE user_id=?", (uid,))
    cc, kc = int((convs or {}).get("c") or 0), int((keys or {}).get("c") or 0)
    return {
        "title": "删除用户",
        "object_name": target.get("username") or uid,
        "impact_count": 1 + cc + kc,
        "impact_scope": [f"删除用户「{target.get('username')}」", f"同时删除 {cc} 个对话和 {kc} 个 API Key",
                         "撤销该用户的全部登录会话"],
        "summary": f"将永久删除用户「{target.get('username')}」及其会话、API Key。",
        "irreversible_consequence": "用户及其个人数据删除后无法恢复。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "删除用户",
        "confirm_hint": "请输入「删除用户」以确认",
        "object_version": _ver({"row": target, "convs": cc, "keys": kc}),
    }


async def _execute_user_delete(user: dict, target_id: str, payload: dict,
                               fresh: dict, preview: dict) -> dict:
    await _require_admin(user, "users")
    uid = int(target_id)
    if uid == int(user["id"]):
        raise APIError(400, "不能删除自己", SELF_OPERATION_DENIED)
    async with write_transaction() as conn:
        await conn.execute("UPDATE api_keys SET revoked=1 WHERE user_id=?", (uid,))
        await conn.execute("UPDATE sessions SET revoked=1 WHERE user_id=?", (uid,))
        await conn.execute("UPDATE user_groups SET leader_id=NULL WHERE leader_id=?", (uid,))
        await conn.execute("DELETE FROM users WHERE id=?", (uid,))
    return {"ok": True, "deleted": "user", "id": uid}


def _db_error(exc: Exception, *, missing: bool = False) -> APIError:
    if isinstance(exc, APIError):
        return exc
    code = "danger_target_missing" if missing else "danger_target_missing"
    return APIError(404 if missing else 400, str(exc), code)


async def _db_conn_info(conn_id: str) -> dict:
    try:
        rec = await run_in_threadpool(dba._connection, conn_id)
    except Exception as exc:
        raise APIError(404, str(exc), DANGER_TARGET_MISSING) from exc
    return {k: rec.get(k) for k in ("id", "name", "engine", "path", "database")}


async def _db_table_info(conn_id: str, table: str) -> dict:
    try:
        schema = await run_in_threadpool(dba.table_schema, conn_id, table)
        tables = await run_in_threadpool(dba.list_tables, conn_id)
    except Exception as exc:
        raise APIError(404, str(exc), DANGER_TARGET_MISSING) from exc
    for item in tables:
        if item.get("name") == table:
            if item.get("kind") == "view":
                raise APIError(400, "视图不能执行这个操作", DANGER_TARGET_MISSING)
            return {"schema": schema, "table": item, "tables": tables}
    raise APIError(404, f"表 {table} 不存在", DANGER_TARGET_MISSING)


def _db_split_target(target_id: str) -> tuple[str, str]:
    if "::" not in target_id:
        raise APIError(400, "数据库目标不合法", DANGER_TARGET_MISSING)
    conn_id, table = target_id.split("::", 1)
    if not conn_id or not table:
        raise APIError(400, "数据库目标不合法", DANGER_TARGET_MISSING)
    return conn_id, table


async def _preview_db_truncate(user: dict, target_id: str, payload: dict) -> dict:
    await _require_admin(user, "database")
    conn_id, table = _db_split_target(target_id)
    info = await _db_conn_info(conn_id)
    tbl = await _db_table_info(conn_id, table)
    rows = int(tbl["table"].get("rows") or 0)
    cols = [c.get("name") for c in (tbl["schema"].get("columns") or [])]
    return {
        "title": "清空数据表",
        "object_name": f"{info.get('name')} / {table}",
        "impact_count": rows,
        "impact_scope": [f"目标数据库：{info.get('name')}（{info.get('engine')}）",
                         f"清空数据表 {table} 的全部 {rows} 行数据", "表结构与索引保留；自增序列会重置",
                         "本地 SQLite 会先自动生成安全快照"],
        "summary": f"将清空表 {table} 中的 {rows} 行数据。",
        "irreversible_consequence": "表数据被清空后无法撤销，只能尝试从自动安全快照恢复。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": table,
        "confirm_hint": f"请输入完整表名「{table}」以确认",
        "object_version": _ver({"conn": info, "table": table, "rows": rows, "cols": cols}),
    }


async def _execute_db_truncate(user, target_id, payload, fresh, preview):
    await _require_admin(user, "database")
    conn_id, table = _db_split_target(target_id)
    try:
        result = await run_in_threadpool(dba.truncate_table, conn_id, table, table)
    except Exception as exc:
        raise APIError(400, str(exc), DANGER_TARGET_MISSING) from exc
    return result


async def _preview_db_drop(user: dict, target_id: str, payload: dict) -> dict:
    await _require_admin(user, "database")
    conn_id, table = _db_split_target(target_id)
    try:
        await run_in_threadpool(dba._guard_local_table, conn_id, table)
    except Exception as exc:
        raise APIError(400, str(exc), DANGER_TARGET_MISSING) from exc
    info = await _db_conn_info(conn_id)
    tbl = await _db_table_info(conn_id, table)
    rows = int(tbl["table"].get("rows") or 0)
    return {
        "title": "删除数据表",
        "object_name": f"{info.get('name')} / {table}",
        "impact_count": rows,
        "impact_scope": [f"目标数据库：{info.get('name')}（{info.get('engine')}）",
                         f"删除表 {table} 及其中 {rows} 行数据", "表结构与索引一并删除",
                         "本地 SQLite 会先自动生成安全快照"],
        "summary": f"将永久删除表 {table}（含 {rows} 行）。",
        "irreversible_consequence": "表结构及数据删除后无法通过界面撤销。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": table,
        "confirm_hint": f"请输入完整表名「{table}」以确认",
        "object_version": _ver({"conn": info, "table": table, "rows": rows,
                                "schema": tbl["schema"]}),
    }


async def _execute_db_drop(user, target_id, payload, fresh, preview):
    await _require_admin(user, "database")
    conn_id, table = _db_split_target(target_id)
    try:
        result = await run_in_threadpool(dba.drop_table, conn_id, table, table)
    except Exception as exc:
        raise APIError(400, str(exc), DANGER_TARGET_MISSING) from exc
    return result


async def _preview_db_rename(user: dict, target_id: str, payload: dict) -> dict:
    await _require_admin(user, "database")
    conn_id, table = _db_split_target(target_id)
    new_name = str(payload.get("new_name") or "").strip()
    if not new_name:
        raise APIError(400, "请填写新表名", DANGER_TARGET_MISSING)
    info = await _db_conn_info(conn_id)
    tbl = await _db_table_info(conn_id, table)
    try:
        dba._admin_table_name(new_name)
        await run_in_threadpool(dba._guard_local_table, conn_id, table)
        existing = await run_in_threadpool(dba.list_tables, conn_id)
    except Exception as exc:
        raise APIError(400, str(exc), DANGER_TARGET_MISSING) from exc
    if any(x.get("name") == new_name for x in existing):
        raise APIError(409, f"目标表名 {new_name} 已存在", DANGER_TARGET_MISSING)
    rows = int(tbl["table"].get("rows") or 0)
    return {
        "title": "重命名数据表",
        "object_name": f"{info.get('name')} / {table} → {new_name}",
        "impact_count": rows,
        "impact_scope": [f"将表 {table} 重命名为 {new_name}", "表数据保留，但依赖旧表名的代码/查询会失效"],
        "summary": f"将表 {table} 重命名为 {new_name}。",
        "irreversible_consequence": "改名会影响依赖旧表名的程序与查询，需再次改名才能恢复。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "重命名数据表",
        "confirm_hint": "请输入「重命名数据表」以确认",
        "object_version": _ver({"conn": info, "table": table, "new_name": new_name,
                                "rows": rows, "schema": tbl["schema"]}),
    }


async def _execute_db_rename(user, target_id, payload, fresh, preview):
    await _require_admin(user, "database")
    conn_id, table = _db_split_target(target_id)
    new_name = str(payload.get("new_name") or "").strip()
    try:
        return await run_in_threadpool(dba.rename_table, conn_id, table, new_name)
    except Exception as exc:
        raise APIError(400, str(exc), DANGER_TARGET_MISSING) from exc


async def _preview_db_row_delete(user: dict, target_id: str, payload: dict) -> dict:
    await _require_admin(user, "database")
    conn_id, table = _db_split_target(target_id)
    key = str(payload.get("key") or "")
    if not key:
        raise APIError(400, "缺少要删除的行主键", DANGER_TARGET_MISSING)
    info = await _db_conn_info(conn_id)
    try:
        got = await run_in_threadpool(dba.get_row, conn_id, table, key)
    except Exception as exc:
        raise APIError(404, str(exc), DANGER_TARGET_MISSING) from exc
    row = got.get("row") or {}
    safe_row = {k: v for k, v in row.items() if k != "_key"}
    return {
        "title": "删除数据行",
        "object_name": f"{info.get('name')} / {table} 主键={key[:80]}",
        "impact_count": 1,
        "impact_scope": [f"目标数据库：{info.get('name')}（{info.get('engine')}）",
                         f"从表 {table} 中删除 1 行", f"主键：{key[:160]}"],
        "summary": f"将从表 {table} 删除 1 行数据（主键 {key[:80]}）。",
        "irreversible_consequence": "删除后该行数据无法通过界面恢复。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "删除数据行",
        "confirm_hint": "请输入「删除数据行」以确认",
        "object_version": _ver({"conn": info, "table": table, "key": key, "row": safe_row}),
    }


async def _execute_db_row_delete(user, target_id, payload, fresh, preview):
    await _require_admin(user, "database")
    conn_id, table = _db_split_target(target_id)
    key = str(payload.get("key") or "")
    try:
        result = await run_in_threadpool(dba.delete_row, conn_id, table, key)
    except Exception as exc:
        raise APIError(409, str(exc), DANGER_TARGET_MISSING) from exc
    return {**result, "table": table, "key": key[:80]}


async def _preview_db_query_write(user: dict, target_id: str, payload: dict) -> dict:
    await _require_admin(user, "database")
    conn_id = target_id.strip() or "local"
    info = await _db_conn_info(conn_id)
    sql = str(payload.get("sql") or "").strip()
    if not sql:
        raise APIError(400, "请输入 SQL", DANGER_TARGET_MISSING)
    if ";" in sql.rstrip(";"):
        raise APIError(400, "一次只执行一条 SQL；请删掉多余的分号后再试", DANGER_TARGET_MISSING)
    tables = await run_in_threadpool(dba.list_tables, conn_id)
    # danger_operations / audit_logs 会被预览与审计自身写入，不能纳入版本快照
    volatile = {"danger_operations", "audit_logs"}
    schema_sig = [{"name": t.get("name"), "kind": t.get("kind"),
                   "rows": None if t.get("name") in volatile else t.get("rows")}
                  for t in tables]
    return {
        "title": "执行写 SQL",
        "object_name": f"{info.get('name')}（{info.get('engine')}）",
        "impact_count": 0,
        "impact_scope": [f"目标数据库：{info.get('name')}（{info.get('engine')}）",
                         "直接执行一条可写 SQL，可能修改/删除/清空任意表数据或结构",
                         "影响行数/对象无法可靠预估，以实际执行结果为准"],
        "summary": "将直接在目标数据库执行一条写 SQL；影响范围不可预估。",
        "irreversible_consequence": "SQL 可能造成不可逆的数据或结构变化，执行前请确认已有备份。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "执行写操作",
        "confirm_hint": "请输入「执行写操作」以确认",
        "object_version": _ver({"conn": info, "sql": sql, "schema": schema_sig}),
    }


async def _execute_db_query_write(user, target_id, payload, fresh, preview):
    await _require_admin(user, "database")
    conn_id = target_id.strip() or "local"
    sql = str(payload.get("sql") or "").strip()
    try:
        return await run_in_threadpool(dba.run_query, conn_id, sql, True, 100)
    except Exception as exc:
        raise APIError(400, str(exc), DANGER_TARGET_MISSING) from exc


async def _preview_db_vacuum(user: dict, target_id: str, payload: dict) -> dict:
    await _require_admin(user, "database")
    conn_id = target_id.strip() or "local"
    info = await _db_conn_info(conn_id)
    if info.get("engine") != "sqlite":
        raise APIError(400, "空间整理目前只对 SQLite 开放", DANGER_TARGET_MISSING)
    try:
        path = Path(str(info.get("path") or ""))
        st = path.stat()
    except Exception as exc:
        raise APIError(404, "数据库文件不可访问", DANGER_TARGET_MISSING) from exc
    size = int(st.st_size)
    return {
        "title": "整理 SQLite 数据库（VACUUM）",
        "object_name": f"{info.get('name')}（{path.name}）",
        "impact_count": 0,
        "impact_scope": [f"重建数据库文件 {path.name}，当前大小 {size} 字节",
                         "期间会锁定数据库，不要同时写入或关闭服务",
                         "释放空闲页，不改变业务数据"],
        "summary": "将执行 VACUUM 重建 SQLite 文件并释放空闲空间。",
        "irreversible_consequence": "VACUUM 本身不删除业务数据，但重建期间中断可能影响可用性，请先备份。",
        "risk": "medium",
        "confirm_mode": "ack",
        "confirm_phrase": "",
        "confirm_hint": "请勾选“我已了解后果”后确认",
        "object_version": _ver({"conn": info, "size": size, "mtime": st.st_mtime}),
    }


async def _execute_db_vacuum(user, target_id, payload, fresh, preview):
    await _require_admin(user, "database")
    conn_id = target_id.strip() or "local"
    try:
        return await run_in_threadpool(dba.vacuum, conn_id)
    except Exception as exc:
        raise APIError(400, str(exc), DANGER_TARGET_MISSING) from exc


async def _preview_db_repair_fk(user: dict, target_id: str, payload: dict) -> dict:
    await _require_admin(user, "database")
    conn_id = target_id.strip() or "local"
    info = await _db_conn_info(conn_id)
    if info.get("engine") != "sqlite":
        raise APIError(400, "外键修复只针对本机 SQLite", DANGER_TARGET_MISSING)
    try:
        def _fk_scan():
            con = sqlite3.connect(f"file:{info.get('path')}?mode=ro", uri=True)
            try:
                orphan_n = int(con.execute(
                    "SELECT COUNT(*) FROM pragma_foreign_key_check").fetchone()[0])
                sample_rows = con.execute(
                    'SELECT "table", rowid FROM pragma_foreign_key_check ORDER BY 1,2 LIMIT 500'
                ).fetchall()
                return orphan_n, sample_rows
            finally:
                con.close()
        orphan, raw_sample = await run_in_threadpool(_fk_scan)
        sample_rows = [list(r) for r in raw_sample]
    except Exception as exc:
        raise APIError(400, str(exc), DANGER_TARGET_MISSING) from exc
    return {
        "title": "清理孤儿外键记录",
        "object_name": f"{info.get('name')}",
        "impact_count": orphan,
        "impact_scope": [f"扫描本机 SQLite 外键异常，发现 {orphan} 条孤儿记录",
                         "按 rowid 精确删除孤儿记录，父表数据保持不变",
                         "修复前自动生成数据库快照"],
        "summary": f"将删除 {orphan} 条指向不存在父行的孤儿记录。",
        "irreversible_consequence": "孤儿记录删除后只能从自动快照恢复。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "清理孤儿记录",
        "confirm_hint": "请输入「清理孤儿记录」以确认",
        "object_version": _ver({"conn": info, "orphan": orphan, "sample": sample_rows}),
    }


async def _execute_db_repair_fk(user, target_id, payload, fresh, preview):
    await _require_admin(user, "database")
    conn_id = target_id.strip() or "local"
    try:
        return await run_in_threadpool(dba.repair_foreign_keys, conn_id)
    except Exception as exc:
        raise APIError(400, str(exc), DANGER_TARGET_MISSING) from exc


async def _preview_db_connection_delete(user: dict, target_id: str, payload: dict) -> dict:
    await _require_admin(user, "database")
    conn_id = target_id.strip()
    if not conn_id or conn_id == "local":
        raise APIError(400, "当前工作台数据库不能在这里删除", DANGER_TARGET_MISSING)
    conns = await run_in_threadpool(dba.list_connections)
    rec = next((x for x in conns if x.get("id") == conn_id), None)
    if not rec:
        raise APIError(404, "连接不存在", DANGER_TARGET_MISSING)
    return {
        "title": "删除数据库连接",
        "object_name": rec.get("name") or conn_id,
        "impact_count": 1,
        "impact_scope": [f"从本机移除连接「{rec.get('name')}」（{rec.get('engine')}）",
                         "不会删除目标数据库里的数据，但后续无法再通过该连接操作"],
        "summary": f"将删除数据库连接「{rec.get('name')}」。",
        "irreversible_consequence": "连接配置删除后需要重新填写连接信息；目标数据库数据不受影响。",
        "risk": "medium",
        "confirm_mode": "ack",
        "confirm_phrase": "",
        "confirm_hint": "请勾选“我已了解后果”后确认",
        "object_version": _ver(rec),
    }


async def _execute_db_connection_delete(user, target_id, payload, fresh, preview):
    await _require_admin(user, "database")
    try:
        await run_in_threadpool(dba.delete_connection, target_id.strip())
    except Exception as exc:
        raise APIError(400, str(exc), DANGER_TARGET_MISSING) from exc
    return {"ok": True, "deleted": "database_connection", "id": target_id.strip()}


async def _preview_db_migrate_overwrite(user: dict, target_id: str, payload: dict) -> dict:
    await _require_admin(user, "database")
    conn_id = target_id.strip()
    create_db = bool(payload.get("create_database", True))
    try:
        pre = await run_in_threadpool(dba.preflight_migration, conn_id, create_db, True)
        info = await _db_conn_info(conn_id)
    except Exception as exc:
        raise APIError(400, str(exc), DANGER_TARGET_MISSING) from exc
    if not pre.get("ok"):
        raise APIError(400, pre.get("error") or "迁移检查未通过", DANGER_TARGET_MISSING)
    conflicts = pre.get("conflicts") or []
    return {
        "title": "覆盖迁移到目标数据库",
        "object_name": f"{info.get('name')}（{info.get('database') or info.get('path')}）",
        "impact_count": int(pre.get("rows") or 0),
        "impact_scope": [f"源：当前工作台数据库，{pre.get('tables')} 张表 / {pre.get('rows')} 行",
                         f"目标：{info.get('name')}（{pre.get('engine_label')} / {pre.get('database')}）",
                         f"覆盖目标库中 {len(conflicts)} 张同名表：{', '.join(conflicts[:20]) or '无'}",
                         "目标库同名表会先被清理再写入当前数据；目标库其他表不受影响"],
        "summary": f"将覆盖写入目标库的 {pre.get('tables')} 张表，并先清理 {len(conflicts)} 张同名表。",
        "irreversible_consequence": "目标库被覆盖的同名表原数据会被替换，无法通过本操作回滚；请先备份目标库。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "覆盖目标数据库",
        "confirm_hint": "请输入「覆盖目标数据库」以确认",
        "object_version": _ver({"conn": [info.get("id"), info.get("name"), info.get("engine"),
                                        info.get("path"), info.get("database")],
                                "tables": pre.get("tables"),
                                "target_table_count": pre.get("target_table_count"),
                                "conflicts": sorted(conflicts)}),
    }


async def _execute_db_migrate_overwrite(user, target_id, payload, fresh, preview):
    await _require_admin(user, "database")
    conn_id = target_id.strip()
    create_db = bool(payload.get("create_database", True))
    try:
        result = await run_in_threadpool(dba.migrate_to, conn_id, create_db, True, None)
    except Exception as exc:
        raise APIError(400, str(exc), DANGER_TARGET_MISSING) from exc
    return result


async def _preview_agent_delete(user, target_id, payload):
    return await _preview_admin_delete_generic(
        user, target_id, payload, module="agents", table="agents", title="智能体", name_col="name")


async def _execute_agent_delete(user, target_id, payload, fresh, preview):
    return await _execute_admin_delete_generic(
        user, target_id, payload, module="agents", table="agents", title="智能体")


async def _preview_squad_delete(user, target_id, payload):
    return await _preview_admin_delete_generic(
        user, target_id, payload, module="squads", table="squads", title="小队", name_col="name")


async def _execute_squad_delete(user, target_id, payload, fresh, preview):
    return await _execute_admin_delete_generic(
        user, target_id, payload, module="squads", table="squads", title="小队")


async def _preview_announcement_delete(user, target_id, payload):
    return await _preview_admin_delete_generic(
        user, target_id, payload, module="announcements", table="announcements",
        title="公告", name_col="title")


async def _execute_announcement_delete(user, target_id, payload, fresh, preview):
    return await _execute_admin_delete_generic(
        user, target_id, payload, module="announcements", table="announcements", title="公告")


async def _preview_share_delete_admin(user, target_id, payload):
    return await _preview_admin_delete_generic(
        user, target_id, payload, module="conv_shares", table="conversation_shares",
        title="对话分享", name_col="title")


async def _execute_share_delete_admin(user, target_id, payload, fresh, preview):
    return await _execute_admin_delete_generic(
        user, target_id, payload, module="conv_shares", table="conversation_shares", title="对话分享")


async def _preview_moderation_word_delete(user, target_id, payload):
    return await _preview_admin_delete_generic(
        user, target_id, payload, module="moderation", table="sensitive_words",
        title="敏感词", name_col="word")


async def _execute_moderation_word_delete(user, target_id, payload, fresh, preview):
    res = await _execute_admin_delete_generic(
        user, target_id, payload, module="moderation", table="sensitive_words", title="敏感词")
    try:
        from . import moderation
        moderation.invalidate()
    except Exception:
        pass
    return res


async def _preview_tool_delete(user, target_id, payload):
    return await _preview_admin_delete_generic(
        user, target_id, payload, module="tools", table="custom_tools", title="自定义工具", name_col="name")


async def _execute_tool_delete(user, target_id, payload, fresh, preview):
    await _require_admin(user, "agents")
    rid = int(target_id)
    from . import custom_tools
    if not await custom_tools.remove(rid):
        raise APIError(404, "工具不存在", DANGER_TARGET_MISSING)
    return {"ok": True, "deleted": "custom_tools", "id": rid}


async def _preview_mcp_delete(user, target_id, payload):
    return await _preview_admin_delete_generic(
        user, target_id, payload, module="mcp", table="mcp_servers", title="MCP 服务器", name_col="name")


async def _execute_mcp_delete(user, target_id, payload, fresh, preview):
    await _require_admin(user, "mcp")
    rid = int(target_id)
    from . import mcp_store
    if not await mcp_store.remove(rid):
        raise APIError(404, "MCP 服务器不存在", DANGER_TARGET_MISSING)
    return {"ok": True, "deleted": "mcp_servers", "id": rid}


async def _preview_admin_clear_hits(user, target_id, payload):
    await _require_admin(user, "moderation")
    count = int((await fetch_one("SELECT COUNT(*) c FROM moderation_hits") or {}).get("c") or 0)
    return {
        "title": "清空内容安全命中记录",
        "object_name": "全部命中记录",
        "impact_count": count,
        "impact_scope": [f"永久清空 {count} 条内容安全命中记录", "清空后无法恢复"],
        "summary": f"将永久清空全部 {count} 条内容安全命中记录。",
        "irreversible_consequence": "命中记录清空后无法恢复。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "清空命中记录",
        "confirm_hint": "请输入「清空命中记录」以确认",
        "object_version": _ver({"count": count}),
    }


async def _execute_admin_clear_hits(user, target_id, payload, fresh, preview):
    await _require_admin(user, "moderation")
    row = await fetch_one("SELECT COUNT(*) c FROM moderation_hits") or {}
    await execute("DELETE FROM moderation_hits")
    return {"ok": True, "deleted": int(row.get("c") or 0)}


async def _preview_admin_skill_delete(user, target_id, payload):
    await _require_admin(user, "skills")
    try:
        rid = int(target_id)
    except Exception:
        raise APIError(404, "技能不存在", DANGER_TARGET_MISSING)
    row = await fetch_one("SELECT * FROM custom_skills WHERE id=?", (rid,))
    if not row:
        raise APIError(404, "技能不存在", DANGER_TARGET_MISSING)
    name = str(row.get("name") or rid)
    return {
        "title": "删除技能",
        "object_name": name,
        "impact_count": 1,
        "impact_scope": [f"永久删除技能「{name}」", "删除后用户端立即不可见"],
        "summary": f"将永久删除技能「{name}」。",
        "irreversible_consequence": "技能删除后无法恢复，需要重新创建或导入。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "删除技能",
        "confirm_hint": "请输入「删除技能」以确认",
        "object_version": _ver(row),
    }


async def _execute_admin_skill_delete(user, target_id, payload, fresh, preview):
    await _require_admin(user, "skills")
    rid = int(target_id)
    await execute("DELETE FROM custom_skills WHERE id=?", (rid,))
    try:
        from . import skills as skill_registry
        skill_registry.reload_custom()
    except Exception:
        pass
    return {"ok": True, "deleted": "custom_skills", "id": rid}


async def _preview_prompt_reset(user, target_id, payload):
    await _require_admin(user, "prompts")
    key = target_id.strip()
    if not key or key.startswith(("custom_skill.", "agent.")):
        raise APIError(400, "该资产没有可恢复的默认值", DANGER_TARGET_MISSING)
    row = await fetch_one("SELECT * FROM prompt_templates WHERE key=?", (key,))
    if not row:
        raise APIError(404, "提示词不存在", DANGER_TARGET_MISSING)
    return {
        "title": "恢复默认提示词",
        "object_name": key,
        "impact_count": 1,
        "impact_scope": [f"将提示词 {key} 恢复为默认内容并生成新版本", "当前自定义内容会被新版本覆盖（历史版本仍保留）"],
        "summary": f"将提示词 {key} 恢复为默认内容，写入一个新版本。",
        "irreversible_consequence": "当前内容会被默认内容替换，需要到历史版本中才能找回。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "恢复默认提示词",
        "confirm_hint": "请输入「恢复默认提示词」以确认",
        "object_version": _ver(row),
    }


async def _execute_prompt_reset(user, target_id, payload, fresh, preview):
    await _require_admin(user, "prompts")
    key = target_id.strip()
    from . import prompts as prompt_svc
    try:
        result = await prompt_svc.reset_asset(key, user)
    except KeyError as exc:
        raise APIError(404, "提示词不存在", DANGER_TARGET_MISSING) from exc
    if key == "core.system":
        from ..config import load_config, save_config
        cfg = load_config()
        cfg["system_prompt"] = result["asset"]["content"]
        save_config(cfg)
    return result


async def _preview_prompt_restore(user, target_id, payload):
    await _require_admin(user, "prompts")
    key = target_id.strip()
    try:
        version = int(payload.get("version") or 0)
    except Exception:
        version = 0
    if not key or key.startswith(("custom_skill.", "agent.")) or version <= 0:
        raise APIError(400, "该资产暂不支持版本恢复", DANGER_TARGET_MISSING)
    row = await fetch_one(
        "SELECT v.id, v.version, v.content FROM prompt_versions v "
        "JOIN prompt_templates t ON t.id=v.template_id WHERE t.key=? AND v.version=?",
        (key, version))
    if not row:
        raise APIError(404, "版本不存在", DANGER_TARGET_MISSING)
    return {
        "title": "恢复提示词历史版本",
        "object_name": f"{key} v{version}",
        "impact_count": 1,
        "impact_scope": [f"以历史版本 v{version} 的内容生成新版本", "当前内容会被新版本替换（历史版本仍保留）"],
        "summary": f"将提示词 {key} 恢复为 v{version} 的内容并生成新版本。",
        "irreversible_consequence": "当前内容会被历史版本内容替换。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "恢复历史版本",
        "confirm_hint": "请输入「恢复历史版本」以确认",
        "object_version": _ver({"key": key, "version": version,
                                "content": str(row.get("content") or "")}),
    }


async def _execute_prompt_restore(user, target_id, payload, fresh, preview):
    await _require_admin(user, "prompts")
    key = target_id.strip()
    version = int(payload.get("version") or 0)
    from . import prompts as prompt_svc
    try:
        result = await prompt_svc.restore_version(key, version, user)
    except KeyError as exc:
        raise APIError(404, "版本不存在", DANGER_TARGET_MISSING) from exc
    if key == "core.system":
        from ..config import load_config, save_config
        cfg = load_config()
        cfg["system_prompt"] = result["asset"]["content"]
        save_config(cfg)
    return result


async def _preview_agent_skill_delete(user, target_id, payload):
    await _require_admin(user, "skills")
    slug = target_id.strip()
    from . import agent_skills as asvc
    try:
        item = asvc.get(slug)
    except Exception:
        item = None
    if not item:
        raise APIError(404, "Agent Skill 不存在", DANGER_TARGET_MISSING)
    name = str(item.get("name") or slug)
    return {
        "title": "删除 Agent Skill",
        "object_name": name,
        "impact_count": 1,
        "impact_scope": [f"删除已导入的 Agent Skill「{name}」副本", "原始目录不受影响，删除后无法在用户端使用"],
        "summary": f"将删除 Agent Skill「{name}」的导入副本。",
        "irreversible_consequence": "删除后需要重新导入才能恢复。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "删除 Agent Skill",
        "confirm_hint": "请输入「删除 Agent Skill」以确认",
        "object_version": _ver({"slug": slug, "name": name, "path": item.get("path"),
                                "status": item.get("status")}),
    }


async def _execute_agent_skill_delete(user, target_id, payload, fresh, preview):
    await _require_admin(user, "skills")
    slug = target_id.strip()
    from . import agent_skills as asvc, skills as skill_registry
    try:
        asvc.delete(slug)
    except KeyError as exc:
        raise APIError(404, "Agent Skill 不存在", DANGER_TARGET_MISSING) from exc
    skill_registry.reload_agent_skills()
    return {"deleted": slug}


async def _preview_agent_skill_reject(user, target_id, payload):
    await _require_admin(user, "skills")
    slug = target_id.strip()
    from . import agent_skills as asvc
    try:
        item = asvc.get(slug)
    except Exception:
        item = None
    if not item:
        raise APIError(404, "Agent Skill 不存在", DANGER_TARGET_MISSING)
    name = str(item.get("name") or slug)
    note = str(payload.get("note") or "")
    return {
        "title": "拒绝 Agent Skill",
        "object_name": name,
        "impact_count": 1,
        "impact_scope": [f"拒绝 Agent Skill「{name}」使其不会出现在用户端", "导入文件仍保留，可复查后重新批准"],
        "summary": f"将拒绝 Agent Skill「{name}」，用户端不可见。",
        "irreversible_consequence": "需要管理员重新批准才能恢复使用。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "拒绝 Agent Skill",
        "confirm_hint": "请输入「拒绝 Agent Skill」以确认",
        "object_version": _ver({"slug": slug, "name": name, "status": item.get("status"),
                                "path": item.get("path"), "note": note}),
    }


async def _execute_agent_skill_reject(user, target_id, payload, fresh, preview):
    await _require_admin(user, "skills")
    slug = target_id.strip()
    note = str(payload.get("note") or "")
    from . import agent_skills as asvc, skills as skill_registry
    try:
        asvc.reject(slug, note)
    except KeyError as exc:
        raise APIError(404, "Agent Skill 不存在", DANGER_TARGET_MISSING) from exc
    skill_registry.reload_agent_skills()
    item = asvc.get(slug) or {}
    return item


async def _preview_download_delete(user, target_id, payload):
    await _require_admin(user, "models")
    tid = target_id.strip()
    from . import downloader
    task = downloader.get(tid)
    if not task:
        raise APIError(404, "下载任务不存在", DANGER_TARGET_MISSING)
    name = str(task.get("filename") or tid)
    return {
        "title": "删除下载任务记录",
        "object_name": name,
        "impact_count": 1,
        "impact_scope": [f"删除下载任务「{name}」的记录", "未完成的临时分片会一并清理，已下载完成的文件不会自动删除"],
        "summary": f"将删除下载任务「{name}」记录并清理临时分片。",
        "irreversible_consequence": "任务记录删除后无法继续续传或查看进度。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "删除下载记录",
        "confirm_hint": "请输入「删除下载记录」以确认",
        "object_version": _ver({"id": tid, "filename": name, "state": task.get("state"),
                                "created": task.get("created"), "dest": task.get("dest")}),
    }


async def _execute_download_delete(user, target_id, payload, fresh, preview):
    await _require_admin(user, "models")
    tid = target_id.strip()
    from . import downloader
    if not downloader.remove(tid):
        raise APIError(404, "下载任务不存在", DANGER_TARGET_MISSING)
    return {"ok": True, "deleted": "download_task", "id": tid}


async def _preview_market_install(user, target_id, payload):
    await _require_admin(user, "plugins")
    slug = target_id.strip()
    kind = str(payload.get("type") or "").strip()
    from . import marketplace
    item = await run_in_threadpool(marketplace.find_item, slug, kind)
    if not item:
        raise APIError(404, "市场里没有这个扩展", DANGER_TARGET_MISSING)
    installed = await run_in_threadpool(marketplace.installed_list)
    prev = [x for x in installed if x.get("slug") == item["slug"]]
    scope = [f"安装扩展「{item['name']}」（{item['type']} / v{item.get('version', '')}）",
             f"来源：{item.get('_registry') or 'featured'} / {(item.get('source') or {}).get('kind', '')}",
             "安装后为待审批状态，不会自动启用，但会下载并写入本地扩展文件"]
    if prev:
        scope.append(f"已安装同 slug 扩展 {len(prev)} 项，本次会覆盖原包并重置为待审批")
    return {
        "title": "安装扩展",
        "object_name": item["name"],
        "impact_count": 1,
        "impact_scope": scope,
        "summary": f"将从扩展市场安装「{item['name']}」并写入本地文件。",
        "irreversible_consequence": "覆盖安装会替换已安装的扩展包内容；需要重新审批后才能使用。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "安装扩展",
        "confirm_hint": "请输入「安装扩展」以确认",
        "object_version": _ver({"slug": item["slug"], "type": item["type"],
                                "version": item.get("version"), "source": item.get("source"),
                                "registry": item.get("_registry"),
                                "installed": [(x.get("type"), x.get("version"), x.get("target_slug"))
                                              for x in prev]}),
    }


async def _execute_market_install(user, target_id, payload, fresh, preview):
    await _require_admin(user, "plugins")
    slug = target_id.strip()
    kind = str(payload.get("type") or "").strip()
    from . import marketplace
    item = await run_in_threadpool(marketplace.find_item, slug, kind)
    if not item:
        raise APIError(404, "市场里没有这个扩展", DANGER_TARGET_MISSING)
    result = await marketplace.install(item)
    return {**result, "approve_path": "skills" if item["type"] == "skill" else "agents"}


async def _preview_market_uninstall(user, target_id, payload):
    await _require_admin(user, "plugins")
    slug = target_id.strip()
    want = str(payload.get("type") or "").strip()
    from . import marketplace
    installed = await run_in_threadpool(marketplace.installed_list)
    candidates = [x for x in installed if x.get("slug") == slug and (not want or x.get("type") == want)]
    if not candidates:
        raise APIError(404, "这个扩展还没装过", DANGER_TARGET_MISSING)
    chosen = candidates[0]
    scope = [f"卸载扩展「{slug}」（{chosen.get('type')} / {chosen.get('version') or ''}）",
             f"删除本地安装的 {chosen.get('target_slug')} 与市场安装记录",
             "卸载后需要重新安装并审批才能恢复"]
    return {
        "title": "卸载扩展",
        "object_name": str(chosen.get("name") or slug),
        "impact_count": len(candidates),
        "impact_scope": scope,
        "summary": f"将卸载扩展「{slug}」并删除本地安装包与记录。",
        "irreversible_consequence": "本地扩展文件、Agent Skill 或模板及其安装记录会被删除。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "卸载扩展",
        "confirm_hint": "请输入「卸载扩展」以确认",
        "object_version": _ver([{k: x.get(k) for k in
                                 ("slug", "type", "version", "target_slug", "sha256", "status")}
                                for x in candidates]),
    }


async def _execute_market_uninstall(user, target_id, payload, fresh, preview):
    await _require_admin(user, "plugins")
    slug = target_id.strip()
    want = str(payload.get("type") or "").strip()
    from . import marketplace
    kinds = [want] if want else ["skill", "agent"]
    removed = ""
    for kind in kinds:
        try:
            marketplace.uninstall(slug, kind)
            removed = kind
            break
        except KeyError:
            continue
    if not removed:
        raise APIError(404, "这个扩展还没装过", DANGER_TARGET_MISSING)
    return {"deleted": slug, "type": removed}


async def _preview_market_registry_delete(user, target_id, payload):
    await _require_admin(user, "plugins")
    try:
        rid = int(target_id)
    except Exception:
        raise APIError(404, "扩展源不存在", DANGER_TARGET_MISSING)
    from . import marketplace
    regs = await run_in_threadpool(marketplace.list_registries)
    reg = next((x for x in regs if int(x.get("id") or 0) == rid), None)
    if not reg:
        raise APIError(404, "扩展源不存在", DANGER_TARGET_MISSING)
    return {
        "title": "删除扩展市场源",
        "object_name": str(reg.get("name") or rid),
        "impact_count": 1,
        "impact_scope": [f"删除扩展源「{reg.get('name')}」（{reg.get('kind')} {reg.get('url')}）",
                         "移除该源缓存；已安装的扩展不受影响"],
        "summary": f"将删除扩展源「{reg.get('name')}」。",
        "irreversible_consequence": "扩展源删除后需重新添加才能继续从该源安装扩展。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "删除扩展源",
        "confirm_hint": "请输入「删除扩展源」以确认",
        "object_version": _ver(reg),
    }


async def _execute_market_registry_delete(user, target_id, payload, fresh, preview):
    await _require_admin(user, "plugins")
    rid = int(target_id)
    from . import marketplace
    marketplace.remove_registry(rid)
    return {"deleted": rid}


async def _preview_agent_template_delete(user, target_id, payload):
    await _require_admin(user, "agents")
    slug = target_id.strip()
    from . import agent_templates
    item = await run_in_threadpool(agent_templates.get, slug)
    if not item:
        raise APIError(404, "Agent 模板不存在", DANGER_TARGET_MISSING)
    agent_id = item.get("agent_id")
    linked = ""
    if agent_id:
        row = await fetch_one("SELECT name FROM agents WHERE id=?", (int(agent_id),))
        linked = str((row or {}).get("name") or "")
    scope = [f"永久删除模板「{item.get('name') or slug}」（{slug}）及其模板文件"]
    if agent_id:
        scope.append(f"连带删除它生成的智能体「{linked or agent_id}」")
    else:
        scope.append("当前没有关联的智能体")
    return {
        "title": "删除智能体模板",
        "object_name": str(item.get("name") or slug),
        "impact_count": 1 + (1 if agent_id else 0),
        "impact_scope": scope,
        "summary": f"将删除智能体模板「{item.get('name') or slug}」并清理模板文件。",
        "irreversible_consequence": "模板及其生成的智能体删除后无法恢复，需要重新导入。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "删除智能体模板",
        "confirm_hint": "请输入「删除智能体模板」以确认",
        "object_version": _ver(item),
    }


async def _execute_agent_template_delete(user, target_id, payload, fresh, preview):
    await _require_admin(user, "agents")
    slug = target_id.strip()
    from . import agent_templates
    item = await run_in_threadpool(agent_templates.get, slug)
    if not item:
        raise APIError(404, "Agent 模板不存在", DANGER_TARGET_MISSING)
    try:
        await run_in_threadpool(agent_templates.delete, slug)
    except KeyError as exc:
        raise APIError(404, "Agent 模板不存在", DANGER_TARGET_MISSING) from exc
    await db.audit(user, "agent_template.delete", item.get("name", slug),
                   f"slug={slug} agent_id={item.get('agent_id')}")
    return {"deleted": slug}


def _agent_template_source_text(source: str) -> str:
    raw = (source or "").strip()
    if not raw:
        raise APIError(400, "请填写模板 JSON 路径或直接粘贴清单", DANGER_TARGET_MISSING)
    if raw.startswith("{"):
        return raw
    path = Path(raw.strip('"')).expanduser()
    if path.is_dir():
        path = path / "template.json"
    if not path.is_file():
        raise APIError(400, f"找不到模板文件：{raw}", DANGER_TARGET_MISSING)
    from . import agent_templates
    if path.stat().st_size > agent_templates.MAX_MANIFEST_BYTES:
        raise APIError(400, f"清单文件超过 {agent_templates.MAX_MANIFEST_BYTES // 1024}KB",
                       DANGER_TARGET_MISSING)
    return path.read_text(encoding="utf-8", errors="replace")


async def _preview_agent_template_import(user, target_id, payload):
    await _require_admin(user, "agents")
    source = str(payload.get("source") or "")
    from . import agent_templates
    try:
        manifest = await run_in_threadpool(
            agent_templates.parse_manifest, _agent_template_source_text(source))
    except APIError:
        raise
    except Exception as exc:
        raise APIError(400, f"模板清单无效：{exc}", DANGER_TARGET_MISSING) from exc
    slug = manifest["slug"]
    existing = await run_in_threadpool(agent_templates.get, slug)
    scope = [f"用清单覆盖同名模板「{manifest['name']}」（{slug}）" if existing
             else f"导入新模板「{manifest['name']}」（{slug}）",
             "覆盖会替换模板清单、文件并把状态重置为 pending",
             "已生成的同模板智能体不会自动删除，需重新批准后更新"]
    return {
        "title": "覆盖导入智能体模板" if existing else "导入智能体模板",
        "object_name": f"{manifest['name']}（{slug}）",
        "impact_count": 1 + (1 if existing and existing.get("agent_id") else 0),
        "impact_scope": scope,
        "summary": (f"将覆盖已有智能体模板「{slug}」。" if existing
                    else f"将导入智能体模板「{slug}」。"),
        "irreversible_consequence": "原模板清单会被新清单替换，需要重新导入旧清单或从备份恢复。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "覆盖模板" if existing else "导入模板",
        "confirm_hint": f"请输入「{'覆盖模板' if existing else '导入模板'}」以确认",
        "object_version": _ver({"existing": existing, "manifest": manifest, "source": source}),
    }


async def _execute_agent_template_import(user, target_id, payload, fresh, preview):
    await _require_admin(user, "agents")
    if payload.get("overwrite") is not True:
        raise APIError(400, "覆盖导入需要 overwrite=true", DANGER_TARGET_MISSING)
    source = str(payload.get("source") or "")
    from . import agent_templates, mcp_store
    try:
        mcp_names = {row.get("name") for row in await mcp_store.list_rows()}
    except Exception:
        mcp_names = None
    try:
        item = await run_in_threadpool(
            agent_templates.import_source, source, True, mcp_names)
    except Exception as exc:
        # 与路由 _fail 保持一致的可读错误，不泄露路径细节之外的敏感信息
        raise APIError(400, f"模板导入失败：{exc}", DANGER_TARGET_MISSING) from exc
    await db.audit(user, "agent_template.import", item.get("name", ""),
                   f"slug={item.get('slug')} warnings={len(item.get('warnings') or [])} overwrite=1")
    return item


def _reparse_selection(payload: dict, rows: list[dict]) -> list[int]:
    ids = []
    for x in (payload.get("ids") or []):
        try:
            n = int(x)
        except Exception:
            continue
        if n > 0 and n not in ids:
            ids.append(n)
    if not ids:
        limit = max(1, min(int(payload.get("limit") or 50), 200))
        if rows:
            if payload.get("only_empty", True):
                ids = [int(r["id"]) for r in rows if not str(r.get("text_content") or "").strip()][:limit]
            else:
                ids = [int(r["id"]) for r in reversed(rows)][:limit]
        else:
            ids = [int(r["id"]) for r in rows[:limit]]
    return ids


async def _preview_uploads_reparse(user, target_id, payload):
    await _require_admin(user, "parsing")
    rows = await fetch_all(
        "SELECT id,name,parsed_at,LENGTH(COALESCE(text_content,'')) AS chars FROM uploads ORDER BY id ASC")
    ids = _reparse_selection(payload, rows)
    if not ids:
        raise APIError(400, "没有待解析的附件", DANGER_TARGET_MISSING)
    by_id = {int(r["id"]): r for r in rows}
    picked = [(i, by_id.get(i) or {}) for i in ids]
    names = [str(r.get("name") or f"#{i}") for i, r in picked[:5]]
    from . import parse_jobs
    busy = bool(getattr(parse_jobs, "_ACTIVE", ""))
    return {
        "title": "重新解析附件",
        "object_name": f"{len(ids)} 个附件",
        "impact_count": len(ids),
        "impact_scope": [f"重新解析并覆盖 {len(ids)} 个附件的正文与解析状态",
                         "附件示例：" + "、".join(names) + (" 等" if len(ids) > 5 else ""),
                         "扫描件会重新运行 OCR，已有解析正文将被替换"],
        "summary": f"将重新解析 {len(ids)} 个附件并覆盖现有解析结果。",
        "irreversible_consequence": "原有解析正文和错误记录会被新解析结果覆盖。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "重新解析附件",
        "confirm_hint": "请输入「重新解析附件」以确认",
        "object_version": _ver({"ids": ids, "busy": busy,
                                "rows": [(i, r.get("parsed_at"), r.get("chars")) for i, r in picked]}),
    }


async def _execute_uploads_reparse(user, target_id, payload, fresh, preview):
    await _require_admin(user, "parsing")
    rows = await fetch_all(
        "SELECT id,name,parsed_at,LENGTH(COALESCE(text_content,'')) AS chars FROM uploads ORDER BY id ASC")
    ids = _reparse_selection(payload, rows)
    if not ids:
        raise APIError(400, "没有待解析的附件", DANGER_TARGET_MISSING)
    from . import parse_jobs
    try:
        job = parse_jobs.start(ids)
    except parse_jobs.JobBusy as exc:
        raise APIError(409, str(exc), DANGER_TARGET_MISSING) from exc
    except ValueError as exc:
        raise APIError(400, str(exc), DANGER_TARGET_MISSING) from exc
    await db.audit(user, "uploads.reparse", detail=f"附件 {len(ids)} 个，任务 {job['id']}")
    return job


async def _preview_admin_kb_rechunk(user, target_id, payload):
    await _require_admin(user, "kb")
    from ..config import load_config
    cfg = load_config()
    size = kb.chunk_size(cfg)
    docs = await fetch_all("SELECT id,title FROM kb_docs ORDER BY id")
    chunk_rows = await fetch_all("SELECT doc_id, COUNT(*) AS c FROM kb_fts GROUP BY doc_id")
    counts = {int(r["doc_id"]): int(r.get("c") or 0) for r in chunk_rows}
    chunks = sum(counts.values())
    return {
        "title": "重建知识库分块",
        "object_name": "全部知识库文档",
        "impact_count": len(docs),
        "impact_scope": [f"按当前 {size} 字切块重建全部 {len(docs)} 篇文档、{chunks} 个现有分块",
                         "先拼接现有分块再重切并替换，已入库正文不受影响",
                         "全部旧分块会被删除并生成新分块"],
        "summary": f"将重建 {len(docs)} 篇知识库文档的分块（现有 {chunks} 块）。",
        "irreversible_consequence": "原分块及分块编号会被替换，失败时会尝试恢复原分块。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "重新切块",
        "confirm_hint": "请输入「重新切块」以确认",
        "object_version": _ver({"size": size, "docs": [(int(d["id"]), d.get("title"), counts.get(int(d["id"]), 0))
                                                        for d in docs]}),
    }


async def _execute_admin_kb_rechunk(user, target_id, payload, fresh, preview):
    await _require_admin(user, "kb")
    from ..config import load_config
    cfg = load_config()
    size = kb.chunk_size(cfg)
    rebuilt = 0
    chunks_total = 0
    # 整库重切块放在一个 BEGIN IMMEDIATE 写事务里：任何一篇删除或重新写入失败都会
    # 整体回滚，旧分块保持原样；事务内重新核对签名，执行期间知识库变化则拒绝执行。
    async with write_transaction() as conn:
        cur = await conn.execute("SELECT id,title FROM kb_docs ORDER BY id")
        docs = [dict(r) for r in await cur.fetchall()]
        cur = await conn.execute("SELECT doc_id, COUNT(*) AS c FROM kb_fts GROUP BY doc_id")
        counts = {int(r["doc_id"]): int(r["c"] or 0) for r in await cur.fetchall()}
        sig = _ver({"size": size, "docs": [(int(d["id"]), d.get("title"),
                                            counts.get(int(d["id"]), 0)) for d in docs]})
        if fresh is not None and str(fresh.get("object_version") or "") != sig:
            raise APIError(409, "知识库在执行期间发生变化，请重新确认", DANGER_VERSION_CONFLICT)
        for doc in docs:
            doc_id = int(doc["id"])
            cur = await conn.execute(
                "SELECT content FROM kb_fts WHERE doc_id=? ORDER BY rowid", (doc_id,))
            old = [str(r["content"] or "") for r in await cur.fetchall()]
            text = "\n\n".join(old).strip()
            pieces = kb.split_text(text, size) if text else []
            if not pieces:
                continue
            await conn.execute("DELETE FROM kb_fts WHERE doc_id=?", (doc_id,))
            await conn.executemany(
                "INSERT INTO kb_fts(doc_id,title,content) VALUES(?,?,?)",
                [(doc_id, str(doc.get("title") or ""), c) for c in pieces])
            rebuilt += 1
            chunks_total += len(pieces)
    await db.audit(user, "kb.rechunk", f"{rebuilt} 篇", f"chunk_size={size}, chunks={chunks_total}")
    return {"ok": True, "docs": rebuilt, "chunks": chunks_total, "size": size}


async def _preview_media_asset_delete(user, target_id, payload):
    try:
        aid = int(target_id)
    except Exception:
        raise APIError(404, "素材不存在", DANGER_TARGET_MISSING)
    from . import media
    row = await fetch_one("SELECT * FROM media_assets WHERE id=?", (aid,))
    if not row or int(row.get("user_id") or 0) != int(user["id"]):
        raise APIError(404, "素材不存在", DANGER_TARGET_MISSING)
    stored = str(row.get("stored_name") or "")
    scope = [f"删除素材「{row.get('name') or aid}」（#{aid}）的素材库记录"]
    if stored:
        scope.append("同时删除磁盘上的素材文件（若仍存在）")
    return {
        "title": "删除媒体素材",
        "object_name": str(row.get("name") or aid),
        "impact_count": 1,
        "impact_scope": scope,
        "summary": f"将永久删除媒体素材「{row.get('name') or aid}」及其磁盘文件。",
        "irreversible_consequence": "素材记录与磁盘文件删除后无法恢复。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "删除媒体素材",
        "confirm_hint": "请输入「删除媒体素材」以确认",
        "object_version": _ver(row),
    }


async def _execute_media_asset_delete(user, target_id, payload, fresh, preview):
    aid = int(target_id)
    from . import media
    row = await fetch_one("SELECT * FROM media_assets WHERE id=?", (aid,))
    if not row or int(row.get("user_id") or 0) != int(user["id"]):
        raise APIError(404, "素材不存在", DANGER_TARGET_MISSING)
    if not await media.delete_asset(aid, user_id=int(user["id"])):
        raise APIError(404, "素材不存在", DANGER_TARGET_MISSING)
    await db.audit(user, "media.asset.delete", str(row.get("name") or aid), f"asset_id={aid}")
    return {"ok": True}


async def _preview_media_manifest_delete(user, target_id, payload):
    await _require_admin(user, "agents")
    try:
        mid = int(target_id)
    except Exception:
        raise APIError(404, "没有这个清单", DANGER_TARGET_MISSING)
    from . import media_manifest
    row = await media_manifest.get(mid)
    if not row:
        raise APIError(404, "没有这个清单", DANGER_TARGET_MISSING)
    return {
        "title": "删除媒体清单",
        "object_name": str(row.get("name") or mid),
        "impact_count": 1,
        "impact_scope": [f"永久删除{('工作流' if row.get('kind') == 'workflow' else '模型')}清单「{row.get('name') or mid}」（{row.get('slug') or ''}）",
                         "删除后不能再用于生成或工作流运行"],
        "summary": f"将永久删除媒体清单「{row.get('name') or mid}」。",
        "irreversible_consequence": "清单删除后需要重新导入才能恢复。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "删除媒体清单",
        "confirm_hint": "请输入「删除媒体清单」以确认",
        "object_version": _ver(row),
    }


async def _execute_media_manifest_delete(user, target_id, payload, fresh, preview):
    await _require_admin(user, "agents")
    mid = int(target_id)
    from . import media_manifest
    row = await media_manifest.get(mid)
    if not row:
        raise APIError(404, "没有这个清单", DANGER_TARGET_MISSING)
    await media_manifest.delete(mid)
    await db.audit(user, "media.manifest.delete", f"{row['kind']}:{row['slug']}")
    return {"ok": True}


UPDATE_BUSY_STATES = ("downloading", "checking", "backup", "applying", "restarting", "restoring", "cancelling")


async def _preview_update_apply(user, target_id, payload):
    await _require_admin(user, "deploy")
    from . import updater
    runtime = updater.runtime_support()
    if not runtime.get("supported"):
        raise APIError(400, str(runtime.get("reason") or "当前环境不支持在线更新"), DANGER_TARGET_MISSING)
    status = updater.get_status()
    if status.get("busy") or status.get("state") in UPDATE_BUSY_STATES:
        raise APIError(409, "已有更新/回滚正在进行，请稍候", DANGER_TARGET_MISSING)
    try:
        chk = await updater.check_for_update(force=False)
    except Exception as exc:
        raise APIError(502, f"检查更新失败：{exc}", DANGER_TARGET_MISSING) from exc
    latest = chk.get("latest") or updater._LATEST
    if not latest:
        raise APIError(404, "没有可用的 Release", DANGER_TARGET_MISSING)
    want = str(payload.get("tag") or "").strip()
    if want and want != latest.get("tag"):
        raise APIError(409, "目标版本和当前最新版本不一致，请重新检查更新", DANGER_TARGET_MISSING)
    if not chk.get("has_update") and not chk.get("skipped"):
        raise APIError(400, "当前已经是最新版本", DANGER_TARGET_MISSING)
    current = chk.get("current") or updater.VERSION
    tag = str(latest.get("tag") or "")
    return {
        "title": "应用程序更新",
        "object_name": f"{current} → {latest.get('version') or tag}",
        "impact_count": 1,
        "impact_scope": [f"从当前版本 {current} 更新到 {tag}",
                         "更新会下载并替换程序代码，服务停止约 10–30 秒后重启",
                         "更新前自动生成程序代码备份，可用于回滚",
                         "models/platforms/账号与数据库数据保留"],
        "summary": f"将把程序更新到 {tag}，服务会短暂停止并重启。",
        "irreversible_consequence": "更新会替换当前程序代码；失败时保留更新前备份可回滚。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "应用更新",
        "confirm_hint": "请输入「应用更新」以确认",
        "object_version": _ver({"current": current, "latest": latest, "skipped": bool(chk.get("skipped")),
                                "state": status.get("state")}),
    }


async def _execute_update_apply(user, target_id, payload, fresh, preview):
    await _require_admin(user, "deploy")
    from . import updater
    info = updater._LATEST
    want = str(payload.get("tag") or "").strip()
    if not info or (want and want != info.get("tag")):
        try:
            info = (await updater.check_for_update(force=False)).get("latest")
        except Exception as exc:
            raise APIError(502, f"检查更新失败：{exc}", DANGER_TARGET_MISSING) from exc
    if not info:
        raise APIError(404, "没有可用的 Release", DANGER_TARGET_MISSING)
    result = await updater.check_for_update(force=False)
    if not result.get("has_update") and result.get("skipped"):
        updater.clear_skip()
        result = await updater.check_for_update(force=False)
    if not result.get("has_update"):
        return {"ok": False, "msg": "当前已经是最新版本", "current": result.get("current")}
    if want and want != info.get("tag"):
        raise APIError(409, "目标版本和当前最新版本不一致，请重新检查更新", DANGER_TARGET_MISSING)
    ok, msg = updater.start_update(info["tag"])
    if not ok:
        raise APIError(409, msg, DANGER_TARGET_MISSING)
    await db.audit(user, "system.update.apply", str(info["tag"]), f"from={updater.VERSION}")
    return {"ok": True, "msg": msg, "target": info["tag"]}


async def _preview_update_rollback(user, target_id, payload):
    await _require_admin(user, "deploy")
    from . import updater
    runtime = updater.runtime_support()
    if not runtime.get("supported"):
        raise APIError(400, str(runtime.get("reason") or "当前环境不支持在线回滚"), DANGER_TARGET_MISSING)
    status = updater.get_status()
    if status.get("busy") or status.get("state") in UPDATE_BUSY_STATES:
        raise APIError(409, "已有更新/回滚正在进行，请稍候", DANGER_TARGET_MISSING)
    name = str(payload.get("backup") or target_id or "").strip()
    path = updater._resolve_backup(name)
    if not path:
        raise APIError(404, "没有找到可用的更新前备份；只有成功更新过才会生成备份", DANGER_TARGET_MISSING)
    tag = updater._backup_version(path)
    if not tag:
        raise APIError(400, "备份文件名里没有版本号，无法回滚", DANGER_TARGET_MISSING)
    try:
        st = path.stat()
    except OSError as exc:
        raise APIError(404, "备份文件不可读", DANGER_TARGET_MISSING) from exc
    return {
        "title": "回滚程序版本",
        "object_name": f"{updater.VERSION} → {tag}",
        "impact_count": 1,
        "impact_scope": [f"使用备份 {path.name} 将程序代码回滚到 {tag}",
                         "回滚会停止服务、替换程序代码并重启（约 10–30 秒）",
                         "models/platforms/账号与数据库数据保留",
                         "备份文件本身会保留，不会被删除"],
        "summary": f"将从当前版本 {updater.VERSION} 回滚到备份版本 {tag}。",
        "irreversible_consequence": "回滚会替换当前程序代码；备份文件保留但当前未备份的代码修改可能丢失。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "回滚版本",
        "confirm_hint": "请输入「回滚版本」以确认",
        "object_version": _ver({"current": updater.VERSION, "backup": path.name, "version": tag,
                                "bytes": st.st_size, "mtime": st.st_mtime}),
    }


async def _execute_update_rollback(user, target_id, payload, fresh, preview):
    await _require_admin(user, "deploy")
    from . import updater
    name = str(payload.get("backup") or target_id or "").strip()
    ok, msg, info = updater.start_rollback(name)
    if not ok:
        raise APIError(409, msg, DANGER_TARGET_MISSING)
    await db.audit(user, "system.update.rollback", name,
                   f"target={info.get('version') or ''}")
    return {"ok": True, "msg": msg, **info}


async def _preview_cluster_node_delete(user, target_id, payload):
    await _require_admin(user, "cluster")
    try:
        nid = int(target_id)
    except Exception:
        raise APIError(404, "节点不存在", DANGER_TARGET_MISSING)
    node = await fetch_one("SELECT * FROM cluster_nodes WHERE id=?", (nid,))
    if not node:
        raise APIError(404, "节点不存在", DANGER_TARGET_MISSING)
    pools = await fetch_all(
        "SELECT p.id,p.name FROM cluster_members m JOIN cluster_pools p ON p.id=m.pool_id "
        "WHERE m.node_id=? ORDER BY p.id", (nid,))
    pool_names = [str(p.get("name") or p.get("id")) for p in pools]
    scope = [f"永久删除节点「{node.get('name') or nid}」（{node.get('base_url') or ''}）",
             "节点证书、代理令牌与调度记录随节点一起移除"]
    if pools:
        scope.append(f"将从 {len(pools)} 个模型池中移除该节点：" + "、".join(pool_names[:5]) +
                     (" 等" if len(pool_names) > 5 else ""))
    scope.append("不会删除其他节点的数据")
    return {
        "title": "删除集群节点",
        "object_name": str(node.get("name") or nid),
        "impact_count": 1 + len(pools),
        "impact_scope": scope,
        "summary": f"将永久删除集群节点「{node.get('name') or nid}」。",
        "irreversible_consequence": "节点删除后需重新配对/注册才能恢复。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "删除节点",
        "confirm_hint": "请输入「删除节点」以确认",
        "object_version": _ver({"node": node, "pools": pools}),
    }


async def _execute_cluster_node_delete(user, target_id, payload, fresh, preview):
    await _require_admin(user, "cluster")
    nid = int(target_id)
    from . import cluster
    node = await fetch_one("SELECT * FROM cluster_nodes WHERE id=?", (nid,))
    if not node:
        raise APIError(404, "节点不存在", DANGER_TARGET_MISSING)
    await cluster.delete_node(nid)
    await db.audit(user, "cluster.node.delete", target=str(nid),
                   detail=str(node.get("name") or ""))
    return {"ok": True}


async def _preview_cluster_pool_delete(user, target_id, payload):
    await _require_admin(user, "cluster")
    try:
        pid = int(target_id)
    except Exception:
        raise APIError(404, "模型池不存在", DANGER_TARGET_MISSING)
    row = await fetch_one("SELECT * FROM cluster_pools WHERE id=?", (pid,))
    if not row:
        raise APIError(404, "模型池不存在", DANGER_TARGET_MISSING)
    members = await fetch_all("SELECT node_id,remote_model FROM cluster_members WHERE pool_id=?", (pid,))
    return {
        "title": "删除模型池",
        "object_name": str(row.get("name") or pid),
        "impact_count": 1 + len(members),
        "impact_scope": [f"永久删除模型池「{row.get('name') or pid}」",
                         f"移除 {len(members)} 个成员映射；节点本身和其他模型池不受影响",
                         "池名会从 /v1/models 和路由候选里消失"],
        "summary": f"将永久删除模型池「{row.get('name') or pid}」。",
        "irreversible_consequence": "模型池删除后需要重新创建并配置成员。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "删除模型池",
        "confirm_hint": "请输入「删除模型池」以确认",
        "object_version": _ver({"pool": row, "members": members}),
    }


async def _execute_cluster_pool_delete(user, target_id, payload, fresh, preview):
    await _require_admin(user, "cluster")
    pid = int(target_id)
    from . import cluster
    row = await fetch_one("SELECT * FROM cluster_pools WHERE id=?", (pid,))
    if not row:
        raise APIError(404, "模型池不存在", DANGER_TARGET_MISSING)
    await cluster.delete_pool(pid)
    await db.audit(user, "cluster.pool.delete", target=str(pid),
                   detail=str(row.get("name") or ""))
    return {"ok": True}


async def _preview_platform_uninstall(user, target_id, payload):
    await _require_admin(user, "deploy")
    key = target_id.strip()
    from . import platforms, platform_deploy
    if key not in platforms.PLATFORMS:
        raise APIError(404, "未知平台", DANGER_TARGET_MISSING)
    if key == "custom":
        raise APIError(400, "自定义平台是外部服务，工作台不接管卸载", DANGER_TARGET_MISSING)
    st = platform_deploy.get_state(key) or {}
    if st.get("running"):
        raise APIError(409, "这个平台正在部署，等它跑完再卸载", DANGER_TARGET_MISSING)
    if key == "ollama" and getattr(platform_deploy, "PULL", {}).get("running"):
        raise APIError(409, "正在拉取模型，等拉完再卸载", DANGER_TARGET_MISSING)
    info = platform_deploy.detect(key) or {}
    if key == "llama.cpp":
        cfg = load_config()
        d = Path(str(cfg.get("llama_dir") or "")).expanduser()
        root = platform_deploy._platforms_root(cfg)
        if not str(cfg.get("llama_dir") or "") or not d.exists() or not platform_deploy._is_under(d, root):
            raise APIError(400, "llama.cpp 不在工作台目录里，工作台没有可删的东西，请手动删除",
                           DANGER_TARGET_MISSING)
    if key == "ollama" and not info.get("managed"):
        raise APIError(400, "Ollama 装在系统目录或不是工作台安装的，工作台没有可删的内容", DANGER_TARGET_MISSING)
    if key in ("lmstudio", "vllm") and not info.get("managed"):
        raise APIError(400, "这个平台不是工作台安装的，请到系统程序列表里手动处理", DANGER_TARGET_MISSING)
    if not info.get("installed"):
        raise APIError(404, "工作台没有检测到已安装的该平台", DANGER_TARGET_MISSING)
    name = str((platforms.PLATFORMS.get(key) or {}).get("name") or key)
    return {
        "title": "卸载本地平台",
        "object_name": name,
        "impact_count": 1,
        "impact_scope": [f"停止工作台拉起的 {name} 进程并关闭相关端口",
                         "删除工作台 platforms 目录下的程序与下载缓存",
                         "保留用户自己的模型目录与 data/installers 安装包",
                         "不会删除工作台之外系统安装的程序"],
        "summary": f"将卸载工作台安装的本地平台「{name}」。",
        "irreversible_consequence": "平台程序与下载缓存删除后需要重新部署下载。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "卸载平台",
        "confirm_hint": "请输入「卸载平台」以确认",
        "object_version": _ver({"key": key, "detect": info, "state": st}),
    }


async def _execute_platform_uninstall(user, target_id, payload, fresh, preview):
    await _require_admin(user, "deploy")
    key = target_id.strip()
    from . import platform_deploy, platform_models
    from ..routers import system as system_router
    result = await platform_deploy.uninstall(key)
    system_router._invalidate_local_deploy_cache()
    platform_models.invalidate()
    await db.audit(user, "system.platform.uninstall", key,
                   detail=str(result.get("msg", ""))[:300])
    if not result.get("ok"):
        raise APIError(409, str(result.get("msg") or "卸载失败"), DANGER_TARGET_MISSING)
    return result


async def _preview_platform_cleanup(user, target_id, payload):
    await _require_admin(user, "deploy")
    from . import platform_deploy
    result = await run_in_threadpool(platform_deploy.cleanup_orphan_partials, False, True)
    if not result.get("ok"):
        raise APIError(409, str(result.get("msg") or "当前无法清理"), DANGER_TARGET_MISSING)
    files = list(result.get("files") or [])
    return {
        "title": "清理 Ollama 孤儿下载分片",
        "object_name": "旧下载分片",
        "impact_count": int(result.get("count") or 0),
        "impact_scope": [f"删除 {int(result.get('count') or 0)} 个未被引用的分片，释放约 "
                         f"{int(result.get('bytes') or 0) / 2**20:.1f} MB",
                         "只删除 blobs 中无引用的 *-partial* 文件，不动完整模型与可续传分片",
                         "示例：" + "、".join(files[:5]) if files else "当前没有可清理的孤儿分片"],
        "summary": str(result.get("msg") or "将清理孤儿下载分片。"),
        "irreversible_consequence": "分片删除后无法恢复，但不会被任何模型引用。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "清理下载分片",
        "confirm_hint": "请输入「清理下载分片」以确认",
        "object_version": _ver({"count": result.get("count"), "bytes": result.get("bytes"), "files": files}),
    }


async def _execute_platform_cleanup(user, target_id, payload, fresh, preview):
    await _require_admin(user, "deploy")
    from . import platform_deploy
    result = await run_in_threadpool(platform_deploy.cleanup_orphan_partials, False, False)
    if not result.get("ok"):
        raise APIError(409, str(result.get("msg") or "清理失败"), DANGER_TARGET_MISSING)
    await db.audit(user, "system.platform.ollama.cleanup",
                   detail=f"{result.get('count', 0)} 个 / {result.get('bytes', 0)} bytes")
    return result


def _tool_service_mod(kind: str):
    from . import image_gen, video_gen
    if kind == "img":
        return image_gen, "image_gen"
    if kind == "vid":
        return video_gen, "video_gen"
    raise APIError(404, "未知的工具服务类型", DANGER_TARGET_MISSING)


def _tool_service_rows(kind: str):
    from ..config import load_config
    mod, _ = _tool_service_mod(kind)
    cfg = load_config()
    raw = cfg.get("image_gen" if kind == "img" else "video_gen") or {}
    mode = "fixed" if str(raw.get("mode") or "") == "fixed" else "auto"
    fixed_id = str(raw.get("fixed_id") or "")
    return mod, mod.services(cfg), mode, fixed_id, cfg


async def _preview_tool_service_delete(user, target_id, payload):
    await _require_admin(user, "deploy")
    kind = str(payload.get("kind") or "").strip()
    sid = str(payload.get("service_id") or "").strip()
    if not kind and ":" in target_id:
        kind, sid = target_id.split(":", 1)
    mod, rows, mode, fixed_id, cfg = _tool_service_rows(kind)
    row = next((r for r in rows if str(r.get("id")) == sid), None)
    if not row:
        raise APIError(404, "工具服务不存在或已被删除", DANGER_TARGET_MISSING)
    if len(rows) <= 1:
        raise APIError(400, "至少要保留一条服务，不能删除最后一条", DANGER_TARGET_MISSING)
    label = "生图" if kind == "img" else "视频"
    name = str(row.get("name") or row.get("provider") or sid)
    scope = [f"从{label}服务池永久删除「{name}」（{sid}）",
             f"服务商 {row.get('provider') or '-'}，模型 {row.get('model') or '-'}，地址 {row.get('base_url') or '-'}",
             f"删除后剩余 {len(rows) - 1} 条服务；配置中的 Key 随该条记录一起移除"]
    if mode == "fixed" and fixed_id == sid:
        scope.append("它当前是固定使用的主服务，删除后固定选择会切到剩余服务的第一条")
    return {
        "title": f"删除{label}工具服务",
        "object_name": name,
        "impact_count": 1,
        "impact_scope": scope,
        "summary": f"将从{label}服务池永久删除工具服务「{name}」。",
        "irreversible_consequence": "删除后该服务的地址、模型和已保存的 API Key 无法恢复，需要重新填写。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "删除服务",
        "confirm_hint": "请输入「删除服务」以确认",
        "object_version": _ver({"kind": kind, "rows": rows, "mode": mode, "fixed_id": fixed_id}),
    }


async def _execute_tool_service_delete(user, target_id, payload, fresh, preview):
    await _require_admin(user, "deploy")
    kind = str(payload.get("kind") or "").strip()
    sid = str(payload.get("service_id") or "").strip()
    if not kind and ":" in target_id:
        kind, sid = target_id.split(":", 1)
    mod, rows, mode, fixed_id, _ = _tool_service_rows(kind)
    row = next((r for r in rows if str(r.get("id")) == sid), None)
    if not row:
        raise APIError(404, "工具服务不存在或已被删除", DANGER_TARGET_MISSING)
    if len(rows) <= 1:
        raise APIError(400, "至少要保留一条服务，不能删除最后一条", DANGER_TARGET_MISSING)
    remaining = [r for r in rows if str(r.get("id")) != sid]
    saved = mod.save({"services": remaining, "mode": mode, "fixed_id": fixed_id})
    await db.audit(user, "tool_service.delete", f"{kind}:{sid}",
                   f"name={row.get('name') or ''} remaining={len(remaining)}")
    return {"ok": True, "kind": kind, "deleted": sid, "remaining": len(remaining),
            "config": mod.public(saved)}


async def _preview_front_icon_delete(user, target_id, payload):
    await _require_admin(user, "front")
    try:
        iid = int(target_id)
    except Exception:
        raise APIError(404, "图标不存在", DANGER_TARGET_MISSING)
    row = await fetch_one("SELECT id,name,mime,created_at,created_by FROM front_icons WHERE id=?", (iid,))
    if not row:
        raise APIError(404, "图标不存在", DANGER_TARGET_MISSING)
    used = [str(x.get("key")) for x in (await fetch_all(
        "SELECT key FROM front_features WHERE icon_id=? ORDER BY key", (iid,)))]
    if used:
        raise APIError(409, "图标仍被前台功能使用，请先在这些功能里换掉图标再删除：" +
                       "、".join(used), DANGER_VERSION_CONFLICT)
    return {
        "title": "删除自定义前台图标",
        "object_name": str(row.get("name") or f"#{iid}"),
        "impact_count": 1,
        "impact_scope": [f"永久删除图标「{row.get('name') or iid}」（#{iid}，{row.get('mime') or '-'}）",
                         "图标库记录与内嵌文件数据一起删除，前台功能当前未引用该图标"],
        "summary": f"将永久删除自定义图标「{row.get('name') or iid}」。",
        "irreversible_consequence": "图标删除后无法恢复，需要重新上传。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "删除图标",
        "confirm_hint": "请输入「删除图标」以确认",
        "object_version": _ver({"row": row, "used_by": used}),
    }


async def _execute_front_icon_delete(user, target_id, payload, fresh, preview):
    await _require_admin(user, "front")
    from . import front_features
    iid = int(target_id)
    row = await fetch_one("SELECT id,name FROM front_icons WHERE id=?", (iid,))
    if not row:
        raise APIError(404, "图标不存在", DANGER_TARGET_MISSING)
    used = [str(x.get("key")) for x in (await fetch_all(
        "SELECT key FROM front_features WHERE icon_id=? ORDER BY key", (iid,)))]
    if used:
        raise APIError(409, "图标仍被前台功能使用，请先换掉图标：" + "、".join(used),
                       DANGER_VERSION_CONFLICT)
    ok = await front_features.delete_icon(iid)
    if not ok:
        raise APIError(404, "图标不存在", DANGER_TARGET_MISSING)
    await db.audit(user, "front_icons.delete", f"icon:{iid}", str(row.get("name") or ""))
    return {"ok": True, "id": iid, "icons": (await front_features.catalog())["icons"]}


async def _preview_chat_file_delete(user, target_id, payload):
    from . import attachments
    try:
        fid = int(str(target_id).strip())
    except Exception:
        raise APIError(404, "附件不存在", FILE_NOT_FOUND)
    row = await attachments.get(int(user["id"]), fid)
    if not row:
        raise APIError(404, "附件不存在或无权操作", FILE_NOT_FOUND)
    refs = await attachments.message_references(int(user["id"]), fid)
    if refs:
        names = "、".join(f"#{r['conversation_id']} {r['title']}" for r in refs[:3])
        raise APIError(409, f"附件仍被 {len(refs)} 个对话引用（{names}），请先解除引用", DANGER_TARGET_IN_USE)
    path = attachments.upload_file_path(row)
    file_state = "不存在"
    file_size = 0
    if path is not None and path.exists():
        try:
            st = path.stat()
            file_size = int(st.st_size)
            file_state = f"存在（{file_size} 字节）"
        except OSError:
            file_state = "无法读取"
    elif path is None:
        raise APIError(409, "附件存储路径不合法，已拒绝删除", DANGER_TARGET_IN_USE)
    text_len = len(str(row.get("text_content") or ""))
    scope = [
        f"删除附件「{row.get('name') or fid}」（#{fid}，{row.get('kind') or 'file'}，"
        f"{int(row.get('size') or 0)} 字节）",
        f"同时删除数据库记录与磁盘原件（{file_state}）；未发送到对话，当前没有被任何消息引用",
        f"已提取文本 {text_len} 字会一并删除；已导入个人资料库的副本不受影响",
        "附件删除后无法恢复，需要重新上传",
    ]
    return {
        "title": "删除聊天附件",
        "object_name": str(row.get("name") or f"附件 #{fid}"),
        "impact_count": 1,
        "impact_scope": scope,
        "summary": f"将永久删除附件「{row.get('name') or fid}」及其磁盘原件。",
        "irreversible_consequence": "附件记录和原件删除后无法恢复，需要重新上传。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "删除附件",
        "confirm_hint": "请输入「删除附件」以确认",
        "object_version": _ver({"id": fid, "user_id": row.get("user_id"),
                                "stored_name": row.get("stored_name"),
                                "name": row.get("name"), "size": row.get("size"),
                                "parse_state": row.get("parse_state"),
                                "text_len": text_len,
                                "file_exists": file_state != "不存在",
                                "file_size": file_size}),
    }


async def _execute_chat_file_delete(user, target_id, payload, fresh, preview):
    from . import attachments
    fid = int(str(target_id).strip())
    row = (fresh or {}).get("_row") or await attachments.get(int(user["id"]), fid)
    try:
        result = await attachments.delete_owned(int(user["id"]), fid, require_unreferenced=True)
    except attachments.AttachmentNotFound as exc:
        raise APIError(409, "附件已被删除或状态已变化", DANGER_VERSION_CONFLICT) from exc
    except attachments.AttachmentInUse as exc:
        raise APIError(409, f"附件仍被 {len(exc.refs)} 个对话引用，不能删除", DANGER_TARGET_IN_USE) from exc
    except OSError as exc:
        raise APIError(500, str(exc) or "删除附件失败", FILE_PROCESS_FAILED) from exc
    await db.audit(user, "chat.file.delete", f"file:{fid}",
                   f"name={result.get('name') or ''} size={result.get('size') or 0} "
                   f"file_removed={bool(result.get('file_removed'))}")
    return {"ok": True, "deleted": "chat_file", **result}


async def _job_for_owner(user, job_id):
    from . import gen_jobs
    job = await gen_jobs.get(job_id)
    if not job or await gen_jobs.owner(job_id) != int(user["id"]):
        raise APIError(404, "生成任务不存在或已被清理", DANGER_TARGET_MISSING)
    return job


async def _preview_media_job_cancel(user, target_id, payload):
    job = await _job_for_owner(user, target_id)
    active = job.get("status") in ("pending", "running")
    return {
        "title": "取消媒体生成任务",
        "object_name": f"{job.get('kind') or '媒体'}任务 #{job.get('id')}",
        "impact_count": 1,
        "impact_scope": [f"任务当前状态：{job.get('status')}，进度 {job.get('progress') or 0}%",
                         "取消会停止正在执行或排队的生成协程，并把任务标记为已取消",
                         "任务记录保留，已生成的素材和临时文件不会被删除"],
        "summary": ("将取消正在运行的生成任务；取消后需要重新提交。" if active
                    else "任务已不在运行中，确认后不会改动任务结果。"),
        "irreversible_consequence": "正在生成的中间结果会被丢弃，无法恢复。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "取消任务",
        "confirm_hint": "请输入「取消任务」以确认",
        "object_version": _ver({"id": job.get("id"), "kind": job.get("kind"),
                                "created_at": job.get("created_at"), "prompt": job.get("prompt")}),
    }


async def _execute_media_job_cancel(user, target_id, payload, fresh, preview):
    from . import gen_jobs
    job = await _job_for_owner(user, target_id)
    result = await gen_jobs.cancel(target_id) or job
    await db.audit(user, "media.job.cancel", str(target_id),
                   f"kind={job.get('kind')} status={result.get('status')}")
    return result


async def _squad_or_404(sid: int, user: dict, *, owner_only: bool):
    row = await fetch_one(
        "SELECT s.*, u.username AS owner_name FROM squads s LEFT JOIN users u ON u.id=s.owner_id WHERE s.id=?",
        (sid,))
    if not row:
        raise APIError(404, "小队不存在", DANGER_TARGET_MISSING)
    if owner_only:
        if int(row.get("owner_id") or 0) != int(user["id"]):
            raise APIError(403, "只有小队长可以执行该操作", DANGER_FORBIDDEN)
    else:
        await _require_admin(user, "squads")
    return row


async def _preview_squad_delete(user, target_id, payload, *, owner_only=False):
    try:
        sid = int(target_id)
    except Exception:
        raise APIError(404, "小队不存在", DANGER_TARGET_MISSING)
    row = await _squad_or_404(sid, user, owner_only=owner_only)
    members = await fetch_one("SELECT COUNT(*) c FROM squad_members WHERE squad_id=?", (sid,))
    agents = await fetch_one("SELECT COUNT(*) c FROM squad_agents WHERE squad_id=?", (sid,))
    convs = await fetch_one("SELECT COUNT(*) c FROM squad_conversations WHERE squad_id=?", (sid,))
    mc, ac, cc = int(members["c"] or 0), int(agents["c"] or 0), int(convs["c"] or 0)
    return {
        "title": "删除协作小队",
        "object_name": str(row.get("name") or f"#{sid}"),
        "impact_count": 1 + mc + ac + cc,
        "impact_scope": [f"永久删除小队「{row.get('name') or sid}」",
                         f"移除 {mc} 名成员关系、{ac} 个智能体绑定和 {cc} 条共享对话记录",
                         "成员账号、智能体和原始对话本身不会被删除"],
        "summary": f"将删除小队「{row.get('name') or sid}」及其成员、智能体和共享关系。",
        "irreversible_consequence": "小队删除后成员与共享关系无法恢复。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "删除小队",
        "confirm_hint": "请输入「删除小队」以确认",
        "object_version": _ver({"squad": row, "members": mc, "agents": ac, "conversations": cc}),
    }


async def _execute_squad_delete(user, target_id, payload, fresh, preview, *, owner_only=False):
    sid = int(target_id)
    row = await _squad_or_404(sid, user, owner_only=owner_only)
    await execute("DELETE FROM squads WHERE id=?", (sid,))
    await db.audit(user, "squad.delete", str(row.get("name") or sid),
                   f"owner={'self' if owner_only else 'admin'}")
    return {"ok": True}


async def _preview_squad_member_remove(user, target_id, payload, *, owner_only):
    try:
        sid = int(target_id)
        uid = int(payload.get("user_id") or 0)
    except Exception:
        raise APIError(404, "成员不存在", DANGER_TARGET_MISSING)
    row = await _squad_or_404(sid, user, owner_only=owner_only)
    if int(uid) == int(row.get("owner_id") or 0):
        raise APIError(400, "不能移除小队所有者，请先转移或删除小队", DANGER_TARGET_MISSING)
    member = await fetch_one(
        "SELECT sm.user_id, sm.role, u.username FROM squad_members sm "
        "LEFT JOIN users u ON u.id=sm.user_id WHERE sm.squad_id=? AND sm.user_id=?", (sid, uid))
    if not member:
        raise APIError(404, "该成员不在此小队", DANGER_TARGET_MISSING)
    return {
        "title": "移除小队成员",
        "object_name": str(member.get("username") or f"用户 #{uid}"),
        "impact_count": 1,
        "impact_scope": [f"将成员「{member.get('username') or uid}」从小队「{row.get('name') or sid}」移除",
                         "只删除成员关系，不会删除该用户的账号、对话或其他小队关系"],
        "summary": f"将把「{member.get('username') or uid}」移出小队「{row.get('name') or sid}」。",
        "irreversible_consequence": "移除后需要重新添加才能恢复小队访问。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "移除成员",
        "confirm_hint": "请输入「移除成员」以确认",
        "object_version": _ver({"squad": row, "member": member}),
    }


async def _execute_squad_member_remove(user, target_id, payload, fresh, preview, *, owner_only):
    sid = int(target_id)
    uid = int(payload.get("user_id") or 0)
    row = await _squad_or_404(sid, user, owner_only=owner_only)
    if int(uid) == int(row.get("owner_id") or 0):
        raise APIError(400, "不能移除小队所有者", DANGER_TARGET_MISSING)
    member = await fetch_one("SELECT user_id FROM squad_members WHERE squad_id=? AND user_id=?", (sid, uid))
    if not member:
        raise APIError(404, "该成员不在此小队", DANGER_TARGET_MISSING)
    await execute("DELETE FROM squad_members WHERE squad_id=? AND user_id=?", (sid, uid))
    await db.audit(user, "squad.member.remove", f"{sid}:{uid}", str(row.get("name") or ""))
    return {"ok": True}


async def _preview_squad_agent_remove(user, target_id, payload, *, owner_only):
    try:
        sid = int(target_id)
        aid = int(payload.get("agent_id") or 0)
    except Exception:
        raise APIError(404, "智能体绑定不存在", DANGER_TARGET_MISSING)
    row = await _squad_or_404(sid, user, owner_only=owner_only)
    bind = await fetch_one(
        "SELECT sa.agent_id, a.name FROM squad_agents sa LEFT JOIN agents a ON a.id=sa.agent_id "
        "WHERE sa.squad_id=? AND sa.agent_id=?", (sid, aid))
    if not bind:
        raise APIError(404, "该智能体未绑定到此小队", DANGER_TARGET_MISSING)
    return {
        "title": "解绑小队智能体",
        "object_name": str(bind.get("name") or f"智能体 #{aid}"),
        "impact_count": 1,
        "impact_scope": [f"解除智能体「{bind.get('name') or aid}」与小队「{row.get('name') or sid}」的绑定",
                         "只删除绑定关系，不会删除智能体本身或成员个人资源"],
        "summary": f"将从小队「{row.get('name') or sid}」解绑智能体「{bind.get('name') or aid}」。",
        "irreversible_consequence": "解绑后需要重新绑定才能恢复。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "解绑智能体",
        "confirm_hint": "请输入「解绑智能体」以确认",
        "object_version": _ver({"squad": row, "agent_id": aid}),
    }


async def _execute_squad_agent_remove(user, target_id, payload, fresh, preview, *, owner_only):
    sid = int(target_id)
    aid = int(payload.get("agent_id") or 0)
    row = await _squad_or_404(sid, user, owner_only=owner_only)
    bind = await fetch_one("SELECT agent_id FROM squad_agents WHERE squad_id=? AND agent_id=?", (sid, aid))
    if not bind:
        raise APIError(404, "该智能体未绑定到此小队", DANGER_TARGET_MISSING)
    await execute("DELETE FROM squad_agents WHERE squad_id=? AND agent_id=?", (sid, aid))
    await db.audit(user, "squad.agent.remove", f"{sid}:{aid}", str(row.get("name") or ""))
    return {"ok": True}


async def _preview_my_squad_delete(user, target_id, payload):
    return await _preview_squad_delete(user, target_id, payload, owner_only=True)


async def _execute_my_squad_delete(user, target_id, payload, fresh, preview):
    return await _execute_squad_delete(user, target_id, payload, fresh, preview, owner_only=True)


async def _preview_my_squad_member_remove(user, target_id, payload):
    return await _preview_squad_member_remove(user, target_id, payload, owner_only=True)


async def _execute_my_squad_member_remove(user, target_id, payload, fresh, preview):
    return await _execute_squad_member_remove(user, target_id, payload, fresh, preview, owner_only=True)


async def _preview_my_squad_agent_remove(user, target_id, payload):
    return await _preview_squad_agent_remove(user, target_id, payload, owner_only=True)


async def _execute_my_squad_agent_remove(user, target_id, payload, fresh, preview):
    return await _execute_squad_agent_remove(user, target_id, payload, fresh, preview, owner_only=True)


async def _preview_admin_squad_member_remove(user, target_id, payload):
    return await _preview_squad_member_remove(user, target_id, payload, owner_only=False)


async def _execute_admin_squad_member_remove(user, target_id, payload, fresh, preview):
    return await _execute_squad_member_remove(user, target_id, payload, fresh, preview, owner_only=False)


async def _preview_admin_squad_agent_remove(user, target_id, payload):
    return await _preview_squad_agent_remove(user, target_id, payload, owner_only=False)


async def _execute_admin_squad_agent_remove(user, target_id, payload, fresh, preview):
    return await _execute_squad_agent_remove(user, target_id, payload, fresh, preview, owner_only=False)


async def _share_for_actor(user, share_id):
    row = await fetch_one("SELECT * FROM conversation_shares WHERE id=?", (share_id,))
    if not row:
        raise APIError(404, "分享不存在", DANGER_TARGET_MISSING)
    if int(row.get("owner_id") or 0) != int(user["id"]):
        if not (user.get("role") == "admin" and await _admin_can(user, "conv_shares")):
            raise APIError(403, "只能撤销自己的分享", DANGER_FORBIDDEN)
    return row


async def _preview_my_share_revoke(user, target_id, payload):
    try:
        sid = int(target_id)
    except Exception:
        raise APIError(404, "分享不存在", DANGER_TARGET_MISSING)
    row = await _share_for_actor(user, sid)
    return {
        "title": "撤销对话分享",
        "object_name": str(row.get("title") or f"分享 #{sid}"),
        "impact_count": 1,
        "impact_scope": [f"永久删除分享记录 #{sid}（{row.get('visibility') or '-'}）",
                         "分享链接或令牌立即失效，原对话和消息不会被删除"],
        "summary": f"将撤销分享「{row.get('title') or sid}」，外部链接会立即失效。",
        "irreversible_consequence": "撤销后原分享令牌无法恢复，需要重新生成。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "撤销分享",
        "confirm_hint": "请输入「撤销分享」以确认",
        "object_version": _ver(row),
    }


async def _execute_my_share_revoke(user, target_id, payload, fresh, preview):
    sid = int(target_id)
    row = await _share_for_actor(user, sid)
    await execute("DELETE FROM conversation_shares WHERE id=?", (sid,))
    await db.audit(user, "share.revoke", str(sid), str(row.get("title") or ""))
    return {"ok": True}


async def _preview_retention_cleanup(user, target_id, payload):
    await _require_admin(user, "deploy")
    from . import retention
    st = await retention.stats()
    return {
        "title": "清理过期生成文件",
        "object_name": "已过期的生成文件",
        "impact_count": int(st.get("pending_cleanup") or 0),
        "impact_scope": [f"删除 {int(st.get('pending_cleanup') or 0)} 个已过期文件，释放约 "
                         f"{int(st.get('pending_bytes') or 0) / 2**20:.1f} MB",
                         "只清理已到期的生成文件物理文件；数据库记录保留并标记已清理"],
        "summary": "将清理所有已到期的生成文件，未到期文件不受影响。",
        "irreversible_consequence": "过期文件删除后无法恢复。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "清理过期文件",
        "confirm_hint": "请输入「清理过期文件」以确认",
        "object_version": _ver({"pending": st.get("pending_cleanup"), "bytes": st.get("pending_bytes"),
                                "days": st.get("days")}),
    }


async def _execute_retention_cleanup(user, target_id, payload, fresh, preview):
    await _require_admin(user, "deploy")
    from . import retention
    result = await retention.cleanup_once()
    await db.audit(user, "files.retention.cleanup", detail=f"清理{result['removed']}个")
    return {"ok": True, "result": result, **await retention.stats()}


async def _preview_shortcuts_remove(user, target_id, payload):
    await _require_admin(user, "deploy")
    from . import shortcuts
    st = await run_in_threadpool(shortcuts.status)
    items = [x for x in (st.get("items") or []) if x.get("exists")]
    return {
        "title": "删除桌面快捷方式",
        "object_name": "工作台桌面图标",
        "impact_count": len(items),
        "impact_scope": [f"删除桌面上的 {len(items)} 个工作台快捷方式：{st.get('desktop') or '-'}",
                         "只删除快捷方式文件，不影响正在运行的服务和用户数据"],
        "summary": "将删除桌面上的工作台快捷方式。",
        "irreversible_consequence": "删除后需要时可重新创建快捷方式。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "删除桌面图标",
        "confirm_hint": "请输入「删除桌面图标」以确认",
        "object_version": _ver({"desktop": st.get("desktop"), "items": items}),
    }


async def _execute_shortcuts_remove(user, target_id, payload, fresh, preview):
    await _require_admin(user, "deploy")
    from . import shortcuts
    res = await run_in_threadpool(shortcuts.remove)
    await db.audit(user, "system.shortcuts.remove", res.get("desktop", ""), "")
    if not res.get("ok"):
        raise APIError(409, str(res.get("message") or "删除桌面图标失败"), DANGER_TARGET_MISSING)
    return res


async def _preview_autostart_disable(user, target_id, payload):
    await _require_admin(user, "deploy")
    from . import autostart
    st = await run_in_threadpool(autostart.status)
    return {
        "title": "关闭开机自启",
        "object_name": "开机自启注册项",
        "impact_count": 1,
        "impact_scope": [f"移除开机自启注册项（{st.get('mechanism') or '未开启'}）：{st.get('path') or '-'}",
                         "只删除自启注册项，不会停止当前正在运行的服务"],
        "summary": "将关闭工作台开机自启并移除对应注册项。",
        "irreversible_consequence": "关闭后需要重新开启才能在开机时自动启动。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "关闭开机自启",
        "confirm_hint": "请输入「关闭开机自启」以确认",
        "object_version": _ver(st),
    }


async def _execute_autostart_disable(user, target_id, payload, fresh, preview):
    await _require_admin(user, "deploy")
    from . import autostart
    res = await run_in_threadpool(autostart.disable)
    if not res.get("ok"):
        raise APIError(409, str(res.get("message") or "关闭开机自启失败"), DANGER_TARGET_MISSING)
    await db.audit(user, "system.autostart.off", res.get("mechanism", ""), res.get("path", ""))
    return res


async def _preview_storage_update(user, target_id, payload):
    await _require_admin(user, "deploy")
    from . import storage
    st = await run_in_threadpool(storage.status)
    models = str(payload.get("models_dir") if payload.get("models_dir") is not None else st.get("models_dir") or "").strip()
    platforms = str(payload.get("platforms_dir") if payload.get("platforms_dir") is not None else st.get("platforms_dir") or "").strip()
    if not models and not platforms:
        raise APIError(400, "没有要修改的目录", DANGER_TARGET_MISSING)
    return {
        "title": "修改存储目录",
        "object_name": "模型与部署平台目录",
        "impact_count": 2,
        "impact_scope": [f"模型目录：{st.get('models_dir')} → {models or st.get('models_dir')}",
                         f"部署平台目录：{st.get('platforms_dir')} → {platforms or st.get('platforms_dir')}",
                         "只修改配置路径并创建目录，不会自动搬移已有文件；重启后按新目录加载"],
        "summary": "将修改模型/部署平台存储目录，已有文件不会自动迁移。",
        "irreversible_consequence": "配置覆盖后旧目录路径不再使用，原目录中的文件不会自动迁移。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "修改存储目录",
        "confirm_hint": "请输入「修改存储目录」以确认",
        "object_version": _ver({"models_dir": st.get("models_dir"), "platforms_dir": st.get("platforms_dir"),
                                "new_models": models, "new_platforms": platforms}),
    }


async def _execute_storage_update(user, target_id, payload, fresh, preview):
    await _require_admin(user, "deploy")
    from . import storage
    try:
        result = await run_in_threadpool(
            storage.set_paths, payload.get("models_dir"), payload.get("platforms_dir"))
    except ValueError as exc:
        raise APIError(400, str(exc), DANGER_TARGET_MISSING) from exc
    await db.audit(user, "settings.storage", detail=json.dumps(
        {"models_dir": result.get("models_dir"), "platforms_dir": result.get("platforms_dir")},
        ensure_ascii=False))
    return result


async def _preview_admin_squad_delete(user, target_id, payload):
    return await _preview_squad_delete(user, target_id, payload, owner_only=False)


async def _execute_admin_squad_delete(user, target_id, payload, fresh, preview):
    return await _execute_squad_delete(user, target_id, payload, fresh, preview, owner_only=False)


# ---------------------------------------------------------------- T2 batch5

def _model_state(row: dict, cfg: dict) -> dict:
    from ..config import model_row_path
    importable = int(row.get("installable", 1))
    info = {"row": row, "importable": importable}
    if (row.get("source_kind") or "") == "import":
        info.update(path=str(row.get("file_path") or ""), bytes=0, kind="import")
        return info
    if importable:
        path = model_row_path(cfg, row)
        part = path.with_name(path.name + ".part")
        size = 0
        for p in (path, part):
            try:
                if p.is_file():
                    size += p.stat().st_size
            except OSError:
                pass
        info.update(path=str(path), bytes=size, kind="gguf")
    elif (row.get("engine") or "") == "Ollama" or row.get("ollama_tag"):
        info.update(path=str(row.get("ollama_tag") or ""), bytes=0, kind="ollama")
    else:
        info.update(path=str(row.get("key") or ""), bytes=0, kind="repo")
    return info


async def _preview_model_discard(user, target_id, payload):
    await _require_admin(user, "models")
    from ..config import load_config
    key = str(target_id or "").strip()
    row = await fetch_one("SELECT * FROM models WHERE key=?", (key,))
    if not row:
        raise APIError(404, "模型不存在", MODEL_NOT_FOUND)
    cfg = load_config()
    st = _model_state(row, cfg)
    label = row.get("label") or key
    if st["kind"] == "import":
        raise APIError(409, "这是导入的外部模型，程序不会删除原文件；请使用「移出清单」", DANGER_TARGET_MISSING)
    return {
        "title": "删除本地模型副本",
        "object_name": f"{label}（{key}）",
        "impact_count": 1,
        "impact_scope": [
            f"删除本地副本：{st['path']}",
            f"预计释放 {int(st['bytes'] or 0)} 字节",
            "模型清单条目保留，可重新下载；聊天历史不受影响",
        ],
        "summary": "将删除该模型的本地副本文件，模型清单保留。",
        "irreversible_consequence": "本地文件删除后需重新下载；正在被引擎使用或下载中的模型会被拒绝。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "删除本地副本",
        "confirm_hint": "请输入「删除本地副本」以确认",
        "object_version": _ver({"key": key, "row": {k: row.get(k) for k in (
            "label", "filename", "engine", "ollama_tag", "source_kind", "total_bytes")},
            "path": st["path"], "bytes": st["bytes"]}),
    }


async def _execute_model_discard(user, target_id, payload, fresh, preview):
    await _require_admin(user, "models")
    from ..config import load_config
    from ..routers.models import _check_model_idle, _discard_copy
    key = str(target_id or "").strip()
    row = await fetch_one("SELECT * FROM models WHERE key=?", (key,))
    if not row:
        raise APIError(409, "模型已不存在", DANGER_TARGET_MISSING)
    cfg = load_config()
    res = await _discard_copy(key, row, cfg)
    if not res.get("ok"):
        raise APIError(409, res.get("msg") or "删除失败", DANGER_TARGET_MISSING)
    await db.audit(user, "model.discard", key, detail=str(res.get("msg") or "")[:300])
    return res


async def _preview_model_delete(user, target_id, payload):
    await _require_admin(user, "models")
    from ..config import load_config
    key = str(target_id or "").strip()
    row = await fetch_one("SELECT * FROM models WHERE key=?", (key,))
    if not row:
        raise APIError(404, "模型不存在", MODEL_NOT_FOUND)
    cfg = load_config()
    st = _model_state(row, cfg)
    label = row.get("label") or key
    imported = st["kind"] == "import"
    return {
        "title": "移出模型清单",
        "object_name": f"{label}（{key}）",
        "impact_count": 1,
        "impact_scope": [
            f"从模型清单移除「{label}」",
            ("外部导入模型，不会删除原盘文件：" + (st["path"] or "原始路径")) if imported
            else "本地副本仍在时会拒绝移出；如已删除副本则确认后仅移除清单记录",
            "默认模型/路由若引用该模型将不可用",
        ],
        "summary": f"将从模型清单移除「{label}」。",
        "irreversible_consequence": "清单条目移除后需重新导入或重新下载；不会删除导入的外部文件。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "移出模型清单",
        "confirm_hint": "请输入「移出模型清单」以确认",
        "object_version": _ver({"key": key, "label": label, "row": {k: row.get(k) for k in (
            "filename", "engine", "ollama_tag", "source_kind", "installable", "file_path")}}),
    }


async def _execute_model_delete(user, target_id, payload, fresh, preview):
    await _require_admin(user, "models")
    from ..config import load_config, model_row_path
    from ..routers.models import _check_model_idle
    from .. import ollama_tags
    from . import platform_deploy, hf_models
    key = str(target_id or "").strip()
    row = await fetch_one("SELECT * FROM models WHERE key=?", (key,))
    if not row:
        raise APIError(409, "模型已不存在", DANGER_TARGET_MISSING)
    cfg = load_config()
    await _check_model_idle(key, row, cfg)
    imported = (row.get("source_kind") or "") == "import"
    present = False
    if not imported:
        if int(row.get("installable", 1)):
            path = model_row_path(cfg, row)
            part = path.with_name(path.name + ".part")
            present = bool(row.get("filename")) and (path.exists() or part.exists())
        elif (row.get("engine") or "") == "Ollama" or row.get("ollama_tag"):
            tag = str(row.get("ollama_tag") or "")
            present = bool(tag) and ollama_tags.tag_in(
                tag, ollama_tags.local_tags(platform_deploy.ollama_models_dir(cfg)))
        else:
            present = hf_models.downloaded(cfg, key)
    if present:
        raise APIError(409, "本地副本还在，请先删除本地副本再移出清单", DANGER_TARGET_MISSING)
    await execute("DELETE FROM models WHERE key=?", (key,))
    await db.audit(user, "model.delete", key, "remove_file=False")
    return {"ok": True}


async def _model_partial_inventory(cfg: dict) -> dict:
    from ..config import model_row_path
    from . import llama, hf_models, platform_deploy
    rows = await fetch_all("SELECT * FROM models")
    files: list[str] = []
    skipped: list[str] = []
    total = 0
    for row in rows:
        key = row["key"]
        if llama.download_active(key):
            skipped.append(key)
            continue
        if (row.get("engine") or "") == "Ollama" or row.get("ollama_tag"):
            continue
        if int(row.get("installable", 1)):
            path = model_row_path(cfg, row)
            part = path.with_name(path.name + ".part")
            if len(part.name) > 5 and part.name.endswith(".part") and part.is_file():
                try:
                    total += part.stat().st_size
                    files.append(path.name)
                except OSError:
                    continue
        else:
            st = hf_models.status(key)
            if st.get("running"):
                skipped.append(key)
                continue
            dest = Path(cfg["models_dir"]) / key
            if dest.is_dir() and not (dest / ".workbench-downloaded").exists():
                files.append(key)
    ollama = platform_deploy.cleanup_orphan_partials(dry_run=True)
    return {"files": files, "skipped": skipped, "bytes": total,
            "ollama": ollama, "rows": rows}


async def _preview_models_cleanup(user, target_id, payload):
    await _require_admin(user, "models")
    from ..config import load_config
    cfg = load_config()
    inv = await _model_partial_inventory(cfg)
    ollama = inv["ollama"]
    if not ollama.get("ok", True):
        raise APIError(409, ollama.get("msg") or "当前无法清理", DANGER_TARGET_MISSING)
    count = len(inv["files"]) + int(ollama.get("count") or 0)
    total = inv["bytes"] + int(ollama.get("bytes") or 0)
    scope = [
        f"清理 GGUF .part 与半截仓库目录 {len(inv['files'])} 项：{', '.join(inv['files'][:8]) or '无'}",
        f"清理 Ollama 孤儿分片 {int(ollama.get('count') or 0)} 项：" +
        (", ".join(ollama.get("files") or []) or "无"),
        f"预计释放 {total} 字节；已下载完成的模型不受影响",
    ]
    if inv["skipped"]:
        scope.append(f"正在下载将跳过：{', '.join(inv['skipped'])}")
    return {
        "title": "清理半截下载",
        "object_name": "未完成的模型下载与孤儿分片",
        "impact_count": count,
        "impact_scope": scope,
        "summary": f"将清理 {count} 项未完成的下载分片/目录，释放约 {total} 字节。",
        "irreversible_consequence": "半截下载删除后需重新开始下载；不影响已完成的模型。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "清理半截下载",
        "confirm_hint": "请输入「清理半截下载」以确认",
        "object_version": _ver({"files": inv["files"], "skipped": inv["skipped"],
                                "ollama": ollama.get("files"), "bytes": total}),
    }


async def _execute_models_cleanup(user, target_id, payload, fresh, preview):
    await _require_admin(user, "models")
    from ..config import load_config, model_row_path
    from . import llama, hf_models, platform_deploy
    cfg = load_config()
    freed = 0
    removed: list[str] = []
    skipped: list[str] = []
    rows = await fetch_all("SELECT * FROM models")
    for row in rows:
        key = row["key"]
        if llama.download_active(key):
            skipped.append(key)
            continue
        if (row.get("engine") or "") == "Ollama" or row.get("ollama_tag"):
            continue
        if int(row.get("installable", 1)):
            path = model_row_path(cfg, row)
            part = path.with_name(path.name + ".part")
            if len(part.name) > 5 and part.name.endswith(".part") and part.is_file():
                try:
                    freed += part.stat().st_size
                    part.unlink()
                    removed.append(path.name)
                except OSError:
                    continue
        else:
            st = hf_models.status(key)
            if st.get("running"):
                skipped.append(key)
                continue
            dest = Path(cfg["models_dir"]) / key
            if dest.is_dir() and not (dest / ".workbench-downloaded").exists():
                size = sum((p.stat().st_size for p in dest.rglob("*") if p.is_file()), 0)
                if hf_models.remove(key).get("ok"):
                    freed += size
                    removed.append(key)
    ollama = platform_deploy.cleanup_orphan_partials()
    freed += int(ollama.get("bytes") or 0)
    count = len(removed) + int(ollama.get("count") or 0)
    await db.audit(user, "model.cleanup.partials", detail=f"{count} 个，{freed} bytes")
    return {"ok": True, "bytes": freed, "count": count, "removed": removed,
            "skipped": skipped, "msg": f"已清理 {count} 个半截文件，释放 {freed} 字节"}


async def _cluster_node_state(target_id: str) -> tuple[int, dict]:
    from . import agent_tls
    try:
        nid = int(target_id)
    except Exception:
        raise APIError(404, "节点不存在", DANGER_TARGET_MISSING)
    row = await fetch_one("SELECT * FROM cluster_nodes WHERE id=?", (nid,))
    if not row:
        raise APIError(404, "节点不存在", DANGER_TARGET_MISSING)
    meta = agent_tls.certificate_meta(row)
    return nid, {"row": row, "meta": meta}


async def _preview_cluster_cert_issue(user, target_id, payload):
    await _require_admin(user, "cluster")
    nid, st = await _cluster_node_state(target_id)
    node, meta = st["row"], st["meta"]
    if (node.get("pair_state") or "") == "pending":
        raise APIError(409, "节点还没批准，批准后会自动签发证书", DANGER_TARGET_MISSING)
    return {
        "title": "签发节点证书",
        "object_name": str(node.get("name") or f"节点 #{nid}"),
        "impact_count": 1,
        "impact_scope": [
            f"为节点「{node.get('name') or nid}」生成新的客户端证书并打包 CA/证书/私钥压缩包",
            "旧证书立即失效，节点代理必须解压覆盖并重启才能继续上报",
            f"当前证书指纹：{meta.get('fingerprint_short') or '无'}",
        ],
        "summary": "将签发新节点证书并使旧证书立即失效。",
        "irreversible_consequence": "旧证书吊销不可恢复，节点需重新配置证书后才能继续通信。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "签发节点证书",
        "confirm_hint": "请输入「签发节点证书」以确认",
        "object_version": _ver({"node_id": nid, "pair_state": node.get("pair_state"),
                                "fp": meta.get("fingerprint"), "revoked": meta.get("revoked_at")}),
    }


async def _execute_cluster_cert_issue(user, target_id, payload, fresh, preview):
    await _require_admin(user, "cluster")
    import base64
    from . import agent_tls
    nid, st = await _cluster_node_state(target_id)
    node = st["row"]
    try:
        cert = await agent_tls.issue_certificate(nid, keep_key=False)
    except ValueError as exc:
        raise APIError(409, str(exc), DANGER_TARGET_MISSING) from exc
    await db.audit(user, "cluster.node.cert.issue", target=str(nid),
                   detail=cert["fingerprint"][:16])
    bundle = agent_tls.bundle_zip(str(node.get("name") or nid), cert)
    return {"ok": True, "node_id": nid, "filename": f"workbench-node-{nid}-cert.zip",
            "fingerprint": cert.get("fingerprint") or "",
            "bundle_base64": base64.b64encode(bundle).decode("ascii")}


async def _preview_cluster_cert_revoke(user, target_id, payload):
    await _require_admin(user, "cluster")
    nid, st = await _cluster_node_state(target_id)
    node, meta = st["row"], st["meta"]
    if not meta.get("has_cert"):
        raise APIError(409, "该节点当前没有可吊销的证书", DANGER_TARGET_MISSING)
    if meta.get("revoked"):
        raise APIError(409, "该节点证书已经吊销", DANGER_TARGET_MISSING)
    return {
        "title": "吊销节点证书",
        "object_name": str(node.get("name") or f"节点 #{nid}"),
        "impact_count": 1,
        "impact_scope": [
            f"吊销节点「{node.get('name') or nid}」的客户端证书",
            f"当前证书指纹：{meta.get('fingerprint_short') or '无'}",
            "吊销后节点代理立刻停止上报，需重新签发才能恢复",
        ],
        "summary": "将吊销该节点当前证书。",
        "irreversible_consequence": "证书吊销后不可恢复，节点需重新签发并配置证书。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "吊销节点证书",
        "confirm_hint": "请输入「吊销节点证书」以确认",
        "object_version": _ver({"node_id": nid, "fp": meta.get("fingerprint"),
                                "revoked": meta.get("revoked_at")}),
    }


async def _execute_cluster_cert_revoke(user, target_id, payload, fresh, preview):
    await _require_admin(user, "cluster")
    from . import agent_tls
    nid, st = await _cluster_node_state(target_id)
    await agent_tls.revoke_certificate(nid)
    await db.audit(user, "cluster.node.cert.revoke", target=str(nid))
    row = await fetch_one("SELECT * FROM cluster_nodes WHERE id=?", (nid,))
    return {"ok": True, "certificate": agent_tls.certificate_meta(row or {})}


async def _preview_requests_clear(user, target_id, payload):
    await _require_admin(user, "requests")
    try:
        days = int(payload.get("before_days") if payload.get("before_days") is not None else 7)
    except Exception:
        raise APIError(400, "before_days 无效", DANGER_TARGET_MISSING)
    if days < 0 or days > 365:
        raise APIError(400, "before_days 需在 0–365 之间", DANGER_TARGET_MISSING)
    cutoff = time.time() - days * 86400
    r = await fetch_one("SELECT COUNT(*) c FROM requests WHERE created_at<?", (cutoff,))
    s = await fetch_one("SELECT COUNT(*) c FROM spans WHERE created_at<?", (cutoff,))
    rc, sc = int((r or {}).get("c") or 0), int((s or {}).get("c") or 0)
    return {
        "title": "清理调用记录",
        "object_name": f"{days} 天前的调用记录与链路",
        "impact_count": rc + sc,
        "impact_scope": [
            f"永久删除 {days} 天前的调用记录 {rc} 条",
            f"永久删除 {days} 天前的链路追踪 spans {sc} 条",
            f"截止时间戳：{int(cutoff)}（保留更近的记录）",
        ],
        "summary": f"将永久删除 {days} 天前的 {rc} 条调用记录与 {sc} 条链路记录。",
        "irreversible_consequence": "调用记录和链路详情删除后不可恢复，审计日志不受影响。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "清理调用记录",
        "confirm_hint": "请输入「清理调用记录」以确认",
        "object_version": _ver({"days": days, "rc": rc, "sc": sc}),
    }


async def _execute_requests_clear(user, target_id, payload, fresh, preview):
    await _require_admin(user, "requests")
    from ..repo import observability
    try:
        days = int(payload.get("before_days") if payload.get("before_days") is not None else 7)
    except Exception:
        raise APIError(400, "before_days 无效", DANGER_TARGET_MISSING)
    cutoff = time.time() - days * 86400
    await observability.clear_requests(cutoff)
    await db.audit(user, "admin.requests.clear", target=f"before_days={days}")
    return {"ok": True, "cutoff": cutoff, "before_days": days}


async def _preview_auth_secret_clear(user, target_id, payload):
    await _require_admin(user, "auth")
    from . import auth_config, auth_providers
    raw = str(target_id or "")
    provider, _, key = raw.partition(":")
    provider = provider.strip().lower()
    if provider not in auth_config.SCHEMAS or key not in auth_config.SECRET_KEYS.get(provider, ()):
        raise APIError(400, "不是该登录方式的密钥字段", DANGER_TARGET_MISSING)
    env_map = {
        "client_secret": "CLIENT_SECRET", "app_secret": "APP_SECRET",
        "sms_key": "SMS_KEY", "sms_secret": "SMS_SECRET", "smtp_password": "SMTP_PASSWORD",
    }
    env_name = "WORKBENCH_" + provider.upper() + "_" + env_map.get(key, key.upper())
    if os.getenv(env_name) not in (None, ""):
        raise APIError(409, f"该密钥由环境变量 {env_name} 提供，清除文件配置不会生效；请修改环境变量",
                       DANGER_TARGET_MISSING)
    data = auth_providers._file_settings() or {}
    entry = dict(data.get(provider) or {})
    if not entry.get(key):
        raise APIError(409, "该密钥当前未配置", DANGER_TARGET_MISSING)
    info = auth_config.item(provider)
    field_label = key
    for f in auth_config._schema_fields(provider):
        if f.get("key") == key:
            field_label = f.get("label") or key
            break
    return {
        "title": "清除登录方式密钥",
        "object_name": f"{info.get('label') or provider} / {field_label}（{key}）",
        "impact_count": 1,
        "impact_scope": [
            f"清除登录方式「{info.get('label') or provider}」的密钥字段 {field_label}（{key}）",
            f"当前登录方式状态：{'已启用' if info.get('enabled') else '未启用'}，"
            f"配置{'完整' if info.get('ready') else '不完整'}",
            "仅影响之后使用该登录方式的登录；已登录用户的现有会话不受影响",
            "用户名密码登录始终保留，不会导致管理员锁死；重新填写密钥即可恢复该登录方式",
        ],
        "summary": "将清除该项登录配置中的密钥。",
        "irreversible_consequence": "密钥清除后无法恢复，需重新填写。",
        "risk": "high",
        "confirm_mode": "phrase",
        "confirm_phrase": "清除登录密钥",
        "confirm_hint": "请输入「清除登录密钥」以确认",
        "object_version": _ver({"provider": provider, "key": key,
                                "v": str(entry.get(key) or "")[-6:], "len": len(str(entry.get(key) or "")),
                                "enabled": bool(info.get("enabled")), "ready": bool(info.get("ready"))}),
    }


async def _execute_auth_secret_clear(user, target_id, payload, fresh, preview):
    await _require_admin(user, "auth")
    from . import auth_config
    provider, _, key = str(target_id or "").partition(":")
    provider = provider.strip().lower()
    try:
        auth_config.clear_secret(provider, key)
    except ValueError as exc:
        raise APIError(400, str(exc), DANGER_TARGET_MISSING) from exc
    await db.audit(user, f"auth_config.{provider}.clear_secret", target=key, detail="清除密钥")
    return {"ok": True}


async def _preview_org_logo_delete(user, target_id, payload):
    await _require_admin(user, "org")
    from ..config import load_config
    cfg = load_config()
    name = str(cfg.get("brand_logo") or "")
    if not name:
        raise APIError(409, "当前没有自定义 Logo", DANGER_TARGET_MISSING)
    return {
        "title": "删除企业 Logo",
        "object_name": name,
        "impact_count": 1,
        "impact_scope": [
            f"删除上传的企业 Logo 文件 {name}",
            "恢复默认图标；登录页与控制台品牌区同步变化",
        ],
        "summary": "将删除当前自定义 Logo 并恢复默认图标。",
        "irreversible_consequence": "删除后需重新上传 Logo 文件。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "删除企业图标",
        "confirm_hint": "请输入「删除企业图标」以确认",
        "object_version": _ver({"brand_logo": name}),
    }


async def _execute_org_logo_delete(user, target_id, payload, fresh, preview):
    await _require_admin(user, "org")
    from . import branding
    res = branding.remove_logo()
    await db.audit(user, "org.logo.delete", "Logo", "恢复默认图标")
    return res


async def _preview_workbench_file_delete(user, target_id, payload):
    from ..config import EXPORT_DIR
    from . import retention
    try:
        fid = int(str(target_id).strip())
    except Exception:
        raise APIError(404, "生成文件不存在", FILE_NOT_FOUND)
    row = await fetch_one(
        "SELECT id,user_id,name,kind,stored_name,mime,size,created_at,expires_at,deleted_at,conversation_id,message_id "
        "FROM generated_files WHERE id=? AND user_id=?", (fid, int(user["id"])))
    if not row:
        raise APIError(404, "生成文件不存在或无权操作", FILE_NOT_FOUND)
    status = retention.expiry_fields(row.get("expires_at"), row.get("deleted_at") or 0)
    if status.get("cleaned") or status.get("expired"):
        raise APIError(409, "文件已到期或已被自动清理", DANGER_TARGET_MISSING)
    stored = Path(str(row.get("stored_name") or "")).name
    if not stored or stored != str(row.get("stored_name") or ""):
        raise APIError(409, "文件存储路径不合法，已拒绝删除", DANGER_TARGET_IN_USE)
    path = EXPORT_DIR / stored
    exists = path.exists()
    if exists:
        try:
            exists = path.is_file()
        except OSError:
            raise APIError(409, "文件状态异常，已拒绝删除", DANGER_TARGET_IN_USE)
    refs = await fetch_one("SELECT COUNT(*) c FROM messages WHERE conversation_id=?",
                           (row.get("conversation_id"),)) if row.get("conversation_id") else {"c": 0}
    scope = [
        f"删除生成文件「{row.get('name') or fid}」（#{fid}，{row.get('kind') or 'file'}，{int(row.get('size') or 0)} 字节）",
        f"同时删除数据库索引并移除磁盘原件（{'存在' if exists else '已不存在'}）",
        f"不会删除原对话与消息（相关对话约 {int((refs or {}).get('c') or 0)} 条消息），但消息中的文件卡片将标记为已删除",
        "生成文件删除后无法恢复，需要重新生成",
    ]
    return {
        "title": "删除生成文件",
        "object_name": str(row.get("name") or f"文件 #{fid}"),
        "impact_count": 1,
        "impact_scope": scope,
        "summary": f"将永久删除生成文件「{row.get('name') or fid}」及磁盘原件。",
        "irreversible_consequence": "文件与索引删除后无法恢复，需要重新生成。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "删除生成文件",
        "confirm_hint": "请输入「删除生成文件」以确认",
        "object_version": _ver({"id": fid, "user_id": row.get("user_id"), "stored_name": stored,
                                "name": row.get("name"), "size": row.get("size"),
                                "deleted_at": row.get("deleted_at") or 0,
                                "conversation_id": row.get("conversation_id"),
                                "message_id": row.get("message_id")}),
    }


async def _execute_workbench_file_delete(user, target_id, payload, fresh, preview):
    from ..config import EXPORT_DIR
    fid = int(str(target_id).strip())
    row = await fetch_one(
        "SELECT id,user_id,name,kind,stored_name,size,conversation_id,message_id "
        "FROM generated_files WHERE id=? AND user_id=? AND deleted_at=0", (fid, int(user["id"])))
    if not row:
        raise APIError(409, "生成文件已被删除或状态已变化", DANGER_VERSION_CONFLICT)
    stored = Path(str(row.get("stored_name") or "")).name
    if not stored or stored != str(row.get("stored_name") or ""):
        raise APIError(409, "文件存储路径不合法，已拒绝删除", DANGER_TARGET_IN_USE)
    path = EXPORT_DIR / stored
    removed = False
    try:
        if path.exists():
            path.unlink()
            removed = True
    except OSError as exc:
        raise APIError(500, str(exc) or "删除生成文件失败", FILE_PROCESS_FAILED) from exc
    now = time.time()
    async with write_transaction() as conn:
        await conn.execute("UPDATE generated_files SET deleted_at=? WHERE id=? AND user_id=? AND deleted_at=0",
                           (now, fid, int(user["id"])))
    await db.audit(user, "workbench.file.delete", f"file:{fid}",
                   f"name={row.get('name') or ''} size={int(row.get('size') or 0)} "
                   f"kind={row.get('kind') or ''} file_removed={removed}")
    return {"ok": True, "deleted": "generated_file", "id": fid, "name": row.get("name"),
            "file_removed": removed}


async def _preview_workbench_task_delete(user, target_id, payload):
    try:
        tid = int(target_id)
    except Exception:
        raise APIError(404, "任务不存在", WORKBENCH_NOT_FOUND)
    row = await fetch_one("SELECT * FROM scheduled_tasks WHERE id=? AND user_id=?",
                          (tid, int(user["id"])))
    if not row:
        raise APIError(404, "任务不存在", WORKBENCH_NOT_FOUND)
    runs = await fetch_one("SELECT COUNT(*) c FROM task_runs WHERE task_id=? AND user_id=?",
                           (tid, int(user["id"])))
    rc = int((runs or {}).get("c") or 0)
    return {
        "title": "删除定时任务",
        "object_name": str(row.get("title") or f"任务 #{tid}"),
        "impact_count": 1 + rc,
        "impact_scope": [
            f"删除定时任务「{row.get('title') or tid}」",
            f"同时删除该任务的 {rc} 条运行记录",
            "已生成的工作台文件与对话不受影响",
        ],
        "summary": "将永久删除该定时任务及其运行历史。",
        "irreversible_consequence": "任务与运行记录删除后无法恢复，后续不再自动触发。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "删除定时任务",
        "confirm_hint": "请输入「删除定时任务」以确认",
        "object_version": _ver({"id": tid, "title": row.get("title"), "updated_at": row.get("updated_at"),
                                "enabled": row.get("enabled"), "runs": rc}),
    }


async def _execute_workbench_task_delete(user, target_id, payload, fresh, preview):
    from ..errors import SCHEDULED_TASK_NOT_FOUND
    tid = int(target_id)
    row = await fetch_one("SELECT id FROM scheduled_tasks WHERE id=? AND user_id=?",
                          (tid, int(user["id"])))
    if not row:
        raise APIError(409, "任务已不存在", SCHEDULED_TASK_NOT_FOUND)
    async with write_transaction() as conn:
        await conn.execute("DELETE FROM task_runs WHERE task_id=? AND user_id=?", (tid, int(user["id"])))
        await conn.execute("DELETE FROM scheduled_tasks WHERE id=? AND user_id=?", (tid, int(user["id"])))
    await db.audit(user, "workbench.task.delete", target=str(tid))
    return {"ok": True}


async def _preview_agent_skill_import(user, target_id, payload):
    await _require_admin(user, "skills")
    from . import agent_skills as asvc
    path = str(payload.get("path") or "").strip().strip('"')
    if not path:
        raise APIError(400, "请填写 Agent Skill 目录或压缩包路径", DANGER_TARGET_MISSING)
    p = Path(path).expanduser()
    if not p.exists():
        raise APIError(400, f"路径不存在：{path}", DANGER_TARGET_MISSING)
    existing = await run_in_threadpool(asvc.list_all)
    return {
        "title": "覆盖导入 Agent Skill",
        "object_name": p.name,
        "impact_count": len(existing),
        "impact_scope": [
            f"从本机路径导入 Agent Skill：{path}",
            "如存在同名技能，将删除原技能目录并替换为新文件，审批状态重置为待审批",
            f"当前已登记 Agent Skill {len(existing)} 个："
            + ("、".join(str(x.get("slug")) for x in existing[:8]) or "无"),
        ],
        "summary": "将覆盖同名 Agent Skill 的文件与登记记录，并重新进入待审批状态。",
        "irreversible_consequence": "被覆盖技能的原目录文件会被删除，需重新导入旧版本恢复。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "覆盖导入技能",
        "confirm_hint": "请输入「覆盖导入技能」以确认",
        "object_version": _ver({"path": path, "existing": [(x.get("slug"), x.get("approved"), x.get("updated_at")) for x in existing]}),
    }


async def _execute_agent_skill_import(user, target_id, payload, fresh, preview):
    await _require_admin(user, "skills")
    if payload.get("overwrite") is not True:
        raise APIError(400, "覆盖导入需要 overwrite=true", DANGER_TARGET_MISSING)
    path = str(payload.get("path") or "").strip().strip('"')
    from . import agent_skills as asvc, skills as skill_registry
    try:
        item = await run_in_threadpool(asvc.import_path, path, True)
    except Exception as exc:
        raise APIError(400, f"技能导入失败：{exc}", DANGER_TARGET_MISSING) from exc
    await db.audit(user, "agent_skill.import", item.get("name", ""),
                   f"slug={item.get('slug')} from={path[:200]} overwrite=1")
    skill_registry.reload_agent_skills()
    item["missing"] = await run_in_threadpool(asvc.missing_files, item)
    return item


async def _preview_media_manifest_import(user, target_id, payload):
    await _require_admin(user, "agents")
    kind = str(payload.get("kind") or "workflow")
    raw = payload.get("manifest")
    if not isinstance(raw, dict):
        raise APIError(400, "清单内容无效", DANGER_TARGET_MISSING)
    from . import media_manifest
    try:
        manifest = await run_in_threadpool(media_manifest.normalize, kind, raw)
    except Exception as exc:
        raise APIError(400, f"清单无效：{exc}", DANGER_TARGET_MISSING) from exc
    slug = manifest["slug"]
    existing = await fetch_one("SELECT * FROM media_manifests WHERE kind=? AND slug=?", (kind, slug))
    scope = [f"导入 {kind} 清单「{manifest.get('name') or slug}」（{slug}）"]
    if existing:
        scope += ["已存在同名清单：将替换其清单内容，内容变化时状态退回待审批",
                  "普通模型/工作流的已有审批状态可能被重置"]
    return {
        "title": "覆盖导入媒体清单" if existing else "导入媒体清单",
        "object_name": f"{manifest.get('name') or slug}（{slug}）",
        "impact_count": 1,
        "impact_scope": scope,
        "summary": "将覆盖已有媒体清单内容并重置待审批。" if existing else "将导入新的媒体清单。",
        "irreversible_consequence": "原清单内容会被替换，需要从备份或旧文件恢复。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "覆盖清单" if existing else "导入清单",
        "confirm_hint": f"请输入「{'覆盖清单' if existing else '导入清单'}」以确认",
        "object_version": _ver({"kind": kind, "slug": slug, "raw": raw,
                                "existing": (existing or {}).get("fingerprint"),
                                "updated_at": (existing or {}).get("updated_at")}),
    }


async def _execute_media_manifest_import(user, target_id, payload, fresh, preview):
    await _require_admin(user, "agents")
    from . import media_manifest
    kind = str(payload.get("kind") or "workflow")
    raw = payload.get("manifest")
    status = str(payload.get("status") or "pending")
    try:
        item = await media_manifest.save(kind, raw, status)
    except Exception as exc:
        raise APIError(400, f"清单导入失败：{exc}", DANGER_TARGET_MISSING) from exc
    await db.audit(user, "media.manifest.import", f"{kind}:{item['slug']}",
                   json.dumps({"status": item["status"],
                               "warnings": (item.get("inspection") or {}).get("warnings")},
                              ensure_ascii=False))
    return {"ok": True, "item": item}


async def _preview_retention_update(user, target_id, payload):
    await _require_admin(user, "deploy")
    from . import retention
    from ..config import load_config
    try:
        days = int(payload.get("days"))
    except Exception:
        raise APIError(400, "保留天数无效", DANGER_TARGET_MISSING)
    if not (retention.MIN_DAYS <= days <= retention.MAX_DAYS):
        raise APIError(400, f"保留天数需在 {retention.MIN_DAYS}–{retention.MAX_DAYS} 天之间",
                       DANGER_TARGET_MISSING)
    cur = retention.retention_days()
    cfg = load_config()
    now = time.time()
    cutoff = now - days * retention.PERIOD
    r = await fetch_one("SELECT COUNT(*) c, COALESCE(SUM(size),0) s FROM generated_files "
                        "WHERE deleted_at=0 AND created_at<?", (cutoff,))
    rc, rs = int((r or {}).get("c") or 0), int((r or {}).get("s") or 0)
    st = await retention.stats()
    return {
        "title": "修改文件保留策略",
        "object_name": f"生成文件保留 {cur} 天 → {days} 天",
        "impact_count": rc,
        "impact_scope": [
            f"把生成文件保留周期从 {cur} 天改为 {days} 天",
            f"重算所有未清理文件的到期时间；将立即清理已超期的 {rc} 个文件（约 {rs} 字节）",
            f"当前未清理文件共 {int(st.get('retained_files') or 0)} 个；数据库记录保留并标记已清理",
        ],
        "summary": f"将修改保留周期为 {days} 天，并立即清理按新周期已到期的文件。",
        "irreversible_consequence": "已到期生成文件的物理文件会被删除且无法恢复。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "修改保留策略",
        "confirm_hint": "请输入「修改保留策略」以确认",
        "object_version": _ver({"cur": cur, "days": days, "rc": rc, "rs": rs,
                                "cfg": cfg.get("generated_file_retention_days")}),
    }


async def _execute_retention_update(user, target_id, payload, fresh, preview):
    await _require_admin(user, "deploy")
    from . import retention
    from ..config import load_config, save_config
    days = int(payload.get("days"))
    if not (retention.MIN_DAYS <= days <= retention.MAX_DAYS):
        raise APIError(400, "保留天数超出范围", DANGER_TARGET_MISSING)
    cfg = load_config()
    cfg["generated_file_retention_days"] = days
    save_config(cfg)
    result = await retention.apply_days(days)
    await db.audit(user, "files.retention.update", detail=f"{days}天，清理{result['removed']}个")
    return {"ok": True, "result": result, **await retention.stats(days)}


async def _preview_local_deploy_disable(user, target_id, payload):
    await _require_admin(user, "deploy")
    from ..config import load_config
    from . import platforms
    cfg = load_config()
    if not cfg.get("local_enabled"):
        raise APIError(409, "本地部署当前已关闭", DANGER_TARGET_MISSING)
    selected = platforms.normalize_selected(cfg.get("deploy_platforms"))
    return {
        "title": "关闭本地部署",
        "object_name": "本地模型部署总开关",
        "impact_count": len(selected),
        "impact_scope": [
            "关闭本地部署总开关，用户端和 API 将不能使用本地模型",
            f"已启用平台：{', '.join(selected) or '无'}",
            "工作台托管的本地引擎进程会被停止；外部启动的服务不会被强杀",
        ],
        "summary": "将关闭本地部署并停止工作台托管的本地模型引擎。",
        "irreversible_consequence": "用户端/API 的本地模型请求会立即不可用，重新开启后才能恢复。",
        "risk": "medium",
        "confirm_mode": "phrase",
        "confirm_phrase": "关闭本地部署",
        "confirm_hint": "请输入「关闭本地部署」以确认",
        "object_version": _ver({"local_enabled": cfg.get("local_enabled"), "selected": selected}),
    }


async def _execute_local_deploy_disable(user, target_id, payload, fresh, preview):
    await _require_admin(user, "deploy")
    from ..config import load_config
    from ..routers.system import LocalDeployBody, _set_local_deploy_impl
    cfg = load_config()
    res = await _set_local_deploy_impl(LocalDeployBody(
        enabled=False, platforms=None, endpoints=None, github_proxy=None), user)
    return res


OPS: dict[str, OpSpec] = {
    "system.update.apply": OpSpec(
        "system.update.apply", "high", "deploy", _preview_update_apply, _execute_update_apply),
    "system.update.rollback": OpSpec(
        "system.update.rollback", "high", "deploy", _preview_update_rollback, _execute_update_rollback),
    "cluster.node.delete": OpSpec(
        "cluster.node.delete", "high", "cluster", _preview_cluster_node_delete, _execute_cluster_node_delete),
    "cluster.pool.delete": OpSpec(
        "cluster.pool.delete", "medium", "cluster", _preview_cluster_pool_delete, _execute_cluster_pool_delete),
    "system.platform.uninstall": OpSpec(
        "system.platform.uninstall", "high", "deploy", _preview_platform_uninstall, _execute_platform_uninstall),
    "system.platform.ollama.cleanup": OpSpec(
        "system.platform.ollama.cleanup", "medium", "deploy",
        _preview_platform_cleanup, _execute_platform_cleanup),
    "admin.tool_service.delete": OpSpec(
        "admin.tool_service.delete", "high", "deploy",
        _preview_tool_service_delete, _execute_tool_service_delete),
    "admin.front_icon.delete": OpSpec(
        "admin.front_icon.delete", "medium", "front",
        _preview_front_icon_delete, _execute_front_icon_delete),
    "media.job.cancel": OpSpec(
        "media.job.cancel", "medium", "agents",
        _preview_media_job_cancel, _execute_media_job_cancel),
    "chat.file.delete": OpSpec(
        "chat.file.delete", "medium", "user",
        _preview_chat_file_delete, _execute_chat_file_delete),
    "admin.squad.member.remove": OpSpec(
        "admin.squad.member.remove", "medium", "squads",
        _preview_admin_squad_member_remove, _execute_admin_squad_member_remove),
    "admin.squad.agent.remove": OpSpec(
        "admin.squad.agent.remove", "medium", "squads",
        _preview_admin_squad_agent_remove, _execute_admin_squad_agent_remove),
    "my.squad.delete": OpSpec(
        "my.squad.delete", "high", "squads",
        _preview_my_squad_delete, _execute_my_squad_delete),
    "my.squad.member.remove": OpSpec(
        "my.squad.member.remove", "medium", "squads",
        _preview_my_squad_member_remove, _execute_my_squad_member_remove),
    "my.squad.agent.remove": OpSpec(
        "my.squad.agent.remove", "medium", "squads",
        _preview_my_squad_agent_remove, _execute_my_squad_agent_remove),
    "my.share.revoke": OpSpec(
        "my.share.revoke", "medium", "conv_shares",
        _preview_my_share_revoke, _execute_my_share_revoke),
    "system.retention.cleanup": OpSpec(
        "system.retention.cleanup", "medium", "deploy",
        _preview_retention_cleanup, _execute_retention_cleanup),
    "system.shortcuts.remove": OpSpec(
        "system.shortcuts.remove", "medium", "deploy",
        _preview_shortcuts_remove, _execute_shortcuts_remove),
    "system.autostart.disable": OpSpec(
        "system.autostart.disable", "medium", "deploy",
        _preview_autostart_disable, _execute_autostart_disable),
    "system.storage.update": OpSpec(
        "system.storage.update", "medium", "deploy",
        _preview_storage_update, _execute_storage_update),
    "admin.model.delete": OpSpec(
        "admin.model.delete", "medium", "models",
        _preview_model_delete, _execute_model_delete),
    "admin.model.discard": OpSpec(
        "admin.model.discard", "high", "models",
        _preview_model_discard, _execute_model_discard),
    "models.cleanup.partials": OpSpec(
        "models.cleanup.partials", "medium", "models",
        _preview_models_cleanup, _execute_models_cleanup),
    "cluster.node.certificate.issue": OpSpec(
        "cluster.node.certificate.issue", "high", "cluster",
        _preview_cluster_cert_issue, _execute_cluster_cert_issue),
    "cluster.node.certificate.revoke": OpSpec(
        "cluster.node.certificate.revoke", "high", "cluster",
        _preview_cluster_cert_revoke, _execute_cluster_cert_revoke),
    "admin.requests.clear": OpSpec(
        "admin.requests.clear", "medium", "requests",
        _preview_requests_clear, _execute_requests_clear),
    "admin.auth_secret.clear": OpSpec(
        "admin.auth_secret.clear", "high", "auth",
        _preview_auth_secret_clear, _execute_auth_secret_clear),
    "admin.org_logo.delete": OpSpec(
        "admin.org_logo.delete", "medium", "org",
        _preview_org_logo_delete, _execute_org_logo_delete),
    "workbench.file.delete": OpSpec(
        "workbench.file.delete", "medium", "user",
        _preview_workbench_file_delete, _execute_workbench_file_delete),
    "workbench.task.delete": OpSpec(
        "workbench.task.delete", "medium", "user",
        _preview_workbench_task_delete, _execute_workbench_task_delete),
    "system.local_deploy.disable": OpSpec(
        "system.local_deploy.disable", "medium", "deploy",
        _preview_local_deploy_disable, _execute_local_deploy_disable),
    "system.retention.update": OpSpec(
        "system.retention.update", "medium", "deploy",
        _preview_retention_update, _execute_retention_update),
    "admin.agent_skill.import": OpSpec(
        "admin.agent_skill.import", "medium", "skills",
        _preview_agent_skill_import, _execute_agent_skill_import),
    "admin.media.manifest.import": OpSpec(
        "admin.media.manifest.import", "medium", "agents",
        _preview_media_manifest_import, _execute_media_manifest_import),
    "admin.agent_template.delete": OpSpec(
        "admin.agent_template.delete", "medium", "agents",
        _preview_agent_template_delete, _execute_agent_template_delete),
    "admin.agent_template.import": OpSpec(
        "admin.agent_template.import", "medium", "agents",
        _preview_agent_template_import, _execute_agent_template_import),
    "admin.uploads.reparse": OpSpec(
        "admin.uploads.reparse", "medium", "parsing",
        _preview_uploads_reparse, _execute_uploads_reparse),
    "admin.kb.rechunk": OpSpec(
        "admin.kb.rechunk", "medium", "kb",
        _preview_admin_kb_rechunk, _execute_admin_kb_rechunk),
    "media.asset.delete": OpSpec(
        "media.asset.delete", "medium", "user",
        _preview_media_asset_delete, _execute_media_asset_delete),
    "admin.media.manifest.delete": OpSpec(
        "admin.media.manifest.delete", "medium", "agents",
        _preview_media_manifest_delete, _execute_media_manifest_delete),
    "admin.market.install": OpSpec(
        "admin.market.install", "high", "plugins", _preview_market_install, _execute_market_install),
    "admin.market.uninstall": OpSpec(
        "admin.market.uninstall", "high", "plugins", _preview_market_uninstall, _execute_market_uninstall),
    "admin.market.registry.delete": OpSpec(
        "admin.market.registry.delete", "medium", "plugins",
        _preview_market_registry_delete, _execute_market_registry_delete),
    "admin.download.delete": OpSpec(
        "admin.download.delete", "medium", "models",
        _preview_download_delete, _execute_download_delete),
    "admin.agent_skill.delete": OpSpec(
        "admin.agent_skill.delete", "medium", "skills",
        _preview_agent_skill_delete, _execute_agent_skill_delete),
    "admin.agent_skill.reject": OpSpec(
        "admin.agent_skill.reject", "medium", "skills",
        _preview_agent_skill_reject, _execute_agent_skill_reject),
    "admin.prompt.reset": OpSpec(
        "admin.prompt.reset", "medium", "prompts", _preview_prompt_reset, _execute_prompt_reset),
    "admin.prompt.restore": OpSpec(
        "admin.prompt.restore", "medium", "prompts", _preview_prompt_restore, _execute_prompt_restore),
    "admin.agent.delete": OpSpec(
        "admin.agent.delete", "medium", "agents", _preview_agent_delete, _execute_agent_delete),
    "admin.squad.delete": OpSpec(
        "admin.squad.delete", "medium", "squads", _preview_squad_delete, _execute_squad_delete),
    "admin.announcement.delete": OpSpec(
        "admin.announcement.delete", "medium", "announcements",
        _preview_announcement_delete, _execute_announcement_delete),
    "admin.share.delete": OpSpec(
        "admin.share.delete", "medium", "conv_shares", _preview_share_delete_admin, _execute_share_delete_admin),
    "admin.moderation.word.delete": OpSpec(
        "admin.moderation.word.delete", "medium", "moderation",
        _preview_moderation_word_delete, _execute_moderation_word_delete),
    "admin.moderation.hits.clear": OpSpec(
        "admin.moderation.hits.clear", "medium", "moderation",
        _preview_admin_clear_hits, _execute_admin_clear_hits),
    "admin.skill.delete": OpSpec(
        "admin.skill.delete", "medium", "skills", _preview_admin_skill_delete, _execute_admin_skill_delete),
    "admin.tool.delete": OpSpec(
        "admin.tool.delete", "medium", "tools", _preview_tool_delete, _execute_tool_delete),
    "admin.mcp.delete": OpSpec(
        "admin.mcp.delete", "medium", "mcp", _preview_mcp_delete, _execute_mcp_delete),
    "workbench.template.delete": OpSpec(
        "workbench.template.delete", "high", "user", _preview_workbench_template, _execute_workbench_template),
    "chat.conversation.delete": OpSpec(
        "chat.conversation.delete", "medium", "user", _preview_conversation_delete, _execute_conversation_delete),
    "chat.conversations.batch_delete": OpSpec(
        "chat.conversations.batch_delete", "high", "user",
        _preview_conversation_batch_delete, _execute_conversation_batch_delete),
    "chat.conversations.clear_all": OpSpec(
        "chat.conversations.clear_all", "high", "user",
        _preview_conversation_clear_all, _execute_conversation_clear_all),
    "my.kb.delete": OpSpec("my.kb.delete", "medium", "user", _preview_my_kb, _execute_my_kb),
    "my.library.delete": OpSpec(
        "my.library.delete", "medium", "user", _preview_my_library, _execute_my_library),
    "my.memory.delete": OpSpec(
        "my.memory.delete", "medium", "user", _preview_my_memory, _execute_my_memory),
    "my.memory.clear": OpSpec(
        "my.memory.clear", "high", "user", _preview_my_memory_clear, _execute_my_memory_clear),
    "api_key.revoke": OpSpec(
        "api_key.revoke", "high", "user", _preview_api_key_revoke, _execute_api_key_revoke),
    "admin.kb.delete": OpSpec("admin.kb.delete", "high", "kb", _preview_admin_kb, _execute_admin_kb),
    "admin.library.delete": OpSpec(
        "admin.library.delete", "high", "library", _preview_admin_library, _execute_admin_library),
    "admin.memory.delete": OpSpec(
        "admin.memory.delete", "high", "memory", _preview_admin_memory, _execute_admin_memory),
    "system.backup.delete": OpSpec(
        "system.backup.delete", "high", "backup", _preview_backup_delete, _execute_backup_delete),
    "system.share.delete": OpSpec(
        "system.share.delete", "high", "share", _preview_share_delete, _execute_share_delete),
    "system.restore": OpSpec(
        "system.restore", "high", "backup", _preview_restore, _execute_restore),
    "chat.message.truncate": OpSpec(
        "chat.message.truncate", "medium", "user", _preview_message_truncate, _execute_message_truncate),
    "chat.messages.clear": OpSpec(
        "chat.messages.clear", "high", "user", _preview_messages_clear, _execute_messages_clear),
    "auth.sessions.revoke_others": OpSpec(
        "auth.sessions.revoke_others", "medium", "user", _preview_revoke_others, _execute_revoke_others),
    "admin.provider.delete": OpSpec(
        "admin.provider.delete", "high", "providers", _preview_provider_delete, _execute_provider_delete),
    "admin.provider.disable": OpSpec(
        "admin.provider.disable", "medium", "providers", _preview_provider_disable, _execute_provider_disable),
    "admin.route.delete": OpSpec(
        "admin.route.delete", "high", "routes", _preview_route_delete, _execute_route_delete),
    "admin.group.delete": OpSpec(
        "admin.group.delete", "high", "users", _preview_group_delete, _execute_group_delete),
    "admin.role.delete": OpSpec(
        "admin.role.delete", "high", "users", _preview_role_delete, _execute_role_delete),
    "admin.user.delete": OpSpec(
        "admin.user.delete", "high", "users", _preview_user_delete, _execute_user_delete),
    "admin.database.table.truncate": OpSpec(
        "admin.database.table.truncate", "high", "database",
        _preview_db_truncate, _execute_db_truncate),
    "admin.database.table.drop": OpSpec(
        "admin.database.table.drop", "high", "database",
        _preview_db_drop, _execute_db_drop),
    "admin.database.table.rename": OpSpec(
        "admin.database.table.rename", "high", "database",
        _preview_db_rename, _execute_db_rename),
    "admin.database.row.delete": OpSpec(
        "admin.database.row.delete", "high", "database",
        _preview_db_row_delete, _execute_db_row_delete),
    "admin.database.query.write": OpSpec(
        "admin.database.query.write", "high", "database",
        _preview_db_query_write, _execute_db_query_write),
    "admin.database.vacuum": OpSpec(
        "admin.database.vacuum", "medium", "database",
        _preview_db_vacuum, _execute_db_vacuum),
    "admin.database.repair_foreign_keys": OpSpec(
        "admin.database.repair_foreign_keys", "high", "database",
        _preview_db_repair_fk, _execute_db_repair_fk),
    "admin.database.connection.delete": OpSpec(
        "admin.database.connection.delete", "medium", "database",
        _preview_db_connection_delete, _execute_db_connection_delete),
    "admin.database.migrate.overwrite": OpSpec(
        "admin.database.migrate.overwrite", "high", "database",
        _preview_db_migrate_overwrite, _execute_db_migrate_overwrite),
    "admin.session.revoke": OpSpec(
        "admin.session.revoke", "medium", "users",
        _preview_session_revoke, _execute_session_revoke),
}


# ---------------------------------------------------------------------------
# 预览 / 执行 / 取消 / 结果查询
# ---------------------------------------------------------------------------

async def create_preview(user: dict, op_key: str, target_id: str, payload: dict | None,
                         *, request_id: str = "", ip: str = "") -> dict:
    op_key = str(op_key or "").strip()
    target_id = str(target_id or "").strip()
    payload = payload if isinstance(payload, dict) else {}
    spec = OPS.get(op_key)
    if not spec:
        await _audit_rejection(user, "danger.preview_rejected", op_key, target_id,
                               DANGER_UNKNOWN_OPERATION, "未知危险操作", request_id=request_id, ip=ip)
        raise APIError(400, "未知的危险操作", DANGER_UNKNOWN_OPERATION)
    try:
        data = await spec.preview(user, target_id, payload)
    except APIError as exc:
        code = getattr(exc, "code", "") or "preview_rejected"
        message = str(getattr(exc, "detail", "") or "预览被拒绝")
        await _audit_rejection(user, "danger.preview_rejected", op_key, target_id,
                               code, message, request_id=request_id, ip=ip)
        raise
    except Exception as exc:
        log.exception("危险操作预览失败 op=%s target=%s", op_key, target_id)
        await _audit_rejection(user, "danger.preview_rejected", op_key, target_id,
                               "preview_failed", str(exc), request_id=request_id, ip=ip)
        raise APIError(500, "危险操作预览失败", DANGER_TARGET_MISSING) from exc

    target_id = str(data.pop("_target_id", target_id) or target_id)
    payload_norm = data.pop("_payload", payload)
    if not isinstance(payload_norm, dict):
        payload_norm = {}
    version = str(data.get("object_version") or "")
    if not target_id or not version:
        raise APIError(500, "危险操作预览缺少目标或版本信息", DANGER_TARGET_MISSING)
    risk = str(data.get("risk") or spec.risk)
    mode = str(data.get("confirm_mode") or ("phrase" if risk == "high" else "ack"))
    if mode not in ("phrase", "ack"):
        mode = "ack"
    phrase = str(data.get("confirm_phrase") or "") if mode == "phrase" else ""
    if mode == "phrase" and not phrase:
        phrase = "确认执行"
    now = time.time()
    expires_at = now + max(1, int(PREVIEW_TTL)) if PREVIEW_TTL > 0 else now
    preview_id = secrets.token_urlsafe(24)
    ctx = _context_hash(int(user["id"]), op_key, target_id, payload_norm, version)
    try:
        await execute(
            "INSERT INTO danger_operations("
            "preview_id,user_id,op_key,target_id,payload_json,target_version,context_hash,"
            "risk,title,object_name,confirm_mode,confirm_phrase,status,request_id,created_at,expires_at"
            ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (preview_id, int(user["id"]), op_key, target_id,
             json.dumps(payload_norm, ensure_ascii=False, sort_keys=True), version, ctx,
             risk, str(data.get("title") or op_key)[:120], str(data.get("object_name") or "")[:200],
             mode, phrase[:120], "previewed", request_id[:64], now, expires_at))
    except Exception as exc:
        log.exception("危险操作预览落库失败")
        raise APIError(500, "无法创建危险操作预览", DANGER_TARGET_MISSING) from exc

    await _audit(
        user, "danger.preview", target_id, {
            "op": op_key, "preview_id": preview_id, "risk": risk,
            "target_version": version, "request_id": request_id,
        }, status="ok", ip=ip, trace_id=request_id, required=True)

    impact_scope = data.get("impact_scope")
    if not isinstance(impact_scope, list):
        impact_scope = [str(impact_scope)] if impact_scope else []
    return {
        "preview_id": preview_id,
        "operation": op_key,
        "risk": risk,
        "title": str(data.get("title") or ""),
        "object_name": str(data.get("object_name") or ""),
        "impact_count": int(data.get("impact_count") or 0),
        "impact_scope": [str(x) for x in impact_scope][:12],
        "summary": str(data.get("summary") or ""),
        "irreversible_consequence": str(data.get("irreversible_consequence") or ""),
        "object_version": version,
        "confirm_mode": mode,
        "confirm_phrase": phrase,
        "confirm_hint": str(data.get("confirm_hint") or ""),
        "expires_at": expires_at,
        "ttl_seconds": max(0, int(round(expires_at - now))),
        "server_time": now,
    }


def _public_row(row: dict) -> dict:
    return {
        "preview_id": row.get("preview_id"),
        "operation": row.get("op_key"),
        "target_id": row.get("target_id"),
        "status": row.get("status"),
        "risk": row.get("risk"),
        "title": row.get("title"),
        "object_name": row.get("object_name"),
        "confirm_mode": row.get("confirm_mode"),
        "expires_at": row.get("expires_at"),
        "executed_at": row.get("executed_at"),
        "error_code": row.get("error_code") or "",
        "error_message": row.get("error_message") or "",
        "request_id": row.get("request_id") or "",
    }


async def _mark_status(preview_id: str, status: str, *, error_code: str = "",
                       error_message: str = "", result: dict | None = None) -> None:
    fields = ["status=?", "error_code=?", "error_message=?", "executed_at=?"]
    params: list[Any] = [status, error_code[:80], error_message[:400], time.time()]
    if result is not None:
        fields.append("result_json=?")
        params.append(json.dumps(result, ensure_ascii=False, default=str))
    params.append(preview_id)
    await execute(f"UPDATE danger_operations SET {', '.join(fields)} WHERE preview_id=?", tuple(params))


async def _reject_preview(preview_id: str, op_key: str, target: str, user: dict,
                          code: str, message: str, *, status: str, request_id: str = "",
                          ip: str = "", audit_action: str = "danger.execute_rejected") -> None:
    await _mark_status(preview_id, status, error_code=code, error_message=message)
    await _audit(user, audit_action, target, {
        "op": op_key, "preview_id": preview_id, "reason": code, "request_id": request_id,
    }, status="denied", ip=ip, trace_id=request_id, required=False)


async def execute_preview(user: dict, preview_id: str, idempotency_key: str,
                          confirm_text: str, *, request_id: str = "", ip: str = "") -> dict:
    preview_id = str(preview_id or "").strip()
    idempotency_key = str(idempotency_key or "").strip()
    confirm_text = str(confirm_text or "").strip()
    if not preview_id:
        raise APIError(400, "缺少预览凭证", DANGER_PREVIEW_INVALID)
    if not idempotency_key or len(idempotency_key) > MAX_IDEMPOTENCY_KEY:
        raise APIError(400, "缺少有效的幂等标识", DANGER_IDEMPOTENCY_CONFLICT)

    row = await fetch_one("SELECT * FROM danger_operations WHERE preview_id=?", (preview_id,))
    if not row or int(row.get("user_id") or 0) != int(user.get("id") or 0):
        await _audit_rejection(user, "danger.execute_rejected", str((row or {}).get("op_key") or ""),
                               str((row or {}).get("target_id") or ""), DANGER_PREVIEW_INVALID,
                               "预览凭证无效或不属于当前用户", preview_id=preview_id,
                               request_id=request_id, ip=ip)
        raise APIError(404, "确认已失效，请重新发起操作", DANGER_PREVIEW_INVALID)
    op_key = str(row.get("op_key") or "")
    target = str(row.get("target_id") or "")
    spec = OPS.get(op_key)
    if not spec:
        raise APIError(409, "操作类型已失效，请重新发起", DANGER_PREVIEW_STALE)

    if row.get("status") == "succeeded":
        if row.get("idempotency_key") == idempotency_key:
            try:
                result = json.loads(row.get("result_json") or "{}")
            except Exception:
                result = {}
            await _audit(user, "danger.duplicate_submit", target, {
                "op": op_key, "preview_id": preview_id, "idempotency_key": idempotency_key,
                "request_id": request_id, "result": "replayed",
            }, status="ok", ip=ip, trace_id=request_id)
            return {"ok": True, "replayed": True, **result, "operation": op_key,
                    "preview_id": preview_id}
        await _audit(user, "danger.duplicate_submit", target, {
            "op": op_key, "preview_id": preview_id, "idempotency_key": idempotency_key,
            "request_id": request_id, "result": "already_executed",
        }, status="denied", ip=ip, trace_id=request_id)
        raise APIError(409, "该确认已执行过，不能使用新的幂等标识重复执行", DANGER_ALREADY_EXECUTED)

    if row.get("status") in ("cancelled", "stale", "rejected", "expired"):
        await _audit_rejection(user, "danger.execute_rejected", op_key, target,
                               DANGER_PREVIEW_STALE, "确认已取消或失效", preview_id=preview_id,
                               request_id=request_id, ip=ip)
        raise APIError(409, "确认已取消或失效，请重新发起操作", DANGER_PREVIEW_STALE)

    now = time.time()
    if float(row.get("expires_at") or 0) <= now:
        await _reject_preview(preview_id, op_key, target, user, DANGER_PREVIEW_EXPIRED,
                              "预览已过期", status="expired", request_id=request_id, ip=ip)
        raise APIError(409, "预览已过期，请重新获取预览", DANGER_PREVIEW_EXPIRED)

    if row.get("status") == "executing":
        if row.get("idempotency_key") != idempotency_key:
            raise APIError(409, "该操作正在执行中，请稍候查询结果", DANGER_IN_PROGRESS,
                           extra={"preview_id": preview_id, "status": "executing"})
        if now - float(row.get("executed_at") or 0) < STALE_EXECUTION_SECONDS:
            await _audit(user, "danger.duplicate_submit", target, {
                "op": op_key, "preview_id": preview_id, "idempotency_key": idempotency_key,
                "request_id": request_id, "result": "in_progress",
            }, status="ok", ip=ip, trace_id=request_id)
            raise APIError(409, "该操作正在执行中，请稍候查询结果", DANGER_IN_PROGRESS,
                           extra={"preview_id": preview_id, "status": "executing"})
        # 超过阈值仍停在 executing：按中断失败处理，允许安全重试
        await _mark_status(preview_id, "failed", error_code="interrupted",
                           error_message="上次执行超时中断")
        row = await fetch_one("SELECT * FROM danger_operations WHERE preview_id=?", (preview_id,))

    # 确认条件（服务端按预览记录校验，不信任前端传入的模式）
    mode = str(row.get("confirm_mode") or "ack")
    expected_phrase = str(row.get("confirm_phrase") or "")
    if mode == "phrase":
        if confirm_text != expected_phrase:
            await _audit(user, "danger.confirm_rejected", target, {
                "op": op_key, "preview_id": preview_id, "reason": DANGER_CONFIRM_MISMATCH,
                "request_id": request_id,
            }, status="denied", ip=ip, trace_id=request_id)
            raise APIError(400, "确认短语不匹配，请按提示重新输入", DANGER_CONFIRM_MISMATCH)
    else:
        if confirm_text.lower() not in ("1", "true", "ack", "confirmed", "yes"):
            await _audit(user, "danger.confirm_rejected", target, {
                "op": op_key, "preview_id": preview_id, "reason": DANGER_CONFIRMATION_REQUIRED,
                "request_id": request_id,
            }, status="denied", ip=ip, trace_id=request_id)
            raise APIError(400, "请先确认你已了解该操作的后果", DANGER_CONFIRMATION_REQUIRED)

    # 同一幂等键的其它预览记录：成功则回放，执行中则拒绝
    other = await fetch_one(
        "SELECT * FROM danger_operations WHERE user_id=? AND op_key=? AND target_id=? "
        "AND idempotency_key=? AND preview_id<>? AND status IN ('executing','succeeded') "
        "ORDER BY created_at DESC LIMIT 1",
        (int(user["id"]), op_key, target, idempotency_key, preview_id))
    if other:
        if other.get("status") == "succeeded":
            try:
                result = json.loads(other.get("result_json") or "{}")
            except Exception:
                result = {}
            await _audit(user, "danger.duplicate_submit", target, {
                "op": op_key, "preview_id": preview_id, "idempotency_key": idempotency_key,
                "request_id": request_id, "result": "replayed_other",
            }, status="ok", ip=ip, trace_id=request_id)
            return {"ok": True, "replayed": True, **result, "operation": op_key,
                    "preview_id": str(other.get("preview_id") or "")}
        raise APIError(409, "该操作正在执行中，请稍候查询结果", DANGER_IN_PROGRESS,
                       extra={"preview_id": str(other.get("preview_id") or preview_id),
                              "status": "executing"})

    # 原子抢占执行权：同一预览只能有一个执行者；唯一索引避免同幂等键并发双执行
    claimed = False
    try:
        async with write_transaction() as conn:
            cur = await conn.execute(
                "SELECT status,idempotency_key FROM danger_operations WHERE preview_id=?", (preview_id,))
            cur_row = await cur.fetchone()
            if not cur_row:
                raise APIError(404, "确认已失效，请重新发起操作", DANGER_PREVIEW_INVALID)
            cur_status = cur_row["status"]
            if cur_status == "succeeded":
                raise APIError(409, "该确认已执行过", DANGER_ALREADY_EXECUTED)
            if cur_status not in ("previewed", "failed"):
                raise APIError(409, "确认已被处理或正在执行", DANGER_PREVIEW_STALE)
            await conn.execute(
                "UPDATE danger_operations SET status='executing', idempotency_key=?, request_id=?, "
                "executed_at=?, error_code='', error_message='' WHERE preview_id=? "
                "AND status IN ('previewed','failed')",
                (idempotency_key, request_id[:64], time.time(), preview_id))
            claimed = True
    except sqlite3.IntegrityError:
        # 并发提交撞上唯一索引：查询当前状态并返回既有结果/进行中
        other = await fetch_one(
            "SELECT * FROM danger_operations WHERE user_id=? AND op_key=? AND target_id=? "
            "AND idempotency_key=? AND status IN ('executing','succeeded') "
            "ORDER BY created_at DESC LIMIT 1",
            (int(user["id"]), op_key, target, idempotency_key))
        if other and other.get("status") == "succeeded":
            try:
                result = json.loads(other.get("result_json") or "{}")
            except Exception:
                result = {}
            await _audit(user, "danger.duplicate_submit", target, {
                "op": op_key, "preview_id": str(other.get("preview_id") or ""),
                "idempotency_key": idempotency_key, "request_id": request_id, "result": "replayed",
            }, status="ok", ip=ip, trace_id=request_id)
            return {"ok": True, "replayed": True, **result, "operation": op_key,
                    "preview_id": str(other.get("preview_id") or "")}
        await _audit(user, "danger.duplicate_submit", target, {
            "op": op_key, "preview_id": preview_id, "idempotency_key": idempotency_key,
            "request_id": request_id, "result": "in_progress",
        }, status="ok", ip=ip, trace_id=request_id)
        raise APIError(409, "该操作正在执行中，请稍候查询结果", DANGER_IN_PROGRESS,
                       extra={"preview_id": preview_id, "status": "executing"})
    except APIError:
        raise
    except Exception as exc:
        log.exception("危险操作抢占执行权失败")
        raise APIError(500, "无法开始执行危险操作", DANGER_TARGET_MISSING) from exc

    if not claimed:
        raise APIError(409, "该操作正在执行中，请稍候查询结果", DANGER_IN_PROGRESS)

    # 记录“用户确认”事件；这条审计失败时在执行前中止
    try:
        await _audit(user, "danger.confirm", target, {
            "op": op_key, "preview_id": preview_id, "idempotency_key": idempotency_key,
            "request_id": request_id,
        }, status="ok", ip=ip, trace_id=request_id, required=True)
    except APIError:
        await _mark_status(preview_id, "failed", error_code=DANGER_AUDIT_FAILED,
                           error_message="确认审计写入失败，执行中止")
        raise

    try:
        payload = json.loads(row.get("payload_json") or "{}")
        if not isinstance(payload, dict):
            payload = {}
    except Exception:
        payload = {}

    # 执行前二次校验：权限、对象存在、版本与上下文
    try:
        fresh = await spec.preview(user, target, payload)
    except APIError as exc:
        code = getattr(exc, "code", "") or "target_changed"
        message = str(getattr(exc, "detail", "") or "对象不可用")
        status = "stale" if exc.status_code in (403, 404, 409) else "failed"
        await _reject_preview(preview_id, op_key, target, user, code, message,
                              status=status, request_id=request_id, ip=ip,
                              audit_action="danger.version_conflict")
        # 权限撤销/对象删除/状态变化统一返回明确冲突，提示重新预览或无权
        if exc.status_code == 403:
            raise APIError(403, "权限已变化，不能继续执行该危险操作", DANGER_FORBIDDEN) from exc
        raise APIError(409, f"{message}，请重新获取预览", DANGER_VERSION_CONFLICT) from exc
    except Exception as exc:
        log.exception("危险操作执行前二次校验失败 op=%s", op_key)
        await _mark_status(preview_id, "failed", error_code="revalidate_failed",
                           error_message=str(exc))
        await _audit(user, "danger.execute_failed", target, {
            "op": op_key, "preview_id": preview_id, "reason": "revalidate_failed",
            "request_id": request_id,
        }, status="failed", ip=ip, trace_id=request_id)
        raise APIError(500, "危险操作校验失败，未执行", DANGER_TARGET_MISSING) from exc

    fresh_target = str(fresh.pop("_target_id", target) or target)
    fresh_payload = fresh.pop("_payload", payload)
    if not isinstance(fresh_payload, dict):
        fresh_payload = {}
    fresh_version = str(fresh.get("object_version") or "")
    fresh_ctx = _context_hash(int(user["id"]), op_key, fresh_target, fresh_payload, fresh_version)
    if (fresh_target != target or fresh_version != str(row.get("target_version") or "")
            or fresh_ctx != str(row.get("context_hash") or "")):
        await _reject_preview(preview_id, op_key, target, user, DANGER_VERSION_CONFLICT,
                              "对象在预览后已发生变化", status="stale",
                              request_id=request_id, ip=ip,
                              audit_action="danger.version_conflict")
        raise APIError(409, "对象在预览后已发生变化，请重新获取预览后再确认",
                       DANGER_VERSION_CONFLICT)

    # 执行真正业务动作
    try:
        result = await spec.execute(user, target, payload, fresh, dict(row))
        if not isinstance(result, dict):
            result = {"ok": True, "result": result}
    except APIError as exc:
        code = getattr(exc, "code", "") or "execute_failed"
        message = str(getattr(exc, "detail", "") or "执行失败")
        await _mark_status(preview_id, "failed", error_code=code, error_message=message)
        await _audit(user, "danger.execute_failed", target, {
            "op": op_key, "preview_id": preview_id, "reason": code, "message": message[:160],
            "idempotency_key": idempotency_key, "request_id": request_id,
        }, status="failed", ip=ip, trace_id=request_id)
        # 对象消失/状态变化在要求上属于版本冲突类拒绝
        if exc.status_code == 409:
            raise APIError(409, f"{message}，请重新获取预览", DANGER_VERSION_CONFLICT) from exc
        raise
    except Exception as exc:
        log.exception("危险操作执行异常 op=%s preview=%s", op_key, preview_id)
        await _mark_status(preview_id, "failed", error_code="execute_failed",
                           error_message=str(exc)[:300])
        await _audit(user, "danger.execute_failed", target, {
            "op": op_key, "preview_id": preview_id, "reason": "execute_failed",
            "message": str(exc)[:160], "idempotency_key": idempotency_key,
            "request_id": request_id,
        }, status="failed", ip=ip, trace_id=request_id)
        raise APIError(500, "危险操作执行失败，可重新获取预览后重试", DANGER_TARGET_MISSING) from exc

    # 记录终态；失败不会占着成功状态
    result = dict(result)
    result.setdefault("ok", True)
    await _mark_status(preview_id, "succeeded", result=result)
    audited = await _audit(user, "danger.execute", target, {
        "op": op_key, "preview_id": preview_id, "idempotency_key": idempotency_key,
        "result": "succeeded", "request_id": request_id,
        "summary_keys": sorted(list(result.keys()))[:20],
    }, status="ok", ip=ip, trace_id=request_id, required=False)
    if not audited:
        result["audit_warning"] = "执行结果审计写入失败，但确认阶段审计已记录；请检查服务日志"
    return {"ok": True, "replayed": False, **result, "operation": op_key,
            "preview_id": preview_id, "audited": audited}


async def get_result(user: dict, preview_id: str) -> dict:
    preview_id = str(preview_id or "").strip()
    row = await fetch_one("SELECT * FROM danger_operations WHERE preview_id=?", (preview_id,))
    if not row or int(row.get("user_id") or 0) != int(user.get("id") or 0):
        raise APIError(404, "确认记录不存在", DANGER_PREVIEW_INVALID)
    out = _public_row(dict(row))
    if row.get("status") == "succeeded":
        try:
            out["result"] = json.loads(row.get("result_json") or "{}")
        except Exception:
            out["result"] = {}
    return out


async def cancel_preview(user: dict, preview_id: str, *, request_id: str = "", ip: str = "") -> dict:
    preview_id = str(preview_id or "").strip()
    row = await fetch_one("SELECT * FROM danger_operations WHERE preview_id=?", (preview_id,))
    if not row or int(row.get("user_id") or 0) != int(user.get("id") or 0):
        raise APIError(404, "确认记录不存在", DANGER_PREVIEW_INVALID)
    status = row.get("status")
    if status == "previewed":
        async with write_transaction() as conn:
            await conn.execute(
                "UPDATE danger_operations SET status='cancelled', error_code='cancelled', "
                "error_message='用户已取消', executed_at=? WHERE preview_id=? AND status='previewed'",
                (time.time(), preview_id))
        await _audit(user, "danger.cancel", str(row.get("target_id") or ""), {
            "op": row.get("op_key"), "preview_id": preview_id, "request_id": request_id,
        }, status="ok", ip=ip, trace_id=request_id, required=False)
        return {"ok": True, "status": "cancelled"}
    if status == "cancelled":
        return {"ok": True, "status": "cancelled"}
    if status == "succeeded":
        raise APIError(409, "操作已执行完成，不能取消", DANGER_ALREADY_EXECUTED)
    if status == "executing":
        raise APIError(409, "操作正在执行，不能取消", DANGER_IN_PROGRESS)
    return {"ok": True, "status": status or "unknown"}