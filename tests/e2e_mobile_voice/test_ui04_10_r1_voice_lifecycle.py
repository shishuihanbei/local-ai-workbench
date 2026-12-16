"""UI-04-10-R1：语音启动竞态（H-1）与 Web Speech 旧回调隔离（M-1）浏览器级确定性测试。

全部使用注入的可控 Promise / Fake MediaStream（可追踪 track.stop）/ Fake MediaRecorder /
Fake SpeechRecognition / 路由桩，不依赖真实麦克风、真实设备或真实 ASR 供应商。
属于 SIMULATED_DEVICE + SIMULATED_MICROPHONE，不得计入真实设备/真实麦克风验收。
"""
from __future__ import annotations

import json
import os

import pytest

from e2e_mobile_voice._support import (
    FAKE_REC_JS, SIM_DEVICE_LIMITS, SIM_MIC_LIMITS, clear_toast,
    close_context, mobile_context, open_app, page_guard, voice_state,
    wait_toast, wait_true,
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


def _route_transcribe(context, calls: list):
    def handler(route):
        calls.append({"method": route.request.method})
        route.fulfill(status=200, content_type="application/json", body=json.dumps({
            "text": "服务端转写文字", "language": "zh", "provider": "stub", "model": "stub-asr",
            "request_id": "req-r1-%04d" % len(calls), "audio_bytes": 16, "audio_seconds": 0.4,
            "elapsed_ms": 5, "simulated": False,
        }, ensure_ascii=False))
    context.route("**/api/transcribe", handler)


def _phase(page) -> str:
    return page.evaluate("() => (document.querySelector('#micBtn') || {dataset:{}}).dataset.voiceState || ''")


def _voice_error(page) -> str:
    return page.evaluate("() => (document.querySelector('#micBtn') || {dataset:{}}).dataset.voiceError || ''")


R1_VOICE_JS = r"""
(() => {
  try { delete window.SpeechRecognition; } catch (e) {}
  try { delete window.webkitSpeechRecognition; } catch (e) {}
  window.SpeechRecognition = undefined;
  window.webkitSpeechRecognition = undefined;
  const r1 = window.__r1 = {
    deferGum: true, deferMeta: false, gum: 0, streams: [], pending: [], metaPending: [],
    mrStarts: 0, mrStops: 0, emit: true,
  };
  class FakeTrack {
    constructor(id) { this.id = id; this.readyState = "live"; this.stopCalls = 0; this.listeners = {}; }
    stop() { this.stopCalls++; if (this.readyState !== "ended") this.readyState = "ended"; }
    addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
    removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] || []).filter(x => x !== fn); }
    dispatchEvent(ev) { for (const fn of (this.listeners[ev.type] || []).slice()) { try { fn(ev); } catch (e) {} } }
  }
  r1.makeStream = () => {
    const tracks = [new FakeTrack("t-a"), new FakeTrack("t-b")];
    const s = { id: "s-" + r1.streams.length, getTracks: () => tracks.slice(), tracks };
    r1.streams.push(s);
    return s;
  };
  const md = {
    getUserMedia: () => {
      r1.gum++;
      if (!r1.deferGum) return Promise.resolve(r1.makeStream());
      return new Promise((resolve) => { r1.pending.push({ resolve }); });
    },
  };
  try { Object.defineProperty(navigator, "mediaDevices", { configurable: true, get: () => md }); }
  catch (e) { navigator.mediaDevices = md; }
  class FakeMR {
    constructor(stream, opts) {
      this.stream = stream; this.state = "inactive"; this.error = null; this.mimeType = "audio/webm";
    }
    static isTypeSupported() { return true; }
    start() { this.state = "recording"; r1.mrStarts++; }
    stop() {
      this.state = "inactive"; r1.mrStops++;
      setTimeout(() => {
        if (r1.emit) {
          const b = new Blob(["fake-audio-bytes"], { type: "audio/webm" });
          if (this.ondataavailable) this.ondataavailable({ data: b });
        }
        if (this.onstop) this.onstop();
      }, 10);
    }
  }
  window.MediaRecorder = FakeMR;
  const origFetch = window.fetch.bind(window);
  window.fetch = (url, opts) => {
    if (r1.deferMeta && String(url).includes("/api/meta")) {
      return new Promise((resolve, reject) => { r1.metaPending.push({ resolve, reject }); });
    }
    return origFetch(url, opts);
  };
  r1.resolveMeta = () => {
    const p = r1.metaPending.shift();
    if (!p) throw new Error("no pending meta fetch");
    p.resolve(new Response(JSON.stringify({ transcribe: {
      enabled: true, max_bytes: 10485760, max_seconds: 120, default_language: "zh", provider: "stub"
    }}), { status: 200, headers: { "Content-Type": "application/json" } }));
  };
  r1.resolvePending = (idx) => {
    const i = typeof idx === "number" ? idx : 0;
    const p = r1.pending[i];
    if (!p) throw new Error("no pending getUserMedia");
    p.resolve(r1.makeStream());
  };
  r1.allTracksEnded = () => r1.streams.length > 0 &&
    r1.streams.every(s => s.getTracks().every(t => t.readyState === "ended" && t.stopCalls >= 1));
})();
"""


def _open_r1(browser, base):
    ctx = mobile_context(browser, PROFILE)
    calls: list = []
    _route_meta(ctx, STUB_META)
    _route_transcribe(ctx, calls)
    ctx.add_init_script(R1_VOICE_JS)
    page = open_app(ctx, base)
    return ctx, page, calls


def _open_ws(browser, base):
    ctx = mobile_context(browser, PROFILE)
    ctx.add_init_script(FAKE_REC_JS)
    page = open_app(ctx, base)
    return ctx, page


def _start_ws(page):
    clear_toast(page)
    page.click("#micBtn")
    wait_true(page, "document.querySelector('#micBtn').getAttribute('aria-pressed') === 'true'",
              desc="Web Speech 识别启动")


# ---------------------------------------------------------------- H-1：启动竞态
def test_pending_gum_active_stop_cancels_start_and_releases_stream(mv_browser, mv_server, mv_evidence):
    """H-1：getUserMedia 尚未返回时主动停止，随后拿到 MediaStream 也必须立刻释放全部 tracks。"""
    ctx, page, calls = _open_r1(mv_browser, mv_server["base"])
    try:
        with page_guard(page, "r1_pending_gum_stop"):
            page.fill("#messageInput", "原始输入")
            clear_toast(page)
            page.click("#micBtn")
            wait_true(page, "window.__r1.gum === 1", desc="已发起 getUserMedia")
            assert page.evaluate("window.__r1.streams.length") == 0
            assert _phase(page) == "idle"
            page.evaluate("() => ctStopVoice()")
            assert page.evaluate("() => CT_VOICE_PENDING") is False
            page.evaluate("() => { window.__r1.deferGum = false; window.__r1.resolvePending(0); }")
            wait_true(page, "window.__r1.allTracksEnded()", desc="过期 MediaStream 已释放全部 tracks")
            page.wait_for_timeout(120)
            assert page.evaluate("window.__r1.mrStarts") == 0, "过期启动不得创建/启动录音"
            assert page.evaluate("() => CT_ASR") is None
            st = voice_state(page)
            assert st["pressed"] == "false"
            assert _phase(page) == "idle"
            assert st["input"] == "原始输入", "过期启动不得改写输入框"
            assert "正在录音" not in (st["toast_text"] or "")
            assert calls == []
        mv_evidence.add(
            test_id="ui04-10-r1-pending-gum-active-stop",
            device_mode="SIMULATED_DEVICE", microphone_mode="SIMULATED_MICROPHONE",
            engine_mode="NO_SPEECH_RECOGNITION", scenario="pending_gum_active_stop",
            status="PASS", transcription_mode="NOT_TESTED", resource_release_verified=True,
            evidence=["active_stop=ctStopVoice", "tracks_released_all", "mr_starts=0", "transcribe_calls=0"],
            limitations=LIMITS + ["可控 Promise 与 Fake MediaStream 由页面注入，非真实设备权限流程"],
        )
    finally:
        close_context(ctx, "r1_pending_gum_stop")


def test_pending_gum_new_chat_cancels_and_leaves_new_session_ui_clean(mv_browser, mv_server, mv_evidence):
    """H-1：getUserMedia 尚未返回时切换会话，不能启动录音、不能污染新会话输入或草稿。"""
    ctx, page, calls = _open_r1(mv_browser, mv_server["base"])
    try:
        with page_guard(page, "r1_pending_gum_new_chat"):
            page.evaluate("() => { S.cid = 12345; localStorage.setItem('wb.draft.new', '新会话草稿'); }")
            page.fill("#messageInput", "旧会话内容")
            clear_toast(page)
            page.click("#micBtn")
            wait_true(page, "window.__r1.gum === 1", desc="已发起 getUserMedia")
            page.evaluate("() => newChat()")
            wait_true(page, "document.querySelector('#messageInput').value === '新会话草稿'", desc="新会话草稿已恢复")
            page.evaluate("() => window.__r1.resolvePending(0)")
            wait_true(page, "window.__r1.allTracksEnded()", desc="切换会话后过期流全部释放")
            page.wait_for_timeout(120)
            assert page.evaluate("window.__r1.mrStarts") == 0
            assert page.evaluate("() => CT_ASR") is None
            st = voice_state(page)
            assert st["pressed"] == "false" and _phase(page) == "idle"
            assert st["input"] == "新会话草稿", "过期启动不得改写新会话输入"
            assert page.evaluate("() => localStorage.getItem('wb.draft.new')") == "新会话草稿"
            assert "正在录音" not in (st["toast_text"] or "")
            assert calls == []
        mv_evidence.add(
            test_id="ui04-10-r1-pending-gum-new-chat",
            device_mode="SIMULATED_DEVICE", microphone_mode="SIMULATED_MICROPHONE",
            engine_mode="NO_SPEECH_RECOGNITION", scenario="pending_gum_new_chat",
            status="PASS", transcription_mode="NOT_TESTED", resource_release_verified=True,
            evidence=["action=newChat", "tracks_released_all", "mr_starts=0", "input=new_chat_draft"],
            limitations=LIMITS,
        )
    finally:
        close_context(ctx, "r1_pending_gum_new_chat")


def test_pending_gum_visibility_hidden_cancels_startup(mv_browser, mv_server, mv_evidence):
    """H-1：页面隐藏时仍处于 getUserMedia pending，后续授权返回不得启动录音。"""
    ctx, page, calls = _open_r1(mv_browser, mv_server["base"])
    try:
        with page_guard(page, "r1_pending_gum_hidden"):
            page.fill("#messageInput", "隐藏前草稿")
            clear_toast(page)
            page.click("#micBtn")
            wait_true(page, "window.__r1.gum === 1", desc="已发起 getUserMedia")
            page.evaluate("""() => {
                Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true });
                document.dispatchEvent(new Event('visibilitychange'));
            }""")
            assert page.evaluate("() => CT_VOICE_PENDING") is False
            page.evaluate("() => window.__r1.resolvePending(0)")
            wait_true(page, "window.__r1.allTracksEnded()", desc="页面隐藏后过期流全部释放")
            page.wait_for_timeout(120)
            assert page.evaluate("window.__r1.mrStarts") == 0
            assert page.evaluate("() => CT_ASR") is None
            st = voice_state(page)
            assert st["pressed"] == "false" and _phase(page) == "idle"
            assert st["input"] == "隐藏前草稿"
            assert "正在录音" not in (st["toast_text"] or "")
            assert calls == []
        mv_evidence.add(
            test_id="ui04-10-r1-pending-gum-hidden",
            device_mode="SIMULATED_DEVICE", microphone_mode="SIMULATED_MICROPHONE",
            engine_mode="NO_SPEECH_RECOGNITION", scenario="pending_gum_visibility_hidden",
            status="PASS", transcription_mode="NOT_TESTED", resource_release_verified=True,
            evidence=["event=visibilitychange:hidden", "tracks_released_all", "mr_starts=0"],
            limitations=LIMITS,
        )
    finally:
        close_context(ctx, "r1_pending_gum_hidden")


@pytest.mark.parametrize("cancel_action", ["ctStopVoice()", "newChat()"])
def test_resolved_gum_then_stop_before_continuation_releases_all_tracks(
        mv_browser, mv_server, mv_evidence, cancel_action):
    """H-1：getUserMedia 的 Promise 已 resolve、但异步续体尚未执行前停止/切换，流不得进入录音。"""
    ctx, page, calls = _open_r1(mv_browser, mv_server["base"])
    try:
        with page_guard(page, "r1_resolved_gum_stop"):
            page.fill("#messageInput", "续体前输入")
            clear_toast(page)
            page.click("#micBtn")
            wait_true(page, "window.__r1.gum === 1", desc="已发起 getUserMedia")
            page.evaluate(
                "(action) => { const idx = window.__r1.pending.length - 1; window.__r1.resolvePending(idx); eval(action); }",
                cancel_action,
            )
            wait_true(page, "window.__r1.allTracksEnded()", desc="已 resolve 的流被过期任务释放")
            page.wait_for_timeout(120)
            assert page.evaluate("window.__r1.mrStarts") == 0
            assert page.evaluate("() => CT_ASR") is None
            st = voice_state(page)
            assert st["pressed"] == "false" and _phase(page) == "idle"
            assert "正在录音" not in (st["toast_text"] or "")
            if cancel_action == "ctStopVoice()":
                assert st["input"] == "续体前输入"
            assert calls == []
        mv_evidence.add(
            test_id=f"ui04-10-r1-resolved-gum-{cancel_action.split('(')[0]}",
            device_mode="SIMULATED_DEVICE", microphone_mode="SIMULATED_MICROPHONE",
            engine_mode="NO_SPEECH_RECOGNITION", scenario="resolved_gum_then_cancel",
            status="PASS", transcription_mode="NOT_TESTED", resource_release_verified=True,
            evidence=[f"action={cancel_action}", "tracks_released_all", "mr_starts=0"],
            limitations=LIMITS,
        )
    finally:
        close_context(ctx, "r1_resolved_gum_stop")


def test_meta_pending_stop_and_switch_cancel_before_gum(mv_browser, mv_server, mv_evidence):
    """H-1：/api/meta 元数据等待期间主动停止或切换会话，不得再申请 getUserMedia 或更新 UI。"""
    ctx, page, calls = _open_r1(mv_browser, mv_server["base"])
    try:
        with page_guard(page, "r1_meta_pending"):
            # 阶段 1：元数据等待中主动停止
            page.evaluate("() => { CT_TRANSCRIBE_META = null; window.__r1.deferMeta = true; }")
            page.fill("#messageInput", "元数据等待输入")
            clear_toast(page)
            page.click("#micBtn")
            wait_true(page, "window.__r1.metaPending.length === 1", desc="进入 /api/meta 等待")
            assert page.evaluate("window.__r1.gum") == 0
            page.evaluate("() => ctStopVoice()")
            assert page.evaluate("() => CT_VOICE_PENDING") is False
            page.evaluate("() => window.__r1.resolveMeta()")
            page.wait_for_timeout(120)
            assert page.evaluate("window.__r1.gum") == 0, "过期元数据任务不得再申请麦克风"
            st = voice_state(page)
            assert st["pressed"] == "false" and _phase(page) == "idle"
            assert st["input"] == "元数据等待输入"
            assert "正在录音" not in (st["toast_text"] or "")

            # 阶段 2：元数据等待中切换会话
            page.evaluate("""() => {
                CT_TRANSCRIBE_META = null;
                S.cid = 23456;
                localStorage.setItem('wb.draft.new', '新会话草稿2');
                window.__r1.deferMeta = true;
            }""")
            page.fill("#messageInput", "切换前输入")
            clear_toast(page)
            page.click("#micBtn")
            wait_true(page, "window.__r1.metaPending.length === 1", desc="再次进入 /api/meta 等待")
            page.evaluate("() => newChat()")
            page.evaluate("() => window.__r1.resolveMeta()")
            page.wait_for_timeout(120)
            assert page.evaluate("window.__r1.gum") == 0, "切换会话后过期元数据任务不得申请麦克风"
            st = voice_state(page)
            assert st["pressed"] == "false" and _phase(page) == "idle"
            assert st["input"] == "新会话草稿2"
            assert page.evaluate("() => localStorage.getItem('wb.draft.new')") == "新会话草稿2"
            assert "正在录音" not in (st["toast_text"] or "")

            # 阶段 3：取消后仍能正常启动录音（pending 清理没有卡死入口）
            page.evaluate("() => { CT_TRANSCRIBE_META = null; window.__r1.deferMeta = false; window.__r1.deferGum = false; }")
            clear_toast(page)
            page.click("#micBtn")
            wait_true(page, "document.querySelector('#micBtn').dataset.voiceState === 'recording'",
                      desc="取消后重新启动正常进入录音态")
            assert page.evaluate("window.__r1.gum") == 1
            page.click("#micBtn")
            wait_true(page, "document.querySelector('#micBtn').dataset.voiceState === 'idle'",
                      desc="结束后回到 idle")
            wait_true(page, "window.__r1.allTracksEnded()", desc="正常录音结束后释放轨道")
        mv_evidence.add(
            test_id="ui04-10-r1-meta-pending-cancel",
            device_mode="SIMULATED_DEVICE", microphone_mode="SIMULATED_MICROPHONE",
            engine_mode="NO_SPEECH_RECOGNITION", scenario="meta_pending_stop_and_switch",
            status="PASS", transcription_mode="NOT_TESTED", resource_release_verified=True,
            evidence=["meta_pending_stop=0_gum", "meta_pending_newChat=0_gum", "recover_recording=true"],
            limitations=LIMITS + ["元数据等待用页面内可控 fetch Promise 模拟，不是网络延迟"],
        )
    finally:
        close_context(ctx, "r1_meta_pending")


def test_normal_deferred_gum_start_and_stop_still_works(mv_browser, mv_server, mv_evidence):
    """H-1 回归：真实时序下（deferred getUserMedia resolve）正常开始、录音、结束、上传、释放。"""
    ctx, page, calls = _open_r1(mv_browser, mv_server["base"])
    try:
        with page_guard(page, "r1_normal_flow"):
            page.fill("#messageInput", "正常草稿")
            clear_toast(page)
            page.click("#micBtn")
            wait_true(page, "window.__r1.gum === 1", desc="已发起 getUserMedia")
            page.evaluate("() => window.__r1.resolvePending(0)")
            wait_true(page, "document.querySelector('#micBtn').dataset.voiceState === 'recording'",
                      desc="正常进入录音态")
            assert page.evaluate("window.__r1.mrStarts") == 1
            assert page.evaluate("window.__r1.streams[0].getTracks().every(t => t.readyState === 'live')")
            page.click("#micBtn")
            wait_toast(page, "已转成文字", timeout=10)
            assert page.input_value("#messageInput") == "正常草稿 服务端转写文字"
            wait_true(page, "window.__r1.allTracksEnded()", desc="正常结束后释放全部轨道")
            st = voice_state(page)
            assert st["pressed"] == "false" and _phase(page) == "idle"
            assert len(calls) == 1
        mv_evidence.add(
            test_id="ui04-10-r1-normal-deferred-gum-flow",
            device_mode="SIMULATED_DEVICE", microphone_mode="SIMULATED_MICROPHONE",
            engine_mode="NO_SPEECH_RECOGNITION", scenario="normal_deferred_gum_start_stop",
            status="PASS", transcription_mode="STUB_HTTP_FULFILL", resource_release_verified=True,
            evidence=["gum=1", "recording=1", "upload=1", "tracks_released_all"],
            limitations=LIMITS,
        )
    finally:
        close_context(ctx, "r1_normal_flow")


# ---------------------------------------------------------------- M-1：Web Speech 旧回调隔离
def test_web_speech_stale_callbacks_after_new_chat_do_not_pollute(mv_browser, mv_server, mv_evidence):
    """M-1：切换会话后旧实例的 onresult / onend 不得改写新会话输入、草稿或按住状态。"""
    ctx, page = _open_ws(mv_browser, mv_server["base"])
    try:
        with page_guard(page, "r1_ws_stale_new_chat"):
            page.evaluate("() => { S.cid = 12345; localStorage.setItem('wb.draft.new', '新会话草稿'); }")
            page.fill("#messageInput", "旧会话原稿")
            _start_ws(page)
            page.evaluate("() => window.__voice.instances[0].fireResult('旧会话说的话', true)")
            assert "旧会话说的话" in page.input_value("#messageInput")
            page.evaluate("() => { window.__r1OldRec = window.__voice.instances[0]; newChat(); }")
            wait_true(page, "document.querySelector('#messageInput').value === '新会话草稿'", desc="新会话草稿恢复")
            page.wait_for_timeout(120)  # 等旧实例 stop() 后异步触发的 onend 到达
            st = voice_state(page)
            assert st["pressed"] == "false" and _phase(page) == "idle"
            assert st["input"] == "新会话草稿", f"旧 onend 污染了新会话输入：{st['input']!r}"
            assert page.evaluate("() => localStorage.getItem('wb.draft.new')") == "新会话草稿"
            # 旧实例的 onresult / onend 即使在切换后仍被投递，也必须直接退出
            page.evaluate("""() => {
                window.__r1OldRec.fireResult('旧会话续写', true);
                window.__r1OldRec.onend();
                window.__r1OldRec.fireEnd();
            }""")
            st2 = voice_state(page)
            assert st2["input"] == "新会话草稿", f"旧 onresult 污染了新会话输入：{st2['input']!r}"
            assert "旧会话" not in st2["input"]
            assert page.evaluate("() => localStorage.getItem('wb.draft.new')") == "新会话草稿", "旧 onend 写入了新会话草稿"
            assert st2["pressed"] == "false" and _phase(page) == "idle"
        mv_evidence.add(
            test_id="ui04-10-r1-web-speech-stale-after-new-chat",
            device_mode="SIMULATED_DEVICE", microphone_mode="NOT_TESTED",
            engine_mode="STUB_ENGINE", scenario="webspeech_stale_callbacks_new_chat",
            status="PASS", transcription_mode="NOT_TESTED", resource_release_verified=True,
            evidence=["action=newChat", "stale_onresult_ignored", "stale_onend_ignored", "draft_clean=true"],
            limitations=SIM_DEVICE_LIMITS + ["Fake SpeechRecognition 回调由测试主动投递，非真实引擎时序"],
        )
    finally:
        close_context(ctx, "r1_ws_stale_new_chat")


def test_web_speech_old_instance_cannot_overwrite_new_instance_or_reset_state(mv_browser, mv_server, mv_evidence):
    """M-1：旧实例晚到的回调不得覆盖新实例识别结果，也不得清掉新实例的识别状态。"""
    ctx, page = _open_ws(mv_browser, mv_server["base"])
    try:
        with page_guard(page, "r1_ws_old_vs_new"):
            page.fill("#messageInput", "底稿")
            _start_ws(page)
            assert page.evaluate("window.__voice.made") == 1
            page.evaluate("() => window.__voice.instances[0].fireResult('第一段', true)")
            assert "第一段" in page.input_value("#messageInput")
            page.evaluate("() => ctStopVoice()")
            page.wait_for_timeout(80)
            # 启动新实例（旧实例回调被废弃）
            page.fill("#messageInput", "新底稿")
            _start_ws(page)
            wait_true(page, "window.__voice.made === 2", desc="新实例已启动")
            page.evaluate("() => window.__r1OldRec = window.__voice.instances[0]")
            # 旧实例 onresult 不得覆盖当前输入
            page.evaluate("() => window.__r1OldRec.fireResult('旧实例结果', true)")
            assert page.input_value("#messageInput") == "新底稿", "旧实例 onresult 污染了新实例输入"
            # 新实例正常追加
            page.evaluate("() => window.__voice.instances[1].fireResult('新实例结果', true)")
            assert page.input_value("#messageInput") == "新底稿 新实例结果"
            # 旧实例 onend 不得清掉新实例的识别状态
            page.evaluate("() => window.__r1OldRec.onend()")
            st = voice_state(page)
            assert st["pressed"] == "true", "旧 onend 清掉了新实例的按住状态"
            assert st["live_instances"] == 1
            # 旧实例再次 onresult 仍不得覆盖新实例结果
            page.evaluate("() => window.__r1OldRec.fireResult('旧实例覆盖', true)")
            assert page.input_value("#messageInput") == "新底稿 新实例结果"
            # 当前有效实例 onend 正常清理并保存草稿
            page.evaluate("() => window.__voice.instances[1].fireEnd()")
            wait_true(page, "document.querySelector('#micBtn').getAttribute('aria-pressed') === 'false'",
                      desc="有效实例结束后复位")
            assert page.input_value("#messageInput") == "新底稿 新实例结果"
            draft = page.evaluate("() => localStorage.getItem('wb.draft.new') || ''")
            assert "新实例结果" in draft, f"有效 onend 未保存草稿：{draft!r}"
        mv_evidence.add(
            test_id="ui04-10-r1-web-speech-old-vs-new",
            device_mode="SIMULATED_DEVICE", microphone_mode="NOT_TESTED",
            engine_mode="STUB_ENGINE", scenario="webspeech_old_instance_isolated",
            status="PASS", transcription_mode="NOT_TESTED", resource_release_verified=True,
            evidence=["stale_result_ignored", "stale_onend_keeps_new_state", "new_result_ok", "draft_saved"],
            limitations=SIM_DEVICE_LIMITS + ["Fake SpeechRecognition 回调由测试主动投递，非真实引擎时序"],
        )
    finally:
        close_context(ctx, "r1_ws_old_vs_new")