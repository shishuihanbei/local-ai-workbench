"""硬件遥测接口：当前快照、时间序列、能力矩阵、前台可见信号。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel

from ..security import admin_user
from ..services import telemetry

router = APIRouter(prefix="/api/admin/telemetry", tags=["telemetry"])

DEFAULT_KEYS = (
    "cpu.usage", "cpu.temp", "cpu.freq",
    "mem.used", "mem.percent",
    "io.disk_read", "io.disk_write", "io.net_rx", "io.net_tx",
)


class ActivityBody(BaseModel):
    visible: bool = True


@router.get("/now")
async def now(user: dict = Depends(admin_user)):
    telemetry.mark_visible()
    return telemetry.snapshot()


@router.get("/caps")
async def caps(user: dict = Depends(admin_user)):
    return telemetry.capabilities()


@router.get("/series")
async def series(
    range: str = Query("5m"),
    keys: str = Query(""),
    user: dict = Depends(admin_user),
):
    wanted = [k.strip() for k in keys.split(",") if k.strip()] or list(DEFAULT_KEYS)
    return telemetry.series(range, wanted)


@router.post("/activity")
async def activity(body: ActivityBody, user: dict = Depends(admin_user)):
    if body.visible:
        telemetry.mark_visible(20)
    return {"ok": True, "interval": telemetry._interval()}


@router.get("/self")
async def self_usage(user: dict = Depends(admin_user)):
    """控制服务自身的 CPU / 内存，给性能预算页对账用。"""
    return telemetry.self_usage()
