"""扩展市场管理面：目录、自定义源、安装/更新/卸载。

安装只把包落到「待审批」，真正的授权动作仍在技能页/智能体页完成，
市场这边只负责来源可复现（固定 tag/commit、sha256）与包安全。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from ..db import audit
from ..errors import (MARKET_DOWNLOAD_FAILED, MARKET_INSTALL_FAILED, MARKET_ITEM_NOT_FOUND,
                      MARKET_NOT_INSTALLED, MARKET_REGISTRY_INVALID, MARKET_REGISTRY_NOT_FOUND,
                      error)
from ..security import admin_user
from ..services import marketplace
from ..services.executor import run_blocking
from .danger import reject_legacy_danger

router = APIRouter(prefix="/api/admin/marketplace", tags=["marketplace"])

# T27：市场侧 catalog()/refresh 会同步 httpx 拉取扩展源，add/update/remove/uninstall 是同步
# sqlite3 写。全部搬进阻塞线程池执行——留在事件循环上会卡住循环，连带钉死循环内未提交的写事务。


class RegistryBody(BaseModel):
    name: str = Field(default="", max_length=60)
    kind: str = Field(default="json", max_length=10)
    url: str = Field(default="", max_length=500)


class RegistryPatch(BaseModel):
    name: str | None = Field(default=None, max_length=60)
    url: str | None = Field(default=None, max_length=500)
    enabled: bool | None = None
    sort: int | None = None


class InstallBody(BaseModel):
    slug: str = Field(..., max_length=64)
    type: str = Field(default="", max_length=10)


def _fail(exc: Exception) -> Exception:
    text = str(exc) or exc.__class__.__name__
    if isinstance(exc, KeyError):
        return error(404, "扩展源不存在", MARKET_REGISTRY_NOT_FOUND)
    if "下载" in text or "HTTP" in text or "sha256" in text:
        return error(400, text, MARKET_DOWNLOAD_FAILED)
    if isinstance(exc, ValueError):
        return error(400, text, MARKET_INSTALL_FAILED)
    return error(400, f"扩展处理失败：{text}", MARKET_INSTALL_FAILED)


@router.get("")
async def overview(q: str = "", type: str = "", tag: str = "",
                   user: dict = Depends(admin_user)) -> dict[str, Any]:
    regs = await run_blocking(marketplace.list_registries)
    items = await run_blocking(marketplace.catalog)
    hits = await run_blocking(marketplace.search, items, q, type, tag)
    tags = sorted({t for item in items for t in (item.get("tags") or [])})
    return {
        "registries": regs,
        "featured": await run_blocking(marketplace.featured),
        "items": hits,
        "installed": await run_blocking(marketplace.installed_list),
        "tags": tags,
        "limits": {
            "download_mb": marketplace.MAX_DOWNLOAD // (1024 * 1024),
            "cache_ttl": marketplace.CACHE_TTL,
            "registry_kb": 4096,
        },
        "schema": marketplace.SCHEMA,
    }


@router.post("/refresh")
async def refresh(user: dict = Depends(admin_user)) -> dict[str, Any]:
    """强制重取所有启用的源，忽略缓存。"""
    errors = []
    for reg in await run_blocking(marketplace.list_registries):
        if not reg["enabled"]:
            continue
        try:
            await run_blocking(marketplace._read_registry, reg, True)
        except Exception as exc:  # noqa: BLE001
            errors.append({"id": reg["id"], "name": reg["name"], "error": str(exc)[:200]})
    await audit(user, "marketplace.refresh", "全部扩展源", f"errors={len(errors)}")
    return {"refreshed": True, "errors": errors}


@router.get("/items/{slug}")
async def item_detail(slug: str, type: str = "", user: dict = Depends(admin_user)) -> dict[str, Any]:
    item = await run_blocking(marketplace.find_item, slug, type)
    if not item:
        raise error(404, "市场里没有这个扩展", MARKET_ITEM_NOT_FOUND)
    return item


@router.post("/registries")
async def add_registry(body: RegistryBody, user: dict = Depends(admin_user)) -> dict[str, Any]:
    try:
        reg = await run_blocking(marketplace.add_registry, body.name, body.kind, body.url)
    except Exception as exc:  # noqa: BLE001
        if isinstance(exc, ValueError):
            raise error(400, str(exc), MARKET_REGISTRY_INVALID) from exc
        raise _fail(exc) from exc
    await audit(user, "marketplace.registry.add", reg["name"], f"{reg['kind']} {reg['url']}")
    return reg


@router.patch("/registries/{rid}")
async def patch_registry(rid: int, body: RegistryPatch,
                         user: dict = Depends(admin_user)) -> dict[str, Any]:
    payload = {k: v for k, v in body.model_dump().items() if v is not None}
    try:
        await run_blocking(marketplace.update_registry, rid, **payload)
    except KeyError as exc:
        raise error(404, "扩展源不存在", MARKET_REGISTRY_NOT_FOUND) from exc
    await audit(user, "marketplace.registry.update", str(rid), str(payload)[:200])
    return {"updated": rid}


@router.delete("/registries/{rid}")
async def delete_registry(rid: int, request: Request,
                          user: dict = Depends(admin_user)) -> dict[str, Any]:
    reject_legacy_danger("admin.market.registry.delete")
    try:
        await run_blocking(marketplace.remove_registry, rid)
    except KeyError as exc:
        raise error(404, "扩展源不存在", MARKET_REGISTRY_NOT_FOUND) from exc
    await audit(user, "marketplace.registry.delete", str(rid), "")
    return {"deleted": rid}


@router.post("/install")
async def install(body: InstallBody, request: Request,
                  user: dict = Depends(admin_user)) -> dict[str, Any]:
    reject_legacy_danger("admin.market.install")
    item = await run_blocking(marketplace.find_item, body.slug, body.type)
    if not item:
        raise error(404, "市场里没有这个扩展", MARKET_ITEM_NOT_FOUND)
    try:
        result = await marketplace.install(item)
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc
    await audit(user, "marketplace.install", item["name"],
                f"slug={item['slug']} type={item['type']} sha={result.get('sha256', '')[:12]}")
    return {**result, "approve_path": "skills" if item["type"] == "skill" else "agents"}


@router.delete("/installed/{slug}")
async def uninstall(slug: str, request: Request, type: str = "",
                    user: dict = Depends(admin_user)) -> dict[str, Any]:
    reject_legacy_danger("admin.market.uninstall")
    kinds = [type] if type else ["skill", "agent"]
    removed = ""
    for kind in kinds:
        try:
            await run_blocking(marketplace.uninstall, slug, kind)
            removed = kind
            break
        except KeyError:
            continue
    if not removed:
        raise error(404, "这个扩展还没装过", MARKET_NOT_INSTALLED)
    await audit(user, "marketplace.uninstall", slug, f"type={removed}")
    return {"deleted": slug, "type": removed}
