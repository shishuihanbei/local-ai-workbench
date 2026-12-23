"""P2-E7：聊天/附件/知识库改用业务错误码，前端按 code 分支。"""
from __future__ import annotations

import asyncio
import io
import time
from pathlib import Path

import pytest

from backend import errors
from backend.routers import chat as chat_router
from backend.routers import files as files_router
from backend.routers import kb as kb_router

ROOT = Path(__file__).resolve().parents[1]


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


def test_no_plain_http_exception_left():
    """三个路由文件不再直接抛 HTTPException，全部走带码的 error()。"""
    for mod in (chat_router, files_router, kb_router):
        src = Path(mod.__file__).read_text(encoding="utf-8")
        assert "HTTPException(" not in src, mod.__name__
        assert "from ..errors import" in src, mod.__name__


def test_new_business_codes_catalogued():
    ids = [c for c in errors.BUSINESS_CODES]
    assert len(ids) == len(set(ids)), "业务码重复"
    for code in ids:
        assert code in errors.CODE_LABELS, code
    tail = set(errors.BUSINESS_CODES[-24:])
    assert {
        errors.CONVERSATION_NOT_FOUND, errors.MESSAGE_NOT_FOUND,
        errors.MESSAGE_ROLE_INVALID, errors.FEEDBACK_TARGET_INVALID,
        errors.TTS_FAILED, errors.AUDIO_NOT_FOUND,
        errors.FILE_TOO_LARGE, errors.FILE_TYPE_UNSUPPORTED, errors.FILE_EMPTY,
        errors.FILE_INVALID, errors.FILE_PROCESS_FAILED, errors.FILE_NOT_FOUND,
        errors.FILE_CLEANED, errors.FILE_EXPIRED, errors.IMAGE_NOT_FOUND,
        errors.KB_DOC_NOT_FOUND, errors.KB_QUOTA_EXCEEDED, errors.KB_EXTRACT_FAILED,
        errors.KB_IMPORT_FAILED, errors.KB_CONTENT_REQUIRED, errors.KB_TITLE_REQUIRED,
        errors.KB_BACKUP_INVALID, errors.KB_SEGMENT_NOT_FOUND, errors.EMBEDDING_UNAVAILABLE,
    } <= set(errors.BUSINESS_CODES)
    assert tail <= set(errors.BUSINESS_CODES)


def test_catalog_payload_has_labels():
    rows = {x["code"]: x for x in errors.catalog()}
    for code in (errors.CONVERSATION_NOT_FOUND, errors.FILE_EXPIRED,
                 errors.KB_BACKUP_INVALID, errors.EMBEDDING_UNAVAILABLE):
        assert code in rows
        assert rows[code]["label"] == errors.CODE_LABELS[code]
    assert rows["not_found"]["label"] == errors.CODE_LABELS["not_found"]


def test_error_helper_sets_code_and_extra():
    exc = errors.error(410, "文件到期", errors.FILE_EXPIRED, extra={"file_id": 7})
    assert isinstance(exc, errors.APIError)
    body = errors.error_body(exc, 410)
    assert body["code"] == errors.FILE_EXPIRED
    assert body["file_id"] == 7
    assert body["detail"] == "文件到期"


def test_chat_conversation_not_found_code(client, admin_token):
    r = client.get("/api/chat/conversations/987654/messages", headers=auth(admin_token))
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.CONVERSATION_NOT_FOUND


def test_chat_message_role_code(client, admin_token):
    from backend.db import execute

    conv = client.post("/api/chat/conversations", headers=auth(admin_token), json={})
    cid = conv.json()["id"]
    asyncio.run(execute(
        "INSERT INTO messages(conversation_id,role,content,created_at) VALUES(?,?,?,?)",
        (cid, "assistant", "hi", time.time())))
    r = client.post(f"/api/chat/conversations/{cid}/truncate",
                    headers=auth(admin_token), json={"message_id": 424242})
    assert r.status_code == 409 and r.json()["code"] == "danger_confirmation_required"
    r = client.post("/api/danger/preview", headers=auth(admin_token), json={
        "operation": "chat.message.truncate", "target_id": f"{cid}:424242", "payload": {}})
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.MESSAGE_NOT_FOUND

    asyncio.run(execute(
        "INSERT INTO messages(conversation_id,role,content,created_at) VALUES(?,?,?,?)",
        (cid, "assistant", "again", time.time())))
    from backend.db import fetch_one
    mid = asyncio.run(fetch_one(
        "SELECT id FROM messages WHERE conversation_id=? AND role='assistant' ORDER BY id DESC", (cid,)))["id"]
    r = client.post(f"/api/chat/conversations/{cid}/truncate",
                    headers=auth(admin_token), json={"message_id": mid})
    assert r.status_code == 409 and r.json()["code"] == "danger_confirmation_required"
    r = client.post("/api/danger/preview", headers=auth(admin_token), json={
        "operation": "chat.message.truncate", "target_id": f"{cid}:{mid}", "payload": {}})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.MESSAGE_ROLE_INVALID

    r = client.post(f"/api/chat/messages/{mid}/feedback", headers=auth(admin_token),
                    json={"score": 1})
    assert r.status_code == 200, r.text


def test_chat_feedback_target_code(client, admin_token):
    from backend.db import execute

    conv = client.post("/api/chat/conversations", headers=auth(admin_token), json={})
    cid = conv.json()["id"]
    asyncio.run(execute(
        "INSERT INTO messages(conversation_id,role,content,created_at) VALUES(?,?,?,?)",
        (cid, "user", "hi", time.time())))
    from backend.db import fetch_one
    mid = asyncio.run(fetch_one(
        "SELECT id FROM messages WHERE conversation_id=? AND role='user' ORDER BY id DESC", (cid,)))["id"]
    r = client.post(f"/api/chat/messages/{mid}/feedback", headers=auth(admin_token),
                    json={"score": 1})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.FEEDBACK_TARGET_INVALID


def test_files_empty_and_not_found_codes(client, admin_token):
    r = client.post("/api/chat/files", headers=auth(admin_token),
                    files={"file": ("empty.txt", io.BytesIO(b""), "text/plain")})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.FILE_EMPTY

    r = client.get("/api/chat/files/987654", headers=auth(admin_token))
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.FILE_NOT_FOUND


def test_tool_image_bad_name_code(client, admin_token):
    r = client.get("/api/files/tool-images/not-a-hash.png", headers=auth(admin_token))
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.IMAGE_NOT_FOUND


def test_kb_codes(client, admin_token):
    r = client.post("/api/kb/upload", headers=auth(admin_token),
                    files={"file": ("a.exe", io.BytesIO(b"MZ"), "application/octet-stream")})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.FILE_TYPE_UNSUPPORTED

    r = client.get("/api/kb/doc/987654", headers=auth(admin_token))
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.KB_DOC_NOT_FOUND

    r = client.post("/api/kb/rechunk", headers=auth(admin_token), json={})
    assert r.status_code == 409, r.text
    assert r.json()["code"] == errors.DANGER_CONFIRMATION_REQUIRED

    r = client.post("/api/kb/restore", headers=auth(admin_token),
                    files={"file": ("kb.txt", io.BytesIO(b"{}"), "text/plain")})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.KB_BACKUP_INVALID


def test_kb_quota_and_title_codes(client, admin_token, monkeypatch):
    monkeypatch.setattr(kb_router, "MAX_PERSONAL_DOCS", 0)
    r = client.post("/api/my/kb/text", headers=auth(admin_token),
                    data={"title": "第一篇", "content": "正文"})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.KB_QUOTA_EXCEEDED
    monkeypatch.setattr(kb_router, "MAX_PERSONAL_DOCS", 200)

    r = client.post("/api/my/kb/text", headers=auth(admin_token),
                    data={"title": "正常标题", "content": "   "})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.KB_CONTENT_REQUIRED

    r = client.post("/api/my/kb/text", headers=auth(admin_token),
                    data={"title": "标题", "content": "内容"})
    assert r.status_code == 200, r.text
    doc_id = r.json()["id"]
    r = client.patch(f"/api/my/kb/{doc_id}", headers=auth(admin_token),
                     data={"title": "   "})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.KB_TITLE_REQUIRED


def test_frontend_branches_on_code():
    prompts = (ROOT / "backend" / "console" / "panels" / "prompts.js").read_text(encoding="utf-8")
    assert 'e.code === "not_found"' in prompts
    assert 'String(e.message).includes("不存在")' not in prompts
    api = (ROOT / "backend" / "console" / "shared" / "api.js").read_text(encoding="utf-8")
    assert "e.code = (d && d.code) ||" in api
