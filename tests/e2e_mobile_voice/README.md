# 移动端 + 语音联合验收（UI-04-06）

一套可重复执行、证据分级的验收：**移动端布局/Composer/软键盘/横竖屏**，以及**语音输入
（权限、录音、转写、取消、页面隐藏、资源释放）**。

它不是新 UI，也不改产品行为；只把「怎么验、验到哪一步」固定下来，并且强制区分
**模拟** 与 **真实**。

## 1. 四类证据，必须分开看

| 标记 | 含义 | 本仓库能否产出 |
| --- | --- | --- |
| `SIMULATED_DEVICE` | Playwright Chromium 模拟的移动视口/DPR/触屏 | ✅ 可以（本套用例） |
| `SIMULATED_MICROPHONE` | Chromium 虚拟音频设备（`--use-fake-device-for-media-stream`） | ✅ 可以 |
| `REAL_DEVICE` | iOS Safari / Android Chrome **真机** | ❌ `NOT_RUN_NO_REAL_DEVICE` |
| `REAL_MICROPHONE` | 物理麦克风 + 真实语音服务 | ❌ `NOT_RUN_NO_REAL_MICROPHONE` |

**模拟不等于真机，虚拟音频不等于真麦，采集成功不等于转写成功。** 任何一条结论都要带
`device_mode` / `microphone_mode` / `engine_mode` / `transcription_mode` 四个字段才作数。

`engine_mode` 说明识别引擎是谁：

- `STUB_ENGINE`：注入的假 `SpeechRecognition`（只验证前端状态机与文案）；
- `REAL_BROWSER_ENGINE`：浏览器自带的 Web Speech API（本机没有语音服务，只会有错误路径）；
- `NONE`：不涉及识别引擎（纯布局、纯音频设备用例）。

## 2. 环境要求

- Python 依赖同仓库其它 E2E：`pip install -r requirements.txt -r requirements-dev.txt`，另需 `playwright`。
- 浏览器：`python -m playwright install chromium`。
  - 本机只装了整包 `chromium-<rev>`（没有 `headless_shell`）时必须指定可执行文件：
    设 `MV_CHROME=<path>\chrome.exe`，或让脚本自己到 `%LOCALAPPDATA%\ms-playwright\chromium-*\chrome-win\chrome.exe` 找。
- 不需要真实麦克风，不需要真实设备。

## 3. 音频测试素材

`fixtures/` 下的 WAV **不入库**，运行时由 `_support.py::build_probe_wav` 生成：
16 kHz / 单声道 / 16 bit / 2.0 s / 440 Hz 正弦（50 ms 淡入淡出）。
来源是本仓库代码本身，不依赖任何外部下载；`evidence.json` 里记录了采样率、声道数、
时长、字节数与 SHA256（写入 `env-audio-fixture-000` 这条证据）。

## 4. 怎么跑

```bash
# 全部移动端 + 语音验收（约 3~5 分钟）
WORKBENCH_E2E=1 pytest -q tests/e2e_mobile_voice

# 只跑移动端布局矩阵
WORKBENCH_E2E=1 pytest -q tests/e2e_mobile_voice/test_mobile_device.py

# 只跑语音状态机 / 权限
WORKBENCH_E2E=1 pytest -q tests/e2e_mobile_voice/test_voice_states.py
WORKBENCH_E2E=1 pytest -q tests/e2e_mobile_voice/test_voice_permissions.py

# 只跑联合场景
WORKBENCH_E2E=1 pytest -q tests/e2e_mobile_voice/test_combined_scenarios.py

# 不带 WORKBENCH_E2E=1 时整目录会被跳过（和 tests/test_e2e_smoke.py 一致）
pytest -q tests/e2e_mobile_voice
```

Windows PowerShell 里设置环境变量：`$env:WORKBENCH_E2E = "1"`。

可选环境变量：

| 变量 | 作用 |
| --- | --- |
| `MV_ARTIFACTS` | 产物目录，默认 `reports/mobile-voice` |
| `MV_TRACE=1` | 每个上下文录 Playwright trace（`trace-*.zip`） |
| `MV_CHROME` | 指定 Chromium 可执行文件 |

> 项目没有 `package.json`，E2E 是 pytest + playwright-python 驱动，
> 所以这里不提供 `npx playwright test` 那套命令 —— 强行引入会多出一条构建链。

## 5. 证据怎么看

跑完看 `reports/mobile-voice/`：

- `evidence.json`：每条结果一条记录，字段固定（test_id / device_mode / microphone_mode /
  engine_mode / browser / scenario / status / transcription_mode / resource_release_verified /
  evidence / limitations）。
- `screenshots/`：关键步骤截图，失败时额外有 `FAIL-*.png` 与 `FAIL-*.console.log`。
- `app-server.log`：被测服务的原始日志。
- `trace-*.zip`：`MV_TRACE=1` 时的 Playwright trace，用 `playwright show-trace` 打开。

状态口径：`PASS` 只代表断言真的跑过并通过；`SKIPPED` 没执行；`BLOCKED` 环境阻断；
`NOT_RUN` 没跑。**`SKIPPED`/`BLOCKED` 不许计入 `PASS`。**

## 6. 当前验不了什么

- iOS Safari / Android Chrome 真机：没有设备，全部 `NOT_RUN_NO_REAL_DEVICE`。
- 物理麦克风与真实转写服务：没有硬件与密钥，全部 `NOT_RUN_NO_REAL_MICROPHONE`。
- 真实软键盘：桌面 Chromium 只能压缩视口近似，`visualViewport` 缩放、键盘工具栏高度差异都没覆盖。
- 真实刘海/手势条：Chromium 里 `env(safe-area-inset-*)` 恒为 0，只用等效 padding 注入验证布局会让位。
- 语音链路本身不经过 `getUserMedia`/`MediaRecorder`（走 Web Speech API），
  所以「MediaStreamTrack 释放」这类断言在本项目里没有对象可断言，只验证识别实例停止与状态复位，
  以及「应用全程不打开媒体流」。