"""T16 F01/F03 的故障注入子进程。

用法：python tests/t16_upgrade_child.py <mode> <target_root> [stage] [backup]

模式：
- ``swap_kill``：真实执行一次替换，在第二个文件 rename 之后立刻 SIGKILL
  （事务日志已写 swapping / swapped，root 处于半新半旧）；
- ``recover``：全新进程调用 target_root 里的 ``update_journal.recover_incomplete``；
- ``recover_log_fail``：同上，但事务日志**持续**写不进去（模拟磁盘/权限故障未恢复）；
- ``apply_no_journal``：target_root 缺 ``update_journal.py`` 时直接调
  ``apply_tree_transactional``，验证是否 fail-closed；
- ``run_hook``：走 target_root 里 run.py 的真实启动钩子。

所有模式都用 target_root 自身的 backend/update_journal.py（迁移包解出来的那份），
不借用开发仓库的代码。
"""
from __future__ import annotations

import json
import os
import signal
import sys
from pathlib import Path


def _die() -> None:
    if hasattr(signal, "SIGKILL"):
        os.kill(os.getpid(), signal.SIGKILL)
        return
    os._exit(9)


def _bootstrap(root: Path) -> None:
    root = root.resolve()
    sys.path.insert(0, str(root))
    here = Path(__file__).resolve().parent
    sys.path[:] = [p for p in sys.path if p and Path(p).resolve() not in (here, here.parent)]
    os.chdir(root)


def _stub_scripts(runner) -> None:
    runner.run_script = lambda *a, **k: None
    runner.wait_port_closed = lambda *a, **k: True
    runner.wait_health = lambda *a, **k: "9.9.9"
    runner.read_port = lambda *a, **k: 9999


def _run_apply(root: Path, stage: Path, backup: Path, kill_after: int | None) -> None:
    from backend.services import update_runner

    _stub_scripts(update_runner)
    if kill_after is not None:
        real_replace = update_runner._replace
        state = {"n": 0}

        def counting_replace(src, dst):
            real_replace(src, dst)
            state["n"] += 1
            if state["n"] >= kill_after:
                _die()

        update_runner._replace = counting_replace

    updates = root / "data" / "updates"
    status = updates / "status.json"
    log_path = updates / "apply.log"
    status.parent.mkdir(parents=True, exist_ok=True)
    update_runner.write_status(status, "applying", "开始", 1, {"target": "9.9.9"})
    try:
        update_runner.apply_tree_transactional(
            stage, root, status, 82, 95, log_path,
            target="9.9.9", backup=backup, from_version="1.0.0")
        print(json.dumps({"ok": True}))
    except Exception as exc:  # noqa: BLE001 - 只把异常类型/文案带回父进程
        print(json.dumps({"ok": False, "error": type(exc).__name__, "message": str(exc)},
                         ensure_ascii=False))


def _run_main(root: Path, stage: Path, backup: Path, fail_commit: bool) -> None:
    """跑真实的 update_runner.main()，只在“写提交点”这一处注入持久失败。"""
    import update_journal

    from backend.services import update_runner

    _stub_scripts(update_runner)
    if fail_commit:
        def boom(*args, **kwargs):
            raise update_journal.JournalWriteError("模拟：提交点写入失败")

        update_journal.commit = boom
        if update_runner.journal_module(root) is not update_journal:
            update_runner.journal_module(root).commit = boom

    updates = root / "data" / "updates"
    updates.mkdir(parents=True, exist_ok=True)
    sys.argv = ["apply_update", "--root", str(root), "--stage", str(stage),
                "--target", "9.9.9", "--backup", str(backup),
                "--status", str(updates / "status.json"),
                "--log", str(updates / "apply.log")]
    rc = update_runner.main()
    print(json.dumps({"rc": rc}))


def _dump(root: Path, payload: dict) -> None:
    for key, name in (("journal", "update-transaction.json"), ("status", "status.json")):
        try:
            payload[key] = json.loads((root / "data" / "updates" / name).read_text(encoding="utf-8"))
        except Exception:
            payload[key] = {}
    print(json.dumps(payload, ensure_ascii=False))


def _recover(root: Path, fail_log: bool) -> None:
    import update_journal

    if fail_log:
        def boom(*args, **kwargs):
            raise update_journal.JournalWriteError("模拟：事务日志持续写不进去")

        update_journal.write = boom
    result = update_journal.recover_incomplete(root)
    _dump(root, {"result": result})


def _run_hook(root: Path) -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location("wb_run", str(root / "run.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod._recover_interrupted_update(root)
    _dump(root, {"result": {"action": "boot-hook-called"}})


def main() -> int:
    mode = sys.argv[1]
    root = Path(sys.argv[2])
    _bootstrap(root)
    if mode == "swap_kill":
        kill_after = int(os.environ.get("T16_KILL_AFTER", "2"))
        _run_apply(root, Path(sys.argv[3]), Path(sys.argv[4]), kill_after=kill_after)
    elif mode == "apply_no_journal":
        _run_apply(root, Path(sys.argv[3]), Path(sys.argv[4]), kill_after=None)
    elif mode == "apply_ok":
        _run_apply(root, Path(sys.argv[3]), Path(sys.argv[4]), kill_after=None)
    elif mode == "main_commit_fail":
        _run_main(root, Path(sys.argv[3]), Path(sys.argv[4]), fail_commit=True)
    elif mode == "recover":
        _recover(root, fail_log=False)
    elif mode == "recover_log_fail":
        _recover(root, fail_log=True)
    elif mode == "run_hook":
        _run_hook(root)
    else:
        raise SystemExit(f"未知模式：{mode}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
