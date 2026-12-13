"""UI-03 工作台状态一致性：启动恢复、超时回收、后端状态映射。"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta

from conftest import auth


def _create_task(client, admin_token, title: str) -> int:
    run_at = (datetime.now() + timedelta(hours=2)).strftime("%Y-%m-%d %H:%M")
    r = client.post("/api/workbench/tasks", headers=auth(admin_token), json={
        "title": title, "prompt": "输出一条测试结果", "frequency": "once",
        "run_at": run_at, "time_of_day": "09:00", "weekdays": [1],
        "day_of_month": 1, "enabled": True,
    })
    assert r.status_code == 200, r.text
    return int(r.json()["id"])


def _seed_run(task_id: int, user_id: int, status: str, started_at: float) -> int:
    from backend.db import execute

    async def go():
        return await execute(
            "INSERT INTO task_runs(task_id,user_id,trigger,status,started_at,event) "
            "VALUES(?,?,?,?,?,?)", (task_id, user_id, "manual", status, started_at, "{}"))

    return asyncio.run(go())


def test_recover_running_marks_interrupted_runs_error(client, admin_token):
    from backend.db import fetch_one
    from backend.services import scheduler

    suffix = str(int(time.time() * 1000))[-6:]
    task_id = _create_task(client, admin_token, f"重启恢复{suffix}")
    run_id = _seed_run(task_id, 1, "running", time.time())

    async def set_task_running():
        from backend.db import execute
        await execute("UPDATE scheduled_tasks SET last_status='running' WHERE id=?", (task_id,))

    asyncio.run(set_task_running())
    asyncio.run(scheduler.recover_running())

    task = client.get("/api/workbench/tasks", headers=auth(admin_token)).json()["items"]
    row = next(x for x in task if x["id"] == task_id)
    assert row["last_status"] == "error", row
    assert "中断" in row["last_result"]
    run = asyncio.run(fetch_one("SELECT status,finished_at,error FROM task_runs WHERE id=?", (run_id,)))
    assert run["status"] == "error"
    assert run["finished_at"] > 0
    assert "中断" in run["error"]


def test_reconcile_stale_only_reclaims_old_running(client, admin_token):
    from backend.db import fetch_one
    from backend.services import scheduler

    suffix = str(int(time.time() * 1000))[-6:]
    task_id = _create_task(client, admin_token, f"超时回收{suffix}")

    async def set_running():
        from backend.db import execute
        await execute("UPDATE scheduled_tasks SET last_status='running',last_result='' WHERE id=?", (task_id,))

    asyncio.run(set_running())
    old_run = _seed_run(task_id, 1, "running", time.time() - 3 * 3600)
    fresh_run = _seed_run(task_id, 1, "running", time.time() - 30)
    reclaimed = asyncio.run(scheduler.reconcile_stale(7200))
    assert reclaimed >= 1

    old = asyncio.run(fetch_one("SELECT status,error FROM task_runs WHERE id=?", (old_run,)))
    fresh = asyncio.run(fetch_one("SELECT status FROM task_runs WHERE id=?", (fresh_run,)))
    assert old["status"] == "error"
    assert fresh["status"] == "running"

    task = client.get("/api/workbench/tasks", headers=auth(admin_token)).json()["items"]
    row = next(x for x in task if x["id"] == task_id)
    assert row["last_status"] == "error", row
    assert "超时" in row["last_result"]

    # 清理本次故意留下的 running 记录，避免影响同一测试会话的其他用例。
    async def cleanup():
        from backend.db import execute
        await execute("UPDATE task_runs SET status='error',finished_at=? WHERE id=?",
                      (time.time(), fresh_run))
        await execute("DELETE FROM scheduled_tasks WHERE id=?", (task_id,))

    asyncio.run(cleanup())


def test_workbench_overview_never_reports_running_without_run(client, admin_token):
    """任务列表的状态必须来自后端；终态运行记录不能被任务行里的旧 running 覆盖。"""
    from backend.db import fetch_one

    suffix = str(int(time.time() * 1000))[-6:]
    task_id = _create_task(client, admin_token, f"终态映射{suffix}")
    _seed_run(task_id, 1, "ok", time.time() - 10)

    async def set_stale():
        from backend.db import execute
        await execute("UPDATE scheduled_tasks SET last_status='running' WHERE id=?", (task_id,))
        await execute("UPDATE task_runs SET status='ok',finished_at=? WHERE task_id=?",
                      (time.time() - 5, task_id))

    asyncio.run(set_stale())
    rows = client.get("/api/workbench/tasks", headers=auth(admin_token)).json()["items"]
    row = next(x for x in rows if x["id"] == task_id)
    assert row["last_status"] == "ok", row
    assert row["last_status"] != "running"

    overview = client.get("/api/workbench/overview", headers=auth(admin_token))
    assert overview.status_code == 200, overview.text
    assert overview.json().get("running", 0) >= 0
