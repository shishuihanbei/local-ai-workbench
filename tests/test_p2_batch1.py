"""0.10.15.0 / 0.10.16.0：P2 工程偿还（线程池、Trace、API 版本化、编排视图、错误码表）。"""
from __future__ import annotations

import asyncio
import threading

import pytest

from backend.services import executor
from tests.conftest import auth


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


def test_parent_child_context_expands_neighbors():
    """命中中间段时，父上下文要带上前后段；只有一段的文档不补。"""
    from backend.services import kb

    filler = "这里讲父子块检索与上下文扩展的细节，" * 30
    chunks = [f"第{i}段。" + filler + f"编号 {i}。" for i in range(1, 6)]
    doc = asyncio.run(kb.add_document(0, "父子块测试文档", "pytest", "\n\n".join(chunks),
                                      scope="global"))
    assert doc["chunks"] >= 2, doc
    hits = asyncio.run(kb.search("父子块检索 上下文扩展", top_k=2, user_id=None,
                                 include_global=True, include_personal=False))
    assert hits, "检索应该命中刚插入的文档"
    hit = hits[0]
    assert hit["chunk_total"] >= 2
    assert "parent" in hit, "多段文档命中非首段时应带父上下文"
    markers = sum(1 for i in range(1, 6) if f"第{i}段" in str(hit["parent"]))
    assert markers >= 2, f"父上下文应覆盖相邻段，实际只含 {markers} 段：" + str(hit["parent"])[:120]


def test_api_v1_alias_matches_plain_api(client):
    plain = client.get("/api/meta")
    versioned = client.get("/api/v1/meta")
    assert plain.status_code == versioned.status_code == 200
    assert plain.json()["version"] == versioned.json()["version"]


def test_meta_exposes_api_version(client):
    d = client.get("/api/meta").json()
    assert d["api_version"] == "v1"
    assert "/api/v1" in d["api_prefixes"]
    assert d["error_codes"].startswith("/api/")


def test_error_code_catalog(client):
    d = client.get("/api/v1/errors/codes").json()
    codes = {x["code"] for x in d["items"]}
    assert {"unauthorized", "not_found", "rate_limited", "quota_exceeded",
            "model_busy", "confirm_required"} <= codes
    busy = next(x for x in d["items"] if x["code"] == "model_busy")
    assert busy["label"] and busy["default_for_status"] is False


def test_error_body_keeps_code_and_detail():
    from fastapi import HTTPException

    from backend.errors import error_body

    body = error_body(HTTPException(401, "未登录或令牌已失效"), 401)
    assert body["code"] == "unauthorized"
    assert body["detail"] == "未登录或令牌已失效"
    body = error_body(HTTPException(404, "文档不存在"), 404)
    assert body["code"] == "not_found"


def test_trace_timeline_endpoint(client, admin_token):
    from backend.db import audit, fetch_one

    asyncio.run(audit({"id": 1, "username": "pytest"}, "trace.view", "demo",
                       "跑一次时间线", trace_id="trace-view-1"))
    head = auth(admin_token)
    miss = client.get("/api/admin/trace/nope-trace", headers=head)
    assert miss.status_code == 404
    ok = client.get("/api/admin/trace/trace-view-1", headers=head)
    assert ok.status_code == 200
    d = ok.json()
    assert d["trace_id"] == "trace-view-1"
    assert d["counts"]["audits"] >= 1
    assert any(e["kind"] == "audit" and e["title"] == "trace.view" for e in d["events"])
