"""根目录一键更新 / 恢复的命令行入口。

双击 `update.bat`（Windows）或 `update.sh`（Linux / macOS）就会调用这里。
真正的检查、下载、校验、备份、替换、重启都复用控制台里那套已经验证过的链路
（`backend/services/updater.py` + `update_runner.py`），这里只负责：

- 一个能看懂的进度：百分比 + 中文说明；
- 更新失败时由执行器自动回滚，这里把原因原样打出来；
- 额外提供「回滚到上一次更新前的版本」和「看看有哪些备份」。

用法：
  python -m backend.services.update_cli            # 交互：有新版就更新，没新版就问要不要回滚
  python -m backend.services.update_cli --auto     # 无人值守：有新版本就装，没有就退出
  python -m backend.services.update_cli --restore  # 直接回滚到上一次更新前的版本
  python -m backend.services.update_cli --restore workbench-0.13.0.6-20261204-220000.zip
  python -m backend.services.update_cli --list     # 只列出可回滚的备份
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
import urllib.request
from pathlib import Path

from ..config import BASE_DIR, DATA_DIR, load_config
from ..version import VERSION
from . import updater

ACTIVE_STATES = ("downloading", "checking", "backup", "applying", "restarting", "restoring")
DONE_STATE = "done"
ERROR_STATE = "error"


def _out(text: str = "") -> None:
    print(text, flush=True)


def _port() -> int:
    """实际监听端口：优先 data/workbench.port（-Port 启动时只写这个文件），再看 config。"""
    try:
        raw = (Path(DATA_DIR) / "workbench.port").read_text("utf-8").strip()
        port = int(raw)
        if port > 0:
            return port
    except Exception:
        pass
    try:
        return int(load_config().get("port") or 9100)
    except Exception:
        return 9100


def _console_url(port: int) -> str:
    host = str(load_config().get("host") or "").strip()
    if host in ("", "0.0.0.0", "::"):
        return f"http://127.0.0.1:{port}/console/"
    return f"http://{host}:{port}/console/"


def _health(port: int) -> str:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as r:
            return str(json.loads(r.read().decode("utf-8")).get("version") or "")
    except Exception:
        return ""


def _line(progress: int, message: str) -> None:
    bar_len = 24
    filled = max(0, min(bar_len, int(bar_len * max(0, min(100, progress)) / 100)))
    bar = "█" * filled + "·" * (bar_len - filled)
    sys.stdout.write(f"\r  [{bar}] {progress:3d}%  {message[:60]:<60}")
    sys.stdout.flush()


def _watch(port: int, seconds: int = 420) -> dict:
    """等执行器把状态写到终态，顺便把进度打到终端。

    「更新进程已退出」这类结论可能是查询 PID 时的一时误判（Windows 上执行器刚由 WMI
    创建时可能查不到），真实更新还在跑。遇到它先等 3 秒再看一次，别急着报失败。
    """
    deadline = time.time() + seconds
    last = ""
    retried = False
    while time.time() < deadline:
        st = updater.get_status()
        state = str(st.get("state") or "")
        msg = str(st.get("message") or "")
        progress = int(st.get("progress") or 0)
        if msg != last:
            _line(progress, msg)
            last = msg
        if state in (DONE_STATE, ERROR_STATE):
            if state == ERROR_STATE and not retried and ("中断" in msg or "已退出" in msg):
                retried = True
                time.sleep(3)
                again = updater.get_status()
                if str(again.get("state") or "") in ACTIVE_STATES:
                    continue
            sys.stdout.write("\n")
            return st
        if state not in ACTIVE_STATES:
            # 还没被执行器接管，或被人为重置；再等一轮
            time.sleep(0.8)
            continue
        time.sleep(0.8)
    sys.stdout.write("\n")
    return updater.get_status()


def _print_backups(backups: list[dict], limit: int = 20) -> None:
    for idx, item in enumerate(backups[:limit], 1):
        _out(f"  {idx:>2}. {item['name']}   {item['bytes'] / 2**20:.1f} MB   {item['label']}")


def cmd_list() -> int:
    backups = updater.list_backups()
    if not backups:
        _out("目前没有可回滚的备份。备份只在「成功走过一次更新」时生成。")
        return 0
    _out("可回滚的备份（新的在上）：")
    _print_backups(backups)
    return 0


def _pick_backup(backups: list[dict]) -> dict | None:
    """让用户挑一个备份：编号，回车取最新。"""
    if len(backups) == 1:
        return backups[0]
    _out("可回滚的备份（新的在上）：")
    _print_backups(backups)
    _out("")
    try:
        raw = input(f"要回滚到哪一版？输入编号 [1 = {backups[0]['version'] or '最新'}]：").strip()
    except (EOFError, KeyboardInterrupt):
        _out("")
        return None
    if not raw:
        return backups[0]
    try:
        idx = int(raw)
    except ValueError:
        _out(f"「{raw}」不是编号，已取消。")
        return None
    if not 1 <= idx <= min(len(backups), 20):
        _out(f"编号 {idx} 不在列表里，已取消。")
        return None
    return backups[idx - 1]


def _gap_warning(version: str) -> str:
    """备份和当前版本差得远时给一句实话，别让人以为只是退一个小版本。"""
    old = updater.version_key(version)
    now = updater.version_key(VERSION)
    if not version:
        return "这个备份的文件名里没有版本号，回滚后版本会退回备份里的代码。"
    if old[:2] != now[:2]:
        return (f"注意：这个备份是 {version}，当前是 {VERSION}，跨度很大——"
                "回滚会把程序代码整批退到那一版（数据、模型、配置不动），新功能会一起消失。")
    if old < now:
        return f"这个备份是 {version}，比当前 {VERSION} 旧，回滚后版本会退回 {version}。"
    return f"这个备份是 {version}，和当前 {VERSION} 相同，回滚只用于修坏掉的代码。"


def cmd_restore(name: str = "") -> int:
    runtime = updater.runtime_support()
    if not runtime["supported"]:
        _out(f"这个环境不能在内部回滚：{runtime['reason']}")
        return 2
    backups = updater.list_backups()
    if not backups:
        _out("没有可回滚的备份：只有成功走过一次更新，才会留下更新前的代码快照。")
        return 1
    if name:
        chosen = next((b for b in backups if b["name"] == name), None)
        if not chosen:
            _out(f"没有找到备份 {name}，可以先运行 update.bat --list 看看有哪些。")
            return 1
    else:
        chosen = _pick_backup(backups)
        if not chosen:
            _out("已取消。")
            return 0

    version = str(chosen.get("version") or "")
    _out(f"将要回滚到：{chosen['label']}")
    _out(_gap_warning(version))
    big_gap = bool(version) and updater.version_key(version)[:2] != updater.version_key(VERSION)[:2]
    prompt = "跨度很大，确实要回滚请输入 yes：" if big_gap else "确认回滚吗？(y/N) "
    try:
        answer = input(prompt).strip().lower()
    except (EOFError, KeyboardInterrupt):
        _out("")
        return 0
    need = ("yes", "是") if big_gap else ("y", "yes", "是")
    if answer not in need:
        _out("已取消，什么都没改。")
        return 0

    ok, message, _info = updater.start_rollback(chosen["name"])
    if not ok:
        _out(f"没能开始回滚：{message}")
        return 1
    _out("开始回滚，请保持这个窗口开着…\n")
    status = _watch(_port())
    if status.get("state") == DONE_STATE:
        port = _port()
        got = _health(port) or str(status.get("current") or "")
        _out(f"已回滚，当前版本 {got or '已启动'}。")
        _out(f"控制台：{_console_url(port)}")
        return 0
    _out(f"回滚失败：{status.get('error') or status.get('message') or '未知原因'}")
    _out(f"详细日志：{Path(BASE_DIR) / 'data' / 'updates' / 'apply.log'}")
    return 1


def cmd_update(auto: bool = False) -> int:
    runtime = updater.runtime_support()
    if not runtime["supported"]:
        _out(f"这个环境不能在内部更新：{runtime['reason']}")
        return 2

    _out(f"当前版本：{VERSION}")
    _out("正在向 GitHub 查询最新版本…")
    try:
        info = asyncio.run(updater.check_for_update(force=True))
    except Exception as exc:
        _out(f"检查更新失败：{exc}")
        _out("网络不通时可以稍后再点一次；也可以直接看控制台「部署 → 版本更新」。")
        return 1

    latest = info.get("latest") or {}
    tag = str(latest.get("tag") or "")
    _out(f"最新版本：{tag or '未知'}")
    if not info.get("has_update"):
        if info.get("skipped"):
            _out(f"当前版本已是最新（{info.get('skipped_tag')} 之前被标记为跳过）。")
        else:
            _out("已经是最新版本，不需要更新。")
        backups = updater.list_backups()
        if backups and not auto:
            _out(f"如果想退回上一版，可以回滚到：{backups[0]['label']}")
            answer = input("要现在回滚到这一版吗？(y/N) ").strip().lower()
            if answer in ("y", "yes", "是"):
                return cmd_restore("")
        return 0

    notes = str(latest.get("body") or "").strip()
    if notes:
        head = "\n".join(notes.splitlines()[:8])
        _out("\n更新说明（节选）：")
        _out(head)
    _out("")
    if not auto:
        answer = input(f"要把 {VERSION} 更新到 {tag} 吗？更新期间服务会重启。(Y/n) ").strip().lower()
        if answer not in ("", "y", "yes", "是"):
            _out("已取消，什么都没改。")
            return 0

    ok, message = updater.start_update(tag)
    if not ok:
        _out(f"没能开始更新：{message}")
        return 1
    _out(f"开始更新到 {tag}，请保持这个窗口开着…\n")
    status = _watch(_port())
    if status.get("state") == DONE_STATE:
        port = _port()
        version = _health(port) or str(status.get("current") or "")
        _out(f"更新完成，当前版本 {version or '已启动'}。")
        _out(f"控制台：{_console_url(port)}")
        return 0
    reason = str(status.get("error") or status.get("message") or "未知原因")
    if status.get("restored"):
        _out(f"更新没有成功，已经自动回滚到上一个版本：{reason}")
    else:
        _out(f"更新失败：{reason}")
        _out(f"详细日志：{Path(BASE_DIR) / 'data' / 'updates' / 'apply.log'}")
    return 1





def menu() -> int:
    _out("=" * 58)
    _out("  本地 AI 工作台 · 一键更新 / 恢复")
    _out(f"  当前版本 {VERSION}   控制台 {_console_url(_port())}")
    _out("=" * 58)
    _out("  1) 检查并更新到最新版本")
    _out("  2) 回滚到更新前的代码备份（会先列出备份让你挑）")
    _out("  3) 看看有哪些可回滚的备份")
    _out("  0) 退出")
    _out("")
    try:
        choice = input("请选择 [1]：").strip() or "1"
    except (EOFError, KeyboardInterrupt):
        _out("")
        return 2
    if choice == "1":
        return cmd_update()
    if choice == "2":
        return cmd_restore("")
    if choice == "3":
        return cmd_list()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    flags = {a.lower() for a in args if a.startswith("-")}
    plain = [a for a in args if not a.startswith("-")]
    if "--list" in flags:
        return cmd_list()
    if "--restore" in flags:
        return cmd_restore(plain[0] if plain else "")
    if "--auto" in flags:
        return cmd_update(auto=True)
    return menu()


if __name__ == "__main__":
    raise SystemExit(main())
