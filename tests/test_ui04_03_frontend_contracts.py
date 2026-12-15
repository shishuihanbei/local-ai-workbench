"""UI-04-03 前端契约：同步互斥、客户端幂等键与 done.status 消费。"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GEN = ROOT / "frontend" / "generation.js"


def _text() -> str:
    return GEN.read_text(encoding="utf-8")


def _code(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


def test_send_wrapper_marks_in_flight_before_any_await():
    text = _code(_text())
    wrapper = text.split("function sendMessage(text, opts = {})", 1)[1]
    wrapper = wrapper.split("async function sendMessageInner", 1)[0]
    assert "if (S.stream || S.sending)" in wrapper
    assert "S.sending = true" in wrapper
    assert "await " not in wrapper.split("S.sending = true", 1)[0]


def test_request_carries_client_request_id():
    text = _text()
    assert "clientRequestId" in text
    assert "client_request_id: clientRequestId" in text
    assert "crypto.randomUUID" in text


def test_error_event_waits_for_terminal_done():
    text = _text()
    assert "pendingError = streamError" in text
    assert "if (!done && pendingError) throw pendingError" in text
    assert "doneStatus = String(evt.status" in text
    assert "doneFinish = String(evt.finish_reason" in text
    assert "doneTruncated = !!evt.truncated" in text


def test_ui_does_not_call_every_done_completed():
    text = _text()
    assert 'doneStatus !== "ok" && doneStatus !== "stopped"' in text
    assert "回答已截断" in text
    assert 'doneStatus === "stopped" ? "已停止"' in text


def test_retry_and_regenerate_respect_sending_gate():
    text = _text()
    assert text.count("if (S.stream || S.sending)") >= 3
    assert text.count('if (S.stream || S.sending) return toast("正在生成，请稍候")') >= 2


def test_persisted_truncated_answer_keeps_visible_warning():
    conv = (ROOT / "frontend" / "conversations.js").read_text(encoding="utf-8")
    messages = (ROOT / "frontend" / "messages.js").read_text(encoding="utf-8")
    assert 'truncated: !!meta.truncated || String(meta.finish_reason || "") === "length"' in conv
    assert "opts.truncated" in messages
    assert "回答因长度限制被截断" in messages
    assert "回答已截断" in messages
