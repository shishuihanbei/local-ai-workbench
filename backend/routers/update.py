"""控制台自动更新接口（管理员）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from pydantic import BaseModel

from ..security import admin_user
from ..services import updater

router = APIRouter(prefix="/api/system/update", tags=["system"])


class ApplyBody(BaseModel):
    tag: str | None = None


@router.get("/check")
async def check_update(force: bool = False, user: dict = Depends(admin_user)):
    try:
        info = await updater.check_for_update(force=force)
    except Exception as exc:
        raise HTTPException(502, f"检查更新失败：{exc}") from exc
    return info


@router.get("/status")
async def update_status(user: dict = Depends(admin_user)):
    return {"ok": True, **updater.get_status()}


@router.post("/apply")
async def apply_update(body: ApplyBody | None = None, user: dict = Depends(admin_user)):
    info = updater._LATEST
    if not info or (body and body.tag and body.tag != info.get("tag")):
        try:
            info = (await updater.check_for_update(force=False)).get("latest")
        except Exception as exc:
            raise HTTPException(502, f"检查更新失败：{exc}") from exc
    if not info:
        raise HTTPException(404, "没有可用的 Release")
    result = await updater.check_for_update(force=False)
    if not result.get("has_update"):
        return {"ok": False, "msg": "当前已经是最新版本", "current": result.get("current")}
    if body and body.tag and body.tag != info.get("tag"):
        raise HTTPException(409, "目标版本和当前最新版本不一致，请重新检查更新")
    ok, msg = updater.start_update(info["tag"])
    return {"ok": ok, "msg": msg, "target": info["tag"]}
