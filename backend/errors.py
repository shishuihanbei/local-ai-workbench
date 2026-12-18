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

# 服务端语音转写（POST /api/transcribe）
INVALID_AUDIO = "invalid_audio"
INVALID_LANGUAGE = "invalid_language"
UNSUPPORTED_FORMAT = "unsupported_format"
AUDIO_TOO_LARGE = "audio_too_large"
AUDIO_TOO_LONG = "audio_too_long"
DUPLICATE_SUBMISSION = "duplicate_submission"
PROVIDER_UNAVAILABLE = "provider_unavailable"
PROVIDER_REJECTED = "provider_rejected"
PROVIDER_INVALID_RESPONSE = "provider_invalid_response"
TRANSCRIPTION_TIMEOUT = "transcription_timeout"
TRANSCRIPTION_CANCELLED = "transcription_cancelled"

# 媒体生成（图片 / 视频 / 音频 / 文件统一层）
MEDIA_JOB_NOT_FOUND = "media_job_not_found"
MEDIA_JOB_NOT_RETRYABLE = "media_job_not_retryable"
MEDIA_ASSET_NOT_FOUND = "media_asset_not_found"
MEDIA_FILE_NOT_FOUND = "media_file_not_found"
MEDIA_KIND_UNSUPPORTED = "media_kind_unsupported"
VIDEO_CONFIG_INVALID = "video_config_invalid"
MEDIA_GENERATE_FAILED = "media_generate_failed"
MEDIA_CENTER_DISABLED = "media_center_disabled"
MEDIA_COMFY_FAILED = "media_comfy_failed"
MEDIA_MODEL_NOT_FIT = "media_model_not_fit"
MEDIA_MODEL_MISSING = "media_model_missing"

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

# 登录 / 注册
SYSTEM_NOT_INITIALIZED = "system_not_initialized"
ALREADY_INITIALIZED = "already_initialized"
AUTH_PROVIDER_UNSUPPORTED = "auth_provider_unsupported"
AUTH_PROVIDER_NOT_ENABLED = "auth_provider_not_enabled"
AUTH_PROVIDER_NOT_READY = "auth_provider_not_ready"
AUTH_PROVIDER_CONFIG_INCOMPLETE = "auth_provider_config_incomplete"
OTP_CHANNEL_INVALID = "otp_channel_invalid"
OTP_SEND_FAILED = "otp_send_failed"
OTP_CODE_INVALID = "otp_code_invalid"
OTP_TARGET_NOT_BOUND = "otp_target_not_bound"
OTP_TEST_TARGET_REQUIRED = "otp_test_target_required"
OTP_TEST_FAILED = "otp_test_failed"
IDENTITY_ALREADY_BOUND = "identity_already_bound"
USERNAME_TAKEN = "username_taken"
PASSWORD_UNACCEPTABLE = "password_unacceptable"
PASSWORD_INCORRECT = "password_incorrect"
CSRF_INVALID = "csrf_invalid"

# 用户与权限管理
USER_GROUP_NOT_FOUND = "user_group_not_found"
ADMIN_ROLE_NOT_FOUND = "admin_role_not_found"
DEPARTMENT_NOT_FOUND = "department_not_found"
DEPARTMENT_CYCLE = "department_cycle"
PERMISSION_INVALID = "permission_invalid"
USER_ROLE_INVALID = "user_role_invalid"
LAST_ADMIN_REQUIRED = "last_admin_required"
ADMIN_ROLE_FOR_USER_DENIED = "admin_role_for_user_denied"
SELF_OPERATION_DENIED = "self_operation_denied"
USER_GROUP_NAME_TAKEN = "user_group_name_taken"
ADMIN_ROLE_NAME_TAKEN = "admin_role_name_taken"
ADMIN_ROLE_NAME_REQUIRED = "admin_role_name_required"
ADMIN_ROLE_IN_USE = "admin_role_in_use"
PERMISSION_REQUIRED = "permission_required"
DEFAULT_ROLE_INVALID = "default_role_invalid"
ADMIN_ROLE_REQUIRED = "admin_role_required"
ADMIN_ROLE_GRANT_DENIED = "admin_role_grant_denied"
SYSTEM_ROLE_IMMUTABLE = "system_role_immutable"
SUPER_ADMIN_ROLE_ASSIGN_DENIED = "super_admin_role_assign_denied"
SUPER_ADMIN_ACCOUNT_PROTECTED = "super_admin_account_protected"
LAST_SUPER_ADMIN_REQUIRED = "last_super_admin_required"
WRITE_CONFLICT = "write_conflict"

# 通用状态码（与 DEFAULT_CODE_BY_STATUS 对齐，供路由显式引用）
UNAUTHORIZED = "unauthorized"
FORBIDDEN = "forbidden"

# 系统 / 设置 / 备份 / 部署平台
LOG_NOT_FOUND = "log_not_found"
CONFIG_INVALID = "config_invalid"
BACKUP_PACKAGE_FAILED = "backup_package_failed"
BACKUP_NOT_FOUND = "backup_not_found"
BACKUP_FILE_INVALID = "backup_file_invalid"
BACKUP_TOO_LARGE = "backup_too_large"
AUTOSTART_FAILED = "autostart_failed"
SHORTCUT_FAILED = "shortcut_failed"
PLATFORM_UNKNOWN = "platform_unknown"
WEBSEARCH_PARAM_INVALID = "websearch_param_invalid"
WEBSEARCH_DISABLED = "websearch_disabled"
WEBSEARCH_FAILED = "websearch_failed"

# 模型
MODEL_NOT_FOUND = "model_not_found"
MODEL_NOT_DOWNLOADED = "model_not_downloaded"
MODEL_DOWNLOAD_INCOMPLETE = "model_download_incomplete"
MODEL_NO_DOWNLOAD_SOURCE = "model_no_download_source"
ENGINE_NOT_READY = "engine_not_ready"
MODEL_DOWNLOAD_FAILED = "model_download_failed"
DISK_INSUFFICIENT = "disk_insufficient"
MODEL_CANCEL_NOT_SUPPORTED = "model_cancel_not_supported"
LOCAL_DEPLOY_DISABLED = "local_deploy_disabled"
MODEL_STANDALONE_ENGINE = "model_standalone_engine"
MODEL_START_FAILED = "model_start_failed"
MODEL_TYPE_UNSUPPORTED = "model_type_unsupported"
MODEL_FILE_TOO_LARGE = "model_file_too_large"
MODEL_DOWNLOAD_ACTIVE = "model_download_active"
MODEL_COPY_PRESENT = "model_copy_present"
MODEL_REMOVE_FAILED = "model_remove_failed"

# 管理面：审计 / 供应商 / 技能 / 敏感词 / 工具 / MCP / 图像
AUDIT_RECORD_NOT_FOUND = "audit_record_not_found"
TRACE_ID_REQUIRED = "trace_id_required"
TRACE_NOT_FOUND = "trace_not_found"
PROVIDER_NAME_TAKEN = "provider_name_taken"
PROVIDER_NOT_FOUND = "provider_not_found"
PROVIDER_NO_MODELS = "provider_no_models"
PROVIDER_CONFIG_INVALID = "provider_config_invalid"
SKILL_NAME_REQUIRED = "skill_name_required"
SKILL_BUILTIN_DUP = "skill_builtin_dup"
SKILL_ICON_INVALID = "skill_icon_invalid"
SKILL_NAME_TAKEN = "skill_name_taken"
SKILL_NOT_FOUND = "skill_not_found"
AGENT_SKILL_PATH_REQUIRED = "agent_skill_path_required"
AGENT_SKILL_IMPORT_FAILED = "agent_skill_import_failed"
AGENT_SKILL_INVALID = "agent_skill_invalid"
AGENT_SKILL_EXISTS = "agent_skill_exists"
AGENT_SKILL_NOT_FOUND = "agent_skill_not_found"
AGENT_SKILL_STATUS_INVALID = "agent_skill_status_invalid"
AGENT_TEMPLATE_PATH_REQUIRED = "agent_template_path_required"
AGENT_TEMPLATE_INVALID = "agent_template_invalid"
AGENT_TEMPLATE_EXISTS = "agent_template_exists"
AGENT_TEMPLATE_NOT_FOUND = "agent_template_not_found"
AGENT_TEMPLATE_CONFLICT = "agent_template_conflict"
MARKET_REGISTRY_INVALID = "market_registry_invalid"
MARKET_REGISTRY_NOT_FOUND = "market_registry_not_found"
MARKET_ITEM_NOT_FOUND = "market_item_not_found"
MARKET_INSTALL_FAILED = "market_install_failed"
MARKET_DOWNLOAD_FAILED = "market_download_failed"
MARKET_NOT_INSTALLED = "market_not_installed"
MEDIA_MANIFEST_INVALID = "media_manifest_invalid"
MEDIA_MANIFEST_NOT_FOUND = "media_manifest_not_found"
MEDIA_WORKFLOW_UNSAFE = "media_workflow_unsafe"
GPU_POLICY_INVALID = "gpu_policy_invalid"
CONTACT_EMAIL_INVALID = "contact_email_invalid"
BRANDING_LOGO_INVALID = "branding_logo_invalid"
SENSITIVE_WORD_REQUIRED = "sensitive_word_required"
SENSITIVE_WORD_TOO_LONG = "sensitive_word_too_long"
SENSITIVE_ACTION_INVALID = "sensitive_action_invalid"
SENSITIVE_WORD_DUP = "sensitive_word_dup"
SENSITIVE_WORD_NOT_FOUND = "sensitive_word_not_found"
PROMPT_REQUIRED = "prompt_required"
ASSISTANT_NOT_FOUND = "assistant_not_found"
TOOL_CONFIG_INVALID = "tool_config_invalid"
TOOL_NOT_FOUND = "tool_not_found"
MCP_CONFIG_INVALID = "mcp_config_invalid"
MCP_SERVER_NOT_FOUND = "mcp_server_not_found"
MCP_CONNECT_FAILED = "mcp_connect_failed"
IMAGE_CONFIG_INVALID = "image_config_invalid"

# 协作：智能体 / 小队 / 公告 / 工单 / 对话分享
FIELD_REQUIRED = "field_required"
FIELD_TOO_LONG = "field_too_long"
VISIBILITY_INVALID = "visibility_invalid"
NOTICE_LEVEL_INVALID = "notice_level_invalid"
TICKET_STATUS_INVALID = "ticket_status_invalid"
TICKET_PRIORITY_INVALID = "ticket_priority_invalid"
AGENT_NAME_TAKEN = "agent_name_taken"
AGENT_NOT_FOUND = "agent_not_found"
SQUAD_NAME_TAKEN = "squad_name_taken"
SQUAD_OWNER_NOT_FOUND = "squad_owner_not_found"
SQUAD_NOT_FOUND = "squad_not_found"
MEMBER_NOT_FOUND = "member_not_found"
MEMBER_ROLE_INVALID = "member_role_invalid"
SQUAD_OWNER_PROTECTED = "squad_owner_protected"
NOTICE_NOT_FOUND = "notice_not_found"
TICKET_NOT_FOUND = "ticket_not_found"
TICKET_ASSIGNEE_NOT_FOUND = "ticket_assignee_not_found"
SHARE_NOT_FOUND = "share_not_found"
SQUAD_FORBIDDEN = "squad_forbidden"
SHARE_NOT_OWNED = "share_not_owned"
DIALOG_NOT_SHARED = "dialog_not_shared"
SHARE_INVALID = "share_invalid"
SHARE_NOT_ACCESSIBLE = "share_not_accessible"

# 工作台 / 自动化 / 快捷按钮
TASK_RULE_INVALID = "task_rule_invalid"
TASK_TIME_INVALID = "task_time_invalid"
SHORTCUT_INVALID = "shortcut_invalid"
SKILL_UNAVAILABLE = "skill_unavailable"
PLUGIN_UNSUPPORTED = "plugin_unsupported"
WORKBENCH_NOT_FOUND = "workbench_not_found"
WORKBENCH_SHARE_NOT_FOUND = "workbench_share_not_found"
WORKBENCH_SHARE_EXPIRED = "workbench_share_expired"
SCHEDULED_TASK_NOT_FOUND = "scheduled_task_not_found"
TASK_TIME_PASSED = "task_time_passed"
TASK_CONFLICT = "task_conflict"

# 提示词资产
PROMPT_NOT_FOUND = "prompt_not_found"
PROMPT_ASSET_INVALID = "prompt_asset_invalid"
AGENT_PROMPT_READONLY = "agent_prompt_readonly"
PROMPT_NO_DEFAULT = "prompt_no_default"
PROMPT_VERSION_UNSUPPORTED = "prompt_version_unsupported"
PROMPT_VERSION_NOT_FOUND = "prompt_version_not_found"

# 内网穿透
TUNNEL_CONFIG_INVALID = "tunnel_config_invalid"
TUNNEL_UNKNOWN_PROVIDER = "tunnel_unknown_provider"
TUNNEL_MODE_INVALID = "tunnel_mode_invalid"
TUNNEL_TARGET_INVALID = "tunnel_target_invalid"
TUNNEL_START_FAILED = "tunnel_start_failed"

# 附件解析 / 附件
UPLOAD_TASK_NOT_FOUND = "upload_task_not_found"
UPLOAD_PENDING_EMPTY = "upload_pending_empty"
UPLOAD_CONFLICT = "upload_conflict"
UPLOAD_PARSE_FAILED = "upload_parse_failed"
ATTACHMENT_NOT_FOUND = "attachment_not_found"
ATTACHMENT_SOURCE_MISSING = "attachment_source_missing"

# 更新
UPDATE_CHECK_FAILED = "update_check_failed"
UPDATE_NO_SKIPPABLE = "update_no_skippable"
UPDATE_CONFLICT = "update_conflict"
UPDATE_NO_RELEASE = "update_no_release"

# 数据库 / 迁移
DB_MIGRATION_INVALID = "db_migration_invalid"
DB_EXPORT_ONLY = "db_export_only"
DB_MIGRATION_RUNNING = "db_migration_running"
DB_MIGRATION_PRECHECK_FAILED = "db_migration_precheck_failed"
DB_MIGRATION_TASK_NOT_FOUND = "db_migration_task_not_found"

# 前台图标 / 算力池 / 引擎 / 密钥 / 插件 / 初始化 / 语言 / Logo
FRONT_ICON_INVALID = "front_icon_invalid"
FRONT_ICON_NOT_FOUND = "front_icon_not_found"
CLUSTER_NODE_INVALID = "cluster_node_invalid"
CLUSTER_NODE_NOT_FOUND = "cluster_node_not_found"
CLUSTER_BAD_REQUEST = "cluster_bad_request"
ENGINE_UNKNOWN = "engine_unknown"
ENGINE_CONFIG_INVALID = "engine_config_invalid"
APIKEY_INVALID = "apikey_invalid"
APIKEY_NOT_FOUND = "apikey_not_found"
PLUGIN_NOT_FOUND = "plugin_not_found"
ONBOARDING_START_FAILED = "onboarding_start_failed"
LOGO_NOT_UPLOADED = "logo_not_uploaded"

# 危险操作确认闭环（T2 / UI-CONFIRM-DANGER）
DANGER_UNKNOWN_OPERATION = "danger_unknown_operation"
DANGER_PREVIEW_INVALID = "danger_preview_invalid"
DANGER_PREVIEW_EXPIRED = "danger_preview_expired"
DANGER_CONFIRMATION_REQUIRED = "danger_confirmation_required"
DANGER_CONFIRM_MISMATCH = "danger_confirm_mismatch"
DANGER_VERSION_CONFLICT = "danger_version_conflict"
DANGER_TARGET_MISSING = "danger_target_missing"
DANGER_TARGET_IN_USE = "danger_target_in_use"
DANGER_FORBIDDEN = "danger_forbidden"
DANGER_IDEMPOTENCY_CONFLICT = "danger_idempotency_conflict"
DANGER_IN_PROGRESS = "danger_in_progress"
DANGER_ALREADY_EXECUTED = "danger_already_executed"
DANGER_PREVIEW_STALE = "danger_preview_stale"
DANGER_AUDIT_FAILED = "danger_audit_failed"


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
    "invalid_audio": "音频文件无效或已损坏",
    "invalid_language": "语言参数不合法",
    "unsupported_format": "不支持的音频格式",
    "audio_too_large": "音频文件过大",
    "audio_too_long": "音频时长超出上限",
    "duplicate_submission": "相同音频正在转写中",
    "provider_unavailable": "转写服务暂不可用",
    "provider_rejected": "转写服务拒绝了该请求",
    "provider_invalid_response": "转写服务返回了无法识别的内容",
    "transcription_timeout": "转写超时",
    "transcription_cancelled": "转写已取消",
    "media_job_not_found": "生成任务不存在或已被清理",
    "media_job_not_retryable": "只有失败或已取消的任务可以重试",
    "media_asset_not_found": "素材不存在",
    "media_file_not_found": "媒体文件不存在或已被清理",
    "media_kind_unsupported": "不支持这种媒体类型",
    "video_config_invalid": "视频生成配置不合法",
    "media_generate_failed": "生成失败，请检查引擎配置或换个提示词再试",
    "media_center_disabled": "创作中心被关掉了：先打开总开关，系统才会下载模型、启动本地引擎",
    "media_comfy_failed": "本地出图引擎没启动起来：看引擎日志，或在创作中心里点「启动」重试",
    "media_model_not_fit": "这台机器跑不动这个模型：不下载，先换云端或换台机器",
    "media_model_missing": "模型文件还没下载完整，先等它下完",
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
    "system_not_initialized": "系统还没有管理员",
    "already_initialized": "系统已完成初始化",
    "auth_provider_unsupported": "不支持这个登录方式",
    "auth_provider_not_enabled": "该登录方式尚未启用",
    "auth_provider_not_ready": "该登录方式配置不完整",
    "auth_provider_config_incomplete": "登录配置不完整",
    "otp_channel_invalid": "验证码渠道只能是手机号或邮箱",
    "otp_send_failed": "验证码发送失败",
    "otp_code_invalid": "验证码不对或已失效",
    "otp_target_not_bound": "该手机号或邮箱还没有绑定账号",
    "otp_test_target_required": "还没填测试接收号码或邮箱",
    "otp_test_failed": "测试发送失败",
    "identity_already_bound": "该手机号或邮箱已绑定账号",
    "username_taken": "用户名已被占用",
    "password_unacceptable": "密码不符合要求",
    "password_incorrect": "密码不正确",
    "csrf_invalid": "CSRF 校验失败，请刷新页面重试",
    "user_group_not_found": "用户组不存在",
    "admin_role_not_found": "管理员角色不存在",
    "department_not_found": "部门不存在",
    "department_cycle": "部门层级不能成环",
    "permission_invalid": "权限项不存在",
    "user_role_invalid": "角色不合法",
    "last_admin_required": "至少要保留一个管理员",
    "admin_role_for_user_denied": "普通用户不能绑定管理员角色",
    "self_operation_denied": "不能对自己做这个操作",
    "user_group_name_taken": "同名用户组已存在",
    "admin_role_name_taken": "同名管理员角色已存在",
    "admin_role_name_required": "角色名称不能为空",
    "admin_role_in_use": "还有管理员绑定该角色",
    "permission_required": "至少要勾选一项权限",
    "default_role_invalid": "默认角色只能是 admin 或 user",
    "admin_role_required": "管理员必须绑定有效角色",
    "admin_role_grant_denied": "授予的角色权限不能超过你自己的权限",
    "system_role_immutable": "系统超级角色只能通过本机 CLI 维护",
    "super_admin_role_assign_denied": "只有系统超级管理员能分配系统超级角色",
    "super_admin_account_protected": "不能操作权限高于自己的管理员账号",
    "last_super_admin_required": "至少要保留一个启用的系统超级管理员",
    "write_conflict": "数据库繁忙，请稍后重试",
    "log_not_found": "未知日志文件",
    "config_invalid": "设置项不合法",
    "backup_package_failed": "备份包生成或打开失败",
    "backup_not_found": "备份或分享包不存在",
    "backup_file_invalid": "备份文件格式不合法",
    "backup_too_large": "备份文件超过大小上限",
    "autostart_failed": "开机自启设置失败",
    "shortcut_failed": "桌面图标操作失败",
    "platform_unknown": "部署平台不认识",
    "websearch_param_invalid": "联网检索参数不合法",
    "websearch_disabled": "联网检索总开关未打开",
    "websearch_failed": "联网检索失败",
    "model_not_found": "模型不存在",
    "model_not_downloaded": "模型尚未下载",
    "model_download_incomplete": "模型下载不完整",
    "model_no_download_source": "模型没有一键下载源",
    "engine_not_ready": "所需本地引擎未就绪",
    "model_download_failed": "模型下载失败",
    "disk_insufficient": "磁盘剩余空间不足",
    "model_cancel_not_supported": "该下载暂不支持中途取消",
    "local_deploy_disabled": "本地部署已关闭",
    "model_standalone_engine": "模型需要独立引擎，不能在此切换",
    "model_start_failed": "模型启动失败",
    "model_type_unsupported": "模型文件类型不支持",
    "model_file_too_large": "模型文件超过大小上限",
    "model_download_active": "模型正在下载或拉取",
    "model_copy_present": "本地副本仍在",
    "model_remove_failed": "删除模型副本失败",
    "audit_record_not_found": "调用记录不存在",
    "trace_id_required": "缺少 trace_id",
    "trace_not_found": "这条 trace 没有记录",
    "provider_name_taken": "同名供应商已存在",
    "provider_not_found": "供应商不存在",
    "provider_no_models": "供应商还没有模型",
    "provider_config_invalid": "供应商路由配置不是合法 JSON",
    "skill_name_required": "技能名称不能为空",
    "skill_builtin_dup": "技能名称与内置技能重复",
    "skill_icon_invalid": "图标不在可选范围内",
    "skill_name_taken": "同名技能已存在",
    "skill_not_found": "自定义技能不存在",
    "agent_skill_path_required": "请填写 Agent Skill 目录或压缩包路径",
    "agent_skill_import_failed": "Agent Skill 导入失败",
    "agent_skill_invalid": "Agent Skill 不合规",
    "agent_skill_exists": "同名 Agent Skill 已存在",
    "agent_skill_not_found": "Agent Skill 不存在",
    "agent_skill_status_invalid": "Agent Skill 当前状态不允许该操作",
    "agent_template_path_required": "请填写模板 JSON 路径或直接粘贴清单",
    "agent_template_invalid": "Agent 模板不合规",
    "agent_template_exists": "同名 Agent 模板已存在",
    "agent_template_not_found": "Agent 模板不存在",
    "agent_template_conflict": "模板与已有智能体重名",
    "market_registry_invalid": "扩展源配置不合规",
    "market_registry_not_found": "扩展源不存在",
    "market_item_not_found": "市场里没有这个扩展",
    "market_install_failed": "扩展安装失败",
    "market_download_failed": "扩展下载失败",
    "market_not_installed": "这个扩展还没装过",
    "media_manifest_invalid": "清单不合规",
    "media_manifest_not_found": "没有这个清单",
    "media_workflow_unsafe": "工作流里有不能直接放行的节点",
    "gpu_policy_invalid": "显卡调度策略不认识",
    "contact_email_invalid": "联系人邮箱格式不正确",
    "branding_logo_invalid": "品牌标识图片不合法",
    "sensitive_word_required": "敏感词不能为空",
    "sensitive_word_too_long": "单个敏感词超长",
    "sensitive_action_invalid": "敏感词动作不合法",
    "sensitive_word_dup": "敏感词已在词库里",
    "sensitive_word_not_found": "敏感词不存在",
    "prompt_required": "提示词不能留空",
    "assistant_not_found": "助手不存在",
    "tool_config_invalid": "工具配置不合法",
    "tool_not_found": "工具不存在",
    "mcp_config_invalid": "MCP 服务器配置不合法",
    "mcp_server_not_found": "MCP 服务器不存在",
    "mcp_connect_failed": "MCP 服务器连接失败",
    "image_config_invalid": "图像生成配置不合法",
    "field_required": "字段不能为空",
    "field_too_long": "字段超出长度限制",
    "visibility_invalid": "可见范围取值不合法",
    "notice_level_invalid": "公告级别取值不合法",
    "ticket_status_invalid": "工单状态取值不合法",
    "ticket_priority_invalid": "工单优先级取值不合法",
    "agent_name_taken": "智能体名称已存在",
    "agent_not_found": "智能体不存在",
    "squad_name_taken": "小队名称已存在",
    "squad_owner_not_found": "小队所有者不存在",
    "squad_not_found": "小队不存在或不在小组内",
    "member_not_found": "找不到这个成员",
    "member_role_invalid": "成员角色取值不合法",
    "squad_owner_protected": "不能移除小队所有者",
    "notice_not_found": "公告不存在",
    "ticket_not_found": "工单不存在",
    "ticket_assignee_not_found": "指派的管理员不存在",
    "share_not_found": "分享不存在",
    "squad_forbidden": "只有小队长可以操作",
    "share_not_owned": "只能操作自己的分享",
    "dialog_not_shared": "这段对话还没共享到小队",
    "share_invalid": "分享条件不满足",
    "share_not_accessible": "分享不存在、已失效或无权访问",
    "task_rule_invalid": "自动化规则校验不通过",
    "task_time_invalid": "任务时间不合法",
    "shortcut_invalid": "快捷按钮配置不合法",
    "skill_unavailable": "技能不存在或已停用",
    "plugin_unsupported": "包含不支持的插件",
    "workbench_not_found": "工作台不存在",
    "workbench_share_not_found": "工作台分享不存在或已撤销",
    "workbench_share_expired": "工作台分享已过期",
    "scheduled_task_not_found": "定时任务不存在",
    "task_time_passed": "任务时间已过",
    "task_conflict": "定时任务冲突",
    "prompt_not_found": "提示词不存在",
    "prompt_asset_invalid": "无效的提示词资产编号",
    "agent_prompt_readonly": "智能体提示词请在智能体页编辑",
    "prompt_no_default": "该资产没有可恢复的默认值",
    "prompt_version_unsupported": "该资产暂不支持版本恢复",
    "prompt_version_not_found": "提示词版本不存在",
    "tunnel_config_invalid": "穿透配置不合法",
    "tunnel_unknown_provider": "未知穿透方案",
    "tunnel_mode_invalid": "穿透模式不合法",
    "tunnel_target_invalid": "穿透目标不合法",
    "tunnel_start_failed": "穿透启动或下载失败",
    "upload_task_not_found": "解析任务不存在或服务已重启",
    "upload_pending_empty": "没有待解析的附件",
    "upload_conflict": "附件解析冲突",
    "upload_parse_failed": "附件解析失败",
    "attachment_not_found": "附件不存在",
    "attachment_source_missing": "原文件已丢失",
    "update_check_failed": "检查更新失败",
    "update_no_skippable": "还没有可跳过的版本",
    "update_conflict": "更新版本状态冲突",
    "update_no_release": "没有可用的 Release",
    "db_migration_invalid": "数据库迁移参数不合法",
    "db_export_only": "SQL 脚本仅用于导出，不支持外部反向导入",
    "db_migration_running": "已有迁移任务在运行",
    "db_migration_precheck_failed": "迁移检查未通过",
    "db_migration_task_not_found": "迁移任务不存在或服务已重启",
    "front_icon_invalid": "前台图标不合法",
    "front_icon_not_found": "前台图标不存在",
    "cluster_node_invalid": "算力池节点配置不合法",
    "cluster_node_not_found": "算力池节点不存在",
    "cluster_bad_request": "算力池请求参数不对",
    "engine_unknown": "未知的独立引擎",
    "engine_config_invalid": "引擎配置不合法",
    "apikey_invalid": "API 密钥配置不合法",
    "apikey_not_found": "密钥不存在或无权操作",
    "plugin_not_found": "插件不存在",
    "onboarding_start_failed": "部署向导启动失败",
    "logo_not_uploaded": "尚未上传 Logo",
    "danger_unknown_operation": "未注册的危险操作",
    "danger_preview_invalid": "危险操作预览无效或不存在",
    "danger_preview_expired": "危险操作预览已过期，请重新获取预览",
    "danger_confirmation_required": "危险操作必须通过预览与确认流程执行",
    "danger_confirm_mismatch": "确认短语或确认条件不匹配",
    "danger_version_conflict": "操作对象已被修改，请重新获取预览",
    "danger_target_missing": "操作对象不存在或已被删除",
    "danger_target_in_use": "操作对象仍被其他资源引用",
    "danger_forbidden": "没有执行该危险操作的权限",
    "danger_idempotency_conflict": "幂等标识与已有请求冲突",
    "danger_in_progress": "该危险操作正在执行中",
    "danger_already_executed": "该危险操作已执行完成",
    "danger_preview_stale": "操作上下文已变化，请重新获取预览",
    "danger_audit_failed": "审计记录写入失败，操作已中止",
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
    INVALID_AUDIO, INVALID_LANGUAGE, UNSUPPORTED_FORMAT, AUDIO_TOO_LARGE, AUDIO_TOO_LONG,
    DUPLICATE_SUBMISSION, PROVIDER_UNAVAILABLE, PROVIDER_REJECTED, PROVIDER_INVALID_RESPONSE,
    TRANSCRIPTION_TIMEOUT, TRANSCRIPTION_CANCELLED,
    MEDIA_JOB_NOT_FOUND, MEDIA_JOB_NOT_RETRYABLE, MEDIA_ASSET_NOT_FOUND,
    MEDIA_FILE_NOT_FOUND, MEDIA_KIND_UNSUPPORTED, VIDEO_CONFIG_INVALID, MEDIA_GENERATE_FAILED,
    MEDIA_CENTER_DISABLED, MEDIA_COMFY_FAILED, MEDIA_MODEL_NOT_FIT, MEDIA_MODEL_MISSING,
    KB_DOC_NOT_FOUND, KB_QUOTA_EXCEEDED, KB_EXTRACT_FAILED, KB_IMPORT_FAILED,
    KB_CONTENT_REQUIRED, KB_TITLE_REQUIRED, KB_BACKUP_INVALID,
    KB_SEGMENT_NOT_FOUND, EMBEDDING_UNAVAILABLE,
    LIBRARY_DOC_NOT_FOUND, LIBRARY_QUOTA_EXCEEDED, LIBRARY_CONTENT_REQUIRED,
    LIBRARY_BACKUP_INVALID, MEMORY_NOT_FOUND, MEMORY_CONTENT_REQUIRED, USER_NOT_FOUND,
    SYSTEM_NOT_INITIALIZED, ALREADY_INITIALIZED, AUTH_PROVIDER_UNSUPPORTED,
    AUTH_PROVIDER_NOT_ENABLED, AUTH_PROVIDER_NOT_READY, AUTH_PROVIDER_CONFIG_INCOMPLETE,
    OTP_CHANNEL_INVALID, OTP_SEND_FAILED, OTP_CODE_INVALID, OTP_TARGET_NOT_BOUND,
    OTP_TEST_TARGET_REQUIRED, OTP_TEST_FAILED, IDENTITY_ALREADY_BOUND,
    USERNAME_TAKEN, PASSWORD_UNACCEPTABLE, PASSWORD_INCORRECT, CSRF_INVALID,
    USER_GROUP_NOT_FOUND, ADMIN_ROLE_NOT_FOUND, DEPARTMENT_NOT_FOUND, DEPARTMENT_CYCLE,
    PERMISSION_INVALID, USER_ROLE_INVALID, LAST_ADMIN_REQUIRED,
    ADMIN_ROLE_FOR_USER_DENIED, SELF_OPERATION_DENIED, USER_GROUP_NAME_TAKEN,
    ADMIN_ROLE_NAME_TAKEN, ADMIN_ROLE_NAME_REQUIRED, ADMIN_ROLE_IN_USE, PERMISSION_REQUIRED, DEFAULT_ROLE_INVALID,
    ADMIN_ROLE_REQUIRED, ADMIN_ROLE_GRANT_DENIED, SYSTEM_ROLE_IMMUTABLE,
    SUPER_ADMIN_ROLE_ASSIGN_DENIED, SUPER_ADMIN_ACCOUNT_PROTECTED,
    LAST_SUPER_ADMIN_REQUIRED, WRITE_CONFLICT,
    LOG_NOT_FOUND, CONFIG_INVALID, BACKUP_PACKAGE_FAILED, BACKUP_NOT_FOUND,
    BACKUP_FILE_INVALID, BACKUP_TOO_LARGE, AUTOSTART_FAILED, SHORTCUT_FAILED,
    PLATFORM_UNKNOWN, WEBSEARCH_PARAM_INVALID, WEBSEARCH_DISABLED, WEBSEARCH_FAILED,
    MODEL_NOT_FOUND, MODEL_NOT_DOWNLOADED, MODEL_DOWNLOAD_INCOMPLETE,
    MODEL_NO_DOWNLOAD_SOURCE, ENGINE_NOT_READY, MODEL_DOWNLOAD_FAILED, DISK_INSUFFICIENT,
    MODEL_CANCEL_NOT_SUPPORTED, LOCAL_DEPLOY_DISABLED, MODEL_STANDALONE_ENGINE,
    MODEL_START_FAILED, MODEL_TYPE_UNSUPPORTED, MODEL_FILE_TOO_LARGE,
    MODEL_DOWNLOAD_ACTIVE, MODEL_COPY_PRESENT, MODEL_REMOVE_FAILED,
    AUDIT_RECORD_NOT_FOUND, TRACE_ID_REQUIRED, TRACE_NOT_FOUND, PROVIDER_NAME_TAKEN,
    PROVIDER_NOT_FOUND, PROVIDER_NO_MODELS, PROVIDER_CONFIG_INVALID, SKILL_NAME_REQUIRED, SKILL_BUILTIN_DUP,
    SKILL_ICON_INVALID, SKILL_NAME_TAKEN, SKILL_NOT_FOUND, CONTACT_EMAIL_INVALID,
    AGENT_SKILL_PATH_REQUIRED, AGENT_SKILL_IMPORT_FAILED, AGENT_SKILL_INVALID,
    AGENT_SKILL_EXISTS, AGENT_SKILL_NOT_FOUND, AGENT_SKILL_STATUS_INVALID,
    AGENT_TEMPLATE_PATH_REQUIRED, AGENT_TEMPLATE_INVALID, AGENT_TEMPLATE_EXISTS,
    AGENT_TEMPLATE_NOT_FOUND, AGENT_TEMPLATE_CONFLICT,
    MARKET_REGISTRY_INVALID, MARKET_REGISTRY_NOT_FOUND, MARKET_ITEM_NOT_FOUND,
    MARKET_INSTALL_FAILED, MARKET_DOWNLOAD_FAILED, MARKET_NOT_INSTALLED,
    MEDIA_MANIFEST_INVALID, MEDIA_MANIFEST_NOT_FOUND, MEDIA_WORKFLOW_UNSAFE,
    GPU_POLICY_INVALID,
    BRANDING_LOGO_INVALID, SENSITIVE_WORD_REQUIRED, SENSITIVE_WORD_TOO_LONG,
    SENSITIVE_ACTION_INVALID, SENSITIVE_WORD_DUP, SENSITIVE_WORD_NOT_FOUND, PROMPT_REQUIRED,
    ASSISTANT_NOT_FOUND, TOOL_CONFIG_INVALID, TOOL_NOT_FOUND, MCP_CONFIG_INVALID,
    MCP_SERVER_NOT_FOUND, MCP_CONNECT_FAILED, IMAGE_CONFIG_INVALID,
    FIELD_REQUIRED, FIELD_TOO_LONG, VISIBILITY_INVALID, NOTICE_LEVEL_INVALID,
    TICKET_STATUS_INVALID, TICKET_PRIORITY_INVALID, AGENT_NAME_TAKEN, AGENT_NOT_FOUND,
    SQUAD_NAME_TAKEN, SQUAD_OWNER_NOT_FOUND, SQUAD_NOT_FOUND, MEMBER_NOT_FOUND,
    MEMBER_ROLE_INVALID, SQUAD_OWNER_PROTECTED, NOTICE_NOT_FOUND, TICKET_NOT_FOUND,
    TICKET_ASSIGNEE_NOT_FOUND, SHARE_NOT_FOUND, SQUAD_FORBIDDEN, SHARE_NOT_OWNED,
    DIALOG_NOT_SHARED, SHARE_INVALID, SHARE_NOT_ACCESSIBLE,
    TASK_RULE_INVALID,
    TASK_TIME_INVALID,
    SHORTCUT_INVALID,
    SKILL_UNAVAILABLE,
    PLUGIN_UNSUPPORTED,
    WORKBENCH_NOT_FOUND,
    WORKBENCH_SHARE_NOT_FOUND,
    WORKBENCH_SHARE_EXPIRED,
    SCHEDULED_TASK_NOT_FOUND,
    TASK_TIME_PASSED,
    TASK_CONFLICT,
    PROMPT_NOT_FOUND,
    PROMPT_ASSET_INVALID,
    AGENT_PROMPT_READONLY,
    PROMPT_NO_DEFAULT,
    PROMPT_VERSION_UNSUPPORTED,
    PROMPT_VERSION_NOT_FOUND,
    TUNNEL_CONFIG_INVALID,
    TUNNEL_UNKNOWN_PROVIDER,
    TUNNEL_MODE_INVALID,
    TUNNEL_TARGET_INVALID,
    TUNNEL_START_FAILED,
    UPLOAD_TASK_NOT_FOUND,
    UPLOAD_PENDING_EMPTY,
    UPLOAD_CONFLICT,
    UPLOAD_PARSE_FAILED,
    ATTACHMENT_NOT_FOUND,
    ATTACHMENT_SOURCE_MISSING,
    UPDATE_CHECK_FAILED,
    UPDATE_NO_SKIPPABLE,
    UPDATE_CONFLICT,
    UPDATE_NO_RELEASE,
    DB_MIGRATION_INVALID,
    DB_EXPORT_ONLY,
    DB_MIGRATION_RUNNING,
    DB_MIGRATION_PRECHECK_FAILED,
    DB_MIGRATION_TASK_NOT_FOUND,
    FRONT_ICON_INVALID,
    FRONT_ICON_NOT_FOUND,
    CLUSTER_NODE_INVALID,
    CLUSTER_NODE_NOT_FOUND,
    CLUSTER_BAD_REQUEST,
    ENGINE_UNKNOWN,
    ENGINE_CONFIG_INVALID,
    APIKEY_INVALID,
    APIKEY_NOT_FOUND,
    PLUGIN_NOT_FOUND,
    ONBOARDING_START_FAILED,
    LOGO_NOT_UPLOADED,
    DANGER_UNKNOWN_OPERATION,
    DANGER_PREVIEW_INVALID,
    DANGER_PREVIEW_EXPIRED,
    DANGER_CONFIRMATION_REQUIRED,
    DANGER_CONFIRM_MISMATCH,
    DANGER_VERSION_CONFLICT,
    DANGER_TARGET_MISSING,
    DANGER_FORBIDDEN,
    DANGER_IDEMPOTENCY_CONFLICT,
    DANGER_IN_PROGRESS,
    DANGER_ALREADY_EXECUTED,
    DANGER_PREVIEW_STALE,
    DANGER_AUDIT_FAILED,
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
