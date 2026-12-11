"""Phase 0：下载任务目标路径与文件名安全回归测试。"""
from __future__ import annotations

import os
import tempfile
import uuid
from pathlib import Path

import pytest

from backend.config import BASE_DIR, DATA_DIR, load_config
from backend.services import downloader
from tests.conftest import auth


def _payload(filename="phase0-model.gguf", dest_dir=""):
    return {
        "source": {"kind": "https", "url": "http://127.0.0.1:9/" + uuid.uuid4().hex},
        "filename": filename,
        "dest_dir": dest_dir,
        "sha256": "",
    }


def _create(client, token, **kwargs):
    return client.post("/api/admin/downloads", headers=auth(token), json=_payload(**kwargs))


def test_default_and_configured_models_dir_still_work(client, admin_token):
    r = _create(client, admin_token)
    assert r.status_code == 200, r.text
    models = str(load_config()["models_dir"])
    r = _create(client, admin_token, dest_dir=models)
    assert r.status_code == 200, r.text
    # 用户自定义的 models_dir 子目录也应该允许
    r = _create(client, admin_token, dest_dir=str(Path(models) / "subdir"))
    assert r.status_code == 200, r.text


def test_path_traversal_absolute_and_drive_escape_are_rejected(client, admin_token):
    models = Path(load_config()["models_dir"])
    outside = Path(tempfile.mkdtemp(prefix="phase0-outside-"))
    cases = [
        str(models / ".." / "phase0-escape.gguf"),       # 目录穿越
        str(outside / "phase0-escape.gguf"),              # 绝对路径越界
        r"C:\Windows\Temp\phase0-escape.gguf",           # Windows 盘符越界
    ]
    for dest in cases:
        r = _create(client, admin_token, dest_dir=dest)
        assert r.status_code == 400, f"{dest}: {r.status_code} {r.text}"


def test_relative_models_dir_is_resolved_from_program_root(monkeypatch):
    """models_dir 写成相对路径时不能按 CWD 解析，也不能二次拼成 models/models。"""
    monkeypatch.setattr(downloader, "load_config", lambda: {"models_dir": "models"})
    resolved = downloader.safe_dest("models/phase0-relative.gguf")
    assert resolved == (BASE_DIR / "models" / "phase0-relative.gguf").resolve()


def test_new_task_cannot_write_app_data_or_platform_binaries(client, admin_token):
    cfg = load_config()
    data_dir = str(DATA_DIR)
    platforms = str(cfg["platforms_dir"])
    for dest_dir, filename in (
        (data_dir, "config.json"),
        (data_dir, "secret.key"),
        (platforms, "llama-server.exe"),
    ):
        r = _create(client, admin_token, dest_dir=dest_dir, filename=filename)
        assert r.status_code == 400, f"{dest_dir}/{filename}: {r.status_code} {r.text}"
    # ComfyUI 的 checkpoint 是下载器唯一允许写入 platforms_dir 的区域
    checkpoint = str(Path(platforms) / "comfyui" / "models" / "checkpoints")
    r = _create(client, admin_token, dest_dir=checkpoint)
    assert r.status_code == 200, r.text


def test_symlink_escape_is_rejected(client, admin_token):
    models = Path(load_config()["models_dir"])
    models.mkdir(parents=True, exist_ok=True)
    outside = Path(tempfile.mkdtemp(prefix="phase0-symlink-"))
    link = models / ("escape-" + uuid.uuid4().hex[:8])
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"当前环境不能创建符号链接：{exc}")
    try:
        r = _create(client, admin_token, dest_dir=str(link))
        assert r.status_code == 400, r.text
    finally:
        try:
            link.unlink()
        except OSError:
            pass


@pytest.mark.parametrize("filename", [
    "../evil.gguf", "sub/evil.gguf", r"..\evil.gguf", "CON", "con.gguf",
    "a:b.gguf", "a|b.gguf", "bad\x00name.gguf", "trail.gguf ",
])
def test_bad_filename_is_rejected(client, admin_token, filename):
    r = _create(client, admin_token, filename=filename)
    assert r.status_code == 400, f"{filename!r}: {r.status_code} {r.text}"


def test_legal_gguf_filename_still_works(client, admin_token):
    r = _create(client, admin_token, filename="Qwen2.5-7B-Instruct-Q4_K_M.gguf")
    assert r.status_code == 200, r.text


def test_resume_cannot_bypass_path_check(client, admin_token):
    r = _create(client, admin_token)
    assert r.status_code == 200, r.text
    task_id = r.json()["id"]
    task = downloader._state["tasks"][task_id]
    outside = Path(tempfile.mkdtemp(prefix="phase0-resume-")) / "escape.gguf"
    task["dest"] = str(outside)
    task["state"] = "paused"
    downloader._save(task)

    r = client.post(f"/api/admin/downloads/{task_id}/resume", headers=auth(admin_token))
    assert r.status_code == 400, r.text
    assert not outside.exists()


def test_restart_recovery_marks_outside_task_as_error(client, admin_token):
    r = _create(client, admin_token)
    task_id = r.json()["id"]
    task = downloader._state["tasks"][task_id]
    outside = Path(tempfile.mkdtemp(prefix="phase0-start-")) / "escape.gguf"
    task["dest"] = str(outside)
    task["state"] = "queued"
    downloader._runner(task)
    assert task["state"] == "error"
    assert "保存路径不安全" in task["error"]
    assert not outside.exists()


def test_legacy_task_outside_models_dir_can_still_resume(client, admin_token):
    """升级前落盘的任务没有 path_policy，曾允许自定义目录，不能因安全加固全部报废。"""
    r = _create(client, admin_token)
    assert r.status_code == 200, r.text
    task_id = r.json()["id"]
    task = downloader._state["tasks"][task_id]
    outside = Path(tempfile.mkdtemp(prefix="phase0-legacy-")) / "legacy.gguf"
    task.pop("path_policy", None)
    task["dest"] = str(outside)
    task["state"] = "paused"
    downloader._save(task)

    r = client.post(f"/api/admin/downloads/{task_id}/resume", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    assert Path(r.json()["dest"]) == outside.resolve()
    assert not outside.exists()


def test_legacy_task_cannot_use_traversal_to_escape(client, admin_token):
    r = _create(client, admin_token)
    task_id = r.json()["id"]
    task = downloader._state["tasks"][task_id]
    outside = Path(tempfile.mkdtemp(prefix="phase0-legacy-escape-"))
    task.pop("path_policy", None)
    task["dest"] = str(outside / ".." / "escape.gguf")
    task["state"] = "paused"
    downloader._save(task)

    r = client.post(f"/api/admin/downloads/{task_id}/resume", headers=auth(admin_token))
    assert r.status_code == 400, r.text
    assert not (outside.parent / "escape.gguf").exists()


def test_downloads_permission_still_requires_models(client, admin_token):
    rid = client.post("/api/users/roles", headers=auth(admin_token),
                      json={"name": "phase0-dl-overview", "permissions": ["overview"]}).json()["id"]
    r = client.post("/api/users", headers=auth(admin_token), json={
        "username": "phase0-dl-overview", "password": "Phase0-pass-2026",
        "role": "admin", "admin_role_id": rid,
    })
    assert r.status_code == 200, r.text
    login = client.post("/api/auth/login", json={
        "username": "phase0-dl-overview", "password": "Phase0-pass-2026"})
    token = login.json()["access_token"]
    client.cookies.clear()
    for method, path in (("GET", "/api/admin/downloads"),
                         ("POST", "/api/admin/downloads"),
                         ("POST", "/api/admin/downloads/settings")):
        r = client.request(method, path, headers=auth(token),
                           json=_payload() if method == "POST" and path.endswith("downloads") else {"mode": "unlimited", "value": 0})
        assert r.status_code == 403, f"{method} {path}: {r.status_code} {r.text}"
