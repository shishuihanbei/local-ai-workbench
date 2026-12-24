"""T24-02：回滚中断的状态语义（不误报“已恢复旧版本”）与回滚提交点。

T23-03 ``restore-kill`` 现场：回滚途中被外部 ``taskkill /F /T`` 杀掉后，启动恢复
把文件正确撤销回滚（仍是回滚前的版本），但 ``update_journal`` 的状态文案照抄升级
路径，写成“已自动恢复到旧版本（0.21.13.0）”，而磁盘上是 0.21.13.1 —— 状态与磁盘
相反。根因是升级与回滚共用同一套文件事务，却没有记录事务方向，也没有给回滚留
提交点（“回滚已成功、journal.finish 还没写”之间被杀，下次启动会把已完成的回滚
再撤销一次）。

本文件覆盖：
1. 回滚被打断 → restored=False、rollback_state=interrupted、文案明说“回滚没有完成”，
   且不出现“已自动恢复到旧版本”；
2. 升级被打断 → 仍是 restored=True + “自动恢复到旧版本”（历史语义不回归）；
3. 回滚已过提交点被强杀 → 启动只收尾，保留回滚结果（restored=True / done）；
4. 回滚失败 → rollback_state=failed，如实说明已撤销回滚、当前版本仍有效；
5. 回滚成功 → 先写提交点再写 done（``committed_at`` 落盘）；
6. 控制台脚本按 rollback_state 显示“回滚未完成/回滚失败”，与后端语义一致。
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import update_journal
from backend.services import update_runner


# --------------------------------------------------------------------------- #
# 现场构造
# --------------------------------------------------------------------------- #
def _write_version(root: Path, version: str) -> None:
    (root / "backend").mkdir(parents=True, exist_ok=True)
    (root / "VERSION.txt").write_text(version + "\n", encoding="utf-8")
    (root / "backend" / "version.py").write_text(
        f'VERSION = "{version}"\nASSET_VERSION = "{version}"\n', encoding="utf-8")


def _rollback_interrupted(root: Path) -> Path:
    """回滚换到一半被杀：root 里已是备份版本，swap-old 里是回滚前的版本。

    ``operation=rollback`` 说明这是回滚事务；``target`` 是回滚想去的版本
    （0.21.13.0），但被杀后启动恢复会把文件撤回 0.21.13.1。
    """
    updates = root / "data" / "updates"
    stash = updates / "swap-old"
    (stash / "backend").mkdir(parents=True, exist_ok=True)
    _write_version(root, "0.21.13.0")
    (stash / "VERSION.txt").write_text("0.21.13.1\n", encoding="utf-8")
    (stash / "backend" / "version.py").write_text(
        'VERSION = "0.21.13.1"\n', encoding="utf-8")
    updates.mkdir(parents=True, exist_ok=True)
    (updates / "update-transaction.json").write_text(json.dumps({
        "phase": "swapping", "operation": "rollback", "rollback_reason": "manual",
        "target": "0.21.13.0", "from_version": "0.21.13.1", "to_version": "0.21.13.0",
        "items": ["VERSION.txt", "backend"], "swapped": ["VERSION.txt"], "current": "backend",
        "created": [], "owner_pid": 999999, "owner_instance": "win:dead-instance",
    }, ensure_ascii=False), encoding="utf-8")
    return updates


# --------------------------------------------------------------------------- #
# 1. 回滚被打断
# --------------------------------------------------------------------------- #
def test_interrupted_rollback_undoes_and_says_not_completed(tmp_path):
    root = tmp_path / "root"
    updates = _rollback_interrupted(root)

    result = update_journal.recover_incomplete(root)

    assert result["action"] == "rollback_undone", result
    assert result["operation"] == "rollback"
    # 文件：撤销这次回滚，回到回滚前的 0.21.13.1（不是回滚目标的 0.21.13.0）
    assert (root / "VERSION.txt").read_text(encoding="utf-8").strip() == "0.21.13.1"
    assert '"0.21.13.1"' in (root / "backend" / "version.py").read_text(encoding="utf-8")
    assert not (updates / "swap-old").exists()
    assert not list(updates.glob("prepare-*"))

    status = json.loads((updates / "status.json").read_text(encoding="utf-8"))
    assert status["state"] == "error"
    assert status["restored"] is False, "回滚没完成，不能标成已恢复"
    assert status["operation"] == "rollback"
    assert status["rollback_state"] == "interrupted"
    assert status["error_code"] == "rollback_interrupted"
    assert status["current"] == "0.21.13.1"
    assert "回滚" in status["message"] and "没有完成" in status["message"]
    assert "已自动恢复到旧版本" not in status["message"]
    assert "已回滚到" not in status["message"]
    # error 字段给人看，不再把内部错误码直接怼到界面上
    assert status["error_code"] not in status["error"]
    # 控制台只显示 error 这一行：必须是完整句子，不能是半句加冒号
    assert not status["error"].endswith(("：", ":"))
    assert "没有完成" in status["error"]

    journal = json.loads((updates / "update-transaction.json").read_text(encoding="utf-8"))
    assert journal["phase"] == "recovered"
    assert journal["operation"] == "rollback"


def test_interrupted_rollback_of_failed_upgrade_uses_its_own_wording(tmp_path):
    """升级失败后的自动回滚被打断：文案要说清“仍是更新失败时的版本”。"""
    root = tmp_path / "root"
    updates = _rollback_interrupted(root)
    data = json.loads((updates / "update-transaction.json").read_text(encoding="utf-8"))
    data["rollback_reason"] = "upgrade_failed"
    (updates / "update-transaction.json").write_text(
        json.dumps(data, ensure_ascii=False), encoding="utf-8")
    status_file = updates / "status.json"
    status_file.write_text(json.dumps({"state": "restoring"}), encoding="utf-8")

    update_journal.recover_incomplete(root)

    status = json.loads(status_file.read_text(encoding="utf-8"))
    assert status["rollback_state"] == "interrupted"
    assert status["rollback_reason"] == "upgrade_failed"
    assert "更新失败后的自动回滚" in status["message"]
    assert "已回滚到" not in status["message"]


# --------------------------------------------------------------------------- #
# 2. 升级被打断（历史语义不回归）
# --------------------------------------------------------------------------- #
def test_interrupted_upgrade_still_reports_restored_old_version(tmp_path):
    root = tmp_path / "root"
    updates = root / "data" / "updates"
    (updates / "swap-old" / "backend").mkdir(parents=True, exist_ok=True)
    _write_version(root, "0.21.13.1")
    (updates / "swap-old" / "VERSION.txt").write_text("0.21.13.0\n", encoding="utf-8")
    (updates / "swap-old" / "backend" / "version.py").write_text(
        'VERSION = "0.21.13.0"\n', encoding="utf-8")
    (updates / "update-transaction.json").write_text(json.dumps({
        "phase": "swapping", "target": "0.21.13.1", "from_version": "0.21.13.0",
        "to_version": "0.21.13.1", "swapped": ["VERSION.txt"], "current": "backend",
        "created": [], "owner_pid": 999999, "owner_instance": "win:dead-instance",
    }, ensure_ascii=False), encoding="utf-8")

    result = update_journal.recover_incomplete(root)

    assert result["action"] == "recovered", result
    status = json.loads((updates / "status.json").read_text(encoding="utf-8"))
    assert status["restored"] is True
    assert status["operation"] == "upgrade"
    assert "自动恢复到旧版本" in status["message"]
    assert (root / "VERSION.txt").read_text(encoding="utf-8").strip() == "0.21.13.0"


# --------------------------------------------------------------------------- #
# 3. 回滚已过提交点被强杀：只收尾，不撤销
# --------------------------------------------------------------------------- #
def test_committed_rollback_is_finalized_not_undone(tmp_path):
    root = tmp_path / "root"
    _write_version(root, "0.21.13.0")          # 回滚已生效
    updates = root / "data" / "updates"
    (updates / "swap-old" / "backend").mkdir(parents=True, exist_ok=True)
    (updates / "swap-old" / "VERSION.txt").write_text("0.21.13.1\n", encoding="utf-8")
    (updates / "update-transaction.json").write_text(json.dumps({
        "phase": "committed", "operation": "rollback", "target": "0.21.13.0",
        "from_version": "0.21.13.1", "to_version": "0.21.13.0",
        "committed_at": 1.0, "owner_pid": 999999, "owner_instance": "win:dead-instance",
    }, ensure_ascii=False), encoding="utf-8")

    result = update_journal.recover_incomplete(root)

    assert result["action"] == "completed", result
    assert result["restored"] is True
    # 回滚结果必须保留：文件仍是 0.21.13.0，回滚前的 0.21.13.1 被清掉
    assert (root / "VERSION.txt").read_text(encoding="utf-8").strip() == "0.21.13.0"
    assert not (updates / "swap-old").exists()
    status = json.loads((updates / "status.json").read_text(encoding="utf-8"))
    assert status["state"] == "done"
    assert status["restored"] is True
    assert status["rollback_state"] == "succeeded"
    assert "回滚到 0.21.13.0 已完成" in status["message"]


# --------------------------------------------------------------------------- #
# 4/5. rollback_main：失败口径 + 成功时先落提交点
# --------------------------------------------------------------------------- #
@pytest.fixture()
def rollback_env(tmp_path, monkeypatch):
    root = tmp_path / "root"
    _write_version(root, "0.21.13.1")
    (root / "data" / "updates").mkdir(parents=True, exist_ok=True)
    (root / "data" / "workbench.port").write_text("9457", encoding="utf-8")
    for name in ("stop.ps1", "start.ps1", "stop.sh", "start.sh"):
        (root / name).write_text("", encoding="utf-8")
    backup = root / "data" / "backups" / "workbench-0.21.13.0-20261224-120000.zip"
    backup.parent.mkdir(parents=True, exist_ok=True)
    backup.write_bytes(b"PK\x03\x04")
    status = root / "data" / "updates" / "status.json"
    log_path = root / "data" / "updates" / "apply.log"
    monkeypatch.setattr(update_runner, "run_script", lambda *a, **k: None)
    monkeypatch.setattr(update_runner, "wait_port_closed", lambda *a, **k: True)
    monkeypatch.setattr(update_runner, "wait_health", lambda *a, **k: "0.21.13.1")
    return root, backup, status, log_path


def test_rollback_failure_is_marked_failed_and_says_rollback_undone(rollback_env, monkeypatch):
    root, backup, status, log_path = rollback_env

    def boom(*a, **k):
        raise RuntimeError("备份解压失败")

    monkeypatch.setattr(update_runner, "restore_backup", boom)
    rc = update_runner.rollback_main(root, backup, "0.21.13.0", status, log_path, 9457)

    assert rc == 1
    data = json.loads(status.read_text(encoding="utf-8"))
    assert data["state"] == "error"
    assert data["rollback_state"] == "failed"
    assert data["restored"] is False
    assert data["operation"] == "rollback"
    assert data["error_code"] == "rollback_failed"
    assert "回滚失败" in data["message"]
    assert "已撤销这次回滚" in data["message"]
    assert "已回滚到" not in data["message"]


def test_rollback_success_writes_commit_point_before_done(rollback_env, monkeypatch):
    root, backup, status, log_path = rollback_env

    def fake_restore(backup_path, root_path, status_path, log, *, target="",
                     from_version="", operation="rollback", rollback_reason="manual"):
        # 真实替换在这里被替身掉：直接写事务日志到 committed 前一步（swapped）
        update_journal.write(root_path, phase="preparing", operation=operation,
                             rollback_reason=rollback_reason, target=target,
                             to_version=target.lstrip("vV"), from_version=from_version)
        update_journal.write(root_path, phase="swapped")
        _write_version(root_path, target)

    monkeypatch.setattr(update_runner, "restore_backup", fake_restore)
    monkeypatch.setattr(update_runner, "wait_health", lambda *a, **k: "0.21.13.0")

    rc = update_runner.rollback_main(root, backup, "0.21.13.0", status, log_path, 9457)

    assert rc == 0
    journal = json.loads(
        (root / "data" / "updates" / "update-transaction.json").read_text(encoding="utf-8"))
    assert journal["phase"] == "done"
    assert "committed_at" in journal, "回滚必须先落提交点再写 done"
    assert journal.get("operation") == "rollback"
    data = json.loads(status.read_text(encoding="utf-8"))
    assert data["state"] == "done"
    assert data["restored"] is True
    assert data["rollback_state"] == "succeeded"
    assert data["message"].startswith("已回滚到 0.21.13.0")


def test_rollback_refuses_when_service_still_running(rollback_env, monkeypatch):
    """端口没关就回滚会把新旧进程搅在一起：必须失败且如实标 failed。"""
    root, backup, status, log_path = rollback_env
    monkeypatch.setattr(update_runner, "wait_port_closed", lambda *a, **k: False)

    rc = update_runner.rollback_main(root, backup, "0.21.13.0", status, log_path, 9457)

    assert rc == 1
    data = json.loads(status.read_text(encoding="utf-8"))
    assert data["rollback_state"] == "failed"
    assert "旧服务没有完全停止" in data["message"]


# --------------------------------------------------------------------------- #
# 6. 控制台脚本与后端字段一致
# --------------------------------------------------------------------------- #
def test_console_renders_rollback_state_semantics():
    js = (Path(__file__).resolve().parents[1] / "backend" / "console" / "update.js").read_text(
        encoding="utf-8")
    assert "rollback_state" in js, "控制台必须消费 rollback_state，才能与后端语义一致"
    assert "回滚未完成" in js
    assert "回滚失败" in js
