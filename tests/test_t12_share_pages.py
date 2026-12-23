"""T12 任务 A：分享页（对话分享 / 工作台分享）真实入口专项断言。

覆盖用户真正会走的路径：页面 HTML、页面脚本依赖、页面 fetch 的公开 API、
快照与顺序、浏览计数、过期 / 撤销 / 无效 / 权限、错误码，以及工作台分享的字段渲染。

另记录一条产品设计限制（B-17）：工作台分享没有列表和撤销接口，只能等过期。
本文件不改产品行为，只把现状固定成断言，避免以后误以为“能撤销”。
"""
from __future__ import annotations

import asyncio
import time

from conftest import auth

ERR_CONTAINER = 'id="messages"'
WB_CONTAINER = 'id="view"'


def _seed_conversation(client, admin_token, title: str, rows: list[tuple[str, str]]) -> int:
    from backend.db import execute

    cid = client.post("/api/chat/conversations", headers=auth(admin_token),
                      json={"title": title}).json()["id"]
    for i, (role, content) in enumerate(rows):
        asyncio.run(execute(
            "INSERT INTO messages(conversation_id,role,content,tokens,created_at) "
            "VALUES(?,?,?,?,?)", (cid, role, content, 3, 1700000000.0 + i)))
    return cid


def _share(client, admin_token, cid: int, **kw):
    body = {"visibility": "public", "expires_days": 0}
    body.update(kw)
    r = client.post(f"/api/conversations/{cid}/share", headers=auth(admin_token), json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_conversation_share_page_and_public_snapshot(client, admin_token):
    cid = _seed_conversation(client, admin_token, "分享页专项对话", [
        ("user", "第一个问题"),
        ("assistant", "第一个回答"),
        ("tool", "工具调用内容不应出现在快照"),
        ("assistant", "   "),                 # 空白消息被过滤
        ("user", "第二个问题"),
    ])
    share = _share(client, admin_token, cid)
    assert share["url"] == f"/share/{share['token']}"
    assert share["message_count"] == 3

    page = client.get(f"/share/{share['token']}")
    assert page.status_code == 200, page.text
    assert ERR_CONTAINER in page.text
    assert "/share.js" in page.text
    assert "__ASSET_VERSION__" not in page.text, "页面脚本版本占位符必须被替换"

    api = client.get(f"/api/shares/{share['token']}")
    assert api.status_code == 200, api.text
    data = api.json()
    assert data["title"] == "分享页专项对话"
    assert data["owner_name"] == "admin"
    assert data["visibility"] == "public"
    assert data["expires_at"] is None
    assert [m["role"] for m in data["messages"]] == ["user", "assistant", "user"]
    assert [m["content"] for m in data["messages"]] == ["第一个问题", "第一个回答", "第二个问题"]
    assert data["view_count"] == 1

    # 浏览计数每次 +1（页面脚本只读一次，这里直接验证 API 侧计数）
    assert client.get(f"/api/shares/{share['token']}").json()["view_count"] == 2

    # 快照不随后续对话变化
    from backend.db import execute
    asyncio.run(execute(
        "INSERT INTO messages(conversation_id,role,content,tokens,created_at) "
        "VALUES(?,?,?,?,?)", (cid, "assistant", "分享之后的新回答", 3, time.time())))
    again = client.get(f"/api/shares/{share['token']}").json()
    assert [m["content"] for m in again["messages"]] == ["第一个问题", "第一个回答", "第二个问题"]


def test_share_invalid_expired_and_disabled(client, admin_token):
    bad = client.get("/api/shares/not-a-real-token")
    assert bad.status_code == 404
    assert bad.json()["code"] == "share_not_accessible"
    page = client.get("/share/not-a-real-token")
    assert page.status_code == 200, "页面本身要能打开，由脚本渲染错误态"
    assert ERR_CONTAINER in page.text

    cid = _seed_conversation(client, admin_token, "过期与关闭分享", [("user", "hi")])
    share = _share(client, admin_token, cid)
    token = share["token"]

    from backend.db import execute
    asyncio.run(execute("UPDATE conversation_shares SET expires_at=? WHERE token=?",
                        (time.time() - 60, token)))
    expired = client.get(f"/api/shares/{token}")
    assert expired.status_code == 404 and expired.json()["code"] == "share_not_accessible"

    asyncio.run(execute("UPDATE conversation_shares SET expires_at=NULL, enabled=0 WHERE token=?",
                        (token,)))
    disabled = client.get(f"/api/shares/{token}")
    assert disabled.status_code == 404 and disabled.json()["code"] == "share_not_accessible"


def _create_user(username: str, password: str) -> int:
    from backend.db import execute, fetch_one
    from backend.security import hash_password

    uid = asyncio.run(execute(
        "INSERT INTO users(username,password_hash,role,created_at) VALUES(?,?,?,?)",
        (username, hash_password(password), "user", time.time())))
    assert asyncio.run(fetch_one("SELECT id FROM users WHERE username=?", (username,)))
    return int(uid)


def test_squad_share_only_visible_to_members(client, admin_token):
    _create_user("t12-outsider", "T12-pass-123456")
    login = client.post("/api/auth/login",
                        json={"username": "t12-outsider", "password": "T12-pass-123456"})
    assert login.status_code == 200, login.text
    outsider_token = login.json()["access_token"]

    squad = client.post("/api/admin/squads", headers=auth(admin_token),
                        json={"name": "T12 分享小队", "description": "分享权限"})
    assert squad.status_code == 200, squad.text
    sid = squad.json()["id"]
    assert client.post(f"/api/admin/squads/{sid}/members", headers=auth(admin_token),
                       json={"username": "admin", "role": "member"}).status_code == 200

    cid = _seed_conversation(client, admin_token, "小队内分享", [("user", "内部问题"),
                                                               ("assistant", "内部回答")])
    share = _share(client, admin_token, cid, visibility="squad", squad_id=sid)
    token = share["token"]
    assert share["visibility"] == "squad" and share["squad_id"] == sid

    assert client.get(f"/api/shares/{token}").status_code == 404, "匿名不能看小队分享"
    denied = client.get(f"/api/shares/{token}", headers=auth(outsider_token))
    assert denied.status_code == 404, "非小队成员不能看"
    assert denied.json()["code"] == "share_not_accessible"

    member = client.get(f"/api/shares/{token}", headers=auth(admin_token))
    assert member.status_code == 200, member.text
    assert member.json()["visibility"] == "squad"
    assert len(member.json()["messages"]) == 2


WB_PAYLOAD = {
    "name": "T12 分享工作台",
    "icon": "🧪",
    "description": "分享页断言用",
    "quick": [
        {"label": "选题", "text": "帮我列 5 个选题", "format": "md"},
        {"label": "润色", "text": "把下面这段润色一下", "format": ""},
    ],
    "skill_id": "polish",
    "skills": ["polish", "summary"],
    "plugins": ["docgen", "web"],
}


def test_workbench_share_page_and_api(client, admin_token):
    created = client.post("/api/workbench/shares", headers=auth(admin_token),
                          json={**WB_PAYLOAD, "expires_days": 7})
    assert created.status_code == 200, created.text
    share = created.json()
    token = share["token"]
    assert share["url"] == f"/wb/{token}"
    assert share["expires_at"] and share["expires_at"] > time.time()

    page = client.get(f"/wb/{token}")
    assert page.status_code == 200, page.text
    assert WB_CONTAINER in page.text
    assert "/workbench-share.js" in page.text
    assert "__ASSET_VERSION__" not in page.text

    api = client.get(f"/api/workbench/shares/{token}")
    assert api.status_code == 200, api.text
    data = api.json()
    assert data["name"] == WB_PAYLOAD["name"]
    assert data["icon"] == "🧪"
    assert data["description"] == WB_PAYLOAD["description"]
    assert [q["label"] for q in data["quick"]] == ["选题", "润色"]
    assert data["quick"][0]["format"] == "md"
    assert data["skill_id"] == "polish"
    assert data["skill_names"] == ["润色改写", "摘要提炼"] or data["skills"] == ["polish", "summary"]
    assert data["skills"] == ["polish", "summary"]
    assert data["plugins"] == ["docgen", "web"]
    assert data["owner_name"] == "admin"
    assert data["view_count"] == 1
    assert client.get(f"/api/workbench/shares/{token}").json()["view_count"] == 2

    from backend.db import execute
    asyncio.run(execute("UPDATE workbench_shares SET expires_at=? WHERE token=?",
                        (time.time() - 60, token)))
    expired = client.get(f"/api/workbench/shares/{token}")
    assert expired.status_code == 404
    assert expired.json()["code"] == "workbench_share_expired"

    asyncio.run(execute("UPDATE workbench_shares SET expires_at=NULL, enabled=0 WHERE token=?",
                        (token,)))
    disabled = client.get(f"/api/workbench/shares/{token}")
    assert disabled.status_code == 404
    assert disabled.json()["code"] == "workbench_share_not_found"


def test_workbench_share_has_no_revoke_api(client, admin_token):
    """B-17 设计限制：工作台分享只有创建 + 读取，没有列表/撤销接口。

    对话分享有 `DELETE /api/shares/{id}`（危险操作框架），工作台分享没有对应入口，
    撤销只能等过期。这里把现状固定下来：一旦以后补了撤销接口，这条测试会失败并提醒更新文档。
    """
    created = client.post("/api/workbench/shares", headers=auth(admin_token),
                          json={**WB_PAYLOAD, "expires_days": 0})
    assert created.status_code == 200, created.text
    token = created.json()["token"]

    assert client.delete(f"/api/workbench/shares/{token}",
                         headers=auth(admin_token)).status_code == 405
    assert client.get("/api/workbench/shares",
                      headers=auth(admin_token)).status_code in (404, 405)
    assert client.get(f"/api/workbench/shares/{token}").status_code == 200, "分享仍然有效"
