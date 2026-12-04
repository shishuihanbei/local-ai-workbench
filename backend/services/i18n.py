"""国际化骨架：消息目录、locale 解析与回退。

设计取向
--------
- 默认 `zh-CN`；`en` 为英文目录，缺译时回退 `zh-CN`，再回退 key 本身。
- 本骨架不重写既有界面文案；可切换文案通过 :func:`translate` 取目录，
  后续按目录逐页补译。不接入联网翻译服务，也不依赖 CDN 词表。
- 目录只放骨架阶段需要演示的少量键；新增界面文案时在这里补键，
  前端用 `data-i18n` / `t(key)` 引用，不要在页面里再写死另一份译文。
"""
from __future__ import annotations

DEFAULT_LOCALE = "zh-CN"

LOCALES: dict[str, str] = {
    "zh-CN": "简体中文",
    "en": "English",
}

# 可以暴露到界面上的语言：目录没翻完的先不放出。
# `en` 目前只覆盖 12 个键，切过去会变成「顶栏英文、正文中文」的半成品，
# 记在这里而不是删掉目录，翻完把代码加进来即可。
READY_LOCALES: tuple[str, ...] = ("zh-CN",)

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
    """能不能切过去：已登记且目录完整。"""
    return normalize(locale) in READY_LOCALES


def get_catalog(locale: str | None = None) -> dict[str, str]:
    """合并目录：先铺基准 zh-CN，再叠加目标 locale 的译文。"""
    code = normalize(locale)
    merged: dict[str, str] = dict(_CATALOGS[DEFAULT_LOCALE])
    merged.update(_CATALOGS.get(code, {}))
    return merged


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
