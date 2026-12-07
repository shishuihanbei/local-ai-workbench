"""在线模型搜索：GGUF 挑选、分类、本机适配与多源聚合的单元测试。"""
from __future__ import annotations

import asyncio

from backend.services import online_models

PROF = {
    "cpu": "Intel(R) Core(TM) i7-3770 CPU @ 3.40GHz", "cores": 8,
    "ram_total_gb": 32.0, "ram_free_gb": 20.4,
    "gpus": [{"name": "GeForce GTX 650", "vram_mb": 1024}],
}


# ---------------------------------------------------------------- 纯解析

def test_pick_gguf_prefers_single_file_q4km_and_skips_split():
    files = [
        {"path": "repo/q6_k.gguf", "size": 6254199200},
        {"path": "repo/q4km-00001-of-00002.gguf", "size": 100},
        {"path": "repo/Q4_K_M.gguf", "size": 4683073952},
    ]
    name, size = online_models.pick_gguf(files)
    assert name.endswith("Q4_K_M.gguf")
    assert size == 4683073952


def test_pick_gguf_returns_empty_when_only_split_or_missing():
    assert online_models.pick_gguf([{"path": "a-00001-of-00002.gguf", "size": 1}]) == ("", 0)
    assert online_models.pick_gguf([]) == ("", 0)


def test_classify_category_recognizes_main_tasks():
    assert online_models.classify_category([], ["coder"], "qwen2.5-coder") == "code"
    assert online_models.classify_category(["image-text-to-text"], [], "vl-model") == "vision"
    assert online_models.classify_category([], ["whisper"], "speech-model") == "audio"
    assert online_models.classify_category(["text-to-image"], [], "flux-model") == "image"
    assert online_models.classify_category(["text-to-video"], [], "wan-video") == "video"
    assert online_models.classify_category([], ["bge-reranker"], "rerank-model") == "rerank"
    assert online_models.classify_category([], ["bge"], "embed-model") == "embedding"
    assert online_models.classify_category([], [], "plain-chat") == "text"


# ---------------------------------------------------------------- 适配评估

def test_assess_flags_local_text_model_downloadable():
    item = {"source": "modelscope", "repo": "owner/chat", "label": "Chat", "category": "text",
            "filename": "Q4_K_M.gguf", "size_bytes": 4_683_073_952, "gated": False}
    out = online_models.assess(item, PROF, 8192, True)
    assert out["downloadable"] is True
    assert out["pros"] and out["cons"]
    assert out["advice"]["level"] in {"good", "ok", "warn", "bad", "unknown"}


def test_assess_blocks_gated_missing_file_and_non_local_category():
    base = {"repo": "owner/x", "label": "X", "category": "text", "size_bytes": 4_000_000_000}

    gated = online_models.assess({**base, "filename": "a.gguf", "gated": True}, PROF, 8192)
    assert gated["downloadable"] is False

    no_file = online_models.assess({**base, "filename": "", "gated": False}, PROF, 8192)
    assert no_file["downloadable"] is False

    vision = online_models.assess({**base, "filename": "a.gguf", "category": "vision"}, PROF, 8192)
    assert vision["downloadable"] is False
    assert "独立引擎" in vision["reason"]


# ---------------------------------------------------------------- 多源聚合

class _Resp:
    def __init__(self, payload): self._p = payload
    def raise_for_status(self): pass
    def json(self): return self._p


class _FakeClient:
    def __init__(self, routes): self.routes = routes
    async def get(self, url, params=None, timeout=None, headers=None):
        for key, payload in self.routes:
            if key in url:
                return _Resp(payload)
        return _Resp({})
    async def __aenter__(self): return self
    async def __aexit__(self, *args): return False


def _routes():
    return [
        ("openapi/v1/models", {"data": {"models": [
            {"id": "owner/qwen25-gguf", "display_name": "Qwen2.5 7B", "description": "chat",
             "downloads": 1234, "likes": 5, "license": "MIT",
             "tasks": ["text-generation"], "tags": ["gguf"]},
        ]}}),
        ("modelscope.cn/api/v1/models/owner/qwen25-gguf/repo/files", {"Code": 200, "Data": {"Files": [
            {"Path": "Q4_K_M.gguf", "Size": 4_683_073_952, "Type": "blob"},
            {"Path": "part-00001-of-00002.gguf", "Size": 100, "Type": "blob"},
        ]}}),
        ("/api/models", [{"id": "owner/another-gguf", "tags": ["gguf"], "downloads": 9}]),
        ("another-gguf/tree/main", [{"path": "model-Q4_K_M.gguf", "size": 3_000_000_000, "type": "blob"}]),
    ]


def test_search_aggregates_ms_and_hf_and_attaches_fit():
    res = asyncio.run(online_models.search(
        "qwen", ["modelscope", "huggingface"], 12, PROF, 8192, True,
        "https://hf-mirror.com", client_factory=lambda: _FakeClient(_routes())))
    repos = {it["repo"] for it in res["items"]}
    assert repos == {"owner/qwen25-gguf", "owner/another-gguf"}
    for it in res["items"]:
        assert it["filename"].endswith(".gguf")
        assert it["pros"] and it["cons"]
        assert "advice" in it
    ms = next(it for it in res["items"] if it["source"] == "modelscope")
    assert ms["size_bytes"] == 4_683_073_952


def test_search_empty_query_returns_empty():
    res = asyncio.run(online_models.search(
        "", ["modelscope"], 12, PROF, 8192, True, "https://hf-mirror.com",
        client_factory=lambda: _FakeClient(_routes())))
    assert res["items"] == []
