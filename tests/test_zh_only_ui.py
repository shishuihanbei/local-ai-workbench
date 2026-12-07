"""界面只保留简体中文：英文词表、语言切换接口与下拉框都不应再出现。

这条用例守的是「删干净」，不是「能跑」——功能已下线，谁再把 en 词表、
`/api/i18n` 或语言下拉加回来，这里会先红。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONSOLE = ROOT / "backend" / "console"


def test_no_english_dict_files():
    assert not (CONSOLE / "i18n").exists()
    assert not (ROOT / "backend" / "services" / "i18n.py").exists()
    assert not (ROOT / "backend" / "routers" / "i18n.py").exists()


def test_locale_endpoint_gone(client):
    assert client.get("/api/i18n/locales").status_code == 404
    assert client.patch("/api/i18n/admin/locale", json={"locale": "en"}).status_code == 404


def test_console_has_no_language_switch():
    html = (CONSOLE / "index.html").read_text(encoding="utf-8")
    assert "localeSelect" not in html
    assert "data-i18n" not in html
    css = (CONSOLE / "console.css").read_text(encoding="utf-8")
    assert "locale-select" not in css


def test_translate_is_passthrough():
    js = (CONSOLE / "shared" / "i18n.js").read_text(encoding="utf-8")
    # 不再拉词表，也不再用观察器逐节点替换
    assert "MutationObserver" not in js
    assert "/api/i18n" not in js
    assert "export function translate" in js


def test_config_has_no_locale_key():
    from backend.config import load_config
    assert "app_locale" not in load_config()


def test_error_code_removed():
    from backend import errors
    assert not hasattr(errors, "LANGUAGE_UNSUPPORTED")
    assert "language_unsupported" not in errors.CODE_LABELS
