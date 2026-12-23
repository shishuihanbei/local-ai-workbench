"""自动更新：版本比较、Release 选择和更新包校验。"""
from __future__ import annotations

import json
import time
import zipfile
from pathlib import Path

import pytest

from backend.services import updater, update_runner
from backend.services.update_runner import should_copy
from tests.conftest import auth


def _release(tag: str, body: str = "更新说明") -> dict:
    return {
        "tag_name": tag,
        "name": f"{tag} 测试版本",
        "body": body,
        "published_at": "2026-11-30T00:00:00Z",
        "html_url": f"https://github.com/shishuihanbei/local-ai-workbench/releases/tag/{tag}",
    }


def test_version_key_and_pick_latest():
    assert updater.version_key("v0.10.1.1") == (0, 10, 1, 1)
    assert updater.version_key("0.9") == (0, 9, 0, 0)
    rels = [_release("v0.10.1.0"), _release("v0.10.1.2"), _release("v0.10.1.1")]
    assert updater._pick_latest(rels)["tag_name"] == "v0.10.1.2"
    assert updater._pick_latest([{**rels[0], "prerelease": True}]) is None


def _newer_tag() -> str:
    parts = list(updater.version_key(updater.VERSION))
    parts[-1] += 1
    return "v" + ".".join(str(p) for p in parts)


@pytest.mark.asyncio
async def test_check_for_update_marks_newer_release(monkeypatch):
    tag = _newer_tag()

    async def fake(_force=False):
        return [_release(tag, "新版本说明")]

    monkeypatch.setattr(updater, "_fetch_releases", fake)
    info = await updater.check_for_update(force=True)
    assert info["ok"] is True
    assert info["has_update"] is True
    assert info["latest"]["tag"] == tag
    assert info["latest"]["download_url"].endswith(f"/{tag}.zip")


def test_extract_checks_package_version(tmp_path, monkeypatch):
    src = tmp_path / "archive" / "local-ai-workbench-0.10.1.2"
    (src / "backend").mkdir(parents=True)
    (src / "backend" / "version.py").write_text('VERSION = "0.10.1.2"\n', encoding="utf-8")
    zip_path = tmp_path / "update.zip"
    with zipfile.ZipFile(zip_path, "w") as z:
        z.write(src / "backend" / "version.py", "local-ai-workbench-0.10.1.2/backend/version.py")

    monkeypatch.setattr(updater, "UPDATES_DIR", tmp_path / "updates")
    stage = updater._extract_and_validate(zip_path, "v0.10.1.2")
    assert (stage / "backend" / "version.py").exists()

    with pytest.raises(updater.UpdateError):
        updater._extract_and_validate(zip_path, "v0.10.1.3")


def test_update_package_never_overwrites_runtime_data():
    assert not should_copy("data")
    assert not should_copy("models")
    assert not should_copy("platforms")
    assert not should_copy(".venv")
    assert should_copy("backend")
    assert should_copy("frontend")
    assert should_copy("start.ps1")


def test_copy_tree_replaces_code_but_keeps_data(tmp_path):
    root = tmp_path / "root"
    stage = tmp_path / "stage"
    (root / "data").mkdir(parents=True)
    (root / "backend").mkdir(parents=True)
    (root / "data" / "secret.txt").write_text("keep", encoding="utf-8")
    (root / "backend" / "old.py").write_text("old", encoding="utf-8")
    (stage / "data").mkdir(parents=True)
    (stage / "backend").mkdir(parents=True)
    (stage / "data" / "evil.txt").write_text("do not copy", encoding="utf-8")
    (stage / "backend" / "new.py").write_text("new", encoding="utf-8")
    status = root / "data" / "updates" / "status.json"

    update_runner.copy_tree(stage, root, status, 10, 20, root / "data" / "apply.log")

    assert (root / "data" / "secret.txt").read_text(encoding="utf-8") == "keep"
    assert not (root / "data" / "evil.txt").exists()
    assert (root / "backend" / "new.py").read_text(encoding="utf-8") == "new"
    assert not (root / "backend" / "old.py").exists()


def test_wait_health_accepts_any_version_for_rollback():
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import threading

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = b'{"status":"ok","version":"0.10.1.1"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        started = time.time()
        assert update_runner.wait_health(port, "", seconds=3) == "0.10.1.1"
        assert time.time() - started < 2, "回滚时不应等满 90 秒"
    finally:
        srv.shutdown()


def test_update_lock_released_after_runner_starts(monkeypatch):
    async def fake_download(*args, **kwargs):
        return None

    updater._CANCEL.clear()
    monkeypatch.setattr(updater, "_download_zip", fake_download)
    monkeypatch.setattr(updater, "_extract_and_validate", lambda *args: updater.BASE_DIR / "data")
    monkeypatch.setattr(updater, "_backup_code", lambda: updater.BASE_DIR / "data" / "fake.zip")
    monkeypatch.setattr(updater, "_write_status", lambda **kwargs: None)
    monkeypatch.setattr(updater, "_spawn_runner", lambda *args: None)
    monkeypatch.setattr(updater, "_LATEST", {
        "tag": "v0.10.1.4", "version": "0.10.1.4",
        "download_url": "https://example.com/x.zip",
    })
    updater._APPLYING = True
    updater._do_update("v0.10.1.4")
    assert updater._APPLYING is False


def test_cancel_update_marks_cancelled_during_download(tmp_path, monkeypatch):
    tag = _newer_tag()
    updates = tmp_path / "updates"
    updates.mkdir()
    monkeypatch.setattr(updater, "UPDATES_DIR", updates)
    monkeypatch.setattr(updater, "STATUS_FILE", updates / "status.json")
    monkeypatch.setattr(updater, "_LATEST", {
        "tag": tag, "version": tag.lstrip("vV"),
        "download_url": "https://example.com/x.zip",
    })

    async def fake_download(*args, **kwargs):
        raise updater.UpdateCancelled("用户取消")

    monkeypatch.setattr(updater, "_download_zip", fake_download)
    updater._CANCEL.clear()
    updater._APPLYING = True
    try:
        updater._do_update(tag)
    finally:
        updater._CANCEL.clear()
        updater._APPLYING = False
    st = json.loads((updates / "status.json").read_text(encoding="utf-8"))
    assert st["state"] == "cancelled"
    assert "未改动" in st["message"]
    assert updater._APPLYING is False


def test_cancel_refuses_after_code_replacement_begins(tmp_path, monkeypatch):
    updates = tmp_path / "updates"
    updates.mkdir()
    monkeypatch.setattr(updater, "UPDATES_DIR", updates)
    monkeypatch.setattr(updater, "STATUS_FILE", updates / "status.json")
    updater._CANCEL.clear()
    updater._APPLYING = True
    try:
        updater._write_status(state="applying", progress=80,
                              message="正在停止旧服务…", runner_pid=12345)
        ok, msg = updater.cancel_update()
        assert ok is False
        assert "不能安全取消" in msg
        assert updater._CANCEL.is_set() is False
    finally:
        updater._CANCEL.clear()
        updater._APPLYING = False


def test_get_status_unsticks_stale_cancelling(tmp_path, monkeypatch):
    updates = tmp_path / "updates"
    updates.mkdir()
    monkeypatch.setattr(updater, "UPDATES_DIR", updates)
    monkeypatch.setattr(updater, "STATUS_FILE", updates / "status.json")
    updater._APPLYING = False
    updater._CANCEL.clear()
    try:
        updater._write_status(state="cancelling", progress=10,
                              message="正在取消更新，清理已下载的临时文件…")
        p = updates / "status.json"
        raw = json.loads(p.read_text(encoding="utf-8"))
        raw["updated_at"] = time.time() - 120
        p.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        st = updater.get_status()
        assert st["state"] == "cancelled"
        assert "未改动" in st["message"]
    finally:
        updater._CANCEL.clear()
        updater._APPLYING = False


def test_cancel_api_marks_cancelling(tmp_path, monkeypatch, client, admin_token):
    updates = tmp_path / "updates"
    updates.mkdir()
    monkeypatch.setattr(updater, "UPDATES_DIR", updates)
    monkeypatch.setattr(updater, "STATUS_FILE", updates / "status.json")
    updater._CANCEL.clear()
    updater._APPLYING = True
    try:
        updater._write_status(state="downloading", progress=10,
                              target="v0.20.1.99", message="正在下载更新包…")
        r = client.post("/api/system/update/cancel", headers=auth(admin_token))
        assert r.status_code == 200, r.text
        assert r.json()["ok"] is True
        st = updater.get_status()
        assert st["state"] == "cancelling"
        assert updater._CANCEL.is_set() is True
    finally:
        updater._CANCEL.clear()
        updater._APPLYING = False


def test_get_status_recovers_dead_update_runner(tmp_path, monkeypatch):
    status = tmp_path / "status.json"
    status.write_text(
        '{"state":"applying","progress":80,"message":"正在停止旧服务…",'
        '"runner_pid":99999999,"updated_at":' + str(time.time() - 60) + '}',
        encoding="utf-8",
    )
    monkeypatch.setattr(updater, "STATUS_FILE", status)
    st = updater.get_status()
    assert st["state"] == "error"
    assert "中断" in st["message"]


def test_get_status_waits_out_runner_pid_grace(tmp_path, monkeypatch):
    """Windows 上 WMI 刚创建的执行器可能一时查不到 PID，30 秒内不能判定它死了。"""
    status = tmp_path / "status.json"
    status.write_text(
        '{"state":"applying","progress":80,"message":"正在停止旧服务…",'
        '"runner_pid":99999999,"updated_at":' + str(time.time() - 2) + '}',
        encoding="utf-8",
    )
    monkeypatch.setattr(updater, "STATUS_FILE", status)
    st = updater.get_status()
    assert st["state"] == "applying"
    assert not st.get("error")


def test_get_status_keeps_live_update_runner(tmp_path, monkeypatch):
    import os
    status = tmp_path / "status.json"
    status.write_text(
        '{"state":"applying","progress":80,"message":"正在停止旧服务…",'
        f'"runner_pid":{os.getpid()},"updated_at":' + str(time.time()) + "}",
        encoding="utf-8",
    )
    monkeypatch.setattr(updater, "STATUS_FILE", status)
    st = updater.get_status()
    assert st["state"] == "applying"


def test_get_status_drops_done_record_of_other_version(tmp_path, monkeypatch):
    """手工换代码不会重写 status.json：里面写的旧版本「已更新」不能一直挂在部署页。"""
    from backend.version import VERSION

    status = tmp_path / "status.json"
    status.write_text(
        json.dumps({"state": "done", "progress": 100, "to_version": "0.0.0.1",
                    "message": "已更新到 v0.0.0.1，页面即将自动刷新",
                    "updated_at": time.time()}, ensure_ascii=False),
        encoding="utf-8",
    )
    monkeypatch.setattr(updater, "STATUS_FILE", status)
    st = updater.get_status()
    assert st["state"] == "idle" and st["message"] == "" and st["stale"] is True
    assert st["current"] == VERSION


def test_get_status_keeps_done_record_of_same_version(tmp_path, monkeypatch):
    from backend.version import VERSION

    status = tmp_path / "status.json"
    status.write_text(
        json.dumps({"state": "done", "progress": 100, "to_version": VERSION,
                    "message": "已更新到当前版本", "updated_at": time.time()},
                   ensure_ascii=False),
        encoding="utf-8",
    )
    monkeypatch.setattr(updater, "STATUS_FILE", status)
    st = updater.get_status()
    assert st["state"] == "done" and not st.get("stale")


def test_run_script_avoids_inherited_pipe(tmp_path, monkeypatch):
    from types import SimpleNamespace
    root = tmp_path / "root"
    root.mkdir()
    (root / "stop.ps1").write_text("", encoding="utf-8")
    captured = {}

    def fake_run(cmd, **kwargs):
        captured.update(kwargs)
        kwargs["stdout"].write(b"ok")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(update_runner.subprocess, "run", fake_run)
    update_runner.run_script(root, "stop.ps1", [], tmp_path / "apply.log")
    assert "stdout" in captured
    assert captured["stdout"].name.endswith(".out")


def test_run_script_uses_bash_on_macos_and_linux(tmp_path, monkeypatch):
    from types import SimpleNamespace
    root = tmp_path / "root"
    root.mkdir()
    (root / "stop.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    captured = {}

    def fake_run(cmd, **kwargs):
        captured.update(cmd=cmd, **kwargs)
        kwargs["stdout"].write(b"stopped")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(update_runner.os, "name", "posix")
    monkeypatch.setattr(update_runner.subprocess, "run", fake_run)
    update_runner.run_script(root, "stop.sh", [], tmp_path / "apply.log")
    assert captured["cmd"][:2] == ["bash", str(root / "stop.sh")]


def test_read_script_output_handles_windows_gbk_and_posix_utf8(tmp_path):
    gbk = tmp_path / "gbk.txt"
    gbk.write_bytes("启动成功 (PID 123)".encode("gbk"))
    assert "启动成功" in update_runner.read_script_output(gbk)
    utf8 = tmp_path / "utf8.txt"
    utf8.write_text("启动成功 (PID 456)", encoding="utf-8")
    assert "启动成功" in update_runner.read_script_output(utf8)


def test_headless_posix_runner_detaches_from_service(tmp_path, monkeypatch):
    from types import SimpleNamespace
    updates = tmp_path / "updates"
    updates.mkdir()

    def fake_popen(args, **kwargs):
        captured = kwargs
        assert captured["start_new_session"] is True
        assert captured["creationflags"] == 0
        assert str(updates / "apply_update.py") in args
        return SimpleNamespace(pid=98765)

    monkeypatch.setattr(updater, "UPDATES_DIR", updates)
    monkeypatch.setattr(updater, "IS_WINDOWS", False)
    monkeypatch.setattr(updater, "CREATE_NO_WINDOW", 0)
    monkeypatch.setattr(updater.subprocess, "Popen", fake_popen)
    tag, backup, zip_path = "v0.10.1.9", tmp_path / "backup.zip", tmp_path / "update.zip"
    pid = updater._spawn_runner(tmp_path, tag, backup, zip_path)
    assert pid == 98765
    assert (updates / "apply_update.py").exists()


def test_index_exposes_header_update_and_dynamic_version():
    from backend.main import render_page
    from backend.version import VERSION
    root = Path(__file__).resolve().parents[1]
    html = (root / "backend" / "console" / "index.html").read_text(encoding="utf-8")
    assert 'id="headerUpdateBtn"' in html
    assert 'API __VERSION__' in html
    rendered = render_page(root / "backend" / "console" / "index.html").body.decode("utf-8")
    assert "__VERSION__" not in rendered
    assert f"API {VERSION}" in rendered
    js = (root / "backend" / "console" / "update.js").read_text(encoding="utf-8")
    assert "initHeaderUpdate" in js
    assert "headerUpdateClick" in js


def test_skip_version_roundtrip(client, admin_token, monkeypatch):
    tag = _newer_tag()

    async def fake(_force=False):
        return [_release(tag, "跳过版本说明")]

    monkeypatch.setattr(updater, "_fetch_releases", fake)
    try:
        r = client.get("/api/system/update/check?force=1", headers=auth(admin_token))
        assert r.status_code == 200, r.text
        assert r.json()["has_update"] is True

        r = client.post("/api/system/update/skip", headers=auth(admin_token), json={"tag": tag})
        assert r.status_code == 200, r.text
        assert r.json()["skipped_tag"] == tag

        info = client.get("/api/system/update/check?force=1", headers=auth(admin_token)).json()
        assert info["has_update"] is False
        assert info["skipped"] is True
        assert info["skipped_tag"] == tag
        assert info["latest"]["tag"] == tag

        r = client.delete("/api/system/update/skip", headers=auth(admin_token))
        assert r.status_code == 200, r.text
        assert client.get("/api/system/update/check?force=1",
                          headers=auth(admin_token)).json()["has_update"] is True
    finally:
        updater.clear_skip()


def test_rollback_only_resolves_backup_dir(tmp_path, monkeypatch):
    backups = tmp_path / "updates" / "backups"
    backups.mkdir(parents=True)
    good = backups / "workbench-0.10.1.10-20261130-120000.zip"
    with zipfile.ZipFile(good, "w") as z:
        z.writestr("backend/version.py", 'VERSION = "0.10.1.10"\n')
    monkeypatch.setattr(updater, "BACKUP_DIR", backups)
    monkeypatch.setattr(updater, "STATUS_FILE", tmp_path / "updates" / "status.json")
    assert updater._backup_version(good) == "0.10.1.10"
    assert updater._resolve_backup(good.name) == good.resolve()
    assert updater._resolve_backup("../status.json") is None
    assert updater._resolve_backup("").name == good.name

    backups = tmp_path / "backups" / "workbench-0.10.1.10-20261130-120000.zip"
    backups.mkdir(parents=True)
    backups.joinpath("x.txt").write_text("not zip", encoding="utf-8")
    monkeypatch.setattr(updater, "BACKUP_DIR", backups)
    assert updater._resolve_backup("") is None


def test_update_page_exposes_skip_and_rollback():
    root = Path(__file__).resolve().parents[1]
    html = (root / "backend" / "console" / "index.html").read_text(encoding="utf-8")
    js = (root / "backend" / "console" / "update.js").read_text(encoding="utf-8")
    for token in ('id="updateSkipBtn"', 'id="updateResumeBtn"',
                  'id="updateRollbackBox"', 'id="updateRollbackBtn"',
                  'id="updateCancelBtn"'):
        assert token in html
    for token in ("skipCurrent", "resumeSkipped", "rollbackCurrent", "loadRollback",
                  "cancelUpdate", "UPDATE_CANCELLABLE_STATES"):
        assert token in js


def test_container_deployment_rejects_in_place_update(monkeypatch):
    monkeypatch.setattr(updater, "_in_container", lambda: True)
    runtime = updater.runtime_support()
    assert runtime["supported"] is False
    assert "宿主机" in runtime["reason"]
    ok, msg = updater.start_update("v0.10.1.9")
    assert ok is False
    assert "宿主机" in msg


def test_windows_stop_protects_update_runner():
    root = Path(__file__).resolve().parents[1]
    stop_bytes = (root / "stop.ps1").read_bytes()
    assert stop_bytes.startswith(b"\xef\xbb\xbf"), "stop.ps1 必须有 UTF-8 BOM，否则 PowerShell 5.1 会解析中文注释出错"
    stop_script = stop_bytes.decode("utf-8-sig")
    runner = (root / "backend" / "services" / "update_runner.py").read_text(encoding="utf-8")
    assert "KeepPid" in stop_script
    assert '"-KeepPid"' in runner


def test_update_check_api(client, admin_token, monkeypatch):
    tag = _newer_tag()

    async def fake(_force=False):
        return [_release(tag, "接口更新说明")]

    monkeypatch.setattr(updater, "_fetch_releases", fake)
    r = client.get("/api/system/update/check?force=1", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["has_update"] is True
    assert body["latest"]["tag"] == tag
    assert body["latest"]["body"] == "接口更新说明"

    st = client.get("/api/system/update/status", headers=auth(admin_token))
    assert st.status_code == 200
    assert st.json()["ok"] is True

def test_update_header_shows_new_release_after_rollback():
    root = Path(__file__).resolve().parents[1]
    js = (root / "backend" / "console" / "update.js").read_text(encoding="utf-8")
    assert "status.restored && !(info && (info.has_update || info.skipped))" in js, (
        "回滚后如果远端又有新版本，顶栏应继续显示“更新到”，不能被回滚文案盖住"
    )


def test_read_port_prefers_runtime_port_file(tmp_path):
    """T5 真实升级复现：start.ps1 -Port 9112 不回写 config.json，更新后不能漂到 9100。"""
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.json").write_text('{"port": 9100}', encoding="utf-8")
    assert update_runner.read_port(tmp_path) == 9100
    (data / "workbench.port").write_text("9112\n", encoding="utf-8")
    assert update_runner.read_port(tmp_path) == 9112
    (data / "workbench.port").write_text("bad", encoding="utf-8")
    assert update_runner.read_port(tmp_path) == 9100


def test_update_cli_port_prefers_runtime_port_file(tmp_path, monkeypatch):
    """T6：自定义端口启动后 update.bat 的进度/健康检查/控制台地址也要跟随实际端口。"""
    from backend.services import update_cli

    monkeypatch.setattr(update_cli, "DATA_DIR", tmp_path)
    monkeypatch.setattr(update_cli, "load_config", lambda: {"port": 9100})
    assert update_cli._port() == 9100
    (tmp_path / "workbench.port").write_text("9210\n", encoding="utf-8")
    assert update_cli._port() == 9210
    (tmp_path / "workbench.port").write_text("bad", encoding="utf-8")
    assert update_cli._port() == 9100


def test_start_script_args_keep_custom_port(monkeypatch):
    monkeypatch.setattr(update_runner.os, "name", "nt")
    assert update_runner.start_script_args(9112) == ["-NoBrowser", "-Port", "9112"]
    assert update_runner.start_script_env(9112) is None
    monkeypatch.setattr(update_runner.os, "name", "posix")
    assert update_runner.start_script_args(9112) == []
    assert update_runner.start_script_env(9112) == {"PORT": "9112"}


def test_run_script_passes_extra_env(tmp_path, monkeypatch):
    from types import SimpleNamespace
    root = tmp_path / "root"
    root.mkdir()
    (root / "start.sh").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    captured = {}

    def fake_run(cmd, **kwargs):
        captured.update(kwargs)
        kwargs["stdout"].write(b"ok")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(update_runner.os, "name", "posix")
    monkeypatch.setattr(update_runner.subprocess, "run", fake_run)
    update_runner.run_script(root, "start.sh", [], tmp_path / "apply.log", env_extra={"PORT": "9112"})
    assert captured["env"]["PORT"] == "9112"


def test_failed_update_stops_new_service_before_restoring(tmp_path, monkeypatch):
    """T5 真实失败回滚复现：新版本已经起来但校验失败时，必须先停新服务再恢复旧代码。

    T16：这里必须让“文件真的被替换过”（stage 非空），否则 T16 F03 的未替换判定会
    走“直接启动旧版本、不做回滚”的分支——那是另一条（更安全的）路径，由
    tests/test_t16_journal_failure_rollback.py 覆盖。
    """
    root = tmp_path / "root"
    (root / "data").mkdir(parents=True)
    (root / "data" / "workbench.port").write_text("9112", encoding="utf-8")
    (root / "app.py").write_text("OLD", encoding="utf-8")
    backup = tmp_path / "backup.zip"
    backup.write_bytes(b"PK")
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "app.py").write_text("NEW", encoding="utf-8")
    status = tmp_path / "status.json"
    log_path = tmp_path / "apply.log"
    calls = []

    monkeypatch.setattr(update_runner, "restore_backup", lambda *a, **k: calls.append("restore"))
    monkeypatch.setattr(update_runner, "wait_port_closed", lambda port, seconds=25: True)
    monkeypatch.setattr(update_runner, "wait_health", lambda port, target, seconds=90: "0.21.11.0")
    monkeypatch.setattr(update_runner, "run_script",
                        lambda root_, name, args, logp, env_extra=None: calls.append((name, tuple(args))))
    monkeypatch.setattr(update_runner, "write_status", lambda *a, **k: None)
    monkeypatch.setattr(update_runner.sys, "argv", [
        "update_runner.py", "--root", str(root), "--stage", str(stage), "--target", "v0.21.12.0",
        "--backup", str(backup), "--status", str(status), "--log", str(log_path),
    ])
    assert update_runner.main() == 1
    stop_calls = [i for i, c in enumerate(calls) if isinstance(c, tuple) and c[0] in ("stop.ps1", "stop.sh")]
    start_calls = [i for i, c in enumerate(calls) if isinstance(c, tuple) and c[0] in ("start.ps1", "start.sh")]
    assert len(stop_calls) == 2 and len(start_calls) == 2
    # 第一次 start 拉起新版本 → 版本校验失败 → 停新服务 → 恢复旧代码 → 再 start 旧版本
    assert start_calls[0] < stop_calls[1] < calls.index("restore") < start_calls[1], calls
    # Windows 下重启旧版本仍必须带原端口；POSIX 由 start_script_args/env 单测覆盖
    if update_runner.os.name == "nt":
        assert ("-Port", "9112") == calls[start_calls[-1]][1][-2:]
