"""模拟设备矩阵：布局、Composer、软键盘、横屏、刷新恢复。

证据分类恒为 SIMULATED_DEVICE —— 这些结论不能当作 iOS Safari / Android Chrome 真机通过。
"""
from __future__ import annotations

import pytest

from e2e_mobile_voice._support import (
    DEVICE_PROFILES, SIM_DEVICE_LIMITS, close_context, disable_agent, layout,
    mobile_context, open_app, page_guard, shot, wait_true,
)

BROWSER = "Chromium（Playwright 模拟移动设备）"


def _assert_layout_sane(m: dict, profile: dict) -> None:
    vw, vh = m["viewport"]["width"], m["viewport"]["height"]
    assert m["scroll"]["doc_width"] <= vw + 1, f"出现横向溢出：doc_width={m['scroll']['doc_width']} vw={vw}"
    assert m["scroll"]["body_width"] <= vw + 1, f"body 横向溢出：{m['scroll']['body_width']}"
    assert m["scroll"]["doc_height"] <= vh + 2, f"页面整体出现纵向滚动：doc_height={m['scroll']['doc_height']} vh={vh}"
    assert m["scroll"]["scroll_x"] == 0, f"页面被横向滚动了：{m['scroll']['scroll_x']}"

    composer = m["composer"]
    assert composer, "Composer 不存在"
    assert composer["top"] >= -1, f"Composer 顶部跑到视口外：{composer['top']}"
    assert composer["bottom"] <= vh + 1, f"Composer 被视口裁掉：bottom={composer['bottom']} vh={vh}"
    assert composer["width"] >= vw * 0.8, f"Composer 宽度异常：{composer['width']} / {vw}"

    # #messages 在 #chatScroll 这个滚动容器里，内容比容器高时它的 rect 会落到容器外（正常滚动），
    # 所以这里要断言的是「滚动视口没被 Composer 压住」，不是消息块本身的 rect。
    chat_scroll = m["chat_scroll"]
    assert chat_scroll, "找不到 #chatScroll 滚动容器"
    assert chat_scroll["rect"]["bottom"] <= composer["top"] + 1, (
        f"滚动视口被 Composer 压住：chatScroll.bottom={chat_scroll['rect']['bottom']} "
        f"composer.top={composer['top']}")
    assert chat_scroll["client_height"] >= 100, f"滚动视口过窄：{chat_scroll['client_height']}px"

    for name in ("mic", "send"):
        box = m[name]
        assert box, f"{name} 按钮不存在"
        assert box["width"] >= 24 and box["height"] >= 24, f"{name} 点击区过小：{box}"
        assert box["top"] >= 0 and box["bottom"] <= vh + 1, f"{name} 按钮在视口外：{box}"


@pytest.mark.parametrize("profile", DEVICE_PROFILES, ids=[p["id"] for p in DEVICE_PROFILES])
def test_mobile_layout_matrix(mv_browser, mv_server, mv_evidence, profile):
    ctx = mobile_context(mv_browser, profile)
    try:
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, f"layout-{profile['id']}"):
            m = layout(page)
            _assert_layout_sane(m, profile)
            img = shot(page, f"mobile-{profile['id']}-layout")
            assert page.errors == [], f"页面有 console 报错：{page.errors}"
        mv_evidence.add(
            test_id=f"mobile-device-{profile['id']}-layout",
            device_mode="SIMULATED_DEVICE",
            microphone_mode="NOT_TESTED",
            scenario="page_init_layout",
            status="PASS",
            evidence=[img, {"viewport": m["viewport"], "composer": m["composer"],
                            "chat_scroll_client_height": m["chat_scroll"]["client_height"],
                            "composer_share_of_viewport":
                                round(m["composer"]["height"] / m["viewport"]["height"], 3),
                            "doc_scroll": m["scroll"],
                            "composer_wrap_padding_bottom": m["composer_wrap_padding_bottom"]}],
            limitations=SIM_DEVICE_LIMITS + ["只验证布局不被裁切/不溢出，不代表真机视觉完全一致"],
            profile=profile["id"],
            browser=BROWSER,
        )
    finally:
        close_context(ctx, f"layout-{profile['id']}")


def test_soft_keyboard_viewport_shrink(mv_browser, mv_server, mv_evidence):
    """软键盘近似：把视口高度压到 58%，Composer 必须仍在视口内且不重叠。

    桌面 Chromium 的视口压缩 ≠ iOS/Android 真实软键盘（后者还会改 visualViewport、
    可能触发页面缩放），这条限制写进证据与报告。
    """
    profile = DEVICE_PROFILES[1]  # 390x844
    ctx = mobile_context(mv_browser, profile)
    try:
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "soft-keyboard"):
            page.click("#messageInput")
            page.fill("#messageInput", "键盘弹出前的输入")
            before = layout(page)
            assert before["input"]["focused"] is True, "点击后输入框没有聚焦"

            page.set_viewport_size({"width": profile["width"],
                                    "height": int(profile["height"] * 0.58)})
            page.wait_for_timeout(250)
            after = layout(page)
            vh = after["viewport"]["height"]
            assert after["composer"]["bottom"] <= vh + 1, f"键盘弹出后 Composer 被遮挡：{after['composer']}"
            assert after["chat_scroll"]["rect"]["bottom"] <= after["composer"]["top"] + 1, (
                "键盘态滚动视口与 Composer 重叠")
            assert after["chat_scroll"]["client_height"] < before["chat_scroll"]["client_height"], (
                "视口变矮后滚动视口没有跟着收缩")
            assert after["scroll"]["doc_width"] <= after["viewport"]["width"] + 1, "键盘态出现横向溢出"
            assert after["scroll"]["doc_height"] <= vh + 2, "键盘态整页出现纵向滚动（双重滚动）"
            assert after["input"]["value_len"] == len("键盘弹出前的输入"), "键盘态输入内容丢失"
            img = shot(page, "mobile-soft-keyboard-shrunk")

            page.set_viewport_size({"width": profile["width"], "height": profile["height"]})
            page.wait_for_timeout(250)
            restored = layout(page)
            assert restored["composer"]["bottom"] <= restored["viewport"]["height"] + 1
            # 聚焦态下 Composer 会比初始略高（聚焦样式/提示行），所以按「基本恢复」判定：
            # 滚动视口必须明显回到键盘前的量级，而不是卡在压缩后的高度。
            assert restored["chat_scroll"]["client_height"] >= before["chat_scroll"]["client_height"] * 0.9, (
                f"键盘收起后滚动视口没恢复：{restored['chat_scroll']['client_height']} vs "
                f"{before['chat_scroll']['client_height']}")
            assert restored["chat_scroll"]["client_height"] > after["chat_scroll"]["client_height"] + 50, (
                "键盘收起后滚动视口仍停在压缩态")
            assert restored["viewport"]["height"] == profile["height"]
            shot(page, "mobile-soft-keyboard-restored")
        mv_evidence.add(
            test_id="mobile-device-soft-keyboard-001",
            device_mode="SIMULATED_DEVICE",
            microphone_mode="NOT_TESTED",
            scenario="soft_keyboard_viewport_shrink",
            status="PASS",
            evidence=[img, {"before": before["viewport"], "after": after["viewport"],
                            "chat_scroll_before": before["chat_scroll"]["client_height"],
                            "chat_scroll_after": after["chat_scroll"]["client_height"]}],
            limitations=SIM_DEVICE_LIMITS + [
                "桌面 Chromium 的视口压缩不是真实软键盘：不覆盖 visualViewport 缩放、"
                "不覆盖 iOS 键盘工具栏高度差异",
            ],
            browser=BROWSER,
        )
    finally:
        close_context(ctx, "soft-keyboard")


def test_composer_long_text_and_send_flow(mv_browser, mv_server, mv_evidence):
    """长文本 / 多行 / 空输入 / 生成中继续输入 / 停止按钮。"""
    profile = DEVICE_PROFILES[1]
    ctx = mobile_context(mv_browser, profile)
    try:
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "composer-flow"):
            # 空输入时发送按钮本身是禁用的：既不该能点，也不该偷偷发请求
            assert page.is_enabled("#sendBtn") is False, "空输入时发送按钮没有禁用"
            empty_calls = {"n": 0}
            page.on("request", lambda r: empty_calls.__setitem__(
                "n", empty_calls["n"] + 1)
                if r.method == "POST" and r.url.endswith("/api/chat/stream") else None)
            page.evaluate("document.querySelector('#sendBtn').click()")
            page.wait_for_timeout(600)
            assert empty_calls["n"] == 0, "空输入点击发送仍然发了请求"

            long_text = "多行长文本验收。\n" + ("这是一段需要换行显示的长文本，" * 12)
            page.click("#messageInput")
            page.fill("#messageInput", long_text)
            page.wait_for_timeout(200)
            m = layout(page)
            vh = m["viewport"]["height"]
            assert m["composer"]["bottom"] <= vh + 1, "长文本撑高后 Composer 溢出视口"
            assert m["scroll"]["doc_width"] <= m["viewport"]["width"] + 1, "长文本导致横向溢出"
            assert m["input"]["scroll_height"] >= m["input"]["client_height"], "输入框没有随内容增高"
            shot(page, "mobile-composer-long-text")

            page.fill("#messageInput", "慢速 移动端生成中继续输入")
            page.click("#sendBtn")
            page.wait_for_selector("#stopBtn", state="visible", timeout=20000)
            page.fill("#messageInput", "生成过程中继续输入的内容")
            during = layout(page)
            assert during["stop_visible"] is True, "生成中停止按钮没显示"
            assert during["composer"]["bottom"] <= during["viewport"]["height"] + 1
            assert page.input_value("#messageInput") == "生成过程中继续输入的内容"

            page.click("#stopBtn")
            page.wait_for_selector("#stopBtn", state="hidden", timeout=20000)
            wait_true(page, "document.querySelector('#sendBtn').disabled === false",
                      timeout=10, desc="停止后发送按钮恢复可用")
            page.wait_for_timeout(200)
            assert page.input_value("#messageInput") == "生成过程中继续输入的内容", "停止后草稿被清掉"
            shot(page, "mobile-composer-after-stop")
            assert page.errors == [], f"Composer 流程有 console 报错：{page.errors}"
        mv_evidence.add(
            test_id="mobile-device-composer-001",
            device_mode="SIMULATED_DEVICE",
            microphone_mode="NOT_TESTED",
            scenario="composer_long_text_send_stop",
            status="PASS",
            evidence=[{"empty_send_requests": empty_calls["n"]},
                      {"composer_after_long_text": m["composer"]},
                      {"composer_during_generation": during["composer"]}],
            limitations=SIM_DEVICE_LIMITS,
            browser=BROWSER,
        )
    finally:
        close_context(ctx, "composer-flow")


def test_refresh_restores_conversation(mv_browser, mv_server, mv_evidence):
    """刷新后状态合理：消息还在、草稿区清空、布局不坏。"""
    profile = DEVICE_PROFILES[2]
    ctx = mobile_context(mv_browser, profile)
    try:
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "refresh"):
            disable_agent(page)
            page.fill("#messageInput", "移动端刷新恢复")
            page.click("#sendBtn")
            wait_true(page, "(() => { const el = document.querySelector('#messages'); "
                            "return !!(el && el.innerText && el.innerText.includes('移动端')); })()",
                      timeout=30, desc="回复流式到达")
            page.wait_for_timeout(800)
            url = page.url
            page.reload(wait_until="domcontentloaded")
            page.wait_for_selector("#appView", state="visible", timeout=30000)
            page.wait_for_timeout(1200)
            body = page.inner_text("#messages")
            assert "移动端刷新恢复" in body, f"刷新后会话内容丢失：{body[:200]}"
            assert page.input_value("#messageInput") == "", "刷新后输入框残留内容"
            m = layout(page)
            assert m["scroll"]["doc_width"] <= m["viewport"]["width"] + 1
            assert m["composer"]["bottom"] <= m["viewport"]["height"] + 1
            img = shot(page, "mobile-refresh-restored")
        mv_evidence.add(
            test_id="mobile-device-refresh-001",
            device_mode="SIMULATED_DEVICE",
            microphone_mode="NOT_TESTED",
            scenario="page_refresh_state",
            status="PASS",
            evidence=[img, {"url": url}],
            limitations=SIM_DEVICE_LIMITS,
            browser=BROWSER,
        )
    finally:
        close_context(ctx, "refresh")


def test_safe_area_inset_equivalent(mv_browser, mv_server, mv_evidence):
    """safe-area：Chromium 没有刘海，env() 恒为 0，因此用等效注入验证布局能给底部让位。

    注入的是「如果 inset-bottom=34px，Composer 会怎样」，属于模拟，不是真机刘海验证。
    """
    profile = DEVICE_PROFILES[2]  # 393x852，iPhone 风格
    ctx = mobile_context(mv_browser, profile)
    try:
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "safe-area"):
            base_m = layout(page)
            page.add_style_tag(content=".composer-wrap{padding-bottom:34px !important;}")
            page.wait_for_timeout(200)
            inset_m = layout(page)
            lift = base_m["composer"]["bottom"] - inset_m["composer"]["bottom"]
            assert 20 <= lift <= 40, f"注入 34px 底部安全区后 Composer 只上移了 {lift}px"
            assert inset_m["composer"]["bottom"] <= inset_m["viewport"]["height"] + 1
            assert inset_m["composer"]["height"] == base_m["composer"]["height"], "安全区把 Composer 压扁了"
            shot(page, "mobile-safe-area-injected")
        mv_evidence.add(
            test_id="mobile-device-safe-area-001",
            device_mode="SIMULATED_DEVICE",
            microphone_mode="NOT_TESTED",
            scenario="safe_area_inset_equivalent",
            status="PASS",
            evidence=[{"composer_before": base_m["composer"], "composer_after": inset_m["composer"],
                       "lift_px": lift,
                       "note": "Chromium 无刘海，env(safe-area-inset-bottom) 恒为 0"}],
            limitations=SIM_DEVICE_LIMITS + ["安全区用等效 padding 注入，不是真实刘海/手势条测量"],
            browser=BROWSER,
        )
    finally:
        close_context(ctx, "safe-area")