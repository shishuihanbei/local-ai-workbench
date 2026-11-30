"""模型适配：小模型不接大任务。"""
from __future__ import annotations

import asyncio
from pathlib import Path

from backend.services import model_fit, platform_models

ROOT = Path(__file__).resolve().parent.parent


def test_picker_keeps_the_model_user_chose():
    """下拉不再因为「轻量」就偷偷把已保存的模型改选成别的。"""
    src = (ROOT / "frontend" / "models.js").read_text("utf-8")
    assert "currentObj.light" not in src


def test_params_and_light_model():
    assert model_fit.params_b("qwen2.5:0.5b") == 0.5
    assert model_fit.params_b("qwen3-8b") == 8.0
    assert model_fit.params_b("R1-1.5B") == 1.5
    assert model_fit.is_light("qwen2.5:0.5b") is True
    assert model_fit.is_light("qwen3-8b") is False
    assert model_fit.is_light("custom-large") is False


def test_needs_strong():
    assert model_fit.needs_strong("初中二次方程生成一个ppt，内容要全") is True
    assert model_fit.needs_strong("你好") is False
    assert model_fit.needs_strong("随便聊聊", "docx") is True


class _Body:
    def __init__(self, model: str, message: str):
        self.model = model
        self.message = message


def test_no_switch_unless_opted_in(monkeypatch):
    """默认不替用户改模型：就算选了 0.5B 做 PPT，也按用户的选择来。"""
    async def no_platforms(cfg):
        return []

    monkeypatch.setattr(platform_models, "reachable", no_platforms)
    assert asyncio.run(model_fit.maybe_escalate(
        _Body("qwen2.5:0.5b", "帮我生成一份初中二次方程 PPT，内容要全"),
        {"model": "qwen3-8b"}, "pptx")) is None
    # 只有一个模型可选时也一样不换
    assert asyncio.run(model_fit.maybe_escalate(
        _Body("qwen2.5:0.5b", "帮我写一份总结"), {"model": "qwen2.5:0.5b"}, "")) is None


def test_small_model_escalates_for_real_task(monkeypatch, client):
    async def no_platforms(cfg):
        return []

    async def no_pools(sql, params=None):
        return []

    monkeypatch.setattr(platform_models, "reachable", no_platforms)
    monkeypatch.setattr("backend.db.fetch_all", no_pools)
    cfg = {"model": "qwen3-8b", "model_fit_enabled": True}
    sw = asyncio.run(model_fit.maybe_escalate(
        _Body("qwen2.5:0.5b", "帮我生成一份初中二次方程 PPT，内容要全"), cfg, "pptx"))
    assert sw and sw["from"] == "qwen2.5:0.5b" and sw["to"] == "qwen3-8b"

    # 简单问候仍然允许用轻量模型，不强行切换
    assert asyncio.run(model_fit.maybe_escalate(
        _Body("qwen2.5:0.5b", "你好"), cfg, "")) is None
