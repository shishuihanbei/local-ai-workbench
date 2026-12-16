# 真实设备语音验收（待执行，不属于自动化范围）

本目录只解决一件事：把「真机 / 真麦 / 真实转写服务」这三件**需要外部硬件与供应商配置**的事，
落成可执行的清单、可填的证据结构和明确的阻断原因，防止它们被模拟结果顶替。

当前状态（UI-04-10 更新）：

| 项 | 状态 | 原因 |
| --- | --- | --- |
| 自动化浏览器测试（Playwright Chromium 模拟） | `PASS`（仅 `SIMULATED_DEVICE`） | 见 `test_ui04_10_device_prep.py` 等；**不得**描述为真实设备验收 |
| 桌面真实设备（桌面 Chrome / Edge + 物理麦克风） | `NOT_RUN` / `NOT_RUN_NO_REAL_MICROPHONE` | 执行机无物理输入设备，无法手动处理真实权限弹窗 |
| 真实设备（iOS Safari / Android Chrome） | `NOT_RUN` / `NOT_RUN_NO_REAL_DEVICE` | 没有真机接入本机 |
| 物理麦克风 | `NOT_RUN` / `NOT_RUN_NO_REAL_MICROPHONE` | 没有物理输入设备，Chromium 只能虚拟音频 |
| 服务端真实转写（REAL_SERVICE） | `BLOCKED` / `BLOCKED_NO_ASR_PROVIDER_CONFIG` | `POST /api/transcribe` 已实现且 stub 契约通过，UI-04-10 已补 provider 注册表/探针/opt-in 测试，但本环境未配置真实 ASR 供应商（`transcribe_enabled=false`、无 base_url / api_key），也没有真机与真麦 |

机器可读版本见 `evidence-matrix.json`，由 `tests/test_ui04_08_voice_evidence.py`
做契约校验：任何一项被改成 `PASS` 却没有证据路径，测试就会失败；REAL_DEVICE 项不允许出现 PASS。

## 1. 先看清实现边界（UI-04-09 更新）

- 前端语音主路径仍是 Web Speech API：`frontend/composer-tools.js` 里
  `window.SpeechRecognition || window.webkitSpeechRecognition`，`lang="zh-CN"`、
  `interimResults=true`、`continuous=false`；SpeechRecognition 存在时行为与 UI-04-08 一致。
- **仅当** SpeechRecognition 不存在、`/api/meta` 的 `transcribe.enabled` 为真、
  且 `navigator.mediaDevices.getUserMedia` 与 `MediaRecorder` 可用时，才走服务端转写分支：
  `MediaRecorder` 录音（`getUserMedia({audio:true})`）→ `POST /api/transcribe`
  （multipart：`file` / `language` / `client_request_id`，带 `X-CSRF-Token`，可用 `AbortController` 中止）。
- 两条路径共用互斥槽位 `CT_ASR`；`CT_VOICE_EPOCH` 作废旧会话结果；
  转写响应 `simulated=true` **不会**写入 `#messageInput`；结果只追加、不覆盖转写期间的新输入。
- 取消（录音中 / 转写中再点 `#micBtn` 或 `POST /api/transcribe/{request_id}/cancel`）、
  页面隐藏（`visibilitychange:hidden` / `pagehide`）都会停止录音、abort 上传并 `track.stop()` 释放麦克风；
  页面隐藏时不上传半截录音。
- 后端：`backend/routers/transcribe.py`（`POST /api/transcribe`、`POST /api/transcribe/{request_id}/cancel`）、
  `backend/services/transcribe.py`（限流、配额、并发、取消、临时文件、审计）、
  `backend/services/transcribe_provider.py`（`openai_compatible` 适配 + 仅测试可注入的 `stub`）。
  默认 `transcribe_enabled=false`，未配置时返回 `403 forbidden`（开关关）或 `503 provider_unavailable`（开关开但无可用 provider）。
- 浏览器模拟设备上的服务端转写 UI 分支（假音频 + Playwright 路由桩）见
  `tests/e2e_mobile_voice/test_ui04_09_server_voice.py`，结论只属于
  `SIMULATED_DEVICE` + `SIMULATED_MICROPHONE` + `STUB_HTTP_FULFILL`，**不是** `REAL_*`。

## 2. 证据分类口径（严格区分，不得混用）

| 维度 | 取值 | 含义 |
| --- | --- | --- |
| 设备 | `SIMULATED_DEVICE` / `REAL_DEVICE` | Chromium 视口模拟 vs 真实 iOS/Android 设备 |
| 麦克风 | `SIMULATED_MICROPHONE` / `REAL_MICROPHONE` | 虚拟音频文件（`--use-file-for-fake-audio-capture`）vs 物理麦克风 |
| 服务 | `STUB_PROVIDER` / `STUB_HTTP_FULFILL` / `REAL_SERVICE` | 测试桩 / 路由桩 vs 配置了真实 ASR provider 且响应 `simulated=false` |

`SIMULATED_DEVICE`、`SIMULATED_MICROPHONE`、stub 响应都不得写成 `REAL_DEVICE` / `REAL_MICROPHONE` / `REAL_SERVICE`。

## 3. 真机接入后怎么跑

1. 准备一台真机（iOS Safari 与 Android Chrome 各至少一台），确认能通过 USB / ADB / Safari Web Inspector 控制同一被测实例；
2. 在本机起被测服务（与自动化 E2E 同一套隔离环境，勿连生产）。需要验证 REAL_SERVICE 时，必须在**服务端配置**中设置
   `WORKBENCH_TRANSCRIBE_ENABLED=1`、`WORKBENCH_TRANSCRIBE_BASE_URL`、`WORKBENCH_TRANSCRIBE_API_KEY`
   （或写入服务端配置，支持 `enc:v1:` 加密值）；不要把密钥写进仓库、前端或日志；
3. 生成待填模板：

   ```bash
   python tests/e2e_mobile_voice/real_device/collect_evidence.py --dry-run
   ```

   真机在场时才允许落盘：

   ```bash
   python tests/e2e_mobile_voice/real_device/collect_evidence.py \
       --device-model "iPhone 14" --os "iOS 18.2" \
       --out reports/real-device --confirm-real-hardware
   ```

4. 按模板里的 `checklist` / `scenarios` 逐项采集，每项填 `status` + `evidence`（脱敏字段见 `real_device_matrix.required_fields`）：
   - **设备矩阵**：竖屏 `390×844`、`360×800`、`320×568`；横屏 `844×390`、`852×393`、`932×430`、`800×360`；
     每档记录视口、DPR、Composer 高度/占比、消息区高度、按钮尺寸；
   - **浏览器**：iOS Safari、Android Chrome；
   - **真实软键盘**：弹出/收起时 `visualViewport.height` 与 Composer 位置，确认无遮挡与跳动；
   - **safe-area**：刘海/手势条机型确认没有额外空白或遮挡（Chromium 的 `env(safe-area-inset-*)` 恒为 0，只能真机验）；
   - **权限**：麦克风首次授权弹窗文案、拒绝后的恢复路径、在浏览器设置中撤销权限后再次点击的提示；
   - **真实录音**：说一句中文，确认 `#messageInput` 出现文字或（服务端分支）收到带 `request_id` 的响应；
   - **服务端真实转写**：确认响应 `simulated=false`、`provider` 来自服务端配置、审计表 `transcribe_usage` 有记录；
     记录服务端 `request_id` 与「转写结果是否实际来自供应商」，但**不得记录真实音频或完整转写正文**；
   - **取消**：录音中与转写中用户取消（服务端 `transcribe_usage.status=cancelled`、上游请求被中止）；
   - **页面隐藏**：切后台/息屏后录音与上传释放（`MediaStreamTrack.readyState==="ended"`）；
   - **弱网 / SSE**：弱网下语音上传超时提示、SSE 中断与 SSE 停止按钮的终态（对应 UI-04-08 的 `stream_end` 与 `retryable`）；
   - **录音资源释放**：`getUserMedia` 得到的轨道全部 `ended`，无残留 `recording` 状态；
   - **横竖屏切换**：切换时 Composer、消息区与录音/转写状态不丢失。
5. 每项 `PASS` 必须附脱敏截图/录屏路径 + 导出日志路径 + 执行人签名；缺证据就只能记 `NOT_TESTED` 或 `NOT_RUN`。
6. 记录字段至少包含：设备型号、OS 版本、浏览器版本、视口、DPR、safe-area 观察、录音与权限状态、服务端 `request_id`、
   转写结果是否实际来自供应商、失败原因。**不得记录真实音频文件或完整转写正文。**

## 4. 状态口径

`PASS` / `FAIL` / `SKIPPED` / `BLOCKED` / `NOT_RUN` / `NOT_TESTED`，其中只有 `PASS` 算通过。
`SKIPPED`、`BLOCKED`、`NOT_RUN`、`NOT_TESTED` **一律不得计入通过数**，也不得在汇总里写成「已验收」。

## 5. UI-04-09 已解除 / 未解除的阻断

- 已解除：仓库内已有受鉴权、权限、限流、配额、超时、取消与审计保护的 `POST /api/transcribe`，
  以及 `openai_compatible` provider 适配层与仅供测试的 `stub`；确定性契约测试（`tests/test_ui04_09_transcribe.py`）通过。
- 未解除（仍需外部条件）：
  1. 真实 ASR 供应商配置（base_url / api_key）→ `REAL_SERVICE`；
  2. 真机（iOS Safari / Android Chrome）→ `REAL_DEVICE`；
  3. 物理麦克风与真实用户授权 → `REAL_MICROPHONE`。

## 6. 桌面 Chrome / Edge 真实设备验收步骤（UI-04-10）

前置：一台带实体麦克风的 Windows/macOS 桌面机；被测实例运行在 `http://127.0.0.1:<port>` 或 HTTPS 上（**不要**用 `http://<局域网IP>`，非安全上下文下 `navigator.mediaDevices` 为空）。

1. 在 Chrome 与 Edge 中分别打开被测实例并登录；先在浏览器地址栏站点设置里把麦克风设为「询问」。
2. **权限允许**：点击 `#micBtn` → 选「允许」→ 确认按钮 `aria-pressed=true`、`data-voice-state=recording`、标题变为「正在录音，再点一次结束并转写」→ 说一句中文 → 再点结束 → 验证 `#messageInput` 出现文字（Web Speech 路径）或收到 `POST /api/transcribe` 响应（服务端路径，需 `transcribe.enabled=true`）。
3. **权限拒绝**：站点设置改为「阻止」→ 点击 `#micBtn` → 期望 toast「需要麦克风权限：请在浏览器地址栏允许使用麦克风」，`#micBtn[data-voice-error=mic_permission_denied]`，按钮复位、无上传请求；再改回「询问」确认可恢复。
4. **无采集设备**：系统声音设置中禁用全部输入设备 → 期望「无法使用麦克风：未检测到可用的采集设备」（`mic_not_found`）。
5. **设备被占用**：用其它程序独占麦克风 → 期望「无法使用麦克风：设备被占用或硬件读取失败」（`mic_unreadable`）。
6. **环境不支持**：用 `http://<局域网IP>` 打开模拟无媒体栈环境 → 期望「当前浏览器不支持语音输入，请用 Chrome 或 Edge」（`mic_unsupported`）。
7. **录音中设备拔出**：开始录音后拔掉 USB 麦克风 → 期望 toast「麦克风已断开或不可用，请检查设备后重试」（`mic_lost`），`aria-pressed=false`，录音停止且不上传。
8. **空录音/极短录音**：开始后立刻停止（<100 ms）→ 期望「没听到声音，再点一次试试」或服务端返回的 400 detail；失败后可再次点击开始并成功录音。
9. **重复点击**：快速连点两次开始 → 只弹出一次权限请求/只进入一次录音态；录音中再点结束，转写中再点取消。
10. **会话切换/页面生命周期**：录音中点击新建对话或切换到其它会话 → 录音取消、不上传、麦克风指示消失；录音中关闭/刷新标签页或最小化到后台 → 麦克风释放。
11. 每项记录：设备型号、OS 版本、Chrome/Edge 版本、视口、DPR、权限状态、录音状态、服务端 `request_id`（如有）、provider 结果是否实际来自供应商、失败原因、截图路径；**不得记录真实音频或完整转写正文**。

## 7. iOS Safari 真机验收步骤（UI-04-10）

前置：iPhone/iPad 真机（iOS 14.3+ 才支持 MediaRecorder），**HTTPS 入口**（`getUserMedia` 仅在安全上下文可用；局域网 IP + http 会直接失败/无 `mediaDevices`）。自签证书需在 iOS 安装描述文件并在「设置 → 通用 → 关于本机 → 证书信任设置」中启用完全信任。

1. 用 Safari 打开 HTTPS 被测实例并登录；确认页面 `navigator.mediaDevices` 存在、`typeof MediaRecorder === "function"`。
2. **首次授权**：点击 `#micBtn` → 系统弹「“Safari”想访问麦克风」→ 允许 → 确认录音态；拒绝分支：设置 → Safari → 麦克风改为「拒绝」或在弹窗点不允许 → 期望「需要麦克风权限…」（`mic_permission_denied`）。
3. **格式验证**：服务端分支下确认 `ctRecorderOptions` 选到 `audio/mp4`，上传文件名 `voice.m4a`，服务端接受该 MIME；若 Safari 不支持 MediaRecorder（<14.3）应提示不支持（`mic_unsupported`）。
4. **生命周期**：录音中按 Home 键/锁屏/切换 App → `visibilitychange:hidden` / `pagehide` 应触发取消并释放麦克风；回到 Safari 后按钮处于 idle，可重新开始。
5. **网络中断**：录音结束转写中开启飞行模式 → 期望「网络异常，转写失败，请检查网络后重试」（`network_error`），恢复网络后可重试成功。
6. **权限撤销**：设置中撤销 Safari 麦克风权限后再次点击 → 期望权限提示，不崩溃、按钮复位。
7. 记录并填写证据模板（字段同第 3 节第 6 条），标明 `environment_tier=real_ios_safari`、iOS 版本、Safari 版本、视口、DPR、safe-area 观察。

## 8. Android Chrome 真机验收步骤（UI-04-10）

前置：Android 真机，Chrome，HTTPS 或 localhost 被测实例（USB 端口转发 `adb reverse tcp:<port> tcp:<port>` 可用 `http://localhost:<port>`）。

1. 用 Chrome 打开被测实例并登录；在 `chrome://inspect` 中确认可远程调试。
2. **权限允许/拒绝**：点击 `#micBtn` → Chrome 权限框 → 允许 → 进入录音态并转写；在站点设置中改为阻止 → 期望「需要麦克风权限…」（`mic_permission_denied`）。
3. **格式验证**：确认优先使用 `audio/webm;codecs=opus`（上传 `voice.webm`）；部分 OEM 浏览器只支持 `audio/mp4` 时上传 `voice.m4a`，服务端均应接受。
4. **页面生命周期**：录音中切到桌面/锁屏/切换 App → `visibilitychange:hidden` 应取消并释放轨道；返回后处于 idle。
5. **设备中断**：连接/断开蓝牙耳机或让其它 App 占用麦克风 → 期望 `mic_lost` 或 `mic_unreadable` 提示且不残留录音态。
6. **弱网/断网**：转写中断网 → 期望 `network_error` 提示；恢复后可重试。
7. 记录并填写证据模板，标明 `environment_tier=real_android_chrome`、机型、Android 版本、Chrome 版本、视口、DPR。

## 9. 真实 ASR Provider 验证步骤（隔离环境，UI-04-10）

> 无凭据时只运行第 1 步并保持 `BLOCKED_NO_ASR_PROVIDER_CONFIG`；**不得**伪造成功响应，也不得把 stub 结果写成真实供应商结果。

1. 只读配置检查（不联网、不产生费用）：

   ```bash
   python scripts/real_asr_probe.py
   ```

   输出脱敏 JSON：`status` 为 `READY` 或 `BLOCKED`，`config` 只含 `provider/provider_label/real_provider/model/base_url_host/has_api_key/ready/reason`。常见阻断：`base_url_empty`、`base_url_insecure_http`（非回环必须 https）、`base_url_credentials`、`api_key_missing`（云端主机缺 Key）、`model_missing`；配置就绪但总开关关闭时 `blocking_reason=not_enabled`。
2. 在隔离实例（勿连生产）配置服务端环境变量：`WORKBENCH_TRANSCRIBE_ENABLED=1`、`WORKBENCH_TRANSCRIBE_PROVIDER=openai_compatible`、`WORKBENCH_TRANSCRIBE_BASE_URL`、`WORKBENCH_TRANSCRIBE_API_KEY`（可用 `enc:v1:` 密文）、`WORKBENCH_TRANSCRIBE_MODEL`；可选自建 OpenAI 兼容 ASR（`http://127.0.0.1:<port>/v1`，无需 Key）。
3. 重新运行第 1 步确认 `status=READY`。
4. 最小真实请求（需支付/额度确认码，单次最多 4 次调用）：

   ```bash
   python scripts/real_asr_probe.py --run --confirm-cost 4
   ```

   场景：`success`（现场生成 1.0 s / 16 kHz / 单声道静音 WAV，约 32 KB）、`bad_key`（故意无效 Key，期望 `rejected_auth`）、`bad_audio`（文本冒充 wav，期望拒绝）、`timeout`（极短读超时）、`cancel`（客户端取消）。缺少 `--confirm-cost` 或超出预算时退出码 2 / 标记 SKIPPED。
   `empty_text`、`invalid_response`、`rate_limited_429`、`server_error_5xx` 无法在真实供应商上安全强制造错，探针会标记 `NOT_FORCEABLE_REAL_PROVIDER`，由 `tests/test_ui04_09_transcribe.py` / `tests/test_ui04_10_provider.py` 的确定性 stub 测试覆盖；报告中必须写清来源是 stub 还是真实请求。
5. 可选 opt-in pytest（普通 CI 不设置这些变量，默认整模块 SKIPPED）：

   ```bash
   WORKBENCH_REAL_ASR=1 WORKBENCH_REAL_ASR_CONFIRM=I_UNDERSTAND_COST \
     pytest -m real_asr tests/test_ui04_10_real_asr.py
   ```

6. 记录：调用次数、模型名、每次场景的 `kind/upstream_status/retry_after/elapsed_ms`、服务端审计 `transcribe_usage` 行、是否产生费用；**不记录**密钥、Authorization 头、音频正文或转写全文。

## 10. UI-04-10 前端录音健壮性更新与证据口径

- `getUserMedia` 失败按 `DOMException.name` 细分，写入 `#micBtn[data-voice-error]`；成功启动或转写成功时清空：
  - `NotAllowedError` / `SecurityError` / `PermissionDeniedError` → `mic_permission_denied`（「需要麦克风权限：请在浏览器地址栏允许使用麦克风」）
  - `NotFoundError` / `DevicesNotFoundError` → `mic_not_found`（「无法使用麦克风：未检测到可用的采集设备」）
  - `NotReadableError` / `TrackStartError` → `mic_unreadable`（「无法使用麦克风：设备被占用或硬件读取失败」）
  - `NotSupportedError` → `mic_unsupported`（「无法使用麦克风：当前浏览器或环境不支持麦克风录音」）
  - `AbortError` → `mic_aborted`（「无法使用麦克风：录音启动被中断，请重试」）
  - 其它 → `mic_unknown`（「麦克风打开失败：<name>」）
- 录音中所有轨道监听 `ended`：设备拔出/失效时立即 `ctServerAbort`（停止录制、中止上传、释放全部轨道）并提示「麦克风已断开或不可用，请检查设备后重试」，错误码 `mic_lost`。
- 其它错误码：`recorder_error`（MediaRecorder 启动/运行失败，清空已录数据块）、`empty_audio`（0 字节不上传）、`too_long`（超过 `max_bytes`）、`transcribe_timeout`、`network_error`、`server_error_<status>`（展示服务端 `detail`，如极短音频的 400 提示）、`simulated_result`、`empty_result`、`server_disabled`。
- 会话切换：`newChat()` 与 `openConversation()` 开头调用 `ctStopVoice()`，录音/转写中切换会话会取消并释放麦克风与上传。
- 资源释放：`MediaStreamTrack.stop()` 全部轨道、`MediaRecorder.stop()`、`AbortController.abort()`；不使用 `URL.createObjectURL`（录音 Blob 直接进 `FormData`，不存在对象 URL 泄漏）。
- 对应自动化用例：`tests/e2e_mobile_voice/test_ui04_10_device_prep.py`（8 条，SIMULATED_DEVICE + 注入 DOMException/假 MediaRecorder/桩 HTTP）、`tests/test_ui04_10_frontend_contracts.py`（3 条静态契约）。这些**只属于自动化浏览器测试**，不改变第 6–8 节的 `NOT_RUN`。