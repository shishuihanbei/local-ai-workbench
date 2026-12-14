"""P0-1: SQLite 取消安全专项测试。

这些用例直接跑真实 aiosqlite 连接，不 mock 数据库；目标不是验证业务文案，
而是验证请求取消时共享连接/独立事务不会留下悬挂写事务和全局写锁。
"""
from __future__ import annotations

import asyncio
import sqlite3

import pytest

from backend import db
from backend.application import chat_run
from backend.application.chat_run import persist_assistant_message


def _run(scenario):
    asyncio.run(scenario())


@pytest.fixture(autouse=True)
def _restore_db_path(monkeypatch):
    original = db.DB_PATH
    monkeypatch.setattr(db, "DB_PATH", original)
    yield
    asyncio.run(db.close_shared())


async def _prepare(tmp_path):
    await db.close_shared()
    db.DB_PATH = str(tmp_path / "cancel.db")
    await db.init_db()
    await db.execute("CREATE TABLE IF NOT EXISTS p0_probe(id INTEGER PRIMARY KEY, note TEXT)")
    await db.execute(
        "INSERT OR IGNORE INTO users(id,username,password_hash,role,created_at) "
        "VALUES(?,?,?,?,?)", (1, "p0-user", "", "user", 1.0))
    return await db.execute(
        "INSERT INTO conversations(user_id,title,model,system_prompt,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?)", (1, "test", "m", "", 1.0, 1.0))


async def _assistant_rows(cid: int):
    return await db.fetch_all(
        "SELECT id,role,content,reasoning,meta FROM messages WHERE conversation_id=? ORDER BY id",
        (cid,))


async def _assert_no_open_transaction_and_writable():
    assert getattr(db._shared, "in_transaction", False) is False
    await db.execute("INSERT INTO p0_probe(note) VALUES('after')")
    # 独立连接也必须能写，证明没有全局写锁。
    conn = await db.connect()
    try:
        await conn.execute("INSERT INTO p0_probe(note) VALUES('independent')")
        await conn.commit()
    finally:
        await conn.close()


def test_a_normal_assistant_commit(tmp_path):
    async def scenario():
        cid = await _prepare(tmp_path)
        msg_id = await persist_assistant_message(
            cid=cid, display="完整回答", reason="", tokens=3,
            meta={"status": "done"}, files=[])
        rows = await _assistant_rows(cid)
        assert [(r["role"], r["content"]) for r in rows] == [("assistant", "完整回答")]
        assert rows[0]["id"] == msg_id
        await _assert_no_open_transaction_and_writable()
        await db.close_shared()
    _run(scenario)


def test_b_stopped_partial_body_commits(tmp_path):
    async def scenario():
        cid = await _prepare(tmp_path)
        await db.execute(
            "INSERT INTO messages(conversation_id,role,content,tokens,created_at) "
            "VALUES(?,?,?,?,?)", (cid, "user", "问", 1, 1.0))
        msg_id = await persist_assistant_message(
            cid=cid, display="已经生成的部分", reason="思考", tokens=4,
            meta={"status": "stopped", "stopped": True}, files=[])
        rows = await _assistant_rows(cid)
        assert rows[-1]["id"] == msg_id
        assert rows[-1]["content"] == "已经生成的部分"
        assert '"stopped": true' in rows[-1]["meta"]
        await _assert_no_open_transaction_and_writable()
        await db.close_shared()
    _run(scenario)


def test_c_cancel_between_execute_and_commit_leaves_no_lock(tmp_path):
    async def scenario():
        await _prepare(tmp_path)
        real = db._await_cancellation_safe
        fired = False

        async def cancel_before_commit(awaitable):
            nonlocal fired
            if not fired:
                fired = True
                asyncio.current_task().cancel()
            return await real(awaitable)

        db._await_cancellation_safe = cancel_before_commit
        try:
            with pytest.raises(asyncio.CancelledError):
                await asyncio.create_task(
                    db.execute("INSERT INTO p0_probe(note) VALUES('cancel')"))
        finally:
            db._await_cancellation_safe = real
        await _assert_no_open_transaction_and_writable()
        await db.close_shared()
    _run(scenario)


def test_d_refresh_cancel_transaction_rolls_back(tmp_path):
    async def scenario():
        cid = await _prepare(tmp_path)
        entered = asyncio.Event()

        async def body():
            async with db.write_transaction() as conn:
                await conn.execute(
                    "INSERT INTO messages(conversation_id,role,content,tokens,created_at) "
                    "VALUES(?,?,?,?,?)", (cid, "assistant", "未完成", 1, 1.0))
                entered.set()
                await asyncio.sleep(30)

        task = asyncio.create_task(body())
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        rows = await _assistant_rows(cid)
        assert rows == []
        await _assert_no_open_transaction_and_writable()
        await db.close_shared()
    _run(scenario)


def test_e_repeated_stops_do_not_lock(tmp_path):
    async def scenario():
        await _prepare(tmp_path)
        for i in range(12):
            task = asyncio.create_task(
                db.execute("INSERT INTO p0_probe(note) VALUES(?)", (f"stop-{i}",)))
            await asyncio.sleep(0)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        await _assert_no_open_transaction_and_writable()
        rows = await db.fetch_all("SELECT note FROM p0_probe ORDER BY id")
        assert any(r["note"] == "after" for r in rows)
        await db.close_shared()
    _run(scenario)


def test_f_persist_failure_is_not_success(tmp_path):
    async def scenario():
        cid = await _prepare(tmp_path)

        async def broken_insert(*args, **kwargs):
            raise sqlite3.OperationalError("disk I/O error")

        real = chat_run.write_transaction

        class _Broken:
            async def __aenter__(self):
                raise sqlite3.OperationalError("disk I/O error")

            async def __aexit__(self, *exc):
                return False

        chat_run.write_transaction = lambda: _Broken()
        try:
            with pytest.raises(sqlite3.OperationalError):
                await persist_assistant_message(
                    cid=cid, display="不能保存", reason="", tokens=1,
                    meta={"status": "stopped"}, files=[])
        finally:
            chat_run.write_transaction = real
        assert await _assistant_rows(cid) == []
        await _assert_no_open_transaction_and_writable()
        await db.close_shared()
    _run(scenario)


def test_g_close_shared_after_cancel(tmp_path):
    async def scenario():
        await _prepare(tmp_path)
        task = asyncio.create_task(
            db.execute("INSERT INTO p0_probe(note) VALUES('closing')"))
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        await db.close_shared()
        assert db._shared is None
    _run(scenario)
