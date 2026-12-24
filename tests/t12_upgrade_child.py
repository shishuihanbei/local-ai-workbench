"""T12 升级事务故障注入子进程。

用法：python tests/t12_upgrade_child.py <mode> <root> <stage>

模式：
- ``kill_prepare``：预拷贝阶段被强杀（root 尚未改动）；
- ``kill_between``：旧文件已挪到 swap-old、新文件还没换上去时被强杀；
- ``kill_mid``：第二个条目换到一半被强杀（半新半旧 + 旧文件在 swap-old）；
- ``recover``：全新进程里调用 update_journal.recover_incomplete（等价于启动时的恢复）；
- ``boot_recover``：走 run.py 的真实启动钩子 _recover_interrupted_update；
- ``success``：正常跑完一次替换（验证成功路径没被事务逻辑改坏）。

每个模式都走产品真实代码（update_runner.main），只在边界函数外注入一次中断。
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _die() -> None:
    """不给 finally / atexit 机会的强杀（Windows 用 os._exit）。"""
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


def _run(mode: str, root: Path, stage: Path) -> None:
    runner = _patched_runner(root)

    if mode == "kill_prepare":
        real_copytree = shutil.copytree

        def copy_then_die(src, dst, **kwargs):
            real_copytree(src, dst, **kwargs)
            _die()

        runner.shutil.copytree = copy_then_die

    elif mode == "kill_between":
        real_replace = runner._replace
        calls = {"n": 0}

        def replace_then_die(src, dst):
            calls["n"] += 1
            if calls["n"] == 2:
                _die()          # 第一个条目：旧文件已挪走，新文件还没换上来
            real_replace(src, dst)

        runner._replace = replace_then_die

    elif mode == "kill_mid":
        real_replace = runner._replace
        calls = {"n": 0}

        def replace_then_die(src, dst):
            calls["n"] += 1
            if calls["n"] == 4:
                _die()          # 第二个条目：旧文件已挪走，新文件还没换上来
            real_replace(src, dst)

        runner._replace = replace_then_die

    backup = root / "data" / "updates" / "fake-backup.zip"
    if not backup.exists():
        import zipfile

        backup.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(backup, "w") as z:
            z.writestr("app/a.py", "OLD")
            z.writestr("app/b.py", "OLD-B")

    sys.argv = ["update_runner", "--root", str(root), "--stage", str(stage),
                "--target", "9.9.9", "--backup", str(backup),
                "--status", str(root / "data" / "updates" / "status.json"),
                "--log", str(root / "data" / "updates" / "apply.log")]
    if mode != "success_nozip":
        # T22：不带 --zip 时更新器必须照常成功（--zip 是可选参数）
        sys.argv[5:5] = ["--zip", str(root / "data" / "updates" / "fake-package.zip")]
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
    j = {}
    try:
        j = json.loads((root / "data" / "updates" / "update-transaction.json")
                       .read_text(encoding="utf-8"))
    except Exception:
        pass
    status = {}
    try:
        status = json.loads((root / "data" / "updates" / "status.json")
                            .read_text(encoding="utf-8"))
    except Exception:
        pass
    print(json.dumps({"result": result, "journal": j, "status": status}, ensure_ascii=False))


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
