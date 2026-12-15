# 真实设备语音验收（待执行，不属于自动化范围）

本目录只解决一件事：把「真机 / 真麦 / 真实转写」这三件**本阶段做不到**的事，
落成可执行的清单、可填的证据结构和明确的阻断原因，防止它们被模拟结果顶替。

当前状态（UI-04-08 结束时）：

| 项 | 状态 | 原因 |
| --- | --- | --- |
| 真实设备（iOS Safari / Android Chrome） | `NOT_RUN_NO_REAL_DEVICE` | 没有真机接入本机 |
| 物理麦克风 | `NOT_RUN_NO_REAL_MICROPHONE` | 没有物理输入设备，Chromium 只能虚拟音频 |
| 服务端真实转写（ASR） | `BLOCKED_NO_SERVER_ASR` | 仓库里没有转写接口，只有浏览器 Web Speech API |

机器可读版本见 `evidence-matrix.json`，由 `tests/test_ui04_08_voice_evidence.py`
做契约校验：任何一项被改成 `PASS` 却没有证据路径，测试就会失败。

## 1. 先看清实现边界

- 前端语音只走 Web Speech API：`frontend/composer-tools.js` 里
  `window.SpeechRecognition || window.webkitSpeechRecognition`，`lang="zh-CN"`、
  `interimResults=true`、`continuous=false`；
- **没有** `getUserMedia`、**没有** `MediaRecorder`、**没有**音频上传；
- 后端**没有**转写接口（`backend/services/tts.py` 是合成，不是识别）。

所以「服务端真实转写」在本仓库当前版本里连被调用的对象都没有，只能是 `BLOCKED`。
断言「浏览器识别出了一段文字」证明的是浏览器引擎 + 前端状态机，
不是服务端转写，也不证明音频离开了本机。

## 2. 真机接入后怎么跑

1. 准备一台真机，确认能通过 USB / ADB / Safari Web Inspector 控制同一个被测实例；
2. 在本机起被测服务（与自动化 E2E 同一套 `WORKBENCH_E2E=1` 环境，勿连生产）；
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

4. 按模板里的 `checklist` 逐项采集，每项填 `status` + `evidence`：
   - 布局：竖屏 390×844 / 360×800 / 320×568，横屏 844×390 / 852×393 / 800×360 / 932×430，
     每档记录 Composer 高度、占视口比例、消息区高度、主要按钮实际尺寸；
   - 软键盘：弹出/收起时 `visualViewport.height` 与 Composer 位置，确认没有遮挡与跳动；
   - safe-area：刘海/手势条机型确认没有额外空白或遮挡（Chromium 里 `env(safe-area-inset-*)` 恒为 0，
     这部分只能真机验）；
   - 语音：授权弹窗文案、拒绝后的恢复路径、说一句中文后 `#messageInput` 是否出现文字、
     切后台/息屏是否停止识别、回来是否恢复；
   - SSE：弱网/断网下终态分类（对应 UI-04-08 的 `stream_end` 与 `retryable`）。
5. 每项 `PASS` 必须附截图或录屏路径 + 导出日志路径；缺证据就只能记 `NOT_TESTED`。

## 3. 状态口径

`PASS` / `FAIL` / `SKIPPED` / `BLOCKED` / `NOT_RUN` / `NOT_TESTED`，其中只有 `PASS` 算通过。
`SKIPPED`、`BLOCKED`、`NOT_RUN`、`NOT_TESTED` **一律不得计入通过数**，
也不得在汇总里写成「已验收」。

## 4. 想真正解锁服务端转写，需要先做的事

1. 设计并实现转写接口（`POST /api/transcribe` 之类），包含鉴权、审计、配额、超时、取消；
2. 密钥只从既有配置体系读取，禁止写进仓库或日志（沿用 `stream_diagnostics.redact` 的脱敏口径）；
3. 补确定性测试：空音频、超长音频、格式错误、上游 4xx/5xx、超时、用户取消；
4. 再做真机 + 真麦的集成验收，此时 `REAL_SERVICE` 才有对象可测。