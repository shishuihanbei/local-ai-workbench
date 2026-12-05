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


def test_detect_is_event_driven():
    from backend.services import platform_deploy

    assert platform_deploy._DETECT_TTL >= 300, "本机检测不能按秒级 TTL 反复扫 PATH"
    platform_deploy._WHICH_CACHE[("ollama",)] = (1.0, "x")
    platform_deploy.invalidate_detect()
    assert not platform_deploy._DETECT_CACHE
    assert not platform_deploy._WHICH_CACHE, "安装/卸载后要连 PATH 缓存一起失效"


def test_version_cache_runs_binary_once(monkeypatch, tmp_path):
    from backend.services import platform_deploy

    exe = tmp_path / "engine.exe"
    exe.write_bytes(b"stub")
    calls = {"n": 0}

    def fake_version(cmd):
        calls["n"] += 1
        return f"v{calls['n']}"

    monkeypatch.setattr(platform_deploy, "_version", fake_version)
    platform_deploy._VERSION_CACHE.clear()

    first = platform_deploy._cached_version(str(exe))
    second = platform_deploy._cached_version(str(exe))
    assert first == second == "v1"
    assert calls["n"] == 1, "可执行文件没变就不该再起子进程问版本"

    exe.write_bytes(b"stub2")
    import os
    import time
    os.utime(exe, (time.time() + 5, time.time() + 5))
    third = platform_deploy._cached_version(str(exe))
    assert third == "v2" and calls["n"] == 2, "文件变了要重新取版本"


def test_engines_installed_cache(monkeypatch):
    from backend.services import engines

    calls = {"spec": 0}

    def fake_spec(name):
        calls["spec"] += 1
        return False

    monkeypatch.setattr(engines, "_spec", fake_spec)
    monkeypatch.setattr(engines, "_which", lambda name: None)
    engines._INSTALLED_CACHE = None

    first = engines.status({"gpus": [], "python": "3.12", "platform": "nt"})["installed"]
    n1 = calls["spec"]
    second = engines.status({"gpus": [], "python": "3.12", "platform": "nt"})["installed"]
    assert first == second
    assert calls["spec"] == n1, "同一轮刷新里不该反复扫 sys.path"
    engines.invalidate_which()
    assert engines._INSTALLED_CACHE is None, "装完引擎要能立刻重新检测"


def test_config_cache_survives_save(tmp_path, monkeypatch):
    from backend import config

    cfg = dict(config.DEFAULTS)
    cfg["ctx"] = 4096
    monkeypatch.setattr(config, "CONFIG_PATH", tmp_path / "config.json")
    config._CONFIG_CACHE = (0.0, {})
    config.save_config(cfg)
    assert config.load_config()["ctx"] == 4096
    cfg["ctx"] = 8192
    config.save_config(cfg)
    assert config.load_config()["ctx"] == 8192, "保存后必须立刻读到新值，不能被缓存挡住"
