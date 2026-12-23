"""T14 升级收尾（C-1）与事务日志写入失败（C-3）的故障注入子进程。

用法：python tests/t14_upgrade_child.py <mode> <root> <stage>

模式：
- ``success``：正常跑完一次替换（对照）；
- ``kill_after_commit``：新服务健康检查通过、事务日志写成 committed 之后、写成功状态之前被强杀；
- ``kill_after_status``：成功状态已写、journal.finish 还没执行时被强杀；
- ``journal_fail_preparing``：第一次写 preparing 时模拟“权限拒绝”（一次性，之后恢复写入正常）；
- ``journal_fail_swapping``：第一次写 swapping（进入文件替换前）时模拟写入失败；
- ``replace_fail``：第一次 rename 文件时模拟磁盘错误；
- ``recover``：全新进程调用 update_journal.recover_incomplete；
- ``boot_recover``：走 run.py 真实启动钩子。

每个模式都跑产品真实代码（update_runner.main），只在边界函数外注入一次故障。
"""
from __future__ import annotations

import json
import os
import signal
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _die() -> None:
    if hasattr(signal, "SIGKILL"):
        os.kill(os.getpid(), signal.SIGKILL)
        return
    os._exit(9)


def _patched_runner(root: Path):
    from backend.services import update_runner

    update_runner.run_script = lambda *a, **k: None
    update_runner.wait_port_closed = lambda *a, **k: True
    update_runner.wait_health = lambda *a, **k: "9.9.9"
    update_runner.read_port = lambda *a, **k: 9999
    return update_runner


def _install_faults(mode: str, runner) -> None:
    import update_journal

    if mode == "kill_after_commit":
        real_commit = update_journal.commit

        def commit_then_die(*args, **kwargs):
            result = real_commit(*args, **kwargs)
            _die()
            return result

        update_journal.commit = commit_then_die

    elif mode == "kill_after_status":
        def finish_then_die(*args, **kwargs):
            _die()

        update_journal.finish = finish_then_die

    elif mode in ("journal_fail_preparing", "journal_fail_swapping"):
        want = "preparing" if mode.endswith("preparing") else "swapping"
        real_write = update_journal.write
        state = {"fired": False}

        def flaky_write(root_arg, **fields):
            if not state["fired"] and fields.get("phase") == want:
                state["fired"] = True
                # 真实实现会把 OSError 包装成 JournalWriteError，这里走同一条路径
                tmp = update_journal.journal_path(root_arg)
                try:
                    raise PermissionError(f"模拟拒绝写入：{tmp}")
                except PermissionError as exc:
                    raise update_journal.JournalWriteError(
                        f"事务日志写入失败：{exc}") from exc
            return real_write(root_arg, **fields)

        update_journal.write = flaky_write

    elif mode == "replace_fail":
        state = {"fired": False}

        def failing_replace(src, dst):
            if not state["fired"]:
                state["fired"] = True
                raise OSError(28, "模拟磁盘已满", str(dst))
            real_replace(src, dst)

        real_replace = runner._replace
        runner._replace = failing_replace


def _prepare_backup(root: Path) -> Path:
    backup = root / "data" / "updates" / "fake-backup.zip"
    if not backup.exists():
        import zipfile

        backup.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(backup, "w") as z:
            z.writestr("app/a.py", "OLD")
            z.writestr("app/b.py", "OLD-B")
            z.writestr("cfg.txt", "OLD-CFG")
    return backup


def _run(mode: str, root: Path, stage: Path) -> None:
    runner = _patched_runner(root)
    _install_faults(mode, runner)
    backup = _prepare_backup(root)

    sys.argv = ["update_runner", "--root", str(root), "--stage", str(stage),
                "--target", "9.9.9", "--backup", str(backup),
                "--zip", str(root / "data" / "updates" / "fake-package.zip"),
                "--status", str(root / "data" / "updates" / "status.json"),
                "--log", str(root / "data" / "updates" / "apply.log")]
    rc = runner.main()
    print(json.dumps({"rc": rc}))


def _recover(root: Path, via_boot: bool) -> None:
    if via_boot:
        import importlib.util

        spec = importlib.util.spec_from_file_location("wb_run", str(ROOT / "run.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod._recover_interrupted_update(root)
        result = {"action": "boot-hook-called"}
    else:
        import update_journal

        result = update_journal.recover_incomplete(root)
    payload = {"result": result}
    for key, name in (("journal", "update-transaction.json"), ("status", "status.json")):
        try:
            payload[key] = json.loads(
                (root / "data" / "updates" / name).read_text(encoding="utf-8"))
        except Exception:
            payload[key] = {}
    print(json.dumps(payload, ensure_ascii=False))


def main() -> int:
    mode = sys.argv[1]
    root = Path(sys.argv[2])
    stage = Path(sys.argv[3]) if len(sys.argv) > 3 else Path()
    if mode == "recover":
        _recover(root, via_boot=False)
        return 0
    if mode == "boot_recover":
        _recover(root, via_boot=True)
        return 0
    _run(mode, root, stage)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
