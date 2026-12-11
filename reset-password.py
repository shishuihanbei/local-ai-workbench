#!/usr/bin/env python
"""本机管理员密码重置。

适用场景：唯一管理员忘记密码，且没有绑定手机/邮箱验证码登录。
必须在运行工作台的那台机器上执行；脚本只改本地 SQLite，不经过网页接口。
"""
from __future__ import annotations

import argparse
import getpass
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

try:
    from backend.config import DB_PATH
    from backend.security import hash_password, password_problem
except Exception as exc:  # 通常是没装依赖，或没在完整安装目录里运行
    print(f"无法加载工作台后端：{exc}")
    print("请先运行 start.bat / start.sh 完成安装，再执行本脚本。")
    raise SystemExit(1)


def admins() -> list[dict]:
    with sqlite3.connect(DB_PATH, timeout=10) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(
            "SELECT id,username,disabled FROM users WHERE role='admin' ORDER BY id"
        )]


def backup_db() -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = DB_PATH.with_name(f"{DB_PATH.name}.bak-{stamp}")
    n = 1
    while target.exists():
        target = DB_PATH.with_name(f"{DB_PATH.name}.bak-{stamp}-{n}")
        n += 1
    src = sqlite3.connect(DB_PATH, timeout=10)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description="重置本地 AI 工作台管理员密码")
    parser.add_argument("--username", default="admin", help="管理员用户名，默认 admin")
    parser.add_argument("--list", action="store_true", help="只列出管理员账号")
    parser.add_argument("--password", help="新密码（仅自动化用，会进入命令历史，日常请交互输入）")
    args = parser.parse_args()

    if not DB_PATH.exists():
        print(f"找不到数据库：{DB_PATH}")
        print("请确认工作台已经安装并至少启动过一次。")
        return 1

    rows = admins()
    if args.list:
        if not rows:
            print("当前没有管理员账号。")
            return 1
        for r in rows:
            print(f"{r['username']}  id={r['id']}  {'已禁用' if r['disabled'] else '正常'}")
        return 0
    if not rows:
        print("当前没有管理员账号；请打开工作台完成首次初始化。")
        return 1

    target = next((r for r in rows if r["username"] == args.username), None)
    if not target:
        print(f"找不到管理员：{args.username}")
        print("现有管理员：" + "、".join(r["username"] for r in rows))
        return 1
    if target["disabled"]:
        print(f"管理员 {target['username']} 已被禁用，请先启用账号。")
        return 1

    if args.password:
        password = args.password
    else:
        password = getpass.getpass(f"为管理员 {target['username']} 设置新密码：")
        again = getpass.getpass("再输入一次：")
        if password != again:
            print("两次输入不一致，未修改。")
            return 1

    problem = password_problem(password)
    if problem:
        print(f"密码不符合要求：{problem}")
        return 1

    backup = backup_db()
    conn = sqlite3.connect(DB_PATH, timeout=10)
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("UPDATE users SET password_hash=? WHERE id=?",
                     (hash_password(password), target["id"]))
        conn.execute("UPDATE sessions SET revoked=1 WHERE user_id=?", (target["id"],))
        conn.execute(
            "INSERT INTO audit_logs(ts,user_id,username,action,target,detail,status,ip,trace_id) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (time.time(), None, "system-cli", "admin.password_reset_cli", target["username"],
             f"backup={backup}", "ok", "", ""))
        conn.commit()
    finally:
        conn.close()

    print(f"已重置管理员 {target['username']} 的密码。")
    print(f"数据库备份：{backup}")
    print("该账号的旧登录会话已全部失效，请刷新页面后用新密码登录。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
