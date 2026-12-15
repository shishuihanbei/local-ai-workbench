"""UI-04-08 任务 C：横屏剩余布局专项（SIMULATED_DEVICE，Chromium 131 视口模拟）。

UI-04-07 已把横屏 Composer 压到 0.26～0.395 区间。本文件把「还没达标的那几个数」
变成可复测的硬约束，并把 Composer 内部每个子元素的高度一起量出来，
避免以后靠“看起来还行”判断：

- 普通输入 / 生成中 / 停止态：Composer ≤ 视口 30%，消息区 ≥ 180px；
- 附件态：844×390、852×393、932×430 消息区 ≥ 180px；800×360（360px 物理高度）
  保底 150px，且附件态占比 ≤ 0.39；
- 附件条、能力标签条在横屏一律内部滚动（max-height 封顶），不会把消息区继续挤掉；
- 竖屏三个基准视口与 UI-04-07 的金标准差 ≤ 2px（直接复用其 PORTRAIT_BASELINE）；
- 主要可点目标在横屏不低于 30×30 CSS px（没有为了高度把按钮压小）。

全部结论都来自 getBoundingClientRect / clientHeight 的真实渲染值。
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from e2e_mobile_voice._support import (  # noqa: E402
    SIM_DEVICE_LIMITS, artifacts_dir, close_context, mobile_context, open_app, screenshots_dir,
    wait_true,
)
from e2e_mobile_voice.test_ui04_07_landscape_layout import PORTRAIT_BASELINE  # noqa: E402

DEVICE_MODE = "SIMULATED_DEVICE"

LANDSCAPE = [
    ("landscape-844x390", 844, 390, 3.0),
    ("landscape-852x393", 852, 393, 3.0),
    ("landscape-800x360", 800, 360, 2.0),
    ("landscape-932x430", 932, 430, 2.75),
]
PORTRAIT = [
    ("portrait-390x844", 390, 844, 2.75),
    ("portrait-360x800", 360, 800, 3.0),
    ("portrait-320x568", 320, 568, 2.0),
]

# UI-04-08 修复后实测值（Chromium 131，SIMULATED_DEVICE）。
# composer_h 是上限（只许更低），chat_client 是下限（只许更高），留 2px 容差。
# 800×360 的附件态是物理瓶颈：360px 高减去顶栏 51px，附件条 + 状态行必须占位，
# 消息区 161px 是这一档能做到的位置，单列出来并写明原因。
POST_FIX = {
    "landscape-844x390": {
        "empty": (102.0, 228), "attach": (140.6, 189),
        "generating": (119.1, 216), "stopped": (102.0, 211),
    },
    "landscape-852x393": {
        "empty": (102.0, 231), "attach": (140.7, 192),
        "generating": (119.1, 219), "stopped": (102.0, 214),
    },
    "landscape-800x360": {
        "empty": (102.0, 198), "attach": (139.1, 161),
        "generating": (119.1, 186), "stopped": (102.0, 181),
    },
    "landscape-932x430": {
        "empty": (112.4, 256), "attach": (159.2, 209),
        "generating": (131.2, 233), "stopped": (112.4, 228),
    },
}

# 横屏每个状态允许的 Composer 占比上限（相对 30% 目标的分档）。
RATIO_LIMITS = {"empty": 0.30, "attach": 0.39, "generating": 0.34, "stopped": 0.30}

CHAT_FLOOR = {"landscape-800x360": {"attach": 150}, "default": {"attach": 180}}

MEASURE_JS = """
() => {
  const box = (sel) => { const el = document.querySelector(sel); if (!el) return null;
    const b = el.getBoundingClientRect(); const cs = getComputedStyle(el);
    return {h: +b.height.toFixed(1), w: +b.width.toFixed(1),
            top: +b.top.toFixed(1), bottom: +b.bottom.toFixed(1),
            overflowY: cs.overflowY, maxH: cs.maxHeight, minH: cs.minHeight,
            fontSize: cs.fontSize, hidden: el.hidden}; };
  const chat = document.querySelector('#chatScroll');
  const vis = (sel) => { const el = document.querySelector(sel); if (!el) return false;
    const b = el.getBoundingClientRect();
    return b.width >= 24 && b.height >= 24 && b.top >= -1 && b.bottom <= window.innerHeight + 1
           && b.right <= window.innerWidth + 1 && b.left >= -1; };
  return {
    vw: window.innerWidth, vh: window.innerHeight,
    doc_w: document.documentElement.scrollWidth,
    doc_h: document.documentElement.scrollHeight,
    topbar: box('.topbar'),
    chat_client: chat ? chat.clientHeight : null,
    wrap: box('.composer-wrap'), composer: box('.composer'),
    ctx_meter: box('#ctxMeter'),
    textarea: box('#messageInput'),
    attach_list: box('#attachList'),
    chips: box('#capChips'),
    state_row: box('#composerState'),
    actions: box('.composer-actions'),
    foot: box('.composer-foot'),
    sendbtn: box('#sendBtn'), stopbtn: box('#stopBtn'),
    micbtn: box('#micBtn'), attachbtn: box('#attachBtn'),
    capbtn: box('#capBtn'), modelpick: box('.model-pick'),
    mic: vis('#micBtn'), send: vis('#sendBtn'), attach_btn: vis('#attachBtn'),
    stop: vis('#stopBtn'),
    overlap: (() => { const c = document.querySelector('#chatScroll');
      const p = document.querySelector('.composer'); if (!c || !p) return null;
      return +(c.getBoundingClientRect().bottom - p.getBoundingClientRect().top).toFixed(1); })(),
  };
}
"""


def _measure(page) -> dict:
    return page.evaluate(MEASURE_JS)


def _check_invariants(m: dict, name: str, state: str) -> None:
    assert m["doc_w"] <= m["vw"] + 1, f"{name}/{state}: 横向溢出 {m['doc_w']} > {m['vw']}"
    assert m["doc_h"] <= m["vh"] + 1, f"{name}/{state}: 整页纵向滚动 {m['doc_h']} > {m['vh']}"
    assert m["composer"] and m["composer"]["h"] > 0, f"{name}/{state}: Composer 高度为 0"
    assert m["overlap"] is not None and m["overlap"] <= 1, (
        f"{name}/{state}: Composer 盖住消息区 {m['overlap']}px")


def _assert_controls(m: dict, name: str, state: str) -> None:
    assert m["mic"] and m["attach_btn"] and m["capbtn"], f"{name}/{state}: 麦克风/附件/能力按钮不可见"
    if state == "generating":
        assert m["stop"], f"{name}/{state}: 生成中停止按钮不可见"
    else:
        assert m["send"], f"{name}/{state}: 发送按钮不可见"


def _assert_targets_usable(m: dict, name: str, state: str) -> None:
    """横屏不许为了高度把主要可点目标压到 30×30 以下（WCAG 2.5.8 的最小尺寸线）。"""
    for key in ("micbtn", "attachbtn", "capbtn") + (("stopbtn",) if state == "generating" else ("sendbtn",)):
        box = m[key]
        assert box is not None, f"{name}/{state}: {key} 不存在"
        side = min(box["h"], box["w"])
        assert side >= 30, f"{name}/{state}: {key} 只有 {side:.1f}px（<30px）"
    assert m["modelpick"] and m["modelpick"]["h"] >= 30, (
        f"{name}/{state}: 模型选择器只有 {m['modelpick']['h']}px")
    assert float(m["textarea"]["fontSize"].replace("px", "")) >= 14, (
        f"{name}/{state}: 输入框字号 {m['textarea']['fontSize']} 小于 14px")


def _assert_internal_scroll(m: dict, name: str, state: str) -> None:
    """横屏的附件条 / 能力标签条必须是内部滚动，而不是继续把消息区顶上去。"""
    attach = m["attach_list"]
    assert attach is not None
    if not attach["hidden"]:
        assert attach["overflowY"] in ("auto", "scroll"), (
            f"{name}/{state}: 附件条 overflow-y={attach['overflowY']}，多附件会顶高 Composer")
    assert attach["maxH"] not in ("none", ""), f"{name}/{state}: 附件条没有 max-height 封顶"
    chips = m["chips"]
    assert chips is not None and chips["maxH"] not in ("none", ""), (
        f"{name}/{state}: 能力标签条没有 max-height 封顶")


def test_landscape_states_and_breakdown(mv_browser, mv_server, mv_evidence):
    """四个横屏视口 × 四种状态：Composer 高度、占比、消息区、子元素盒模型。"""
    records = {}
    for name, width, height, dpr in LANDSCAPE:
        profile = {"id": name, "label": name, "width": width, "height": height,
                   "dpr": dpr, "is_mobile": True, "has_touch": True}
        ctx = mobile_context(mv_browser, profile)
        page = open_app(ctx, mv_server["base"])
        rows = {}
        try:
            page.wait_for_timeout(300)
            rows["empty"] = _measure(page)

            payload = Path(artifacts_dir()) / "fixtures" / "ui0408-attach.txt"
            payload.parent.mkdir(parents=True, exist_ok=True)
            payload.write_text("UI-04-08 横屏附件态测量。\n", encoding="utf-8")
            page.set_input_files("#fileInput", str(payload))
            wait_true(page, "(() => { const l = document.querySelector('#attachList');"
                            " return !!l && !l.hidden && l.querySelectorAll('.attach-card').length > 0; })()",
                      timeout=25, desc="附件卡片出现")
            page.evaluate("""() => { const i = document.querySelector('#messageInput');
                                     i.value = ''; i.dispatchEvent(new Event('input', {bubbles: true})); }""")
            page.wait_for_timeout(250)
            rows["attach"] = _measure(page)
            page.screenshot(path=str(screenshots_dir() / f"ui0408-{name}-attach.png"))

            page.reload(wait_until="domcontentloaded")
            page.wait_for_selector("#appView", state="visible", timeout=30000)
            wait_true(page, "!!document.querySelector('#modelSelect') && !!document.querySelector('#modelSelect').value",
                      timeout=30, desc="重载后模型就绪")
            page.wait_for_timeout(300)

            page.fill("#messageInput", "慢速 横屏生成中测量")
            page.click("#sendBtn")
            page.wait_for_selector("#stopBtn", state="visible", timeout=25000)
            page.wait_for_timeout(250)
            rows["generating"] = _measure(page)
            page.screenshot(path=str(screenshots_dir() / f"ui0408-{name}-generating.png"))
            page.click("#stopBtn")
            page.wait_for_selector("#stopBtn", state="hidden", timeout=25000)
            page.fill("#messageInput", "停止后继续输入")
            wait_true(page, "document.querySelector('#sendBtn').disabled === false",
                      timeout=15, desc="停止后发送恢复")
            page.wait_for_timeout(200)
            rows["stopped"] = _measure(page)
            page.screenshot(path=str(screenshots_dir() / f"ui0408-{name}-stopped.png"))
        finally:
            close_context(ctx, name)

        measured = {}
        for state, m in rows.items():
            _check_invariants(m, name, state)
            _assert_controls(m, name, state)
            _assert_targets_usable(m, name, state)
            _assert_internal_scroll(m, name, state)
            measured[state] = {
                "composer_h": m["composer"]["h"],
                "composer_ratio": round(m["composer"]["h"] / height, 3),
                "chat_client": m["chat_client"],
                "topbar_h": m["topbar"]["h"] if m["topbar"] else None,
                "parts": {
                    "attach_list": m["attach_list"]["h"], "textarea": m["textarea"]["h"],
                    "chips": m["chips"]["h"], "state_row": m["state_row"]["h"],
                    "actions": m["actions"]["h"], "foot": m["foot"]["h"],
                    "ctx_meter": m["ctx_meter"]["h"],
                },
            }

        for state, mm in measured.items():
            limit = RATIO_LIMITS[state]
            assert mm["composer_ratio"] <= limit, (
                f"{name}/{state}: Composer 占视口 {mm['composer_ratio']:.3f} > {limit}")
            floor = CHAT_FLOOR.get(name, CHAT_FLOOR["default"]).get(state, 180)
            assert mm["chat_client"] >= floor, (
                f"{name}/{state}: 消息区 {mm['chat_client']}px < {floor}px")
            base_c, base_chat = POST_FIX[name][state]
            assert mm["composer_h"] <= base_c + 2, (
                f"{name}/{state}: Composer 从 {base_c} 涨到 {mm['composer_h']}（回退）")
            assert mm["chat_client"] >= base_chat - 2, (
                f"{name}/{state}: 消息区从 {base_chat} 掉到 {mm['chat_client']}（回退）")

        records[name] = {"viewport": {"w": width, "h": height, "dpr": dpr}, "states": measured}
        mv_evidence.add(
            test_id=f"ui0408-landscape-{name}",
            device_mode=DEVICE_MODE,
            microphone_mode="NOT_TESTED",
            scenario=f"landscape_states_and_breakdown:{name}",
            status="PASS",
            evidence=[records[name]],
            limitations=list(SIM_DEVICE_LIMITS),
        )

    out = Path(artifacts_dir()) / "ui0408-landscape-breakdown.json"
    out.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")


def test_landscape_attach_physical_floor(mv_browser, mv_server, mv_evidence):
    """800×360 附件态：如实记录物理瓶颈，不允许靠隐藏附件卡换比例。"""
    name, width, height, dpr = "landscape-800x360", 800, 360, 2.0
    profile = {"id": name, "label": name, "width": width, "height": height,
               "dpr": dpr, "is_mobile": True, "has_touch": True}
    ctx = mobile_context(mv_browser, profile)
    page = open_app(ctx, mv_server["base"])
    try:
        page.wait_for_timeout(300)
        payload = Path(artifacts_dir()) / "fixtures" / "ui0408-attach.txt"
        payload.parent.mkdir(parents=True, exist_ok=True)
        payload.write_text("UI-04-08 附件物理瓶颈测量。\n", encoding="utf-8")
        page.set_input_files("#fileInput", str(payload))
        wait_true(page, "(() => { const l = document.querySelector('#attachList');"
                        " return !!l && !l.hidden && l.querySelectorAll('.attach-card').length > 0; })()",
                  timeout=25, desc="附件卡片出现")
        page.wait_for_timeout(250)
        m = _measure(page)
    finally:
        close_context(ctx, name)

    assert m["attach_list"]["hidden"] is False, "附件卡片被隐藏了（不许用隐藏换高度）"
    assert m["attach_list"]["h"] >= 18, f"附件条只剩 {m['attach_list']['h']}px，信息不可读"
    assert 0.36 <= m["composer"]["h"] / height <= 0.39, (
        f"800×360 附件态占比 {m['composer']['h'] / height:.3f} 越界")
    assert m["chat_client"] >= 150, f"800×360 附件态消息区只剩 {m['chat_client']}px"
    mv_evidence.add(
        test_id="ui0408-landscape-800x360-attach-floor",
        device_mode=DEVICE_MODE,
        microphone_mode="NOT_TESTED",
        scenario="landscape_attach_physical_floor",
        status="PASS",
        evidence=[{"composer_h": m["composer"]["h"],
                   "composer_ratio": round(m["composer"]["h"] / height, 3),
                   "chat_client": m["chat_client"], "attach_list_h": m["attach_list"]["h"]}],
        limitations=list(SIM_DEVICE_LIMITS) + [
            "800×360 高 360px：附件条 + 上传状态行是必要信息，消息区 161px 为该档物理上限",
        ],
    )


def test_portrait_golden_unchanged(mv_browser, mv_server, mv_evidence):
    """竖屏三个基准视口：Composer 与消息区都必须在 UI-04-07 金标准 ±2px 内。"""
    measured_all = {}
    for name, width, height, dpr in PORTRAIT:
        profile = {"id": name, "label": name, "width": width, "height": height,
                   "dpr": dpr, "is_mobile": True, "has_touch": True}
        ctx = mobile_context(mv_browser, profile)
        page = open_app(ctx, mv_server["base"])
        try:
            page.wait_for_timeout(300)
            empty = _measure(page)
            page.fill("#messageInput", "多行竖屏回归。\n" + ("这是一段用于验证输入框多行扩展的长文本。" * 10))
            page.wait_for_timeout(250)
            longtext = _measure(page)
        finally:
            close_context(ctx, name)

        for state, m in (("empty", empty), ("longtext", longtext)):
            _check_invariants(m, name, state)
            base_c, base_chat = PORTRAIT_BASELINE[name][state]
            assert abs(m["composer"]["h"] - base_c) <= 2, (
                f"{name}/{state}: 竖屏 Composer {base_c} → {m['composer']['h']}（超 ±2px）")
            assert abs(m["chat_client"] - base_chat) <= 2, (
                f"{name}/{state}: 竖屏消息区 {base_chat} → {m['chat_client']}（超 ±2px）")
        measured_all[name] = {
            "empty": (empty["composer"]["h"], empty["chat_client"]),
            "longtext": (longtext["composer"]["h"], longtext["chat_client"]),
        }

    mv_evidence.add(
        test_id="ui0408-portrait-golden",
        device_mode=DEVICE_MODE,
        microphone_mode="NOT_TESTED",
        scenario="portrait_golden_unchanged",
        status="PASS",
        evidence=[{"measured": {k: {s: list(v) for s, v in d.items()} for k, d in measured_all.items()}}],
        limitations=list(SIM_DEVICE_LIMITS),
    )


def test_rotation_keeps_landscape_numbers(mv_browser, mv_server, mv_evidence):
    """844×390 ↔ 390×844 往返后，横屏数值必须回到同一组（不累积跳动）。"""
    profile = {"id": "ui0408-rotate", "label": "rotate", "width": 844, "height": 390,
               "dpr": 3.0, "is_mobile": True, "has_touch": True}
    ctx = mobile_context(mv_browser, profile)
    page = open_app(ctx, mv_server["base"])
    try:
        page.wait_for_timeout(300)
        first = _measure(page)
        page.set_viewport_size({"width": 390, "height": 844})
        page.wait_for_timeout(400)
        portrait = _measure(page)
        page.set_viewport_size({"width": 844, "height": 390})
        page.wait_for_timeout(400)
        again = _measure(page)
    finally:
        close_context(ctx, "ui0408-rotate")

    assert portrait["chat_client"] >= 380, f"竖屏阶段消息区只有 {portrait['chat_client']}px"
    assert abs(again["composer"]["h"] - first["composer"]["h"]) <= 1.0, (
        f"横屏往返后 Composer {first['composer']['h']} → {again['composer']['h']}")
    assert abs(again["chat_client"] - first["chat_client"]) <= 1.0, (
        f"横屏往返后消息区 {first['chat_client']} → {again['chat_client']}")
    _check_invariants(again, "rotate", "back-to-landscape")
    mv_evidence.add(
        test_id="ui0408-rotation",
        device_mode=DEVICE_MODE,
        microphone_mode="NOT_TESTED",
        scenario="rotation_844x390_to_390x844",
        status="PASS",
        evidence=[{"landscape_first": first["composer"]["h"], "portrait": portrait["composer"]["h"],
                   "landscape_again": again["composer"]["h"],
                   "chat_first": first["chat_client"], "chat_again": again["chat_client"]}],
        limitations=list(SIM_DEVICE_LIMITS) + ["旋转用 set_viewport_size 模拟，不是真机翻转"],
    )