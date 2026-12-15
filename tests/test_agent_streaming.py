"""P0-2: 默认 Agent 真实流式协议测试。

用假 HTTP 流验证 SSE 聚合、正文增量回调、工具调用分片和错误路径；
真实本地模型验收在隔离环境脚本中完成，不能用这些用例替代。
"""
from __future__ import annotations

import asyncio
import json

import pytest

from backend.services import agent


class FakeResponse:
    status_code = 200

    def __init__(self, script):
        self.script = script

    async def aiter_lines(self):
        for item in self.script:
            if isinstance(item, (int, float)):
                await asyncio.sleep(item)
                continue
            yield "data: " + json.dumps(item, ensure_ascii=False)
        yield "data: [DONE]"


class FakeStreamCtx:
    def __init__(self, response):
        self.response = response

    async def __aenter__(self):
        return self.response

    async def __aexit__(self, *exc):
        return False


class FakeClient:
    scripts: list[list] = []

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def stream(self, *args, **kwargs):
        if not FakeClient.scripts:
            raise AssertionError("没有预置流式响应")
        return FakeStreamCtx(FakeResponse(FakeClient.scripts.pop(0)))


def _chunk(content=None, reasoning=None, tool=None, finish=None):
    delta = {}
    if content is not None:
        delta["content"] = content
    if reasoning is not None:
        delta["reasoning_content"] = reasoning
    if tool is not None:
        delta["tool_calls"] = tool
    return {"choices": [{"delta": delta, "finish_reason": finish}]}


def _tool_chunks(idx, call_id, name, args_parts):
    out = [{"choices": [{"delta": {"tool_calls": [
        {"index": idx, "id": call_id, "type": "function",
         "function": {"name": name, "arguments": args_parts[0]}}]}}]}]
    for part in args_parts[1:]:
        out.append({"choices": [{"delta": {"tool_calls": [
            {"index": idx, "function": {"arguments": part}}]}}]})
    return out


def test_plain_agent_stream_has_multiple_content_deltas(monkeypatch):
    FakeClient.scripts = [[
        _chunk(reasoning="先想"),
        _chunk(content="你"),
        _chunk(content="好"),
        _chunk(content="，世界"),
        {"choices": [{"delta": {}, "finish_reason": "stop"}],
         "usage": {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7}},
    ]]
    monkeypatch.setattr(agent.httpx, "AsyncClient", FakeClient)
    got = []

    async def on_delta(kind, text):
        got.append((kind, text))

    async def scenario():
        return await agent.run_agent(
            messages=[{"role": "user", "content": "hi"}], tools=[],
            base="http://local", key="k", model="m", params={"max_tokens": 8},
            ctx={"cfg": {}}, on_delta=on_delta)

    result = asyncio.run(scenario())
    assert result["content"] == "你好，世界"
    assert [t for k, t in got if k == "content"] == ["你", "好", "，世界"]
    assert got[0] == ("reasoning", "先想")
    assert result["usage"]["total_tokens"] == 7


def test_agent_stream_tool_call_then_final_content(monkeypatch):
    FakeClient.scripts = [[
        _chunk(reasoning="要查"),
        *_tool_chunks(0, "call_1", "kb_search", ['{"q":', '"x"}']),
        {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
    ], [
        _chunk(content="最终"),
        _chunk(content="回答"),
    ]]
    monkeypatch.setattr(agent.httpx, "AsyncClient", FakeClient)
    seen = []

    async def fake_tool(name, args, ctx):
        seen.append((name, args))
        return {"ok": True, "text": "工具结果", "count": 1, "sources": []}

    monkeypatch.setattr(agent, "_execute_tool", fake_tool)
    got = []

    async def on_delta(kind, text):
        got.append((kind, text))

    async def scenario():
        return await agent.run_agent(
            messages=[{"role": "user", "content": "hi"}],
            tools=[{"type": "function", "function": {"name": "kb_search",
                                                     "description": "d",
                                                     "parameters": {"type": "object"}}}],
            base="http://local", key="k", model="m", params={}, ctx={"cfg": {}},
            on_delta=on_delta)

    result = asyncio.run(scenario())
    assert seen == [("kb_search", {"q": "x"})]
    assert result["content"] == "最终回答"
    assert result["used_tools"] is True
    # 工具调用参数不能进入用户可见正文
    assert [t for k, t in got if k == "content"] == ["最终", "回答"]
    assert all("q" not in t for k, t in got if k == "content")


def test_agent_stream_multiple_tool_rounds(monkeypatch):
    FakeClient.scripts = [[
        *_tool_chunks(0, "c1", "first", ['{}']),
    ], [
        *_tool_chunks(0, "c2", "second", ['{}']),
    ], [
        _chunk(content="完成"),
    ]]
    monkeypatch.setattr(agent.httpx, "AsyncClient", FakeClient)
    calls = []

    async def fake_tool(name, args, ctx):
        calls.append(name)
        return {"ok": True, "text": name, "count": 1, "sources": []}

    monkeypatch.setattr(agent, "_execute_tool", fake_tool)

    async def scenario():
        return await agent.run_agent(
            messages=[{"role": "user", "content": "hi"}],
            tools=[{"type": "function", "function": {"name": "first",
                                                     "parameters": {"type": "object"}}}],
            base="http://local", key="k", model="m", params={}, ctx={"cfg": {}},
            on_delta=lambda kind, text: asyncio.sleep(0))

    result = asyncio.run(scenario())
    assert calls == ["first", "second"]
    assert result["content"] == "完成"
    assert len([t for t in result["trace"] if t.get("tool")]) == 2


def test_stream_mid_error_raises():
    async def lines():
        yield 'data: {"choices":[{"delta":{"content":"半句"}}]}'
        yield 'data: {"error":{"message":"upstream reset"}}'
        yield "data: [DONE]"

    got = []

    async def on_delta(kind, text):
        got.append(text)

    async def scenario():
        return await agent._consume_openai_stream(lines(), on_delta)

    with pytest.raises(RuntimeError, match="upstream reset"):
        asyncio.run(scenario())
    assert got == ["半句"]


def test_stream_without_done_marks_incomplete():
    async def lines():
        yield 'data: {"choices":[{"delta":{"content":"半句"}}]}'
        yield 'data: {"choices":[{"delta":{},"finish_reason":"length"}]}'

    got = []

    async def on_delta(kind, text):
        got.append(text)

    async def scenario():
        return await agent._consume_openai_stream(lines(), on_delta)

    result = asyncio.run(scenario())
    assert result["message"]["content"] == "半句"
    assert result["finish_reason"] == "length"
    assert result["stream_complete"] is False
    assert got == ["半句"]


def test_stream_cancel_stops_upstream(monkeypatch):
    FakeClient.scripts = [[
        _chunk(content="一"), 0.01, _chunk(content="二"), 5.0, _chunk(content="三"),
    ]]
    monkeypatch.setattr(agent.httpx, "AsyncClient", FakeClient)
    got = []

    async def on_delta(kind, text):
        got.append(text)

    async def scenario():
        task = asyncio.create_task(agent.run_agent(
            messages=[{"role": "user", "content": "hi"}], tools=[],
            base="http://local", key="k", model="m", params={}, ctx={"cfg": {}},
            on_delta=on_delta))
        await asyncio.sleep(0.15)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert got[:2] == ["一", "二"]
    assert "三" not in got


def test_agent_fallback_in_context_streams_single_round(monkeypatch):
    """半自主材料已预置时，首轮直接流式，不再发第二次非流式请求。"""
    FakeClient.scripts = [[
        _chunk(reasoning="先想一点"), 0.02, _chunk(reasoning="再想一点"),
        0.02, _chunk(content="答案"), 0.2, _chunk(content="继续"),
    ]]
    monkeypatch.setattr(agent.httpx, "AsyncClient", FakeClient)
    got = []
    stamps = []
    loop_start = [0.0]

    async def on_delta(kind, text):
        got.append((kind, text))
        stamps.append(asyncio.get_running_loop().time() - loop_start[0])

    async def fallback():
        return {"steps": [{"tool": "search_web", "status": "skip"}],
                "prompt": "材料已经在 system 里"}

    async def scenario():
        loop_start[0] = asyncio.get_running_loop().time()
        return await agent.run_agent(
            messages=[{"role": "system", "content": "材料已经在 system 里"},
                      {"role": "user", "content": "hi"}],
            tools=[{"type": "function", "function": {"name": "read_attachments"}}],
            base="http://local", key="k", model="m", params={}, ctx={"cfg": {}},
            fallback=fallback, fallback_in_context=True, on_delta=on_delta)

    result = asyncio.run(scenario())
    assert result["plan"] == "semi"
    assert result["content"] == "答案继续"
    assert result["fallback"]["steps"][0]["tool"] == "search_web"
    assert not FakeClient.scripts, "不应再发起第二次上游请求"
    assert [t for k, t in got if k == "reasoning"] == ["先想一点再想一点"]
    assert [t for k, t in got if k == "content"] == ["答案", "继续"]
    first_content = next(i for i, (k, _) in enumerate(got) if k == "content")
    assert stamps[first_content] < stamps[-1], "首个正文应在流结束前到达"
