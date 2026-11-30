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
