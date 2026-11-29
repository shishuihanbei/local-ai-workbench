"""首次登录部署向导：数据能取全、只看一次、部署入口有校验。"""
from __future__ import annotations

from conftest import auth


def test_onboarding_overview_has_hardware_and_choices(client, admin_token):
    r = client.get("/api/onboarding", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["hardware"]["ram_total_gb"] > 0
    assert d["grade"]["level"] and d["grade"]["text"]
    keys = {p["key"] for p in d["platform"]["options"]}
    assert {"ollama", "llama.cpp", "vllm", "lmstudio"} <= keys
    for p in d["platform"]["options"]:
        assert p["pros"] and p["cons"], p["key"]
        assert isinstance(p["installed"], bool)
    assert d["platform"]["recommended"] in keys
    group = d["models"]["groups"][0]
    assert group["options"] and group["recommended_tag"]
    for opt in group["options"]:
        assert opt["tag"] and opt["pros"] and opt["cons"]
        assert opt["fit"] in ("good", "ok", "warn", "bad")
    assert d["models"]["default_tag"] in {o["tag"] for o in group["options"]}
    assert d["can_deploy"] is True


def test_onboarding_shows_once_then_stops(client, admin_token):
    r = client.get("/api/onboarding", headers=auth(admin_token))
    assert r.json()["show"] is True
    r = client.post("/api/onboarding/done", json={}, headers=auth(admin_token))
    assert r.status_code == 200
    r = client.get("/api/onboarding", headers=auth(admin_token))
    assert r.json()["show"] is False
    assert r.json()["done"] is True
    r = client.post("/api/onboarding/reset", headers=auth(admin_token))
    assert r.status_code == 200
    r = client.get("/api/onboarding", headers=auth(admin_token))
    assert r.json()["show"] is True


def test_onboarding_deploy_validates_platform(client, admin_token, monkeypatch):
    from backend.services import onboarding

    r = client.post("/api/onboarding/deploy", json={"platform": "custom", "tag": ""},
                    headers=auth(admin_token))
    assert r.status_code == 400

    called = {}

    def fake_deploy(platform, tag=""):
        called.update(platform=platform, tag=tag)
        return {"ok": True, "msg": "已开始部署"}

    monkeypatch.setattr(onboarding, "deploy", fake_deploy)
    r = client.post("/api/onboarding/deploy",
                    json={"platform": "ollama", "tag": "qwen3:8b"},
                    headers=auth(admin_token))
    assert r.status_code == 200, r.text
    assert called == {"platform": "ollama", "tag": "qwen3:8b"}


def test_onboarding_progress_shape(client, admin_token):
    r = client.get("/api/onboarding/progress", headers=auth(admin_token))
    assert r.status_code == 200
    d = r.json()
    assert "running" in d and "stage" in d and "msg" in d


def test_onboarding_pull_stall_is_treated_as_failure(monkeypatch):
    """下载长时间没有任何进展时要停下并给出可续传的提示，不能一直卡在“部署中”。"""
    import asyncio

    from backend.services import onboarding

    stalled = {"running": True, "bytes": 4_870_000_000, "pct": 93, "step": "下载", "tag": "qwen3:8b"}

    def fake_pull_state(tag=None):
        return dict(stalled)

    monkeypatch.setattr(onboarding.platform_deploy, "pull_state", fake_pull_state)
    st = asyncio.run(onboarding._wait_pull("qwen3:8b", timeout=10, stall=0.1))
    assert st["ok"] is False
    assert "卡住" in st["error"]
    assert "重试" in st["error"]
