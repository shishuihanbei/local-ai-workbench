"""模型页按平台筛选：每个模型要带上能接它的平台，接口给出下拉选项。"""
from __future__ import annotations


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


def test_model_catalog_exposes_platform_filter(client, admin_token):
    r = client.get("/api/models", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["recommended_platform"] == "ollama"
    filters = {f["key"]: f for f in data["platform_filters"]}
    assert filters["all"]["count"] == len(data["items"])
    assert filters["ollama"]["count"] > 0
    assert filters["llama.cpp"]["count"] > 0
    for item in data["items"]:
        assert item["platform_keys"], item["key"]
        assert set(item["platform_keys"]) <= set(filters), item["key"]


def test_provider_models_appear_in_frontend_catalog(client, admin_token):
    """控制台加完第三方供应商，前台模型下拉必须能直接选到它的模型。"""
    name = "pytest-provider-catalog"
    client.post("/api/admin/providers", headers=auth(admin_token), json={
        "name": name, "kind": "openai",
        "base_url": "https://api.example.com/v1", "api_key": "sk-test",
        "models": "glm-test-flash,glm-4.6v-test", "enabled": True,
    })
    try:
        data = client.get("/api/models", headers=auth(admin_token)).json()
        by_key = {m["key"]: m for m in data["items"]}
        assert "glm-test-flash" in by_key
        assert by_key["glm-test-flash"]["source_platform"] == name
        assert by_key["glm-test-flash"]["loaded"] is True
        assert by_key["glm-test-flash"]["platform_keys"] == ["provider"]
        assert by_key["glm-4.6v-test"]["category"] == "vision"
        assert by_key["glm-4.6v-test"]["vision"] is True
        assert by_key["glm-4.6v-test"]["modalities"] == ["text", "image"]
        filters = {f["key"] for f in data["platform_filters"]}
        assert "provider" in filters
    finally:
        rows = client.get("/api/admin/providers", headers=auth(admin_token)).json()["items"]
        pid = next((r["id"] for r in rows if r["name"] == name), None)
        if pid:
            client.delete(f"/api/admin/providers/{pid}", headers=auth(admin_token))
