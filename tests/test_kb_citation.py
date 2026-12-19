"""引用定位 + 混合检索：检索结果要带块号，原文段落要能单独取出来看。"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

from tests.conftest import run_danger,  auth


def _make_user(client, admin_token, name):
    r = client.post("/api/users", headers=auth(admin_token), json={
        "username": name, "password": "Pytest-pass-2026", "role": "user",
    })
    assert r.status_code == 200, r.text
    r = client.post("/api/auth/login", json={"username": name, "password": "Pytest-pass-2026"})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def _para(prefix: str, body: str, times: int = 3) -> str:
    return prefix + body * times


LONG_DOC = "\n\n".join([
    _para("第一段：", "报销流程总体说明，员工在系统里提交申请，由直属主管审批，再由财务复核。"),
    _para("第二段：", "差旅报销需要附上发票原件，发票抬头必须是公司全称，税号要与合同一致。"),
    _para("第三段：", "退款审核通过后一般三到五个工作日到账，超过七天请联系客服核查流水。"),
    _para("第四段：", "所有单据请保留电子扫描件，按月归档到共享盘对应目录，方便稽核复查。"),
    _para("第五段：", "如遇系统故障无法提交，可先线下登记再由行政代为录入，登记表需主管签字。"),
])


def test_search_returns_chunk_locator(client, admin_token):
    h = auth(admin_token)
    r = client.post("/api/kb/text", headers=h,
                    data={"title": "报销与退款总览", "content": LONG_DOC})
    assert r.status_code == 200, r.text
    doc = r.json()
    assert doc["chunks"] >= 2

    items = client.get("/api/kb/search", headers=h,
                       params={"q": "退款几天到账"}).json()["items"]
    assert items, "检索不应为空"
    top = items[0]
    assert top["doc_id"] == doc["id"]
    assert top["chunk_id"], "结果必须带块号，前端才能点开原文"
    assert top["chunk_index"] >= 1
    assert top["chunk_total"] >= 2
    assert top["chunk_index"] <= top["chunk_total"]
    assert isinstance(top["terms"], list) and top["terms"]
    assert len(top["snippet"]) <= 220
    assert "到账" in top["snippet"]

    old = client.delete(f"/api/kb/{doc['id']}", headers=h)
    assert old.status_code == 409 and old.json()["code"] == "danger_confirmation_required"
    assert run_danger(client, h, "admin.kb.delete", str(doc["id"])).status_code == 200


def test_chunk_view_neighbours_and_scope(client, admin_token):
    suffix = str(int(time.time()))[-6:]
    tok_a = _make_user(client, admin_token, f"citea{suffix}")
    tok_b = _make_user(client, admin_token, f"citeb{suffix}")
    ha, hb = auth(tok_a), auth(tok_b)

    r = client.post("/api/my/kb/text", headers=ha,
                    data={"title": "我的报销手册", "content": LONG_DOC})
    assert r.status_code == 200, r.text
    doc_id = r.json()["id"]
    # 通过检索拿到块号，再验证原文弹层
    items = client.get("/api/my/kb/search", headers=ha,
                       params={"q": "报销 退款"}).json()["items"]
    chunk_id = next(x["chunk_id"] for x in items if x["doc_id"] == doc_id)

    r = client.get(f"/api/my/kb/chunk/{chunk_id}", headers=ha)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["doc_id"] == doc_id and data["title"] == "我的报销手册"
    assert data["index"] >= 1 and data["total"] >= 2 and data["index"] <= data["total"]
    assert data["content"]
    assert (data["prev_chunk_id"] is None) == (data["index"] == 1)
    assert (data["next_chunk_id"] is None) == (data["index"] == data["total"])
    if data["next_chunk_id"]:
        nxt = client.get(f"/api/my/kb/chunk/{data['next_chunk_id']}", headers=ha).json()
        assert nxt["index"] == data["index"] + 1
        assert nxt["prev_chunk_id"] == chunk_id

    # 别人的个人库不给看，管理员从管理面可以看
    assert client.get(f"/api/my/kb/chunk/{chunk_id}", headers=hb).status_code == 404
    r = client.get(f"/api/kb/chunk/{chunk_id}", headers=auth(admin_token))
    assert r.status_code == 200 and r.json()["scope"] == "personal"

    client.delete(f"/api/my/kb/{doc_id}", headers=ha)


def test_like_recall_is_fused_with_fts(monkeypatch):
    """以前 FTS 一旦有命中就直接 return，LIKE 找到的其它文档会整批丢掉。"""
    from backend.services import kb

    fts_row = {"chunk_id": 10, "doc_id": 1, "title": "退款流程说明",
               "content": "退款流程要走审批", "score": -1.0, "scope": "global",
               "user_id": None, "username": "", "folder": "", "tags": ""}
    like_row = {"chunk_id": 20, "doc_id": 2, "title": "售后条款",
                "content": "到账时间以银行处理为准", "scope": "global",
                "user_id": None, "username": "", "folder": "", "tags": ""}

    async def fake_fetch_all(sql, params):
        if "bm25(kb_fts)" in sql:
            return [fts_row]
        if "LIKE" in sql:
            return [like_row] if str(params[0]) == "%到账%" else []
        if "SELECT rowid FROM kb_fts" in sql:
            return [{"rowid": 10}, {"rowid": 11 }, {"rowid": 20}]
        return []

    monkeypatch.setattr(kb, "load_config", lambda: {"kb_vector_rerank": False})
    monkeypatch.setattr(kb, "fetch_all", fake_fetch_all)
    out = asyncio.run(kb.search("退款多久到账", top_k=2))
    assert {x["doc_id"] for x in out} == {1, 2}, "FTS 与 LIKE 的候选都要留下"
    for item in out:
        assert item["chunk_id"] in (10, 20)
        assert item["terms"] == ["退款", "多久", "到账"][:6] or "到账" in item["terms"]


def test_frontend_citation_wiring():
    root = Path(__file__).resolve().parents[1]
    messages = (root / "frontend" / "messages.js").read_text(encoding="utf-8")
    events = (root / "frontend" / "events.js").read_text(encoding="utf-8")
    css = (root / "frontend" / "app.css").read_text(encoding="utf-8")
    for needle in ("data-kb-cite", "data-kb-title", "openKbCitation",
                   "/api/my/kb/chunk/", "kbHighlight", "上一段", "下一段"):
        assert needle in messages, f"messages.js 缺少 {needle}"
    assert 'closest("[data-kb-cite]")' in events
    assert "closeKbCitation" in events
    assert ".kb-cite-card" in css and ".kb-cite-body pre mark" in css
