"""国际化骨架：消息目录、locale 解析与回退。

设计取向
--------
- 默认 `zh-CN`；`en` 为英文目录，缺译时回退 `zh-CN`，再回退 key 本身。
- 两套目录各管一段：
  - `_CATALOGS`（键值对）给 `data-i18n` / ``t(key)`` 用，适合顶栏这类少量固定文案；
  - `console/i18n/<locale>.json`（中文原文 → 译文）给「整页翻译」用：控制台绝大多数
    文案直接写在 HTML / JS 里，前端按原文查表替换，不用把几千处调用点全改一遍。
- 只有 `READY_LOCALES` 里的语言才会出现在下拉框；目录没翻完的不放出，
  避免出现「顶栏英文、正文中文」的半成品。
- 不接入联网翻译服务，也不依赖 CDN 词表。
"""
from __future__ import annotations

import json
from pathlib import Path

DEFAULT_LOCALE = "zh-CN"

LOCALES: dict[str, str] = {
    "zh-CN": "简体中文",
    "en": "English",
}

# 可以暴露到界面上的语言：目录没翻完的先不放出。
# `en` 两层都已翻完：整页词表 `en.json`（静态文案）+ 模板词表 `en.tpl.json`
# （「已选 {} 个」这类运行时拼接文案）。任何一层漏译都会被
# `scripts/console_i18n_coverage.py --strict` 与 `scripts/console_i18n_templates.py check` 拦下。
READY_LOCALES: tuple[str, ...] = ("zh-CN", "en")

DICT_DIR = Path(__file__).resolve().parents[1] / "console" / "i18n"

# 基准目录：任何 locale 缺译时都先回退到这里。
_CATALOGS: dict[str, dict[str, str]] = {
    "zh-CN": {
        "app.title": "管理控制台",
        "app.subtitle": "调用观测 · 混合路由 · 本地部署",
        "topbar.refresh": "刷新数据",
        "topbar.logout": "退出",
        "topbar.theme": "切换深色 / 浅色",
        "nav.overview": "概览",
        "nav.kb": "知识库",
        "store.section": "检索存储",
        "store.sqlite": "本机 SQLite（默认）",
        "store.qdrant": "Qdrant",
        "store.chroma": "Chroma",
        "locale.label": "语言",
    },
    "en": {
        "app.title": "Admin Console",
        "app.subtitle": "Observability · Hybrid routing · On-premise",
        "topbar.refresh": "Refresh",
        "topbar.logout": "Sign out",
        "topbar.theme": "Toggle dark / light",
        "nav.overview": "Overview",
        "nav.kb": "Knowledge base",
        "store.section": "Retrieval store",
        "store.sqlite": "Local SQLite (default)",
        "store.qdrant": "Qdrant",
        "store.chroma": "Chroma",
        "locale.label": "Language",
    },
}

_DICT_CACHE: dict[str, tuple[float, dict[str, str]]] = {}


def normalize(locale: str | None) -> str:
    """把浏览器/配置给的 locale 归一化到已登记代码；未登记回落默认。"""
    return resolve(locale) or DEFAULT_LOCALE


def resolve(locale: str | None) -> str | None:
    """识别已登记 locale；未识别返回 ``None``（用于在写配置前拒绝非法值）。"""
    if not locale:
        return None
    code = str(locale).strip().lower().replace("_", "-")
    if code in ("zh", "zh-cn", "zh-hans", "cn"):
        return "zh-CN"
    if code in ("en", "en-us", "en-gb"):
        return "en"
    for registered in LOCALES:
        if code == registered.lower():
            return registered
    return None


def available() -> list[dict[str, str]]:
    """只给已翻完的语言；目录不全的不进下拉框。"""
    return [{"code": code, "label": LOCALES[code]} for code in READY_LOCALES]


def ready(locale: str | None) -> bool:
    """能不能切过去：确实是已登记的语言，且目录完整。

    先 `resolve` 再判，别用 `normalize`：未登记的值会被归一成默认语言，
    那样 ``ready("fr")`` 会误判成可切。
    """
    code = resolve(locale)
    return code is not None and code in READY_LOCALES


def get_catalog(locale: str | None = None) -> dict[str, str]:
    """合并目录：先铺基准 zh-CN，再叠加目标 locale 的译文。"""
    code = normalize(locale)
    merged: dict[str, str] = dict(_CATALOGS[DEFAULT_LOCALE])
    merged.update(_CATALOGS.get(code, {}))
    return merged


def dict_path(locale: str) -> Path:
    return DICT_DIR / f"{locale}.json"


def load_dict(locale: str | None = None) -> dict[str, str]:
    """整页翻译表：中文原文 → 目标语言。默认语言返回空表（原文就是中文）。

    文件按 mtime 缓存，改完 JSON 不用重启；文件缺失或格式坏掉一律当空表，
    不让一个翻译文件把控制台拖挂。
    """
    code = normalize(locale)
    if code == DEFAULT_LOCALE:
        return {}
    path = dict_path(code)
    try:
        stamp = path.stat().st_mtime
    except OSError:
        return {}
    cached = _DICT_CACHE.get(code)
    if cached and cached[0] == stamp:
        return cached[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        table = {str(k): str(v) for k, v in data.items() if str(k).strip() and str(v).strip()}
    except Exception:
        table = {}
    _DICT_CACHE[code] = (stamp, table)
    return table


def dict_size(locale: str | None = None) -> int:
    """已翻译条数，给覆盖率和状态接口用。"""
    return len(load_dict(locale))


def tpl_path(locale: str) -> Path:
    return DICT_DIR / f"{locale}.tpl.json"


def load_templates(locale: str | None = None) -> dict[str, str]:
    """拼接文案模板表：中文模式（``{}`` 占位）→ 译文。

    静态词表只能覆盖整句固定的文案；「已选 3 个」「耗时 128 ms」这类值会变的
    文案是运行时拼出来的，按原文查不到。这里给模式表，前端按「字面量最长优先」
    匹配，把原文里的值原样塞进译文对应位置。
    """
    code = normalize(locale)
    if code == DEFAULT_LOCALE:
        return {}
    path = tpl_path(code)
    try:
        stamp = path.stat().st_mtime
    except OSError:
        return {}
    cached = _DICT_CACHE.get(f"{code}:tpl")
    if cached and cached[0] == stamp:
        return cached[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        table = {
            str(k): str(v)
            for k, v in data.items()
            if "{}" in str(k) and str(k).count("{}") == str(v).count("{}")
        }
    except Exception:
        table = {}
    _DICT_CACHE[f"{code}:tpl"] = (stamp, table)
    return table


def tpl_size(locale: str | None = None) -> int:
    """已翻译模板条数。"""
    return len(load_templates(locale))


def parts_path(locale: str) -> Path:
    return DICT_DIR / f"{locale}.parts.json"


def load_parts(locale: str | None = None) -> dict[str, str]:
    """片段词表：界面里被拼进别的内容的小标签（独显、运行中、未安装…）。

    控制台有些文案是「英文 + 中文标签」拼出来的，例如
    ``NVIDIA GTX 650 ×2 · 独显 · 984MB``、``Current page: 概览 · open page navigation``。
    整句查不到，只能按片段换。前端只在整句、数字归一、模板都落空时按「最长优先」
    逐段替换，且替换后中文变少才采用，避免误改用户自己的内容。
    """
    code = normalize(locale)
    if code == DEFAULT_LOCALE:
        return {}
    path = parts_path(code)
    try:
        stamp = path.stat().st_mtime
    except OSError:
        return {}
    cached = _DICT_CACHE.get(f"{code}:parts")
    if cached and cached[0] == stamp:
        return cached[1]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        table = {
            str(k): str(v)
            for k, v in data.items()
            if str(k).strip() and str(v).strip() and str(k).count("#") == str(v).count("#")
        }
    except Exception:
        table = {}
    _DICT_CACHE[f"{code}:parts"] = (stamp, table)
    return table


def parts_size(locale: str | None = None) -> int:
    """已翻译片段条数。"""
    return len(load_parts(locale))


def translate(key: str, locale: str | None = None, **kwargs: str) -> str:
    """取一条译文；缺键返回 key 本身。``kwargs`` 做 ``{name}`` 占位替换。"""
    text = get_catalog(locale).get(key, key)
    if kwargs:
        for name, value in kwargs.items():
            text = text.replace("{" + name + "}", str(value))
    return text


def current_locale(cfg: dict[str, object] | None) -> str:
    """当前生效语言。配置里留着未就绪的语言（例如早期切过 en）时退回默认。"""
    code = normalize((cfg or {}).get("app_locale"))
    return code if code in READY_LOCALES else DEFAULT_LOCALE
