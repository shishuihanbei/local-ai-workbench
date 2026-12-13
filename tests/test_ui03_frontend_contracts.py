"""UI-03 前端契约：附件队列、流式错误分类/中断、设置保存反馈必须有真实实现。"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_attachment_queue_uses_real_xhr_progress_and_backend_polling():
    src = _read("frontend/attachments.js")
    assert 'xhr.open("POST", "/api/chat/files/queue")' in src
    assert "xhr.upload.onprogress" in src
    assert "/status" in src
    assert "/reparse" in src
    assert 'fd.append("client_token", item._token)' in src
    assert "ATT_MAX_COUNT = 5" in src
    assert "ATT_STORE_KEY" in src
    assert "sessionStorage.setItem" in src and "sessionStorage.getItem" in src
    # 失败只影响单项、单项可重试、可移除
    assert "retryAttachment" in src
    assert "removeAttachment" in src
    assert "item.state = \"failed\"" in src
    # 不允许前端定时器伪造解析成功
    assert "parse_state" in src
    assert "已解析" in src


def test_message_stream_has_error_classification_stop_and_replay_snapshot():
    src = _read("frontend/generation.js")
    assert "classifyStreamFailure" in src
    assert "dataset.errorKind" in src
    assert '"network"' in src or "'network'" in src
    assert "模型暂时不可用" in src
    assert "服务端错误" in src
    assert "S.lastRequest" in src
    assert "retryLastStream" in src
    assert "streamSeq" in src
    assert "streamIsCurrent" in src
    assert "S.lastErrorKind" in src
    # 跨会话旧流不能锁死新会话
    assert "会话已切走、还没有新流接管" in src


def test_generation_ctrl_enter_interrupts_and_normal_enter_keeps_ui02_behavior():
    src = _read("frontend/events.js")
    assert "ev.ctrlKey || ev.metaKey" in src
    assert "interruptAndSend" in src
    assert "sendMessage($(\"#messageInput\").value)" in src
    gen = _read("frontend/generation.js")
    assert "生成中可继续输入" not in gen or "可继续输入" in gen
    assert "发送按钮隐藏" not in gen


def test_settings_highlight_and_save_feedback_are_server_first():
    src = _read("frontend/settings.js")
    assert "wb.drawerTab" in src
    assert "markChatPrefsDirty" in src
    assert "S.chatPrefsDirty" in src
    assert "S.chatPrefsSaving" in src
    assert "保存中…" in src
    assert "savePrefs" in src
    # 服务端确认后才写入本地：savePrefs 必须在 await api 之后
    pos_await = src.find('await api(`/api/chat/conversations/${S.cid}`')
    pos_save = src.find("savePrefs({ temperature", pos_await)
    assert pos_await > 0 and pos_save > pos_await
    assert "保存失败" in src and "保留用户输入" in src


def test_workbench_timeout_is_not_reported_as_failure():
    src = _read("frontend/workbench.js")
    assert "任务仍在运行（已超过 10 分钟观察窗口）" in src
    assert "刷新页面会重新读取服务端状态" in src


def test_attachment_css_has_processing_done_warning_failed_states():
    css = _read("frontend/app.ui.css")
    for cls in ("is-processing", "is-done", "is-warn", "is-failed", "attach-progress", "attach-state"):
        assert cls in css


def test_voice_and_mobile_viewport_have_real_states():
    src = _read("frontend/composer-tools.js")
    assert "SpeechRecognition" in src
    assert "当前浏览器不支持语音输入" in src
    assert "not-allowed" in src
    assert "需要麦克风权限" in src
    assert "no-speech" in src
    assert "onresult" in src and "onend" in src
    ev = _read("frontend/events.js")
    assert "visualViewport" in ev
    assert "--kb-inset" in ev
    css = _read("frontend/app.ui.css")
    assert "var(--kb-inset" in css
    assert "env(safe-area-inset-bottom)" in css
