"""统一 CSRF 门禁（IMP-01）正反向用例。

约束：
- Cookie 会话的 POST/PUT/PATCH/DELETE 必须带与 wb_csrf 匹配的 X-CSRF-Token；
- Bearer 令牌不依赖 Cookie，不受 CSRF 限制；
- 登录/初始化/注册入口在已有旧 Cookie 时仍可调用；
- /api/v1 别名与 /api 走同一门禁，不能用别名绕过。
"""
from __future__ import annotations

import uuid

from conftest import auth

ADMIN_PASSWORD = "Pytest-pass-2026"
CSRF_HEADER = "X-CSRF-Token"


def _login_cookie(client):
    r = client.post("/api/auth/login", json={
        "username": "admin", "password": ADMIN_PASSWORD,
    })
    assert r.status_code == 200, r.text
    csrf = client.cookies.get("wb_csrf")
    assert csrf, "登录后应下发 wb_csrf"
    return csrf


def _unique(title: str) -> str:
    return f"{title}-{uuid.uuid4().hex[:8]}"


def test_cookie_write_without_csrf_rejected_and_not_persisted(client, admin_token):
    try:
        csrf = _login_cookie(client)
        title = _unique("csrf-no-header")

        r = client.post("/api/chat/conversations", json={"title": title},
                        headers={CSRF_HEADER: ""})
        assert r.status_code == 403, r.text
        assert r.json()["code"] == "csrf_invalid"

        listed = client.get("/api/chat/conversations")
        assert listed.status_code == 200, listed.text
        items = listed.json()
        if isinstance(items, dict):
            items = items.get("items") or items.get("conversations") or []
        assert all(item.get("title") != title for item in items), "CSRF 失败时不应写入数据"

        ok = client.post("/api/chat/conversations", json={"title": title},
                         headers={CSRF_HEADER: csrf})
        assert ok.status_code == 200, ok.text
    finally:
        client.cookies.clear()


def test_cookie_write_wrong_csrf_header_rejected(client, admin_token):
    try:
        _login_cookie(client)
        r = client.post("/api/chat/conversations", json={"title": _unique("csrf-wrong")},
                        headers={CSRF_HEADER: "wrong-token"})
        assert r.status_code == 403, r.text
        assert r.json()["code"] == "csrf_invalid"
    finally:
        client.cookies.clear()


def test_cookie_patch_and_delete_require_csrf(client, admin_token):
    try:
        csrf = _login_cookie(client)
        created = client.post("/api/chat/conversations", json={"title": _unique("csrf-method")},
                              headers={CSRF_HEADER: csrf})
        assert created.status_code == 200, created.text
        cid = created.json()["id"]

        r = client.patch(f"/api/chat/conversations/{cid}", json={"title": "no-csrf"},
                         headers={CSRF_HEADER: ""})
        assert r.status_code == 403 and r.json()["code"] == "csrf_invalid"
        r = client.delete(f"/api/chat/conversations/{cid}", headers={CSRF_HEADER: ""})
        assert r.status_code == 403 and r.json()["code"] == "csrf_invalid"

        r = client.patch(f"/api/chat/conversations/{cid}", json={"title": "with-csrf"},
                         headers={CSRF_HEADER: csrf})
        assert r.status_code == 200, r.text
        # 浏览器会话删除危险对象必须走 ConfirmDanger 预览 + 确认执行
        blocked = client.delete(f"/api/chat/conversations/{cid}", headers={CSRF_HEADER: csrf})
        assert blocked.status_code == 409
        assert blocked.json()["code"] == "danger_confirmation_required"
        preview = client.post(
            "/api/danger/preview",
            json={"operation": "chat.conversation.delete", "target_id": str(cid)},
            headers={CSRF_HEADER: csrf})
        assert preview.status_code == 200, preview.text
        preview_body = preview.json()
        assert preview_body["operation"] == "chat.conversation.delete"
        executed = client.post(
            "/api/danger/execute",
            json={"preview_id": preview_body["preview_id"],
                  "idempotency_key": "csrf-test-idem-1", "confirm_text": "ack"},
            headers={CSRF_HEADER: csrf})
        assert executed.status_code == 200, executed.text
    finally:
        client.cookies.clear()


def test_bearer_write_does_not_require_csrf(client, admin_token):
    try:
        client.cookies.clear()
        r = client.post("/api/chat/conversations", json={"title": _unique("csrf-bearer")},
                        headers=auth(admin_token))
        assert r.status_code == 200, r.text
    finally:
        client.cookies.clear()


def test_login_entry_exempt_even_with_existing_cookie(client, admin_token):
    try:
        _login_cookie(client)
        # 带旧 Cookie、没有 CSRF 头重新登录也必须成功
        r = client.post("/api/auth/login", json={
            "username": "admin", "password": ADMIN_PASSWORD,
        }, headers={CSRF_HEADER: ""})
        assert r.status_code == 200, r.text
    finally:
        client.cookies.clear()


def test_api_v1_alias_also_requires_csrf(client, admin_token):
    try:
        csrf = _login_cookie(client)
        r = client.post("/api/v1/chat/conversations", json={"title": _unique("csrf-v1")},
                        headers={CSRF_HEADER: ""})
        assert r.status_code == 403, r.text
        assert r.json()["code"] == "csrf_invalid"
        r = client.post("/api/v1/chat/conversations", json={"title": _unique("csrf-v1-ok")},
                        headers={CSRF_HEADER: csrf})
        assert r.status_code == 200, r.text
    finally:
        client.cookies.clear()


def test_public_agent_endpoint_not_blocked_by_csrf(client, admin_token):
    try:
        _login_cookie(client)
        # 即使浏览器碰巧带会话 Cookie，公开代理端点也不应返回 CSRF 错误
        r = client.post("/api/cluster/agent/heartbeat", json={},
                        headers={CSRF_HEADER: ""})
        assert r.status_code != 403 or r.json().get("code") != "csrf_invalid"
    finally:
        client.cookies.clear()