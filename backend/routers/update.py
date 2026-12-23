"""控制台自动更新接口（管理员）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from pydantic import BaseModel

from .danger import reject_legacy_danger
from ..errors import (
    UPDATE_CHECK_FAILED, UPDATE_CONFLICT, UPDATE_NO_RELEASE, UPDATE_NO_SKIPPABLE, error,
)
from ..security import admin_user
from ..services import updater

router = APIRouter(prefix="/api/system/update", tags=["system"])


class ApplyBody(BaseModel):
    tag: str | None = None


class SkipBody(BaseModel):
    tag: str | None = None


class RollbackBody(BaseModel):
    backup: str | None = None


@router.get("/check")
async def check_update(force: bool = False, user: dict = Depends(admin_user)):
    try:
        info = await updater.check_for_update(force=force)
    except Exception as exc:
        raise error(502, f"检查更新失败：{exc}", UPDATE_CHECK_FAILED) from exc
    return info


@router.get("/status")
async def update_status(user: dict = Depends(admin_user)):
    return {"ok": True, **updater.get_status()}


@router.post("/cancel")
async def cancel_update(user: dict = Depends(admin_user)):
    ok, msg = updater.cancel_update()
    if not ok:
        raise error(409, msg, UPDATE_CONFLICT)
    return {"ok": True, "msg": msg}


@router.post("/skip")
async def skip_update(body: SkipBody | None = None, user: dict = Depends(admin_user)):
    info = updater._LATEST
    tag = (body.tag if body else "") or (info or {}).get("tag") or ""
    if not tag:
        raise error(400, "还没有检查到可跳过的版本，请先检查更新", UPDATE_NO_SKIPPABLE)
    return updater.skip_update(str(tag))


@router.delete("/skip")
async def unskip_update(user: dict = Depends(admin_user)):
    return updater.clear_skip()


@router.get("/backups")
async def list_update_backups(user: dict = Depends(admin_user)):
    return {"ok": True, "items": updater.list_backups()}


@router.post("/rollback")
async def rollback_update(request: Request, body: RollbackBody | None = None, user: dict = Depends(admin_user)):
    reject_legacy_danger("system.update.rollback")
    ok, msg, info = updater.start_rollback((body.backup if body else "") or "")
    if not ok:
        raise error(409, msg, UPDATE_CONFLICT)
    return {"ok": True, "msg": msg, **info}


@router.post("/apply")
async def apply_update(request: Request, body: ApplyBody | None = None, user: dict = Depends(admin_user)):
    reject_legacy_danger("system.update.apply")
    info = updater._LATEST
    if not info or (body and body.tag and body.tag != info.get("tag")):
        try:
            info = (await updater.check_for_update(force=False)).get("latest")
        except Exception as exc:
            raise error(502, f"检查更新失败：{exc}", UPDATE_CHECK_FAILED) from exc
    if not info:
        raise error(404, "没有可用的 Release", UPDATE_NO_RELEASE)
    result = await updater.check_for_update(force=False)
    if not result.get("has_update") and result.get("skipped"):
        # 用户点“仍要更新”时自动取消跳过，不用多跑一趟接口
        updater.clear_skip()
        result = await updater.check_for_update(force=False)
    if not result.get("has_update"):
        return {"ok": False, "msg": "当前已经是最新版本", "current": result.get("current")}
    if body and body.tag and body.tag != info.get("tag"):
        raise error(409, "目标版本和当前最新版本不一致，请重新检查更新", UPDATE_CONFLICT)
    ok, msg = updater.start_update(info["tag"])
    return {"ok": ok, "msg": msg, "target": info["tag"]}
