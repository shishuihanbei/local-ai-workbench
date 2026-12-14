"""P1: 前端停止后不再用固定 350ms 猜测落库完成。"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"


def test_stop_no_longer_uses_fixed_350ms_reload():
    text = (FRONTEND / "generation.js").read_text(encoding="utf-8")
    assert "setTimeout(() => openConversation(S.cid), 350)" not in text
    assert "waitForAssistantPersisted" in text
    assert "服务端未确认保存" in text


def test_stopped_message_keeps_partial_content_until_confirmed():
    text = (FRONTEND / "generation.js").read_text(encoding="utf-8")
    assert "S.openedConversation !== stopSeq" in text
    assert "markSaveUnconfirmed" in text


def test_history_shows_server_generation_status():
    text = (FRONTEND / "conversations.js").read_text(encoding="utf-8")
    assert "status: meta.status" in text
    text = (FRONTEND / "messages.js").read_text(encoding="utf-8")
    assert "上次生成未完成" in text
    assert "已停止" in text
