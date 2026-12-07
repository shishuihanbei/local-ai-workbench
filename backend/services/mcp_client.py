"""MCP 客户端：把外部 MCP 服务器上的工具接进通用助手。

支持两种传输：
- stdio：本地起一个子进程，按行读写 JSON-RPC（最常用，官方 MCP server 默认就是它）。
- http：POST JSON-RPC；兼容直接把结果包成 JSON 的，也兼容返回 text/event-stream 的。

只做工具（tools/list、tools/call），不做资源与提示模板；工具名统一加
`mcp<服务器 id>_<工具名>` 前缀，避免和内置工具、自定义 HTTP 工具重名。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shlex
import time
from typing import Any

import httpx

from ..db import fetch_all, fetch_one
from . import mcp_tools
from . import custom_tools

log = logging.getLogger(__name__)

PROTOCOL = "2024-11-05"
CLIENT_INFO = {"name": "local-ai-workbench", "version": "0.10.14"}
CACHE_TTL = 600          # 工具清单缓存 10 分钟，避免每条消息都去探测
PROBE_TIMEOUT = 15.0
TOOL_NAME_RE = re.compile(r"[^A-Za-z0-9_]")


class MCPError(Exception):
    """MCP 交互失败：启动失败、超时、返回 JSON-RPC error 都归到这里。"""


def _args_list(raw: Any) -> list[str]:
    text = str(raw or "").strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            data = json.loads(text)
            if isinstance(data, list):
                return [str(x) for x in data]
        except Exception:
            pass
    return shlex.split(text, posix=(os.name != "nt"))


def _headers_of(row: dict[str, Any]) -> dict[str, str]:
    try:
        data = json.loads(row.get("headers") or "{}")
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except Exception:
        return {}


def _rpc(method: str, params: dict[str, Any], rid: int = 1) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}


def _init_params() -> dict[str, Any]:
    return {"protocolVersion": PROTOCOL, "capabilities": {},
            "clientInfo": CLIENT_INFO}


# ------------------------------------------------------------------ stdio
async def _stdio_rpc(row: dict[str, Any], method: str, params: dict[str, Any],
                     timeout: float) -> Any:
    parts = [str(row.get("command") or "").strip()] + _args_list(row.get("args"))
    parts = [p for p in parts if p]
    if not parts:
        raise MCPError("没有配置启动命令")
    try:
        proc = await asyncio.create_subprocess_exec(
            *parts, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except Exception as exc:
        raise MCPError(f"启动命令失败：{exc}") from exc

    async def send(payload: dict[str, Any]) -> None:
        assert proc.stdin
        proc.stdin.write((json.dumps(payload, ensure_ascii=False) + "\n").encode())
        await proc.stdin.drain()

    async def read_until(rid: int, deadline: float) -> dict[str, Any]:
        assert proc.stdout
        while time.monotonic() < deadline:
            left = max(0.1, deadline - time.monotonic())
            try:
                line = await asyncio.wait_for(proc.stdout.readline(), timeout=left)
            except asyncio.TimeoutError:
                break
            if not line:
                break
            text = line.decode("utf-8", "ignore").strip()
            if not text.startswith("{"):
                continue
            try:
                msg = json.loads(text)
            except Exception:
                continue
            if msg.get("id") == rid:
                return msg
        raise MCPError(f"{method} 响应超时（{int(timeout)} 秒）")

    try:
        await send(_rpc("initialize", _init_params(), 1))
        init = await read_until(1, time.monotonic() + timeout)
        if init.get("error"):
            raise MCPError("initialize 失败：" + str(init["error"])[:200])
        await send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        await send(_rpc(method, params, 2))
        reply = await read_until(2, time.monotonic() + timeout)
        if reply.get("error"):
            raise MCPError(str(reply["error"].get("message") or reply["error"])[:200])
        return reply.get("result") or {}
    finally:
        try:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


# ------------------------------------------------------------------ http
def _sse_messages(text: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if not data or data == "[DONE]":
            continue
        try:
            out.append(json.loads(data))
        except Exception:
            continue
    return out


async def _http_rpc(row: dict[str, Any], method: str, params: dict[str, Any],
                    timeout: float) -> Any:
    url = str(row.get("url") or "").strip()
    if not url.startswith(("http://", "https://")):
        raise MCPError("HTTP 传输需要 http(s) 地址")
    headers = _headers_of(row)
    headers.setdefault("Accept", "application/json, text/event-stream")
    headers.setdefault("Content-Type", "application/json")
    tmo = httpx.Timeout(connect=8, read=timeout, write=10, pool=10)
    session = ""
    async with httpx.AsyncClient(timeout=tmo, follow_redirects=True) as client:
        async def post(payload: dict[str, Any]) -> tuple[httpx.Response, list[dict[str, Any]]]:
            h = dict(headers)
            if session:
                h["Mcp-Session-Id"] = session
            resp = await client.post(url, json=payload, headers=h)
            ctype = str(resp.headers.get("content-type") or "").lower()
            msgs = _sse_messages(resp.text) if "event-stream" in ctype else []
            return resp, msgs

        def session_of(resp: httpx.Response) -> None:
            nonlocal session
            sid = resp.headers.get("mcp-session-id") or resp.headers.get("Mcp-Session-Id") or ""
            if sid:
                session = sid

        try:
            resp, msgs = await post(_rpc("initialize", _init_params(), 1))
            session_of(resp)
            init = next((m for m in msgs if m.get("id") == 1), None)
            if init is None and resp.status_code < 300:
                try:
                    data = resp.json()
                    init = data if isinstance(data, dict) else None
                except Exception:
                    init = None
            if init and init.get("error"):
                raise MCPError("initialize 失败：" + str(init["error"])[:200])

            await post({"jsonrpc": "2.0", "method": "notifications/initialized"})
            resp2, msgs2 = await post(_rpc(method, params, 2))
            if resp2.status_code >= 400:
                raise MCPError(f"HTTP {resp2.status_code}: {(resp2.text or '')[:160]}")
            reply = next((m for m in msgs2 if m.get("id") == 2), None)
            if reply is None:
                try:
                    data = resp2.json()
                except Exception:
                    data = None
                if isinstance(data, dict):
                    reply = data
                elif isinstance(data, list):
                    reply = next((m for m in data if m.get("id") == 2), None)
            if not reply:
                raise MCPError("返回内容里没有 JSON-RPC 结果（可能是旧版 SSE 端点，只支持 streamable HTTP）")
            if reply.get("error"):
                raise MCPError(str(reply["error"].get("message") or reply["error"])[:200])
            return reply.get("result") or {}
        except MCPError:
            raise
        except Exception as exc:
            raise MCPError(f"HTTP 请求失败：{exc}") from exc


async def _rpc_call(row: dict[str, Any], method: str, params: dict[str, Any],
                    timeout: float) -> Any:
    if str(row.get("transport") or "stdio").lower() == "http":
        return await _http_rpc(row, method, params, timeout)
    return await _stdio_rpc(row, method, params, timeout)


# ------------------------------------------------------------------ 工具
def normalize_tools(raw: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for t in (raw or {}).get("tools") or []:
        if not isinstance(t, dict):
            continue
        name = str(t.get("name") or "").strip()
        if not name:
            continue
        schema = t.get("inputSchema") or t.get("input_schema") or {}
        if not isinstance(schema, dict) or not schema.get("properties"):
            schema = {"type": "object", "properties": {}, "required": []}
        schema.setdefault("type", "object")
        items.append({"name": name[:80],
                      "description": str(t.get("description") or "")[:400],
                      "inputSchema": schema})
    return items


def public_name(server_id: int, tool: str) -> str:
    clean = TOOL_NAME_RE.sub("_", tool).strip("_") or "tool"
    return f"mcp{int(server_id)}_{clean}"[:64]


async def probe(row: dict[str, Any]) -> list[dict[str, Any]]:
    """不读缓存，直接连服务器拉一次工具清单。"""
    timeout = max(5.0, min(120.0, float(row.get("timeout") or 30)))
    result = await _rpc_call(row, "tools/list", {}, timeout)
    return normalize_tools(result)


_CACHE: dict[int, tuple[float, list[dict[str, Any]]]] = {}


async def list_tools(row: dict[str, Any], use_cache: bool = True) -> list[dict[str, Any]]:
    sid = int(row.get("id") or 0)
    hit = _CACHE.get(sid)
    if use_cache and hit and time.time() - hit[0] < CACHE_TTL:
        return hit[1]
    tools = await probe(row)
    _CACHE[sid] = (time.time(), tools)
    return tools


def clear_cache(server_id: int | None = None) -> None:
    if server_id is None:
        _CACHE.clear()
    else:
        _CACHE.pop(int(server_id), None)


def _text_of(result: dict[str, Any]) -> str:
    parts: list[str] = []
    for c in (result or {}).get("content") or []:
        if not isinstance(c, dict):
            continue
        kind = c.get("type")
        if kind == "text":
            parts.append(str(c.get("text") or ""))
        elif kind == "resource":
            res = c.get("resource") or {}
            if res.get("text"):
                parts.append(str(res["text"]))
    if not parts and result.get("structuredContent"):
        parts.append(json.dumps(result["structuredContent"], ensure_ascii=False))
    return "\n".join(p for p in parts if p).strip()


async def call_tool(row: dict[str, Any], tool: str, args: dict[str, Any]) -> dict[str, Any]:
    if not await mcp_tools.allowed(row, tool):
        return {"ok": False, "text": "", "images": [], "dur_ms": 0,
                "error": f"工具「{tool}」还没在 MCP 面板批准，已拒绝调用"}
    timeout = max(5.0, min(180.0, float(row.get("timeout") or 30)))
    started = time.monotonic()
    try:
        result = await _rpc_call(row, "tools/call", {"name": tool, "arguments": args or {}},
                                 timeout)
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:300], "text": f"MCP 调用失败：{str(exc)[:300]}",
                "images": [], "dur_ms": int((time.monotonic() - started) * 1000)}
    text = _text_of(result)
    is_err = bool(result.get("isError"))
    if not text:
        text = json.dumps(result, ensure_ascii=False)[:2000]
    return {"ok": not is_err, "text": text[:3000],
            "error": "" if not is_err else text[:200], "images": [],
            "dur_ms": int((time.monotonic() - started) * 1000)}


def tool_defs_for(row: dict[str, Any], tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sid = int(row.get("id") or 0)
    defs: list[dict[str, Any]] = []
    for t in tools:
        name = public_name(sid, t["name"])
        desc = f"MCP · {row.get('name') or sid}：{t['description'] or t['name']}"[:400]
        defs.append({
            "type": "function",
            "function": {"name": name, "description": desc,
                         "parameters": t["inputSchema"]},
            "mcp": {"server_id": sid, "server_name": row.get("name") or "",
                    "tool": t["name"]},
        })
    return defs


async def tool_defs(role: str = "") -> list[dict[str, Any]]:
    rows = await fetch_all("SELECT * FROM mcp_servers WHERE enabled=1 ORDER BY id")
    allowed = [r for r in rows or [] if custom_tools.role_allowed(r, role or "user")]
    if not allowed:
        return []

    async def one(row: dict[str, Any]) -> list[dict[str, Any]]:
        try:
            # 单台服务器最多等 8 秒；一台挂了不拖慢整条对话
            tools = await asyncio.wait_for(list_tools(row), timeout=8)
            try:
                await mcp_tools.sync(row.get("id"), tools)
            except Exception as exc:  # 登记失败不影响本轮对话
                log.warning("MCP 工具登记失败 %s：%s", row.get("name"), exc)
            if int(row.get("tool_gate") or 0):
                approved = await mcp_tools.approved_names(row.get("id"))
                tools = [t for t in tools if t["name"] in approved]
            return tool_defs_for(row, tools)
        except Exception as exc:
            log.warning("MCP 服务器 %s 探测失败：%s", row.get("name"), exc)
            return []

    chunks = await asyncio.gather(*(one(r) for r in allowed))
    return [d for c in chunks for d in c]


async def server_of(server_id: int) -> dict[str, Any] | None:
    row = await fetch_one("SELECT * FROM mcp_servers WHERE id=?", (int(server_id),))
    return dict(row) if row else None
