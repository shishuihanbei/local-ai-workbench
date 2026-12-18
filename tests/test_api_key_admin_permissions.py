"""Phase 0：API Key 跨用户管理必须走 api 权限模块。"""
from __future__ import annotations

import uuid

import pytest

from tests.conftest import auth, run_danger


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
def api_admin(client, admin_token):
    rid = _create_role(client, admin_token, "Phase0 API Key", ["api"])
    return _create_user(client, admin_token, "phase0-api-admin", "admin", rid)


@pytest.fixture(scope="module")
def overview_admin(client, admin_token):
    rid = _create_role(client, admin_token, "Phase0 API 仅概览", ["overview"])
    return _create_user(client, admin_token, "phase0-api-overview", "admin", rid)


@pytest.fixture(scope="module")
def normal_user(client, admin_token):
    return _create_user(client, admin_token, "phase0-api-user", "user")


def test_only_api_module_can_list_all_keys(client, admin_token, api_admin, overview_admin):
    key = client.post("/api/api-keys", headers=auth(admin_token),
                      json={"name": "phase0-cross-" + uuid.uuid4().hex[:8]}).json()
    assert key["item"]["username"] == "admin"

    r = client.get("/api/api-keys", headers=auth(overview_admin), params={"all": "true"})
    assert r.status_code == 403, r.text
    r = client.get("/api/api-keys", headers=auth(api_admin), params={"all": "true"})
    assert r.status_code == 200, r.text
    assert any(x["id"] == key["item"]["id"] for x in r.json()["items"])


def test_only_owner_or_api_module_can_revoke_key(client, admin_token, api_admin,
                                                 overview_admin, normal_user):
    own = client.post("/api/api-keys", headers=auth(normal_user),
                      json={"name": "phase0-user-own"}).json()["item"]
    # 没有 api 权限的管理员不能撤销别人的 Key
    r = client.delete(f"/api/api-keys/{own['id']}", headers=auth(overview_admin))
    assert r.status_code == 409 and r.json()["code"] == "danger_confirmation_required"
    r = client.post("/api/danger/preview", headers=auth(overview_admin), json={
        "operation": "api_key.revoke", "target_id": str(own["id"]), "payload": {}})
    assert r.status_code == 404, r.text
    # 有 api 权限的管理员可以走 ConfirmDanger 撤销
    r = client.delete(f"/api/api-keys/{own['id']}", headers=auth(api_admin))
    assert r.status_code == 409 and r.json()["code"] == "danger_confirmation_required"
    r = run_danger(client, auth(api_admin), "api_key.revoke", str(own["id"]))
    assert r.status_code == 200, r.text
