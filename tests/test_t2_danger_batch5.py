"""T2 批次 5：模型清理、节点证书、调用记录、登录密钥、企业 Logo、定时任务、本地部署关闭。"""
from __future__ import annotations

import asyncio
import sqlite3
import time
import uuid
from pathlib import Path

from backend.config import DB_PATH, load_config, save_config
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


def _user(client, admin_token):
    name = "t2b5-" + uuid.uuid4().hex[:8]
    r = client.post("/api/users", headers=H(admin_token),
                    json={"username": name, "password": "T2batch5-pass-2026", "role": "user"})
    assert r.status_code == 200, r.text
    r = client.post("/api/auth/login", json={"username": name, "password": "T2batch5-pass-2026"})
    assert r.status_code == 200, r.text
    client.cookies.clear()
    return r.json()["access_token"], r.json()["user"]["id"], name


def _db():
    return sqlite3.connect(str(DB_PATH))


def _cleanup_model(key: str):
    with _db() as db:
        db.execute("DELETE FROM models WHERE key=?", (key,))


def test_model_discard_delete_version_old_routes_and_idempotency(client, admin_token):
    h = H(admin_token)
    key = "pytest-t2b5-" + uuid.uuid4().hex[:6]
    path = Path(load_config()["models_dir"]) / f"{key}.gguf"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * 2048)
    with _db() as db:
        db.execute(
            "INSERT OR REPLACE INTO models(key,label,family,note,filename,total_bytes,repo,fit,sort) "
            "VALUES(?,?,?,?,?,?,?,?,?)", (key, "批次五测试模型", "测试", "", path.name, 2048, "", "unknown", 99))
    try:
        old = client.post(f"/api/models/{key}/discard", headers=h)
        assert old.status_code == 409 and old.json()["code"] == "danger_confirmation_required"
        old = client.delete(f"/api/models/{key}", headers=h)
        assert old.status_code == 409 and old.json()["code"] == "danger_confirmation_required"
        other, _, _ = _user(client, admin_token)
        assert _pv(client, H(other), "admin.model.discard", key).status_code == 403
        pv = _pv(client, h, "admin.model.discard", key)
        assert pv.status_code == 200, pv.text
        p = pv.json()
        assert p["confirm_phrase"] == "删除本地副本" and "批次五测试模型" in p["object_name"]
        assert _ex(client, h, p["preview_id"], "删除").status_code == 400
        # 预览后标签变更 -> 版本冲突，不删除文件
        with _db() as db:
            db.execute("UPDATE models SET label=? WHERE key=?", ("改名", key))
        stale = _ex(client, h, p["preview_id"], p["confirm_phrase"])
        assert stale.status_code == 409 and path.exists()
        pv2 = _pv(client, h, "admin.model.discard", key)
        p2 = pv2.json()
        key_idem = "idem-" + uuid.uuid4().hex
        ok = _ex(client, h, p2["preview_id"], p2["confirm_phrase"], key_idem)
        assert ok.status_code == 200, ok.text
        assert not path.exists()
        replay = _ex(client, h, p2["preview_id"], p2["confirm_phrase"], key_idem)
        assert replay.status_code == 200 and replay.json().get("replayed") is True
        # 本地副本删除后，移出清单需确认且执行成功
        pv3 = _pv(client, h, "admin.model.delete", key)
        assert pv3.status_code == 200, pv3.text
        p3 = pv3.json()
        assert p3["confirm_phrase"] == "移出模型清单"
        assert _ex(client, h, p3["preview_id"], "移出").status_code == 400
        ok3 = _ex(client, h, p3["preview_id"], p3["confirm_phrase"])
        assert ok3.status_code == 200, ok3.text
        with _db() as db:
            assert db.execute("SELECT key FROM models WHERE key=?", (key,)).fetchone() is None
        logs = client.get("/api/admin/audit", headers=h, params={"action": "model.discard"}).json()
        assert any(row.get("target") == key for row in logs["items"])
    finally:
        path.unlink(missing_ok=True)
        _cleanup_model(key)


def test_cleanup_partials_confirm_and_old_route(client, admin_token):
    h = H(admin_token)
    key = "pytest-t2b5-clean-" + uuid.uuid4().hex[:6]
    path = Path(load_config()["models_dir"]) / f"{key}.gguf"
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.write_bytes(b"x" * 64)
    with _db() as db:
        db.execute(
            "INSERT OR REPLACE INTO models(key,label,family,note,filename,total_bytes,repo,fit,sort) "
            "VALUES(?,?,?,?,?,?,?,?,?)", (key, "半截清理测试", "测试", "", path.name, 2048, "", "unknown", 99))
    try:
        old = client.post("/api/models/cleanup-partials", headers=h)
        assert old.status_code == 409 and old.json()["code"] == "danger_confirmation_required"
        pv = _pv(client, h, "models.cleanup.partials", "partials")
        assert pv.status_code == 200, pv.text
        p = pv.json()
        assert p["confirm_phrase"] == "清理半截下载"
        assert any(path.name in line for line in p["impact_scope"])
        assert _ex(client, h, p["preview_id"], "清理").status_code == 400
        ok = _ex(client, h, p["preview_id"], p["confirm_phrase"])
        assert ok.status_code == 200, ok.text
        assert not part.exists()
        assert not path.exists()
    finally:
        part.unlink(missing_ok=True)
        _cleanup_model(key)


def test_cluster_certificate_issue_revoke_confirm(client, admin_token, monkeypatch):
    h = H(admin_token)

    async def fake_register():
        from backend.services import agent_link
        code = agent_link.new_code()["code"]
        return await agent_link.register(
            {"code": code, "name": "t2b5-node-" + uuid.uuid4().hex[:5],
             "inference": "http://127.0.0.1:11434/v1", "version": "0.19.0.0"},
            client_ip="10.20.30.41", tls=True)

    data = asyncio.run(fake_register())
    nid = data["node_id"]
    try:
        assert client.post(f"/api/admin/cluster/nodes/{nid}/certificate", headers=h).status_code == 409
        assert _pv(client, h, "cluster.node.certificate.issue", nid).status_code == 409  # pending
        asyncio.run(__import__("backend.services.agent_link", fromlist=["approve"]).approve(nid))
        # 批准后签发证书绑定 mTLS
        pv = _pv(client, h, "cluster.node.certificate.issue", nid)
        assert pv.status_code == 200, pv.text
        p = pv.json()
        assert p["confirm_phrase"] == "签发节点证书"
        assert _ex(client, h, p["preview_id"], "签发").status_code == 400
        ok = _ex(client, h, p["preview_id"], p["confirm_phrase"])
        assert ok.status_code == 200, ok.text
        out = ok.json()
        assert out.get("bundle_base64") and out.get("filename") == f"workbench-node-{nid}-cert.zip"
        # 旧 DELETE 路由被 409 封堵
        old = client.delete(f"/api/admin/cluster/nodes/{nid}/certificate", headers=h)
        assert old.status_code == 409 and old.json()["code"] == "danger_confirmation_required"
        other, _, _ = _user(client, admin_token)
        assert _pv(client, H(other), "cluster.node.certificate.revoke", nid).status_code == 403
        pv2 = _pv(client, h, "cluster.node.certificate.revoke", nid)
        assert pv2.status_code == 200, pv2.text
        p2 = pv2.json()
        assert p2["confirm_phrase"] == "吊销节点证书"
        ok2 = _ex(client, h, p2["preview_id"], p2["confirm_phrase"])
        assert ok2.status_code == 200, ok2.text
        assert ok2.json()["certificate"]["revoked"] is True
        # 已吊销后再吊销被拒绝
        assert _pv(client, h, "cluster.node.certificate.revoke", nid).status_code == 409
    finally:
        with _db() as db:
            db.execute("DELETE FROM cluster_nodes WHERE id=?", (nid,))


def test_requests_clear_confirm_old_route_and_permission(client, admin_token):
    h = H(admin_token)
    with _db() as db:
        db.execute("INSERT INTO requests(trace_id,user_id,provider,model,status,created_at) "
                   "VALUES(?,?,?,?,?,?)", ("t2b5-old-" + uuid.uuid4().hex[:6], 1, "p", "m", "ok", 100.0))
    old = client.delete("/api/admin/requests?before_days=365", headers=h)
    assert old.status_code == 409 and old.json()["code"] == "danger_confirmation_required"
    other, _, _ = _user(client, admin_token)
    assert _pv(client, H(other), "admin.requests.clear", "requests", {"before_days": 365}).status_code == 403
    pv = _pv(client, h, "admin.requests.clear", "requests", {"before_days": 365})
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_phrase"] == "清理调用记录" and any("365" in x for x in p["impact_scope"])
    assert _ex(client, h, p["preview_id"], "清理").status_code == 400
    ok = _ex(client, h, p["preview_id"], p["confirm_phrase"])
    assert ok.status_code == 200, ok.text
    with _db() as db:
        left = db.execute("SELECT COUNT(*) FROM requests WHERE trace_id LIKE 't2b5-old-%'").fetchone()[0]
        assert left == 0
    # 审计日志仍保留
    logs = client.get("/api/admin/audit", headers=h, params={"action": "admin.requests.clear"}).json()
    assert any(row.get("target") == "before_days=365" for row in logs["items"])


def test_auth_secret_clear_confirm(client, admin_token):
    from backend.services import auth_config, auth_providers
    h = H(admin_token)
    provider, key = "qq", "client_secret"
    old_data = auth_providers._file_settings() or {}
    entry = dict(old_data.get(provider) or {})
    entry[key] = "dummy-secret-value"
    data = dict(old_data)
    data[provider] = entry
    auth_providers.clear_cache() if hasattr(auth_providers, "clear_cache") else None
    # 直接写配置文件（与 auth_config 同一存储）
    p = Path(auth_providers.CONFIG_PATH)
    import json as _json
    p.write_text(_json.dumps(data, ensure_ascii=False), "utf-8")
    try:
        old = client.delete(f"/api/admin/auth-providers/{provider}/secret/{key}", headers=h)
        assert old.status_code == 409 and old.json()["code"] == "danger_confirmation_required"
        pv = _pv(client, h, "admin.auth_secret.clear", f"{provider}:{key}")
        assert pv.status_code == 200, pv.text
        pr = pv.json()
        assert pr["confirm_phrase"] == "清除登录密钥" and "client_secret" in pr["object_name"]
        assert _ex(client, h, pr["preview_id"], "清除").status_code == 400
        ok = _ex(client, h, pr["preview_id"], pr["confirm_phrase"])
        assert ok.status_code == 200, ok.text
        assert not (auth_providers._file_settings().get(provider) or {}).get(key)
        # 已清除后再预览返回 409 目标不存在
        assert _pv(client, h, "admin.auth_secret.clear", f"{provider}:{key}").status_code == 409
    finally:
        p.write_text(_json.dumps(old_data, ensure_ascii=False), "utf-8")


def test_local_deploy_disable_confirm(client, admin_token, monkeypatch):
    from backend.routers import system as system_router
    h = H(admin_token)
    cfg = load_config()
    old_local = cfg.get("local_enabled")
    calls = []

    async def fake_set(body, user):
        calls.append((body.enabled, user.get("id")))
        return {"ok": True, "enabled": False, "started": False, "msg": "本地部署已关闭（测试模拟）"}

    monkeypatch.setattr(system_router, "_set_local_deploy_impl", fake_set)
    cfg["local_enabled"] = True
    save_config(cfg)
    try:
        old = client.post("/api/system/local-deploy", headers=h, json={"enabled": False})
        assert old.status_code == 409 and old.json()["code"] == "danger_confirmation_required"
        other, _, _ = _user(client, admin_token)
        assert _pv(client, H(other), "system.local_deploy.disable", "local-deploy").status_code == 403
        pv = _pv(client, h, "system.local_deploy.disable", "local-deploy")
        assert pv.status_code == 200, pv.text
        p = pv.json()
        assert p["confirm_phrase"] == "关闭本地部署"
        assert _ex(client, h, p["preview_id"], "关闭").status_code == 400
        ok = _ex(client, h, p["preview_id"], p["confirm_phrase"])
        assert ok.status_code == 200, ok.text
        assert calls == [(False, 1)]
        # 开启不拦截
        r = client.post("/api/system/local-deploy", headers=h, json={"enabled": True})
        assert r.status_code != 409
    finally:
        cfg2 = load_config()
        cfg2["local_enabled"] = old_local
        save_config(cfg2)


def test_workbench_task_delete_confirm_ownership_and_replay(client, admin_token):
    h = H(admin_token)
    other, other_id, _ = _user(client, admin_token)
    r = client.post("/api/workbench/tasks", headers=h, json={
        "title": "批次五定时任务", "prompt": "测试", "frequency": "daily", "time_of_day": "09:00", "enabled": True})
    assert r.status_code == 200, r.text
    tid = r.json()["id"]
    try:
        old = client.delete(f"/api/workbench/tasks/{tid}", headers=h)
        assert old.status_code == 409 and old.json()["code"] == "danger_confirmation_required"
        # 其他用户不能预览/执行
        assert _pv(client, H(other), "workbench.task.delete", tid).status_code == 404
        pv = _pv(client, h, "workbench.task.delete", tid)
        assert pv.status_code == 200, pv.text
        p = pv.json()
        assert p["confirm_phrase"] == "删除定时任务" and "批次五定时任务" in p["object_name"]
        assert _ex(client, h, p["preview_id"], "删除").status_code == 400
        key = "idem-" + uuid.uuid4().hex
        ok = _ex(client, h, p["preview_id"], p["confirm_phrase"], key)
        assert ok.status_code == 200, ok.text
        replay = _ex(client, h, p["preview_id"], p["confirm_phrase"], key)
        assert replay.status_code == 200 and replay.json().get("replayed") is True
        with _db() as db:
            assert db.execute("SELECT id FROM scheduled_tasks WHERE id=?", (tid,)).fetchone() is None
    finally:
        with _db() as db:
            db.execute("DELETE FROM scheduled_tasks WHERE id=?", (tid,))
            db.execute("DELETE FROM task_runs WHERE task_id=?", (tid,))


def test_old_routes_all_reject_bearer_bypass(client, admin_token):
    """Bearer 直调也不得绕过 ConfirmDanger。"""
    h = H(admin_token)
    checks = [
        ("delete", "/api/models/dummy-key", {}),
        ("post", "/api/models/dummy-key/discard", {}),
        ("post", "/api/models/cleanup-partials", {}),
        ("post", "/api/admin/cluster/nodes/999999/certificate", {}),
        ("delete", "/api/admin/cluster/nodes/999999/certificate", {}),
        ("delete", "/api/admin/requests?before_days=1", {}),
        ("delete", "/api/admin/auth-providers/qq/secret/client_secret", {}),
        ("delete", "/api/admin/org/logo", {}),
        ("delete", "/api/workbench/tasks/999999", {}),
        ("post", "/api/system/local-deploy", {"json": {"enabled": False}}),
    ]
    for method, path, kw in checks:
        r = client.request(method, path, headers=h, **kw)
        assert r.status_code == 409, (path, r.status_code, r.text)
        assert r.json()["code"] == "danger_confirmation_required", (path, r.json())

def test_retention_update_confirm_guard(client, admin_token):
    from backend.config import load_config, save_config
    from backend.services import retention
    h = H(admin_token)
    old_cfg = dict(load_config())
    old_days = retention.retention_days()
    # 旧 PUT 一律 409
    r = client.put("/api/system/file-retention", headers=h, json={"days": 7})
    assert r.status_code == 409 and r.json()["code"] == "danger_confirmation_required"
    # 普通用户不能预览或执行
    utok, _, _ = _user(client, admin_token)
    uh = H(utok)
    assert _pv(client, uh, "system.retention.update", "file-retention", {"days": 7}).status_code == 403
    try:
        pv = _pv(client, h, "system.retention.update", "file-retention", {"days": 7})
        assert pv.status_code == 200, pv.text
        p = pv.json()
        assert p["confirm_phrase"] == "修改保留策略"
        assert "生成文件保留" in p["object_name"] and "7 天" in p["object_name"]
        assert _ex(client, h, p["preview_id"], "修改").status_code == 400
        # 预览后配置版本变化 -> 409，不改配置
        cfg = dict(load_config()); cfg["generated_file_retention_days"] = 31; save_config(cfg)
        stale = _ex(client, h, p["preview_id"], p["confirm_phrase"])
        assert stale.status_code == 409
        assert retention.retention_days() == 31
        # 重新预览并执行，幂等重放
        pv2 = _pv(client, h, "system.retention.update", "file-retention", {"days": 7})
        p2 = pv2.json()
        key = "idem-" + uuid.uuid4().hex
        ok = _ex(client, h, p2["preview_id"], p2["confirm_phrase"], key)
        assert ok.status_code == 200, ok.text
        assert ok.json()["result"]["days"] == 7
        replay = _ex(client, h, p2["preview_id"], p2["confirm_phrase"], key)
        assert replay.status_code == 200 and replay.json().get("replayed") is True
        with _db() as db:
            row = db.execute("SELECT COUNT(*) FROM audit_logs WHERE action='files.retention.update'").fetchone()
            assert row[0] >= 1
    finally:
        cfg = dict(load_config()); cfg["generated_file_retention_days"] = old_days; save_config(cfg)
    assert old_cfg.get("generated_file_retention_days") == load_config().get("generated_file_retention_days")
