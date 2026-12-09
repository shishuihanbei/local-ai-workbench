"""Phase 0：MCP 管理接口权限隔离与审批链回归测试。"""
from __future__ import annotations

import asyncio
import uuid

import pytest

from backend.services import mcp_client, mcp_tools
from tests.conftest import auth


def _create_role(client, token, name, permissions):
    r = client.post("/api/users/roles", headers=auth(token),
                    json={"name": name, "permissions": permissions})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _create_admin(client, token, username, permissions):
    rid = _create_role(client, token, "角色-" + username, permissions)
    r = client.post("/api/users", headers=auth(token), json={
        "username": username, "password": "Phase0-pass-2026",
        "role": "admin", "admin_role_id": rid,
    })
    assert r.status_code == 200, r.text
    login = client.post("/api/auth/login",
                        json={"username": username, "password": "Phase0-pass-2026"})
    assert login.status_code == 200, login.text
    client.cookies.clear()
    return login.json()["access_token"]


@pytest.fixture(scope="module")
def mcp_admin(client, admin_token):
    return _create_admin(client, admin_token, "phase0-mcp", ["agents"])


@pytest.fixture(scope="module")
def overview_admin(client, admin_token):
    return _create_admin(client, admin_token, "phase0-mcp-overview", ["overview"])


@pytest.fixture()
def mcp_server(client, admin_token):
    r = client.post("/api/admin/mcp", headers=auth(admin_token), json={
        "name": "phase0-" + uuid.uuid4().hex[:6],
        "transport": "http",
        "url": "http://127.0.0.1:9/mcp",
        "timeout": 10,
        "enabled": False,
    })
    assert r.status_code == 200, r.text
    return r.json()["item"]


def _all_mcp_calls(sid):
    return [
        ("GET", "/api/admin/mcp", None),
        ("POST", "/api/admin/mcp", {"name": "phase0-denied", "transport": "stdio",
                                    "command": "echo", "enabled": False}),
        ("PATCH", f"/api/admin/mcp/{sid}", {"enabled": True}),
        ("DELETE", f"/api/admin/mcp/{sid}", None),
        ("POST", f"/api/admin/mcp/{sid}/probe", None),
        ("GET", f"/api/admin/mcp/{sid}/tools", None),
        ("POST", f"/api/admin/mcp/{sid}/gate", {"enabled": True}),
        ("POST", f"/api/admin/mcp/{sid}/tools/approve-all", None),
        ("POST", f"/api/admin/mcp/{sid}/tools/read_file/review", {"status": "approved"}),
        ("POST", f"/api/admin/mcp/{sid}/call", {"tool": "read_file", "arguments": {}}),
    ]


def test_overview_admin_is_denied_all_mcp_management(client, admin_token, overview_admin, mcp_server):
    for method, path, body in _all_mcp_calls(mcp_server["id"]):
        r = client.request(method, path, headers=auth(overview_admin), json=body)
        assert r.status_code == 403, f"{method} {path}: {r.status_code} {r.text}"
    # 被拒绝的创建请求不应留下配置
    names = {x["name"] for x in client.get("/api/admin/mcp", headers=auth(admin_token)).json()["items"]}
    assert "phase0-denied" not in names


def test_agents_admin_can_manage_mcp(client, mcp_admin, mcp_server):
    sid = mcp_server["id"]
    assert client.get("/api/admin/mcp", headers=auth(mcp_admin)).status_code == 200
    r = client.patch(f"/api/admin/mcp/{sid}", headers=auth(mcp_admin), json={"enabled": True})
    assert r.status_code == 200, r.text
    r = client.patch(f"/api/admin/mcp/{sid}", headers=auth(mcp_admin), json={"enabled": False})
    assert r.status_code == 200, r.text


def test_super_admin_keeps_existing_mcp_config(client, admin_token, mcp_server):
    items = client.get("/api/admin/mcp", headers=auth(admin_token)).json()["items"]
    assert any(x["id"] == mcp_server["id"] for x in items)
    # 更新不丢字段
    r = client.patch(f"/api/admin/mcp/{mcp_server['id']}", headers=auth(admin_token),
                     json={"timeout": 20})
    assert r.status_code == 200, r.text
    assert r.json()["item"]["url"] == mcp_server["url"]


def test_gate_blocks_pending_tool_even_for_agents_admin(client, admin_token, monkeypatch):
    """未审批工具不会进模型清单，也不能被调用；审批入口仍只对 agents 权限开放。"""
    r = client.post("/api/admin/mcp", headers=auth(admin_token), json={
        "name": "phase0-gate-" + uuid.uuid4().hex[:6],
        "transport": "http", "url": "http://127.0.0.1:9/mcp", "timeout": 10, "enabled": True,
    })
    sid = r.json()["item"]["id"]
    state = {"tools": [{"name": "read_file", "description": "读",
                        "inputSchema": {"type": "object", "properties": {}}}]}

    async def fake_probe(row):
        return state["tools"]

    monkeypatch.setattr(mcp_client, "probe", fake_probe)
    mcp_client.clear_cache(sid)
    h = auth(admin_token)
    assert client.get(f"/api/admin/mcp/{sid}/tools", headers=h,
                      params={"refresh": "true"}).status_code == 200
    assert client.post(f"/api/admin/mcp/{sid}/gate", headers=h,
                       json={"enabled": True}).status_code == 200

    state["tools"] = state["tools"] + [{"name": "delete_file", "description": "删",
                                        "inputSchema": {"type": "object", "properties": {}}}]
    mcp_client.clear_cache(sid)
    d = client.get(f"/api/admin/mcp/{sid}/tools", headers=h, params={"refresh": "true"}).json()
    status = {t["tool"]: t["status"] for t in d["tools"]}
    assert status["delete_file"] == "pending"
    assert asyncio.run(mcp_tools.allowed({"id": sid, "tool_gate": 1}, "delete_file")) is False
    assert asyncio.run(mcp_tools.allowed({"id": sid, "tool_gate": 1}, "read_file")) is True

    defs = asyncio.run(mcp_client.tool_defs("user"))
    names = {x["function"]["name"] for x in defs}
    assert f"mcp{sid}_delete_file" not in names
    assert f"mcp{sid}_read_file" in names

    # 低权限管理员不能批准这个工具
    overview = _create_admin(client, admin_token, "phase0-gate-overview", ["overview"])
    r = client.post(f"/api/admin/mcp/{sid}/tools/delete_file/review", headers=auth(overview),
                    json={"status": "approved"})
    assert r.status_code == 403, r.text
