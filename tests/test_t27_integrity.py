"""T27 数据完整性与可恢复性验证：混合写入后对账 + 备份可恢复 + 落盘可重读。

覆盖任务书第七阶段第 2 项：integrity_check、foreign_key_check、审计记录数、
telemetry 不静默丢失、logbus 事件数一致、备份可恢复、重开连接后数据仍正确。
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid

from backend.config import DB_PATH
from backend.services import telemetry


def _event(i: int) -> dict:
    return {
        "request": {"trace_id": f"t27-int-{i}-{uuid.uuid4().hex[:8]}", "user_id": None,
                    "conversation_id": None, "route_id": None, "provider": "t27-int",
                    "provider_id": None, "model": "t27-stub", "stream": False,
                    "status": "ok", "created_at": time.time()},
        "spans": [{"kind": "llm", "name": "t27", "start_ms": 0, "dur_ms": 1, "attrs": {}}],
    }


def _counts(path: str) -> dict:
    conn = sqlite3.connect(path, timeout=15)
    try:
        return {
            "audit_logs": conn.execute("SELECT COUNT(*) FROM audit_logs").fetchone()[0],
            "requests": conn.execute("SELECT COUNT(*) FROM requests").fetchone()[0],
            "telemetry": conn.execute("SELECT COUNT(*) FROM telemetry_rollup").fetchone()[0],
            "integrity": conn.execute("PRAGMA integrity_check").fetchone()[0],
            "foreign_key": conn.execute("PRAGMA foreign_key_check").fetchall(),
            "journal_mode": conn.execute("PRAGMA journal_mode").fetchone()[0],
        }
    finally:
        conn.close()


def test_counts_and_integrity_after_mixed_writes(client, admin_token, tmp_path):
    from tests.conftest import auth
    from backend import logbus

    db_path = str(DB_PATH)
    before = _counts(db_path)

    h = auth(admin_token)
    # 1) 业务路径写：导入 + 审批技能（agent_skills 表 + audit_logs + 权限状态）
    slug = "t27-int-skill"
    src = tmp_path / slug
    src.mkdir(parents=True, exist_ok=True)
    (src / "SKILL.md").write_text(
        f"---\nname: {slug}\ndescription: T27 完整性对账\n---\n正文\n", encoding="utf-8")
    res = client.post("/api/admin/agent-skills/import", headers=h, json={"path": str(src)})
    assert res.status_code == 200, res.text
    res = client.post(f"/api/admin/agent-skills/{slug}/approve", headers=h,
                      json={"granted": []})
    assert res.status_code == 200, res.text

    # 2) 遥测桶落库（用未来唯一桶号，避免同秒桶被 INSERT OR REPLACE 覆盖导致"计数不变"）
    bucket = int(time.time()) + 3600 + (uuid.uuid4().int % 100000)
    telemetry._persist_bucket("1m", {"bucket": bucket, "sums": {"latency": [1.0, 1, 1.0, 1.0]}})

    # 3) logbus 真实批量落库（8 条事件 → requests + spans）
    batch = [_event(i) for i in range(8)]
    client.portal.call(logbus._flush_batch, batch)

    after = _counts(db_path)

    assert after["integrity"] == "ok", after["integrity"]
    assert after["foreign_key"] == [], after["foreign_key"]
    assert after["audit_logs"] >= before["audit_logs"] + 2, (before["audit_logs"], after["audit_logs"])
    assert after["requests"] == before["requests"] + 8, (before["requests"], after["requests"])
    assert after["telemetry"] >= before["telemetry"] + 1, (before["telemetry"], after["telemetry"])

    # telemetry 载荷可解析且数值未被静默改写
    conn = sqlite3.connect(db_path, timeout=15)
    try:
        payload = conn.execute(
            "SELECT payload FROM telemetry_rollup WHERE level='1m' AND bucket=?",
            (bucket,)).fetchone()
    finally:
        conn.close()
    assert payload is not None
    data = json.loads(payload[0])
    assert data["latency"][0] == 1.0 and data["latency"][1] == 1

    # 落盘可重读：新开连接仍能读到同一条 request（等价于进程重启后的可见性）
    trace_id = batch[0]["request"]["trace_id"]
    conn = sqlite3.connect(db_path, timeout=15)
    try:
        hit = conn.execute("SELECT COUNT(*) FROM requests WHERE trace_id=?", (trace_id,)).fetchone()[0]
    finally:
        conn.close()
    assert hit == 1, hit


def test_backup_snapshot_is_restorable(client, admin_token):
    from tests.conftest import auth

    h = auth(admin_token)
    res = client.post("/api/admin/database/backup", headers=h, json={"connection": "local"})
    assert res.status_code == 200, res.text
    assert len(res.content) > 0

    db_path = str(DB_PATH)
    src = _counts(db_path)

    from backend.services import database_admin
    backup_path = database_admin.create_database_backup("local")
    try:
        snap = _counts(str(backup_path))
        assert snap["integrity"] == "ok", snap["integrity"]
        assert snap["foreign_key"] == [], snap["foreign_key"]
        # 备份里 audit_logs 至少包含生成备份前已经提交的那些审计记录（备份动作本身也写审计）
        assert snap["audit_logs"] >= src["audit_logs"], (snap["audit_logs"], src["audit_logs"])
        assert snap["requests"] == src["requests"], (snap["requests"], src["requests"])

        # 恢复演练：把快照当普通库打开并完整读一遍关键表
        conn = sqlite3.connect(str(backup_path), timeout=15)
        try:
            for table in ("requests", "spans", "audit_logs", "agent_skills"):
                conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
        finally:
            conn.close()
    finally:
        backup_path.unlink(missing_ok=True)
