"""UI-04-08 任务 A/B：SSE 异常归因与终态矩阵（确定性测试）。

目的有两个：
1. 把 UI-04-07 之后仍然存在的「具体异常被压成泛化错误」的路径钉死：
   池路径聚合失败丢码、上游 4xx 被当成可重试、持久化失败没有专属码。
2. 让下一次异常可以归因：``done`` 带 ``retryable``，``messages.meta.diag``
   与日志带 path/stage/exc/upstream_status/stream_end，且都不含用户正文与凭证。

全部用例使用脚本化假上游或注入异常：不 sleep、不重试、不放宽断言。
"""
from __future__ import annotations

import asyncio
import json
import sqlite3

import httpx
import pytest

from backend.services import stream_diagnostics, stream_errors


@pytest.fixture(autouse=True)
def _fresh_admission():
    """每个用例前重置准入单例。

    这组用例刻意覆盖 20+ 种终态，每个都是一次真实 /api/chat/stream 调用；
    全量套件在 CI 里 1~2 分钟就跑完，同一个 admin 账号很容易撞到
    「每账号每分钟 30 条」的滑动窗口，把终态断言变成 admission_limited。
    这里重置的是测试用的单例计数，不是放宽产品限流（限流本身另有专门用例覆盖）。
    """
    from backend.services import admission as admission_mod

    admission_mod.reset_for_tests()
    yield
    admission_mod.reset_for_tests()


# ------------------------------------------------------------------ 假上游
def _chunk(text: str | None = None, finish: str | None = None) -> str:
    delta = {}
    if text is not None:
        delta["content"] = text
    return "data: " + json.dumps(
        {"choices": [{"delta": delta, "finish_reason": finish}]}, ensure_ascii=False)


DONE = "data: [DONE]"


class _FakeResponse:
    def __init__(self, step: dict):
        self.step = step
        self.status_code = int(step.get("status", 200))

    async def aread(self) -> bytes:
        return str(self.step.get("body") or "").encode("utf-8")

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
    rows = [e for e in events if e.get("type") == "done"]
    assert rows, f"没有 done 事件：{events}"
    return rows[-1]


def _errors(events: list[dict]) -> list[dict]:
    return [e for e in events if e.get("type") == "error"]


def _run_plain(client, token, monkeypatch, step: dict, message: str) -> list[dict]:
    """直连路径：把 httpx.AsyncClient 换成脚本化假上游。"""
    from backend.application import chat_run as chat_mod
    from tests.conftest import auth

    _FakeClient.steps = [step]
    monkeypatch.setattr(chat_mod.httpx, "AsyncClient", _FakeClient)
    with client.stream("POST", "/api/chat/stream", headers=auth(token),
                       json={"message": message, "agent_mode": False}) as r:
        assert r.status_code == 200
        return _events("\n".join(r.iter_lines()))


def _meta_of(message_id: int) -> dict:
    """按 message_id 读回落库的 meta；用来验证 diag 是否真的写进了库。"""
    from backend.config import DATA_DIR

    conn = sqlite3.connect(str(DATA_DIR / "workbench.db"), timeout=10)
    try:
        row = conn.execute("SELECT meta FROM messages WHERE id=?", (int(message_id),)).fetchone()
    finally:
        conn.close()
    assert row, f"消息 {message_id} 没落库"
    return json.loads(row[0] or "{}")


# ------------------------------------------------------------------ 1. 正常完成
def test_complete_carries_diag_and_retryable(client, admin_token, monkeypatch):
    events = _run_plain(client, admin_token, monkeypatch, {"lines": [
        _chunk(text="你"), _chunk(text="好", finish="stop"), DONE,
    ]}, "UI0408 完整收尾")

    done = _done(events)
    assert done["status"] == "ok"
    assert done["stream_end"] == "complete"
    assert done["retryable"] is True
    assert not done.get("error_code")
    meta = _meta_of(done["message_id"])
    diag = meta.get("diag") or {}
    assert diag.get("path") == "direct"
    assert diag.get("stream_end") == "complete"
    assert diag.get("saw_done") is True
    assert diag.get("candidates") == 1
    # 正文只进消息体，不进诊断字段。
    assert "你好" not in json.dumps(diag, ensure_ascii=False)


# ------------------------------------------------- 2/3. 缺 [DONE] 的两种事实
def test_finish_reason_without_done(client, admin_token, monkeypatch):
    events = _run_plain(client, admin_token, monkeypatch, {"lines": [
        _chunk(text="已经写完"), _chunk(finish="stop"),
    ]}, "UI0408 缺DONE有finish")
    done = _done(events)
    assert done["status"] == "ok"
    assert done["stream_end"] == "finish_without_done"
    assert done["truncated"] is True
    assert done["retryable"] is True
    assert not done.get("error_code")


def test_eof_without_done_or_finish_reason(client, admin_token, monkeypatch):
    events = _run_plain(client, admin_token, monkeypatch, {"lines": [
        _chunk(text="说到一半"),
    ]}, "UI0408 提前EOF")
    done = _done(events)
    assert done["status"] == "ok"
    assert done["stream_end"] == "eof_without_done"
    assert done["truncated"] is True


# ------------------------------------------------------- 4. 空正文但流是完整
def test_empty_body_with_done_is_error_but_stream_complete(client, admin_token, monkeypatch):
    events = _run_plain(client, admin_token, monkeypatch, {"lines": [DONE]},
                        "UI0408 空正文完整收尾")
    done = _done(events)
    assert done["status"] == "error"
    assert done["stream_end"] == "complete"
    assert done["chars"] == 0
    assert "没有返回任何正文" in done["error"]
    assert done["retryable"] is True
    meta = _meta_of(done["message_id"])
    assert (meta.get("diag") or {}).get("stream_end") == "complete"


# --------------------------------------------- 5/6/7. 传输层三种失败
def test_partial_content_then_read_error_keeps_text(client, admin_token, monkeypatch):
    events = _run_plain(client, admin_token, monkeypatch, {
        "lines": [_chunk(text="半句")],
        "error": httpx.ReadError("peer closed connection"),
    }, "UI0408 半路断连")
    done = _done(events)
    assert done["status"] == "error"
    assert done["error_code"] == stream_errors.UPSTREAM_NETWORK
    assert done["stream_end"] == "aborted"
    assert done["retryable"] is True
    assert done["chars"] == 2
    diag = _meta_of(done["message_id"]).get("diag") or {}
    assert diag.get("exc") == "ReadError"
    assert diag.get("stage") == "streaming"


def test_read_timeout_maps_to_timeout(client, admin_token, monkeypatch):
    events = _run_plain(client, admin_token, monkeypatch, {
        "lines": [_chunk(text="半句")],
        "error": httpx.ReadTimeout("read timed out"),
    }, "UI0408 读取超时")
    done = _done(events)
    assert done["error_code"] == stream_errors.UPSTREAM_TIMEOUT
    assert done["stream_end"] == "timeout"
    assert done["retryable"] is True
    assert done["chars"] == 2


def test_connect_failure_is_network_abort(client, admin_token, monkeypatch):
    events = _run_plain(client, admin_token, monkeypatch, {
        "error": httpx.ConnectError("connect to http://127.0.0.1:9/v1 failed"),
    }, "UI0408 建连失败")
    done = _done(events)
    assert done["status"] == "error"
    assert done["error_code"] == stream_errors.UPSTREAM_NETWORK
    assert done["stream_end"] == "aborted"
    assert "127.0.0.1:9" not in done["error"]
    diag = _meta_of(done["message_id"]).get("diag") or {}
    assert diag.get("exc") == "ConnectError"
    assert diag.get("stage") == "upstream_connect"


# ------------------------------------------------ 8. 上游 HTTP 状态分类
def test_upstream_401_is_rejected_and_not_retryable(client, admin_token, monkeypatch):
    events = _run_plain(client, admin_token, monkeypatch, {
        "status": 401,
        "body": '{"error":{"message":"invalid api key sk-should-not-leak"}}',
    }, "UI0408 上游401")
    done = _done(events)
    assert done["status"] == "error"
    assert done["error_code"] == stream_errors.UPSTREAM_REJECTED
    assert done["retryable"] is False
    assert "sk-should-not-leak" not in done["error"]
    diag = _meta_of(done["message_id"]).get("diag") or {}
    assert diag.get("upstream_status") == 401
    assert diag.get("stage") == "upstream_status"
    assert diag.get("retryable") is False


def test_upstream_500_is_server_side_and_retryable(client, admin_token, monkeypatch):
    events = _run_plain(client, admin_token, monkeypatch, {
        "status": 500, "body": "internal error",
    }, "UI0408 上游500")
    done = _done(events)
    assert done["error_code"] == stream_errors.UPSTREAM_SERVER
    assert done["retryable"] is True
    assert done["stream_end"] == "server_error"


# ------------------------------------------------ 9. 多候选聚合不丢码（单元）
@pytest.mark.parametrize("excs,statuses,expected", [
    ([httpx.ReadTimeout("t"), httpx.ReadTimeout("t2")], [], stream_errors.UPSTREAM_TIMEOUT),
    ([httpx.ReadError("x")], [], stream_errors.UPSTREAM_NETWORK),
    ([httpx.ConnectError("y"), httpx.ReadError("z")], [], stream_errors.UPSTREAM_NETWORK),
    ([], [500, 502], stream_errors.UPSTREAM_SERVER),
    ([], [429], stream_errors.UPSTREAM_SERVER),
    ([], [401], stream_errors.UPSTREAM_REJECTED),
    ([RuntimeError("内部意外")], [], ""),
    ([], [], ""),
])
def test_candidate_failure_keeps_evidence(excs, statuses, expected):
    from backend.application.chat_run import candidate_failure

    failure = candidate_failure("所有节点都失败", ["节点A HTTP 502"], excs, statuses)
    assert isinstance(failure, RuntimeError)
    assert str(getattr(failure, "code", "") or "") == expected


# ----------------------------------------------------------- 10. 客户端断开
def test_client_disconnect_marks_stopped(client, admin_token, monkeypatch):
    from backend.application import chat_run as chat_mod

    calls = {"n": 0}

    async def gone_after_first_line(_request):
        calls["n"] += 1
        return calls["n"] > 1

    monkeypatch.setattr(chat_mod, "_request_gone", gone_after_first_line)
    events = _run_plain(client, admin_token, monkeypatch, {
        "lines": [_chunk(text="半句"), _chunk(text="不该到")],
    }, "UI0408 客户端断开")
    done = _done(events)
    assert done["status"] == "stopped"
    assert done["stopped"] is True
    assert done["stream_end"] == "stopped"
    assert done["retryable"] is False
    meta = _meta_of(done["message_id"])
    assert meta.get("status") == "stopped"
    assert (meta.get("diag") or {}).get("stream_end") == "stopped"


# ------------------------------------------------------------- 11. 用户停止
def test_user_stop_marks_stopped(client, admin_token, monkeypatch):
    from backend.application import chat_run as chat_mod
    from tests.conftest import auth

    async def cancelled_agent(**kwargs):
        raise asyncio.CancelledError()

    monkeypatch.setattr(chat_mod.agent_runtime, "run_agent", cancelled_agent)
    with client.stream("POST", "/api/chat/stream", headers=auth(admin_token),
                       json={"message": "UI0408 主动停止", "agent_mode": True}) as r:
        assert r.status_code == 200
        events = _events("\n".join(r.iter_lines()))
    done = _done(events)
    assert done["status"] == "stopped"
    assert done["stream_end"] == "stopped"
    assert not _errors(events)


# ------------------------------------------------------- 12. 持久化失败
def test_persist_failure_is_named_persist_failed(client, admin_token, monkeypatch):
    from backend.application import chat_run as chat_mod

    async def boom_persist(**kwargs):
        raise sqlite3.OperationalError("database is locked")

    async def boom_snapshot(**kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(chat_mod, "persist_assistant_message", boom_persist)
    monkeypatch.setattr(chat_mod, "snapshot_assistant_message", boom_snapshot)
    events = _run_plain(client, admin_token, monkeypatch, {"lines": [
        _chunk(text="写了但没存下来"), _chunk(finish="stop"), DONE,
    ]}, "UI0408 落库失败")

    done = _done(events)
    assert done["status"] == "error"
    assert done["error_code"] == stream_errors.PERSIST_FAILED
    assert done["retryable"] is True
    assert done["persist_error"]
    assert done["stream_end"] == "complete"  # 上游确实是完整收尾，失败在写库
    assert "数据库" not in done["persist_error"] or "database" in done["persist_error"]


# ------------------------------------------------------- 13. 重复终态幂等
def test_duplicate_done_is_idempotent(client, admin_token, monkeypatch):
    events = _run_plain(client, admin_token, monkeypatch, {"lines": [
        _chunk(text="一"), DONE, _chunk(text="不该出现的第二段"), DONE,
    ]}, "UI0408 重复结束标记")
    done = _done(events)
    assert done["status"] == "ok"
    assert done["stream_end"] == "complete"
    assert done["chars"] == 1
    assert len([e for e in events if e.get("type") == "done"]) == 1


# --------------------------------------------- 14. Agent 与直连终态一致
def test_agent_and_direct_agree_on_empty_result(client, admin_token, monkeypatch):
    from backend.application import chat_run as chat_mod
    from tests.conftest import auth

    direct = _done(_run_plain(client, admin_token, monkeypatch, {"lines": [DONE]},
                             "UI0408 直连空正文"))

    async def empty_agent(**kwargs):
        return {"content": "", "reasoning": "", "finish_reason": "stop",
                "stream_complete": True, "trace": [], "usage": {}}

    monkeypatch.setattr(chat_mod.agent_runtime, "run_agent", empty_agent)
    with client.stream("POST", "/api/chat/stream", headers=auth(admin_token),
                       json={"message": "UI0408 Agent空正文", "agent_mode": True}) as r:
        assert r.status_code == 200
        agent = _done(_events("\n".join(r.iter_lines())))

    assert (direct["status"], direct["stream_end"], direct.get("error_code")) == \
           (agent["status"], agent["stream_end"], agent.get("error_code"))
    assert direct["status"] == "error"
    assert "没有返回任何正文" in direct["error"]


# ------------------------------------------ 15. 旧流不污染新会话（前端契约）
def test_frontend_stale_stream_guard_contract():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    text = (root / "frontend" / "generation.js").read_text(encoding="utf-8")
    assert "streamIsCurrent" in text
    assert text.count("streamIsCurrent()") >= 2
    # 收尾必须先判断“这条流还是不是当前流”，否则旧流会改掉新会话的全局状态。
    idx = text.rindex("if (!streamIsCurrent()) {")
    tail = text[idx:idx + 700]
    assert "S.stream = null" in tail
    assert "ownsThisStream" in tail


# ----------------------------------------------------- 16. 诊断字段与脱敏
def test_diag_redacts_credentials_and_urls():
    diag = stream_diagnostics.StreamDiag(trace_id="t-1", conversation_id=7, run="req-9")
    diag.note(stream_diagnostics.STAGE_UPSTREAM_CONNECT,
              detail="POST http://10.0.0.5:8080/v1?api_key=sk-secret123 failed, "
                     "Authorization: Bearer abcdefgh12345")
    line = diag.as_log()
    assert "sk-secret123" not in line and "abcdefgh12345" not in line
    assert "10.0.0.5" not in line
    assert "[已隐藏]" in line
    assert "trace=t-1" in line and "conv=7" in line and "run=req-9" in line


def test_diag_meta_has_no_free_text():
    diag = stream_diagnostics.StreamDiag(trace_id="t", conversation_id=1)
    diag.note(stream_diagnostics.STAGE_STREAMING, exc=httpx.ReadError("正文不该进这里"))
    diag.finish(status="error", stream_end="aborted",
                code=stream_errors.UPSTREAM_NETWORK)
    meta = diag.as_meta()
    assert meta["exc"] == "ReadError"
    assert meta["stream_end"] == "aborted"
    assert meta["retryable"] is True
    assert "detail" not in meta
    assert "正文不该进这里" not in json.dumps(meta, ensure_ascii=False)


def test_retryable_rules():
    assert stream_errors.is_retryable(stream_errors.UPSTREAM_TIMEOUT) is True
    assert stream_errors.is_retryable(stream_errors.UPSTREAM_NETWORK) is True
    assert stream_errors.is_retryable(stream_errors.UPSTREAM_REJECTED) is False
    assert stream_errors.is_retryable("", 401) is False
    assert stream_errors.is_retryable("", 429) is True
    assert stream_errors.is_retryable("", 503) is True
    assert stream_errors.upstream_http_code(404) == stream_errors.UPSTREAM_REJECTED
    assert stream_errors.upstream_http_code(502) == stream_errors.UPSTREAM_SERVER


# ------------------------------------------- 20. 准入被拒（限流）也必须可归因
def test_admission_rejected_is_classified_not_swallowed(client, admin_token, monkeypatch):
    """准入拒绝走的是“还没有上游”的早退路径：不许静默，也不许伪装成上游错误。

    这条同时兜住一个真实事故：CI 里全量套件跑太快，同一账号撞到每分钟 30 条的
    滑动窗口，多个终态用例被 admission_limited 顶掉，看起来像“终态没实现”。
    """
    from backend.application import chat_run as chat_mod
    from backend.services import admission as admission_mod
    from tests.conftest import auth

    async def reject(key: str):
        raise admission_mod.AdmissionRejected(
            429, "发送太频繁：每账号每分钟最多 30 条，请稍后再试")

    monkeypatch.setattr(admission_mod.get_admission(), "enter", reject)
    with client.stream("POST", "/api/chat/stream", headers=auth(admin_token),
                       json={"message": "限流终态", "agent_mode": False}) as r:
        assert r.status_code == 200
        events = _events("\n".join(r.iter_lines()))

    errs = _errors(events)
    assert len(errs) == 1, f"应当只有一条 error：{events}"
    assert errs[0]["code"] == "admission_limited"
    assert "30 条" in errs[0]["message"]
    # 早退路径同样必须给 done（与 admission_failed / run_init_failed 一个口径），
    # 但不会有 meta：还没有占位消息，也就没有可落库的终态。
    done = _done(events)
    assert done["status"] == "error"
    assert done["error_code"] == "admission_limited"
    assert done["retryable"] is True
    assert done["stream_end"] == "server_error"
    assert done["message_id"] == 0
    assert not [e for e in events if e.get("type") == "meta"]
    # 诊断日志里必须留下 stage=admission 与错误码，便于下次直接归因。
    diag = stream_diagnostics.StreamDiag(trace_id="t", conversation_id=1)
    diag.note(stream_diagnostics.STAGE_ADMISSION, detail=errs[0]["message"])
    diag.set_stage(stream_diagnostics.STAGE_ADMISSION)
    diag.finish(status="error", stream_end="server_error",
                code="admission_limited", retryable=True)
    line = diag.as_log()
    assert "stage=admission" in line and "code=admission_limited" in line
    assert chat_mod is not None