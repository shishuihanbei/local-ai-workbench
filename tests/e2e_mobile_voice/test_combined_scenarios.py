"""联合场景：模拟设备 + 模拟麦克风（浏览器虚拟音频 + 桩识别引擎）。

10 个组合照任务书来。需要说明的是：这些场景里「声音进麦克风」用的是 Chromium 虚拟音频，
「识别」由注入的桩引擎驱动，没有任何真实转写服务参与。
因此 transcription_mode 一律 NOT_TESTED，除非某条真的从服务拿到了文本（本机没有服务，不会发生）。
"""
from __future__ import annotations

import pytest

from e2e_mobile_voice._support import (
    DEVICE_PROFILES, FAKE_REC_JS, SIM_DEVICE_LIMITS, SIM_MIC_LIMITS, clear_toast,
    close_context, disable_agent, layout, mobile_context, open_app, page_guard, shot,
    voice_state, wait_engine_feedback, wait_toast, wait_true,
)

PROFILE = PROFILE_COMMON = DEVICE_PROFILES[1]
LIMIT = SIM_DEVICE_LIMITS + SIM_MIC_LIMITS + [
    "识别引擎为注入桩，不是真实语音服务；转写结果由测试脚本构造",
]


def _ctx(browser, profile=None):
    ctx = mobile_context(browser, profile or PROFILE)
    ctx.add_init_script(FAKE_REC_JS)
    return ctx


def _start(page):
    page.click("#micBtn")
    wait_true(page, "document.querySelector('#micBtn').getAttribute('aria-pressed') === 'true'",
              desc="进入录音态")


def test_normal_recording_flow_then_send(mv_audio_browser, mv_server, mv_evidence):
    """1. 正常流程：录音 → 出文本 → 草稿 → 真的把消息发出去并收到回复。"""
    ctx = _ctx(mv_audio_browser)
    try:
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "combined-normal"):
            disable_agent(page)
            page.fill("#messageInput", "语音输入：")
            _start(page)
            shot(page, "combined-listening")
            page.evaluate("window.__voiceLast().fireResult('帮我总结今天的待办', true)")
            page.evaluate("window.__voiceLast().fireEnd()")
            wait_true(page, "document.querySelector('#messageInput').value.includes('帮我总结今天的待办')",
                      desc="文本进入输入框")
            typed = page.input_value("#messageInput")
            assert typed.startswith("语音输入： "), f"原有内容被吞：{typed!r}"

            page.click("#sendBtn")
            wait_true(page, "(() => { const el = document.querySelector('#messages'); "
                            "return !!(el && el.innerText.includes('移动端')); })()",
                      timeout=30, desc="收到流式回复")
            assert "帮我总结今天的待办" in page.inner_text("#messages")
            img = shot(page, "combined-sent")
        mv_evidence.add(
            test_id="combined-001", device_mode="SIMULATED_DEVICE",
            microphone_mode="SIMULATED_MICROPHONE", engine_mode="STUB_ENGINE",
            scenario="normal_recording_flow_then_send", status="PASS",
            transcription_mode="NOT_TESTED", resource_release_verified=True,
            evidence=[img, {"input_after_voice": typed}],
            limitations=LIMIT + ["只有「消息下发与回复」走的是真实 HTTP/SSE，转写文本是构造的"],
        )
    finally:
        close_context(ctx, "combined-normal")


def test_permission_denied_in_combined(mv_audio_denied_browser, mv_server, mv_evidence):
    """2. 权限拒绝：真实引擎 + 浏览器拒绝，联合场景下也不能卡住 Composer。

    Linux 无头 Chromium 上该引擎可能一个回调都不发（无语音服务），那种情况记 SKIPPED；
    拒绝文案分支另由 combined 里的桩引擎用例覆盖。
    """
    ctx = mobile_context(mv_audio_denied_browser, PROFILE)
    try:
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "combined-denied"):
            clear_toast(page)
            page.click("#micBtn")
            feedback = wait_engine_feedback(page, timeout=15)
            if feedback is None:
                mv_evidence.add(
                    test_id="combined-002", device_mode="SIMULATED_DEVICE",
                    microphone_mode="SIMULATED_MICROPHONE", engine_mode="REAL_BROWSER_ENGINE",
                    scenario="permission_denied_composer_still_usable", status="SKIPPED",
                    transcription_mode="NOT_TESTED", resource_release_verified=False,
                    evidence=[{"note": "本环境引擎无回调"}],
                    limitations=SIM_MIC_LIMITS + ["本环境拒绝路径不可观测，不能算通过"],
                )
                pytest.skip("本环境真实语音引擎在拒绝授权时无可观测回调")
            text = feedback["toast_text"]
            assert "需要麦克风权限" in text, f"拒绝提示不对：{text!r}"
            wait_true(page, "document.querySelector('#micBtn').getAttribute('aria-pressed') === 'false'",
                      desc="复位")
            page.fill("#messageInput", "拒绝语音后仍能打字发送")
            assert page.is_enabled("#sendBtn"), "拒绝语音后发送按钮不可用"
            page.click("#sendBtn")
            wait_true(page, "(() => { const el = document.querySelector('#messages'); "
                            "return !!(el && el.innerText.includes('移动端')); })()",
                      timeout=30, desc="拒绝语音后仍能正常发消息")
            img = shot(page, "combined-denied-then-typed")
        mv_evidence.add(
            test_id="combined-002", device_mode="SIMULATED_DEVICE",
            microphone_mode="SIMULATED_MICROPHONE", engine_mode="REAL_BROWSER_ENGINE",
            scenario="permission_denied_composer_still_usable", status="PASS",
            transcription_mode="BROWSER_ENGINE_NO_TRANSCRIPT", resource_release_verified=True,
            evidence=[img, {"toast": text}],
            limitations=SIM_MIC_LIMITS + ["拒绝由浏览器参数触发，不是用户手点拒绝"],
        )
    finally:
        close_context(ctx, "combined-denied")


def test_page_hidden_while_recording(mv_audio_browser, mv_server, mv_evidence):
    """3. 页面隐藏自动停止（联合场景下的主路径）。"""
    ctx = _ctx(mv_audio_browser)
    try:
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "combined-hidden"):
            page.fill("#messageInput", "隐藏前草稿")
            _start(page)
            page.evaluate("""(() => {
              Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true });
              document.dispatchEvent(new Event('visibilitychange'));
            })()""")
            wait_true(page, "window.__voice.stop >= 1", desc="隐藏后 stop")
            wait_true(page, "document.querySelector('#micBtn').getAttribute('aria-pressed') === 'false'",
                      desc="隐藏后复位")
            st = voice_state(page)
            assert st["live_instances"] == 0
            assert page.input_value("#messageInput") == "隐藏前草稿"
        mv_evidence.add(
            test_id="combined-003", device_mode="SIMULATED_DEVICE",
            microphone_mode="SIMULATED_MICROPHONE", engine_mode="STUB_ENGINE",
            scenario="page_hidden_auto_stop", status="PASS",
            transcription_mode="NOT_TESTED", resource_release_verified=True,
            evidence=[{"stop": st["stop_calls"], "input": st["input"]}],
            limitations=LIMIT,
        )
    finally:
        close_context(ctx, "combined-hidden")


def test_cancel_while_recording(mv_audio_browser, mv_server, mv_evidence):
    """4. 录音中取消：不写文本、不回滚坏数据、能立刻重来。"""
    ctx = _ctx(mv_audio_browser)
    try:
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "combined-cancel"):
            page.fill("#messageInput", "取消前")
            _start(page)
            page.evaluate("window.__voiceLast().fireResult('这半句不要了', false)")
            page.wait_for_timeout(100)
            page.click("#micBtn")
            wait_true(page, "window.__voice.stop >= 1", desc="取消调用 stop")
            wait_true(page, "document.querySelector('#micBtn').getAttribute('aria-pressed') === 'false'",
                      desc="取消后复位")
            page.wait_for_timeout(300)
            st = voice_state(page)
            assert st["live_instances"] == 0
            assert page.input_value("#messageInput") == "取消前", (
                f"取消后残留了临时结果：{page.input_value('#messageInput')!r}")
        mv_evidence.add(
            test_id="combined-004", device_mode="SIMULATED_DEVICE",
            microphone_mode="SIMULATED_MICROPHONE", engine_mode="STUB_ENGINE",
            scenario="cancel_during_recording", status="PASS",
            transcription_mode="NOT_TESTED", resource_release_verified=True,
            evidence=[{"input": st["input"], "stop": st["stop_calls"]}],
            limitations=LIMIT,
        )
    finally:
        close_context(ctx, "combined-cancel")


def test_repeat_start_stop_three_times(mv_audio_browser, mv_server, mv_evidence):
    """5. 重复开始/停止：实例数、stop 次数、无残留监听。"""
    ctx = _ctx(mv_audio_browser)
    try:
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "combined-repeat"):
            for _ in range(3):
                _start(page)
                page.evaluate("window.__voiceLast().fireEnd()")
                wait_true(page, "document.querySelector('#micBtn').getAttribute('aria-pressed') === 'false'",
                          desc="复位")
            st = voice_state(page)
            assert st["made"] == 3 and st["stop_calls"] == 0, (st["made"], st["stop_calls"])
            assert st["live_instances"] == 0 and st["all_ended"] is True
        mv_evidence.add(
            test_id="combined-005", device_mode="SIMULATED_DEVICE",
            microphone_mode="SIMULATED_MICROPHONE", engine_mode="STUB_ENGINE",
            scenario="repeat_start_stop", status="PASS",
            transcription_mode="NOT_TESTED", resource_release_verified=True,
            evidence=[{"made": st["made"], "stop": st["stop_calls"]}],
            limitations=LIMIT + ["引擎自行结束时走 onend，不经过 stop，因此 stop 计数为 0 属预期"],
        )
    finally:
        close_context(ctx, "combined-repeat")


def test_page_close_while_recording(mv_audio_browser, mv_server, mv_evidence):
    """6. 录音中关页面：浏览器可用、新页面干净。"""
    ctx = _ctx(mv_audio_browser)
    try:
        page = open_app(ctx, mv_server["base"])
        _start(page)
        assert voice_state(page)["pressed"] == "true"
        page.close()
        page2 = open_app(ctx, mv_server["base"])
        with page_guard(page2, "combined-close"):
            st = voice_state(page2)
            assert st["pressed"] == "false" and st["live_instances"] == 0 and st["made"] == 0
        mv_evidence.add(
            test_id="combined-006", device_mode="SIMULATED_DEVICE",
            microphone_mode="SIMULATED_MICROPHONE", engine_mode="STUB_ENGINE",
            scenario="page_close_releases", status="PASS",
            transcription_mode="NOT_TESTED", resource_release_verified=True,
            evidence=[{"second_page": st}],
            limitations=LIMIT + ["文档销毁后无法断言 stop 次数，只证明浏览器与新页面正常"],
        )
    finally:
        close_context(ctx, "combined-close")


@pytest.mark.parametrize("profile_id", ["tiny", "landscape"], ids=["tiny-320x568", "landscape-844x390"])
def test_small_and_landscape_voice_interaction(mv_audio_browser, mv_server, mv_evidence, profile_id):
    """7/8. 小屏与横屏下使用语音：面板可见、Composer 不被遮挡、无溢出。"""
    profile = DEVICE_PROFILES[[p["id"] for p in DEVICE_PROFILES].index(profile_id)]
    ctx = _ctx(mv_audio_browser, profile)
    try:
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, f"combined-layout-{profile_id}"):
            _start(page)
            m = layout(page)
            vw, vh = m["viewport"]["width"], m["viewport"]["height"]
            assert m["composer"]["bottom"] <= vh + 1, "录音态 Composer 被裁掉"
            assert m["scroll"]["doc_width"] <= vw + 1, "录音态出现横向溢出"
            assert m["mic"]["bottom"] <= vh + 1, "麦克风按钮跑出视口"
            assert voice_state(page)["listening_class"] is True
            page.evaluate("window.__voiceLast().fireResult('横屏也没问题', true)")
            page.evaluate("window.__voiceLast().fireEnd()")
            wait_true(page, "document.querySelector('#messageInput').value.includes('横屏也没问题')",
                      desc="小屏/横屏也能落文本")
            img = shot(page, f"combined-voice-{profile_id}")
        mv_evidence.add(
            test_id=f"combined-layout-{profile_id}", device_mode="SIMULATED_DEVICE",
            microphone_mode="SIMULATED_MICROPHONE", engine_mode="STUB_ENGINE",
            scenario=f"voice_interaction_{profile_id}", status="PASS",
            transcription_mode="NOT_TESTED", resource_release_verified=True,
            evidence=[img, {"composer": m["composer"], "viewport": m["viewport"]}],
            limitations=LIMIT,
        )
    finally:
        close_context(ctx, f"combined-layout-{profile_id}")


def test_network_offline_voice_recovery(mv_audio_browser, mv_server, mv_evidence):
    """9. 网络中断：语音报错后状态复位；恢复网络后还能正常发消息。"""
    ctx = _ctx(mv_audio_browser)
    try:
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "combined-offline"):
            page.evaluate("window.__voice.autoError = 'network';")
            ctx.set_offline(True)
            clear_toast(page)
            page.click("#micBtn")
            text = wait_toast(page, "语音识别失败", timeout=10)
            wait_true(page, "document.querySelector('#micBtn').getAttribute('aria-pressed') === 'false'",
                      desc="断网报错后复位")
            ctx.set_offline(False)
            page.fill("#messageInput", "恢复网络后发送")
            page.click("#sendBtn")
            wait_true(page, "(() => { const el = document.querySelector('#messages'); "
                            "return !!(el && el.innerText.includes('移动端')); })()",
                      timeout=30, desc="恢复网络后能正常收到回复")
            img = shot(page, "combined-offline-recovered")
        mv_evidence.add(
            test_id="combined-009", device_mode="SIMULATED_DEVICE",
            microphone_mode="SIMULATED_MICROPHONE", engine_mode="STUB_ENGINE",
            scenario="network_offline_voice_recovery", status="PASS",
            transcription_mode="NOT_TESTED", resource_release_verified=True,
            evidence=[img, {"toast": text}],
            limitations=LIMIT + ["断网用 Playwright 的 offline 模拟；语音错误码由桩引擎给出",
                                 "真实语音服务的网络中断行为未验证"],
        )
    finally:
        close_context(ctx, "combined-offline")


def test_transcription_failure_then_retry(mv_audio_browser, mv_server, mv_evidence):
    """10. 转写失败后恢复：失败不污染输入；重试成功；随后正常发送。"""
    ctx = _ctx(mv_audio_browser)
    try:
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "combined-retry"):
            page.fill("#messageInput", "原始草稿")
            _start(page)
            page.evaluate("window.__voiceLast().fireError('service-not-allowed')")
            text = wait_toast(page, "需要麦克风权限")
            wait_true(page, "document.querySelector('#micBtn').getAttribute('aria-pressed') === 'false'",
                      desc="失败后复位")
            assert page.input_value("#messageInput") == "原始草稿", "失败后输入被污染"

            clear_toast(page)
            _start(page)
            page.evaluate("window.__voiceLast().fireResult('重试成功', true)")
            page.evaluate("window.__voiceLast().fireEnd()")
            wait_true(page, "document.querySelector('#messageInput').value.includes('重试成功')",
                      desc="重试后拿到文本")
            page.click("#sendBtn")
            wait_true(page, "(() => { const el = document.querySelector('#messages'); "
                            "return !!(el && el.innerText.includes('重试成功')); })()",
                      timeout=30, desc="重试文本能发出去")
            img = shot(page, "combined-retry-sent")
        mv_evidence.add(
            test_id="combined-010", device_mode="SIMULATED_DEVICE",
            microphone_mode="SIMULATED_MICROPHONE", engine_mode="STUB_ENGINE",
            scenario="transcription_failure_then_retry", status="PASS",
            transcription_mode="NOT_TESTED", resource_release_verified=True,
            evidence=[img, {"toast": text}],
            limitations=LIMIT,
        )
    finally:
        close_context(ctx, "combined-retry")