"""3.1.1 消息反馈：👍/👎 落库、归属校验、历史回放与后台检索。"""
from __future__ import annotations

import asyncio
import time

import pytest
from fastapi.testclient import TestClient

from backend.db import execute, fetch_one


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


def _make_user(client: TestClient, admin_token: str, name: str) -> str:
    r = client.post("/api/users", headers=auth(admin_token), json={
        "username": name, "password": "Pytest-pass-2026", "role": "user"})
    assert r.status_code == 200, r.text
    r = client.post("/api/auth/login", json={
        "username": name, "password": "Pytest-pass-2026"})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


async def _seed_message(uid: int, role: str = "assistant") -> tuple[int, int]:
    now = time.time()
    cid = await execute(
        "INSERT INTO conversations(user_id,title,created_at,updated_at) VALUES(?,?,?,?)",
        (uid, "反馈测试", now, now))
    mid = await execute(
        "INSERT INTO messages(conversation_id,role,content,tokens,meta,created_at) "
        "VALUES(?,?,?,?,?,?)",
        (cid, role, "回答内容", 12,
         '{"model":"qwen2.5:0.5b","ttft_ms":320,"total_ms":1200,'
         '"tokens_in":10,"tokens_out":2,"tool_rounds":1}', now))
    return int(cid), int(mid)


def test_migration_29_message_feedback(client: TestClient):
    row = asyncio.run(fetch_one(
        "SELECT version,name FROM schema_migrations ORDER BY version DESC LIMIT 1"))
    assert row["version"] == 29 and row["name"] == "message_feedback"


def test_like_toggle_and_clear(client: TestClient, admin_token):
    suffix = str(int(time.time() * 1000))[-6:]
    tok = _make_user(client, admin_token, f"fblike{suffix}")
    user = asyncio.run(fetch_one("SELECT id FROM users WHERE username=?",
                                (f"fblike{suffix}",)))
    _, mid = asyncio.run(_seed_message(int(user["id"])))

    r = client.post(f"/api/chat/messages/{mid}/feedback", headers=auth(tok),
                    json={"score": 1})
    assert r.status_code == 200, r.text
    assert r.json()["score"] == 1
    row = asyncio.run(fetch_one(
        "SELECT score FROM message_feedback WHERE message_id=? AND user_id=?",
        (mid, int(user["id"]))))
    assert row and int(row["score"]) == 1

    # 前端再点同方向会转成 score=0，后端据此清除反馈
    r = client.post(f"/api/chat/messages/{mid}/feedback", headers=auth(tok),
                    json={"score": 0})
    assert r.status_code == 200, r.text
    assert r.json()["score"] == 0
    gone = asyncio.run(fetch_one(
        "SELECT id FROM message_feedback WHERE message_id=? AND user_id=?",
        (mid, int(user["id"]))))
    assert gone is None


def test_dislike_replays_in_history(client: TestClient, admin_token):
    suffix = str(int(time.time() * 1000))[-6:]
    tok = _make_user(client, admin_token, f"fbdis{suffix}")
    user = asyncio.run(fetch_one("SELECT id FROM users WHERE username=?",
                                (f"fbdis{suffix}",)))
    cid, mid = asyncio.run(_seed_message(int(user["id"])))

    r = client.post(f"/api/chat/messages/{mid}/feedback", headers=auth(tok),
                    json={"score": -1, "comment": "答非所问"})
    assert r.status_code == 200, r.text

    r = client.get(f"/api/chat/conversations/{cid}/messages", headers=auth(tok))
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assistant = next(m for m in items if m["role"] == "assistant")
    assert assistant["meta"]["feedback"]["score"] == -1
    assert assistant["meta"]["feedback"]["comment"] == "答非所问"
    # 元信息字段随历史一起回放
    assert assistant["meta"]["total_ms"] == 1200
    assert assistant["meta"]["tool_rounds"] == 1


def test_feedback_rejects_other_user_and_user_role(client: TestClient, admin_token):
    suffix = str(int(time.time() * 1000))[-6:]
    tok_a = _make_user(client, admin_token, f"fbA{suffix}")
    tok_b = _make_user(client, admin_token, f"fbB{suffix}")
    user_a = asyncio.run(fetch_one("SELECT id FROM users WHERE username=?",
                                   (f"fbA{suffix}",)))
    cid_a, mid = asyncio.run(_seed_message(int(user_a["id"])))
    _, user_mid = asyncio.run(_seed_message(int(user_a["id"]), role="user"))

    # 别人的消息：404
    r = client.post(f"/api/chat/messages/{mid}/feedback", headers=auth(tok_b),
                    json={"score": 1})
    assert r.status_code == 404

    # 用户消息不能被反馈
    r = client.post(f"/api/chat/messages/{user_mid}/feedback", headers=auth(tok_a),
                    json={"score": 1})
    assert r.status_code == 400


def test_admin_can_list_feedback(client: TestClient, admin_token):
    suffix = str(int(time.time() * 1000))[-6:]
    tok = _make_user(client, admin_token, f"fbadm{suffix}")
    user = asyncio.run(fetch_one("SELECT id FROM users WHERE username=?",
                                (f"fbadm{suffix}",)))
    _, mid = asyncio.run(_seed_message(int(user["id"])))
    client.post(f"/api/chat/messages/{mid}/feedback", headers=auth(tok),
                json={"score": 1})

    r = client.get("/api/admin/feedback", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    hit = next((x for x in items if int(x["message_id"]) == mid), None)
    assert hit and int(hit["score"]) == 1
    assert hit["username"] == f"fbadm{suffix}"


def test_frontend_wires_feedback_and_export():
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent
    msgs = (root / "frontend" / "messages.js").read_text(encoding="utf-8")
    events = (root / "frontend" / "events.js").read_text(encoding="utf-8")
    for token in ["data-like", "data-dislike", "data-md-export", "submitFeedback",
                  "exportMessageMd", "renderMetaLine"]:
        assert token in msgs or token in events, token
    assert "submitFeedback(likeBtn, 1)" in events
    assert "submitFeedback(dislikeBtn, -1)" in events
