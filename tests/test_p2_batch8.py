"""0.10.24.0：供应商模型清单——看得见、改得动、以上游为准。

覆盖：
- 模型清单切分与规范化（中文逗号、顿号、换行，去空去重，限 64 个）
- 新建 / 修改供应商时 models 落库前被规范化，但模型名本身不改
- /api/admin/providers 返回 models_list
- 探测不再截断成 30 个
- /providers/health 给出 declared_models / model_list / stale_models 与 summary.stale
- 控制台：供应商表新增「模型」列、模型清单弹窗的入口与路由
"""
from __future__ import annotations

import types

from tests.conftest import auth


def _create(client, token, name, models, enabled=True):
    r = client.post("/api/admin/providers", headers=auth(token), json={
        "name": name, "kind": "openai", "base_url": "https://example.invalid/v1",
        "api_key": "sk-test", "models": models, "enabled": enabled,
    })
    assert r.status_code == 200, r.text
    rows = client.get("/api/admin/providers", headers=auth(token)).json()["items"]
    row = next(x for x in rows if x["name"] == name)
    return row


def _delete(client, token, pid):
    client.delete(f"/api/admin/providers/{pid}", headers=auth(token))


# ---------------------------------------------------------------- 规范化
def test_split_and_clean_model_list():
    from backend.routers.admin import clean_model_list, split_model_list

    assert split_model_list("a，b、c\nd,,a ") == ["a", "b", "c", "d"]
    assert clean_model_list("  glm-5.3-flash ， glm-4.7 ,, glm-5.3-flash \n") == "glm-5.3-flash,glm-4.7"
    assert clean_model_list("") == ""
    capped = clean_model_list(",".join(f"m{i}" for i in range(80)))
    assert len(capped.split(",")) == 64


def test_create_provider_stores_clean_models(client, admin_token):
    name = "batch8-clean"
    row = _create(client, admin_token, name, " a ，b,, a \n c ")
    try:
        assert row["models"] == "a,b,c"
        assert row["models_list"] == ["a", "b", "c"]
    finally:
        _delete(client, admin_token, row["id"])


def test_patch_provider_normalizes_models(client, admin_token):
    name = "batch8-patch"
    row = _create(client, admin_token, name, "old")
    try:
        r = client.patch(f"/api/admin/providers/{row['id']}", headers=auth(admin_token),
                         json={"models": " x ,, y ，x "})
        assert r.status_code == 200, r.text
        assert r.json()["models"] == "x,y"
        rows = client.get("/api/admin/providers", headers=auth(admin_token)).json()["items"]
        got = next(x for x in rows if x["id"] == row["id"])
        assert got["models"] == "x,y"
    finally:
        _delete(client, admin_token, row["id"])


# ---------------------------------------------------------------- 探测
def test_probe_returns_all_models_not_truncated(client, admin_token, monkeypatch):
    import backend.routers.admin as admin_mod

    class _Resp:
        status_code = 200
        headers = {"content-type": "application/json"}
        text = ""

        def json(self):
            return {"data": [{"id": f"up-{i}"} for i in range(45)]}

    class _Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, *a, **k):
            return _Resp()

    monkeypatch.setattr(admin_mod, "httpx", types.SimpleNamespace(AsyncClient=_Client))
    name = "batch8-probe"
    row = _create(client, admin_token, name, "")
    try:
        r = client.post(f"/api/admin/providers/{row['id']}/test", headers=auth(admin_token))
        assert r.status_code == 200, r.text
        d = r.json()
        assert d["ok"] is True
        assert len(d["models"]) == 45
        assert d["models_total"] == 45
        assert d["models"][0] == "up-0"
    finally:
        _delete(client, admin_token, row["id"])


def test_health_flags_stale_models(client, admin_token, monkeypatch):
    import backend.routers.admin as admin_mod

    name = "batch8-stale"
    row = _create(client, admin_token, name, "up-0,gone-1")

    async def _fake_probe(_row):
        return {"ok": True, "status": 200, "ms": 7, "models": ["up-0", "up-2"],
                "models_total": 2, "detail": ""}

    monkeypatch.setattr(admin_mod, "_probe_provider", _fake_probe)
    try:
        d = client.get("/api/admin/providers/health", headers=auth(admin_token)).json()
        item = next(x for x in d["items"] if x["id"] == row["id"])
        assert item["declared"] == 2
        assert item["declared_models"] == ["up-0", "gone-1"]
        assert item["model_list"] == ["up-0", "up-2"]
        assert item["stale_models"] == ["gone-1"]
        assert d["summary"]["stale"] >= 1
    finally:
        _delete(client, admin_token, row["id"])


def test_health_disabled_provider_reports_lists(client, admin_token):
    name = "batch8-off"
    row = _create(client, admin_token, name, "m1,m2", enabled=False)
    try:
        d = client.get("/api/admin/providers/health", headers=auth(admin_token)).json()
        item = next(x for x in d["items"] if x["id"] == row["id"])
        assert item["state"] == "disabled"
        assert item["declared_models"] == ["m1", "m2"]
        assert item["stale_models"] == []
    finally:
        _delete(client, admin_token, row["id"])


# ---------------------------------------------------------------- 控制台接线
def test_console_provider_table_has_model_column():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    html = (root / "backend" / "console" / "index.html").read_text(encoding="utf-8")
    observe = (root / "backend" / "console" / "panels" / "observe.js").read_text(encoding="utf-8")
    assert "<th>模型</th>" in html
    assert 'data-pmedit="${p.id}"' in observe
    assert "function providerModelCell(" in observe
    assert "colspan=\"8\"" in observe


def test_console_provider_models_dialog_wired():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    observe = (root / "backend" / "console" / "panels" / "observe.js").read_text(encoding="utf-8")
    data = (root / "backend" / "console" / "panels" / "data.js").read_text(encoding="utf-8")
    assert "function ensureProviderModelsModal(" in observe
    assert 'id = "provModelModal"' in observe
    assert "function renderProviderModelsDialog(" in observe
    assert "async function probeProviderModels(" in observe
    assert "async function saveProviderModels(" in observe
    assert "PM.selected.set" not in observe  # 用 Set.add/delete，不覆盖对象
    assert 't.dataset.pmedit' in data and "openProviderModels(" in data
    assert 't.id === "provModelSave"' in data and "saveProviderModels()" in data
    assert "removeProviderModel(" in data and "setAllProviderModels(" in data


def test_console_zhipu_preset_matches_upstream_models():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    observe = (root / "backend" / "console" / "panels" / "observe.js").read_text(encoding="utf-8")
    assert "glm-5.3-flash,glm-4.7" in observe
    assert "glm-4.7-flash" not in observe.split("PROVIDER_PRESETS")[1].split("];")[0]
