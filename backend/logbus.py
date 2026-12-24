"""一队列：请求/span 异步批量落库。

请求线程只负责 put 一个 dict，worker 在后台按批写入 requests / spans，
这样以后加影子流量、RAG 检索、工具调用都不会拖慢首字。

想换成 Redis/ARQ 时，只需把 QUEUE.put 换成 redis 入队、worker 独立进程消费，
事件结构保持不变。
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

from .db import connect

log = logging.getLogger("workbench.logbus")

QUEUE: asyncio.Queue = asyncio.Queue(maxsize=20000)
TASK: asyncio.Task | None = None
DROP_COUNT = 0


async def put(event: dict) -> bool:
    """非阻塞入队；队列满时丢弃并计数，绝不阻塞请求。"""
    global DROP_COUNT
    try:
        QUEUE.put_nowait(event)
        return True
    except asyncio.QueueFull:
        DROP_COUNT += 1
        if DROP_COUNT % 100 == 1:
            log.warning("日志队列已满，累计丢弃 %s 条", DROP_COUNT)
        return False


FALLBACK_ERROR = "上游没有返回内容就断了（连接中断或模型进程退出），细节见 data/logs/app.log"


def _error_text(status: str, error) -> str | None:
    """失败但没写原因时补一句能看懂的话，免得看板上只剩一行空的 error。"""
    text = str(error or "").strip()
    if text:
        return text
    return FALLBACK_ERROR if status == "error" else None


def _request_row(e: dict) -> tuple:
    r = e.get("request", {})
    status = str(r.get("status") or "ok")
    return (
        r.get("trace_id", ""), r.get("user_id"), r.get("conversation_id"),
        r.get("route_id"), r.get("provider"), r.get("provider_id"), r.get("model"),
        1 if r.get("stream", True) else 0, status, _error_text(status, r.get("error")),
        r.get("prompt_version"), r.get("prompt_hash"), r.get("prompt_rendered"),
        r.get("params_json"), r.get("decision_json"),
        int(r.get("prompt_tokens") or 0), int(r.get("completion_tokens") or 0),
        int(r.get("total_tokens") or 0), 1 if r.get("tokens_estimated") else 0,
        float(r.get("cost") or 0), float(r.get("price_in") or 0), float(r.get("price_out") or 0),
        int(r.get("ttft_ms") or 0), int(r.get("total_ms") or 0), int(r.get("queue_ms") or 0),
        int(r.get("retries") or 0), 1 if r.get("cache_hit") else 0, r.get("cache_id"),
        r.get("experiment_id"), int(r.get("bucket") or 0), r.get("shadow_of"),
        r.get("created_at") or time.time(),
    )


INSERT_SQL = (
    "INSERT INTO requests(trace_id,user_id,conversation_id,route_id,provider,provider_id,model,"
    "stream,status,error,prompt_version,prompt_hash,prompt_rendered,params_json,decision_json,"
    "prompt_tokens,completion_tokens,total_tokens,tokens_estimated,cost,price_in,price_out,"
    "ttft_ms,total_ms,queue_ms,retries,cache_hit,cache_id,experiment_id,bucket,shadow_of,created_at) "
    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"
)


async def _flush_batch(batch: list[dict]) -> None:
    """把一批事件写进 requests / spans。

    T23-01 事务配对探针（``trace-full-r2-fixed.jsonl``）记录到一笔
    ``requests`` 写入事务持锁 **54392.6ms**、8 条语句、期间没有第二个写者：
    旧实现把整批（最多 200 条事件）放在同一个写事务里，第一条 INSERT 就拿到了
    写锁，直到批次末尾才 ``commit``；只要中间有任何等待（事件循环被占、队列里
    还有 span 要写），写锁就一直不释放，别的写者只能干等，等过 5/15 秒就是 500。
    现在改成「每个事件一个短事务」：写完该请求和它的 span 立刻提交，持锁范围
    从「整批」缩到「单条事件」。单条失败只跳过该条并记录，不拖累同批其它数据。
    """
    db = await connect()
    written = 0
    try:
        for e in batch:
            try:
                cur = await db.execute(INSERT_SQL, _request_row(e))
                rid = cur.lastrowid
                tx = e.get("request", {}).get("trace_id", "")
                spans = e.get("spans") or []
                for s in spans:
                    await db.execute(
                        "INSERT INTO spans(request_id,trace_id,kind,name,start_ms,dur_ms,attrs_json,created_at) "
                        "VALUES(?,?,?,?,?,?,?,?)",
                        (rid, tx, s.get("kind", "llm"), s.get("name", ""),
                         int(s.get("start_ms") or 0), int(s.get("dur_ms") or 0),
                         json.dumps(s.get("attrs") or {}, ensure_ascii=False), time.time()))
                await db.commit()
                written += 1
            except Exception:
                try:
                    await db.rollback()
                except Exception:  # noqa: BLE001 - 回滚失败不覆盖原始错误
                    pass
                log.exception("单条日志写入失败，已跳过（trace=%s）",
                              e.get("request", {}).get("trace_id", ""))
    finally:
        await db.close()
    if written != len(batch):
        log.warning("批量写入部分失败：成功 %s/%s 条", written, len(batch))


async def worker() -> None:
    log.info("日志队列 worker 已启动")
    while True:
        try:
            first = await QUEUE.get()
            batch = [first]
            deadline = time.monotonic() + 1.0
            while len(batch) < 200:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    batch.append(await asyncio.wait_for(QUEUE.get(), timeout=remaining))
                except asyncio.TimeoutError:
                    break
            await _flush_batch(batch)
            for _ in batch:
                QUEUE.task_done()
        except asyncio.CancelledError:
            # 退出前清空队列
            while not QUEUE.empty():
                batch = []
                while not QUEUE.empty() and len(batch) < 200:
                    batch.append(QUEUE.get_nowait())
                if batch:
                    await _flush_batch(batch)
            raise
        except Exception:
            log.exception("worker 异常，1 秒后继续")
            await asyncio.sleep(1)


def start() -> None:
    global TASK
    if TASK is None or TASK.done():
        TASK = asyncio.create_task(worker())


async def stop() -> None:
    global TASK
    if TASK:
        TASK.cancel()
        try:
            await TASK
        except asyncio.CancelledError:
            pass
        TASK = None
