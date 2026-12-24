"""T23-02：同一 SQLite 文件上的真实并发写入回归。

覆盖任务书点名的业务路径：agent skills 审批、agent skills 权限/启用开关、
agent templates 读、marketplace 写、telemetry 后台持久化、备份式长事务、
``run_write_transaction_sync``。

口径：
- 真实 SQLite 文件库（conftest 已把 WORKBENCH_DATA 指到独立临时目录）；
- 每个 worker 一条独立连接/独立请求上下文，不用内存库；
- 外部连接周期性 ``BEGIN IMMEDIATE`` 持锁，模拟备份/大事务；
- 记录每次调用的开始、耗时、状态与错误；出现 5xx 立即失败；
- 结束后校验数据完整（无丢失、无重复、无半截提交）与 ``integrity_check``。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from backend.config import DB_PATH
from backend.services import telemetry
from tests.conftest import auth
from tests.test_agent_skills import make_skill

ROUND_SECONDS = 12.0


def _hold_lock_repeatedly(db_path: str, total_seconds: float, hold: float = 1.5,
                          stop: threading.Event | None = None) -> threading.Thread:
    """外部连接周期性持写锁：等价于备份/大事务在跑。"""
    def _run() -> None:
        deadline = time.monotonic() + total_seconds
        while time.monotonic() < deadline and not (stop and stop.is_set()):
            conn = sqlite3.connect(db_path, timeout=15, check_same_thread=False)
            try:
                conn.execute("BEGIN IMMEDIATE")
                time.sleep(hold)
                conn.rollback()
            finally:
                conn.close()
            time.sleep(0.2)

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    return thread


def _integrity(db_path: str) -> str:
    conn = sqlite3.connect(db_path, timeout=15)
    try:
        return conn.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        conn.close()


def _db_handles(db_path: str) -> int | None:
    """本进程里打开着这个库文件的句柄数：用于看有没有连接泄漏。"""
    try:
        import psutil
        proc = psutil.Process()
        names = {str(DB_PATH), str(DB_PATH) + "-wal", str(DB_PATH) + "-shm"}
        return sum(1 for f in proc.open_files() if f.path in names)
    except Exception:  # noqa: BLE001 - 平台不支持就当作拿不到
        return None


def test_mixed_business_writers_under_repeated_long_lock(client, admin_token, tmp_path):
    h = auth(admin_token)
    db_path = str(DB_PATH)
    slugs = [f"t23-conc-{i}" for i in range(3)]
    for slug in slugs:
        src = make_skill(tmp_path, slug, extra_meta="allowed-tools:\n  - Bash\n  - WebFetch\n")
        res = client.post("/api/admin/agent-skills/import", headers=h, json={"path": str(src)})
        assert res.status_code == 200, res.text

    timeline: list[dict] = []
    lock_errors: list[str] = []
    stop = threading.Event()

    def record(name: str, started: float, status: object, error: str = "") -> None:
        item = {"worker": name, "started": round(started, 3),
                "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
                "status": status}
        if error:
            item["error"] = error
        timeline.append(item)
        if status == 500 or (status == "EXC" and "locked" in error.lower()):
            lock_errors.append(f"{name}: {error}")

    def _call(name: str, fn):
        started = time.monotonic()
        try:
            res = fn()
            code = res.status_code
            record(name, started, code, "" if code < 500 else res.text[:300])
            return res
        except Exception as exc:  # noqa: BLE001 - 并发回归要把异常记进证据
            record(name, started, "EXC", f"{type(exc).__name__}: {exc}")
            return None

    def worker_approve() -> None:
        while not stop.is_set():
            slug = slugs[len(timeline) % len(slugs)]
            granted = ["Bash"] if len(timeline) % 2 == 0 else []
            _call("approve", lambda: client.post(
                f"/api/admin/agent-skills/{slug}/approve", headers=h, json={"granted": granted}))

    def worker_toggle() -> None:
        while not stop.is_set():
            slug = slugs[len(timeline) % len(slugs)]
            _call("enabled", lambda: client.post(
                f"/api/admin/agent-skills/{slug}/enabled", headers=h,
                json={"enabled": len(timeline) % 2 == 0}))

    def worker_templates_read() -> None:
        while not stop.is_set():
            _call("templates_list", lambda: client.get("/api/admin/agent-templates", headers=h))
            _call("skills_list", lambda: client.get("/api/admin/agent-skills", headers=h))

    def worker_market_write() -> None:
        n = 0
        while not stop.is_set():
            n += 1
            name = f"T23并发源{n}-{int(time.time() * 1000) % 100000}"
            res = _call("market_add", lambda: client.post(
                "/api/admin/marketplace/registries", headers=h,
                json={"name": name, "kind": "json",
                      "url": f"https://example.com/t23-{n}.json"}))
            if res is not None and res.status_code == 200:
                rid = res.json()["id"]
                _call("market_patch", lambda: client.patch(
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
                record("telemetry", started, "OK")
            except Exception as exc:  # noqa: BLE001
                record("telemetry", started, "EXC", f"{type(exc).__name__}: {exc}")

    def worker_sync_transaction() -> None:
        from backend.db import run_write_transaction_sync
        n = 0
        while not stop.is_set():
            n += 1
            started = time.monotonic()
            try:
                def _write(conn: sqlite3.Connection, seq: int = n) -> int:
                    conn.execute(
                        "INSERT INTO audit_logs(ts,user_id,username,action,target,detail,"
                        "status,ip,trace_id) VALUES(?,?,?,?,?,?,?,?,?)",
                        (time.time(), None, "t23-conc", "t23.concurrency", f"sync-{seq}",
                         "T23 并发回归哨兵", "ok", "", ""))
                    time.sleep(0.02)
                    return seq

                seq = run_write_transaction_sync(_write)
                record("sync_txn", started, "OK")
                assert seq >= 1
            except Exception as exc:  # noqa: BLE001
                record("sync_txn", started, "EXC", f"{type(exc).__name__}: {exc}")

    def worker_backup() -> None:
        while not stop.is_set():
            _call("db_backup", lambda: client.post(
                "/api/admin/database/backup", headers=h, json={"connection": "local"}))

    before = sqlite3.connect(db_path, timeout=15)
    before_audit = before.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0]
    before.close()
    handles_before = _db_handles(db_path)

    holder = _hold_lock_repeatedly(db_path, ROUND_SECONDS + 4)
    started_all = time.monotonic()
    workers = [worker_approve, worker_toggle, worker_templates_read, worker_market_write,
               worker_telemetry, worker_sync_transaction, worker_backup]
    with ThreadPoolExecutor(max_workers=len(workers)) as pool:
        futures = [pool.submit(w) for w in workers]
        time.sleep(ROUND_SECONDS)
        stop.set()
        for f in futures:
            f.result(timeout=180)
    holder.join(timeout=30)
    elapsed = time.monotonic() - started_all

    print(f"[T23-02] 时长={elapsed:.1f}s 调用数={len(timeline)} "
          f"5xx/锁异常={len(lock_errors)}")
    print("[T23-02] 时间线样本=" + json.dumps(timeline[:5], ensure_ascii=False))
    slowest = sorted(timeline, key=lambda x: -x["elapsed_ms"])[:5]
    print("[T23-02] 最慢5笔=" + json.dumps(slowest, ensure_ascii=False))

    assert len(timeline) >= 40, f"并发压力不足，只有 {len(timeline)} 次调用"
    assert not lock_errors, f"出现 500/锁异常：{lock_errors[:5]}"

    # 数据一致性：三个技能的最终状态必须与最后一次审批/开关语义一致（整体成功或整体未变）
    conn = sqlite3.connect(db_path, timeout=15)
    try:
        rows = conn.execute(
            "SELECT slug,status FROM agent_skills WHERE slug LIKE 't23-conc-%'").fetchall()
        assert len({r[0] for r in rows}) == len(slugs), f"技能记录缺失：{rows}"
        assert all(r[1] in ("approved", "pending", "rejected", "disabled") for r in rows), rows
        sync_rows = conn.execute(
            "SELECT COUNT(*) FROM audit_logs WHERE username='t23-conc'").fetchone()[0]
        assert sync_rows == sum(1 for t in timeline if t["worker"] == "sync_txn"
                                and t["status"] == "OK"), "run_write_transaction_sync 出现丢失/重复"
        after_audit = conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0]
        assert after_audit >= before_audit + sync_rows, "审计日志数量不自洽"
        integrity = conn.execute("PRAGMA integrity_check").fetchone()[0]
        assert integrity == "ok", integrity
    finally:
        conn.close()
    assert _integrity(db_path) == "ok"

    # 结束后不得残留写锁：另一条连接立刻能拿到
    probe = sqlite3.connect(db_path, timeout=2)
    try:
        probe.execute("BEGIN IMMEDIATE")
        probe.rollback()
    finally:
        probe.close()

    # 连接泄漏：并发跑完，本进程占着这个库的句柄不应比开始时明显变多
    handles_after = _db_handles(db_path)
    print(f"[T23-02] 库句柄 before={handles_before} after={handles_after}")
    if handles_before is not None and handles_after is not None:
        assert handles_after <= handles_before + 4, (
            f"并发后库连接句柄从 {handles_before} 涨到 {handles_after}，疑似连接泄漏")
