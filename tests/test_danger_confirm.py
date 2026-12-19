"""T2 / UI-CONFIRM-DANGER: 危险操作预览、二次校验、幂等与审计测试。"""
from __future__ import annotations

import asyncio
import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from backend import db as dbmod
from backend.services import backup, danger as danger_service


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


def _uid(prefix: str = "t") -> str:
    return f"{prefix}{uuid.uuid4().hex[:8]}"


def _make_user(client, admin_token: str, name: str) -> tuple[str, int]:
    r = client.post("/api/users", headers=auth(admin_token), json={
        "username": name, "password": "Pytest-pass-2026", "role": "user"})
    assert r.status_code == 200, r.text
    r = client.post("/api/auth/login", json={
        "username": name, "password": "Pytest-pass-2026"})
    assert r.status_code == 200, r.text
    tok = r.json()["access_token"]
    me = client.get("/api/auth/me", headers=auth(tok)).json()
    return tok, int(me["user"]["id"])


def _preview(client, headers, operation: str, target_id: str = "", payload=None):
    return client.post("/api/danger/preview", headers=headers, json={
        "operation": operation, "target_id": str(target_id), "payload": payload or {}})


def _execute(client, headers, preview_id: str, idem: str | None = None, confirm: str = "ack"):
    return client.post("/api/danger/execute", headers=headers, json={
        "preview_id": preview_id,
        "idempotency_key": idem or ("idem-" + uuid.uuid4().hex),
        "confirm_text": confirm,
    })


def _make_template(client, headers, name: str) -> int:
    r = client.post("/api/workbench/templates", headers=headers, json={
        "name": name, "icon": "🧩", "description": "danger test",
        "quick": [{"label": "开始", "text": "hi", "format": ""}],
    })
    assert r.status_code == 200, r.text
    return int(r.json()["id"])


def _make_conversation(client, headers, title: str) -> int:
    r = client.post("/api/chat/conversations", headers=headers, json={"title": title})
    assert r.status_code == 200, r.text
    return int(r.json()["id"])


def _audit_rows(action: str) -> list[dict]:
    return asyncio.run(dbmod.fetch_all(
        "SELECT action,target,detail,status,username FROM audit_logs WHERE action=? ORDER BY id DESC",
        (action,)))


def test_preview_requires_auth(client):
    r = client.post("/api/danger/preview", json={
        "operation": "chat.conversation.delete", "target_id": "1"})
    # 未登录写请求在 CSRF 门禁或路由鉴权层被拒绝均可；两条路径都不得泄露数据
    assert r.status_code in (401, 403), r.text
    if r.status_code == 403:
        assert r.json().get("code") == "csrf_invalid", r.text


def test_unknown_operation_rejected_and_audited(client, admin_token):
    r = _preview(client, auth(admin_token), "not.exists")
    assert r.status_code == 400, r.text
    assert r.json()["code"] == "danger_unknown_operation"
    rows = _audit_rows("danger.preview_rejected")
    assert any("not.exists" in str(x.get("detail") or "") for x in rows)


def test_template_preview_does_not_write_and_requires_phrase(client, admin_token):
    h = auth(admin_token)
    name = _uid("模板")
    tid = _make_template(client, h, name)
    try:
        pv = _preview(client, h, "workbench.template.delete", str(tid))
        assert pv.status_code == 200, pv.text
        body = pv.json()
        assert body["operation"] == "workbench.template.delete"
        assert body["risk"] == "high"
        assert body["confirm_mode"] == "phrase"
        assert body["confirm_phrase"] == "删除工作台"
        assert body["object_name"] == name
        assert body["impact_count"] == 1
        assert body["impact_scope"]
        assert body["preview_id"]
        assert body["object_version"]
        assert body["expires_at"] > time.time()
        # 预览本身不产生业务写入
        row = asyncio.run(dbmod.fetch_one(
            "SELECT id FROM workbench_templates WHERE id=?", (tid,)))
        assert row is not None
        # 确认短语错误必须拒绝
        bad = _execute(client, h, body["preview_id"], confirm="错误短语")
        assert bad.status_code == 400, bad.text
        assert bad.json()["code"] == "danger_confirm_mismatch"
        assert asyncio.run(dbmod.fetch_one(
            "SELECT id FROM workbench_templates WHERE id=?", (tid,))) is not None
        # 正确短语执行成功，真正删除
        ok = _execute(client, h, body["preview_id"], confirm="删除工作台")
        assert ok.status_code == 200, ok.text
        assert ok.json()["ok"] is True
        assert asyncio.run(dbmod.fetch_one(
            "SELECT id FROM workbench_templates WHERE id=?", (tid,))) is None
        # 审计完整：预览、确认拒绝、确认、执行
        actions = {x["action"] for x in asyncio.run(dbmod.fetch_all(
            "SELECT action FROM audit_logs WHERE detail LIKE ?", (f"%{body['preview_id']}%",)))}
        assert "danger.preview" in actions
        assert "danger.confirm_rejected" in actions
        assert "danger.confirm" in actions
        assert "danger.execute" in actions
    finally:
        asyncio.run(dbmod.execute("DELETE FROM workbench_templates WHERE id=?", (tid,)))


def test_preview_token_bound_to_user_and_not_reusable_across_users(client, admin_token):
    h_admin = auth(admin_token)
    tok_b, _ = _make_user(client, admin_token, _uid("u"))
    tid = _make_template(client, h_admin, _uid("模板"))
    try:
        pv = _preview(client, h_admin, "workbench.template.delete", str(tid))
        assert pv.status_code == 200
        pid = pv.json()["preview_id"]
        # 其他用户不能使用该预览凭证
        r = _execute(client, auth(tok_b), pid, confirm="删除工作台")
        assert r.status_code == 404, r.text
        assert r.json()["code"] == "danger_preview_invalid"
        # 原用户仍可正常执行
        ok = _execute(client, h_admin, pid, confirm="删除工作台")
        assert ok.status_code == 200, ok.text
    finally:
        asyncio.run(dbmod.execute("DELETE FROM workbench_templates WHERE id=?", (tid,)))


def test_preview_expired_is_rejected(client, admin_token, monkeypatch):
    h = auth(admin_token)
    tid = _make_template(client, h, _uid("模板"))
    monkeypatch.setattr(danger_service, "PREVIEW_TTL", -1)
    try:
        pv = _preview(client, h, "workbench.template.delete", str(tid))
        assert pv.status_code == 200, pv.text
        r = _execute(client, h, pv.json()["preview_id"], confirm="删除工作台")
        assert r.status_code == 409, r.text
        assert r.json()["code"] == "danger_preview_expired"
        assert asyncio.run(dbmod.fetch_one(
            "SELECT id FROM workbench_templates WHERE id=?", (tid,))) is not None
    finally:
        asyncio.run(dbmod.execute("DELETE FROM workbench_templates WHERE id=?", (tid,)))


def test_cancel_prevents_execution_and_is_audited(client, admin_token):
    h = auth(admin_token)
    tid = _make_template(client, h, _uid("模板"))
    try:
        pv = _preview(client, h, "workbench.template.delete", str(tid)).json()
        c = client.post("/api/danger/cancel", headers=h, json={"preview_id": pv["preview_id"]})
        assert c.status_code == 200, c.text
        assert c.json()["status"] == "cancelled"
        r = _execute(client, h, pv["preview_id"], confirm="删除工作台")
        assert r.status_code == 409, r.text
        assert r.json()["code"] == "danger_preview_stale"
        assert asyncio.run(dbmod.fetch_one(
            "SELECT id FROM workbench_templates WHERE id=?", (tid,))) is not None
        assert _audit_rows("danger.cancel")
    finally:
        asyncio.run(dbmod.execute("DELETE FROM workbench_templates WHERE id=?", (tid,)))


def test_object_version_change_rejected_with_version_conflict(client, admin_token):
    h = auth(admin_token)
    tid = _make_template(client, h, _uid("模板"))
    try:
        pv = _preview(client, h, "workbench.template.delete", str(tid)).json()
        # 预览后修改对象，版本必须变化
        r = client.put(f"/api/workbench/templates/{tid}", headers=h, json={
            "name": _uid("改名"), "icon": "🧩", "description": "changed",
            "quick": [{"label": "开始", "text": "hi", "format": ""}],
        })
        assert r.status_code == 200, r.text
        ex = _execute(client, h, pv["preview_id"], confirm="删除工作台")
        assert ex.status_code == 409, ex.text
        assert ex.json()["code"] == "danger_version_conflict"
        assert asyncio.run(dbmod.fetch_one(
            "SELECT id FROM workbench_templates WHERE id=?", (tid,))) is not None
        assert _audit_rows("danger.version_conflict")
    finally:
        asyncio.run(dbmod.execute("DELETE FROM workbench_templates WHERE id=?", (tid,)))


def test_object_deleted_after_preview_rejected(client, admin_token):
    h = auth(admin_token)
    cid = _make_conversation(client, h, _uid("会话"))
    pv = _preview(client, h, "chat.conversation.delete", str(cid)).json()
    assert pv["confirm_mode"] == "ack"
    # 旧接口（含 Bearer）也必须被 ConfirmDanger 封堵；直接从库中模拟对象消失
    legacy = client.delete(f"/api/chat/conversations/{cid}", headers=h)
    assert legacy.status_code == 409 and legacy.json()["code"] == "danger_confirmation_required"
    asyncio.run(dbmod.execute("DELETE FROM messages WHERE conversation_id=?", (cid,)))
    asyncio.run(dbmod.execute("DELETE FROM conversations WHERE id=?", (cid,)))
    ex = _execute(client, h, pv["preview_id"], confirm="ack")
    assert ex.status_code == 409, ex.text
    assert ex.json()["code"] == "danger_version_conflict"


def test_admin_permission_denied_and_revoked_between_preview_and_execute(client, admin_token, monkeypatch):
    tok_user, _ = _make_user(client, admin_token, _uid("u"))
    r = _preview(client, auth(tok_user), "admin.kb.delete", "1")
    assert r.status_code == 403, r.text
    assert r.json()["code"] == "danger_forbidden"
    # 人为构造“预览时仍有权限、执行前权限被撤销”的场景
    h_admin = auth(admin_token)
    doc = client.post("/api/kb/text", headers=h_admin,
                      data={"title": _uid("文档"), "content": "权限撤销测试内容"}).json()
    doc_id = doc["id"] if isinstance(doc, dict) else doc
    try:
        async def _allow(user, module):
            return module == "kb"
        monkeypatch.setattr(danger_service, "_admin_can", _allow)
        pv = _preview(client, auth(tok_user), "admin.kb.delete", str(doc_id))
        assert pv.status_code == 200, pv.text
        body = pv.json()
        assert body["confirm_phrase"] == "删除文档"
        async def _deny(user, module):
            return False
        monkeypatch.setattr(danger_service, "_admin_can", _deny)
        ex = _execute(client, auth(tok_user), body["preview_id"], confirm="删除文档")
        assert ex.status_code == 403, ex.text
        assert ex.json()["code"] == "danger_forbidden"
        assert asyncio.run(dbmod.fetch_one("SELECT id FROM kb_docs WHERE id=?", (doc_id,))) is not None
    finally:
        asyncio.run(dbmod.execute("DELETE FROM kb_docs WHERE id=?", (doc_id,)))
        asyncio.run(dbmod.execute("DELETE FROM kb_fts WHERE doc_id=?", (doc_id,)))


def test_idempotent_replay_returns_existing_result_without_second_side_effect(client, admin_token):
    h = auth(admin_token)
    cid = _make_conversation(client, h, _uid("会话"))
    pv1 = _preview(client, h, "chat.conversation.delete", str(cid)).json()
    pv2 = _preview(client, h, "chat.conversation.delete", str(cid)).json()
    idem = "idem-" + uuid.uuid4().hex
    first = _execute(client, h, pv1["preview_id"], idem=idem, confirm="ack")
    assert first.status_code == 200, first.text
    assert first.json()["replayed"] is False
    second = _execute(client, h, pv1["preview_id"], idem=idem, confirm="ack")
    assert second.status_code == 200, second.text
    assert second.json()["ok"] is True
    assert second.json()["replayed"] is True
    assert second.json()["id"] == cid
    # 另一个预览凭证使用同一幂等标识：不得再次执行，应回放同一结果
    third = _execute(client, h, pv2["preview_id"], idem=idem, confirm="ack")
    assert third.status_code == 200, third.text
    assert third.json()["replayed"] is True
    # 新的幂等标识不能用已完成的确认重复执行
    fourth = _execute(client, h, pv1["preview_id"], confirm="ack")
    assert fourth.status_code == 409, fourth.text
    assert fourth.json()["code"] == "danger_already_executed"
    assert _audit_rows("danger.duplicate_submit")


def test_concurrent_duplicate_submit_has_single_side_effect(client, admin_token):
    h = auth(admin_token)
    tid = _make_template(client, h, _uid("并发"))
    pv = _preview(client, h, "workbench.template.delete", str(tid)).json()
    idem = "idem-" + uuid.uuid4().hex

    def fire():
        return _execute(client, h, pv["preview_id"], idem=idem, confirm="删除工作台")

    with ThreadPoolExecutor(max_workers=2) as pool:
        rs = list(pool.map(lambda _: fire(), range(2)))
    codes = sorted(r.status_code for r in rs)
    assert 200 in codes, [r.text for r in rs]
    assert all(c in (200, 409) for c in codes), codes
    assert asyncio.run(dbmod.fetch_one(
        "SELECT id FROM workbench_templates WHERE id=?", (tid,))) is None
    executes = [x for x in _audit_rows("danger.execute")
                if pv["preview_id"] in str(x.get("detail") or "")]
    assert len(executes) == 1, executes


def test_failed_execution_can_retry_without_occupying_success_state(client, admin_token, monkeypatch):
    h = auth(admin_token)
    cid = _make_conversation(client, h, _uid("重试"))
    pv = _preview(client, h, "chat.conversation.delete", str(cid)).json()
    original = danger_service.OPS["chat.conversation.delete"]
    original_execute = original.execute
    calls = {"n": 0}

    async def failing_execute(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("simulated failure")
        return await original_execute(*args, **kwargs)

    monkeypatch.setattr(original, "execute", failing_execute)
    try:
        idem = "idem-" + uuid.uuid4().hex
        first = _execute(client, h, pv["preview_id"], idem=idem, confirm="ack")
        assert first.status_code == 500, first.text
        assert asyncio.run(dbmod.fetch_one(
            "SELECT id FROM conversations WHERE id=?", (cid,))) is not None
        row = asyncio.run(dbmod.fetch_one(
            "SELECT status FROM danger_operations WHERE preview_id=?", (pv["preview_id"],)))
        assert row["status"] == "failed"
        second = _execute(client, h, pv["preview_id"], idem=idem, confirm="ack")
        assert second.status_code == 200, second.text
        assert second.json()["replayed"] is False
        assert asyncio.run(dbmod.fetch_one(
            "SELECT id FROM conversations WHERE id=?", (cid,))) is None
        assert _audit_rows("danger.execute_failed")
    finally:
        asyncio.run(dbmod.execute("DELETE FROM messages WHERE conversation_id=?", (cid,)))
        asyncio.run(dbmod.execute("DELETE FROM conversations WHERE id=?", (cid,)))


def test_result_query_returns_terminal_state(client, admin_token):
    h = auth(admin_token)
    cid = _make_conversation(client, h, _uid("结果"))
    pv = _preview(client, h, "chat.conversation.delete", str(cid)).json()
    ex = _execute(client, h, pv["preview_id"], confirm="ack")
    assert ex.status_code == 200, ex.text
    r = client.get(f"/api/danger/result/{pv['preview_id']}", headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "succeeded"
    assert body["result"]["ok"] is True
    # 其他用户不能查询
    tok_b, _ = _make_user(client, admin_token, _uid("u"))
    r2 = client.get(f"/api/danger/result/{pv['preview_id']}", headers=auth(tok_b))
    assert r2.status_code == 404


def test_batch_delete_and_clear_all_flow(client, admin_token):
    h = auth(admin_token)
    c1 = _make_conversation(client, h, _uid("批1"))
    c2 = _make_conversation(client, h, _uid("批2"))
    pv = _preview(client, h, "chat.conversations.batch_delete", payload={"ids": [c1, c2]})
    assert pv.status_code == 200, pv.text
    body = pv.json()
    assert body["impact_count"] >= 2
    assert body["confirm_phrase"] == "删除所选对话"
    ex = _execute(client, h, body["preview_id"], confirm="删除所选对话")
    assert ex.status_code == 200, ex.text
    assert ex.json()["deleted"] == 2
    assert asyncio.run(dbmod.fetch_one(
        "SELECT id FROM conversations WHERE id IN (?,?)", (c1, c2))) is None
    # 清空全部对话（只影响当前账号）
    c3 = _make_conversation(client, h, _uid("清空"))
    pv2 = _preview(client, h, "chat.conversations.clear_all", "all").json()
    assert pv2["confirm_phrase"] == "清空全部对话"
    assert pv2["impact_count"] >= 1
    ex2 = _execute(client, h, pv2["preview_id"], confirm="清空全部对话")
    assert ex2.status_code == 200, ex2.text
    assert asyncio.run(dbmod.fetch_one(
        "SELECT id FROM conversations WHERE id=?", (c3,))) is None


def test_my_documents_memory_and_api_key_flow(client, admin_token):
    tok, uid = _make_user(client, admin_token, _uid("u"))
    h = auth(tok)
    # 个人知识库
    r = client.post("/api/my/kb/text", headers=h,
                    data={"title": _uid("我的文档"), "content": "个人知识库删除确认测试"})
    assert r.status_code == 200, r.text
    kb_id = int(r.json()["id"])
    pv = _preview(client, h, "my.kb.delete", str(kb_id)).json()
    assert pv["confirm_mode"] == "ack"
    ex = _execute(client, h, pv["preview_id"], confirm="ack")
    assert ex.status_code == 200, ex.text
    assert asyncio.run(dbmod.fetch_one("SELECT id FROM kb_docs WHERE id=?", (kb_id,))) is None
    # 个人资料库
    r = client.post("/api/my/library/text", headers=h,
                    data={"title": _uid("我的资料"), "content": "个人资料库删除确认测试"})
    assert r.status_code == 200, r.text
    lib_id = int(r.json()["id"])
    pv = _preview(client, h, "my.library.delete", str(lib_id)).json()
    ex = _execute(client, h, pv["preview_id"], confirm="ack")
    assert ex.status_code == 200, ex.text
    assert asyncio.run(dbmod.fetch_one("SELECT id FROM kb_docs WHERE id=?", (lib_id,))) is None
    # 个人记忆单条删除 + 清空
    for i in range(2):
        r = client.post("/api/my/memory/items", headers=h,
                        json={"content": f"请记住测试记忆条目{i}-{uuid.uuid4().hex[:6]}"})
        assert r.status_code == 200, r.text
    row = asyncio.run(dbmod.fetch_one(
        "SELECT id FROM memories WHERE user_id=? ORDER BY id LIMIT 1", (uid,)))
    pv = _preview(client, h, "my.memory.delete", str(row["id"])).json()
    assert pv["confirm_mode"] == "ack"
    ex = _execute(client, h, pv["preview_id"], confirm="ack")
    assert ex.status_code == 200, ex.text
    pv2 = _preview(client, h, "my.memory.clear", "all").json()
    assert pv2["confirm_phrase"] == "清空全部记忆"
    ex2 = _execute(client, h, pv2["preview_id"], confirm="清空全部记忆")
    assert ex2.status_code == 200, ex2.text
    assert asyncio.run(dbmod.fetch_one(
        "SELECT COUNT(*) c FROM memories WHERE user_id=?", (uid,)))["c"] == 0
    # API Key 撤销：审计不得包含明文 key
    created = client.post("/api/api-keys", headers=h, json={"name": "danger-test-key"})
    assert created.status_code == 200, created.text
    key_secret = created.json()["key"]
    key_id = int(created.json()["item"]["id"])
    pv3 = _preview(client, h, "api_key.revoke", str(key_id)).json()
    assert pv3["confirm_phrase"] == "撤销密钥"
    assert key_secret not in json.dumps(pv3, ensure_ascii=False)
    ex3 = _execute(client, h, pv3["preview_id"], confirm="撤销密钥")
    assert ex3.status_code == 200, ex3.text
    row = asyncio.run(dbmod.fetch_one("SELECT revoked FROM api_keys WHERE id=?", (key_id,)))
    assert int(row["revoked"]) == 1
    audit_text = json.dumps(_audit_rows("danger.execute")[:50] + _audit_rows("danger.preview")[:50],
                            ensure_ascii=False)
    assert key_secret not in audit_text
    assert "danger-test-key" not in audit_text


def test_admin_kb_memory_and_package_delete_flow(client, admin_token):
    h = auth(admin_token)
    # 管理员 KB 文档
    r = client.post("/api/kb/text", headers=h,
                    data={"title": _uid("公共文档"), "content": "管理员知识库删除测试"})
    assert r.status_code == 200, r.text
    doc_id = int(r.json()["id"])
    pv = _preview(client, h, "admin.kb.delete", str(doc_id))
    assert pv.status_code == 200, pv.text
    body = pv.json()
    assert body["confirm_phrase"] == "删除文档"
    ex = _execute(client, h, body["preview_id"], confirm="删除文档")
    assert ex.status_code == 200, ex.text
    assert asyncio.run(dbmod.fetch_one("SELECT id FROM kb_docs WHERE id=?", (doc_id,))) is None
    # 管理员记忆
    tok_u, uid = _make_user(client, admin_token, _uid("u"))
    add = client.post("/api/admin/memory/items", headers=h,
                      json={"content": f"管理员记忆测试-{uuid.uuid4().hex[:6]}", "user_id": uid})
    assert add.status_code == 200, add.text
    mid = int(add.json()["item"]["id"])
    pv2 = _preview(client, h, "admin.memory.delete", str(mid)).json()
    assert pv2["confirm_phrase"] == "删除记忆"
    ex2 = _execute(client, h, pv2["preview_id"], confirm="删除记忆")
    assert ex2.status_code == 200, ex2.text
    assert asyncio.run(dbmod.fetch_one("SELECT id FROM memories WHERE id=?", (mid,))) is None
    # 备份包与分享包文件删除
    backup.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    backup.SHARE_DIR.mkdir(parents=True, exist_ok=True)
    bname = f"danger-test-{uuid.uuid4().hex[:8]}.zip"
    sname = f"danger-share-{uuid.uuid4().hex[:8]}.zip"
    (backup.BACKUP_DIR / bname).write_bytes(b"PK\x05\x06" + b"\x00" * 18)
    (backup.SHARE_DIR / sname).write_bytes(b"PK\x05\x06" + b"\x00" * 18)
    try:
        pv3 = _preview(client, h, "system.backup.delete", bname)
        assert pv3.status_code == 200, pv3.text
        b3 = pv3.json()
        assert b3["confirm_phrase"] == "删除备份"
        assert b3["impact_count"] == 1
        ex3 = _execute(client, h, b3["preview_id"], confirm="删除备份")
        assert ex3.status_code == 200, ex3.text
        assert not (backup.BACKUP_DIR / bname).exists()
        pv4 = _preview(client, h, "system.share.delete", sname)
        assert pv4.status_code == 200, pv4.text
        b4 = pv4.json()
        assert b4["confirm_phrase"] == "删除分享包"
        ex4 = _execute(client, h, b4["preview_id"], confirm="删除分享包")
        assert ex4.status_code == 200, ex4.text
        assert not (backup.SHARE_DIR / sname).exists()
    finally:
        for p in (backup.BACKUP_DIR / bname, backup.SHARE_DIR / sname):
            try:
                p.unlink(missing_ok=True)
            except Exception:
                pass


def test_cookie_session_cannot_bypass_and_csrf_applies(client, admin_token):
    try:
        client.cookies.clear()
        r = client.post("/api/auth/login", json={
            "username": "admin", "password": "Pytest-pass-2026"})
        assert r.status_code == 200, r.text
        csrf = client.cookies.get("wb_csrf")
        assert csrf
        cid = _make_conversation(client, auth(admin_token), _uid("CSRF危险"))
        # Cookie 写请求没有 CSRF 头 -> T1 门禁拒绝
        no_csrf = client.post("/api/danger/preview", json={
            "operation": "chat.conversation.delete", "target_id": str(cid)})
        assert no_csrf.status_code == 403
        assert no_csrf.json()["code"] == "csrf_invalid"
        # 带 CSRF 头可以走完整预览/执行
        ch = {"X-CSRF-Token": csrf}
        pv = client.post("/api/danger/preview", headers=ch, json={
            "operation": "chat.conversation.delete", "target_id": str(cid)})
        assert pv.status_code == 200, pv.text
        ex = client.post("/api/danger/execute", headers=ch, json={
            "preview_id": pv.json()["preview_id"],
            "idempotency_key": "cookie-idem-" + uuid.uuid4().hex,
            "confirm_text": "ack"})
        assert ex.status_code == 200, ex.text
    finally:
        client.cookies.clear()