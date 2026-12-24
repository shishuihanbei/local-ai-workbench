"""T23-03：强杀落在 ``os.replace`` 空窗、正式事务日志消失时的启动恢复。

证据（``t23-evidence/swap-race-5x.json`` + ``swap-kill.json``）：
外部 ``taskkill /F /T`` 打得准时，5 次里有 2 次只剩下
``update-transaction.json.tmp``、没有正式日志；旧 ``read()`` 只看正式文件，
``recover_incomplete`` 于是返回 ``none``，安装目录停在“3 个文件已换新 +
``prepare-*`` 残留”的半状态。

修复口径：``read()`` 在正式日志缺失时回退到 fsync 过的 ``.tmp`` 快照
（它是最后一次完整落盘的状态，写它在 ``os.replace`` 之前）。
本文件用纯文件构造复现该现场，验证启动恢复能回到完整旧版本。
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import update_journal


def _mk_install(tmp_path: Path) -> tuple[Path, Path]:
    """构造一个"换到一半被杀"的安装目录：root 里 2 个文件已是新版，旧版在 swap-old。"""
    root = tmp_path / "root"
    updates = root / "data" / "updates"
    stash = updates / "swap-old"
    prepare = updates / "prepare-1700000000"
    for d in (stash, prepare):
        d.mkdir(parents=True, exist_ok=True)
    (root / "backend").mkdir(parents=True, exist_ok=True)
    # 已换新的两个文件（新版本）
    (root / "VERSION.txt").write_text("0.21.13.1\n", encoding="utf-8")
    (root / "backend" / "version.py").write_text("VERSION = '0.21.13.1'\n", encoding="utf-8")
    # 旧版本还在 swap-old 里等着挪回
    (stash / "VERSION.txt").write_text("0.21.13.0\n", encoding="utf-8")
    (stash / "backend").mkdir(parents=True, exist_ok=True)
    (stash / "backend" / "version.py").write_text("VERSION = '0.21.13.0'\n", encoding="utf-8")
    # prepare 里留着一个没换完的新文件
    (prepare / "README.md").write_text("new\n", encoding="utf-8")
    return root, updates


def _journal_snapshot() -> dict:
    return {
        "phase": "swapping",
        "target": "0.21.13.1",
        "from_version": "0.21.13.0",
        "to_version": "0.21.13.1",
        "backup": "",
        "prepare_dir": "",
        "items": ["VERSION.txt", "backend"],
        "swapped": ["VERSION.txt", "backend"],
        "current": "",
        "created": [],
        "owner_pid": 999999,
        "owner_instance": "win:dead-instance",
    }


def test_read_falls_back_to_tmp_snapshot(tmp_path):
    root, updates = _mk_install(tmp_path)
    (updates / "update-transaction.json.tmp").write_text(
        json.dumps(_journal_snapshot(), ensure_ascii=False), encoding="utf-8")
    data = update_journal.read(root)
    assert data["phase"] == "swapping"
    assert data["swapped"] == ["VERSION.txt", "backend"]


def test_recover_incomplete_uses_tmp_when_journal_missing(tmp_path):
    root, updates = _mk_install(tmp_path)
    (updates / "update-transaction.json.tmp").write_text(
        json.dumps(_journal_snapshot(), ensure_ascii=False), encoding="utf-8")
    assert not (updates / "update-transaction.json").exists()

    result = update_journal.recover_incomplete(root)

    assert result["action"] == "recovered", result
    # 完整旧版本：没有任何新版本文件残留
    assert (root / "VERSION.txt").read_text(encoding="utf-8").strip() == "0.21.13.0"
    assert "0.21.13.0" in (root / "backend" / "version.py").read_text(encoding="utf-8")
    # prepare 残留必须清掉，swap-old 也要回收
    assert not list(updates.glob("prepare-*")), "prepare 残留没有清理"
    assert not (updates / "swap-old").exists()
    # 日志落到 recovered，状态文件提示已恢复
    journal = json.loads((updates / "update-transaction.json").read_text(encoding="utf-8"))
    assert journal["phase"] == "recovered"
    status = json.loads((updates / "status.json").read_text(encoding="utf-8"))
    assert status["restored"] is True


def test_recover_incomplete_without_any_journal_is_noop(tmp_path):
    root, updates = _mk_install(tmp_path)
    result = update_journal.recover_incomplete(root)
    assert result["action"] == "none"
    # 没有事务日志时不得擅自改动文件
    assert (root / "VERSION.txt").read_text(encoding="utf-8").strip() == "0.21.13.1"


def test_tmp_fallback_keeps_committed_state(tmp_path):
    """提交点已落盘但正式日志丢失：仍按"已提交"处理，绝不回滚。"""
    root, updates = _mk_install(tmp_path)
    snapshot = _journal_snapshot()
    snapshot.update({"phase": "committed", "committed_at": 1.0})
    (updates / "update-transaction.json.tmp").write_text(
        json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")

    result = update_journal.recover_incomplete(root)

    assert result["action"] in ("completed", "needs_manual"), result
    assert result["action"] != "recovered", "已提交的事务被错误回滚"
    assert (root / "VERSION.txt").read_text(encoding="utf-8").strip() == "0.21.13.1"
