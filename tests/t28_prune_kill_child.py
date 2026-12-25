"""T28 强杀子进程：跑真实 rollback_main，在“移出升级新增条目”的前/后或收尾清理时留出被杀窗口。

父进程用外部 ``taskkill /F /T`` 杀掉本进程，而不是在本进程里抛异常模拟中断。
用法：
  python tests/t28_prune_kill_child.py --root R --backup B --status S --log L --port P \
      --mode before-move|after-move|after-commit --marker NAME
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from backend.services import update_runner  # noqa: E402
import update_journal  # noqa: E402

WINDOW_SECONDS = 30


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    ap.add_argument("--backup", required=True)
    ap.add_argument("--status", required=True)
    ap.add_argument("--log", required=True)
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--mode", required=True)
    ap.add_argument("--marker", required=True)
    args = ap.parse_args()

    root = Path(args.root)
    marker = args.marker
    mode = args.mode

    update_runner.run_script = lambda *a, **k: None
    update_runner.wait_port_closed = lambda *a, **k: True
    update_runner.wait_health = lambda *a, **k: "0.21.13.0"

    real_replace = update_runner._replace
    updates = root / "data" / "updates"
    signal = updates / "t28-kill-signal.json"

    def _signal(point: str, stash: bool) -> None:
        # 单独的信号文件：父进程轮询它，不去反复打开 journal（Windows 上并发读会让
        # os.replace 目标被占用，反而干扰被测代码本身）。
        try:
            signal.parent.mkdir(parents=True, exist_ok=True)
            signal.write_text(json.dumps({"point": point, "stash": stash, "pid": os.getpid()}),
                              encoding="utf-8")
        except Exception:
            pass

    def slow_replace(src, dst):
        dst_path = Path(dst)
        if dst_path.name == marker and dst_path.parent.name == "swap-old":
            if mode == "before-move":
                _signal("before-move", False)
                time.sleep(WINDOW_SECONDS)   # journal 已写 current，文件还没动
            real_replace(src, dst)
            if mode == "after-move":
                _signal("after-move", True)
                time.sleep(WINDOW_SECONDS)   # 文件已进 swap-old，swapped/pruned 还没落盘
            return
        real_replace(src, dst)

    update_runner._replace = slow_replace

    if mode == "after-commit":
        real_remove = update_journal._remove

        def slow_remove(path):
            if Path(path).name == "swap-old":
                _signal("after-commit", True)
                time.sleep(WINDOW_SECONDS)   # 提交点已落盘，收尾清理时被杀
            return real_remove(path)

        update_journal._remove = slow_remove

    return update_runner.rollback_main(root, Path(args.backup), "0.21.13.0",
                                       Path(args.status), Path(args.log), args.port)


if __name__ == "__main__":
    raise SystemExit(main())
