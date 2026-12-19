"""0.10.14.0：MCP 客户端、生图接口归一、运行看板。"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

from tests.conftest import auth

ROOT = Path(__file__).resolve().parents[1]

FAKE_SERVER = r'''
import json, sys
for line in sys.stdin:
    line = line.strip()
    if not line.startswith("{"):
        continue
    try:
        msg = json.loads(line)
    except Exception:
        continue
    mid = msg.get("id")
    if mid is None:
        continue
    method = msg.get("method")
    if method == "initialize":
        res = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}},
               "serverInfo": {"name": "fake", "version": "1.0"}}
    elif method == "tools/list":
        res = {"tools": [{"name": "echo.text", "description": "echo back",
                          "inputSchema": {"type": "object",
                                          "properties": {"text": {"type": "string"}},
                                          "required": ["text"]}}]}
    elif method == "tools/call":
        args = (msg.get("params") or {}).get("arguments") or {}
        res = {"content": [{"type": "text", "text": "echo:" + str(args.get("text", ""))}],
               "isError": False}
    else:
        res = {}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}) + "\n")
    sys.stdout.flush()
'''


def test_migration_31_creates_mcp_servers(client):
    from backend.db import fetch_all

    rows = client.portal.call(
        fetch_all, "SELECT version,name FROM schema_migrations WHERE version=32")
    cols = client.portal.call(fetch_all, "PRAGMA table_info(mcp_servers)")
    assert rows and rows[0]["version"] == 32 and rows[0]["name"] == "audit_trace"
    assert {"name", "transport", "command", "args", "url", "headers", "timeout",
            "roles", "enabled"} <= {r["name"] for r in cols}


def test_mcp_store_validation():
    from backend.services import mcp_store

    assert "不能为空" in mcp_store.validate({"name": ""})
    assert "只能" in mcp_store.validate({"name": "x", "transport": "smtp"})
    assert "启动命令" in mcp_store.validate({"name": "x", "transport": "stdio"})
    assert "http" in mcp_store.validate({"name": "x", "transport": "http", "url": "ftp://a"})
    assert "请求头" in mcp_store.validate({"name": "x", "transport": "http",
                                          "url": "http://a", "headers": "[]"})
    assert "参数" in mcp_store.validate({"name": "x", "transport": "stdio",
                                        "command": "py", "args": "{}"})
    assert mcp_store.validate({"name": "x", "transport": "stdio", "command": "py",
                               "args": '["-x"]', "timeout": 30}) == ""


def test_mcp_public_name_and_tool_defs():
    from backend.services import mcp_client

    assert mcp_client.public_name(3, "read file") == "mcp3_read_file"
    assert mcp_client.public_name(12, "**") == "mcp12_tool"
    defs = mcp_client.tool_defs_for({"id": 9, "name": "fs"}, [
        {"name": "read", "description": "read a file", "inputSchema": {"type": "object"}}])
    assert defs[0]["function"]["name"] == "mcp9_read"
    assert defs[0]["mcp"]["server_id"] == 9 and defs[0]["mcp"]["tool"] == "read"
    assert defs[0]["function"]["parameters"]["type"] == "object"


def test_mcp_normalize_tools_and_sse():
    from backend.services import mcp_client

    tools = mcp_client.normalize_tools({"tools": [
        {"name": "a", "inputSchema": {"type": "object", "properties": {"x": {"type": "string"}}}},
        {"name": "b"}, {"no_name": True}]})
    assert [t["name"] for t in tools] == ["a", "b"]
    assert tools[1]["inputSchema"] == {"type": "object", "properties": {}, "required": []}

    msgs = mcp_client._sse_messages(
        'event: message\ndata: {"jsonrpc":"2.0","id":2,"result":{"ok":true}}\n\n'
        "data: [DONE]\n")
    assert msgs and msgs[0]["id"] == 2


def test_mcp_stdio_probe_and_call(tmp_path):
    from backend.services import mcp_client

    script = tmp_path / "fake_mcp.py"
    script.write_text(FAKE_SERVER, encoding="utf-8")
    row = {"id": 7, "name": "fake", "transport": "stdio", "command": sys.executable,
           "args": json.dumps([str(script)]), "timeout": 20}
    tools = asyncio.run(mcp_client.probe(row))
    assert [t["name"] for t in tools] == ["echo.text"]
    out = asyncio.run(mcp_client.call_tool(row, "echo.text", {"text": "hi"}))
    assert out["ok"] is True and "echo:hi" in out["text"]
    assert out["dur_ms"] >= 0


def test_mcp_admin_crud_and_probe_error(client, admin_token):
    body = {"name": "pytest-mcp", "transport": "stdio", "command": "definitely-not-a-command",
            "args": "[]", "enabled": False, "roles": ""}
    r = client.post("/api/admin/mcp", headers=auth(admin_token), json=body)
    assert r.status_code == 200, r.text
    sid = r.json()["item"]["id"]
    items = client.get("/api/admin/mcp", headers=auth(admin_token)).json()["items"]
    assert any(x["id"] == sid and x["name"] == "pytest-mcp" for x in items)

    dup = client.post("/api/admin/mcp", headers=auth(admin_token), json=body)
    assert dup.status_code == 400 and "已存在" in dup.json()["detail"]

    patch = client.patch(f"/api/admin/mcp/{sid}", headers=auth(admin_token),
                         json={"enabled": True, "timeout": 20})
    assert patch.status_code == 200 and patch.json()["item"]["enabled"] is True

    bad = client.post(f"/api/admin/mcp/{sid}/probe", headers=auth(admin_token))
    assert bad.status_code == 400 and "连接失败" in bad.json()["detail"]

    del_r = client.delete(f"/api/admin/mcp/{sid}", headers=auth(admin_token))
    assert del_r.status_code == 409
    from tests.conftest import run_danger
    del_r = run_danger(client, auth(admin_token), "admin.mcp.delete", sid)
    assert del_r.status_code == 200, del_r.text


def test_mcp_builtin_tools_enter_agent_ctx(monkeypatch):
    from backend.services import agent, mcp_client

    ctx = {"cfg": {}, "body": object(), "user": {"id": 1, "role": "user"},
           "custom_tools": [], "mcp_tools": [
               {"type": "function",
                "function": {"name": "mcp5_echo", "description": "d",
                             "parameters": {"type": "object", "properties": {}}},
                "mcp": {"server_id": 5, "tool": "echo"}}]}
    tools = agent.build_tools(ctx)
    assert any(t["function"]["name"] == "mcp5_echo" for t in tools)

    async def fake_call(row, tool, args):
        return {"ok": True, "text": "ok", "images": [], "dur_ms": 3}

    async def fake_server(sid):
        return {"id": 5, "name": "fs", "enabled": 1, "roles": ""}

    monkeypatch.setattr(mcp_client, "call_tool", fake_call)
    monkeypatch.setattr(mcp_client, "server_of", fake_server)
    out = asyncio.run(agent._execute_tool("mcp5_echo", {}, ctx))
    assert out["ok"] is True and out["text"] == "ok"


def test_image_config_and_generate_route(client, admin_token, monkeypatch):
    from backend.services import image_gen

    d = client.get("/api/admin/image/config", headers=auth(admin_token)).json()
    assert d["config"]["provider"] in image_gen.PROVIDERS
    assert d["config"]["size"]

    r = client.post("/api/admin/image/config", headers=auth(admin_token), json={
        "provider": "sdwebui", "base_url": "http://127.0.0.1:7860", "size": "768x768",
        "steps": 24, "ckpt": "a.safetensors", "timeout": 60})
    assert r.status_code == 200, r.text
    cfg = r.json()["config"]
    assert cfg["provider"] == "sdwebui" and cfg["size"] == "768x768" and cfg["steps"] == 24

    bad = client.post("/api/admin/image/config", headers=auth(admin_token),
                      json={"provider": "nope"})
    assert bad.status_code == 400

    async def fake_gen(prompt, **kw):
        return {"ok": True, "provider": "sdwebui", "images": ["/api/files/tool-images/x.png"],
                "dur_ms": 12, "text": "ok", "error": ""}

    monkeypatch.setattr(image_gen, "generate", fake_gen)
    out = client.post("/api/admin/image/generate", headers=auth(admin_token),
                      json={"prompt": "一只橘猫", "provider": "sdwebui"}).json()
    assert out["ok"] is True and out["images"]


def test_image_gen_helpers():
    from backend.services import image_gen

    assert image_gen._size_pair("1024x768") == (1024, 768)
    assert image_gen._size_pair("bad") == (1024, 1024)
    assert image_gen._openai_url("http://a") == "http://a/v1/images/generations"
    assert image_gen._openai_url("http://a/v1") == "http://a/v1/images/generations"
    wf = image_gen._comfy_workflow("cat", "blur", 512, 512, 10, "m.ckpt")
    nodes = wf["prompt"]
    assert nodes["6"]["inputs"]["text"] == "cat" and nodes["4"]["inputs"]["ckpt_name"] == "m.ckpt"
    assert nodes["5"]["inputs"]["width"] == 512


def test_dashboard_shape(client, admin_token):
    d = client.get("/api/admin/dashboard?days=7", headers=auth(admin_token)).json()
    assert "today" in d and "window" in d and "kb" in d and "tasks" in d
    assert len(d["series"]) == 7
    assert {"date", "requests", "users", "tokens", "tools", "tool_fail", "files"} <= set(d["series"][0])
    assert isinstance(d["attention"], list)
    bad = client.get("/api/admin/dashboard?days=0", headers=auth(admin_token))
    assert bad.status_code == 422


def test_console_tokens_for_014():
    html = (ROOT / "backend" / "console" / "index.html").read_text(encoding="utf-8")
    for token in ('id="mcpRows"', 'id="probeMcp"', 'id="imgPresets"',
                  'id="dashCards"', 'id="dashSeriesRows"', 'id="dashDays"'):
        assert token in html, token
    js = (ROOT / "backend" / "console" / "panels" / "tools.js").read_text(encoding="utf-8")
    for token in ("loadMcpServers", "probeMcp", "callMcpTool", "loadImageConfig", "runImage"):
        assert token in js, token
    obs = (ROOT / "backend" / "console" / "panels" / "observe.js").read_text(encoding="utf-8")
    assert "/api/admin/dashboard" in obs and "dashCards" in obs
