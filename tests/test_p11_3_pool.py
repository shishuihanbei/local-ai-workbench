"""0.11.3.0：视频 / 图片「服务池」——多条 API 并存、按复杂度自动调度、失败自动换下一条。"""
from __future__ import annotations

import asyncio

import pytest

from backend.services import image_gen, video_gen

VID_POOL = {
    "video_gen": {
        "mode": "auto",
        "services": [
            {"id": "svc-paid", "name": "云端", "provider": "ark", "enabled": True, "priority": 1,
             "base_url": "https://ark.example.com", "model": "seedance"},
            {"id": "svc-free", "name": "本地", "provider": "comfyui", "enabled": True, "priority": 2,
             "base_url": "http://127.0.0.1:8188"},
        ],
    },
}

IMG_POOL = {
    "image_gen": {
        "mode": "auto",
        "services": [
            {"id": "svc-paid", "name": "云端", "provider": "openai", "enabled": True, "priority": 1,
             "base_url": "http://127.0.0.1:3080"},
            {"id": "svc-free", "name": "本地", "provider": "sdwebui", "enabled": True, "priority": 2,
             "base_url": "http://127.0.0.1:7860"},
        ],
    },
}


# ---------------------------------------------------------------- 旧配置折叠

def test_legacy_flat_video_folds_into_one_service():
    cfg = {"video_gen": {"provider": "ark", "base_url": "https://ark", "model": "m",
                         "api_key": "sk-old"}}
    rows = video_gen.services(cfg)
    assert len(rows) == 1
    assert rows[0]["id"] == "svc-main"
    assert rows[0]["provider"] == "ark"
    assert rows[0]["api_key"] == "sk-old"
    assert rows[0]["enabled"] is True


def test_legacy_flat_image_folds_into_one_service():
    rows = image_gen.services({"image_gen": {"provider": "comfyui",
                                            "base_url": "http://127.0.0.1:8188"}})
    assert len(rows) == 1
    assert rows[0]["id"] == "svc-main"
    assert rows[0]["tier"] == "free"


def test_pool_public_masks_each_key():
    cfg = {"video_gen": {"services": [
        {"id": "a", "provider": "ark", "base_url": "https://ark", "api_key": "sk-aaaaaaaa"},
        {"id": "b", "provider": "comfyui", "base_url": "http://127.0.0.1:8188"},
    ]}}
    out = video_gen.public(cfg)
    assert [s["id"] for s in out["services"]] == ["a", "b"]
    first = out["services"][0]
    assert "api_key" not in first
    assert first["api_key_set"] is True and first["api_key_tail"] == "aaaa"
    assert out["services"][1]["api_key_set"] is False


# ---------------------------------------------------------------- 复杂度 + 路由

def test_complexity_video_rules():
    assert video_gen.complexity("一只猫在草地上走", seconds=4, size="640x360") == "simple"
    long_text = "镜头从远处推进到特写，主角在黄昏的街道上奔跑，背景有霓虹灯和雨滴，慢动作，电影感，4k"
    assert video_gen.complexity(long_text, seconds=4, size="640x360") == "complex"
    # 单独一条条件不够，要两条及以上才升级
    assert video_gen.complexity("猫", seconds=12) == "simple"
    assert video_gen.complexity("猫", seconds=4, size="1920x1080") == "simple"
    assert video_gen.complexity("猫" * 70, seconds=4) == "simple"
    assert video_gen.complexity("猫" * 70 + "，电影感镜头", seconds=4) == "complex"


def test_complexity_image_rules():
    assert image_gen.complexity("一只橘猫趴在窗台上") == "simple"
    text = "一只橘猫趴在窗台上，午后光线穿过窗棂形成细腻的光影层次，毛发质感清晰，电影感构图，细节丰富"
    assert image_gen.complexity(text) == "complex"
    assert image_gen.complexity("猫", size="2048x2048") == "simple"
    assert image_gen.complexity("猫咪趴在窗台上看着外面的风景" * 5, size="2048x2048") == "complex"


def test_route_simple_prefers_free():
    plan = video_gen.route("一只猫在草地上走", seconds=4, size="640x360", cfg=VID_POOL)
    assert plan["level"] == "simple"
    assert plan["mode"] == "auto"
    assert plan["order"][0]["id"] == "svc-free"
    assert "免费" in plan["reason"] or "本地" in plan["reason"]


def test_route_complex_prefers_paid():
    text = "镜头推进，主角在黄昏街道奔跑，慢动作，特写，电影感，4k"
    plan = video_gen.route(text, seconds=12, cfg=VID_POOL)
    assert plan["level"] == "complex"
    assert plan["order"][0]["id"] == "svc-paid"


def test_route_fixed_puts_named_first_but_keeps_fallback():
    cfg = {"video_gen": {**VID_POOL["video_gen"], "mode": "fixed", "fixed_id": "svc-free"}}
    plan = video_gen.route("随便", cfg=cfg)
    assert plan["mode"] == "fixed"
    assert plan["order"][0]["id"] == "svc-free"
    assert [s["id"] for s in plan["order"][1:]] == ["svc-paid"]


def test_route_skips_disabled_and_empty_pool():
    cfg = {"video_gen": {"mode": "auto", "services": [
        {"id": "a", "provider": "ark", "enabled": False, "base_url": "https://ark"},
        {"id": "b", "provider": "comfyui", "enabled": True, "base_url": "http://127.0.0.1:8188"},
    ]}}
    plan = video_gen.route("简单描述", cfg=cfg)
    assert [s["id"] for s in plan["order"]] == ["b"]
    empty = video_gen.route("简单描述", cfg={"video_gen": {"services": [
        {"id": "a", "provider": "ark", "enabled": False, "base_url": "https://ark"}]}})
    assert empty["order"] == []
    assert "没有启用" in empty["reason"]


def test_route_image_split_by_tier():
    assert image_gen.route("一只猫", cfg=IMG_POOL)["order"][0]["id"] == "svc-free"
    text = "一只橘猫趴在窗台上，午后光线穿过窗棂形成细腻的光影层次，毛发质感清晰，电影感构图"
    assert image_gen.route(text, cfg=IMG_POOL)["order"][0]["id"] == "svc-paid"


# ---------------------------------------------------------------- 失败自动换下一条

def test_generate_walks_pool_and_reports_service(monkeypatch):
    calls = []

    async def fake(prompt, **kw):
        calls.append(kw.get("provider"))
        if kw.get("provider") == "comfyui":
            return {"ok": False, "error": "连不上 127.0.0.1:8188", "provider": "comfyui",
                    "media": [], "dur_ms": 3, "text": ""}
        return {"ok": True, "provider": "ark", "media": [{"kind": "video", "url": "/x.mp4"}],
                "dur_ms": 10, "text": "ok", "error": ""}

    monkeypatch.setattr(video_gen, "_generate_one", fake)
    result = asyncio.run(video_gen.generate("一只猫在草地上走", seconds=4, size="640x360",
                                            cfg=VID_POOL))
    assert calls == ["comfyui", "ark"], "简单描述应先用免费，失败再换付费"
    assert result["ok"] is True
    assert result["service"]["id"] == "svc-paid"
    assert result["route"]["level"] == "simple"


def test_generate_all_fail_reports_every_error(monkeypatch):
    async def fake(prompt, **kw):
        return {"ok": False, "error": f"{kw.get('provider')} 挂了", "provider": kw.get("provider"),
                "media": [], "dur_ms": 1, "text": ""}

    monkeypatch.setattr(video_gen, "_generate_one", fake)
    result = asyncio.run(video_gen.generate("一只猫", cfg=VID_POOL))
    assert result["ok"] is False
    assert "云端" in result["error"] and "本地" in result["error"]


def test_generate_explicit_provider_bypasses_pool(monkeypatch):
    calls = []

    async def fake(prompt, **kw):
        calls.append(kw.get("provider"))
        return {"ok": True, "provider": kw.get("provider"), "media": [], "dur_ms": 1,
                "text": "ok"}

    monkeypatch.setattr(video_gen, "_generate_one", fake)
    asyncio.run(video_gen.generate("一只猫", provider="comfyui", cfg=VID_POOL))
    assert calls == ["comfyui"]


# ---------------------------------------------------------------- 保存 / 逐条 Key

def test_video_save_pool_keeps_and_clears_keys():
    long_key = "sk-aaaaaaaaaaaa"
    video_gen.save({"services": [
        {"id": "svc-a", "name": "A", "provider": "ark", "base_url": "https://ark",
         "api_key": long_key},
        {"id": "svc-b", "name": "B", "provider": "comfyui", "base_url": "http://127.0.0.1:8188"},
    ], "mode": "auto"})
    pub = video_gen.public()
    assert [s["id"] for s in pub["services"]] == ["svc-a", "svc-b"]
    assert pub["services"][0]["api_key_tail"] == "aaaa"

    # 不带 api_key 再存一次：Key 保持不变
    video_gen.save({"services": [
        {"id": "svc-a", "name": "A2", "provider": "ark", "base_url": "https://ark"},
        {"id": "svc-b", "name": "B", "provider": "comfyui", "base_url": "http://127.0.0.1:8188"},
    ]})
    assert video_gen.public()["services"][0]["api_key_set"] is True

    # 显式清除
    video_gen.save({"services": [
        {"id": "svc-a", "name": "A2", "provider": "ark", "base_url": "https://ark",
         "api_key_clear": True},
        {"id": "svc-b", "name": "B", "provider": "comfyui", "base_url": "http://127.0.0.1:8188"},
    ]})
    assert video_gen.public()["services"][0]["api_key_set"] is False


def test_image_save_pool_and_fixed_mode():
    image_gen.save({"services": [
        {"id": "svc-img-a", "name": "A", "provider": "openai", "base_url": "http://127.0.0.1:3080"},
        {"id": "svc-img-b", "name": "B", "provider": "sdwebui", "base_url": "http://127.0.0.1:7860"},
    ], "mode": "fixed", "fixed_id": "svc-img-b"})
    pub = image_gen.public()
    assert pub["mode"] == "fixed"
    assert pub["fixed_id"] == "svc-img-b"
    assert pub["provider"] == "sdwebui", "固定那条要同步到顶层，界面显示才一致"
    assert len(pub["services"]) == 2


def test_pool_rejects_bad_input():
    with pytest.raises(ValueError):
        video_gen.save({"services": []})
    with pytest.raises(ValueError):
        video_gen.save({"services": [{"id": "x", "provider": "ark", "base_url": "ark.com"}]})
    with pytest.raises(ValueError):
        video_gen.save({"services": [{"id": "x", "provider": "kling"}]})
    with pytest.raises(ValueError):
        image_gen.save({"services": [{"id": "x", "provider": "comfyui",
                                      "workflow": "{不是 json}"}]})
    # 视频这边的自定义工具名允许先空着（还在挑工具），真正生成时才报错
    video_gen.save({"services": [{"id": "x", "provider": "custom", "tool": ""}]})
    with pytest.raises(ValueError):
        image_gen.save({"services": [{"id": "y", "provider": "custom", "tool": ""}]})


def test_flat_patch_targets_fixed_service():
    video_gen.save({"services": [
        {"id": "svc-a", "name": "A", "provider": "ark", "base_url": "https://ark"},
        {"id": "svc-b", "name": "B", "provider": "comfyui", "base_url": "http://127.0.0.1:8188"},
    ], "mode": "fixed", "fixed_id": "svc-b"})
    video_gen.save({"seconds": 9})
    pub = video_gen.public()
    assert pub["provider"] == "comfyui"
    assert next(s for s in pub["services"] if s["id"] == "svc-b")["seconds"] == 9
    assert next(s for s in pub["services"] if s["id"] == "svc-a")["seconds"] != 9


def test_pool_caps_service_count():
    rows = [{"id": f"svc-{i}", "provider": "comfyui", "base_url": "http://127.0.0.1:8188"}
            for i in range(20)]
    saved = video_gen.save({"services": rows})
    assert len(saved["services"]) == video_gen.MAX_SERVICES
