"""穿透方案目录与测速接口。"""
from __future__ import annotations

from conftest import auth


def test_tunnel_options_lists_every_provider(client, admin_token):
    r = client.get("/api/tunnel/options", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    data = r.json()
    ids = {p["id"] for p in data["options"]}
    assert {"auto", "cloudflare", "tailscale", "zerotier", "netbird",
            "frp", "frp_cn", "ipv6", "ipv4"} <= ids
    assert data["selected"] in ids
    assert data["recommended"] == "cloudflare"
    assert data["recommend_reason"]
    auto = next(p for p in data["options"] if p["id"] == "auto")
    assert "Cloudflare" in auto["name"]
    tail = next(p for p in data["options"] if p["id"] == "tailscale")
    assert tail["pros"] and tail["cons"] and tail["steps"]


def test_tunnel_provider_selection_and_validation(client, admin_token):
    r = client.post("/api/tunnel/provider", json={"provider": "cloudflare"},
                    headers=auth(admin_token))
    assert r.status_code == 200, r.text
    assert r.json()["selected"] == "cloudflare"
    r = client.post("/api/tunnel/provider", json={"provider": "auto"},
                    headers=auth(admin_token))
    assert r.status_code == 200
    assert r.json()["selected"] == "auto"
    r = client.post("/api/tunnel/provider", json={"provider": "not-a-provider"},
                    headers=auth(admin_token))
    assert r.status_code == 400


def test_tunnel_speedtest_returns_rows_without_real_network(client, admin_token, monkeypatch):
    from backend.services import tunnel_options

    async def fake_probe(url: str, *, download: bool = False, timeout: float = 8.0):
        return {"ok": True, "status": 200, "latency_ms": 12,
                "mbps": 88.8 if download else None, "bytes": 1024, "detail": ""}

    monkeypatch.setattr(tunnel_options, "_probe", fake_probe)
    r = client.post("/api/tunnel/speedtest", json={"provider": "cloudflare"},
                    headers=auth(admin_token))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["tests"]["cloudflare"]["ok"] is True
    assert data["tests"]["cloudflare"]["mbps"] == 88.8
    assert data["tested_at"] > 0
