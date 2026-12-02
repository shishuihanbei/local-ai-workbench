"""插件管理接口：清单、开关、重扫、当前钩子占用。"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ..errors import (
    PLUGIN_NOT_FOUND, error,
)
from ..db import audit
from ..security import admin_user
from ..services import plugins

router = APIRouter(prefix="/api/admin/plugins", tags=["plugins"])


class GlobalBody(BaseModel):
    enabled: bool


class PluginBody(BaseModel):
    enabled: bool


@router.get("")
async def list_plugins(user: dict = Depends(admin_user)):
    data = plugins.state()
    data["hooks"] = plugins.hooks_summary()
    data["timeout_seconds"] = plugins.PLUGIN_TIMEOUT
    return data


@router.post("/refresh")
async def rescan(user: dict = Depends(admin_user)):
    data = plugins.refresh()
    data["hooks"] = plugins.hooks_summary()
    await audit(user, "plugins.rescan", detail=f"{len(data['items'])} 个插件")
    return data


@router.post("/global")
async def set_global(body: GlobalBody, user: dict = Depends(admin_user)):
    data = plugins.set_global(body.enabled)
    data["hooks"] = plugins.hooks_summary()
    await audit(user, "plugins.global", detail="on" if body.enabled else "off")
    return data


@router.patch("/{plugin_id}")
async def toggle(plugin_id: str, body: PluginBody, user: dict = Depends(admin_user)):
    try:
        data = plugins.set_enabled(plugin_id, body.enabled)
    except KeyError as exc:
        raise error(404, "插件不存在", PLUGIN_NOT_FOUND) from exc
    data["hooks"] = plugins.hooks_summary()
    await audit(user, "plugins.toggle", target=plugin_id,
                detail="on" if body.enabled else "off")
    return data
