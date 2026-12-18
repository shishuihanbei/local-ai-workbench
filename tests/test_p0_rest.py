"""0.10.9.0 P0 剩余项：会话置顶/分组/批量删除、会话内上下文估算、续写、一键诊断。

- 置顶 / 时间分组 / 批量删除：后端接口与前端渲染同时断言
- 3.1.4 上下文用量：/api/chat/context 按最近消息 + 草稿估算
- 3.1.6 续写：cont=true 不插入新的用户消息，且要求上一条是助手回答
- 3.6.1 一键诊断：/api/admin/diagnose 返回分组检查项与汇总
"""
from __future__ import annotations

import asyncio
import time

import pytest
from fastapi.testclient import TestClient

from backend.db import execute, fetch_all, fetch_one
from tests.conftest import run_danger


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


def _make_user(client: TestClient, admin_token: str, name: str) -> tuple[str, int]:
    r = client.post("/api/users", headers=auth(admin_token), json={
        "username": name, "password": "Pytest-pass-2026", "role": "user"})
    assert r.status_code == 200, r.text
    r = client.post("/api/auth/login", json={
        "username": name, "password": "Pytest-pass-2026"})
    assert r.status_code == 200, r.text
    uid = asyncio.run(fetch_one("SELECT id FROM users WHERE username=?", (name,)))["id"]
    return r.json()["access_token"], int(uid)


def _seed_conv(uid: int, title: str, messages: list[tuple[str, str]]) -> int:
    now = time.time()

    async def _go() -> int:
        cid = await execute(
            "INSERT INTO conversations(user_id,title,created_at,updated_at) VALUES(?,?,?,?)",
            (uid, title, now, now))
        for role, content in messages:
            await execute(
                "INSERT INTO messages(conversation_id,role,content,tokens,meta,created_at) "
                "VALUES(?,?,?,?,?,?)", (cid, role, content, len(content) // 3, None, now))
        return int(cid)

    return asyncio.run(_go())


# ---------------------------------------------------------------- 3.1.2 会话
def test_pin_conversation_and_list_order(client: TestClient, admin_token):
    suffix = str(int(time.time() * 1000))[-6:]
    tok, uid = _make_user(client, admin_token, f"pin{suffix}")
    cid_old = _seed_conv(uid, "旧的会话", [("user", "你好")])
    cid_new = _seed_conv(uid, "新的会话", [("user", "在吗")])

    r = client.patch(f"/api/chat/conversations/{cid_old}", headers=auth(tok),
                     json={"pinned": True})
    assert r.status_code == 200, r.text
    assert r.json()["pinned"] is True

    r = client.get("/api/chat/conversations", headers=auth(tok))
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    # 置顶优先于时间排序：最旧的会话排到最前
    assert int(items[0]["id"]) == cid_old
    assert int(items[0]["pinned"]) == 1

    r = client.patch(f"/api/chat/conversations/{cid_old}", headers=auth(tok),
                     json={"pinned": False})
    assert r.status_code == 200, r.text
    r = client.get("/api/chat/conversations", headers=auth(tok))
    items = r.json()["items"]
    assert int(items[0]["id"]) == cid_new


def test_batch_delete_only_own_conversations(client: TestClient, admin_token):
    suffix = str(int(time.time() * 1000))[-6:]
    tok_a, uid_a = _make_user(client, admin_token, f"bdA{suffix}")
    tok_b, uid_b = _make_user(client, admin_token, f"bdB{suffix}")
    mine = [_seed_conv(uid_a, "待删 1", [("user", "a1")]),
            _seed_conv(uid_a, "待删 2", [("user", "a2")]),
            _seed_conv(uid_a, "保留", [("user", "a3")])]
    other = _seed_conv(uid_b, "别人的", [("user", "b1")])

    r = client.post("/api/chat/conversations/batch-delete", headers=auth(tok_a),
                    json={"ids": mine[:2] + [other]})
    assert r.status_code == 409 and r.json()["code"] == "danger_confirmation_required"
    r = run_danger(client, auth(tok_a), "chat.conversations.batch_delete", "",
                   {"ids": mine[:2] + [other]})
    assert r.status_code == 200, r.text
    assert r.json()["deleted"] == 2

    left = asyncio.run(fetch_all(
        "SELECT id FROM conversations WHERE user_id=? ORDER BY id", (uid_a,)))
    assert [int(x["id"]) for x in left] == [mine[2]]
    still = asyncio.run(fetch_one("SELECT id FROM conversations WHERE id=?", (other,)))
    assert still is not None
    assert asyncio.run(fetch_one(
        "SELECT COUNT(*) AS c FROM messages WHERE conversation_id=?", (mine[0],)))["c"] == 0


def test_frontend_conversation_groups_and_find():
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent
    conv = (root / "frontend" / "conversations.js").read_text(encoding="utf-8")
    html = (root / "frontend" / "index.html").read_text(encoding="utf-8")
    for token in ["convBucket", "convItemHtml", "toggleConvManage", "toggleConvPick",
                  "deleteSelectedConversations", "openMsgFind", "msgFindStep"]:
        assert token in conv, token
    for token in ["convBulk", "msgFindBtn", "msgFind", "convManageBtn", "i-pin"]:
        assert token in html, token


# --------------------------------------------------------- 3.1.4 上下文用量
def test_context_endpoint_estimates_usage(client: TestClient, admin_token):
    suffix = str(int(time.time() * 1000))[-6:]
    tok, uid = _make_user(client, admin_token, f"ctx{suffix}")
    cid = _seed_conv(uid, "上下文测试", [
        ("user", "请写一段关于数据库迁移的说明。"),
        ("assistant", "好的，迁移是指把表结构变更按版本顺序执行。"),
    ])

    r = client.get(f"/api/chat/context?cid={cid}", headers=auth(tok))
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ctx"] >= 1024
    assert d["used"] > 0
    assert 0 <= d["percent"] <= 100
    assert d["window"] == 20

    # 草稿也会计入
    r = client.get(f"/api/chat/context?cid={cid}&draft=再补充一段更长的草稿内容" , headers=auth(tok))
    assert r.json()["used"] >= d["used"]

    # 别人的会话：404
    tok_other, _ = _make_user(client, admin_token, f"ctxB{suffix}")
    r = client.get(f"/api/chat/context?cid={cid}", headers=auth(tok_other))
    assert r.status_code == 404


# --------------------------------------------------------------- 3.1.6 续写
def test_continue_requires_previous_answer(client: TestClient, admin_token):
    suffix = str(int(time.time() * 1000))[-6:]
    tok, uid = _make_user(client, admin_token, f"cont{suffix}")
    cid = _seed_conv(uid, "续写测试", [("user", "写个开头")])
    messages = asyncio.run(fetch_all(
        "SELECT COUNT(*) AS c FROM messages WHERE conversation_id=?", (cid,)))
    assert messages[0]["c"] == 1

    # 最后一条是用户消息时不能续写
    r = client.post("/api/chat/stream", headers=auth(tok), json={
        "message": "继续", "conversation_id": cid, "cont": True})
    assert r.status_code in (400, 422), r.text[:200]

    # 有助手回答后放行，且不会插入新的用户消息
    asyncio.run(execute(
        "INSERT INTO messages(conversation_id,role,content,tokens,meta,created_at) "
        "VALUES(?,?,?,?,?,?)", (cid, "assistant", "从前有座山。", 8, None, time.time())))
    before = asyncio.run(fetch_one(
        "SELECT COUNT(*) AS c FROM messages WHERE conversation_id=?", (cid,)))["c"]
    with client.stream("POST", "/api/chat/stream", headers=auth(tok), json={
            "message": "继续", "conversation_id": cid, "cont": True}) as resp:
        assert resp.status_code == 200
        for _ in resp.iter_lines():
            break
    after = asyncio.run(fetch_one(
        "SELECT COUNT(*) AS c FROM messages WHERE conversation_id=?", (cid,)))["c"]
    roles = asyncio.run(fetch_all(
        "SELECT role FROM messages WHERE conversation_id=? ORDER BY id", (cid,)))
    assert before == 2
    # 续写不新增用户消息：要么只多一条助手消息，要么流被中断后仍是 2 条
    assert after in (2, 3)
    assert [x["role"] for x in roles[:2]] == ["user", "assistant"]


# ------------------------------------------------------------ 3.6.1 一键诊断
def test_diagnose_returns_grouped_checks(client: TestClient, admin_token):
    r = client.get("/api/admin/diagnose", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    d = r.json()
    assert isinstance(d["items"], list) and d["items"]
    groups = {x["group"] for x in d["items"]}
    for need in ["数据库", "磁盘", "服务", "模型", "GPU", "配置"]:
        assert need in groups, need
    gpu = [x for x in d["items"] if x["group"] == "GPU"]
    assert any(x["label"] == "运行时后端" for x in gpu)
    # 没有引擎登记预留时说清楚「没人占」，不留空白
    assert any(x["label"] in ("显存预留",) or x["label"].startswith("预留 · ") for x in gpu)
    for it in d["items"]:
        assert it["status"] in ("ok", "warn", "fail"), it
        assert it["label"] and isinstance(it["detail"], str)
    s = d["summary"]
    assert s["total"] == len(d["items"])
    assert s["ok"] + s["warn"] + s["fail"] == s["total"]
    assert s["worst"] in ("ok", "warn", "fail")
    # 迁移完整性必须通过
    mig = next(x for x in d["items"] if x["label"] == "迁移完整")
    assert mig["status"] == "ok"


def test_diagnose_lists_gpu_reservation(client: TestClient, admin_token):
    """有引擎登记预留时，诊断 GPU 分组要列出占用方、金额与占比。"""
    from backend.services import gpu_memory

    gpu_memory.clear_reservations()
    gpu_memory.reserve("qwen2.5:0.5b", "gpu0", 752, note="9 层 · vulkan")
    try:
        r = client.get("/api/admin/diagnose", headers=auth(admin_token))
        assert r.status_code == 200, r.text
        rows = [x for x in r.json()["items"]
                if x["group"] == "GPU" and x["label"].startswith("预留 · ")]
        assert rows, "登记了预留却没出现在诊断里"
        row = next(x for x in rows if "qwen2.5:0.5b" in x["label"])
        assert "gpu0" in row["detail"] and "752MB" in row["detail"]
        assert "9 层" in row["detail"]
    finally:
        gpu_memory.clear_reservations()


def test_diagnose_requires_admin(client: TestClient, admin_token):
    suffix = str(int(time.time() * 1000))[-6:]
    tok, _ = _make_user(client, admin_token, f"diag{suffix}")
    r = client.get("/api/admin/diagnose", headers=auth(tok))
    assert r.status_code in (401, 403)


def test_frontend_diagnose_panel_wired():
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent
    html = (root / "backend" / "console" / "index.html").read_text(encoding="utf-8")
    assert 'id="pane-diagnose"' in html
    assert 'data-tab="diagnose"' in html
    assert "panels/diagnose.js" in html
    panel = (root / "backend" / "console" / "panels" / "diagnose.js").read_text(encoding="utf-8")
    for token in ["runDiagnose", "renderDiagnose", "/api/admin/diagnose"]:
        assert token in panel, token
    tabs = (root / "backend" / "console" / "tabs.js").read_text(encoding="utf-8")
    assert "loadDiagnosePage" in tabs


# ------------------------------------------------- 3.2.4 工具试跑面板（P0 小项）
def test_tool_try_masks_secret_headers():
    from backend.services.custom_tools import mask_headers
    masked = mask_headers({
        "Authorization": "Bearer abcdefghijklmnop",
        "X-API-Key": "sk-1234567890",
        "X-Trace": "trace-1",
    })
    assert masked["Authorization"].startswith("****")
    assert masked["Authorization"].endswith("mnop")
    assert masked["X-API-Key"].startswith("****")
    assert masked["X-Trace"] == "trace-1"
    # 空头不能炸
    assert mask_headers({}) == {}


def test_tool_test_run_reports_request_shape(client: TestClient, admin_token):
    # 缺必填时直接返回校验错误，不发请求（不依赖外网）
    r = client.post("/api/admin/tools/test", headers=auth(admin_token), json={
        "spec": {"name": "", "url": ""}, "args": {}})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ok"] is False
    assert d["polls"] == 0
    assert "request" not in d


def test_console_tool_try_wired():
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent
    panel = (root / "backend" / "console" / "panels" / "tools.js").read_text(encoding="utf-8")
    for token in ["data-tool-try", "轮询", "请求头：", "入参：", "polls"]:
        assert token in panel, token
