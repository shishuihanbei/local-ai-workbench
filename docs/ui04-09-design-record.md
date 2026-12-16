# UI-04-09 任务 A：服务端转写接口设计记录

仓库：`shishuihanbei/local-ai-workbench`（分支 `ui04-09/transcribe-real-device`）
调查结论（基于仓库实读）：

- 路由组织：`backend/routers/*.py` 每个模块一个 `APIRouter(prefix="/api/...")`，在 `backend/main.py` 统一 `app.include_router`。现有语音只有「合成」：`POST /api/chat/tts`（`backend/routers/chat.py`）与 `GET /api/tts/audio/{name}`、`GET /api/tts/voices`。**没有**任何转写/ASR 路由、没有统一语音服务入口，因此新增独立模块 `backend/routers/transcribe.py`（`prefix="/api"`，`POST /transcribe`）不冲突。
- 身份体系：`backend/security.py::current_user`（Bearer access token / session token；或 `wb_session` cookie），返回 `{id, username, role, admin_role_id, sid}`。`check_csrf(request, csrf_cookie, csrf_header)`：cookie `wb_csrf` 与请求头 `X-CSRF-Token` 一致即通过；Bearer 令牌本身通过。前端 `frontend/core.js` 的 `cookie("wb_csrf")` 在非 GET 时附带 `X-CSRF-Token`。
- 组织/会话："组织" 在本仓库是单工作区 + `user_groups`（部门树），`users.group_id` 记录归属；会话按 `conversations.user_id` 隔离。**不存在多租户 `org_id`**，跨用户访问即跨组织边界。会话归属检查沿用 `chat.py` 约定：`SELECT id FROM conversations WHERE id=? AND user_id=?`，不匹配返回 404 `conversation_not_found`（不泄露存在性）。
- 错误协议：`backend/errors.py`：`error(status, message, code, extra=..., headers=...)`，`APIError` 把 `extra` 平铺进响应体；`BUSINESS_CODES` + `CODE_LABELS` + `catalog()` 构成错误码目录（`/api/errors/codes`）。
- 限流/配额：`backend/services/admission.py::ChatAdmission` 是聊天流专用（信号量 + 滑动窗口 rpm），`backend/services/quota.py` 只按 `requests` 表的 token 统计。没有可复用的「每用户并发/每日音频时长」设施 → 在 `backend/services/transcribe.py` 内做最小安全实现，不引入 Redis/Celery。
- 配置：`backend/config.py::DEFAULTS` + `load_config()`（`config.json` 覆盖 + `WORKBENCH_<KEY>` 环境变量覆盖）+ `save_config()`（只落 DEFAULTS 里的键）。供应商密钥走既有加密存储 `backend/services/secrets_store.py`（`encrypt/decrypt`，主密钥来自 `WORKBENCH_SECRET` 或 `DATA_DIR/secret.key`）。
- 数据库与迁移：`backend/db.py`：`SCHEMA`（`CREATE TABLE IF NOT EXISTS`）+ `MIGRATIONS` 列表逐版本 `apply_migrations()`，增量列用 `_add_column()`；`audit(user, action, target, detail, status, ip, trace_id)` 写 `audit_logs`。
- 脱敏可复用：`backend/services/stream_diagnostics.py::redact(value, limit)` 抹掉 Authorization/Cookie/api_key/secret/password/Bearer/sk- 并压平换行截断；`stream_errors.is_retryable()` / `safe_error_detail()`。
- 前端语音现状：`frontend/composer-tools.js` 只用 Web Speech API（`SpeechRecognition || webkitSpeechRecognition`），无 `getUserMedia`、无 `MediaRecorder`、无上传；`#micBtn` 点击 `ctToggleVoice()`；`pagehide` / `visibilitychange:hidden` 调 `ctStopVoice()`。

## 12 个设计问题

1. **谁可以调用**：已登录用户；服务端配置 `transcribe_enabled=true`（默认 `false`）；`transcribe_admin_only=true` 时仅 `role == "admin"`；`users.disabled` 已由 `current_user/session_user` 拒绝。
2. **身份与权限体系**：复用 `current_user` 依赖 + `check_csrf`（cookie 会话必须带匹配的 `X-CSRF-Token`；Bearer 自动放行）；不接受客户端传入的任何 user_id / org_id / 审计身份字段，全部取 `current_user` 返回值。
3. **用户/会话/组织校验**：用户来自 token；`conversation_id` 可选，若传入必须属于当前用户（否则 404 `conversation_not_found`）；`user.group_id` 仅作为诊断字段 `group_id` 记录，不参与授权（单工作区无多租户）。
4. **音频大小与时长**：`transcribe_max_bytes`（默认 10 MiB）边读边限，超限立即中止并删除临时文件 → 413 `audio_too_large`；`transcribe_max_seconds`（默认 120s），WAV 用标准库 `wave` 精确读时长；其它容器在 `ffprobe` 可用时读取，不可用时仅靠字节上限 + 请求级超时兜底（报告中如实记录）。超限 → 413 `audio_too_long`。
5. **支持格式**：按魔数（不信扩展名/MIME）识别：WAV(`RIFF..WAVE`)、MP3(`ID3`/帧同步)、OGG(`OggS`)、FLAC(`fLaC`)、M4A/MP4(`ftyp`)、WebM(`1A45DFA3`)。未知魔数 → 415 `unsupported_format`；扩展名与魔数不符、MIME 与魔数不符、WAV 头损坏/无法解析 → 400 `invalid_audio`。
6. **频率与配额**：进程内滑动窗口 rpm（`transcribe_rpm` 默认 10/min/用户）→ 429 `rate_limited`（带 `retry_after`）；每用户并发（`transcribe_max_concurrent_user` 默认 1）与全局并发（`transcribe_max_concurrent_global` 默认 4）信号量 → 429 `rate_limited`；每日音频秒数配额（`transcribe_daily_seconds` 默认 600，0=不限）与每日请求数（`transcribe_daily_requests` 默认 200）按本地自然日统计在 `transcribe_usage` 表。**扣费语义**：仅成功（`result_code=ok`）时按实际音频秒数记 `charged_seconds`（非 WAV 且拿不到时长时按 `max(1.0, bytes/16000)` 保守估算）；失败/超时/取消/拒绝一律 `charged_seconds=0`，因此重试不重复扣减；所有进入供应商调用的请求都计 1 次「每日请求数」，防止靠失败无限免费重试。
7. **供应商超时**：`transcribe_connect_timeout`（5s）、`transcribe_read_timeout`（45s）、`transcribe_write_timeout`（15s）、`transcribe_pool_timeout`（5s）交给 `httpx.Timeout`；外层 `transcribe_request_timeout`（60s）用 `asyncio.timeout` 做请求级硬上限。
8. **用户取消 / 取消上游**：上游调用放在独立 `asyncio.Task` 内，`async with httpx.AsyncClient(...)` 包裹；取消即 `provider_task.cancel()` 并 `await gather(..., return_exceptions=True)`，`AsyncClient.__aexit__` 关闭连接（httpx 取消会中断 in-flight 请求并释放 socket）。监控循环 `asyncio.wait({provider_task, cancel_event_task}, timeout=min(0.1, remaining))`：`cancel_event`（`POST /api/transcribe/{request_id}/cancel`，仅同用户可取消）+ `request.is_disconnected()`（客户端 abort / 断连）。取消原因记 `user_cancelled` / `client_disconnected`，结果码 `transcription_cancelled`。
9. **上游异常分类**：连接失败/网络错误/上游 5xx → `provider_unavailable`(503, retryable)；上游 429 → `provider_unavailable`(503, retryable, 带 retry_after)；上游 401/403 → `provider_rejected`(502, 不可重试，提示「转写服务鉴权失败」)；上游 400/413/422 → `provider_rejected`(502, 不可重试)；读超时/请求超时 → `transcription_timeout`(504, retryable)；非 JSON / 字段缺失 / 类型错 / 空文本 / 超长 → `provider_invalid_response`(502, retryable)。绝不把上游原文、URL、异常消息返给客户端。
10. **审计**：`audit_logs` 写 `action="transcribe"` 记录终态：`transcribe.completed` / `transcribe.failed` / `transcribe.denied` / `transcribe.cancelled` / `transcribe.timeout` 等（`status` 字段同步）；`target = f"req:{request_id}"`，`detail` 为脱敏 JSON（request_id、provider、stage、result_code、retryable、audio_size、audio_duration、duration_ms、cancellation_reason）。诊断日志单独一行 `transcribe finished ...`（logger），与审计表分开。
11. **防敏感信息入日志**：只记录白名单字段；任何自由文本（异常详情、上游文本）必须过 `stream_diagnostics.redact`；不记录 Authorization/Cookie/请求头/原始音频/转写正文；上游 URL 只记录 scheme+host 或 provider 名（不记录带凭证的 query）。
12. **断连与进程异常**：客户端断开 → 取消上游 + 清理临时文件 + 审计 `client_disconnected` + 不扣费不写成功；进程异常/重启 → 临时文件位于 `DATA_DIR/tmp/transcribe`（`tempfile.mkstemp` 随机名、0600），启动时 `init_db()` 之后顺带清理超过 1 小时的残留文件；`transcribe_usage` 里停留在 `running` 的行在服务启动时改记为 `interrupted`（不扣费）。

## 接口协议

`POST /api/transcribe`（`multipart/form-data`；需登录；cookie 会话需 CSRF 头）

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `file` | 是 | 音频文件（≤10MiB；wav/mp3/ogg/flac/m4a/webm） |
| `language` | 否 | `auto` 或 BCP-47 简码（如 `zh`、`en`、`zh-CN`），默认配置值 |
| `conversation_id` | 否 | 归属当前用户的会话 id（仅做权限校验与审计关联） |
| `client_request_id` | 否 | `[A-Za-z0-9_.-]{1,64}`，用于识别进行中的重复提交 |

响应 200：

```json
{"text":"...","language":"zh","provider":"openai_compatible","model":"whisper-1",
 "request_id":"...","audio_bytes":12345,"audio_seconds":1.2,"elapsed_ms":850,
 "simulated": false}
```

错误响应沿用全站格式：`{"detail": "中文文案", "code": "<错误码>", "retryable": bool, "request_id": "...", …}`，`X-Request-Id` 响应头同值。

## 错误分类表

| code | HTTP | 可重试 | 消耗配额 | 审计 | 说明 |
| --- | --- | --- | --- | --- | --- |
| `unauthorized` | 401 | 否 | 否 | 否（未识别身份） | 未登录/令牌失效 |
| `csrf_invalid` | 403 | 否 | 否 | 是 | Cookie 会话缺/错 CSRF |
| `forbidden` | 403 | 否 | 否 | 是 | 开关关闭 / 仅管理员 / 非本人取消 |
| `invalid_audio` | 400 | 否 | 否 | 是 | 空文件、缺文件、损坏、扩展名/MIME 与内容不符 |
| `invalid_language` | 400 | 否 | 否 | 是 | 语言参数非法 |
| `unsupported_format` | 415 | 否 | 否 | 是 | 魔数不识别的格式 / 非音频 MIME |
| `audio_too_large` | 413 | 否 | 否 | 是 | 超过 `transcribe_max_bytes` |
| `audio_too_long` | 413 | 否 | 否 | 是 | 超过 `transcribe_max_seconds` |
| `duplicate_submission` | 409 | 否 | 否 | 是 | 同一用户相同 `client_request_id` 正在处理 |
| `rate_limited` | 429 | 是（`retry_after`） | 否 | 是 | rpm / 每用户并发 / 全局并发 |
| `quota_exceeded` | 429 | 否（次日重置） | 否 | 是 | 每日音频秒数或请求数耗尽 |
| `provider_unavailable` | 503 | 是 | 仅成功才计 | 是 | 未配置供应商 / 连接失败 / 上游 5xx / 上游 429 |
| `provider_rejected` | 502 | 否 | 否 | 是 | 上游 401/403/400/413/422 |
| `provider_invalid_response` | 502 | 是 | 否 | 是 | 上游 200 但响应不合约定 / 空文本 / 超长 |
| `transcription_timeout` | 504 | 是 | 否 | 是 | 读超时 / 请求级超时 |
| `transcription_cancelled` | 499 | 是（用户主动取消可重试；断连同上） | 否 | 是 | 取消原因见 `cancellation_reason` |
| `internal_error` | 500 | 是 | 否 | 是 | 未分类内部错误，不暴露堆栈 |
| `conversation_not_found` | 404 | 否 | 否 | 是 | `conversation_id` 不存在或不属于当前用户 |
| `validation_error` | 400 | 否 | 否 | 是 | `client_request_id` / `conversation_id` 格式非法 |

## 供应商配置（仅服务端）

`config.json` / `WORKBENCH_TRANSCRIBE_*` 环境变量：
`transcribe_enabled`(false) · `transcribe_admin_only`(false) · `transcribe_provider`("openai_compatible"|"stub") ·
`transcribe_base_url`("") · `transcribe_api_key`("") · `transcribe_model`("whisper-1") · `transcribe_language`("zh") ·
`transcribe_max_bytes`(10485760) · `transcribe_max_seconds`(120) · `transcribe_max_chars`(20000) ·
`transcribe_max_concurrent_user`(1) · `transcribe_max_concurrent_global`(4) · `transcribe_rpm`(10) ·
`transcribe_daily_seconds`(600) · `transcribe_daily_requests`(200) ·
`transcribe_connect_timeout`(5.0) · `transcribe_read_timeout`(45.0) · `transcribe_write_timeout`(15.0) ·
`transcribe_pool_timeout`(5.0) · `transcribe_request_timeout`(60.0)

- `transcribe_api_key` 若以 `enc:` 前缀开头（`secrets_store.encrypt` 产物）则 `decrypt()` 后使用，兼容现有加密存储；也支持 `WORKBENCH_TRANSCRIBE_API_KEY` 注入。密钥永不返回前端、不入日志。
- `transcribe_base_url` 只接受 `http/https` 且不得内嵌 `user:pass@`；客户端表单里即使塞了 `base_url`/`url`/`provider` 字段也一律忽略（结构上无法影响上游地址，杜绝 SSRF）。
- `transcribe_provider="stub"`：仅用于契约测试；默认未注入脚本时返回 `provider_unavailable`，绝不伪造转写结果。

## 前端接入（任务 D，最小安全改动）

`frontend/composer-tools.js` 的语音状态机保留 Web Speech 为主路径（当 `SpeechRecognition` 存在）；当 `SpeechRecognition` 不存在且 `/api/meta` 的 `transcribe.enabled` 为真、`navigator.mediaDevices.getUserMedia` 与 `MediaRecorder` 可用时，走「服务端转写」分支：录音（`MediaRecorder`）→ 停止后 `FormData` 上传 `POST /api/transcribe`（带 `X-CSRF-Token`、`client_request_id`、`AbortController`）→ 展示「转写中」→ 结果只写入发起时的输入框且用 epoch 防止旧结果覆盖新输入；再点一次 `#micBtn` 取消（abort fetch + 停止 MediaRecorder + 释放 track）；`pagehide`/`visibilitychange:hidden` 释放；`simulated:true` 的响应不写入输入框。两套路径同一 `CT_ASR` 状态槽，互斥不并存。