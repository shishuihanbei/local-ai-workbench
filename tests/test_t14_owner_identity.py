"""T14 C-2：升级事务持有者身份校验（PID 复用不再冻结恢复）。

不靠 sleep 赌调度：身份用“进程启动时间戳”，存活检查用系统进程表；
等待一律走“轮询到条件成立/超时失败”，而不是固定睡眠。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
CHILD = ROOT / "tests" / "t14_upgrade_child.py"

import update_journal  # noqa: E402


def _fake_swapped(root: Path, owner_pid: int, owner_instance: str | None) -> None:
    """把目录摆成“替换已完成、提交点还没写”的瞬间（phase=swapped）。"""
    updates = root / "data" / "updates"
    stash = updates / "swap-old"
    stash.mkdir(parents=True, exist_ok=True)
    (root / "app").mkdir(parents=True, exist_ok=True)
    (root / "app" / "a.py").write_text("NEW", encoding="utf-8")
    (stash / "app").mkdir(parents=True, exist_ok=True)
    (stash / "app" / "a.py").write_text("OLD", encoding="utf-8")
    (root / "cfg.txt").write_text("NEW-CFG", encoding="utf-8")
    (stash / "cfg.txt").write_text("OLD-CFG", encoding="utf-8")
    journal = {
        "phase": "swapped", "target": "v9.9.9", "from_version": "9.9.8",
        "to_version": "9.9.9", "items": ["app", "cfg.txt"],
        "swapped": ["app", "cfg.txt"], "current": "", "created": [],
        "owner_pid": owner_pid, "updated_at": time.time(),
    }
    if owner_instance is not None:
        journal["owner_instance"] = owner_instance
    (updates / "update-transaction.json").write_text(
        json.dumps(journal, ensure_ascii=False), encoding="utf-8")
    (updates / "status.json").write_text(
        json.dumps({"state": "restarting", "message": "代码已替换", "progress": 96}),
        encoding="utf-8")


def _recover(root: Path, stage: Path) -> dict:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.run([sys.executable, str(CHILD), "recover", str(root), str(stage)],
                          capture_output=True, text=True, timeout=120, env=env, cwd=str(ROOT))
    assert proc.returncode == 0, proc.stderr
    for line in reversed(proc.stdout.strip().splitlines()):
        if line.strip().startswith("{"):
            return json.loads(line)
    raise AssertionError(f"没有 JSON 输出：{proc.stdout}\n{proc.stderr}")


def _spawn_idle_process() -> subprocess.Popen:
    proc = subprocess.Popen([sys.executable, "-c",
                             "import time\nwhile True: time.sleep(1)"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    deadline = time.time() + 15
    while time.time() < deadline:
        if update_journal._pid_alive(proc.pid) and update_journal.process_instance(proc.pid):
            return proc
        time.sleep(0.05)
    proc.kill()
    pytest.skip("当前平台拿不到进程启动时间，无法构造身份用例")


def _wait_dead(pid: int) -> None:
    deadline = time.time() + 15
    while time.time() < deadline:
        if not update_journal._pid_alive(pid):
            return
        time.sleep(0.05)
    raise AssertionError(f"进程 {pid} 在 15 秒内没有退出")


def test_live_owner_with_matching_identity_blocks_recovery(tmp_path: Path):
    """真正存活的执行器（PID + 启动时间都匹配）必须继续受保护。"""
    root, stage = tmp_path / "root", tmp_path / "stage"
    (root / "data").mkdir(parents=True)
    (root / "data" / "marker.txt").write_text("KEEP", encoding="utf-8")
    owner = _spawn_idle_process()
    try:
        instance = update_journal.process_instance(owner.pid)
        assert instance, "身份标识不能为空"
        _fake_swapped(root, owner.pid, instance)

        payload = _recover(root, stage)
        assert payload["result"]["action"] == "in_progress", payload
        assert payload["result"]["owner_verified"] == "match"
        assert payload["journal"]["phase"] == "swapped", "不能改事务状态"
        assert (root / "app" / "a.py").read_text(encoding="utf-8") == "NEW", "新版本必须留着"
        assert (root / "data" / "updates" / "swap-old" / "app" / "a.py").exists()
    finally:
        owner.kill()
        owner.wait(timeout=15)
    _wait_dead(owner.pid)

    payload = _recover(root, stage)
    assert payload["result"]["action"] == "recovered", payload
    assert (root / "app" / "a.py").read_text(encoding="utf-8") == "OLD"
    assert (root / "cfg.txt").read_text(encoding="utf-8") == "OLD-CFG"
    assert (root / "data" / "marker.txt").read_text(encoding="utf-8") == "KEEP"


def test_pid_reuse_is_treated_as_owner_gone(tmp_path: Path):
    """PID 还活着但启动时间不匹配（被复用）：按原持有者已退出处理，允许回退。"""
    root, stage = tmp_path / "root", tmp_path / "stage"
    (root / "data").mkdir(parents=True)
    owner = _spawn_idle_process()
    try:
        _fake_swapped(root, owner.pid, "win:1" if os.name == "nt" else "linux:1")
        payload = _recover(root, stage)
        assert payload["result"]["action"] == "recovered", payload
        assert (root / "app" / "a.py").read_text(encoding="utf-8") == "OLD"
        log = (root / "data" / "updates" / "update-recovery.log").read_text(encoding="utf-8")
        assert "已被复用" in log
    finally:
        owner.kill()
        owner.wait(timeout=15)


def test_old_journal_without_identity_keeps_conservative_protection(tmp_path: Path):
    """老日志没有身份字段：退回 PID 判定（保守），不能因为读不到就贸然回退。"""
    root, stage = tmp_path / "root", tmp_path / "stage"
    (root / "data").mkdir(parents=True)
    owner = _spawn_idle_process()
    try:
        _fake_swapped(root, owner.pid, None)
        payload = _recover(root, stage)
        assert payload["result"]["action"] == "in_progress", payload
        assert payload["result"]["owner_verified"] == "unrecorded"
        assert (root / "app" / "a.py").read_text(encoding="utf-8") == "NEW"
    finally:
        owner.kill()
        owner.wait(timeout=15)


def test_dead_owner_pid_still_recovers(tmp_path: Path):
    """原持有者已经不存在：正常回退。"""
    root, stage = tmp_path / "root", tmp_path / "stage"
    (root / "data").mkdir(parents=True)
    _fake_swapped(root, 999999, "win:0")
    payload = _recover(root, stage)
    assert payload["result"]["action"] == "recovered", payload
    assert (root / "app" / "a.py").read_text(encoding="utf-8") == "OLD"


def test_process_instance_is_stable_for_self():
    """身份标识：同进程多次取值一致；不存在的 PID 返回空串。"""
    token = update_journal.process_instance(os.getpid())
    if not token:
        pytest.skip("当前平台不支持读取进程启动时间（走保守降级）")
    assert token == update_journal.process_instance(os.getpid())
    assert update_journal.process_instance(999999) == ""
    identity = update_journal.owner_identity()
    assert identity["owner_pid"] == os.getpid()
    assert identity["owner_instance"] == token


def test_owner_state_reports_unavailable_when_pid_is_self():
    """恢复进程自己不是事务持有者：owner_state 必须返回 active=False。"""
    state = update_journal.owner_state({
        "owner_pid": os.getpid(), "owner_instance": update_journal.process_instance(os.getpid()),
        "updated_at": time.time(),
    })
    assert state["active"] is False
