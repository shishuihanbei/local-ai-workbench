"""P19 跨节点分片预检：矩阵、参数闸门、真实 RTT 探测与「只预检不启动」的诚实结论。"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from backend.services import cluster_preflight
from tests.conftest import run_danger


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


class _FakeNode(BaseHTTPRequestHandler):
    def log_message(self, *args):
        return

    def do_GET(self):
        if self.path.rstrip("/").endswith("/v1/models"):
            raw = json.dumps({"object": "list", "data": [{"id": "shard-model"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        self.send_response(404)
        self.end_headers()


def _serve():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeNode)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, server.server_address[1]


def test_shard_matrix_lists_engine_and_nodes(client, admin_token):
    headers = auth(admin_token)
    node = client.post("/api/admin/cluster/nodes", headers=headers, json={
        "name": "pytest-分片-A", "base_url": "http://127.0.0.1:19111/v1",
    }).json()["node"]
    try:
        r = client.get("/api/admin/cluster/shard", headers=headers)
        assert r.status_code == 200, r.text
        data = r.json()
        keys = [e["key"] for e in data["engines"]]
        assert keys == ["vllm", "llama.cpp-rpc"]
        vllm = data["engines"][0]
        assert vllm["status"] == "supported" and vllm["blocked"] is False
        assert "TP" in vllm["modes"]
        rpc = data["engines"][1]
        assert rpc["blocked"] is True
        assert "PoC" in rpc["notes"]
        assert any(n["name"] == "pytest-分片-A" for n in data["nodes"])
        assert data["limits"]["nodes"] == 8
        assert "不会自动启动" in data["note"]
    finally:
        r = client.delete(f"/api/admin/cluster/nodes/{node['id']}", headers=headers)
        assert r.status_code == 409 and r.json()["code"] == "danger_confirmation_required"
        r = run_danger(client, headers, "cluster.node.delete", str(node["id"]))
        assert r.status_code == 200, r.text


def test_shard_preflight_rejects_bad_input(client, admin_token):
    headers = auth(admin_token)
    node = client.post("/api/admin/cluster/nodes", headers=headers, json={
        "name": "pytest-分片-单", "base_url": "http://127.0.0.1:19112/v1",
    }).json()["node"]
    try:
        r = client.post("/api/admin/cluster/shard/preflight", headers=headers,
                        json={"node_ids": [node["id"]], "engine": "vllm"})
        assert r.status_code == 400
        assert "至少选两台" in r.json()["detail"]

        r = client.post("/api/admin/cluster/shard/preflight", headers=headers,
                        json={"node_ids": [node["id"], 999999], "engine": "vllm"})
        assert r.status_code == 200, r.text
        assert r.json()["verdict"] == "blocked"
        assert "不存在" in r.json()["summary"]

        r = client.post("/api/admin/cluster/shard/preflight", headers=headers,
                        json={"node_ids": [node["id"], node["id"] + 1], "engine": "magic"})
        assert r.status_code == 400
        assert "推理引擎" in r.json()["detail"]

        r = client.post("/api/admin/cluster/shard/preflight", headers=headers,
                        json={"node_ids": [node["id"], node["id"] + 1], "engine": "vllm", "tp": 0})
        assert r.status_code == 400
        assert "1–8" in r.json()["detail"]
    finally:
        r = client.delete(f"/api/admin/cluster/nodes/{node['id']}", headers=headers)
        assert r.status_code == 409 and r.json()["code"] == "danger_confirmation_required"
        r = run_danger(client, headers, "cluster.node.delete", str(node["id"]))
        assert r.status_code == 200, r.text


def test_shard_preflight_measures_rtt_and_never_claims_start(client, admin_token):
    headers = auth(admin_token)
    servers = [_serve(), _serve()]
    nodes = []
    try:
        for i, (server, _thread, port) in enumerate(servers):
            nodes.append(client.post("/api/admin/cluster/nodes", headers=headers, json={
                "name": f"pytest-分片-{i + 1}",
                "base_url": f"http://127.0.0.1:{port}/v1",
            }).json()["node"])
        r = client.post("/api/admin/cluster/shard/preflight", headers=headers, json={
            "node_ids": [n["id"] for n in nodes], "engine": "vllm", "tp": 2, "pp": 1, "samples": 2,
        })
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["engine"]["key"] == "vllm"
        assert data["plan"] == {"tp": 2, "pp": 1}
        assert data["start_supported"] is False
        assert "不自动启动" in data["start_note"] or "不会自动启动" in data["start_note"]
        assert data["verdict"] in ("ok", "warn", "bad"), data["checks"]
        rtt = [c for c in data["checks"] if c["key"].startswith("rtt:")]
        assert len(rtt) == 2
        assert all("ms" in c["detail"] and "丢包 0%" in c["detail"] for c in rtt)
        assert [n["network"]["ok"] for n in data["nodes"]] == [True, True]
        assert data["nodes"][0]["network"]["avg_ms"] is not None
        # 手工节点没有网卡遥测，链路只能给「未知」，不能假装 10GbE。
        link = [c for c in data["checks"] if c["key"].startswith("link:")]
        assert link and all(c["status"] == "warn" for c in link)
        assert any(p["status"] in ("bad", "warn") for p in data["pairs"])
    finally:
        for node in nodes:
            r = client.delete(f"/api/admin/cluster/nodes/{node['id']}", headers=headers)
            assert r.status_code == 409 and r.json()["code"] == "danger_confirmation_required"
            r = run_danger(client, headers, "cluster.node.delete", str(node["id"]))
            assert r.status_code == 200, r.text
        for server, thread, _ in servers:
            server.shutdown()
            thread.join(timeout=2)


def test_shard_verdict_blocks_single_node_and_llama_rpc():
    ok = cluster_preflight.evaluate(
        [{"id": 1, "name": "a", "has_agent": True}, {"id": 2, "name": "b", "has_agent": True}],
        [{"ok": True, "avg_ms": 3, "p95_ms": 4, "jitter_ms": 1, "loss_pct": 0},
         {"ok": True, "avg_ms": 3, "p95_ms": 4, "jitter_ms": 1, "loss_pct": 0}],
        "llama.cpp-rpc", tp=2, pp=1)
    assert ok["verdict"] == "bad"
    assert any(c["key"] == "engine" and c["status"] == "bad" for c in ok["checks"])
    assert "PoC" in ok["summary"] or "不建议" in ok["summary"]

    blocked = cluster_preflight.evaluate(
        [{"id": 1, "name": "a", "has_agent": True}], [], "vllm", tp=2, pp=1)
    assert blocked["verdict"] == "blocked"
    assert "两台" in blocked["summary"]
