"""外部向量库适配层（P3 骨架，不改变现有检索行为）。

设计要点
--------
- 把「文档块写入 / 检索 / 删除」抽成 :class:`VectorStore` 接口；
- 默认实现 :class:`SqliteFtsStore` 仍然走现有 SQLite FTS5 + LIKE 混合检索，
  内部直接复用 :mod:`backend.services.kb`，行为与本批之前完全一致；
- Qdrant / Chroma 只预留注册位：没配连接时标记为不可用，不联网探测、
  不作为运行时依赖，也不会被自动选中。

后续接入某个外部向量库时：在对应适配器里实现 ``upsert/search/delete``，
并在 :func:`register_store` 登记即可；控制台与设置页通过 :func:`list_stores`
看到可用性，不需要再改检索主链路。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from ..config import load_config

DEFAULT_STORE = "sqlite"


@dataclass
class VectorHit:
    """一次检索命中的文档块，结构与前端现有知识库结果对齐。"""

    doc_id: int
    title: str
    snippet: str
    score: float
    chunk_id: int | None = None
    scope: str = "global"
    user_id: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "doc_id": self.doc_id,
            "chunk_id": self.chunk_id,
            "title": self.title,
            "snippet": self.snippet,
            "score": round(float(self.score or 0.0), 4),
            "scope": self.scope,
            "user_id": self.user_id,
            **self.metadata,
        }


class VectorStore:
    """向量/检索存储接口。具体实现不要在模块导入期发起网络连接。"""

    key: str = "base"
    label: str = "基础"
    description: str = ""

    async def upsert(self, records: list[dict[str, Any]]) -> None:
        """写入或更新一批文档块；record 至少含 title / text。"""
        raise NotImplementedError

    async def search(self, query: str, top_k: int = 3, *, user_id: int | None = None,
                     include_global: bool = True, include_personal: bool = False,
                     module: str = "kb") -> list[VectorHit]:
        """按关键词/语义检索，返回去重后的命中块。"""
        raise NotImplementedError

    async def delete(self, doc_id: int) -> None:
        """按文档 id 删除其全部块。"""
        raise NotImplementedError

    def health(self) -> dict[str, Any]:
        """同步给控制台展示：是否可用、是否已配置连接、说明文案。

        不在这里联网探测；外部适配器只有真正接入后才做连通性检查。
        """
        return {"available": False, "configured": False, "detail": "未实现"}


class SqliteFtsStore(VectorStore):
    """默认存储：现有 SQLite FTS5 + LIKE 混合检索（零外部依赖）。"""

    key = "sqlite"
    label = "本机 SQLite（默认）"
    description = "FTS5 全文索引 + LIKE 兜底 + 可选 embedding 重排，数据留在本机。"

    async def upsert(self, records: list[dict[str, Any]]) -> None:
        from . import kb

        for rec in records:
            await kb.add_document(
                user_id=int(rec.get("user_id") or 0),
                title=str(rec.get("title") or "未命名"),
                source=str(rec.get("source") or ""),
                text=str(rec.get("text") or ""),
                scope=str(rec.get("scope") or "global"),
                module=str(rec.get("module") or "kb"),
                folder=str(rec.get("folder") or ""),
                tags=str(rec.get("tags") or ""),
            )

    async def search(self, query: str, top_k: int = 3, *, user_id: int | None = None,
                     include_global: bool = True, include_personal: bool = False,
                     module: str = "kb") -> list[VectorHit]:
        from . import kb

        rows = await kb.search(
            query, top_k=top_k, user_id=user_id,
            include_global=include_global, include_personal=include_personal, module=module)
        hits: list[VectorHit] = []
        for row in rows or []:
            hits.append(VectorHit(
                doc_id=int(row.get("doc_id") or 0),
                chunk_id=row.get("chunk_id"),
                title=str(row.get("title") or "未命名"),
                snippet=str(row.get("snippet") or ""),
                score=float(row.get("score") or 0.0),
                scope=str(row.get("scope") or "global"),
                user_id=row.get("user_id"),
                metadata={k: row.get(k) for k in
                          ("username", "folder", "tags", "terms", "match")},
            ))
        return hits

    async def delete(self, doc_id: int) -> None:
        from . import kb

        await kb.delete_document(doc_id)

    def health(self) -> dict[str, Any]:
        return {"available": True, "configured": True,
                "detail": "本机 FTS5 检索，无需外部服务"}


class _ExternalStubStore(VectorStore):
    """外部向量库占位：接口留好，骨架阶段不连接、不安装依赖。"""

    env_key: str = ""
    hint: str = ""

    def __init__(self, cfg: dict[str, Any]):
        self.cfg = cfg or {}

    def health(self) -> dict[str, Any]:
        configured = bool(str(self.cfg.get(self.env_key) or "").strip())
        return {"available": False, "configured": configured,
                "detail": self.hint if configured else "预留适配器：配置连接地址后接入，当前不可用"}

    async def upsert(self, records: list[dict[str, Any]]) -> None:
        raise NotImplementedError(f"{self.label} 适配器尚未接入")

    async def search(self, query: str, top_k: int = 3, **kwargs: Any) -> list[VectorHit]:
        raise NotImplementedError(f"{self.label} 适配器尚未接入")

    async def delete(self, doc_id: int) -> None:
        raise NotImplementedError(f"{self.label} 适配器尚未接入")


class QdrantStore(_ExternalStubStore):
    key = "qdrant"
    label = "Qdrant"
    description = "预留：外接 Qdrant 向量库，适合后续规模化语义检索。"
    env_key = "kb_qdrant_url"
    hint = "已配置地址；Qdrant 适配器待接入（骨架阶段不联网）"


class ChromaStore(_ExternalStubStore):
    key = "chroma"
    label = "Chroma"
    description = "预留：外接 Chroma 向量库，轻量本地或服务端部署。"
    env_key = "kb_chroma_url"
    hint = "已配置地址；Chroma 适配器待接入（骨架阶段不联网）"


_BUILDERS: dict[str, Callable[[dict[str, Any]], VectorStore]] = {
    SqliteFtsStore.key: lambda cfg: SqliteFtsStore(),
    QdrantStore.key: lambda cfg: QdrantStore(cfg),
    ChromaStore.key: lambda cfg: ChromaStore(cfg),
}


def register_store(key: str, builder: Callable[[dict[str, Any]], VectorStore]) -> None:
    """给后续插件/自定义适配器登记一个存储实现。"""
    _BUILDERS[key] = builder


def known_keys() -> list[str]:
    return list(_BUILDERS)


def get_store(name: str | None = None, cfg: dict[str, Any] | None = None) -> VectorStore:
    """按配置取存储实例；未知 key 回落到默认 SQLite，保证检索不断。"""
    cfg = cfg if cfg is not None else load_config()
    key = str(name or cfg.get("kb_vector_store") or DEFAULT_STORE).strip()
    builder = _BUILDERS.get(key) or _BUILDERS[DEFAULT_STORE]
    return builder(cfg)


def list_stores(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """列出全部可选存储及其可用性，供控制台「知识库 → 检索存储」展示。"""
    cfg = cfg if cfg is not None else load_config()
    current = str(cfg.get("kb_vector_store") or DEFAULT_STORE).strip()
    if current not in _BUILDERS:
        current = DEFAULT_STORE
    items: list[dict[str, Any]] = []
    for key, builder in _BUILDERS.items():
        store = builder(cfg)
        h = store.health()
        items.append({
            "key": key,
            "label": store.label,
            "description": store.description,
            "available": bool(h.get("available")),
            "configured": bool(h.get("configured")),
            "detail": h.get("detail") or "",
            "current": key == current,
        })
    return {"current": current, "items": items}
