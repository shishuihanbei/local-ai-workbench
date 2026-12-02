"""路由决策：本地优先 / 云端优先 / 手动指定，带 fallback 链。

返回的 decision 会原样写进 requests.decision_json，便于事后解释“为什么走这条”。
"""
from __future__ import annotations

import json

from ..config import load_config
from ..db import fetch_all, fetch_one
from ..errors import PROVIDER_DISABLED
from .. import ollama_tags
from . import platform_models
from .secrets_store import decrypt


async def _providers() -> list[dict]:
    return await fetch_all("SELECT * FROM providers WHERE enabled=1 ORDER BY id")


async def _disabled_reason(model_name: str) -> str | None:
    """请求的模型属于“已停用”的供应商或算力池时，给一句能看懂的原因。

    以前这种情况会一路落到本机 llama.cpp，报出来的却是
    `All connection attempts failed`——用户看不出是自己把供应商关了。
    """
    if not model_name:
        return None
    # 同名的本地模型优先：本地真有这个模型就不该被远端供应商状态挡住
    if await fetch_one("SELECT key FROM models WHERE key=? OR alias=?", (model_name, model_name)):
        return None
    # 还有别的启用供应商挂着这个模型时，交给正常的手动命中逻辑走
    for p in await fetch_all("SELECT models FROM providers WHERE enabled=1"):
        if model_name in _models_of(p):
            return None
    for p in await fetch_all("SELECT name, models FROM providers WHERE enabled=0 ORDER BY id"):
        if model_name in _models_of(p):
            return (f"模型 {model_name} 属于供应商「{p['name']}」，它现在是停用状态。"
                    f"到控制台「模型」页启用「{p['name']}」，或换一个能用的模型。")
    pool = await fetch_one("SELECT name FROM cluster_pools WHERE name=? AND enabled=0",
                           (model_name,))
    if pool:
        return (f"算力池「{pool['name']}」现在是停用状态，暂时不会派活。"
                f"到控制台「算力」页启用它，或换一个模型。")
    return None


def _models_of(p: dict) -> list[str]:
    return [m.strip() for m in (p.get("models") or "").split(",") if m.strip()]


async def resolve(body, cfg: dict | None = None, user: dict | None = None,
                 messages: list[dict] | None = None) -> dict:
    cfg = cfg or load_config()
    if getattr(body, "model", None):
        pool = await fetch_one("SELECT * FROM cluster_pools WHERE name=? AND enabled=1",
                               (body.model,))
        if pool:
            return {
                "provider": f"算力池 · {pool['name']}",
                "provider_id": None,
                "pool": pool["name"],
                "pool_id": pool["id"],
                "strategy": pool.get("strategy"),
                "base": "",
                "key": "",
                "model": pool["name"],
                "reason": f"请求模型 {pool['name']} 命中多机算力池",
                "route_id": None,
                "fallback": [],
                "price_in": 0.0,
                "price_out": 0.0,
            }
    if body.model:
        # 模型名挂在“被关掉”的供应商/算力池上时必须明确报出来，不能静默改走本机。
        # 这里要在“没有可用供应商就回落本地”之前判断，否则停用后只剩本机时永远发现不了。
        why_disabled = await _disabled_reason(body.model)
        if why_disabled:
            return {"provider": "local", "provider_id": None, "pool": None, "strategy": "local",
                    "base": "", "key": "", "model": body.model, "route_id": None, "fallback": [],
                    "price_in": 0.0, "price_out": 0.0, "disabled": True,
                    "code": PROVIDER_DISABLED, "reason": why_disabled}
    if cfg.get("smart_routing_enabled"):
        from . import smart_routing
        smart = await smart_routing.route(body, cfg, user=user, messages=messages)
        if smart:
            return smart
    local_enabled = bool(cfg.get("local_enabled", True))
    local = {
        "provider": "local",
        "provider_id": None,
        "base": str(cfg.get("upstream_base") or "").rstrip("/"),
        "key": str(cfg.get("upstream_key") or ""),
        "model": body.model or cfg.get("model") or "local",
        "strategy": "local",
        "reason": "本地上游（llama.cpp）",
        "route_id": None,
        "fallback": [],
        "price_in": 0.0,
        "price_out": 0.0,
    }

    selected_model = body.model or str(cfg.get("model") or "")
    wanted = {selected_model}
    if selected_model:
        row = await fetch_one("SELECT key,alias,engine FROM models WHERE key=? OR alias=?",
                              (selected_model, selected_model))
        if row and str(row.get("engine") or "").strip().lower() == "ollama":
            tag = ollama_tags.tag_for(row["key"], row.get("alias") or "")
            if tag:
                wanted.add(tag)
    if local_enabled and selected_model:
        for platform_model in await platform_models.reachable(cfg):
            pm_key = str(platform_model["key"] or "")
            if pm_key == selected_model or any(
                    ollama_tags.tag_in(w, [pm_key]) for w in wanted if w):
                reason = (f"请求模型 {selected_model} 命中本地平台 {platform_model['source_platform']}"
                          if body.model else
                          f"默认模型 {selected_model} 命中本地平台 {platform_model['source_platform']}")
                return {
                    "provider": platform_model["source_platform"],
                    "provider_id": None,
                    "base": platform_model["base_url"],
                    "key": "",
                    "model": pm_key,
                    "strategy": "platform",
                    "reason": reason,
                    "route_id": None,
                    "fallback": [],
                    "price_in": 0.0,
                    "price_out": 0.0,
                }

    providers = await _providers()
    for p in providers:
        try:
            p["api_key"] = decrypt(p.get("api_key"))
        except Exception:
            p["api_key"] = ""
    if not providers:
        if local_enabled:
            return local
        return {**local, "base": "", "disabled": True,
                "reason": "本地部署已关闭，且没有可用的第三方供应商"}

    route = await fetch_one("SELECT * FROM routes WHERE enabled=1 ORDER BY id LIMIT 1")
    strategy = (route or {}).get("strategy", "local_first")
    model_map = {}
    if route:
        try:
            model_map = json.loads(route.get("model_map") or "{}")
        except Exception:
            model_map = {}

    by_id = {p["id"]: p for p in providers}
    # 手动：请求里的 model 命中某供应商的模型清单
    if body.model:
        for p in providers:
            if body.model in _models_of(p):
                target = model_map.get(body.model, body.model)
                return {
                    "provider": p["name"], "provider_id": p["id"],
                    "base": p["base_url"].rstrip("/"), "key": p["api_key"],
                    "model": target, "strategy": "manual",
                    "reason": f"请求模型 {body.model} 命中供应商 {p['name']}",
                    "route_id": (route or {}).get("id"),
                    "fallback": json.loads((route or {}).get("fallback") or "[]"),
                    "price_in": p["price_in"], "price_out": p["price_out"],
                }

    if not local_enabled and body.model:
        row = await fetch_one("SELECT key FROM models WHERE key=? OR alias=?", (body.model, body.model))
        if row:
            return {**local, "base": "", "disabled": True,
                    "reason": "本地部署已关闭，不能调用本地模型"}

    preferred = None
    if route and route.get("provider_id") in by_id:
        preferred = by_id[route["provider_id"]]
    elif strategy == "cloud_first":
        preferred = providers[0]

    if strategy == "cloud_first" and preferred:
        target = model_map.get(local["model"], local["model"])
        if not body.model and not model_map.get(local["model"]):
            target = (_models_of(preferred) or [target])[0]
        return {
            "provider": preferred["name"], "provider_id": preferred["id"],
            "base": preferred["base_url"].rstrip("/"), "key": preferred["api_key"],
            "model": target,
            "strategy": "cloud_first",
            "reason": f"云端优先，选用 {preferred['name']}",
            "route_id": (route or {}).get("id"),
            "fallback": json.loads((route or {}).get("fallback") or "[]"),
            "price_in": preferred["price_in"], "price_out": preferred["price_out"],
        }
    if not local_enabled:
        chosen = preferred or providers[0]
        target = model_map.get(local["model"], local["model"])
        if not body.model and not model_map.get(local["model"]):
            target = (_models_of(chosen) or [target])[0]
        return {
            "provider": chosen["name"], "provider_id": chosen["id"],
            "base": chosen["base_url"].rstrip("/"), "key": chosen["api_key"],
            "model": target,
            "strategy": "cloud_fallback",
            "reason": f"本地部署已关闭，自动改用 {chosen['name']}",
            "route_id": (route or {}).get("id"),
            "fallback": [],
            "price_in": chosen["price_in"], "price_out": chosen["price_out"],
        }
    return local


async def materialize_fallbacks(decision: dict, cfg: dict | None = None) -> list[dict]:
    """智能路由的备用目标；首包失败时才需要真正解密供应商 Key。"""
    if not decision.get("fallback") or decision.get("strategy") != "smart":
        return []
    from . import smart_routing
    return await smart_routing.materialize_fallbacks(decision, cfg)
