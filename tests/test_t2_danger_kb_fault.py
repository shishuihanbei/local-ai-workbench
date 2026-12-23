"""知识库重切块故障注入：分块失败 / 写入失败 / 执行期间版本变化 / 重复执行。"""
from __future__ import annotations

import asyncio
import uuid
from contextlib import asynccontextmanager

import pytest

from backend import db as dbmod


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


def _admin_row():
    return asyncio.run(dbmod.fetch_one("SELECT * FROM users WHERE username='admin'"))


def _seed():
    from backend.services import kb
    row = _admin_row()
    suffix = uuid.uuid4().hex[:6]
    a = asyncio.run(kb.add_document(int(row["id"]), "fault-a-" + suffix, "t",
                                   "甲乙丙丁" * 30, scope="global", module="kb"))
    b = asyncio.run(kb.add_document(int(row["id"]), "fault-b-" + suffix, "t",
                                   "戊己庚辛" * 30, scope="global", module="kb"))
    return a, b


def _chunks():
    rows = asyncio.run(dbmod.fetch_all("SELECT doc_id,title,content FROM kb_fts ORDER BY rowid"))
    return [(int(r["doc_id"]), r["title"], r["content"]) for r in rows]


def _preview_and_execute(client, h):
    pv = client.post("/api/danger/preview", headers=h, json={
        "operation": "admin.kb.rechunk", "target_id": "all", "payload": {}})
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_phrase"] == "重新切块"
    r = client.post("/api/danger/execute", headers=h, json={
        "preview_id": p["preview_id"], "idempotency_key": "idem-" + uuid.uuid4().hex,
        "confirm_text": p["confirm_phrase"]})
    return p, r


def test_kb_rechunk_split_failure_keeps_old_chunks(client, admin_token, monkeypatch):
    h = auth(admin_token)
    _seed()
    before = _chunks()
    from backend.services import kb
    real_split = kb.split_text
    calls = {"n": 0}

    def flaky(text, size):
        calls["n"] += 1
        if calls["n"] >= 2:
            raise RuntimeError("inject split failure")
        return real_split(text, size)

    monkeypatch.setattr(kb, "split_text", flaky)
    p, r = _preview_and_execute(client, h)
    assert r.status_code >= 400
    assert _chunks() == before
    # 失败不产生成功审计；重试恢复原函数后可正常完成
    logs = client.get("/api/admin/audit", headers=h, params={"action": "kb.rechunk"}).json()
    assert not any("篇" in str(row.get("target") or "") and "inject" in str(row.get("detail") or "")
                   for row in logs["items"])
    monkeypatch.setattr(kb, "split_text", real_split)
    _, ok = _preview_and_execute(client, h)
    assert ok.status_code == 200, ok.text
    after = _chunks()
    assert len(after) >= len(before)
    # 保留原正文语义：所有文档仍有分块，未丢失文档
    assert {x[0] for x in before} == {x[0] for x in after}


def test_kb_rechunk_write_failure_rolls_back_transaction(client, admin_token, monkeypatch):
    h = auth(admin_token)
    _seed()
    before = _chunks()
    from backend.services import danger, kb
    real_wt = danger.write_transaction

    class _FailConn:
        def __init__(self, conn):
            self._conn = conn

        def __getattr__(self, name):
            return getattr(self._conn, name)

        async def executemany(self, *args, **kwargs):
            raise RuntimeError("inject fts write failure")

    @asynccontextmanager
    async def flaky_wt():
        async with real_wt() as conn:
            yield _FailConn(conn)

    monkeypatch.setattr(danger, "write_transaction", flaky_wt)
    _, r = _preview_and_execute(client, h)
    assert r.status_code >= 400
    assert _chunks() == before, "写入失败后旧分块应完整回滚"
    # 事务回滚后连接可用，重试成功
    monkeypatch.setattr(danger, "write_transaction", real_wt)
    _, ok = _preview_and_execute(client, h)
    assert ok.status_code == 200, ok.text
    assert {x[0] for x in before} <= {x[0] for x in _chunks()}


def test_kb_rechunk_execute_rejects_version_drift(client, admin_token, monkeypatch):
    from backend.services import danger, kb
    h = auth(admin_token)
    _seed()
    user = _admin_row()
    with pytest.raises(Exception) as ei:
        asyncio.run(danger._execute_admin_kb_rechunk(
            user, "all", {}, {"object_version": "stale-signature"}, {}))
    assert getattr(ei.value, "status_code", None) == 409
    assert getattr(ei.value, "code", "") == "danger_version_conflict"


def test_kb_rechunk_confirm_phrase_and_repeat(client, admin_token):
    h = auth(admin_token)
    _seed()
    pv = client.post("/api/danger/preview", headers=h, json={
        "operation": "admin.kb.rechunk", "target_id": "all", "payload": {}})
    p = pv.json()
    bad = client.post("/api/danger/execute", headers=h, json={
        "preview_id": p["preview_id"], "idempotency_key": "idem-bad", "confirm_text": "重建"})
    assert bad.status_code == 400 and bad.json()["code"] == "danger_confirm_mismatch"
    key = "idem-" + uuid.uuid4().hex
    ok = client.post("/api/danger/execute", headers=h, json={
        "preview_id": p["preview_id"], "idempotency_key": key, "confirm_text": p["confirm_phrase"]})
    assert ok.status_code == 200, ok.text
    replay = client.post("/api/danger/execute", headers=h, json={
        "preview_id": p["preview_id"], "idempotency_key": key, "confirm_text": p["confirm_phrase"]})
    assert replay.status_code == 200 and replay.json().get("replayed") is True
    # 再执行一次新的重切块仍成功
    _, again = _preview_and_execute(client, h)
    assert again.status_code == 200, again.text
    logs = client.get("/api/admin/audit", headers=h, params={"action": "kb.rechunk"}).json()
    assert any(int(x.get("id") or 0) > 0 for x in logs["items"])