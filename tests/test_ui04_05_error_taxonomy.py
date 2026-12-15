"""UI-04-05 流中断错误分类：异常类型 → 稳定错误码，SSE 带码，文案可读且不泄密。

覆盖三层：
1. 纯分类函数（异常类型 → 错误码 / 脱敏文案）；
2. Agent 运行时把上游 error 对象转成带码的异常；
3. 真实 ASGI SSE 路径把错误码写进 error/done 事件和落库 meta。
"""
from __future__ import annotations

import json

import httpx
import pytest

from backend.services import stream_errors
from backend.services.stream_errors import (
    StreamInterrupt,
    classify_stream_failure,
    describe_interrupt,
    safe_error_detail,
)


# ------------------------------------------------------------ 分类与脱敏
@pytest.mark.parametrize("exc,expected", [
    (httpx.ReadTimeout("timed out"), stream_errors.UPSTREAM_TIMEOUT),
    (httpx.ConnectTimeout("connect timed out"), stream_errors.UPSTREAM_TIMEOUT),
    (httpx.ReadError("peer closed"), stream_errors.UPSTREAM_NETWORK),
    (httpx.ConnectError("refused"), stream_errors.UPSTREAM_NETWORK),
    (httpx.RemoteProtocolError("incomplete chunked read"), stream_errors.UPSTREAM_NETWORK),
    (ConnectionResetError(10054, "reset"), stream_errors.UPSTREAM_NETWORK),
    (ValueError("unexpected"), stream_errors.UPSTREAM_INTERRUPTED),
    (RuntimeError("boom"), stream_errors.UPSTREAM_INTERRUPTED),
])
def test_classify_by_exception_type(exc, expected):
    assert classify_stream_failure(exc) == expected


def test_unknown_exception_is_not_forced_into_known_category():
    code = classify_stream_failure(KeyError("missing"))
    assert code == stream_errors.UPSTREAM_INTERRUPTED
    assert "未分类" in describe_interrupt("上游 m", KeyError("missing"))


def test_message_keeps_exception_type_and_hides_credentials():
    exc = httpx.ConnectError(
        "failed to connect to http://10.1.2.3:18080/v1?key=sk-live-abcdef123456")
    text = describe_interrupt("上游 本地 m", exc)
    assert "ConnectError" in text
    assert "连接中断" in text
    assert "10.1.2.3" not in text and "http://" not in text
    assert "sk-live" not in text


def test_safe_error_detail_redacts_url_and_bearer_token():
    raw = "GET https://api.example.com/v1/chat failed; Authorization: Bearer abcdefgh1234"
    safe = safe_error_detail(raw)
    assert "api.example.com" not in safe
    assert "abcdefgh1234" not in safe


def test_stream_interrupt_exposes_code_for_sse():
    err = StreamInterrupt("上游 本地 m", httpx.ReadTimeout("read timeout"))
    assert err.code == stream_errors.UPSTREAM_TIMEOUT
    assert "响应超时" in str(err)
    assert "ReadTimeout" in str(err)


def test_server_reported_error_message_is_upstream_server():
    err = StreamInterrupt.from_server_message("上游流式错误", "context length exceeded")
    assert err.code == stream_errors.UPSTREAM_SERVER
    assert "context length exceeded" in str(err)


# ------------------------------------------------------------ Agent 运行时
_AGENT_TOOL = {
    "type": "function",
    "function": {"name": "search_knowledge_base", "description": "d",
                 "parameters": {"type": "object", "properties": {}}},
}


class _FakeResponse:
    status_code = 200

    def __init__(self, script):
        self.script = script

    async def aiter_lines(self):
        for item in self.script:
            yield "data: " + json.dumps(item, ensure_ascii=False)


class _FakeStreamCtx:
    def __init__(self, response):
        self.response = response

    async def __aenter__(self):
        return self.response

    async def __aexit__(self, *exc):
        return False


class _FakeClient:
    scripts: list[list] = []
    error: BaseException | None = None

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def stream(self, *args, **kwargs):
        if _FakeClient.error is not None:
            raise _FakeClient.error
        return _FakeStreamCtx(_FakeResponse(_FakeClient.scripts.pop(0)))


def test_agent_stream_error_object_raises_coded_interrupt(monkeypatch):
    from backend.services import agent as agent_mod

    _FakeClient.scripts = [[{"error": {"message": "model overloaded"}}]]
    _FakeClient.error = None
    monkeypatch.setattr(agent_mod.httpx, "AsyncClient", _FakeClient)

    async def scenario():
        async def on_delta(kind, text):
            return None
        await agent_mod.run_agent(
            messages=[{"role": "user", "content": "hi"}], tools=[_AGENT_TOOL],
            base="http://local", key="k", model="m", params={"max_tokens": 8},
            ctx={"cfg": {}}, on_delta=on_delta)

    import asyncio
    with pytest.raises(StreamInterrupt) as info:
        asyncio.run(scenario())
    assert info.value.code == stream_errors.UPSTREAM_SERVER
    assert "model overloaded" in str(info.value)


def test_agent_transport_error_stays_classifiable(monkeypatch):
    """Agent 路径不包装 httpx 异常，交给 chat_run 统一分类，这里确认类型没被吃掉。"""
    from backend.services import agent as agent_mod

    _FakeClient.scripts = []
    _FakeClient.error = httpx.ReadError("peer closed connection")
    monkeypatch.setattr(agent_mod.httpx, "AsyncClient", _FakeClient)

    async def scenario():
        async def on_delta(kind, text):
            return None
        await agent_mod.run_agent(
            messages=[{"role": "user", "content": "hi"}], tools=[_AGENT_TOOL],
            base="http://local", key="k", model="m", params={"max_tokens": 8},
            ctx={"cfg": {}}, on_delta=on_delta)

    import asyncio
    with pytest.raises(httpx.ReadError):
        asyncio.run(scenario())
    assert classify_stream_failure(httpx.ReadError("x")) == stream_errors.UPSTREAM_NETWORK


# ------------------------------------------------------------ ASGI SSE 真实路径
_DUMMY_TOOL = {
    "type": "function",
    "function": {"name": "search_knowledge_base", "description": "d",
                 "parameters": {"type": "object", "properties": {}}},
}


def _events(body: str) -> list[dict]:
    out = []
    for line in body.splitlines():
        if line.startswith("data:"):
            try:
                out.append(json.loads(line[5:].strip()))
            except Exception:
                continue
    return out


def _run_stream(client, token, monkeypatch, raiser, message="流中断测试"):
    from backend.application import chat_run as chat_mod
    from tests.conftest import auth

    monkeypatch.setattr(chat_mod.agent_runtime, "build_tools",
                        lambda ctx: [_DUMMY_TOOL])
    monkeypatch.setattr(chat_mod.agent_runtime, "run_agent", raiser)

    with client.stream("POST", "/api/chat/stream", headers=auth(token),
                       json={"message": message, "agent_mode": True}) as r:
        assert r.status_code == 200
        return _events("\n".join(r.iter_lines()))


def _last_done(events: list[dict]) -> dict:
    done = [e for e in events if e.get("type") == "done"]
    assert done, f"没有 done 事件：{events}"
    return done[-1]


def _error_event(events: list[dict]) -> dict:
    errs = [e for e in events if e.get("type") == "error"]
    assert errs, f"没有 error 事件：{events}"
    return errs[-1]


def test_sse_stream_interrupt_carries_network_code(client, admin_token, monkeypatch):
    async def boom(**kw):
        raise StreamInterrupt("上游 本地 m", httpx.ReadError("peer closed connection"))

    events = _run_stream(client, admin_token, monkeypatch, boom)
    err = _error_event(events)
    done = _last_done(events)
    assert err["code"] == stream_errors.UPSTREAM_NETWORK
    assert done["status"] == "error"
    assert done["error_code"] == stream_errors.UPSTREAM_NETWORK
    assert "连接中断" in done["error"] and "ReadError" in done["error"]
    assert done["message_id"] > 0


def test_sse_bare_transport_error_is_classified_and_redacted(client, admin_token, monkeypatch):
    async def boom(**kw):
        raise httpx.ConnectError("connect to http://127.0.0.1:9/v1 failed")

    events = _run_stream(client, admin_token, monkeypatch, boom)
    done = _last_done(events)
    assert done["status"] == "error"
    assert done["error_code"] == stream_errors.UPSTREAM_NETWORK
    assert "127.0.0.1:9" not in done["error"]
    assert "ConnectError" in done["error"]


def test_sse_unknown_failure_is_not_force_classified(client, admin_token, monkeypatch):
    async def boom(**kw):
        raise RuntimeError("内部意外")

    events = _run_stream(client, admin_token, monkeypatch, boom, message="未知异常测试")
    done = _last_done(events)
    assert done["status"] == "error"
    assert not done.get("error_code")
    assert "内部意外" in done["error"]


def test_sse_timeout_code_for_agent_path(client, admin_token, monkeypatch):
    async def boom(**kw):
        raise httpx.ReadTimeout("read timed out")

    events = _run_stream(client, admin_token, monkeypatch, boom, message="超时测试")
    done = _last_done(events)
    assert done["error_code"] == stream_errors.UPSTREAM_TIMEOUT
    assert "响应超时" in done["error"]