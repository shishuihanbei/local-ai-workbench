"""0.10.13.0：斜杠命令 / @提及 / 草稿 / 语音，以及 @ 指定文档进上下文。"""
from __future__ import annotations

import asyncio
from pathlib import Path

from tests.conftest import auth

ROOT = Path(__file__).resolve().parents[1]


def _add_personal_doc(client, token: str, title: str, content: str) -> dict:
    r = client.post("/api/my/kb/text", headers=auth(token),
                    data={"title": title, "content": content})
    assert r.status_code == 200, r.text
    return r.json()


def test_my_kb_mention_lists_personal_docs(client, admin_token):
    doc = _add_personal_doc(client, admin_token, "手写笔记：报销流程",
                            "报销要在月底前提交，附发票和审批单。")
    d = client.get("/api/my/kb/mention?q=报销", headers=auth(admin_token)).json()
    titles = [x["title"] for x in d["items"]]
    assert "手写笔记：报销流程" in titles
    hit = next(x for x in d["items"] if x["id"] == doc["id"])
    assert hit["scope"] == "personal" and hit["chars"] >= 1


def test_my_kb_mention_filters_by_title(client, admin_token):
    _add_personal_doc(client, admin_token, "季度会议纪要", "本季度目标与排期。")
    items = client.get("/api/my/kb/mention?q=会议纪要",
                       headers=auth(admin_token)).json()["items"]
    assert items and all("会议纪要" in x["title"] for x in items)


def test_explicit_kb_pulls_chunks_for_owner(client, admin_token):
    from backend.application import chat_run as chat

    doc = _add_personal_doc(client, admin_token, "指定引用：会议室",
                            "三楼会议室要提前一天预约，钥匙在前台领取。")
    user_id = next(x["user_id"] for x in client.get(
        "/api/my/kb", headers=auth(admin_token)).json()["docs"] if x["id"] == doc["id"])
    meta, text = asyncio.run(chat._explicit_kb(int(user_id), [doc["id"]]))
    assert text and "三楼会议室" in text
    assert meta and meta[0]["explicit"] is True and meta[0]["scope"] == "personal"
    assert meta[0]["chunk_id"] > 0


def test_explicit_kb_ignores_other_users_docs(client, admin_token):
    from backend.application import chat_run as chat

    doc = _add_personal_doc(client, admin_token, "别人的私密笔记", "这段内容只属于当前账号。")
    meta, text = asyncio.run(chat._explicit_kb(999999, [doc["id"]]))
    assert (meta, text) == ([], "")


def test_chat_body_accepts_kb_doc_ids():
    from backend.application.schemas import ChatBody

    body = ChatBody(message="这条按引用回答", kb_doc_ids=[3, 5])
    assert body.kb_doc_ids == [3, 5]
    assert ChatBody(message="hi").kb_doc_ids == []


def test_composer_tools_static_tokens():
    html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    assert 'id="composerPop"' in html and 'id="micBtn"' in html
    assert 'id="mentionChips"' in html and 'id="i-mic"' in html
    assert "/composer-tools.js" in html

    js = (ROOT / "frontend" / "composer-tools.js").read_text(encoding="utf-8")
    for token in ("CT_SLASH", "/联网", "/深度", "/清空", "CT_ASR",
                  "SpeechRecognition", "wb.draft.", "kbMentions"):
        assert token in js, token

    gen = (ROOT / "frontend" / "generation.js").read_text(encoding="utf-8")
    assert "kb_doc_ids" in gen


def test_draft_restore_and_switch_hooks():
    conv = (ROOT / "frontend" / "conversations.js").read_text(encoding="utf-8")
    assert conv.count("restoreComposerDraft()") >= 2
    assert "saveComposerDraft()" in conv
    events = (ROOT / "frontend" / "events.js").read_text(encoding="utf-8")
    assert "composerPopKeydown(ev)" in events and "initComposerTools()" in events


