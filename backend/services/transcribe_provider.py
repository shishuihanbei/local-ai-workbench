"""服务端语音转写的上游供应商适配层（UI-04-09）。

设计要点：

- 供应商地址与密钥**只**来自 ``backend.config``（config.json / ``WORKBENCH_TRANSCRIBE_*`` 环境变量），
  客户端只能传音频本身，无法指定上游 URL，结构上杜绝 SSRF。
- ``transcribe_api_key`` 若以 ``enc:v1:`` 开头则用 ``secrets_store.decrypt`` 解密（与 providers 表同一套
  静态加密）；密钥不进日志、不进响应、不进异常消息。
- 上游的任何原文/异常消息都不外泄：对外只有固定的中文提示（见 ``ProviderError.kind``），
  原始信息只允许在调用方做 ``stream_diagnostics.redact`` 之后写入脱敏诊断。
- ``stub`` 供应商只做契约测试：没有注入脚本时一律 ``ProviderError("unavailable")``，
  绝不伪造转写成功。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import urlparse

import httpx

from ..config import load_config
from .secrets_store import decrypt
from .upstream import auth_header

@dataclass(frozen=True)
class ProviderSpec:
    """供应商元信息：业务层只看 registry，不绑定到某个厂商实现。

    - ``real`` 为假的是测试用 stub（绝不产生真实转写）；
    - ``requires_base_url`` 为真时 base_url 必填且必须过 ``validate_base_url``；
    - ``key_required_hosts`` 里列出的云端主机必须配置密钥（本地/自建 OpenAI 兼容服务允许无鉴权）。
    """

    id: str
    label: str
    real: bool
    requires_base_url: bool
    key_required_hosts: tuple[str, ...] = ()
    default_base_url: str = ""
    protocol: str = ""


# 已知的 OpenAI 兼容转写服务示例（只做文档与密钥必填判断，不会自动选用或改写配置）。
PROVIDER_PRESETS: tuple[dict[str, str], ...] = (
    {"id": "openai", "label": "OpenAI Audio Transcriptions", "base_url": "https://api.openai.com/v1",
     "model": "whisper-1"},
    {"id": "groq", "label": "Groq Whisper", "base_url": "https://api.groq.com/openai/v1",
     "model": "whisper-large-v3-turbo"},
    {"id": "siliconflow", "label": "SiliconFlow 语音转写", "base_url": "https://api.siliconflow.cn/v1",
     "model": "FunAudioLLM/SenseVoiceSmall"},
    {"id": "local", "label": "自建 OpenAI 兼容 ASR（如 faster-whisper-server / whisper.cpp server）",
     "base_url": "http://127.0.0.1:8000/v1", "model": "whisper-1"},
)

PROVIDER_SPECS: dict[str, ProviderSpec] = {
    "openai_compatible": ProviderSpec(
        id="openai_compatible",
        label="OpenAI 兼容转写接口",
        real=True,
        requires_base_url=True,
        key_required_hosts=(
            "api.openai.com", "api.groq.com", "api.siliconflow.cn",
            "api.deepseek.com", "api.moonshot.cn", "dashscope.aliyuncs.com",
            "open.bigmodel.cn",
        ),
        default_base_url="https://api.openai.com/v1",
        protocol="POST {base_url}/audio/transcriptions (multipart: file/model/response_format/language), Bearer auth",
    ),
    "stub": ProviderSpec(
        id="stub",
        label="测试桩（不产生真实转写）",
        real=False,
        requires_base_url=False,
        protocol="in-process test handler only",
    ),
}

SUPPORTED_PROVIDERS = tuple(PROVIDER_SPECS)

PROVIDER_LABELS = {pid: spec.label for pid, spec in PROVIDER_SPECS.items()}

_LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1", "0.0.0.0")

# 允许的音频魔数类型 -> (扩展名集合, MIME 集合)
AUDIO_TYPES: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "wav": ((".wav", ".wave"), ("audio/wav", "audio/x-wav", "audio/wave", "audio/vnd.wave")),
    "mp3": ((".mp3",), ("audio/mpeg", "audio/mp3")),
    "ogg": ((".ogg", ".opus"), ("audio/ogg", "audio/opus", "application/ogg")),
    "flac": ((".flac",), ("audio/flac", "audio/x-flac")),
    "m4a": ((".m4a", ".mp4"), ("audio/mp4", "audio/m4a", "audio/x-m4a")),
    "webm": ((".webm",), ("audio/webm",)),
}

GENERIC_MIMES = ("application/octet-stream", "binary/octet-stream", "")


@dataclass
class ProviderError(Exception):
    """供应商调用失败。``kind`` 决定对外错误码，``message`` 是可直接给用户看的中文。"""

    kind: str                 # unavailable | rejected | rejected_auth | invalid_response | timeout
    message: str
    upstream_status: int = 0
    retry_after: int = 0
    raw: str = ""             # 只用于脱敏诊断，绝不返回给客户端

    def __str__(self) -> str:  # 避免默认 Exception.__str__ 把 raw 带出去
        return f"ProviderError(kind={self.kind}, status={self.upstream_status})"


@dataclass
class ProviderResult:
    text: str
    language: str = ""
    model: str = ""
    provider: str = "openai_compatible"
    simulated: bool = False


@dataclass
class TranscribeSettings:
    enabled: bool
    admin_only: bool
    provider: str
    base_url: str
    api_key: str
    model: str
    default_language: str
    max_bytes: int
    max_seconds: float
    max_chars: int
    max_concurrent_user: int
    max_concurrent_global: int
    rpm: int
    daily_seconds: float
    daily_requests: int
    connect_timeout: float
    read_timeout: float
    write_timeout: float
    pool_timeout: float
    request_timeout: float


def _as_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return default


def _as_int(value: Any, default: int) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _as_float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def current_settings(cfg: dict[str, Any] | None = None) -> TranscribeSettings:
    """从服务端配置读取转写参数；每次请求现读，管理员改配置立即生效。"""
    data = cfg if cfg is not None else load_config()
    provider = str(data.get("transcribe_provider") or "openai_compatible").strip().lower()
    if provider not in SUPPORTED_PROVIDERS:
        provider = ""
    return TranscribeSettings(
        enabled=_as_bool(data.get("transcribe_enabled"), False),
        admin_only=_as_bool(data.get("transcribe_admin_only"), False),
        provider=provider,
        base_url=str(data.get("transcribe_base_url") or "").strip(),
        api_key=str(data.get("transcribe_api_key") or "").strip(),
        model=str(data.get("transcribe_model") or "whisper-1").strip() or "whisper-1",
        default_language=str(data.get("transcribe_language") or "zh").strip() or "zh",
        max_bytes=max(1024, _as_int(data.get("transcribe_max_bytes"), 10 * 1024 * 1024)),
        max_seconds=max(0.0, _as_float(data.get("transcribe_max_seconds"), 120.0)),
        max_chars=max(100, _as_int(data.get("transcribe_max_chars"), 20000)),
        max_concurrent_user=max(1, _as_int(data.get("transcribe_max_concurrent_user"), 1)),
        max_concurrent_global=max(1, _as_int(data.get("transcribe_max_concurrent_global"), 4)),
        rpm=max(1, _as_int(data.get("transcribe_rpm"), 10)),
        daily_seconds=max(0.0, _as_float(data.get("transcribe_daily_seconds"), 600.0)),
        daily_requests=max(0, _as_int(data.get("transcribe_daily_requests"), 200)),
        connect_timeout=max(0.05, _as_float(data.get("transcribe_connect_timeout"), 5.0)),
        read_timeout=max(0.05, _as_float(data.get("transcribe_read_timeout"), 45.0)),
        write_timeout=max(0.05, _as_float(data.get("transcribe_write_timeout"), 15.0)),
        pool_timeout=max(0.05, _as_float(data.get("transcribe_pool_timeout"), 5.0)),
        request_timeout=max(0.05, _as_float(data.get("transcribe_request_timeout"), 60.0)),
    )


def get_spec(provider_id: str) -> ProviderSpec | None:
    return PROVIDER_SPECS.get((provider_id or "").strip().lower())


def provider_info(settings: TranscribeSettings) -> dict[str, Any]:
    """给诊断/探针用的供应商摘要（只有名称与能力，不含地址、密钥或路径）。"""
    spec = get_spec(settings.provider)
    return {
        "provider": settings.provider or "unknown",
        "label": spec.label if spec else "",
        "real": bool(spec and spec.real),
        "model": settings.model,
    }


def validate_base_url(url: str) -> str:
    """校验上游地址。返回空串表示可信，否则返回固定原因码（不含 URL 原文）。

    规则：只允许 http/https；非回环主机必须 https（避免密钥/音频明文出网）；
    禁止内嵌 userinfo；禁止 query/fragment（避免把凭证参数塞进地址）。
    """
    raw = (url or "").strip()
    if not raw:
        return "empty"
    try:
        parsed = urlparse(raw)
    except ValueError:
        return "unparsable"
    if parsed.scheme not in ("http", "https"):
        return "scheme"
    host = (parsed.hostname or "").lower()
    if not host:
        return "host"
    if parsed.username or parsed.password:
        return "credentials"
    if parsed.query or parsed.fragment:
        return "query"
    if parsed.scheme == "http" and host not in _LOOPBACK_HOSTS:
        return "insecure_http"
    return ""


def resolve_api_key(raw: str) -> str:
    """读取服务端密钥；``enc:v1:`` 密文走 secrets_store 解密。"""
    value = (raw or "").strip()
    if not value:
        return ""
    if not value.startswith("enc:v1:"):
        return value
    try:
        return decrypt(value)
    except Exception:
        return ""


def provider_ready(settings: TranscribeSettings) -> tuple[bool, str]:
    """当前配置是否具备调用条件。返回 (可用, 原因码)。"""
    spec = get_spec(settings.provider)
    if spec is None:
        return False, "unknown_provider"
    if settings.provider == "stub":
        return (bool(_STUB_HANDLER), "") if _STUB_HANDLER else (False, "stub_not_armed")
    if spec.requires_base_url:
        reason = validate_base_url(settings.base_url)
        if reason:
            return False, f"base_url_{reason}"
        host = (urlparse(settings.base_url).hostname or "").lower()
        if host in spec.key_required_hosts and not resolve_api_key(settings.api_key):
            return False, "api_key_missing"
    elif not spec.real:
        return False, "stub_not_armed"
    if not settings.model:
        return False, "model_missing"
    return True, ""


def _sanitize_text(text: str) -> str:
    """去掉控制字符（保留换行/制表符），压掉首尾空白。"""
    cleaned = "".join(ch for ch in text if ch in "\n\t" or ord(ch) >= 32)
    return cleaned.strip()


def _retry_after(resp: httpx.Response) -> int:
    raw = resp.headers.get("retry-after", "") if resp is not None else ""
    try:
        return max(1, min(120, int(float(raw))))
    except (TypeError, ValueError):
        return 5


def _safe_raw(resp: httpx.Response, limit: int = 200) -> str:
    """上游响应摘要，仅供调用方脱敏后写诊断，不直接展示。"""
    try:
        return (resp.text or "")[:limit]
    except Exception:
        return ""


def _scrub(text: str, key: str) -> str:
    """把已解析出的密钥从诊断文本里显式抹掉（redact 之外的兜底）。"""
    if not text:
        return ""
    out = text
    if key and len(key) >= 4:
        out = out.replace(key, "[已隐藏]")
    return out[:400]


async def transcribe_openai_compatible(
    settings: TranscribeSettings,
    path: Path,
    *,
    filename: str,
    mime: str,
    language: str,
) -> ProviderResult:
    """调用 OpenAI 兼容的 ``POST {base}/audio/transcriptions`` 接口。

    取消语义：函数内 ``async with httpx.AsyncClient(...)`` 持有连接；调用方 task.cancel() 时
    取消会从 ``client.post`` 抛出，``__aexit__`` 关闭连接（返回 ``False`` 不吞取消）。
    """
    endpoint = settings.base_url.rstrip("/") + "/audio/transcriptions"
    headers: dict[str, str] = {"Accept": "application/json"}
    key = resolve_api_key(settings.api_key)
    # 统一走 upstream.auth_header：空 Key 不发 Authorization，避免空 Bearer 被 httpcore 判死
    headers.update(auth_header(key))
    data: dict[str, str] = {"model": settings.model, "response_format": "json"}
    if language and language != "auto":
        data["language"] = language
    timeout = httpx.Timeout(
        connect=settings.connect_timeout,
        read=settings.read_timeout,
        write=settings.write_timeout,
        pool=settings.pool_timeout,
    )
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            with open(path, "rb") as fh:
                files = {"file": (filename, fh, mime)}
                resp = await client.post(endpoint, headers=headers, data=data, files=files)
    except (httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
        raise ProviderError("unavailable", "转写服务连接超时，请稍后重试", raw=_scrub(type(exc).__name__, key)) from exc
    except (httpx.ReadTimeout, httpx.WriteTimeout) as exc:
        raise ProviderError("timeout", "转写服务响应超时，请稍后重试", raw=_scrub(type(exc).__name__, key)) from exc
    except httpx.HTTPError as exc:
        raise ProviderError("unavailable", "转写服务暂不可用，请稍后重试",
                            raw=_scrub(f"{type(exc).__name__}: {exc}", key)) from exc

    status = int(resp.status_code)
    if status in (401, 403):
        raise ProviderError("rejected_auth", "转写服务鉴权失败，请联系管理员检查配置",
                            upstream_status=status, raw=_scrub(_safe_raw(resp), key))
    if status == 429:
        raise ProviderError("unavailable", "转写服务当前繁忙，请稍后重试",
                            upstream_status=status, retry_after=_retry_after(resp), raw=_scrub(_safe_raw(resp), key))
    if 400 <= status < 500:
        raise ProviderError("rejected", "转写服务拒绝了该音频，请检查音频内容后重试",
                            upstream_status=status, raw=_scrub(_safe_raw(resp), key))
    if status >= 500:
        raise ProviderError("unavailable", "转写服务暂时出错，请稍后重试",
                            upstream_status=status, raw=_scrub(_safe_raw(resp), key))
    if status != 200:
        raise ProviderError("invalid_response", "转写服务返回了无法识别的响应",
                            upstream_status=status, raw=_scrub(_safe_raw(resp), key))
    try:
        body = resp.json()
    except (ValueError, json.JSONDecodeError) as exc:
        raise ProviderError("invalid_response", "转写服务返回了无法识别的响应",
                            upstream_status=status, raw=type(exc).__name__) from exc
    if not isinstance(body, dict):
        raise ProviderError("invalid_response", "转写服务返回了无法识别的响应", upstream_status=status)
    text = body.get("text")
    if not isinstance(text, str):
        raise ProviderError("invalid_response", "转写服务返回了无法识别的响应", upstream_status=status)
    text = _sanitize_text(text)
    if not text:
        raise ProviderError("invalid_response", "转写服务没有返回有效文字", upstream_status=status)
    if len(text) > settings.max_chars:
        raise ProviderError("invalid_response", "转写结果超出长度上限",
                            upstream_status=status, raw=f"chars={len(text)}")
    lang = body.get("language")
    lang = lang.strip() if isinstance(lang, str) else ""
    return ProviderResult(
        text=text,
        language=lang or (language if language != "auto" else settings.default_language),
        model=settings.model,
        provider="openai_compatible",
    )


# ---------------------------------------------------------------- stub（仅测试）
StubHandler = Callable[..., Awaitable[ProviderResult]]
_STUB_HANDLER: StubHandler | None = None


def set_stub(handler: StubHandler | None) -> None:
    """注入 stub 行为（契约测试专用）；传 None 撤销。"""
    global _STUB_HANDLER
    _STUB_HANDLER = handler


def reset_for_tests() -> None:
    global _STUB_HANDLER
    _STUB_HANDLER = None


async def transcribe_stub(
    settings: TranscribeSettings,
    path: Path,
    *,
    filename: str,
    mime: str,
    language: str,
) -> ProviderResult:
    """可控 stub：只有注入了脚本才执行，否则按「未配置真实供应商」失败。"""
    handler = _STUB_HANDLER
    if handler is None:
        raise ProviderError("unavailable", "尚未配置转写服务，请联系管理员")
    result = await handler(settings=settings, path=path, filename=filename, mime=mime, language=language)
    if not isinstance(result, ProviderResult):
        raise ProviderError("invalid_response", "转写服务返回了无法识别的响应")
    return result


# 注册表：新增供应商只需实现一个同签名适配器并在这里登记，业务编排层不变。
Adapters: dict[str, Callable[..., Awaitable[ProviderResult]]] = {
    "openai_compatible": transcribe_openai_compatible,
    "stub": transcribe_stub,
}


async def call_provider(
    settings: TranscribeSettings,
    path: Path,
    *,
    filename: str,
    mime: str,
    language: str,
) -> ProviderResult:
    adapter = Adapters.get(settings.provider)
    if adapter is None:
        raise ProviderError("unavailable", "尚未配置转写服务，请联系管理员", raw="unknown_provider")
    return await adapter(settings, path, filename=filename, mime=mime, language=language)