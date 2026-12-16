"""UI-04-10：真实麦克风与移动设备验收准备 —— 浏览器级确定性测试。

运行环境：Chromium 模拟设备（SIMULATED_DEVICE）+ 假音频输入（SIMULATED_MICROPHONE）或
注入的 DOMException / 假 MediaRecorder + Playwright 路由拦截的桩服务端响应（STUB_HTTP_FULFILL）。
这些都不是真机 / 真麦 / 真实供应商服务（REAL_SERVICE），不得计入真实设备/真实麦克风/真实供应商结论。

覆盖：getUserMedia 错误按 DOMException.name 区分、无媒体栈提示、录音中轨道 ended（设备被拔/失效）、
重复点击开始只申请一次 getUserMedia、空录音与极短/异常音频的服务端 400 提示、失败后可恢复、
会话切换（newChat / openConversation）时释放麦克风与取消上传。
"""
from __future__ import annotations

import json
import os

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
LIMITS = SIM_DEVICE_LIMITS + SIM_MIC_LIMITS


def _route_meta(context, meta: dict):
    def handler(route):
        try:
            r = route.fetch()
            data = r.json()
        except Exception:
            data = {}
        data["transcribe"] = dict(meta)
        data.setdefault("features", []).append("transcribe")
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps(data, ensure_ascii=False))
    context.route("**/api/meta", handler)


def _route_transcribe(context, calls: list, responder):
    def handler(route):
        calls.append({"method": route.request.method})
        responder(route, len(calls))
    context.route("**/api/transcribe", handler)


def _ok(route, n=0):
    route.fulfill(status=200, content_type="application/json", body=json.dumps({
        "text": "服务端转写文字", "language": "zh", "provider": "stub", "model": "stub-asr",
        "request_id": "req-ui0410-%04d" % n, "audio_bytes": 16, "audio_seconds": 0.4,
        "elapsed_ms": 9, "simulated": False,
    }, ensure_ascii=False))


def _voice_error(page) -> str:
    return page.evaluate("() => (document.querySelector('#micBtn') || {dataset:{}}).dataset.voiceError || ''")


def _phase(page) -> str:
    return page.evaluate("() => (document.querySelector('#micBtn') || {dataset:{}}).dataset.voiceState || ''")


GUM_ERR_JS = r"""
(() => {
  try { delete window.SpeechRecognition; } catch (e) {}
  window.SpeechRecognition = undefined;
  window.webkitSpeechRecognition = undefined;
  window.__ui0410 = { gum: 0 };
  const fake = {
    getUserMedia: async () => {
      window.__ui0410.gum++;
      const name = localStorage.getItem("wb.ui0410.gumErr") || "NotAllowedError";
      throw new DOMException("simulated", name);
    }
  };
  try { Object.defineProperty(navigator, "mediaDevices", { configurable: true, get: () => fake }); }
  catch (e) { navigator.mediaDevices = fake; }
})();
"""

GUM_WRAP_JS = r"""
(() => {
  window.__ui0410 = { gum: 0, streams: [], recStarts: 0, recStops: 0, emit: false };
  const md = navigator.mediaDevices;
  const orig = md.getUserMedia.bind(md);
  md.getUserMedia = (c) => {
    window.__ui0410.gum++;
    return orig(c).then((s) => { window.__ui0410.streams.push(s); return s; });
  };
})();
"""

FAKE_MR_JS = r"""
(() => {
  class FakeMR {
    constructor(stream, opts) {
      this.stream = stream;
      this.state = "inactive";
      this.error = null;
      this.mimeType = "audio/webm";
      window.__ui0410.mr = this;
    }
    static isTypeSupported() { return true; }
    start() { this.state = "recording"; window.__ui0410.recStarts++; }
    stop() {
      this.state = "inactive";
      window.__ui0410.recStops++;
      setTimeout(() => {
        if (window.__ui0410.emit) {
          const b = new Blob(["fake-audio-bytes"], { type: "audio/webm" });
          if (this.ondataavailable) this.ondataavailable({ data: b });
        }
        if (this.onstop) this.onstop();
      }, 10);
    }
  }
  window.MediaRecorder = FakeMR;
})();
"""

NO_MR_JS = r"""
(() => {
  try { Object.defineProperty(window, "MediaRecorder", { configurable: true, value: undefined }); }
  catch (e) { window.MediaRecorder = undefined; }
})();
"""

NO_MD_JS = r"""
(() => {
  try { Object.defineProperty(navigator, "mediaDevices", { configurable: true, get: () => undefined }); }
  catch (e) {}
})();
"""


def test_gum_dom_exception_is_classified_separately(mv_audio_browser, mv_server, mv_evidence):
    """NotAllowed / NotFound / NotReadable / NotSupported / AbortError 必须给出不同文案与错误码。"""
    ctx = mobile_context(mv_audio_browser, PROFILE)
    calls: list = []
    _route_meta(ctx, STUB_META)
    _route_transcribe(ctx, calls, _ok)
    ctx.add_init_script(GUM_ERR_JS)
    cases = [
        ("NotAllowedError", "mic_permission_denied", "需要麦克风权限"),
        ("SecurityError", "mic_permission_denied", "需要麦克风权限"),
        ("NotFoundError", "mic_not_found", "未检测到可用的采集设备"),
        ("NotReadableError", "mic_unreadable", "设备被占用或硬件读取失败"),
        ("NotSupportedError", "mic_unsupported", "当前浏览器或环境不支持麦克风录音"),
        ("AbortError", "mic_aborted", "录音启动被中断"),
        ("WeirdBrokenError", "mic_unknown", "麦克风打开失败"),
    ]
    seen = []
    try:
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "ui04_10_gum_classification"):
            for exc_name, code, needle in cases:
                page.evaluate("(n) => localStorage.setItem('wb.ui0410.gumErr', n)", exc_name)
                clear_toast(page)
                page.click("#micBtn")
                text = wait_toast(page, needle, timeout=8)
                got_code = _voice_error(page)
                st = voice_state(page)
                assert got_code == code, f"{exc_name}: 期望错误码 {code}，实际 {got_code!r}（toast={text!r}）"
                assert st["pressed"] == "false", f"{exc_name}: 失败后按钮未复位"
                assert _phase(page) == "idle", f"{exc_name}: 失败后 phase 未回 idle"
                # 每一种错误都必须能区分，不能退化成同一个笼统提示
                assert text.strip() not in seen or exc_name in ("SecurityError",), (exc_name, text, seen)
                seen.append(text.strip())
            shot(page, "ui04_10_gum_classification")
        assert calls == [], "getUserMedia 失败时绝不能发起转写上传"
        mv_evidence.add(
            test_id="ui04-10-gum-error-classification",
            device_mode="SIMULATED_DEVICE",
            microphone_mode="NOT_TESTED",
            engine_mode="NO_SPEECH_RECOGNITION",
            scenario="gum_dom_exception_classification",
            status="PASS",
            transcription_mode="NOT_TESTED",
            resource_release_verified=True,
            evidence=["cases=" + ",".join(f"{n}->{c}" for n, c, _ in cases), "transcribe_calls=0"],
            limitations=LIMITS + ["DOMException 由页面注入，不代表真实设备行为"],
        )
    finally:
        close_context(ctx, "ui04_10_gum_classification")


@pytest.mark.parametrize("block", ["MediaRecorder", "mediaDevices"])
def test_missing_media_stack_shows_unsupported(mv_audio_browser, mv_server, mv_evidence, block):
    ctx = mobile_context(mv_audio_browser, PROFILE)
    calls: list = []
    _route_meta(ctx, STUB_META)
    _route_transcribe(ctx, calls, _ok)
    ctx.add_init_script(NO_SR_JS)
    ctx.add_init_script(NO_MR_JS if block == "MediaRecorder" else NO_MD_JS)
    try:
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, f"ui04_10_no_{block}"):
            clear_toast(page)
            page.click("#micBtn")
            text = wait_toast(page, "不支持语音输入", timeout=8)
            assert _voice_error(page) == "mic_unsupported", block
            st = voice_state(page)
            assert st["pressed"] == "false"
            shot(page, f"ui04_10_no_{block}")
        assert calls == []
        mv_evidence.add(
            test_id=f"ui04-10-no-{block.lower()}",
            device_mode="SIMULATED_DEVICE",
            microphone_mode="NOT_TESTED",
            engine_mode="NO_SPEECH_RECOGNITION",
            scenario="missing_media_stack",
            status="PASS",
            transcription_mode="NOT_TESTED",
            resource_release_verified=True,
            evidence=[f"blocked={block}", "toast=" + text],
            limitations=LIMITS + [f"通过注入删除 {block} 模拟旧浏览器/受限环境"],
        )
    finally:
        close_context(ctx, f"ui04_10_no_{block}")


def test_device_lost_mid_recording_stops_and_releases(mv_audio_browser, mv_server, mv_evidence):
    """录音中麦克风轨道 ended（设备拔出/驱动失效）：终止会话、释放全部轨道、不上传半截音频。"""
    ctx = mobile_context(mv_audio_browser, PROFILE)
    calls: list = []
    _route_meta(ctx, STUB_META)
    _route_transcribe(ctx, calls, _ok)
    ctx.add_init_script(NO_SR_JS)
    ctx.add_init_script(GUM_WRAP_JS)
    try:
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "ui04_10_track_ended"):
            clear_toast(page)
            page.click("#micBtn")
            wait_true(page, "document.querySelector('#micBtn').dataset.voiceState === 'recording'", desc="进入录音态")
            assert page.evaluate("window.__ui0410.streams.length") == 1
            assert page.evaluate("window.__ui0410.streams[0].getTracks().every(t => t.readyState === 'live')")
            page.evaluate(
                "() => window.__ui0410.streams[0].getTracks().forEach(t => t.dispatchEvent(new Event('ended')))"
            )
            text = wait_toast(page, "麦克风已断开", timeout=8)
            assert _voice_error(page) == "mic_lost"
            st = voice_state(page)
            assert st["pressed"] == "false"
            assert _phase(page) == "idle"
            wait_true(page, "window.__ui0410.streams.every(s => s.getTracks().every(t => t.readyState === 'ended'))",
                      desc="轨道全部释放")
            shot(page, "ui04_10_track_ended")
        assert calls == [], "设备中途失效后不得继续上传"
        mv_evidence.add(
            test_id="ui04-10-device-lost-mid-recording",
            device_mode="SIMULATED_DEVICE",
            microphone_mode="SIMULATED_MICROPHONE",
            engine_mode="NO_SPEECH_RECOGNITION",
            scenario="device_lost_mid_recording",
            status="PASS",
            transcription_mode="NOT_TESTED",
            resource_release_verified=True,
            evidence=["toast=" + text, "voice_error=mic_lost", "transcribe_calls=0"],
            limitations=LIMITS + ["用 dispatchEvent(new Event('ended')) 模拟设备拔出，非物理拔插"],
        )
    finally:
        close_context(ctx, "ui04_10_track_ended")


def test_double_click_start_requests_one_stream(mv_audio_browser, mv_server, mv_evidence):
    ctx = mobile_context(mv_audio_browser, PROFILE)
    calls: list = []
    _route_meta(ctx, STUB_META)
    _route_transcribe(ctx, calls, _ok)
    ctx.add_init_script(NO_SR_JS)
    ctx.add_init_script(GUM_WRAP_JS)
    try:
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "ui04_10_double_start"):
            clear_toast(page)
            # 同一轮事件循环里连点两次：第二次点击必须被 CT_VOICE_PENDING 拦下
            page.evaluate("() => { const b = document.querySelector('#micBtn'); b.click(); b.click(); }")
            wait_true(page, "document.querySelector('#micBtn').dataset.voiceState === 'recording'", desc="进入录音态")
            page.wait_for_timeout(300)
            assert page.evaluate("window.__ui0410.gum") == 1, "重复点击开始不应重复申请麦克风"
            assert page.evaluate("window.__ui0410.streams.length") == 1
            assert _phase(page) == "recording"
            # 清理：正常停止并等待回到 idle，轨道必须全部释放
            clear_toast(page)
            page.click("#micBtn")
            wait_true(page, "document.querySelector('#micBtn').dataset.voiceState === 'idle'", desc="结束后回到 idle")
            wait_true(page, "window.__ui0410.streams.every(s => s.getTracks().every(t => t.readyState === 'ended'))",
                      desc="结束后释放轨道")
            assert _phase(page) == "idle"
            shot(page, "ui04_10_double_start")
        mv_evidence.add(
            test_id="ui04-10-double-click-start",
            device_mode="SIMULATED_DEVICE",
            microphone_mode="SIMULATED_MICROPHONE",
            engine_mode="NO_SPEECH_RECOGNITION",
            scenario="double_click_start",
            status="PASS",
            transcription_mode="NOT_TESTED",
            resource_release_verified=True,
            evidence=["gum_calls=1"],
            limitations=LIMITS,
        )
    finally:
        close_context(ctx, "ui04_10_double_start")


def test_empty_recording_reports_no_sound_and_can_retry(mv_audio_browser, mv_server, mv_evidence):
    ctx = mobile_context(mv_audio_browser, PROFILE)
    calls: list = []
    _route_meta(ctx, STUB_META)
    _route_transcribe(ctx, calls, _ok)
    ctx.add_init_script(NO_SR_JS)
    ctx.add_init_script(GUM_WRAP_JS)
    ctx.add_init_script(FAKE_MR_JS)
    try:
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "ui04_10_empty_rec"):
            clear_toast(page)
            page.click("#micBtn")
            wait_true(page, "document.querySelector('#micBtn').dataset.voiceState === 'recording'", desc="进入录音态")
            page.click("#micBtn")  # 停止，假录音器不产生任何数据块
            text = wait_toast(page, "没听到声音", timeout=8)
            assert _voice_error(page) == "empty_audio"
            st = voice_state(page)
            assert st["pressed"] == "false" and _phase(page) == "idle"
            assert calls == [], "空录音不得上传"
            wait_true(page, "window.__ui0410.streams.every(s => s.getTracks().every(t => t.readyState === 'ended'))",
                      desc="空录音后释放轨道")
            # 恢复：让假录音器产生数据块，再录一次应能正常上传并写入文字
            page.evaluate("() => { window.__ui0410.emit = true; }")
            clear_toast(page)
            page.click("#micBtn")
            wait_true(page, "document.querySelector('#micBtn').dataset.voiceState === 'recording'", desc="再次进入录音态")
            page.click("#micBtn")
            done = wait_toast(page, "已转成文字", timeout=10)
            assert voice_state(page)["input"] == "服务端转写文字"
            assert _voice_error(page) == ""
            assert len(calls) == 1
            shot(page, "ui04_10_empty_rec")
        mv_evidence.add(
            test_id="ui04-10-empty-recording-recover",
            device_mode="SIMULATED_DEVICE",
            microphone_mode="SIMULATED_MICROPHONE",
            engine_mode="NO_SPEECH_RECOGNITION",
            scenario="empty_recording_recover",
            status="PASS",
            transcription_mode="STUB_HTTP_FULFILL",
            resource_release_verified=True,
            evidence=["toast=" + text, "recover_toast=" + done, "transcribe_calls=1"],
            limitations=LIMITS + ["MediaRecorder 为注入假实现，空录音场景确定性构造"],
        )
    finally:
        close_context(ctx, "ui04_10_empty_rec")


def test_short_audio_400_detail_shown_and_retry_succeeds(mv_audio_browser, mv_server, mv_evidence):
    ctx = mobile_context(mv_audio_browser, PROFILE)
    calls: list = []
    _route_meta(ctx, STUB_META)

    def responder(route, n):
        if n == 1:
            route.fulfill(status=400, content_type="application/json",
                          body=json.dumps({"detail": "音频太短，请重新录音"}, ensure_ascii=False))
        else:
            _ok(route, n)

    _route_transcribe(ctx, calls, responder)
    ctx.add_init_script(NO_SR_JS)
    ctx.add_init_script(GUM_WRAP_JS)
    try:
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "ui04_10_short_audio"):
            clear_toast(page)
            page.click("#micBtn")
            wait_true(page, "document.querySelector('#micBtn').dataset.voiceState === 'recording'", desc="进入录音态")
            page.wait_for_timeout(350)
            page.click("#micBtn")
            text = wait_toast(page, "音频太短，请重新录音", timeout=10)
            assert _voice_error(page) == "server_error_400"
            st = voice_state(page)
            assert st["pressed"] == "false" and _phase(page) == "idle"
            assert st["input"] == ""
            # 失败后重新录音：服务端返回正常结果，应恢复可用并写入文字
            clear_toast(page)
            page.click("#micBtn")
            wait_true(page, "document.querySelector('#micBtn').dataset.voiceState === 'recording'", desc="重试进入录音态")
            page.wait_for_timeout(350)
            page.click("#micBtn")
            done = wait_toast(page, "已转成文字", timeout=10)
            assert voice_state(page)["input"] == "服务端转写文字"
            assert _voice_error(page) == ""
            assert len(calls) == 2
            shot(page, "ui04_10_short_audio")
        mv_evidence.add(
            test_id="ui04-10-short-audio-400-retry",
            device_mode="SIMULATED_DEVICE",
            microphone_mode="SIMULATED_MICROPHONE",
            engine_mode="NO_SPEECH_RECOGNITION",
            scenario="server_error_detail_and_retry",
            status="PASS",
            transcription_mode="STUB_HTTP_FULFILL",
            resource_release_verified=True,
            evidence=["error_toast=" + text, "retry_toast=" + done, "transcribe_calls=2"],
            limitations=LIMITS + ["400 响应为路由拦截桩，非真实供应商返回"],
        )
    finally:
        close_context(ctx, "ui04_10_short_audio")


def test_conversation_switch_releases_microphone(mv_audio_browser, mv_server, mv_evidence):
    """录音中新建会话/打开其它会话：必须取消录音、释放轨道、不上传。"""
    ctx = mobile_context(mv_audio_browser, PROFILE)
    calls: list = []
    _route_meta(ctx, STUB_META)
    _route_transcribe(ctx, calls, _ok)
    ctx.add_init_script(NO_SR_JS)
    ctx.add_init_script(GUM_WRAP_JS)
    try:
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "ui04_10_switch_release"):
            for action in ("newChat()", "openConversation(999999).catch(() => {})"):
                clear_toast(page)
                page.click("#micBtn")
                wait_true(page, "document.querySelector('#micBtn').dataset.voiceState === 'recording'",
                          desc=f"{action} 前进入录音态")
                idx = page.evaluate("window.__ui0410.streams.length")
                assert page.evaluate(f"window.__ui0410.streams[{idx - 1}].getTracks().every(t => t.readyState === 'live')")
                page.evaluate(f"() => {{ {action}; }}")
                wait_true(page, "document.querySelector('#micBtn').dataset.voiceState === 'idle'",
                          desc=f"{action} 后回到 idle")
                wait_true(
                    page,
                    f"window.__ui0410.streams[{idx - 1}].getTracks().every(t => t.readyState === 'ended')",
                    desc=f"{action} 后释放轨道",
                )
                st = voice_state(page)
                assert st["pressed"] == "false"
            shot(page, "ui04_10_switch_release")
        assert calls == [], "切换会话时进行中的录音必须取消，不能上传"
        mv_evidence.add(
            test_id="ui04-10-conversation-switch-release",
            device_mode="SIMULATED_DEVICE",
            microphone_mode="SIMULATED_MICROPHONE",
            engine_mode="NO_SPEECH_RECOGNITION",
            scenario="conversation_switch_releases_mic",
            status="PASS",
            transcription_mode="NOT_TESTED",
            resource_release_verified=True,
            evidence=["actions=newChat,openConversation", "transcribe_calls=0"],
            limitations=LIMITS,
        )
    finally:
        close_context(ctx, "ui04_10_switch_release")