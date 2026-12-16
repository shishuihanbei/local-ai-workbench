"""UI-04-10 阶段 B：真实 ASR 供应商的可选真实请求测试（默认跳过，绝不进普通 CI）。

硬规则：
- 只有 ``WORKBENCH_REAL_ASR=1`` 且 ``WORKBENCH_REAL_ASR_CONFIRM=I_UNDERSTAND_COST``
  且服务端配置已显式启用（``transcribe_enabled=true``）并具备真实 provider
  （``transcribe_provider=openai_compatible``、合法 ``transcribe_base_url``、
  云端主机还需 ``transcribe_api_key``）时才执行；
- 否则整模块 SKIPPED（记录原因码：``BLOCKED_NO_REAL_ASR_OPT_IN`` / ``BLOCKED_NO_ASR_PROVIDER_CONFIG``），
  SKIPPED 绝不计入 PASS；
- 测试音频只用本模块自己生成的标准库 WAV 静音片段（1.0s，16kHz，单声道），不上传任何私人录音；
- 只断言状态与结构，不打印密钥、不打印完整转写正文；金额由真实调用次数控制（本模块最多 4 次真实请求）。
- 不替代 ``tests/test_ui04_09_transcribe.py`` 的确定性 stub/fake 契约测试。
"""
from __future__ import annotations

import asyncio
import io
import os
import wave
from pathlib import Path

import pytest

from backend.config import load_config
from backend.services import transcribe_provider as provider
from backend.services.stream_diagnostics import redact

pytestmark = pytest.mark.real_asr

OPT_IN = os.getenv("WORKBENCH_REAL_ASR") == "1"
CONFIRM = os.getenv("WORKBENCH_REAL_ASR_CONFIRM") == "I_UNDERSTAND_COST"


def _real_settings():
    return provider.current_settings(load_config())


def _gate_reason(settings) -> str:
    """返回空串表示允许进入真实测试；否则返回 SKIP 原因（不发起任何网络请求）。

    即使已配置 base_url / api_key / model，只要 ``transcribe_enabled`` 未显式启用，
    也绝不发起真实请求（与 ``scripts/real_asr_probe.py`` 的 enabled 闸门保持一致）。
    """
    if not settings.enabled:
        return "BLOCKED_NO_ASR_PROVIDER_CONFIG：transcribe_enabled=false，未显式启用真实转写服务，拒绝发起真实请求"
    ready, why = provider.provider_ready(settings)
    if not ready:
        return f"BLOCKED_NO_ASR_PROVIDER_CONFIG：真实 provider 未就绪（{why}）"
    spec = provider.get_spec(settings.provider)
    if spec is None or not spec.real:
        return "BLOCKED_NO_ASR_PROVIDER_CONFIG：当前配置是 stub，不是真实供应商"
    return ""


def _gate_or_skip():
    if not OPT_IN:
        pytest.skip("BLOCKED_NO_REAL_ASR_OPT_IN：未设置 WORKBENCH_REAL_ASR=1，真实供应商测试默认不执行")
    if not CONFIRM:
        pytest.skip("BLOCKED_NO_REAL_ASR_OPT_IN：未设置 WORKBENCH_REAL_ASR_CONFIRM=I_UNDERSTAND_COST，拒绝产生真实费用")
    settings = _real_settings()
    reason = _gate_reason(settings)
    if reason:
        pytest.skip(reason)
    return settings


def _silence_wav(seconds: float = 1.0, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))
    return buf.getvalue()


def _write(tmp_path: Path, name: str, data: bytes) -> Path:
    p = tmp_path / name
    p.write_bytes(data)
    return p


def test_real_provider_transcribes_synthetic_silence_wav(tmp_path):
    """正常上传+转写：合成静音 WAV（1.0s，16kHz，mono）走真实 openai_compatible 适配。"""
    settings = _gate_or_skip()
    p = _write(tmp_path, "silence-1s.wav", _silence_wav())
    result = asyncio.run(provider.transcribe_openai_compatible(
        settings, p, filename="silence-1s.wav", mime="audio/wav", language="zh"))
    assert isinstance(result.text, str)
    assert result.simulated is False
    assert result.provider == "openai_compatible"
    assert 0 <= len(result.text) <= settings.max_chars
    # 只记录脱敏元数据，不记录转写正文
    print("REAL_ASR_EVIDENCE " + redact(
        f"provider={result.provider} model={result.model} text_len={len(result.text)} "
        f"audio_bytes={p.stat().st_size} simulated={result.simulated}"))


def test_real_provider_auth_failure_is_classified(tmp_path):
    """鉴权失败：故意用无效密钥请求真实配置的 base_url，应归类 rejected_auth（401/403）。"""
    settings = _gate_or_skip()
    bad = provider.TranscribeSettings(**{**settings.__dict__, "api_key": "sk-ui04-10-invalid-key-check"})
    p = _write(tmp_path, "silence-1s.wav", _silence_wav())
    with pytest.raises(provider.ProviderError) as ei:
        asyncio.run(provider.transcribe_openai_compatible(
            bad, p, filename="silence-1s.wav", mime="audio/wav", language="zh"))
    err = ei.value
    assert err.kind == "rejected_auth", (err.kind, err.upstream_status)
    assert err.upstream_status in (401, 403)
    assert "sk-ui04-10-invalid-key-check" not in str(err)
    assert "sk-ui04-10-invalid-key-check" not in redact(err.raw)


def test_real_provider_bad_audio_is_rejected(tmp_path):
    """异常音频：文本冒充 audio/wav，真实供应商必须明确拒绝（4xx 非鉴权 → rejected）才通过。

    unavailable（不可达/429/5xx）、timeout、rejected_auth、invalid_response 均不得 PASS。
    """
    from scripts.real_asr_probe import classify_bad_audio_error

    settings = _gate_or_skip()
    p = _write(tmp_path, "not-audio.wav", b"this is definitely not an audio file\n" * 8)
    try:
        asyncio.run(provider.transcribe_openai_compatible(
            settings, p, filename="not-audio.wav", mime="audio/wav", language="zh"))
    except provider.ProviderError as err:
        verdict = classify_bad_audio_error(err.kind, err.upstream_status or 0)
        assert verdict["status"] == "PASS", (
            f"bad_audio 不得误判：{verdict['detail']} (kind={err.kind}, status={err.upstream_status})")
        assert err.kind == "rejected", (err.kind, err.upstream_status)
        print("REAL_ASR_EVIDENCE " + redact(
            f"scenario=bad_audio kind={err.kind} upstream_status={err.upstream_status}"))
    else:
        pytest.fail("真实供应商接受了伪装成 WAV 的文本音频，需检查适配层校验")


def test_real_provider_timeout_is_classified(tmp_path):
    """请求超时：把读取超时压到极小值，期望归类 timeout（或连接阶段的 unavailable）。"""
    settings = _gate_or_skip()
    tiny = provider.TranscribeSettings(**{**settings.__dict__, "read_timeout": 0.05, "connect_timeout": 0.05})
    p = _write(tmp_path, "silence-1s.wav", _silence_wav())
    with pytest.raises(provider.ProviderError) as ei:
        asyncio.run(provider.transcribe_openai_compatible(
            tiny, p, filename="silence-1s.wav", mime="audio/wav", language="zh"))
    assert ei.value.kind in ("timeout", "unavailable")
    print("REAL_ASR_EVIDENCE " + redact(
        f"scenario=timeout kind={ei.value.kind} upstream_status={ei.value.upstream_status}"))