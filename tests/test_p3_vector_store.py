"""P3-2 外部向量库适配层骨架：接口、默认 SQLite 实现、预留适配器与注册表。"""
from __future__ import annotations

import asyncio

from tests.conftest import auth


# ---------------------------------------------------------------- 注册表与回落
def test_list_stores_default():
    from backend.services import vector_store

    listed = vector_store.list_stores({})
    assert listed["current"] == "sqlite"
    keys = {x["key"] for x in listed["items"]}
    assert keys == {"sqlite", "qdrant", "chroma"}
    sqlite = next(x for x in listed["items"] if x["key"] == "sqlite")
    assert sqlite["available"] and sqlite["configured"] and sqlite["current"]
    for key in ("qdrant", "chroma"):
        stub = next(x for x in listed["items"] if x["key"] == key)
        assert stub["available"] is False
        assert stub["configured"] is False
        assert "预留" in stub["detail"]


def test_unknown_store_key_falls_back_to_sqlite():
    from backend.services import vector_store

    store = vector_store.get_store("does-not-exist", {})
    assert isinstance(store, vector_store.SqliteFtsStore)


def test_external_stub_methods_raise_not_implemented():
    from backend.services import vector_store

    q = vector_store.get_store("qdrant", {"kb_qdrant_url": "http://127.0.0.1:6333"})
    assert isinstance(q, vector_store.QdrantStore)
    import pytest

    with pytest.raises(NotImplementedError):
        asyncio.run(q.upsert([{"title": "x", "text": "y"}]))
    with pytest.raises(NotImplementedError):
        asyncio.run(q.search("什么问题"))
    with pytest.raises(NotImplementedError):
        asyncio.run(q.delete(1))


def test_external_store_configured_flag_does_not_mean_available():
    from backend.services import vector_store

    listed = vector_store.list_stores({"kb_chroma_url": "http://127.0.0.1:8000"})
    chroma = next(x for x in listed["items"] if x["key"] == "chroma")
    assert chroma["configured"] is True
    assert chroma["available"] is False  # 骨架阶段：配了地址也不接、不探测


def test_register_custom_store():
    from backend.services import vector_store

    calls: dict[str, int] = {}

    class FakeStore(vector_store.VectorStore):
        key = "fake"
        label = "自定义"

        async def upsert(self, records):
            calls["upsert"] = len(records)

        async def search(self, query, top_k=3, **kwargs):
            calls["search"] = 1
            return [vector_store.VectorHit(doc_id=1, title="t", snippet="s", score=0.9)]

        async def delete(self, doc_id):
            calls["delete"] = doc_id

        def health(self):
            return {"available": True, "configured": True, "detail": "假适配器"}

    vector_store.register_store("fake", lambda cfg: FakeStore())
    try:
        listed = vector_store.list_stores({"kb_vector_store": "fake"})
        assert listed["current"] == "fake"
        fake = next(x for x in listed["items"] if x["key"] == "fake")
        assert fake["available"] is True and fake["current"]
        store = vector_store.get_store("fake", {})
        asyncio.run(store.upsert([{"title": "a", "text": "b"}]))
        hits = asyncio.run(store.search("x", top_k=2))
        assert calls == {"upsert": 1, "search": 1}
        assert hits[0].to_dict()["doc_id"] == 1
    finally:
        vector_store._BUILDERS.pop("fake", None)


def test_default_config_declares_sqlite_store():
    from backend.config import load_config

    cfg = load_config()
    assert cfg.get("kb_vector_store") == "sqlite"


# ---------------------------------------------------------------- 接口集成
def test_sqlite_store_search_delegates_to_kb_search(client):
    from backend.services import kb, vector_store

    doc = asyncio.run(kb.add_document(
        user_id=1, title="适配器骨架验收手册", source="test",
        text="退款流程在提交后三个工作日内到账，工作日指周一到周五。",
        scope="global", module="kb"))
    try:
        store = vector_store.SqliteFtsStore()
        hits = asyncio.run(store.search("退款多久到账", top_k=3, module="kb"))
        assert hits, "默认存储应该能命中刚入库的文档"
        assert hits[0].doc_id == doc["id"]
        d = hits[0].to_dict()
        assert "snippet" in d and "score" in d
    finally:
        asyncio.run(kb.delete_document(doc["id"]))


def test_sqlite_store_delete_delegates_to_kb(client):
    from backend.services import kb, vector_store

    doc = asyncio.run(kb.add_document(
        user_id=1, title="待删除的适配器文档", source="test",
        text="这篇文档入库后马上删除。", scope="global", module="kb"))
    store = vector_store.SqliteFtsStore()
    asyncio.run(store.delete(doc["id"]))
    assert asyncio.run(kb.get_document(doc["id"], "kb")) is None


# ---------------------------------------------------------------- 端点
def test_stores_endpoint(client, admin_token):
    r = client.get("/api/kb/stores", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["current"] == "sqlite"
    assert {x["key"] for x in d["items"]} == {"sqlite", "qdrant", "chroma"}


def test_tuning_response_includes_store(client, admin_token):
    r = client.get("/api/kb/tuning", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    d = r.json()
    assert "store" in d
    assert d["store"]["current"] == "sqlite"
    assert any(x["key"] == "sqlite" for x in d["store"]["items"])
