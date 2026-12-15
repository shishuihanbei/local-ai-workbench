"""UI-04-05 Agent 终态契约：stub 上游流 + 真实 Agent 聚合 / 工具执行 / 终态判定。

这里的「stub 上游」只负责吐 SSE 字节，聚合、工具执行、终态判定、落库口径
全部走真实代码路径；真实 8B 模型的同类验收在 run_agent_matrix.py 里单独记录，
两者不能互相替代。
"""
from __future__ import annotations

import asyncio
import json

import pytest

from backend.application.chat_run import resolve_terminal_state
from backend.services import agent as agent_mod


class _ScriptedResponse:
    status_code = 200

    def __init__(self, script, with_done=True):
        self.script = script
        self.with_done = with_done

    async def aiter_lines(self):
        for item in self.script:
            yield "data: " + json.dumps(item, ensure_ascii=False)
        if self.with_done:
            yield "data: [DONE]"


class _Ctx:
    def __init__(self, response):
        self.response = response

    async def __aenter__(self):
        return self.response

    async def __aexit__(self, *exc):
        return False


class _Client:
    script: list = []
    with_done = True

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def stream(self, *args, **kwargs):
        return _Ctx(_ScriptedResponse(_Client.script, _Client.with_done))


def _chunk(content=None, reasoning=None, tool=None, finish=None):
    delta = {}
    if content is not None:
        delta["content"] = content
    if reasoning is not None:
        delta["reasoning_content"] = reasoning
    if tool is not None:
        delta["tool_calls"] = tool
    return {"choices": [{"delta": delta, "finish_reason": finish}]}


def _tool_call(name, args="{}", call_id="call_1"):
    return {"choices": [{"delta": {"tool_calls": [
        {"index": 0, "id": call_id, "type": "function",
         "function": {"name": name, "arguments": args}}]}}]}


def _run_agent(monkeypatch, script, with_done=True, tools=None):
    _Client.script = script
    _Client.with_done = with_done
    monkeypatch.setattr(agent_mod.httpx, "AsyncClient", _Client)

    async def scenario():
        got = []

        async def on_delta(kind, text):
            got.append((kind, text))

        result = await agent_mod.run_agent(
            messages=[{"role": "user", "content": "问"}],
            tools=tools if tools is not None else [],
            base="http://stub", key="k", model="stub-model",
            params={"max_tokens": 64}, ctx={"cfg": {}, "body": None}, on_delta=on_delta)
        return result, got

    return asyncio.run(scenario())


def test_stream_without_done_is_not_complete(monkeypatch):
    result, _ = _run_agent(monkeypatch, [
        _chunk(content="半截回答"),
        _chunk(finish="length"),
    ], with_done=False)
    assert result["content"] == "半截回答"
    assert result["stream_complete"] is False
    status, err, truncated = resolve_terminal_state(
        status="ok", content=result["content"], reasoning=result["reasoning"],
        finish_reason=result["finish_reason"], stream_complete=result["stream_complete"])
    assert status == "ok" and truncated is True


def test_content_filter_finish_reason_is_error_not_completed():
    status, err, _ = resolve_terminal_state(
        status="ok", content="半句", reasoning="", finish_reason="content_filter",
        stream_complete=True)
    assert status == "error" and "内容过滤" in err


def test_unknown_tool_failure_is_recorded_and_answer_continues(monkeypatch):
    """模型调用不存在的工具：工具结果回灌，trace 标 error，最终正文照常收尾。"""
    result, got = _run_agent(monkeypatch, [
        _tool_call("no_such_tool_ui0405"),
        _chunk(finish="tool_calls"),
        _chunk(content="工具不可用，我直接回答。"),
        _chunk(finish="stop"),
    ])
    assert result["used_tools"] is True
    assert result["content"] == "工具不可用，我直接回答。"
    assert result["finish_reason"] == "stop"
    failed = [t for t in result["trace"] if t["status"] == "error"]
    assert failed and failed[0]["tool"] == "no_such_tool_ui0405"
    assert "未知工具" in (failed[0]["error"] or "")


def test_tool_failure_with_empty_answer_stays_error(monkeypatch):
    """工具失败后模型一个字都没说：不能被当成正常完成。"""
    result, _ = _run_agent(monkeypatch, [
        _tool_call("no_such_tool_ui0405"),
        _chunk(finish="tool_calls"),
        _chunk(content=""),
        _chunk(finish="stop"),
    ])
    status, err, _ = resolve_terminal_state(
        status="ok", content=result["content"], reasoning=result["reasoning"],
        finish_reason=result["finish_reason"], stream_complete=result["stream_complete"])
    assert status == "error"
    assert "没有返回任何正文" in err


def test_user_stop_status_is_preserved():
    assert resolve_terminal_state(status="stopped", content="部分", reasoning="",
                                  finish_reason="stop",
                                  stream_complete=False)[0] == "stopped"


@pytest.mark.parametrize("status", ["error", "moderation_blocked"])
def test_agent_failure_statuses_stay_failure(status):
    assert resolve_terminal_state(status=status, content="有正文", reasoning="",
                                  finish_reason="",
                                  stream_complete=False)[0] == status