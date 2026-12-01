"""「自动 · 按任务」：只有用户显式选了这个选项，才允许按任务换模型。"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

from backend.routers import chat
from backend.services import model_fit

ROOT = Path(__file__).resolve().parent.parent
ADMIN = {"id": 1, "role": "admin"}


def test_wants_auto():
    assert model_fit.wants_auto("auto")
    assert model_fit.wants_auto("AUTO")
    assert model_fit.wants_auto("__auto__")
    assert not model_fit.wants_auto(None)
    assert not model_fit.wants_auto("")
    assert not model_fit.wants_auto("qwen2.5:0.5b")


def test_auto_keeps_default_on_light_task():
    """轻任务不折腾：沿用默认模型。"""
    pick = asyncio.run(model_fit.auto_target(
        {"model": "qwen2.5:0.5b"}, ADMIN, "你好", ""))
    assert pick and pick["model"] == "qwen2.5:0.5b"
    assert pick["task"] == "light"


def test_auto_picks_bigger_model_on_heavy_task(client):
    """重任务挑用户能用的、参数最大的那个。"""
    from backend.db import execute

    asyncio.run(execute(
        "INSERT OR IGNORE INTO cluster_pools(name,enabled,created_at) VALUES(?,1,?)",
        ("pytest-pool:9b", time.time())))
    try:
        pick = asyncio.run(model_fit.auto_target(
            {"model": "qwen2.5:0.5b"}, ADMIN, "帮我写一份 PPT 大纲，讲清楚三个要点", ""))
        assert pick and pick["model"] == "pytest-pool:9b"
        assert pick["task"] == "strong"
    finally:
        asyncio.run(execute("DELETE FROM cluster_pools WHERE name=?", ("pytest-pool:9b",)))


def test_chat_accepts_auto_model():
    body = chat.ChatBody(message="你好", model="auto")
    assert body.model == "auto"


def test_chat_stream_honours_auto_only_when_selected():
    """auto 只在用户显式选择时生效，且换模型的结果要回传给前端。"""
    src = (ROOT / "backend/application/chat_run.py").read_text("utf-8")
    assert "auto_mode = model_fit.wants_auto(body.model)" in src
    assert "await model_fit.auto_target(" in src
    assert "'auto':auto_info" in src
    assert '"auto": auto_info' in src
    # 智能体自带模型时不能反过来按任务改
    assert "auto_mode = False" in src


def test_frontend_auto_option_and_payload():
    models = (ROOT / "frontend/models.js").read_text("utf-8")
    assert 'const AUTO_MODEL = "auto"' in models
    assert "自动 · 按任务" in models
    assert "function autoPickModel" in models
    assert "function modelIsAuto" in models
    gen = (ROOT / "frontend/generation.js").read_text("utf-8")
    assert 'const autoMode = (S.prefs && S.prefs.model) === AUTO_MODEL;' in gen
    assert "autoPickModel(imageCount > 0)" in gen
    msgs = (ROOT / "frontend/messages.js").read_text("utf-8")
    assert "function renderAutoModel" in msgs
    conv = (ROOT / "frontend/conversations.js").read_text("utf-8")
    assert "auto: meta.auto || null" in conv
    # 自动模式不能被「上传图片自动切视觉模型」打断
    att = (ROOT / "frontend/attachments.js").read_text("utf-8")
    assert "modelIsAuto()" in att

