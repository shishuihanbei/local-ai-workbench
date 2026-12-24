"""T27 并发压力回归：真实业务写入路径 + 循环内写事务，输出修复前后可对照的指标。

参数固定（写进证据，不得为通过而调小）：
- ROUND_SECONDS = 20
- 7 个并发业务 worker（审批 / 启停 / 读 / 市场写 / 遥测 / 同步写事务 / 备份）
- 1 个「循环内写事务」churner：BEGIN IMMEDIATE → await 5ms → commit，持续整个窗口
  （与 logbus 每条事件 INSERT→commit、共享连接 db.execute 的真实写法同形）
- 1 个 logbus 批量落库 worker：真实 ``logbus._flush_batch``，每批 8 条事件

指标来源：T27 探针（``t27_sqlite_trace.stats()``），未启用探针时只输出 HTTP 侧指标。
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import statistics
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from backend.config import DB_PATH
from backend.services import telemetry

ROUND_SECONDS = 20.0
BATCH_EVENTS = 8


def _make_skill(tmp_path, slug: str):
    src = tmp_path / slug
    src.mkdir(parents=True, exist_ok=True)
    (src / "SKILL.md").write_text(
        f"---\nname: {slug}\ndescription: T27 并发压测\n---\n正文\n", encoding="utf-8")
    return src


def _event(i: int) -> dict:
    return {
        "request": {"trace_id": f"t27-{i}-{uuid.uuid4().hex[:8]}", "user_id": None,
                    "conversation_id": None, "route_id": None, "provider": "t27",
                    "provider_id": None, "model": "t27-stub", "stream": False,
                    "status": "ok", "created_at": time.time()},
        "spans": [{"kind": "llm", "name": "t27", "start_ms": 0, "dur_ms": 1, "attrs": {}}],
    }


def test_mixed_writers_with_inloop_transactions(client, admin_token, tmp_path):
    _run_mixed(client, admin_token, tmp_path, with_churn=True, tag="with-churn")


def test_mixed_writers_without_inloop_churn(client, admin_token, tmp_path):
    """同参数、同 worker 集合，只去掉「循环内写事务 churner」。

    目的：把「合成极值竞争」与「真实业务写路径竞争」分开记录，便于判定剩余锁超时
    的归属（churn 每 5ms 抢一次写锁，是人为制造的最强竞争者）。
    """
    _run_mixed(client, admin_token, tmp_path, with_churn=False, tag="no-churn")


def _run_mixed(client, admin_token, tmp_path, with_churn: bool = True, tag: str = "run"):
    from tests.conftest import auth

    h = auth(admin_token)
    db_path = str(DB_PATH)
    slugs = [f"t27-stress-{tag}-{i}" for i in range(4)]
    for slug in slugs:
        res = client.post("/api/admin/agent-skills/import", headers=h,
                          json={"path": str(_make_skill(tmp_path, slug))})
        assert res.status_code == 200, res.text

    calls: list[dict] = []
    stop = threading.Event()

    def _record(worker: str, started: float, status, error: str = "") -> None:
        calls.append({"worker": worker,
                      "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
                      "status": status, "error": error[:300]})

    def _call(worker: str, fn):
        started = time.monotonic()
        try:
            res = fn()
            _record(worker, started, res.status_code, "" if res.status_code < 500 else res.text)
            return res
        except Exception as exc:  # noqa: BLE001 - 压测要把异常记进证据
            _record(worker, started, "EXC", f"{type(exc).__name__}: {exc}")
            return None

    def worker_approve() -> None:
        n = 0
        while not stop.is_set():
            slug = slugs[n % len(slugs)]
            granted = ["shell"] if n % 2 == 0 else []
            _call("approve", lambda slug=slug, granted=granted: client.post(
                f"/api/admin/agent-skills/{slug}/approve", headers=h, json={"granted": granted}))
            n += 1

    def worker_toggle() -> None:
        n = 0
        while not stop.is_set():
            slug = slugs[n % len(slugs)]
            _call("enabled", lambda slug=slug, n=n: client.post(
                f"/api/admin/agent-skills/{slug}/enabled", headers=h,
                json={"enabled": n % 2 == 0}))
            n += 1

    def worker_reads() -> None:
        while not stop.is_set():
            _call("templates_list", lambda: client.get("/api/admin/agent-templates", headers=h))
            _call("skills_list", lambda: client.get("/api/admin/agent-skills", headers=h))

    def worker_market() -> None:
        n = 0
        while not stop.is_set():
            n += 1
            name = f"T27压测源{n}-{int(time.time() * 1000) % 100000}"
            res = _call("market_add", lambda name=name, n=n: client.post(
                "/api/admin/marketplace/registries", headers=h,
                json={"name": name, "kind": "json",
                      "url": f"https://example.com/t27-{n}.json"}))
            if res is not None and res.status_code == 200:
                rid = res.json()["id"]
                _call("market_patch", lambda rid=rid, name=name: client.patch(
                    f"/api/admin/marketplace/registries/{rid}", headers=h,
                    json={"name": name + "改"}))

    def worker_telemetry() -> None:
        n = 0
        while not stop.is_set():
            n += 1
            started = time.monotonic()
            try:
                telemetry._persist_bucket(
                    "1m", {"bucket": int(time.time()) + n,
                           "sums": {"latency": [float(n), 1, float(n), float(n)]}})
                _record("telemetry", started, "OK")
            except Exception as exc:  # noqa: BLE001
                _record("telemetry", started, "EXC", f"{type(exc).__name__}: {exc}")

    def worker_sync_txn() -> None:
        from backend.db import run_write_transaction_sync
        n = 0
        while not stop.is_set():
            n += 1
            started = time.monotonic()

            def _write(conn: sqlite3.Connection, seq: int = n) -> int:
                conn.execute(
                    "INSERT INTO audit_logs(ts,user_id,username,action,target,detail,"
                    "status,ip,trace_id) VALUES(?,?,?,?,?,?,?,?,?)",
                    (time.time(), None, "t27-stress", "t27.stress", f"sync-{seq}",
                     "T27 并发压测哨兵", "ok", "", ""))
                return seq

            try:
                run_write_transaction_sync(_write)
                _record("sync_txn", started, "OK")
            except Exception as exc:  # noqa: BLE001
                _record("sync_txn", started, "EXC", f"{type(exc).__name__}: {exc}")

    def worker_backup() -> None:
        while not stop.is_set():
            _call("db_backup", lambda: client.post(
                "/api/admin/database/backup", headers=h, json={"connection": "local"}))
            time.sleep(1.0)

    def worker_logbus() -> None:
        from backend import logbus
        n = 0
        while not stop.is_set():
            n += 1
            started = time.monotonic()
            batch = [_event(n * 1000 + i) for i in range(BATCH_EVENTS)]
            try:
                client.portal.call(logbus._flush_batch, batch)
                _record("logbus_flush", started, "OK")
            except Exception as exc:  # noqa: BLE001
                _record("logbus_flush", started, "EXC", f"{type(exc).__name__}: {exc}")

    # 循环内写事务 churner：真实形状 = 在事件循环协程里开事务并跨 await 保持
    churn = {"rounds": 0, "errors": []}
    churn_stop = threading.Event()

    async def _churn() -> None:
        import aiosqlite
        while not churn_stop.is_set():
            con = await aiosqlite.connect(db_path)
            try:
                await con.execute("BEGIN IMMEDIATE")
                await asyncio.sleep(0.005)
                await con.commit()
                churn["rounds"] += 1
            except Exception as exc:  # noqa: BLE001
                churn["errors"].append(f"{type(exc).__name__}: {exc}")
            finally:
                await con.close()

    churn_future = client.portal.start_task_soon(_churn) if with_churn else None
    if not with_churn:
        churn_stop.set()

    before_audit = sqlite3.connect(db_path, timeout=15)
    before_count = before_audit.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0]
    before_requests = before_audit.execute("SELECT COUNT(*) FROM requests").fetchone()[0]
    before_audit.close()

    workers = [worker_approve, worker_toggle, worker_reads, worker_market, worker_telemetry,
               worker_sync_txn, worker_backup, worker_logbus]
    started_at = time.time()
    pool = ThreadPoolExecutor(max_workers=len(workers))
    futures = [pool.submit(w) for w in workers]
    time.sleep(ROUND_SECONDS)
    stop.set()
    for fut in futures:
        fut.result(timeout=300)
    pool.shutdown(wait=True)
    duration = time.time() - started_at

    stop.set()
    churn_stop.set()
    if churn_future is not None:
        try:
            churn_future.result(timeout=60)
        except Exception as exc:  # noqa: BLE001
            churn["errors"].append(f"future: {type(exc).__name__}: {exc}")

    # ---- 指标 ----
    per_worker: dict[str, list[dict]] = {}
    for c in calls:
        per_worker.setdefault(c["worker"], []).append(c)
    summary = {}
    for name, items in per_worker.items():
        lat = [i["elapsed_ms"] for i in items]
        codes = {}
        for i in items:
            key = str(i["status"])
            codes[key] = codes.get(key, 0) + 1
        summary[name] = {
            "calls": len(items),
            "status": codes,
            "p50_ms": round(statistics.median(lat), 1) if lat else 0,
            "max_ms": round(max(lat), 1) if lat else 0,
        }
    bad = [c for c in calls if c["status"] == "EXC" or (isinstance(c["status"], int)
                                                        and c["status"] >= 500)]
    after_audit = sqlite3.connect(db_path, timeout=15)
    after_count = after_audit.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0]
    after_requests = after_audit.execute("SELECT COUNT(*) FROM requests").fetchone()[0]
    integrity = after_audit.execute("PRAGMA integrity_check").fetchone()[0]
    after_audit.close()

    metrics = {
        "tag": tag,
        "params": {"round_seconds": ROUND_SECONDS, "workers": len(workers),
                   "logbus_batch": BATCH_EVENTS, "loop_churn_sleep_ms": 5,
                   "loop_churn_enabled": with_churn},
        "duration_s": round(duration, 1),
        "calls_total": len(calls),
        "bad_calls": len(bad),
        "bad_samples": bad[:10],
        "per_worker": summary,
        "loop_churn": {"rounds": churn["rounds"], "errors": len(churn["errors"]),
                       "error_samples": churn["errors"][:3]},
        "audit_logs_delta": after_count - before_count,
        "requests_delta": after_requests - before_requests,
        "integrity_check": integrity,
        "probe": None,
    }
    try:
        import t27_sqlite_trace as probe  # noqa: PLC0415 - 仅在带探针运行时存在
        metrics["probe"] = probe.stats()
    except Exception:  # noqa: BLE001
        metrics["probe"] = None

    out = os.environ.get("T27_METRICS_OUT")
    if out:
        os.makedirs(os.path.dirname(out), exist_ok=True)
        root, ext = os.path.splitext(out)
        with open(f"{root}-{tag}{ext}", "w", encoding="utf-8") as fh:
            json.dump(metrics, fh, ensure_ascii=False, indent=1)
    print(json.dumps(metrics, ensure_ascii=False, indent=1))

    assert metrics["integrity_check"] == "ok"
    if with_churn:
        assert metrics["loop_churn"]["errors"] == 0, metrics["loop_churn"]["error_samples"]
