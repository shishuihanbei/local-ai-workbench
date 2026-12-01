"""预设助手：只加提示词 / 可选知识库，不换模型。"""
from __future__ import annotations

import asyncio
from pathlib import Path

from backend.routers import chat
from backend.services import presets

ROOT = Path(__file__).resolve().parent.parent


def test_presets_public_list(client):
    r = client.get("/api/chat/presets")
    assert r.status_code == 200
    items = r.json()["items"]
    assert len(items) >= 4
    assert {"slug", "name", "note", "min_b", "use_kb"} == set(items[0])
    # 提示词全文只在服务端，不下发到浏览器
    assert "prompt" not in items[0]
    slugs = {p["slug"] for p in items}
    assert {"code", "doc", "vision", "read", "study"} <= slugs


def test_preset_prompt_from_db(client):
    assert asyncio.run(presets.prompt_for("code"))
    assert asyncio.run(presets.get("nope")) is None
    assert asyncio.run(presets.prompt_for("nope")) == ""


def test_preset_can_be_edited_from_admin(client, admin_token):
    from tests.conftest import auth
    r = client.patch("/api/admin/presets/study", headers=auth(admin_token),
                     json={"note": "先给思路再给答案", "use_kb": True, "min_b": 7})
    assert r.status_code == 200, r.text
    row = next(p for p in client.get("/api/admin/presets", headers=auth(admin_token)).json()["items"]
               if p["slug"] == "study")
    assert row["note"] == "先给思路再给答案"
    assert row["use_kb"] is True
    # 改回去，避免影响其他用例
    client.patch("/api/admin/presets/study", headers=auth(admin_token),
                 json={"note": "一步一步讲清楚", "use_kb": False})


def test_chat_body_accepts_preset():
    body = chat.ChatBody(message="你好", preset="code")
    assert body.preset == "code"
    assert chat.ChatBody(message="你好").preset is None


def test_chat_applies_preset_without_touching_model():
    """预设只往系统提示里补一段，model 字段原样保留。"""
    src = (ROOT / "backend/application/chat_run.py").read_text("utf-8")
    assert "preset_row = await presets.get(body.preset)" in src
    assert 'meta["preset"]' in src
    preset_block = src.split("preset_row = await presets.get(body.preset)")[1].split("msgs: list[dict]")[0]
    assert "body.model =" not in preset_block


def test_frontend_keeps_assistant_separate_from_model():
    models = (ROOT / "frontend/models.js").read_text("utf-8")
    assert "/api/chat/presets" in models
    assert "function setPreset" in models
    assert "renderPresetOptions" in models
    # 模型下拉只放模型，不再混入 preset: 选项
    assert "preset:${" not in models
    events = (ROOT / "frontend/events.js").read_text("utf-8")
    assert 'setPreset(presetSelect.value || "")' in events
    gen = (ROOT / "frontend/generation.js").read_text("utf-8")
    assert "preset: (S.prefs && S.prefs.preset)" in gen
    assert 'v.startsWith("preset:") ? ""' in gen


def test_console_has_preset_page():
    html = (ROOT / "backend/console/index.html").read_text("utf-8")
    assert 'id="pane-presets"' in html
    assert 'data-tab="presets"' in html
    js = (ROOT / "backend/console/panels/presets.js").read_text("utf-8")
    assert "loadPresetsAdmin" in js
    assert "/api/admin/presets/" in js
    tabs = (ROOT / "backend/console/tabs.js").read_text("utf-8")
    assert "presets: [" in tabs
    assert "loadPresetsAdmin()" in tabs

