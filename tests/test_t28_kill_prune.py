"""T28：回滚清理“升级新增条目”的真实外部进程强杀恢复。

覆盖三个新增的崩溃点（其余升级/回滚强杀点由 T23/T24 的真实 kill 证据覆盖，本轮未改那条路径）：
1. ``before-move``：journal 已写 ``current=条目``、rename 还没发生；
2. ``after-move``：条目已 rename 进 swap-old，``swapped/pruned`` 还没落盘；
3. ``after-commit``：回滚提交点已落盘，``journal.finish`` 清理 swap-old 时被杀。

强杀用外部 ``taskkill /F /T``，不是在本进程里抛异常模拟。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

import update_journal
from backend.services import update_runner

REPO = Path(__file__).resolve().parents[1]
MARKER = "T24-DRILL-UPGRADE.txt"
CHILD = REPO / "tests" / "t28_prune_kill_child.py"


def _write_version(root: Path, version: str) -> None:
    (root / "backend").mkdir(parents=True, exist_ok=True)
    (root / "VERSION.txt").write_text(version + "\n", encoding="utf-8")
    (root / "backend" / "version.py").write_text(f'VERSION = "{version}"\n', encoding="utf-8")


def _scene(tmp_path: Path) -> tuple[Path, Path]:
    """建好 0.21.13.0 → 0.21.13.1 已升级完成的现场（带新增条目归属证据）。"""
    root = tmp_path / "root"
    _write_version(root, "0.21.13.0")
    old_files = {
        "VERSION.txt": b"0.21.13.0\n",
        "run.py": b"print('old')\n",
        "backend/version.py": b'VERSION = "0.21.13.0"\n',
        "update_journal.py": (REPO / "update_journal.py").read_bytes(),
    }
    for rel, data in old_files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    (root / "data").mkdir(exist_ok=True)
    (root / "data" / "user-note.txt").write_text("用户数据\n", encoding="utf-8")
    backup = tmp_path / "workbench-0.21.13.0.zip"
    with zipfile.ZipFile(backup, "w") as z:
        for rel, data in old_files.items():
            z.writestr(rel, data)

    stage = tmp_path / "stage"
    new_files = {
        "VERSION.txt": b"0.21.13.1\n",
        "run.py": b"print('new')\n",
        "backend/version.py": b'VERSION = "0.21.13.1"\n',
        "update_journal.py": (REPO / "update_journal.py").read_bytes(),
        MARKER: b"drill marker from 0.21.13.1\n",
    }
    for rel, data in new_files.items():
        path = stage / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    updates = root / "data" / "updates"
    updates.mkdir(parents=True, exist_ok=True)
    status = updates / "status.json"
    log_path = updates / "apply.log"
    update_runner.apply_tree_transactional(
        stage, root, status, 82, 95, log_path, target="0.21.13.1", backup=backup,
        from_version="0.21.13.0")
    update_journal.commit(root, target="0.21.13.1", to_version="0.21.13.1")
    update_journal.finish(root, target="0.21.13.1", restored=False, to_version="0.21.13.1")
    assert update_journal.read(root)["upgrade_created"] == [MARKER]
    return root, backup


def _read_journal(root: Path) -> dict:
    try:
        return json.loads((root / "data" / "updates" / "update-transaction.json").read_text(
            encoding="utf-8"))
    except Exception:
        return {}


def _wait_signal(root: Path, point: str, timeout: float = 25.0) -> bool:
    """等子进程到达被杀窗口。只读独立信号文件，不反复打开 journal（Windows 上会干扰 replace）。"""
    signal = root / "data" / "updates" / "t28-kill-signal.json"
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            data = json.loads(signal.read_text(encoding="utf-8"))
            if data.get("point") == point:
                return True
        except Exception:
            pass
        time.sleep(0.02)
    return False


def _kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                       capture_output=True, text=True)
    else:
        proc.kill()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()


@pytest.mark.parametrize("mode", ["before-move", "after-move"])
def test_kill_during_prune_rolls_back_to_new_version(tmp_path, mode):
    root, backup = _scene(tmp_path)
    updates = root / "data" / "updates"
    proc = subprocess.Popen(
        [sys.executable, str(CHILD), "--root", str(root), "--backup", str(backup),
         "--status", str(updates / "status.json"), "--log", str(updates / "apply.log"),
         "--port", "9457", "--mode", mode, "--marker", MARKER],
        cwd=str(REPO), text=True, encoding="utf-8", errors="replace",
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        ok = _wait_signal(root, mode)
        assert ok, f"未等到 {mode} 现场，子进程输出：{proc.stdout.read() if proc.stdout else ''}"
        if mode == "after-move":
            assert (updates / "swap-old" / MARKER).exists(), "信号为 after-move 时文件应已在 swap-old"
    finally:
        _kill_tree(proc)

    result = update_journal.recover_incomplete(root)

    assert result["action"] == "rollback_undone", result
    assert result.get("missing") in (None, []), "撤销回滚不应有无法恢复的条目"
    assert (root / MARKER).exists(), "回滚没提交就被杀：新增条目必须回到新版本现场"
    assert (root / "VERSION.txt").read_text(encoding="utf-8").strip() == "0.21.13.1"
    assert not (updates / "swap-old").exists()
    status = json.loads((updates / "status.json").read_text(encoding="utf-8"))
    assert status["rollback_state"] == "interrupted"
    assert (root / "data" / "user-note.txt").read_text(encoding="utf-8") == "用户数据\n"


def test_kill_during_finish_cleanup_keeps_rollback_result(tmp_path):
    root, backup = _scene(tmp_path)
    updates = root / "data" / "updates"
    proc = subprocess.Popen(
        [sys.executable, str(CHILD), "--root", str(root), "--backup", str(backup),
         "--status", str(updates / "status.json"), "--log", str(updates / "apply.log"),
         "--port", "9457", "--mode", "after-commit", "--marker", MARKER],
        cwd=str(REPO), text=True, encoding="utf-8", errors="replace",
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        ok = _wait_signal(root, "after-commit")
        assert ok, f"未等到回滚提交点，子进程输出：{proc.stdout.read() if proc.stdout else ''}"
        assert _read_journal(root).get("phase") == "committed"
    finally:
        _kill_tree(proc)

    result = update_journal.recover_incomplete(root)

    assert result["action"] == "completed", result
    assert result.get("operation") == "rollback"
    assert (root / "VERSION.txt").read_text(encoding="utf-8").strip() == "0.21.13.0"
    assert not (root / MARKER).exists(), "回滚已过提交点：收尾只清理，不得把新增条目挪回"
    assert not (updates / "swap-old").exists()
    status = json.loads((updates / "status.json").read_text(encoding="utf-8"))
    assert status["state"] == "done" and status["rollback_state"] == "succeeded"
