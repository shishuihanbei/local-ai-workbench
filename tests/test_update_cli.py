"""根目录一键更新 / 恢复（update.bat / update.sh → update_cli）。"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.services import update_cli, updater
from backend.version import VERSION

ROOT = Path(__file__).resolve().parents[1]


def _v(patch: int = 0) -> str:
    """当前大版本下的一个具体版本号，用例不会因为升版本而变成「跨度很大」。"""
    return ".".join(VERSION.split(".")[:3] + [str(patch)])


def _backup(name: str = "") -> dict:
    version = _v(0)
    return {"name": name or f"workbench-{version}-20261205-120000.zip", "version": version,
            "bytes": 12 * 2**20, "created_at": 0.0, "label": f"{version} · 2026-12-05 12:00"}


def _info(has_update: bool, tag: str = "v0.13.0.7") -> dict:
    return {
        "ok": True, "has_update": has_update, "skipped": False, "skipped_tag": "",
        "latest": {"tag": tag, "version": tag.lstrip("v"), "body": "修两处小问题", "html_url": ""},
    }


def test_menu_defaults_to_update(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(update_cli, "cmd_update", lambda auto=False: calls.append(auto) or 0)
    monkeypatch.setattr("builtins.input", lambda _prompt="": "")
    assert update_cli.menu() == 0
    assert calls == [False]
    text = capsys.readouterr().out
    assert "一键更新 / 恢复" in text
    assert "1) 检查并更新到最新版本" in text
    assert "2) 回滚到更新前的代码备份（会先列出备份让你挑）" in text


def test_menu_restore_choice(monkeypatch):
    calls = []
    monkeypatch.setattr(update_cli, "cmd_restore", lambda name="": calls.append(name) or 0)
    monkeypatch.setattr("builtins.input", lambda _prompt="": "2")
    assert update_cli.menu() == 0
    assert calls == [""]


def test_list_without_backups_says_so(monkeypatch, capsys):
    monkeypatch.setattr(updater, "list_backups", lambda: [])
    assert update_cli.cmd_list() == 0
    assert "没有可回滚的备份" in capsys.readouterr().out


def test_list_shows_backup_name(monkeypatch, capsys):
    monkeypatch.setattr(updater, "list_backups", lambda: [_backup()])
    assert update_cli.cmd_list() == 0
    out = capsys.readouterr().out
    assert _backup()["name"] in out
    assert "12.0 MB" in out


def test_auto_update_reports_latest(monkeypatch, capsys):
    monkeypatch.setattr(updater, "runtime_support",
                        lambda: {"supported": True, "platform": "windows", "reason": ""})

    async def fake_check(force=False):
        return _info(False)

    monkeypatch.setattr(updater, "check_for_update", fake_check)
    monkeypatch.setattr(updater, "list_backups", lambda: [])
    assert update_cli.cmd_update(auto=True) == 0
    assert "已经是最新版本" in capsys.readouterr().out


def test_auto_update_starts_and_reports_success(monkeypatch, capsys):
    monkeypatch.setattr(updater, "runtime_support",
                        lambda: {"supported": True, "platform": "windows", "reason": ""})

    async def fake_check(force=False):
        return _info(True)

    monkeypatch.setattr(updater, "check_for_update", fake_check)
    started = {}
    monkeypatch.setattr(updater, "start_update",
                        lambda tag: started.update(tag=tag) or (True, "已开始更新"))
    monkeypatch.setattr(update_cli, "_watch",
                        lambda port, seconds=420: {"state": "done", "current": "0.13.0.7"})
    monkeypatch.setattr(update_cli, "_health", lambda port: "0.13.0.7")
    assert update_cli.cmd_update(auto=True) == 0
    assert started["tag"] == "v0.13.0.7"
    out = capsys.readouterr().out
    assert "更新完成" in out and "0.13.0.7" in out


def test_reports_live_version_not_stale_status(monkeypatch, capsys):
    """status.json 里的 current 可能是旧进程写的，报版本要以健康检查为准。"""
    monkeypatch.setattr(updater, "runtime_support",
                        lambda: {"supported": True, "platform": "windows", "reason": ""})

    async def fake_check(force=False):
        return _info(True)

    monkeypatch.setattr(updater, "check_for_update", fake_check)
    monkeypatch.setattr(updater, "start_update", lambda tag: (True, "ok"))
    monkeypatch.setattr(update_cli, "_watch",
                        lambda port, seconds=420: {"state": "done", "current": "0.13.0.6"})
    monkeypatch.setattr(update_cli, "_health", lambda port: "0.13.0.7")
    assert update_cli.cmd_update(auto=True) == 0
    assert "当前版本 0.13.0.7" in capsys.readouterr().out


def test_update_failure_mentions_rollback(monkeypatch, capsys):
    monkeypatch.setattr(updater, "runtime_support",
                        lambda: {"supported": True, "platform": "windows", "reason": ""})

    async def fake_check(force=False):
        return _info(True)

    monkeypatch.setattr(updater, "check_for_update", fake_check)
    monkeypatch.setattr(updater, "start_update", lambda tag: (True, "ok"))
    monkeypatch.setattr(update_cli, "_watch", lambda port, seconds=420: {
        "state": "error", "error": "健康检查版本不对", "restored": True})
    assert update_cli.cmd_update(auto=True) == 1
    assert "自动回滚" in capsys.readouterr().out


def test_restore_without_backup_explains(monkeypatch, capsys):
    monkeypatch.setattr(updater, "runtime_support",
                        lambda: {"supported": True, "platform": "windows", "reason": ""})
    monkeypatch.setattr(updater, "list_backups", lambda: [])
    assert update_cli.cmd_restore("") == 1
    assert "只有成功走过一次更新" in capsys.readouterr().out


def test_restore_confirms_before_touching_code(monkeypatch, capsys):
    monkeypatch.setattr(updater, "runtime_support",
                        lambda: {"supported": True, "platform": "windows", "reason": ""})
    monkeypatch.setattr(updater, "list_backups", lambda: [_backup()])
    touched = []
    monkeypatch.setattr(updater, "start_rollback", lambda name: touched.append(name) or (True, "", {}))
    monkeypatch.setattr("builtins.input", lambda _prompt="": "n")
    assert update_cli.cmd_restore("") == 0
    assert touched == []
    assert "已取消" in capsys.readouterr().out


def test_restore_runs_latest_backup(monkeypatch, capsys):
    monkeypatch.setattr(updater, "runtime_support",
                        lambda: {"supported": True, "platform": "windows", "reason": ""})
    monkeypatch.setattr(updater, "list_backups", lambda: [_backup()])
    monkeypatch.setattr("builtins.input", lambda _prompt="": "y")
    touched = []
    monkeypatch.setattr(updater, "start_rollback",
                        lambda name: touched.append(name) or (True, "已开始回滚", {}))
    monkeypatch.setattr(update_cli, "_watch",
                        lambda port, seconds=420: {"state": "done", "current": _v(0)})
    monkeypatch.setattr(update_cli, "_health", lambda port: _v(0))
    assert update_cli.cmd_restore("") == 0
    assert touched == [_backup()["name"]]
    assert "已回滚" in capsys.readouterr().out


def test_restore_warns_when_backup_is_far_older(monkeypatch, capsys):
    """本地库里有 0.10.x 时代的老备份，不能让人以为只是退一个小版本。"""
    old = {**_backup("workbench-0.10.1.17-20261130-125449.zip"), "version": "0.10.1.17",
           "label": "0.10.1.17 · 2026-11-30 12:54"}
    monkeypatch.setattr(updater, "runtime_support",
                        lambda: {"supported": True, "platform": "windows", "reason": ""})
    monkeypatch.setattr(updater, "list_backups", lambda: [old])
    touched = []
    monkeypatch.setattr(updater, "start_rollback", lambda name: touched.append(name) or (True, "", {}))
    prompts = []

    def fake_input(prompt=""):
        prompts.append(prompt)
        return "y"  # 只打 y 不够，必须打 yes

    monkeypatch.setattr("builtins.input", fake_input)
    assert update_cli.cmd_restore("") == 0
    assert touched == []
    out = capsys.readouterr().out
    assert "跨度很大" in out
    assert prompts and "yes" in prompts[-1]


def test_restore_big_gap_needs_explicit_yes(monkeypatch):
    old = {**_backup("workbench-0.10.1.17-20261130-125449.zip"), "version": "0.10.1.17",
           "label": "0.10.1.17 · 2026-11-30 12:54"}
    monkeypatch.setattr(updater, "runtime_support",
                        lambda: {"supported": True, "platform": "windows", "reason": ""})
    monkeypatch.setattr(updater, "list_backups", lambda: [old])
    touched = []
    monkeypatch.setattr(updater, "start_rollback", lambda name: touched.append(name) or (True, "", {}))
    monkeypatch.setattr(update_cli, "_watch",
                        lambda port, seconds=420: {"state": "done", "current": "0.10.1.17"})
    monkeypatch.setattr(update_cli, "_health", lambda port: "0.10.1.17")
    monkeypatch.setattr("builtins.input", lambda _prompt="": "yes")
    assert update_cli.cmd_restore("") == 0
    assert touched == [old["name"]]


def test_restore_picks_backup_by_index(monkeypatch):
    first = _backup(f"workbench-{_v(3)}-20261205-130000.zip")
    second = _backup(f"workbench-{_v(2)}-20261205-120000.zip")
    monkeypatch.setattr(updater, "runtime_support",
                        lambda: {"supported": True, "platform": "windows", "reason": ""})
    monkeypatch.setattr(updater, "list_backups", lambda: [first, second])
    touched = []
    monkeypatch.setattr(updater, "start_rollback", lambda name: touched.append(name) or (True, "", {}))
    monkeypatch.setattr(update_cli, "_watch",
                        lambda port, seconds=420: {"state": "done", "current": _v(2)})
    monkeypatch.setattr(update_cli, "_health", lambda port: _v(2))
    answers = iter(["2", "y"])
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(answers))
    assert update_cli.cmd_restore("") == 0
    assert touched == [second["name"]]


def test_restore_unknown_backup_name(monkeypatch, capsys):
    monkeypatch.setattr(updater, "runtime_support",
                        lambda: {"supported": True, "platform": "windows", "reason": ""})
    monkeypatch.setattr(updater, "list_backups", lambda: [_backup()])
    assert update_cli.cmd_restore("nope.zip") == 1
    assert "没有找到备份" in capsys.readouterr().out


def test_watch_survives_transient_runner_dead(tmp_path, monkeypatch):
    """真实场景：WMI 起的执行器刚起来时 PID 查不到，get_status 会误报“已退出”。"""
    monkeypatch.setattr(update_cli.time, "sleep", lambda _s: None)
    seq = [
        {"state": "applying", "progress": 80, "message": "正在停止旧服务…"},
        {"state": "error", "progress": 0, "message": "上次更新进程已中断，当前版本没有被替换"},
        {"state": "restarting", "progress": 96, "message": "代码已替换，正在启动新版本…"},
        {"state": "done", "progress": 100, "message": "已更新到 v0.13.0.7", "current": "0.13.0.7"},
    ]

    def fake_status():
        return seq.pop(0) if len(seq) > 1 else seq[0]

    monkeypatch.setattr(updater, "get_status", fake_status)
    st = update_cli._watch(9100, seconds=30)
    assert st["state"] == "done"
    assert st["current"] == "0.13.0.7"


def test_watch_reports_real_failure(monkeypatch):
    monkeypatch.setattr(update_cli.time, "sleep", lambda _s: None)
    monkeypatch.setattr(updater, "get_status",
                        lambda: {"state": "error", "message": "健康检查版本不对", "error": "版本不对"})
    st = update_cli._watch(9100, seconds=30)
    assert st["state"] == "error"


def test_container_refuses_in_place_ops(monkeypatch, capsys):
    monkeypatch.setattr(updater, "runtime_support",
                        lambda: {"supported": False, "platform": "docker", "reason": "请在宿主机重建容器"})
    assert update_cli.cmd_update(auto=True) == 2
    assert "宿主机" in capsys.readouterr().out
    assert update_cli.cmd_restore("") == 2


def test_flag_parsing(monkeypatch):
    monkeypatch.setattr(update_cli, "cmd_list", lambda: 7)
    monkeypatch.setattr(update_cli, "cmd_restore", lambda name="": 8)
    monkeypatch.setattr(update_cli, "cmd_update", lambda auto=False: 9)
    assert update_cli.main(["--list"]) == 7
    assert update_cli.main(["--restore"]) == 8
    assert update_cli.main(["--restore", "workbench-0.13.0.6-x.zip"]) == 8
    assert update_cli.main(["--auto"]) == 9


def test_progress_line_is_readable(capsys):
    update_cli._line(50, "正在下载更新包…")
    out = capsys.readouterr().out
    assert "50%" in out and "正在下载更新包" in out


@pytest.mark.parametrize("name", ["update.bat", "update.sh", "update.command"])
def test_root_launchers_call_the_cli(name):
    path = ROOT / name
    assert path.is_file(), f"根目录缺少 {name}"
    text = path.read_text(encoding="utf-8", errors="replace")
    # update.command 只负责让 Finder 能双击，真正干活的是它转调的 update.sh
    assert "backend.services.update_cli" in text or "./update.sh" in text


def test_windows_launcher_keeps_window_open_on_failure():
    text = (ROOT / "update.bat").read_text(encoding="utf-8", errors="replace")
    assert "chcp 65001" in text
    assert "pause" in text
    assert ".venv\\Scripts\\python.exe" in text
