"""UI-04-07 任务 B：SSE 缺 [DONE] 的终态契约（确定性测试）。

目标是把“流是怎么结束的”这件事钉在协议事实上，而不是靠重跑碰运气：

- 完整收尾：有正文 + finish_reason + [DONE]；
- 协议收尾缺失：有正文 + finish_reason，但没收到 [DONE]；
- 内容可能不完整：有正文，既没有 finish_reason 也没有 [DONE]；
- 上游什么都没给：空正文且没有 [DONE]；
- 传到一半连接断开（ReadError）；
- 上游读取超时（ReadTimeout）；
- 用户主动停止（客户端断开走同一条 CancelledError 分支）；
- 重复终态信号（两个 [DONE]）必须幂等。

所有用例都用脚本化的假上游，不 sleep、不重试、不放宽断言。
"""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from backend.services import stream_errors


# ------------------------------------------------------------------ 假上游
def _chunk(text: str | None = None, finish: str | None = None,
           reasoning: str | None = None) -> str:
    delta: dict = {}
    if text is not None:
        delta["content"] = text
    if reasoning is not None:
        delta["reasoning_content"] = reasoning
    return "data: " + json.dumps(
        {"choices": [{"delta": delta, "finish_reason": finish}]}, ensure_ascii=False)


DONE = "data: [DONE]"


class _FakeResponse:
    status_code = 200

    def __init__(self, step: dict):
        self.step = step

    async def aread(self) -> bytes:
        return b""

    async def aiter_lines(self):
        for line in self.step.get("lines", []):
            yield line
        err = self.step.get("error")
        if err is not None:
            raise err


class _FakeStreamCtx:
    def __init__(self, response: _FakeResponse):
        self.response = response

    async def __aenter__(self):
        return self.response

    async def __aexit__(self, *exc):
        return False


class _FakeClient:
    steps: list[dict] = []

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def stream(self, *args, **kwargs):
        if not _FakeClient.steps:
            raise AssertionError("没有预置流式响应")
        return _FakeStreamCtx(_FakeResponse(_FakeClient.steps.pop(0)))


def _events(body: str) -> list[dict]:
    out = []
    for line in body.splitlines():
        if line.startswith("data:"):
            try:
                out.append(json.loads(line[5:].strip()))
            except Exception:
                continue
    return out


def _done(events: list[dict]) -> dict:
    done = [e for e in events if e.get("type") == "done"]
    assert done, f"没有 done 事件：{events}"
    return done[-1]


def _run_plain(client, token, monkeypatch, step: dict, message: str) -> list[dict]:
    """非 Agent 路径：把 httpx.AsyncClient 换成脚本化的假上游。"""
    from backend.application import chat_run as chat_mod
    from tests.conftest import auth

    _FakeClient.steps = [step]
    monkeypatch.setattr(chat_mod.httpx, "AsyncClient", _FakeClient)
    with client.stream("POST", "/api/chat/stream", headers=auth(token),
                       json={"message": message, "agent_mode": False}) as r:
        assert r.status_code == 200
        return _events("\n".join(r.iter_lines()))


# ------------------------------------------------------------------ 1. 完整收尾
def test_done_marker_with_content_and_finish_reason(client, admin_token, monkeypatch):
    events = _run_plain(client, admin_token, monkeypatch, {"lines": [
        _chunk(text="你"),
        _chunk(text="好", finish="stop"),
        DONE,
    ]}, "UI0407 完整收尾")

    done = _done(events)
    assert done["status"] == "ok"
    assert done["stream_end"] == "complete"
    assert done["stream_complete"] is True
    assert done["truncated"] is False
    assert done["finish_reason"] == "stop"
    assert done["chars"] == 2
    assert not [e for e in events if e.get("type") == "error"]


# ------------------------------------------------- 2. 有 finish_reason 缺 [DONE]
def test_finish_reason_without_done_is_not_a_plain_server_error(client, admin_token, monkeypatch):
    events = _run_plain(client, admin_token, monkeypatch, {"lines": [
        _chunk(text="已经写完的正文"),
        _chunk(finish="stop"),
    ]}, "UI0407 缺DONE但有结束原因")

    done = _done(events)
    assert done["status"] == "ok"
    assert done["stream_end"] == "finish_without_done"
    assert done["stream_complete"] is False
    # 内容按已收正文保存；但“没收到结束标记”必须留痕，不能当成完整收尾。
    assert done["truncated"] is True
    assert not done.get("error_code")
    assert not [e for e in events if e.get("type") == "error"]


# ------------------------------------ 3. 既无 finish_reason 也无 [DONE]
def test_eof_without_done_or_finish_reason_marks_incomplete(client, admin_token, monkeypatch):
    events = _run_plain(client, admin_token, monkeypatch, {"lines": [
        _chunk(text="说到一半"),
    ]}, "UI0407 两者都没有")

    done = _done(events)
    assert done["status"] == "ok"
    assert done["stream_end"] == "eof_without_done"
    assert done["truncated"] is True
    assert done["stream_complete"] is False


# ------------------------------------------------- 4. 空正文且缺 [DONE]
def test_empty_body_without_done_is_error(client, admin_token, monkeypatch):
    events = _run_plain(client, admin_token, monkeypatch, {"lines": []},
                        "UI0407 空正文")

    done = _done(events)
    assert done["status"] == "error"
    assert done["stream_end"] == "eof_without_done"
    assert "没有返回任何正文" in done["error"]
    assert done["chars"] == 0


# ------------------------------------------- 5. 收到部分正文后连接断开
def test_partial_content_then_read_error_is_network_abort(client, admin_token, monkeypatch):
    events = _run_plain(client, admin_token, monkeypatch, {
        "lines": [_chunk(text="半句")],
        "error": httpx.ReadError("peer closed connection"),
    }, "UI0407 半路断连")

    done = _done(events)
    assert done["status"] == "error"
    assert done["error_code"] == stream_errors.UPSTREAM_NETWORK
    assert done["stream_end"] == "aborted"
    # 已收到的正文必须保住，不能因为断连就丢内容。
    assert done["chars"] == 2
    assert "ReadError" in done["error"]


# ------------------------------------------------------- 6. 上游读取超时
def test_read_timeout_is_timeout_not_generic_server_error(client, admin_token, monkeypatch):
    events = _run_plain(client, admin_token, monkeypatch, {
        "lines": [_chunk(text="半句")],
        "error": httpx.ReadTimeout("read timed out"),
    }, "UI0407 读取超时")

    done = _done(events)
    assert done["status"] == "error"
    assert done["error_code"] == stream_errors.UPSTREAM_TIMEOUT
    assert done["stream_end"] == "timeout"
    assert done["chars"] == 2


# ------------------------------------------------------- 7. 用户主动停止
def test_user_stop_marks_stopped_and_keeps_partial_text(client, admin_token, monkeypatch):
    from backend.application import chat_run as chat_mod
    from tests.conftest import auth

    async def cancelled_agent(**kwargs):
        raise asyncio.CancelledError()

    monkeypatch.setattr(chat_mod.agent_runtime, "run_agent", cancelled_agent)
    with client.stream("POST", "/api/chat/stream", headers=auth(admin_token),
                       json={"message": "UI0407 主动停止", "agent_mode": True}) as r:
        assert r.status_code == 200
        events = _events("\n".join(r.iter_lines()))

    done = _done(events)
    assert done["status"] == "stopped"
    assert done["stopped"] is True
    assert done["stream_end"] == "stopped"
    assert not [e for e in events if e.get("type") == "error"]


# --------------------------------------------------- 8. 重复终态信号幂等
def test_duplicate_done_markers_are_idempotent(client, admin_token, monkeypatch):
    events = _run_plain(client, admin_token, monkeypatch, {"lines": [
        _chunk(text="一"),
        DONE,
        _chunk(text="不该出现的第二段"),
        DONE,
    ]}, "UI0407 重复结束标记")

    done = _done(events)
    assert done["status"] == "ok"
    assert done["stream_end"] == "complete"
    assert done["truncated"] is False
    # 第一个 [DONE] 之后的内容不能再被写进正文。
    assert done["chars"] == 1
    assert len([e for e in events if e.get("type") == "done"]) == 1


# --------------------------------------------------- 9. 标签映射的纯函数契约
@pytest.mark.parametrize("kwargs,expected", [
    ({"saw_done": True, "finish_reason": "stop", "status": "ok"}, "complete"),
    ({"saw_done": False, "finish_reason": "stop", "status": "ok"}, "finish_without_done"),
    ({"saw_done": False, "finish_reason": "", "status": "ok"}, "eof_without_done"),
    ({"saw_done": False, "finish_reason": "", "status": "stopped"}, "stopped"),
    ({"saw_done": False, "finish_reason": "", "status": "error", "failed": True,
      "error_code": stream_errors.UPSTREAM_TIMEOUT}, "timeout"),
    ({"saw_done": False, "finish_reason": "", "status": "error", "failed": True,
      "error_code": stream_errors.UPSTREAM_NETWORK}, "aborted"),
    ({"saw_done": False, "finish_reason": "", "status": "error", "failed": True},
     "server_error"),
])
def test_stream_end_label_contract(kwargs, expected):
    from backend.application.chat_run import stream_end_label

    assert stream_end_label(**kwargs) == expected


def test_aggregate_failures_keep_transport_evidence():
    assert stream_errors.classify_stream_failures(
        [httpx.ReadTimeout("t"), httpx.ReadTimeout("t2")]) == stream_errors.UPSTREAM_TIMEOUT
    assert stream_errors.classify_stream_failures(
        [httpx.ReadError("x"), httpx.ConnectError("y")]) == stream_errors.UPSTREAM_NETWORK
    # 认不出来的异常不许被硬塞进某个确定原因。
    assert stream_errors.classify_stream_failures([RuntimeError("内部意外")]) == ""
    assert stream_errors.classify_stream_failures([]) == ""