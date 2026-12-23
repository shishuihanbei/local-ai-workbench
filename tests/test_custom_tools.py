"""自定义 HTTP 工具：登记、校验、试跑、agent 分发与图片回填。"""
from __future__ import annotations

import asyncio
import json

from backend.services import agent, custom_tools
from tests.conftest import auth, run_danger


def test_migration_creates_table_with_templates(client):
    from backend.db import fetch_all

    rows = asyncio.run(fetch_all("SELECT * FROM custom_tools ORDER BY sort,id"))
    names = [r["name"] for r in rows]
    assert {"generate_image", "comfyui_text2image"} <= set(names)
    # 模板默认不启用，管理员确认地址后才打开
    assert all(r["enabled"] == 0 for r in rows if r["builtin"] == 1)


def test_validate_rejects_bad_input():
    base = {"name": "draw", "url": "http://127.0.0.1:8188/prompt", "headers": "{}",
            "params_schema": '{"type":"object","properties":{}}', "timeout": 20}
    assert custom_tools.validate(base) == ""
    assert "工具名" in custom_tools.validate({**base, "name": "1draw"})
    assert "http" in custom_tools.validate({**base, "url": "ftp://x/y"})
    assert "请求方法" in custom_tools.validate({**base, "method": "TRACE"})
    assert "请求头" in custom_tools.validate({**base, "headers": "[1,2]"})
    assert "参数表" in custom_tools.validate({**base, "params_schema": '{"type":"string"}'})
    assert "超时" in custom_tools.validate({**base, "timeout": 0})


def test_body_template_escapes_quotes():
    body = custom_tools._fill('{"prompt":"{{prompt}}"}', {"prompt": '一只猫 "很" 乖\n谢谢'})
    assert json.loads(body)["prompt"] == '一只猫 "很" 乖\n谢谢'


def test_collect_images_from_common_payloads():
    payload = {"data": [{"url": "http://x/a.png"}, {"b64_json": "A" * 40}],
               "note": "http://x/page.html", "inline": "data:image/png;base64,zzz"}
    images = custom_tools.collect_images(payload)
    assert "http://x/a.png" in images
    assert images[1].startswith("data:image/png;base64,")
    assert any(u.startswith("data:image/png;base64,zzz") for u in images)
    assert not any("page.html" in u for u in images)


def test_admin_crud_and_agent_dispatch(client, admin_token):
    body = {
        "name": "pytest_draw", "title": "测试出图", "description": "返回一段文本",
        "method": "POST", "url": "http://127.0.0.1:9/none",
        "headers": "{}", "params_schema": '{"type":"object","properties":{"prompt":{"type":"string"}}}',
        "body_template": '{"prompt":"{{prompt}}"}', "timeout": 5,
        "allow_hosts": "127.0.0.1", "enabled": True, "sort": 99,
    }
    r = client.post("/api/admin/tools", headers=auth(admin_token), json=body)
    assert r.status_code == 200, r.text
    tid = r.json()["item"]["id"]

    # 重名被拒
    r = client.post("/api/admin/tools", headers=auth(admin_token), json=body)
    assert r.status_code == 400 and "同名" in r.json()["detail"]

    items = client.get("/api/admin/tools", headers=auth(admin_token)).json()["items"]
    row = next(it for it in items if it["id"] == tid)
    assert row["enabled"] is True

    # 启用态工具会进 agent 工具清单
    tools = agent.build_tools({"cfg": {}, "body": {}, "custom_tools": [row]})
    names = [t["function"]["name"] for t in tools]
    assert "pytest_draw" in names
    # 停用后不在名单里（由调用方只传启用项，这里验证 tool_def 输出结构）
    tool = next(t for t in tools if t["function"]["name"] == "pytest_draw")
    assert tool["function"]["parameters"]["type"] == "object"

    r = client.patch(f"/api/admin/tools/{tid}", headers=auth(admin_token), json={"enabled": False})
    assert r.status_code == 200 and r.json()["item"]["enabled"] is False
    r = client.delete(f"/api/admin/tools/{tid}", headers=auth(admin_token))
    assert r.status_code == 409
    r = run_danger(client, auth(admin_token), "admin.tool.delete", tid)
    assert r.status_code == 200
    assert all(it["id"] != tid for it in client.get("/api/admin/tools", headers=auth(admin_token)).json()["items"])


def test_agent_execute_custom_tool_returns_images(monkeypatch):
    row = {"name": "fake_draw", "method": "POST", "url": "http://127.0.0.1:9/x",
           "timeout": 5, "enabled": True}
    calls = {}

    async def fake_call(spec, args):
        calls["args"] = args
        return {"ok": True, "text": "HTTP 200，耗时 12 毫秒", "images": ["http://x/a.png", ""]}

    monkeypatch.setattr(custom_tools, "call", fake_call)
    ctx = {"custom_tools": [row], "cfg": {}, "body": {}}
    result = asyncio.run(agent._execute_tool("fake_draw", {"prompt": "猫"}, ctx))
    assert result["ok"] is True
    assert result["images"] == ["http://x/a.png"]
    assert calls["args"] == {"prompt": "猫"}


def test_agent_unknown_tool_still_errors(client):
    result = asyncio.run(agent._execute_tool("no_such_tool", {}, {"custom_tools": [], "cfg": {}, "body": {}}))
    assert result["ok"] is False and "未知工具" in result["text"]


def test_chat_truncate_removes_later_messages(client, admin_token):
    """编辑重发依赖 truncate：删掉指定用户消息及其之后全部消息。"""
    headers = auth(admin_token)
    r = client.post("/api/chat/conversations", headers=headers, json={"title": "pytest truncate"})
    cid = r.json()["item"]["id"] if "item" in r.json() else r.json()["id"]
    # 直接落两条消息，避免真的跑模型
    from backend.db import execute

    asyncio.run(execute("INSERT INTO messages(conversation_id,role,content,created_at) VALUES(?,?,?,?)",
                        (cid, "user", "旧问题", 1)))
    mid = asyncio.run(custom_tools.fetch_one(
        "SELECT id FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT 1", (cid,)))["id"]
    asyncio.run(execute("INSERT INTO messages(conversation_id,role,content,created_at) VALUES(?,?,?,?)",
                        (cid, "assistant", "旧回答", 2)))
    r = client.post(f"/api/chat/conversations/{cid}/truncate", headers=headers, json={"message_id": mid})
    assert r.status_code == 409 and r.json()["code"] == "danger_confirmation_required"
    r = run_danger(client, headers, "chat.message.truncate", f"{cid}:{mid}")
    assert r.status_code == 200, r.text
    left = client.get(f"/api/chat/conversations/{cid}/messages", headers=headers).json()["items"]
    assert [m["role"] for m in left] == []
    old = client.delete(f"/api/chat/conversations/{cid}", headers=headers)
    assert old.status_code == 409 and old.json()["code"] == "danger_confirmation_required"
    assert run_danger(client, headers, "chat.conversation.delete", str(cid)).status_code == 200


def test_cache_image_saves_locally_and_serves(client, admin_token):
    """外链会过期，工具出的图必须先落本机，再从站内地址回填。"""
    import base64
    from pathlib import Path

    from backend.config import TOOL_IMAGE_DIR

    raw = b"\x89PNG\r\n\x1a\npytest"
    data = "data:image/png;base64," + base64.b64encode(raw).decode()
    saved = asyncio.run(custom_tools.cache_image(None, data))
    assert saved and saved.startswith("/api/files/tool-images/")
    name = saved.rsplit("/", 1)[-1]
    assert (Path(TOOL_IMAGE_DIR) / name).read_bytes() == raw

    r = client.get(saved, headers=auth(admin_token))
    assert r.status_code == 200 and r.content == raw
    assert "nosniff" in r.headers.get("x-content-type-options", "")
    # 只认内容哈希文件名，挡目录穿越
    assert client.get("/api/files/tool-images/../config.json",
                      headers=auth(admin_token)).status_code == 404


def test_comfy_prompt_polls_history_and_caches(monkeypatch):
    """ComfyUI 的 /prompt 只回 prompt_id，图要去 /history 里取并落到本地。"""
    import json
    from pathlib import Path

    import httpx

    from backend.config import TOOL_IMAGE_DIR

    raw = b"\xff\xd8\xff\xe0pytest-jpeg"
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.url.path}?{request.url.query.decode()}")
        if request.url.path == "/prompt":
            assert json.loads(request.content.decode())["prompt"]["6"]["inputs"]["text"] == "一只猫"
            return httpx.Response(200, json={"prompt_id": "pid-1", "number": 1})
        if request.url.path == "/history/pid-1":
            return httpx.Response(200, json={"pid-1": {"outputs": {"9": {"images": [
                {"filename": "wb_0001.png", "subfolder": "", "type": "output"},
            ]}}}})
        if request.url.path == "/view":
            return httpx.Response(200, content=raw, headers={"content-type": "image/jpeg"})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    original = httpx.AsyncClient

    class Client(original):
        def __init__(self, *a, **kw):
            kw["transport"] = transport
            super().__init__(*a, **kw)

    monkeypatch.setattr(custom_tools.httpx, "AsyncClient", Client)
    row = {"name": "comfy", "method": "POST", "url": "http://127.0.0.1:8188/prompt",
           "headers": "{}", "timeout": 5, "allow_hosts": "",
           "body_template": custom_tools.BUILTIN[1]["body_template"]}
    result = asyncio.run(custom_tools.call(row, {"prompt": "一只猫", "negative": ""}))
    assert result["ok"] is True
    assert result["images"] and result["images"][0].startswith("/api/files/tool-images/")
    name = result["images"][0].rsplit("/", 1)[-1]
    assert (Path(TOOL_IMAGE_DIR) / name).read_bytes() == raw
    assert "已缓存到本机" in result["text"] and "任务结果轮询" in result["text"]
    assert any(s.startswith("/history/pid-1") for s in seen)
    assert any(s.startswith("/view?") and "filename=wb_0001.png" in s for s in seen)


def test_comfy_base_only_accepts_prompt_endpoint():
    assert custom_tools._comfy_base("http://127.0.0.1:8188/prompt") == "http://127.0.0.1:8188"
    assert custom_tools._comfy_base("http://nas:8188/api/prompt/") == "http://nas:8188/api"
    assert custom_tools._comfy_base("http://nas:8188/history") == ""


def test_frontend_wires_tool_images_and_actions():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    msgs = (root / "frontend" / "messages.js").read_text(encoding="utf-8")
    assert "msg-tool-images" in msgs and "appendToolImages" in msgs
    assert "data-tts" in msgs and "playAssistantSpeech" in msgs
    assert "data-edit-msg" in msgs and "startEditUserMessage" in msgs
    convs = (root / "frontend" / "conversations.js").read_text(encoding="utf-8")
    assert "tool_images" in convs and "message_id" in convs
    console = (root / "backend" / "console" / "index.html").read_text(encoding="utf-8")
    assert 'data-tab="tools"' in console and "pane-tools" in console