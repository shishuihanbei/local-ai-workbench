"""T2 批次 6：Bearer 旁路收口、附件删除 ConfirmDanger、内部暂存清理边界、API-only 操作。"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from backend.config import DB_PATH, UPLOAD_DIR
from tests.conftest import auth, run_danger


def H(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


def _pv(client, h, op, target="", payload=None):
    return client.post("/api/danger/preview", headers=h, json={
        "operation": op, "target_id": str(target), "payload": payload or {}})


def _ex(client, h, preview_id, phrase, key=None):
    return client.post("/api/danger/execute", headers=h, json={
        "preview_id": preview_id, "idempotency_key": key or ("id-" + uuid.uuid4().hex),
        "confirm_text": phrase})


def _db():
    return sqlite3.connect(str(DB_PATH))


def _user(client, admin_token):
    name = "t2b6-" + uuid.uuid4().hex[:8]
    r = client.post("/api/users", headers=H(admin_token),
                    json={"username": name, "password": "T2batch6-pass-2026", "role": "user"})
    assert r.status_code == 200, r.text
    r = client.post("/api/auth/login", json={"username": name, "password": "T2batch6-pass-2026"})
    assert r.status_code == 200, r.text
    client.cookies.clear()
    return r.json()["access_token"], r.json()["user"]["id"], name


def _upload(client, token, name="t2.txt", body=b"hello attachment"):
    r = client.post("/api/chat/files", headers=H(token),
                    files={"file": (name, body, "text/plain")})
    assert r.status_code == 200, r.text
    return r.json()


def _stored_path(fid: int) -> Path:
    with _db() as db:
        name = db.execute("SELECT stored_name FROM uploads WHERE id=?", (fid,)).fetchone()[0]
    return UPLOAD_DIR / name


def _reference(client, admin_token, user_id: int, file_id: int):
    now = time.time()
    with _db() as db:
        cid = db.execute(
            "INSERT INTO conversations(user_id,title,created_at,updated_at) VALUES(?,?,?,?)",
            (user_id, "引用附件会话", now, now)).lastrowid
        db.execute(
            "INSERT INTO messages(conversation_id,role,content,meta,created_at) VALUES(?,?,?,?,?)",
            (cid, "user", "请读附件", json.dumps({"attachments": [{"id": file_id, "name": "t2.txt"}]}, ensure_ascii=False), now))
    return cid


def test_bearer_cannot_bypass_all_former_confirmed_session_routes(client, admin_token):
    """此前 22 处早期确认函数旁路的旧入口，Bearer 直调也必须 409，普通 API 保持可用。"""
    h = H(admin_token)
    suffix = uuid.uuid4().hex[:6]
    # 会话/模板/知识库/资料库/记忆等需要目标存在的资源
    conv = client.post("/api/chat/conversations", headers=h, json={"title": "Bearer封堵" + suffix})
    assert conv.status_code == 200, conv.text
    cid = conv.json()["id"]
    tpl = client.post("/api/workbench/templates", headers=h, json={
        "name": "Bearer模板" + suffix, "icon": "🧩", "description": "d",
        "quick": [{"label": "开始", "text": "hi", "format": ""}]})
    assert tpl.status_code == 200, tpl.text
    tid = tpl.json()["id"]
    kb = client.post("/api/kb/text", headers=h, data={"title": "Bearer公共" + suffix, "content": "kb content"})
    assert kb.status_code == 200, kb.text
    kid = kb.json()["id"] if isinstance(kb.json(), dict) else kb.json()
    mykb = client.post("/api/my/kb/text", headers=h, data={"title": "Bearer个人" + suffix, "content": "my kb"})
    assert mykb.status_code == 200, mykb.text
    mykid = mykb.json()["id"] if isinstance(mykb.json(), dict) else mykb.json()
    lib = client.post("/api/library/text", headers=h, data={"title": "Bearer资料" + suffix, "content": "lib"})
    assert lib.status_code == 200, lib.text
    libid = lib.json()["id"] if isinstance(lib.json(), dict) else lib.json()
    mylib = client.post("/api/my/library/text", headers=h, data={"title": "Bearer个人资料" + suffix, "content": "my lib"})
    assert mylib.status_code == 200, mylib.text
    mylibid = mylib.json()["id"] if isinstance(mylib.json(), dict) else mylib.json()
    now = time.time()
    with _db() as db:
        memid = db.execute(
            "INSERT INTO memories(user_id,kind,content,content_norm,source,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
            (1, "fact", "memory " + suffix, "mem-" + suffix, "manual", now, now)).lastrowid
    key = client.post("/api/api-keys", headers=h, json={"name": "bearer-key-" + suffix})
    assert key.status_code == 200, key.text
    keyid = (key.json().get("item") or key.json())["id"]

    checks = [
        ("post", "/api/auth/sessions/revoke-others", {}),
        ("delete", f"/api/api-keys/{keyid}", {}),
        ("post", "/api/chat/conversations/clear-all", {}),
        ("post", "/api/chat/conversations/batch-delete", {"json": {"ids": [cid]}}),
        ("delete", f"/api/chat/conversations/{cid}", {}),
        ("post", f"/api/chat/conversations/{cid}/truncate", {"json": {"message_id": 999999}}),
        ("patch", "/api/admin/providers/999999", {"json": {"enabled": False}}),
        ("delete", "/api/admin/providers/999999", {}),
        ("delete", "/api/admin/routes/999999", {}),
        ("delete", f"/api/kb/{kid}", {}),
        ("delete", f"/api/my/kb/{mykid}", {}),
        ("delete", f"/api/library/{libid}", {}),
        ("delete", f"/api/my/library/{mylibid}", {}),
        ("delete", f"/api/admin/memory/items/{memid}", {}),
        ("delete", f"/api/my/memory/items/{memid}", {}),
        ("post", "/api/my/memory/clear", {}),
        ("delete", f"/api/workbench/templates/{tid}", {}),
        ("delete", "/api/system/shares/nope.zip", {}),
        ("delete", "/api/system/backups/nope.zip", {}),
        ("delete", "/api/users/999999", {}),
        ("delete", "/api/users/groups/999999", {}),
        ("delete", "/api/users/roles/999999", {}),
    ]
    for method, path, kw in checks:
        r = client.request(method, path, headers=h, **kw)
        assert r.status_code == 409, (path, r.status_code, r.text)
        assert r.json().get("code") == "danger_confirmation_required", (path, r.json())

    # 普通非危险 Bearer 调用不受影响
    assert client.get("/api/chat/conversations", headers=h).status_code == 200
    assert client.post("/api/chat/conversations", headers=h, json={"title": "普通" + suffix}).status_code == 200


def test_chat_file_delete_confirm_version_ownership_cancel_and_replay(client, admin_token):
    tok_a, uid_a, _ = _user(client, admin_token)
    tok_b, _, _ = _user(client, admin_token)
    ha, hb = H(tok_a), H(tok_b)
    row = _upload(client, tok_a, "删除测试.txt", b"delete attachment content")
    fid = row["id"]
    path = _stored_path(fid)
    assert path.exists()
    # 旧接口 Cookie/Bearer 都 409
    old = client.delete(f"/api/chat/files/{fid}", headers=ha)
    assert old.status_code == 409 and old.json()["code"] == "danger_confirmation_required"
    # 其他用户不能预览，也不能执行 A 的预览
    assert _pv(client, hb, "chat.file.delete", fid).status_code == 404
    pv = _pv(client, ha, "chat.file.delete", fid)
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_phrase"] == "删除附件" and "删除测试.txt" in p["object_name"]
    assert any("删除测试.txt" in x for x in p["impact_scope"])
    assert _pv(client, H(admin_token), "chat.file.delete", fid).status_code == 404
    assert _ex(client, hb, p["preview_id"], p["confirm_phrase"]).status_code == 404
    # 错误短语
    assert _ex(client, ha, p["preview_id"], "删除").status_code == 400
    # 取消后执行失败且无副作用
    pv_c = _pv(client, ha, "chat.file.delete", fid)
    c = pv_c.json()
    cc = client.post("/api/danger/cancel", headers=ha, json={"preview_id": c["preview_id"]})
    assert cc.status_code == 200 and cc.json()["status"] == "cancelled"
    ex_c = _ex(client, ha, c["preview_id"], c["confirm_phrase"])
    assert ex_c.status_code == 409 and path.exists()
    # 版本冲突：预览后文件内容变化
    pv2 = _pv(client, ha, "chat.file.delete", fid)
    p2 = pv2.json()
    path.write_bytes(b"changed after preview")
    stale = _ex(client, ha, p2["preview_id"], p2["confirm_phrase"])
    assert stale.status_code == 409 and stale.json()["code"] == "danger_version_conflict"
    with _db() as db:
        assert db.execute("SELECT id FROM uploads WHERE id=?", (fid,)).fetchone() is not None
    # 重新预览并执行，幂等重放
    pv3 = _pv(client, ha, "chat.file.delete", fid)
    p3 = pv3.json()
    key = "idem-" + uuid.uuid4().hex
    ok = _ex(client, ha, p3["preview_id"], p3["confirm_phrase"], key)
    assert ok.status_code == 200, ok.text
    assert not path.exists()
    with _db() as db:
        assert db.execute("SELECT id FROM uploads WHERE id=?", (fid,)).fetchone() is None
    replay = _ex(client, ha, p3["preview_id"], p3["confirm_phrase"], key)
    assert replay.status_code == 200 and replay.json().get("replayed") is True
    assert _pv(client, ha, "chat.file.delete", fid).status_code == 404
    logs = client.get("/api/admin/audit", headers=H(admin_token), params={"action": "chat.file.delete"}).json()
    assert any(row.get("target") == f"file:{fid}" for row in logs["items"])


def test_chat_file_referenced_blocked_and_internal_pending_boundary(client, admin_token):
    tok_a, uid_a, _ = _user(client, admin_token)
    tok_b, _, _ = _user(client, admin_token)
    ha = H(tok_a)
    # 未发送的暂存附件允许内部清理，且只能本人删
    pending = _upload(client, tok_a, "暂存.txt", b"pending temp")
    p_path = _stored_path(pending["id"])
    other = client.delete(f"/api/chat/files/{pending['id']}/pending", headers=H(tok_b))
    assert other.status_code == 404 and p_path.exists()
    okp = client.delete(f"/api/chat/files/{pending['id']}/pending", headers=ha)
    assert okp.status_code == 200, okp.text
    assert not p_path.exists()
    with _db() as db:
        aud = db.execute(
            "SELECT target FROM audit_logs WHERE action='chat.file.pending_cleanup' AND target=?",
            (f"file:{pending['id']}",)).fetchone()
    assert aud is not None

    # 已发送被消息引用的附件：ConfirmDanger 预览与内部清理都拒绝
    sent = _upload(client, tok_a, "已引用.txt", b"referenced content")
    fid = sent["id"]
    fpath = _stored_path(fid)
    cid = _reference(client, admin_token, uid_a, fid)
    pv = _pv(client, ha, "chat.file.delete", fid)
    assert pv.status_code == 409 and pv.json().get("code") == "danger_target_in_use"
    pend = client.delete(f"/api/chat/files/{fid}/pending", headers=ha)
    assert pend.status_code == 409 and pend.json().get("code") == "danger_confirmation_required"
    assert fpath.exists()
    with _db() as db:
        assert db.execute("SELECT id FROM uploads WHERE id=?", (fid,)).fetchone() is not None
    # 清理测试数据
    with _db() as db:
        db.execute("DELETE FROM messages WHERE conversation_id=?", (cid,))
        db.execute("DELETE FROM conversations WHERE id=?", (cid,))


def test_chat_file_delete_path_traversal_and_failure_consistency(client, admin_token, monkeypatch):
    from backend.services import attachments
    h = H(admin_token)
    # 路径穿越/符号链接：预览拒绝，且不能删除上传目录外目标
    outside = UPLOAD_DIR.parent / ("outside-" + uuid.uuid4().hex + ".txt")
    outside.write_text("keep me", encoding="utf-8")
    bad = _upload(client, admin_token, "badpath.txt", b"x")
    with _db() as db:
        db.execute("UPDATE uploads SET stored_name=? WHERE id=?", ("../" + outside.name, bad["id"]))
    try:
        pv = _pv(client, h, "chat.file.delete", bad["id"])
        assert pv.status_code == 409
        assert outside.exists()
    finally:
        outside.unlink(missing_ok=True)
        with _db() as db:
            db.execute("DELETE FROM uploads WHERE id=?", (bad["id"],))

    # 物理文件删除失败 -> 记录和原文件恢复，execute 500
    row = _upload(client, admin_token, "物理失败.txt", b"physical fail")
    fid = row["id"]
    path = _stored_path(fid)
    pv = _pv(client, h, "chat.file.delete", fid).json()
    orig_unlink = Path.unlink

    def fail_trash(self, *a, **kw):
        if self.name.startswith(".deleting-"):
            raise OSError("模拟物理删除失败")
        return orig_unlink(self, *a, **kw)

    monkeypatch.setattr(Path, "unlink", fail_trash)
    r = _ex(client, h, pv["preview_id"], pv["confirm_phrase"])
    monkeypatch.setattr(Path, "unlink", orig_unlink)
    assert r.status_code == 500, r.text
    assert path.exists()
    with _db() as db:
        assert db.execute("SELECT id FROM uploads WHERE id=?", (fid,)).fetchone() is not None

    # 数据库删除失败 -> 文件还原、记录仍在
    pv2 = _pv(client, h, "chat.file.delete", fid).json()
    real_execute = attachments.execute

    async def fail_db(*a, **kw):
        raise RuntimeError("模拟数据库删除失败")

    monkeypatch.setattr(attachments, "execute", fail_db)
    r2 = _ex(client, h, pv2["preview_id"], pv2["confirm_phrase"])
    monkeypatch.setattr(attachments, "execute", real_execute)
    assert r2.status_code == 500, r2.text
    assert path.exists()
    with _db() as db:
        assert db.execute("SELECT id FROM uploads WHERE id=?", (fid,)).fetchone() is not None
    # 清理
    ok = run_danger(client, h, "chat.file.delete", str(fid))
    assert ok.status_code == 200, ok.text


def test_chat_file_concurrent_delete_single_side_effect(client, admin_token):
    h = H(admin_token)
    row = _upload(client, admin_token, "并发删除.txt", b"concurrent delete")
    fid = row["id"]
    path = _stored_path(fid)
    pv = _pv(client, h, "chat.file.delete", fid).json()
    key = "concurrent-file-" + uuid.uuid4().hex

    def fire():
        return _ex(client, h, pv["preview_id"], pv["confirm_phrase"], key=key)

    with ThreadPoolExecutor(max_workers=3) as pool:
        rs = list(pool.map(lambda _: fire(), range(3)))
    codes = sorted(r.status_code for r in rs)
    assert 200 in codes, [r.text for r in rs]
    assert all(c in (200, 409) for c in codes), codes
    assert not path.exists()
    with _db() as db:
        assert db.execute("SELECT id FROM uploads WHERE id=?", (fid,)).fetchone() is None
        audits = db.execute(
            "SELECT detail FROM audit_logs WHERE action='danger.execute' AND detail LIKE ?",
            (f"%{pv['preview_id']}%",)).fetchall()
    assert len(audits) == 1, audits


def test_chat_file_delete_cookie_session_with_csrf(client, admin_token):
    h = H(admin_token)
    row = _upload(client, admin_token, "Cookie附件.txt", b"cookie")
    fid = row["id"]
    try:
        client.cookies.clear()
        r = client.post("/api/auth/login", json={"username": "admin", "password": "Pytest-pass-2026"})
        assert r.status_code == 200, r.text
        csrf = client.cookies.get("wb_csrf")
        ch = {"X-CSRF-Token": csrf}
        old = client.delete(f"/api/chat/files/{fid}")
        # 没有 CSRF 头先被门禁 403；带 CSRF 后旧接口也必须 409
        assert old.status_code == 403
        old2 = client.delete(f"/api/chat/files/{fid}", headers=ch)
        assert old2.status_code == 409 and old2.json()["code"] == "danger_confirmation_required"
        pv = client.post("/api/danger/preview", headers=ch, json={
            "operation": "chat.file.delete", "target_id": str(fid), "payload": {}})
        assert pv.status_code == 200, pv.text
        ex = client.post("/api/danger/execute", headers=ch, json={
            "preview_id": pv.json()["preview_id"],
            "idempotency_key": "cookie-file-" + uuid.uuid4().hex,
            "confirm_text": "删除附件"})
        assert ex.status_code == 200, ex.text
        assert client.get(f"/api/chat/files/{fid}/status", headers=h).status_code == 404
    finally:
        client.cookies.clear()


def test_auth_secret_env_override_preview_blocked(client, admin_token, monkeypatch):
    from backend.services import auth_providers
    import json as _json
    h = H(admin_token)
    provider, key = "qq", "client_secret"
    old_data = auth_providers._file_settings() or {}
    data = dict(old_data)
    entry = dict(old_data.get(provider) or {})
    entry[key] = "dummy-secret-value"
    data[provider] = entry
    p = Path(auth_providers.CONFIG_PATH)
    p.write_text(_json.dumps(data, ensure_ascii=False), "utf-8")
    try:
        monkeypatch.setenv("WORKBENCH_QQ_CLIENT_SECRET", "env-secret")
        r = _pv(client, h, "admin.auth_secret.clear", f"{provider}:{key}")
        assert r.status_code == 409
        assert "环境变量" in r.text
        pv = _pv(client, h, "admin.auth_secret.clear", f"{provider}:{key}") if not monkeypatch.delenv("WORKBENCH_QQ_CLIENT_SECRET", raising=False) else _pv(client, h, "admin.auth_secret.clear", f"{provider}:{key}")
        assert pv.status_code == 200, pv.text
        impacts = "\n".join(pv.json()["impact_scope"])
        assert "不会导致管理员锁死" in impacts and "现有会话不受影响" in impacts
    finally:
        p.write_text(_json.dumps(old_data, ensure_ascii=False), "utf-8")



def test_moderation_hits_clear_confirm_danger_and_legacy_blocked(client, admin_token):
    h = H(admin_token)
    now = time.time()
    with _db() as db:
        db.execute(
            "INSERT INTO moderation_hits(user_id,username,direction,action,words,snippet,model,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (1, "admin", "input", "block", json.dumps(["batch6-hit"], ensure_ascii=False),
             "命中样本", "e2e-model", now))
    legacy = client.delete("/api/admin/moderation/hits", headers=h)
    assert legacy.status_code == 409 and legacy.json()["code"] == "danger_confirmation_required"
    pv = _pv(client, h, "admin.moderation.hits.clear", "all")
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_mode"] == "phrase" and p["confirm_phrase"] == "清空命中记录"
    assert p["impact_count"] >= 1
    # 预览后新增命中记录导致版本冲突，执行被拒绝且不删除
    with _db() as db:
        db.execute(
            "INSERT INTO moderation_hits(user_id,username,direction,action,words,snippet,model,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (1, "admin", "output", "replace", json.dumps(["batch6-hit2"], ensure_ascii=False),
             "新增命中", "e2e-model", now + 1))
    stale = _ex(client, h, p["preview_id"], p["confirm_phrase"])
    assert stale.status_code == 409
    with _db() as db:
        assert db.execute("SELECT COUNT(*) FROM moderation_hits").fetchone()[0] >= 2
    # 重新预览并正确执行
    pv2 = _pv(client, h, "admin.moderation.hits.clear", "all").json()
    ok = _ex(client, h, pv2["preview_id"], pv2["confirm_phrase"])
    assert ok.status_code == 200, ok.text
    with _db() as db:
        assert db.execute("SELECT COUNT(*) FROM moderation_hits").fetchone()[0] == 0
    logs = client.get("/api/admin/audit", headers=admin_token and H(admin_token)).json()
    assert any("admin.moderation.hits.clear" in str(r.get("detail") or "")
               for r in logs["items"])


def test_clear_all_and_messages_clear_ownership_isolation(client, admin_token):
    """清空全部对话/清空会话消息仅影响当前用户自己的数据。"""
    tok_a, uid_a, _ = _user(client, admin_token)
    tok_b, uid_b, _ = _user(client, admin_token)
    ha, hb = H(tok_a), H(tok_b)
    ca = client.post("/api/chat/conversations", headers=ha, json={"title": "A会话"}).json()["id"]
    cb = client.post("/api/chat/conversations", headers=hb, json={"title": "B会话"}).json()["id"]
    # B 不能预览/执行 A 的会话消息清空
    assert _pv(client, hb, "chat.messages.clear", ca).status_code == 404
    assert _pv(client, hb, "chat.conversation.delete", ca).status_code == 404
    # B 清空全部对话只删除 B 自己的会话，A 的会话保留
    pv = _pv(client, hb, "chat.conversations.clear_all", "all")
    assert pv.status_code == 200, pv.text
    p = pv.json()
    ok = _ex(client, hb, p["preview_id"], p["confirm_phrase"])
    assert ok.status_code == 200, ok.text
    with _db() as db:
        assert db.execute("SELECT id FROM conversations WHERE id=?", (ca,)).fetchone() is not None
        assert db.execute("SELECT id FROM conversations WHERE id=?", (cb,)).fetchone() is None


_GLOBAL_PREVIEW_OPS = {
    "admin.uploads.reparse",
    "admin.kb.rechunk", "admin.moderation.hits.clear", "admin.requests.clear",
    "auth.sessions.revoke_others", "chat.conversations.clear_all",
    "models.cleanup.partials", "my.memory.clear", "system.autostart.disable",
    "system.local_deploy.disable", "system.platform.ollama.cleanup",
    "system.retention.cleanup", "system.shortcuts.remove",
    "system.storage.update",
}


def test_preview_missing_target_contract_all_registered_ops(client, admin_token):
    """全量注册操作（Batch7 扫描收口后 90 个 + T4-S2 workbench.file.delete = 91 个）：不存在的目标预览必须安全返回业务错误；全局操作无单一目标并正常出预览。"""
    from backend.services import danger as danger_service
    assert len(danger_service.OPS) == 91
    h = H(admin_token)
    for op in sorted(danger_service.OPS):
        r = _pv(client, h, op, "987654321")
        assert r.status_code < 500, (op, r.status_code, r.text)
        if op in _GLOBAL_PREVIEW_OPS:
            assert r.status_code == 200, (op, r.status_code, r.text)
            body = r.json()
            assert body.get("object_version") and body.get("operation") == op, (op, body)
        else:
            assert r.status_code in (400, 404, 409), (op, r.status_code, r.text)
            assert r.json().get("code"), (op, r.json())



def test_personal_resources_ownership_isolation_in_confirm_danger(client, admin_token):
    """跨用户访问个人库/资料库/记忆/会话截断：旧路由或预览均不得越权。"""
    tok_a, uid_a, _ = _user(client, admin_token)
    tok_b, uid_b, _ = _user(client, admin_token)
    ha, hb = H(tok_a), H(tok_b)
    kb = client.post("/api/my/kb/text", headers=ha, data={"title": "个人归属库", "content": "A only"}).json()["id"]
    lib = client.post("/api/my/library/text", headers=ha, data={"title": "个人归属资料", "content": "A only lib"}).json()["id"]
    mem = client.post("/api/my/memory/items", headers=ha, json={"content": "A 的私有记忆内容"}).json()["item"]["id"]
    conv = client.post("/api/chat/conversations", headers=ha, json={"title": "A截断会话"}).json()["id"]
    with _db() as db:
        mid = db.execute(
            "INSERT INTO messages(conversation_id,role,content,created_at) VALUES(?,?,?,?)",
            (conv, "user", "q", time.time())).lastrowid
    # 旧路由：他人 404，本人 409 必须走确认
    assert client.delete(f"/api/my/kb/{kb}", headers=hb).status_code == 404
    assert client.delete(f"/api/my/library/{lib}", headers=hb).status_code == 404
    assert client.delete(f"/api/my/memory/items/{mem}", headers=hb).status_code == 404
    old_lib = client.delete(f"/api/my/library/{lib}", headers=ha)
    assert old_lib.status_code == 409 and old_lib.json()["code"] == "danger_confirmation_required"
    # 预览：他人 404
    assert _pv(client, hb, "my.kb.delete", kb).status_code == 404
    assert _pv(client, hb, "my.library.delete", lib).status_code == 404
    assert _pv(client, hb, "my.memory.delete", mem).status_code == 404
    assert _pv(client, hb, "chat.message.truncate", f"{conv}:{mid}").status_code == 404
    assert _pv(client, hb, "chat.messages.clear", conv).status_code == 404
    # B 清空自己的记忆不影响 A
    pv = _pv(client, hb, "my.memory.clear", "all").json()
    assert _ex(client, hb, pv["preview_id"], pv["confirm_phrase"]).status_code == 200
    with _db() as db:
        assert db.execute("SELECT id FROM memories WHERE id=? AND user_id=?", (mem, uid_a)).fetchone() is not None
    # A 本人可以正常预览
    assert _pv(client, ha, "my.kb.delete", kb).status_code == 200
    assert _pv(client, ha, "my.library.delete", lib).status_code == 200
    assert _pv(client, ha, "my.memory.delete", mem).status_code == 200
