"""模型适配：避免用 0.5B 这类玩具模型去接写报告、做 PPT 的真实任务。"""
from __future__ import annotations

import asyncio
import re
from typing import Any

_PARAM_RE = re.compile(r"(?i)(\d+(?:\.\d+)?)\s*b(?![a-z0-9])")
_TASK_RE = re.compile(
    r"(?i)写|撰写|生成|制作|做一份|整理|总结|分析|翻译|方案|报告|教案|课件|"
    r"ppt|幻灯片|演示文稿|word|excel|表格|pdf|代码|脚本|计划|大纲|论文|简历"
)
LIGHT_MAX_B = 1.5
# 选择器里的“自动 · 按任务”：用户显式勾选后才允许按任务换模型
AUTO_MODEL = "auto"


def wants_auto(raw: str | None) -> bool:
    return str(raw or "").strip().lower() in (AUTO_MODEL, "__auto__")


def params_b(*texts: str) -> float | None:
    for text in texts:
        if not text:
            continue
        for m in _PARAM_RE.finditer(str(text)):
            try:
                value = float(m.group(1))
            except ValueError:
                continue
            if 0 < value <= 400:
                return value
    return None


def is_light(key: str, label: str = "") -> bool:
    value = params_b(key, label)
    if value is None:
        return False
    return value <= LIGHT_MAX_B


def needs_strong(message: str, fmt: str = "") -> bool:
    text = (message or "").strip()
    return bool(fmt) or len(text) >= 60 or bool(_TASK_RE.search(text))


async def stronger_model(cfg: dict[str, Any], current: str) -> dict[str, Any] | None:
    """按“默认模型 → 算力池 → 平台模型里参数最大的”顺序找可用强模型。"""
    from . import platform_models

    candidates: list[tuple[str, str]] = []
    default = str(cfg.get("model") or "").strip()
    if default and default != current and not is_light(default):
        candidates.append((default, "本机默认模型"))
    try:
        from ..db import fetch_all
        pools = await fetch_all("SELECT name FROM cluster_pools WHERE enabled=1 ORDER BY id")
        for row in pools or []:
            name = str(row["name"] or "").strip()
            if name and name != current:
                candidates.append((name, "可用算力池"))
    except Exception:
        pass
    # 默认模型和算力池都来自本地配置/数据库，必须先判断；
    # 只有二者都没有时才扫描平台模型，避免把网络探测放在聊天首包路径上。
    for key, source in candidates:
        if not is_light(key):
            return {"to": key, "reason": f"当前模型参数过小，已自动改用{source}"}
    try:
        platforms = await platform_models.reachable(cfg)
    except Exception:
        platforms = []
    scored: list[tuple[float, str, str]] = []
    for item in platforms:
        key = str(item.get("key") or "").strip()
        if not key or key == current or is_light(key, str(item.get("label") or "")):
            continue
        score = params_b(key, str(item.get("label") or "")) or 0
        scored.append((score, key, str(item.get("source_platform") or "本地平台")))
    for score, key, source in sorted(scored, reverse=True):
        candidates.append((key, f"{source} 模型"))
    for key, source in candidates:
        if not is_light(key):
            return {"to": key, "reason": f"当前模型参数过小，已自动改用{source}"}
    return None


async def maybe_escalate(body, cfg: dict[str, Any], fmt: str = "") -> dict[str, Any] | None:
    # 默认不替用户改模型：用户在选择器里点的是哪个，就用哪个。
    # 之前这里一发现「轻量模型 + 重任务」就悄悄换成别的模型，结果只有 1 个可选模型时
    # 也会换到选择器里根本没有的模型，界面显示的和实际回答的模型对不上。
    if not bool(cfg.get("model_fit_enabled", False)):
        return None
    current = str(getattr(body, "model", "") or "").strip()
    if not current or not is_light(current):
        return None
    message = str(getattr(body, "message", "") or "")
    if not needs_strong(message, fmt):
        return None
    target = await stronger_model(cfg, current)
    if not target:
        return None
    return {"from": current, **target}


async def auto_target(cfg: dict[str, Any], user: dict | None,
                      message: str, fmt: str = "") -> dict[str, Any] | None:
    """“自动 · 按任务”专用：用户显式勾了自动，才按任务挑模型。

    轻任务沿用默认模型，重任务挑用户真能用的模型里参数最大的那个。
    返回 None 表示没有可挑的候选，调用方按原默认路由走。
    """
    from . import access

    strong = needs_strong(message, fmt)

    async def usable(items: list[tuple[float, str, str]]) -> list[tuple[float, str, str]]:
        keep: list[tuple[float, str, str]] = []
        for score, key, source in items:
            if not key or any(key == k for _, k, _ in keep):
                continue
            if await access.can_use(user, key):
                keep.append((score, key, source))
        return keep

    local: list[tuple[float, str, str]] = []
    default = str(cfg.get("model") or "").strip()
    if default:
        local.append((params_b(default) or 0, default, "默认模型"))
    try:
        from ..db import fetch_all
        for row in await fetch_all("SELECT name FROM cluster_pools WHERE enabled=1 ORDER BY id"):
            name = str(row["name"] or "").strip()
            if name and all(name != k for _, k, _ in local):
                local.append((params_b(name) or 0, name, "算力池"))
    except Exception:
        pass
    local_ok = await usable(local)

    if strong:
        strong_local = [x for x in local_ok if not is_light(x[1])]
        if strong_local:
            score, key, source = sorted(strong_local, reverse=True)[0]
            return {"model": key, "task": "strong", "score": score,
                    "reason": f"重任务，用{source}里参数最大的"}
    else:
        if local_ok:
            hit = next((x for x in local_ok if x[1] == default), None)
            score, key, source = hit or sorted(local_ok, reverse=True)[0]
            return {"model": key, "task": "light", "score": score,
                    "reason": f"轻任务，沿用{source}"}

    # 本地候选都太小（或没有本地候选）时才去探平台模型，别把网络探测放在首包路径上；
    # 探测本身也可能卡在不可达的平台，给个上限，超时就按本地候选处理。
    try:
        from . import platform_models
        platforms = await asyncio.wait_for(platform_models.reachable(cfg), timeout=4)
    except Exception:
        platforms = []
    cands: list[tuple[float, str, str]] = []
    for item in platforms:
        key = str(item.get("key") or "").strip()
        if not key or any(key == k for _, k, _ in local_ok) or any(key == k for _, k, _ in cands):
            continue
        score = params_b(key, str(item.get("label") or "")) or 0
        cands.append((score, key, str(item.get("source_platform") or "本地平台")))
    remote_ok = await usable(cands)
    if remote_ok:
        score, key, source = sorted(remote_ok, reverse=True)[0]
        return {"model": key, "task": "strong" if strong else "light", "score": score,
                "reason": f"重任务，用{source}的模型" if strong else f"沿用{source}的模型"}
    if local_ok:
        score, key, source = sorted(local_ok, reverse=True)[0]
        return {"model": key, "task": "light", "score": score,
                "reason": f"没有更大的可用模型，沿用{source}"}
    return None

