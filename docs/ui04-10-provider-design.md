# UI-04-10：真实 ASR Provider 接入设计与配置说明

本文件是 `POST /api/transcribe`（UI-04-09 引入）在 UI-04-10 阶段的设计记录：
Provider 抽象现状、真实供应商选型、配置项、凭据安全边界，以及「没有凭据时绝不伪造成功」的验证路径。

## 1. 现状：Provider 接口与协议

### 1.1 业务编排层不依赖具体供应商

入口：`backend/services/transcribe.py` → `provider.provider_ready(settings)` → `provider.call_provider(...)`。

- 统一调用签名（`backend/services/transcribe_provider.py`）：

  ```python
  async def call_provider(settings: TranscribeSettings, path: Path, *,
                          filename: str, mime: str, language: str) -> ProviderResult
  ```

- `call_provider` 只查注册表 `Adapters`（`{"openai_compatible": transcribe_openai_compatible, "stub": transcribe_stub}`）
  分发；未登记的 provider 一律抛 `ProviderError("unavailable", ...)`（fail closed，不会回落到任何默认厂商）。
- 新增供应商只需实现同签名协程并在 `Adapters`/`PROVIDER_SPECS` 登记，路由、配额、限流、取消、审计代码不变。

### 1.2 请求与响应格式（`openai_compatible`）

| 项 | 内容 |
| --- | --- |
| Endpoint | `POST {base_url}/audio/transcriptions`（`base_url` 一般到 `/v1` 为止） |
| 鉴权 | `Authorization: Bearer <key>`（`upstream.auth_header`；空 Key 不发该头，供本地自建服务无鉴权使用） |
| Body | `multipart/form-data`：`file`（文件名+音频 MIME）、`model`、`response_format=json`、`language`（`auto` 时不发） |
| 成功响应 | HTTP 200，JSON 对象，必须含字符串字段 `text`（非空、去控制字符后不超过 `transcribe_max_chars`）；可选 `language` |
| 输出 | `ProviderResult(text, language, model, provider, simulated=False)` |

客户端只能上传音频本身，**不能**指定上游 URL 或模型；`base_url` / `api_key` / `model` 只来自服务端配置。

### 1.3 错误分类（`ProviderError.kind`）

| `kind` | 触发条件 | 对外 HTTP / 错误码 | 用户提示 |
| --- | --- | --- | --- |
| `rejected_auth` | 上游 401 / 403 | 502 `provider_rejected` | 转写服务鉴权失败，请联系管理员检查配置 |
| `unavailable` | 429、5xx、连接/池超时、其它 `httpx.HTTPError`、未知 provider | 503 `provider_unavailable`（429 透传 `retry_after` 供审计） | 繁忙/暂不可用/暂时出错，稍后重试 |
| `rejected` | 上游其它 4xx | 502 `provider_rejected` | 转写服务拒绝了该音频，请检查音频内容后重试 |
| `timeout` | 上游读写超时或请求级总超时 | 504 `transcription_timeout` | 转写服务响应超时，请稍后重试 |
| `invalid_response` | 非 200/2xx、非 JSON、`text` 缺失/非字符串/为空/超长 | 502 `provider_invalid_response` | 无法识别的响应 / 没有返回有效文字 |

`ProviderError.raw` 只允许经 `stream_diagnostics.redact` + `_scrub`（把已解析密钥显式替换为 `[已隐藏]`）后写脱敏诊断，
`__str__` 不输出 `raw`，任何响应体都不回传上游原文。

### 1.4 `provider_ready` 判定（fail closed）

按 `PROVIDER_SPECS` 元信息判定，返回 `(ready, reason)`：

1. provider 不在注册表 → `unknown_provider`；
2. `stub` 未注入测试 handler → `stub_not_armed`（`stub` 的 `real=False`，永远不会被当作真实供应商）；
3. `base_url` 校验（`validate_base_url`）：空 → `base_url_empty`；非 http/https → `base_url_scheme`；无 host → `base_url_host`；
   内嵌 userinfo → `base_url_credentials`；带 query/fragment → `base_url_query`；**非回环主机使用明文 http** → `base_url_insecure_http`；
4. 已知云端主机（`key_required_hosts`：`api.openai.com`、`api.groq.com`、`api.siliconflow.cn`、`api.deepseek.com`、
   `api.moonshot.cn`、`dashscope.aliyuncs.com`、`open.bigmodel.cn`）未配可用 Key → `api_key_missing`；
5. `model` 为空 → `model_missing`；
6. 否则 `(True, "")`。回环地址（`127.0.0.1` / `localhost` / `::1` / `0.0.0.0`）允许 `http` 且允许无 Key（自建 ASR 场景）。

`/api/meta` 的 `transcribe` 仅新增 `provider`（名称）与 `real_provider`（布尔），不含地址、密钥、路径。

## 2. 选型：适合当前项目的真实 ASR Provider

项目现有的业务协议是 OpenAI Audio Transcriptions 兼容接口，因此选型不需要先改代码，只需确定一个部署形态。

### 2.1 候选方案对比

| 方案 | 接入方式 | 音质/中文 | 成本模型 | 部署/数据边界 | 适用场景 |
| --- | --- | --- | --- | --- | --- |
| 自建 OpenAI 兼容 ASR（如 faster-whisper-server / whisper.cpp server） | `provider=openai_compatible`，`base_url=http://127.0.0.1:<port>/v1`，可无 Key | 取决于本地模型（small/medium/large-v3） | 仅硬件/电费，无按量计费 | 音频不出本机，最符合本地工作台定位 | 有 GPU/足够 CPU 的本地部署，长期零边际成本 |
| OpenAI `whisper-1`（`https://api.openai.com/v1`） | `provider=openai_compatible` + API Key | 高 | 按音频时长计费（以官网价目为准） | 音频出境、需外网 | 需要稳定高质量且接受云服务 |
| Groq Whisper（`https://api.groq.com/openai/v1`，`whisper-large-v3-turbo`） | `provider=openai_compatible` + API Key | 高、延迟低 | 免费额度 + 按量计费（以官网为准） | 音频出境、需外网 | 追求低延迟云转写 |
| SiliconFlow（`https://api.siliconflow.cn/v1`，`FunAudioLLM/SenseVoiceSmall`） | `provider=openai_compatible` + API Key | 中文较好 | 按量计费（以官网为准） | 国内网络可达、音频出境 | 国内访问稳定性优先 |

> 以上仅为协议兼容性/部署形态对比；具体模型名、价格与配额以供应商官网为准，开通前需复核。

### 2.2 推荐

1. **首选：自建 OpenAI 兼容 ASR（本机/内网 faster-whisper-server 等）**，`base_url` 用回环/内网地址。
   理由：与「本地 AI 工作台、数据不出本机」一致；无按量费用；无需把 Key 放进云端配置；协议完全一致，随时可切换到云端。
2. **次选：云端 OpenAI 兼容服务（OpenAI / Groq / SiliconFlow 等）**，只通过服务端配置启用；代码层已强制 `https` 与云端主机必填 Key。

无论选哪一种，`provider` 都保持 `openai_compatible`，**不把业务逻辑绑定到单一供应商**；未来出现不兼容协议的供应商时，
按 §1.1 只需新增适配器与 `ProviderSpec`。

### 2.3 部署要求

- 服务端需能访问 `base_url`（云端：出网 HTTPS；本地：回环端口可达）。
- 云端服务需设置 `WORKBENCH_TRANSCRIBE_ENABLED=1`、`WORKBENCH_TRANSCRIBE_PROVIDER=openai_compatible`、
  `WORKBENCH_TRANSCRIBE_BASE_URL=https://<host>/v1`、`WORKBENCH_TRANSCRIBE_API_KEY=<key>`（或加密值）、`WORKBENCH_TRANSCRIBE_MODEL=<model>`。
- 上传体积/时长默认上限 10 MiB / 120 s；上游超时 connect 5 s / read 45 s / write 15 s / pool 5 s，请求级总超时 60 s（均由配置项调整）。
- 取消语义：请求级取消会 `task.cancel()` 上游协程，`httpx.AsyncClient` 上下文退出并关闭连接；是否真正停止计费取决于供应商行为。

## 3. 配置项（仅服务端）

读取顺序：环境变量 `WORKBENCH_<KEY 大写>` > `data/config.json` > 默认值（`backend/config.py`）；`transcribe_api_key` 以 `enc:v1:` 开头时用 `secrets_store.decrypt` 解密。

| 配置键 | 环境变量 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `transcribe_enabled` | `WORKBENCH_TRANSCRIBE_ENABLED` | `false` | 总开关；关闭时 `/api/transcribe` 返回 403 |
| `transcribe_provider` | `WORKBENCH_TRANSCRIBE_PROVIDER` | `openai_compatible` | 仅接受注册表中的值；未知值按 `unknown_provider` 拒绝 |
| `transcribe_base_url` | `WORKBENCH_TRANSCRIBE_BASE_URL` | `""` | 上游地址（到 `/v1` 为止）；必须过 `validate_base_url` |
| `transcribe_api_key` | `WORKBENCH_TRANSCRIBE_API_KEY` | `""` | 上游密钥（明文或 `enc:v1:` 密文）；云端主机必填 |
| `transcribe_model` | `WORKBENCH_TRANSCRIBE_MODEL` | `whisper-1` | 上游模型名 |
| `transcribe_language` | `WORKBENCH_TRANSCRIBE_LANGUAGE` | `zh` | 默认转写语言 |
| `transcribe_max_bytes` | `WORKBENCH_TRANSCRIBE_MAX_BYTES` | `10485760` | 单文件上限 |
| `transcribe_max_seconds` | `WORKBENCH_TRANSCRIBE_MAX_SECONDS` | `120` | 单次音频时长上限 |
| `transcribe_max_chars` | `WORKBENCH_TRANSCRIBE_MAX_CHARS` | `20000` | 上游文本长度上限，超出视为无效响应 |
| `transcribe_rpm` / `transcribe_daily_requests` / `transcribe_daily_seconds` | 对应 `WORKBENCH_*` | `10` / `200` / `600` | 限流与每用户每日配额 |
| `transcribe_max_concurrent_user` / `_global` | 对应 `WORKBENCH_*` | `1` / `4` | 并发上限 |
| `transcribe_connect_timeout` / `_read_timeout` / `_write_timeout` / `_pool_timeout` / `_request_timeout` | 对应 `WORKBENCH_*` | `5` / `45` / `15` / `5` / `60` | 上游超时（秒） |

## 4. 凭据安全处理

- 只从服务端配置/环境变量读取；客户端请求体、查询参数、`/api/meta`、错误响应、`ProviderResult` 均不携带 Key 或完整上游 URL。
- 日志/诊断：`ProviderError.raw` 经 `_scrub`（把解析出的 Key 替换为 `[已隐藏]`）和 `redact` 截断后才允许落盘；异常对象 `__str__` 不带 `raw`；探针脚本只打印 `base_url_host`（`scheme://host/...`）与 `has_api_key` 布尔值。
- 源码、测试文件、前端代码不含任何真实 Key；测试默认不联网、不读真实 Key；`tests/test_ui04_10_real_asr.py` 在未显式 opt-in 时整模块 `SKIPPED`。
- `.gitignore` / 提交纪律：不提交 `data/config.json` 或 `.env`；如使用加密配置，`enc:v1:` 密文也按敏感信息对待。

## 5. 真实请求验证路径（无凭据时保持 BLOCKED）

1. **只读配置检查（不联网）**：`python scripts/real_asr_probe.py` → 输出脱敏 JSON，`status=READY` 或 `BLOCKED`（`blocking_reason` 如 `base_url_empty`、`api_key_missing`、`base_url_insecure_http`、`not_enabled` 等；带 `--run` 时未启用返回 `transcribe_enabled_false`）。
2. **最小真实请求（需显式确认费用）**：`python scripts/real_asr_probe.py --run --confirm-cost N`（`1<=N<=4`，缺少确认码以退出码 2 拒绝）；
   覆盖 `success`（现场生成 1.0 s 16 kHz 单声道静音 WAV，不含私人录音）、`bad_key`、`bad_audio`、`timeout`、`cancel`；
   `empty_text` / `invalid_response` / 上游 429 / 5xx 标记为 `NOT_FORCEABLE_REAL_PROVIDER`（由确定性测试覆盖，不在真实环境强制造错）。
3. **可选 pytest**：`WORKBENCH_REAL_ASR=1 WORKBENCH_REAL_ASR_CONFIRM=I_UNDERSTAND_COST pytest -m real_asr tests/test_ui04_10_real_asr.py`。
   除上述两个 opt-in 变量外，还要求服务端配置 `transcribe_enabled=true` 且真实 provider 已就绪；即使已配置 base_url/API Key，只要 `transcribe_enabled=false` 也整模块 SKIPPED。
   普通 CI 不设置这些变量，默认整模块 SKIPPED，不需要也不应持有真实 API Key。

本机当前未配置任何真实凭据，因此真实请求验证结论为 **BLOCKED（`BLOCKED_NO_ASR_PROVIDER_CONFIG`）**，未产生也不存在任何 `REAL_SERVICE` 通过证据。