"""管理员角色并发保护测试。

单独成文件：该用例直接操作临时 SQLite，不依赖 TestClient 会话；
放在应用级测试之后执行会让 aiosqlite 的会话连接与测试库补丁交错。
"""
from __future__ import annotations

import asyncio
import sqlite3

from backend import db as backend_db


def test_concurrent_demote_cannot_remove_last_super(tmp_path, monkeypatch):
    """两个并发写事务各自降级一个超级管理员时，只有第一个能成功。"""
    path = tmp_path / "race.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
    CREATE TABLE users(id INTEGER PRIMARY KEY, username TEXT, role TEXT,
                       admin_role_id INTEGER, disabled INTEGER DEFAULT 0);
    CREATE TABLE admin_roles(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT,
                             permissions TEXT, is_super INTEGER, created_at REAL);
    """)
    conn.execute("INSERT INTO admin_roles(name,permissions,is_super,created_at) "
                 "VALUES('超级', '[]', 1, 0)")
    conn.execute("INSERT INTO users(username,role,admin_role_id) VALUES('a','admin',1)")
    conn.execute("INSERT INTO users(username,role,admin_role_id) VALUES('b','admin',1)")
    conn.commit()
    conn.close()
    monkeypatch.setattr(backend_db, "DB_PATH", path)

    async def demote(user_id: int):
        async with backend_db.write_transaction() as db:
            row = await (await db.execute(
                "SELECT COUNT(*) c FROM users u JOIN admin_roles r ON r.id=u.admin_role_id "
                "WHERE u.role='admin' AND u.disabled=0 AND r.is_super=1")).fetchone()
            if int(row["c"]) <= 1:
                raise RuntimeError("last super")
            await asyncio.sleep(0.05)
            await db.execute("UPDATE users SET role='user',admin_role_id=NULL WHERE id=?",
                             (user_id,))

    async def run():
        results = await asyncio.gather(demote(1), demote(2), return_exceptions=True)
        assert sum(1 for r in results if isinstance(r, Exception)) == 1
        return results

    asyncio.run(run())
    with sqlite3.connect(path) as check:
        count = check.execute(
            "SELECT COUNT(*) FROM users WHERE role='admin'").fetchone()[0]
    assert count == 1
