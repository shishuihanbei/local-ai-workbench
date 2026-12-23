"""T17 F-07：422 校验错误不再回显敏感客户端输入，同时保持前端依赖的字段可用。"""
from __future__ import annotations

import uuid

SECRET = "T17-ECHO-P@ssw0rd-" + uuid.uuid4().hex[:6]


def _items(resp) -> list[dict]:
    body = resp.json()
    assert body["code"] == "validation_error"
    assert isinstance(body["detail"], list) and body["detail"]
    return body["detail"]


def test_body_level_error_does_not_echo_body(client):
    """整个 body 类型错时，input 是整包 dict/list，必须丢弃。"""
    r = client.post("/api/auth/login", json=[{"username": "u", "password": SECRET}])
    assert r.status_code == 422, r.text
    raw = r.text
    assert SECRET not in raw
    items = _items(r)
    assert items[0]["loc"] == ["body"]
    assert "input" not in items[0]
    assert items[0]["msg"]  # 前端拼文案依赖 msg


def test_sensitive_scalar_field_is_masked(client):
    """字段名命中敏感词时，标量回显改为掩码而非原值。"""
    r = client.post("/api/auth/login", json={"username": "u", "password": 987654321})
    assert r.status_code == 422, r.text
    item = _items(r)[0]
    assert item["loc"][-1] == "password"
    assert item["input"] == "****"
    assert "987654321" not in r.text
    assert item["type"] == "string_type" and item["msg"]


def test_non_sensitive_scalar_kept_for_debugging(client):
    """非敏感字段仍保留截断后的标量，排障信息不丢。"""
    r = client.post("/api/auth/login", json={"username": {"x": 1}, "password": "y"})
    assert r.status_code == 422, r.text
    item = _items(r)[0]
    assert item["loc"][-1] == "username"
    assert "input" not in item  # 结构型回显丢弃
    r2 = client.post("/api/auth/login", json={"username": 42, "password": "y"})
    item2 = _items(r2)[0]
    assert item2["loc"][-1] == "username"
    assert item2["input"] == "42"


def test_secret_fields_covered_by_hint_list():
    from backend.main import _ECHO_SECRET_HINTS, _redact_validation_item

    for name in ("password", "api_key", "token", "authorization", "cookie"):
        assert any(h in name for h in _ECHO_SECRET_HINTS)
        out = _redact_validation_item(
            {"type": "x", "loc": ("body", name), "msg": "m", "input": SECRET}
        )
        assert out["input"] == "****", name
        assert out["msg"] == "m" and out["type"] == "x"


def test_error_shape_keeps_client_contract(client):
    """前端 api.js 依赖 detail[].msg 与 code，这两项必须始终存在。"""
    r = client.post("/api/auth/login", json={"username": "only"})
    assert r.status_code == 422
    body = r.json()
    assert body["code"] == "validation_error"
    for item in body["detail"]:
        assert isinstance(item.get("msg"), str) and item["msg"]
        assert isinstance(item.get("loc"), list)
