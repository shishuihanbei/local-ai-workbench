"""一次流式请求的结构化诊断：脱敏日志 + 可落库的 ``meta.diag``。

背景：UI-04-07 的那次 CI 偶发只留下「服务端错误 · 可重试」，既没有异常类型，
也没有出错阶段和上游状态，事后只能靠重跑猜。这里把一次流式运行的关键事实
压成固定字段，日志与消息 meta 各存一份，下一次再出问题可以直接归因：

- ``path``：direct（单模型/直连）/ pool（算力池）/ agent（工具闭环）
- ``stage``：admission / route / upstream_connect / upstream_status / streaming / finalize / persist
- ``exc``：异常类名（只有类名，不带消息正文、不带堆栈）
- ``upstream_status``：上游 HTTP 状态码，没拿到就是 0
- ``code``：错误码（见 ``stream_errors``，未知异常保持空串，不硬分类）
- ``stream_end``：终态协议标签（见 ``chat_run.stream_end_label``）
- ``retryable``：值不值得重试（上游 4xx 配置类为 False）
- ``saw_done`` / ``visible`` / ``candidates`` / ``elapsed_ms``
- ``trace_id`` / ``conversation_id`` / ``run``（客户端请求号，用于串联一次运行）

脱敏规则集中在本模块 :func:`redact`：抹掉 URL、凭证、Cookie、Authorization，
压平换行并截断。任何要写进日志或 meta 的异常文本都必须先过它——包括
``httpx`` 异常自带的 request/response 字符串，它们可能把查询串里的 key 带出来。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from . import stream_errors

STAGE_ADMISSION = "admission"
STAGE_ROUTE = "route"
STAGE_UPSTREAM_CONNECT = "upstream_connect"
STAGE_UPSTREAM_STATUS = "upstream_status"
STAGE_STREAMING = "streaming"
STAGE_FINALIZE = "finalize"
STAGE_PERSIST = "persist"

# 阶段只往前走：先看到“上游返回 401”，后面外层再包一层异常，
# 不能把阶段退回 upstream_connect，否则 diag 又说不清到底卡在哪。
_STAGE_ORDER = {
    STAGE_ADMISSION: 0,
    STAGE_ROUTE: 1,
    STAGE_UPSTREAM_CONNECT: 2,
    STAGE_UPSTREAM_STATUS: 3,
    STAGE_STREAMING: 4,
    STAGE_FINALIZE: 5,
    STAGE_PERSIST: 6,
}

# 只保留“能定位是哪一类凭证泄露”的替换，不保留原值。
_SECRET_PATTERNS = (
    re.compile(r"(?i)authorization\s*[:=]\s*[^\s,;]+"),
    re.compile(r"(?i)cookie\s*[:=]\s*[^\s,;]+"),
    re.compile(r"(?i)(api[_-]?key|access[_-]?token|refresh[_-]?token|secret|password)"
               r"\s*[:=]\s*[^\s,;&]+"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{6,}"),
    re.compile(r"sk-[A-Za-z0-9_\-]{6,}"),
)


def redact(value: object, limit: int = 120) -> str:
    """异常/上游文本脱敏：只留结构，不留地址、凭证与换行。"""
    text = stream_errors.safe_error_detail(value, limit=max(int(limit) * 2, 64))
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub("[已隐藏]", text)
    text = " ".join(text.split())
    return text[:limit]


def exception_name(exc: BaseException | None) -> str:
    """异常类名；不取 ``str(exc)``，避免把上游正文带进日志。"""
    return type(exc).__name__ if exc is not None else ""


def upstream_status_of(exc: BaseException | None) -> int:
    """从 httpx 异常里取上游 HTTP 状态码；取不到返回 0。"""
    if exc is None:
        return 0
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", 0)
    try:
        return int(status or 0)
    except Exception:
        return 0


def retryable_for(code: str, upstream_status: int = 0) -> bool:
    return stream_errors.is_retryable(code, upstream_status)


@dataclass
class StreamDiag:
    """一次流式运行的可观测事实；只在内存里攒，收尾时落日志与 meta。"""

    trace_id: str = ""
    conversation_id: int = 0
    run: str = ""
    path: str = "direct"
    stage: str = STAGE_ROUTE
    candidates: int = 0
    saw_done: bool = False
    visible: bool = False
    finish_reason: str = ""
    status: str = "ok"
    stream_end: str = ""
    code: str = ""
    exc: str = ""
    upstream_status: int = 0
    retryable: bool = True
    elapsed_ms: int = 0
    detail: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    # ---------------------------------------------------------------- 记录
    def note(self, stage: str, *, exc: BaseException | None = None,
             upstream_status: int = 0, detail: object = "") -> None:
        """记录一次阶段推进或异常；同名字段只覆盖不累加。

        异常只留“第一次出现的那个”：外层往往把底层异常包成 RuntimeError，
        保留内层类型（ReadError / ReadTimeout）才有归因价值。
        """
        if stage:
            current = _STAGE_ORDER.get(self.stage, 0)
            if _STAGE_ORDER.get(stage, 0) >= current:
                self.stage = stage
        if exc is not None and not self.exc:
            self.exc = exception_name(exc)
            status = upstream_status_of(exc)
            if status:
                self.upstream_status = status
        if upstream_status:
            self.upstream_status = int(upstream_status)
        if detail:
            self.detail = redact(detail)

    def set_stage(self, stage: str) -> None:
        """强制把阶段钉在某一处（用于“已经选好路由、却卡在更早的门槛”）。

        note() 只让阶段往前走，所以路由已经解析完之后再撞上准入拒绝时，
        默认会保留 stage=route。准入是更精确的卡点，这里显式覆盖。
        """
        if stage:
            self.stage = stage

    def finish(self, *, status: str, stream_end: str, code: str,
               retryable: bool | None = None) -> None:
        self.status = str(status or "")
        self.stream_end = str(stream_end or "")
        self.code = str(code or "")
        self.retryable = (retryable_for(self.code, self.upstream_status)
                          if retryable is None else bool(retryable))

    # ---------------------------------------------------------------- 输出
    def as_log(self) -> str:
        """一行 key=value，可直接 grep；顺序固定便于比对。"""
        return (
            f"stream_end={self.stream_end or '-'} status={self.status or '-'} "
            f"code={self.code or '-'} retryable={int(bool(self.retryable))} "
            f"path={self.path} stage={self.stage} exc={self.exc or '-'} "
            f"upstream_status={self.upstream_status or '-'} "
            f"saw_done={int(bool(self.saw_done))} visible={int(bool(self.visible))} "
            f"finish_reason={self.finish_reason or '-'} candidates={self.candidates} "
            f"elapsed_ms={self.elapsed_ms} conv={self.conversation_id or '-'} "
            f"trace={self.trace_id or '-'} run={self.run or '-'} "
            f"detail={self.detail or '-'}"
        )

    def as_meta(self) -> dict[str, Any]:
        """落库用的紧凑版：不含任何上游正文，字段稳定以便脚本比对。"""
        data: dict[str, Any] = {
            "path": self.path,
            "stage": self.stage,
            "code": self.code or None,
            "stream_end": self.stream_end or None,
            "retryable": bool(self.retryable),
            "saw_done": bool(self.saw_done),
            "visible": bool(self.visible),
            "candidates": int(self.candidates or 0),
            "elapsed_ms": int(self.elapsed_ms or 0),
        }
        if self.exc:
            data["exc"] = self.exc
        if self.upstream_status:
            data["upstream_status"] = int(self.upstream_status)
        if self.extra:
            data.update({k: v for k, v in self.extra.items() if v})
        return data


def log_stream_end(logger, diag: StreamDiag) -> None:
    """收尾日志：失败用 warning，成功用 info；都只打一行脱敏事实。"""
    line = diag.as_log()
    if diag.status and diag.status != "ok":
        logger.warning("chat stream finished %s", line)
    else:
        logger.info("chat stream finished %s", line)