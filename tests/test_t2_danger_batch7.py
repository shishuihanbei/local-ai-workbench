"""T2 Batch7：chat.messages.clear 用户端闭环专项测试与 Final 验收补强。"""
from __future__ import annotations

import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from backend import db as dbmod
from backend.services import danger as danger_service


def H(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


def _pv(client, h, op, target="", payload=None):
    return client.post("/api/danger/preview", headers=h, json={
        "operation": op, "target_id": str(target), "payload": payload or {}})


def _ex(client, h, preview_id, phrase, key=None):
    return client.post("/api/danger/execute", headers=h, json={
        "preview_id": preview_id,
        "idempotency_key": key or ("b7-" + uuid.uuid4().hex),
        "confirm_text": phrase,
    })


def _user(client, admin_token, prefix="b7"):
    name = f"{prefix}-{uuid.uuid4().hex[:8]}"
    r = client.post("/api/users", headers=H(admin_token), json={
        "username": name, "password": "T2batch7-pass-2026", "role": "user"})
    assert r.status_code == 200, r.text
    r = client.post("/api/auth/login", json={
        "username": name, "password": "T2batch7-pass-2026"})
    assert r.status_code == 200, r.text
    client.cookies.clear()
    return r.json()["access_token"], int(r.json()["user"]["id"]), name


def _conv(client, h, title, n_messages=2):
    r = client.post("/api/chat/conversations", headers=h, json={"title": title})
    assert r.status_code == 200, r.text
    cid = int(r.json()["id"])
    now = time.time()
    import asyncio
    for i in range(n_messages):
        asyncio.run(dbmod.execute(
            "INSERT INTO messages(conversation_id,role,content,created_at) VALUES(?,?,?,?)",
            (cid, "user" if i % 2 == 0 else "assistant", f"msg-{i}-{title}", now + i)))
    return cid


def _msg_count(cid: int) -> int:
    import asyncio
    row = asyncio.run(dbmod.fetch_one(
        "SELECT COUNT(*) c FROM messages WHERE conversation_id=?", (cid,)))
    return int((row or {}).get("c") or 0)


def _audit_rows(action: str, like: str | None = None):
    import asyncio
    if like is not None:
        return asyncio.run(dbmod.fetch_all(
            "SELECT action,target,detail FROM audit_logs WHERE action=? AND detail LIKE ? ORDER BY id DESC",
            (action, f"%{like}%")) )
    return asyncio.run(dbmod.fetch_all(
        "SELECT action,target,detail FROM audit_logs WHERE action=? ORDER BY id DESC", (action,)))


def test_chat_messages_clear_preview_phrase_cancel_replay_and_audit(client, admin_token):
    """用户主动清空：预览信息完整、错短语拒绝、取消无副作用、执行成功、幂等重放、结果可查、审计完整。"""
    tok, uid, _ = _user(client, admin_token)
    h = H(tok)
    title = "清空闭环-" + uuid.uuid4().hex[:6]
    cid = _conv(client, h, title, 2)
    other = _conv(client, h, "保留会话-" + uuid.uuid4().hex[:6], 1)

    # 旧接口 Bearer 直调必须拒绝，且不能删除任何消息
    legacy = client.post(f"/api/chat/conversations/{cid}/clear", headers=h)
    assert legacy.status_code == 409, legacy.text
    assert legacy.json()["code"] == "danger_confirmation_required"
    assert _msg_count(cid) == 2
    missing = _pv(client, h, "chat.messages.clear", 987654321)
    assert missing.status_code == 404 and missing.json()["code"] == "conversation_not_found"

    pv = _pv(client, h, "chat.messages.clear", cid)
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["operation"] == "chat.messages.clear"
    assert p["title"] == "清空会话消息"
    assert title in p["object_name"] and f"会话 #{cid}" in p["object_name"]
    assert p["impact_count"] == 2
    assert any(title in x and "全部 2 条消息" in x for x in p["impact_scope"])
    assert any("无法恢复" in x for x in p["impact_scope"])
    assert p["confirm_mode"] == "phrase"
    assert p["confirm_phrase"] == "清空会话消息"
    assert p["irreversible_consequence"]
    assert p["object_version"] and p["preview_id"]
    assert _msg_count(cid) == 2  # 预览无写入

    # 错误短语：拒绝且不删除
    bad = _ex(client, h, p["preview_id"], "清空会话")
    assert bad.status_code == 400, bad.text
    assert bad.json()["code"] == "danger_confirm_mismatch"
    assert _msg_count(cid) == 2

    # 取消：记录 cancelled，后续执行失败且无副作用
    pv_cancel = _pv(client, h, "chat.messages.clear", cid).json()
    cc = client.post("/api/danger/cancel", headers=h, json={"preview_id": pv_cancel["preview_id"]})
    assert cc.status_code == 200 and cc.json()["status"] == "cancelled"
    cancelled_exec = _ex(client, h, pv_cancel["preview_id"], "清空会话消息")
    assert cancelled_exec.status_code == 409
    assert cancelled_exec.json()["code"] == "danger_preview_stale"
    assert _msg_count(cid) == 2

    # 重新预览并正确执行；只影响当前会话
    pv2 = _pv(client, h, "chat.messages.clear", cid).json()
    key = "clear-idem-" + uuid.uuid4().hex
    ok = _ex(client, h, pv2["preview_id"], "清空会话消息", key=key)
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["replayed"] is False
    assert body["deleted_count"] == 2
    assert _msg_count(cid) == 0
    assert _msg_count(other) == 1
    # 会话本身保留在对话列表
    convs = client.get("/api/chat/conversations", headers=h).json()["items"]
    assert any(int(c["id"]) == cid for c in convs)

    # 结果查询可查
    res = client.get(f"/api/danger/result/{pv2['preview_id']}", headers=h)
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "succeeded"
    assert res.json()["result"]["deleted_count"] == 2

    # 幂等重放返回既有结果、不再产生第二次副作用
    replay = _ex(client, h, pv2["preview_id"], "清空会话消息", key=key)
    assert replay.status_code == 200, replay.text
    assert replay.json()["replayed"] is True
    assert replay.json()["deleted_count"] == 2
    # 已成功预览换幂等键再次执行必须拒绝
    again = _ex(client, h, pv2["preview_id"], "清空会话消息", key="other-" + uuid.uuid4().hex)
    assert again.status_code == 409
    assert again.json()["code"] == "danger_already_executed"
    assert _msg_count(cid) == 0

    logs = client.get("/api/admin/audit", headers=H(admin_token),
                      params={"action": "chat.messages.clear"}).json()
    assert any(r.get("target") == str(cid) for r in logs["items"])
    danger_logs = _audit_rows("danger.execute", pv2["preview_id"])
    assert len(danger_logs) == 1
    actions = {r["action"] for r in _audit_rows("danger.preview", pv2["preview_id"])}
    assert actions == {"danger.preview"}
    assert _audit_rows("danger.confirm", pv2["preview_id"])
    assert _audit_rows("danger.cancel", pv_cancel["preview_id"])
    assert _audit_rows("danger.confirm_rejected", p["preview_id"])
    assert _audit_rows("danger.duplicate_submit", pv2["preview_id"])


def test_chat_messages_clear_version_conflict_and_expired_preview(client, admin_token, monkeypatch):
    """预览后会话新增消息 -> 版本冲突；过期预览 -> danger_preview_expired；两种情况都不删消息。"""
    tok, _, _ = _user(client, admin_token)
    h = H(tok)
    cid = _conv(client, h, "版本冲突-" + uuid.uuid4().hex[:6], 1)
    pv = _pv(client, h, "chat.messages.clear", cid).json()

    import asyncio
    asyncio.run(dbmod.execute(
        "INSERT INTO messages(conversation_id,role,content,created_at) VALUES(?,?,?,?)",
        (cid, "assistant", "新增消息", time.time() + 5)))
    stale = _ex(client, h, pv["preview_id"], "清空会话消息")
    assert stale.status_code == 409, stale.text
    assert stale.json()["code"] == "danger_version_conflict"
    assert _msg_count(cid) == 2
    assert _audit_rows("danger.version_conflict", pv["preview_id"])

    monkeypatch.setattr(danger_service, "PREVIEW_TTL", -1)
    pv_exp = _pv(client, h, "chat.messages.clear", cid).json()
    expired = _ex(client, h, pv_exp["preview_id"], "清空会话消息")
    assert expired.status_code == 409, expired.text
    assert expired.json()["code"] == "danger_preview_expired"
    assert _msg_count(cid) == 2


def test_chat_messages_clear_ownership_cookie_bearer_boundary(client, admin_token):
    """跨用户拒绝；预览凭证绑定用户；Cookie 无 CSRF 拒绝、带 CSRF 完整可执行；Bearer 普通接口仍可用。"""
    tok_a, uid_a, _ = _user(client, admin_token, "b7a")
    tok_b, uid_b, _ = _user(client, admin_token, "b7b")
    ha, hb = H(tok_a), H(tok_b)
    ca = _conv(client, ha, "A会话-" + uuid.uuid4().hex[:6], 2)
    # 管理员预览也不算会话所有者
    assert _pv(client, H(admin_token), "chat.messages.clear", ca).status_code == 404
    # B 不能预览、不能执行自己伪造预览去清 A，也不能执行 A 的预览
    assert _pv(client, hb, "chat.messages.clear", ca).status_code == 404
    pv_a = _pv(client, ha, "chat.messages.clear", ca).json()
    assert _ex(client, hb, pv_a["preview_id"], "清空会话消息").status_code == 404
    assert _msg_count(ca) == 2

    # Cookie + CSRF 流程（使用 admin 的 Cookie 登录后验证 CSRF 门禁与完整执行）
    client.cookies.clear()
    login = client.post("/api/auth/login", json={"username": "admin", "password": "Pytest-pass-2026"})
    assert login.status_code == 200, login.text
    csrf = client.cookies.get("wb_csrf")
    assert csrf
    h_admin = H(admin_token)
    c_admin = _conv(client, h_admin, "Cookie清空-" + uuid.uuid4().hex[:6], 1)
    try:
        no_csrf = client.post(f"/api/chat/conversations/{c_admin}/clear")
        assert no_csrf.status_code == 403 and no_csrf.json()["code"] == "csrf_invalid"
        with_csrf = {"X-CSRF-Token": csrf}
        old = client.post(f"/api/chat/conversations/{c_admin}/clear", headers=with_csrf)
        assert old.status_code == 409 and old.json()["code"] == "danger_confirmation_required"
        pv = client.post("/api/danger/preview", headers=with_csrf, json={
            "operation": "chat.messages.clear", "target_id": str(c_admin), "payload": {}})
        assert pv.status_code == 200, pv.text
        body = pv.json()
        ex = client.post("/api/danger/execute", headers=with_csrf, json={
            "preview_id": body["preview_id"],
            "idempotency_key": "cookie-clear-" + uuid.uuid4().hex,
            "confirm_text": body["confirm_phrase"]})
        assert ex.status_code == 200, ex.text
        assert _msg_count(c_admin) == 0
    finally:
        client.cookies.clear()
    # 普通非危险 Bearer 调用保持兼容
    assert client.get("/api/chat/conversations", headers=hb).status_code == 200
    assert client.post("/api/chat/conversations", headers=hb,
                       json={"title": "普通Bearer"}).status_code == 200


def test_chat_messages_clear_concurrent_single_side_effect(client, admin_token):
    """同一预览同一幂等键并发执行：只产生一次删除和一条 danger.execute 审计。"""
    tok, _, _ = _user(client, admin_token, "b7c")
    h = H(tok)
    cid = _conv(client, h, "并发清空-" + uuid.uuid4().hex[:6], 3)
    pv = _pv(client, h, "chat.messages.clear", cid).json()
    key = "clear-concurrent-" + uuid.uuid4().hex

    def fire():
        return _ex(client, h, pv["preview_id"], pv["confirm_phrase"], key=key)

    with ThreadPoolExecutor(max_workers=3) as pool:
        rs = list(pool.map(lambda _: fire(), range(3)))
    codes = sorted(r.status_code for r in rs)
    assert 200 in codes, [r.text for r in rs]
    assert all(c in (200, 409) for c in codes), codes
    assert _msg_count(cid) == 0
    assert len(_audit_rows("danger.execute", pv["preview_id"])) == 1
    assert len([r for r in _audit_rows("chat.messages.clear") if r["target"] == str(cid)]) == 1


def test_admin_session_revoke_confirm_rank_old_route_and_audit(client, admin_token):
    """Batch7 扫描补齐：管理员强制下线会话必须走 ConfirmDanger，校验管理员等级、旧路由与审计。"""
    import asyncio
    tok, uid, _ = _user(client, admin_token, "b7s")
    h = H(tok)
    sid = int(asyncio.run(dbmod.fetch_one(
        "SELECT id FROM sessions WHERE user_id=? ORDER BY id DESC LIMIT 1", (uid,)))["id"])
    # 旧接口：普通用户 403，管理员 Bearer 直调 409
    assert client.delete(f"/api/users/sessions/{sid}", headers=h).status_code == 403
    old = client.delete(f"/api/users/sessions/{sid}", headers=H(admin_token))
    assert old.status_code == 409 and old.json()["code"] == "danger_confirmation_required"
    # 普通用户不能预览
    assert _pv(client, h, "admin.session.revoke", sid).status_code == 403
    # 管理员预览：ack 模式、说明下线范围，错误确认被拒
    pv = _pv(client, H(admin_token), "admin.session.revoke", sid)
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_mode"] == "ack" and p["impact_count"] == 1
    assert f"会话 #{sid}" in p["object_name"]
    assert any("登录令牌立即失效" in x for x in p["impact_scope"])
    bad = _ex(client, H(admin_token), p["preview_id"], "no")
    assert bad.status_code == 400 and bad.json()["code"] == "danger_confirmation_required"
    # 取消后再预览并执行
    client.post("/api/danger/cancel", headers=H(admin_token), json={"preview_id": p["preview_id"]})
    p2 = _pv(client, H(admin_token), "admin.session.revoke", sid).json()
    key = "sess-" + uuid.uuid4().hex
    ok = _ex(client, H(admin_token), p2["preview_id"], "ack", key=key)
    assert ok.status_code == 200, ok.text
    assert ok.json()["revoked"] == "session"
    # 会话立即失效
    assert client.get("/api/chat/conversations", headers=h).status_code == 401
    replay = _ex(client, H(admin_token), p2["preview_id"], "ack", key=key)
    assert replay.status_code == 200 and replay.json()["replayed"] is True
    logs = client.get("/api/admin/audit", headers=H(admin_token),
                      params={"action": "session.revoke"}).json()["items"]
    assert any(r.get("target") == str(sid) for r in logs)
    missing = _pv(client, H(admin_token), "admin.session.revoke", 987654321)
    assert missing.status_code == 404 and missing.json()["code"] == "user_not_found"

    # 预览后会话记录发生变化 -> version conflict，且不会撤销
    tok_v, uid_v, _ = _user(client, admin_token, "b7v")
    sid_v = int(asyncio.run(dbmod.fetch_one(
        "SELECT id FROM sessions WHERE user_id=? ORDER BY id DESC LIMIT 1", (uid_v,)))["id"])
    pv_v = _pv(client, H(admin_token), "admin.session.revoke", sid_v).json()
    asyncio.run(dbmod.execute("UPDATE sessions SET ip=? WHERE id=?", ("10.9.8.7", sid_v)))
    stale = _ex(client, H(admin_token), pv_v["preview_id"], "ack")
    assert stale.status_code == 409 and stale.json()["code"] == "danger_version_conflict"
    assert asyncio.run(dbmod.fetch_one("SELECT revoked FROM sessions WHERE id=?", (sid_v,)))["revoked"] == 0
    assert client.get("/api/chat/conversations", headers=H(tok_v)).status_code == 200

    # 普通管理员（仅有 users 权限）不能强制下线系统超级管理员会话
    role = client.post("/api/users/roles", headers=H(admin_token), json={
        "name": "b7-users-role-" + uuid.uuid4().hex[:6], "permissions": ["users"]})
    assert role.status_code == 200, role.text
    rid = int(role.json()["id"])
    subname = "b7sub-" + uuid.uuid4().hex[:6]
    r = client.post("/api/users", headers=H(admin_token), json={
        "username": subname, "password": "T2batch7-pass-2026", "role": "admin",
        "admin_role_id": rid})
    assert r.status_code == 200, r.text
    login = client.post("/api/auth/login", json={"username": subname, "password": "T2batch7-pass-2026"})
    assert login.status_code == 200, login.text
    sub_token = login.json()["access_token"]
    client.cookies.clear()
    super_sid = int(asyncio.run(dbmod.fetch_one(
        "SELECT id FROM sessions WHERE user_id=(SELECT id FROM users WHERE username='admin') "
        "ORDER BY id DESC LIMIT 1"))["id"])
    denied = _pv(client, H(sub_token), "admin.session.revoke", super_sid)
    assert denied.status_code == 403, denied.text
    assert denied.json()["code"] == "super_admin_account_protected"


def test_chat_messages_clear_service_failure_keeps_messages_and_allows_retry(client, admin_token, monkeypatch):
    """执行阶段事务失败：消息保持原样、记 danger.execute_failed，重新预览后可以成功重试。"""
    tok, _, _ = _user(client, admin_token, "b7f")
    h = H(tok)
    cid = _conv(client, h, "失败回滚-" + uuid.uuid4().hex[:6], 2)
    pv = _pv(client, h, "chat.messages.clear", cid).json()
    original = danger_service.write_transaction
    calls = {"n": 0}

    def boom_second():
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("injected transaction failure")
        return original()

    monkeypatch.setattr(danger_service, "write_transaction", boom_second)
    failed = _ex(client, h, pv["preview_id"], "清空会话消息")
    assert failed.status_code == 500, failed.text
    assert _msg_count(cid) == 2
    monkeypatch.setattr(danger_service, "write_transaction", original)
    assert len(_audit_rows("danger.execute_failed", pv["preview_id"])) == 1

    pv2 = _pv(client, h, "chat.messages.clear", cid).json()
    ok = _ex(client, h, pv2["preview_id"], "清空会话消息")
    assert ok.status_code == 200, ok.text
    assert ok.json()["deleted_count"] == 2
    assert _msg_count(cid) == 0