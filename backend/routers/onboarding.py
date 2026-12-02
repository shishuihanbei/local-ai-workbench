"""首次部署向导：控制台弹窗用的读接口、进度与一键部署入口。"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ..errors import (
    ONBOARDING_START_FAILED, error,
)
from ..db import audit
from ..security import admin_user, current_user
from ..services import onboarding

router = APIRouter(prefix="/api/onboarding", tags=["onboarding"])


class DeployBody(BaseModel):
    platform: str = "ollama"
    tag: str = ""


@router.get("")
async def overview(user: dict = Depends(current_user)):
    """硬件体检 + 平台 / 模型推荐 + 当前部署进度。

    普通用户也能看硬件和推荐（只读），但看不到“要不要弹窗”之外的部署按钮。
    """
    data = onboarding.overview(user)
    data["can_deploy"] = user.get("role") == "admin"
    return data


@router.post("/deploy")
async def start_deploy(body: DeployBody, user: dict = Depends(admin_user)):
    """一键部署：先把平台装好 / 拉起，再把选中的模型拉到本地。"""
    res = onboarding.deploy(body.platform, body.tag)
    if not res.get("ok"):
        raise error(400, res.get("msg") or "部署没启动", ONBOARDING_START_FAILED)
    await audit(user, "onboarding.deploy", body.platform, detail=body.tag)
    return res


@router.get("/progress")
async def progress(user: dict = Depends(current_user)):
    return onboarding.job_snapshot()


@router.post("/done")
async def done(user: dict = Depends(current_user)):
    """用户关掉弹窗（装完或选择稍后）：这个账号以后不再自动弹。"""
    onboarding.mark_done(user)
    return {"ok": True}


@router.post("/reset")
async def reset(user: dict = Depends(admin_user)):
    """控制台用：清掉“已看过”的记录，下次登录重新弹一次。"""
    onboarding.reset()
    await audit(user, "onboarding.reset", detail="clear done users")
    return {"ok": True, "msg": "已重置，下次登录会重新弹出部署向导"}
