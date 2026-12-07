"""MCP 服务器的登记与校验：控制台增删改查用，协议交互在 mcp_client。"""
from __future__ import annotations

import json
import time
from typing import Any

from ..db import execute, fetch_all, fetch_one
from . import custom_tools, mcp_client, mcp_tools

FIELDS = ("name", "transport", "command", "args", "url", "headers", "timeout",
          "roles", "enabled", "tool_gate")


def row_out(row: dict[str, Any]) -> dict[str, Any]:
    item = {k: row.get(k) for k in FIELDS}
    item["id"] = int(row.get("id") or 0)
    item["enabled"] = bool(item.get("enabled"))
    item["timeout"] = int(item.get("timeout") or 30)
    item["transport"] = "http" if str(item.get("transport") or "").lower() == "http" else "stdio"
    item["args"] = str(item.get("args") or "[]")
    item["headers"] = str(item.get("headers") or "{}")
    item["roles"] = str(item.get("roles") or "")
    item["tool_gate"] = bool(int(row.get("tool_gate") or 0))
    item["updated_at"] = float(row.get("updated_at") or 0)
    return item


async def list_rows() -> list[dict[str, Any]]:
    rows = await fetch_all("SELECT * FROM mcp_servers ORDER BY id")
    return [row_out(r) for r in rows or []]


async def get_row(sid: int) -> dict[str, Any] | None:
    row = await fetch_one("SELECT * FROM mcp_servers WHERE id=?", (int(sid),))
    return row_out(row) if row else None


def validate(data: dict[str, Any]) -> str:
    name = str(data.get("name") or "").strip()
    if not name:
        return "服务器名不能为空"
    if len(name) > 40:
        return "服务器名最多 40 个字"
    transport = str(data.get("transport") or "stdio").lower()
    if transport not in ("stdio", "http"):
        return "传输方式只能是 stdio 或 http"
    if transport == "stdio":
        if not str(data.get("command") or "").strip():
            return "stdio 传输要填启动命令，例如 npx 或 python"
    else:
        url = str(data.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            return "http 传输要填 http(s) 地址"
    try:
        timeout = int(data.get("timeout") or 30)
    except Exception:
        return "超时要是整数秒"
    if not 5 <= timeout <= 120:
        return "超时范围是 5–120 秒"
    try:
        headers = json.loads(data.get("headers") or "{}")
        if not isinstance(headers, dict):
            return "请求头必须是 JSON 对象"
    except Exception:
        return "请求头不是合法 JSON"
    args = str(data.get("args") or "").strip()
    if args:
        try:
            parsed = json.loads(args)
            if not isinstance(parsed, list):
                return "参数要填 JSON 数组，例如 [\"-y\", \"@modelcontextprotocol/server-filesystem\"]"
        except Exception:
            return "参数不是合法 JSON 数组"
    try:
        custom_tools.normalize_roles(data.get("roles"))
    except ValueError as exc:
        return str(exc)
    return ""


def _payload(data: dict[str, Any]) -> dict[str, Any]:
    transport = "http" if str(data.get("transport") or "").lower() == "http" else "stdio"
    args = str(data.get("args") or "").strip()
    if args:
        try:
            args = json.dumps(json.loads(args), ensure_ascii=False)
        except Exception:
            args = json.dumps(args.split())
    else:
        args = "[]"
    return {
        "name": str(data.get("name") or "").strip()[:40],
        "transport": transport,
        "command": str(data.get("command") or "").strip()[:300],
        "args": args[:2000],
        "url": str(data.get("url") or "").strip()[:600],
        "headers": str(data.get("headers") or "{}")[:2000],
        "timeout": int(data.get("timeout") or 30),
        "roles": custom_tools.normalize_roles(data.get("roles")),
        "enabled": 1 if data.get("enabled") else 0,
    }


async def save_new(data: dict[str, Any]) -> dict[str, Any]:
    err = validate(data)
    if err:
        raise ValueError(err)
    p = _payload(data)
    now = time.time()
    try:
        await execute(
            "INSERT INTO mcp_servers(name,transport,command,args,url,headers,timeout,"
            "roles,enabled,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (p["name"], p["transport"], p["command"], p["args"], p["url"], p["headers"],
             p["timeout"], p["roles"], p["enabled"], now, now))
    except Exception as exc:
        if "UNIQUE" in str(exc).upper():
            raise ValueError("服务器名已存在，换一个") from exc
        raise
    row = await fetch_one("SELECT * FROM mcp_servers WHERE name=?", (p["name"],))
    return row_out(row or {})


async def update(sid: int, data: dict[str, Any]) -> dict[str, Any] | None:
    current = await fetch_one("SELECT * FROM mcp_servers WHERE id=?", (int(sid),))
    if not current:
        return None
    merged = {**dict(current), **{k: v for k, v in data.items() if v is not None}}
    err = validate(merged)
    if err:
        raise ValueError(err)
    p = _payload(merged)
    try:
        await execute(
            "UPDATE mcp_servers SET name=?,transport=?,command=?,args=?,url=?,headers=?,"
            "timeout=?,roles=?,enabled=?,updated_at=? WHERE id=?",
            (p["name"], p["transport"], p["command"], p["args"], p["url"], p["headers"],
             p["timeout"], p["roles"], p["enabled"], time.time(), int(sid)))
    except Exception as exc:
        if "UNIQUE" in str(exc).upper():
            raise ValueError("服务器名已存在，换一个") from exc
        raise
    mcp_client.clear_cache(int(sid))
    row = await fetch_one("SELECT * FROM mcp_servers WHERE id=?", (int(sid),))
    return row_out(row or {})


async def remove(sid: int) -> bool:
    row = await fetch_one("SELECT id FROM mcp_servers WHERE id=?", (int(sid),))
    if not row:
        return False
    await execute("DELETE FROM mcp_servers WHERE id=?", (int(sid),))
    await mcp_tools.delete_for_server(int(sid))
    mcp_client.clear_cache(int(sid))
    return True
