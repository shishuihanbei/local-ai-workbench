"""服务端语音转写接口（UI-04-09）。

- ``POST /api/transcribe``：multipart 上传音频，经既有鉴权 / CSRF / 权限边界后转写。
- ``POST /api/transcribe/{request_id}/cancel``：用户主动取消自己进行中的转写。

所有业务规则在 ``backend/services/transcribe.py``；路由只负责身份、CSRF、把
``TranscribeFailure`` 转成全站统一的 ``APIError`` 响应体（带 ``code`` / ``retryable`` / ``request_id``）。
"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse

from ..errors import CSRF_INVALID, error
from ..security import CSRF_COOKIE, check_csrf, current_user
from ..services import transcribe

router = APIRouter(prefix="/api", tags=["transcribe"])


def _csrf_ok(request: Request) -> bool:
    return check_csrf(request, request.cookies.get(CSRF_COOKIE), request.headers.get("x-csrf-token"))


@router.post("/transcribe")
async def transcribe_audio(
    request: Request,
    file: UploadFile | None = File(default=None),
    language: str | None = Form(default=None),
    conversation_id: str | None = Form(default=None),
    client_request_id: str | None = Form(default=None),
    user: dict = Depends(current_user),
):
    """把一段音频转写成文字。表单里除音频与语言/关联会话外的字段一律不信任。"""
    rid = uuid.uuid4().hex
    if not _csrf_ok(request):
        await transcribe.audit_denied(user, "transcribe", rid, "csrf_invalid", request)
        raise error(403, "CSRF 校验失败", CSRF_INVALID,
                    extra={"retryable": False, "request_id": rid},
                    headers={"X-Request-Id": rid})
    try:
        payload = await transcribe.handle_transcribe(
            request, user, file=file, language=language, conversation_id=conversation_id,
            client_request_id=client_request_id, request_id=rid)
    except transcribe.TranscribeFailure as failure:
        raise error(failure.status, failure.message, failure.code,
                    extra=failure.extra(rid), headers={"X-Request-Id": rid})
    return JSONResponse(payload, headers={"X-Request-Id": rid})


@router.post("/transcribe/{request_id}/cancel")
async def cancel_transcribe(request_id: str, request: Request, user: dict = Depends(current_user)):
    """取消自己进行中的转写；上游任务会被立即取消并释放连接。"""
    if not _csrf_ok(request):
        await transcribe.audit_denied(user, "transcribe.cancel", request_id, "csrf_invalid", request)
        raise error(403, "CSRF 校验失败", CSRF_INVALID, extra={"retryable": False})
    outcome = transcribe.gate().request_cancel(user.get("id") or 0, request_id)
    if outcome == "forbidden":
        await transcribe.audit_denied(user, "transcribe.cancel", request_id, "cancel_forbidden", request)
        raise error(403, "无权取消他人的转写请求", "forbidden", extra={"retryable": False})
    if outcome == "not_found":
        raise error(404, "转写请求不存在或已结束", "not_found", extra={"retryable": False})
    return {"cancelled": True, "request_id": request_id}