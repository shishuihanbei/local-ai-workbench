# 真实设备语音验收（待执行，不属于自动化范围）

本目录只解决一件事：把「真机 / 真麦 / 真实转写服务」这三件**需要外部硬件与供应商配置**的事，
落成可执行的清单、可填的证据结构和明确的阻断原因，防止它们被模拟结果顶替。

当前状态（UI-04-09 结束时）：

| 项 | 状态 | 原因 |
| --- | --- | --- |
| 真实设备（iOS Safari / Android Chrome） | `NOT_RUN` / `NOT_RUN_NO_REAL_DEVICE` | 没有真机接入本机 |
| 物理麦克风 | `NOT_RUN` / `NOT_RUN_NO_REAL_MICROPHONE` | 没有物理输入设备，Chromium 只能虚拟音频 |
| 服务端真实转写（REAL_SERVICE） | `BLOCKED` / `BLOCKED_NO_ASR_PROVIDER_CONFIG` | `POST /api/transcribe` 已实现且 stub 契约通过，但本环境未配置真实 ASR 供应商（`transcribe_enabled=false`、无 base_url / api_key），也没有真机与真麦 |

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