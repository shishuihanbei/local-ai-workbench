"""语音状态机验收（STUB_ENGINE）。

为什么用桩引擎：本项目的语音走 Web Speech API，识别结果由浏览器/云端服务产生，
CI 里既没有语音服务也没有真实麦克风。桩引擎只替换 `SpeechRecognition` 构造函数，
状态机、DOM 状态、草稿落盘、toast 文案全部走真实产品代码。

因此这些用例的 microphone_mode 记 NOT_TESTED（没碰任何麦克风），
transcription_mode 记 NOT_TESTED（没有真实转写服务参与）。
"""
from __future__ import annotations

import pytest

from e2e_mobile_voice._support import (
    DEVICE_PROFILES, FAKE_REC_JS, NO_SR_JS, SIM_DEVICE_LIMITS, clear_toast,
    close_context, mobile_context, open_app, page_guard, shot, voice_state,
    wait_toast, wait_true,
)

PROFILE = DEVICE_PROFILES[1]
LIMIT = SIM_DEVICE_LIMITS + [
    "识别引擎为注入桩（替换 SpeechRecognition 构造函数），不是真实语音服务",
    "只验证前端状态机与文案，不证明真实转写准确率",
]


def _open(browser, server, extra_init: str | None = None):
    ctx = mobile_context(browser, PROFILE)
    if extra_init:
        ctx.add_init_script(extra_init)
    page = open_app(ctx, server["base"])
    return ctx, page


def _start_voice(page) -> None:
    page.click("#micBtn")
    wait_true(page, "document.querySelector('#micBtn').getAttribute('aria-pressed') === 'true'",
              desc="按钮进入录音态")


def test_toggle_enters_and_leaves_listening(mv_browser, mv_server, mv_evidence):
    ctx, page = _open(mv_browser, mv_server, FAKE_REC_JS)
    try:
        with page_guard(page, "voice-toggle"):
            before = voice_state(page)
            assert before["pressed"] == "false" and before["made"] == 0, "初始状态不是空闲"

            _start_voice(page)
            st = voice_state(page)
            assert st["listening_class"] is True, "按钮没有 listening 类"
            assert "正在听" in (st["title"] or ""), f"按钮标题没切换：{st['title']}"
            assert st["made"] == 1 and st["start_calls"] == 1
            img = shot(page, "voice-listening")

            page.click("#micBtn")
            wait_true(page, "document.querySelector('#micBtn').getAttribute('aria-pressed') === 'false'",
                      desc="再点一次回到空闲")
            st = voice_state(page)
            assert st["stop_calls"] == 1, f"停止调用次数不对：{st['stop_calls']}"
            assert st["live_instances"] == 0, "还有识别实例处于监听态"
        mv_evidence.add(
            test_id="voice-state-001", device_mode="SIMULATED_DEVICE", microphone_mode="NOT_TESTED",
            engine_mode="STUB_ENGINE", scenario="idle_to_listening_to_idle", status="PASS",
            resource_release_verified=True,
            evidence=[img, {"made": st["made"], "start": st["start_calls"], "stop": st["stop_calls"]}],
            limitations=LIMIT,
        )
    finally:
        close_context(ctx, "voice-toggle")


def test_final_transcript_lands_in_input_and_draft(mv_browser, mv_server, mv_evidence):
    ctx, page = _open(mv_browser, mv_server, FAKE_REC_JS)
    try:
        with page_guard(page, "voice-transcript"):
            page.fill("#messageInput", "开头")
            _start_voice(page)
            page.evaluate("window.__voiceLast().fireResult('你好世界', true)")
            page.evaluate("window.__voiceLast().fireEnd()")
            wait_true(page, "document.querySelector('#messageInput').value.includes('你好世界')",
                      desc="最终结果写进输入框")
            page.wait_for_timeout(500)  # 等 onend 里的 saveComposerDraft
            st = voice_state(page)
            assert st["input"].startswith("开头 "), f"原有草稿被覆盖：{st['input']!r}"
            assert st["pressed"] == "false"
            drafts = page.evaluate("(() => { const o = {}; for (const k of Object.keys(localStorage)) "
                                   "if (k.startsWith('wb.draft.')) o[k] = localStorage.getItem(k); "
                                   "return o; })()")
            assert any("你好世界" in v for v in drafts.values()), f"没有落草稿：{drafts}"
            img = shot(page, "voice-transcript-filled")
        mv_evidence.add(
            test_id="voice-state-002", device_mode="SIMULATED_DEVICE", microphone_mode="NOT_TESTED",
            engine_mode="STUB_ENGINE", scenario="final_result_and_draft", status="PASS",
            resource_release_verified=True,
            evidence=[img, {"input": st["input"], "drafts": list(drafts.keys())}],
            limitations=LIMIT,
        )
    finally:
        close_context(ctx, "voice-transcript")


def test_interim_then_final(mv_browser, mv_server, mv_evidence):
    ctx, page = _open(mv_browser, mv_server, FAKE_REC_JS)
    try:
        with page_guard(page, "voice-interim"):
            _start_voice(page)
            page.evaluate("window.__voiceLast().fireResult('你好', false)")
            page.wait_for_timeout(120)
            interim = page.input_value("#messageInput")
            assert "你好" in interim, f"临时结果没有实时上屏：{interim!r}"
            # 最终结果按 Web Speech API 的语义是「整段话」，会覆盖临时结果
            page.evaluate("window.__voiceLast().fireResult('你好，世界', true)")
            page.evaluate("window.__voiceLast().fireEnd()")
            wait_true(page, "document.querySelector('#messageInput').value.includes('世界')",
                      desc="最终结果补齐")
            final = page.input_value("#messageInput")
            assert "你好" in final and "世界" in final, final
        mv_evidence.add(
            test_id="voice-state-003", device_mode="SIMULATED_DEVICE", microphone_mode="NOT_TESTED",
            engine_mode="STUB_ENGINE", scenario="interim_then_final", status="PASS",
            evidence=[{"interim": interim, "final": final}], limitations=LIMIT,
        )
    finally:
        close_context(ctx, "voice-interim")


def test_empty_result_rolls_back(mv_browser, mv_server, mv_evidence):
    ctx, page = _open(mv_browser, mv_server, FAKE_REC_JS)
    try:
        with page_guard(page, "voice-empty"):
            page.fill("#messageInput", "已有草稿")
            _start_voice(page)
            page.evaluate("window.__voiceLast().fireEnd()")
            wait_true(page, "document.querySelector('#micBtn').getAttribute('aria-pressed') === 'false'",
                      desc="无结果结束后复位")
            assert page.input_value("#messageInput") == "已有草稿", "没听到内容时没有回滚原草稿"
        mv_evidence.add(
            test_id="voice-state-004", device_mode="SIMULATED_DEVICE", microphone_mode="NOT_TESTED",
            engine_mode="STUB_ENGINE", scenario="empty_result_rollback", status="PASS",
            evidence=[{"input": page.input_value("#messageInput")}], limitations=LIMIT,
        )
    finally:
        close_context(ctx, "voice-empty")


def test_unsupported_browser_toast(mv_browser, mv_server, mv_evidence):
    ctx, page = _open(mv_browser, mv_server, NO_SR_JS)
    try:
        with page_guard(page, "voice-unsupported"):
            assert page.evaluate("!!(window.SpeechRecognition || window.webkitSpeechRecognition)") is False
            clear_toast(page)
            page.click("#micBtn")
            text = wait_toast(page, "不支持语音输入")
            assert page.evaluate("!!window.__voice") is False, "不支持的浏览器不应创建识别实例"
        mv_evidence.add(
            test_id="voice-state-005", device_mode="SIMULATED_DEVICE", microphone_mode="NOT_TESTED",
            engine_mode="NONE", scenario="speech_api_unsupported", status="PASS",
            evidence=[{"toast": text}], limitations=LIMIT,
        )
    finally:
        close_context(ctx, "voice-unsupported")


def test_start_failure_resets_button(mv_browser, mv_server, mv_evidence):
    ctx = mobile_context(mv_browser, PROFILE)
    ctx.add_init_script(FAKE_REC_JS + "\nwindow.__voice.startThrows = true;")
    page = open_app(ctx, mv_server["base"])
    try:
        with page_guard(page, "voice-start-fail"):
            clear_toast(page)
            page.click("#micBtn")
            text = wait_toast(page, "语音输入启动失败")
            st = voice_state(page)
            assert st["pressed"] == "false", "启动失败后按钮卡在录音态"
            assert st["live_instances"] == 0
        mv_evidence.add(
            test_id="voice-state-006", device_mode="SIMULATED_DEVICE", microphone_mode="NOT_TESTED",
            engine_mode="STUB_ENGINE", scenario="start_throws_reset", status="PASS",
            resource_release_verified=True,
            evidence=[{"toast": text, "pressed": st["pressed"]}], limitations=LIMIT,
        )
    finally:
        close_context(ctx, "voice-start-fail")


@pytest.mark.parametrize(
    ("code", "needle"),
    [("not-allowed", "需要麦克风权限"),
     ("service-not-allowed", "需要麦克风权限"),
     ("no-speech", "没听到声音"),
     ("network", "语音识别失败")],
    ids=["not-allowed", "service-not-allowed", "no-speech", "network"],
)
def test_error_code_mapping(mv_browser, mv_server, mv_evidence, code, needle):
    ctx, page = _open(mv_browser, mv_server, FAKE_REC_JS)
    try:
        with page_guard(page, f"voice-error-{code}"):
            page.fill("#messageInput", "错误前的草稿")
            clear_toast(page)
            _start_voice(page)
            page.evaluate(f"window.__voiceLast().fireError({code!r})")
            text = wait_toast(page, needle)
            wait_true(page, "document.querySelector('#micBtn').getAttribute('aria-pressed') === 'false'",
                      desc="报错后复位")
            st = voice_state(page)
            assert st["input"] == "错误前的草稿", f"报错后输入没有回滚：{st['input']!r}"
            assert st["stop_calls"] == 0, "报错路径不应再额外调 stop（onend 已负责收尾）"
        mv_evidence.add(
            test_id=f"voice-state-error-{code}", device_mode="SIMULATED_DEVICE",
            microphone_mode="NOT_TESTED", engine_mode="STUB_ENGINE",
            scenario=f"error_mapping_{code}", status="PASS", resource_release_verified=True,
            evidence=[{"toast": text, "input": st["input"]}], limitations=LIMIT,
        )
    finally:
        close_context(ctx, f"voice-error-{code}")


def test_no_transcribing_state_exposed(mv_browser, mv_server, mv_evidence):
    """代码事实（UI-04-09 更新）：语音状态由 #micBtn 的 data-voice-state 显式暴露：
    idle / listening（Web Speech 识别中）/ recording / transcribing（服务端转写分支）。

    Web Speech 主路径录音中只有 aria-pressed=true + data-voice-state="listening"；
    页面上不出现「转写中」字样（服务端转写分支使用 toast「正在转写…」并置 transcribing）。
    """
    ctx, page = _open(mv_browser, mv_server, FAKE_REC_JS)
    try:
        with page_guard(page, "voice-no-transcribing"):
            _start_voice(page)
            probes = page.evaluate("""(() => {
                const btn = document.querySelector('#micBtn');
                return {
                  aria: btn.getAttribute('aria-pressed'),
                  cls: btn.className,
                  dataAttrs: Array.from(btn.attributes).map(a => a.name).filter(n => n.startsWith('data-')),
                  voiceState: btn.dataset.voiceState || '',
                  text: document.body.innerText.includes('转写中'),
                };
            })()""")
            assert probes["aria"] == "true"
            assert probes["dataAttrs"] == ["data-voice-state"], f"意外出现了 data-* 状态属性：{probes['dataAttrs']}"
            assert probes["voiceState"] == "listening", probes
            assert probes["text"] is False, "Web Speech 路径页面不应出现「转写中」状态"
        mv_evidence.add(
            test_id="voice-state-007", device_mode="SIMULATED_DEVICE", microphone_mode="NOT_TESTED",
            engine_mode="STUB_ENGINE", scenario="voice_state_attribute_explicit", status="PASS",
            evidence=[probes],
            limitations=LIMIT + ["UI-04-09 起 #micBtn 显式暴露 data-voice-state：idle / listening / "
                                 "recording / transcribing；Web Speech 路径只有 listening"],
        )
    finally:
        close_context(ctx, "voice-no-transcribing")