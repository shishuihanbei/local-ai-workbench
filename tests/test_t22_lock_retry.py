"""T22：审批短写在「写锁占用超过单次 15 秒等待」时仍要成功。

T22 全量回归（B 轮）里出现过一次偶发的 ``database is locked``：
``tests/test_agent_skills.py::test_dangerous_permissions_are_not_granted_by_default``
调用 ``POST /api/admin/agent-skills/danger-skill/approve`` 时 500。该用例单跑 5/5 通过、
整文件 3/3 通过，只在全量上下文失败，说明是并发写者持锁时间跨过了 15 秒单次等待，
不是审批逻辑错误。T22 在 ``agent_skills._write_with_retry`` 里做了分次重试，
本文件用真实 17 秒持锁（> 单次 15 秒 busy wait）确定性验证这个口径。
"""
from __future__ import annotations

import time

from tests.test_agent_skills import make_skill
from tests.test_t22_sqlite_lock_paths import WriteLock


def test_approve_survives_lock_longer_than_single_busy_wait(client, admin_token, tmp_path):
    from tests.conftest import auth

    h = auth(admin_token)
    src = make_skill(tmp_path, "t22-lock-retry",
                    extra_meta="allowed-tools:\n  - Bash\n  - WebFetch\n")
    imported = client.post("/api/admin/agent-skills/import", headers=h, json={"path": str(src)})
    assert imported.status_code == 200, imported.text

    # 17 秒超过单次 15 秒 busy_timeout：老实现必然在这里 500
    with WriteLock(17.0):
        started = time.monotonic()
        res = client.post("/api/admin/agent-skills/t22-lock-retry/approve", headers=h, json={})
        waited = time.monotonic() - started

    assert res.status_code == 200, res.text[:800]
    assert res.json()["status"] == "approved"
    assert waited >= 15.0, f"没有真正跨过单次 15 秒等待，用例没造出目标竞争：{waited:.1f}s"
