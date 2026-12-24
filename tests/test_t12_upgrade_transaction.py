"""T12 任务 B：升级半更新的事务化恢复（真实子进程强杀 + 新进程恢复）。

T11 记录的是“升级途中被杀会留下半更新，状态不会误报成功”。本轮把这个缺口补上：
替换改成“先完整预拷贝、再逐个 rename 换位”，旧版本先进 swap-old；
启动时 run.py 会读取事务日志，把旧文件挪回原位，绝不留下半新半旧的程序目录。

每个用例都在独立临时目录里跑，绝不动真实 data/。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CHILD = ROOT / "tests" / "t12_upgrade_child.py"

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
    (stage / "data").mkdir(exist_ok=True)  # 更新包里的 data 必须被 PROTECTED 跳过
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


def _assert_old_tree(root: Path) -> None:
    for name, body in OLD_FILES.items():
        assert _read(root, name) == body, f"{name} 没有恢复成旧版本"
    assert not (root / "d_new.py").exists(), "新增文件应该被回退删除"
    assert _read(root, "data/marker.txt") == "KEEP", "用户数据目录不能被事务碰"


def _assert_clean(root: Path) -> None:
    updates = root / "data" / "updates"
    assert not list(updates.glob("prepare-*")), "预拷贝目录应被回收"
    assert not (updates / "swap-old").exists(), "swap-old 应被回收"


@pytest.mark.parametrize("mode", ["kill_prepare", "kill_between", "kill_mid"])
def test_killed_upgrade_is_rolled_back_on_next_boot(tmp_path: Path, mode: str):
    root, stage = _build(tmp_path)
    killed = _child(mode, root, stage)
    assert killed.returncode != 0, f"{mode} 子进程应当被强杀：{killed.stdout}"

    journal = json.loads((root / "data" / "updates" / "update-transaction.json")
                         .read_text(encoding="utf-8"))
    assert journal["phase"] in {"preparing", "prepared", "swapping"}, journal
    status_before = json.loads((root / "data" / "updates" / "status.json")
                               .read_text(encoding="utf-8"))
    assert status_before["state"] != "done", "被杀后不能出现“升级成功”"

    recovered = _child("recover", root, stage)
    assert recovered.returncode == 0, recovered.stderr
    payload = _tail_json(recovered)
    assert payload["result"]["action"] == "recovered", payload
    assert payload["journal"]["phase"] == "recovered"
    assert payload["status"]["state"] == "error"
    assert payload["status"]["restored"] is True
    assert "自动恢复" in payload["status"]["message"]
    _assert_old_tree(root)
    _assert_clean(root)


def test_boot_hook_in_run_py_performs_recovery(tmp_path: Path):
    """run.py 的启动钩子本身要把未完成事务恢复掉（不依赖后端代码）。"""
    root, stage = _build(tmp_path)
    assert _child("kill_mid", root, stage).returncode != 0

    boot = _child("boot_recover", root, stage)
    assert boot.returncode == 0, boot.stderr
    payload = _tail_json(boot)
    assert payload["journal"]["phase"] == "recovered"
    _assert_old_tree(root)
    _assert_clean(root)


def test_recovery_is_idempotent(tmp_path: Path):
    """恢复过一次之后再来一次不能把旧文件弄坏。"""
    root, stage = _build(tmp_path)
    assert _child("kill_between", root, stage).returncode != 0
    assert _child("recover", root, stage).returncode == 0
    again = _child("recover", root, stage)
    payload = _tail_json(again)
    assert payload["result"]["action"] == "none"
    _assert_old_tree(root)


def test_successful_upgrade_replaces_everything_and_cleans_up(tmp_path: Path):
    """正常升级：新版本全量就位、新增文件出现、事务目录清理、状态 done。"""
    root, stage = _build(tmp_path)
    ok = _child("success", root, stage)
    assert ok.returncode == 0, ok.stderr
    assert _tail_json(ok)["rc"] == 0

    for name, body in NEW_FILES.items():
        assert _read(root, name) == body, name
    assert _read(root, "data/marker.txt") == "KEEP", "data/ 必须原样保留"
    assert not (root / "data" / "updates" / "swap-old").exists()
    assert not list((root / "data" / "updates").glob("prepare-*"))
    journal = json.loads((root / "data" / "updates" / "update-transaction.json")
                         .read_text(encoding="utf-8"))
    assert journal["phase"] == "done"
    status = json.loads((root / "data" / "updates" / "status.json")
                        .read_text(encoding="utf-8"))
    assert status["state"] == "done"
    assert status["current"] == "9.9.9"


def test_upgrade_succeeds_without_optional_zip_argument(tmp_path: Path):
    """T22：--zip 是可选参数。不带它时更新器必须照常成功。

    原实现在提交点已经落盘之后还无条件 zip_path.unlink()，没有 --zip 就抛
    AttributeError，把一次已经成功的升级误判成失败并触发回滚。
    """
    root, stage = _build(tmp_path)
    ok = _child("success_nozip", root, stage)
    assert ok.returncode == 0, ok.stderr
    assert _tail_json(ok)["rc"] == 0, ok.stdout

    for name, body in NEW_FILES.items():
        assert _read(root, name) == body, name
    assert _read(root, "data/marker.txt") == "KEEP"
    status = json.loads((root / "data" / "updates" / "status.json")
                        .read_text(encoding="utf-8"))
    assert status["state"] == "done", status
    assert status.get("restored") is not True, "已经提交成功的升级不能被标成已回滚"
    journal = json.loads((root / "data" / "updates" / "update-transaction.json")
                         .read_text(encoding="utf-8"))
    assert journal["phase"] == "done", journal


def test_missing_stash_marks_needs_manual_instead_of_claiming_success(tmp_path: Path):
    """swap-old 里的旧文件丢了：必须标记需要人工处理，而不是假装恢复成功。"""
    root, stage = _build(tmp_path)
    assert _child("kill_between", root, stage).returncode != 0
    # 人为把唯一能救回来的旧文件删掉，模拟两块盘都坏了
    stash = root / "data" / "updates" / "swap-old"
    for path in stash.glob("*"):
        if path.is_dir():
            import shutil

            shutil.rmtree(path)
    recovered = _child("recover", root, stage)
    payload = _tail_json(recovered)
    assert payload["result"]["action"] == "needs_manual", payload
    assert payload["journal"]["phase"] == "needs_manual"
    assert payload["status"]["needs_manual"] is True
    assert "apply_update.py --restore" in payload["status"]["message"]
    assert payload["status"]["state"] == "error"


def _fake_swapped_state(root: Path, owner_pid: int) -> None:
    """把目录摆成“替换已完成、执行器还没写 done”的瞬间。"""
    import shutil

    updates = root / "data" / "updates"
    stash = updates / "swap-old"
    stash.mkdir(parents=True, exist_ok=True)
    (root / "app").mkdir(parents=True, exist_ok=True)
    (root / "app" / "a.py").write_text(NEW_FILES["app/a.py"], encoding="utf-8")
    (stash / "app").mkdir(parents=True, exist_ok=True)
    (stash / "app" / "a.py").write_text(OLD_FILES["app/a.py"], encoding="utf-8")
    (root / "cfg.txt").write_text(NEW_FILES["cfg.txt"], encoding="utf-8")
    (stash / "cfg.txt").write_text(OLD_FILES["cfg.txt"], encoding="utf-8")
    journal = {
        "phase": "swapped", "target": "v9.9.9", "from_version": "9.9.8",
        "items": ["app", "cfg.txt"], "swapped": ["app", "cfg.txt"], "current": "",
        "created": [], "owner_pid": owner_pid, "updated_at": __import__("time").time(),
    }
    (updates / "update-transaction.json").write_text(
        json.dumps(journal, ensure_ascii=False), encoding="utf-8")


def test_recovery_skipped_while_owner_runner_still_alive(tmp_path: Path):
    """执行器还活着时，新服务的启动恢复不能把刚换好的文件又撤回去。"""
    root, stage = _build(tmp_path)
    _fake_swapped_state(root, os.getpid())     # 本测试进程 = 还活着的执行器

    payload = _tail_json(_child("recover", root, stage))
    assert payload["result"]["action"] == "in_progress", payload
    assert payload["journal"]["phase"] == "swapped", "不能改事务状态"
    assert _read(root, "app/a.py") == NEW_FILES["app/a.py"], "新版本必须留在原位"
    assert (root / "data" / "updates" / "swap-old" / "app" / "a.py").exists()

    # 执行器真的没了（用不存在的 PID 模拟）：这时才允许回退
    _fake_swapped_state(root, 999999)
    payload = _tail_json(_child("recover", root, stage))
    assert payload["result"]["action"] == "recovered", payload
    assert _read(root, "app/a.py") == OLD_FILES["app/a.py"]

