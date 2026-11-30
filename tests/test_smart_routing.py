"""轻量智能路由的选择规则与默认关闭行为。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from backend.config import DEFAULTS
from backend.services import smart_routing, routing


def _cand(model, category="text", local=False, kind=None, provider="local", pid=None,
          base="http://127.0.0.1:1/v1", label=""):
    return smart_routing._candidate(
        provider=provider, provider_id=pid, base=base, key="",
        model=model, source="本地" if local else "云端", kind=kind or ("local" if local else "provider"),
        label=label, category=category, local=local,
    )


def test_smart_routing_defaults_off():
    assert DEFAULTS["smart_routing_enabled"] is False


def test_vision_alias_is_detected_for_glm_4v():
    tags = smart_routing.model_tags("glm-4.6v-flash")
    assert tags["vision"] is True
    assert "视觉" in smart_routing.tag_labels(tags)


def test_classify_code_long_vision_and_simple():
    assert smart_routing.classify("帮我写一个 Python 脚本")["intent"] == "code"
    long_text = "这是一段很长的材料。" * 900
    assert smart_routing.classify(long_text)["intent"] == "long"
    assert smart_routing.classify("看一下这张图", has_image=True)["intent"] == "vision"
    assert smart_routing.classify("你好")["intent"] == "simple"
    assert smart_routing.classify("请分析这个方案的风险和原因")["intent"] == "reason"


def test_pick_vision_only_uses_vision_model():
    pool = [_cand("qwen2.5:0.5b", local=True), _cand("glm-4.6v-flash", category="vision")]
    info = smart_routing.classify("看一下这张图", has_image=True)
    primary, backups = smart_routing.pick(pool, info)
    assert primary["model"] == "glm-4.6v-flash"
    assert backups == []


def test_pick_simple_prefers_small_local_model():
    pool = [
        _cand("phi4-mini:latest", local=True, label="Phi-4-mini"),
        _cand("qwen2.5:0.5b", local=True),
        _cand("glm-4.7-flash", provider="zhipu", pid=3, base="https://example.com/v1"),
    ]
    primary, backups = smart_routing.pick(pool, smart_routing.classify("你好"))
    assert primary["model"] == "qwen2.5:0.5b"
    assert any((b["tags"] or {}).get("local") is False for b in backups)


def test_pick_code_prefers_code_tag():
    pool = [
        _cand("qwen25-coder-7b", category="code", local=True),
        _cand("glm-4.7-flash", provider="zhipu", pid=3, base="https://example.com/v1"),
    ]
    primary, _ = smart_routing.pick(pool, smart_routing.classify("帮我写一个 Python 脚本"))
    assert primary["model"] == "qwen25-coder-7b"


def test_pick_long_requires_enough_context():
    pool = [
        _cand("short-model", local=True, label="short-8b"),
        _cand("glm-4.7-flash", provider="zhipu", pid=3, base="https://example.com/v1"),
    ]
    info = smart_routing.classify("长文总结：" + "材料。" * 8000)
    primary, _ = smart_routing.pick(pool, info)
    # glm-4.x 名称推断为 128K；short-8b 只有 8K，不应被选中
    assert primary["model"] == "glm-4.7-flash"


def test_route_respects_master_switch(monkeypatch, client):
    async def fake_route(*args, **kwargs):
        return {"strategy": "smart", "model": "fake", "base": "http://x", "key": "",
                "fallback": [], "price_in": 0, "price_out": 0, "provider": "mock"}

    monkeypatch.setattr(smart_routing, "route", fake_route)
    body = SimpleNamespace(model="", message="你好", vision=False, attachments=[])
    off = asyncio.run(routing.resolve(body, {"smart_routing_enabled": False,
                                             "model": "local", "local_enabled": True}))
    assert off["strategy"] != "smart"
    on = asyncio.run(routing.resolve(body, {"smart_routing_enabled": True,
                                            "model": "local", "local_enabled": True}))
    assert on["strategy"] == "smart"


def test_console_page_has_smart_switch():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    html = (root / "backend/console/index.html").read_text(encoding="utf-8")
    js = (root / "backend/console/panels/observe.js").read_text(encoding="utf-8")
    data = (root / "backend/console/panels/data.js").read_text(encoding="utf-8")
    assert 'id="pane-smart"' in html
    assert 'id="smartEnabled"' in html
    assert "loadSmartRoute" in js and "setSmartRouting" in data
