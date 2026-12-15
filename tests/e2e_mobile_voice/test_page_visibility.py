"""页面可见性：切后台、切回、页面卸载时语音必须停掉并复位（UI-04-05 的修复点）。"""
from __future__ import annotations

from e2e_mobile_voice._support import (
    DEVICE_PROFILES, FAKE_REC_JS, SIM_DEVICE_LIMITS, close_context, mobile_context,
    open_app, page_guard, shot, voice_state, wait_true,
)

PROFILE = DEVICE_PROFILES[1]
LIMIT = SIM_DEVICE_LIMITS + [
    "识别引擎为注入桩，不是真实语音服务",
    "visibilityState 由脚本改写，不是真的切到另一个标签页；真实切换另由 reload 用例覆盖",
]

HIDE_JS = """
(() => {
  Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true });
  Object.defineProperty(document, 'hidden', { value: true, configurable: true });
  document.dispatchEvent(new Event('visibilitychange'));
  return true;
})()
"""

SHOW_JS = """
(() => {
  Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true });
  Object.defineProperty(document, 'hidden', { value: false, configurable: true });
  document.dispatchEvent(new Event('visibilitychange'));
  return true;
})()
"""


def _start(page):
    page.click("#micBtn")
    wait_true(page, "document.querySelector('#micBtn').getAttribute('aria-pressed') === 'true'",
              desc="进入录音态")


def test_hidden_stops_recording(mv_browser, mv_server, mv_evidence):
    ctx = mobile_context(mv_browser, PROFILE)
    ctx.add_init_script(FAKE_REC_JS)
    page = open_app(ctx, mv_server["base"])
    try:
        with page_guard(page, "visibility-hidden"):
            page.fill("#messageInput", "可见性测试草稿")
            _start(page)
            before = voice_state(page)
            page.evaluate(HIDE_JS)
            wait_true(page, "window.__voice.stop >= 1", desc="隐藏后调用 stop")
            wait_true(page, "document.querySelector('#micBtn').getAttribute('aria-pressed') === 'false'",
                      desc="隐藏后按钮复位")
            after = voice_state(page)
            assert after["stop_calls"] == 1, f"stop 调用次数不对：{after['stop_calls']}"
            assert after["live_instances"] == 0, "隐藏后仍有实例在监听"
            drafts = page.evaluate("(() => { const o = {}; for (const k of Object.keys(localStorage)) "
                                   "if (k.startsWith('wb.draft.')) o[k] = localStorage.getItem(k); "
                                   "return o; })()")
            assert any(v == "可见性测试草稿" for v in drafts.values()), f"隐藏时草稿没保存：{drafts}"
            img = shot(page, "voice-after-hidden")

            page.evaluate(SHOW_JS)
            page.wait_for_timeout(400)
            back = voice_state(page)
            assert back["pressed"] == "false", "切回可见后不应自动重新开始录音"
            assert back["made"] == before["made"], "切回可见后不应新建识别实例"
        mv_evidence.add(
            test_id="visibility-001", device_mode="SIMULATED_DEVICE", microphone_mode="NOT_TESTED",
            engine_mode="STUB_ENGINE", scenario="page_hidden_stops_recording", status="PASS",
            resource_release_verified=True,
            evidence=[img, {"stop_calls": after["stop_calls"], "made": back["made"]}],
            limitations=LIMIT,
        )
    finally:
        close_context(ctx, "visibility-hidden")


def test_hidden_twice_is_idempotent(mv_browser, mv_server, mv_evidence):
    ctx = mobile_context(mv_browser, PROFILE)
    ctx.add_init_script(FAKE_REC_JS)
    page = open_app(ctx, mv_server["base"])
    try:
        with page_guard(page, "visibility-idempotent"):
            _start(page)
            page.evaluate(HIDE_JS)
            wait_true(page, "window.__voice.stop >= 1", desc="第一次隐藏调用 stop")
            page.evaluate(HIDE_JS)
            page.wait_for_timeout(300)
            st = voice_state(page)
            assert st["stop_calls"] == 1, f"重复隐藏又调了一次 stop：{st['stop_calls']}"
        mv_evidence.add(
            test_id="visibility-002", device_mode="SIMULATED_DEVICE", microphone_mode="NOT_TESTED",
            engine_mode="STUB_ENGINE", scenario="hidden_twice_idempotent", status="PASS",
            resource_release_verified=True,
            evidence=[{"stop_calls": st["stop_calls"]}], limitations=LIMIT,
        )
    finally:
        close_context(ctx, "visibility-idempotent")


def test_pagehide_stops_recording(mv_browser, mv_server, mv_evidence):
    ctx = mobile_context(mv_browser, PROFILE)
    ctx.add_init_script(FAKE_REC_JS)
    page = open_app(ctx, mv_server["base"])
    try:
        with page_guard(page, "pagehide"):
            _start(page)
            page.evaluate("window.dispatchEvent(new Event('pagehide'))")
            wait_true(page, "window.__voice.stop >= 1", desc="pagehide 调用 stop")
            st = voice_state(page)
            assert st["pressed"] == "false"
            assert st["live_instances"] == 0
        mv_evidence.add(
            test_id="visibility-003", device_mode="SIMULATED_DEVICE", microphone_mode="NOT_TESTED",
            engine_mode="STUB_ENGINE", scenario="pagehide_stops_recording", status="PASS",
            resource_release_verified=True,
            evidence=[{"stop_calls": st["stop_calls"]}], limitations=LIMIT,
        )
    finally:
        close_context(ctx, "pagehide")


def test_real_navigation_stops_recording(mv_browser, mv_server, mv_evidence):
    """真实卸载路径：录音中直接重新加载页面，回来必须是空闲态、旧实例不复用。"""
    ctx = mobile_context(mv_browser, PROFILE)
    ctx.add_init_script(FAKE_REC_JS)
    page = open_app(ctx, mv_server["base"])
    try:
        with page_guard(page, "navigation-stop"):
            _start(page)
            assert voice_state(page)["pressed"] == "true"
            page.reload(wait_until="domcontentloaded")
            page.wait_for_selector("#appView", state="visible", timeout=30000)
            page.wait_for_timeout(800)
            st = voice_state(page)
            assert st["pressed"] == "false", "刷新后按钮仍是录音态"
            assert st["made"] == 0, f"刷新后沿用了旧实例计数：{st['made']}"
            assert st["live_instances"] == 0
        mv_evidence.add(
            test_id="visibility-004", device_mode="SIMULATED_DEVICE", microphone_mode="NOT_TESTED",
            engine_mode="STUB_ENGINE", scenario="real_navigation_unload_resets", status="PASS",
            resource_release_verified=True,
            evidence=[{"after_reload": st}], limitations=LIMIT,
        )
    finally:
        close_context(ctx, "navigation-stop")