"""T11 D-03：kill 时点矩阵（真实子进程 SIGKILL + 重启后状态校验）。

每个用例都跑在独立数据目录里：父进程负责准备数据、发起子进程、在子进程被强杀后
用全新进程重新打开同一数据目录，检查能否启动、数据是否完整、临时文件是否残留、
有没有产生错误的“成功”状态。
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
CHILD = ROOT / "tests" / "_t11_kill_child.py"


def _run_child(mode: str, data: Path, extra: str | None = None, timeout: int = 180) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["WORKBENCH_DATA"] = str(data)
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    env.pop("WORKBENCH_E2E", None)
    args = [sys.executable, str(CHILD), mode, str(data)]
    if extra:
        args.append(extra)
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=env, cwd=str(ROOT))


def _json_tail(proc: subprocess.CompletedProcess) -> dict:
    for line in reversed(proc.stdout.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            return json.loads(line)
    raise AssertionError(f"子进程没有输出 JSON：rc={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}")


def _age(path: Path, seconds: int = 8 * 3600) -> None:
    old = time.time() - seconds
    os.utime(path, (old, old))


@pytest.fixture()
def data_dir(tmp_path: Path) -> Path:
    data = tmp_path / "data"
    data.mkdir()
    proc = _run_child("init", data)
    assert proc.returncode == 0, proc.stderr
    _json_tail(proc)
    return data


def _verify(data: Path) -> dict:
    proc = _run_child("verify", data)
    assert proc.returncode == 0, proc.stderr
    return _json_tail(proc)


def test_kill_during_backup_pack_leaves_no_broken_backup(data_dir: Path):
    """压缩包写到一半被杀：目录里不能出现“像备份、实际半个”的 zip，数据库要完好。"""
    ok = _run_child("make_backup", data_dir)
    assert ok.returncode == 0, ok.stderr
    first = Path(_json_tail(ok)["path"])
    assert first.exists()

    killed = _run_child("kill_backup_pack", data_dir)
    assert killed.returncode != 0, "子进程应当被强杀"

    state = _verify(data_dir)
    assert state["quick_check"] == "ok"
    assert state["conversations"] >= 1
    assert state["backups"] == [first.name], f"不应出现半个包：{state['backups']}"

    leftover = list((data_dir / "backups").glob("*.part"))
    assert leftover, "被强杀时会留下 .part（预期内的残留，靠下次启动清理）"
    for p in leftover:
        _age(p)
    again = _run_child("make_backup", data_dir)
    assert again.returncode == 0, again.stderr
    assert not list((data_dir / "backups").glob("*.part")), "过期 .part 应在下次备份时清理"
    assert len(_json_tail(_run_child("verify", data_dir))["backups"]) == 2


def test_kill_during_db_snapshot_keeps_database_intact(data_dir: Path):
    """数据库快照写一半被杀：不能留下无效备份，原库仍可读。"""
    killed = _run_child("kill_backup_snapshot", data_dir)
    assert killed.returncode != 0

    state = _verify(data_dir)
    assert state["quick_check"] == "ok"
    assert state["conversations"] >= 1
    assert state["backups"] == []


def test_kill_during_restore_extract_keeps_original_state(data_dir: Path):
    """恢复解包一半被杀：不能把半套数据应用到库里，重启后仍是原状态。"""
    before = _verify(data_dir)
    made = _run_child("make_backup", data_dir)
    zip_path = _json_tail(made)["path"]

    killed = _run_child("kill_restore_extract", data_dir, zip_path)
    assert killed.returncode != 0

    state = _verify(data_dir)
    assert state["quick_check"] == "ok"
    assert state["conversations"] == before["conversations"]
    assert state["messages"] == before["messages"]

    stale = [p for p in data_dir.glob("workbench-restore-*") if p.is_dir()]
    assert stale, "解包临时目录会残留（预期内），需要靠启动清理"
    for p in stale:
        _age(p)
    assert _run_child("make_backup", data_dir).returncode == 0
    assert not [p for p in data_dir.glob("workbench-restore-*") if p.is_dir()]


def test_kill_after_db_replaced_leaves_consistent_database(data_dir: Path):
    """数据已被备份内容覆盖、但收尾被杀：库里必须是完整的一份数据，不能半新半旧。"""
    made = _run_child("make_backup", data_dir)
    zip_path = _json_tail(made)["path"]
    new_conv = _run_child("add_conversation", data_dir)
    assert new_conv.returncode == 0, new_conv.stderr
    assert _verify(data_dir)["conversations"] == 2

    killed = _run_child("kill_restore_after_db", data_dir, zip_path)
    assert killed.returncode != 0

    state = _verify(data_dir)
    assert state["quick_check"] == "ok"
    assert state["conversations"] == 1, "恢复到备份那一刻的完整快照"
    assert "kill-mid-write" not in state["titles"]


def test_kill_during_db_write_rolls_back_uncommitted_transaction(data_dir: Path):
    """事务写到一半被杀：未提交的数据不可见，库仍可正常打开。"""
    before = _verify(data_dir)
    killed = _run_child("kill_db_write", data_dir)
    assert killed.returncode != 0

    state = _verify(data_dir)
    assert state["quick_check"] == "ok"
    assert state["conversations"] == before["conversations"]
    assert state["messages"] == before["messages"]
    assert "kill-mid-write" not in state["titles"]


def test_kill_during_update_copy_never_reports_success(data_dir: Path):
    """升级替换文件途中被杀：状态停在 applying，不能出现“已更新到新版本”。

    T12 起替换改成了事务化：旧版本先进 swap-old，新版本再 rename 到位，
    并且启动时会把旧文件挪回来。这里同时验证“不误报成功”和“下次启动能恢复”。
    """
    killed = _run_child("kill_update_copy", data_dir)
    assert killed.returncode != 0

    status = json.loads((data_dir / "update-status.json").read_text(encoding="utf-8"))
    assert status["state"] in {"applying", "restarting", "restored"}, status
    assert status["state"] != "done"
    assert status.get("current") != "9.9.9"
    root = data_dir / "_update_root"
    journal = json.loads((root / "data" / "updates" / "update-transaction.json")
                        .read_text(encoding="utf-8"))
    assert journal["phase"] in {"preparing", "prepared", "swapping", "swapped"}, journal

    # 被杀后立刻由启动恢复接管：旧文件必须完整回来，不能留半新半旧
    from update_journal import recover_incomplete

    result = recover_incomplete(root)
    assert result["action"] == "recovered", result
    assert (root / "app" / "a.py").read_text(encoding="utf-8") == "OLD"
    assert (root / "app" / "b.py").read_text(encoding="utf-8") == "OLD-B"


def test_orphan_stage_zip_without_meta_is_cleaned():
    """上传/校验途中被杀留下的无 meta stage zip 也要能被清理（否则永久占盘）。"""
    from backend.services import backup

    folder = backup._restore_stage_dir()
    folder.mkdir(parents=True, exist_ok=True)
    orphan = folder / "deadbeefdeadbeef.zip"
    orphan.write_bytes(b"PK\x03\x04half")
    _age(orphan)

    backup._cleanup_expired_stages()

    assert not orphan.exists()
    assert folder.exists(), "暂存目录本身不应被删掉"
