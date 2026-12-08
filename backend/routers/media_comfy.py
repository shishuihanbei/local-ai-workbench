"""ComfyUI 引擎的按需启停接口（P14 第 4 条）。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ..db import audit
from ..errors import MEDIA_CENTER_DISABLED, MEDIA_COMFY_FAILED, error
from ..security import admin_user
from ..services import comfy_lifecycle

router = APIRouter(prefix="/api/media/comfy", tags=["media-comfy"])


class AutoStopBody(BaseModel):
    minutes: int = Field(default=comfy_lifecycle.AUTO_STOP_DEFAULT, ge=0, le=1440)


class PythonBody(BaseModel):
    path: str = Field(default="", max_length=260)


@router.get("")
async def get_comfy(user: dict = Depends(admin_user)) -> dict[str, Any]:
    # 每次读状态顺手做一次空闲收工判定：控制台会轮询这个接口，等于一个低成本的看守
    await comfy_lifecycle.maybe_auto_stop()
    return await comfy_lifecycle.status()


@router.post("/start")
async def start_comfy(user: dict = Depends(admin_user)) -> dict[str, Any]:
    try:
        data = await comfy_lifecycle.start(reason=f"user:{user.get('username') or ''}")
    except comfy_lifecycle.LifecycleError as exc:
        status = 400 if "创作中心关着" in str(exc) else 409
        raise error(status, str(exc),
                    MEDIA_CENTER_DISABLED if status == 400 else MEDIA_COMFY_FAILED) from exc
    await audit(user, "media.comfy", "启动 ComfyUI")
    return data


@router.post("/stop")
async def stop_comfy(user: dict = Depends(admin_user)) -> dict[str, Any]:
    data = await comfy_lifecycle.stop()
    await audit(user, "media.comfy", "停止 ComfyUI")
    return data


@router.put("/auto-stop")
async def set_auto_stop(body: AutoStopBody, user: dict = Depends(admin_user)) -> dict[str, Any]:
    await comfy_lifecycle.set_auto_stop_minutes(body.minutes)
    return await comfy_lifecycle.status()


@router.put("/python")
async def set_python(body: PythonBody, user: dict = Depends(admin_user)) -> dict[str, Any]:
    try:
        python = await comfy_lifecycle.set_python(body.path)
    except comfy_lifecycle.LifecycleError as exc:
        raise error(400, str(exc), MEDIA_CENTER_DISABLED) from exc
    await audit(user, "media.comfy", f"引擎解释器设为 {python}")
    data = await comfy_lifecycle.status()
    data["python"] = python
    return data
