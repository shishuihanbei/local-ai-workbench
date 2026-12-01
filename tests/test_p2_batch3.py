"""0.10.18.0：E1 用例层拆分收口 + 3.2.5 代码沙箱。"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.application import chat_run
from backend.application.schemas import ChatBody
from backend.services import agent, code_sandbox
from tests.conftest import auth

ROOT = Path(__file__).resolve().parents[1]


# ------------------------------------------------------------ E1 用例层
def test_chat_router_is_thin():
    src = (ROOT / "backend/routers/chat.py").read_text("utf-8")
    assert len(src.splitlines()) < 300
    assert "async def _build_context" not in src
    assert "async def chat_stream" in src
    assert "chat_run.stream_chat(" in src


def test_stream_impl_lives_in_application_layer():
    assert hasattr(chat_run, "stream_chat")
    assert hasattr(chat_run, "_build_context")
    src = (ROOT / "backend/application/chat_run.py").read_text("utf-8")
    assert "@router.post" not in src


def test_openapi_chat_contract_unchanged(client):
    spec = client.get("/api/openapi.json").json()
    paths = spec["paths"]
    for route in ("/api/chat/stream", "/api/chat/tts"):
        assert route in paths, route
    schema = spec["components"]["schemas"]["ChatBody"]
    assert set(schema["properties"]) >= {"message", "conversation_id", "model", "web"}


def test_schema_models_exposed():
    names = {name for name in dir(__import__("backend.application.schemas", fromlist=["*"]))
             if name.endswith("Body")}
    assert {"ChatBody", "TTSBody", "ConversationBody", "FeedbackBody"} <= names
    assert "message" in ChatBody.model_fields


# ------------------------------------------------------------ 代码沙箱
def test_sandbox_off_by_default():
    assert code_sandbox.enabled({}) is False
    out = code_sandbox.run("print(1)", {})
    assert out["ok"] is False and "没有开启" in out["text"]


def test_sandbox_runs_code_and_returns_output():
    out = code_sandbox.run("print(sum(i * i for i in range(5)))", {"code_sandbox_enabled": True})
    assert out["ok"] is True
    assert out["stdout"].strip() == "30"


def test_sandbox_blocks_dangerous_imports():
    for mod in ("os", "socket", "subprocess"):
        out = code_sandbox.run(f"import {mod}\nprint(1)", {"code_sandbox_enabled": True})
        assert out["ok"] is False
        assert "禁止导入" in out["stderr"]


def test_sandbox_write_stays_in_temp_dir():
    cfg = {"code_sandbox_enabled": True}
    out = code_sandbox.run("open('a.txt','w').write('hi')\nprint(open('a.txt').read())", cfg)
    assert out["ok"] is True and out["stdout"].strip() == "hi"
    out = code_sandbox.run("open(r'C:/Windows/win.ini','w')", cfg)
    assert out["ok"] is False and "临时工作目录" in out["stderr"]


def test_sandbox_timeout_kills_process():
    out = code_sandbox.run("while True: pass", {"code_sandbox_enabled": True, "code_sandbox_timeout": 2})
    assert out["ok"] is False
    assert "已终止" in out["text"]


def test_sandbox_tool_only_for_admin():
    cfg = {"code_sandbox_enabled": True, "code_sandbox_admin_only": True}
    assert agent._sandbox_allowed(cfg, {"role": "admin"}) is True
    assert agent._sandbox_allowed(cfg, {"role": "user"}) is False
    cfg["code_sandbox_admin_only"] = False
    assert agent._sandbox_allowed(cfg, {"role": "user"}) is True
    assert agent._sandbox_allowed({"code_sandbox_enabled": False}, {"role": "admin"}) is False


def test_run_code_tool_registered_when_enabled():
    cfg = {"code_sandbox_enabled": True, "agent_mode_enabled": True}
    tools = agent.build_tools({"cfg": cfg, "body": None, "user": {"role": "admin"},
                              "custom_tools": [], "mcp_tools": []})
    assert "run_code" in [t["function"]["name"] for t in tools]
    tools = agent.build_tools({"cfg": {"code_sandbox_enabled": False}, "body": None,
                               "user": {"role": "admin"}, "custom_tools": [], "mcp_tools": []})
    assert not [t for t in tools if t["function"]["name"] == "run_code"]


# ------------------------------------------------------------ 配置入口
def test_settings_exposes_sandbox_keys(client, admin_token):
    r = client.get("/api/system/settings", headers=auth(admin_token))
    assert r.status_code == 200
    cfg = r.json()
    for key in ("code_sandbox_enabled", "code_sandbox_timeout",
                "code_sandbox_memory_mb", "code_sandbox_admin_only"):
        assert key in cfg
    assert cfg["code_sandbox_enabled"] is False


@pytest.mark.parametrize("enabled", [True, False])
def test_settings_toggle_roundtrip(client, admin_token, enabled):
    r = client.put("/api/system/settings", headers=auth(admin_token),
                   json={"code_sandbox_enabled": enabled, "code_sandbox_timeout": 10})
    assert r.status_code == 200
    cfg = client.get("/api/system/settings", headers=auth(admin_token)).json()
    assert cfg["code_sandbox_enabled"] is enabled
    assert cfg["code_sandbox_timeout"] == 10


