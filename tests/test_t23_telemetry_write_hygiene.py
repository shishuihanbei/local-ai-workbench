"""T23-01：``telemetry._persist_bucket`` 在写锁被占时的失败路径卫生。

T23 事务配对探针给出的证据（``trace-full-r1.jsonl``）：

- ``telemetry.py:_persist_bucket@473`` 一笔事务 ``hold_ms=3341.6``、
  ``slow_stmts_s=[3.34]``、``result=close_with_open_txn``；
- 同一次运行的最长持有者是测试夹具显式 ``BEGIN IMMEDIATE`` 的 17 秒。

也就是说：旧代码在写锁被占时先拿到连接，第二条语句等满 3 秒超时抛错，
异常被 ``except Exception: pass`` 吞掉，连接带着未提交事务被关闭（隐式回滚），
既没有显式 ``rollback``，也没有任何日志痕迹。

本文件用真实 SQLite 文件 + 独立连接持锁，确定性验证修复后的口径：
不抛异常、不丢主流程、失败必须显式回滚并留下一条不含业务内容的告警。
"""
from __future__ import annotations

import sqlite3
import threading
import time

import pytest

from backend.services import telemetry


def _bucket_now() -> int:
    """真实桶号是 epoch 秒；写死的小数字会被 8 天保留期清理掉。"""
    return int(time.time())


def _rollup_rows(db_path: str, level: str = "1m") -> list[tuple]:
    conn = sqlite3.connect(db_path, timeout=5)
    try:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='telemetry_rollup'").fetchone()
        if not exists:
            return []
        return conn.execute(
            "SELECT bucket,payload FROM telemetry_rollup WHERE level=?", (level,)).fetchall()
    finally:
        conn.close()


def _hold_write_lock(db_path: str, seconds: float) -> threading.Thread:
    holder = sqlite3.connect(db_path, timeout=5, check_same_thread=False)
    holder.execute("BEGIN IMMEDIATE")

    def _release() -> None:
        time.sleep(seconds)
        try:
            holder.rollback()
        finally:
            holder.close()

    thread = threading.Thread(target=_release, daemon=True)
    thread.start()
    return thread


@pytest.fixture()
def telemetry_db(tmp_path, monkeypatch):
    db_path = tmp_path / "telemetry-hygiene.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE IF NOT EXISTS anchor(id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()
    monkeypatch.setattr(telemetry, "_db_path", lambda: str(db_path))
    # 每个用例一个全新的库文件：建表缓存必须一起重置，否则会拿旧库的缓存去写新库
    monkeypatch.setattr(telemetry, "_rollup_ready", False)
    monkeypatch.setattr(telemetry, "_prune_at", 0.0)
    return str(db_path)


def test_persist_bucket_writes_when_uncontended(telemetry_db):
    bucket = _bucket_now()
    telemetry._persist_bucket("1m", {"bucket": bucket, "sums": {"latency": [10.0, 2, 8.0, 12.0]}})
    rows = _rollup_rows(telemetry_db)
    assert [r[0] for r in rows] == [bucket]
    assert "latency" in rows[0][1]


def test_persist_bucket_rolls_back_and_logs_when_lock_held(telemetry_db, caplog):
    """写锁被占超过 3 秒：不抛异常、不写半截数据、显式回滚并告警。"""
    thread = _hold_write_lock(telemetry_db, 4.0)
    time.sleep(0.2)
    started = time.monotonic()
    with caplog.at_level("WARNING", logger="backend.services.telemetry"):
        telemetry._persist_bucket(
            "1m", {"bucket": _bucket_now() + 10, "sums": {"latency": [11.0, 1, 11.0, 11.0]}})
    elapsed = time.monotonic() - started
    thread.join(timeout=15)

    # 至少等满了单次 3 秒写入超时，证明确实撞上了写锁
    assert elapsed >= 2.5, f"没有真正撞上写锁，用例没造出目标竞争：{elapsed:.1f}s"
    # 失败路径不得抛出、不得写入半截数据
    assert _rollup_rows(telemetry_db) == []
    # 必须留下痕迹：一条告警，且不含业务内容
    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert warnings, "写锁失败被静默吞掉，没有任何告警"
    text = "\n".join(r.getMessage() for r in warnings)
    assert "遥测落库失败已回滚" in text
    assert "OperationalError" in text
    assert "latency" not in text and "11.0" not in text

    # 失败后连接必须已释放：另一条连接能立刻拿到写锁
    probe = sqlite3.connect(telemetry_db, timeout=1)
    try:
        probe.execute("BEGIN IMMEDIATE")
        probe.rollback()
    finally:
        probe.close()

    # 锁释放后正常写入仍可用（失败不污染后续）
    later = _bucket_now() + 20
    telemetry._persist_bucket("1m", {"bucket": later, "sums": {"latency": [9.0, 1, 9.0, 9.0]}})
    assert [r[0] for r in _rollup_rows(telemetry_db)] == [later]


def test_persist_bucket_skips_5s_bucket_and_empty_sums(telemetry_db):
    telemetry._persist_bucket(
        "5s", {"bucket": _bucket_now() + 30, "sums": {"latency": [1.0, 1, 1.0, 1.0]}})
    telemetry._persist_bucket("1m", {"bucket": _bucket_now() + 40, "sums": {}})
    conn = sqlite3.connect(telemetry_db, timeout=5)
    try:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='telemetry_rollup'").fetchone()
    finally:
        conn.close()
    assert exists is None, "5s 桶/空桶不应触盘"
