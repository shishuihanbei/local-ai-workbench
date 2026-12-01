"""专用阻塞线程池（P2-E4）。

OCR、文档渲染、数据库管理、引擎安装这类同步阻塞操作，以前都走
`asyncio.to_thread` 的默认 executor；并发上传或批量生成时会挤占同一池，
拖慢事件循环调度。这里单独留 4 个工作线程跑重活，默认 executor 只处理轻量
同步调用，互不影响。

线程数刻意保守：本机单进程、单写者 SQLite，重活大多是 CPU/磁盘/子进程等待，
4 路足够；再大只会互相抢资源。
"""
from __future__ import annotations

import asyncio
import functools
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="wb-blocking")


def shutdown(wait: bool = True) -> None:
    """进程退出时收口；测试里也可以显式关闭后再重建。"""
    _POOL.shutdown(wait=wait)


async def run_blocking(func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """把同步阻塞函数丢进专用线程池执行，返回它的结果。"""
    loop = asyncio.get_running_loop()
    if kwargs:
        partial = functools.partial(func, *args, **kwargs)
    else:
        partial = functools.partial(func, *args)
    return await loop.run_in_executor(_POOL, partial)


def pool() -> ThreadPoolExecutor:
    """暴露给测试断言线程名前缀与工作线程数。"""
    return _POOL
