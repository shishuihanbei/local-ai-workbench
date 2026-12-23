"""算力池断流：只有「还没让用户看到内容」才允许换节点重试。

真实故障形态：节点回了 200 和 role 包（屏幕仍是空的），随后连接断开。
旧实现把「收到任意 SSE 行」当成已输出，直接报错，不会换备用副本。
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from backend.services.upstream import sse_has_visible_output

SSE_DONE = b"data: [DONE]\n\n"


def _sse(obj: dict) -> bytes:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n".encode()


def _role_chunk() -> bytes:
    return _sse({
        "id": "chatcmpl-stage", "object": "chat.completion.chunk", "model": "fake-model",
        "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}],
    })


def _content_chunk(text: str) -> bytes:
    return _sse({
        "id": "chatcmpl-stage", "object": "chat.completion.chunk", "model": "fake-model",
        "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}],
    })


def test_sse_visible_output_gate():
    assert not sse_has_visible_output(_role_chunk().decode().strip())
    assert not sse_has_visible_output("")
    assert not sse_has_visible_output("data: [DONE]")
    assert not sse_has_visible_output('data: {"choices":[{"delta":{},"finish_reason":"stop"}]}')
    assert sse_has_visible_output(_content_chunk("你").decode().strip())
    assert sse_has_visible_output(
        'data: {"choices":[{"delta":{"reasoning_content":"想"}}]}')
    assert sse_has_visible_output(
        'data: {"choices":[{"delta":{"tool_calls":[{"id":"t1"}]}}]}')


def _make_server(mode: str, text: str = "", content_seen=None):
    """mode=drop_role：role 包后断流；drop_content：内容后断流；good：正常结束。

    drop_content 模式发送 role 和正文后，等待客户端确认正文已消费，再关闭
    连接。chat 流不转发上游 role，而是先发 meta，因此 _read_stream 对 chat
    的 meta 也视为响应起点。
    """

    class Handler(BaseHTTPRequestHandler):
        hits = 0

        def log_message(self, *args):
            return

        def do_POST(self):
            type(self).hits += 1
            length = int(self.headers.get("content-length") or 0)
            self.rfile.read(length)
            payload = _role_chunk()
            if mode in ("drop_content", "good"):
                payload += _content_chunk(text)
            if mode == "good":
                payload += _sse({
                    "id": "chatcmpl-stage", "object": "chat.completion.chunk", "model": "fake-model",
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 2, "completion_tokens": 2},
                }) + SSE_DONE
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            # 故意把长度报大，让客户端读到一半遇到连接关闭，模拟节点掉线。
            extra = 0 if mode == "good" else 4096
            self.send_header("Content-Length", str(len(payload) + extra))
            self.end_headers()
            if mode == "drop_content":
                assert content_seen is not None
                self.wfile.write(payload)
                self.wfile.flush()
                if not content_seen.wait(5.0):
                    self.close_connection = True
                    return
            else:
                self.wfile.write(payload)
                self.wfile.flush()
            self.close_connection = True

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, Handler


def _node(client, headers, name: str, port: int) -> dict:
    r = client.post("/api/admin/cluster/nodes", headers=headers, json={
        "name": name, "base_url": f"http://127.0.0.1:{port}/v1",
    })
    assert r.status_code == 200, r.text
    return r.json()["node"]


def _pool(client, headers, name: str, nodes: list[dict]) -> dict:
    r = client.post("/api/admin/cluster/pools", headers=headers, json={
        "name": name, "retries": 1,
        "members": [{"node_id": n["id"], "remote_model": "fake-model"} for n in nodes],
    })
    assert r.status_code == 200, r.text
    return r.json()["pool"]


def _read_stream(response, marker=None, role_seen=None, content_seen=None) -> str:
    """逐行读流，并在读到 role / 正文时置位，供测试服务端继续发送或断开。"""
    lines = []
    for line in response.iter_lines():
        lines.append(line)
        if role_seen is not None and not role_seen.is_set():
            if ('"role"' in line and "assistant" in line) \
                    or '"type": "meta"' in line or '"type":"meta"' in line:
                role_seen.set()
        if content_seen is not None and marker and marker in line:
            content_seen.set()
    return "\n".join(lines)


def _chat_stream(client, token: str, model: str, marker=None,
                 role_seen=None, content_seen=None) -> str:
    with client.stream("POST", "/api/chat/stream",
                       headers={"Authorization": f"Bearer {token}"},
                       json={"model": model, "message": "测试断流"}) as response:
        assert response.status_code == 200, response.text
        return _read_stream(response, marker, role_seen, content_seen)


def _cleanup(client, headers, pool: dict, nodes: list[dict]):
    import asyncio
    from backend.db import execute
    time.sleep(0.5)

    async def _wipe():
        await execute("DELETE FROM requests")
        await execute("DELETE FROM spans")

    asyncio.run(_wipe())
    from tests.conftest import run_danger
    r = client.delete(f"/api/admin/cluster/pools/{pool['id']}", headers=headers)
    assert r.status_code == 409
    assert run_danger(client, headers, "cluster.pool.delete", str(pool["id"])).status_code == 200
    for node in nodes:
        r = client.delete(f"/api/admin/cluster/nodes/{node['id']}", headers=headers)
        assert r.status_code == 409
        assert run_danger(client, headers, "cluster.node.delete", str(node["id"])).status_code == 200


def test_pool_retries_when_only_role_chunk_arrived(client, admin_token):
    drop, drop_thread, drop_handler = _make_server("drop_role")
    good, good_thread, good_handler = _make_server("good", "备用副本已接手")
    headers = {"Authorization": "Bearer " + admin_token}
    nodes = [
        _node(client, headers, "pytest-drop-role", drop.server_address[1]),
        _node(client, headers, "pytest-good-backup", good.server_address[1]),
    ]
    pool = _pool(client, headers, "pytest-pool-retry-before-output", nodes)
    try:
        body = _chat_stream(client, admin_token, pool["name"])
        assert "备用副本已接手" in body, body
        assert drop_handler.hits == 1
        assert good_handler.hits == 1
    finally:
        _cleanup(client, headers, pool, nodes)
        drop.shutdown(); drop_thread.join(timeout=2)
        good.shutdown(); good_thread.join(timeout=2)


def test_pool_does_not_retry_after_content_arrived(client, admin_token):
    role_seen = threading.Event()
    content_seen = threading.Event()
    drop, drop_thread, drop_handler = _make_server(
        "drop_content", "已经吐出的半句", content_seen=content_seen)
    good, good_thread, good_handler = _make_server("good", "备用副本不该出现")
    headers = {"Authorization": "Bearer " + admin_token}
    nodes = [
        _node(client, headers, "pytest-drop-content", drop.server_address[1]),
        _node(client, headers, "pytest-good-unused", good.server_address[1]),
    ]
    pool = _pool(client, headers, "pytest-pool-no-retry-after-output", nodes)
    try:
        body = _chat_stream(
            client, admin_token, pool["name"], marker="已经吐出的半句",
            role_seen=role_seen, content_seen=content_seen)
        assert "已经吐出的半句" in body, body
        assert role_seen.is_set(), "客户端未完成 role 握手"
        assert content_seen.is_set(), "客户端未完成正文握手"
        assert "备用副本不该出现" not in body, body
        assert '"type": "error"' in body or '"type":"error"' in body
        assert good_handler.hits == 0, "已经输出内容后不应换节点"
    finally:
        _cleanup(client, headers, pool, nodes)
        drop.shutdown(); drop_thread.join(timeout=2)
        good.shutdown(); good_thread.join(timeout=2)


def _api_stream(client, key: str, model: str, marker=None,
                role_seen=None, content_seen=None) -> str:
    with client.stream("POST", "/v1/chat/completions",
                       headers={"Authorization": "Bearer " + key},
                       json={"model": model, "messages": [{"role": "user", "content": "测试"}],
                             "stream": True}) as response:
        assert response.status_code == 200, response.text
        return _read_stream(response, marker, role_seen, content_seen)


def test_openai_api_retries_before_output_and_stops_after(client, admin_token):
    headers = {"Authorization": "Bearer " + admin_token}
    drop, drop_thread, drop_handler = _make_server("drop_role")
    good, good_thread, good_handler = _make_server("good", "API备用副本接手")
    nodes = [
        _node(client, headers, "pytest-api-drop-role", drop.server_address[1]),
        _node(client, headers, "pytest-api-good", good.server_address[1]),
    ]
    pool = _pool(client, headers, "pytest-api-retry-before-output", nodes)
    key = client.post("/api/api-keys", headers=headers,
                      json={"name": "pytest-m13-key"}).json()["key"]
    try:
        body = _api_stream(client, key, pool["name"])
        assert "API备用副本接手" in body, body
        assert good_handler.hits == 1
    finally:
        _cleanup(client, headers, pool, nodes)
        drop.shutdown(); drop_thread.join(timeout=2)
        good.shutdown(); good_thread.join(timeout=2)

    role_seen = threading.Event()
    content_seen = threading.Event()
    drop2, drop2_thread, drop2_handler = _make_server(
        "drop_content", "API已经吐出的半句", content_seen=content_seen)
    good2, good2_thread, good2_handler = _make_server("good", "API不该出现")
    nodes2 = [
        _node(client, headers, "pytest-api-drop-content", drop2.server_address[1]),
        _node(client, headers, "pytest-api-good-unused", good2.server_address[1]),
    ]
    pool2 = _pool(client, headers, "pytest-api-no-retry-after-output", nodes2)
    try:
        body2 = _api_stream(
            client, key, pool2["name"], marker="API已经吐出的半句",
            role_seen=role_seen, content_seen=content_seen)
        assert "API已经吐出的半句" in body2, body2
        assert role_seen.is_set(), "客户端未完成 role 握手"
        assert content_seen.is_set(), "客户端未完成正文握手"
        assert "API不该出现" not in body2, body2
        assert good2_handler.hits == 0, "已经输出内容后不应换节点"
    finally:
        _cleanup(client, headers, pool2, nodes2)
        drop2.shutdown(); drop2_thread.join(timeout=2)
        good2.shutdown(); good2_thread.join(timeout=2)
