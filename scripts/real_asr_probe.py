#!/usr/bin/env python
"""UI-04-10 阶段 B：真实 ASR 供应商最小验证探针（默认不联网）。

默认行为（不带 ``--run``）：只读取服务端配置（config.json / ``WORKBENCH_TRANSCRIBE_*``），
判断是否具备真实 provider 条件，输出脱敏 JSON：
- 未配置 → ``status=BLOCKED``、``reason=base_url_empty|base_url_...|api_key_missing|unknown_provider|...``；
- 已配置 → ``status=READY``（仍未发任何网络请求）。

真实调用（会产生真实费用，必须同时给 ``--run --confirm-cost N``）：
- 只允许 ``success / bad_key / bad_audio / timeout / cancel`` 五个场景，每次运行总次数
  ``<= min(N, 4)``；任何一次都会打印脱敏结果（不含密钥、不含转写正文）；
- 测试音频是本脚本现场用标准库 ``wave`` 生成的 1.0s 静音 WAV（16kHz/mono/16bit），
  不上传任何私人或敏感录音；
- ``empty / invalid_response / 429 / 5xx`` 无法在不控上游的情况下强制触发，
  报告为 ``NOT_FORCEABLE_REAL_PROVIDER``，由确定性 fake 测试（tests/test_ui04_09_transcribe.py、
  tests/test_ui04_10_provider.py）覆盖。

用法：
    python scripts/real_asr_probe.py
    python scripts/real_asr_probe.py --run --confirm-cost 2 --scenario success,bad_key
"""
from __future__ import annotations

import argparse
import asyncio
import io
import json
import sys
import time
import wave
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.services import transcribe_provider as provider  # noqa: E402
from backend.services.stream_diagnostics import redact  # noqa: E402

SCENARIO_COST = {"success": 1, "bad_key": 1, "bad_audio": 1, "timeout": 1, "cancel": 1}
MAX_CALLS_PER_RUN = 4
NOT_FORCEABLE = ("empty_text", "invalid_response", "rate_limited_429", "server_error_5xx")


def classify_bad_audio_error(kind: str, upstream_status: int = 0) -> dict:
    """bad_audio 场景的错误归因（纯函数，可 mock 测试）。

    只有上游正常处理并明确拒绝该音频（非鉴权的 4xx → ``rejected``）才允许 PASS；
    鉴权失败、限流/上游 5xx/网络不可用、超时、协议异常（invalid_response）均判 FAIL，
    并保留固定 ``detail`` 便于区分原因，绝不能被误记为 bad_audio 拒绝成功。
    """
    if kind == "rejected":
        return {"status": "PASS", "detail": "bad_audio_rejected"}
    if kind == "rejected_auth":
        detail = "auth_rejected"
    elif kind == "timeout":
        detail = "timeout"
    elif kind == "unavailable":
        if upstream_status == 429:
            detail = "rate_limited"
        elif upstream_status and upstream_status >= 500:
            detail = "upstream_error"
        else:
            detail = "provider_unavailable"
    elif kind == "invalid_response":
        detail = "malformed_response"
    else:
        detail = "unexpected_error_kind"
    return {"status": "FAIL", "detail": f"bad_audio_{detail}"}


def _host_only(url: str) -> str:
    try:
        parsed = urlparse(url or "")
        return f"{parsed.scheme}://{parsed.hostname}{':' + str(parsed.port) if parsed.port else ''}/..." if parsed.hostname else ""
    except ValueError:
        return ""


def _silence_wav(seconds: float = 1.0, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))
    return buf.getvalue()


def _config_block() -> dict:
    settings = provider.current_settings()
    ready, why = provider.provider_ready(settings)
    info = provider.provider_info(settings)
    return {
        "enabled": settings.enabled,
        "provider": info["provider"],
        "provider_label": info["label"],
        "real_provider": info["real"],
        "model": settings.model,
        "base_url_host": _host_only(settings.base_url),
        "has_api_key": bool(provider.resolve_api_key(settings.api_key)),
        "ready": ready,
        "reason": why,
        "settings": settings,
    }


def _run_scenario(name: str, cfg: dict, workdir: Path) -> dict:
    settings = cfg["settings"]
    wav = _silence_wav()
    wav_path = workdir / "probe-silence-1s.wav"
    wav_path.write_bytes(wav)
    audio_meta = {"source": "generated_stdout_wave_silence", "seconds": 1.0, "rate": 16000,
                  "channels": 1, "sample_width": 2, "bytes": len(wav), "private_audio": False}
    started = time.monotonic()
    row: dict = {"scenario": name, "audio": audio_meta}

    async def _call(s, path, filename="probe-silence-1s.wav", mime="audio/wav"):
        return await provider.transcribe_openai_compatible(
            s, path, filename=filename, mime=mime, language="zh")

    try:
        if name == "success":
            res = asyncio.run(_call(settings, wav_path))
            row.update({"status": "PASS", "provider": res.provider, "simulated": res.simulated,
                        "text_len": len(res.text), "elapsed_ms": int((time.monotonic() - started) * 1000)})
        elif name == "bad_key":
            bad = provider.TranscribeSettings(**{**settings.__dict__, "api_key": "sk-ui04-10-invalid-key-check"})
            try:
                asyncio.run(_call(bad, wav_path))
                row.update({"status": "FAIL", "detail": "bad_key_unexpectedly_succeeded"})
            except provider.ProviderError as err:
                row.update({"status": "PASS" if err.kind == "rejected_auth" else "FAIL",
                            "kind": err.kind, "upstream_status": err.upstream_status,
                            "raw": redact(err.raw)})
        elif name == "bad_audio":
            bad_path = workdir / "probe-not-audio.wav"
            bad_path.write_bytes(b"this is definitely not an audio file\n" * 8)
            try:
                asyncio.run(_call(settings, bad_path, filename="probe-not-audio.wav"))
                row.update({"status": "FAIL", "detail": "bad_audio_unexpectedly_succeeded"})
            except provider.ProviderError as err:
                row.update(classify_bad_audio_error(err.kind, err.upstream_status or 0))
                row.update({"kind": err.kind, "upstream_status": err.upstream_status,
                            "raw": redact(err.raw)})
        elif name == "timeout":
            tiny = provider.TranscribeSettings(**{**settings.__dict__, "read_timeout": 0.05, "connect_timeout": 0.05})
            try:
                asyncio.run(_call(tiny, wav_path))
                row.update({"status": "FAIL", "detail": "timeout_unexpectedly_succeeded"})
            except provider.ProviderError as err:
                ok = err.kind in ("timeout", "unavailable")
                row.update({"status": "PASS" if ok else "FAIL", "kind": err.kind,
                            "upstream_status": err.upstream_status})
        elif name == "cancel":
            async def _cancel_after_start():
                task = asyncio.create_task(_call(settings, wav_path))
                await asyncio.sleep(0.05)
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    return True
                return False
            cancelled = asyncio.run(_cancel_after_start())
            row.update({"status": "PASS" if cancelled else "FAIL", "cancelled": bool(cancelled)})
        else:
            row.update({"status": "SKIPPED", "detail": f"unsupported_scenario:{name}"})
    except provider.ProviderError as err:
        row.update({"status": "FAIL", "kind": err.kind, "upstream_status": err.upstream_status,
                    "retry_after": err.retry_after, "raw": redact(err.raw)})
    except Exception as exc:  # 不打印原始异常里可能夹带的 URL/凭证
        row.update({"status": "FAIL", "detail": f"unexpected:{type(exc).__name__}"})
    return row


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="真实 ASR 供应商最小验证探针（默认不联网）")
    ap.add_argument("--run", action="store_true", help="真正发起请求（会产生费用）")
    ap.add_argument("--confirm-cost", type=int, default=0, help="确认允许的最大真实请求次数（<=4）")
    ap.add_argument("--scenario", default="success,bad_key,bad_audio,timeout,cancel",
                    help="逗号分隔的场景列表")
    args = ap.parse_args(argv)

    cfg = _config_block()
    settings = cfg.pop("settings")
    names = [n.strip() for n in args.scenario.split(",") if n.strip()]
    report: dict = {
        "generated_for": "UI-04-10 real ASR provider probe",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "config": cfg,
        "run": bool(args.run),
        "confirm_cost": int(args.confirm_cost),
        "max_calls_per_run": MAX_CALLS_PER_RUN,
        "scenarios": [],
        "not_forceable_on_real_provider": list(NOT_FORCEABLE),
        "note": "测试音频为现场生成的 1.0s 静音 WAV；不上传私人录音；不输出密钥或转写正文。",
    }

    if not args.run:
        report["status"] = "READY" if (cfg["ready"] and cfg["real_provider"]) else "BLOCKED"
        if report["status"] == "BLOCKED":
            report["blocking_reason"] = "not_enabled" if not cfg["enabled"] else (cfg["reason"] or "provider_not_real")
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if not cfg["enabled"]:
        report["status"] = "BLOCKED"
        report["blocking_reason"] = "transcribe_enabled_false"
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 2
    if not cfg["real_provider"] or not cfg["ready"]:
        report["status"] = "BLOCKED"
        report["blocking_reason"] = cfg["reason"] or "provider_not_ready"
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 2
    if args.confirm_cost <= 0:
        report["status"] = "REFUSED"
        report["blocking_reason"] = "missing_confirm_cost"
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 2

    budget = min(int(args.confirm_cost), MAX_CALLS_PER_RUN)
    used = 0
    import tempfile
    with tempfile.TemporaryDirectory(prefix="asr-probe-") as td:
        for name in names:
            cost = SCENARIO_COST.get(name, 0)
            if cost and used + cost > budget:
                report["scenarios"].append({"scenario": name, "status": "SKIPPED",
                                            "detail": "cost_budget_exhausted"})
                continue
            used += cost
            report["scenarios"].append(_run_scenario(name, {"settings": settings}, Path(td)))
    report["calls_used"] = used
    report["status"] = "RAN"
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())