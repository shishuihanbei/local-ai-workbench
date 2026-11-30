"""API Key 只暴露已就绪的本地模型；API 直连模型不当作已下载副本。"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from backend.config import DB_PATH, load_config
from backend.routers import openai_api
from backend.services import platform_models, routing
from tests.conftest import auth


def _db():
    return sqlite3.connect(str(DB_PATH))


def _insert_model(key: str, total: int = 100000, complete: bool = False):
    path = Path(load_config()["models_dir"]) / f"{key}.gguf"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * (total if complete else 10))
    with _db() as db:
        db.execute(
            "INSERT OR REPLACE INTO models(key,label,family,note,filename,total_bytes,repo,fit,"
            "sort,category,engine,homepage,installable) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (key, key, "测试", "API Key 测试", path.name, total, "", "unknown", 999,
             "text", "llama.cpp", "", 1),
        )
    return path


def _cleanup(key: str):
    with _db() as db:
        db.execute("DELETE FROM models WHERE key=?", (key,))
    path = Path(load_config()["models_dir"]) / f"{key}.gguf"
    path.unlink(missing_ok=True)
    path.with_name(path.name + ".part").unlink(missing_ok=True)


def _api_key(client, admin_token) -> str:
    return client.post("/api/api-keys", headers=auth(admin_token),
                       json={"name": "pytest-model-scope"}).json()["key"]


def test_v1_models_lists_only_downloaded_local_and_cloud_api(client, admin_token):
    key = "pytest-api-ready"
    path = _insert_model(key, complete=True)
    missing = "pytest-api-missing"
    _insert_model(missing, complete=False)
    provider_name = "pytest-cloud"
    try:
        client.post("/api/admin/providers", headers=auth(admin_token), json={
            "name": provider_name, "kind": "openai",
            "base_url": "https://api.example.com/v1", "api_key": "sk-test",
            "models": "cloud-chat", "enabled": True,
        })
        token = _api_key(client, admin_token)
        r = client.get("/v1/models", headers={"Authorization": "Bearer " + token})
        assert r.status_code == 200, r.text
        rows = {m["id"]: m["owned_by"] for m in r.json()["data"]}
        assert key in rows, "完整下载的本地模型应可用"
        assert missing not in rows, "没下完的本地模型不能冒充可用模型"
        assert rows["cloud-chat"] == provider_name, "API Key 直连模型仍应可用"

        # 有些客户端把“测试连接/刷新模型”发成 POST，不能因此 405 整轮失败。
        rp = client.post("/v1/models", headers={"Authorization": "Bearer " + token},
                         json={})
        assert rp.status_code == 200, rp.text
        assert {m["id"] for m in rp.json()["data"]} == set(rows)
    finally:
        with _db() as db:
            db.execute("DELETE FROM providers WHERE name=?", (provider_name,))
        _cleanup(key)
        _cleanup(missing)


def test_chat_with_undownloaded_local_model_refuses_without_pulling(client, admin_token):
    key = "pytest-api-no-pull"
    _insert_model(key, complete=False)
    try:
        token = _api_key(client, admin_token)
        r = client.post("/v1/chat/completions",
                        headers={"Authorization": "Bearer " + token},
                        json={"model": key, "messages": [{"role": "user", "content": "你好"}]})
        assert r.status_code == 400, r.text
        body = r.json()
        assert body["error"]["code"] == "model_not_downloaded"
        assert "不会自动拉取" in body["error"]["message"]
    finally:
        _cleanup(key)


class _NoAuthUpstream(BaseHTTPRequestHandler):
    seen_auth: list[str | None] = []
    seen_payloads: list[dict] = []

    def log_message(self, *args):
        return

    def do_POST(self):
        length = int(self.headers.get("content-length") or 0)
        payload = json.loads(self.rfile.read(length) or b"{}")
        type(self).seen_auth.append(self.headers.get("Authorization"))
        type(self).seen_payloads.append(payload)
        if payload.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            for text in ("收", "到"):
                chunk = {"id": "chatcmpl-noauth", "object": "chat.completion.chunk",
                         "model": "fake-local",
                         "choices": [{"index": 0, "delta": {"content": text}}]}
                self.wfile.write(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            return
        raw = json.dumps({
            "id": "chatcmpl-noauth", "object": "chat.completion", "model": "fake-local",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "收到"},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 2, "completion_tokens": 2},
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def test_direct_upstream_without_key_omits_authorization(client, admin_token, monkeypatch):
    """本地上游没配 key 时不能发 `Authorization: Bearer `（空值会被 httpx 拒绝）。"""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _NoAuthUpstream)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]

    async def fake_resolve(body, cfg=None, user=None, messages=None):
        return {"base": f"http://127.0.0.1:{port}/v1", "key": "", "model": body.model,
                "provider": "local", "reason": "pytest"}

    monkeypatch.setattr(openai_api.routing, "resolve", fake_resolve)
    try:
        token = _api_key(client, admin_token)
        r = client.post("/v1/chat/completions",
                        headers={"Authorization": "Bearer " + token},
                        json={"model": "pytest-direct-upstream",
                              "messages": [{"role": "user", "content": "你好"}],
                              "stream": False})
        assert r.status_code == 200, r.text
        assert r.json()["choices"][0]["message"]["content"] == "收到"
        assert _NoAuthUpstream.seen_auth[-1] is None
    finally:
        server.shutdown()
        server.server_close()


def test_chat_clamps_oversized_max_tokens_instead_of_400(client, admin_token, monkeypatch):
    """模型元数据里的 16384/128000 不能直接变成 400；应夹到 8192 继续调用。"""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _NoAuthUpstream)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]

    async def fake_resolve(body, cfg=None, user=None, messages=None):
        return {"base": f"http://127.0.0.1:{port}/v1", "key": "", "model": body.model,
                "provider": "local", "reason": "pytest"}

    monkeypatch.setattr(openai_api.routing, "resolve", fake_resolve)
    try:
        token = _api_key(client, admin_token)
        r = client.post("/v1/chat/completions",
                        headers={"Authorization": "Bearer " + token},
                        json={"model": "pytest-direct-upstream",
                              "messages": [{"role": "user", "content": "你好"}],
                              "max_tokens": 16384, "stream": False})
        assert r.status_code == 200, r.text
        assert _NoAuthUpstream.seen_payloads[-1]["max_tokens"] == 8192
        assert openai_api._normalize_max_tokens(0) == 2048
        assert openai_api._normalize_max_tokens("128000") == 8192
    finally:
        server.shutdown()
        server.server_close()


def test_client_session_notes_are_moved_to_system():
    """WorkBuddy 把会话提醒/时间元数据塞成 user 尾消息，不能盖住真实提问。"""
    messages = [
        {"role": "system", "content": "你是编码 Agent。"},
        {"role": "user", "content": "查查六安的天气"},
        {"role": "user", "content": "<system-reminder>\nThe following information describes your current session:\nworkspace..."},
        {"role": "user", "content": "Time sampled while preparing turn 1, step 1: 2026-11-30T13:53:20+08:00"},
        {"role": "user", "content": "[model changed: above turns used qwen; now phi4]"},
    ]
    out = openai_api._normalize_client_messages(messages)
    assert out[-1]["content"] == "查查六安的天气"
    assert "current session" in out[0]["content"]
    assert all("Time sampled" not in str(m.get("content")) for m in out[1:])
    assert all("model changed" not in str(m.get("content")) for m in out)

    normal = [{"role": "user", "content": "<system-reminder>这是用户自己想发的内容</system-reminder>"}]
    assert openai_api._normalize_client_messages(normal) == normal


def test_ollama_db_key_routes_to_real_platform_tag(monkeypatch):
    key = "pytest-ollama-route"
    _insert_model(key)
    with _db() as db:
        db.execute("UPDATE models SET engine='Ollama', alias='phi4-mini' WHERE key=?", (key,))

    async def fake_reachable(cfg=None):
        return [{"key": "phi4-mini:latest", "source_platform": "Ollama",
                 "base_url": "http://127.0.0.1:11434/v1"}]

    monkeypatch.setattr(platform_models, "reachable", fake_reachable)
    monkeypatch.setattr(routing.ollama_tags, "tag_for", lambda key, alias="": "phi4-mini")
    try:
        decision = asyncio.run(routing.resolve(SimpleNamespace(model=key), load_config()))
        assert decision["model"] == "phi4-mini:latest"
        assert decision["base"] == "http://127.0.0.1:11434/v1"
        assert decision["strategy"] == "platform"
    finally:
        _cleanup(key)


def test_responses_api_nonstream_and_stream(client, admin_token, monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _NoAuthUpstream)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]

    async def fake_resolve(body, cfg=None, user=None, messages=None):
        return {"base": f"http://127.0.0.1:{port}/v1", "key": "", "model": body.model,
                "provider": "local", "reason": "pytest"}

    monkeypatch.setattr(openai_api.routing, "resolve", fake_resolve)
    try:
        token = _api_key(client, admin_token)
        headers = {"Authorization": "Bearer " + token}
        r = client.post("/v1/responses", headers=headers, json={
            "model": "pytest-direct-upstream", "input": "你好", "stream": False,
        })
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["object"] == "response"
        assert data["status"] == "completed"
        assert data["output"][0]["content"][0]["text"] == "收到"

        with client.stream("POST", "/v1/responses", headers=headers, json={
            "model": "pytest-direct-upstream", "input": "你好", "stream": True,
        }) as response:
            assert response.status_code == 200
            body = "\n".join(response.iter_lines())
        assert "response.output_text.delta" in body
        assert "收到" in body
        assert "response.completed" in body
    finally:
        server.shutdown()
        server.server_close()


def test_custom_openai_platform_is_api_direct(monkeypatch):
    async def fake_status(cfg, selected, **kwargs):
        return [{
            "key": "custom", "name": "自定义 OpenAI 兼容", "healthy": True,
            "base_url": "https://api.example.com", "models": ["remote-chat"],
            "homepage": "", "multimodal": "多模态看服务",
        }]

    monkeypatch.setattr(platform_models.platforms, "status", fake_status)
    platform_models.invalidate()
    try:
        items = asyncio.run(platform_models.reachable(ttl=0))
        item = next(m for m in items if m["key"] == "remote-chat")
        assert item["download_method"] == "api"
        assert item["api_direct"] is True
        assert "不下载到本机" in item["note"]
        assert item["engine_text"] == "API Key 直连，不需要下载模型"
    finally:
        platform_models.invalidate()


def test_model_page_hides_download_for_api_direct_models():
    root = Path(__file__).resolve().parents[1]
    js = (root / "backend" / "console" / "models.js").read_text(encoding="utf-8")
    assert 'm.download_method === "api" || m.api_direct' in js
    assert "API 直连" in js
    assert 'm.download_method !== "api"' in js
