"""T23-01：遥测落库不得在事件循环线程上做同步 SQLite 写。

证据：``trace-full-r3.analysis.json``（logbus 已改成每事件一个短事务之后）里，
``core.py:run`` 仍有一笔 2 条语句的事务持写锁 **3484.9ms**，其时间窗口被
``persist_bucket(3331.7ms)`` 标记完整覆盖。读代码确认原因：``_push`` 是同步函数、
在 ``_loop``（事件循环）里被直接调用，而它调用的 ``_persist_bucket`` 内部是
``sqlite3.connect(db_path, timeout=3)`` + 写事务——写锁被占时这最多 3 秒的
同步等待会把整个事件循环卡住；循环一停，logbus 里已拿到写锁、还没 commit
的短事务就无法提交，短事务被人为拉成数秒持锁。

修复口径：``_push`` 只把该落库的桶入队，磁盘写入交给 ``asyncio.to_thread``；
本文件锁定「调用线程不做磁盘 I/O」和「写锁被占时推样本仍然快」两条不变式。
"""
from __future__ import annotations

import asyncio
import sqlite3
import threading
import time

import pytest

from backend.services import telemetry


def _sample(ts: float) -> dict:
    return {"ts": ts, "io": {}, "gpus": [], "net": {}, "cpu": 1.0}


@pytest.fixture()
def clean_state(monkeypatch, tmp_path):
    levels = [name for name, _step in telemetry.LEVELS]
    monkeypatch.setitem(telemetry._state, "raw", [])
    monkeypatch.setitem(telemetry._state, "agg", {name: [] for name in levels})
    monkeypatch.setitem(telemetry._state, "pending", {name: None for name in levels})
    monkeypatch.setitem(telemetry._state, "pending_persist", [])
    monkeypatch.setitem(telemetry._state, "samples", 0)
    monkeypatch.setattr(telemetry, "_db_path", lambda: str(tmp_path / "wb.db"))
    monkeypatch.setattr(telemetry, "_rollup_ready", False)
    monkeypatch.setattr(telemetry, "_prune_at", 0.0)
    return tmp_path / "wb.db"


def test_push_never_writes_from_caller_thread(clean_state, monkeypatch):
    """``_push`` 只入队：被调用时不碰磁盘，也不调用 _persist_bucket。"""
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(telemetry, "_persist_bucket",
                        lambda name, fin: calls.append((name, threading.current_thread().name)))

    base = 1_700_000_000.0
    telemetry._push(_sample(base))
    telemetry._push(_sample(base + 400))          # 跨过 1m / 5m 桶边界

    assert calls == [], "落库发生在调用线程上"
    queued = telemetry._state["pending_persist"]
    assert [name for name, _ in queued], "该落库的桶没有入队"

    telemetry._persist_pending()
    assert calls, "入队的桶没有被真正写盘"
    assert all(t == threading.current_thread().name for _, t in calls)


def test_persist_runs_off_event_loop(clean_state, monkeypatch):
    """``_persist_pending`` 在 ``to_thread`` 里跑：线程名不是主线程。"""
    seen: list[str] = []
    monkeypatch.setattr(telemetry, "_persist_bucket",
                        lambda name, fin: seen.append(threading.current_thread().name))

    base = 1_700_000_000.0
    telemetry._push(_sample(base))
    telemetry._push(_sample(base + 400))
    assert seen == []

    async def main() -> None:
        await asyncio.to_thread(telemetry._persist_pending)

    asyncio.run(main())
    assert seen, "to_thread 里没有发生落库"
    assert threading.current_thread().name not in seen


def test_push_stays_fast_while_write_lock_is_held(clean_state, monkeypatch):
    """写锁被别人占着时，推样本不能把调用线程拖住（旧实现会拖 3 秒）。"""
    path = clean_state
    holder = sqlite3.connect(str(path), timeout=5)
    try:
        holder.execute("CREATE TABLE IF NOT EXISTS holder(x INTEGER)")
        holder.execute("BEGIN IMMEDIATE")
        holder.execute("INSERT INTO holder VALUES(1)")

        base = 1_700_000_000.0
        telemetry._push(_sample(base))

        started = time.perf_counter()
        telemetry._push(_sample(base + 400))       # 这一步旧实现会等满 3 秒
        elapsed = time.perf_counter() - started

        assert elapsed < 0.5, f"推样本被写锁拖了 {elapsed:.2f}s（事件循环会被卡住）"
        assert telemetry._state["pending_persist"], "该落库的桶没有入队"

        # 真正落库放到工作线程：写锁还在，允许失败，但必须自己回滚且不抛出去
        queued = len(telemetry._state["pending_persist"])
        assert queued >= 1
        done: list[int] = []
        th = threading.Thread(target=lambda: done.append(telemetry._persist_pending()))
        th.start()
        th.join(timeout=20)
        assert not th.is_alive(), "落库线程 20 秒内没结束（写锁等待没有边界）"
        assert done == [queued], done
        assert telemetry._state["pending_persist"] == [], "队列没有被消费"
    finally:
        holder.rollback()
        holder.close()
