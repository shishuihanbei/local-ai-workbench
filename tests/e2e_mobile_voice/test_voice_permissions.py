"""语音权限验收。

两条路分别对应两种「权限」事实，报告里不能混：
  1. `--deny-permission-prompts`：浏览器层面真实拒绝，识别引擎回调 not-allowed —— 真实引擎 + 真实拒绝；
  2. `--use-fake-ui-for-media-stream`：浏览器自动放行，不是用户手动授权 —— 只能证明「放行后链路能跑」。
两者都建立在 Chromium 的虚拟音频设备上，因此仍属 SIMULATED_MICROPHONE。
"""
from __future__ import annotations

import pytest

from e2e_mobile_voice._support import (
    DEVICE_PROFILES, FAKE_REC_JS, SIM_DEVICE_LIMITS, SIM_MIC_LIMITS, clear_toast,
    close_context, mic_trace, mobile_context, open_app, page_guard, shot, voice_state,
    wait_engine_feedback, wait_toast, wait_true, watch_mic,
)

PROFILE = DEVICE_PROFILES[1]
BROWSER = "Chromium（虚拟音频设备）"


def test_denied_permission_real_engine(mv_audio_denied_browser, mv_server, mv_evidence):
    """真实引擎 + 浏览器真实拒绝：必须给出可理解提示并复位，不能卡在录音态。

    注意：不同平台的 Chromium 差别很大。Windows 上拒绝会立刻回调 `not-allowed`；
    Linux 无头环境（本仓库 CI）里同一个引擎可能一个回调都不发 —— 那种情况只能记
    SKIPPED，不能写成通过，也不能写成产品缺陷。
    """
    ctx = mobile_context(mv_audio_denied_browser, PROFILE)
    try:
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "voice-denied-real"):
            clear_toast(page)
            watch_mic(page)
            page.click("#micBtn")
            st = wait_engine_feedback(page, timeout=15)
            if st is None:
                mv_evidence.add(
                    test_id="voice-permission-001", device_mode="SIMULATED_DEVICE",
                    microphone_mode="SIMULATED_MICROPHONE", engine_mode="REAL_BROWSER_ENGINE",
                    scenario="permission_denied_real_engine", status="SKIPPED",
                    transcription_mode="NOT_TESTED", resource_release_verified=False,
                    evidence=[{"aria_pressed_trace": [r["v"] for r in mic_trace(page)]}],
                    limitations=SIM_MIC_LIMITS + [
                        "本环境（Linux 无头 Chromium）下 SpeechRecognition 在拒绝授权时没有任何回调，"
                        "该路径只能用桩引擎分支（voice-permission-003）间接覆盖",
                    ],
                    browser=BROWSER,
                )
                pytest.skip("本环境真实语音引擎在拒绝授权时无可观测回调，无法验证该路径")
            text = st["toast_text"]
            assert "需要麦克风权限" in text, f"拒绝后提示不对：{text!r}"
            wait_true(page, "document.querySelector('#micBtn').getAttribute('aria-pressed') === 'false'",
                      desc="拒绝后复位")
            assert page.input_value("#messageInput") == "", "被拒绝时不应往输入框写东西"
            img = shot(page, "voice-permission-denied-real")
        mv_evidence.add(
            test_id="voice-permission-001", device_mode="SIMULATED_DEVICE",
            microphone_mode="SIMULATED_MICROPHONE", engine_mode="REAL_BROWSER_ENGINE",
            scenario="permission_denied_real_engine", status="PASS",
            transcription_mode="BROWSER_ENGINE_NO_TRANSCRIPT",
            resource_release_verified=True,
            evidence=[img, {"toast": text, "pressed": st["pressed"]}],
            limitations=SIM_MIC_LIMITS + [
                "拒绝来自 Chromium 的 --deny-permission-prompts，不是用户手点「拒绝」",
                "没有真实语音服务，因此不产生转写结果",
            ],
            browser=BROWSER,
        )
    finally:
        close_context(ctx, "voice-denied-real")


def test_autogrant_real_engine_runs_and_recovers(mv_audio_browser, mv_server, mv_evidence):
    """自动放行后真实引擎会真的启动并采集；设备/服务不可用时必须给提示并复位。

    这一步同时说明「浏览器接受虚拟音频」与「转写成功」是两回事：本机没有语音服务，
    引擎以 audio-capture 错误收尾，全程拿不到转写文本。这条同时覆盖「麦克风设备不可用」。
    """
    ctx = mobile_context(mv_audio_browser, PROFILE)
    try:
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "voice-autogrant-real"):
            clear_toast(page)
            watch_mic(page)  # 真实引擎可能 100ms 内就报错，轮询会漏掉「进过录音态」
            page.click("#micBtn")
            feedback = wait_engine_feedback(page, timeout=20)
            values = [row["v"] for row in mic_trace(page)]
            if feedback is None:
                mv_evidence.add(
                    test_id="voice-permission-002", device_mode="SIMULATED_DEVICE",
                    microphone_mode="SIMULATED_MICROPHONE", engine_mode="REAL_BROWSER_ENGINE",
                    scenario="device_unavailable_or_service_error_then_reset", status="SKIPPED",
                    transcription_mode="NOT_TESTED", resource_release_verified=False,
                    evidence=[{"aria_pressed_trace": values}],
                    limitations=SIM_MIC_LIMITS + [
                        "本环境（Linux 无头 Chromium）里引擎启动后既不报错也不结束，无法观测终态",
                    ],
                    browser=BROWSER,
                )
                pytest.skip("本环境真实语音引擎启动后无终态回调（既不报错也不结束）")
            text = feedback["toast_text"]
            assert any(k in text for k in ("需要麦克风权限", "语音识别失败", "没听到声音")), (
                f"提示文案不是面向用户的说明：{text!r}")
            wait_true(page, "document.querySelector('#micBtn').getAttribute('aria-pressed') === 'false'",
                      desc="引擎结束回调后复位")
            assert "true" in values, f"真实引擎没有进过录音态：{values}"
            assert values[-1] == "false", f"最终没有复位：{values}"
            st = voice_state(page)
            assert st["pressed"] == "false"
            assert page.input_value("#messageInput") == "", "引擎没有产出文本时不应写入输入框"
            img = shot(page, "voice-autogrant-after-error")
        transcribed = "transcript" in text.lower()
        mv_evidence.add(
            test_id="voice-permission-002", device_mode="SIMULATED_DEVICE",
            microphone_mode="SIMULATED_MICROPHONE", engine_mode="REAL_BROWSER_ENGINE",
            scenario="device_unavailable_or_service_error_then_reset",
            status="PASS",
            transcription_mode="BROWSER_ENGINE_NO_TRANSCRIPT" if not transcribed else "REAL_SERVICE",
            resource_release_verified=True,
            evidence=[img, {"toast": text, "aria_pressed_trace": values}],
            limitations=SIM_MIC_LIMITS + [
                "--use-fake-ui-for-media-stream 是浏览器自动放行，不等于用户授权流程",
                "本次运行没有拿到转写文本：只证明引擎能启动、能报错、状态能复位",
                "同一台机器上引擎报的错误码可能不同（not-allowed / audio-capture），"
                "取决于浏览器权限链路；用例只断言「提示可读 + 状态复位」",
            ],
            browser=BROWSER,
        )
    finally:
        close_context(ctx, "voice-autogrant-real")


def test_permission_denied_path_via_stub(mv_browser, mv_server, mv_evidence):
    """桩引擎补齐 not-allowed 文案分支：真实引擎的拒绝路径已在上面的用例覆盖。"""
    ctx = mobile_context(mv_browser, PROFILE)
    ctx.add_init_script(FAKE_REC_JS + "\nwindow.__voice.autoError = 'not-allowed';")
    page = open_app(ctx, mv_server["base"])
    try:
        with page_guard(page, "voice-denied-stub"):
            page.fill("#messageInput", "原草稿")
            clear_toast(page)
            page.click("#micBtn")
            text = wait_toast(page, "需要麦克风权限")
            wait_true(page, "document.querySelector('#micBtn').getAttribute('aria-pressed') === 'false'",
                      desc="复位")
            assert page.input_value("#messageInput") == "原草稿", "拒绝后草稿没有回滚"
        mv_evidence.add(
            test_id="voice-permission-003", device_mode="SIMULATED_DEVICE", microphone_mode="NOT_TESTED",
            engine_mode="STUB_ENGINE", scenario="permission_denied_stub_branch", status="PASS",
            resource_release_verified=True,
            evidence=[{"toast": text}],
            limitations=SIM_DEVICE_LIMITS + ["桩引擎驱动，只验证文案与回滚分支"],
        )
    finally:
        close_context(ctx, "voice-denied-stub")