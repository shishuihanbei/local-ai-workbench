"""T23-01：日志批写必须「每个事件一个短事务」，不能整批一个写事务。

证据：``t23-evidence/trace-full-r2-fixed.jsonl`` 里 ``requests`` 表有一笔事务
``hold_ms=54392.6``、8 条语句、``concurrent_writers=1``——批次里第一条 INSERT
就拿到写锁，直到批次末尾才提交；这期间任何别的写者都得排队，等满 5/15 秒就 500。

本文件用假连接记录 execute/commit 的**顺序**，锁定「提交发生在每个事件之后」，
不做实现细节的其它假设。
"""
from __future__ import annotations

import asyncio

import pytest

from backend import logbus


class _Cur:
    lastrowid = 7


class _FakeDB:
    def __init__(self) -> None:
        self.trace: list = []

    async def execute(self, sql: str, params=()):
        up = sql.lstrip().upper()
        if up.startswith("INSERT"):
            # requests 的第一个参数是 trace_id；spans 的第一个是 request_id，第二个才是 trace_id
            tid = params[1] if "INTO SPANS" in up else (params[0] if params else "")
            self.trace.append(("INSERT", tid))
        else:
            self.trace.append("SQL")
        return _Cur()

    async def commit(self) -> None:
        self.trace.append("COMMIT")

    async def rollback(self) -> None:
        self.trace.append("ROLLBACK")

    async def close(self) -> None:
        self.trace.append("CLOSE")


class _BoomDB(_FakeDB):
    """第二条事件的 span 写入抛错：验证只跳过该条，前面的提交不回滚。"""

    def __init__(self) -> None:
        super().__init__()
        self.inserts = 0

    async def execute(self, sql: str, params=()):
        if sql.lstrip().upper().startswith("INSERT"):
            self.inserts += 1
            if self.inserts == 4:          # 第二条事件的 span
                raise RuntimeError("boom")
        return await super().execute(sql, params)


def _event(trace_id: str, spans: int) -> dict:
    return {"request": {"trace_id": trace_id, "status": "ok"},
            "spans": [{"kind": "llm", "name": f"s{i}"} for i in range(spans)]}


@pytest.fixture()
def fake_connect(monkeypatch):
    def _install(factory):
        async def _connect():
            return factory()
        monkeypatch.setattr(logbus, "connect", _connect)
    return _install


def test_flush_batch_commits_per_event(fake_connect):
    db = _FakeDB()
    fake_connect(lambda: db)
    asyncio.run(logbus._flush_batch([_event("a", 2), _event("b", 1)]))

    a_idx = [i for i, s in enumerate(db.trace) if s == ("INSERT", "a")]
    b_idx = [i for i, s in enumerate(db.trace) if s == ("INSERT", "b")]
    commits = [i for i, s in enumerate(db.trace) if s == "COMMIT"]

    # 每个事件 = 1 条 request + 自己的 span，全部写完立刻提交
    assert len(a_idx) == 3, db.trace
    assert len(b_idx) == 2, db.trace
    assert len(commits) == 2, db.trace
    # 提交边界必须落在两个事件之间：a 的最后一条 → COMMIT → b 的第一条
    assert max(a_idx) < commits[0] < min(b_idx) < commits[1], (
        f"两个事件被并进同一个写事务：{db.trace}")
    assert db.trace[-1] == "CLOSE"


def test_flush_batch_skips_only_broken_event(fake_connect):
    db = _BoomDB()
    fake_connect(lambda: db)
    asyncio.run(logbus._flush_batch([_event("a", 1), _event("b", 1)]))

    commits = [i for i, s in enumerate(db.trace) if s == "COMMIT"]
    rollbacks = [i for i, s in enumerate(db.trace) if s == "ROLLBACK"]
    # 第一条事件正常提交；第二条事件写入报错后单独回滚，不牵连前一条
    assert len(commits) == 1, db.trace
    assert len(rollbacks) == 1, db.trace
    assert commits[0] < rollbacks[0], db.trace
    assert db.trace[rollbacks[0] - 1] == ("INSERT", "b"), db.trace
    assert ("INSERT", "a") not in db.trace[rollbacks[0]:], db.trace
    assert db.trace[-1] == "CLOSE"
