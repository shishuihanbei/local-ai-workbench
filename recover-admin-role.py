#!/usr/bin/env python
"""本机管理员角色紧急恢复。

适用场景：升级后系统超级角色丢失、历史管理员角色迁移异常，或唯一超级管理员
被误操作。必须在运行工作台的本机执行；只改本地 SQLite，不经过网页接口。
每次写入前用 SQLite backup API 备份，并写 audit_logs 与 admin_role_migrations。
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

try:
    from backend.config import DB_PATH
except Exception as exc:  # 通常是没装依赖，或没在完整安装目录里运行
    print(f"无法加载工作台后端：{exc}")
    print("请先运行 start.bat / start.sh 完成安装，再执行本脚本。")
    raise SystemExit(1)


def backup_db() -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = DB_PATH.with_name(f"{DB_PATH.name}.bak-admin-recover-{stamp}")
    n = 1
    while target.exists():
        target = DB_PATH.with_name(f"{DB_PATH.name}.bak-admin-recover-{stamp}-{n}")
        n += 1
    src = sqlite3.connect(DB_PATH, timeout=10)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    check = sqlite3.connect(target)
    try:
        rows = check.execute("PRAGMA quick_check").fetchall()
        if not rows or any(str(r[0]).lower() != "ok" for r in rows):
            raise RuntimeError(f"备份校验失败：{target}")
    finally:
        check.close()
    return target


def _rows(sql: str) -> list[dict]:
    with sqlite3.connect(DB_PATH, timeout=10) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(sql)]


def list_admins() -> list[dict]:
    return _rows(
        "SELECT u.id,u.username,u.disabled,u.admin_role_id,r.name role_name,r.is_super "
        "FROM users u LEFT JOIN admin_roles r ON r.id=u.admin_role_id "
        "WHERE u.role='admin' ORDER BY u.id")


def list_roles() -> list[dict]:
    return _rows("SELECT id,name,is_super FROM admin_roles ORDER BY id")


def system_role(conn: sqlite3.Connection) -> int:
    row = conn.execute(
        "SELECT id FROM admin_roles WHERE is_super=1 ORDER BY id LIMIT 1").fetchone()
    if row:
        return int(row[0])
    base = "系统超级管理员"
    name = base
    n = 2
    while conn.execute("SELECT id FROM admin_roles WHERE name=?", (name,)).fetchone():
        name = f"{base}-{n}"
        n += 1
    cur = conn.execute(
        "INSERT INTO admin_roles(name,permissions,is_super,created_at) VALUES(?,?,1,?)",
        (name, "[]", time.time()))
    return int(cur.lastrowid)


def main() -> int:
    parser = argparse.ArgumentParser(description="本机恢复管理员角色绑定")
    parser.add_argument("--list", action="store_true", help="只列出管理员与角色")
    parser.add_argument("--username", help="要修复的管理员用户名")
    parser.add_argument("--bind-super", action="store_true", help="绑定系统超级角色")
    parser.add_argument("--role-id", type=int, help="绑定指定普通角色 ID")
    parser.add_argument("--enable", action="store_true", help="同时启用该账号")
    parser.add_argument("--confirm", action="store_true", help="确认执行写入")
    args = parser.parse_args()

    if not DB_PATH.exists():
        print(f"找不到数据库：{DB_PATH}")
        print("请确认工作台已经安装并至少启动过一次。")
        return 1

    if args.list:
        for r in list_admins():
            print(f"{r['username']}  id={r['id']}  role_id={r['admin_role_id'] or '-'}  "
                  f"role={r['role_name'] or '未绑定'}  "
                  f"{'系统超级' if r['is_super'] else '普通角色'}  "
                  f"{'已禁用' if r['disabled'] else '正常'}")
        print("可用角色：")
        for r in list_roles():
            print(f"  id={r['id']}  {r['name']}  {'系统超级' if r['is_super'] else '普通'}")
        return 0

    if not args.username:
        print("必须指定 --username，或使用 --list 查看。")
        return 1
    if args.bind_super == bool(args.role_id):
        print("必须且只能指定 --bind-super 或 --role-id 之一。")
        return 1
    if not args.confirm:
        print("写操作需要加 --confirm；本脚本会先备份数据库再修改。")
        return 1

    admins = list_admins()
    target = next((r for r in admins if r["username"] == args.username), None)
    if not target:
        print(f"找不到管理员：{args.username}")
        return 1

    backup = backup_db()
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("BEGIN IMMEDIATE")
        new_role_id = system_role(conn) if args.bind_super else int(args.role_id)
        role = conn.execute(
            "SELECT id,name,is_super FROM admin_roles WHERE id=?", (new_role_id,)).fetchone()
        if not role:
            raise RuntimeError(f"角色不存在：{new_role_id}")
        if args.role_id and role["is_super"]:
            raise RuntimeError("普通角色 ID 不能指向系统超级角色，请改用 --bind-super")
        conn.execute(
            "UPDATE users SET admin_role_id=?,disabled=? WHERE id=?",
            (new_role_id, 0 if args.enable else target["disabled"], target["id"]))
        conn.execute(
            "CREATE TABLE IF NOT EXISTS admin_role_migrations("
            "event_key TEXT PRIMARY KEY,batch_id TEXT NOT NULL,user_id INTEGER NOT NULL,"
            "username TEXT NOT NULL,old_admin_role_id INTEGER,new_admin_role_id INTEGER,"
            "action TEXT NOT NULL,note TEXT NOT NULL DEFAULT '',migrated_at REAL NOT NULL)")
        conn.execute(
            "INSERT OR IGNORE INTO admin_role_migrations("
            "event_key,batch_id,user_id,username,old_admin_role_id,new_admin_role_id,"
            "action,note,migrated_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (f"cli:{target['id']}:{time.time_ns()}", f"cli-{time.strftime('%Y%m%d-%H%M%S')}",
             target["id"], target["username"], target["admin_role_id"], new_role_id,
             "cli_bind_super" if args.bind_super else "cli_bind_role",
             "本机 CLI 紧急恢复；已备份数据库", time.time()))
        conn.execute(
            "INSERT INTO audit_logs(ts,user_id,username,action,target,detail,status,ip,trace_id) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (time.time(), None, "system-cli", "admin_role.cli_recover", target["username"],
             f"old={target['admin_role_id']} new={new_role_id} enable={bool(args.enable)} "
             f"backup={backup}", "ok", "", ""))
        conn.commit()
    except Exception as exc:
        conn.rollback()
        print(f"修复失败，数据库未提交：{exc}")
        print(f"备份文件：{backup}")
        return 1
    finally:
        conn.close()

    print(f"已修复管理员 {target['username']}：role_id={new_role_id}，"
          f"disabled={0 if args.enable else target['disabled']}。")
    print(f"数据库备份：{backup}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
