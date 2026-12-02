"""P3-3 国际化骨架：locale 归一化、目录回退、端点接线与前端占位。"""
from __future__ import annotations

from pathlib import Path

from tests.conftest import auth

ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------- 目录与归一化
def test_normalize_locale():
    from backend.services import i18n

    assert i18n.normalize(None) == "zh-CN"
    assert i18n.normalize("") == "zh-CN"
    assert i18n.normalize("zh") == "zh-CN"
    assert i18n.normalize("zh-Hans") == "zh-CN"
    assert i18n.normalize("en-US") == "en"
    assert i18n.normalize("EN") == "en"
    assert i18n.normalize("fr-FR") == "zh-CN"  # 未登记回落默认


def test_translate_fallback_chain():
    from backend.services import i18n

    assert i18n.translate("app.title", "zh-CN") == "管理控制台"
    assert i18n.translate("app.title", "en") == "Admin Console"
    # 缺键返回 key 本身，不抛错
    assert i18n.translate("no.such.key", "en") == "no.such.key"
    # 占位替换
    assert i18n.translate("app.title", "en", name="x") == "Admin Console"


def test_get_catalog_overlays_on_zh_base():
    from backend.services import i18n

    en = i18n.get_catalog("en")
    assert en["app.title"] == "Admin Console"
    # 英文目录未覆盖的键仍能从中文基准取到（这里用全部键都在两边的键验证合并结构）
    zh = i18n.get_catalog("zh-CN")
    assert set(en) == set(zh)


def test_default_config_locale():
    from backend.config import load_config

    assert load_config().get("app_locale") == "zh-CN"


# ---------------------------------------------------------------- 端点
def test_locales_endpoint_is_public(client):
    r = client.get("/api/i18n/locales")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["current"] == "zh-CN"
    assert {x["code"] for x in d["locales"]} == {"zh-CN", "en"}
    assert d["catalog"]["app.title"] == "管理控制台"


def test_admin_can_switch_locale_and_persist(client, admin_token):
    h = auth(admin_token)
    r = client.patch("/api/i18n/admin/locale", json={"locale": "en"}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["current"] == "en"

    r2 = client.get("/api/i18n/locales")
    assert r2.json()["current"] == "en"
    assert r2.json()["catalog"]["app.title"] == "Admin Console"

    bad = client.patch("/api/i18n/admin/locale", json={"locale": "fr"}, headers=h)
    assert bad.status_code == 400

    # 还原默认，避免影响同会话其它用例
    client.patch("/api/i18n/admin/locale", json={"locale": "zh-CN"}, headers=h)


def test_switch_requires_admin(client):
    client.cookies.clear()  # 清掉会话 cookie，模拟未登录请求
    r = client.patch("/api/i18n/admin/locale", json={"locale": "en"})
    assert r.status_code in (401, 403)


# ---------------------------------------------------------------- 前端占位接线
def test_frontend_i18n_assets_wired():
    index = (ROOT / "backend" / "console" / "index.html").read_text(encoding="utf-8")
    assert 'id="localeSelect"' in index
    assert 'data-i18n="app.title"' in index
    assert 'data-i18n="nav.kb"' in index
    i18n_js = (ROOT / "backend" / "console" / "shared" / "i18n.js").read_text(encoding="utf-8")
    assert "initI18n" in i18n_js and "setLocale" in i18n_js
    boot = (ROOT / "backend" / "console" / "boot.js").read_text(encoding="utf-8")
    assert "initI18n" in boot
