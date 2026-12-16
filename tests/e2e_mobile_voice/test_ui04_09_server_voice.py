"""UI-04-09：前端「服务端转写」分支的浏览器级确定性测试。

运行环境：Chromium 模拟设备（SIMULATED_DEVICE）+ 假音频输入（SIMULATED_MICROPHONE）+
Playwright 路由拦截的桩服务端响应（STUB_HTTP_FULFILL）。
这三者都不是真机 / 真麦 / 真实供应商服务（REAL_SERVICE），因此本文件的证据
不得计入 real-device / real-microphone / real-service 结论。

覆盖：录音→上传→转写成功、记录的上传请求形状（multipart 字段 + CSRF 头）、
取消中止上传、服务端错误提示、simulated 结果不写入输入框、权限拒绝、
页面隐藏释放资源、转写结果只追加不覆盖用户新输入、默认关闭时回退到旧提示。
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from e2e_mobile_voice._support import (
    NO_SR_JS, SIM_DEVICE_LIMITS, SIM_MIC_LIMITS, clear_toast,
    close_context, mobile_context, open_app, page_guard, shot,
    voice_state, wait_toast, wait_true,
)

pytestmark = pytest.mark.skipif(
    os.getenv("WORKBENCH_E2E") != "1",
    reason="移动端与语音验收默认跳过；设 WORKBENCH_E2E=1 才跑",
)

PROFILE = {"id": "p390", "width": 390, "height": 844, "dpr": 3.0, "is_mobile": True, "has_touch": True}
STUB_META = {
    "enabled": True,
    "max_bytes": 10 * 1024 * 1024,
    "max_seconds": 120,
    "default_language": "zh",
    "provider": "stub",
}


def _route_meta(context, meta: dict, *, enabled: bool):
    def handler(route):
        try:
            r = route.fetch()
            data = r.json()
        except Exception:
            data = {}
        data["transcribe"] = dict(meta) if enabled else {"enabled": False}
        data.setdefault("features", []).append("transcribe")
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(data, ensure_ascii=False))
    context.route("**/api/meta", handler)


def _route_transcribe(context, calls: list, responder):
    """responder(route, info) 决定响应；返回 None 表示把 route 挂起（模拟上游慢/待取消）。"""
    def handler(route):
        req = route.request
        body = req.post_data_buffer or b""
        info = {
            "method": req.method,
            "csrf": req.headers.get("x-csrf-token", ""),
            "content_type": req.headers.get("content-type", ""),
            "has_file_field": b'name="file"' in body,
            "has_language_field": b'name="language"' in body,
            "has_client_request_id_field": b'name="client_request_id"' in body,
            "voice_filename": b'filename="voice.' in body,
            "size": len(body),
        }
        calls.append(info)
        responder(route, info)
    context.route("**/api/transcribe", handler)


def _ok_responder(route, info, text="服务端转写文字", simulated=False):
    route.fulfill(status=200, content_type="application/json", body=json.dumps({
        "text": text, "language": "zh", "provider": "stub", "model": "stub-asr",
        "request_id": "req-e2e-0001", "audio_bytes": 2048, "audio_seconds": 1.2,
        "elapsed_ms": 12, "simulated": simulated,
    }, ensure_ascii=False))


def _press(page, n=1):
    for _ in range(n):
        page.click("#micBtn")


def _voice_phase(page) -> str:
    return page.evaluate("() => (document.querySelector('#micBtn')||{}).dataset ? document.querySelector('#micBtn').dataset.voiceState || '' : ''")


def test_server_branch_off_by_default_shows_unsupported_toast(mv_audio_browser, mv_server, mv_evidence):
    ctx = mobile_context(mv_audio_browser, PROFILE)
    calls: list = []
    _route_transcribe(ctx, calls, lambda route, info: _ok_responder(route, info))
    try:
        ctx.add_init_script(NO_SR_JS)
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "ui04_09_off_by_default"):
            clear_toast(page)
            _press(page)
            toast = wait_toast(page, "不支持语音输入", timeout=8)
            assert calls == [], "开关关闭时不该发起 /api/transcribe"
            st = voice_state(page)
            assert st["pressed"] == "false"
            shot(page, "ui04_09_server_voice_off_by_default")
    finally:
        close_context(ctx, "ui04_09_off_by_default")
    mv_evidence.add(
        test_id="ui04-09-server-branch-off",
        device_mode="SIMULATED_DEVICE",
        microphone_mode="SIMULATED_MICROPHONE",
        engine_mode="NO_SPEECH_RECOGNITION",
        scenario="server_transcription_disabled_falls_back",
        status="PASS",
        transcription_mode="NOT_TESTED",
        resource_release_verified=True,
        evidence=["toast=" + toast, "transcribe_calls=0"],
        limitations=SIM_DEVICE_LIMITS + SIM_MIC_LIMITS,
    )


def test_server_transcription_success_flow(mv_audio_browser, mv_server, mv_evidence):
    ctx = mobile_context(mv_audio_browser, PROFILE)
    calls: list = []
    _route_meta(ctx, STUB_META, enabled=True)
    _route_transcribe(ctx, calls, lambda route, info: _ok_responder(route, info))
    try:
        ctx.add_init_script(NO_SR_JS)
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "ui04_09_success"):
            clear_toast(page)
            _press(page)  # 开始录音
            wait_toast(page, "正在录音", timeout=8)
            wait_true(page, "document.querySelector('#micBtn').dataset.voiceState === 'recording'",
                      desc="进入录音态")
            assert voice_state(page)["pressed"] == "true"
            page.wait_for_timeout(400)
            _press(page)  # 结束录音 → 上传转写
            toast = wait_toast(page, "已转成文字", timeout=15)
            st = voice_state(page)
            assert st["input"] == "服务端转写文字", st
            assert st["pressed"] == "false"
            assert _voice_phase(page) == "idle"
            assert len(calls) == 1, calls
            c = calls[0]
            assert c["method"] == "POST"
            assert c["has_file_field"] and c["voice_filename"], c
            assert c["has_language_field"] and c["has_client_request_id_field"], c
            assert c["csrf"], "POST /api/transcribe 必须带 X-CSRF-Token"
            assert "multipart/form-data" in c["content_type"]
            shot(page, "ui04_09_server_voice_success")
    finally:
        close_context(ctx, "ui04_09_success")
    mv_evidence.add(
        test_id="ui04-09-server-voice-success",
        device_mode="SIMULATED_DEVICE",
        microphone_mode="SIMULATED_MICROPHONE",
        engine_mode="MEDIA_RECORDER_FAKE_DEVICE",
        scenario="server_transcription_success_flow",
        status="PASS",
        transcription_mode="STUB_HTTP_FULFILL",
        resource_release_verified=True,
        evidence=["toast=" + toast, "upload=" + json.dumps(calls[0], ensure_ascii=False)],
        limitations=SIM_DEVICE_LIMITS + SIM_MIC_LIMITS + [
            "STUB_HTTP_FULFILL：/api/transcribe 响应由 Playwright 路由桩返回，不是真实转写服务结果",
        ],
    )


def test_server_transcription_simulated_result_not_inserted(mv_audio_browser, mv_server, mv_evidence):
    ctx = mobile_context(mv_audio_browser, PROFILE)
    calls: list = []
    _route_meta(ctx, STUB_META, enabled=True)
    _route_transcribe(ctx, calls, lambda route, info: _ok_responder(route, info, text="模拟转写文字", simulated=True))
    try:
        ctx.add_init_script(NO_SR_JS)
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "ui04_09_simulated"):
            clear_toast(page)
            _press(page)
            wait_toast(page, "正在录音", timeout=8)
            page.wait_for_timeout(300)
            _press(page)
            toast = wait_toast(page, "测试桩结果", timeout=15)
            st = voice_state(page)
            assert st["input"] == "", f"simulated 结果绝不能写入输入框：{st['input']!r}"
            assert st["pressed"] == "false"
    finally:
        close_context(ctx, "ui04_09_simulated")
    mv_evidence.add(
        test_id="ui04-09-server-voice-simulated-rejected",
        device_mode="SIMULATED_DEVICE",
        microphone_mode="SIMULATED_MICROPHONE",
        engine_mode="MEDIA_RECORDER_FAKE_DEVICE",
        scenario="server_transcription_simulated_not_inserted",
        status="PASS",
        transcription_mode="STUB_HTTP_FULFILL",
        resource_release_verified=True,
        evidence=["toast=" + toast, "input=" + repr(st["input"])],
        limitations=SIM_DEVICE_LIMITS + SIM_MIC_LIMITS,
    )


def test_server_transcription_error_detail_shown(mv_audio_browser, mv_server, mv_evidence):
    ctx = mobile_context(mv_audio_browser, PROFILE)
    calls: list = []
    _route_meta(ctx, STUB_META, enabled=True)

    def err_responder(route, info):
        route.fulfill(status=503, content_type="application/json", body=json.dumps({
            "detail": "转写服务暂不可用，请稍后再试", "code": "provider_unavailable",
            "retryable": True, "request_id": "req-e2e-0002",
        }, ensure_ascii=False))
    _route_transcribe(ctx, calls, err_responder)
    try:
        ctx.add_init_script(NO_SR_JS)
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "ui04_09_error"):
            clear_toast(page)
            _press(page)
            wait_toast(page, "正在录音", timeout=8)
            page.wait_for_timeout(300)
            _press(page)
            toast = wait_toast(page, "转写服务暂不可用", timeout=15)
            st = voice_state(page)
            assert st["input"] == ""
            assert st["pressed"] == "false"
            assert _voice_phase(page) == "idle"
    finally:
        close_context(ctx, "ui04_09_error")
    mv_evidence.add(
        test_id="ui04-09-server-voice-error",
        device_mode="SIMULATED_DEVICE",
        microphone_mode="SIMULATED_MICROPHONE",
        engine_mode="MEDIA_RECORDER_FAKE_DEVICE",
        scenario="server_transcription_error_detail",
        status="PASS",
        transcription_mode="STUB_HTTP_FULFILL",
        resource_release_verified=True,
        evidence=["toast=" + toast],
        limitations=SIM_DEVICE_LIMITS + SIM_MIC_LIMITS,
    )


def test_server_transcription_user_cancel_during_upload(mv_audio_browser, mv_server, mv_evidence):
    ctx = mobile_context(mv_audio_browser, PROFILE)
    calls: list = []
    pending: list = []
    _route_meta(ctx, STUB_META, enabled=True)

    def hang_responder(route, info):
        pending.append(route)  # 不立即响应：模拟转写等待中
    _route_transcribe(ctx, calls, hang_responder)
    try:
        ctx.add_init_script(NO_SR_JS)
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "ui04_09_cancel"):
            clear_toast(page)
            _press(page)
            wait_toast(page, "正在录音", timeout=8)
            page.wait_for_timeout(300)
            _press(page)  # 结束录音 → 上传（挂起）
            wait_true(page, "document.querySelector('#micBtn').dataset.voiceState === 'transcribing'",
                      desc="进入转写中状态")
            assert len(calls) == 1
            _press(page)  # 转写中再点：取消
            toast = wait_toast(page, "已取消语音转写", timeout=8)
            st = voice_state(page)
            assert st["pressed"] == "false"
            assert _voice_phase(page) == "idle"
            assert st["input"] == ""
            page.wait_for_timeout(200)
            # 取消后迟到的响应不应再改状态（挂起的 route 由关闭上下文回收）
            try:
                pending[0].abort()
            except Exception:
                pass
            page.wait_for_timeout(100)
            assert voice_state(page)["input"] == ""
            shot(page, "ui04_09_server_voice_cancel")
    finally:
        close_context(ctx, "ui04_09_cancel")
    mv_evidence.add(
        test_id="ui04-09-server-voice-cancel",
        device_mode="SIMULATED_DEVICE",
        microphone_mode="SIMULATED_MICROPHONE",
        engine_mode="MEDIA_RECORDER_FAKE_DEVICE",
        scenario="server_transcription_cancel_during_upload",
        status="PASS",
        transcription_mode="STUB_HTTP_FULFILL",
        resource_release_verified=True,
        evidence=["toast=" + toast, "abort_after_cancel_no_input=True"],
        limitations=SIM_DEVICE_LIMITS + SIM_MIC_LIMITS,
    )


def test_server_transcription_microphone_permission_denied(mv_audio_denied_browser, mv_server, mv_evidence):
    """--deny-permission-prompts 下 getUserMedia 被拒：真实权限拒绝（NotAllowedError）提示
    「需要麦克风权限」；无采集设备的 CI Linux 上 Chromium 会报 NotSupportedError，
    提示「无法使用麦克风」。两种都必须复位状态、不发起转写请求，证据里如实记录实际文案。"""
    ctx = mobile_context(mv_audio_denied_browser, PROFILE)
    calls: list = []
    _route_meta(ctx, STUB_META, enabled=True)
    _route_transcribe(ctx, calls, lambda route, info: _ok_responder(route, info))
    try:
        ctx.add_init_script(NO_SR_JS)
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "ui04_09_denied"):
            clear_toast(page)
            _press(page)
            deadline = time.time() + 10
            toast = ""
            while time.time() < deadline:
                st = voice_state(page)
                last = st.get("toast_text") or ""
                if st.get("toast_visible") and ("需要麦克风权限" in last or "无法使用麦克风" in last):
                    toast = last
                    break
                page.wait_for_timeout(100)
            assert toast, f"未出现权限拒绝/麦克风不可用提示，最后文本 {last!r}"
            assert calls == [], "权限被拒时不应发起转写请求"
            st = voice_state(page)
            assert st["pressed"] == "false"
            shot(page, "ui04_09_server_voice_denied")
    finally:
        close_context(ctx, "ui04_09_denied")
    mv_evidence.add(
        test_id="ui04-09-server-voice-permission-denied",
        device_mode="SIMULATED_DEVICE",
        microphone_mode="SIMULATED_MICROPHONE",
        engine_mode="MEDIA_RECORDER_FAKE_DEVICE",
        scenario="server_transcription_permission_denied",
        status="PASS",
        transcription_mode="NOT_TESTED",
        resource_release_verified=True,
        evidence=["toast=" + toast, "transcribe_calls=0"],
        limitations=SIM_DEVICE_LIMITS + SIM_MIC_LIMITS + [
            "--deny-permission-prompts 模拟拒绝，不等同于真机浏览器上的手动授权/拒绝流程",
            "拒绝原因随运行环境而异：真实拒绝是 NotAllowedError→「需要麦克风权限」，"
            "无采集设备的 CI Linux 是 NotSupportedError→「无法使用麦克风」",
        ],
    )


def test_server_transcription_visibility_hidden_releases_without_upload(mv_audio_browser, mv_server, mv_evidence):
    ctx = mobile_context(mv_audio_browser, PROFILE)
    calls: list = []
    _route_meta(ctx, STUB_META, enabled=True)
    _route_transcribe(ctx, calls, lambda route, info: _ok_responder(route, info))
    try:
        ctx.add_init_script(NO_SR_JS)
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "ui04_09_hidden"):
            clear_toast(page)
            _press(page)
            wait_toast(page, "正在录音", timeout=8)
            page.wait_for_timeout(300)
            page.evaluate("""() => {
                Object.defineProperty(document, 'visibilityState', {value: 'hidden', configurable: true});
                document.dispatchEvent(new Event('visibilitychange'));
            }""")
            page.wait_for_timeout(300)
            st = voice_state(page)
            assert st["pressed"] == "false", "页面隐藏后麦克风按钮必须复位"
            assert _voice_phase(page) == "idle"
            assert calls == [], "页面隐藏时不上传半截录音"
    finally:
        close_context(ctx, "ui04_09_hidden")
    mv_evidence.add(
        test_id="ui04-09-server-voice-hidden-release",
        device_mode="SIMULATED_DEVICE",
        microphone_mode="SIMULATED_MICROPHONE",
        engine_mode="MEDIA_RECORDER_FAKE_DEVICE",
        scenario="server_transcription_visibility_hidden_release",
        status="PASS",
        transcription_mode="NOT_TESTED",
        resource_release_verified=True,
        evidence=["pressed=false", "transcribe_calls=0"],
        limitations=SIM_DEVICE_LIMITS + SIM_MIC_LIMITS,
    )


def test_server_transcription_appends_without_overwriting_new_input(mv_audio_browser, mv_server, mv_evidence):
    ctx = mobile_context(mv_audio_browser, PROFILE)
    calls: list = []
    pending: list = []
    _route_meta(ctx, STUB_META, enabled=True)

    def hang_then_fill(route, info):
        pending.append(route)
    _route_transcribe(ctx, calls, hang_then_fill)
    try:
        ctx.add_init_script(NO_SR_JS)
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "ui04_09_append"):
            clear_toast(page)
            _press(page)
            wait_toast(page, "正在录音", timeout=8)
            page.wait_for_timeout(300)
            _press(page)
            wait_true(page, "document.querySelector('#micBtn').dataset.voiceState === 'transcribing'",
                      desc="进入转写中状态")
            # 用户在转写等待期间自己输入的内容
            page.fill("#messageInput", "用户新输入")
            assert len(pending) == 1
            _ok_responder(pending[0], calls[0], text="转写结果")
            toast = wait_toast(page, "已转成文字", timeout=10)
            value = voice_state(page)["input"]
            assert value == "用户新输入 转写结果", value
    finally:
        close_context(ctx, "ui04_09_append")
    mv_evidence.add(
        test_id="ui04-09-server-voice-append",
        device_mode="SIMULATED_DEVICE",
        microphone_mode="SIMULATED_MICROPHONE",
        engine_mode="MEDIA_RECORDER_FAKE_DEVICE",
        scenario="server_transcription_append_not_overwrite",
        status="PASS",
        transcription_mode="STUB_HTTP_FULFILL",
        resource_release_verified=True,
        evidence=["toast=" + toast, "input=" + value],
        limitations=SIM_DEVICE_LIMITS + SIM_MIC_LIMITS,
    )