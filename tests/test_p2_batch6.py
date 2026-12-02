"""0.10.22.0：上游 429 原地重试（不换模型）+ 算力池卡死节点自动摘除。"""
from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tests.conftest import auth

ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------- 429 判定与话术
def test_rate_limit_detection():
    from backend.services.upstream import is_rate_limited

    assert is_rate_limited(429, "")
    assert is_rate_limited(200, '{"error":{"code":"1305","message":"该模型当前访问量过大，请您稍后再试"}}')
    assert not is_rate_limited(500, "内部错误")
    assert not is_rate_limited(400, "bad request")


def test_rate_limit_message_is_actionable():
    from backend.services.upstream import rate_limit_message

    plain = rate_limit_message("智谱 glm-4.7-flash", 0)
    assert "限流" in plain and "稍等" in plain
    retried = rate_limit_message("智谱 glm-4.7-flash", 2)
    assert "已原地重试 2 次" in retried


def test_upstream_error_maps_429():
    from backend.application.chat_run import _upstream_error

    text = _upstream_error(429, '{"error":{"code":"1305","message":"该模型当前访问量过大"}}', "glm-x")
    assert "限流" in text and "稍等" in text


def test_both_caller_paths_retry_without_switching_model():
    """普通流式和 Agent 两条链路都要原地重试，且不出现换模型的代码。"""
    chat = (ROOT / "backend" / "application" / "chat_run.py").read_text(encoding="utf-8")
    agent = (ROOT / "backend" / "services" / "agent.py").read_text(encoding="utf-8")
    for text in (chat, agent):
        assert "upstream.is_rate_limited" in text
        assert "upstream.RATE_LIMIT_WAITS" in text
    assert "route_switch" in chat  # 只有用户自己配了备用模型才会切，且要在前端显示


# ---------------------------------------------------------------- 真链路：429 后重试成功
class _FakeUpstream(BaseHTTPRequestHandler):
    hits = 0
    fail_first = 2
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # 静音
        pass

    def _drain(self):
        """先把请求体读完再回包：否则客户端还在写、服务端已关连接，会变成带 RST 的
        ConnectionResetError，让 429 时有时无。"""
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)

    def do_POST(self):
        type(self).hits += 1
        self._drain()
        if type(self).hits <= type(self).fail_first:
            body = json.dumps({"error": {"code": "1305", "message": "该模型当前访问量过大，请您稍后再试"}})
            self.send_response(429)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body.encode())))
            self.send_header("Connection", "close")
            self.close_connection = True
            self.end_headers()
            self.wfile.write(body.encode())
            self.wfile.flush()
            return
        payload = json.dumps({
            "choices": [{"delta": {"content": "重试成功"}}],
        })
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()
        self.wfile.write(("data: " + payload + "\n\n").encode())
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()
        self.wfile.write(b'{"data":[{"id":"glm-test-rate"}]}')
        self.wfile.flush()


def _serve(handler) -> tuple[ThreadingHTTPServer, str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_port}"


def _seed_provider(name: str, base: str, models: str) -> int:
    from backend.db import execute

    async def run():
        return await execute(
            "INSERT INTO providers(name,kind,base_url,api_key,models,price_in,price_out,timeout,"
            "enabled,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (name, "openai", base, "", models, 0, 0, 120, 1, 0))

    return asyncio.run(run())


def test_chat_stream_retries_429_then_succeeds(client, admin_token, monkeypatch):
    from backend.services import upstream

    monkeypatch.setattr(upstream, "RATE_LIMIT_WAITS", (0.05, 0.05))
    handler = type("FakeUpstream1", (_FakeUpstream,), {"hits": 0, "fail_first": 2})
    server, base = _serve(handler)
    try:
        _seed_provider("fake-rate-ok", base, "glm-test-rate")
        r = client.post("/api/chat/stream", headers=auth(admin_token), json={
            "message": "在吗", "model": "glm-test-rate", "agent_mode": False, "stream": True})
        assert r.status_code == 200, r.text[:400]
        text = r.text
        assert "重试成功" in text, text[:400]
        assert handler.hits == 3, handler.hits
        assert "限流" not in text
        # 一次都没换模型：每次请求的 model 都是用户选的那个
        assert text.count('"model": "glm-test-rate"') >= 1
    finally:
        server.shutdown()


def test_chat_stream_reports_rate_limit_clearly(client, admin_token, monkeypatch):
    from backend.services import upstream

    monkeypatch.setattr(upstream, "RATE_LIMIT_WAITS", (0.05, 0.05))
    handler = type("FakeUpstream2", (_FakeUpstream,), {"hits": 0, "fail_first": 99})
    server, base = _serve(handler)
    try:
        _seed_provider("fake-rate-bad", base, "glm-test-rate-bad")
        r = client.post("/api/chat/stream", headers=auth(admin_token), json={
            "message": "在吗", "model": "glm-test-rate-bad", "agent_mode": False, "stream": True})
        assert r.status_code == 200
        text = r.text
        assert "限流" in text and "已原地重试 2 次" in text, text[:600]
        assert handler.hits == 3, handler.hits
    finally:
        server.shutdown()


# ---------------------------------------------------------------- 算力池冷却
def test_migration_33_adds_cooldown_columns(client):
    from backend.db import fetch_all

    rows = client.portal.call(
        fetch_all, "SELECT version,name FROM schema_migrations ORDER BY version DESC")
    cols = client.portal.call(fetch_all, "PRAGMA table_info(cluster_nodes)")
    names = {r["name"] for r in cols}
    # 只钉住「33 号迁移确实跑过」，后续批次还会继续往上加迁移
    assert any(r["version"] == 33 and r["name"] == "cluster_cooldown" for r in rows)
    assert {"fail_count", "cooldown_until"} <= names


def test_record_failure_cools_down_and_success_clears():
    from backend.services import cluster

    async def run():
        node = await cluster.create_node(name="cool-tmp-1", base_url="127.0.0.1:65530")
        await cluster.record_failure(node, "180 秒没返回", timeout=True)
        row = await fetch_row(node)
        assert row["status"] == "offline" and row["fail_count"] == 1
        left = cluster.cooling_left(row)
        assert 280 <= left <= 305, left
        await cluster.record_failure(node, "又卡了", timeout=True)
        row = await fetch_row(node)
        assert row["fail_count"] == 2 and cluster.cooling_left(row) >= 590
        await cluster.record_success(node)
        row = await fetch_row(node)
        assert row["status"] == "online" and row["fail_count"] == 0
        assert cluster.cooling_left(row) == 0
        await cluster.delete_node(node)

    async def fetch_row(node_id):
        from backend.db import fetch_one

        return await fetch_one("SELECT * FROM cluster_nodes WHERE id=?", (node_id,))

    asyncio.run(run())


def test_candidates_skip_cooling_node():
    from backend.services import cluster

    async def run():
        a = await cluster.create_node(name="cool-tmp-a", base_url="127.0.0.1:65529")
        b = await cluster.create_node(name="cool-tmp-b", base_url="127.0.0.1:65528")
        pool_id = await cluster.create_pool(name="cool-pool-tmp", members=[
            {"node_id": a, "remote_model": "qwen2.5:0.5b"},
            {"node_id": b, "remote_model": "qwen2.5:0.5b"},
        ])
        await cluster.record_failure(a, "180 秒没返回", timeout=True)
        _pool, items = await cluster.candidates("cool-pool-tmp")
        assert [i["node_id"] for i in items] == [b], items
        # 两台都冷却：不能把池清空，仍然要给用户一次机会
        await cluster.record_failure(b, "连接失败", timeout=False)
        _pool, items = await cluster.candidates("cool-pool-tmp")
        assert len(items) == 2 and all(i["cooling"] for i in items)
        # 冷却短的那台排前面（更早恢复）
        assert items[0]["node_id"] == b
        nodes = await cluster.list_nodes()
        cooled = [n for n in nodes if n["name"].startswith("cool-tmp-")]
        assert all(n["cooling_seconds"] > 0 and n["fail_count"] > 0 for n in cooled)
        await cluster.delete_pool(pool_id)
        await cluster.delete_node(a)
        await cluster.delete_node(b)

    asyncio.run(run())


def test_console_shows_cooldown_badge():
    js = (ROOT / "backend" / "console" / "panels" / "cluster.js").read_text(encoding="utf-8")
    assert "cooling_seconds" in js and "暂时摘除" in js and "fail_count" in js


