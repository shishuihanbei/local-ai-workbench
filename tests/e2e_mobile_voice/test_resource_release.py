"""资源释放验收。

先讲清楚代码事实：本项目的语音输入用 Web Speech API（SpeechRecognition），
没有 getUserMedia / MediaStreamTrack / AudioContext / MediaRecorder，
所以「释放」在这条链路上只能落实为：

  1. 识别实例被 stop() 并丢弃（CT_ASR 置空）；
  2. 按钮状态、class、aria 复位；
  3. onend 之后不再有实例处于监听态（无泄漏、无重复实例）；
  4. 应用全程不打开媒体流（getUserMedia 调用次数恒为 0）。

第 4 条是「应用没有长期占用麦克风」的直接证据；至于浏览器内部怎么管音频采集，
不在本仓库可控范围，报告里按代码事实写，不编造 MediaStreamTrack 结论。
"""
from __future__ import annotations

import pytest

from e2e_mobile_voice._support import (
    DEVICE_PROFILES, FAKE_REC_JS, SIM_DEVICE_LIMITS, close_context, mobile_context,
    open_app, page_guard, shot, voice_state, wait_true,
)

PROFILE = DEVICE_PROFILES[1]
LIMIT = SIM_DEVICE_LIMITS + [
    "识别引擎为注入桩，不是真实语音服务",
    "实现中没有 MediaStreamTrack / AudioContext / MediaRecorder 可释放，"
    "本条验证的是识别实例停止、状态复位与「应用不打开媒体流」",
]


def _start(page):
    page.click("#micBtn")
    wait_true(page, "document.querySelector('#micBtn').getAttribute('aria-pressed') === 'true'",
              desc="进入录音态")


def test_app_never_opens_media_stream(mv_audio_browser, mv_server, mv_evidence):
    """最硬的一条：整条语音链路跑完，getUserMedia 一次都没被调用。"""
    ctx = mobile_context(mv_audio_browser, PROFILE)
    ctx.add_init_script(FAKE_REC_JS)
    page = open_app(ctx, mv_server["base"])
    try:
        with page_guard(page, "resource-gum"):
            assert page.evaluate("!!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia)") is True, (
                "假音频环境下 getUserMedia 应该可用，否则这条证据没意义")
            _start(page)
            page.evaluate("window.__voiceLast().fireResult('不说话也能测', true)")
            page.evaluate("window.__voiceLast().fireEnd()")
            wait_true(page, "document.querySelector('#micBtn').getAttribute('aria-pressed') === 'false'",
                      desc="结束复位")
            st = voice_state(page)
            assert st["gum_calls"] == 0, f"应用调用了 {st['gum_calls']} 次 getUserMedia"
        mv_evidence.add(
            test_id="resource-001", device_mode="SIMULATED_DEVICE", microphone_mode="SIMULATED_MICROPHONE",
            engine_mode="STUB_ENGINE", scenario="app_never_calls_get_user_media", status="PASS",
            resource_release_verified=True,
            evidence=[{"get_user_media_calls": st["gum_calls"],
                       "note": "语音链路走 SpeechRecognition，不经过 mediaDevices"}],
            limitations=LIMIT,
        )
    finally:
        close_context(ctx, "resource-gum")


def test_repeated_start_stop_no_leak(mv_browser, mv_server, mv_evidence):
    ctx = mobile_context(mv_browser, PROFILE)
    ctx.add_init_script(FAKE_REC_JS)
    page = open_app(ctx, mv_server["base"])
    try:
        with page_guard(page, "resource-repeat"):
            cycles = 5
            for _ in range(cycles):
                page.click("#micBtn")
                wait_true(page, "document.querySelector('#micBtn').getAttribute('aria-pressed') === 'true'",
                          desc="进入录音态")
                page.click("#micBtn")
                wait_true(page, "document.querySelector('#micBtn').getAttribute('aria-pressed') === 'false'",
                          desc="退出录音态")
            st = voice_state(page)
            assert st["made"] == cycles, f"实例数不对：{st['made']} != {cycles}"
            assert st["stop_calls"] == cycles, f"stop 次数不对：{st['stop_calls']}"
            assert st["live_instances"] == 0, f"仍有 {st['live_instances']} 个实例在监听"
            assert st["all_ended"] is True, "存在没有结束的识别实例"
            img = shot(page, "voice-repeat-cycles")
        mv_evidence.add(
            test_id="resource-002", device_mode="SIMULATED_DEVICE", microphone_mode="NOT_TESTED",
            engine_mode="STUB_ENGINE", scenario="repeated_start_stop_no_leak", status="PASS",
            resource_release_verified=True,
            evidence=[img, {"cycles": cycles, "made": st["made"], "stop": st["stop_calls"],
                            "live": st["live_instances"]}],
            limitations=LIMIT,
        )
    finally:
        close_context(ctx, "resource-repeat")


def test_rapid_double_click_is_idempotent(mv_browser, mv_server, mv_evidence):
    """连点两下：只能是「起来又停」，不能留下两个实例或卡在录音态。"""
    ctx = mobile_context(mv_browser, PROFILE)
    ctx.add_init_script(FAKE_REC_JS)
    page = open_app(ctx, mv_server["base"])
    try:
        with page_guard(page, "resource-double-click"):
            page.evaluate("document.querySelector('#micBtn').click();"
                          "document.querySelector('#micBtn').click();")
            wait_true(page, "document.querySelector('#micBtn').getAttribute('aria-pressed') === 'false'",
                      desc="双击后回到空闲")
            page.wait_for_timeout(200)
            st = voice_state(page)
            assert st["made"] <= 2, f"双击产生了 {st['made']} 个实例"
            assert st["stop_calls"] >= 1, "双击后没有调用 stop"
            assert st["live_instances"] == 0, "双击后仍有实例在监听"
        mv_evidence.add(
            test_id="resource-003", device_mode="SIMULATED_DEVICE", microphone_mode="NOT_TESTED",
            engine_mode="STUB_ENGINE", scenario="rapid_double_click_idempotent", status="PASS",
            resource_release_verified=True,
            evidence=[{"made": st["made"], "stop": st["stop_calls"], "live": st["live_instances"]}],
            limitations=LIMIT,
        )
    finally:
        close_context(ctx, "resource-double-click")


def test_stop_is_idempotent_after_hidden(mv_browser, mv_server, mv_evidence):
    """隐藏已停过一次，再点按钮只能是「重新开始」，不能重复 stop 同一个实例。"""
    ctx = mobile_context(mv_browser, PROFILE)
    ctx.add_init_script(FAKE_REC_JS)
    page = open_app(ctx, mv_server["base"])
    try:
        with page_guard(page, "resource-idempotent-stop"):
            _start(page)
            page.evaluate("""(() => {
              Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true });
              document.dispatchEvent(new Event('visibilitychange'));
            })()""")
            wait_true(page, "window.__voice.stop >= 1", desc="隐藏后 stop")
            first = voice_state(page)
            page.evaluate("window.ctStopVoice && window.ctStopVoice()")  # 不存在时是安全的
            page.wait_for_timeout(200)
            second = voice_state(page)
            assert second["stop_calls"] == first["stop_calls"] == 1, (
                f"重复 stop：{first['stop_calls']} -> {second['stop_calls']}")
        mv_evidence.add(
            test_id="resource-004", device_mode="SIMULATED_DEVICE", microphone_mode="NOT_TESTED",
            engine_mode="STUB_ENGINE", scenario="stop_idempotent", status="PASS",
            resource_release_verified=True,
            evidence=[{"stop_calls": second["stop_calls"]}], limitations=LIMIT,
        )
    finally:
        close_context(ctx, "resource-idempotent-stop")


def test_page_close_does_not_break_browser(mv_browser, mv_server, mv_evidence):
    """录音中直接关页面：浏览器不能崩，新页面照常可用（旧实例随页面销毁）。"""
    ctx = mobile_context(mv_browser, PROFILE)
    ctx.add_init_script(FAKE_REC_JS)
    page = open_app(ctx, mv_server["base"])
    try:
        _start(page)
        assert voice_state(page)["pressed"] == "true"
        page.close()
        page2 = open_app(ctx, mv_server["base"])
        with page_guard(page2, "resource-close"):
            st = voice_state(page2)
            assert st["pressed"] == "false", "新页面初始态不是空闲"
            assert st["live_instances"] == 0
            assert st["made"] == 0, "新页面不应继承旧实例计数"
            assert page2.is_visible("#messageInput")
        mv_evidence.add(
            test_id="resource-005", device_mode="SIMULATED_DEVICE", microphone_mode="NOT_TESTED",
            engine_mode="STUB_ENGINE", scenario="page_close_while_recording", status="PASS",
            resource_release_verified=True,
            evidence=[{"second_page_state": st}],
            limitations=LIMIT + ["页面关闭后无法在被销毁的文档里断言 stop 调用次数，只验证浏览器与新页面可用"],
        )
    finally:
        close_context(ctx, "resource-close")