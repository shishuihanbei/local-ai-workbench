"""MCP 工具级审批：按服务器登记工具清单，逐条批准/驳回。

口径：
- 服务器默认「不逐工具审批」（tool_gate=0），行为和以前一致，所有工具直接可用；
- 管理员打开逐工具审批时，把当时探测到的工具一次性标为 approved 当基线
  （它们本来就在用，不该因为升级突然全断），此后**新出现**的工具默认 pending，
  聊天里看不到、也调不动，直到在控制台点批准；
- 驳回的工具同样不注入、不可调用；服务器删除时工具记录级联清理。
"""
from __future__ import annotations

import json
import time
from typing import Any, Iterable

from ..db import execute, fetch_all, fetch_one

STATUSES = ("pending", "approved", "rejected")
MAX_TOOLS = 200


def _row_out(row: dict[str, Any]) -> dict[str, Any]:
    try:
        schema = json.loads(row.get("schema_json") or "{}")
    except Exception:
        schema = {}
    return {
        "server_id": int(row.get("server_id") or 0),
        "tool": row.get("tool") or "",
        "description": row.get("description") or "",
        "schema": schema,
        "status": row.get("status") or "pending",
        "note": row.get("note") or "",
        "first_seen": float(row.get("first_seen") or 0),
        "reviewed_at": float(row.get("reviewed_at") or 0),
    }


async def list_for(server_id: int) -> list[dict[str, Any]]:
    rows = await fetch_all(
        "SELECT * FROM mcp_tools WHERE server_id=? ORDER BY tool", (int(server_id),))
    return [_row_out(r) for r in rows or []]


async def get(server_id: int, tool: str) -> dict[str, Any] | None:
    row = await fetch_one("SELECT * FROM mcp_tools WHERE server_id=? AND tool=?",
                          (int(server_id), tool))
    return _row_out(row) if row else None


async def sync(server_id: int, tools: Iterable[dict[str, Any]],
               baseline: bool = False) -> int:
    """把探测到的工具登记进库：老工具保留原状态，新工具按 baseline 决定是否免审。"""
    sid = int(server_id)
    existing = {r["tool"]: r for r in await list_for(sid)}
    now = time.time()
    added = 0
    for t in list(tools)[:MAX_TOOLS]:
        name = str(t.get("name") or "").strip()[:80]
        if not name:
            continue
        desc = str(t.get("description") or "")[:400]
        schema = json.dumps(t.get("inputSchema") or {}, ensure_ascii=False)[:20000]
        if name in existing:
            await execute(
                "UPDATE mcp_tools SET description=?,schema_json=?,seen_at=? "
                "WHERE server_id=? AND tool=?", (desc, schema, now, sid, name))
            continue
        status = "approved" if baseline else "pending"
        await execute(
            "INSERT INTO mcp_tools(server_id,tool,description,schema_json,status,note,"
            "first_seen,seen_at,reviewed_at) VALUES(?,?,?,?,?,'',?,?,?)",
            (sid, name, desc, schema, status, now, now, now if baseline else 0))
        added += 1
    return added


async def set_status(server_id: int, tool: str, status: str, note: str = "") -> None:
    if status not in STATUSES:
        raise ValueError(f"状态只能是 {'/'.join(STATUSES)}")
    row = await get(server_id, tool)
    if not row:
        raise KeyError(tool)
    await execute(
        "UPDATE mcp_tools SET status=?,note=?,reviewed_at=? WHERE server_id=? AND tool=?",
        (status, note[:200], time.time(), int(server_id), tool))


async def approve_all(server_id: int) -> int:
    rows = await list_for(server_id)
    now = time.time()
    done = 0
    for row in rows:
        if row["status"] == "approved":
            continue
        await execute(
            "UPDATE mcp_tools SET status='approved',reviewed_at=? WHERE server_id=? AND tool=?",
            (now, int(server_id), row["tool"]))
        done += 1
    return done


async def approved_names(server_id: int) -> set[str]:
    rows = await fetch_all(
        "SELECT tool FROM mcp_tools WHERE server_id=? AND status='approved'", (int(server_id),))
    return {r["tool"] for r in rows or []}


async def gate_on(server_id: int) -> int:
    await execute("UPDATE mcp_servers SET tool_gate=1 WHERE id=?", (int(server_id),))
    return await approve_all(server_id)


async def gate_off(server_id: int) -> None:
    await execute("UPDATE mcp_servers SET tool_gate=0 WHERE id=?", (int(server_id),))


async def delete_for_server(server_id: int) -> None:
    try:
        await execute("DELETE FROM mcp_tools WHERE server_id=?", (int(server_id),))
    except Exception:
        pass


async def allowed(row: dict[str, Any], tool: str) -> bool:
    """服务器没开逐工具审批就一律放行；开了只看有没有 approved。"""
    if not int(row.get("tool_gate") or 0):
        return True
    return tool in await approved_names(int(row.get("id") or 0))
