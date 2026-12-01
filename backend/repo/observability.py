"""观测域的数据访问：调用记录、span、审计日志、反馈。

路由层不再拼 SQL；这里只做查询与条件拼装，返回原始行。
"""
from __future__ import annotations

import time
from typing import Any

from ..db import execute, fetch_all, fetch_one

REQUEST_ROW_COLUMNS = (
    "id,trace_id,user_id,conversation_id,provider,model,status,error,"
    "(SELECT u.username FROM users u WHERE u.id=requests.user_id) username,"
    "(SELECT c.title FROM conversations c WHERE c.id=requests.conversation_id) conversation_title,"
    "prompt_tokens,completion_tokens,total_tokens,tokens_estimated,cost,"
    "ttft_ms,total_ms,queue_ms,cache_hit,created_at,"
    "(SELECT attrs_json FROM spans s WHERE s.request_id=requests.id AND s.kind='llm' "
    "ORDER BY s.id LIMIT 1) llm_attrs,"
    "(SELECT COUNT(*) FROM spans s WHERE s.request_id=requests.id AND s.kind='tool') tool_count"
)


def _request_filter(status: str, model: str, provider: str, q: str) -> tuple[str, list[Any]]:
    where, params = ["1=1"], []
    if status:
        where.append("status=?")
        params.append(status)
    if model:
        where.append("model LIKE ?")
        params.append(f"%{model}%")
    if provider:
        where.append("provider=?")
        params.append(provider)
    if q:
        q = q.strip()
        only_conv = q[1:] if q.startswith("#") and q[1:].isdigit() else (q if q.isdigit() else "")
        if only_conv:
            where.append("CAST(conversation_id AS TEXT) = ?")
            params.append(only_conv)
        else:
            where.append("(prompt_rendered LIKE ? OR error LIKE ? OR trace_id LIKE ? "
                         "OR CAST(conversation_id AS TEXT) LIKE ? "
                         "OR EXISTS(SELECT 1 FROM conversations c WHERE c.id=requests.conversation_id "
                         "AND c.title LIKE ?) "
                         "OR EXISTS(SELECT 1 FROM users u WHERE u.id=requests.user_id "
                         "AND u.username LIKE ?))")
            params += [f"%{q}%"] * 6
    return " AND ".join(where), params


async def requests_page(page: int, size: int, status: str = "", model: str = "",
                        provider: str = "", q: str = "") -> tuple[list[dict], int]:
    """返回 (当页记录, 总数)。"""
    sql, params = _request_filter(status, model, provider, q)
    total = await fetch_one(f"SELECT COUNT(*) c FROM requests WHERE {sql}", params)
    rows = await fetch_all(
        f"SELECT {REQUEST_ROW_COLUMNS} FROM requests WHERE {sql} "
        "ORDER BY id DESC LIMIT ? OFFSET ?",
        params + [size, (page - 1) * size])
    return rows, (total or {}).get("c", 0)


async def request_detail(rid: int) -> dict[str, Any] | None:
    """单条记录及其 spans；没有这条记录返回 None。"""
    row = await fetch_one(
        "SELECT *,(SELECT u.username FROM users u WHERE u.id=requests.user_id) username,"
        "(SELECT c.title FROM conversations c WHERE c.id=requests.conversation_id) conversation_title "
        "FROM requests WHERE id=?", (rid,))
    if not row:
        return None
    spans = await fetch_all("SELECT * FROM spans WHERE request_id=? ORDER BY id", (rid,))
    return {"request": row, "spans": spans}


async def trace_records(trace_id: str) -> tuple[dict | None, list[dict], list[dict]]:
    """一条 trace 的最新请求、按开始时间排序的 span、审计条目。"""
    req = await fetch_one(
        "SELECT id,trace_id,user_id,conversation_id,provider,model,status,error,"
        "ttft_ms,total_ms,prompt_tokens,completion_tokens,total_tokens,created_at,"
        "(SELECT u.username FROM users u WHERE u.id=requests.user_id) username,"
        "(SELECT c.title FROM conversations c WHERE c.id=requests.conversation_id) conversation_title "
        "FROM requests WHERE trace_id=? ORDER BY id DESC LIMIT 1", (trace_id,))
    spans = await fetch_all(
        "SELECT id,kind,name,start_ms,dur_ms,attrs_json FROM spans WHERE trace_id=? "
        "ORDER BY start_ms,id", (trace_id,))
    audits = await fetch_all(
        "SELECT id,ts,username,action,target,detail,status FROM audit_logs WHERE trace_id=? "
        "ORDER BY id", (trace_id,))
    return req, spans, audits


async def audit_page(q: str = "", action: str = "", status: str = "", days: int = 0,
                     limit: int = 50, offset: int = 0) -> tuple[list[dict], int]:
    """审计日志分页；q 同时搜用户名、动作、对象、详情、IP 与 trace。"""
    where: list[str] = []
    args: list[Any] = []
    if days:
        where.append("ts>=?")
        args.append(time.time() - days * 86400)
    if action:
        where.append("action LIKE ?")
        args.append(f"{action}%")
    if status:
        where.append("status=?")
        args.append(status)
    if q:
        like = f"%{q}%"
        where.append("(username LIKE ? OR action LIKE ? OR target LIKE ? OR detail LIKE ? "
                     "OR ip LIKE ? OR trace_id LIKE ?)")
        args.extend([like] * 6)
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    total = await fetch_one(f"SELECT COUNT(*) c FROM audit_logs{clause}", tuple(args))
    rows = await fetch_all(
        f"SELECT id,ts,user_id,username,action,target,detail,status,ip,trace_id "
        f"FROM audit_logs{clause} ORDER BY id DESC LIMIT ? OFFSET ?",
        tuple(args) + (limit, offset))
    return rows, (total or {}).get("c", 0)


async def feedback_page(limit: int = 20) -> list[dict]:
    return await fetch_all(
        "SELECT f.id,f.message_id,f.user_id,f.score,f.comment,f.created_at,"
        "c.title AS conv_title,c.id AS conv_id,"
        "SUBSTR(m.content,1,160) AS content,"
        "(SELECT u.username FROM users u WHERE u.id=f.user_id) username "
        "FROM message_feedback f "
        "LEFT JOIN messages m ON m.id=f.message_id "
        "LEFT JOIN conversations c ON c.id=m.conversation_id "
        "ORDER BY f.id DESC LIMIT ?", (limit,))


async def clear_requests(before_ts: float) -> None:
    await execute("DELETE FROM requests WHERE created_at<?", (before_ts,))
    await execute("DELETE FROM spans WHERE created_at<?", (before_ts,))
