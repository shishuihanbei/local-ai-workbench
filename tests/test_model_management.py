"""模型页闭环：空间统计、默认模型、删除副本、空间预检和半截清理。"""
from __future__ import annotations

import sqlite3
import shutil
from pathlib import Path

from backend.config import DB_PATH, load_config, save_config
from backend.routers import models as models_router
from tests.conftest import auth, run_danger


def _db():
    return sqlite3.connect(str(DB_PATH))


def _insert_model(key: str, filename: str, total: int = 1000):
    with _db() as db:
        db.execute(
            "INSERT OR REPLACE INTO models(key,label,family,note,filename,total_bytes,repo,fit,sort,"
            "category,engine,homepage,installable) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (key, key, "测试", "临时测试模型", filename, total, "", "unknown", 999,
             "text", "llama.cpp", "", 1),
        )


def _remove_model(key: str):
    with _db() as db:
        db.execute("DELETE FROM models WHERE key=?", (key,))
    path = Path(load_config()["models_dir"]) / f"{key}.gguf"
    path.unlink(missing_ok=True)
    path.with_name(path.name + ".part").unlink(missing_ok=True)


def test_catalog_exposes_storage_default_and_tasks(client, admin_token):
    key = "pytest-storage-model"
    _insert_model(key, f"{key}.gguf", 10000)
    path = Path(load_config()["models_dir"]) / f"{key}.gguf"
    path.write_bytes(b"x" * 100)
    try:
        r = client.get("/api/models", headers=auth(admin_token))
        assert r.status_code == 200, r.text
        body = r.json()
        assert "storage" in body and "disk_free" in body["storage"]
        assert "default_model" in body
        assert isinstance(body.get("tasks"), list)
        # 没下完的文件应计入“半截”，不会冒充已下载
        item = next((m for m in body["items"] if m["key"] == key), None)
        assert item is not None and item.get("downloaded") is False
        assert body["storage"]["partial_bytes"] >= 100
    finally:
        _remove_model(key)


def test_set_default_requires_complete_download_and_can_discard(client, admin_token):
    key = "pytest-default-model"
    _insert_model(key, f"{key}.gguf", 10000)
    path = Path(load_config()["models_dir"]) / f"{key}.gguf"
    old_default = load_config().get("model")
    try:
        r = client.post("/api/models/default", headers=auth(admin_token), json={"key": key})
        assert r.status_code == 400, "没下载完整不能设为默认"

        path.write_bytes(b"x" * 10000)
        r = client.post("/api/models/default", headers=auth(admin_token), json={"key": key})
        assert r.status_code == 200, r.text
        assert load_config()["model"] == key

        r = client.get("/api/models", headers=auth(admin_token))
        item = next(m for m in r.json()["items"] if m["key"] == key)
        assert item["download"]["cancelable"] is True

        r = client.post(f"/api/models/{key}/discard", headers=auth(admin_token))
        assert r.status_code == 409 and r.json()["code"] == "danger_confirmation_required"
        r = run_danger(client, auth(admin_token), "admin.model.discard", key)
        assert r.status_code == 200, r.text
        assert not path.exists(), "删除副本应真的删掉文件"
        r = client.get("/api/models", headers=auth(admin_token))
        assert any(m["key"] == key for m in r.json()["items"]), "清单行应保留，方便重新下载"
    finally:
        if old_default:
            cfg = load_config()
            cfg["model"] = old_default
            save_config(cfg)
        _remove_model(key)


def test_download_refuses_when_disk_is_short(client, admin_token, monkeypatch):
    key = "pytest-disk-short"
    _insert_model(key, f"{key}.gguf", 10 ** 9)
    monkeypatch.setattr(
        models_router.shutil, "disk_usage",
        lambda _p: shutil._ntuple_diskusage(10 ** 9, 10 ** 9, 100 * 1024 ** 2),
    )
    try:
        r = client.post(f"/api/models/{key}/download", headers=auth(admin_token))
        assert r.status_code == 507, r.text
        assert "磁盘空间不够" in r.text
    finally:
        _remove_model(key)


def test_delete_copy_is_refused_while_local_file_exists(client, admin_token):
    key = "pytest-delete-safe"
    _insert_model(key, f"{key}.gguf", 10000)
    path = Path(load_config()["models_dir"]) / f"{key}.gguf"
    path.write_bytes(b"x" * 10000)
    try:
        r = client.delete(f"/api/models/{key}", headers=auth(admin_token))
        assert r.status_code == 409 and r.json()["code"] == "danger_confirmation_required"
        # 旧路由不能绕过确认；确认流程中本地文件仍在会拒绝移出
        r = run_danger(client, auth(admin_token), "admin.model.delete", key)
        assert r.status_code == 409
        r = run_danger(client, auth(admin_token), "admin.model.discard", key)
        assert r.status_code == 200, r.text
        r = run_danger(client, auth(admin_token), "admin.model.delete", key)
        assert r.status_code == 200, r.text
        assert not path.exists()
    finally:
        _remove_model(key)


def test_cleanup_partials_only_removes_unfinished_files(client, admin_token):
    key = "pytest-cleanup-model"
    _insert_model(key, f"{key}.gguf", 10000)
    path = Path(load_config()["models_dir"]) / f"{key}.gguf"
    part = path.with_name(path.name + ".part")
    part.write_bytes(b"x" * 64)
    try:
        r = client.post("/api/models/cleanup-partials", headers=auth(admin_token))
        assert r.status_code == 409 and r.json()["code"] == "danger_confirmation_required"
        r = run_danger(client, auth(admin_token), "models.cleanup.partials", "partials")
        assert r.status_code == 200, r.text
        assert not part.exists()
        assert not path.exists(), "清理半截不能误留/误删已下载文件"
    finally:
        _remove_model(key)


def test_model_page_exposes_ready_filter_and_actions():
    root = Path(__file__).resolve().parents[1]
    html = (root / "backend" / "console" / "index.html").read_text(encoding="utf-8")
    js = (root / "backend" / "console" / "models.js").read_text(encoding="utf-8")
    assert "modelStorage" in html and "modelTasks" in html and "modelDeployWarn" in html
    for token in ("data-mready", "data-mdefault", "data-mdel", "data-mcancel", "去聊天"):
        assert token in js
    assert "modelReady" in js and "renderModelStorage" in js and "renderModelTasks" in js



def test_frontend_model_query_normalizes_latest_tag():
    root = Path(__file__).resolve().parents[1]
    js = (root / "frontend" / "models.js").read_text(encoding="utf-8")
    assert "normTag" in js and ":latest" in js
    assert "history.replaceState" in js, "选中模型后要清掉 ?model=，避免刷新反复覆盖偏好"
