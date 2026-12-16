"""UI-04-10 阶段 A/B 确定性测试：Provider 注册表、配置校验、凭据安全、探针脚本（无真实网络）。

与 ``tests/test_ui04_10_real_asr.py``（真实请求，默认 SKIPPED）严格分开：
这里所有用例都不发网络请求，可在普通 CI 上无条件通过。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from backend.services import secrets_store, transcribe_provider as provider

ROOT = Path(__file__).resolve().parents[1]
PROBE = ROOT / "scripts" / "real_asr_probe.py"
REAL_TEST = ROOT / "tests" / "test_ui04_10_real_asr.py"


def _settings(**overrides):
    base = dict(
        enabled=True, admin_only=False, provider="openai_compatible",
        base_url="https://asr.example.test/v1", api_key="", model="whisper-1",
        default_language="zh", max_bytes=10 * 1024 * 1024, max_seconds=120.0, max_chars=20000,
        max_concurrent_user=1, max_concurrent_global=4, rpm=10, daily_seconds=600.0,
        daily_requests=200, connect_timeout=5.0, read_timeout=45.0, write_timeout=15.0,
        pool_timeout=5.0, request_timeout=60.0,
    )
    base.update(overrides)
    return provider.TranscribeSettings(**base)


# ---------------------------------------------------------------- 注册表与抽象
def test_provider_registry_is_single_source_of_truth():
    assert set(provider.SUPPORTED_PROVIDERS) == set(provider.PROVIDER_SPECS) == set(provider.Adapters)
    assert provider.PROVIDER_SPECS["openai_compatible"].real is True
    assert provider.PROVIDER_SPECS["stub"].real is False
    assert provider.PROVIDER_LABELS["stub"] == "测试桩（不产生真实转写）"
    # 预设只用于文档/提示：不会改变当前 provider 选择
    assert provider.PROVIDER_PRESETS and all("base_url" in p and "model" in p for p in provider.PROVIDER_PRESETS)


def test_unknown_provider_is_not_ready_and_fails_closed():
    s = _settings(provider="totally-unknown")
    assert provider.provider_ready(s) == (False, "unknown_provider")
    with pytest.raises(provider.ProviderError) as ei:
        import asyncio
        asyncio.run(provider.call_provider(s, ROOT / "README.md", filename="a.wav", mime="audio/wav", language="zh"))
    assert ei.value.kind == "unavailable"


def test_provider_info_has_no_secret_fields():
    s = _settings(base_url="https://secret-host.example.test/v1", api_key="sk-should-not-leak-123456")
    info = provider.provider_info(s)
    assert set(info) == {"provider", "label", "real", "model"}
    blob = json.dumps(info, ensure_ascii=False)
    assert "secret-host" not in blob and "sk-should-not-leak" not in blob


# ---------------------------------------------------------------- base_url 校验
@pytest.mark.parametrize("url,expected", [
    ("", "empty"),
    ("file:///etc/passwd", "scheme"),
    ("ftp://asr.example.test/v1", "scheme"),
    ("https://user:pass@asr.example.test/v1", "credentials"),
    ("https://asr.example.test/v1?api_key=abc", "query"),
    ("https://asr.example.test/v1#frag", "query"),
    ("http://asr.example.test/v1", "insecure_http"),
    ("http://10.0.0.5:8000/v1", "insecure_http"),
    ("http://127.0.0.1:8000/v1", ""),
    ("http://localhost:8000/v1", ""),
    ("http://[::1]:8000/v1", ""),
    ("https://asr.example.test/v1", ""),
])
def test_validate_base_url_rules(url, expected):
    assert provider.validate_base_url(url) == expected


def test_provider_ready_matrix():
    # 1. 空地址 / 不安全 http / 带凭证 → 不可用
    assert provider.provider_ready(_settings(base_url="")) == (False, "base_url_empty")
    assert provider.provider_ready(_settings(base_url="http://api.example.test/v1")) == (False, "base_url_insecure_http")
    assert provider.provider_ready(_settings(base_url="https://u:p@asr.example.test/v1")) == (False, "base_url_credentials")
    # 2. 已知云端主机缺 Key → api_key_missing（不会拿空 Key 去打云端）
    assert provider.provider_ready(_settings(base_url="https://api.openai.com/v1")) == (False, "api_key_missing")
    assert provider.provider_ready(_settings(base_url="https://api.groq.com/openai/v1")) == (False, "api_key_missing")
    # 3. 云端主机配了 Key（含 enc:v1: 密文）→ 就绪
    enc = secrets_store.encrypt("sk-real-cloud-key-778899")
    assert provider.provider_ready(_settings(base_url="https://api.openai.com/v1", api_key=enc)) == (True, "")
    assert provider.provider_ready(_settings(base_url="https://api.openai.com/v1", api_key="sk-plain-123456")) == (True, "")
    # 4. 自建/本地 OpenAI 兼容服务允许无 Key（回环 http 也允许）
    assert provider.provider_ready(_settings(base_url="http://127.0.0.1:8000/v1", api_key="")) == (True, "")
    assert provider.provider_ready(_settings(base_url="https://self-hosted.example.test/v1", api_key="")) == (True, "")
    # 5. 模型缺失 → model_missing；stub 未注入 → stub_not_armed
    assert provider.provider_ready(_settings(model="")) == (False, "model_missing")
    provider.reset_for_tests()
    assert provider.provider_ready(_settings(provider="stub")) == (False, "stub_not_armed")

    async def handler(**kwargs):  # pragma: no cover - 仅用于置位
        raise AssertionError("not called")

    provider.set_stub(handler)
    try:
        assert provider.provider_ready(_settings(provider="stub")) == (True, "")
    finally:
        provider.reset_for_tests()


def test_current_settings_reads_env_and_never_falls_back_to_cross_vendor(monkeypatch):
    monkeypatch.setenv("WORKBENCH_TRANSCRIBE_ENABLED", "1")
    monkeypatch.setenv("WORKBENCH_TRANSCRIBE_PROVIDER", "unknown-vendor")
    s = provider.current_settings()
    assert s.enabled is True
    assert s.provider == ""  # 未注册的供应商不会被当作某个真实厂商去调用
    assert provider.provider_ready(s) == (False, "unknown_provider")
    monkeypatch.setenv("WORKBENCH_TRANSCRIBE_PROVIDER", "stub")
    s2 = provider.current_settings()
    assert s2.provider == "stub"


def test_meta_exposes_provider_name_only(client, monkeypatch):
    monkeypatch.setenv("WORKBENCH_TRANSCRIBE_ENABLED", "1")
    monkeypatch.setenv("WORKBENCH_TRANSCRIBE_PROVIDER", "openai_compatible")
    monkeypatch.setenv("WORKBENCH_TRANSCRIBE_BASE_URL", "https://api.openai.com/v1")
    monkeypatch.setenv("WORKBENCH_TRANSCRIBE_API_KEY", "sk-meta-secret-999888")
    m = client.get("/api/meta").json()
    tr = m["transcribe"]
    assert tr["provider"] == "openai_compatible"
    assert tr["real_provider"] is True
    assert tr["enabled"] is True
    raw = json.dumps(m)
    assert "api.openai.com" not in raw and "sk-meta-secret" not in raw


# ---------------------------------------------------------------- 探针脚本（不联网）
def _run_probe(args: list[str], env_extra: dict[str, str]):
    env = dict(os.environ)
    for k in list(env):
        if k.startswith("WORKBENCH_TRANSCRIBE_") or k == "WORKBENCH_REAL_ASR":
            env.pop(k, None)
    env.update(env_extra)
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run([sys.executable, str(PROBE), *args], capture_output=True,
                          text=True, encoding="utf-8", env=env, timeout=60, cwd=str(ROOT))


def test_probe_reports_blocked_without_config_and_never_prints_key():
    proc = _run_probe([], {"WORKBENCH_TRANSCRIBE_API_KEY": "sk-probe-should-not-print-123456"})
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["status"] == "BLOCKED"
    assert data["run"] is False
    assert data["config"]["has_api_key"] is True
    assert "sk-probe-should-not-print" not in proc.stdout


def test_probe_reports_ready_for_configured_real_provider():
    proc = _run_probe([], {
        "WORKBENCH_TRANSCRIBE_ENABLED": "1",
        "WORKBENCH_TRANSCRIBE_PROVIDER": "openai_compatible",
        "WORKBENCH_TRANSCRIBE_BASE_URL": "https://api.openai.com/v1",
        "WORKBENCH_TRANSCRIBE_API_KEY": "sk-probe-secret-abcdef123456",
    })
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["status"] == "READY"
    assert data["config"]["has_api_key"] is True
    assert data["config"]["base_url_host"] == "https://api.openai.com/..."
    assert "sk-probe-secret" not in proc.stdout
    assert "api.openai.com/v1" not in proc.stdout  # 只给 host，不给完整路径


def test_probe_run_refuses_without_confirm_cost():
    proc = _run_probe(["--run"], {
        "WORKBENCH_TRANSCRIBE_ENABLED": "1",
        "WORKBENCH_TRANSCRIBE_BASE_URL": "https://asr.example.test/v1",
    })
    assert proc.returncode == 2
    data = json.loads(proc.stdout)
    assert data["status"] == "REFUSED" and data["blocking_reason"] == "missing_confirm_cost"


def test_probe_run_blocked_when_provider_not_ready():
    proc = _run_probe(["--run", "--confirm-cost", "2"], {
        "WORKBENCH_TRANSCRIBE_ENABLED": "1",
        "WORKBENCH_TRANSCRIBE_BASE_URL": "",
    })
    assert proc.returncode == 2
    data = json.loads(proc.stdout)
    assert data["status"] == "BLOCKED" and data["blocking_reason"] == "base_url_empty"


def test_probe_refuses_insecure_http_non_loopback():
    proc = _run_probe([], {
        "WORKBENCH_TRANSCRIBE_ENABLED": "1",
        "WORKBENCH_TRANSCRIBE_BASE_URL": "http://asr.example.test/v1",
    })
    data = json.loads(proc.stdout)
    assert data["status"] == "BLOCKED"
    assert data["config"]["reason"] == "base_url_insecure_http"
    # 只允许出现 host 摘要，不能出现完整上游路径
    assert data["config"]["base_url_host"] == "http://asr.example.test/..."
    assert "http://asr.example.test/v1" not in proc.stdout


def test_real_provider_tests_are_skipped_by_default():
    """普通 CI 不持有真实 API Key：真实请求模块默认整模块 SKIPPED，且不能算作 PASS。"""
    env = dict(os.environ)
    for k in list(env):
        if k.startswith("WORKBENCH_TRANSCRIBE_") or k == "WORKBENCH_REAL_ASR" or k == "WORKBENCH_REAL_ASR_CONFIRM":
            env.pop(k, None)
    env["PYTHONIOENCODING"] = "utf-8"
    proc = subprocess.run([sys.executable, "-m", "pytest", "-q", "-rs", str(REAL_TEST)],
                          capture_output=True, text=True, encoding="utf-8", env=env,
                          timeout=120, cwd=str(ROOT))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    out = proc.stdout
    assert "skipped" in out and "passed" not in out.splitlines()[-1], out
    assert "BLOCKED_NO_REAL_ASR_OPT_IN" in out or "BLOCKED_NO_ASR_PROVIDER_CONFIG" in out


# ---------------------------------------------------------------- UI-04-10-R1：门禁与 bad_audio 归因
def _load_module(path: Path, name: str):
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_real_asr_gate_skips_when_disabled_even_with_credentials(monkeypatch):
    """M-2：配置了 base_url/api_key 但 transcribe_enabled=false 时，即使 opt-in 也必须 SKIP。"""
    real_mod = _load_module(REAL_TEST, "ui04_10_real_asr_gate_disabled")
    s = _settings(enabled=False, base_url="https://api.openai.com/v1",
                  api_key="sk-dummy-gate-disabled-123456", model="whisper-1")
    reason = real_mod._gate_reason(s)
    assert "BLOCKED_NO_ASR_PROVIDER_CONFIG" in reason and "transcribe_enabled=false" in reason
    monkeypatch.setattr(real_mod, "OPT_IN", True)
    monkeypatch.setattr(real_mod, "CONFIRM", True)
    monkeypatch.setattr(real_mod, "_real_settings", lambda: s)
    with pytest.raises(pytest.skip.Exception, match="transcribe_enabled=false"):
        real_mod._gate_or_skip()


@pytest.mark.parametrize("overrides,needle", [
    ({"enabled": True, "base_url": "", "api_key": ""}, "base_url_empty"),
    ({"enabled": True, "base_url": "https://api.openai.com/v1", "api_key": ""}, "api_key_missing"),
    ({"enabled": True, "base_url": "https://asr.example.test/v1", "model": ""}, "model_missing"),
    ({"enabled": True, "base_url": "https://asr.example.test/v1", "provider": "stub"}, "stub"),
])
def test_real_asr_gate_skips_missing_or_incomplete_config(overrides, needle):
    real_mod = _load_module(REAL_TEST, "ui04_10_real_asr_gate_missing")
    s = _settings(**overrides)
    reason = real_mod._gate_reason(s)
    assert "BLOCKED_NO_ASR_PROVIDER_CONFIG" in reason and needle in reason


def test_real_asr_gate_allows_enabled_ready_config_without_network(monkeypatch):
    """enabled=true 且配置齐全时门禁放行；门禁本身只做本地配置校验，不访问 Provider。"""
    real_mod = _load_module(REAL_TEST, "ui04_10_real_asr_gate_ready")
    s = _settings(enabled=True, base_url="https://api.openai.com/v1",
                  api_key="sk-dummy-gate-ready-123456", model="whisper-1")

    async def no_network(*args, **kwargs):  # pragma: no cover - 门禁不得调用
        raise AssertionError("门禁逻辑不得发起真实 Provider 请求")

    monkeypatch.setattr(real_mod.provider, "transcribe_openai_compatible", no_network)
    monkeypatch.setattr(real_mod, "OPT_IN", True)
    monkeypatch.setattr(real_mod, "CONFIRM", True)
    monkeypatch.setattr(real_mod, "_real_settings", lambda: s)
    assert real_mod._gate_reason(s) == ""
    got = real_mod._gate_or_skip()
    assert got is s and got.enabled is True


def test_real_asr_module_still_skips_with_opt_in_when_enabled_false(tmp_path):
    """M-2 回归：即使 shell 设置了 opt-in 且配置了 URL/Key，enabled=false 时整模块 SKIP、0 请求。"""
    env = dict(os.environ)
    for k in list(env):
        if k.startswith("WORKBENCH_TRANSCRIBE_") or k == "WORKBENCH_REAL_ASR" or k == "WORKBENCH_REAL_ASR_CONFIRM":
            env.pop(k, None)
    env.update({
        "PYTHONIOENCODING": "utf-8",
        "WORKBENCH_DATA": str(tmp_path),
        "WORKBENCH_REAL_ASR": "1",
        "WORKBENCH_REAL_ASR_CONFIRM": "I_UNDERSTAND_COST",
        "WORKBENCH_TRANSCRIBE_ENABLED": "0",
        "WORKBENCH_TRANSCRIBE_PROVIDER": "openai_compatible",
        "WORKBENCH_TRANSCRIBE_BASE_URL": "https://api.openai.com/v1",
        "WORKBENCH_TRANSCRIBE_API_KEY": "sk-dummy-must-not-be-used-999999",
        "WORKBENCH_TRANSCRIBE_MODEL": "whisper-1",
    })
    proc = subprocess.run([sys.executable, "-m", "pytest", "-q", "-rs", str(REAL_TEST)],
                          capture_output=True, text=True, encoding="utf-8", env=env,
                          timeout=120, cwd=str(ROOT))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    out = proc.stdout
    assert "skipped" in out and "passed" not in out.splitlines()[-1], out
    assert "transcribe_enabled=false" in out, out
    assert "sk-dummy-must-not-be-used" not in out


def _load_probe_module():
    return _load_module(PROBE, "ui04_10_real_asr_probe_under_test")


@pytest.mark.parametrize("kind,status,expected_status,detail", [
    ("rejected", 400, "PASS", "bad_audio_rejected"),
    ("unavailable", 0, "FAIL", "bad_audio_provider_unavailable"),
    ("unavailable", 429, "FAIL", "bad_audio_rate_limited"),
    ("unavailable", 503, "FAIL", "bad_audio_upstream_error"),
    ("timeout", 0, "FAIL", "bad_audio_timeout"),
    ("rejected_auth", 401, "FAIL", "bad_audio_auth_rejected"),
    ("invalid_response", 200, "FAIL", "bad_audio_malformed_response"),
    ("something_else", 0, "FAIL", "bad_audio_unexpected_error_kind"),
])
def test_bad_audio_error_classification_only_passes_expected_rejection(kind, status, expected_status, detail):
    """M-3：只有上游明确拒绝音频（rejected）才能 PASS；其它一律 FAIL 且原因可区分。"""
    probe = _load_probe_module()
    verdict = probe.classify_bad_audio_error(kind, status)
    assert verdict["status"] == expected_status, verdict
    assert verdict["detail"] == detail, verdict


@pytest.mark.parametrize("kind,status,expected_status", [
    ("rejected", 400, "PASS"),
    ("unavailable", 0, "FAIL"),
    ("unavailable", 503, "FAIL"),
    ("timeout", 0, "FAIL"),
    ("rejected_auth", 401, "FAIL"),
    ("invalid_response", 200, "FAIL"),
])
def test_probe_bad_audio_scenario_never_passes_unavailable(monkeypatch, tmp_path, kind, status, expected_status):
    """M-3：mock 驱动探针 _run_scenario('bad_audio')，不访问真实网络。"""
    probe = _load_probe_module()
    s = _settings(enabled=True, base_url="https://api.openai.com/v1",
                  api_key="sk-dummy-probe-bad-audio-123456", model="whisper-1")

    async def fake_transcribe(*args, **kwargs):
        raise provider.ProviderError(kind, "mock upstream error", upstream_status=status,
                                     raw="upstream said sk-dummy-probe-bad-audio-123456")

    monkeypatch.setattr(provider, "transcribe_openai_compatible", fake_transcribe)
    row = probe._run_scenario("bad_audio", {"settings": s}, tmp_path)
    assert row["status"] == expected_status, row
    assert row["kind"] == kind and row["upstream_status"] == status
    blob = json.dumps(row, ensure_ascii=False)
    assert "sk-dummy-probe-bad-audio" not in blob, blob