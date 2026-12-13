"""聊天附件异步解析队列。

设计目标：
- 上传请求只负责安全落盘和建 pending 记录，立即返回，浏览器能拿到真实的上传结果；
- 解析在服务进程内的有界队列里执行，状态写回 uploads 表（pending/parsing/done/failed）；
- 单文件失败只影响自己，重试会重新排队；
- 服务重启时把中断的 parsing 恢复成 pending 并重新排队，页面刷新后仍能查到真实状态。

这里刻意不引入 Redis / Celery：队列状态本来就要和 uploads 行保持一致，
进程内 asyncio 队列 + 数据库状态已经足够，也避免给本地部署增加新依赖。
"""
from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

from ..db import execute, fetch_all, fetch_one
from . import attachments

log = logging.getLogger(__name__)

PARSE_CONCURRENCY = max(1, min(4, int(os.environ.get("WORKBENCH_PARSE_CONCURRENCY", "2") or 2)))
_semaphore: asyncio.Semaphore | None = None
_tasks: dict[int, asyncio.Task[Any]] = {}


def _gate() -> asyncio.Semaphore:
    global _semaphore
    if _semaphore is None:
        _semaphore = asyncio.Semaphore(PARSE_CONCURRENCY)
    return _semaphore


async def _run(file_id: int) -> None:
    async with _gate():
        row = await fetch_one("SELECT * FROM uploads WHERE id=?", (int(file_id),))
        if not row:
            return
        if str(row.get("parse_state") or "") not in {"pending", "parsing"}:
            return
        await attachments.mark_state(file_id, "parsing")
        try:
            result = await attachments.reparse(row)
        except Exception as e:  # reparse 内部已兜住大部分错误，这里防极端异常
            await attachments.mark_state(file_id, "failed", f"解析失败：{str(e)[:180]}")
            return

        if not result.get("ok"):
            await attachments.mark_state(
                file_id, "failed", str(result.get("error") or "解析失败"))
            return

        # ok 但 chars=0 表示文件已保存、只是没提取到正文（扫描件/图片 OCR 未命中）。
        # 这不能被前端当成“解析成功”，所以保留 parse_error，由 UI 显示“已保存，未识别正文”。
        await attachments.mark_state(file_id, "done", str(result.get("error") or ""))
        if int(result.get("chars") or 0) > 0:
            try:
                full = await fetch_one("SELECT * FROM uploads WHERE id=?", (int(file_id),))
                if not full:
                    return
                from . import library  # 延迟导入，避免 library 与 attachments 的循环依赖
                imported = await library.import_chat_upload(
                    int(full["user_id"]), str(full.get("name") or "未命名"),
                    str(full.get("text_content") or ""))
            except Exception as e:
                imported = {"status": "skip", "reason": f"加入资料库失败：{e}"}
            try:
                await attachments.set_library_result(file_id, imported)
            except Exception:
                log.exception("附件 %s 的资料库导入结果写入失败", file_id)


def schedule(file_id: int) -> bool:
    """把附件放进当前事件循环的解析队列；同一文件不会重复排队。"""
    fid = int(file_id)
    running = _tasks.get(fid)
    if running and not running.done():
        return False
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    task = loop.create_task(_run(fid))
    _tasks[fid] = task

    def _done(t: asyncio.Task[Any]) -> None:
        if _tasks.get(fid) is t:
            _tasks.pop(fid, None)
        try:
            t.result()
        except asyncio.CancelledError:
            pass
        except Exception:
            log.exception("附件 %s 后台解析任务异常", fid)

    task.add_done_callback(_done)
    return True


async def status(user_id: int, file_id: int) -> dict[str, Any] | None:
    row = await attachments.get(user_id, file_id)
    return attachments.public(row) if row else None


async def retry(user_id: int, file_id: int) -> dict[str, Any] | None:
    row = await attachments.get(user_id, file_id)
    if not row:
        return None
    state = str(row.get("parse_state") or "")
    if state in {"pending", "parsing"}:
        return attachments.public(row)
    await attachments.mark_state(file_id, "pending", "")
    await execute("UPDATE uploads SET parse_error='' WHERE id=?", (int(file_id),))
    schedule(file_id)
    return await status(user_id, file_id)


async def recover() -> int:
    """服务启动时恢复上次没跑完的解析任务。"""
    rows = await fetch_all(
        "SELECT id FROM uploads WHERE parse_state IN ('pending','parsing') ORDER BY id")
    recovered = 0
    for row in rows:
        fid = int(row["id"])
        if str(row.get("parse_state") or "") == "parsing":
            await attachments.mark_state(fid, "pending")
        if schedule(fid):
            recovered += 1
    if recovered:
        log.info("恢复了 %s 个未完成的附件解析任务", recovered)
    return recovered
