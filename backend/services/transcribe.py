"""服务端语音转写：准入、音频校验、配额、超时/取消、审计与脱敏诊断（UI-04-09）。

入口 ``handle_transcribe(request, user, ...)`` 由路由 ``backend/routers/transcribe.py`` 调用；
任何失败都以 :class:`TranscribeFailure` 抛出（带稳定错误码与 HTTP 状态），路由层再转成全站
统一的 ``APIError`` 响应体。

关键安全约定：

- 身份只用 ``current_user`` 的返回值；表单里即便带了 user_id / org_id 也一律忽略。
- 音频流式写入 ``DATA_DIR/tmp/transcribe`` 下的随机临时文件（``tempfile.mkstemp``），
  成功/失败/超时/取消都在 ``finally`` 里删除；进程异常残留由 :func:`cleanup_stale` 清理。
- 格式只按魔数判断，不信客户端 MIME / 扩展名；文件名只用于一致性校验，不会落盘，
  传给上游的文件名固定为 ``audio.<检测类型>``，杜绝路径穿越。
- 失败/超时/取消一律不扣「每日音频秒数」（``charged_seconds=0``），只有成功才扣；
  所有进入供应商调用的请求都计 1 次「每日请求数」。
- 诊断日志与审计只写白名单字段；自由文本必须先过 ``stream_diagnostics.redact``；
  不记录音频内容、转写正文、密钥、Authorization、Cookie 或带凭证的上游 URL。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import tempfile
import time
import uuid
import wave
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .. import config as backend_config
from ..db import audit, execute, fetch_one
from ..errors import (
    AUDIO_TOO_LARGE, AUDIO_TOO_LONG, CONVERSATION_NOT_FOUND,
    DUPLICATE_SUBMISSION, INVALID_AUDIO, INVALID_LANGUAGE, PROVIDER_INVALID_RESPONSE,
    PROVIDER_REJECTED, PROVIDER_UNAVAILABLE, QUOTA_EXCEEDED, RATE_LIMITED,
    TRANSCRIPTION_CANCELLED, TRANSCRIPTION_TIMEOUT,
)
from . import transcribe_provider as provider
from .stream_diagnostics import redact

log = logging.getLogger("workbench")

READ_CHUNK = 64 * 1024
DISCONNECT_POLL = 0.1          # 断连轮询间隔（秒）；真实断连由 request.is_disconnected 事件感知
MAX_TEMP_AGE = 3600.0          # 启动清理：超过 1 小时的残留临时文件删掉

_LANG_RE = re.compile(r"^(auto|[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8}){0,2})$")
_CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")

# 传给上游的固定文件名与 MIME（不信任客户端提供的文件名/MIME）
_UPLOAD_MIME = {
    "wav": "audio/wav", "mp3": "audio/mpeg", "ogg": "audio/ogg",
    "flac": "audio/flac", "m4a": "audio/mp4", "webm": "audio/webm",
}
_ALL_AUDIO_EXTS: set[str] = set()
_ALL_AUDIO_MIMES: set[str] = set()
for _kind, (_exts, _mimes) in provider.AUDIO_TYPES.items():
    _ALL_AUDIO_EXTS.update(_exts)
    _ALL_AUDIO_MIMES.update(_mimes)

# 诊断阶段（只往前推进）
STAGE_ADMIT = "admit"
STAGE_AUDIO = "audio"
STAGE_QUOTA = "quota"
STAGE_PROVIDER = "provider"
STAGE_FINALIZE = "finalize"
_STAGE_ORDER = {
    STAGE_ADMIT: 0, STAGE_AUDIO: 1, STAGE_QUOTA: 2, STAGE_PROVIDER: 3, STAGE_FINALIZE: 4,
}


class TranscribeFailure(Exception):
    """一次转写请求的终态失败；由路由层转成 APIError。"""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        retry_after: int = 0,
        audit_status: str = "failed",
        cancellation_reason: str = "",
        detail: str = "",
        upstream_status: int = 0,
    ) -> None:
        super().__init__(code)
        self.status = int(status)
        self.code = str(code)
        self.message = str(message)
        self.retryable = bool(retryable)
        self.retry_after = int(retry_after or 0)
        self.audit_status = audit_status
        self.cancellation_reason = cancellation_reason
        self.detail = detail
        self.upstream_status = int(upstream_status or 0)

    def extra(self, request_id: str) -> dict[str, Any]:
        data: dict[str, Any] = {"retryable": self.retryable, "request_id": request_id}
        if self.retry_after:
            data["retry_after"] = self.retry_after
        if self.cancellation_reason:
            data["cancellation_reason"] = self.cancellation_reason
        return data


@dataclass
class TranscribeDiag:
    """一次转写运行的结构化事实（诊断日志 + 审计共用，白名单字段）。"""

    request_id: str = ""
    user_id: int = 0
    group_id: int = 0
    conversation_id: int = 0
    provider: str = ""
    stage: str = STAGE_ADMIT
    mime: str = ""
    detected: str = ""
    audio_size: int = 0
    audio_seconds: float | None = None
    charged_seconds: float = 0.0
    result_code: str = ""
    retryable: bool = False
    cancellation_reason: str = ""
    upstream_status: int = 0
    exc: str = ""
    detail: str = ""
    elapsed_ms: int = 0
    temp_cleaned: bool = True
    language: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def note_stage(self, stage: str) -> None:
        if _STAGE_ORDER.get(stage, 0) >= _STAGE_ORDER.get(self.stage, 0):
            self.stage = stage

    def as_log(self) -> str:
        secs = "-" if self.audio_seconds is None else f"{self.audio_seconds:.2f}"
        return (
            f"request_id={self.request_id} user={self.user_id} group={self.group_id or '-'} "
            f"conv={self.conversation_id or '-'} provider={self.provider or '-'} stage={self.stage} "
            f"result_code={self.result_code or '-'} retryable={int(bool(self.retryable))} "
            f"audio_size={self.audio_size} audio_seconds={secs} charged={self.charged_seconds:.2f} "
            f"duration_ms={self.elapsed_ms} upstream_status={self.upstream_status or '-'} "
            f"exc={self.exc or '-'} cancellation_reason={self.cancellation_reason or '-'} "
            f"temp_cleaned={int(bool(self.temp_cleaned))} detail={self.detail or '-'}"
        )

    def as_audit_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "user_id": self.user_id,
            "group_id": self.group_id,
            "conversation_id": self.conversation_id,
            "provider": self.provider,
            "stage": self.stage,
            "result_code": self.result_code,
            "retryable": bool(self.retryable),
            "audio_size": self.audio_size,
            "audio_duration": self.audio_seconds,
            "charged_seconds": round(self.charged_seconds, 2),
            "duration_ms": self.elapsed_ms,
            "upstream_status": self.upstream_status,
            "cancellation_reason": self.cancellation_reason,
            "exc": self.exc,
        }

    def as_audit_json(self) -> str:
        return json.dumps(self.as_audit_detail(), ensure_ascii=False)

    def as_audit_detail(self) -> dict[str, Any]:
        data = self.as_audit_dict()
        if self.detail:
            data["detail"] = self.detail
        return data


# ------------------------------------------------------------------ 准入闸门
@dataclass
class GateTicket:
    request_id: str
    user_id: int
    client_key: str
    cancel: asyncio.Event


class TranscribeGate:
    """进程内准入：每用户 rpm 滑动窗口、每用户/全局并发计数、进行中请求与取消令牌。

    单进程 asyncio 事件循环里「检查 + 占用」中间没有 await，天然原子；不引入 Redis 等外部设施。
    """

    RPM_WINDOW = 60.0

    def __init__(self) -> None:
        self.clock = time.monotonic
        self._rpm: dict[int, deque[float]] = defaultdict(deque)
        self._user_active: dict[int, int] = defaultdict(int)
        self._global_active = 0
        self._tickets: dict[str, GateTicket] = {}
        self._client_index: dict[str, str] = {}

    def reset(self) -> None:
        self.clock = time.monotonic
        self._rpm.clear()
        self._user_active.clear()
        self._global_active = 0
        self._tickets.clear()
        self._client_index.clear()

    def note_request(self, user_id: int, rpm: int) -> int:
        """滑动窗口限流；返回 0 表示放行并记账，否则返回建议重试秒数（不记账）。"""
        now = self.clock()
        bucket = self._rpm[user_id]
        cutoff = now - self.RPM_WINDOW
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if rpm > 0 and len(bucket) >= rpm:
            oldest = bucket[0] if bucket else now
            return max(1, int(self.RPM_WINDOW - (now - oldest)) + 1)
        bucket.append(now)
        return 0

    def acquire(self, user_id: int, client_key: str, request_id: str,
                max_user: int, max_global: int) -> tuple[GateTicket | None, str, int]:
        if client_key and client_key in self._client_index:
            return None, "duplicate", 0
        if self._user_active.get(user_id, 0) >= max(1, max_user):
            return None, "user_concurrency", 1
        if self._global_active >= max(1, max_global):
            return None, "global_concurrency", 2
        ticket = GateTicket(request_id=request_id, user_id=user_id, client_key=client_key,
                            cancel=asyncio.Event())
        self._tickets[request_id] = ticket
        self._user_active[user_id] = self._user_active.get(user_id, 0) + 1
        self._global_active += 1
        if client_key:
            self._client_index[client_key] = request_id
        return ticket, "", 0

    def release(self, ticket: GateTicket | None) -> None:
        if ticket is None:
            return
        if self._tickets.pop(ticket.request_id, None) is None:
            return  # 幂等：重复 release 不会多放名额
        uid = ticket.user_id
        left = self._user_active.get(uid, 0) - 1
        if left > 0:
            self._user_active[uid] = left
        else:
            self._user_active.pop(uid, None)
        self._global_active = max(0, self._global_active - 1)
        if ticket.client_key and self._client_index.get(ticket.client_key) == ticket.request_id:
            self._client_index.pop(ticket.client_key, None)

    def request_cancel(self, user_id: int, request_id: str) -> str:
        """用户主动取消：只能取消自己的进行中请求。返回 ok | not_found | forbidden。"""
        ticket = self._tickets.get(request_id)
        if ticket is None:
            return "not_found"
        if ticket.user_id != int(user_id):
            return "forbidden"
        ticket.cancel.set()
        return "ok"

    def snapshot(self) -> dict[str, Any]:
        return {
            "global_active": self._global_active,
            "user_active": {k: v for k, v in self._user_active.items() if v},
            "active_requests": list(self._tickets.keys()),
            "users_in_window": len([k for k, v in self._rpm.items() if v]),
        }


_gate = TranscribeGate()


def gate() -> TranscribeGate:
    return _gate


def reset_for_tests() -> None:
    """测试钩子：清空准入状态与 stub 脚本（不触碰数据库）。"""
    _gate.reset()
    provider.reset_for_tests()


# ------------------------------------------------------------------ 小工具
def _tmp_dir() -> Path:
    return backend_config.DATA_DIR / "tmp" / "transcribe"


def _remove_quietly(path: Path | None) -> None:
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def cleanup_stale(max_age_seconds: float = MAX_TEMP_AGE) -> int:
    """清理进程异常退出后残留的临时文件；启动时调用，返回删除数量。"""
    tmp = _tmp_dir()
    if not tmp.exists():
        return 0
    cutoff = time.time() - max_age_seconds
    removed = 0
    for item in tmp.iterdir():
        try:
            if item.is_file() and item.stat().st_mtime < cutoff:
                item.unlink()
                removed += 1
        except OSError:
            pass
    return removed


def _today() -> str:
    return time.strftime("%Y-%m-%d", time.localtime())


def _seconds_to_midnight() -> int:
    now = datetime.now()
    nxt = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return max(1, int((nxt - now).total_seconds()))


def _base_mime(value: str | None) -> str:
    return (value or "").split(";", 1)[0].strip().lower()


def _suffix_of(filename: str) -> str:
    """只取最后一个扩展名，忽略路径与控制字符（不拿客户端文件名落盘）。"""
    name = (filename or "").replace("\\", "/").split("/")[-1]
    name = "".join(ch for ch in name if ord(ch) >= 32).strip().lower()
    if "." not in name:
        return ""
    ext = "." + name.rsplit(".", 1)[-1]
    return ext if len(ext) <= 8 else ""


def sniff_audio_type(head: bytes) -> str:
    """按魔数识别音频容器；返回 wav/mp3/ogg/flac/m4a/webm，未知返回空串。"""
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[:3] == b"ID3":
        return "mp3"
    if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0 and (head[1] & 0x06) != 0:
        return "mp3"
    if head[:4] == b"OggS":
        return "ogg"
    if head[:4] == b"fLaC":
        return "flac"
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return "m4a"
    if head[:4] == b"\x1aE\xdf\xa3":
        return "webm"
    return ""


def _check_name_and_mime(kind: str, filename: str, mime: str) -> None:
    exts, mimes = provider.AUDIO_TYPES[kind]
    ext = _suffix_of(filename)
    if ext:
        if ext in exts:
            pass
        elif ext in _ALL_AUDIO_EXTS:
            raise TranscribeFailure(400, INVALID_AUDIO, "文件扩展名与实际音频内容不一致", retryable=False,
                                    audit_status="denied", detail=f"ext_mismatch detected={kind}")
        elif ext in (".wav", ".mp3", ".ogg", ".flac", ".m4a", ".webm", ".opus", ".wave", ".mp4"):
            raise TranscribeFailure(400, INVALID_AUDIO, "文件扩展名与实际音频内容不一致", retryable=False,
                                    audit_status="denied", detail=f"ext_mismatch detected={kind}")
        else:
            raise TranscribeFailure(400, INVALID_AUDIO, "文件扩展名与实际音频内容不一致", retryable=False,
                                    audit_status="denied", detail=f"ext_unknown detected={kind}")
    if mime and mime not in provider.GENERIC_MIMES:
        if mime in _ALL_AUDIO_MIMES or mime.startswith("audio/"):
            if mime not in mimes:
                raise TranscribeFailure(400, INVALID_AUDIO, "MIME 类型与实际音频内容不一致", retryable=False,
                                        audit_status="denied", detail=f"mime_mismatch detected={kind}")
        else:
            raise TranscribeFailure(415, "unsupported_format", "不支持的音频格式", retryable=False,
                                    audit_status="denied", detail=f"mime_unsupported detected={kind}")


def probe_wav_duration(path: Path) -> float:
    """用标准库 wave 精确读取 WAV 时长；头损坏/无法解析一律按 invalid_audio 处理。"""
    try:
        with wave.open(str(path), "rb") as w:
            frames = w.getnframes()
            rate = w.getframerate()
            if frames <= 0 or rate <= 0:
                raise TranscribeFailure(400, INVALID_AUDIO, "音频数据无法解析", retryable=False,
                                        audit_status="denied", detail="wav_empty_frames")
            return frames / float(rate)
    except TranscribeFailure:
        raise
    except (wave.Error, EOFError, OSError, ValueError) as exc:
        raise TranscribeFailure(400, INVALID_AUDIO, "音频文件已损坏或无法解析", retryable=False,
                                audit_status="denied", detail=f"wav_invalid:{type(exc).__name__}") from exc


async def _probe_duration_external(path: Path) -> float | None:
    """非 WAV：ffprobe 可用时读时长，不可用/读不出返回 None（靠字节上限与请求超时兜底）。"""
    exe = shutil.which("ffprobe")
    if not exe:
        return None
    try:
        proc = await asyncio.create_subprocess_exec(
            exe, "-v", "error", "-show_entries", "format=duration",
            "-of", "default=nw=1:nk=1", str(path),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return None
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=5.0)
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except OSError:
            pass
        return None
    try:
        value = float((out or b"").decode("utf-8", "ignore").strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None
    return value if value > 0 else None


async def _save_upload(file: Any, max_bytes: int, request_id: str) -> tuple[Path, int, bytes]:
    """流式把上传内容写入随机临时文件；超限立即中止并删除。返回 (路径, 字节数, 头部 16 字节)。"""
    tmp_dir = _tmp_dir()
    tmp_dir.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=f"tr_{request_id[:8]}_", suffix=".part", dir=str(tmp_dir))
    path = Path(name)
    total = 0
    head = b""
    try:
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "wb") as out:
            while True:
                chunk = await file.read(READ_CHUNK)
                if not chunk:
                    break
                if len(head) < 16:
                    head += bytes(chunk[: 16 - len(head)])
                total += len(chunk)
                if total > max_bytes:
                    raise TranscribeFailure(413, AUDIO_TOO_LARGE, "音频文件过大", retryable=False,
                                            audit_status="denied",
                                            detail=f"bytes_over_limit limit={max_bytes}")
                out.write(chunk)
    except BaseException:
        _remove_quietly(path)
        raise
    if total == 0:
        _remove_quietly(path)
        raise TranscribeFailure(400, INVALID_AUDIO, "音频文件为空", retryable=False,
                                audit_status="denied", detail="empty_audio")
    return path, total, head


async def usage_today(user_id: int, day: str | None = None) -> tuple[float, int]:
    """当日已扣音频秒数（仅成功计入）与请求次数（进入供应商调用的请求）。"""
    day = day or _today()
    row = await fetch_one(
        "SELECT COALESCE(SUM(charged_seconds),0) AS sec, COUNT(*) AS cnt "
        "FROM transcribe_usage WHERE user_id=? AND day=?", (int(user_id), day))
    return float((row or {}).get("sec") or 0.0), int((row or {}).get("cnt") or 0)


async def request_disconnected(request: Any) -> bool:
    """客户端是否已断开。测试可 monkeypatch 本函数做确定性控制。"""
    fn = getattr(request, "is_disconnected", None)
    if fn is None:
        return False
    try:
        return bool(await fn())
    except Exception:
        return False


def _ip_of(request: Any) -> str:
    try:
        from ..security import client_ip
        return client_ip(request)
    except Exception:
        return ""


# ------------------------------------------------------------------ 审计 / 结算
async def audit_denied(user: dict | None, action: str, request_id: str, reason: str,
                       request: Any = None) -> None:
    """路由层在执行前拒绝（如 CSRF 校验失败）时的审计落库。"""
    try:
        await audit(user, action, f"req:{request_id}", json.dumps(
            {"request_id": request_id, "result_code": reason}, ensure_ascii=False),
            status="denied", ip=_ip_of(request) if request is not None else "")
    except Exception:
        log.exception("transcribe 拒绝审计写入失败 req=%s", request_id)


async def _settle(diag: TranscribeDiag, *, usage_created: bool, outcome_status: str,
                  charged: float, user: dict, ip: str) -> None:
    diag.charged_seconds = round(max(0.0, float(charged)), 2)
    if usage_created:
        try:
            await execute(
                "UPDATE transcribe_usage SET status=?, result_code=?, charged_seconds=?, retryable=?, "
                "cancellation_reason=?, elapsed_ms=?, audio_seconds=?, finished_at=? WHERE request_id=?",
                (outcome_status, diag.result_code, diag.charged_seconds, int(bool(diag.retryable)),
                 diag.cancellation_reason, diag.elapsed_ms,
                 float(diag.audio_seconds or 0.0), time.time(), diag.request_id))
        except Exception:
            log.exception("transcribe 用量落库失败 req=%s", diag.request_id)
    try:
        await audit(user, "transcribe", f"req:{diag.request_id}", diag.as_audit_json(),
                    status=outcome_status, ip=ip)
    except Exception:
        log.exception("transcribe 审计落库失败 req=%s", diag.request_id)
    line = diag.as_log()
    if outcome_status == "ok":
        log.info("transcribe finished %s", line)
    else:
        log.warning("transcribe finished %s", line)


# ------------------------------------------------------------------ 主流程
async def handle_transcribe(
    request: Any,
    user: dict,
    *,
    file: Any = None,
    language: str | None = None,
    conversation_id: Any = None,
    client_request_id: str | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """执行一次转写；成功返回响应 dict，失败抛 :class:`TranscribeFailure`。"""
    rid = request_id or uuid.uuid4().hex
    settings = provider.current_settings()
    uid = int(user.get("id") or 0)
    role = str(user.get("role") or "")
    clock = _gate.clock
    started = clock()
    diag = TranscribeDiag(request_id=rid, user_id=uid, provider=settings.provider)
    tmp_path: Path | None = None
    ticket: GateTicket | None = None
    usage_created = False
    outcome_status = "failed"
    outcome_charge = 0.0
    payload: dict[str, Any] | None = None
    failure: TranscribeFailure | None = None
    ip = _ip_of(request)

    async def _fail(err: TranscribeFailure) -> None:
        raise err

    try:
        # ---- 1. 权限与配置（开关关闭 / 仅管理员 / 未配置供应商）
        if not settings.enabled:
            await _fail(TranscribeFailure(403, "forbidden", "服务端转写未开启", audit_status="denied",
                                          detail="disabled"))
        if settings.admin_only and role != "admin":
            await _fail(TranscribeFailure(403, "forbidden", "当前账号无权使用服务端转写",
                                          audit_status="denied", detail="admin_only"))
        ready, why = provider.provider_ready(settings)
        if not ready:
            await _fail(TranscribeFailure(503, PROVIDER_UNAVAILABLE, "尚未配置转写服务，请联系管理员",
                                          retryable=True, detail=f"provider_not_ready:{why}"))

        # ---- 2. 参数校验（语言、client_request_id、会话归属）
        lang = (language or "").strip() or settings.default_language
        if len(lang) > 16 or not _LANG_RE.match(lang):
            await _fail(TranscribeFailure(400, INVALID_LANGUAGE, "语言参数不合法", audit_status="denied",
                                          detail="language_invalid"))
        if client_request_id not in (None, ""):
            if not isinstance(client_request_id, str) or not _CLIENT_ID_RE.match(client_request_id):
                await _fail(TranscribeFailure(400, "validation_error", "client_request_id 不合法",
                                              audit_status="denied", detail="client_request_id_invalid"))
        if conversation_id not in (None, ""):
            try:
                conv_id = int(str(conversation_id).strip())
            except (TypeError, ValueError):
                conv_id = 0
            if conv_id <= 0:
                await _fail(TranscribeFailure(400, "validation_error", "conversation_id 不合法",
                                              audit_status="denied", detail="conversation_id_invalid"))
            row = await fetch_one("SELECT id FROM conversations WHERE id=? AND user_id=?", (conv_id, uid))
            if not row:
                await _fail(TranscribeFailure(404, CONVERSATION_NOT_FOUND, "会话不存在",
                                              audit_status="denied", detail="conversation_not_found"))
            diag.conversation_id = conv_id
        urow = await fetch_one("SELECT group_id FROM users WHERE id=?", (uid,))
        diag.group_id = int(urow.get("group_id") or 0) if urow else 0
        if file is None:
            await _fail(TranscribeFailure(400, INVALID_AUDIO, "缺少音频文件", audit_status="denied",
                                          detail="missing_file"))

        # ---- 3. 频率限制（进入上传解析前就计数，防刷）
        retry_after = _gate.note_request(uid, settings.rpm)
        if retry_after:
            await _fail(TranscribeFailure(429, RATE_LIMITED, "语音输入太频繁，请稍后再试",
                                          retryable=True, retry_after=retry_after,
                                          audit_status="denied", detail="rpm_limited"))

        # ---- 4. 流式写临时文件 + 格式/时长校验
        diag.note_stage(STAGE_AUDIO)
        tmp_path, size, head = await _save_upload(file, settings.max_bytes, rid)
        diag.audio_size = size
        kind = sniff_audio_type(head)
        if not kind:
            await _fail(TranscribeFailure(415, "unsupported_format", "不支持的音频格式",
                                          audit_status="denied", detail="magic_unknown"))
        mime = _base_mime(getattr(file, "content_type", ""))
        diag.mime = mime
        diag.detected = kind
        diag.language = lang
        _check_name_and_mime(kind, getattr(file, "filename", "") or "", mime)
        if kind == "wav":
            seconds: float | None = probe_wav_duration(tmp_path)
        else:
            seconds = await _probe_duration_external(tmp_path)
        if seconds is not None:
            diag.audio_seconds = round(float(seconds), 2)
            if settings.max_seconds > 0 and seconds > settings.max_seconds:
                await _fail(TranscribeFailure(413, AUDIO_TOO_LONG, "音频时长超出上限",
                                              audit_status="denied",
                                              detail=f"seconds={diag.audio_seconds}"))

        # ---- 5. 每日配额（时长配额只算成功扣减；请求次数按进入调用的请求计）
        diag.note_stage(STAGE_QUOTA)
        used_sec, req_count = await usage_today(uid)
        if settings.daily_requests > 0 and req_count >= settings.daily_requests:
            await _fail(TranscribeFailure(429, QUOTA_EXCEEDED, "今日语音转写次数已用完，请明天再试",
                                          retry_after=_seconds_to_midnight(), audit_status="denied",
                                          detail="daily_requests"))
        if settings.daily_seconds > 0 and used_sec >= settings.daily_seconds:
            await _fail(TranscribeFailure(429, QUOTA_EXCEEDED, "今日语音转写时长已用完，请明天再试",
                                          retry_after=_seconds_to_midnight(), audit_status="denied",
                                          detail="daily_seconds"))

        # ---- 6. 并发 / 重复提交
        client_key = f"{uid}:{client_request_id}" if client_request_id else ""
        ticket, reason, ra = _gate.acquire(uid, client_key, rid,
                                           settings.max_concurrent_user, settings.max_concurrent_global)
        if ticket is None:
            if reason == "duplicate":
                await _fail(TranscribeFailure(409, DUPLICATE_SUBMISSION, "相同的语音正在转写中，请稍候",
                                              audit_status="denied", detail="duplicate_inflight"))
            await _fail(TranscribeFailure(429, RATE_LIMITED, "当前转写请求较多，请稍后重试",
                                          retryable=True, retry_after=ra,
                                          audit_status="denied", detail=reason))

        # ---- 7. 记一行用量（running），后续在 _settle 里收口
        await execute(
            "INSERT INTO transcribe_usage(request_id, user_id, group_id, day, status, provider, "
            "audio_bytes, audio_seconds, charged_seconds, result_code, retryable, client_request_id, "
            "created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rid, uid, diag.group_id, _today(), "running", settings.provider, size,
             float(diag.audio_seconds or 0.0), 0.0, "", 0, client_request_id or "", time.time()))
        usage_created = True

        # ---- 8. 调上游：请求级超时 + 用户取消 + 客户端断连
        diag.note_stage(STAGE_PROVIDER)
        provider_task = asyncio.create_task(provider.call_provider(
            settings, tmp_path, filename=f"audio.{kind}", mime=_UPLOAD_MIME[kind], language=lang))
        cancel_task = asyncio.create_task(ticket.cancel.wait())
        cancel_reason = ""
        deadline = clock() + settings.request_timeout
        try:
            while True:
                remaining = deadline - clock()
                if remaining <= 0:
                    cancel_reason = "timeout"
                    break
                done, _ = await asyncio.wait(
                    {provider_task, cancel_task}, timeout=min(DISCONNECT_POLL, remaining),
                    return_when=asyncio.FIRST_COMPLETED)
                if provider_task in done:
                    break
                if cancel_task in done:
                    cancel_reason = "user_cancelled"
                    break
                if await request_disconnected(request):
                    cancel_reason = "client_disconnected"
                    break
        finally:
            cancel_task.cancel()
            await asyncio.gather(cancel_task, return_exceptions=True)

        if cancel_reason:
            provider_task.cancel()
            await asyncio.gather(provider_task, return_exceptions=True)
            if cancel_reason == "timeout":
                await _fail(TranscribeFailure(504, TRANSCRIPTION_TIMEOUT, "转写超时，请稍后重试",
                                              retryable=True, audit_status="timeout",
                                              cancellation_reason="timeout", detail="request_timeout"))
            await _fail(TranscribeFailure(499, TRANSCRIPTION_CANCELLED, "转写已取消",
                                          retryable=True, audit_status="cancelled",
                                          cancellation_reason=cancel_reason,
                                          detail=f"cancelled:{cancel_reason}"))

        # 取结果：stub/上游异常统一在下面分类
        try:
            result = provider_task.result()
        except provider.ProviderError as pe:
            diag.upstream_status = pe.upstream_status
            if pe.raw:
                diag.detail = redact(pe.raw, limit=120)
            if pe.kind == "timeout":
                await _fail(TranscribeFailure(504, TRANSCRIPTION_TIMEOUT, pe.message, retryable=True,
                                              audit_status="timeout", upstream_status=pe.upstream_status))
            if pe.kind == "unavailable":
                await _fail(TranscribeFailure(503, PROVIDER_UNAVAILABLE, pe.message, retryable=True,
                                              retry_after=pe.retry_after,
                                              upstream_status=pe.upstream_status))
            if pe.kind in ("rejected", "rejected_auth"):
                await _fail(TranscribeFailure(502, PROVIDER_REJECTED, pe.message, retryable=False,
                                              upstream_status=pe.upstream_status))
            await _fail(TranscribeFailure(502, PROVIDER_INVALID_RESPONSE, pe.message, retryable=True,
                                          upstream_status=pe.upstream_status))

        # ---- 9. 成功收口：只在这里扣一次音频时长配额
        diag.note_stage(STAGE_FINALIZE)
        if diag.audio_seconds is not None:
            charge = float(diag.audio_seconds)
        else:
            # 非 WAV 且拿不到时长：按保守码率估算（16 kB/s ≈ 128 kbps），避免无限免费
            charge = max(1.0, min(float(settings.max_seconds or 60), size / 16000.0))
        outcome_status = "ok"
        outcome_charge = charge
        diag.result_code = "ok"
        diag.retryable = False
        payload = {
            "text": result.text,
            "language": result.language or (lang if lang != "auto" else settings.default_language),
            "provider": result.provider,
            "model": result.model or settings.model,
            "request_id": rid,
            "audio_bytes": size,
            "audio_seconds": diag.audio_seconds,
            "elapsed_ms": 0,
            "simulated": bool(result.simulated),
        }
    except TranscribeFailure as err:
        failure = err
        diag.result_code = err.code
        diag.retryable = err.retryable
        diag.upstream_status = err.upstream_status or diag.upstream_status
        diag.cancellation_reason = err.cancellation_reason
        if err.detail:
            diag.detail = redact(err.detail, limit=120)
        outcome_status = err.audit_status
    except asyncio.CancelledError:
        # 服务端自身被取消（如进程关闭）：清理后原样抛出，不算成功、不扣费
        diag.result_code = TRANSCRIPTION_CANCELLED
        diag.cancellation_reason = "server_cancelled"
        outcome_status = "cancelled"
        failure = TranscribeFailure(499, TRANSCRIPTION_CANCELLED, "转写已取消", retryable=True,
                                    audit_status="cancelled", cancellation_reason="server_cancelled")
    except Exception as exc:  # noqa: BLE001 - 统一兜底成 internal_error，不泄露堆栈
        diag.exc = type(exc).__name__
        diag.detail = redact(str(exc), limit=120)
        diag.result_code = "internal_error"
        diag.retryable = True
        outcome_status = "failed"
        failure = TranscribeFailure(500, "internal_error", "转写服务内部错误", retryable=True)
    finally:
        if tmp_path is not None:
            _remove_quietly(tmp_path)
            diag.temp_cleaned = not tmp_path.exists()
        _gate.release(ticket)
        diag.elapsed_ms = int(max(0.0, clock() - started) * 1000)
        if payload is not None:
            payload["elapsed_ms"] = diag.elapsed_ms
        try:
            await _settle(diag, usage_created=usage_created, outcome_status=outcome_status,
                          charged=outcome_charge, user=user, ip=ip)
        except asyncio.CancelledError:
            pass
        except Exception:  # noqa: BLE001 - 收口阶段不能再吞掉原异常
            log.exception("transcribe 收口失败 req=%s", rid)

    if failure is not None:
        raise failure
    assert payload is not None
    return payload