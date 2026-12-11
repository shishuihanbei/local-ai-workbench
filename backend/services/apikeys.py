"""用户自建 API Key：只保存哈希，明文仅在生成时返回一次。"""
from __future__ import annotations

import hashlib
import secrets
import time
from typing import Any

from ..db import execute, fetch_all, fetch_one
from .. import ollama_tags
from . import access, hf_models, platform_deploy, platform_models

PREFIX = "sk-wb-"
MAX_ACTIVE = 20


def _hash(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _masked(prefix: str) -> str:
    return f"{prefix}…"


def _public(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "prefix": row["prefix"],
        "masked": _masked(row["prefix"]),
        "created_at": row["created_at"],
        "last_used_at": row.get("last_used_at"),
        "last_ip": row.get("last_ip") or "",
        "last_scope": row.get("last_scope") or "",
        "revoked": bool(row.get("revoked")),
        "username": row.get("username") or "",
    }


async def create(user: dict, name: str) -> tuple[str, dict[str, Any]]:
    name = (name or "").strip()[:40] or "默认密钥"
    active = await fetch_one(
        "SELECT COUNT(*) c FROM api_keys WHERE user_id=? AND revoked=0", (user["id"],))
    if int((active or {}).get("c") or 0) >= MAX_ACTIVE:
        raise ValueError(f"最多保留 {MAX_ACTIVE} 个有效密钥，请先撤销不用的")
    token = PREFIX + secrets.token_urlsafe(32)
    now = time.time()
    row_id = await execute(
        "INSERT INTO api_keys(user_id,name,prefix,key_hash,created_at) VALUES(?,?,?,?,?)",
        (user["id"], name, token[:16], _hash(token), now))
    row = await fetch_one(
        "SELECT k.*, u.username FROM api_keys k JOIN users u ON u.id=k.user_id WHERE k.id=?",
        (row_id,))
    return token, _public(row or {})


async def list_keys(user: dict, all_users: bool = False) -> list[dict[str, Any]]:
    if all_users and user.get("role") == "admin":
        rows = await fetch_all(
            "SELECT k.*, u.username FROM api_keys k JOIN users u ON u.id=k.user_id "
            "ORDER BY k.created_at DESC LIMIT 200")
    else:
        rows = await fetch_all(
            "SELECT k.*, u.username FROM api_keys k JOIN users u ON u.id=k.user_id "
            "WHERE k.user_id=? ORDER BY k.created_at DESC LIMIT 200", (user["id"],))
    return [_public(r) for r in rows]


async def revoke(user: dict, key_id: int, all_users: bool = True) -> bool:
    row = await fetch_one("SELECT id,user_id FROM api_keys WHERE id=?", (key_id,))
    if not row:
        return False
    if row["user_id"] != user["id"] and not (all_users and user.get("role") == "admin"):
        return False
    await execute("UPDATE api_keys SET revoked=1 WHERE id=?", (key_id,))
    return True


async def authenticate(raw: str, ip: str = "", scope: str = "") -> dict[str, Any] | None:
    raw = (raw or "").strip()
    if not raw:
        return None
    row = await fetch_one(
        "SELECT k.id key_id, k.name key_name, k.revoked, "
        "u.id, u.username, u.role, u.disabled "
        "FROM api_keys k JOIN users u ON u.id=k.user_id WHERE k.key_hash=?",
        (_hash(raw),))
    if not row or row["revoked"] or row["disabled"]:
        return None
    await execute(
        "UPDATE api_keys SET last_used_at=?, last_ip=?, last_scope=? WHERE id=?",
        (time.time(), ip[:64], scope[:10], row["key_id"]))
    return {"id": row["id"], "username": row["username"], "role": row["role"],
            "key_id": row["key_id"], "key_name": row["key_name"]}


def _local_ready(row: dict[str, Any], cfg: dict[str, Any], tags: set[str] | None = None) -> bool:
    """本地清单行是否真的已有可用副本。

    API Key 只暴露“当前真的能调用”的本地模型：没下载的 GGUF、没拉取的
    Ollama tag、没下载完的仓库都不出现在 /v1/models 里，也不会因为客户端
    读列表就触发任何下载。
    """
    from ..config import model_row_path
    if int(row.get("installable", 1)):
        path = model_row_path(cfg, row)
        expected = int(row.get("total_bytes") or 0)
        return bool(path.is_file() and (not expected or path.stat().st_size + 1024 >= expected))
    tag = str(row.get("ollama_tag") or ollama_tags.tag_for(
        row.get("key") or "", row.get("alias") or ""))
    if str(row.get("engine") or "").strip().lower() == "ollama" or tag:
        if not tag:
            return False
        if tags is None:
            tags = ollama_tags.local_tags(platform_deploy.ollama_models_dir(cfg))
        return ollama_tags.tag_in(tag, tags)
    return hf_models.downloaded(cfg, row["key"])


async def local_state(key: str) -> bool | None:
    """返回本地模型的就绪状态；不是本地清单里的模型返回 None。"""
    from ..config import load_config
    key = (key or "").strip()
    if not key:
        return None
    row = await fetch_one("SELECT * FROM models WHERE key=? OR alias=?", (key, key))
    if not row:
        return None
    return _local_ready(row, load_config())


async def local_unready(key: str) -> bool:
    """这个 key 是否是“本地清单里有、但还没下载完”的模型。"""
    return (await local_state(key)) is False


async def models_for(user: dict) -> list[dict[str, Any]]:
    """API 可用的本地与第三方模型，按用户权限过滤。

    本地模型必须已经下载/拉取完成；云端供应商模型本来就通过 API Key 远程调用，
    只标记为 api，不参与本地下载，也不显示“已下载”。
    """
    from ..config import load_config
    cfg = load_config()
    local_enabled = bool(cfg.get("local_enabled", True))
    allowed = await access.allowed_for(user)
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    if local_enabled:
        tags = ollama_tags.local_tags(platform_deploy.ollama_models_dir(cfg))
        for row in await fetch_all("SELECT * FROM models ORDER BY sort,key"):
            names = {row["key"]} | ({row["alias"]} if row.get("alias") else set())
            if allowed is not None and not (names & allowed):
                continue
            if row["key"] in seen or not _local_ready(row, cfg, tags):
                continue
            seen.add(row["key"])
            items.append({"id": row["key"], "label": row.get("label") or row["key"],
                          "owned_by": "local", "kind": "local", "downloadable": False})
        # 已启动平台里真实可调用的模型（Ollama tag、LM Studio、自定义 API）也要出现在
        # /v1/models；否则 API 客户端看不到默认模型，或看不到刚拉完的平台模型。
        for pm in await platform_models.reachable(cfg):
            mid = str(pm.get("key") or "")
            if not mid or mid in seen:
                continue
            seen.add(mid)
            items.append({
                "id": mid, "label": pm.get("label") or mid,
                "owned_by": pm.get("source_platform") or "platform",
                "kind": "api" if pm.get("api_direct") else "local",
                "downloadable": False,
            })
    for pool in await fetch_all("SELECT name,note FROM cluster_pools WHERE enabled=1 ORDER BY id"):
        name = str(pool.get("name") or "").strip()
        if not name or name in seen:
            continue
        if allowed is not None and name not in allowed:
            continue
        seen.add(name)
        items.append({"id": name, "label": name, "owned_by": "cluster", "kind": "cluster",
                      "downloadable": False})
    for p in await fetch_all("SELECT name,models FROM providers WHERE enabled=1 ORDER BY id"):
        for name in [x.strip() for x in (p["models"] or "").split(",") if x.strip()]:
            if name in seen:
                continue
            if allowed is not None and name not in allowed:
                continue
            seen.add(name)
            items.append({"id": name, "label": name, "owned_by": p["name"], "kind": "api",
                          "downloadable": False})
    return items
