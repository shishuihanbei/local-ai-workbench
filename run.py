#!/usr/bin/env python
"""启动入口：python run.py [--host 0.0.0.0] [--port 9100] [--reload]"""
from __future__ import annotations

import argparse
import os
import sys
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


def _recover_interrupted_update(root: Path) -> None:
    """导入 backend 之前先把被强杀中断的升级事务恢复完。

    升级替换文件途中进程被杀时，程序目录可能是“新旧混合”状态：直接 import
    backend 有可能起不来。这里只依赖标准库（update_journal），先把旧文件挪回原位，
    再启动服务；恢复结果写进 data/updates/status.json，控制台能看到“已自动恢复”。
    """
    try:
        import update_journal  # noqa: PLC0415

        result = update_journal.recover_incomplete(root)
        action = str(result.get("action") or "none")
        if action != "none":
            print(f"[update-recovery] {action}: {result}", file=sys.stderr)
    except Exception as exc:  # 恢复失败不能挡住启动本身
        print(f"[update-recovery] skipped: {exc}", file=sys.stderr)


def main() -> None:
    import uvicorn  # noqa: PLC0415

    _recover_interrupted_update(ROOT)

    from backend.config import load_config  # noqa: PLC0415

    cfg = load_config()
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default=cfg.get("host", "0.0.0.0"))
    ap.add_argument("--port", type=int, default=int(cfg.get("port", 9100)))
    ap.add_argument("--reload", action="store_true")
    ap.add_argument("--open", action="store_true", help="启动后自动打开浏览器")
    args = ap.parse_args()
    # 让内网穿透等运行期功能拿到真实监听端口（start 脚本可能用 --port 覆盖配置默认值）
    os.environ["WORKBENCH_PORT"] = str(args.port)
    if args.open:
        webbrowser.open(f"http://127.0.0.1:{args.port}")
    uvicorn.run("backend.main:app", host=args.host, port=args.port,
                reload=args.reload, log_level=cfg.get("log_level", "info").lower(),
                access_log=False)


if __name__ == "__main__":
    main()
