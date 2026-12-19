"""生成任务状态机：pending → running → succeeded / failed。

图片几秒就回来，视频要几分钟。把它们统一成同一种任务，前端只写一套进度卡，
不用为「快任务」和「慢任务」分别做轮询逻辑。

内存策略（P14 第七步：任务持久化，但**不许一直吃内存**）：
- 只有「还在跑」的任务对象常驻内存（数量被并发上限卡死，最多十来个）；
- 任务一结束，内存里只留一份轻量快照（最近 10 条），完整记录落 SQLite；
- 查历史任务、列表、统计都从库里读，进程重启后照样看得见；
- 库里只留最近 300 条，更早的自动删掉，磁盘也不会无界增长。

约束：
- 每种类型有并发上限（视频吃显存，串行最稳）；
- 进程重启时还挂在 pending/running 的任务会被标成失败并写明原因——生成协程是内存里的闭包，
  重启后没法接着跑，硬说成功就是骗人；这种任务不可重试，只能重新提交。
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections import OrderedDict
from typing import Any, Awaitable, Callable

from ..db import execute, fetch_all, fetch_one

MAX_ROWS = 300          # 库里保留的任务条数
HOT_KEEP = 10           # 结束后仍在内存里的轻量快照条数
CONCURRENCY = {"image": 4, "video": 1, "audio": 3, "file": 3}
STALE_ERROR = "服务重启，任务被中断（重启后无法接着跑，请重新提交）"

_ACTIVE: dict[str, dict[str, Any]] = {}     # 只有运行/排队中的任务在这里
_RECENT: OrderedDict[str, dict[str, Any]] = OrderedDict()   # 最近结束的轻量快照
_SLOTS: dict[str, int] = {}


# ---------------------------------------------------------------- 落库

def _dump(job: dict[str, Any]) -> tuple:
    return (
        job["id"], job["kind"], job["status"], int(job.get("progress") or 0),
        str(job.get("prompt") or ""), str(job.get("provider") or ""),
        str(job.get("model") or ""), json.dumps(job.get("params") or {}, ensure_ascii=False),
        int(job.get("user_id") or 0),
        json.dumps(job.get("media") or [], ensure_ascii=False),
        str(job.get("error") or ""), str(job.get("stage") or ""),
        float(job.get("created_at") or 0), float(job.get("started_at") or 0),
        float(job.get("finished_at") or 0), int(job.get("attempt") or 1),
    )


async def _save(job: dict[str, Any]) -> None:
    """写一条任务记录。落库失败只记日志，绝不能让生成任务跟着挂掉。"""
    try:
        await execute(
            "INSERT INTO gen_jobs(id,kind,status,progress,prompt,provider,model,params,user_id,"
            "media,error,stage,created_at,started_at,finished_at,attempt) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET status=excluded.status,progress=excluded.progress,"
            "media=excluded.media,error=excluded.error,stage=excluded.stage,"
            "started_at=excluded.started_at,finished_at=excluded.finished_at",
            _dump(job))
    except Exception:
        import logging
        logging.getLogger("workbench").exception("生成任务落库失败：%s", job.get("id"))
        return
    if job["status"] not in ("pending", "running"):
        try:
            await _prune()
        except Exception:
            pass


async def _prune() -> None:
    """只留最近 MAX_ROWS 条：任务多了不能把库和内存一起拖垮。"""
    await execute(
        "DELETE FROM gen_jobs WHERE id IN ("
        "SELECT id FROM gen_jobs ORDER BY created_at DESC LIMIT -1 OFFSET ?)",
        (MAX_ROWS,))


def _row_public(row: dict[str, Any]) -> dict[str, Any]:
    created = float(row.get("created_at") or 0)
    started = float(row.get("started_at") or 0) or created
    finished = float(row.get("finished_at") or 0)
    elapsed = (finished or time.time()) - started
    try:
        media_items = json.loads(row.get("media") or "[]")
    except Exception:
        media_items = []
    return {
        "id": row["id"],
        "kind": row["kind"],
        "status": row["status"],
        "progress": int(row.get("progress") or 0),
        "stage": row.get("stage") or "",
        "prompt": row.get("prompt") or "",
        "provider": row.get("provider") or "",
        "model": row.get("model") or "",
        "media": media_items if isinstance(media_items, list) else [],
        "error": row.get("error") or "",
        "elapsed_ms": int(max(0.0, elapsed) * 1000),
        "attempt": int(row.get("attempt") or 1),
    }


# ---------------------------------------------------------------- 内存里的轻量快照

def _remember(snap: dict[str, Any]) -> None:
    _RECENT[snap["id"]] = snap
    _RECENT.move_to_end(snap["id"])
    while len(_RECENT) > HOT_KEEP:
        _RECENT.popitem(last=False)


# ---------------------------------------------------------------- 生命周期

def _new(kind: str, *, prompt: str = "", provider: str = "", model: str = "",
         params: dict[str, Any] | None = None, user_id: int = 0) -> dict[str, Any]:
    job_id = uuid.uuid4().hex[:12]
    job: dict[str, Any] = {
        "id": job_id,
        "kind": kind,
        "status": "pending",
        "progress": 0,
        "prompt": str(prompt or "")[:400],
        "provider": provider,
        "model": model,
        "params": dict(params or {}),
        "user_id": int(user_id or 0),
        "media": [],
        "error": "",
        "stage": "",
        "created_at": time.time(),
        "started_at": 0.0,
        "finished_at": 0.0,
        "attempt": 1,
    }
    return job


def public(job: dict[str, Any]) -> dict[str, Any]:
    """给前端的任务快照：不含内部字段，时间统一成毫秒耗时。"""
    elapsed = (job.get("finished_at") or time.time()) - (job.get("started_at") or job["created_at"])
    return {
        "id": job["id"],
        "kind": job["kind"],
        "status": job["status"],
        "progress": int(job.get("progress") or 0),
        "stage": job.get("stage") or "",
        "prompt": job.get("prompt") or "",
        "provider": job.get("provider") or "",
        "model": job.get("model") or "",
        "media": job.get("media") or [],
        "error": job.get("error") or "",
        "elapsed_ms": int(max(0.0, elapsed) * 1000),
        "attempt": int(job.get("attempt") or 1),
    }


async def submit(kind: str, runner: Callable[[dict[str, Any]], Awaitable[list[dict[str, Any]]]],
                 *, prompt: str = "", provider: str = "", model: str = "",
                 params: dict[str, Any] | None = None, user_id: int = 0) -> dict[str, Any]:
    """提交一个生成任务，立刻返回 pending 快照；实际执行在后台协程里。"""
    job = _new(kind, prompt=prompt, provider=provider, model=model, params=params, user_id=user_id)
    _ACTIVE[job["id"]] = job
    await _save(job)
    job["_runner"] = runner
    job["_task"] = asyncio.create_task(_worker(job))
    return public(job)


async def _worker(job: dict[str, Any]) -> None:
    kind = job["kind"]
    limit = CONCURRENCY.get(kind, 2)
    while _SLOTS.get(kind, 0) >= limit and job["status"] == "pending":
        await asyncio.sleep(0.4)
    if job["status"] == "cancelled":
        await _finish(job)
        return
    _SLOTS[kind] = _SLOTS.get(kind, 0) + 1
    job["status"] = "running"
    job["started_at"] = time.time()
    job["progress"] = 5
    await _save(job)
    try:
        items = await job["_runner"](job)
        job["media"] = [x for x in (items or []) if isinstance(x, dict) and x.get("url")]
        if not job["media"]:
            raise RuntimeError("生成完成但没有拿到媒体文件")
        job["progress"] = 100
        job["status"] = "succeeded"
        job["stage"] = "完成"
    except asyncio.CancelledError:
        job["status"] = "cancelled"
        job["error"] = "任务已取消"
        job["finished_at"] = time.time()
        raise
    except Exception as exc:  # 生成失败要让用户看到原因并能重试
        job["status"] = "failed"
        job["error"] = str(exc)[:300] or "生成失败"
        job["stage"] = "失败"
    finally:
        _SLOTS[kind] = max(0, _SLOTS.get(kind, 1) - 1)
        job["finished_at"] = job.get("finished_at") or time.time()
        job.pop("_runner", None)
        await _finish(job)
        job.pop("_task", None)


async def _finish(job: dict[str, Any]) -> None:
    """任务收尾：落库 → 内存只留轻量快照 → 从活跃表里摘掉。"""
    if not job.get("finished_at"):
        job["finished_at"] = time.time()
    await _save(job)
    _remember(public(job))
    _ACTIVE.pop(job["id"], None)


async def done(kind: str, media: list[dict[str, Any]], *, prompt: str = "", provider: str = "",
               model: str = "", params: dict[str, Any] | None = None,
               user_id: int = 0) -> dict[str, Any]:
    """同步完成的场景（比如 Edge TTS 几百毫秒就好了）：直接建一个已完成任务，前端逻辑一致。"""
    job = _new(kind, prompt=prompt, provider=provider, model=model, params=params, user_id=user_id)
    now = time.time()
    job["status"] = "succeeded" if media else "failed"
    job["progress"] = 100 if media else 0
    job["media"] = [x for x in (media or []) if isinstance(x, dict) and x.get("url")]
    job["error"] = "" if media else "生成完成但没有拿到媒体文件"
    job["stage"] = "完成" if media else "失败"
    job["started_at"] = now
    job["finished_at"] = now
    snap = public(job)
    await _save(job)
    _remember(snap)
    return snap


async def get(job_id: str) -> dict[str, Any] | None:
    """先看内存（正在跑的最准），再看最近快照，最后查库。"""
    job_id = str(job_id or "")
    if not job_id:
        return None
    live = _ACTIVE.get(job_id)
    if live:
        task = live.get("_task")
        if (live.get("status") in ("succeeded", "failed", "cancelled")
                and task is not None and not task.done()):
            # 终态必须先落库再对外可见，避免调用方看到 succeeded 后立即退出事件循环，
            # 导致 _finish 里的 _save 被取消、重启后库里仍是 running。
            try:
                await asyncio.shield(task)
            except BaseException:
                pass
            live = _ACTIVE.get(job_id)
            if live:
                return public(live)
        else:
            return public(live)
    hot = _RECENT.get(job_id)
    if hot:
        return dict(hot)
    row = await fetch_one("SELECT * FROM gen_jobs WHERE id=?", (job_id,))
    return _row_public(row) if row else None


async def owner(job_id: str) -> int:
    """任务归属用户；查不到返回 -1。快照里故意不带 user_id，归属校验只能走这里。"""
    job_id = str(job_id or "")
    live = _ACTIVE.get(job_id)
    if live:
        return int(live.get("user_id") or 0)
    row = await fetch_one("SELECT user_id FROM gen_jobs WHERE id=?", (job_id,))
    return int(row.get("user_id") or 0) if row else -1


async def cancel(job_id: str) -> dict[str, Any] | None:
    job_id = str(job_id or "")
    job = _ACTIVE.get(job_id)
    if not job:
        return await get(job_id)
    task = job.get("_task")
    if job["status"] in ("pending", "running"):
        job["status"] = "cancelled"
        job["error"] = "任务已取消"
        job["finished_at"] = time.time()
        if task and not task.done():
            task.cancel()
    return public(job)


async def retry(job_id: str) -> dict[str, Any] | None:
    """失败重试：沿用原参数再提交一份新任务，原任务保留可追溯。"""
    old = _ACTIVE.get(str(job_id or ""))
    runner = old.get("_runner") if old else None
    if not old or old["status"] not in ("failed", "cancelled") or not runner:
        return None
    job = _new(old["kind"], prompt=old["prompt"], provider=old["provider"],
               model=old["model"], params=old["params"], user_id=old["user_id"])
    job["attempt"] = int(old.get("attempt") or 1) + 1
    _ACTIVE[job["id"]] = job
    await _save(job)
    job["_runner"] = runner
    job["_task"] = asyncio.create_task(_worker(job))
    return public(job)


async def listing(user_id: int = 0, kind: str = "", limit: int = 30) -> list[dict[str, Any]]:
    """列表从库里读，只按需取一页；活跃任务进度以内存为准。"""
    size = max(1, min(int(limit or 30), 100))
    where, params = [], []
    if user_id:
        where.append("user_id=?")
        params.append(int(user_id))
    if kind in CONCURRENCY:
        where.append("kind=?")
        params.append(kind)
    sql = "SELECT * FROM gen_jobs"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY created_at DESC LIMIT ?"
    params.append(size)
    try:
        rows = await fetch_all(sql, tuple(params))
    except Exception:
        rows = []
    items = []
    for row in rows:
        live = _ACTIVE.get(row["id"])
        items.append(public(live) if live else _row_public(row))
    return items


async def stats() -> dict[str, Any]:
    out: dict[str, Any] = {"total": 0, "running": 0, "pending": 0}
    try:
        row = await fetch_one("SELECT COUNT(*) c FROM gen_jobs")
        out["total"] = int((row or {}).get("c") or 0)
        rows = await fetch_all("SELECT status, COUNT(*) c FROM gen_jobs "
                              "WHERE status IN ('pending','running') GROUP BY status")
        for r in rows:
            if r["status"] in ("pending", "running"):
                out[r["status"]] = int(r.get("c") or 0)
    except Exception:
        pass
    out["slots"] = dict(_SLOTS)
    out["memory"] = {"active": len(_ACTIVE), "recent": len(_RECENT)}
    return out


async def recover() -> int:
    """启动时收尾：上次没跑完的任务标成失败，并把内存里残留的状态清干净。"""
    _ACTIVE.clear()
    _RECENT.clear()
    _SLOTS.clear()
    try:
        n = await execute(
            "UPDATE gen_jobs SET status='failed', stage='失败', error=?, finished_at=? "
            "WHERE status IN ('pending','running')", (STALE_ERROR, time.time()))
        return int(n or 0)
    except Exception:
        return 0
