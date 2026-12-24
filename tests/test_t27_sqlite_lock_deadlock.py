"""T27：SQLite 偶发 database is locked 的根因回归（事件循环被同步写阻塞导致的自锁）。

历史故障（T22/T25 全量）：``test_agent_skills.py::test_dangerous_permissions_are_not_granted_by_default``
偶发 500，原始 traceback 为
``backend/routers/agent_skills.py:103 -> agent_skills.approve -> _write_with_retry -> conn.execute``
抛 ``sqlite3.OperationalError: database is locked``，并伴随「第 1/3、2/3 次重试」两条 warning，
即三次 15 秒等待全部到期（≈45 秒）。

T27 的结论：这不是「有人正常持锁 45 秒」，而是自锁——
审批路由是 ``async def``，却**在事件循环线程上**调用同步 ``sqlite3`` 写；
同一循环里另有写事务（logbus 每条事件 INSERT→commit、共享连接 ``db.execute`` 等）
在 ``await`` 处让出循环，循环一旦被审批的同步写卡住，持锁协程就永远走不到 commit，
写锁自然不会释放；审批等满 15 秒 → 重试（``time.sleep`` 继续卡住循环）→ 三次全超时 → 500。

本文件用真实应用循环 + 真实 SQLite 文件库复现该机制，并锁定修复后的契约：
同步 SQLite 写不再跑在事件循环线程上，循环在等待期间保持可调度。
"""
from __future__ import annotations

import asyncio
import sqlite3
import threading
import time

import pytest

from backend.config import DB_PATH
from backend.services import agent_skills as svc


def _make_skill(tmp_path, slug: str):
    src = tmp_path / slug
    src.mkdir(parents=True, exist_ok=True)
    (src / "SKILL.md").write_text(
        f"---\nname: {slug}\ndescription: T27 锁回归用技能\n---\n正文\n", encoding="utf-8")
    return src


def _import(client, headers, tmp_path, slug: str) -> None:
    src = _make_skill(tmp_path, slug)
    res = client.post("/api/admin/agent-skills/import", headers=headers, json={"path": str(src)})
    assert res.status_code == 200, res.text


def _start_inloop_writer(client, hold_s: float):
    """在应用事件循环里开一个写事务并跨 ``await`` 保持，模拟 logbus/共享连接的真实写法。

    返回 (ready_event, future)。ready 置位表示写锁已经被它拿到。
    """
    import aiosqlite

    ready = threading.Event()

    async def _hold() -> None:
        con = await aiosqlite.connect(str(DB_PATH))
        try:
            await con.execute("BEGIN IMMEDIATE")
            ready.set()
            await asyncio.sleep(hold_s)  # 事务内 await：这是真实代码里必然出现的调度点
            await con.commit()
        finally:
            await con.close()

    future = client.portal.start_task_soon(_hold)
    assert ready.wait(10), "写事务没有在 10 秒内拿到写锁"
    return future


def _start_heartbeat(client):
    """在应用循环里跑 10ms 心跳，用来测量事件循环是否被卡住。"""
    ticks = [0]
    stop = threading.Event()

    async def _beat() -> None:
        while not stop.is_set():
            ticks[0] += 1
            await asyncio.sleep(0.01)

    future = client.portal.start_task_soon(_beat)
    return ticks, stop, future


def test_approve_not_blocked_by_inloop_write_transaction(client, admin_token, tmp_path):
    """循环内写事务存在时，审批必须仍然成功，且事件循环不能被同步写卡死。"""
    from tests.conftest import auth

    h = auth(admin_token)
    _import(client, h, tmp_path, "t27-inloop")

    ticks, stop, beat = _start_heartbeat(client)
    time.sleep(0.1)
    ticks_before = ticks[0]
    holder = _start_inloop_writer(client, 1.5)
    started = time.monotonic()
    try:
        res = client.post("/api/admin/agent-skills/t27-inloop/approve", headers=h, json={})
        elapsed = time.monotonic() - started
    finally:
        stop.set()
        beat.result(timeout=10)
        holder.result(timeout=30)
    ticks_during = ticks[0] - ticks_before

    assert res.status_code == 200, res.text
    assert res.json()["granted"] == []
    assert elapsed < 10.0, f"审批被拖到 {elapsed:.1f}s，说明仍在事件循环上等锁"
    assert ticks_during >= 20, f"审批期间事件循环只跑了 {ticks_during} 拍心跳，疑似被同步写卡住"


def test_event_loop_stays_responsive_while_write_waits(client, admin_token, tmp_path):
    """写锁由外部线程持有时，审批会等待（有界），但事件循环必须继续调度。"""
    from tests.conftest import auth

    h = auth(admin_token)
    _import(client, h, tmp_path, "t27-thread-hold")

    holder = sqlite3.connect(str(DB_PATH), timeout=15, check_same_thread=False)
    holder.execute("BEGIN IMMEDIATE")

    def _release() -> None:
        time.sleep(1.5)
        holder.rollback()
        holder.close()

    th = threading.Thread(target=_release, daemon=True)
    th.start()

    ticks, stop, beat = _start_heartbeat(client)
    time.sleep(0.1)
    ticks_before = ticks[0]
    started = time.monotonic()
    try:
        res = client.post("/api/admin/agent-skills/t27-thread-hold/approve", headers=h, json={})
        elapsed = time.monotonic() - started
    finally:
        stop.set()
        beat.result(timeout=10)
        th.join(timeout=10)
    ticks_during = ticks[0] - ticks_before

    assert res.status_code == 200, res.text
    assert elapsed >= 1.0, f"没有等到写锁就返回（{elapsed:.2f}s），等待语义被绕过"
    assert ticks_during >= 20, f"等待期间事件循环只跑了 {ticks_during} 拍心跳"


def test_lock_failure_remains_bounded_and_visible():
    """锁确实一直拿不到时，仍然是有界重试后显式抛错，不吞异常、不伪装成功。"""
    attempts = {"n": 0}

    class _Locked:
        def execute(self, *a, **k):
            attempts["n"] += 1
            raise sqlite3.OperationalError("database is locked")

        def close(self) -> None:
            pass

    orig = svc._connect
    orig_sleep = svc.LOCK_RETRY_SLEEP
    svc._connect = lambda: _Locked()  # type: ignore[assignment]
    svc.LOCK_RETRY_SLEEP = 0.01
    try:
        with pytest.raises(sqlite3.OperationalError):
            svc._write_with_retry("UPDATE agent_skills SET status='approved' WHERE slug=?",
                                  ("nope",), what="t27-bounded")
    finally:
        svc._connect = orig  # type: ignore[assignment]
        svc.LOCK_RETRY_SLEEP = orig_sleep
    assert attempts["n"] == svc.LOCK_ATTEMPTS, f"重试次数变了：{attempts['n']}"


def test_concurrent_approves_under_thread_holder(client, admin_token, tmp_path):
    """并发审批 + 外部线程持写锁：全部成功，无 500，事件循环不被卡死。"""
    from concurrent.futures import ThreadPoolExecutor

    from tests.conftest import auth

    h = auth(admin_token)
    slugs = [f"t27-conc-{i}" for i in range(4)]
    for slug in slugs:
        _import(client, h, tmp_path, slug)

    holder = sqlite3.connect(str(DB_PATH), timeout=15, check_same_thread=False)
    holder.execute("BEGIN IMMEDIATE")

    def _release() -> None:
        time.sleep(1.2)
        holder.rollback()
        holder.close()

    th = threading.Thread(target=_release, daemon=True)
    th.start()
    ticks, stop, beat = _start_heartbeat(client)

    def _approve(slug: str):
        t0 = time.monotonic()
        res = client.post(f"/api/admin/agent-skills/{slug}/approve", headers=h, json={})
        return res.status_code, time.monotonic() - t0

    try:
        with ThreadPoolExecutor(max_workers=len(slugs)) as pool:
            results = list(pool.map(_approve, slugs))
    finally:
        stop.set()
        beat.result(timeout=10)
        th.join(timeout=10)

    codes = [c for c, _ in results]
    assert codes == [200] * len(slugs), f"并发审批出现非 200：{results}"
    assert max(d for _, d in results) < 20.0, f"并发审批最慢 {max(d for _, d in results):.1f}s"
    assert ticks[0] >= 20, "并发审批期间事件循环被卡住"
