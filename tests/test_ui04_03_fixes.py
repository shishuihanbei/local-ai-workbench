"""UI-04-03 High 修复单测：终态判定、取消快照线程化、持久化补偿与单飞租约。"""
from __future__ import annotations

import asyncio
import sqlite3
import time

import pytest

from backend import db
from backend.application import chat_run, run_guard
from backend.application.chat_run import (
    persist_with_terminal_compensation,
    reconcile_stale_running_messages,
    resolve_terminal_state,
    snapshot_assistant_message,
)


@pytest.fixture(autouse=True)
def _restore_db_path():
    original = db.DB_PATH
    yield
    if db.DB_PATH != original:
        db.DB_PATH = original
        asyncio.run(db.close_shared())


# ---------------------------------------------------------------- H-4 终态
def test_terminal_state_normal_completion():
    assert resolve_terminal_state(status="ok", content="正文", reasoning="思考",
                                  finish_reason="stop", stream_complete=True) == ("ok", "", False)


def test_terminal_state_reasoning_only_is_error():
    status, err, truncated = resolve_terminal_state(
        status="ok", content="", reasoning="只有思考", finish_reason="stop",
        stream_complete=True)
    assert status == "error" and not truncated
    assert "只返回了思考内容" in err


def test_terminal_state_empty_is_error():
    status, err, _ = resolve_terminal_state(
        status="ok", content="", reasoning="", finish_reason="", stream_complete=False)
    assert status == "error"
    assert "没有返回任何正文" in err


def test_terminal_state_length_is_truncated_but_ok():
    status, err, truncated = resolve_terminal_state(
        status="ok", content="正文", reasoning="", finish_reason="length",
        stream_complete=True)
    assert (status, err, truncated) == ("ok", "", True)


def test_terminal_state_missing_done_is_truncated():
    assert resolve_terminal_state(status="ok", content="正文", reasoning="",
                                  finish_reason="stop", stream_complete=False)[2] is True


def test_terminal_state_content_filter_is_error():
    status, err, truncated = resolve_terminal_state(
        status="ok", content="半句", reasoning="", finish_reason="content_filter",
        stream_complete=True)
    assert status == "error" and truncated
    assert "内容过滤" in err


def test_terminal_state_preserves_user_stop():
    assert resolve_terminal_state(status="stopped", content="部分", reasoning="",
                                  finish_reason="", stream_complete=False)[0] == "stopped"


@pytest.mark.parametrize("status", ["error", "moderation_blocked"])
def test_terminal_state_preserves_upstream_failures(status):
    resolved, err, truncated = resolve_terminal_state(
        status=status, content="半截", reasoning="", finish_reason="",
        stream_complete=False)
    assert resolved == status and not truncated


# ---------------------------------------------------------------- H-2 事件循环
def test_cancel_snapshot_does_not_block_heartbeat(monkeypatch):
    ticks = [0]

    def slow_write(_callback):
        time.sleep(0.7)
        return 1

    monkeypatch.setattr(chat_run, "run_write_transaction_sync", slow_write)

    async def scenario():
        stop = asyncio.Event()

        async def heartbeat():
            while not stop.is_set():
                ticks[0] += 1
                await asyncio.sleep(0.02)

        beat = asyncio.create_task(heartbeat())
        msg_id = await snapshot_assistant_message(
            cid=1, display="部分", reason="", tokens=1,
            meta={"status": "stopped"}, message_id=1)
        stop.set()
        await beat
        return msg_id

    assert asyncio.run(scenario()) == 1
    assert ticks[0] > 15, f"快照期间事件循环被阻塞，心跳只有 {ticks[0]} 次"


def test_cancel_during_snapshot_defers_then_propagates(monkeypatch):
    """取消落在受保护的线程化快照上：先让写入收尾，再退出任务组。"""
    import anyio

    ticks = [0]
    started_thread = [False]

    def slow_write(_callback):
        started_thread[0] = True
        time.sleep(0.6)
        return 7

    monkeypatch.setattr(chat_run, "run_write_transaction_sync", slow_write)

    async def scenario():
        stop = asyncio.Event()

        async def heartbeat():
            while not stop.is_set():
                ticks[0] += 1
                await asyncio.sleep(0.02)

        beat = asyncio.create_task(heartbeat())

        async def worker():
            await snapshot_assistant_message(
                cid=1, display="取消中的部分", reason="", tokens=1,
                meta={"status": "stopped"}, message_id=7)

        elapsed = 0.0
        async with anyio.create_task_group() as tg:
            tg.start_soon(worker)
            while not started_thread[0]:
                await asyncio.sleep(0.01)
            started = time.monotonic()
            tg.cancel_scope.cancel()
        elapsed = time.monotonic() - started
        stop.set()
        await beat
        return elapsed

    elapsed = asyncio.run(scenario())
    assert 0.4 < elapsed < 1.5, f"受保护快照没有收尾就退出：{elapsed:.2f}s"
    assert ticks[0] > 10, f"取消等待期间事件循环被阻塞，心跳只有 {ticks[0]} 次"


# ---------------------------------------------------------------- H-3 补偿
async def _prepare_db(tmp_path):
    await db.close_shared()
    db.DB_PATH = str(tmp_path / "ui0403.db")
    await db.init_db()
    await db.execute(
        "INSERT OR IGNORE INTO users(id,username,password_hash,role,created_at) "
        "VALUES(?,?,?,?,?)", (1, "ui0403", "", "user", 1.0))
    cid = await db.execute(
        "INSERT INTO conversations(user_id,title,model,system_prompt,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?)", (1, "test", "m", "", 1.0, 1.0))
    return int(cid)


async def _insert_running(cid):
    return int(await db.execute(
        "INSERT INTO messages(conversation_id,role,content,reasoning,tokens,meta,created_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (cid, "assistant", "", "", 0, '{"status": "running", "model": "m"}', 1.0)))


async def _rows(cid):
    return await db.fetch_all(
        "SELECT id,content,reasoning,meta FROM messages WHERE conversation_id=? ORDER BY id", (cid,))


def test_persist_first_failure_compensates_to_error(tmp_path, monkeypatch):
    async def broken(**_kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    async def scenario():
        cid = await _prepare_db(tmp_path)
        msg_id = await _insert_running(cid)
        monkeypatch.setattr(chat_run, "persist_assistant_message", broken)
        out_id, err, status, meta = await persist_with_terminal_compensation(
            cid=cid, display="已生成正文", reason="思考", tokens=2,
            meta={"status": "ok", "trace_id": "t1"}, files=[], message_id=msg_id)
        rows = await _rows(cid)
        assert out_id == msg_id
        assert status == "error" and "助手消息保存失败" in err
        assert rows[0]["content"] == "已生成正文"
        assert rows[0]["reasoning"] == "思考"
        assert '"status": "error"' in rows[0]["meta"]
        assert "终态补偿" not in err
        assert meta["status"] == "error"
        await db.close_shared()

    asyncio.run(scenario())


def test_persist_compensation_retries_after_transient_failure(tmp_path, monkeypatch):
    """首次保存失败、补偿前两次也失败：第 3 次写成功，仍以 error 终态收敛。"""
    async def broken(**_kwargs):
        raise sqlite3.OperationalError("database is locked")

    original_snapshot = chat_run.snapshot_assistant_message
    attempts = [0]

    async def flaky_snapshot(**kwargs):
        attempts[0] += 1
        if attempts[0] < 3:
            raise sqlite3.OperationalError("database is locked")
        return await original_snapshot(**kwargs)

    async def scenario():
        cid = await _prepare_db(tmp_path)
        msg_id = await _insert_running(cid)
        monkeypatch.setattr(chat_run, "persist_assistant_message", broken)
        monkeypatch.setattr(chat_run, "snapshot_assistant_message", flaky_snapshot)
        out_id, err, status, meta = await persist_with_terminal_compensation(
            cid=cid, display="重试后写进去的正文", reason="思考", tokens=2,
            meta={"status": "ok"}, files=[], message_id=msg_id)
        rows = await _rows(cid)
        assert attempts[0] == 3
        assert out_id == msg_id and status == "error"
        assert "助手消息保存失败" in err and "终态补偿写入失败" not in err
        assert rows[0]["content"] == "重试后写进去的正文"
        assert '"status": "error"' in rows[0]["meta"]
        assert '"persist_error"' in rows[0]["meta"]
        assert meta["status"] == "error"
        await db.close_shared()

    asyncio.run(scenario())


def test_persist_double_failure_is_not_fake_success(tmp_path, monkeypatch):
    async def broken(**_kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    async def scenario():
        cid = await _prepare_db(tmp_path)
        msg_id = await _insert_running(cid)
        monkeypatch.setattr(chat_run, "persist_assistant_message", broken)
        monkeypatch.setattr(chat_run, "snapshot_assistant_message", broken)
        out_id, err, status, _meta = await persist_with_terminal_compensation(
            cid=cid, display="已生成正文", reason="", tokens=2,
            meta={"status": "ok", "trace_id": "t2"}, files=[], message_id=msg_id)
        rows = await _rows(cid)
        assert out_id == 0
        assert status == "error"
        assert "终态补偿写入失败" in err
        assert '"status": "running"' in rows[0]["meta"]
        # 两次真实写事务都失败时，正文不可能凭空进入数据库；这里断言
        # “没有伪造成功”，而不是要求数据库出现一条根本没提交成功的内容。
        assert rows[0]["content"] == ""

        changed = await reconcile_stale_running_messages(process_started_at=2.0)
        assert changed == 1
        rows = await _rows(cid)
        assert '"status": "error"' in rows[0]["meta"]
        assert '"reconciled_stale_running": true' in rows[0]["meta"]
        assert rows[0]["content"] == ""
        await db.close_shared()

    asyncio.run(scenario())


def test_reconcile_ignores_running_rows_from_current_process(tmp_path):
    """启动收敛只能碰上一个进程的遗留行，不能误杀当前进程正在生成的消息。"""

    async def scenario():
        cid = await _prepare_db(tmp_path)
        await _insert_running(cid)  # created_at=1.0
        changed = await reconcile_stale_running_messages(process_started_at=0.5)
        assert changed == 0
        rows = await _rows(cid)
        assert '"status": "running"' in rows[0]["meta"]
        assert '"reconciled_stale_running"' not in rows[0]["meta"]
        await db.close_shared()

    asyncio.run(scenario())


# ---------------------------------------------------------------- H-5 单飞
def test_run_registry_duplicate_and_idempotent_release():
    async def scenario():
        reg = run_guard.RunRegistry()
        first = await reg.acquire(user_id=1, conversation_id=2, client_request_id="req-a")
        assert first is not None
        assert await reg.acquire(user_id=1, conversation_id=2,
                                 client_request_id="req-a") is None
        assert await reg.acquire(user_id=1, conversation_id=2,
                                 client_request_id="req-b") is None
        other_conv = await reg.acquire(user_id=1, conversation_id=3,
                                       client_request_id="req-c")
        assert other_conv is not None
        other_user = await reg.acquire(user_id=2, conversation_id=2,
                                       client_request_id="req-d")
        assert other_user is not None
        await first.release()
        await first.release()
        third = await reg.acquire(user_id=1, conversation_id=2,
                                  client_request_id="req-e")
        assert third is not None
        await other_conv.release()
        await other_user.release()
        await third.release()
        assert reg.snapshot()["active"] == 0

    asyncio.run(scenario())


def test_run_registry_expires_stale_lease():
    async def scenario():
        reg = run_guard.RunRegistry()
        first = await reg.acquire(user_id=1, conversation_id=2, client_request_id="r1")
        assert first is not None
        # 不缩短生产 TTL，直接把租约标成已过期来验证清理路径。
        first.expires_at = time.monotonic() - 1
        again = await reg.acquire(user_id=1, conversation_id=2, client_request_id="r2")
        assert again is not None
        await first.release()
        await again.release()

    asyncio.run(scenario())


def test_run_registry_touch_keeps_active_long_run():
    """长回答持续输出时必须续期，不能被 TTL 当成僵尸租约放行第二个请求。"""
    async def scenario():
        reg = run_guard.RunRegistry(ttl_seconds=30)
        first = await reg.acquire(user_id=1, conversation_id=2, client_request_id="long")
        assert first is not None
        first.expires_at = time.monotonic() - 1
        first.touch()
        assert await reg.acquire(user_id=1, conversation_id=2,
                                 client_request_id="late") is None
        await first.release()
        assert reg.snapshot()["active"] == 0

    asyncio.run(scenario())


def test_duplicate_stream_is_409_and_lease_is_reusable(monkeypatch):
    """路由层并发保护：同一请求作用域第二次进来必须 409；释放后可继续。

    这里直接跑生成用例层，避免借用 TestClient 的跨事件循环数据库连接；
    真实 uvicorn ASGI 并发由 Playwright/E2E 用例覆盖。
    """
    from fastapi import HTTPException
    from fastapi.responses import StreamingResponse

    from backend.application.schemas import ChatBody

    run_guard.reset_for_tests()
    leases = []

    async def fake_impl(body, request, user, lease):
        leases.append(lease)
        return StreamingResponse(iter([b'data: {"type":"done","status":"ok"}\n\n']),
                                 media_type="text/event-stream")

    async def quota_ok(_user):
        return True, ""

    monkeypatch.setattr(chat_run, "_stream_chat_impl", fake_impl)
    monkeypatch.setattr(chat_run.quota, "check", quota_ok)

    async def scenario():
        async def call(req_id: str):
            body = ChatBody(message="hi", conversation_id=42, client_request_id=req_id)
            return await chat_run.stream_chat(body, None, {"id": 1, "username": "u"})

        first = await call("same-click")
        assert isinstance(first, StreamingResponse)
        with pytest.raises(HTTPException) as caught:
            await call("same-click")
        assert caught.value.status_code == 409
        await leases[0].release()
        assert run_guard.get_run_registry().snapshot()["active"] == 0
        third = await call("after-release")
        assert isinstance(third, StreamingResponse)
        await leases[-1].release()

    asyncio.run(scenario())
    run_guard.reset_for_tests()


def test_stream_chat_exception_releases_lease(monkeypatch):
    """切模型/权限/建会话等前置异常不能让租约挂到 TTL。"""
    from fastapi import HTTPException

    run_guard.reset_for_tests()
    leases = []

    async def exploding(_body, _request, _user, lease):
        leases.append(lease)
        raise HTTPException(403, "blocked")

    async def quota_ok(_user):
        return True, ""

    monkeypatch.setattr(chat_run, "_stream_chat_impl", exploding)
    monkeypatch.setattr(chat_run.quota, "check", quota_ok)

    async def scenario():
        body = chat_run.ChatBody(message="hi", conversation_id=43,
                                 client_request_id="err-once")
        with pytest.raises(HTTPException):
            await chat_run.stream_chat(body, None, {"id": 1, "username": "u"})
        assert run_guard.get_run_registry().snapshot()["active"] == 0
        assert leases

    asyncio.run(scenario())
    run_guard.reset_for_tests()
