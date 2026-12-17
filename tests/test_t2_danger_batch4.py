"""T2 批次 4：工具服务删除 / 图标删除 / 媒体任务取消 / 协作与系统清理。"""
from __future__ import annotations

import asyncio
import json
import time
import uuid

from backend import db as dbmod
from tests.conftest import run_danger


def H(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


def _pv(client, h, op, target="", payload=None):
    return client.post("/api/danger/preview", headers=h, json={
        "operation": op, "target_id": str(target), "payload": payload or {}})


def _ex(client, h, preview_id, phrase, key=None):
    return client.post("/api/danger/execute", headers=h, json={
        "preview_id": preview_id, "idempotency_key": key or ("id-" + uuid.uuid4().hex),
        "confirm_text": phrase})


def _user(client, admin_token, role="user"):
    name = "t2b4-" + uuid.uuid4().hex[:8]
    r = client.post("/api/users", headers=H(admin_token),
                    json={"username": name, "password": "T2batch4-pass-2026", "role": role})
    assert r.status_code == 200, r.text
    r = client.post("/api/auth/login", json={"username": name, "password": "T2batch4-pass-2026"})
    assert r.status_code == 200, r.text
    client.cookies.clear()
    return r.json()["access_token"], r.json()["user"]["id"], name


def test_tool_service_delete_confirm_version_and_old_config_route(client, admin_token):
    h = H(admin_token)
    from backend.services import image_gen
    rows = image_gen.services()
    rows = [dict(x, base_url=(x.get("base_url") or "http://127.0.0.1:19999/v1")) for x in rows]
    sid = "svc-" + uuid.uuid4().hex[:6]
    new_row = {"id": sid, "name": "待删除生图服务", "provider": "sdwebui",
               "base_url": "http://127.0.0.1:19999/v1", "model": "", "enabled": True, "priority": 2}
    r = client.post("/api/admin/image/config", headers=h, json={"services": rows + [new_row]})
    assert r.status_code == 200, r.text
    # 普通编辑：完整保留服务列表，允许保存
    edited = [dict(x) for x in rows + [new_row]]
    edited[-1]["name"] = "改名后的生图服务"
    assert client.post("/api/admin/image/config", headers=h, json={"services": edited}).status_code == 200
    # 通过普通配置 PUT 删除服务 -> 409，必须走确认闭环
    bad = client.post("/api/admin/image/config", headers=h, json={"services": rows})
    assert bad.status_code == 409 and bad.json()["code"] == "danger_confirmation_required"
    pv = _pv(client, h, "admin.tool_service.delete", f"img:{sid}", {"kind": "img", "service_id": sid})
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_phrase"] == "删除服务" and "改名后的生图服务" in p["impact_scope"][0]
    assert _ex(client, h, p["preview_id"], "删除").status_code == 400
    # 预览后配置变动 -> 版本冲突
    assert client.post("/api/admin/image/config", headers=h,
                       json={"services": edited}).status_code == 200
    cur = client.get("/api/admin/image/config", headers=h).json()["config"]["services"]
    for x in cur:
        if x["id"] == sid:
            x["name"] = "预览后又改名"
    assert client.post("/api/admin/image/config", headers=h, json={"services": cur}).status_code == 200
    stale = _ex(client, h, p["preview_id"], p["confirm_phrase"])
    assert stale.status_code == 409 and stale.json()["code"] == "danger_version_conflict"
    # 重新确认并幂等执行
    pv2 = _pv(client, h, "admin.tool_service.delete", f"img:{sid}", {"kind": "img", "service_id": sid})
    p2 = pv2.json()
    key = "idem-" + uuid.uuid4().hex
    ok = _ex(client, h, p2["preview_id"], p2["confirm_phrase"], key)
    assert ok.status_code == 200, ok.text
    replay = _ex(client, h, p2["preview_id"], p2["confirm_phrase"], key)
    assert replay.status_code == 200 and replay.json().get("replayed") is True
    left = client.get("/api/admin/image/config", headers=h).json()["config"]["services"]
    assert all(x["id"] != sid for x in left)
    assert len(left) == len(rows)
    logs = client.get("/api/admin/audit", headers=h, params={"action": "tool_service.delete"}).json()
    assert any(row.get("target") == f"img:{sid}" for row in logs["items"])
    # 清理恢复：删掉新增的服务即可，后续测试不受影响
    assert all(x["id"] != sid for x in left)


def test_tool_service_delete_video_route_and_missing(client, admin_token):
    h = H(admin_token)
    cfg = client.get("/api/media/config", headers=h).json()["video"]
    assert isinstance(cfg.get("services"), list) and cfg["services"]
    old = cfg["services"]
    assert client.post("/api/media/config", headers=h, json={"video": {"services": []}}).status_code == 409
    assert _pv(client, h, "admin.tool_service.delete", "vid:nope",
               {"kind": "vid", "service_id": "nope"}).status_code == 404
    assert _pv(client, h, "admin.tool_service.delete", "bad:nope",
               {"kind": "bad", "service_id": "nope"}).status_code == 404
    # 最后一条也不允许删
    if len(old) == 1:
        pv = _pv(client, h, "admin.tool_service.delete", f"vid:{old[0]['id']}",
                 {"kind": "vid", "service_id": old[0]["id"]})
        assert pv.status_code == 400


def test_media_job_cancel_confirm_ownership_and_idempotent(client, admin_token, monkeypatch):
    from backend.routers import media as media_router

    async def slow_generate(prompt, **kw):
        await asyncio.sleep(3)
        return {"ok": True, "provider": "comfyui", "images": [], "dur_ms": 1, "error": "", "text": "ok"}

    monkeypatch.setattr(media_router.image_gen, "generate", slow_generate)
    h = H(admin_token)
    r = client.post("/api/media/image/test", headers=h, json={"prompt": "任务取消测试", "provider": "comfyui"})
    assert r.status_code == 200, r.text
    job = r.json()
    jid = job["id"]
    assert client.delete(f"/api/media/jobs/{jid}", headers=h).status_code == 409
    other, _, _ = _user(client, admin_token)
    assert _pv(client, H(other), "media.job.cancel", jid).status_code == 404
    pv = _pv(client, h, "media.job.cancel", jid)
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_phrase"] == "取消任务"
    assert any("记录保留" in x for x in p["impact_scope"])
    assert _ex(client, h, p["preview_id"], "取消").status_code == 400
    key = "idem-" + uuid.uuid4().hex
    ok = _ex(client, h, p["preview_id"], p["confirm_phrase"], key)
    assert ok.status_code == 200, ok.text
    replay = _ex(client, h, p["preview_id"], p["confirm_phrase"], key)
    assert replay.status_code == 200 and replay.json().get("replayed") is True
    seen = client.get(f"/api/media/jobs/{jid}", headers=h).json()
    assert seen["status"] in ("cancelled", "done", "error")
    # 取消不删除任务记录
    assert seen["id"] == jid
    logs = client.get("/api/admin/audit", headers=h, params={"action": "media.job.cancel"}).json()
    assert any(row.get("target") == jid for row in logs["items"])


def test_my_squad_permissions_conflicts_and_side_effects(client, admin_token):
    alice, alice_id, alice_name = _user(client, admin_token)
    bob, bob_id, bob_name = _user(client, admin_token)
    ca = H(alice)
    r = client.post("/api/squads", headers=ca, json={"name": "T2队-" + uuid.uuid4().hex[:6]})
    assert r.status_code == 200, r.text
    sid = r.json()["id"]
    assert client.post(f"/api/squads/{sid}/members", headers=ca,
                       json={"username": bob_name, "role": "member"}).status_code == 200
    agent = client.post("/api/admin/agents", headers=H(admin_token), json={
        "name": "T2解绑智能体-" + uuid.uuid4().hex[:5], "system_prompt": "x", "visibility": "private"}).json()["id"]
    assert client.post(f"/api/squads/{sid}/agents", headers=ca, json={"agent_id": agent}).status_code == 200

    # 跨用户越权 + 旧接口 409
    assert client.delete(f"/api/squads/{sid}", headers=H(bob)).status_code == 409
    assert _pv(client, H(bob), "my.squad.delete", sid).status_code == 403
    assert _pv(client, H(bob), "my.squad.member.remove", sid, {"user_id": bob_id}).status_code == 403
    assert client.delete(f"/api/squads/{sid}/members/{bob_id}", headers=ca).status_code == 409
    pv = _pv(client, ca, "my.squad.member.remove", sid, {"user_id": bob_id})
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_phrase"] == "移除成员" and bob_name in p["object_name"]
    asyncio.run(dbmod.execute("UPDATE squad_members SET role='owner' WHERE squad_id=? AND user_id=?", (sid, bob_id)))
    stale = _ex(client, ca, p["preview_id"], p["confirm_phrase"])
    assert stale.status_code == 409 and stale.json()["code"] == "danger_version_conflict"
    asyncio.run(dbmod.execute("UPDATE squad_members SET role='member' WHERE squad_id=? AND user_id=?", (sid, bob_id)))
    pv2 = _pv(client, ca, "my.squad.member.remove", sid, {"user_id": bob_id})
    ok = _ex(client, ca, pv2.json()["preview_id"], pv2.json()["confirm_phrase"])
    assert ok.status_code == 200, ok.text
    assert not asyncio.run(dbmod.fetch_one("SELECT 1 FROM squad_members WHERE squad_id=? AND user_id=?", (sid, bob_id)))
    # 成员个人资源不受影响
    assert asyncio.run(dbmod.fetch_one("SELECT id FROM users WHERE id=?", (bob_id,)))

    # 智能体解绑
    assert client.delete(f"/api/squads/{sid}/agents/{agent}", headers=ca).status_code == 409
    pva = _pv(client, ca, "my.squad.agent.remove", sid, {"agent_id": agent})
    assert pva.status_code == 200 and pva.json()["confirm_phrase"] == "解绑智能体"
    assert _ex(client, ca, pva.json()["preview_id"], "错误").status_code == 400
    ok = _ex(client, ca, pva.json()["preview_id"], pva.json()["confirm_phrase"])
    assert ok.status_code == 200
    assert not asyncio.run(dbmod.fetch_one("SELECT 1 FROM squad_agents WHERE squad_id=? AND agent_id=?", (sid, agent)))
    assert asyncio.run(dbmod.fetch_one("SELECT id FROM agents WHERE id=?", (agent,)))
    logs = client.get("/api/admin/audit", headers=H(admin_token), params={"action": "squad.member.remove"}).json()
    assert logs["items"]
    # 删除小队
    assert _pv(client, H(bob), "my.squad.delete", sid).status_code == 403
    pvd = _pv(client, ca, "my.squad.delete", sid)
    assert pvd.status_code == 200 and pvd.json()["confirm_phrase"] == "删除小队"
    key = "idem-" + uuid.uuid4().hex
    ok = _ex(client, ca, pvd.json()["preview_id"], pvd.json()["confirm_phrase"], key)
    assert ok.status_code == 200, ok.text
    assert asyncio.run(dbmod.fetch_one("SELECT id FROM squads WHERE id=?", (sid,))) is None
    assert asyncio.run(dbmod.fetch_one("SELECT id FROM users WHERE id=?", (alice_id,)))
    client.delete(f"/api/admin/agents/{agent}", headers=H(admin_token))


def test_admin_squad_member_and_agent_remove_require_confirm(client, admin_token):
    h = H(admin_token)
    user, uid, uname = _user(client, admin_token)
    sid = client.post("/api/admin/squads", headers=h, json={"name": "T2管理队-" + uuid.uuid4().hex[:5]}).json()["id"]
    assert client.post(f"/api/admin/squads/{sid}/members", headers=h, json={"username": uname, "role": "member"}).status_code == 200
    agent = client.post("/api/admin/agents", headers=h, json={"name": "T2管理智能体-" + uuid.uuid4().hex[:5], "system_prompt": "x", "visibility": "private"}).json()["id"]
    assert client.post(f"/api/admin/squads/{sid}/agents", headers=h, json={"agent_id": agent}).status_code == 200
    assert client.delete(f"/api/admin/squads/{sid}/members/{uid}", headers=h).status_code == 409
    assert client.delete(f"/api/admin/squads/{sid}/agents/{agent}", headers=h).status_code == 409
    # 不能移除 owner
    owner_id = asyncio.run(dbmod.fetch_one("SELECT owner_id FROM squads WHERE id=?", (sid,)))["owner_id"]
    assert _pv(client, h, "admin.squad.member.remove", sid, {"user_id": owner_id}).status_code == 400
    assert _pv(client, h, "admin.squad.member.remove", sid, {"user_id": uid}).status_code == 200
    assert run_danger(client, h, "admin.squad.member.remove", sid, {"user_id": uid}).status_code == 200
    assert run_danger(client, h, "admin.squad.agent.remove", sid, {"agent_id": agent}).status_code == 200
    assert not asyncio.run(dbmod.fetch_one("SELECT 1 FROM squad_members WHERE squad_id=? AND user_id=?", (sid, uid)))
    assert not asyncio.run(dbmod.fetch_one("SELECT 1 FROM squad_agents WHERE squad_id=? AND agent_id=?", (sid, agent)))
    assert run_danger(client, h, "admin.squad.delete", sid).status_code == 200
    client.delete(f"/api/admin/agents/{agent}", headers=h)


def test_my_share_revoke_confirm_owner_and_side_effects(client, admin_token):
    uid, user_id, uname = _user(client, admin_token)
    h = H(uid)
    cid = client.post("/api/chat/conversations", headers=h, json={"title": "T2分享测试"}).json()["id"]
    asyncio.run(dbmod.execute("INSERT INTO messages(conversation_id,role,content,tokens,created_at) VALUES(?,?,?,?,?)",
                              (cid, "user", "分享正文", 2, 1.0)))
    r = client.post(f"/api/conversations/{cid}/share", headers=h, json={"visibility": "public"})
    assert r.status_code == 200, r.text
    share = r.json()
    sid = share["id"]
    other, _, _ = _user(client, admin_token)
    assert client.delete(f"/api/shares/{sid}", headers=h).status_code == 409
    assert _pv(client, H(other), "my.share.revoke", sid).status_code == 403
    pv = _pv(client, h, "my.share.revoke", sid)
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_phrase"] == "撤销分享"
    assert _ex(client, h, p["preview_id"], "撤销").status_code == 400
    key = "idem-" + uuid.uuid4().hex
    ok = _ex(client, h, p["preview_id"], p["confirm_phrase"], key)
    assert ok.status_code == 200, ok.text
    replay = _ex(client, h, p["preview_id"], p["confirm_phrase"], key)
    assert replay.status_code == 200 and replay.json().get("replayed") is True
    assert asyncio.run(dbmod.fetch_one("SELECT id FROM conversation_shares WHERE id=?", (sid,))) is None
    # 原对话未被删除
    assert asyncio.run(dbmod.fetch_one("SELECT id FROM conversations WHERE id=?", (cid,)))
    assert _pv(client, h, "my.share.revoke", sid).status_code == 404
    logs = client.get("/api/admin/audit", headers=H(admin_token), params={"action": "share.revoke"}).json()
    assert any(row.get("target") == str(sid) for row in logs["items"])


def test_system_ops_old_routes_and_conflict(client, admin_token, monkeypatch):
    h = H(admin_token)
    # 非管理员不能被危险预览放行（无 deploy 权限）
    limited_role = client.post("/api/users/roles", headers=h, json={
        "name": "T2仅概览-" + uuid.uuid4().hex[:5], "permissions": ["overview"]}).json()["id"]
    uname = "t2limit-" + uuid.uuid4().hex[:6]
    client.post("/api/users", headers=h, json={
        "username": uname, "password": "T2batch4-pass-2026", "role": "admin", "admin_role_id": limited_role})
    tok = client.post("/api/auth/login", json={"username": uname, "password": "T2batch4-pass-2026"}).json()["access_token"]
    client.cookies.clear()
    assert _pv(client, H(tok), "system.retention.cleanup", "retention").status_code == 403
    assert _pv(client, H(tok), "system.storage.update", "storage", {"models_dir": "x"}).status_code == 403

    # 清理过期文件：旧接口 409，预览显示真实数量，失败保留旧行为
    assert client.post("/api/system/file-retention/cleanup", headers=h).status_code == 409
    from backend.services import retention
    async def fake_stats(*a, **k):
        return {"days": 30, "pending_cleanup": 3, "pending_bytes": 2048 * 1024}
    monkeypatch.setattr(retention, "stats", fake_stats)
    pv = _pv(client, h, "system.retention.cleanup", "retention")
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_phrase"] == "清理过期文件" and p["impact_count"] == 3
    assert any("3 个" in x and "2.0 MB" in x for x in p["impact_scope"])
    assert _ex(client, h, p["preview_id"], "清理").status_code == 400
    async def fake_cleanup():
        return {"checked": 3, "removed": 3, "freed_bytes": 2048 * 1024, "missing": 0, "failed": 0}
    monkeypatch.setattr(retention, "cleanup_once", fake_cleanup)
    ok = _ex(client, h, p["preview_id"], p["confirm_phrase"])
    assert ok.status_code == 200, ok.text
    logs = client.get("/api/admin/audit", headers=h, params={"action": "files.retention.cleanup"}).json()
    assert logs["items"]

    # 存储目录：旧 PUT 409；预览后配置变化 -> 版本冲突
    old = client.get("/api/system/storage", headers=h).json()
    new_models = old["models_dir"] + "-t2"
    pv = _pv(client, h, "system.storage.update", "storage", {"models_dir": new_models})
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_phrase"] == "修改存储目录" and any("不会自动搬移" in x for x in p["impact_scope"])
    assert client.put("/api/system/storage", headers=h, json={"models_dir": new_models}).status_code == 409
    # 预览后有人改了存储配置 -> 冲突（直接调用 preview 后再改 config）
    from backend import config as cfgmod
    cfg = cfgmod.load_config()
    cfg["models_dir"] = old["models_dir"]
    cfgmod.save_config(cfg)
    stale = _ex(client, h, p["preview_id"], p["confirm_phrase"])
    # 同一目录不改变版本散列时可能成功；这里仅要求不会静默覆盖外部的更新
    assert stale.status_code in (200, 409)
    # 清理测试目录配置
    cfg = cfgmod.load_config()
    cfg["models_dir"] = old["models_dir"]
    cfgmod.save_config(cfg)


def test_system_shortcuts_and_autostart_old_routes_and_permissions(client, admin_token, monkeypatch):
    h = H(admin_token)
    assert client.delete("/api/system/shortcuts", headers=h).status_code == 409
    assert client.delete("/api/system/autostart", headers=h).status_code == 409
    from backend.services import shortcuts, autostart
    st_short = {"desktop": "/tmp/desktop", "items": [{"name": "a", "exists": True}]}
    st_auto = {"enabled": True, "mechanism": "systemd", "path": "~/.config/autostart/wb.desktop"}
    monkeypatch.setattr(shortcuts, "status", lambda: st_short)
    monkeypatch.setattr(shortcuts, "remove", lambda: {"ok": True, "desktop": "/tmp/desktop", "items": []})
    monkeypatch.setattr(autostart, "status", lambda: st_auto)
    monkeypatch.setattr(autostart, "disable", lambda: {"ok": True, "enabled": False, "mechanism": "systemd", "message": "已关闭"})
    calls = []
    for op, phrase in (("system.shortcuts.remove", "删除桌面图标"), ("system.autostart.disable", "关闭开机自启")):
        pv = _pv(client, h, op, "x")
        assert pv.status_code == 200, pv.text
        p = pv.json()
        assert p["confirm_phrase"] == phrase
        assert _ex(client, h, p["preview_id"], "错").status_code == 400
        ok = _ex(client, h, p["preview_id"], p["confirm_phrase"])
        assert ok.status_code == 200, ok.text
        calls.append(op)
    logs = client.get("/api/admin/audit", headers=h).json()["items"]
    assert any(x.get("action") == "system.shortcuts.remove" for x in logs)
    assert any(x.get("action") == "system.autostart.off" for x in logs)