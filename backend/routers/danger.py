"""危险操作预览 / 确认执行 / 结果查询 / 取消接口（T2 / UI-CONFIRM-DANGER）。"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from ..errors import APIError, DANGER_CONFIRMATION_REQUIRED
from ..security import current_user
from ..services import danger

router = APIRouter(prefix="/api/danger", tags=["danger"])


class PreviewBody(BaseModel):
    operation: str = Field(default="", max_length=80)
    target_id: str = Field(default="", max_length=500)
    payload: dict | None = None


class ExecuteBody(BaseModel):
    preview_id: str = Field(default="", max_length=120)
    idempotency_key: str = Field(default="", max_length=128)
    confirm_text: str = Field(default="", max_length=200)


class CancelBody(BaseModel):
    preview_id: str = Field(default="", max_length=120)


def _request_meta(request: Request) -> tuple[str, str]:
    rid = (request.headers.get("x-request-id") or uuid.uuid4().hex)[:64]
    ip = request.client.host if request.client else ""
    return rid, ip


@router.post("/preview")
async def preview(body: PreviewBody, request: Request,
                  user: dict = Depends(current_user)):
    rid, ip = _request_meta(request)
    data = await danger.create_preview(
        user, body.operation, body.target_id, body.payload or {},
        request_id=rid, ip=ip)
    data["request_id"] = rid
    return data


@router.post("/execute")
async def execute(body: ExecuteBody, request: Request,
                  user: dict = Depends(current_user)):
    rid, ip = _request_meta(request)
    data = await danger.execute_preview(
        user, body.preview_id, body.idempotency_key, body.confirm_text,
        request_id=rid, ip=ip)
    data["request_id"] = rid
    return data


@router.post("/cancel")
async def cancel(body: CancelBody, request: Request,
                 user: dict = Depends(current_user)):
    rid, ip = _request_meta(request)
    data = await danger.cancel_preview(user, body.preview_id, request_id=rid, ip=ip)
    data["request_id"] = rid
    return data


@router.get("/result/{preview_id}")
async def result(preview_id: str, user: dict = Depends(current_user)):
    return await danger.get_result(user, preview_id)


def reject_legacy_danger(operation: str) -> None:
    """已迁移的高危接口彻底关闭直调入口（Cookie 与 Bearer 都必须走 ConfirmDanger）。"""
    raise APIError(
        409,
        "该危险操作必须通过确认流程执行",
        DANGER_CONFIRMATION_REQUIRED,
        extra={"operation": operation},
    )


def require_confirmed_session(request: Request, operation: str) -> None:
    """浏览器 Cookie 会话调用旧的危险接口时必须走确认流程。

    Bearer API 客户端（自动化脚本/测试）保留既有直调能力，但仍经过原有的
    权限与业务校验；浏览器会话不能绕过 ConfirmDanger 直接写库。
    """
    auth = (request.headers.get("authorization") or "").strip().lower()
    if not auth.startswith("bearer "):
        raise APIError(
            409,
            "该危险操作必须通过确认流程执行",
            DANGER_CONFIRMATION_REQUIRED,
            extra={"operation": operation},
        )