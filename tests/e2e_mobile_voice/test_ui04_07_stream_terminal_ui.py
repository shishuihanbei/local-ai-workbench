"""UI-04-07 任务 B：终态在浏览器里的确定性验收（SIMULATED_DEVICE）。

这两条用例都不依赖真实模型，也不依赖随机等待：
用 Playwright 的 route 拦截 `/api/chat/stream`，由测试决定什么时候、按什么协议内容回包，
所以「旧流晚于新流」和「缺 [DONE] 的不同文案」都是可复现的确定性场景。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from e2e_mobile_voice._support import (  # noqa: E402
    SIM_DEVICE_LIMITS, close_context, mobile_context, open_app, screenshots_dir, wait_true,
)

DEVICE_MODE = "SIMULATED_DEVICE"
STREAM_URL = "**/api/chat/stream"


def _sse(*events: dict) -> str:
    body = "".join("data: " + json.dumps(e, ensure_ascii=False) + "\n\n" for e in events)
    return body + "data: [DONE]\n\n"


def _delta(text: str) -> dict:
    return {"type": "delta", "text": text}


def _done(**kwargs) -> dict:
    base = {"type": "done", "message_id": 1, "status": "ok", "stopped": False,
            "error": None, "error_code": None, "chars": 0, "finish_reason": "stop",
            "truncated": False, "stream_complete": True, "stream_end": "complete",
            "ttft_ms": 10, "total_ms": 20, "tokens": 5, "tokens_in": 2, "tokens_out": 3,
            "tool_rounds": 0, "files": []}
    base.update(kwargs)
    return base


def _hold_routes(page) -> list:
    """把 /api/chat/stream 的请求扣住，由用例决定何时回包。"""
    held: list = []
    page.route(STREAM_URL, lambda route: held.append(route))
    return held


def _open(browser, server, profile_id="stream-terminal", w=844, h=390):
    profile = {"id": profile_id, "label": profile_id, "width": w, "height": h,
               "dpr": 3.0, "is_mobile": True, "has_touch": True}
    ctx = mobile_context(browser, profile)
    page = open_app(ctx, server["base"])
    return ctx, page


def _send(page, text: str) -> None:
    page.fill("#messageInput", text)
    page.click("#sendBtn")


def test_stale_stream_cannot_override_new_stream(mv_browser, mv_server, mv_evidence):
    """旧流在新对话开始后必须被中止，且它的收尾不许覆盖新会话的界面状态。

    真实链路里「新建对话」会 abort 旧 fetch（conversations.js::newChat），
    所以这里不假设旧流还能继续产出：先扣住旧流、切新对话、再发新流，
    然后尝试让旧流迟到收尾，检查新会话既没被旧内容污染、也没被旧终态清掉。
    """
    ctx, page = _open(mv_browser, mv_server, "ui0407-stale-stream")
    held = _hold_routes(page)
    try:
        page.wait_for_timeout(200)
        _send(page, "旧流A")
        page.wait_for_timeout(600)
        assert len(held) == 1, f"应该只扣住 1 个流请求，实际 {len(held)}"
        assert page.is_visible("#stopBtn"), "旧流没有进入生成中"

        # 切到新对话（移动端侧边栏是抽屉，直接触发按钮的点击）
        page.evaluate("document.querySelector('#newChatBtn').click()")
        wait_true(page, "document.querySelector('#stopBtn').hidden === true",
                  timeout=15, desc="切新对话后旧流停止")
        assert page.inner_text("#messages").strip() == "", "新对话没有清空消息区"

        _send(page, "新流B")
        page.wait_for_timeout(600)
        assert len(held) == 2, f"新流请求没被扣住，实际 {len(held)}"

        # 尝试让被中止的旧流迟到收尾：fetch 已 abort，回包可能根本递不进去，
        # 无论成功还是失败都不允许影响新会话。
        late_ok = True
        try:
            held[0].fulfill(status=200, headers={"Content-Type": "text/event-stream"},
                            body=_sse(_delta("旧流A残留"),
                                      _done(message_id=101, status="error", error="上游断开",
                                            error_code="upstream_network", stream_end="aborted",
                                            stream_complete=False)))
        except Exception:
            late_ok = False
        page.wait_for_timeout(500)

        assert "旧流A残留" not in page.inner_text("#messages"), "旧流内容串进了新会话"
        assert page.locator(".msg-error").count() == 0, "旧流的错误被画到了新会话上"
        assert page.is_visible("#stopBtn"), "旧流收尾把新流的生成状态清掉了"

        held[1].fulfill(status=200, headers={"Content-Type": "text/event-stream"},
                        body=_sse(_delta("新流B结果"), _done(message_id=102, chars=5)))
        wait_true(page, "document.querySelector('#currentMeta').textContent.includes('已完成')",
                  timeout=15, desc="新流显示已完成")
        assert "新流B结果" in page.inner_text("#messages")
        assert page.locator(".msg-error").count() == 0
        screenshot = str(screenshots_dir() / "ui0407-stale-stream.png")
        page.screenshot(path=screenshot)
    finally:
        close_context(ctx, "stale-stream")

    mv_evidence.add(
        test_id="ui0407-ui-stale-stream",
        device_mode=DEVICE_MODE,
        microphone_mode="NOT_TESTED",
        scenario="stale_stream_after_new_chat",
        status="PASS",
        evidence=[{"screenshot": screenshot, "late_stale_response_deliverable": late_ok}],
        limitations=list(SIM_DEVICE_LIMITS) + [
            "上游用 route 拦截模拟，不是真实 SSE 服务",
            "真实链路在切换会话时会 abort 旧 fetch，无法让旧流继续产出；"
            "本用例验证的是「旧流收尾不影响新会话」",
        ],
    )


@pytest.mark.parametrize("case", ["finish_without_done", "eof_without_done",
                                 "network_abort", "complete"])
def test_terminal_hint_follows_stream_end(mv_browser, mv_server, mv_evidence, case):
    """缺 [DONE] 的三种事实必须给出三种不同文案，不能一律说成服务端错误。"""
    ctx, page = _open(mv_browser, mv_server, f"ui0407-hint-{case}", 800, 360)
    held = _hold_routes(page)
    try:
        page.wait_for_timeout(200)
        _send(page, f"终态文案 {case}")
        page.wait_for_timeout(600)
        assert len(held) == 1, f"流请求没被扣住，实际 {len(held)}"

        if case == "finish_without_done":
            body = _sse(_delta("正文"), _done(truncated=True, stream_complete=False,
                                             stream_end="finish_without_done"))
            expect = "上游未发送结束标记"
        elif case == "eof_without_done":
            body = _sse(_delta("正文"), _done(truncated=True, stream_complete=False,
                                             finish_reason=None, stream_end="eof_without_done"))
            expect = "上游提前结束"
        elif case == "network_abort":
            body = _sse(_delta("正文"), _done(status="error", error="上游连接中断",
                                             error_code="upstream_network",
                                             stream_end="aborted", stream_complete=False))
            expect = "网络错误"
        else:
            body = _sse(_delta("正文"), _done(chars=2))
            expect = "已完成"

        held[0].fulfill(status=200, headers={"Content-Type": "text/event-stream"}, body=body)
        wait_true(page, f"document.querySelector('#currentMeta').textContent.includes({expect!r})",
                  timeout=15, desc=f"{case} 的终态文案")
        meta = page.inner_text("#currentMeta")
        if case != "network_abort":
            assert "服务端错误" not in meta, f"{case} 被说成了服务端错误：{meta}"
        assert "已停止" not in meta
        screenshot = str(screenshots_dir() / f"ui0407-hint-{case}.png")
        page.screenshot(path=screenshot)
    finally:
        close_context(ctx, f"hint-{case}")

    mv_evidence.add(
        test_id=f"ui0407-ui-hint-{case}",
        device_mode=DEVICE_MODE,
        microphone_mode="NOT_TESTED",
        scenario=f"terminal_hint:{case}",
        status="PASS",
        evidence=[{"meta": meta, "screenshot": screenshot}],
        limitations=list(SIM_DEVICE_LIMITS) + ["上游用 route 拦截模拟，不是真实 SSE 服务"],
    )