"""统一错误码。

目标：前端能按 `code` 分支处理，而不是靠比对中文文案。

约定：
- HTTP 响应体至少包含 `code`；同时保留 `detail` 作为人类可读中文消息（前端直接显示）。
- 已有的结构化错误（如模型切换占用）保持原样 body，不再多包一层，由全局处理器补齐 `code`。
- 没有显式指定 `code` 的 `HTTPException` 也能拿到稳定码，靠的是状态码默认映射；
  新增或修改接口时优先写业务码，别再靠默认码兜底。

新增错误时优先：

    raise APIError(429, "每分钟最多 20 条", "rate_limited", retry_after=60)

`extra` 里的键会平铺进响应体（`retry_after` 等），供前端做倒计时。
"""
from __future__ import annotations

from typing import Any

from fastapi import HTTPException

# 对外 API 版本前缀：脚本里写死 /api/v1 更稳，内部路由仍挂在 /api 下。
API_VERSION = "v1"

# 状态码 -> 默认错误码。改动这里等于改所有未显式指定 code 的接口契约。
DEFAULT_CODE_BY_STATUS: dict[int, str] = {
    400: "bad_request",
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "payload_too_large",
    415: "unsupported_media_type",
    422: "validation_error",
    429: "rate_limited",
    500: "internal_error",
    501: "not_implemented",
    502: "upstream_error",
    503: "service_unavailable",
}

# 业务里需要前端特殊处理的码，集中列出来避免拼写漂移。
INVALID_CREDENTIALS = "invalid_credentials"
ACCOUNT_LOCKED = "account_locked"
ACCOUNT_DISABLED = "account_disabled"
REGISTER_CLOSED = "register_closed"
RATE_LIMITED = "rate_limited"
QUOTA_EXCEEDED = "quota_exceeded"
MODEL_BUSY = "model_busy"
MODEL_NOT_ALLOWED = "model_not_allowed"
INVALID_API_KEY = "invalid_api_key"
CONFIRM_REQUIRED = "confirm_required"
NOT_LOCAL = "not_local"
PROVIDER_DISABLED = "provider_disabled"

# 文件与附件
FILE_TOO_LARGE = "file_too_large"
FILE_TYPE_UNSUPPORTED = "file_type_unsupported"
FILE_EMPTY = "file_empty"
FILE_INVALID = "file_invalid"
FILE_PROCESS_FAILED = "file_process_failed"
FILE_NOT_FOUND = "file_not_found"
FILE_CLEANED = "file_cleaned"
FILE_EXPIRED = "file_expired"
IMAGE_NOT_FOUND = "image_not_found"

# 对话
CONVERSATION_NOT_FOUND = "conversation_not_found"
MESSAGE_NOT_FOUND = "message_not_found"
MESSAGE_ROLE_INVALID = "message_role_invalid"
FEEDBACK_TARGET_INVALID = "feedback_target_invalid"
TTS_FAILED = "tts_failed"
AUDIO_NOT_FOUND = "audio_not_found"

# 知识库
KB_DOC_NOT_FOUND = "kb_doc_not_found"
KB_QUOTA_EXCEEDED = "kb_quota_exceeded"
KB_EXTRACT_FAILED = "kb_extract_failed"
KB_IMPORT_FAILED = "kb_import_failed"
KB_CONTENT_REQUIRED = "kb_content_required"
KB_TITLE_REQUIRED = "kb_title_required"
KB_BACKUP_INVALID = "kb_backup_invalid"
KB_SEGMENT_NOT_FOUND = "kb_segment_not_found"
EMBEDDING_UNAVAILABLE = "embedding_unavailable"

# 资料库
LIBRARY_DOC_NOT_FOUND = "library_doc_not_found"
LIBRARY_QUOTA_EXCEEDED = "library_quota_exceeded"
LIBRARY_CONTENT_REQUIRED = "library_content_required"
LIBRARY_BACKUP_INVALID = "library_backup_invalid"

# 记忆
MEMORY_NOT_FOUND = "memory_not_found"
MEMORY_CONTENT_REQUIRED = "memory_content_required"
USER_NOT_FOUND = "user_not_found"


class APIError(HTTPException):
    """带错误码的 HTTPException。

    - `message` 仍走 `detail`，保证旧前端照常显示中文。
    - `code` 供前端分支与日志统计。
    - `extra` 平铺进响应体，供前端结构化处理（如 `retry_after`、`items`）。
    """

    def __init__(
        self,
        status_code: int,
        message: str,
        code: str | None = None,
        *,
        extra: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(status_code, message, headers=headers)
        self.code = code or DEFAULT_CODE_BY_STATUS.get(status_code, "error")
        self.extra = dict(extra or {})


def error(
    status_code: int,
    message: str,
    code: str | None = None,
    *,
    extra: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> APIError:
    """构造错误对象，便于 `raise error(...)` 写法。"""
    return APIError(status_code, message, code, extra=extra, headers=headers)


# 业务码的中文含义：给控制台/文档展示用，不参与判断。
CODE_LABELS: dict[str, str] = {
    "bad_request": "请求参数不对",
    "unauthorized": "未登录或令牌失效",
    "forbidden": "当前账号无权操作",
    "not_found": "目标不存在或已被删",
    "method_not_allowed": "接口不支持这个请求方法",
    "conflict": "和现有记录冲突",
    "payload_too_large": "上传内容过大",
    "unsupported_media_type": "不支持的文件类型",
    "validation_error": "字段校验没通过",
    "rate_limited": "请求太频繁，稍后再试",
    "internal_error": "服务内部错误",
    "not_implemented": "该功能还没实现",
    "upstream_error": "上游服务返回错误",
    "service_unavailable": "服务暂不可用",
    "invalid_credentials": "用户名或密码不对",
    "account_locked": "账号被临时锁定",
    "account_disabled": "账号已被停用",
    "register_closed": "自助注册已关闭",
    "quota_exceeded": "超出配额",
    "model_busy": "模型正忙，排队中",
    "model_not_allowed": "该模型未对本账号开放",
    "invalid_api_key": "API Key 无效",
    "confirm_required": "需要二次确认",
    "not_local": "该接口只在本机可用",
    "provider_disabled": "所用供应商或算力池已停用",
    "file_too_large": "文件超过大小上限",
    "file_type_unsupported": "不支持这种文件类型",
    "file_empty": "文件内容为空",
    "file_invalid": "文件不符合要求",
    "file_process_failed": "文件处理失败",
    "file_not_found": "文件不存在",
    "file_cleaned": "文件已被清理",
    "file_expired": "文件已过期或被自动清理",
    "image_not_found": "图片不存在",
    "conversation_not_found": "会话不存在",
    "message_not_found": "消息不存在",
    "message_role_invalid": "这条消息不支持该操作",
    "feedback_target_invalid": "只能对助手回答反馈",
    "tts_failed": "语音合成失败",
    "audio_not_found": "音频不存在",
    "kb_doc_not_found": "知识库文档不存在",
    "kb_quota_exceeded": "知识库文档数已到上限",
    "kb_extract_failed": "正文提取失败",
    "kb_import_failed": "知识库导入失败",
    "kb_content_required": "正文或标题不能为空",
    "kb_title_required": "标题不能为空",
    "kb_backup_invalid": "知识库备份文件不合法",
    "kb_segment_not_found": "原文段落不存在",
    "embedding_unavailable": "所选向量模型不可用",
    "library_doc_not_found": "资料不存在",
    "library_quota_exceeded": "个人资料库篇数已到上限",
    "library_content_required": "资料标题或正文为空",
    "library_backup_invalid": "资料库备份文件不合法",
    "memory_not_found": "记忆不存在",
    "memory_content_required": "记忆内容太短或为空",
    "user_not_found": "用户不存在",
    "error": "未分类错误",
}


BUSINESS_CODES = (
    INVALID_CREDENTIALS, ACCOUNT_LOCKED, ACCOUNT_DISABLED, REGISTER_CLOSED,
    RATE_LIMITED, QUOTA_EXCEEDED, MODEL_BUSY, MODEL_NOT_ALLOWED,
    INVALID_API_KEY, CONFIRM_REQUIRED, NOT_LOCAL, PROVIDER_DISABLED,
    FILE_TOO_LARGE, FILE_TYPE_UNSUPPORTED, FILE_EMPTY, FILE_INVALID,
    FILE_PROCESS_FAILED, FILE_NOT_FOUND, FILE_CLEANED, FILE_EXPIRED, IMAGE_NOT_FOUND,
    CONVERSATION_NOT_FOUND, MESSAGE_NOT_FOUND, MESSAGE_ROLE_INVALID,
    FEEDBACK_TARGET_INVALID, TTS_FAILED, AUDIO_NOT_FOUND,
    KB_DOC_NOT_FOUND, KB_QUOTA_EXCEEDED, KB_EXTRACT_FAILED, KB_IMPORT_FAILED,
    KB_CONTENT_REQUIRED, KB_TITLE_REQUIRED, KB_BACKUP_INVALID,
    KB_SEGMENT_NOT_FOUND, EMBEDDING_UNAVAILABLE,
    LIBRARY_DOC_NOT_FOUND, LIBRARY_QUOTA_EXCEEDED, LIBRARY_CONTENT_REQUIRED,
    LIBRARY_BACKUP_INVALID, MEMORY_NOT_FOUND, MEMORY_CONTENT_REQUIRED, USER_NOT_FOUND,
)


def catalog() -> list[dict[str, Any]]:
    """错误码清单：状态码默认码 + 业务码，按码去重后返回。

    前端和排障文档都从这里取，避免各处手抄码表导致拼写漂移。
    """
    items: dict[str, dict[str, Any]] = {}
    for status, code in DEFAULT_CODE_BY_STATUS.items():
        items[code] = {"code": code, "status": status, "label": CODE_LABELS.get(code, ""),
                       "default_for_status": True, "sources": ["status"]}
    for code in BUSINESS_CODES:
        row = items.setdefault(code, {"code": code, "status": 0,
                                      "label": CODE_LABELS.get(code, ""),
                                      "default_for_status": False, "sources": []})
        row["sources"].append("business")
    return sorted(items.values(), key=lambda x: (x["status"] or 999, x["code"]))


def error_body(exc: Exception, status_code: int) -> dict[str, Any]:
    """把异常转成响应体。全局处理器与测试共用，避免两套规则。"""
    detail = getattr(exc, "detail", None)
    code = getattr(exc, "code", None)
    extra = getattr(exc, "extra", None) or {}

    if isinstance(detail, dict):
        # 已经结构化的错误（如模型占用）保持 `detail` 原对象不变：老前端读
        # `data.detail.message` / `data.detail.code` 的写法继续有效，这里只在
        # 顶层补一个同样的 `code`，方便按码分支和统计。
        body: dict[str, Any] = {"detail": dict(detail)}
        body["code"] = code or detail.get("code") or DEFAULT_CODE_BY_STATUS.get(status_code, "error")
        for key, value in extra.items():
            body.setdefault(key, value)
        return body

    body: dict[str, Any] = {"detail": detail}
    body["code"] = code or DEFAULT_CODE_BY_STATUS.get(status_code, "error")
    for key, value in extra.items():
        body.setdefault(key, value)
    return body
