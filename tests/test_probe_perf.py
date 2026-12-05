"""空闲占用相关回归：明文探测不建 SSL 上下文、离线节点退避、型号缓存。"""
from __future__ import annotations

import asyncio
import ssl

import pytest

from backend.services import cluster, hardware, probe_http


def test_probe_http_plain_skips_ssl_context(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("明文 http 探测不该创建 SSL 上下文")

    monkeypatch.setattr(ssl, "create_default_context", boom)

    async def build():
        client = probe_http.client("http://127.0.0.1:11434", 0.2)
        await client.aclose()

    asyncio.run(build())


def test_probe_http_https_still_verifies(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("https 探测应走证书校验")

    monkeypatch.setattr(ssl, "create_default_context", boom)
    with pytest.raises(AssertionError):
        probe_http.client("https://example.com", 0.2)


def test_probe_due_backoff():
    now = 1_000_000.0
    assert cluster.probe_due({"status": "online", "last_check_at": now - 31}, now)
    assert not cluster.probe_due({"status": "online", "last_check_at": now - 10}, now)
    assert not cluster.probe_due({"status": "offline", "last_check_at": now - 100}, now)
    assert cluster.probe_due({"status": "offline", "last_check_at": now - 301}, now)
    assert not cluster.probe_due(
        {"status": "online", "last_check_at": now - 60, "cooldown_until": now + 60}, now)
    assert cluster.probe_due({}, now)


def test_profile_static_part_cached(monkeypatch):
    calls = {"gpus": 0}

    def fake_gpus(ram):
        calls["gpus"] += 1
        return [{"name": "fake", "vram_mb": 1024}]

    monkeypatch.setattr(hardware, "gpus", fake_gpus)
    monkeypatch.setattr(hardware, "cpu_name", lambda: "fake-cpu")
    monkeypatch.setattr(hardware, "has_avx2", lambda: True)
    monkeypatch.setattr(hardware, "llama_info", lambda: {})
    monkeypatch.setattr(hardware, "disks", lambda: [])
    monkeypatch.setattr(hardware, "load_config", lambda: {"models_dir": "D:/models"})
    hardware._STATIC_CACHE = (0.0, {})
    hardware._PROFILE_CACHE = (0.0, {})

    first = hardware.profile(ttl=0)
    second = hardware.profile(ttl=0)
    assert calls["gpus"] == 1, "型号类信息应该复用缓存，不能每次都起子进程重扫"
    assert first["gpus"] == second["gpus"]
    assert second["models_dir"] == "D:/models"
