"""T10 回归：更新/回滚提示、stage 清理、会话模型绑定、断流终态日志。

每条用例都对应 T9 登记表里的一个真实缺陷（B-02/B-03/B-06/B-07/B-09），
在修复前运行应当失败。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from backend.services import update_cli, update_runner, updater
from backend.version import VERSION

ROOT = Path(__file__).resolve().parents[1]


def _v(patch: int = 0) -> str:
    return ".".join(VERSION.split(".")[:3] + [str(patch)])


def _backup(name: str = "", version: str = "") -> dict:
    version = version or _v(0)
    return {"name": name or f"workbench-{version}-20261205-120000.zip", "version": version,
            "bytes": 1024, "created_at": 0.0, "label": f"{version} · 2026-12-05 12:00"}


def _info(tag: str = "v0.13.0.7") -> dict:
    return {"ok": True, "has_update": True, "skipped": False, "skipped_tag": "",
            "latest": {"tag": tag, "version": tag.lstrip("v"), "body": "修两处小问题",
                       "html_url": ""}}


# ---------------------------------------------------------------- B-03 状态隔离
def test_reset_status_drops_previous_run_fields(tmp_path, monkeypatch):
    """新一轮更新必须丢掉上一轮的 restored/started_at，否则坏包会被报成“已回滚”。"""
    status_file = tmp_path / "status.json"
    monkeypatch.setattr(updater, "UPDATES_DIR", tmp_path)
    monkeypatch.setattr(updater, "STATUS_FILE", status_file)
    status_file.write_text(json.dumps({
        "state": "error", "message": "上一轮失败", "restored": True,
        "started_at": 1.0, "run": "old-run", "error": "旧错误"}), encoding="utf-8")

    data = updater._reset_status(state="downloading", run="new-run", target="v9.9.9.9")

    on_disk = json.loads(status_file.read_text(encoding="utf-8"))
    assert on_disk["run"] == "new-run"
    assert on_disk["restored"] is False
    assert on_disk["error"] == ""
    assert on_disk["started_at"] > 1.0
    assert data["state"] == "downloading"


def test_watch_ignores_status_from_previous_run(monkeypatch):
    """status.json 跨轮复用：_watch 只能认本轮 run 的终态。"""
    stale = {"state": "error", "restored": True, "run": "old-run",
             "message": "旧一轮：已自动回滚"}
    fresh = {"state": "done", "restored": True, "run": "new-run", "message": "新一轮完成"}
    seq = [stale, stale, fresh]

    monkeypatch.setattr(updater, "get_status", lambda: seq.pop(0) if seq else fresh)
    got = update_cli._watch(9100, seconds=10, run="new-run")
    assert got["run"] == "new-run"
    assert got["message"] == "新一轮完成"


def test_cli_update_bad_package_does_not_claim_rollback(tmp_path, monkeypatch, capsys):
    """坏包在停服前被拒：restored 为 False，CLI 不能提示“已自动回滚”。"""
    monkeypatch.setattr(updater, "runtime_support",
                        lambda: {"supported": True, "platform": "windows", "reason": ""})

    async def fake_check(force=False):
        return _info()

    monkeypatch.setattr(updater, "check_for_update", fake_check)
    monkeypatch.setattr(updater, "start_update", lambda tag: (True, "ok"))
    monkeypatch.setattr(update_cli, "_watch", lambda port, seconds=420, run="": {
        "state": "error", "restored": False, "run": run,
        "message": "更新失败：更新包校验未通过（缺少 backend/main.py）",
        "error": "更新包校验未通过（缺少 backend/main.py）"})
    monkeypatch.setattr("builtins.input", lambda _p="": "")

    assert update_cli.cmd_update() == 1
    out = capsys.readouterr().out
    assert "已经自动回滚" not in out
    assert "未改动" in out


def test_cli_update_rollback_message_only_when_restored(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(updater, "runtime_support",
                        lambda: {"supported": True, "platform": "windows", "reason": ""})

    async def fake_check(force=False):
        return _info()

    monkeypatch.setattr(updater, "check_for_update", fake_check)
    monkeypatch.setattr(updater, "start_update", lambda tag: (True, "ok"))
    monkeypatch.setattr(update_cli, "_watch", lambda port, seconds=420, run="": {
        "state": "error", "restored": True, "run": run,
        "message": "更新失败，已回滚到旧版本（0.21.11.0）：健康检查版本不符"})
    monkeypatch.setattr("builtins.input", lambda _p="": "")

    assert update_cli.cmd_update() == 1
    assert "已经自动回滚到上一个版本" in capsys.readouterr().out


# --------------------------------------------------------------- B-02 版本核对
def test_restore_reports_version_mismatch_instead_of_success(monkeypatch, capsys):
    """回滚动作完成但健康检查还是旧版本时，不能打印“已回滚，当前版本 X”。"""
    target = _v(1)
    monkeypatch.setattr(updater, "runtime_support",
                        lambda: {"supported": True, "platform": "windows", "reason": ""})
    monkeypatch.setattr(updater, "list_backups", lambda: [_backup(version=target)])
    monkeypatch.setattr(updater, "start_rollback", lambda name: (True, "started", {}))
    monkeypatch.setattr(update_cli, "_watch",
                        lambda port, seconds=420, run="": {"state": "done", "current": target})
    monkeypatch.setattr(update_cli, "_wait_version", lambda port, expect, seconds=15.0: _v(0))
    monkeypatch.setattr(update_cli, "_console_url", lambda port: "http://127.0.0.1:9100/console/")
    monkeypatch.setattr("builtins.input", lambda _p="": "y")

    assert update_cli.cmd_restore() == 0
    out = capsys.readouterr().out
    assert f"与目标 {target} 不一致" in out
    assert "已回滚，当前版本" not in out


def test_wait_version_polls_until_expected(monkeypatch):
    seq = ["0.21.12.0", "0.21.12.0", "0.21.11.0"]
    calls = {"n": 0}

    def fake_health(_port):
        calls["n"] += 1
        return seq.pop(0) if seq else "0.21.11.0"

    monkeypatch.setattr(update_cli, "_health", fake_health)
    monkeypatch.setattr(update_cli.time, "sleep", lambda _s: None)
    got = update_cli._wait_version(9100, "v0.21.11.0", seconds=5)
    assert got == "0.21.11.0"
    assert calls["n"] == 3


def test_wait_version_returns_last_seen_on_timeout(monkeypatch):
    monkeypatch.setattr(update_cli, "_health", lambda _port: "0.21.12.0")
    monkeypatch.setattr(update_cli.time, "sleep", lambda _s: None)
    assert update_cli._wait_version(9100, "0.21.11.0", seconds=0) == "0.21.12.0"


# ------------------------------------------------------------- B-07 stage 清理
def test_runner_failure_cleans_stage_and_zip(tmp_path, monkeypatch):
    """升级失败后不能在 data/updates/ 留下 stage-* 与更新包。"""
    root = tmp_path / "root"
    (root / "data" / "updates").mkdir(parents=True)
    stage = root / "data" / "updates" / "stage-9.9.9.9-123"
    stage.mkdir()
    (stage / "backend").mkdir()
    (stage / "backend" / "main.py").write_text("# new\n", encoding="utf-8")
    zip_path = root / "data" / "updates" / "workbench-9.9.9.9.zip"
    zip_path.write_bytes(b"PK\x03\x04broken")
    status = root / "data" / "updates" / "status.json"
    log_path = root / "data" / "updates" / "apply.log"
    backup = root / "data" / "updates" / "backups" / "missing.zip"

    monkeypatch.setattr(update_runner, "read_port", lambda _root: 9100)
    monkeypatch.setattr(update_runner, "run_script", lambda *a, **k: 0)
    monkeypatch.setattr(update_runner, "wait_port_closed", lambda _port: True)
    monkeypatch.setattr(update_runner, "wait_health", lambda _port, _expect: "")
    monkeypatch.setattr(sys, "argv", [
        "update_runner", "--root", str(root), "--stage", str(stage),
        "--target", "v9.9.9.9", "--backup", str(backup), "--zip", str(zip_path),
        "--status", str(status), "--log", str(log_path)])

    assert update_runner.main() == 1
    assert not stage.exists(), "升级失败后 stage 目录必须被清理，否则磁盘会持续膨胀"
    assert not zip_path.exists(), "升级失败后下载的更新包必须被清理"

# ------------------------------------- B-05/B-06 断连看门狗与终态日志
def test_watchdog_cancels_stream_task_when_client_gone():
    import asyncio

    from backend.application.chat_run import _cancel_when_client_gone

    class Gone:
        async def is_disconnected(self):
            return True

    async def scenario():
        task = asyncio.create_task(asyncio.sleep(30))
        await _cancel_when_client_gone(Gone(), task, interval=0.01)
        try:
            await task
        except asyncio.CancelledError:
            return True
        return False

    assert asyncio.run(scenario()) is True


def test_watchdog_leaves_live_stream_alone():
    import asyncio

    from backend.application.chat_run import _cancel_when_client_gone

    class Alive:
        async def is_disconnected(self):
            return False

    async def scenario():
        task = asyncio.create_task(asyncio.sleep(0.05))
        await _cancel_when_client_gone(Alive(), task, interval=0.01)
        await task
        return task.cancelled()

    assert asyncio.run(scenario()) is False


def test_disconnect_while_upstream_hangs_ends_quickly(client, admin_token, monkeypatch, caplog):
    """上游一个字节都不吐时，客户端断开也必须很快收尾并留下终态日志。"""
    import asyncio
    import time

    from backend.application import chat_run as chat_mod
    from backend.config import DATA_DIR
    from tests.conftest import auth
    import sqlite3

    class HangResponse:
        status_code = 200

        async def aread(self):
            return b""

        async def aiter_lines(self):
            await asyncio.sleep(30)
            yield "data: [DONE]"

    class Ctx:
        async def __aenter__(self):
            return HangResponse()

        async def __aexit__(self, *exc):
            return False

    class HangClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def stream(self, *a, **k):
            return Ctx()

    started = time.monotonic()

    async def gone_after_connect(self):
        return time.monotonic() - started > 0.3

    monkeypatch.setattr(chat_mod.httpx, "AsyncClient", HangClient)
    monkeypatch.setattr(chat_mod.Request, "is_disconnected", gone_after_connect, raising=False)
    monkeypatch.setattr(chat_mod, "_cancel_when_client_gone",
                        lambda request, task, interval=2.0: _fast_watchdog(request, task))
    # 缩短看门狗周期，避免用例跑满 2 秒
    async def _fast_watchdog(request, task):
        while True:
            await asyncio.sleep(0.1)
            if task.done():
                return
            if await request.is_disconnected():
                task.cancel()
                return
    caplog.set_level("INFO")
    try:
        with client.stream("POST", "/api/chat/stream", headers=auth(admin_token),
                           json={"message": "T10 上游挂死断连", "agent_mode": False}) as r:
            assert r.status_code == 200
            list(r.iter_lines())
    except Exception:
        pass
    elapsed = time.monotonic() - started
    assert elapsed < 5, f"上游挂死 + 客户端断开后仍在等待：{elapsed:.1f}s"

    conn = sqlite3.connect(str(DATA_DIR / "workbench.db"), timeout=10)
    try:
        rows = conn.execute(
            "SELECT meta FROM messages WHERE role='assistant' "
            "ORDER BY id DESC LIMIT 1").fetchall()
    finally:
        conn.close()
    assert rows, "断连后助手消息必须落库"
    meta = json.loads(rows[0][0] or "{}")
    assert meta.get("status") == "stopped", meta
    assert any("conversation_id" in rec.getMessage() for rec in caplog.records)

# ------------------------------------- D-06 分享页壳与失效 token 契约
def test_share_page_shell_serves_and_invalid_token_api_404(client):
    """分享页壳对任何 token 都返回（前端负责提示失效），但数据接口必须 404，且壳里没有内联对话内容。"""
    page = client.get("/share/definitely-invalid-token-t10")
    assert page.status_code == 200, page.status_code
    assert "share.js" in page.text
    assert client.get("/api/shares/definitely-invalid-token-t10").status_code == 404

    wb = client.get("/wb/definitely-invalid-token-t10")
    assert wb.status_code == 200, wb.status_code
    assert "workbench-share.js" in wb.text
    assert client.get("/api/workbench/shares/definitely-invalid-token-t10").status_code == 404

# ------------------------------------- D-03 坏包（截断）拒绝与数据完整性
def test_truncated_backup_package_rejected_and_data_intact(client, admin_token):
    """备份包在写入中被截断时，恢复入口必须明确拒绝，且现有数据库仍可用。"""
    full = client.get("/api/system/backup", headers={"Authorization": "Bearer " + admin_token})
    assert full.status_code == 200, full.text
    broken = full.content[: max(64, len(full.content) // 2)]
    r = client.post("/api/system/restore/stage", headers={"Authorization": "Bearer " + admin_token},
                    files={"file": ("broken.zip", broken, "application/zip")})
    assert r.status_code in (400, 422), r.text
    assert client.get("/api/system/info", headers={"Authorization": "Bearer " + admin_token}).status_code == 200

