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
    assert 'models: "glm-4.7-flash,glm-4.6v-flash"' in js
    assert "glm-4-plus,glm-4-flash,glm-4-air" in js


def test_provider_form_resets_picker():
    js = (CONSOLE / "panels" / "data.js").read_text(encoding="utf-8")
    assert "clearProviderModelPicker();" in js
