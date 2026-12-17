from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CONSOLE = ROOT / "backend" / "console"


def test_provider_model_picker_is_wired():
    html = (CONSOLE / "index.html").read_text(encoding="utf-8")
    assert 'id="pvModelChecks"' in html
    assert 'id="pvModelCustom"' in html
    assert 'id="pvModelAdd"' in html
    assert 'id="pvModels" type="hidden"' in html


def test_provider_model_picker_renders_and_syncs():
    js = (CONSOLE / "panels" / "observe.js").read_text(encoding="utf-8")
    assert "function renderProviderModelPicker(" in js
    assert "function syncProviderModelValue(" in js
    assert "function addProviderModel(" in js
    assert 'models: "glm-5.3-flash,glm-4.7"' in js
    assert "glm-5-turbo,glm-4.5-air" in js


def test_provider_form_resets_picker():
    js = (CONSOLE / "panels" / "data.js").read_text(encoding="utf-8")
    assert "clearProviderModelPicker();" in js


def test_route_delete_does_not_reuse_role_delete_handler():
    observe = (CONSOLE / "panels" / "observe.js").read_text(encoding="utf-8")
    data = (CONSOLE / "panels" / "data.js").read_text(encoding="utf-8")
    assert 'data-rtdel="${r.id}"' in observe
    assert "t.dataset.rtdel" in data
    assert 'operation: "admin.route.delete"' in data
    assert "/api/admin/routes/" not in data or "t.dataset.rtdel" not in data
    assert 'api("/api/admin/routes/" + t.dataset.rtdel' not in data


def test_route_model_picker_uses_provider_models():
    html = (CONSOLE / "index.html").read_text(encoding="utf-8")
    observe = (CONSOLE / "panels" / "observe.js").read_text(encoding="utf-8")
    data = (CONSOLE / "panels" / "data.js").read_text(encoding="utf-8")
    assert 'id="rtModelChecks"' in html
    assert 'id="rtModelField"' in html
    assert 'id="rtMap" type="hidden"' in html
    assert 'id="rtAutoMap"' not in html
    assert "function renderRouteModelPicker(" in observe
    assert "function syncRouteModelValue(" in observe
    assert "routeCloudModels(provider)" in observe
    assert "renderRouteModelPicker();" in data
