"""P2-E7 续：登录 / 注册 / 用户管理改用业务错误码，前端初始化页识别已完成状态。"""
from __future__ import annotations

from pathlib import Path

from backend import errors
from backend.routers import auth as auth_router
from backend.routers import auth_admin as auth_admin_router
from backend.routers import users as users_router

ROOT = Path(__file__).resolve().parents[1]


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


def test_no_plain_http_exception_left():
    for mod in (auth_router, auth_admin_router, users_router):
        src = Path(mod.__file__).read_text(encoding="utf-8")
        assert "HTTPException(" not in src, mod.__name__
        assert "from ..errors import" in src, mod.__name__


def test_codes_catalogued():
    ids = list(errors.BUSINESS_CODES)
    assert len(ids) == len(set(ids)), "业务码重复"
    for code in (errors.SYSTEM_NOT_INITIALIZED, errors.ALREADY_INITIALIZED,
                 errors.AUTH_PROVIDER_UNSUPPORTED, errors.AUTH_PROVIDER_NOT_ENABLED,
                 errors.AUTH_PROVIDER_NOT_READY, errors.AUTH_PROVIDER_CONFIG_INCOMPLETE,
                 errors.OTP_CHANNEL_INVALID, errors.OTP_SEND_FAILED, errors.OTP_CODE_INVALID,
                 errors.OTP_TARGET_NOT_BOUND, errors.OTP_TEST_TARGET_REQUIRED,
                 errors.OTP_TEST_FAILED, errors.IDENTITY_ALREADY_BOUND, errors.USERNAME_TAKEN,
                 errors.PASSWORD_UNACCEPTABLE, errors.PASSWORD_INCORRECT, errors.CSRF_INVALID,
                 errors.USER_GROUP_NOT_FOUND, errors.ADMIN_ROLE_NOT_FOUND,
                 errors.DEPARTMENT_NOT_FOUND, errors.DEPARTMENT_CYCLE, errors.PERMISSION_INVALID,
                 errors.USER_ROLE_INVALID, errors.LAST_ADMIN_REQUIRED,
                 errors.ADMIN_ROLE_FOR_USER_DENIED, errors.SELF_OPERATION_DENIED,
                 errors.USER_GROUP_NAME_TAKEN, errors.ADMIN_ROLE_NAME_TAKEN,
                 errors.ADMIN_ROLE_NAME_REQUIRED, errors.ADMIN_ROLE_IN_USE,
                 errors.PERMISSION_REQUIRED, errors.DEFAULT_ROLE_INVALID):
        assert code in ids
        assert code in errors.CODE_LABELS
    rows = {x["code"]: x for x in errors.catalog()}
    assert rows[errors.CSRF_INVALID]["label"].startswith("CSRF")
    assert rows[errors.USERNAME_TAKEN]["label"] == "用户名已被占用"


def test_setup_and_login_codes(client, admin_token):
    r = client.post("/api/auth/setup", json={"username": "again", "password": "Another-pass-2026"})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.ALREADY_INITIALIZED

    r = client.post("/api/auth/login", json={"username": "no-such-user-e7c", "password": "whatever"})
    assert r.status_code == 401, r.text
    assert r.json()["code"] == errors.INVALID_CREDENTIALS

    r = client.post("/api/auth/password", headers=auth(admin_token),
                    json={"old_password": "wrong-pass", "new_password": "Pytest-pass-2026"})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.PASSWORD_INCORRECT


def test_auth_provider_and_otp_codes(client):
    r = client.get("/api/auth/oauth/weibo/start")
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.AUTH_PROVIDER_UNSUPPORTED

    r = client.post("/api/auth/otp/send", json={"channel": "sms", "target": "13800000000"})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.OTP_CHANNEL_INVALID

    r = client.post("/api/auth/otp/login",
                    json={"channel": "email", "target": "a@b.com", "code": "123456"})
    assert r.status_code == 501, r.text
    assert r.json()["code"] == errors.AUTH_PROVIDER_NOT_ENABLED


def test_auth_admin_codes(client, admin_token):
    r = client.put("/api/admin/auth-providers/weibo", headers=auth(admin_token), json={})
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.AUTH_PROVIDER_UNSUPPORTED

    r = client.post("/api/admin/auth-providers/qq/test", headers=auth(admin_token), json={})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.AUTH_PROVIDER_CONFIG_INCOMPLETE


def test_user_create_codes(client, admin_token):
    r = client.post("/api/users", headers=auth(admin_token),
                    json={"username": "admin", "password": "Pytest-pass-2026", "role": "user"})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.USERNAME_TAKEN

    r = client.post("/api/users", headers=auth(admin_token),
                    json={"username": "e7c-role", "password": "Pytest-pass-2026", "role": "root"})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.USER_ROLE_INVALID

    r = client.post("/api/users", headers=auth(admin_token),
                    json={"username": "e7c-weak", "password": "12345678", "role": "user"})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.PASSWORD_UNACCEPTABLE


def test_user_self_and_missing_codes(client, admin_token):
    me = client.get("/api/auth/me", headers=auth(admin_token)).json()["user"]
    r = client.patch(f"/api/users/{me['id']}", headers=auth(admin_token), json={"disabled": True})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.SELF_OPERATION_DENIED

    r = client.delete("/api/users/987654", headers=auth(admin_token))
    assert r.status_code == 409 and r.json()["code"] == "danger_confirmation_required"
    r = client.post("/api/danger/preview", headers=auth(admin_token), json={
        "operation": "admin.user.delete", "target_id": "987654", "payload": {}})
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.USER_NOT_FOUND


def test_group_and_role_codes(client, admin_token):
    g = client.post("/api/users/groups", headers=auth(admin_token),
                    json={"name": "E7C 测试组", "description": "临时"})
    assert g.status_code == 200, g.text
    gid = g.json()["id"]
    r = client.post("/api/users/groups", headers=auth(admin_token),
                    json={"name": "E7C 测试组", "description": "重名"})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.USER_GROUP_NAME_TAKEN
    r = client.delete(f"/api/users/groups/{gid}", headers=auth(admin_token))
    assert r.status_code == 409 and r.json()["code"] == "danger_confirmation_required"
    from tests.conftest import run_danger
    r = run_danger(client, auth(admin_token), "admin.group.delete", str(gid))
    assert r.status_code == 200, r.text
    r = client.delete(f"/api/users/groups/{gid}", headers=auth(admin_token))
    assert r.status_code == 409 and r.json()["code"] == "danger_confirmation_required"
    r = client.post("/api/danger/preview", headers=auth(admin_token), json={
        "operation": "admin.group.delete", "target_id": str(gid), "payload": {}})
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.USER_GROUP_NOT_FOUND

    role = client.post("/api/users/roles", headers=auth(admin_token),
                       json={"name": "E7C 测试角色", "permissions": ["overview"]})
    assert role.status_code == 200, role.text
    rid = role.json()["id"]
    r = client.post("/api/users/roles", headers=auth(admin_token),
                    json={"name": "E7C 测试角色", "permissions": ["overview"]})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.ADMIN_ROLE_NAME_TAKEN
    r = client.post("/api/users/roles", headers=auth(admin_token),
                    json={"name": "E7C 空权限", "permissions": []})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.PERMISSION_REQUIRED
    r = client.delete(f"/api/users/roles/{rid}", headers=auth(admin_token))
    assert r.status_code == 409 and r.json()["code"] == "danger_confirmation_required"
    r = run_danger(client, auth(admin_token), "admin.role.delete", str(rid))
    assert r.status_code == 200, r.text
    r = client.delete("/api/users/roles/987654", headers=auth(admin_token))
    assert r.status_code == 409 and r.json()["code"] == "danger_confirmation_required"
    r = client.post("/api/danger/preview", headers=auth(admin_token), json={
        "operation": "admin.role.delete", "target_id": "987654", "payload": {}})
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.ADMIN_ROLE_NOT_FOUND


def test_frontend_setup_uses_code():
    src = (ROOT / "backend" / "console" / "session.js").read_text(encoding="utf-8")
    assert 'err.code = (d && d.code) || ""' in src
    assert 'e.code === "already_initialized"' in src
    assert "location.reload()" in src
