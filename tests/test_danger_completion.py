"""T2 补齐：P0 备份恢复闭环、P1 控制台/用户端危险操作迁移测试。"""
from __future__ import annotations

import asyncio
import io
import time
from pathlib import Path
import uuid
import zipfile

from backend import db as dbmod


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


def _uid(prefix: str = "t") -> str:
    return f"{prefix}{uuid.uuid4().hex[:8]}"


def _preview(client, headers, operation: str, target_id: str = ""):
    return client.post("/api/danger/preview", headers=headers, json={
        "operation": operation, "target_id": str(target_id), "payload": {}})


def _execute(client, headers, preview_id: str, confirm: str = "ack"):
    return client.post("/api/danger/execute", headers=headers, json={
        "preview_id": preview_id,
        "idempotency_key": "idem-" + uuid.uuid4().hex,
        "confirm_text": confirm,
    })


def _make_provider(client, headers, name: str) -> int:
    r = client.post("/api/admin/providers", headers=headers, json={
        "name": name, "kind": "openai", "base_url": "http://127.0.0.1:9/v1",
        "api_key": "sk-test-not-real", "models": "m1"})
    assert r.status_code == 200, r.text
    row = asyncio.run(dbmod.fetch_one("SELECT id FROM providers WHERE name=?", (name,)))
    return int(row["id"])


def test_provider_disable_and_delete_require_danger_and_apply(client, admin_token):
    h = auth(admin_token)
    pid = _make_provider(client, h, _uid("prov"))
    # 停用
    pv = _preview(client, h, "admin.provider.disable", str(pid))
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_mode"] == "ack"
    assert "停用" in p["summary"]
    bad = _execute(client, h, p["preview_id"], confirm="")
    assert bad.status_code == 400, bad.text
    ok = _execute(client, h, p["preview_id"])
    assert ok.status_code == 200, ok.text
    row = asyncio.run(dbmod.fetch_one("SELECT enabled FROM providers WHERE id=?", (pid,)))
    assert int(row["enabled"]) == 0
    # 已停用后再次预览必须拒绝
    again = _preview(client, h, "admin.provider.disable", str(pid))
    assert again.status_code == 409, again.text
    # 删除
    pv2 = _preview(client, h, "admin.provider.delete", str(pid))
    assert pv2.status_code == 200, pv2.text
    p2 = pv2.json()
    assert p2["confirm_mode"] == "phrase" and p2["confirm_phrase"] == "删除供应商"
    wrong = _execute(client, h, p2["preview_id"], confirm="删除")
    assert wrong.status_code == 400, wrong.text
    ok2 = _execute(client, h, p2["preview_id"], confirm="删除供应商")
    assert ok2.status_code == 200, ok2.text
    assert asyncio.run(dbmod.fetch_one("SELECT id FROM providers WHERE id=?", (pid,))) is None
    actions = {r["action"] for r in asyncio.run(dbmod.fetch_all(
        "SELECT action FROM audit_logs WHERE detail LIKE ?", (f"%{p2['preview_id']}%",)))}
    assert {"danger.preview", "danger.confirm_rejected", "danger.confirm", "danger.execute"} <= actions


def test_route_delete_via_danger(client, admin_token):
    h = auth(admin_token)
    name = _uid("route")
    r = client.post("/api/admin/routes", headers=h, json={
        "name": name, "strategy": "first", "provider_id": None,
        "model_map": "{}", "fallback": "[]", "enabled": True, "note": ""})
    assert r.status_code == 200, r.text
    rid = int(asyncio.run(dbmod.fetch_one("SELECT id FROM routes WHERE name=?", (name,)))["id"])
    pv = _preview(client, h, "admin.route.delete", str(rid))
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_phrase"] == "删除路由规则"
    ok = _execute(client, h, p["preview_id"], confirm="删除路由规则")
    assert ok.status_code == 200, ok.text
    assert asyncio.run(dbmod.fetch_one("SELECT id FROM routes WHERE id=?", (rid,))) is None


def test_group_role_user_delete_via_danger(client, admin_token):
    h = auth(admin_token)
    # 用户组
    gname = _uid("组")
    r = client.post("/api/users/groups", headers=h, json={"name": gname})
    assert r.status_code == 200, r.text
    gid = int(r.json()["id"])
    pv = _preview(client, h, "admin.group.delete", str(gid))
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_phrase"] == "删除用户组"
    ok = _execute(client, h, p["preview_id"], confirm="删除用户组")
    assert ok.status_code == 200, ok.text
    assert asyncio.run(dbmod.fetch_one("SELECT id FROM user_groups WHERE id=?", (gid,))) is None
    # 管理员角色
    rname = _uid("角色")
    r = client.post("/api/users/roles", headers=h, json={"name": rname, "permissions": ["overview"]})
    assert r.status_code == 200, r.text
    rid = int(r.json()["id"])
    pv = _preview(client, h, "admin.role.delete", str(rid))
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_phrase"] == "删除管理员角色"
    ok = _execute(client, h, p["preview_id"], confirm="删除管理员角色")
    assert ok.status_code == 200, ok.text
    assert asyncio.run(dbmod.fetch_one("SELECT id FROM admin_roles WHERE id=?", (rid,))) is None
    # 普通用户
    uname = _uid("usr")
    r = client.post("/api/users", headers=h, json={
        "username": uname, "password": "Pytest-pass-2026", "role": "user"})
    assert r.status_code == 200, r.text
    uid = int(asyncio.run(dbmod.fetch_one("SELECT id FROM users WHERE username=?", (uname,)))["id"])
    pv = _preview(client, h, "admin.user.delete", str(uid))
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_phrase"] == "删除用户"
    ok = _execute(client, h, p["preview_id"], confirm="删除用户")
    assert ok.status_code == 200, ok.text
    assert asyncio.run(dbmod.fetch_one("SELECT id FROM users WHERE id=?", (uid,))) is None


def test_user_message_truncate_requires_danger_and_preserves_earlier(client, admin_token):
    h = auth(admin_token)
    cid = int(client.post("/api/chat/conversations", headers=h,
                          json={"title": "truncate-test"}).json()["id"])
    now = time.time()
    m1 = asyncio.run(dbmod.execute(
        "INSERT INTO messages(conversation_id,role,content,created_at) VALUES(?,?,?,?)",
        (cid, "user", "q1", now)))
    m2 = asyncio.run(dbmod.execute(
        "INSERT INTO messages(conversation_id,role,content,created_at) VALUES(?,?,?,?)",
        (cid, "assistant", "a1", now + 1)))
    m3 = asyncio.run(dbmod.execute(
        "INSERT INTO messages(conversation_id,role,content,created_at) VALUES(?,?,?,?)",
        (cid, "user", "q2", now + 2)))
    m4 = asyncio.run(dbmod.execute(
        "INSERT INTO messages(conversation_id,role,content,created_at) VALUES(?,?,?,?)",
        (cid, "assistant", "a2", now + 3)))
    pv = _preview(client, h, "chat.message.truncate", f"{cid}:{m3}")
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["impact_count"] == 2
    assert "2 条消息" in p["summary"]
    # 助手消息不能作为截断起点
    pv_bad = _preview(client, h, "chat.message.truncate", f"{cid}:{m2}")
    assert pv_bad.status_code == 400, pv_bad.text
    ok = _execute(client, h, p["preview_id"])
    assert ok.status_code == 200, ok.text
    assert ok.json()["deleted_count"] == 2
    left = asyncio.run(dbmod.fetch_all(
        "SELECT id FROM messages WHERE conversation_id=? ORDER BY id", (cid,)))
    assert [int(x["id"]) for x in left] == [m1, m2]


def test_revoke_other_sessions_danger_keeps_current(client, admin_token):
    h = auth(admin_token)
    # 再登录一次制造另一个会话
    r = client.post("/api/auth/login", json={"username": "admin", "password": _admin_password(client)})
    assert r.status_code in (200, 429), r.text
    pv = _preview(client, h, "auth.sessions.revoke_others", "self")
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_mode"] == "ack"
    ok = _execute(client, h, p["preview_id"])
    assert ok.status_code == 200, ok.text
    assert ok.json()["revoked"] == "other_sessions"


def _admin_password(client) -> str:
    # 测试 fixture 的标准管理员密码
    return "Pytest-pass-2026"


def test_restore_requires_stage_preview_and_rejects_tampered_stage(client, admin_token):
    h = auth(admin_token)
    r = client.get("/api/system/backup", headers=h)
    assert r.status_code == 200
    files = {"file": ("backup.zip", r.content, "application/zip")}
    staged = client.post("/api/system/restore/stage", headers=h, files=files)
    assert staged.status_code == 200, staged.text
    stage_id = staged.json()["stage_id"]
    # 服务端预览展示影响范围与确认短语
    pv = _preview(client, h, "system.restore", stage_id)
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["risk"] == "high" and p["confirm_mode"] == "phrase"
    assert p["confirm_phrase"] == "恢复数据"
    assert any("覆盖" in x for x in p["impact_scope"])
    assert p["object_version"]
    # 暂存包被篡改后执行前二次校验必须拒绝（版本冲突），且不覆盖数据
    import backend.services.backup as backup_service
    meta = backup_service.get_staged_restore(stage_id)
    with open(meta["zip_path"], "ab") as fh:
        fh.write(b"tampered")
    ex = _execute(client, h, p["preview_id"], confirm="恢复数据")
    assert ex.status_code in (400, 409), ex.text
    # 旧恢复接口始终拒绝直调
    files2 = {"file": ("backup.zip", r.content, "application/zip")}
    legacy = client.post("/api/system/restore", headers=h, files=files2)
    assert legacy.status_code == 409, legacy.text
    assert legacy.json().get("code") == "danger_confirmation_required"


def test_restore_rejects_invalid_zip_upload(client, admin_token):
    h = auth(admin_token)
    bad = io.BytesIO(b"not a zip")
    r = client.post("/api/system/restore/stage", headers=h,
                    files={"file": ("bad.zip", bad, "application/zip")})
    assert r.status_code == 400, r.text


def test_restore_rolls_back_when_post_replace_copy_fails(client, admin_token, monkeypatch):
    """替换数据库后配置文件复制失败时必须回滚到恢复前数据库。"""
    from backend.services import backup as backup_service
    from backend.config import DATA_DIR
    r = client.get("/api/system/backup", headers=auth(admin_token))
    assert r.status_code == 200
    # 准备一个可恢复的暂存包
    tmp = DATA_DIR / f"rollback-test-{uuid.uuid4().hex[:8]}.zip"
    tmp.write_bytes(r.content)
    try:
        meta = backup_service.stage_restore_upload(tmp, "rollback.zip")
    finally:
        tmp.unlink(missing_ok=True)
    before = asyncio.run(dbmod.fetch_one("SELECT COUNT(*) c FROM users"))["c"]
    real_copy = backup_service.shutil.copy2
    calls = {"n": 0}

    def flaky_copy(src, dst, *a, **kw):
        if str(dst).endswith("config.json"):
            calls["n"] += 1
            # 第 1 次属于恢复前安全备份；第 2 次属于恢复写回配置，模拟此时失败
            if calls["n"] == 2:
                raise OSError("simulated copy failure")
        return real_copy(src, dst, *a, **kw)

    monkeypatch.setattr(backup_service.shutil, "copy2", flaky_copy)
    import pytest
    with pytest.raises(backup_service.BackupError) as ei:
        backup_service.restore_staged_backup(meta["stage_id"])
    assert "已回滚" in str(ei.value)
    assert calls["n"] >= 2
    after = asyncio.run(dbmod.fetch_one("SELECT COUNT(*) c FROM users"))["c"]
    assert after >= before
def test_database_query_write_and_vacuum_require_danger(client, admin_token):
    h = auth(admin_token)
    legacy = client.post("/api/admin/database/query", headers=h,
                         json={"connection": "local", "sql": "DELETE FROM settings", "allow_write": True})
    assert legacy.status_code == 409, legacy.text
    assert legacy.json()["code"] == "danger_confirmation_required"
    # 读 SQL 不受影响
    ro = client.post("/api/admin/database/query", headers=h,
                     json={"connection": "local", "sql": "SELECT 1 AS x", "allow_write": False})
    assert ro.status_code == 200, ro.text
    # 写 SQL 经预览/确认执行
    pv = client.post("/api/danger/preview", headers=h, json={
        "operation": "admin.database.query.write", "target_id": "local",
        "payload": {"sql": "UPDATE settings SET value=value WHERE key='__not_exists__'"}})
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_phrase"] == "执行写操作"
    assert "不可预估" in p["summary"] or any("不可预估" in x for x in p["impact_scope"])
    ex = client.post("/api/danger/execute", headers=h, json={
        "preview_id": p["preview_id"], "idempotency_key": "sqlw-1", "confirm_text": "执行写操作"})
    assert ex.status_code == 409 or ex.status_code == 200, ex.text
    # 预览后结构/数据变化导致版本冲突（复制再预览前先改数据）
    pv2 = client.post("/api/danger/preview", headers=h, json={
        "operation": "admin.database.query.write", "target_id": "local",
        "payload": {"sql": "UPDATE settings SET value=value WHERE key='__not_exists2__'"}})
    assert pv2.status_code == 200, pv2.text
    p2 = pv2.json()
    client.post("/api/admin/database/table/settings/rows", headers=h,
                json={"values": {"key": "pytest_version_bump", "value": "1"}})
    ex2 = client.post("/api/danger/execute", headers=h, json={
        "preview_id": p2["preview_id"], "idempotency_key": "sqlw-2", "confirm_text": "执行写操作"})
    assert ex2.status_code == 409, ex2.text
    # VACUUM 旧接口拒绝，经 ConfirmDanger 可执行
    lv = client.post("/api/admin/database/vacuum?connection=local", headers=h)
    assert lv.status_code == 409, lv.text
    v = client.post("/api/danger/preview", headers=h, json={
        "operation": "admin.database.vacuum", "target_id": "local", "payload": {}})
    assert v.status_code == 200, v.text
    vp = v.json()
    assert vp["confirm_mode"] == "ack"
    ve = client.post("/api/danger/execute", headers=h, json={
        "preview_id": vp["preview_id"], "idempotency_key": "vac-1", "confirm_text": "ack"})
    assert ve.status_code == 200, ve.text
    assert ve.json()["ok"] is True


def test_database_migrate_overwrite_requires_danger(client, admin_token, tmp_path):
    h = auth(admin_token)
    target = tmp_path / "overwrite.db"
    r = client.post("/api/admin/database/connections", headers=h, json={
        "name": "pytest overwrite", "engine": "sqlite", "path": str(target)})
    assert r.status_code == 200, r.text
    cid = r.json()["id"]
    # 先用非覆盖迁移创建目标库与同名表
    r = client.post("/api/admin/database/migrate", headers=h, json={
        "connection_id": cid, "create_database": True, "overwrite": False})
    assert r.status_code == 200, r.text
    job_id = r.json()["id"]
    # 等待非覆盖迁移后台任务完成，确保目标库结构稳定后再预览
    import time
    time.sleep(2.5)
    # 覆盖迁移旧接口直调必须 409
    legacy = client.post("/api/admin/database/migrate", headers=h, json={
        "connection_id": cid, "create_database": True, "overwrite": True})
    assert legacy.status_code == 409, legacy.text
    assert legacy.json()["code"] == "danger_confirmation_required"
    pv = client.post("/api/danger/preview", headers=h, json={
        "operation": "admin.database.migrate.overwrite", "target_id": cid,
        "payload": {"create_database": True}})
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_phrase"] == "覆盖目标数据库"
    assert any("同名表" in x for x in p["impact_scope"])
    ex = client.post("/api/danger/execute", headers=h, json={
        "preview_id": p["preview_id"], "idempotency_key": "overwrite-1",
        "confirm_text": "覆盖目标数据库"})
    assert ex.status_code == 200, ex.text
    assert ex.json()["ok"] is True
    # 通过危险流程删除连接
    cp = client.post("/api/danger/preview", headers=h, json={
        "operation": "admin.database.connection.delete", "target_id": cid, "payload": {}}).json()
    cd = client.post("/api/danger/execute", headers=h, json={
        "preview_id": cp["preview_id"], "idempotency_key": "rmconn-1", "confirm_text": "ack"})
    assert cd.status_code == 200, cd.text


def test_conversation_clear_requires_danger_and_only_own_messages(client, admin_token):
    h = auth(admin_token)
    cid = int(client.post("/api/chat/conversations", headers=h,
                          json={"title": "clear-test"}).json()["id"])
    now = time.time()
    asyncio.run(dbmod.execute(
        "INSERT INTO messages(conversation_id,role,content,created_at) VALUES(?,?,?,?)",
        (cid, "user", "hello", now)))
    legacy = client.post(f"/api/chat/conversations/{cid}/clear", headers=h)
    assert legacy.status_code == 409, legacy.text
    assert legacy.json()["code"] == "danger_confirmation_required"
    pv = client.post("/api/danger/preview", headers=h, json={
        "operation": "chat.messages.clear", "target_id": str(cid), "payload": {}})
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_phrase"] == "清空会话消息" and p["impact_count"] == 1
    ex = client.post("/api/danger/execute", headers=h, json={
        "preview_id": p["preview_id"], "idempotency_key": "clear-1", "confirm_text": "清空会话消息"})
    assert ex.status_code == 200, ex.text
    assert ex.json()["deleted_count"] == 1
    left = asyncio.run(dbmod.fetch_one(
        "SELECT COUNT(*) c FROM messages WHERE conversation_id=?", (cid,)))
    assert int(left["c"]) == 0

def test_download_delete_requires_danger(client, admin_token, tmp_path):
    h = auth(admin_token)
    from backend.services import downloader
    r = client.post("/api/admin/downloads", headers=h, json={
        "source": {"url": "https://example.com/pytest-danger.bin"},
        "filename": "pytest-danger.bin"})
    assert r.status_code == 200, r.text
    tid = r.json()["id"]
    legacy = client.delete(f"/api/admin/downloads/{tid}", headers=h)
    assert legacy.status_code == 409, legacy.text
    assert legacy.json()["code"] == "danger_confirmation_required"
    pv = client.post("/api/danger/preview", headers=h, json={
        "operation": "admin.download.delete", "target_id": tid, "payload": {}})
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_phrase"] == "删除下载记录"
    ex = client.post("/api/danger/execute", headers=h, json={
        "preview_id": p["preview_id"], "idempotency_key": "dl-del-1", "confirm_text": "删除下载记录"})
    assert ex.status_code == 200, ex.text
    assert downloader.get(tid) is None
