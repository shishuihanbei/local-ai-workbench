"""0.10.11.0 P1 一批：RAG 切块/检索可视、模型元信息、供应商健康、控制台深色与命令面板。

- 3.3.1 切块：/api/kb/tuning 可读可存，切块字数夹在 160–1200，重建分块按新字数生效
- 3.3.2 检索可视：/api/kb/search-preview 返回命中块 + 耗时 + 参数快照
- 3.4 模型元信息：/api/models 每个模型带 spec.chips（参数/量化/上下文/模态）
- 3.4 供应商健康：/api/admin/providers/health 汇总启用数量、健康与失败数
- 3.5 控制台：深色变量集、主题按钮、Ctrl+K 命令面板都在静态资源里
"""
from __future__ import annotations

import asyncio
import time

from backend.db import execute, fetch_one
from backend.services import kb as kb_service
from tests.conftest import run_danger


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


def _uniq() -> str:
    return str(int(time.time() * 1000))[-7:]


# ---------------------------------------------------------------- 3.3.1 切块
def test_kb_tuning_exposes_pipeline_and_limits(client, admin_token):
    r = client.get("/api/kb/tuning", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    d = r.json()
    assert 160 <= d["chunk_size"] <= 1200
    assert d["chunk_min"] == 160 and d["chunk_max"] == 1200
    assert isinstance(d["pipeline"], list) and len(d["pipeline"]) >= 3
    assert "RRF" in " ".join(d["pipeline"])


def test_kb_tuning_clamps_and_persists(client, admin_token):
    old = client.get("/api/kb/tuning", headers=auth(admin_token)).json()["chunk_size"]
    try:
        r = client.post("/api/kb/tuning", headers=auth(admin_token), json={"chunk_size": 9000})
        assert r.status_code == 200, r.text
        assert r.json()["chunk_size"] == 1200        # 超出上限被夹住
        r = client.post("/api/kb/tuning", headers=auth(admin_token), json={"chunk_size": 10})
        assert r.json()["chunk_size"] == 160
        r = client.post("/api/kb/tuning", headers=auth(admin_token), json={"chunk_size": 360, "top_k": 5})
        assert r.json() == {"ok": True, "chunk_size": 360, "top_k": 5, "parent_context": True}
        assert client.get("/api/kb/tuning", headers=auth(admin_token)).json()["chunk_size"] == 360
    finally:
        client.post("/api/kb/tuning", headers=auth(admin_token), json={"chunk_size": old})


def test_kb_chunk_preview_counts_and_limits(client, admin_token):
    r = client.post("/api/kb/chunk-preview", headers=auth(admin_token), json={"text": "   "})
    assert r.status_code == 400
    text = "\n\n".join(["段落" + str(i) + "，" + "内容" * 60 for i in range(6)])
    r = client.post("/api/kb/chunk-preview", headers=auth(admin_token),
                    json={"text": text, "size": 200})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["size"] == 200 and d["total"] >= 2
    assert d["items"][0]["index"] == 1 and len(d["items"][0]["text"]) <= 600
    assert all(it["chars"] <= 200 for it in d["items"])


def test_kb_split_text_respects_size():
    text = "说明文字" * 250                      # 1000 字，中间没有空行
    small = kb_service.split_text(text, 200)
    big = kb_service.split_text(text, 1200 - 400)
    assert len(small) > len(big)
    assert all(len(c) <= 200 for c in small)


def test_kb_rechunk_requires_confirm_and_then_rebuilds(client, admin_token):
    title = "重建分块测试 " + _uniq()
    body = "\n\n".join(["小节" + str(i) + " " + "说明文字" * 40 for i in range(8)])
    r = client.post("/api/kb/text", headers=auth(admin_token),
                    data={"title": title, "content": body})
    assert r.status_code == 200, r.text
    doc_id = int(r.json()["id"])

    r = client.post("/api/kb/rechunk", headers=auth(admin_token), json={"confirm": False})
    assert r.status_code == 409
    assert r.json()["code"] == "danger_confirmation_required"

    client.post("/api/kb/tuning", headers=auth(admin_token), json={"chunk_size": 300})
    r = run_danger(client, auth(admin_token), "admin.kb.rechunk", "all", {"size": 300})
    assert r.status_code == 200, r.text
    body = r.json()
    data = body.get("result") if isinstance(body.get("result"), dict) else body
    assert data["size"] == 300

    async def _count() -> int:
        row = await fetch_one("SELECT COUNT(*) AS n FROM kb_fts WHERE doc_id=?", (doc_id,))
        return int(row["n"])

    n_300 = asyncio.run(_count())
    assert n_300 >= 1
    client.post("/api/kb/tuning", headers=auth(admin_token), json={"chunk_size": 900})
    assert client.post("/api/kb/rechunk", headers=auth(admin_token), json={"confirm": True}).status_code == 409
    r = run_danger(client, auth(admin_token), "admin.kb.rechunk", "all", {"size": 900})
    assert r.status_code == 200, r.text
    n_900 = asyncio.run(_count())
    assert n_900 <= n_300                     # 块更大，块数应更少
    asyncio.run(execute("DELETE FROM kb_docs WHERE id=?", (doc_id,)))


# ---------------------------------------------------------------- 3.3.2 检索可视
def test_kb_search_preview_returns_hits_and_latency(client, admin_token):
    r = client.post("/api/kb/search-preview", headers=auth(admin_token), json={"query": ""})
    assert r.status_code == 400
    r = client.post("/api/kb/search-preview", headers=auth(admin_token),
                    json={"query": "退款多久到账", "top_k": 4})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["top_k"] == 4 and d["elapsed_ms"] >= 0
    assert d["chunk_size"] >= 160
    assert len(d["items"]) <= 4
    if d["items"]:
        item = d["items"][0]
        for key in ("doc_id", "chunk_id", "title", "snippet", "match", "score"):
            assert key in item


# ---------------------------------------------------------------- 3.4 模型元信息
def test_model_spec_chips_cover_params_quant_and_modality():
    from backend.routers.models import _model_spec

    local = _model_spec({"params_b": 9, "filename": "DeepSeek-V4-Q4_K_M.gguf",
                         "engine": "llama.cpp", "total_bytes": 5_400_000_000}, 8192)
    assert "9B 参数" in local["chips"] and "Q4_K_M" in local["chips"]
    assert "8K 上下文" in local["chips"] and "纯文本" in local["chips"]
    vision = _model_spec({"filename": "phi-4-mini-Q5_K_S.gguf", "engine": "llama.cpp",
                          "category": "vision", "total_bytes": 3_200_000_000}, 8192)
    assert "Q5_K_S" in vision["chips"] and "支持图片输入" in vision["chips"]
    assert not any("Q5_K_S.gguf" in c for c in vision["chips"])
    cloud = _model_spec({"engine": "provider", "download_method": "api"}, 8192)
    assert "云端 API" in cloud["chips"] and "不占本机显存" in cloud["chips"]


def test_model_catalog_includes_spec(client, admin_token):
    r = client.get("/api/models", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert items
    assert all("spec" in m and isinstance(m["spec"].get("chips"), list) for m in items)


# ---------------------------------------------------------------- 3.4 供应商健康
def test_provider_health_summary(client, admin_token):
    r = client.get("/api/admin/providers/health", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    d = r.json()
    assert "items" in d and "summary" in d
    s = d["summary"]
    for key in ("total", "enabled", "ok", "fail", "avg_ms"):
        assert key in s
    assert s["enabled"] == s["ok"] + s["fail"]


# ---------------------------------------------------------------- 3.5 控制台
def test_console_shell_has_theme_and_palette():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "backend" / "console"
    css = (root / "console.css").read_text(encoding="utf-8")
    html = (root / "index.html").read_text(encoding="utf-8")
    shell = (root / "shell.js").read_text(encoding="utf-8")
    assert 'html[data-theme="dark"]' in css
    assert "--card-2" in css and "--topbar" in css
    assert 'id="themeBtn"' in html and 'id="cmdBackdrop"' in html
    assert "/console/shell.js" in html
    assert 'wb_console_theme' in html and 'wb_console_theme' in shell
    assert '"k"' in shell and "openCommandPalette" in shell


def test_console_rag_panel_is_wired():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "backend" / "console"
    html = (root / "index.html").read_text(encoding="utf-8")
    rag = (root / "panels" / "rag.js").read_text(encoding="utf-8")
    data = (root / "panels" / "data.js").read_text(encoding="utf-8")
    assert 'id="ragPreviewBtn"' in html and 'id="ragSearchBtn"' in html and 'id="ragRechunk"' in html
    assert "/api/kb/tuning" in rag and "/api/kb/search-preview" in rag and "admin.kb.rechunk" in rag
    assert "ragPreviewBtn" in data and "ragSearchBtn" in data and "ragRechunk" in data
