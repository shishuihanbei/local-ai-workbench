"""T22-02：agent_templates / marketplace / skills 三处裸 sqlite3.connect 的锁等待定点验证。

T21 修的是 agent_skills._connect()（默认 5 秒锁超时，遇到备份/大事务就 500）。
本文件对另外三个仍用裸 connect 的模块做同样口径的确定性复现：
外部连接持 BEGIN IMMEDIATE 7 秒，模拟备份/大事务的短时写竞争。

判定口径：
- 写接口（扩展源新增、模板批准）必须在竞争下返回 200，而不是 500 database is locked；
- 只读路径（技能清单、自定义技能重载）在 WAL 下不该被写锁阻塞，若确实不受影响就保持原样，
  不做「为了统一风格」的机械改动。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time

import pytest

from backend.config import DB_PATH
from tests.conftest import auth

LOCK_SECONDS = 7.0


class WriteLock:
    """用独立连接持住 SQLite 写锁若干秒，进程内真实竞争，不用 mock。"""

    def __init__(self, seconds: float = LOCK_SECONDS) -> None:
        self.seconds = seconds
        self.holder: sqlite3.Connection | None = None
        self.thread: threading.Thread | None = None

    def __enter__(self) -> "WriteLock":
        self.holder = sqlite3.connect(str(DB_PATH), timeout=5, check_same_thread=False)
        self.holder.execute("BEGIN IMMEDIATE")
        holder = self.holder

        def _release() -> None:
            time.sleep(self.seconds)
            try:
                holder.rollback()
            except Exception:  # noqa: BLE001 - 释放阶段失败不应掩盖用例断言
                pass

        self.thread = threading.Thread(target=_release, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *exc_info) -> None:
        if self.thread is not None:
            self.thread.join(timeout=30)
        if self.holder is not None:
            try:
                self.holder.close()
            except Exception:  # noqa: BLE001
                pass


def _manifest(slug: str = "t22-lock-analyst") -> dict:
    return {
        "schema": "workbench.agent/v1",
        "slug": slug,
        "name": "锁等待测试助手",
        "description": "验证模板批准在写竞争下不会 500",
        "avatar": "🧪",
        "model": "",
        "system_prompt": "你是测试用助手，先给结论再给证据。",
        "skills": [],
        "tools": {"web": False, "kb": False},
        "greeting": "你好",
        "suggestions": [],
        "permissions": [],
        "version": "1.0.0",
        "license": "MIT",
    }


def test_marketplace_registry_add_survives_transient_write_lock(client, admin_token):
    h = auth(admin_token)
    with WriteLock() as lock:
        started = time.monotonic()
        res = client.post("/api/admin/marketplace/registries", headers=h,
                          json={"name": "T22锁等待源", "kind": "json",
                                "url": "https://example.com/t22-registry.json"})
        waited = time.monotonic() - started
    assert res.status_code == 200, res.text[:800]
    assert waited >= 1.0, f"没有等到锁就返回，说明用例没造出竞争：{waited}"
    rid = res.json()["id"]
    # 清理：删除走危险操作契约
    from tests.conftest import run_danger
    run_danger(client, h, "admin.market.registry.delete", rid)


def test_agent_template_approve_survives_transient_write_lock(client, admin_token, tmp_path):
    h = auth(admin_token)
    slug = "t22-lock-analyst"
    path = tmp_path / "t22-lock.json"
    path.write_text(json.dumps(_manifest(slug), ensure_ascii=False), encoding="utf-8")
    # 导入本身是危险操作，走轻量确认契约（真实路径）
    from tests.conftest import run_danger
    run_danger(client, h, "admin.agent_template.import", "overwrite",
               {"source": str(path), "overwrite": True})

    with WriteLock():
        started = time.monotonic()
        res = client.post(f"/api/admin/agent-templates/{slug}/approve", headers=h, json={})
        waited = time.monotonic() - started
    assert res.status_code == 200, res.text[:800]
    assert res.json()["status"] == "approved"
    assert waited >= 1.0, f"没有等到锁就返回，说明用例没造出竞争：{waited}"

    run_danger(client, h, "admin.agent_template.delete", slug)


def test_skills_list_read_not_blocked_by_write_lock(client, admin_token):
    """只读清单在 WAL 下不该被写锁挡住：若这里超时就说明读路径也有缺陷。"""
    h = auth(admin_token)
    with WriteLock():
        started = time.monotonic()
        res = client.get("/api/chat/skills", headers=h)
        waited = time.monotonic() - started
    assert res.status_code == 200, res.text[:800]
    assert waited < LOCK_SECONDS / 2, f"只读技能清单被写锁拖住了 {waited:.1f}s"


def test_skills_reload_custom_read_not_blocked_by_write_lock():
    """skills._custom_from_db() 是裸连接，但只读；写锁在多长时间内都不该影响它。"""
    from backend.services import skills

    with WriteLock():
        started = time.monotonic()
        skills.reload_custom()
        waited = time.monotonic() - started
    assert waited < LOCK_SECONDS / 2, f"自定义技能重载被写锁拖住了 {waited:.1f}s"
