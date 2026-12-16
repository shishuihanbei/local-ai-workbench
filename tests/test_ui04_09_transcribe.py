"""UI-04-09 确定性测试：POST /api/transcribe（全部 fake/stub，无真实网络、无 sleep 等待）。

覆盖：音频验证（空/损坏/不支持/MIME 与扩展名不一致/超限/缺失参数）· 鉴权与安全
（未登录/无权限/跨用户会话/CSRF/恶意文件名/不可信上游 URL/脱敏）· 上游供应商
（成功/401/403/429/500/连接失败/读超时/格式错误/空文本）· 取消与配额
（用户取消/客户端断开/上游确实被取消且连接关闭/配额耗尽/并发限制/超时不重复扣减/
失败重试不重复扣减/临时文件清理/审计完整性）。

约定：所有环境变量通过 monkeypatch 注入 ``WORKBENCH_TRANSCRIBE_*``，走真实 ``load_config`` 路径；
stub 供应商通过 ``transcribe_provider.set_stub`` 注入；每个用例前自动 ``transcribe.reset_for_tests()``。
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import time
import uuid
import wave
from pathlib import Path

import httpx
import pytest

from backend import errors
from backend.db import execute, fetch_all, fetch_one
from backend.services import transcribe, transcribe_provider as provider

ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------- 夹具与工具
@pytest.fixture(autouse=True)
def _reset_transcribe():
    transcribe.reset_for_tests()
    yield
    transcribe.reset_for_tests()


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


def _env(monkeypatch, **kv):
    base = {
        "ENABLED": "1", "PROVIDER": "stub", "ADMIN_ONLY": "0", "RPM": "100",
        "MAX_BYTES": str(1024 * 1024), "MAX_SECONDS": "30", "MAX_CHARS": "20000",
        "MAX_CONCURRENT_USER": "1", "MAX_CONCURRENT_GLOBAL": "4",
        "DAILY_SECONDS": "600", "DAILY_REQUESTS": "200",
        "REQUEST_TIMEOUT": "5", "CONNECT_TIMEOUT": "1", "READ_TIMEOUT": "2",
        "WRITE_TIMEOUT": "2", "POOL_TIMEOUT": "1",
        "PROVIDER_URL": "", "API_KEY": "", "BASE_URL": "",
    }
    base.update(kv)
    for key, value in base.items():
        monkeypatch.setenv(f"WORKBENCH_TRANSCRIBE_{key}", str(value))


def _wav(seconds: float = 1.0, rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))
    return buf.getvalue()


def _make_user(client, admin_token: str) -> tuple[str, int]:
    name = "tr_" + uuid.uuid4().hex[:10]
    r = client.post("/api/users", headers=auth(admin_token), json={
        "username": name, "password": "Pytest-pass-2026", "role": "user"})
    assert r.status_code == 200, r.text
    r = client.post("/api/auth/login", json={"username": name, "password": "Pytest-pass-2026"})
    assert r.status_code == 200, r.text
    token = r.json()["access_token"]
    client.cookies.clear()  # 不留会话 cookie，后续用例一律显式用 Bearer
    uid = asyncio.run(fetch_one("SELECT id FROM users WHERE username=?", (name,)))["id"]
    return token, int(uid)


def _ok_stub(record: dict | None = None, text: str = "你好世界"):
    async def handler(*, settings, path, filename, mime, language):
        data = Path(path).read_bytes()
        if record is not None:
            record.update({"bytes": len(data), "filename": filename, "mime": mime,
                           "language": language, "settings": settings})
        return provider.ProviderResult(text=text, language="zh", model=settings.model,
                                       provider="stub", simulated=True)
    return handler


def _post(client, token: str, *, wav_bytes: bytes | None = None, filename: str = "a.wav",
          content_type: str = "audio/wav", data: dict | None = None, headers: dict | None = None):
    h = auth(token)
    if headers:
        h.update(headers)
    files = {"file": (filename, wav_bytes, content_type)} if wav_bytes is not None else None
    return client.post("/api/transcribe", headers=h, files=files, data=data or {})


class _FakeAsyncClient:
    """替代 httpx.AsyncClient：记录调用、模拟状态码/异常/挂起，验证取消时连接是否关闭。"""

    behavior = None          # httpx.Response | Exception | callable(client, url, headers, data, files)
    instances: list["_FakeAsyncClient"] = []

    def __init__(self, timeout=None, **kwargs):
        self.timeout = timeout
        self.kwargs = kwargs
        self.closed = False
        self.calls: list[dict] = []
        type(self).instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        self.closed = True
        return False

    async def post(self, url, headers=None, data=None, files=None, **kwargs):
        self.calls.append({"url": url, "headers": dict(headers or {}), "data": dict(data or {})})
        behavior = type(self).behavior
        if isinstance(behavior, Exception):
            raise behavior
        if callable(behavior):
            return await behavior(self, url, headers, data, files)
        return behavior


@pytest.fixture
def fake_httpx(monkeypatch):
    _FakeAsyncClient.behavior = None
    _FakeAsyncClient.instances = []
    monkeypatch.setattr(provider.httpx, "AsyncClient", _FakeAsyncClient)
    return _FakeAsyncClient


def _resp(status: int = 200, *, json_body=None, text: str | None = None, headers: dict | None = None):
    url = "https://asr.example.test/v1/audio/transcriptions"
    if json_body is not None:
        r = httpx.Response(status, json=json_body, headers=headers)
        r._request = httpx.Request("POST", url)
        return r
    r = httpx.Response(status, text=text or "", headers=headers)
    r._request = httpx.Request("POST", url)
    return r


def _openai_env(monkeypatch, **kv):
    values = {"PROVIDER": "openai_compatible", "BASE_URL": "https://asr.example.test/v1",
              "API_KEY": "sk-test-secret-abcdef123456"}
    values.update(kv)
    _env(monkeypatch, **values)


# ================================================================ 音频验证 1-8
def test_01_empty_audio_rejected(client, admin_token, monkeypatch):
    _env(monkeypatch)
    provider.set_stub(_ok_stub())
    tok, _ = _make_user(client, admin_token)
    r = _post(client, tok, wav_bytes=b"")
    assert r.status_code == 400
    body = r.json()
    assert body["code"] == errors.INVALID_AUDIO and body["retryable"] is False
    assert body["request_id"]


def test_02_corrupted_wav_rejected(client, admin_token, monkeypatch):
    _env(monkeypatch)
    provider.set_stub(_ok_stub())
    tok, _ = _make_user(client, admin_token)
    broken = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 40  # 头是 WAV，但 fmt/数据无法解析
    r = _post(client, tok, wav_bytes=broken)
    assert r.status_code == 400
    assert r.json()["code"] == errors.INVALID_AUDIO


def test_03_unsupported_format_magic_rejected(client, admin_token, monkeypatch):
    _env(monkeypatch)
    provider.set_stub(_ok_stub())
    tok, _ = _make_user(client, admin_token)
    r = _post(client, tok, wav_bytes=b"GIF89a" + b"\x00" * 64, filename="a.gif",
              content_type="application/octet-stream")
    assert r.status_code == 415
    body = r.json()
    assert body["code"] == errors.UNSUPPORTED_FORMAT and body["retryable"] is False


def test_04_mime_mismatch_with_content_rejected(client, admin_token, monkeypatch):
    _env(monkeypatch)
    provider.set_stub(_ok_stub())
    tok, _ = _make_user(client, admin_token)
    # 内容是真 WAV，但 MIME 声称 audio/mpeg
    r = _post(client, tok, wav_bytes=_wav(1.0), filename="a.wav", content_type="audio/mpeg")
    assert r.status_code == 400
    assert r.json()["code"] == errors.INVALID_AUDIO


def test_05_extension_mismatch_with_content_rejected(client, admin_token, monkeypatch):
    _env(monkeypatch)
    provider.set_stub(_ok_stub())
    tok, _ = _make_user(client, admin_token)
    # 内容是真 WAV，但扩展名是 .mp3
    r = _post(client, tok, wav_bytes=_wav(1.0), filename="a.mp3", content_type="audio/wav")
    assert r.status_code == 400
    assert r.json()["code"] == errors.INVALID_AUDIO


def test_06_file_too_large_rejected(client, admin_token, monkeypatch):
    _env(monkeypatch, MAX_BYTES="2000")
    called = {"n": 0}

    async def handler(**kw):
        called["n"] += 1
        return provider.ProviderResult(text="不该执行")

    provider.set_stub(handler)
    tok, _ = _make_user(client, admin_token)
    r = _post(client, tok, wav_bytes=_wav(1.0))  # 32044 字节 > 2000
    assert r.status_code == 413
    body = r.json()
    assert body["code"] == errors.AUDIO_TOO_LARGE and body["retryable"] is False
    assert called["n"] == 0
    assert not list(transcribe._tmp_dir().glob("*.part")), "超限后临时文件必须清理"


def test_07_audio_too_long_rejected(client, admin_token, monkeypatch):
    _env(monkeypatch, MAX_SECONDS="2")
    called = {"n": 0}

    async def handler(**kw):
        called["n"] += 1
        return provider.ProviderResult(text="不该执行")

    provider.set_stub(handler)
    tok, _ = _make_user(client, admin_token)
    r = _post(client, tok, wav_bytes=_wav(3.0))
    assert r.status_code == 413
    assert r.json()["code"] == errors.AUDIO_TOO_LONG
    assert called["n"] == 0


def test_08_missing_file_and_bad_language(client, admin_token, monkeypatch):
    _env(monkeypatch)
    provider.set_stub(_ok_stub())
    tok, _ = _make_user(client, admin_token)
    r = client.post("/api/transcribe", headers=auth(tok), data={"language": "zh"})
    assert r.status_code == 400
    assert r.json()["code"] == errors.INVALID_AUDIO
    r = _post(client, tok, wav_bytes=_wav(0.5), data={"language": "zh; DROP TABLE"})
    assert r.status_code == 400
    assert r.json()["code"] == errors.INVALID_LANGUAGE


def test_08b_invalid_client_request_id_and_conversation_id(client, admin_token, monkeypatch):
    _env(monkeypatch)
    provider.set_stub(_ok_stub())
    tok, _ = _make_user(client, admin_token)
    r = _post(client, tok, wav_bytes=_wav(0.5), data={"client_request_id": "bad id!"})
    assert r.status_code == 400 and r.json()["code"] == "validation_error"
    r = _post(client, tok, wav_bytes=_wav(0.5), data={"conversation_id": "abc"})
    assert r.status_code == 400 and r.json()["code"] == "validation_error"


# ================================================================ 鉴权与安全 9-15
def test_09_unauthenticated_rejected(client, monkeypatch):
    _env(monkeypatch)
    provider.set_stub(_ok_stub())
    r = client.post("/api/transcribe", files={"file": ("a.wav", _wav(0.5), "audio/wav")})
    assert r.status_code == 401
    assert r.json()["code"] == "unauthorized"


def test_10_no_permission_rejected(client, admin_token, monkeypatch):
    tok, _ = _make_user(client, admin_token)
    # 总开关关闭 → 403 forbidden
    _env(monkeypatch, ENABLED="0")
    provider.set_stub(_ok_stub())
    r = _post(client, tok, wav_bytes=_wav(0.5))
    assert r.status_code == 403 and r.json()["code"] == "forbidden"
    # 仅管理员可用时，普通用户 → 403 forbidden
    _env(monkeypatch, ADMIN_ONLY="1")
    r = _post(client, tok, wav_bytes=_wav(0.5))
    assert r.status_code == 403 and r.json()["code"] == "forbidden"


def test_11_cross_user_conversation_rejected(client, admin_token, monkeypatch):
    _env(monkeypatch)
    provider.set_stub(_ok_stub())
    tok_a, uid_a = _make_user(client, admin_token)
    tok_b, _ = _make_user(client, admin_token)
    now = time.time()
    cid = asyncio.run(execute(
        "INSERT INTO conversations(user_id,title,created_at,updated_at) VALUES(?,?,?,?)",
        (uid_a, "A 的会话", now, now)))
    # 本人可用
    r = _post(client, tok_a, wav_bytes=_wav(0.5), data={"conversation_id": str(cid)})
    assert r.status_code == 200, r.text
    # 他人会话：按仓库约定不泄露存在性 → 404 conversation_not_found
    r = _post(client, tok_b, wav_bytes=_wav(0.5), data={"conversation_id": str(cid)})
    assert r.status_code == 404 and r.json()["code"] == errors.CONVERSATION_NOT_FOUND


def test_12_csrf_required_for_cookie_session(client, admin_token, monkeypatch):
    _env(monkeypatch)
    provider.set_stub(_ok_stub())
    name = "tr_csrf_" + uuid.uuid4().hex[:8]
    r = client.post("/api/users", headers=auth(admin_token), json={
        "username": name, "password": "Pytest-pass-2026", "role": "user"})
    assert r.status_code == 200, r.text
    try:
        r = client.post("/api/auth/login", json={"username": name, "password": "Pytest-pass-2026"})
        assert r.status_code == 200, r.text
        csrf = client.cookies.get("wb_csrf")
        assert csrf, "登录后应下发 wb_csrf"
        # 无 CSRF 头（cookie 会话）→ 403 csrf_invalid
        r = client.post("/api/transcribe", files={"file": ("a.wav", _wav(0.5), "audio/wav")})
        assert r.status_code == 403 and r.json()["code"] == errors.CSRF_INVALID
        # 带匹配的 CSRF 头 → 放行
        r = client.post("/api/transcribe", headers={"X-CSRF-Token": csrf},
                        files={"file": ("a.wav", _wav(0.5), "audio/wav")})
        assert r.status_code == 200, r.text
    finally:
        client.cookies.clear()


def test_13_malicious_filename_is_neutralized(client, admin_token, monkeypatch):
    _env(monkeypatch)
    seen: dict = {}
    provider.set_stub(_ok_stub(record=seen))
    tok, _ = _make_user(client, admin_token)
    evil = "../../../../etc/passwd\x00.wav"
    r = _post(client, tok, wav_bytes=_wav(0.5), filename=evil, content_type="audio/wav")
    assert r.status_code == 200, r.text
    assert seen["filename"] == "audio.wav", "传给上游的文件名必须是固定安全名"
    assert seen["mime"] == "audio/wav"
    tmp = transcribe._tmp_dir()
    assert not list(tmp.glob("*.part")), "临时文件必须清理"
    # 工作区内没有生成任何以 evil 命名的文件
    assert not (ROOT / "evil.wav").exists()


def test_14_untrusted_upstream_url_never_used(client, admin_token, monkeypatch, fake_httpx):
    tok, _ = _make_user(client, admin_token)
    # (a) 客户端表单里塞 base_url/url 字段 → 被忽略，仍用服务端配置的 stub
    _env(monkeypatch)
    seen: dict = {}
    provider.set_stub(_ok_stub(record=seen))
    r = _post(client, tok, wav_bytes=_wav(0.5),
              data={"base_url": "http://169.254.169.254/latest/meta-data/", "url": "http://evil.test"})
    assert r.status_code == 200, r.text
    assert seen["settings"].base_url == ""
    # (b) 服务端配置成非 http(s) 地址 → 拒绝，不发起任何上游请求
    _env(monkeypatch, PROVIDER="openai_compatible", BASE_URL="file:///etc/passwd")
    r = _post(client, tok, wav_bytes=_wav(0.5))
    assert r.status_code == 503 and r.json()["code"] == errors.PROVIDER_UNAVAILABLE
    assert "file://" not in r.text and "/etc/passwd" not in r.text
    # (c) 配置里带凭证的 URL → 拒绝
    _env(monkeypatch, PROVIDER="openai_compatible", BASE_URL="https://user:pass@asr.example.test/v1")
    r = _post(client, tok, wav_bytes=_wav(0.5))
    assert r.status_code == 503 and r.json()["code"] == errors.PROVIDER_UNAVAILABLE
    assert "pass" not in r.text and "asr.example.test" not in r.text
    assert fake_httpx.instances == [], "不可信配置不得触发任何上游连接"


def test_15_sensitive_data_redacted(client, admin_token, monkeypatch, fake_httpx, caplog):
    _openai_env(monkeypatch, API_KEY="enc_plain_secret_key_99887766")
    tok, _ = _make_user(client, admin_token)
    secret = "enc_plain_secret_key_99887766"
    leak = (f"boom https://asr.example.test/v1?api_key={secret} "
            f"Authorization: Bearer {secret} Cookie: wb_session=abc123")
    fake_httpx.behavior = httpx.ConnectError(leak)
    with caplog.at_level(logging.WARNING, logger="workbench"):
        r = _post(client, tok, wav_bytes=_wav(0.5))
    assert r.status_code == 503
    body_text = r.text
    assert secret not in body_text and "asr.example.test" not in body_text
    assert "wb_session" not in body_text
    logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert secret not in logs, "密钥不得进日志"
    assert "wb_session=abc123" not in logs, "Cookie 不得进日志"
    rid = r.json()["request_id"]
    row = asyncio.run(fetch_one(
        "SELECT detail FROM audit_logs WHERE action='transcribe' AND target=?", (f"req:{rid}",)))
    assert row is not None
    assert secret not in row["detail"] and "wb_session=abc123" not in row["detail"]
    # 授权头确实按服务端配置带上了，但不在日志/响应里
    assert fake_httpx.instances and fake_httpx.instances[0].calls[0]["headers"]["Authorization"] == f"Bearer {secret}"


# ================================================================ 上游供应商 16-24
def test_16_success_transcription_contract(client, admin_token, monkeypatch):
    _env(monkeypatch)
    seen: dict = {}
    provider.set_stub(_ok_stub(record=seen, text="今天天气不错"))
    tok, uid = _make_user(client, admin_token)
    r = _post(client, tok, wav_bytes=_wav(1.0), data={"language": "zh"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["text"] == "今天天气不错"
    assert body["provider"] == "stub" and body["simulated"] is True, "stub 结果必须明确标注 simulated"
    assert body["language"] == "zh"
    assert body["audio_bytes"] == len(_wav(1.0))
    assert abs(body["audio_seconds"] - 1.0) < 0.01
    assert body["request_id"] and r.headers.get("X-Request-Id") == body["request_id"]
    assert seen["filename"] == "audio.wav"
    row = asyncio.run(fetch_one("SELECT * FROM transcribe_usage WHERE request_id=?", (body["request_id"],)))
    assert row["status"] == "ok" and row["charged_seconds"] == pytest.approx(1.0, abs=0.01)
    used, cnt = asyncio.run(transcribe.usage_today(uid))
    assert used == pytest.approx(1.0, abs=0.01) and cnt == 1


def _provider_case(client, admin_token, monkeypatch, fake_httpx, behavior, expect_status, expect_code):
    _openai_env(monkeypatch)
    fake_httpx.behavior = behavior
    tok, _ = _make_user(client, admin_token)
    r = _post(client, tok, wav_bytes=_wav(1.0))
    assert r.status_code == expect_status, r.text
    body = r.json()
    assert body["code"] == expect_code
    assert body["request_id"]
    return r, body


def test_17_provider_401_maps_to_rejected(client, admin_token, monkeypatch, fake_httpx):
    r, body = _provider_case(client, admin_token, monkeypatch, fake_httpx,
                             _resp(401, text="invalid api key for internal-host"), 502,
                             errors.PROVIDER_REJECTED)
    assert body["retryable"] is False
    assert "internal-host" not in r.text


def test_18_provider_403_maps_to_rejected(client, admin_token, monkeypatch, fake_httpx):
    r, body = _provider_case(client, admin_token, monkeypatch, fake_httpx,
                             _resp(403, text="forbidden upstream"), 502, errors.PROVIDER_REJECTED)
    assert body["retryable"] is False and "forbidden upstream" not in r.text


def test_19_provider_429_maps_to_unavailable_with_retry_after(client, admin_token, monkeypatch, fake_httpx):
    r, body = _provider_case(client, admin_token, monkeypatch, fake_httpx,
                             _resp(429, text="slow down", headers={"Retry-After": "7"}), 503,
                             errors.PROVIDER_UNAVAILABLE)
    assert body["retryable"] is True and body.get("retry_after") == 7


def test_20_provider_500_maps_to_unavailable(client, admin_token, monkeypatch, fake_httpx):
    r, body = _provider_case(client, admin_token, monkeypatch, fake_httpx,
                             _resp(500, text="Traceback ... internal"), 503, errors.PROVIDER_UNAVAILABLE)
    assert body["retryable"] is True and "Traceback" not in r.text


def test_21_provider_connect_error_maps_to_unavailable(client, admin_token, monkeypatch, fake_httpx):
    r, body = _provider_case(client, admin_token, monkeypatch, fake_httpx,
                             httpx.ConnectError("connection refused"), 503, errors.PROVIDER_UNAVAILABLE)
    assert body["retryable"] is True


def test_22_provider_read_timeout_maps_to_timeout(client, admin_token, monkeypatch, fake_httpx):
    r, body = _provider_case(client, admin_token, monkeypatch, fake_httpx,
                             httpx.ReadTimeout("read timed out"), 504, errors.TRANSCRIPTION_TIMEOUT)
    assert body["retryable"] is True


def test_23_provider_invalid_response_shape(client, admin_token, monkeypatch, fake_httpx):
    r, body = _provider_case(client, admin_token, monkeypatch, fake_httpx,
                             _resp(200, text="<html>gateway</html>"), 502,
                             errors.PROVIDER_INVALID_RESPONSE)
    assert body["retryable"] is True and "gateway" not in r.text
    r, body = _provider_case(client, admin_token, monkeypatch, fake_httpx,
                             _resp(200, json_body={"text": 123}), 502, errors.PROVIDER_INVALID_RESPONSE)
    assert body["retryable"] is True


def test_24_provider_empty_text_is_invalid_response(client, admin_token, monkeypatch, fake_httpx):
    r, body = _provider_case(client, admin_token, monkeypatch, fake_httpx,
                             _resp(200, json_body={"text": "   \n "}), 502,
                             errors.PROVIDER_INVALID_RESPONSE)
    assert body["retryable"] is True
    # 超长文本同样按无效响应处理
    _openai_env(monkeypatch, MAX_CHARS="100")
    fake_httpx.behavior = _resp(200, json_body={"text": "长" * 101})
    tok, _ = _make_user(client, admin_token)
    r = _post(client, tok, wav_bytes=_wav(1.0))
    assert r.status_code == 502 and r.json()["code"] == errors.PROVIDER_INVALID_RESPONSE


# ================================================================ 取消与配额 25-33
def test_25_user_cancel_stops_provider(client, admin_token, monkeypatch):
    from backend.main import app
    _env(monkeypatch, RPM="50")
    tok, uid = _make_user(client, admin_token)
    other_tok, _ = _make_user(client, admin_token)
    flags = {"entered": False, "cancelled": False}
    evt: dict = {}

    async def slow_stub(*, settings, path, filename, mime, language):
        flags["entered"] = True
        evt["entered"].set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            flags["cancelled"] = True
            raise
        return provider.ProviderResult(text="不该到这里")

    provider.set_stub(slow_stub)

    async def main():
        evt["entered"] = asyncio.Event()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
            task = asyncio.create_task(ac.post(
                "/api/transcribe", headers=auth(tok),
                files={"file": ("a.wav", _wav(1.0), "audio/wav")}))
            await evt["entered"].wait()
            rid = transcribe.gate().snapshot()["active_requests"][0]
            # 他人取消 → 403 forbidden
            r_forbid = await ac.post(f"/api/transcribe/{rid}/cancel", headers=auth(other_tok))
            assert r_forbid.status_code == 403 and r_forbid.json()["code"] == "forbidden"
            # 不存在的请求 → 404
            r_missing = await ac.post("/api/transcribe/nope/cancel", headers=auth(tok))
            assert r_missing.status_code == 404
            # 本人取消 → 200
            r_ok = await ac.post(f"/api/transcribe/{rid}/cancel", headers=auth(tok))
            assert r_ok.status_code == 200 and r_ok.json()["cancelled"] is True
            resp = await task
            return resp

    resp = asyncio.run(main())
    assert resp.status_code == 499, resp.text
    body = resp.json()
    assert body["code"] == errors.TRANSCRIPTION_CANCELLED
    assert body["cancellation_reason"] == "user_cancelled"
    assert flags["entered"] is True and flags["cancelled"] is True, "取消必须真正取消上游任务"
    row = asyncio.run(fetch_one("SELECT * FROM transcribe_usage WHERE request_id=?", (body["request_id"],)))
    assert row["status"] == "cancelled" and row["charged_seconds"] == 0
    assert row["cancellation_reason"] == "user_cancelled"
    snap = transcribe.gate().snapshot()
    assert snap["global_active"] == 0 and snap["active_requests"] == []
    assert not list(transcribe._tmp_dir().glob("*.part"))
    audit_row = asyncio.run(fetch_one(
        "SELECT status, detail FROM audit_logs WHERE action='transcribe' AND target=?",
        (f"req:{body['request_id']}",)))
    assert audit_row is not None and audit_row["status"] == "cancelled"
    assert json.loads(audit_row["detail"])["cancellation_reason"] == "user_cancelled"


def test_26_client_disconnect_cancels_provider(client, admin_token, monkeypatch):
    _env(monkeypatch, RPM="50")
    monkeypatch.setattr(transcribe, "DISCONNECT_POLL", 0.01)
    flags = {"entered": False, "cancelled": False}
    evt: dict = {}

    async def slow_stub(*, settings, path, filename, mime, language):
        flags["entered"] = True
        if "entered" in evt:
            evt["entered"].set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            flags["cancelled"] = True
            raise
        return provider.ProviderResult(text="不该到这里")

    provider.set_stub(slow_stub)
    tok, _ = _make_user(client, admin_token)
    # 第一次问「断了吗」返回 False，第二次返回 True —— 模拟客户端中途断开
    calls = {"n": 0}

    async def disconnected(_request):
        calls["n"] += 1
        return calls["n"] >= 2

    monkeypatch.setattr(transcribe, "request_disconnected", disconnected)
    r = _post(client, tok, wav_bytes=_wav(1.0))
    assert r.status_code == 499, r.text
    body = r.json()
    assert body["code"] == errors.TRANSCRIPTION_CANCELLED
    assert body["cancellation_reason"] == "client_disconnected"
    assert flags["entered"] is True and flags["cancelled"] is True
    row = asyncio.run(fetch_one("SELECT * FROM transcribe_usage WHERE request_id=?", (body["request_id"],)))
    assert row["status"] == "cancelled" and row["charged_seconds"] == 0
    assert row["cancellation_reason"] == "client_disconnected"
    assert transcribe.gate().snapshot()["global_active"] == 0
    assert not list(transcribe._tmp_dir().glob("*.part"))


def test_27_cancel_releases_upstream_connection(client, admin_token, monkeypatch, fake_httpx):
    _openai_env(monkeypatch, RPM="50")
    monkeypatch.setattr(transcribe, "DISCONNECT_POLL", 0.01)
    flags = {"entered": False, "cancelled": False}
    evt: dict = {}

    async def hang(_client, url, headers, data, files):
        flags["entered"] = True
        if "entered" in evt:
            evt["entered"].set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            flags["cancelled"] = True
            raise
        return _resp(200, json_body={"text": "不该到这里"})

    fake_httpx.behavior = hang
    tok, _ = _make_user(client, admin_token)
    monkeypatch.setattr(transcribe, "request_disconnected", lambda req: _always_true())
    r = _post(client, tok, wav_bytes=_wav(1.0))
    assert r.status_code == 499 and r.json()["code"] == errors.TRANSCRIPTION_CANCELLED
    assert flags["entered"] is True and flags["cancelled"] is True
    assert fake_httpx.instances, "应创建过上游客户端"
    inst = fake_httpx.instances[0]
    assert inst.closed is True, "取消后 httpx 客户端必须退出上下文并关闭连接"
    assert inst.timeout.read == pytest.approx(2.0), "上游超时应来自服务端配置"
    assert inst.timeout.connect == pytest.approx(1.0)
    audit_row = asyncio.run(fetch_one(
        "SELECT status, detail FROM audit_logs WHERE action='transcribe' AND target=?",
        (f"req:{r.json()['request_id']}",)))
    assert audit_row["status"] == "cancelled"
    assert json.loads(audit_row["detail"])["cancellation_reason"] == "client_disconnected"


async def _always_true():
    return True


def test_28_quota_exhausted_blocks_before_provider(client, admin_token, monkeypatch):
    _env(monkeypatch, DAILY_SECONDS="1.0", DAILY_REQUESTS="200")
    calls = {"n": 0}

    async def handler(**kw):
        calls["n"] += 1
        return provider.ProviderResult(text="ok", provider="stub", simulated=True)

    provider.set_stub(handler)
    tok, uid = _make_user(client, admin_token)
    r = _post(client, tok, wav_bytes=_wav(1.0))
    assert r.status_code == 200, r.text
    assert calls["n"] == 1
    r = _post(client, tok, wav_bytes=_wav(1.0))
    assert r.status_code == 429
    body = r.json()
    assert body["code"] == errors.QUOTA_EXCEEDED and body["retryable"] is False
    assert body.get("retry_after", 0) > 0
    assert calls["n"] == 1, "配额耗尽后不得再调上游"
    # 每日请求次数上限
    tok2, _ = _make_user(client, admin_token)
    _env(monkeypatch, DAILY_SECONDS="600", DAILY_REQUESTS="1")
    assert _post(client, tok2, wav_bytes=_wav(0.5)).status_code == 200
    r = _post(client, tok2, wav_bytes=_wav(0.5))
    assert r.status_code == 429 and r.json()["code"] == errors.QUOTA_EXCEEDED


def test_29_concurrency_and_rpm_limits(client, admin_token, monkeypatch):
    _env(monkeypatch, RPM="100", MAX_CONCURRENT_USER="1", MAX_CONCURRENT_GLOBAL="4")
    provider.set_stub(_ok_stub())
    tok, uid = _make_user(client, admin_token)
    # 该用户已有一个进行中的转写（占用闸门槽位）
    ticket, _, _ = transcribe.gate().acquire(uid, "", "req-inflight", 1, 4)
    assert ticket is not None
    r = _post(client, tok, wav_bytes=_wav(0.5))
    assert r.status_code == 429
    assert r.json()["code"] == errors.RATE_LIMITED and r.json()["retryable"] is True
    transcribe.gate().release(ticket)
    # 全局并发满
    _env(monkeypatch, RPM="100", MAX_CONCURRENT_USER="1", MAX_CONCURRENT_GLOBAL="1")
    holder, _, _ = transcribe.gate().acquire(999999, "", "req-global", 5, 1)
    r = _post(client, tok, wav_bytes=_wav(0.5))
    assert r.status_code == 429 and r.json()["code"] == errors.RATE_LIMITED
    transcribe.gate().release(holder)
    # rpm 限流：RPM=2 时第 3 次 429，窗口滑过后放行（单调时钟由测试推进，不 sleep）
    transcribe.gate().reset()
    _env(monkeypatch, RPM="2", MAX_CONCURRENT_USER="1", MAX_CONCURRENT_GLOBAL="4")
    base = {"t": 1000.0}
    transcribe.gate().clock = lambda: base["t"]
    assert _post(client, tok, wav_bytes=_wav(0.5)).status_code == 200
    assert _post(client, tok, wav_bytes=_wav(0.5)).status_code == 200
    r = _post(client, tok, wav_bytes=_wav(0.5))
    assert r.status_code == 429 and r.json()["code"] == errors.RATE_LIMITED
    assert r.json().get("retry_after", 0) >= 1
    base["t"] += 61.0
    assert _post(client, tok, wav_bytes=_wav(0.5)).status_code == 200


def test_29b_duplicate_submission_rejected(client, admin_token, monkeypatch):
    _env(monkeypatch, MAX_CONCURRENT_USER="5")
    provider.set_stub(_ok_stub())
    tok, uid = _make_user(client, admin_token)
    holder, _, _ = transcribe.gate().acquire(uid, f"{uid}:dup-1", "req-dup", 5, 4)
    assert holder is not None
    r = _post(client, tok, wav_bytes=_wav(0.5), data={"client_request_id": "dup-1"})
    assert r.status_code == 409
    assert r.json()["code"] == errors.DUPLICATE_SUBMISSION and r.json()["retryable"] is False
    transcribe.gate().release(holder)


def test_30_timeout_does_not_double_charge(client, admin_token, monkeypatch):
    _env(monkeypatch, REQUEST_TIMEOUT="0.05", RPM="50", DAILY_SECONDS="10")
    monkeypatch.setattr(transcribe, "DISCONNECT_POLL", 0.01)
    cancelled = {"n": 0}

    async def forever(*, settings, path, filename, mime, language):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            cancelled["n"] += 1
            raise
        return provider.ProviderResult(text="不该到这里")

    provider.set_stub(forever)
    tok, uid = _make_user(client, admin_token)
    for _ in range(2):
        r = _post(client, tok, wav_bytes=_wav(1.0))
        assert r.status_code == 504, r.text
        body = r.json()
        assert body["code"] == errors.TRANSCRIPTION_TIMEOUT and body["retryable"] is True
    assert cancelled["n"] == 2, "每次超时都必须取消上游任务"
    used, cnt = asyncio.run(transcribe.usage_today(uid))
    assert used == 0.0, "超时不得扣减音频时长配额（也不得重复扣减）"
    assert cnt == 2
    rows = asyncio.run(fetch_all("SELECT status, result_code, charged_seconds FROM transcribe_usage WHERE user_id=?", (uid,)))
    assert all(r["status"] == "timeout" and r["result_code"] == errors.TRANSCRIPTION_TIMEOUT for r in rows)
    assert all(r["charged_seconds"] == 0 for r in rows)
    assert transcribe.gate().snapshot()["global_active"] == 0


def test_31_failed_retry_not_double_charged(client, admin_token, monkeypatch):
    _env(monkeypatch, RPM="50", DAILY_SECONDS="10")
    mode = {"fail": True}

    async def flaky(*, settings, path, filename, mime, language):
        if mode["fail"]:
            raise provider.ProviderError("unavailable", "转写服务暂不可用，请稍后重试", raw="boom")
        return provider.ProviderResult(text="重试成功", provider="stub", simulated=True)

    provider.set_stub(flaky)
    tok, uid = _make_user(client, admin_token)
    r1 = _post(client, tok, wav_bytes=_wav(1.0))
    assert r1.status_code == 503 and r1.json()["code"] == errors.PROVIDER_UNAVAILABLE
    assert asyncio.run(transcribe.usage_today(uid)) == (0.0, 1)
    mode["fail"] = False
    r2 = _post(client, tok, wav_bytes=_wav(1.0))
    assert r2.status_code == 200, r2.text
    used, cnt = asyncio.run(transcribe.usage_today(uid))
    assert used == pytest.approx(1.0, abs=0.01), "只应为成功的那一次扣一次"
    assert cnt == 2
    mode["fail"] = True
    r3 = _post(client, tok, wav_bytes=_wav(1.0))
    assert r3.status_code == 503
    used, cnt = asyncio.run(transcribe.usage_today(uid))
    assert used == pytest.approx(1.0, abs=0.01), "失败重试不得再扣"
    assert cnt == 3
    assert r1.json()["request_id"] != r2.json()["request_id"] != r3.json()["request_id"]


def test_32_temp_files_cleaned_and_stale_swept(client, admin_token, monkeypatch):
    _env(monkeypatch, RPM="50")
    provider.set_stub(_ok_stub())
    tok, _ = _make_user(client, admin_token)
    tmp = transcribe._tmp_dir()
    # 成功
    assert _post(client, tok, wav_bytes=_wav(0.5)).status_code == 200
    assert not list(tmp.glob("*.part"))
    # 失败（不支持格式）
    assert _post(client, tok, wav_bytes=b"NOPE" * 10, filename="a.wav").status_code == 415
    assert not list(tmp.glob("*.part"))
    # 进程异常残留：超过 1 小时的被清理，新的保留
    tmp.mkdir(parents=True, exist_ok=True)
    old = tmp / "tr_old_dead.part"
    fresh = tmp / "tr_new_live.part"
    old.write_bytes(b"x")
    fresh.write_bytes(b"y")
    past = time.time() - 7200
    import os
    os.utime(old, (past, past))
    removed = transcribe.cleanup_stale(max_age_seconds=3600)
    assert removed >= 1 and not old.exists() and fresh.exists()
    fresh.unlink()


def test_33_audit_events_complete_and_redacted(client, admin_token, monkeypatch, caplog):
    _env(monkeypatch, RPM="50")
    marker = "机密转写正文-" + uuid.uuid4().hex[:6]
    provider.set_stub(_ok_stub(text=marker))
    tok, uid = _make_user(client, admin_token)
    with caplog.at_level(logging.INFO, logger="workbench"):
        ok = _post(client, tok, wav_bytes=_wav(0.5), data={"language": "zh"})
        bad = _post(client, tok, wav_bytes=b"")
        rate_limited = _post(client, tok, wav_bytes=_wav(0.5), data={"language": "??"})
    assert ok.status_code == 200 and bad.status_code == 400 and rate_limited.status_code == 400
    logs = "\n".join(rec.getMessage() for rec in caplog.records)
    assert marker not in logs, "转写正文不得进日志"
    assert "audio_size=" in logs and "request_id=" in logs and "duration_ms=" in logs
    assert "stage=" in logs and "result_code=" in logs and "retryable=" in logs

    async def _audits():
        return await fetch_all(
            "SELECT * FROM audit_logs WHERE action='transcribe' AND user_id=? ORDER BY id DESC LIMIT 3",
            (uid,))

    rows = asyncio.run(_audits())
    by_target = {r["target"]: r for r in rows}
    ok_rid = ok.json()["request_id"]
    allowed = {"request_id", "user_id", "group_id", "conversation_id", "provider", "stage",
               "result_code", "retryable", "audio_size", "audio_duration", "charged_seconds",
               "duration_ms", "upstream_status", "cancellation_reason", "exc", "detail"}
    for rid, expect_status, expect_code in (
            (ok_rid, "ok", "ok"),
            (bad.json()["request_id"], "denied", errors.INVALID_AUDIO),
            (rate_limited.json()["request_id"], "denied", errors.INVALID_LANGUAGE)):
        row = by_target.get(f"req:{rid}")
        assert row is not None, f"缺少审计记录 {rid}"
        assert row["status"] == expect_status
        detail = json.loads(row["detail"])
        assert set(detail) <= allowed
        assert detail["request_id"] == rid and detail["result_code"] == expect_code
        assert "text" not in detail and marker not in row["detail"]
        assert row["detail"].find(marker) == -1


# ================================================================ 额外契约
def test_34_error_catalog_and_meta_and_migration(client, admin_token, monkeypatch):
    codes = {row["code"] for row in errors.catalog()}
    for code in (errors.INVALID_AUDIO, errors.INVALID_LANGUAGE, errors.UNSUPPORTED_FORMAT,
                 errors.AUDIO_TOO_LARGE, errors.AUDIO_TOO_LONG, errors.DUPLICATE_SUBMISSION,
                 errors.PROVIDER_UNAVAILABLE, errors.PROVIDER_REJECTED,
                 errors.PROVIDER_INVALID_RESPONSE, errors.TRANSCRIPTION_TIMEOUT,
                 errors.TRANSCRIPTION_CANCELLED, "forbidden", "unauthorized", "internal_error",
                 "quota_exceeded", "rate_limited"):
        assert code in codes, f"错误码目录缺少 {code}"
    # 迁移：transcribe_usage 表存在
    tbl = asyncio.run(fetch_one(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='transcribe_usage'"))
    assert tbl and tbl["name"] == "transcribe_usage"
    # /api/meta：默认未开启 → enabled False；开启且 stub 武装后 → True 且不暴露地址/密钥
    _env(monkeypatch, ENABLED="0")
    m = client.get("/api/meta").json()
    assert m["transcribe"]["enabled"] is False
    _env(monkeypatch, ENABLED="1", BASE_URL="https://secret-asr.example.test/v1", API_KEY="sk-meta-secret-123456")
    provider.set_stub(_ok_stub())
    m = client.get("/api/meta").json()
    assert m["transcribe"]["enabled"] is True
    assert m["transcribe"]["max_bytes"] > 0 and m["transcribe"]["max_seconds"] > 0
    raw = json.dumps(m)
    assert "secret-asr.example.test" not in raw and "sk-meta-secret" not in raw


def test_35_stub_without_script_never_fakes_success(client, admin_token, monkeypatch):
    _env(monkeypatch)
    tok, _ = _make_user(client, admin_token)
    r = _post(client, tok, wav_bytes=_wav(0.5))
    assert r.status_code == 503
    assert r.json()["code"] == errors.PROVIDER_UNAVAILABLE
    assert "text" not in r.json()


def test_36_openai_compatible_success_request_shape(client, admin_token, monkeypatch, fake_httpx):
    _openai_env(monkeypatch)
    fake_httpx.behavior = _resp(200, json_body={"text": "真实接口契约", "language": "zh"})
    tok, _ = _make_user(client, admin_token)
    r = _post(client, tok, wav_bytes=_wav(1.0), data={"language": "zh"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["text"] == "真实接口契约" and body["provider"] == "openai_compatible"
    assert body["simulated"] is False
    inst = fake_httpx.instances[0]
    assert inst.closed is True
    call = inst.calls[0]
    assert call["url"] == "https://asr.example.test/v1/audio/transcriptions"
    assert call["headers"]["Authorization"] == "Bearer sk-test-secret-abcdef123456"
    assert call["data"]["model"] == "whisper-1" and call["data"]["language"] == "zh"
    assert call["data"]["response_format"] == "json"


def test_37_encrypted_api_key_is_decrypted(client, admin_token, monkeypatch, fake_httpx):
    from backend.services import secrets_store
    enc = secrets_store.encrypt("sk-plain-key-556677")
    assert enc.startswith("enc:v1:")
    _openai_env(monkeypatch, API_KEY=enc)
    fake_httpx.behavior = _resp(200, json_body={"text": "解密后用"})
    tok, _ = _make_user(client, admin_token)
    r = _post(client, tok, wav_bytes=_wav(0.5))
    assert r.status_code == 200, r.text
    assert fake_httpx.instances[0].calls[0]["headers"]["Authorization"] == "Bearer sk-plain-key-556677"
    assert "sk-plain-key-556677" not in r.text