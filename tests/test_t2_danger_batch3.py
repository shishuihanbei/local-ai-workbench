"""T2 批次 3：更新回滚 / 集群节点与模型池 / 本地平台卸载与清理。"""
from __future__ import annotations

import asyncio
import uuid

from backend import db as dbmod


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


def _uid(prefix: str = "t") -> str:
    return f"{prefix}{uuid.uuid4().hex[:8]}"


def _preview(client, headers, operation: str, target_id: str = "", payload=None):
    return client.post("/api/danger/preview", headers=headers, json={
        "operation": operation, "target_id": str(target_id), "payload": payload or {}})


def _execute(client, headers, preview_id: str, confirm: str, key: str = ""):
    return client.post("/api/danger/execute", headers=headers, json={
        "preview_id": preview_id,
        "idempotency_key": key or ("idem-" + uuid.uuid4().hex),
        "confirm_text": confirm,
    })


def test_update_apply_confirm_idempotent_and_version_conflict(client, admin_token, monkeypatch):
    from backend.services import updater

    h = auth(admin_token)
    state = {"calls": [], "version": "9.8.7", "state": "idle"}
    monkeypatch.setattr(updater, "runtime_support", lambda: {"supported": True})
    monkeypatch.setattr(updater, "get_status", lambda: {"busy": False, "state": state["state"]})
    monkeypatch.setattr(updater, "VERSION", state["version"])

    async def fake_check(force=False):
        return {"has_update": True, "current": state["version"],
                "latest": {"tag": "v9.9.0", "version": "9.9.0"}}

    def fake_start(tag):
        state["calls"].append(tag)
        return True, "已开始更新"

    monkeypatch.setattr(updater, "check_for_update", fake_check)
    monkeypatch.setattr(updater, "start_update", fake_start)

    assert client.post("/api/system/update/apply", headers=h, json={"tag": "v9.9.0"}).status_code == 409
    pv = _preview(client, h, "system.update.apply", "v9.9.0", {"tag": "v9.9.0"})
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_phrase"] == "应用更新"
    assert any("9.8.7" in x and "v9.9.0" in x for x in p["impact_scope"])
    assert any("备份" in x for x in p["impact_scope"])
    wrong = _execute(client, h, p["preview_id"], "错误短语")
    assert wrong.status_code == 400
    assert wrong.json()["code"] == "danger_confirm_mismatch"

    # 预览后运行状态变化 -> 版本冲突
    state["state"] = "applying"
    stale = _execute(client, h, p["preview_id"], p["confirm_phrase"])
    assert stale.status_code == 409
    state["state"] = "idle"
    pv2 = _preview(client, h, "system.update.apply", "v9.9.0", {"tag": "v9.9.0"})
    assert pv2.status_code == 200, pv2.text
    p2 = pv2.json()
    key = "idem-" + uuid.uuid4().hex
    ok = _execute(client, h, p2["preview_id"], p2["confirm_phrase"], key)
    assert ok.status_code == 200, ok.text
    assert ok.json()["ok"] is True and ok.json()["target"] == "v9.9.0"
    replay = _execute(client, h, p2["preview_id"], p2["confirm_phrase"], key)
    assert replay.status_code == 200 and replay.json().get("replayed") is True
    assert state["calls"] == ["v9.9.0"]

    # 目标 tag 与最新版本不符
    bad = _preview(client, h, "system.update.apply", "v0.0.1", {"tag": "v0.0.1"})
    assert bad.status_code == 409
    logs = client.get("/api/admin/audit", headers=h, params={"action": "system.update.apply"}).json()
    assert any(row.get("target") == "v9.9.0" for row in logs["items"])


def test_update_apply_rejects_busy_and_non_update(client, admin_token, monkeypatch):
    from backend.services import updater

    h = auth(admin_token)
    monkeypatch.setattr(updater, "runtime_support", lambda: {"supported": True})
    monkeypatch.setattr(updater, "get_status", lambda: {"busy": True, "state": "applying"})
    busy = _preview(client, h, "system.update.apply", "v9.9.0", {"tag": "v9.9.0"})
    assert busy.status_code == 409

    monkeypatch.setattr(updater, "get_status", lambda: {"busy": False, "state": "idle"})

    async def up_to_date(force=False):
        return {"has_update": False, "current": updater.VERSION,
                "latest": {"tag": "v0.0.0", "version": "0.0.0"}}

    monkeypatch.setattr(updater, "check_for_update", up_to_date)
    none = _preview(client, h, "system.update.apply", "", {})
    assert none.status_code == 400


def test_update_rollback_preview_version_conflict_and_side_effects(client, admin_token, tmp_path, monkeypatch):
    from backend.services import updater

    h = auth(admin_token)
    backup = tmp_path / "app-v0.1.0.zip"
    backup.write_bytes(b"backup-data")
    calls = []
    monkeypatch.setattr(updater, "runtime_support", lambda: {"supported": True})
    monkeypatch.setattr(updater, "get_status", lambda: {"busy": False, "state": "idle"})
    monkeypatch.setattr(updater, "VERSION", "1.0.0")
    monkeypatch.setattr(updater, "_resolve_backup", lambda name: backup if name == backup.name else None)
    monkeypatch.setattr(updater, "_backup_version", lambda p: "0.1.0")

    def fake_rollback(name):
        calls.append(name)
        return True, "已开始回滚", {"version": "0.1.0"}

    monkeypatch.setattr(updater, "start_rollback", fake_rollback)
    assert client.post("/api/system/update/rollback", headers=h, json={"backup": backup.name}).status_code == 409
    assert _preview(client, h, "system.update.rollback", "missing.zip").status_code == 404

    pv = _preview(client, h, "system.update.rollback", backup.name, {"backup": backup.name})
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_phrase"] == "回滚版本"
    assert "1.0.0" in p["summary"] and "0.1.0" in p["summary"]
    assert any("模型" in x or "models" in x for x in p["impact_scope"])
    wrong = _execute(client, h, p["preview_id"], "回滚")
    assert wrong.status_code == 400

    # 预览后备份文件发生变化 -> 版本冲突，不执行回滚
    backup.write_bytes(b"backup-data-changed-size")
    stale = _execute(client, h, p["preview_id"], p["confirm_phrase"])
    assert stale.status_code == 409 and stale.json()["code"] == "danger_version_conflict"
    assert calls == []

    pv2 = _preview(client, h, "system.update.rollback", backup.name, {"backup": backup.name})
    p2 = pv2.json()
    key = "idem-" + uuid.uuid4().hex
    ok = _execute(client, h, p2["preview_id"], p2["confirm_phrase"], key)
    assert ok.status_code == 200, ok.text
    assert ok.json()["ok"] is True
    replay = _execute(client, h, p2["preview_id"], p2["confirm_phrase"], key)
    assert replay.status_code == 200 and replay.json().get("replayed") is True
    assert calls == [backup.name]
    logs = client.get("/api/admin/audit", headers=h, params={"action": "system.update.rollback"}).json()
    assert any(row.get("target") == backup.name for row in logs["items"])


def test_cluster_node_delete_confirm_scope_side_effects_and_audit(client, admin_token):
    h = auth(admin_token)
    node = client.post("/api/admin/cluster/nodes", headers=h, json={
        "name": "t2-node-" + _uid(), "base_url": "http://127.0.0.1:19991/v1"}).json()["node"]
    pool = client.post("/api/admin/cluster/pools", headers=h, json={
        "name": "t2-pool-" + _uid(), "strategy": "round_robin",
        "members": [{"node_id": node["id"], "remote_model": "m", "weight": 1}]}).json()["pool"]
    try:
        assert client.delete(f"/api/admin/cluster/nodes/{node['id']}", headers=h).status_code == 409
        assert _preview(client, h, "cluster.node.delete", "999999").status_code == 404
        pv = _preview(client, h, "cluster.node.delete", str(node["id"]))
        assert pv.status_code == 200, pv.text
        p = pv.json()
        assert p["confirm_phrase"] == "删除节点"
        assert any(pool["name"] in x for x in p["impact_scope"])
        wrong = _execute(client, h, p["preview_id"], "删除")
        assert wrong.status_code == 400

        # 预览后节点被修改 -> 版本冲突
        client.patch(f"/api/admin/cluster/nodes/{node['id']}", headers=h, json={"note": "changed"})
        stale = _execute(client, h, p["preview_id"], p["confirm_phrase"])
        assert stale.status_code == 409 and stale.json()["code"] == "danger_version_conflict"
        assert asyncio.run(dbmod.fetch_one("SELECT id FROM cluster_nodes WHERE id=?", (node["id"],)))

        pv2 = _preview(client, h, "cluster.node.delete", str(node["id"]))
        p2 = pv2.json()
        key = "idem-" + uuid.uuid4().hex
        ok = _execute(client, h, p2["preview_id"], p2["confirm_phrase"], key)
        assert ok.status_code == 200, ok.text
        replay = _execute(client, h, p2["preview_id"], p2["confirm_phrase"], key)
        assert replay.status_code == 200 and replay.json().get("replayed") is True
        assert asyncio.run(dbmod.fetch_one("SELECT id FROM cluster_nodes WHERE id=?", (node["id"],))) is None
        assert not asyncio.run(dbmod.fetch_all("SELECT * FROM cluster_members WHERE node_id=?", (node["id"],)))
        logs = client.get("/api/admin/audit", headers=h, params={"action": "cluster.node.delete"}).json()
        assert any(row.get("target") == str(node["id"]) for row in logs["items"])
    finally:
        _cleanup_cluster(client, h, pool.get("id"), node.get("id"))


def _cleanup_cluster(client, h, pool_id, node_id):
    from tests.conftest import run_danger
    if pool_id and asyncio.run(dbmod.fetch_one("SELECT id FROM cluster_pools WHERE id=?", (pool_id,))):
        run_danger(client, h, "cluster.pool.delete", str(pool_id))
    if node_id and asyncio.run(dbmod.fetch_one("SELECT id FROM cluster_nodes WHERE id=?", (node_id,))):
        run_danger(client, h, "cluster.node.delete", str(node_id))


def test_cluster_pool_delete_confirm_side_effects_and_node_kept(client, admin_token):
    h = auth(admin_token)
    node = client.post("/api/admin/cluster/nodes", headers=h, json={
        "name": "t2-node-" + _uid(), "base_url": "http://127.0.0.1:19992/v1"}).json()["node"]
    pool = client.post("/api/admin/cluster/pools", headers=h, json={
        "name": "t2-pool-" + _uid(), "strategy": "round_robin",
        "members": [{"node_id": node["id"], "remote_model": "m", "weight": 1}]}).json()["pool"]
    try:
        assert client.delete(f"/api/admin/cluster/pools/{pool['id']}", headers=h).status_code == 409
        pv = _preview(client, h, "cluster.pool.delete", str(pool["id"]))
        assert pv.status_code == 200, pv.text
        p = pv.json()
        assert p["confirm_phrase"] == "删除模型池"
        assert p["impact_count"] == 2
        ok = _execute(client, h, p["preview_id"], p["confirm_phrase"])
        assert ok.status_code == 200, ok.text
        assert asyncio.run(dbmod.fetch_one("SELECT id FROM cluster_pools WHERE id=?", (pool["id"],))) is None
        # 节点及其它资源不受影响
        assert asyncio.run(dbmod.fetch_one("SELECT id FROM cluster_nodes WHERE id=?", (node["id"],)))
        logs = client.get("/api/admin/audit", headers=h, params={"action": "cluster.pool.delete"}).json()
        assert any(row.get("target") == str(pool["id"]) for row in logs["items"])
    finally:
        _cleanup_cluster(client, h, pool.get("id"), node.get("id"))


def test_platform_uninstall_confirm_failure_idempotent_and_old_routes(client, admin_token, monkeypatch):
    from backend.routers import system as system_router
    from backend.services import platform_deploy, platform_models

    h = auth(admin_token)
    calls = []
    monkeypatch.setattr(platform_deploy, "get_state", lambda key: {"running": "deploying"})
    assert _preview(client, h, "system.platform.uninstall", "ollama").status_code == 409
    monkeypatch.setattr(platform_deploy, "get_state", lambda key: {"running": None})
    monkeypatch.setattr(platform_deploy, "detect", lambda key: {"managed": True, "installed": True})
    monkeypatch.setattr(system_router, "_invalidate_local_deploy_cache", lambda: None)
    monkeypatch.setattr(platform_models, "invalidate", lambda: None)

    async def fake_uninstall(key):
        calls.append(key)
        return {"ok": True, "msg": f"已卸载 {key}"}

    monkeypatch.setattr(platform_deploy, "uninstall", fake_uninstall)
    assert client.post("/api/system/local-platforms/ollama/uninstall", headers=h).status_code == 409
    pv = _preview(client, h, "system.platform.uninstall", "ollama")
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_phrase"] == "卸载平台"
    assert any("模型" in x for x in p["impact_scope"])
    wrong = _execute(client, h, p["preview_id"], "卸载")
    assert wrong.status_code == 400
    key = "idem-" + uuid.uuid4().hex
    ok = _execute(client, h, p["preview_id"], p["confirm_phrase"], key)
    assert ok.status_code == 200, ok.text
    replay = _execute(client, h, p["preview_id"], p["confirm_phrase"], key)
    assert replay.status_code == 200 and replay.json().get("replayed") is True
    assert calls == ["ollama"]
    logs = client.get("/api/admin/audit", headers=h, params={"action": "system.platform.uninstall"}).json()
    assert any(row.get("target") == "ollama" for row in logs["items"])

    # 卸载失败向上暴露 409，不虚报成功
    async def fail_uninstall(k):
        return {"ok": False, "msg": "stop failed"}

    monkeypatch.setattr(platform_deploy, "uninstall", fail_uninstall)
    pv3 = _preview(client, h, "system.platform.uninstall", "ollama")
    p3 = pv3.json()
    failed = _execute(client, h, p3["preview_id"], p3["confirm_phrase"])
    assert failed.status_code == 409
    # 已执行失败后同一预览不能重复执行
    again = _execute(client, h, p3["preview_id"], p3["confirm_phrase"])
    assert again.status_code in (400, 409)


def test_platform_cleanup_confirm_and_old_route(client, admin_token, monkeypatch):
    from backend.services import platform_deploy

    h = auth(admin_token)
    assert client.post("/api/system/local-platforms/ollama/cleanup", headers=h).status_code == 409
    dry = []

    def fake_cleanup(unused=False, dry_run=False):
        dry.append((unused, dry_run))
        if dry_run:
            return {"ok": True, "count": 2, "bytes": 2048, "files": ["a-partial", "b-partial"],
                    "msg": "找到 2 个孤儿分片"}
        return {"ok": True, "count": 2, "bytes": 2048, "files": [], "msg": "已清理 2 个分片"}

    monkeypatch.setattr(platform_deploy, "cleanup_orphan_partials", fake_cleanup)
    pv = _preview(client, h, "system.platform.ollama.cleanup", "orphan")
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_phrase"] == "清理下载分片"
    assert p["impact_count"] == 2
    assert dry == [(False, True)]
    assert _execute(client, h, p["preview_id"], "清理").status_code == 400
    ok = _execute(client, h, p["preview_id"], p["confirm_phrase"])
    assert ok.status_code == 200, ok.text
    assert dry[-1] == (False, False)
    logs = client.get("/api/admin/audit", headers=h, params={"action": "system.platform.ollama.cleanup"}).json()
    assert logs["items"]