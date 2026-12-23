"""Phase 0：管理接口权限默认拒绝回归测试。"""
from __future__ import annotations

import asyncio
import uuid

import pytest

from backend.db import execute, fetch_one
from tests.conftest import auth


def _create_role(client, token, name, permissions):
    r = client.post("/api/users/roles", headers=auth(token),
                    json={"name": name, "permissions": permissions})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _create_user(client, token, username, role, admin_role_id=None):
    body = {"username": username, "password": "Phase0-pass-2026", "role": role}
    if admin_role_id is not None:
        body["admin_role_id"] = admin_role_id
    r = client.post("/api/users", headers=auth(token), json=body)
    assert r.status_code == 200, r.text
    login = client.post("/api/auth/login",
                        json={"username": username, "password": "Phase0-pass-2026"})
    assert login.status_code == 200, login.text
    client.cookies.clear()
    return login.json()["access_token"]


@pytest.fixture(scope="module")
def overview_admin(client, admin_token):
    rid = _create_role(client, admin_token, "Phase0 仅概览", ["overview"])
    return _create_user(client, admin_token, "phase0-overview", "admin", rid)


@pytest.fixture(scope="module")
def empty_admin(client, admin_token):
    # 角色必须至少勾一项；这里故意不给 overview
    rid = _create_role(client, admin_token, "Phase0 无概览", ["front"])
    return _create_user(client, admin_token, "phase0-empty", "admin", rid)


@pytest.fixture(scope="module")
def normal_user(client, admin_token):
    return _create_user(client, admin_token, "phase0-user", "user")


@pytest.fixture(scope="module")
def shares_admin(client, admin_token):
    rid = _create_role(client, admin_token, "Phase0 分享管理", ["conv_shares"])
    return _create_user(client, admin_token, "phase0-shares", "admin", rid)


def test_permission_for_path_has_no_overview_fallback():
    from backend.security import permission_for_path

    assert permission_for_path("/api/admin/overview") == "overview"
    assert permission_for_path("/api/admin/mcp") == "mcp"
    assert permission_for_path("/api/admin/mcp/7/tools") == "mcp"
    assert permission_for_path("/api/admin/downloads") == "models"
    assert permission_for_path("/api/admin/presets") == "prompts"
    # install 系列必须逐个登记：不能再靠 "install-" 前缀把未来新增路由自动放给 deploy
    assert permission_for_path("/api/system/install-llama") == "deploy"
    assert permission_for_path("/api/system/install-status") == "deploy"
    assert permission_for_path("/api/system/install-progress") == "deploy"
    assert permission_for_path("/api/system/install-unknown") is None
    assert permission_for_path("/api/admin/not-registered") is None
    assert permission_for_path("/api/system/not-registered") is None


@pytest.fixture(scope="module")
def backup_admin(client, admin_token):
    rid = _create_role(client, admin_token, "Phase0 备份", ["backup"])
    return _create_user(client, admin_token, "phase0-backup", "admin", rid)


def test_direct_sensitive_download_endpoints_require_matching_module(
        client, overview_admin, backup_admin, tmp_path, monkeypatch):
    from backend.routers import system as system_router

    for method, path in (
        ("GET", "/api/system/backup"),
        ("GET", "/api/system/migration"),
        ("GET", "/api/system/share"),
        ("POST", "/api/system/open-migration-folder"),
        ("POST", "/api/system/open-share-folder"),
    ):
        r = client.request(method, path, headers=auth(overview_admin))
        assert r.status_code == 403, f"{method} {path}: {r.status_code} {r.text}"

    package = tmp_path / "phase0-backup.zip"
    package.write_bytes(b"PK\x03\x04phase0")
    monkeypatch.setattr(system_router.backup, "create_backup", lambda: package)
    r = client.get("/api/system/backup", headers=auth(backup_admin))
    assert r.status_code == 200, r.text
    assert r.headers.get("content-type", "").startswith("application/zip")


def test_overview_only_admin_is_denied_everywhere_else(client, overview_admin):
    ok = client.get("/api/admin/overview", headers=auth(overview_admin))
    assert ok.status_code == 200, ok.text

    denied = [
        "/api/admin/mcp",
        "/api/admin/tools",
        "/api/admin/presets",
        "/api/admin/skills",
        "/api/admin/agent-skills",
        "/api/admin/agent-templates",
        "/api/admin/marketplace",
        "/api/admin/downloads",
        "/api/admin/media/manifests",
        "/api/admin/smart-routing",
        "/api/admin/providers",
        "/api/admin/audit",
    ]
    for path in denied:
        r = client.get(path, headers=auth(overview_admin))
        assert r.status_code == 403, f"{path}: {r.status_code} {r.text}"


def test_overview_only_admin_keeps_overview_level_apis(client, overview_admin):
    for path in ("/api/admin/telemetry/now", "/api/admin/gpu/policy"):
        r = client.get(path, headers=auth(overview_admin))
        assert r.status_code == 200, f"{path}: {r.status_code} {r.text}"


def test_empty_admin_and_normal_user_are_denied(client, empty_admin, normal_user):
    r = client.get("/api/admin/overview", headers=auth(empty_admin))
    assert r.status_code == 403, r.text
    r = client.get("/api/admin/mcp", headers=auth(empty_admin))
    assert r.status_code == 403, r.text
    r = client.get("/api/admin/overview", headers=auth(normal_user))
    assert r.status_code == 403, r.text
    r = client.get("/api/admin/overview")
    assert r.status_code in (401, 403), r.text


def test_super_admin_representative_endpoints_still_work(client, admin_token):
    for path in (
        "/api/admin/mcp",
        "/api/admin/tools",
        "/api/admin/presets",
        "/api/admin/agent-skills",
        "/api/admin/agent-templates",
        "/api/admin/downloads",
        "/api/admin/media/manifests",
        "/api/admin/telemetry/now",
        "/api/admin/gpu/policy",
    ):
        r = client.get(path, headers=auth(admin_token))
        assert r.status_code == 200, f"{path}: {r.status_code} {r.text}"


def test_public_health_not_affected(client):
    r = client.get("/api/health")
    assert r.status_code == 200


def test_share_delete_user_route_requires_conv_shares_for_non_owner(
        client, admin_token, overview_admin, shares_admin):
    owner_token = _create_user(client, admin_token, "phase0-share-owner", "user")
    owner_id = asyncio.run(fetch_one(
        "SELECT id FROM users WHERE username=?", ("phase0-share-owner",)))["id"]

    def _share(title):
        return asyncio.run(execute(
            "INSERT INTO conversation_shares(conversation_id,owner_id,owner_name,title,token,"
            "snapshot,created_at) VALUES(?,?,?,?,?,?,?)",
            (1, owner_id, "phase0-share-owner", title,
             "phase0-" + uuid.uuid4().hex, "[]", 0)))

    share_id = _share("overview 管理员不该删掉")
    r = client.delete(f"/api/shares/{share_id}", headers=auth(overview_admin))
    assert r.status_code == 409
    pv = client.post("/api/danger/preview", headers=auth(overview_admin), json={
        "operation": "my.share.revoke", "target_id": str(share_id), "payload": {}})
    assert pv.status_code == 403, pv.text

    from tests.conftest import run_danger
    r = run_danger(client, auth(shares_admin), "my.share.revoke", str(share_id))
    assert r.status_code == 200, r.text

    own_id = _share("自己的分享")
    assert client.delete(f"/api/shares/{own_id}", headers=auth(owner_token)).status_code == 409
    r = run_danger(client, auth(owner_token), "my.share.revoke", str(own_id))
    assert r.status_code == 200, r.text
