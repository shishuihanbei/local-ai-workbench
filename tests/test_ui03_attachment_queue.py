"""UI-03 附件队列：真实落盘、异步解析、状态、幂等、失败隔离、单项重试与删除。"""
from __future__ import annotations

import asyncio
import time

from conftest import auth


def _make_user(client, admin_token: str, name: str) -> tuple[str, int]:
    r = client.post("/api/users", headers=auth(admin_token), json={
        "username": name, "password": "Pytest-pass-2026", "role": "user"})
    assert r.status_code == 200, r.text
    r = client.post("/api/auth/login", json={"username": name, "password": "Pytest-pass-2026"})
    assert r.status_code == 200, r.text
    tok = r.json()["access_token"]
    me = client.get("/api/auth/me", headers=auth(tok)).json()
    return tok, me["user"]["id"]


def _wait_state(client, tok: str, file_id: int, wanted: set[str], timeout: float = 12) -> dict:
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        r = client.get(f"/api/chat/files/{file_id}/status", headers=auth(tok))
        assert r.status_code == 200, r.text
        last = r.json()
        if last.get("parse_state") in wanted:
            return last
        time.sleep(0.08)
    raise AssertionError(f"附件 {file_id} 未到状态 {wanted}，最后状态：{last}")


def _upload(client, tok: str, name: str, raw: bytes, mime: str, token: str = "") -> dict:
    r = client.post(
        "/api/chat/files/queue", headers=auth(tok),
        files={"file": (name, raw, mime)},
        data={"client_token": token})
    assert r.status_code == 200, r.text
    return r.json()


def test_attachment_queue_real_upload_and_parse(client, admin_token):
    suffix = str(int(time.time() * 1000))[-6:]
    tok, _ = _make_user(client, admin_token, f"ui03a{suffix}")
    body = f"UI-03 附件队列真实解析 {suffix}\n第二行".encode("utf-8")
    queued = _upload(client, tok, f"队列测试{suffix}.txt", body, "text/plain", f"tok-{suffix}")
    assert queued["parse_state"] in {"pending", "parsing"}
    assert queued["chars"] == 0
    assert queued["next_poll_ms"] >= 500
    assert queued["url"].endswith(str(queued["id"]))

    done = _wait_state(client, tok, queued["id"], {"done", "failed"})
    assert done["parse_state"] == "done", done
    assert done["chars"] > 0
    assert suffix in done["preview"]
    assert done["can_retry"] is True
    assert done["parse_error"] == ""
    assert done["next_poll_ms"] == 0

    # 真实下载仍然是原文件，不是解析后的文本。
    r = client.get(f"/api/chat/files/{queued['id']}", headers=auth(tok))
    assert r.status_code == 200
    assert r.content == body


def test_attachment_queue_idempotent_token_and_owner_isolation(client, admin_token):
    suffix = str(int(time.time() * 1000))[-6:]
    tok_a, _ = _make_user(client, admin_token, f"ui03i{suffix}")
    tok_b, _ = _make_user(client, admin_token, f"ui03j{suffix}")
    token = f"same-{suffix}"
    first = _upload(client, tok_a, "幂等.txt", b"first", "text/plain", token)
    again = _upload(client, tok_a, "幂等.txt", b"second-should-not-land", "text/plain", token)
    assert first["id"] == again["id"], (first, again)
    _wait_state(client, tok_a, first["id"], {"done", "failed"})

    r = client.get(f"/api/chat/files/{first['id']}/status", headers=auth(tok_b))
    assert r.status_code == 404, r.text
    r = client.delete(f"/api/chat/files/{first['id']}", headers=auth(tok_b))
    assert r.status_code == 409 and r.json()["code"] == "danger_confirmation_required"
    pv = client.post("/api/danger/preview", headers=auth(tok_b), json={
        "operation": "chat.file.delete", "target_id": str(first["id"]), "payload": {}})
    assert pv.status_code == 404, pv.text


def test_attachment_queue_failure_isolation_and_retry(client, admin_token, monkeypatch):
    from backend.services import attachments

    suffix = str(int(time.time() * 1000))[-6:]
    tok, _ = _make_user(client, admin_token, f"ui03r{suffix}")
    good_token = f"good-{suffix}"
    bad_token = f"bad-{suffix}"
    good = _upload(client, tok, "正常.txt", b"valid text", "text/plain", good_token)
    bad = _upload(client, tok, "坏文件.docx", b"not-a-real-docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", bad_token)

    done = _wait_state(client, tok, good["id"], {"done", "failed"})
    assert done["parse_state"] == "done", done
    failed = _wait_state(client, tok, bad["id"], {"done", "failed"})
    assert failed["parse_state"] == "failed", failed
    assert failed["parse_error"]
    assert "zip" not in failed["parse_error"].lower()
    assert "Office" in failed["parse_error"] or "损坏" in failed["parse_error"]
    assert failed["can_retry"] is True

    # 单项重试只重置这一项，并再次走真实解析入口；这里注入一次成功，验证状态机与路由。
    calls = {"n": 0}

    async def fake_reparse(row):
        calls["n"] += 1
        return {"ok": True, "chars": 4, "error": "", "text": "重试成功"}

    monkeypatch.setattr(attachments, "reparse", fake_reparse)
    r = client.post(f"/api/chat/files/{bad['id']}/reparse", headers=auth(tok))
    assert r.status_code == 200, r.text
    assert r.json()["parse_state"] in {"pending", "parsing", "done"}
    retried = _wait_state(client, tok, bad["id"], {"done", "failed"})
    assert retried["parse_state"] == "done", retried
    assert calls["n"] >= 1


def test_attachment_queue_delete_pending(client, admin_token):
    suffix = str(int(time.time() * 1000))[-6:]
    tok, _ = _make_user(client, admin_token, f"ui03d{suffix}")
    row = _upload(client, tok, "待删除.txt", b"delete me", "text/plain", f"del-{suffix}")
    r = client.delete(f"/api/chat/files/{row['id']}", headers=auth(tok))
    assert r.status_code == 409 and r.json()["code"] == "danger_confirmation_required"
    r = client.delete(f"/api/chat/files/{row['id']}/pending", headers=auth(tok))
    assert r.status_code == 200, r.text
    r = client.get(f"/api/chat/files/{row['id']}/status", headers=auth(tok))
    assert r.status_code == 404


def test_attachment_queue_schedule_deduplicates(client, admin_token, monkeypatch):
    """同一文件重复排队不会并发堆积解析任务。"""
    from backend.services import attachment_queue

    async def fake_run(file_id):
        await asyncio.sleep(0.2)

    monkeypatch.setattr(attachment_queue, "_run", fake_run)

    async def scenario():
        assert attachment_queue.schedule(999999) is True
        assert attachment_queue.schedule(999999) is False
        task = attachment_queue._tasks.get(999999)
        assert task is not None
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(scenario())
