"""T28 R1：回滚时“新版本新增的独立条目”如何按归属证据处理。

T24 演练现场：升级包在程序根目录新增 ``T24-DRILL-UPGRADE.txt``，升级日志
（``data/updates/update-transaction.json``）明确记了 ``created=[T24-DRILL-UPGRADE.txt]``；
回滚到 0.21.13.0 后版本判定、启动、登录都正常，但这个文件仍在（``marker_exists=true``）。
原因是回滚事务的清单来自“更新前备份”，备份里没有的条目根本不在替换/清理范围内。

T28 的契约（见 ``docs/update-rollback-file-ownership.md``）：
- 只有同时满足“上次升级记录为更新包新增 + 不在回滚备份清单 + 摘要与升级时一致”的顶层条目，
  回滚才允许移除；
- 用户改过的、没有摘要证据（T28 之前的老日志）、已被删除的，一律保留并在状态/日志里报告；
- 移除走 rename 进 swap-old 并写进 ``swapped``，回滚被强杀时 ``undo()`` 会原样挪回；
- data / downloads / 用户根目录文件永远不碰。

本文件是这块契约的确定性测试（真实 update_runner + update_journal 代码路径，不是 mock 文件系统）。
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

import update_journal
from backend.services import update_runner

REPO = Path(__file__).resolve().parents[1]
MARKER = "T24-DRILL-UPGRADE.txt"
NEW_DIR = "t28-new-tool"


# --------------------------------------------------------------------------- #
# 现场构造
# --------------------------------------------------------------------------- #
def _write_version(root: Path, version: str) -> None:
    (root / "backend").mkdir(parents=True, exist_ok=True)
    (root / "VERSION.txt").write_text(version + "\n", encoding="utf-8")
    (root / "backend" / "version.py").write_text(
        f'VERSION = "{version}"\nASSET_VERSION = "{version}"\n', encoding="utf-8")


def _base_files(version: str, run_body: str) -> dict[str, bytes]:
    return {
        "VERSION.txt": (version + "\n").encode(),
        "run.py": run_body.encode(),
        "backend/version.py": f'VERSION = "{version}"\n'.encode(),
        "update_journal.py": (REPO / "update_journal.py").read_bytes(),
    }


def _materialize(dest: Path, files: dict[str, bytes]) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    for rel, data in files.items():
        path = dest / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return dest


def _backup_zip(path: Path, files: dict[str, bytes]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for rel, data in files.items():
            z.writestr(rel, data)
    return path


def _paths(root: Path) -> tuple[Path, Path, Path]:
    updates = root / "data" / "updates"
    updates.mkdir(parents=True, exist_ok=True)
    return updates / "status.json", updates / "apply.log", updates / "update-transaction.json"


def _journal(root: Path) -> dict:
    path = root / "data" / "updates" / "update-transaction.json"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture()
def no_service(monkeypatch):
    """替换停止/启动脚本与端口/健康探测，只保留文件事务的真实行为。"""
    monkeypatch.setattr(update_runner, "run_script", lambda *a, **k: None)
    monkeypatch.setattr(update_runner, "wait_port_closed", lambda *a, **k: True)
    monkeypatch.setattr(update_runner, "wait_health", lambda *a, **k: "0.21.13.1")


def _upgrade(root: Path, stage: Path, backup: Path, *, target="0.21.13.1") -> None:
    status, log_path, _ = _paths(root)
    update_runner.apply_tree_transactional(
        stage, root, status, 82, 95, log_path, target=target,
        backup=backup, from_version="0.21.13.0")
    update_journal.commit(root, target=target, to_version=target.lstrip("vV"))
    update_journal.finish(root, target=target, restored=False, to_version=target)


def _rollback(root: Path, backup: Path, *, target="0.21.13.0") -> None:
    status, log_path, _ = _paths(root)
    update_runner.restore_backup(backup, root, status, log_path, target=target,
                                 operation="rollback", rollback_reason="manual")
    update_journal.commit(root, target=target, to_version=target.lstrip("vV"),
                          operation="rollback", rollback_state="succeeded")
    update_journal.finish(root, target=target, restored=True, operation="rollback",
                          rollback_state="succeeded", upgrade_created=[], upgrade_digests={})


def _v2_scene(tmp_path: Path, *, marker_body: str = "drill marker from 0.21.13.1\n"):
    """0.21.13.0 已安装 → 升级到 0.21.13.1（新增 MARKER 文件与 NEW_DIR 目录）。"""
    root = tmp_path / "root"
    old_files = _base_files("0.21.13.0", "print('old')\n")
    _materialize(root, old_files)
    (root / "README.md").write_text("old readme\n", encoding="utf-8")
    (root / "data").mkdir(exist_ok=True)
    (root / "data" / "user-note.txt").write_text("用户数据\n", encoding="utf-8")
    (root / "downloads").mkdir(exist_ok=True)
    (root / "downloads" / "keep.bin").write_bytes(b"\x00\x01")

    backup = _backup_zip(tmp_path / "workbench-0.21.13.0.zip",
                         {**old_files, "README.md": b"old readme\n"})

    new_files = _base_files("0.21.13.1", "print('new')\n")
    new_files["README.md"] = b"new readme\n"
    new_files[MARKER] = marker_body.encode()
    new_files[f"{NEW_DIR}/tool.py"] = b"print('tool')\n"
    stage = _materialize(tmp_path / "stage", new_files)
    _upgrade(root, stage, backup)
    return root, backup


# --------------------------------------------------------------------------- #
# 1. 升级记录归属证据
# --------------------------------------------------------------------------- #
def test_upgrade_records_created_entries_with_digests(tmp_path):
    root, _backup = _v2_scene(tmp_path)

    j = _journal(root)
    assert j["phase"] == "done"
    assert j["upgrade_created"] == [MARKER, NEW_DIR], j["upgrade_created"]
    digests = j["upgrade_digests"]
    assert digests[MARKER] == update_runner.entry_digest(root / MARKER)
    assert digests[NEW_DIR] == update_runner.entry_digest(root / NEW_DIR)
    # 已有程序文件不是“新增”，不进归属清单
    assert "run.py" not in digests and "backend" not in digests


def test_digest_changes_when_file_is_modified(tmp_path):
    root, _backup = _v2_scene(tmp_path)
    before = update_runner.entry_digest(root / MARKER)
    (root / MARKER).write_text("用户手动改过\n", encoding="utf-8")
    assert update_runner.entry_digest(root / MARKER) != before


# --------------------------------------------------------------------------- #
# 2. 未被改动的升级新增条目：回滚必须移除
# --------------------------------------------------------------------------- #
def test_rollback_removes_unmodified_new_file_and_dir(tmp_path, no_service):
    root, backup = _v2_scene(tmp_path)
    assert (root / MARKER).exists() and (root / NEW_DIR).is_dir()

    _rollback(root, backup)

    assert not (root / MARKER).exists(), "升级新增、未被改动的程序文件在回滚后必须消失"
    assert not (root / NEW_DIR).exists(), "升级新增的顶层目录同样要按归属证据移除"
    # 旧版本程序文件逐字节恢复
    assert (root / "run.py").read_bytes() == b"print('old')\n"
    assert (root / "README.md").read_bytes() == b"old readme\n"
    assert (root / "VERSION.txt").read_text(encoding="utf-8").strip() == "0.21.13.0"
    assert '"0.21.13.0"' in (root / "backend" / "version.py").read_text(encoding="utf-8")
    # 用户数据与下载目录不受影响
    assert (root / "data" / "user-note.txt").read_text(encoding="utf-8") == "用户数据\n"
    assert (root / "downloads" / "keep.bin").read_bytes() == b"\x00\x01"
    # 事务现场清理干净
    updates = root / "data" / "updates"
    assert not (updates / "swap-old").exists()
    assert not list(updates.glob("prepare-*"))
    j = _journal(root)
    assert j["pruned"] == [MARKER, NEW_DIR]
    assert j["pruned_kept"] == []
    assert j["upgrade_created"] == [] and j["upgrade_digests"] == {}


def test_rollback_of_new_nested_file_inside_existing_dir_is_covered_by_dir_swap(tmp_path, no_service):
    """顶层目录整体换位：程序目录里多出来的文件随旧目录恢复一并消失（版本绑定目录的既有语义）。"""
    root, backup = _v2_scene(tmp_path)
    nested = root / "backend" / "t28-nested-new.py"
    nested.write_text("print('nested')\n", encoding="utf-8")

    _rollback(root, backup)

    assert (root / "backend" / "version.py").read_text(encoding="utf-8").strip().endswith('"0.21.13.0"')
    assert not nested.exists(), "程序目录属于版本绑定目录，回滚按目录整体恢复"
    # 用户数据目录不在版本事务范围内
    assert (root / "data" / "user-note.txt").exists()


# --------------------------------------------------------------------------- #
# 3. 用户改过的升级新增文件：保留
# --------------------------------------------------------------------------- #
def test_rollback_keeps_user_modified_new_file(tmp_path, no_service):
    root, backup = _v2_scene(tmp_path)
    (root / MARKER).write_text("用户升级后自己写的内容\n", encoding="utf-8")

    _rollback(root, backup)

    assert (root / MARKER).exists(), "用户改过的文件不能被回滚删除"
    assert (root / MARKER).read_text(encoding="utf-8") == "用户升级后自己写的内容\n"
    j = _journal(root)
    assert j["pruned"] == [NEW_DIR]
    assert {"name": MARKER, "reason": "modified"} in j["pruned_kept"]


# --------------------------------------------------------------------------- #
# 4. 老日志 / 无日志：没有归属证据就一律保留
# --------------------------------------------------------------------------- #
def test_rollback_keeps_created_entry_without_digest_evidence(tmp_path, no_service):
    root, backup = _v2_scene(tmp_path)
    # 还原成 T28 之前的老日志形态：有 created，没有 upgrade_digests
    updates = root / "data" / "updates"
    j = _journal(root)
    for key in ("upgrade_created", "upgrade_digests", "upgrade_created_at"):
        j.pop(key, None)
    (updates / "update-transaction.json").write_text(
        json.dumps(j, ensure_ascii=False, indent=2), encoding="utf-8")

    _rollback(root, backup)

    assert (root / MARKER).exists(), "没有摘要证据的老日志不得据此删除文件"
    assert (root / NEW_DIR).exists()
    kept = _journal(root)["pruned_kept"]
    assert {"name": MARKER, "reason": "unknown_provenance"} in kept


def test_rollback_without_any_journal_keeps_everything(tmp_path, no_service):
    root, backup = _v2_scene(tmp_path)
    (root / "data" / "updates" / "update-transaction.json").unlink()

    _rollback(root, backup)

    assert (root / MARKER).exists(), "没有事务日志就没有归属证据，保守保留"
    assert (root / "VERSION.txt").read_text(encoding="utf-8").strip() == "0.21.13.0"


def test_rollback_keeps_user_file_created_after_upgrade(tmp_path, no_service):
    root, backup = _v2_scene(tmp_path)
    (root / "my-notes.txt").write_text("用户根目录文件\n", encoding="utf-8")
    (root / "data" / "new-sub").mkdir()
    (root / "data" / "new-sub" / "x.txt").write_text("x", encoding="utf-8")

    _rollback(root, backup)

    assert (root / "my-notes.txt").read_text(encoding="utf-8") == "用户根目录文件\n"
    assert (root / "data" / "new-sub" / "x.txt").read_text(encoding="utf-8") == "x"
    assert not (root / MARKER).exists()


def test_rollback_skips_new_entry_user_already_deleted(tmp_path, no_service):
    root, backup = _v2_scene(tmp_path)
    (root / MARKER).unlink()

    _rollback(root, backup)

    assert not (root / MARKER).exists()
    j = _journal(root)
    assert j["pruned"] == [NEW_DIR]
    assert j["pruned_kept"] == []


# --------------------------------------------------------------------------- #
# 5. 崩溃安全：先写 current 再 rename，撤销回滚能原样挪回
# --------------------------------------------------------------------------- #
def test_prune_writes_current_before_rename(tmp_path, no_service, monkeypatch):
    root, backup = _v2_scene(tmp_path)
    updates = root / "data" / "updates"
    real_replace = update_runner._replace
    seen: dict[str, object] = {}

    def spy(src, dst):
        if Path(dst).name == MARKER and Path(dst).parent.name == "swap-old":
            data = json.loads((updates / "update-transaction.json").read_text(encoding="utf-8"))
            seen["current"] = data.get("current")
            seen["phase"] = data.get("phase")
        return real_replace(src, dst)

    monkeypatch.setattr(update_runner, "_replace", spy)
    _rollback(root, backup)

    assert seen.get("current") == MARKER, "移出前必须先把 current 落盘，强杀后 undo 才知道要挪回"
    assert seen.get("phase") == "swapping"


def test_interrupted_rollback_restores_pruned_entries(tmp_path):
    """回滚移出新增条目后被杀：启动恢复把这次回滚整个撤销，新版本文件必须回来。"""
    root, _backup = _v2_scene(tmp_path)
    updates = root / "data" / "updates"
    stash = updates / "swap-old"
    stash.mkdir(parents=True, exist_ok=True)
    # 现场：旧版本文件已换到位（0.21.13.0），swap-old 里是回滚前的 0.21.13.1，
    # 且新增条目已被移出到 swap-old 并记进 pruned。
    (root / "VERSION.txt").write_text("0.21.13.0\n", encoding="utf-8")
    (root / "run.py").write_text("print('old')\n", encoding="utf-8")
    (stash / "VERSION.txt").write_text("0.21.13.1\n", encoding="utf-8")
    (stash / "run.py").write_text("print('new')\n", encoding="utf-8")
    (stash / MARKER).write_text("drill marker from 0.21.13.1\n", encoding="utf-8")
    (root / MARKER).unlink()
    (updates / "update-transaction.json").write_text(json.dumps({
        "phase": "swapping", "operation": "rollback", "rollback_reason": "manual",
        "target": "0.21.13.0", "from_version": "0.21.13.1", "to_version": "0.21.13.0",
        "items": ["VERSION.txt", "run.py"], "swapped": ["VERSION.txt", "run.py", MARKER],
        "current": "", "created": [], "pruned": [MARKER], "pruned_kept": [],
        "owner_pid": 999999, "owner_instance": "win:dead-instance",
    }, ensure_ascii=False), encoding="utf-8")

    result = update_journal.recover_incomplete(root)

    assert result["action"] == "rollback_undone", result
    assert (root / MARKER).exists(), "撤销回滚后新版本新增的文件必须回到原位"
    assert (root / "VERSION.txt").read_text(encoding="utf-8").strip() == "0.21.13.1"
    assert (root / "run.py").read_text(encoding="utf-8") == "print('new')\n"
    assert not stash.exists()


def test_undo_does_not_delete_user_file_that_reappeared_at_pruned_path(tmp_path):
    """撤销回滚时同名路径已被用户重新占用：保留现场，转人工，不覆盖用户文件。"""
    root = tmp_path / "root"
    updates = root / "data" / "updates"
    stash = updates / "swap-old"
    stash.mkdir(parents=True, exist_ok=True)
    (stash / MARKER).write_text("program file\n", encoding="utf-8")
    (root / MARKER).write_text("用户新建\n", encoding="utf-8")
    (updates / "update-transaction.json").write_text(json.dumps({
        "phase": "swapping", "operation": "rollback", "swapped": [MARKER],
        "current": "", "created": [], "pruned": [MARKER],
        "target": "0.21.13.0", "owner_pid": 999999, "owner_instance": "win:dead-instance",
    }, ensure_ascii=False), encoding="utf-8")

    result = update_journal.undo(root)

    assert (root / MARKER).read_text(encoding="utf-8") == "用户新建\n"
    assert MARKER in result["missing"]


# --------------------------------------------------------------------------- #
# 6. 回滚失败（健康检查不符）→ 撤销回滚，新增条目回到原位
# --------------------------------------------------------------------------- #
def test_failed_rollback_restores_pruned_entries(tmp_path, monkeypatch):
    root, backup = _v2_scene(tmp_path)
    monkeypatch.setattr(update_runner, "run_script", lambda *a, **k: None)
    monkeypatch.setattr(update_runner, "wait_port_closed", lambda *a, **k: True)
    monkeypatch.setattr(update_runner, "wait_health", lambda *a, **k: "0.21.13.9")
    (root / "data" / "workbench.port").write_text("9457", encoding="utf-8")
    status, log_path, _ = _paths(root)

    rc = update_runner.rollback_main(root, backup, "0.21.13.0", status, log_path, 9457)

    assert rc == 1
    data = json.loads(status.read_text(encoding="utf-8"))
    assert data["rollback_state"] == "failed" and data["restored"] is False
    # 撤销回滚：仍是回滚前的 0.21.13.1，升级新增条目必须回来
    assert (root / "VERSION.txt").read_text(encoding="utf-8").strip() == "0.21.13.1"
    assert (root / MARKER).exists()
    assert (root / NEW_DIR).is_dir()


# --------------------------------------------------------------------------- #
# 7. 同一路径在备份里存在时：按旧版本覆盖，不走“移除”
# --------------------------------------------------------------------------- #
def test_entry_present_in_backup_is_restored_not_pruned(tmp_path, no_service):
    root, _backup = _v2_scene(tmp_path)
    # README.md 在升级前就存在，升级覆盖了它；回滚必须恢复旧内容，且不能当成“新增条目”
    j = _journal(root)
    assert "README.md" not in (j.get("upgrade_created") or [])
    _rollback(root, _backup)
    assert (root / "README.md").read_bytes() == b"old readme\n"


# --------------------------------------------------------------------------- #
# 8. 真实 rollback_main 成功路径：状态里带上清理/保留结果
# --------------------------------------------------------------------------- #
def test_rollback_main_reports_pruned_and_kept_in_status(tmp_path, monkeypatch):
    root, backup = _v2_scene(tmp_path)
    (root / MARKER).write_text("用户改过\n", encoding="utf-8")
    (root / "data" / "workbench.port").write_text("9457", encoding="utf-8")
    monkeypatch.setattr(update_runner, "run_script", lambda *a, **k: None)
    monkeypatch.setattr(update_runner, "wait_port_closed", lambda *a, **k: True)
    monkeypatch.setattr(update_runner, "wait_health", lambda *a, **k: "0.21.13.0")
    status, log_path, _ = _paths(root)

    rc = update_runner.rollback_main(root, backup, "0.21.13.0", status, log_path, 9457)

    assert rc == 0
    data = json.loads(status.read_text(encoding="utf-8"))
    assert data["state"] == "done" and data["restored"] is True
    assert data["rollback_state"] == "succeeded"
    assert data["rollback_pruned"] == [NEW_DIR]
    assert data["rollback_kept"] == [{"name": MARKER, "reason": "modified"}]
    assert (root / MARKER).exists(), "用户改过的文件保留"
    assert not (root / NEW_DIR).exists()
    # 清理证据随回滚完成失效，避免下一次回滚误用
    j = _journal(root)
    assert j["upgrade_created"] == [] and j["upgrade_digests"] == {}
    assert (root / "data" / "user-note.txt").exists()
