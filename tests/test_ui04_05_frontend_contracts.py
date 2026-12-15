"""UI-04-05 前端契约：SSE error_code 必须被消费，历史消息也要显示同一终态口径。"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GEN = ROOT / "frontend" / "generation.js"
CONV = ROOT / "frontend" / "conversations.js"
MSG = ROOT / "frontend" / "messages.js"


def _code(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


def test_error_code_maps_to_stable_kinds():
    text = _code(GEN)
    assert "function kindFromCode(code)" in text
    assert 'if (c === "upstream_network") return "network";' in text
    assert 'if (c === "upstream_timeout") return "timeout";' in text
    assert 'if (c === "upstream_server" || c === "upstream_interrupted") return "server";' in text


def test_done_error_code_drives_terminal_label():
    text = _code(GEN)
    assert 'doneCode = String(evt.error_code || "");' in text
    assert 'S.lastErrorKind = kindFromCode(doneCode) || "server";' in text
    # UI-04-08：done 现在带 retryable，错误卡片的重试入口必须跟着它走，
    # 而不是一律给“重试”。缺省 true 兼容旧服务端。
    assert "doneRetryable = evt.retryable !== false;" in text
    assert 'renderErrorCard(assistant, doneError, doneRetryable, S.lastErrorKind || "server");' in text


def test_error_event_uses_code_before_message_sniffing():
    text = _code(GEN)
    assert "const kind = kindFromCode(code) ||" in text


def test_timeout_has_its_own_user_facing_text():
    text = _code(GEN)
    assert 'if (kind === "timeout" || /超时|timed out|没有任何返回/i.test(raw))' in text
    assert "上游长时间没有响应" in text


def test_persisted_error_code_survives_reopen():
    conv = _code(CONV)
    msg = _code(MSG)
    assert "error_code: meta.error_code" in conv
    assert "opts.error_code" in msg
    assert '"上游超时"' in msg and '"网络中断"' in msg and '"上游异常"' in msg