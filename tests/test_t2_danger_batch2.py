"""T2 危险操作迁移批次 2：模板/附件/知识库/媒体清单/媒体素材。"""
from __future__ import annotations

import asyncio
import json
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


def _manifest(slug: str, name: str, version: str = "1.0.0") -> dict:
    return {
        "schema": "workbench.agent/v1", "slug": slug, "name": name,
        "description": "测试模板", "avatar": "🤖", "model": "",
        "system_prompt": "测试提示词", "skills": [], "tools": {},
        "greeting": "", "suggestions": [], "permissions": [],
        "version": version, "license": "MIT",
    }


def test_agent_template_overwrite_confirm_idempotent_and_stale(client, admin_token):
    h = auth(admin_token)
    slug = _uid("tpl-")
    first = _manifest(slug, "旧模板", "1.0.0")
    r = client.post("/api/admin/agent-templates/import", headers=h,
                    json={"source": json.dumps(first, ensure_ascii=False)})
    assert r.status_code == 200, r.text
    old = client.get(f"/api/admin/agent-templates/{slug}", headers=h).json()
    second = _manifest(slug, "新模板", "1.1.0")
    pv = _preview(client, h, "admin.agent_template.import", "overwrite",
                  {"source": json.dumps(second, ensure_ascii=False), "overwrite": True})
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_mode"] == "phrase" and "覆盖" in p["confirm_phrase"]
    assert p["object_version"]

    wrong = _execute(client, h, p["preview_id"], "错误短语")
    assert wrong.status_code == 400
    assert wrong.json()["code"] == "danger_confirm_mismatch"
    # 确认短语输错后预览仍可继续执行
    key = "idem-" + uuid.uuid4().hex
    ok = _execute(client, h, p["preview_id"], p["confirm_phrase"], key)
    assert ok.status_code == 200, ok.text
    cur = client.get(f"/api/admin/agent-templates/{slug}", headers=h).json()
    assert cur["name"] == "新模板" and cur["version"] == "1.1.0"
    replay = _execute(client, h, p["preview_id"], p["confirm_phrase"], key)
    assert replay.status_code == 200, replay.text
    assert replay.json().get("replayed") is True

    # 模板在执行前被修改 -> 版本冲突
    pv2 = _preview(client, h, "admin.agent_template.delete", slug)
    assert pv2.status_code == 200
    from backend.services import agent_templates
    third = _manifest(slug, "再次变更", "1.2.0")
    agent_templates.import_source(json.dumps(third, ensure_ascii=False), overwrite=True)
    pv2_data = pv2.json()
    stale = _execute(client, h, pv2_data["preview_id"], pv2_data["confirm_phrase"])
    assert stale.status_code == 409
    assert stale.json()["code"] == "danger_version_conflict"


def test_media_asset_delete_owner_confirm_side_effect_and_audit(client, admin_token):
    h = auth(admin_token)
    user = asyncio.run(dbmod.fetch_one("SELECT id FROM users WHERE username='admin'"))
    uid = int(user["id"])
    from backend.config import MEDIA_DIR
    name = _uid("asset-") + ".txt"
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    (MEDIA_DIR / name).write_text("media", encoding="utf-8")
    aid = asyncio.run(dbmod.execute(
        "INSERT INTO media_assets(user_id,conversation_id,kind,name,stored_name,url,mime,size,"
        "duration,prompt,model,provider,session_id,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (uid, 0, "image", "测试素材", name, "/api/media/file/" + name, "image/png", 5,
         0, "p", "m", "x", "", 1.0)))
    aid = int(aid)
    assert client.delete(f"/api/media/library/{aid}", headers=h).status_code == 409

    pv = _preview(client, h, "media.asset.delete", str(aid))
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_phrase"] == "删除媒体素材"
    ok = _execute(client, h, p["preview_id"], p["confirm_phrase"])
    assert ok.status_code == 200, ok.text
    assert not (MEDIA_DIR / name).exists()
    assert asyncio.run(dbmod.fetch_one("SELECT id FROM media_assets WHERE id=?", (aid,))) is None
    # 重复删除在预览阶段即 404
    again = _preview(client, h, "media.asset.delete", str(aid))
    assert again.status_code == 404
    logs = client.get("/api/admin/audit", headers=h, params={"action": "media.asset.delete"}).json()
    assert any(row.get("target") == "测试素材" for row in logs["items"])

    # 非本人素材不可删除
    other = asyncio.run(dbmod.execute(
        "INSERT INTO media_assets(user_id,conversation_id,kind,name,stored_name,url,mime,size,"
        "duration,prompt,model,provider,session_id,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (uid + 99999, 0, "file", "别人的素材", "", "/x", "", 0, 0, "", "", "", "", 1.0)))
    denied = _preview(client, h, "media.asset.delete", str(int(other)))
    assert denied.status_code == 404


def test_kb_rechunk_and_media_manifest_bypass_blocked(client, admin_token):
    h = auth(admin_token)
    assert client.post("/api/kb/rechunk", headers=h, json={"confirm": True}).json()["code"] == "danger_confirmation_required"
    from backend.services import media_manifest as mm

    r = client.post("/api/admin/media/manifests/import", headers=h, json={
        "kind": "model", "manifest": {
            "schema": mm.MODEL_SCHEMA, "slug": _uid("m-"), "name": "测试模型",
            "kind": "checkpoint",
            "license": {"name": "MIT", "commercial": True, "url": "https://example.com"},
            "files": [{"name": "a.safetensors", "sha256": "a" * 64, "bytes": 1,
                       "url": "https://example.com/a.safetensors"}],
            "resources": {"vram_gb": 1, "ram_gb": 1, "disk_gb": 1}}})
    assert r.status_code == 200, r.text
    mid = int(r.json()["item"]["id"])
    assert client.delete(f"/api/admin/media/manifests/{mid}", headers=h).status_code == 409
    pv = _preview(client, h, "admin.media.manifest.delete", str(mid))
    assert pv.status_code == 200, pv.text
    p = pv.json()
    ok = _execute(client, h, p["preview_id"], p["confirm_phrase"])
    assert ok.status_code == 200, ok.text
    rows = client.get("/api/admin/media/manifests", headers=h).json()["items"]
    assert all(int(x["id"]) != mid for x in rows)