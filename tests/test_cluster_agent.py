"""多机集群：节点代理的配对、心跳、维护态与离线判定。"""
from __future__ import annotations

import asyncio
import time

from backend.db import execute, fetch_one
from backend.services import agent_link
from tests.conftest import run_danger


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


# 注册接口只返回一次 claim 明文，测试里记下来复用它（库里只有哈希）
_CLAIMS: dict[int, str] = {}


def _run(coro):
    return asyncio.run(coro)


def _make_code(client, admin_token) -> str:
    r = client.post("/api/admin/cluster/pairing", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    data = r.json()
    assert len(data["code"]) >= 6 and data["ttl"] == 600
    return data["code"]


def _register(client, code: str, name: str, inference: str = "http://127.0.0.1:11434/v1"):
    return client.post("/api/cluster/agent/register", json={
        "code": code, "name": name, "inference": inference,
        "version": "0.17.0.0", "models": ["qwen2.5:0.5b"],
        "host": "pytest-host", "os": "Windows",
    })


def test_pairing_code_is_single_use_and_register_needs_it(client, admin_token):
    r = _register(client, "000000", "pytest-agent-bad")
    assert r.status_code == 400
    assert "配对码" in r.json()["detail"]

    code = _make_code(client, admin_token)
    first = _register(client, code, "pytest-agent-1", "http://127.0.0.1:18001/v1")
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["ok"] and body["claim"]
    node_id = body["node_id"]

    # 同一个码不能加第二台机器
    second = _register(client, code, "pytest-agent-2")
    assert second.status_code == 400

    # 未批准时是 pending，且不出现在调度候选里
    listing = client.get("/api/admin/cluster", headers=auth(admin_token)).json()
    node = next(n for n in listing["nodes"] if n["id"] == node_id)
    assert node["pair_state"] == "pending"
    assert any(p["id"] == node_id for p in listing["pending"])
    assert node["status"] != "online"

    claim = body["claim"]
    assert client.get(f"/api/cluster/agent/claim/{claim}").json()["status"] == "pending"

    # 批准后能领到令牌，且库里只存哈希
    assert client.post(f"/api/admin/cluster/nodes/{node_id}/approve",
                       headers=auth(admin_token)).status_code == 200
    got = client.get(f"/api/cluster/agent/claim/{claim}").json()
    assert got["status"] == "approved" and got["token"]
    token = got["token"]
    row = _run(fetch_one("SELECT token_hash,token_sealed,pair_state FROM cluster_nodes WHERE id=?",
                         (node_id,)))
    assert row["pair_state"] == "active"
    assert row["token_hash"] and token not in (row["token_hash"] or "")
    assert row["token_sealed"] == ""

    # 令牌只能领一次
    assert client.get(f"/api/cluster/agent/claim/{claim}").json()["status"] in ("unknown", "claimed")

    _run(execute("DELETE FROM cluster_nodes WHERE id=?", (node_id,)))


def test_heartbeat_updates_telemetry_and_status(client, admin_token):
    code = _make_code(client, admin_token)
    data = _register_cached(client, code, "pytest-agent-hb")
    node_id = data["node_id"]
    client.post(f"/api/admin/cluster/nodes/{node_id}/approve", headers=auth(admin_token))
    token = client.get(f"/api/cluster/agent/claim/{data['claim']}").json()["token"]

    bad = client.post("/api/cluster/agent/heartbeat", json={"cpu": 1},
                      headers={"Authorization": "Bearer nope"})
    assert bad.status_code == 401

    r = client.post("/api/cluster/agent/heartbeat", headers={"Authorization": "Bearer " + token}, json={
        "version": "0.17.0.0", "cpu": 37.5, "ram_used": 4096, "ram_total": 16384,
        "disk_free": 100000, "disk_total": 500000, "uptime": 3600,
        "gpu": [{"name": "GTX 650", "util": 12, "mem_used": 512, "mem_total": 1024, "temp": 55}],
        "models": ["qwen2.5:0.5b"], "host": "pytest-host",
    })
    assert r.status_code == 200, r.text

    listing = client.get("/api/admin/cluster", headers=auth(admin_token)).json()
    node = next(n for n in listing["nodes"] if n["id"] == node_id)
    assert node["status"] == "online"
    assert node["has_agent"] is True and node["agent_version"] == "0.17.0.0"
    assert node["telemetry"]["cpu"] == 37.5
    assert node["telemetry"]["gpu"][0]["name"] == "GTX 650"
    assert "qwen2.5:0.5b" in node["models"]

    # 心跳里塞奇怪的数值：不炸，夹到合理范围
    client.post("/api/cluster/agent/heartbeat", headers={"Authorization": "Bearer " + token},
                json={"cpu": 999, "ram_used": -5, "gpu": "not-a-list"})
    node = next(n for n in client.get("/api/admin/cluster", headers=auth(admin_token)).json()["nodes"]
                if n["id"] == node_id)
    assert node["telemetry"]["cpu"] == 100.0
    assert node["telemetry"]["ram_used"] == 0.0
    assert node["telemetry"]["gpu"] == []

    _run(execute("DELETE FROM cluster_nodes WHERE id=?", (node_id,)))


def _register_cached(client, code: str, name: str, inference: str = "http://127.0.0.1:11434/v1"):
    r = _register(client, code, name, inference)
    assert r.status_code == 200, r.text
    data = r.json()
    _CLAIMS[data["node_id"]] = data["claim"]
    return data


def test_maintenance_skips_node_in_routing(client, admin_token):
    code = _make_code(client, admin_token)
    data = _register_cached(client, code, "pytest-agent-maint")
    node_id = data["node_id"]
    client.post(f"/api/admin/cluster/nodes/{node_id}/approve", headers=auth(admin_token))
    token = client.get(f"/api/cluster/agent/claim/{data['claim']}").json()["token"]
    client.post("/api/cluster/agent/heartbeat", headers={"Authorization": "Bearer " + token},
                json={"cpu": 3, "models": ["qwen2.5:0.5b"]})

    pool = client.post("/api/admin/cluster/pools", headers=auth(admin_token), json={
        "name": "pytest-maint-pool", "members": [
            {"node_id": node_id, "remote_model": "qwen2.5:0.5b"}],
    })
    assert pool.status_code == 200, pool.text
    pool_id = pool.json()["pool"]["id"]

    from backend.services import cluster
    _pool, items = _run(cluster.candidates("pytest-maint-pool"))
    assert [i["node_id"] for i in items] == [node_id]

    r = client.post(f"/api/admin/cluster/nodes/{node_id}/maintenance",
                    headers=auth(admin_token), json={"on": True})
    assert r.status_code == 200 and r.json()["status"] == "maintenance"
    node = next(n for n in client.get("/api/admin/cluster", headers=auth(admin_token)).json()["nodes"]
                if n["id"] == node_id)
    assert node["maintenance"] is True and node["status"] == "maintenance"
    _pool, items = _run(cluster.candidates("pytest-maint-pool"))
    assert items == []

    # 维护中仍然收心跳，但状态不被改回在线
    client.post("/api/cluster/agent/heartbeat", headers={"Authorization": "Bearer " + token},
                json={"cpu": 5})
    node = next(n for n in client.get("/api/admin/cluster", headers=auth(admin_token)).json()["nodes"]
                if n["id"] == node_id)
    assert node["status"] == "maintenance"

    r = client.post(f"/api/admin/cluster/nodes/{node_id}/maintenance",
                    headers=auth(admin_token), json={"on": False})
    assert r.status_code == 200 and r.json()["maintenance"] is False
    row = _run(fetch_one("SELECT note FROM cluster_nodes WHERE id=?", (node_id,)))
    assert row["note"] == "", "恢复接活后要清掉「维护中」备注，别一直挂着"
    _pool, items = _run(cluster.candidates("pytest-maint-pool"))
    assert [i["node_id"] for i in items] == [node_id]

    # 管理接口用 maintenance 字段也认（外部脚本容易写错字段名，静默不生效最坑）
    r = client.post(f"/api/admin/cluster/nodes/{node_id}/maintenance",
                    headers=auth(admin_token), json={"maintenance": True})
    assert r.status_code == 200 and r.json()["maintenance"] is True
    client.post(f"/api/admin/cluster/nodes/{node_id}/maintenance",
                headers=auth(admin_token), json={"on": False})
    r = client.post(f"/api/admin/cluster/nodes/{node_id}/maintenance",
                    headers=auth(admin_token), json={})
    assert r.status_code == 400
    assert r.json()["code"] == "cluster_bad_request"

    r = client.delete(f"/api/admin/cluster/pools/{pool_id}", headers=auth(admin_token))
    assert r.status_code == 409
    r = run_danger(client, auth(admin_token), "cluster.pool.delete", str(pool_id))
    assert r.status_code == 200, r.text
    _run(execute("DELETE FROM cluster_nodes WHERE id=?", (node_id,)))
    _CLAIMS.pop(node_id, None)


def test_stale_heartbeat_marks_offline(client, admin_token):
    code = _make_code(client, admin_token)
    data = _register_cached(client, code, "pytest-agent-stale")
    node_id = data["node_id"]
    client.post(f"/api/admin/cluster/nodes/{node_id}/approve", headers=auth(admin_token))
    token = client.get(f"/api/cluster/agent/claim/{data['claim']}").json()["token"]
    client.post("/api/cluster/agent/heartbeat", headers={"Authorization": "Bearer " + token},
                json={"cpu": 10})
    _run(execute("UPDATE cluster_nodes SET last_seen_at=? WHERE id=?",
                 (time.time() - agent_link.SEEN_GRACE - 10, node_id)))
    changed = _run(agent_link.sweep())
    assert changed >= 1
    node = next(n for n in client.get("/api/admin/cluster", headers=auth(admin_token)).json()["nodes"]
                if n["id"] == node_id)
    assert node["status"] == "offline"
    assert "心跳" in node["last_error"]

    _run(execute("DELETE FROM cluster_nodes WHERE id=?", (node_id,)))
    _CLAIMS.pop(node_id, None)


def test_agent_nodes_are_not_probed_by_http():
    """代理节点的活/死以心跳为准，探测循环不该再去打它的 /v1/models。"""
    name = "pytest-agent-noprobe"
    _run(execute("DELETE FROM cluster_nodes WHERE name=?", (name,)))
    _run(execute(
        "INSERT INTO cluster_nodes(name,base_url,api_key,weight,max_concurrency,enabled,status,"
        "models,note,created_at,pair_state,token_hash,last_seen_at) "
        "VALUES(?,'http://127.0.0.1:9/v1','',1,4,1,'online','[]','',?,'active','deadbeef',?)",
        (name, time.time(), time.time())))
    node_id = _run(fetch_one("SELECT id FROM cluster_nodes WHERE name=?", (name,)))["id"]
    from backend.services import cluster
    results = _run(cluster.refresh_all())
    assert all(r.get("node_id") != node_id for r in results)
    _run(execute("DELETE FROM cluster_nodes WHERE name=?", (name,)))


def test_register_rate_limited_per_ip():
    agent_link._REG_ATTEMPTS.clear()
    ok = [agent_link._rate_ok("10.0.0.9", now=1000 + i) for i in range(agent_link._REG_LIMIT)]
    assert all(ok)
    assert agent_link._rate_ok("10.0.0.9", now=1000) is False
    # 窗口过去后恢复
    assert agent_link._rate_ok("10.0.0.9", now=1000 + agent_link._REG_WINDOW + 1) is True
    agent_link._REG_ATTEMPTS.clear()


def test_agent_keeps_gpu_when_utilization_na(monkeypatch):
    """老驱动对利用率返回 [N/A]：显卡不能整张丢掉，也不能把「读不到」写成 0%。"""
    import importlib.util
    from pathlib import Path
    from types import SimpleNamespace
    path = Path(__file__).resolve().parents[1] / "agent" / "workbench_agent.py"
    spec = importlib.util.spec_from_file_location("workbench_agent_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    fake = SimpleNamespace(returncode=0,
                           stdout="GeForce GTX 650, [N/A], 448, 1024, 43\n")
    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **k: fake)
    # 系统计数器也拿不到时，如实标「读不到」
    monkeypatch.setattr(mod, "_gpu_util_pdh", lambda: None)
    gpus = mod._gpus()
    assert len(gpus) == 1
    assert gpus[0]["name"] == "GeForce GTX 650"
    assert gpus[0]["util_known"] is False
    assert gpus[0]["util_source"] == "none"
    assert gpus[0]["mem_used"] == 448 and gpus[0]["mem_total"] == 1024
    assert gpus[0]["temp"] == 43

    # 单卡老驱动：用 Windows GPU 计数器补上利用率，并标明来源
    monkeypatch.setattr(mod, "_gpu_util_pdh", lambda: 37.5)
    gpus = mod._gpus()
    assert gpus[0]["util_known"] is True
    assert gpus[0]["util_source"] == "pdh"
    assert gpus[0]["util"] == 37.5

