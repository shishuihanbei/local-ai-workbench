"""0.11.1.0：视频统一入口（五种服务、密钥打码、探活）与 FFmpeg 工具层。

外面一律不打真网络：探活只测「没有地址 / 没有 Key」这类本地校验，
协议构造走纯函数，FFmpeg 只测解析与降级。
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from backend.services import video_gen, video_tools


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


# ---------------------------------------------------------------- 服务预设

def test_presets_cover_all_providers():
    ids = [p["id"] for p in video_gen.PRESETS]
    assert set(ids) == set(video_gen.PROVIDERS)
    for row in video_gen.PRESETS:
        assert row["label"] and row["tagline"]
        assert row["steps"], "每个服务都要给小白三步以内的操作说明"
        assert "cost" in row


def test_preset_of_falls_back():
    assert video_gen.preset_of("ark")["id"] == "ark"
    assert video_gen.preset_of("不存在")["id"] == video_gen.PRESETS[0]["id"]


# ---------------------------------------------------------------- 密钥打码

def test_public_masks_key(monkeypatch):
    cfg = {"video_gen": {"provider": "ark", "api_key": "sk-abcdefghijklmn",
                         "model": "seedance"}}
    out = video_gen.public(cfg)
    assert out["api_key"] == ""
    assert out["api_key_set"] is True
    assert out["api_key_tail"] == "klmn"
    assert out["provider"] == "ark"
    assert out["presets"]


def test_save_keeps_key_when_omitted():
    video_gen.save({"provider": "ark", "api_key": "sk-first"})
    video_gen.save({"provider": "ark", "model": "m1"})
    assert video_gen.current()["api_key"] == "sk-first"


def test_save_can_clear_key():
    video_gen.save({"provider": "ark", "api_key": "sk-temp"})
    video_gen.save({"provider": "ark", "api_key_clear": True})
    assert video_gen.current()["api_key"] == ""


def test_public_accepts_flat_save_result():
    """save() 返回扁平配置，public() 也要认（否则接口回的是默认值）。"""
    saved = video_gen.save({"provider": "ark", "model": "seedance-x", "api_key": "sk-flat-999"})
    out = video_gen.public(saved)
    assert out["model"] == "seedance-x"
    assert out["api_key_set"] is True
    assert out["api_key_tail"] == "-999"


def test_save_rejects_bad_provider():
    with pytest.raises(ValueError):
        video_gen.save({"provider": "kling"})


def test_config_never_exposes_key(client, admin_token):
    video_gen.save({"provider": "ark", "api_key": "sk-secret-123456"})
    r = client.get("/api/media/config", headers=auth(admin_token))
    assert r.status_code == 200
    assert "sk-secret-123456" not in r.text
    assert r.json()["video"]["api_key_set"] is True


# ---------------------------------------------------------------- 协议构造

def test_ark_body_shape():
    body = video_gen.ark_body("一只猫在雪地跑", "doubao-seedance-x")
    assert body["model"] == "doubao-seedance-x"
    assert body["content"][0] == {"type": "text", "text": "一只猫在雪地跑"}


def test_generic_body_defaults_and_template():
    plain = video_gen.generic_body("", prompt="p", negative="", size="1280x720",
                                   seconds=5, fps=24, model="m")
    assert plain["prompt"] == "p" and plain["size"] == "1280x720"
    tpl = '{"text":"{{prompt}}","w":{{width}},"h":{{height}},"dur":{{seconds}}}'
    got = video_gen.generic_body(tpl, prompt="海面", negative="", size="720x1280",
                                 seconds=8, fps=24, model="m")
    assert got == {"text": "海面", "w": 720, "h": 1280, "dur": 8}


def test_generic_body_bad_template_returns_empty():
    assert video_gen.generic_body("{oops", prompt="p", negative="", size="1x1",
                                  seconds=1, fps=1, model="") == {}


def test_join_path():
    assert video_gen._join("https://a.com", "/x") == "https://a.com/x"
    assert video_gen._join("https://a.com/", "x") == "https://a.com/x"
    assert video_gen._join("https://a.com", "https://b.com/x") == "https://b.com/x"


# ---------------------------------------------------------------- 探活（本地校验部分）

def test_probe_known_gaps():
    assert asyncio.run(video_gen.probe("nope")).get("ok") is False
    no_key = asyncio.run(video_gen.probe("ark", base_url="https://ark.cn-beijing.volces.com"))
    assert no_key.get("ok") is False and "Key" in no_key["message"]
    no_base = asyncio.run(video_gen.probe("openai"))
    assert no_base.get("ok") is False and "地址" in no_base["message"]


def test_probe_custom_tool_missing():
    got = asyncio.run(video_gen.probe("custom", tool="查无此工具"))
    assert got.get("ok") is False and "不存在" in got["message"]


# ---------------------------------------------------------------- FFmpeg 工具层

def test_parse_probe_duration_and_size():
    stderr = ("  Duration: 00:00:05.24, start: 0.000000, bitrate: 1200 kb/s\n"
              "  Stream #0:0: Video: h264, yuv420p, 1280x720, 24 fps")
    got = video_tools.parse_probe(stderr)
    assert got["duration"] == 5.24
    assert (got["width"], got["height"]) == (1280, 720)


def test_parse_probe_empty():
    assert video_tools.parse_probe("") == {"duration": 0.0, "width": 0, "height": 0}


def test_ffmpeg_path_prefers_config(monkeypatch, tmp_path):
    fake = tmp_path / "ffmpeg.exe"
    fake.write_bytes(b"x" * 2048)
    cfg = {"media_tools": {"ffmpeg_path": str(fake)}}
    assert video_tools.ffmpeg_path(cfg) == fake


def test_ffmpeg_path_missing_returns_none(monkeypatch, tmp_path):
    cfg = {"media_tools": {"ffmpeg_path": str(tmp_path / "nope.exe")},
           "platforms_dir": str(tmp_path / "plat")}
    monkeypatch.setattr(video_tools.shutil, "which", lambda name: None)
    assert video_tools.ffmpeg_path(cfg) is None


def test_finalize_without_ffmpeg_marks_items(monkeypatch):
    monkeypatch.setattr(video_tools, "ffmpeg_path", lambda cfg=None: None)
    items = [{"url": "/api/media/file/a.webm", "meta": {"stored": "a.webm"}},
             {"url": "/api/media/file/b.webm", "meta": {"stored": "b.webm"}}]
    got = asyncio.run(video_tools.finalize(items))
    assert len(got) == 2
    assert all(x["meta"]["needs_ffmpeg"] for x in got)


def test_info_shape(client, admin_token):
    r = client.get("/api/media/ffmpeg", headers=auth(admin_token))
    assert r.status_code == 200
    body = r.json()
    for key in ("available", "path", "version", "install_dir", "state", "hint"):
        assert key in body


# ---------------------------------------------------------------- 接口面

def test_providers_lists_presets(client, admin_token):
    r = client.get("/api/media/providers", headers=auth(admin_token))
    assert r.status_code == 200
    video = r.json()["video"]
    assert video["providers"] == list(video_gen.PROVIDERS)
    assert len(video["presets"]) == len(video_gen.PRESETS)


def test_video_probe_endpoint_reports_gap(client, admin_token):
    r = client.post("/api/media/video/probe", json={"provider": "ark"}, headers=auth(admin_token))
    assert r.status_code == 200
    assert r.json()["ok"] is False
