"""生成任务状态机：pending → running → succeeded / failed。

图片几秒就回来，视频要几分钟。把它们统一成同一种任务，前端只写一套进度卡，
不用为「快任务」和「慢任务」分别做轮询逻辑。

约束：
- 每种类型有并发上限（视频吃显存，串行最稳）；
- 任务表在内存里，重启即失（预览级需求，不做持久化队列）；
- 超过 60 个的已结束任务自动淘汰，避免内存无界增长。
"""
from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any, Awaitable, Callable

MAX_KEEP = 60
CONCURRENCY = {"image": 4, "video": 1, "audio": 3, "file": 3}

_JOBS: dict[str, dict[str, Any]] = {}
_SLOTS: dict[str, int] = {}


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
    _JOBS[job_id] = job
    _evict()
    return job


def _evict() -> None:
    if len(_JOBS) <= MAX_KEEP:
        return
    finished = [k for k, v in _JOBS.items() if v["status"] not in ("pending", "running")]
    for key in finished[: len(_JOBS) - MAX_KEEP]:
        _JOBS.pop(key, None)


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


def submit(kind: str, runner: Callable[[dict[str, Any]], Awaitable[list[dict[str, Any]]]],
           *, prompt: str = "", provider: str = "", model: str = "",
           params: dict[str, Any] | None = None, user_id: int = 0) -> dict[str, Any]:
    """提交一个生成任务，立刻返回 pending 快照；实际执行在后台协程里。"""
    job = _new(kind, prompt=prompt, provider=provider, model=model, params=params, user_id=user_id)
    job["_runner"] = runner
    job["_task"] = asyncio.create_task(_worker(job))
    return public(job)


async def _worker(job: dict[str, Any]) -> None:
    kind = job["kind"]
    limit = CONCURRENCY.get(kind, 2)
    while _SLOTS.get(kind, 0) >= limit and job["status"] == "pending":
        await asyncio.sleep(0.4)
    if job["status"] == "cancelled":
        return
    _SLOTS[kind] = _SLOTS.get(kind, 0) + 1
    job["status"] = "running"
    job["started_at"] = time.time()
    job["progress"] = 5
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
        raise
    except Exception as exc:  # 生成失败要让用户看到原因并能重试
        job["status"] = "failed"
        job["error"] = str(exc)[:300] or "生成失败"
        job["stage"] = "失败"
    finally:
        _SLOTS[kind] = max(0, _SLOTS.get(kind, 1) - 1)
        job["finished_at"] = time.time()
        job.pop("_runner", None)
        job.pop("_task", None)


def done(kind: str, media: list[dict[str, Any]], *, prompt: str = "", provider: str = "",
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
    return public(job)


def get(job_id: str) -> dict[str, Any] | None:
    job = _JOBS.get(str(job_id or ""))
    return public(job) if job else None


def owner(job_id: str) -> int:
    """任务归属用户；查不到返回 -1。快照里故意不带 user_id，归属校验只能走这里。"""
    job = _JOBS.get(str(job_id or ""))
    return int(job.get("user_id") or 0) if job else -1


def cancel(job_id: str) -> dict[str, Any] | None:
    job = _JOBS.get(str(job_id or ""))
    if not job:
        return None
    task = job.get("_task")
    if job["status"] in ("pending", "running"):
        job["status"] = "cancelled"
        job["error"] = "任务已取消"
        job["finished_at"] = time.time()
        if task and not task.done():
            task.cancel()
    return public(job)


def retry(job_id: str) -> dict[str, Any] | None:
    """失败重试：沿用原参数再提交一份新任务，原任务保留可追溯。"""
    old = _JOBS.get(str(job_id or ""))
    runner = old.get("_runner") if old else None
    if not old or old["status"] not in ("failed", "cancelled") or not runner:
        return None
    job = _new(old["kind"], prompt=old["prompt"], provider=old["provider"],
               model=old["model"], params=old["params"], user_id=old["user_id"])
    job["attempt"] = int(old.get("attempt") or 1) + 1
    job["_runner"] = runner
    job["_task"] = asyncio.create_task(_worker(job))
    return public(job)


def listing(user_id: int = 0, kind: str = "", limit: int = 30) -> list[dict[str, Any]]:
    rows = [v for v in _JOBS.values() if not user_id or v["user_id"] == user_id]
    if kind in CONCURRENCY:
        rows = [v for v in rows if v["kind"] == kind]
    rows.sort(key=lambda v: v["created_at"], reverse=True)
    return [public(v) for v in rows[: max(1, min(int(limit or 30), 100))]]


def stats() -> dict[str, Any]:
    out = {"total": len(_JOBS), "running": 0, "pending": 0}
    for job in _JOBS.values():
        if job["status"] in ("running", "pending"):
            out[job["status"]] += 1
    out["slots"] = dict(_SLOTS)
    return out
