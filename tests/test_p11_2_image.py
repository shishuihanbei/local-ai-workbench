"""0.11.2.0：生图也收敛成一套统一入口（四服务、Key 打码、探活、自定义工具）。

和视频那批同口径：不打真网络，探活只测本地校验，协议构造走纯函数。
"""
from __future__ import annotations

import asyncio

import pytest

from backend.services import image_gen


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


# ---------------------------------------------------------------- 服务预设

def test_image_presets_cover_all_providers():
    ids = [p["id"] for p in image_gen.PRESETS]
    assert set(ids) == set(image_gen.PROVIDERS)
    assert len(image_gen.PRESETS) == 4
    for row in image_gen.PRESETS:
        assert row["label"] and row["tagline"]
        assert row["steps"], "每个服务都要给小白三步以内的操作说明"
        assert "cost" in row


def test_image_preset_of_falls_back():
    assert image_gen.preset_of("comfyui")["id"] == "comfyui"
    assert image_gen.preset_of("不存在")["id"] == image_gen.PRESETS[0]["id"]


# ---------------------------------------------------------------- 密钥打码

def test_public_masks_image_key():
    cfg = {"image_gen": {"provider": "openai", "api_key": "sk-image-abcdef",
                         "base_url": "https://api.example.com"}}
    out = image_gen.public(cfg)
    assert "api_key" not in out
    assert out["api_key_set"] is True
    assert out["api_key_tail"] == "cdef"
    assert out["presets"]


def test_image_save_keeps_key_when_omitted():
    image_gen.save({"provider": "openai", "base_url": "https://x.example.com",
                    "api_key": "sk-first"})
    image_gen.save({"provider": "openai", "model": "dall-e-3"})
    assert image_gen.current()["api_key"] == "sk-first"


def test_image_save_can_clear_key():
    image_gen.save({"provider": "openai", "base_url": "https://x.example.com",
                    "api_key": "sk-temp"})
    image_gen.save({"provider": "openai", "api_key_clear": True})
    assert image_gen.current()["api_key"] == ""


def test_image_public_accepts_flat_save_result():
    saved = image_gen.save({"provider": "openai", "base_url": "https://x.example.com",
                            "api_key": "sk-flat-1234"})
    out = image_gen.public(saved)
    assert out["provider"] == "openai"
    assert out["api_key_set"] is True
    assert out["api_key_tail"] == "1234"


def test_image_save_rejects_bad_provider():
    with pytest.raises(ValueError):
        image_gen.save({"provider": "midjourney"})


def test_custom_needs_tool_name():
    with pytest.raises(ValueError):
        image_gen.save({"provider": "custom", "tool": ""})


def test_bad_workflow_is_rejected():
    with pytest.raises(ValueError):
        image_gen.save({"provider": "comfyui", "base_url": "http://127.0.0.1:8188",
                        "workflow": "{不是 JSON"})


def test_config_never_exposes_image_key(client, admin_token):
    image_gen.save({"provider": "openai", "base_url": "https://x.example.com",
                    "api_key": "sk-image-secret-9876"})
    r = client.get("/api/admin/image/config", headers=auth(admin_token))
    assert r.status_code == 200
    assert "sk-image-secret-9876" not in r.text
    assert r.json()["config"]["api_key_set"] is True


# ---------------------------------------------------------------- 工作流占位符

def test_render_workflow_replaces_placeholders():
    tpl = ('{"prompt":{"6":{"inputs":{"text":"{{prompt}}"}},'
           '"5":{"inputs":{"width":{{width}},"height":{{height}},"steps":{{steps}}}},'
           '"4":{"inputs":{"ckpt_name":"{{ckpt}}"}}}}')
    got = image_gen.render_workflow(tpl, prompt="橘猫", negative="", width=768,
                                    height=512, steps=24, ckpt="xl.safetensors")
    assert got["prompt"]["6"]["inputs"]["text"] == "橘猫"
    assert got["prompt"]["5"]["inputs"]["width"] == 768
    assert got["prompt"]["4"]["inputs"]["ckpt_name"] == "xl.safetensors"


def test_render_workflow_rejects_bad_json():
    assert image_gen.render_workflow("{oops", prompt="x", negative="", width=512,
                                     height=512, steps=20, ckpt="") is None


def test_builtin_workflow_shape():
    flow = image_gen._comfy_workflow("猫", "", 512, 512, 20, "xl.safetensors")
    assert flow["prompt"]["9"]["class_type"] == "SaveImage"


# ---------------------------------------------------------------- CPU 跑 ComfyUI 时别被显存闸门挡住

class _FakeClient:
    pass


def _patch_probe(monkeypatch, devices):
    from backend.services import comfy_adapter

    async def fake_probe(client, base, timeout=8.0):
        return {"devices": devices}

    monkeypatch.setattr(comfy_adapter, "probe", fake_probe)


def test_comfy_runs_on_cpu_when_engine_reports_cpu(monkeypatch):
    _patch_probe(monkeypatch, [{"type": "cpu", "name": "cpu"}])
    assert asyncio.run(image_gen._comfy_runs_on_cpu(_FakeClient(), "http://127.0.0.1:8188")) is True


def test_comfy_not_cpu_when_engine_has_gpu(monkeypatch):
    _patch_probe(monkeypatch, [{"type": "cuda", "name": "GeForce RTX 4090"}])
    assert asyncio.run(image_gen._comfy_runs_on_cpu(_FakeClient(), "http://127.0.0.1:8188")) is False


def test_comfy_probe_failure_is_conservative(monkeypatch):
    from backend.services import comfy_adapter

    async def boom(client, base, timeout=8.0):
        raise RuntimeError("连不上")

    monkeypatch.setattr(comfy_adapter, "probe", boom)
    assert asyncio.run(image_gen._comfy_runs_on_cpu(_FakeClient(), "http://127.0.0.1:8188")) is False


def test_cpu_comfy_skips_vram_gate(monkeypatch):
    """975MB 的老卡 + CPU 推理：显存闸门不该再拦，否则永远出不了图。"""
    from backend.services import gpu_policy

    _patch_probe(monkeypatch, [{"type": "cpu", "name": "cpu"}])

    class Marker:
        kind = "noop"

    class Gate:
        kind = "gate"

        def __enter__(self):
            raise AssertionError("CPU 推理不该走显存闸门")

        def __exit__(self, *exc):
            return False

        async def __aenter__(self):
            raise AssertionError("CPU 推理不该走显存闸门")

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(gpu_policy, "noop_session", lambda: Marker())
    monkeypatch.setattr(gpu_policy, "creation_session", lambda need_mb, owner="", preferred="": Gate())
    got = asyncio.run(image_gen._comfy_session(_FakeClient(), "http://127.0.0.1:8188", 4096))
    assert got.kind == "noop"


def test_gpu_comfy_still_gated(monkeypatch):
    from backend.services import gpu_policy

    _patch_probe(monkeypatch, [{"type": "cuda", "name": "GTX 650"}])

    class Marker:
        def __init__(self, kind):
            self.kind = kind

    monkeypatch.setattr(gpu_policy, "noop_session", lambda: Marker("noop"))
    monkeypatch.setattr(gpu_policy, "creation_session",
                        lambda need_mb, owner="", preferred="": Marker("gate"))
    got = asyncio.run(image_gen._comfy_session(_FakeClient(), "http://127.0.0.1:8188", 4096))
    assert got.kind == "gate"


def test_remote_comfy_never_gated(monkeypatch):
    from backend.services import gpu_policy

    _patch_probe(monkeypatch, [{"type": "cuda", "name": "远端卡"}])

    class Marker:
        def __init__(self, kind):
            self.kind = kind

    monkeypatch.setattr(gpu_policy, "noop_session", lambda: Marker("noop"))
    monkeypatch.setattr(gpu_policy, "creation_session",
                        lambda need_mb, owner="", preferred="": Marker("gate"))
    got = asyncio.run(image_gen._comfy_session(_FakeClient(), "http://10.0.0.8:8188", 4096))
    assert got.kind == "noop"


# ---------------------------------------------------------------- 探活（只做本地校验）

def test_probe_rejects_unknown_provider():
    r = asyncio.run(image_gen.probe("flux"))
    assert r["ok"] is False and r["status"] == 0


def test_probe_openai_needs_base():
    image_gen.save({"provider": "openai", "base_url": "https://x.example.com"})
    r = asyncio.run(image_gen.probe("openai", base_url=""))
    assert r["ok"] is False and "地址" in r["message"]


def test_probe_custom_needs_existing_tool():
    image_gen.save({"provider": "custom", "tool": "no_such_tool_xyz"})
    r = asyncio.run(image_gen.probe("custom", tool="no_such_tool_xyz"))
    assert r["ok"] is False and "不存在" in r["message"]


# ---------------------------------------------------------------- 接口面

def test_providers_carry_image_presets(client, admin_token):
    r = client.get("/api/media/providers", headers=auth(admin_token))
    assert r.status_code == 200
    body = r.json()
    assert len(body["image"]["presets"]) == 4
    assert body["video"]["presets"]


def test_media_config_returns_public_image(client, admin_token):
    r = client.get("/api/media/config", headers=auth(admin_token))
    assert r.status_code == 200
    img = r.json()["image"]
    assert img["api_key_set"] is False or isinstance(img["api_key_set"], bool)
    assert "api_key" not in img


def test_probe_endpoint_without_key_is_friendly(client, admin_token):
    image_gen.save({"provider": "openai", "base_url": "https://x.example.com"})
    r = client.post("/api/admin/image/probe", headers=auth(admin_token),
                    json={"provider": "openai", "base_url": ""})
    assert r.status_code == 200
    assert r.json()["ok"] is False
