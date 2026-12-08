"""精选创作工作流接口：查状态、一键准备（下载模型）、挂到生图面板。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from ..errors import (MEDIA_CENTER_DISABLED, MEDIA_MODEL_MISSING, MEDIA_MODEL_NOT_FIT,
                      MEDIA_WORKFLOW_UNSAFE, error)
from ..security import admin_user
from ..services import media_curated

router = APIRouter(prefix="/api/media/curated", tags=["media-curated"])

_CODES = {"MEDIA_CENTER_DISABLED": MEDIA_CENTER_DISABLED,
          "MEDIA_MODEL_NOT_FIT": MEDIA_MODEL_NOT_FIT,
          "MEDIA_MODEL_MISSING": MEDIA_MODEL_MISSING,
          "MEDIA_WORKFLOW_UNSAFE": MEDIA_WORKFLOW_UNSAFE}


def _fail(exc: media_curated.CuratedError) -> Exception:
    code = _CODES.get(exc.code, MEDIA_CENTER_DISABLED)
    status = 400 if exc.code == "MEDIA_CENTER_DISABLED" else 409
    return error(status, str(exc), code)


@router.get("")
async def get_curated(user: dict = Depends(admin_user)) -> dict[str, Any]:
    return media_curated.state()


@router.post("/prepare")
async def prepare_curated(user: dict = Depends(admin_user)) -> dict[str, Any]:
    try:
        return await media_curated.prepare(user)
    except media_curated.CuratedError as exc:
        raise _fail(exc) from exc


@router.post("/apply")
async def apply_curated(user: dict = Depends(admin_user)) -> dict[str, Any]:
    try:
        return await media_curated.apply(user)
    except media_curated.CuratedError as exc:
        raise _fail(exc) from exc
