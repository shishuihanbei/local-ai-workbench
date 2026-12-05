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


def test_unready_locale_falls_back_and_is_not_listed():
    """没翻完的语言不暴露、也不生效：配置里留着非法值不许把界面搞成半中半英。"""
    from backend.services import i18n

    assert [x["code"] for x in i18n.available()] == ["zh-CN", "en"]
    assert i18n.current_locale({"app_locale": "fr-FR"}) == "zh-CN"
    assert i18n.ready("fr") is False
    assert i18n.ready("zh-CN") is True
    assert i18n.ready("en") is True
    assert i18n.resolve("en") == "en"


def test_console_output_decodes_gbk():
    """中文 Windows 的控制台是 GBK，解码失败不该在 reader 线程里抛 traceback。"""
    from backend.services.proc_text import decode_console

    raw = "任务名: 本地 AI 工作台".encode("gbk")
    assert "本地 AI 工作台" in decode_console(raw)
    assert decode_console("纯 UTF-8 输出".encode("utf-8")) == "纯 UTF-8 输出"
    assert decode_console(b"") == ""
    assert decode_console(b"\xb2\xff") != ""  # 兜底替换，绝不抛错


# ---------------------------------------------------------------- 端点
def test_locales_endpoint_is_public(client):
    r = client.get("/api/i18n/locales")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["current"] == "zh-CN"
    assert {x['code'] for x in d['locales']} == {'zh-CN', 'en'}
    assert d["catalog"]["app.title"] == "管理控制台"
    # 默认语言不下发词表：前端整条替换链路直接跳过，零开销
    assert d["dict"] == {} and d["tpl"] == {} and d["parts"] == {}


def test_admin_can_switch_locale_and_persist(client, admin_token):
    h = auth(admin_token)
    # 翻完的语言才能切；切过去要能真的拿到两层词表
    r = client.patch("/api/i18n/admin/locale", json={"locale": "en"}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["current"] == "en"

    en = client.get("/api/i18n/locales").json()
    assert en["current"] == "en"
    assert en["catalog"]["app.title"] == "Admin Console"
    assert len(en["dict"]) > 3000 and len(en["tpl"]) > 300 and len(en["parts"]) > 50

    ok = client.patch("/api/i18n/admin/locale", json={"locale": "zh-CN"}, headers=h)
    assert ok.status_code == 200, ok.text
    assert ok.json()["current"] == "zh-CN"

    r2 = client.get("/api/i18n/locales")
    assert r2.json()["current"] == "zh-CN"
    assert r2.json()["catalog"]["app.title"] == "管理控制台"
    assert r2.json()["dict"] == {} and r2.json()["tpl"] == {} and r2.json()["parts"] == {}

    bad = client.patch("/api/i18n/admin/locale", json={"locale": "fr"}, headers=h)
    assert bad.status_code == 400


def test_switch_requires_admin(client):
    client.cookies.clear()  # 清掉会话 cookie，模拟未登录请求
    r = client.patch("/api/i18n/admin/locale", json={"locale": "en"})
    assert r.status_code in (401, 403)


# ---------------------------------------------------------------- 前端占位接线
def test_en_dict_loads_and_stays_english():
    """整页翻译表：默认语言返回空表，英文词条里不许残留中文。"""
    import re

    from backend.services import i18n

    assert i18n.load_dict("zh-CN") == {}
    table = i18n.load_dict("en")
    assert i18n.dict_size("en") == len(table) >= 100
    assert table["概览"] == "Overview"
    leftover = [k for k, v in table.items() if re.search(r"[\u4e00-\u9fa5]", v)]
    assert leftover == [], f"这些词条的译文里还有中文: {leftover[:5]}"


def test_locales_payload_only_ships_dict_for_foreign_language(client):
    """默认语言下不下发词表，控制台零开销。"""
    d = client.get("/api/i18n/locales").json()
    assert d["dict"] == {}


def test_ready_non_default_locale_requires_full_coverage():
    """放出 en 的唯一条件：静态文案 0 缺译。反过来，缺译时 en 必须还关着。"""
    from backend.services import i18n
    from scripts.console_i18n_coverage import collect, load_dict

    strings, _dynamic = collect()
    table = load_dict()
    missing = [k for k in strings if k not in table]
    if "en" in i18n.READY_LOCALES:
        assert missing == [], f"en 已放出但还有 {len(missing)} 条没翻，例如: {missing[:5]}"


def test_coverage_normalization_ignores_numbers_and_spaces():
    from scripts.console_i18n_coverage import normalize

    assert normalize("  共 12 个模型 ") == normalize("共 3 个模型")
    assert normalize("共 12 个模型") != normalize("共 12 个会话")


def test_number_variants_keep_their_own_translation():
    """数字变体（最近 7 / 14 / 30 天）各有精确词条，兜底的归一化匹配不会顶掉它们。"""
    from backend.services import i18n

    table = i18n.load_dict("en")
    assert table["最近 7 天"] == "Last 7 days"
    assert table["最近 14 天"] == "Last 14 days"
    assert table["最近 30 天"] == "Last 30 days"


def test_frontend_matches_number_tolerant_keys():
    """计数类文案（已选 3 个 / 最近 30 天）要走归一化索引，否则运行时换数字就露中文。"""
    js = (ROOT / "backend" / "console" / "shared" / "i18n.js").read_text(encoding="utf-8")
    assert "normKey" in js and "buildIndex" in js
    assert "state.index" in js


# ---------------------------------------------------------------- 拼接文案模板层
def test_tpl_table_shape_and_english_only():
    """模板表：键必须带 {}、值里不许有中文、占位数量一致。"""
    import re

    from backend.services import i18n

    assert i18n.load_templates("zh-CN") == {}
    table = i18n.load_templates("en")
    assert i18n.tpl_size("en") == len(table) >= 300
    for key, value in table.items():
        assert "{}" in key, key
        assert key.count("{}") == value.count("{}"), (key, value)
        assert not re.search(r"[\u4e00-\u9fa5]", value), (key, value)
    assert table["{} 字"] == "{} chars"


def test_tpl_endpoint_not_shipped_for_default_locale(client):
    d = client.get("/api/i18n/locales").json()
    assert d["tpl"] == {}
    assert d["parts"] == {}


# ---------------------------------------------------------------- 片段词表层
def test_parts_table_shape_and_english_only():
    """片段表：翻嵌在英文里的中文小标签，键值 # 数量必须一致、值里不许有中文。"""
    import re

    from backend.services import i18n

    assert i18n.load_parts("zh-CN") == {}
    table = i18n.load_parts("en")
    assert i18n.parts_size("en") == len(table) >= 80
    for key, value in table.items():
        assert key.count("#") == value.count("#"), (key, value)
        assert not re.search(r"[\u4e00-\u9fa5]", value), (key, value)
    # 数字位条目是片段层的主力，不能只剩整词兜底
    assert sum(1 for k in table if "#" in k) >= 5


def test_parts_endpoint_ships_with_foreign_locale(client, admin_token):
    h = auth(admin_token)
    try:
        assert client.patch("/api/i18n/admin/locale", json={"locale": "en"}, headers=h).status_code == 200
        d = client.get("/api/i18n/locales").json()
        assert len(d["parts"]) >= 80
    finally:
        client.patch("/api/i18n/admin/locale", json={"locale": "zh-CN"}, headers=h)


def test_frontend_has_parts_layer():
    """前端必须挂片段层，否则「英文 + 中文小标签」拼出来的串会漏。"""
    js = (ROOT / "backend" / "console" / "shared" / "i18n.js").read_text(encoding="utf-8")
    assert "compileParts" in js and "applyParts" in js
    assert "state.parts" in js
    assert "d.parts" in js


def test_runtime_dynamic_copy_fully_translatable():
    """动态文案体检：把运行时拼出来的文案代入样例值跑一遍替换链，必须零中文残留。"""
    import sys

    sys.path.insert(0, str(ROOT))
    from scripts import console_i18n_templates as scan

    assert scan.check() == 0


def test_frontend_has_template_layer():
    """前端必须挂模板层，否则「已选 3 个」这类动态文案换数字就露中文。"""
    js = (ROOT / "backend" / "console" / "shared" / "i18n.js").read_text(encoding="utf-8")
    assert "compileTemplates" in js and "matchTpl" in js
    assert "state.tplBuckets" in js
    assert 'd.tpl' in js


def test_frontend_i18n_assets_wired():
    index = (ROOT / "backend" / "console" / "index.html").read_text(encoding="utf-8")
    assert 'id="localeSelect"' in index
    assert 'data-i18n="app.title"' in index
    assert 'data-i18n="nav.kb"' in index
    i18n_js = (ROOT / "backend" / "console" / "shared" / "i18n.js").read_text(encoding="utf-8")
    assert "initI18n" in i18n_js and "setLocale" in i18n_js
    boot = (ROOT / "backend" / "console" / "boot.js").read_text(encoding="utf-8")
    assert "initI18n" in boot
