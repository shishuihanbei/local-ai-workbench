"""显卡调度策略的读写接口：聊天优先 / 创作优先 / 自动。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ..db import audit
from ..errors import GPU_POLICY_INVALID, error
from ..security import admin_user
from ..services import gpu_policy

router = APIRouter(prefix="/api/admin/gpu", tags=["gpu"])


class PolicyBody(BaseModel):
    mode: str = Field(..., max_length=12)


@router.get("/policy")
async def get_policy(user: dict = Depends(admin_user)) -> dict[str, Any]:
    data = await gpu_policy.status()
    data["free"] = gpu_policy.free_vram_mb()
    return data


@router.put("/policy")
async def put_policy(body: PolicyBody, user: dict = Depends(admin_user)) -> dict[str, Any]:
    try:
        mode = await gpu_policy.set_mode(body.mode)
    except ValueError as exc:
        raise error(400, str(exc), GPU_POLICY_INVALID) from exc
    await audit(user, "gpu.policy", mode)
    data = await gpu_policy.status()
    data["free"] = gpu_policy.free_vram_mb()
    return data
