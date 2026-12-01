"""预设助手：只加提示词，不换模型。"""
from __future__ import annotations

from pathlib import Path

from backend.routers import chat
from backend.services import presets

ROOT = Path(__file__).resolve().parent.parent


def test_presets_public_list():
    items = presets.list_public()
    assert len(items) >= 4
    assert {"slug", "name", "note"} == set(items[0])
    # 前端只拿得到用途，不返回提示词全文
    assert "prompt" not in items[0]
    slugs = {p["slug"] for p in items}
    assert {"code", "doc", "vision", "read", "study"} <= slugs


def test_preset_prompt_and_unknown_slug():
    assert presets.prompt_for("code")
    assert presets.get("code")["prompt"].endswith("。")
    assert presets.get("nope") is None
    assert presets.prompt_for("nope") == ""


def test_chat_body_accepts_preset():
    body = chat.ChatBody(message="你好", preset="code")
    assert body.preset == "code"
    assert chat.ChatBody(message="你好").preset is None


def test_chat_applies_preset_prompt_without_touching_model(monkeypatch):
    """预设只往系统提示里补一段，model 字段原样保留。"""
    captured: dict = {}

    async def fake_build(user, body, cfg, **kw):
        captured["model"] = body.model
        return [], 0, {}

    src = (ROOT / "backend/routers/chat.py").read_text("utf-8")
    assert "preset_row = presets.get(body.preset)" in src
    assert 'meta["preset"]' in src
    # 不允许在预设分支里改 body.model
    preset_block = src.split("preset_row = presets.get(body.preset)")[1].split("msgs: list[dict]")[0]
    assert "body.model =" not in preset_block


def test_frontend_wires_preset():
    models = (ROOT / "frontend/models.js").read_text("utf-8")
    assert "/api/chat/presets" in models
    assert "function setPreset" in models
    assert 'preset:' in models
    events = (ROOT / "frontend/events.js").read_text("utf-8")
    assert 'raw.startsWith("preset:")' in events
    gen = (ROOT / "frontend/generation.js").read_text("utf-8")
    assert "preset: (S.prefs && S.prefs.preset)" in gen
    assert 'v.startsWith("preset:") ? ""' in gen
