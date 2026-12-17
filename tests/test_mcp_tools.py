"""MCP 工具级审批：基线确认、新工具待审批、注入过滤与调用拦截。"""
from __future__ import annotations

import asyncio
import uuid

import pytest

from backend.services import mcp_client, mcp_tools
from tests.conftest import run_danger


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


TOOLS_V1 = [
    {"name": "read_file", "description": "读文件",
     "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}}},
    {"name": "list_dir", "description": "列目录",
     "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}}},
]

TOOLS_V2 = TOOLS_V1 + [
    {"name": "delete_file", "description": "删文件",
     "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}}},
]


@pytest.fixture()
def server(client, admin_token, monkeypatch):
    """建一台 http MCP 服务器，探测结果由 TOOLS_STATE 控制。"""
    h = auth(admin_token)
    res = client.post("/api/admin/mcp", headers=h, json={
        "name": "fs-" + uuid.uuid4().hex[:6], "transport": "http",
        "url": "http://127.0.0.1:9/mcp", "timeout": 10, "enabled": True,
    })
    assert res.status_code == 200, res.text
    sid = res.json()["item"]["id"]
    state = {"tools": TOOLS_V1}

    async def fake_probe(row):
        return state["tools"]

    monkeypatch.setattr(mcp_client, "probe", fake_probe)
    mcp_client.clear_cache(sid)
    return {"sid": sid, "state": state, "headers": h}


def test_gate_off_keeps_everything_working(client, admin_token, server):
    h = server["headers"]
    d = client.get(f"/api/admin/mcp/{server['sid']}/tools", headers=h, params={"refresh": "true"}).json()
    assert d["gate"] is False
    assert [t["tool"] for t in d["tools"]] == ["list_dir", "read_file"]
    # 未开审批时工具只是登记，状态 pending 也照常注入
    defs = asyncio.run(mcp_client.tool_defs("user"))
    names = {d_["function"]["name"] for d_ in defs}
    assert f"mcp{server['sid']}_read_file" in names


def test_gate_on_baselines_then_blocks_new_tools(client, admin_token, server, monkeypatch):
    h = server["headers"]
    sid = server["sid"]
    client.get(f"/api/admin/mcp/{sid}/tools", headers=h, params={"refresh": "true"})

    r = client.post(f"/api/admin/mcp/{sid}/gate", headers=h, json={"enabled": True})
    assert r.status_code == 200, r.text
    assert r.json()["gate"] is True
    assert r.json()["approved"] == 2

    # 服务器新冒出一个删文件的工具 → 默认待审批，不进模型清单
    server["state"]["tools"] = TOOLS_V2
    mcp_client.clear_cache(sid)
    d = client.get(f"/api/admin/mcp/{sid}/tools", headers=h, params={"refresh": "true"}).json()
    status = {t["tool"]: t["status"] for t in d["tools"]}
    assert status["delete_file"] == "pending"
    assert status["read_file"] == "approved"

    defs = asyncio.run(mcp_client.tool_defs("user"))
    names = {d_["function"]["name"] for d_ in defs}
    assert f"mcp{sid}_delete_file" not in names
    assert f"mcp{sid}_read_file" in names

    # 直接调也不行
    row = {"id": sid, "name": "filesystem", "transport": "http", "timeout": 10, "tool_gate": 1}
    res = asyncio.run(mcp_client.call_tool(row, "delete_file", {}))
    assert res["ok"] is False
    assert "批准" in res["error"]

    # 批准后注入与调用都放行（调用本身仍会连不上，但不再是「未批准」）
    assert client.post(f"/api/admin/mcp/{sid}/tools/delete_file/review", headers=h,
                       json={"status": "approved"}).status_code == 200
    defs2 = asyncio.run(mcp_client.tool_defs("user"))
    assert f"mcp{sid}_delete_file" in {d_["function"]["name"] for d_ in defs2}


def test_reject_blocks_and_review_missing_tool(client, admin_token, server):
    h = server["headers"]
    sid = server["sid"]
    client.post(f"/api/admin/mcp/{sid}/gate", headers=h, json={"enabled": True})

    assert client.post(f"/api/admin/mcp/{sid}/tools/read_file/review", headers=h,
                       json={"status": "rejected"}).status_code == 200
    defs = asyncio.run(mcp_client.tool_defs("user"))
    assert f"mcp{sid}_read_file" not in {d_["function"]["name"] for d_ in defs}

    assert client.post(f"/api/admin/mcp/{sid}/tools/nope/review", headers=h,
                       json={"status": "approved"}).status_code == 404
    assert client.post(f"/api/admin/mcp/{sid}/tools/read_file/review", headers=h,
                       json={"status": "whatever"}).status_code == 400


def test_approve_all_and_gate_off_restores(client, admin_token, server):
    h = server["headers"]
    sid = server["sid"]
    client.post(f"/api/admin/mcp/{sid}/gate", headers=h, json={"enabled": True})
    server["state"]["tools"] = TOOLS_V2
    mcp_client.clear_cache(sid)
    client.get(f"/api/admin/mcp/{sid}/tools", headers=h, params={"refresh": "true"})

    r = client.post(f"/api/admin/mcp/{sid}/tools/approve-all", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["approved"] >= 1
    defs = asyncio.run(mcp_client.tool_defs("user"))
    assert f"mcp{sid}_delete_file" in {d_["function"]["name"] for d_ in defs}

    # 关掉开关 → 全部恢复可用（包含 pending）
    assert client.post(f"/api/admin/mcp/{sid}/gate", headers=h,
                       json={"enabled": False}).status_code == 200
    assert asyncio.run(mcp_tools.allowed({"id": sid, "tool_gate": 0}, "whatever")) is True


def test_delete_server_cascades_tools(client, admin_token, server):
    h = server["headers"]
    sid = server["sid"]
    client.get(f"/api/admin/mcp/{sid}/tools", headers=h, params={"refresh": "true"})
    assert client.delete(f"/api/admin/mcp/{sid}", headers=h).status_code == 409
    assert run_danger(client, h, "admin.mcp.delete", sid).status_code == 200
    assert client.get(f"/api/admin/mcp/{sid}/tools", headers=h).status_code == 404
    assert asyncio.run(mcp_tools.list_for(sid)) == []


def test_tool_gate_visible_in_server_row(client, admin_token, server):
    h = server["headers"]
    sid = server["sid"]
    client.post(f"/api/admin/mcp/{sid}/gate", headers=h, json={"enabled": True})
    item = [i for i in client.get("/api/admin/mcp", headers=h).json()["items"] if i["id"] == sid][0]
    assert item["tool_gate"] is True
