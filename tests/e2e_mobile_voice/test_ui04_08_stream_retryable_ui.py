"""UI-04-08：终态“是否可重试”与“结果未保存”在浏览器里的确定性验收。

SIMULATED_DEVICE：844×390 的 Chromium 视口，不涉及真机。
上游用 Playwright route 拦截注入，由测试决定回包内容，不 sleep 不重试。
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


def _sse(*events: dict, done: bool = True) -> str:
    body = "".join("data: " + json.dumps(e, ensure_ascii=False) + "\n\n" for e in events)
    return body + ("data: [DONE]\n\n" if done else "")


def _done(**kwargs) -> dict:
    base = {"type": "done", "message_id": 1, "status": "ok", "stopped": False,
            "error": None, "error_code": None, "chars": 0, "finish_reason": "stop",
            "truncated": False, "stream_complete": True, "stream_end": "complete",
            "retryable": True, "ttft_ms": 10, "total_ms": 20, "tokens": 5,
            "tokens_in": 2, "tokens_out": 3, "tool_rounds": 0, "files": []}
    base.update(kwargs)
    return base


def _open(browser, server, profile_id: str):
    profile = {"id": profile_id, "label": profile_id, "width": 844, "height": 390,
               "dpr": 3.0, "is_mobile": True, "has_touch": True}
    ctx = mobile_context(browser, profile)
    return ctx, open_app(ctx, server["base"])


@pytest.mark.parametrize("case", ["upstream_rejected", "persist_failed"])
def test_error_text_reflects_retryable_and_persist(mv_browser, mv_server, mv_evidence, case):
    """4xx 被拒绝要提示“检查模型配置”；落库失败要提示“结果未保存”。"""
    ctx, page = _open(mv_browser, mv_server, f"ui0408-{case}")
    held: list = []
    page.route(STREAM_URL, lambda route: held.append(route))
    try:
        page.wait_for_timeout(200)
        page.fill("#messageInput", f"UI0408 终态 {case}")
        page.click("#sendBtn")
        page.wait_for_timeout(500)
        assert len(held) == 1, f"流请求没被扣住，实际 {len(held)}"

        if case == "upstream_rejected":
            body = _sse({"type": "delta", "text": ""},
                        _done(status="error", error="上游鉴权失败（401）", error_code="upstream_rejected",
                              retryable=False, stream_end="server_error", stream_complete=False))
            expect = "上游拒绝了这次请求"
            forbid = "可重试"
        else:
            body = _sse({"type": "delta", "text": "写好了"},
                        _done(status="error", error="助手消息保存失败：database is locked",
                              error_code="persist_failed", retryable=True,
                              persist_error="助手消息保存失败：database is locked",
                              stream_end="complete", chars=3))
            expect = "结果未保存"
            forbid = ""

        held[0].fulfill(status=200, headers={"Content-Type": "text/event-stream"}, body=body)
        wait_true(page, f"document.querySelector('#currentMeta').textContent.includes({expect!r})",
                  timeout=15, desc=f"{case} 的终态提示")
        meta = page.inner_text("#currentMeta")
        if forbid:
            assert forbid not in meta, f"{case} 仍然说可重试：{meta}"
        # 不可重试时不应该再给“重试”按钮，避免用户白点。
        if case == "upstream_rejected":
            assert page.locator("[data-retry-last]").count() == 0, "不可重试却给了重试按钮"
        assert "重试" not in page.inner_text("#currentMeta") or case == "persist_failed"
        shot = str(screenshots_dir() / f"ui0408-{case}.png")
        page.screenshot(path=shot)
    finally:
        close_context(ctx, f"ui0408-{case}")

    mv_evidence.add(
        test_id=f"ui0408-ui-{case}",
        device_mode=DEVICE_MODE,
        microphone_mode="NOT_TESTED",
        scenario=f"terminal_retryable:{case}",
        status="PASS",
        evidence=[{"meta": meta, "screenshot": shot}],
        limitations=list(SIM_DEVICE_LIMITS) + ["上游用 route 拦截模拟，不是真实 SSE 服务"],
    )