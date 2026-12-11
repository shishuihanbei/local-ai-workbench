"""Phase 0：系统设置密钥脱敏与字段级授权回归测试。"""
from __future__ import annotations

import pytest

from backend.config import load_config
from tests.conftest import auth

UPSTREAM_SECRET = "sk-phase0-upstream-secret-9f3c"
TUNNEL_SECRET = "tk-phase0-tunnel-secret-4a7d"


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
def roles(client, admin_token):
    return {
        "overview": _create_admin(client, admin_token, "phase0-set-overview", ["overview"]),
        "providers": _create_admin(client, admin_token, "phase0-set-providers", ["providers"]),
        "network": _create_admin(client, admin_token, "phase0-set-network", ["network"]),
        "users": _create_admin(client, admin_token, "phase0-set-users", ["users"]),
        "agents": _create_admin(client, admin_token, "phase0-set-agents", ["agents"]),
        "front": _create_admin(client, admin_token, "phase0-set-front", ["front"]),
    }


def test_get_settings_never_returns_plaintext(client, admin_token, roles):
    r = client.put("/api/system/settings", headers=auth(admin_token), json={
        "upstream_key": UPSTREAM_SECRET, "tunnel_token": TUNNEL_SECRET,
    })
    assert r.status_code == 200, r.text

    for token in (admin_token, roles["overview"], roles["providers"], roles["network"]):
        r = client.get("/api/system/settings", headers=auth(token))
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["upstream_key"] == "****"
        assert body["tunnel_token"] == "****"
        assert body["upstream_key_set"] is True
        assert body["tunnel_token_set"] is True
        assert UPSTREAM_SECRET not in r.text
        assert TUNNEL_SECRET not in r.text


def test_system_info_masks_secrets_for_any_logged_in_user(client, admin_token, roles):
    front = "http://phase0-front:phase0-front-pass@front.example/"
    r = client.put("/api/system/settings", headers=auth(admin_token), json={
        "upstream_key": UPSTREAM_SECRET, "tunnel_token": TUNNEL_SECRET,
        "frontend_url": front,
    })
    assert r.status_code == 200, r.text
    r = client.post("/api/users", headers=auth(admin_token), json={
        "username": "phase0-info-user", "password": "Phase0-pass-2026", "role": "user",
    })
    assert r.status_code == 200, r.text
    login = client.post("/api/auth/login", json={
        "username": "phase0-info-user", "password": "Phase0-pass-2026"})
    assert login.status_code == 200, login.text
    token = login.json()["access_token"]
    client.cookies.clear()

    r = client.get("/api/system/info", headers=auth(token))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["config"]["upstream_key"] == "****"
    assert body["config"]["tunnel_token"] == "****"
    assert body["config"]["upstream_key_set"] is True
    assert body["config"]["tunnel_token_set"] is True
    assert body["config"]["frontend_url"] == "http://***@front.example/"
    assert body["tunnel"]["frontend_url"] == "http://***@front.example/"
    assert UPSTREAM_SECRET not in r.text
    assert TUNNEL_SECRET not in r.text
    assert "phase0-front-pass" not in r.text


def test_settings_redact_url_credentials_and_do_not_save_placeholder(client, admin_token):
    proxy = "https://phase0-user:phase0-pass@proxy.example/"
    r = client.put("/api/system/settings", headers=auth(admin_token), json={"github_proxy": proxy})
    assert r.status_code == 200, r.text
    r = client.get("/api/system/settings", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    assert "phase0-pass" not in r.text
    assert "***@proxy.example" in r.json()["github_proxy"]
    # 前端把脱敏占位符回传时不能覆盖真实地址
    r = client.put("/api/system/settings", headers=auth(admin_token),
                   json={"github_proxy": r.json()["github_proxy"]})
    assert r.status_code == 200, r.text
    assert load_config()["github_proxy"] == proxy
    client.put("/api/system/settings", headers=auth(admin_token), json={"github_proxy": "auto"})


def test_settings_redact_scheme_less_url_credentials(client, admin_token):
    proxy = "phase0-user-noscheme:phase0-pass-noscheme@proxy.example"
    r = client.put("/api/system/settings", headers=auth(admin_token), json={"github_proxy": proxy})
    assert r.status_code == 200, r.text
    r = client.get("/api/system/settings", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    assert "phase0-pass-noscheme" not in r.text
    assert r.json()["github_proxy"] == "***@proxy.example"
    # 回传占位符仍然不能覆盖真实值
    r = client.put("/api/system/settings", headers=auth(admin_token),
                   json={"github_proxy": "***@proxy.example"})
    assert r.status_code == 200, r.text
    assert load_config()["github_proxy"] == proxy
    client.put("/api/system/settings", headers=auth(admin_token), json={"github_proxy": "auto"})


def test_settings_redact_password_with_unescaped_at(client, admin_token):
    """口令里没转义的 @ 不能让后半段跟着主机名一起露出来。"""
    proxy = "phase0-user:pa@ss@proxy.example"
    r = client.put("/api/system/settings", headers=auth(admin_token), json={"github_proxy": proxy})
    assert r.status_code == 200, r.text
    r = client.get("/api/system/settings", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    assert "pa@ss" not in r.text
    assert "ss@proxy" not in r.text
    assert r.json()["github_proxy"] == "***@proxy.example"
    r = client.put("/api/system/settings", headers=auth(admin_token),
                   json={"github_proxy": "***@proxy.example"})
    assert r.status_code == 200, r.text
    assert load_config()["github_proxy"] == proxy
    client.put("/api/system/settings", headers=auth(admin_token), json={"github_proxy": "auto"})


def test_every_setting_has_explicit_write_permission():
    """新增设置必须显式登记权限，不能落到默认模块上。"""
    from backend.routers.system import SETTING_KEYS, SETTING_PERMISSIONS

    assert set(SETTING_KEYS) == set(SETTING_PERMISSIONS)


def test_sensitive_put_requires_owning_module(client, roles):
    r = client.put("/api/system/settings", headers=auth(roles["overview"]),
                   json={"upstream_key": "sk-overview-denied"})
    assert r.status_code == 403, r.text
    r = client.put("/api/system/settings", headers=auth(roles["overview"]),
                   json={"tunnel_token": "tk-overview-denied"})
    assert r.status_code == 403, r.text
    r = client.put("/api/system/settings", headers=auth(roles["providers"]),
                   json={"tunnel_token": "tk-providers-denied"})
    assert r.status_code == 403, r.text
    r = client.put("/api/system/settings", headers=auth(roles["network"]),
                   json={"upstream_key": "sk-network-denied"})
    assert r.status_code == 403, r.text


def test_masked_or_empty_secret_is_not_saved(client, roles):
    put = lambda token, payload: client.put(  # noqa: E731
        "/api/system/settings", headers=auth(token), json=payload)
    assert put(roles["providers"], {"upstream_key": "****"}).status_code == 200
    assert put(roles["providers"], {"upstream_key": "• • •"}).status_code == 200
    assert put(roles["providers"], {"upstream_key": ""}).status_code == 200
    assert put(roles["network"], {"tunnel_token": "****"}).status_code == 200
    cfg = load_config()
    assert cfg["upstream_key"] == UPSTREAM_SECRET
    assert cfg["tunnel_token"] == TUNNEL_SECRET


def test_ordinary_settings_still_work_and_do_not_clear_secrets(client, roles):
    r = client.put("/api/system/settings", headers=auth(roles["front"]),
                   json={"frontend_url": "http://127.0.0.1:8899/"})
    assert r.status_code == 200, r.text
    assert r.json()["changed"] == ["frontend_url"]
    r = client.put("/api/system/settings", headers=auth(roles["users"]),
                   json={"allow_register": True})
    assert r.status_code == 200, r.text
    assert r.json()["changed"] == ["allow_register"]
    r = client.put("/api/system/settings", headers=auth(roles["agents"]),
                   json={"code_sandbox_enabled": False})
    assert r.status_code == 200, r.text
    assert r.json()["changed"] == ["code_sandbox_enabled"]

    cfg = load_config()
    assert cfg["upstream_key"] == UPSTREAM_SECRET
    assert cfg["tunnel_token"] == TUNNEL_SECRET


def test_atomic_denial_does_not_write_other_fields(client, roles):
    before = load_config().get("allow_register")
    r = client.put("/api/system/settings", headers=auth(roles["users"]),
                   json={"allow_register": not before, "upstream_key": "sk-should-not-write"})
    assert r.status_code == 403, r.text
    assert load_config().get("allow_register") == before


def test_secret_never_in_audit(client, admin_token):
    r = client.put("/api/system/settings", headers=auth(admin_token),
                   json={"upstream_key": "sk-phase0-audit-secret-123"})
    assert r.status_code == 200, r.text
    audit = client.get("/api/admin/audit", headers=auth(admin_token))
    assert audit.status_code == 200, audit.text
    assert "sk-phase0-audit-secret-123" not in audit.text


def test_non_admin_cannot_read_settings(client):
    r = client.get("/api/system/settings")
    assert r.status_code in (401, 403), r.text
