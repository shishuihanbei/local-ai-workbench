"""创作中心：总开关、状态、视频兼容矩阵、生成前资源预检。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ..db import audit
from ..errors import MEDIA_CENTER_DISABLED, error
from ..security import admin_user, current_user
from ..services import comfy_lifecycle, media_center

router = APIRouter(prefix="/api/media", tags=["media"])


class CenterBody(BaseModel):
    enabled: bool


class PrecheckBody(BaseModel):
    kind: str = Field(default="image", max_length=12)
    width: int = Field(default=1024, ge=64, le=4096)
    height: int = Field(default=1024, ge=64, le=4096)
    steps: int = Field(default=20, ge=1, le=200)
    seconds: int = Field(default=0, ge=0, le=60)
    model: str = Field(default="", max_length=60)
    provider: str = Field(default="", max_length=20)


@router.get("/center")
async def get_center(user: dict = Depends(admin_user)) -> dict[str, Any]:
    data = await media_center.status()
    data["matrix"] = media_center.matrix()
    return data


@router.put("/center")
async def put_center(body: CenterBody, user: dict = Depends(admin_user)) -> dict[str, Any]:
    try:
        await media_center.set_enabled(body.enabled)
    except Exception as exc:
        raise error(400, f"创作中心开关没存上：{str(exc)[:80]}", MEDIA_CENTER_DISABLED) from exc
    await audit(user, "media.center", "开" if body.enabled else "关")
    if not body.enabled:
        # 关掉创作中心，就顺手停掉我们自己拉起来的 ComfyUI：关着不占资源才叫真关
        await comfy_lifecycle.on_center_disabled()
    data = await media_center.status()
    data["matrix"] = media_center.matrix()
    return data


@router.get("/compat/matrix")
async def compat_matrix(user: dict = Depends(current_user)) -> dict[str, Any]:
    """视频兼容矩阵：每项带本机判定，云端项不占显存。"""
    snap = await media_center.status(probe=False)
    return {"hardware": snap["hardware"], "items": media_center.matrix()}


@router.post("/precheck")
async def precheck(body: PrecheckBody, user: dict = Depends(current_user)) -> dict[str, Any]:
    try:
        result = media_center.precheck(body.kind, width=body.width, height=body.height,
                                       steps=body.steps, seconds=body.seconds,
                                       model=body.model, provider=body.provider)
    except ValueError as exc:
        raise error(400, str(exc), MEDIA_CENTER_DISABLED) from exc
    result["enabled"] = await media_center.enabled()
    if not result["enabled"] and result["kind"] == "image":
        result.setdefault("suggestions", []).append("创作中心还没开：先在上面打开，才会去下载模型")
    return result
