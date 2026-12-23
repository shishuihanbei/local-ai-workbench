# T16-08 真实环境边界（沿用，不因软件修复升级）

本轮只做软件侧定点修复与测试补证。以下状态**未获得新的真实环境证据**，因此保持原状；“CI 全绿”只说明代码在 Linux CI runner 与 Windows 桌面上通过测试，不等同于平台验收。

| 项 | 状态 | 本轮依据 / 缺口 |
| --- | --- | --- |
| Windows 10/11 x64 桌面（uvicorn + SQLite + SSE） | 已完成（实测） | 本机进程级用例、全量非 E2E 测试 |
| Linux（CI runner，非 systemd 宿主） | 已完成（CI） | GitHub Actions `test (3.10)/(3.12)`、`frontend`、`e2e`、`mobile-voice` |
| Linux systemd 守护 / 开机自启 / `ProtectSystem=full` | **BLOCKED** | 需要 PID1=systemd 的 root 宿主与真实重启验证，本轮无该环境 |
| Linux 24 小时长稳 | **NOT_RUN** | 历史只有 6 小时采样，不可拼接成 24h |
| macOS / NAS 实机 | **BLOCKED** | 无实机；`install-launchd.sh` 未在真机执行 |
| Docker 镜像构建 | 已通过（历史 main） | 功能分支无新容器证据 |
| Docker 真实部署 | **PARTIAL** | 只有镜像构建 + amd64 smoke，无真实容器化运行验收 |
| arm64 | **BLOCKED** | 无对应硬件 |
| Windows Server | **BLOCKED** | 本机为 Win10 专业版，非 Server SKU |
| Android / iOS 真机、真麦克风 | **BLOCKED** | 现有语音验收均为 `SIMULATED_DEVICE` / `SIMULATED_MICROPHONE` |
| 移动端真机软键盘 / 布局 | **BLOCKED** | 模拟设备通过，真机未验 |
| MySQL / PostgreSQL 作为**运行时主库** | **NOT_APPLICABLE** | 主库只支持 SQLite；外部库连接/导出能力存在但无真实实例验收（见 T16-03） |
| 多机集群 | **BLOCKED** | 只有单机模拟 |
| 真实云 Provider | 未验证 | 无真实 Key |
| 真实本地大模型（GGUF / llama.cpp） | 未验证（本版） | 历史 T8 的 8B 证据不适用于本版；F-04 因此保持 STILL_OPEN |
| 真实断电（F-09 fsync） | 未验证 | 只有“fsync 调用点 + 失败清理 + 字节一致”的机制级测试 |

## 与上一轮的差异

- **没有**任何一项从 BLOCKED/NOT_RUN/PARTIAL 升级为 PASS。
- 新增的只有“软件侧修复 + 自动化测试证据”（F01/F02/F03/F-08/F-09）。
- 迁移包/分享包的验证是在**本机解包目录**里完成的（真实产物 + 真实子进程强杀），属于“Windows 桌面 + 解包部署”证据，不代表 Linux/macOS/NAS 实机安装验收。

## 对外表述约束

- 可以写：“迁移包/分享包已包含 `update_journal.py` 并通过解包后的升级强杀恢复测试（Windows 桌面）”。
- 不得写：“已通过全平台安装验收”“已在 Linux/macOS/NAS 部署验证”“生产就绪”。
