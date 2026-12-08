"""精选文生图工作流：内置清单体检、预检门禁、统一走下载器、挂到生图面板。

原则：内置不等于免检；硬件跑不动就不下载；模型没下完不许启用。
"""
from __future__ import annotations

import json
import sqlite3

import pytest

from backend.config import DATA_DIR
from backend.services import image_gen, media_center, media_curated, media_manifest

AUTH = lambda token: {"Authorization": "Bearer " + token}


def _hw(vram_mb: int, gpu: bool = True, ram_total: float = 32.0):
    gpus = [{"id": "gpu0", "name": "test-gpu", "kind": "discrete", "vram_mb": vram_mb}] if gpu else []
    return {"gpus": gpus, "vram_mb": vram_mb if gpu else 0,
            "ram_free_gb": ram_total * 0.75, "ram_total_gb": ram_total,
            "note": "" if gpu else "没有检测到可用显卡，只能走云端或 CPU"}


@pytest.fixture
def keep_config():
    """配置是被夹在整个测试套件共用的数据目录里的，写完必须还原，别污染别的用例。"""
    from backend import config as config_mod
    backup = config_mod.CONFIG_PATH.read_text("utf-8") if config_mod.CONFIG_PATH.exists() else None
    yield
    if backup is None:
        config_mod.CONFIG_PATH.unlink(missing_ok=True)
    else:
        config_mod.CONFIG_PATH.write_text(backup, "utf-8")
    config_mod._CONFIG_CACHE = (0.0, {})   # 直接写文件绕过了 save_config，缓存要手动失效


def _set_center(value: bool):
    con = sqlite3.connect(DATA_DIR / "workbench.db")
    try:
        con.execute(
            "INSERT INTO settings(key,value) VALUES('media.center_enabled',?)"
            " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            ("1" if value else "0",))
        con.commit()
    finally:
        con.close()


def _manifest_row(kind: str, slug: str):
    con = sqlite3.connect(DATA_DIR / "workbench.db")
    try:
        return con.execute("SELECT status, manifest_json FROM media_manifests WHERE kind=? AND slug=?",
                           (kind, slug)).fetchone()
    finally:
        con.close()


def test_self_check_passes():
    r = media_curated.self_check()
    assert r["ok"], r["problems"]


def test_workflow_only_uses_core_nodes_and_no_paths():
    """内置工作流不能有 custom node、写死路径或联网输入，否则体检不通过。"""
    insp = media_manifest.inspect_workflow(media_curated.WORKFLOW["workflow"])
    assert insp["unknown_nodes"] == []
    assert insp["paths"] == []
    assert insp["network"] == []
    assert insp["ok"] is True
    assert "SaveImage" in insp["nodes"]


def test_model_manifest_is_consistent():
    normalized = media_manifest.normalize_model(media_curated.MODEL)
    file = normalized["files"][0]
    assert file["name"] == media_curated.CKPT_FILE
    assert file["sha256"] == media_curated.CKPT_SHA256
    assert file["bytes"] == media_curated.CKPT_BYTES
    assert file["url"].startswith("https://")
    assert normalized["license"]["name"]


def test_template_renders_real_values():
    """模板里的占位符必须能被 image_gen 的渲染逻辑填掉，不能把 {{prompt}} 发给 ComfyUI。"""
    payload = image_gen.render_workflow(
        media_curated.template_text(), prompt="一只橘猫", negative="模糊",
        width=512, height=768, steps=24, ckpt=media_curated.CKPT_FILE)
    assert payload is not None
    graph = payload["prompt"]
    assert graph["6"]["inputs"]["text"] == "一只橘猫"
    assert graph["7"]["inputs"]["text"] == "模糊"
    assert graph["5"]["inputs"]["width"] == 512
    assert graph["5"]["inputs"]["height"] == 768
    assert graph["3"]["inputs"]["steps"] == 24
    assert graph["4"]["inputs"]["ckpt_name"] == media_curated.CKPT_FILE


def test_state_reports_fit_and_path(monkeypatch):
    monkeypatch.setattr(media_center, "_hardware", lambda: _hw(984))
    data = media_curated.state()
    assert data["fit"]["level"] in ("ok", "warn")
    assert data["ready"] is False
    assert data["model"]["filename"] == media_curated.CKPT_FILE
    assert str(data["file"]["path"]).endswith(media_curated.CKPT_FILE)


def test_state_blocks_on_weak_card(monkeypatch):
    monkeypatch.setattr(media_center, "_hardware", lambda: _hw(984))
    data = media_curated.state()
    # 984MB 对 512 档是 warn；完全没有显卡才是 block
    monkeypatch.setattr(media_center, "_hardware", lambda: _hw(0, gpu=False))
    assert media_curated.state()["fit"]["level"] == "block"


def test_prepare_refused_when_center_off(client, admin_token, monkeypatch):
    _set_center(False)
    r = client.post("/api/media/curated/prepare", headers=AUTH(admin_token), json={})
    assert r.status_code == 400
    assert r.json()["code"] == "media_center_disabled"


def test_prepare_refused_when_hardware_too_weak(client, admin_token, monkeypatch):
    _set_center(True)
    monkeypatch.setattr(media_center, "_hardware", lambda: _hw(0, gpu=False))
    monkeypatch.setattr(media_curated, "_task_for_dest", lambda: None)
    r = client.post("/api/media/curated/prepare", headers=AUTH(admin_token), json={})
    assert r.status_code == 409
    assert r.json()["code"] == "media_model_not_fit"
    assert "跑不动" in r.json()["detail"]


def test_prepare_goes_through_unified_downloader(client, admin_token, monkeypatch):
    _set_center(True)
    monkeypatch.setattr(media_center, "_hardware", lambda: _hw(8192))
    monkeypatch.setattr(media_curated, "_ready", lambda: False)
    monkeypatch.setattr(media_curated, "_task_for_dest", lambda: None)
    seen: dict = {}

    def fake_create(source, dest, name="", sha256=""):
        seen.update({"source": source, "dest": dest, "name": name, "sha256": sha256})
        return {"id": "dl1", "state": "queued", "done": 0, "total": 0}

    monkeypatch.setattr(media_curated.downloader, "create", fake_create)
    r = client.post("/api/media/curated/prepare", headers=AUTH(admin_token), json={})
    assert r.status_code == 200, r.text
    assert seen["name"] == media_curated.CKPT_FILE
    assert seen["sha256"] == media_curated.CKPT_SHA256
    assert seen["source"]["url"].startswith("https://")
    assert seen["dest"].endswith("checkpoints\\" + media_curated.CKPT_FILE) or \
        seen["dest"].endswith("checkpoints/" + media_curated.CKPT_FILE)

    model_row = _manifest_row("model", media_curated.MODEL_SLUG)
    wf_row = _manifest_row("workflow", media_curated.SLUG)
    assert model_row and model_row[0] == "enabled"
    assert wf_row and wf_row[0] == "enabled"
    assert json.loads(wf_row[1])["slug"] == media_curated.SLUG


def test_prepare_does_not_start_twice(client, admin_token, monkeypatch):
    _set_center(True)
    monkeypatch.setattr(media_center, "_hardware", lambda: _hw(8192))
    monkeypatch.setattr(media_curated, "_ready", lambda: False)
    monkeypatch.setattr(media_curated, "_task_for_dest",
                        lambda: {"id": "dl2", "state": "running", "done": 100, "total": 500})

    def boom(*a, **kw):
        raise AssertionError("已经在下载的任务不该再建一条")

    monkeypatch.setattr(media_curated.downloader, "create", boom)
    r = client.post("/api/media/curated/prepare", headers=AUTH(admin_token), json={})
    assert r.status_code == 200
    assert "已经在下载" in r.json()["note"]


def test_apply_refused_before_model_ready(client, admin_token, monkeypatch):
    monkeypatch.setattr(media_curated, "_ready", lambda: False)
    r = client.post("/api/media/curated/apply", headers=AUTH(admin_token), json={})
    assert r.status_code == 409
    assert r.json()["code"] == "media_model_missing"


def test_apply_adds_comfy_service_as_fixed(client, admin_token, monkeypatch, keep_config):
    monkeypatch.setattr(media_curated, "_ready", lambda: True)
    r = client.post("/api/media/curated/apply", headers=AUTH(admin_token), json={})
    assert r.status_code == 200, r.text
    cfg = image_gen.public()
    assert cfg["mode"] == "fixed"
    assert cfg["fixed_id"] == "svc-comfy-local"
    row = next(s for s in cfg["services"] if s["id"] == "svc-comfy-local")
    assert row["provider"] == "comfyui"
    assert row["ckpt"] == media_curated.CKPT_FILE
    assert "{{prompt}}" in row["workflow"]
    assert row["size"] == "512x512"


def test_apply_is_idempotent(client, admin_token, monkeypatch, keep_config):
    monkeypatch.setattr(media_curated, "_ready", lambda: True)
    client.post("/api/media/curated/apply", headers=AUTH(admin_token), json={})
    client.post("/api/media/curated/apply", headers=AUTH(admin_token), json={})
    cfg = image_gen.public()
    hits = [s for s in cfg["services"] if s["id"] == "svc-comfy-local"]
    assert len(hits) == 1, "重复点不能堆出多条一样的服务"
