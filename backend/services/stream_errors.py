"""流中断错误分类：把上游断流、超时和异常翻成稳定错误码 + 可安全展示的说明。

UI-04-04 记录过一个问题：流中杀上游后，`done.error` 只有一句
“上游 xxx 中断：”，冒号后面是空的，用户看不出是网络断了还是服务端出错，
维护者也没有异常类型可查。

这里的约定：
- 归类只用异常类型判断，认不出来就返回 ``upstream_interrupted``（原因未分类），
  绝不把未知异常硬说成某个确定原因；
- 展示文本会抹掉地址和凭证，只保留异常类型名与简短说明；
- 技术细节仍由调用方写日志，SSE 只带错误码和这句话。
"""
from __future__ import annotations

import re

import httpx

# 错误码：前端按码选文案，后端按码写日志，两边都不依赖中文文案做匹配。
UPSTREAM_NETWORK = "upstream_network"
UPSTREAM_TIMEOUT = "upstream_timeout"
UPSTREAM_SERVER = "upstream_server"
UPSTREAM_INTERRUPTED = "upstream_interrupted"

INTERRUPT_LABELS = {
    UPSTREAM_NETWORK: "连接中断",
    UPSTREAM_TIMEOUT: "响应超时",
    UPSTREAM_SERVER: "服务异常",
    UPSTREAM_INTERRUPTED: "中断（原因未分类）",
}

_URL_RE = re.compile(r"https?://[^\s\"'）)，,。；;]+")
_TOKEN_RE = re.compile(r"(?i)(sk-[A-Za-z0-9_\-]{6,}|bearer\s+[A-Za-z0-9._\-]{8,})")


def safe_error_detail(value: object, limit: int = 160) -> str:
    """异常文本脱敏：隐藏上游地址与凭证，只留可安全展示的部分。"""
    text = str(value or "")
    text = _URL_RE.sub("[地址已隐藏]", text)
    text = _TOKEN_RE.sub("[凭证已隐藏]", text)
    text = " ".join(text.split())
    return text[:limit]


def classify_stream_failure(exc: BaseException) -> str:
    """按异常类型给出稳定错误码；认不出来返回 ``upstream_interrupted``。"""
    if isinstance(exc, httpx.TimeoutException):
        return UPSTREAM_TIMEOUT
    if isinstance(exc, httpx.TransportError):
        return UPSTREAM_NETWORK
    if isinstance(exc, (ConnectionError, OSError)):
        return UPSTREAM_NETWORK
    if isinstance(exc, httpx.HTTPError):
        return UPSTREAM_SERVER
    return UPSTREAM_INTERRUPTED


def classify_stream_failures(excs: "list[BaseException] | None") -> str:
    """把多次尝试里攒下来的异常归纳成一个错误码；没有传输层证据就返回空串。

    用途：所有候选地址都失败时，外层只能抛一句“都失败”，如果不把底层异常
    带上来，前端就只能显示笼统的“服务端错误”。这里只按异常类型取证：
    全是超时才叫超时，出现传输层错误才叫网络，其余一律不猜。
    """
    items = [e for e in (excs or []) if isinstance(e, BaseException)]
    if not items:
        return ""
    codes = [classify_stream_failure(e) for e in items]
    if all(c == UPSTREAM_TIMEOUT for c in codes):
        return UPSTREAM_TIMEOUT
    for code in (UPSTREAM_NETWORK, UPSTREAM_TIMEOUT, UPSTREAM_SERVER):
        if code in codes:
            return code
    return ""


def describe_interrupt(who: str, exc: BaseException) -> str:
    """拼一句人能看懂、又不泄露内部信息的说明。"""
    code = classify_stream_failure(exc)
    label = INTERRUPT_LABELS[code]
    detail = safe_error_detail(exc)
    tail = f"（{type(exc).__name__}）"
    if detail:
        tail += f"：{detail}"
    return f"{who} {label}{tail}"


class StreamInterrupt(RuntimeError):
    """上游流在运行中断开：消息可展示，``code`` 供 SSE 与前端分类。"""

    def __init__(self, who: str, exc: BaseException | None = None,
                 code: str | None = None, detail: str = ""):
        if exc is not None:
            resolved = classify_stream_failure(exc)
            message = describe_interrupt(who, exc)
        else:
            resolved = code or UPSTREAM_INTERRUPTED
            label = INTERRUPT_LABELS.get(resolved, INTERRUPT_LABELS[UPSTREAM_INTERRUPTED])
            safe = safe_error_detail(detail)
            message = f"{who} {label}" + (f"：{safe}" if safe else "")
        super().__init__(message)
        self.code = resolved
        self.who = who

    @classmethod
    def from_server_message(cls, who: str, detail: object) -> "StreamInterrupt":
        """上游在流里明确回了 error 对象：属于上游服务端报错，不是我们这边出错。"""
        return cls(who, code=UPSTREAM_SERVER, detail=str(detail or ""))