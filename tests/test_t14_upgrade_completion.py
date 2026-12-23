"""T14 C-1/C-3：升级“提交点”语义与事务日志写入失败。

真实子进程强杀，覆盖关键指令之间的窗口：
- 日志已 committed、成功状态未写时被杀 → 必须保留新版本（不得回退）；
- 成功状态已写、journal.finish 未跑时被杀 → 同样保留新版本；
- 写日志失败（权限拒绝/磁盘错误）→ 必须在替换文件之前中止，且不得伪装成功；
- 文件替换失败 → 回滚到完整旧版本。

参考 T13 报告 F-01（done 先于 finish 导致成功升级被回退）与 F-03（日志写入被吞）。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CHILD = ROOT / "tests" / "t14_upgrade_child.py"

OLD_FILES = {
    "app/a.py": "OLD",
    "app/b.py": "OLD-B",
    "cfg.txt": "OLD-CFG",
}
NEW_FILES = {
    "app/a.py": "NEW",
    "app/b.py": "NEW-B",
    "cfg.txt": "NEW-CFG",
    "d_new.py": "NEW-ONLY",
}


def _build(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "root"
    stage = tmp_path / "stage"
    for name, body in OLD_FILES.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    for name, body in NEW_FILES.items():
        path = stage / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "data" / "config.json").write_text(json.dumps({"port": 9999}), encoding="utf-8")
    (root / "data" / "marker.txt").write_text("KEEP", encoding="utf-8")
    (stage / "data").mkdir(exist_ok=True)
    (stage / "data" / "marker.txt").write_text("SHOULD-NOT-COPY", encoding="utf-8")
    return root, stage


def _child(mode: str, root: Path, stage: Path) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.run([sys.executable, str(CHILD), mode, str(root), str(stage)],
                          capture_output=True, text=True, timeout=180, env=env,
                          cwd=str(ROOT))


def _tail_json(proc: subprocess.CompletedProcess) -> dict:
    for line in reversed(proc.stdout.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            return json.loads(line)
    raise AssertionError(f"没有 JSON 输出：rc={proc.returncode}\n{proc.stdout}\n{proc.stderr}")


def _read(root: Path, name: str) -> str:
    path = root / name
    return path.read_text(encoding="utf-8") if path.exists() else "<missing>"


def _journal(root: Path) -> dict:
    path = root / "data" / "updates" / "update-transaction.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _status(root: Path) -> dict:
    path = root / "data" / "updates" / "status.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _assert_new_tree(root: Path) -> None:
    for name, body in NEW_FILES.items():
        assert _read(root, name) == body, f"{name} 应该保持新版本"
    assert _read(root, "data/marker.txt") == "KEEP", "用户数据目录不能被事务碰"


def _assert_old_tree(root: Path) -> None:
    for name, body in OLD_FILES.items():
        assert _read(root, name) == body, f"{name} 应该回到旧版本"
    assert not (root / "d_new.py").exists(), "新增文件应该被回退删除"
    assert _read(root, "data/marker.txt") == "KEEP", "用户数据目录不能被事务碰"


def _assert_clean(root: Path) -> None:
    updates = root / "data" / "updates"
    assert not list(updates.glob("prepare-*")), "预拷贝目录应被回收"
    assert not (updates / "swap-old").exists(), "swap-old 应被回收"


# ---------------------------------------------------------------- C-1


def test_kill_between_commit_and_status_keeps_new_version(tmp_path: Path):
    """提交点已落盘、成功状态还没写就被强杀：必须保留新版本，不能回退。"""
    root, stage = _build(tmp_path)
    killed = _child("kill_after_commit", root, stage)
    assert killed.returncode != 0, f"子进程应当被强杀：{killed.stdout}"

    journal = _journal(root)
    assert journal["phase"] == "committed", journal
    assert journal.get("owner_instance"), "事务日志必须记录持有者身份"
    assert _status(root)["state"] != "done", "被杀时状态还没写成 done"
    _assert_new_tree(root)

    recovered = _child("recover", root, stage)
    assert recovered.returncode == 0, recovered.stderr
    payload = _tail_json(recovered)
    assert payload["result"]["action"] == "completed", payload
    _assert_new_tree(root)
    assert payload["journal"]["phase"] == "done"
    assert payload["status"]["state"] == "done"
    assert payload["status"]["restored"] is False, "不能声称恢复到旧版本"
    assert "已完成" in payload["status"]["message"]
    _assert_clean(root)


def test_kill_after_status_before_finish_keeps_new_version(tmp_path: Path):
    """成功状态已写、journal.finish 未执行时被强杀：收尾即可，绝不回退。"""
    root, stage = _build(tmp_path)
    killed = _child("kill_after_status", root, stage)
    assert killed.returncode != 0, f"子进程应当被强杀：{killed.stdout}"

    assert _journal(root)["phase"] == "committed"
    assert _status(root)["state"] == "done"
    _assert_new_tree(root)

    payload = _tail_json(_child("recover", root, stage))
    assert payload["result"]["action"] == "completed", payload
    assert payload["result"]["status_already_done"] is True
    assert payload["journal"]["phase"] == "done"
    assert payload["status"]["state"] == "done"
    _assert_new_tree(root)
    _assert_clean(root)


def test_boot_hook_finalizes_committed_transaction(tmp_path: Path):
    """run.py 的真实启动钩子也要把 committed 事务收尾成 done，而不是回退。"""
    root, stage = _build(tmp_path)
    assert _child("kill_after_commit", root, stage).returncode != 0

    boot = _child("boot_recover", root, stage)
    assert boot.returncode == 0, boot.stderr
    assert _journal(root)["phase"] == "done"
    assert _status(root)["state"] == "done"
    _assert_new_tree(root)
    _assert_clean(root)


def test_done_phase_with_stale_status_is_reconciled(tmp_path: Path):
    """journal 已 done、状态文件却停在 applying：启动时补齐状态，不动文件。"""
    root, stage = _build(tmp_path)
    for name, body in NEW_FILES.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    updates = root / "data" / "updates"
    updates.mkdir(parents=True, exist_ok=True)
    (updates / "update-transaction.json").write_text(json.dumps({
        "phase": "done", "target": "v9.9.9", "to_version": "9.9.9",
        "items": list(NEW_FILES), "swapped": [], "created": [],
        "updated_at": __import__("time").time(),
    }), encoding="utf-8")
    (updates / "status.json").write_text(json.dumps({
        "state": "applying", "message": "正在替换程序文件…", "progress": 90,
        "updated_at": __import__("time").time(),
    }), encoding="utf-8")

    payload = _tail_json(_child("recover", root, stage))
    assert payload["result"]["action"] == "status_reconciled", payload
    assert payload["status"]["state"] == "done"
    assert payload["status"]["current"] == "9.9.9"
    _assert_new_tree(root)


# ---------------------------------------------------------------- C-3


def test_journal_write_failure_before_swapping_aborts_upgrade(tmp_path: Path):
    """进入替换前写 swapping 失败：中止升级、不替换任何文件、状态标记 journal_write_failed。

    T16 F03 起语义收紧：日志已落到 prepared、一个文件都没换，就不再做“从备份恢复”
    （回滚同样要写事务日志，磁盘故障时会二次失败），直接重新启动旧版本。
    """
    root, stage = _build(tmp_path)
    proc = _child("journal_fail_swapping", root, stage)
    payload = _tail_json(proc)
    assert payload["rc"] == 1, payload

    _assert_old_tree(root)
    _assert_clean(root)
    status = _status(root)
    assert status["state"] == "error"
    assert status.get("journal_write_failed") is True, status
    assert "事务日志写入失败" in status["message"]
    assert status["files_untouched"] is True, status
    assert status["untouched"] is True, status
    assert status["restored"] is False, "一个文件都没换，不能声称“已回滚”"
    assert "程序文件未被替换" in status["message"], status["message"]
    log = (root / "data" / "updates" / "apply.log").read_text(encoding="utf-8")
    assert "事务日志写入失败" in log
    assert "程序文件未被替换，跳过回滚，直接启动旧版本" in log
    assert "已从备份恢复旧代码" not in log, "文件没被换过就不该从备份覆盖一遍"


def test_journal_write_failure_at_preparing_never_touches_root(tmp_path: Path):
    """连 preparing 都写不下去：一个文件都不该动。"""
    root, stage = _build(tmp_path)
    proc = _child("journal_fail_preparing", root, stage)
    assert _tail_json(proc)["rc"] == 1
    _assert_old_tree(root)
    _assert_clean(root)
    assert _status(root)["state"] == "error"
    assert "事务日志写入失败" in _status(root)["message"]


def test_replace_failure_rolls_back_to_complete_old_tree(tmp_path: Path):
    """rename 阶段磁盘错误：回滚后旧树完整，状态明确写 restored=True。"""
    root, stage = _build(tmp_path)
    proc = _child("replace_fail", root, stage)
    assert _tail_json(proc)["rc"] == 1
    _assert_old_tree(root)
    _assert_clean(root)
    status = _status(root)
    assert status["state"] == "error"
    assert status["restored"] is True
    assert _journal(root).get("restored") is True


def test_write_raises_journal_write_error_on_os_failure(tmp_path: Path, monkeypatch):
    """write() 必须在磁盘失败时抛 JournalWriteError，而不是吞掉异常。"""
    sys.path.insert(0, str(ROOT))
    import update_journal

    root = tmp_path / "jroot"
    root.mkdir()

    def boom(*args, **kwargs):
        raise PermissionError("拒绝访问")

    monkeypatch.setattr(update_journal.os, "replace", boom)
    with pytest.raises(update_journal.JournalWriteError):
        update_journal.write(root, phase="swapping", current="app")
    monkeypatch.undo()

    # 写入正常后能读回，且是完整 JSON
    update_journal.write(root, phase="prepared", current="")
    assert update_journal.read(root)["phase"] == "prepared"


def test_finish_write_failure_keeps_committed_not_rollback(tmp_path: Path, monkeypatch):
    """收尾时日志写不进去：保持 committed，下次启动只收尾不回退。"""
    sys.path.insert(0, str(ROOT))
    import update_journal

    root, stage = _build(tmp_path)
    assert _child("success", root, stage).returncode == 0
    data = tmp_path / "root2"
    data.mkdir()
    update_journal.write(data, phase="committed", target="v9.9.9", to_version="9.9.9")

    def boom(*args, **kwargs):
        raise PermissionError("拒绝访问")

    monkeypatch.setattr(update_journal.os, "replace", boom)
    assert update_journal.finish(data) is False
    monkeypatch.undo()
    assert update_journal.read(data)["phase"] == "committed"

    result = update_journal.recover_incomplete(data)
    assert result["action"] == "completed", result
    assert update_journal.read(data)["phase"] == "done"
