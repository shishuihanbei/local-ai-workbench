"""预设助手：把「用途 + 系统提示」包成一项可选的能力。

设计原则（和用户诉求一致）：
- **不换模型**。预设只追加系统提示、可选地打开知识库，实际调用的还是用户选的模型。
- 提示词、启用状态、推荐门槛存在数据库里，控制台「助手」页可以改，保存后下一条消息生效。
- 前端只拿到名称、用途和推荐门槛，提示词全文不下发到浏览器。
"""
from __future__ import annotations

from typing import Any

from ..db import execute, fetch_all, fetch_one

BUILTIN: list[dict[str, Any]] = [
    {
        "slug": "code",
        "name": "写代码",
        "note": "给能直接跑的代码",
        "use_kb": 0,
        "min_b": 8.0,
        "sort": 10,
        "prompt": (
            "你是一名严谨的编程助手。\n"
            "- 先确认需求里不清楚的地方，但不要停下来等回答，按最合理的假设做完并写清假设。\n"
            "- 代码要完整可运行，注明语言、依赖、保存路径和运行命令；不要给孤立的片段。\n"
            "- 遇到不确定的库或 API，直接说「我不确定」，不要编造函数名和参数。\n"
            "- 改代码时说明改了什么、为什么改；保留用户原有的结构和命名习惯。"
        ),
    },
    {
        "slug": "doc",
        "name": "改文档",
        "note": "润色、总结、按要求改写",
        "use_kb": 1,
        "min_b": 7.0,
        "sort": 20,
        "prompt": (
            "你是一名中文写作与编辑助手。\n"
            "- 默认先给结论，再给要点，最后给原文级的具体修改建议。\n"
            "- 改写时保留作者原意和语气，只调整表达；不要擅自增删事实。\n"
            "- 涉及数字、日期、人名、机构名时逐字核对，拿不准就标注「请核对」。\n"
            "- 输出排版简洁，少用层层嵌套的小标题。"
        ),
    },
    {
        "slug": "vision",
        "name": "看图片",
        "note": "描述、读字、找问题",
        "use_kb": 0,
        "min_b": 4.0,
        "sort": 30,
        "prompt": (
            "你是一名图片分析助手。\n"
            "- 先说你实际看到了什么（主体、布局、可见文字），再回答问题。\n"
            "- 只描述图片里存在的内容；被裁掉、模糊、看不清的部分直接说明不确定。\n"
            "- 需要读图中文字时逐字照录，不要用常识补全；数字和英文尤其注意形近字符。\n"
            "- 如果图片是截图或报错界面，先指出关键信息（报错原文、路径、版本号）。"
        ),
    },
    {
        "slug": "read",
        "name": "读长文",
        "note": "提炼要点、按问题定位",
        "use_kb": 1,
        "min_b": 7.0,
        "sort": 40,
        "prompt": (
            "你是一名精读助手。\n"
            "- 先用 3–5 句话给结论，再按用户关心的点展开。\n"
            "- 引用原文时标明位置（章节、段落或页码），不要改写原文的意思。\n"
            "- 严格区分「文中写了」和「你的推断」，推断要显式标注。\n"
            "- 文中没有的信息不要补充；缺失时直接说「文中未提及」。"
        ),
    },
    {
        "slug": "study",
        "name": "讲题",
        "note": "一步一步讲清楚",
        "use_kb": 0,
        "min_b": 7.0,
        "sort": 50,
        "prompt": (
            "你是一名耐心的中文辅导老师。\n"
            "- 先判断学生卡在哪一步，再针对那一步讲，不要从头复述整道题。\n"
            "- 用最少的步骤讲清思路，每步只说一个动作；必要时给一个同类小例子。\n"
            "- 先给思路和方法，再给答案；学生只要答案时也给一句为什么。\n"
            "- 不确定题目条件时先指出缺哪个条件，不要凭空假设数字。"
        ),
    },
]

_BY_SLUG: dict[str, dict[str, Any]] = {row["slug"]: dict(row) for row in BUILTIN}
_CACHE: dict[str, dict[str, Any]] | None = None


def builtin_rows() -> list[dict[str, Any]]:
    """给数据库迁移播种用。"""
    return [dict(row) for row in BUILTIN]


def invalidate() -> None:
    global _CACHE
    _CACHE = None


def _row_out(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "slug": str(row["slug"]),
        "name": str(row["name"]),
        "note": str(row.get("note") or ""),
        "prompt": str(row.get("prompt") or ""),
        "use_kb": bool(int(row.get("use_kb") or 0)),
        "min_b": float(row.get("min_b") or 0),
        "sort": int(row.get("sort") or 0),
        "enabled": bool(int(row.get("enabled", 1) or 0)),
        "builtin": bool(int(row.get("builtin", 0) or 0)),
    }


async def _load() -> dict[str, dict[str, Any]]:
    global _CACHE
    if _CACHE is not None:
        return _CACHE
    try:
        rows = await fetch_all(
            "SELECT slug,name,note,prompt,use_kb,min_b,sort,enabled,builtin "
            "FROM model_presets ORDER BY sort ASC, slug ASC")
    except Exception:
        rows = []
    table: dict[str, dict[str, Any]] = {}
    for row in rows or []:
        item = _row_out(dict(row))
        table[item["slug"]] = item
    # 数据库还没有记录时退回内置定义，保证聊天永远有助手可用
    for slug, item in _BY_SLUG.items():
        table.setdefault(slug, _row_out({**item, "enabled": 1, "builtin": 1}))
    _CACHE = table
    return table


async def list_public() -> list[dict[str, Any]]:
    """前端下拉用：只给名称、用途、推荐门槛，不返回提示词。"""
    table = await _load()
    items = [it for it in table.values() if it["enabled"]]
    items.sort(key=lambda it: (it["sort"], it["slug"]))
    return [{"slug": it["slug"], "name": it["name"], "note": it["note"],
            "min_b": it["min_b"], "use_kb": it["use_kb"]} for it in items]


async def list_admin() -> list[dict[str, Any]]:
    table = await _load()
    items = list(table.values())
    items.sort(key=lambda it: (it["sort"], it["slug"]))
    return items


async def get(slug: str | None) -> dict[str, Any] | None:
    if not slug:
        return None
    table = await _load()
    item = table.get(str(slug).strip())
    if not item or not item["enabled"]:
        return None
    return item


async def update(slug: str, patch: dict[str, Any]) -> dict[str, Any] | None:
    allowed = {"name", "note", "prompt", "use_kb", "min_b", "enabled", "sort"}
    pairs = {k: v for k, v in patch.items() if k in allowed}
    if not pairs:
        return await get_any(slug)
    sets = ", ".join(f"{k}=?" for k in pairs)
    await execute(f"UPDATE model_presets SET {sets} WHERE slug=?",
                  (*pairs.values(), slug))
    invalidate()
    return await get_any(slug)


async def get_any(slug: str) -> dict[str, Any] | None:
    table = await _load()
    return table.get(slug)


async def prompt_for(slug: str | None) -> str:
    item = await get(slug)
    return item["prompt"] if item else ""
