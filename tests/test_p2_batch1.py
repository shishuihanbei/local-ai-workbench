"""0.10.15.0：P2-A 专用阻塞线程池 + 审计日志 Trace 串联。"""
from __future__ import annotations

import asyncio
import threading

import pytest

from backend.services import executor


def test_executor_runs_blocking_job_in_dedicated_pool():
    main_tid = threading.get_ident()
    seen: dict[str, object] = {}

    def job() -> int:
        seen["name"] = threading.current_thread().name
        seen["tid"] = threading.get_ident()
        return 42

    result = asyncio.run(executor.run_blocking(job))
    assert result == 42
    assert seen["tid"] != main_tid
    assert str(seen["name"]).startswith("wb-blocking")


def test_executor_propagates_exception():
    def boom() -> None:
        raise ValueError("blocking failed")

    with pytest.raises(ValueError, match="blocking failed"):
        asyncio.run(executor.run_blocking(boom))


def test_executor_pool_is_bounded():
    pool = executor.pool()
    assert pool._max_workers == 4
    assert pool._thread_name_prefix == "wb-blocking"


def test_migration_32_adds_audit_trace_column(client):
    from backend.db import fetch_all, fetch_one

    row = asyncio.run(fetch_one(
        "SELECT version,name FROM schema_migrations ORDER BY version DESC LIMIT 1"))
    assert row["version"] == 32 and row["name"] == "audit_trace"
    cols = {r["name"] for r in asyncio.run(fetch_all("PRAGMA table_info(audit_logs)"))}
    assert "trace_id" in cols


def test_audit_persists_trace_id():
    from backend.db import audit, fetch_one

    asyncio.run(audit({"id": 1, "username": "pytest"}, "p2.test", "target",
                       "detail", trace_id="trace-p2-abc"))
    row = asyncio.run(fetch_one(
        "SELECT trace_id FROM audit_logs WHERE action=? ORDER BY id DESC LIMIT 1",
        ("p2.test",)))
    assert row["trace_id"] == "trace-p2-abc"


def test_audit_defaults_trace_id_to_empty():
    from backend.db import audit, fetch_one

    asyncio.run(audit({"id": 1, "username": "pytest"}, "p2.no-trace", "target"))
    row = asyncio.run(fetch_one(
        "SELECT trace_id FROM audit_logs WHERE action=? ORDER BY id DESC LIMIT 1",
        ("p2.no-trace",)))
    assert row["trace_id"] == ""
