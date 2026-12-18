"""UI-04-05 附件队列竞态、生成任务回收与跨会话隔离（走真实 HTTP 接口 + 真实 SQLite）。

覆盖任务书第八节：
- 附件上传并发（同一 client_token 并发只落一份）
- 删除与解析竞态（删除后不能被解析任务写回）
- 失败后重试
- 多文件并发解析互不串内容（跨会话/跨文件隔离）
- 长时间运行任务不会被「回收」误伤：recover() 只在启动时调用，且只动 pending/running
"""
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
    return r.json()["access_token"], 0


def _upload(client, tok: str, name: str, raw: bytes, mime: str, token: str = "") -> dict:
    r = client.post("/api/chat/files/queue", headers=auth(tok),
                    files={"file": (name, raw, mime)}, data={"client_token": token})
    assert r.status_code == 200, r.text
    return r.json()


def _wait(client, tok: str, file_id: int, wanted: set[str], timeout: float = 15) -> dict:
    deadline = time.time() + timeout
    last: dict = {}
    while time.time() < deadline:
        r = client.get(f"/api/chat/files/{file_id}/status", headers=auth(tok))
        if r.status_code == 404:
            return {"parse_state": "deleted", "_status": 404}
        assert r.status_code == 200, r.text
        last = r.json()
        if last.get("parse_state") in wanted:
            return last
        time.sleep(0.05)
    raise AssertionError(f"附件 {file_id} 未到 {wanted}，最后 {last}")


def test_same_client_token_concurrent_upload_lands_once(client, admin_token):
    suffix = str(int(time.time() * 1000))[-6:]
    tok, _ = _make_user(client, admin_token, f"ui05race{suffix}")
    payload = f"并发上传幂等 {suffix}".encode("utf-8")

    async def fire():
        # 两个请求几乎同时发出，模拟用户双击上传
        loop = asyncio.get_running_loop()
        futs = [
            loop.run_in_executor(None, lambda: _upload(
                client, tok, f"并发{suffix}.txt", payload, "text/plain", f"dup-{suffix}"))
            for _ in range(2)
        ]
        return await asyncio.gather(*futs)

    first, second = asyncio.run(fire())
    assert first["id"] == second["id"], (first, second)
    done = _wait(client, tok, first["id"], {"done", "failed"})
    assert done["parse_state"] == "done", done
    assert suffix in done["preview"]


def test_delete_during_parse_is_not_resurrected(client, admin_token):
    suffix = str(int(time.time() * 1000))[-6:]
    tok, _ = _make_user(client, admin_token, f"ui05del{suffix}")
    body = ("删除竞态测试正文 " + "填充内容 " * 4000).encode("utf-8")
    queued = _upload(client, tok, f"删除竞态{suffix}.txt", body, "text/plain", f"del-{suffix}")
    # 不等待解析，立刻删除
    legacy = client.delete(f"/api/chat/files/{queued['id']}", headers=auth(tok))
    assert legacy.status_code == 409 and legacy.json()["code"] == "danger_confirmation_required"
    r = client.delete(f"/api/chat/files/{queued['id']}/pending", headers=auth(tok))
    assert r.status_code in (200, 204), r.text
    # 再等足够久，确认解析任务没有把记录写回来
    time.sleep(1.5)
    r = client.get(f"/api/chat/files/{queued['id']}/status", headers=auth(tok))
    assert r.status_code == 404, r.text


def test_parse_failure_then_retry_is_isolated(client, admin_token):
    suffix = str(int(time.time() * 1000))[-6:]
    tok, _ = _make_user(client, admin_token, f"ui05fail{suffix}")
    broken = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n" + b"\x00" * 2048  # 结构坏掉的 PDF
    queued = _upload(client, tok, f"坏文件{suffix}.pdf", broken, "application/pdf",
                     f"bad-{suffix}")
    first = _wait(client, tok, queued["id"], {"done", "failed"})
    assert first["parse_state"] == "failed", first
    assert first["parse_error"], first
    assert first["can_retry"] is True

    r = client.post(f"/api/chat/files/{queued['id']}/reparse", headers=auth(tok))
    assert r.status_code == 200, r.text
    again = _wait(client, tok, queued["id"], {"done", "failed"})
    assert again["parse_state"] == "failed", again
    # 失败只影响自己：同一个用户再传一个正常文件仍然成功
    good = _upload(client, tok, f"正常{suffix}.txt", f"正常内容 {suffix}".encode(),
                   "text/plain", f"good-{suffix}")
    ok = _wait(client, tok, good["id"], {"done", "failed"})
    assert ok["parse_state"] == "done", ok


def test_parallel_parses_do_not_mix_content(client, admin_token):
    suffix = str(int(time.time() * 1000))[-6:]
    tok, _ = _make_user(client, admin_token, f"ui05par{suffix}")
    files = []
    for i in range(5):
        body = f"并发文件编号 {i} 唯一标记 marker-{suffix}-{i}".encode("utf-8")
        files.append((i, _upload(client, tok, f"并发{i}-{suffix}.txt", body, "text/plain",
                                 f"par-{suffix}-{i}")))
    for i, item in files:
        got = _wait(client, tok, item["id"], {"done", "failed"})
        assert got["parse_state"] == "done", (i, got)
        assert f"marker-{suffix}-{i}" in got["preview"], (i, got["preview"])
        for j, _ in files:
            if j != i:
                assert f"marker-{suffix}-{j}" not in got["preview"], (i, j, got["preview"])


def test_gen_jobs_recover_only_touches_unfinished(client, admin_token):
    """recover() 只在启动时调用：只把 pending/running 收成 failed，已完成的不动。

    长时间运行的任务之所以不会被误伤，是因为运行期不再调用 recover()；
    这条用真实数据库验证 recover() 的作用域，避免以后有人把它挪进定时任务。
    """
    import asyncio as aio

    from backend.db import execute, fetch_one
    from backend.services import gen_jobs

    now = time.time()
    rows = {
        "run": ("running", now),
        "pend": ("pending", now),
        "done": ("done", now),
        "fail": ("failed", now - 10),
    }
    ids: dict[str, str] = {}
    for key, (status, ts) in rows.items():
        job_id = f"ui0405-{key}-{int(now * 1000)}"
        aio.run(execute(
            "INSERT INTO gen_jobs(id, kind, prompt, status, stage, created_at) "
            "VALUES(?, 'image', ?, ?, '', ?)", (job_id, f"ui0405-{key}", status, ts)))
        ids[key] = job_id

    n = aio.run(gen_jobs.recover())
    assert n >= 2, n
    for key in ("run", "pend"):
        row = aio.run(fetch_one("SELECT status, error FROM gen_jobs WHERE id=?", (ids[key],)))
        assert row["status"] == "failed", (key, row)
        assert "服务重启" in (row["error"] or ""), (key, row)
    for key in ("done", "fail"):
        row = aio.run(fetch_one("SELECT status FROM gen_jobs WHERE id=?", (ids[key],)))
        assert row["status"] == rows[key][0], (key, row)