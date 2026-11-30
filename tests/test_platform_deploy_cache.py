"""部署完成后必须让“未安装”的短缓存立刻失效，否则页面会继续显示旧状态。"""
from __future__ import annotations

import asyncio
import time


def test_deploy_completion_clears_detect_cache(tmp_path, monkeypatch):
    from backend.services import platform_deploy

    cfg = {"platforms_dir": str(tmp_path / "platforms"),
           "models_dir": str(tmp_path / "models"),
           "llama_dir": str(tmp_path / "platforms" / "llama.cpp"),
           "platform_endpoints": {"ollama": "http://127.0.0.1:11434"}}
    monkeypatch.setattr(platform_deploy, "load_config", lambda: cfg)
    platform_deploy.STATE = {}
    platform_deploy._DETECT_CACHE[("ollama", "", "")] = (time.time(), {"installed": False})

    async def fake_deploy(_key, _endpoint="", _force=False):
        return True, "已启动", False

    monkeypatch.setattr(platform_deploy, "_deploy_ollama", fake_deploy)
    result = asyncio.run(platform_deploy.deploy("ollama"))
    assert result["ok"] is True
    assert platform_deploy._DETECT_CACHE == {}
