"""生成任务持久化（P14 第七步）：重启不丢、内存有界、库只留最近若干条。

原则：正在跑的任务才常驻内存；结束即落库、内存只留少量快照；重启时没跑完的直接标中断。
"""
from __future__ import annotations

import asyncio
import sqlite3
import time

import pytest

from backend.config import DATA_DIR
from backend.db import execute, fetch_all, fetch_one
from backend.services import gen_jobs, media

UID = 9999


@pytest.fixture(autouse=True)
def ensure_jobs_table():
    """有些用例不经过 app 启动，先保证表和索引存在。"""
    gen_jobs._ACTIVE.clear()
    gen_jobs._RECENT.clear()
    gen_jobs._SLOTS.clear()
    con = sqlite3.connect(DATA_DIR / "workbench.db")
    try:
        con.execute("""CREATE TABLE IF NOT EXISTS gen_jobs (
            id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL,
            progress INTEGER NOT NULL DEFAULT 0, prompt TEXT, provider TEXT, model TEXT,
            params TEXT, user_id INTEGER NOT NULL DEFAULT 0, media TEXT, error TEXT, stage TEXT,
            created_at REAL NOT NULL, started_at REAL, finished_at REAL,
            attempt INTEGER NOT NULL DEFAULT 1)""")
        con.execute("CREATE INDEX IF NOT EXISTS idx_gen_jobs_created ON gen_jobs(created_at DESC)")
        con.execute("CREATE INDEX IF NOT EXISTS idx_gen_jobs_user ON gen_jobs(user_id, created_at DESC)")
        con.commit()
    finally:
        con.close()
    yield
    gen_jobs._ACTIVE.clear()
    gen_jobs._RECENT.clear()
    gen_jobs._SLOTS.clear()


def _wipe_memory():
    """模拟进程重启：内存里的活跃任务和最近快照全清，只剩库。"""
    gen_jobs._ACTIVE.clear()
    gen_jobs._RECENT.clear()


def _entry(name="v.mp4"):
    return media.save_bytes(b"zz", hint=name, kind="video" if name.endswith("mp4") else "image")


async def _run_to_end(kind="video", ok=True):
    async def runner(job):
        job["progress"] = 40
        await asyncio.sleep(0)
        if not ok:
            raise RuntimeError("引擎没开")
        return [_entry()]

    job = await gen_jobs.submit(kind, runner, prompt="海边日落", user_id=UID)
    for _ in range(80):
        await asyncio.sleep(0.03)
        snap = await gen_jobs.get(job["id"])
        if snap["status"] in ("succeeded", "failed", "cancelled"):
            return snap
    return await gen_jobs.get(job["id"])


def test_finished_job_survives_process_restart():
    """"重启"（清空内存）之后，历史任务还能按 id 查到，素材列表也在。"""
    snap = asyncio.run(_run_to_end())
    assert snap["status"] == "succeeded"
    _wipe_memory()
    again = asyncio.run(gen_jobs.get(snap["id"]))
    assert again is not None
    assert again["status"] == "succeeded"
    assert again["media"] and again["media"][0]["url"] == snap["media"][0]["url"]


@pytest.mark.asyncio
async def test_restart_marks_unfinished_jobs_as_failed():
    """进程死在半路：库里挂着 running 的任务必须标成中断，不能假装还在跑。"""
    job = gen_jobs._new("video", prompt="卡住的任务", user_id=UID)
    job["status"] = "running"
    job["started_at"] = time.time()
    await gen_jobs._save(job)          # 库里留下一条 running
    gen_jobs._ACTIVE.pop(job["id"], None)   # 内存里没有了 = 进程被杀
    assert await gen_jobs.recover() >= 1
    row = await fetch_one("SELECT status,error FROM gen_jobs WHERE id=?", (job["id"],))
    assert row["status"] == "failed"
    assert "服务重启" in row["error"]


def test_retry_is_refused_after_restart():
    """重试靠的是内存里的 runner 闭包；重启后没有闭包，只能明确拒绝。"""
    snap = asyncio.run(_run_to_end(ok=False))
    assert snap["status"] == "failed"
    _wipe_memory()
    assert asyncio.run(gen_jobs.retry(snap["id"])) is None


@pytest.mark.asyncio
async def test_memory_only_keeps_active_and_few_recent():
    """连跑 12 个任务：内存里不留"历史存档"，活跃表回到空，最近快照不超过上限。"""
    ids = []
    for _ in range(12):
        snap = await _run_to_end()
        ids.append(snap["id"])
    assert gen_jobs._ACTIVE == {}
    assert len(gen_jobs._RECENT) <= gen_jobs.HOT_KEEP
    # 快照被挤出去的老任务仍然查得到（走库）
    assert await gen_jobs.get(ids[0]) is not None
    assert await gen_jobs.get(ids[-1]) is not None


@pytest.mark.asyncio
async def test_listing_comes_from_db_and_respects_limit():
    for _ in range(3):
        await _run_to_end()
    items = await gen_jobs.listing(UID, limit=2)
    assert len(items) == 2
    assert items[0]["id"] != items[1]["id"]


@pytest.mark.asyncio
async def test_stats_reports_bounded_memory():
    await _run_to_end()
    data = await gen_jobs.stats()
    assert data["total"] >= 1
    assert data["memory"]["active"] == 0
    assert data["memory"]["recent"] <= gen_jobs.HOT_KEEP


@pytest.mark.asyncio
async def test_prune_keeps_only_recent_rows():
    """库只留 MAX_ROWS 条：塞满 320 条旧的，剪完最老的必须没了。"""
    now = time.time()
    rows = []
    for i in range(320):
        rows.append((f"t{i:04d}", "image", "succeeded", 100, "p", "", "", "{}", 7777, "[]",
                     "", "完成", now - (400 - i), now - (400 - i), now - (400 - i), 1))
    await execute(
        "INSERT OR REPLACE INTO gen_jobs(id,kind,status,progress,prompt,provider,model,params,"
        "user_id,media,error,stage,created_at,started_at,finished_at,attempt) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows[0])
    for r in rows[1:]:
        await execute(
            "INSERT OR REPLACE INTO gen_jobs(id,kind,status,progress,prompt,provider,model,params,"
            "user_id,media,error,stage,created_at,started_at,finished_at,attempt) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", r)
    await gen_jobs._prune()
    total = int((await fetch_one("SELECT COUNT(*) c FROM gen_jobs"))["c"])
    assert total <= gen_jobs.MAX_ROWS
    left = int((await fetch_one("SELECT COUNT(*) c FROM gen_jobs WHERE user_id=7777"))["c"])
    assert left <= gen_jobs.MAX_ROWS
    oldest = await fetch_one("SELECT id FROM gen_jobs WHERE id='t0000'")
    assert oldest is None
    # 清掉这批合成数据，别干扰别的用例
    await execute("DELETE FROM gen_jobs WHERE user_id=7777")


@pytest.mark.asyncio
async def test_done_job_visible_to_owner_after_restart():
    job = await gen_jobs.done("audio", [], prompt="p", user_id=UID)
    _wipe_memory()
    assert await gen_jobs.owner(job["id"]) == UID
    assert (await gen_jobs.get(job["id"]))["status"] == "failed"


@pytest.mark.asyncio
async def test_cancel_is_persisted():
    async def runner(job):
        await asyncio.sleep(5)
        return [_entry()]

    job = await gen_jobs.submit("video", runner, prompt="长任务", user_id=UID)
    for _ in range(20):
        await asyncio.sleep(0.02)
        if (await gen_jobs.get(job["id"]))["status"] == "running":
            break
    snap = await gen_jobs.cancel(job["id"])
    assert snap["status"] == "cancelled"
    for _ in range(40):
        await asyncio.sleep(0.02)
        if job["id"] not in gen_jobs._ACTIVE:
            break
    _wipe_memory()
    row = await fetch_one("SELECT status FROM gen_jobs WHERE id=?", (job["id"],))
    assert row["status"] == "cancelled"
