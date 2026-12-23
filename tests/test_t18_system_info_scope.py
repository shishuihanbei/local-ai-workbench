"""T18 F-06：/api/system/info 的身份隔离（普通用户裁剪、管理员保留、结构不变）。"""
from __future__ import annotations

import uuid

import pytest

from tests.conftest import auth

INTERNAL_CONFIG_KEYS = (
    "models_dir", "llama_dir", "llama_bin",
    "upstream_base", "github_proxy",
    "system_prompt", "org_contact_name", "org_contact_email",
)
PASSWORD = "T18-pass-2026"


def _mk_role(client, token, name, permissions):
    r = client.post("/api/users/roles", headers=auth(token), json={"name": name, "permissions": permissions})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _mk_user(client, token, username, role="user", admin_role_id=None):
    body = {"username": username, "password": PASSWORD, "role": role}
    if admin_role_id is not None:
        body["admin_role_id"] = admin_role_id
    r = client.post("/api/users", headers=auth(token), json=body)
    assert r.status_code == 200, r.text
    login = client.post("/api/auth/login", json={"username": username, "password": PASSWORD})
    assert login.status_code == 200, login.text
    token_out = login.json()["access_token"]
    client.cookies.clear()
    return token_out


@pytest.fixture(scope="module")
def identities(client, admin_token):
    tag = uuid.uuid4().hex[:8]
    normal = _mk_user(client, admin_token, f"t18-normal-{tag}")
    role_id = _mk_role(client, admin_token, f"t18-deploy-{tag}", ["deploy"])
    deploy_admin = _mk_user(client, admin_token, f"t18-deploy-admin-{tag}", "admin", role_id)
    return {"normal": normal, "deploy_admin": deploy_admin, "tag": tag}


def _info(client, token=None):
    headers = auth(token) if token else {}
    r = client.get("/api/system/info", headers=headers)
    return r, (r.json() if r.status_code == 200 else {})


def test_anonymous_still_unauthorized(client):
    client.cookies.clear()  # 全量套件里 client 可能带上了别的用例登录的 cookie
    r = client.get("/api/system/info")
    assert r.status_code == 401


def test_normal_user_gets_same_keys_but_no_internal_detail(client, admin_token, identities):
    r_user, user_body = _info(client, identities["normal"])
    r_admin, admin_body = _info(client, admin_token)
    assert r_user.status_code == 200 and r_admin.status_code == 200

    # 结构兼容：顶层、app、config、tunnel 的键集合完全一致
    assert set(user_body) == set(admin_body)
    assert set(user_body["app"]) == set(admin_body["app"])
    assert set(user_body["config"]) == set(admin_body["config"])
    assert set(user_body["tunnel"]) == set(admin_body["tunnel"])

    # 内部细节被裁掉
    assert user_body["app"]["data_dir"] == ""
    assert user_body["app"]["ips"] == []
    for key in INTERNAL_CONFIG_KEYS:
        assert user_body["config"][key] == "", key
    assert user_body["tunnel"]["target"] == ""

    # 管理员仍是真实值（非空），说明能力没有退化
    assert admin_body["app"]["data_dir"]
    assert admin_body["config"]["models_dir"]
    assert admin_body["config"]["llama_dir"]


def test_normal_user_values_keep_types(client, admin_token, identities):
    _, user_body = _info(client, identities["normal"])
    _, admin_body = _info(client, admin_token)
    for key, value in user_body["app"].items():
        assert type(value) is type(admin_body["app"][key]), key
    for key, value in user_body["config"].items():
        assert type(value) is type(admin_body["config"][key]), key
    for key, value in user_body["tunnel"].items():
        assert type(value) is type(admin_body["tunnel"][key]), key


def test_normal_user_still_sees_public_fields(client, identities):
    _, body = _info(client, identities["normal"])
    assert body["app"]["version"]
    assert body["app"]["platform"]
    assert isinstance(body["host"]["mem_total"], int)
    assert "running" in body["model"]
    assert "config" in body


def test_secrets_stay_masked_for_normal_user(client, admin_token, identities):
    r = client.put("/api/system/settings", headers=auth(admin_token),
                   json={"upstream_key": "t18-upstream-secret", "tunnel_token": "t18-tunnel-secret"})
    assert r.status_code == 200, r.text
    resp, body = _info(client, identities["normal"])
    assert body["config"]["upstream_key"] == "****"
    assert body["config"]["tunnel_token"] == "****"
    assert body["config"]["upstream_key_set"] is True
    assert "t18-upstream-secret" not in resp.text
    assert "t18-tunnel-secret" not in resp.text


def test_normal_user_has_no_settings_access(client, identities):
    r = client.get("/api/system/settings", headers=auth(identities["normal"]))
    assert r.status_code == 403


def test_admin_without_valid_role_is_treated_as_normal(client, admin_token, monkeypatch):
    """管理员角色解析失败（未绑定/已删除）时按普通用户裁剪，不放宽可见范围。"""
    from backend.routers import system as system_mod
    from backend.security import AdminRoleContext

    async def fake_ctx(user):
        return AdminRoleContext(error="role_missing")

    monkeypatch.setattr(system_mod, "resolve_admin_role_context", fake_ctx)
    r, body = _info(client, admin_token)
    assert r.status_code == 200
    assert body["app"]["data_dir"] == ""
    assert body["config"]["models_dir"] == ""
    assert body["config"]["llama_dir"] == ""


def test_restricted_view_helper_is_idempotent():
    from backend.routers.system import _restrict_system_info

    payload = {
        "app": {"version": "1", "data_dir": "D:/x", "ips": ["10.0.0.2 (eth0)"]},
        "host": {"mem_total": 1},
        "model": {"running": False},
        "tunnel": {"target": "http://10.0.0.9:9100", "frontend_url": ""},
        "config": {key: "value" for key in INTERNAL_CONFIG_KEYS} | {"kb_enabled": True},
    }
    once = _restrict_system_info(dict(payload, app=dict(payload["app"]),
                                      config=dict(payload["config"]), tunnel=dict(payload["tunnel"])))
    twice = _restrict_system_info(once)
    assert once == twice
    assert once["app"]["data_dir"] == "" and once["app"]["ips"] == []
    assert once["config"]["kb_enabled"] is True
    assert once["host"] == {"mem_total": 1}
