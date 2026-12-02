"""0.10.23.0：模型所属供应商/算力池被停用时，明确告知而不是静默落到本机。"""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from tests.conftest import auth

ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture()
def disabled_provider(client):
    """临时造一个停用的供应商，用完即删，避免污染同会话里其它用例。"""
    from backend.db import execute, fetch_one

    name = "pytest-disabled-provider"
    _run(execute("DELETE FROM providers WHERE name=?", (name,)))
    _run(execute(
        "INSERT INTO providers(name,kind,base_url,api_key,models,price_in,price_out,timeout,"
        "enabled,note,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (name, "openai", "https://example.invalid/v1", "", "pytest-glm-shadow,pytest-glm-vision",
         0.0, 0.0, 60, 0, "用例专用：停用状态", time.time()),
    ))
    row = _run(fetch_one("SELECT id FROM providers WHERE name=?", (name,)))
    assert row
    yield {"name": name, "models": ["pytest-glm-shadow", "pytest-glm-vision"]}
    _run(execute("DELETE FROM providers WHERE name=?", (name,)))


@pytest.fixture()
def disabled_pool(client):
    from backend.db import execute, fetch_one

    name = "pytest-disabled-pool"
    _run(execute("DELETE FROM cluster_pools WHERE name=?", (name,)))
    _run(execute(
        "INSERT INTO cluster_pools(name,strategy,timeout,retries,enabled,note,created_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (name, "round_robin", 30.0, 1, 0, "用例专用：停用池", time.time()),
    ))
    row = _run(fetch_one("SELECT id FROM cluster_pools WHERE name=?", (name,)))
    assert row
    yield name
    _run(execute("DELETE FROM cluster_pools WHERE name=?", (name,)))


# ---------------------------------------------------------------- 路由层：不再静默走本机
def test_disabled_provider_model_is_reported_not_rerouted(disabled_provider, client):
    from backend.services import routing

    body = SimpleNamespace(model=disabled_provider["models"][0], message="你好",
                           vision=False, attachments=[], mode=None)
    cfg = {"model": "local", "local_enabled": True, "upstream_base": "http://127.0.0.1:8080/v1"}
    decision = _run(routing.resolve(body, cfg))
    assert decision["disabled"] is True
    assert decision["code"] == "provider_disabled"
    assert decision["base"] == ""
    assert disabled_provider["name"] in decision["reason"]
    assert "启用" in decision["reason"]


def test_disabled_pool_model_is_reported(disabled_pool, client):
    from backend.services import routing

    body = SimpleNamespace(model=disabled_pool, message="你好", vision=False,
                           attachments=[], mode=None)
    decision = _run(routing.resolve(body, {"model": "local", "local_enabled": True}))
    assert decision["disabled"] is True
    assert decision["code"] == "provider_disabled"
    assert disabled_pool in decision["reason"]


def test_same_name_local_model_is_not_blocked_by_disabled_provider(disabled_provider, client):
    """本地真有同名模型时，不能被远端供应商的停用状态挡掉。"""
    from backend.db import execute, fetch_one
    from backend.services import routing

    key = disabled_provider["models"][1]
    _run(execute("DELETE FROM models WHERE key=?", (key,)))
    _run(execute("INSERT INTO models(key,alias,label,family,note,filename,total_bytes,repo,fit,"
                 "sort,category,engine,homepage,installable) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (key, "", key, "用例", "本地同名模型", key + ".gguf", 0, "", "unknown", 99,
                  "text", "llama.cpp", "", 1)))
    try:
        body = SimpleNamespace(model=key, message="你好", vision=False, attachments=[], mode=None)
        decision = _run(routing.resolve(
            body, {"model": "local", "local_enabled": True, "upstream_base": "http://127.0.0.1:8080/v1"}))
        assert not decision.get("disabled")
        assert decision["provider"] == "local"
    finally:
        _run(execute("DELETE FROM models WHERE key=?", (key,)))


def test_enabled_provider_still_wins(disabled_provider, client):
    """同名模型挂在启用的供应商上时，照常走那个供应商。"""
    from backend.db import execute
    from backend.services import routing

    name = "pytest-enabled-provider"
    _run(execute("DELETE FROM providers WHERE name=?", (name,)))
    _run(execute(
        "INSERT INTO providers(name,kind,base_url,api_key,models,price_in,price_out,timeout,"
        "enabled,note,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (name, "openai", "https://example.invalid/v1", "", disabled_provider["models"][0],
         0.0, 0.0, 60, 1, "用例专用：启用", time.time()),
    ))
    try:
        body = SimpleNamespace(model=disabled_provider["models"][0], message="你好",
                               vision=False, attachments=[], mode=None)
        decision = _run(routing.resolve(body, {"model": "local", "local_enabled": True}))
        assert not decision.get("disabled")
        assert decision["provider"] == name
    finally:
        _run(execute("DELETE FROM providers WHERE name=?", (name,)))


# ---------------------------------------------------------------- 目录与错误码
def test_catalog_lists_disabled_provider_model_as_unavailable(disabled_provider, client, admin_token):
    data = client.get("/api/models", headers=auth(admin_token)).json()
    rows = {m["key"]: m for m in data["items"]}
    key = disabled_provider["models"][0]
    assert key in rows, "停用供应商的模型仍要出现在目录里，用户才知道它为什么不能用"
    assert rows[key]["available"] is False
    assert rows[key]["engine_ready"] is False
    assert "已停用" in rows[key]["unavailable_reason"]


def test_disabled_pool_in_catalog_is_unavailable(disabled_pool, client, admin_token):
    data = client.get("/api/models", headers=auth(admin_token)).json()
    row = next((m for m in data["items"] if m["key"] == disabled_pool), None)
    assert row and row["available"] is False
    assert "停用" in row["unavailable_reason"]


def test_provider_disabled_code_is_registered():
    from backend import errors

    assert errors.PROVIDER_DISABLED == "provider_disabled"
    assert errors.PROVIDER_DISABLED in errors.BUSINESS_CODES
    catalog = {row["code"]: row for row in errors.catalog()}
    assert "已停用" in catalog["provider_disabled"]["label"]


def test_chat_returns_provider_disabled_code(disabled_provider, client, admin_token):
    r = client.post("/api/chat/stream", headers=auth(admin_token), json={
        "message": "你好", "model": disabled_provider["models"][0],
    })
    assert r.status_code == 503, r.text
    body = r.json()
    assert body["code"] == "provider_disabled"
    assert disabled_provider["name"] in body["detail"]


def test_openai_api_returns_provider_disabled_code(disabled_provider, client, admin_token):
    key = client.post("/api/api-keys", headers=auth(admin_token),
                      json={"name": "pytest-provider-disabled"}).json()["key"]
    r = client.post("/v1/chat/completions", headers={"Authorization": "Bearer " + key}, json={
        "model": disabled_provider["models"][0],
        "messages": [{"role": "user", "content": "你好"}],
    })
    assert r.status_code == 503, r.text
    payload = r.json()
    assert payload["error"]["code"] == "provider_disabled"
    assert disabled_provider["name"] in payload["error"]["message"]


# ---------------------------------------------------------------- 前端：用户的选择不被悄悄换掉
def test_frontend_keeps_unavailable_model_visible():
    js = (ROOT / "frontend" / "models.js").read_text(encoding="utf-8")
    auth_js = (ROOT / "frontend" / "auth.js").read_text(encoding="utf-8")
    html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    assert 'id="modelHint"' in html
    assert "S.modelsUnavailable" in js
    assert "function unavailableModel(" in js
    assert "function renderModelHint(" in js
    assert "不可用" in js
    assert "data-unavailable" in js
    # 进站时“上次选的模型被停用”不能落盘成别的模型
    assert "const prefUnavailable = prefs.model ? unavailableModel(prefs.model) : null;" in auth_js
    assert "setModel(prefUnavailable.key, false);" in auth_js
