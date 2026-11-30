"""轻量智能路由：规则 + 模型标签 + 失败备用。

这里刻意不做“模型效果打分”或在线学习，只用可解释的规则：

- 图片输入  -> 只选带视觉标签的模型
- 长文输入  -> 优先选上下文足够大的模型
- 代码任务  -> 优先选代码模型
- 简单短问  -> 优先选小模型 / 本地模型
- 复杂任务  -> 优先选参数更大、带推理标签的模型
- 重要请求  -> 同时给出 1~2 个备用模型，主模型首包失败时可切

总开关在配置里，默认关闭；关闭时路由完全保持原来的行为。
"""
from __future__ import annotations

import json
import re
from typing import Any

from ..config import load_config
from ..db import fetch_all, fetch_one
from . import access, model_fit, platform_models

INTENT_LABELS = {
    "vision": "图片理解",
    "code": "代码任务",
    "long": "长文处理",
    "reason": "复杂推理",
    "simple": "简单问答",
    "general": "日常对话",
}

_CODE_RE = re.compile(
    r"(?i)(代码|编程|脚本|函数|报错|异常|bug|debug|python|javascript|typescript|"
    r"java\b|golang|rust|c\+\+|sql|html|css|react|vue|api|接口|正则|爬虫|"
    r"算法|leetcode|单元测试|重构|编译|powershell|bash|docker|git\b)"
)
_LONG_RE = re.compile(r"(长文|全文|整本|合同|论文|报告|文档|资料|上下文|逐页|翻译这|总结这)")
_REASON_RE = re.compile(
    r"(推理|证明|分析|比较|权衡|方案|架构|设计|规划|为什么|原因|根因|排查|"
    r"复杂|多步|数学|逻辑|研究|评估|决策|对比)"
)
_CODE_NAME_RE = re.compile(
    r"(?i)(coder|codestral|starcoder|deepseek-coder|qwen.*code|codex|devstral)"
)
_REASON_NAME_RE = re.compile(
    r"(?i)(reason|deepseek-r1|\br1\b|qwq|thinking|o1|o3|o4|qwq|marco-o)"
)

_CJK_RE = re.compile(r"[\u3400-\u9fff]")


def enabled(cfg: dict[str, Any] | None = None) -> bool:
    cfg = cfg or load_config()
    return bool(cfg.get("smart_routing_enabled", False))


def approx_tokens(text: str) -> int:
    """粗略 token 估算：中文按 1 字 1 token，其他按 3 字符 1 token。"""
    text = str(text or "")
    cjk = len(_CJK_RE.findall(text))
    return int(cjk + max(0, len(text) - cjk) / 3)


def _context_tokens(model: str) -> int:
    """从模型名推断上下文长度；推断不到就返回 0，不假装知道。"""
    low = str(model or "").lower()
    m = re.search(r"(\d+(?:\.\d+)?)\s*([km])(?:[-_ ]?(?:ctx|context))?", low)
    if m:
        value = float(m.group(1)) * (1024 if m.group(2) == "k" else 1024 * 1024)
        return int(value)
    if "gemini" in low:
        return 1024 * 1024
    if "claude" in low:
        return 200 * 1024
    if "gpt-4.1" in low or "gpt-4o" in low:
        return 128 * 1024
    if "glm-4" in low:
        return 128 * 1024
    if "deepseek" in low:
        return 64 * 1024
    if "qwen" in low:
        return 32 * 1024
    if "phi-4" in low or "phi4" in low:
        return 128 * 1024
    if "llama-3" in low or "llama3" in low:
        return 8 * 1024
    if "mistral" in low:
        return 32 * 1024
    if "gemma-3" in low or "gemma3" in low:
        return 32 * 1024
    return 0


def _cloud_quality(name: str) -> float:
    low = str(name or "").lower()
    score = 17.0
    if any(k in low for k in ("flash", "mini", "nano", "lite", "small")):
        score -= 3.0
    if any(k in low for k in ("pro", "max", "plus", "ultra")):
        score += 8.0
    if "turbo" in low:
        score += 2.0
    return score


def model_tags(model: str, category: str = "", label: str = "",
               family: str = "", local: bool = False) -> dict[str, Any]:
    model = str(model or "")
    low = f"{model} {label} {family}".lower()
    vision = str(category or "").lower() == "vision" or platform_models.is_vision_model(model)
    # 智谱 GLM-4.6V / GLM-4V 这类命名不在通用视觉规则里，单独识别。
    if not vision and "glm" in low and re.search(r"\d(?:\.\d+)?v(?:-|$)", low):
        vision = True
    code = str(category or "").lower() == "code" or bool(_CODE_NAME_RE.search(low))
    reason = bool(_REASON_NAME_RE.search(low))
    params = model_fit.params_b(model, label)
    if params is None:
        # 少数小模型名字里不带“B”，按公开规格补一个常用值，避免 0.5B 排在 3.8B 前面。
        if "phi4-mini" in low or "phi-4-mini" in low:
            params = 3.8
        elif "qwen2.5:0.5b" in low or "qwen2.5-0.5b" in low:
            params = 0.5
    context = _context_tokens(model)
    return {
        "vision": bool(vision),
        "code": bool(code),
        "reason": bool(reason),
        "params_b": params,
        "context_tokens": context,
        "local": bool(local),
    }


def tag_labels(tags: dict[str, Any]) -> list[str]:
    out: list[str] = []
    if tags.get("vision"):
        out.append("视觉")
    if tags.get("code"):
        out.append("代码")
    if tags.get("reason"):
        out.append("推理")
    ctx = int(tags.get("context_tokens") or 0)
    if ctx >= 1024 * 1024:
        out.append(f"{ctx // (1024 * 1024)}M 上下文")
    elif ctx >= 1024:
        out.append(f"{ctx // 1024}K 上下文")
    params = tags.get("params_b")
    if params:
        out.append(f"{params:g}B")
    if tags.get("local"):
        out.append("本地")
    return out


def _is_local_base(base: str) -> bool:
    low = str(base or "").lower()
    return any(k in low for k in ("127.0.0.1", "localhost", "0.0.0.0", "192.168.",
                                  "10.0.", "172.16.", "172.17.", "172.18.", "172.19.",
                                  "172.2", "172.30.", "172.31."))


def _provider_category(model: str) -> str:
    if platform_models.is_vision_model(model):
        return "vision"
    if _CODE_NAME_RE.search(str(model or "")):
        return "code"
    return "text"


def _public_candidate(c: dict[str, Any]) -> dict[str, Any]:
    tags = dict(c.get("tags") or {})
    return {
        "id": c.get("id"),
        "provider": c.get("provider"),
        "provider_id": c.get("provider_id"),
        "source": c.get("source"),
        "model": c.get("model"),
        "label": c.get("label") or c.get("model"),
        "kind": c.get("kind") or "cloud",
        "tags": tags,
        "tag_labels": tag_labels(tags),
        "price_in": float(c.get("price_in") or 0),
        "price_out": float(c.get("price_out") or 0),
        "base": c.get("base") if c.get("kind") == "platform" else "",
    }


def _candidate(*, provider: str, provider_id: int | None, base: str, key: str,
               model: str, source: str, kind: str, label: str = "",
               category: str = "", family: str = "", local: bool = False,
               price_in: float = 0.0, price_out: float = 0.0,
               aliases: set[str] | None = None) -> dict[str, Any]:
    tags = model_tags(model, category, label, family, local)
    return {
        "id": f"{kind}:{(provider_id or provider)}:{model}",
        "provider": provider,
        "provider_id": provider_id,
        "base": str(base or "").rstrip("/"),
        "key": str(key or ""),
        "model": str(model or ""),
        "label": str(label or model or ""),
        "source": source,
        "kind": kind,
        "tags": tags,
        "tag_labels": tag_labels(tags),
        "price_in": float(price_in or 0),
        "price_out": float(price_out or 0),
        "aliases": set(aliases or {model}),
    }


async def candidates(cfg: dict[str, Any] | None = None,
                     user: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """汇总当前可用的本地平台 / llama.cpp / 云端供应商模型，并打上标签。"""
    cfg = cfg or load_config()
    allowed = await access.allowed_for(user) if user else None
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    seen_models: set[str] = set()

    def add(item: dict[str, Any]) -> None:
        key = (item.get("base") or "", item.get("model") or "")
        if not item.get("model") or key in seen:
            return
        # 同一个模型同时出现在 Ollama 和 llama.cpp 时只保留先探测到的平台副本，
        # 避免页面上出现两个同名模型、备用链里也重复。
        if item["model"] in seen_models:
            return
        names = set(item.get("aliases") or set()) | {item["model"]}
        if allowed is not None and not (names & allowed):
            return
        seen.add(key)
        seen_models.add(item["model"])
        out.append(item)

    local_enabled = bool(cfg.get("local_enabled", True))
    default_model = str(cfg.get("model") or "").strip()

    # 1) 已启动的本地平台（Ollama / vLLM / LM Studio / 自定义 OpenAI 兼容服务）
    if local_enabled:
        try:
            for pm in await platform_models.reachable(cfg):
                add(_candidate(
                    provider=str(pm.get("source_platform") or pm.get("platform_key") or "本地平台"),
                    provider_id=None,
                    base=str(pm.get("base_url") or ""),
                    key="",
                    model=str(pm.get("key") or ""),
                    source=f"本地 {pm.get('source_platform') or '平台'}",
                    kind="platform",
                    label=str(pm.get("label") or ""),
                    category=str(pm.get("category") or "text"),
                    family=str(pm.get("family") or ""),
                    local=True,
                ))
        except Exception:
            pass

    # 2) llama.cpp 当前加载的默认模型（平台列表不包含 llama.cpp）
    if local_enabled and default_model:
        row = await fetch_one("SELECT key,alias,label,family,category,engine FROM models "
                              "WHERE key=? OR alias=?", (default_model, default_model))
        engine = str((row or {}).get("engine") or "").strip().lower()
        if not row or engine != "ollama":
            add(_candidate(
                provider="local",
                provider_id=None,
                base=str(cfg.get("upstream_base") or ""),
                key=str(cfg.get("upstream_key") or ""),
                model=default_model,
                source="本机 llama.cpp",
                kind="local",
                label=str((row or {}).get("label") or default_model),
                category=str((row or {}).get("category") or "text"),
                family=str((row or {}).get("family") or ""),
                local=True,
                aliases={default_model, str((row or {}).get("key") or ""),
                         str((row or {}).get("alias") or "")},
            ))

    # 3) 已启用的第三方供应商
    providers = await fetch_all("SELECT * FROM providers WHERE enabled=1 ORDER BY id")
    for p in providers:
        try:
            from .secrets_store import decrypt
            api_key = decrypt(p.get("api_key"))
        except Exception:
            api_key = ""
        models = [x.strip() for x in str(p.get("models") or "").split(",") if x.strip()]
        local = _is_local_base(str(p.get("base_url") or ""))
        for model in models:
            add(_candidate(
                provider=str(p.get("name") or "供应商"),
                provider_id=int(p.get("id") or 0),
                base=str(p.get("base_url") or ""),
                key=api_key,
                model=model,
                source=("本地兼容 API" if local else f"云端 {p.get('name') or ''}"),
                kind="provider",
                label=model,
                category=_provider_category(model),
                local=local,
                price_in=float(p.get("price_in") or 0),
                price_out=float(p.get("price_out") or 0),
            ))
    return out


def _message_input(body, messages: list[dict] | None = None) -> tuple[str, bool]:
    text = str(getattr(body, "message", "") or "")
    has_image = bool(getattr(body, "vision", False))
    if messages:
        for m in messages:
            if not isinstance(m, dict) or m.get("role") != "user":
                continue
            content = m.get("content")
            if isinstance(content, str):
                text = content
                continue
            if isinstance(content, list):
                parts: list[str] = []
                for part in content:
                    if isinstance(part, str):
                        parts.append(part)
                    elif isinstance(part, dict):
                        if part.get("type") in ("image_url", "input_image") or part.get("image_url"):
                            has_image = True
                        if isinstance(part.get("text"), str):
                            parts.append(part["text"])
                if parts:
                    text = "\n".join(parts)
    return text, has_image


def classify(text: str, has_image: bool = False, output_format: str = "",
             attachment_count: int = 0) -> dict[str, Any]:
    text = str(text or "")
    tokens = approx_tokens(text)
    signals: list[str] = []
    if has_image:
        signals.append("带图片输入")
        return {"intent": "vision", "intent_label": INTENT_LABELS["vision"],
                "tokens": tokens, "signals": signals}
    m = _CODE_RE.search(text)
    if m:
        signals.append(f"命中代码关键词：{m.group(1)}")
        if tokens >= 4000:
            signals.append(f"输入约 {tokens:,} tokens，同时要求长上下文")
        return {"intent": "code", "intent_label": INTENT_LABELS["code"],
                "tokens": tokens, "signals": signals}
    if tokens >= 6000 or (_LONG_RE.search(text) and tokens >= 1500):
        signals.append(f"输入约 {tokens:,} tokens，超过长文阈值")
        return {"intent": "long", "intent_label": INTENT_LABELS["long"],
                "tokens": tokens, "signals": signals}
    if _REASON_RE.search(text) or tokens >= 600 or output_format:
        if output_format:
            signals.append(f"要求生成 {output_format}")
        if _REASON_RE.search(text):
            signals.append("命中复杂任务关键词")
        if tokens >= 600:
            signals.append(f"输入约 {tokens:,} tokens")
        return {"intent": "reason", "intent_label": INTENT_LABELS["reason"],
                "tokens": tokens, "signals": signals}
    if tokens <= 80 and attachment_count <= 0:
        signals.append(f"短问答，约 {tokens} tokens")
        return {"intent": "simple", "intent_label": INTENT_LABELS["simple"],
                "tokens": tokens, "signals": signals}
    signals.append(f"普通任务，约 {tokens} tokens")
    return {"intent": "general", "intent_label": INTENT_LABELS["general"],
            "tokens": tokens, "signals": signals}


def _quality(c: dict[str, Any]) -> float:
    t = c.get("tags") or {}
    q = 10.0 + min(float(t.get("params_b") or 0), 70.0) * 0.7
    if t.get("reason"):
        q += 8.0
    if t.get("code"):
        q += 4.0
    if c.get("kind") == "provider" and not t.get("local"):
        q = max(q, _cloud_quality(str(c.get("model") or "")))
    elif c.get("kind") in ("platform", "local"):
        q += 2.0
    return q


def _sort_key(c: dict[str, Any], intent: str, tokens: int) -> tuple:
    t = c.get("tags") or {}
    local = 1.0 if t.get("local") else 0.0
    price = float(c.get("price_in") or 0) + float(c.get("price_out") or 0) * 2
    quality = _quality(c)
    params = float(t.get("params_b") or 0)
    context = int(t.get("context_tokens") or 0)

    if intent == "vision":
        return (1 if t.get("vision") else 0, quality, -price, -params)
    if intent == "code":
        return (1 if t.get("code") else 0, quality + (0 if local else 2.0), -price, -params)
    if intent == "long":
        enough = 1 if context >= tokens else 0
        return (enough, context, quality, -price)
    if intent == "simple":
        # 便宜、快、短问答够用：小模型优先，本地略加分，不让 0.5B 之外的大模型抢
        return (-params if params else -8.0, local, -price, quality)
    if intent == "reason":
        return (1 if t.get("reason") else 0, quality + (0 if local else 2.0), context, -price)
    # 日常对话：本地免费加分，质量够用就留在本地；复杂时才让云端/大模型上来
    return (quality + local * 8.0, context, -price, -params)


def _reason(c: dict[str, Any], intent: str, info: dict[str, Any]) -> str:
    labels = "、".join(c.get("tag_labels") or []) or "通用"
    signals = "；".join(info.get("signals") or [])
    return (f"识别为{INTENT_LABELS.get(intent, intent)}"
            + (f"（{signals}）" if signals else "")
            + f"，选择 {c.get('source')} 的 {c.get('model')}（{labels}）")


def pick(candidates_list: list[dict[str, Any]], info: dict[str, Any]) -> tuple[dict, list[dict]]:
    """按意图排序，返回主模型和最多两个备用模型。"""
    intent = str(info.get("intent") or "general")
    tokens = int(info.get("tokens") or 0)
    pool = list(candidates_list or [])
    if intent == "vision":
        pool = [c for c in pool if (c.get("tags") or {}).get("vision")]
    elif intent == "long":
        capable = [c for c in pool
                   if int((c.get("tags") or {}).get("context_tokens") or 0) >= tokens]
        if capable:
            pool = capable
    if not pool:
        return {}, []
    ranked = sorted(pool, key=lambda c: _sort_key(c, intent, tokens), reverse=True)
    primary = ranked[0]
    rest = ranked[1:]
    # 主模型是云端时，备用优先本地；主模型是本地时，备用优先云端。
    primary_local = bool((primary.get("tags") or {}).get("local"))
    def backup_key(c):
        is_local = bool((c.get("tags") or {}).get("local"))
        return (1 if is_local != primary_local else 0, _sort_key(c, intent, tokens))
    rest = sorted(rest, key=backup_key, reverse=True)
    # 先取一个“另一侧”的备用，再取一个同侧备用，保证本地/云端至少各有一个退路。
    picked: list[dict] = []
    opposite = next((c for c in rest if bool((c.get("tags") or {}).get("local")) != primary_local), None)
    same = next((c for c in rest if bool((c.get("tags") or {}).get("local")) == primary_local), None)
    if opposite:
        picked.append(opposite)
    if same:
        picked.append(same)
    for c in rest:
        if c not in picked:
            picked.append(c)
    return primary, picked[:2]


def _decision(c: dict[str, Any], info: dict[str, Any], fallbacks: list[dict],
              switched: bool = False) -> dict[str, Any]:
    return {
        "provider": c.get("provider"),
        "provider_id": c.get("provider_id"),
        "base": c.get("base"),
        "key": c.get("key"),
        "model": c.get("model"),
        "strategy": "smart",
        "reason": _reason(c, str(info.get("intent") or "general"), info),
        "route_id": None,
        "fallback": [
            {
                "provider": f.get("provider"),
                "provider_id": f.get("provider_id"),
                "model": f.get("model"),
                "base": f.get("base") if f.get("kind") == "platform" else "",
                "reason": f"备用 {i + 1}",
            }
            for i, f in enumerate(fallbacks)
        ],
        "price_in": float(c.get("price_in") or 0),
        "price_out": float(c.get("price_out") or 0),
        "smart": {
            "intent": info.get("intent"),
            "intent_label": info.get("intent_label"),
            "signals": info.get("signals") or [],
            "tokens": info.get("tokens"),
            "tag_labels": c.get("tag_labels") or [],
            "source": c.get("source"),
            "switched": bool(switched),
            "fallback_count": len(fallbacks),
        },
    }


async def route(body, cfg: dict[str, Any] | None = None,
                user: dict[str, Any] | None = None,
                messages: list[dict] | None = None) -> dict[str, Any] | None:
    """给聊天/OpenAI 请求做一次智能选择；未启用或没有候选时返回 None。"""
    cfg = cfg or load_config()
    if not enabled(cfg):
        return None
    text, has_image = _message_input(body, messages)
    info = classify(text, has_image,
                    str(getattr(body, "output_format", "") or ""),
                    len(getattr(body, "attachments", []) or []))
    pool = await candidates(cfg, user)
    if not pool:
        return None
    primary, fallbacks = pick(pool, info)
    if not primary:
        # 例如带图片但没有任何视觉模型：保持原选择，让原来的视觉提示去报错，
        # 不在这里悄悄换成纯文本模型把图片丢掉。
        return None
    return _decision(primary, info, fallbacks)


async def preview(text: str, has_image: bool = False, output_format: str = "",
                  cfg: dict[str, Any] | None = None,
                  user: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = cfg or load_config()
    info = classify(text, has_image, output_format)
    pool = await candidates(cfg, user)
    primary, fallbacks = pick(pool, info)
    return {
        "enabled": enabled(cfg),
        "intent": info.get("intent"),
        "intent_label": info.get("intent_label"),
        "signals": info.get("signals") or [],
        "tokens": info.get("tokens"),
        "primary": _public_candidate(primary) if primary else None,
        "fallbacks": [_public_candidate(c) for c in fallbacks],
        "candidates": [_public_candidate(c) for c in pool],
    }


async def materialize_fallbacks(decision: dict[str, Any],
                                cfg: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """把公开的备用列表还原成带 base/key 的调用目标（只在首包失败时才调用）。"""
    cfg = cfg or load_config()
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in decision.get("fallback") or []:
        if not isinstance(item, dict):
            continue
        provider_id = item.get("provider_id")
        model = str(item.get("model") or "")
        if not model:
            continue
        base, key, provider, price_in, price_out = "", "", str(item.get("provider") or ""), 0.0, 0.0
        if provider_id not in (None, 0, ""):
            row = await fetch_one("SELECT * FROM providers WHERE id=? AND enabled=1",
                                  (int(provider_id),))
            if not row:
                continue
            try:
                from .secrets_store import decrypt
                key = decrypt(row.get("api_key"))
            except Exception:
                key = ""
            base = str(row.get("base_url") or "")
            provider = str(row.get("name") or provider)
            price_in = float(row.get("price_in") or 0)
            price_out = float(row.get("price_out") or 0)
        elif item.get("base"):
            base = str(item.get("base") or "")
        elif provider == "local":
            base = str(cfg.get("upstream_base") or "")
            key = str(cfg.get("upstream_key") or "")
        if not base:
            continue
        pair = (base.rstrip("/"), model)
        if pair in seen:
            continue
        seen.add(pair)
        out.append({
            "provider": provider, "provider_id": provider_id, "base": base.rstrip("/"),
            "key": key, "model": model, "price_in": price_in, "price_out": price_out,
        })
    return out


def public_state(candidates_list: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [_public_candidate(c) for c in candidates_list]
