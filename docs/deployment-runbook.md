# 本地 AI 工作台 · 正式部署与运行维护手册

> 适用版本：0.21.12.0（`feat/t2-full-danger-20261217`，T6 交付基线）。
> 本手册只描述程序里实际存在、且经过 T5/T6 真实验证的命令、参数、路径与界面入口；未验证或受环境限制的能力单独标注。
> 配套文档：[Windows 安装](install-windows.md)、[Linux 安装](install-linux.md)、[macOS 安装](install-macos.md)、[NAS 安装](install-nas.md)、[FAQ](faq.md)、[安全说明](../SECURITY.md)。

## 1. 安装指南

### 1.1 支持的形式

| 形式 | 产物 | 适用场景 | 验证状态 |
|---|---|---|---|
| Windows 安装器 | `LocalAIWorkbench-<版本>-setup.exe`（Inno Setup 6） | 普通 Windows 用户，双击安装到当前用户目录 | **T6 真实静默安装 + 首次启动 + 卸载验证通过** |
| Windows 绿色版 | `LocalAIWorkbench-<版本>-win-x64.zip` + 同名 `.sha256` | 解压即用、便携/离线拷贝 | **T6 真实解压 + 首次启动 + 初始化验证通过** |
| 源码/跨平台包 | 仓库或发行 zip 解压到目录，执行 `start.ps1` / `start.sh` / `start-macos.command` | Linux / macOS / 自行部署 | T5 已做 Windows 归档升级验证；Linux/macOS 实机部署本阶段 **NOT_RUN**（无对应实机） |
| Docker / NAS | `docker-compose.yml`、`Dockerfile`，说明见 `docs/install-nas.md` | NAS / 容器环境 | 文档存在；本阶段 **NOT_RUN**（无 Docker/NAS 实机） |

### 1.2 环境要求

- **Python**：3.10–3.13（OCR 组件只支持 3.10–3.13；推荐 3.12）。Windows 安装器会在启动时检查 `python` 是否在 PATH。
- **磁盘**：程序约 40 MB；首次启动会创建 `.venv` 并安装依赖（约数百 MB，取决于缓存和 OCR 依赖）；模型文件另算。
- **网络**：首次启动需要 pip 能访问依赖源；日常本地使用可离线（除非调用云端 Provider、检查更新或安装扩展）。
- **Windows**：PowerShell 5.1+（系统自带）；安装器使用 Inno Setup 6 编译。
- **Linux/macOS**：bash、`python3`/`python3.12`、`curl`（启动脚本健康检查）。

### 1.3 构建正式交付物（维护者）

在干净检出上执行（PowerShell 7）：

```powershell
pwsh -NoProfile -ExecutionPolicy Bypass -File scripts/build_release.ps1
# 产物在 dist/：payload/、LocalAIWorkbench-<版本>-win-x64.zip、.sha256
$iscc = "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
& $iscc /DMyAppVersion=<版本> deploy\windows\local-ai-workbench.iss
# 产物在 dist/：LocalAIWorkbench-<版本>-setup.exe
```

验证下载/拷贝完整性：把 `.sha256` 文件中的值与 `Get-FileHash <zip> -Algorithm SHA256` 对比。

### 1.4 Windows 安装器安装

1. 双击 `LocalAIWorkbench-<版本>-setup.exe`（默认安装到 `%LOCALAPPDATA%\Local AI Workbench`，无需管理员权限；可改目录）。
2. 安装器会检查 PATH 中是否有 `python`，并创建开始菜单/桌面快捷方式；开机自启任务可选。
3. 安装完成后从桌面“本地 AI 工作台”或安装目录的 `start.bat` 启动。**这是正式支持的一键入口。**

静默安装（脚本/批量部署）：

```powershell
Start-Process .\LocalAIWorkbench-0.21.13.0-setup.exe -Wait -ArgumentList @(
  '/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART','/DIR=D:\AI\LocalAIWorkbench'
)
```

### 1.5 Windows 绿色版

1. 校验 zip 的 SHA256。
2. 解压到**非系统盘、路径不含特殊权限要求的目录**（如 `D:\AI\LocalAIWorkbench`），不要直接在压缩包内运行。
3. 双击 `首次安装并启动.bat`（内部调用 `start.ps1`）。首次会创建 `.venv` 并安装依赖，需数分钟。

### 1.6 Linux / macOS / NAS

按 [Linux 安装](install-linux.md)、[macOS 安装](install-macos.md)、[NAS 安装](install-nas.md) 操作；开机自启脚本在包内 `scripts/install-systemd.sh`、`scripts/install-launchd.sh`。T7 已在 Linux（Ubuntu 22.04 容器环境，非 systemd 裸机）完成安装、登录、真实读写、端口切换、进程强杀恢复、备份恢复与卸载验证；macOS 与 NAS 仍无实机证据，不能把 Windows 或容器结果当作这些平台的通过证据。

## 2. 首次启动指南

1. **Windows**：双击桌面图标或 `start.bat`。首次启动会：
   - 创建 `.venv` 并安装 `requirements.txt`、`requirements-ocr.txt`（已有 `.venv` 时跳过安装）；
   - 自动创建 `data\`（日志、数据库、上传等）、`models\`、`platforms\`；
   - 后台启动服务并等待 `GET /api/health` 返回 `status: ok`；
   - 打开浏览器访问 `http://127.0.0.1:9100/`（安装器/首次启动会自动创建桌面 `.wbapp` 入口）。
2. 不想自动打开浏览器：`powershell -ExecutionPolicy Bypass -File .\start.ps1 -NoBrowser`；换端口：`.\start.ps1 -Port 9210 -NoBrowser`。
3. 查看是否启动成功：浏览器打开 `http://127.0.0.1:<端口>/api/health`，应返回包含 `"status":"ok"` 和当前版本号的 JSON。
4. **监听地址**：`start.ps1` 默认 `-HostAddr 0.0.0.0`、`start.sh` 默认 `HOST=0.0.0.0`，同一局域网的设备可以访问 `http://<本机局域网IP>:<端口>/`。只希望本机使用时，Windows 用 `.\start.ps1 -NoBrowser -HostAddr 127.0.0.1`，Linux/macOS 用 `HOST=127.0.0.1 ./start.sh`；Windows 防火墙首次弹窗请只允许“专用网络”。
4. 启动脚本会把后台输出写到 `data\logs\start-<端口>.out`、`start-<端口>.err`，应用日志在 `data\logs\app.log`。
5. 前台调试（不走 start 脚本）：`.\.venv\Scripts\python.exe run.py --port 9100`，Ctrl+C 停止。生产请用 `start.ps1`/`start.sh`（负责后台与健康检查）。

## 3. 管理员初始化指南

1. 首次打开 `http://127.0.0.1:9100/`，页面检测到系统未初始化，会显示**创建管理员**表单。
2. 用户名自定义（例如 `admin`），密码要求：长度 8–128 位，至少包含大写字母、小写字母、数字、符号中的三类，且不能与用户名相同。
3. 提交后该账号成为系统超级管理员并自动登录；随后进入控制台 `http://127.0.0.1:9100/console/`。
4. 初始化只能在本机完成；如果初始化时本机已有反向代理，请确认代理透传来源地址（详见第 15 节）。
5. 初始化后默认关闭公开注册（`config.json` 的 `allow_register=false`），需要开放注册时在控制台“用户”或配置中显式开启。
6. 忘记管理员密码：停机后在运行工作台的机器上执行 `reset-password.bat`（Linux/macOS：`./reset-password.sh`，macOS 可双击 `reset-password.command`），脚本会先备份 `data/workbench.db`，只重置本机管理员密码并撤销其旧会话。
7. 管理员角色绑定异常（仅限本机应急）：执行 `recover-admin-role.py --list` 查看管理员，再按需 `--username <账号> --bind-super --confirm`；每次写入前脚本会自动备份数据库。

## 4. 日常启动、停止与重启

| 操作 | Windows | Linux / macOS |
|---|---|---|
| 启动（后台 + 等健康检查） | 双击 `start.bat`，或 `powershell -ExecutionPolicy Bypass -File .\start.ps1` | `./start.sh`（macOS 可双击 `start-macos.command`；`start.sh` 本身不自动弹浏览器） |
| 启动（不开浏览器） | `.\start.ps1 -NoBrowser` | `./start.sh`（不自动开浏览器） |
| 自定义端口启动 | `.\start.ps1 -Port 9210 -NoBrowser` | `PORT=9210 ./start.sh`（环境变量 `PORT`，默认 9100） |
| 停止 | `.\stop.ps1`（或双击 `stop.bat`） | `./stop.sh` |
| 重启 | `.\restart.ps1`（或双击 `restart.bat`） | `./restart.sh` |
| 打开界面 | `open.ps1` / 桌面 `.wbapp` 图标 | `./open.sh` |

说明：

- `start.ps1` 默认端口是 **9100**；如果通过 `-Port` 启动，实际端口记录在 `data/workbench.port`，PID 记录在 `data/workbench.pid`。`stop.ps1` 停止后会删除这两个文件并等待端口释放。`update.bat --list` / 升级流程会优先读取 `data/workbench.port`（T6 修复）。
- `start\.bat` 不读取 `data/config.json` 的 `port` 作为默认端口；要换端口请用 `start.ps1 -Port <端口>`，或从桌面图标打开（`open.ps1` 会先读 `data/workbench.port`，没有时读 `config.json` 并传入端口）。
- 禁止直接结束进程代替停止：`stop.ps1` 会清理 PID、端口文件并等待端口释放，直接杀进程可能让下次启动误判残留 PID。
- 服务不会因关闭浏览器而停止；浏览器关闭后后台继续运行。重启机器后需手动启动（或在安装器勾选开机自启/配置 systemd/launchd）。

## 5. 配置修改指南

配置文件位置：`data/config.json`（首次启动自动生成）；不要提交到 Git。多数配置项每次请求按 mtime 重新读取（约 1 秒内生效），但为稳妥建议：**停止服务 → 备份 `data/config.json` → 修改 → 启动**。仅启动时读取或路径相关的项（如模型/平台目录、端口、环境变量）必须重启。

常见配置与修改入口：

| 配置 | 位置/键 | 说明 |
|---|---|---|
| 组织名称、品牌、公告 | 控制台页面（`/console/#org`、`#front` 等） | 优先用控制台修改，自动写回并做校验 |
| 运行地址/端口 | `host`、`port` | 端口以 `start.ps1 -Port` / `PORT=<端口> ./start.sh` 为准；监听地址以 `-HostAddr` / `HOST` 为准（默认 `0.0.0.0` 允许局域网访问，仅本机用 `-HostAddr 127.0.0.1` / `HOST=127.0.0.1`）；局域网共享请用控制台“网络/分享”配置，不要直接暴露公网 |
| 登录注册开关 | `allow_register` | 默认 `false`；公开可访问环境不要随意开启 |
| 数据/模型/平台目录 | `models_dir`、`platforms_dir`、`llama_dir` 等 | 路径变化后重启；启动脚本会对不存在路径自动写回默认值 |
| 桌面快捷方式 | `desktop_shortcuts`、`shortcut_mode`、`shortcut_lan_ip`、`shortcut_custom_url` | 默认首次启动创建一次；修改后在控制台“首次配置/分享”中重建 |
| 升级通道 | 控制台“部署 → 版本更新”或 `config.json` 中更新相关键 | 见第 9 节；不要修改状态文件 `data/updates/status.json` |
| 备份保留数量 | 控制台“备份迁移”页面可设置 | 整库备份保留在 `data/backups/` |

也可以直接编辑 JSON，但必须保证语法正确（UTF-8、无尾逗号），否则服务启动会报错退出；改坏时用修改前的副本覆盖恢复。

## 6. Provider 配置指南

1. 进入控制台 `模型与供应商` / `模型供应商` 页面（`/console/#providers`、`#models`）。
2. 新建供应商：
   - **本地 OpenAI 兼容服务**（T5 已真实验证）：如本地 `llama.cpp` `llama-server`、Ollama、LM Studio、vLLM，`base_url` 填 `http://127.0.0.1:<端口>/v1`，`api_key` 可留空，`models` 填真实模型名（如 `deepseek-r1-1.5b`），保存并点击“测试”。
   - **云端 OpenAI 兼容服务**：填官方 `base_url`、API Key、模型名。**T5/T6 没有可用的云端测试账号，云端真实连通性为 BLOCKED，未冒充通过。**
3. 模型选择：在聊天页顶部模型下拉或控制台模型页面选择已配置的模型；`/api/chat/stream` 请求体 `model` 使用供应商中配置的模型名。
4. 密钥安全：供应商 API Key 加密保存在数据库/`data/auth_providers.json`，加密主密钥是 `data/secret.key`。**不要打印、截图或提交 `secret.key` 与供应商密钥；没有 `secret.key` 时已保存的 Key 无法解密。**
5. 常见错误分类：鉴权失败（401/403）、限流（429）、连接失败/超时、模型不存在；聊天页会展示错误码/可重试标记，详细响应在 `data/logs/app.log`。
6. 本地模型文件放在 `models/`（或控制台下载/导入到指定目录）；GPU 推理需要对应 GPU 版 llama.cpp 运行时，本机 T5 为 CPU-only 构建，GPU 推理 **BLOCKED**。

## 7. 数据备份指南

### 7.1 整库备份（推荐，日常）

- 控制台：`备份迁移` 页面点击创建/下载备份；
- API（需管理员）：

```powershell
# 登录拿 token（示例用 curl.exe，PowerShell 请替换为实际密码变量，勿写入脚本历史）
curl.exe -s -X POST http://127.0.0.1:9100/api/auth/login -H "Content-Type: application/json" -d "{\"username\":\"admin\",\"password\":\"<你的密码>\"}"
curl.exe -s -H "Authorization: Bearer <token>" http://127.0.0.1:9100/api/system/backup -o workbench-backup.zip
```

备份包内容（T6 实测）：`workbench.db`（SQLite 在线安全快照）、`config.json`、`auth_providers.json`、`secret.key`、`manifest.json`（含应用版本、schema 版本、文件清单）。**不包含** `data/uploads`、`data/audio`、`data/exports`、`data/media`、`models/`、日志与历史备份。

> ⚠️ **数据库备份 ≠ 业务文件备份（重要）**
>
> - 整库备份**只**覆盖数据库与登录/配置文件；`POST /api/system/restore` 恢复时也只还原数据库和 `secret.key`、`config.json`、`auth_providers.json`。
> - 附件、图片、音频、导出物、素材（`data/uploads`、`data/audio`、`data/exports`、`data/media`）**不会**随备份包自动恢复；恢复后可能出现“数据库里有记录、磁盘上没有文件”的情况。
> - 需要连附件一起搬走时，请使用**整机迁移包**（见 7.2），或手动复制上述目录；只靠“备份 + 恢复”无法还原整套业务文件。

建议同时手动备份：

- `data/uploads`、`data/audio`、`data/exports`、`data/media`（如开启了相关功能）；
- `data/backups/` 历史整库备份（保留策略由程序管理，默认只保留最近若干份）；
- `models/`（如果不想重新下载模型）。

整库备份包含 `secret.key` 与供应商配置，属于敏感文件，请存放在加密介质并限制访问权限。

### 7.2 整机迁移包 / 网站分享包

- 整机迁移包：控制台 `备份迁移` 中生成，包含程序代码 + 数据库/配置 + `uploads/audio/exports` 等用户生成数据，**不包含** `models/`、`.venv`、`platforms/llama.cpp` 等运行时、日志、历史备份与 `data/media`（如页面未附带 media，请手动复制）。适合换机/整机搬迁。
- 网站分享包：只包含前端静态资源与必要说明，不含数据库、密钥和用户数据，用于展示界面；不要把它当作数据备份。
- 具体范围以控制台页面显示的清单和归档 `manifest.json` 为准；移动前请在旧机停机或确认没有写入。

## 8. 数据恢复指南

> **T2 加固后，旧的 `POST /api/system/restore` 直传接口已关闭**（返回 409 `danger_confirmation_required`）。必须走“暂存 → 预览 → 人工确认短语 → 执行”的 ConfirmDanger 流程。

### 8.1 控制台恢复（推荐）

1. 进入 `备份迁移` 页面，选择备份包上传；系统写入暂存区（`data/restore-staged`），不直接覆盖。
2. 点击“恢复”后弹出确认框，界面展示影响范围与确认短语 **`恢复数据`**。
3. 必须原样输入确认短语；输入错误会返回 `danger_confirm_mismatch`，当前数据不变；点取消不会产生副作用。
4. 确认成功后，系统自动创建恢复前安全备份 `pre-restore-<时间>.zip`（保存在 `data/backups`），然后用备份覆盖当前数据库与配置文件，返回 `restart_required: true`。
5. 手动停止并重新启动服务（第 4 节），确认版本/健康检查/登录/历史会话/知识库正常。
6. 备份包不含上传附件本体：若附件在 `data/uploads` 且未丢失则恢复后仍可访问；跨机恢复必须另外复制 `data/uploads`（以及需要保留的 `audio/exports/media/models`）。

> ⚠️ **恢复范围**：本流程只还原数据库与 `secret.key`/`config.json`/`auth_providers.json`；**不还原**附件与媒体文件。恢复前请先确认这些目录已在原位置（同机恢复）或已单独复制（跨机恢复），否则界面会出现记录在、文件缺失的状态。需要连同业务文件一起恢复时，请改用整机迁移包（7.2）。

### 8.2 命令行/API 等价流程（维护者）

```text
POST /api/system/restore/stage            (multipart file=备份zip)         -> stage_id
POST /api/danger/preview                  {"operation":"system.restore","target_id":"<stage_id>","payload":{}} -> preview_id + confirm_phrase
POST /api/danger/execute                  {"preview_id":"...","idempotency_key":"...","confirm_text":"恢复数据"} -> restored_at + safety_backup
```

说明：预览 5 分钟过期；执行带幂等键；恢复后必须重启；审计日志会记录 preview/execute 与实际执行结果。T6 在本机隔离安装实例上用该流程完成“备份→写标记数据→恢复→重启→标记消失、恢复前数据完整、可继续聊天”的真实验证。

### 8.3 离线手工恢复（服务无法启动时）

1. 停止服务（若还能运行先运行 `stop.ps1`/`stop.sh`；不能运行时确认没有 `python run.py` 进程占用 `data/workbench.db`）。
2. 把当前 `data/` 整个复制到安全位置。
3. 解压整库备份 zip，把 `workbench.db`、`secret.key`、`config.json`、`auth_providers.json` 覆盖回 `data/`（不要只复制 `workbench.db` 而丢掉 `secret.key`，否则供应商 Key 无法解密）。
4. 启动服务并验证 `/api/health`、登录、会话、知识库；若失败，用第 2 步的副本回退。

## 9. 升级指南

### 9.1 升级前检查

1. 确认当前版本：`GET /api/health` 或控制台 `部署` 页面显示的版本号。
2. 确认磁盘剩余空间足够（会保留旧代码备份和新版 zip）。
3. 先做一次整库备份（第 7 节），并备份 `data/uploads` 等不入库文件（如有）。
4. 查看控制台 `部署 → 版本更新` 的更新说明与最低版本要求。

### 9.2 控制台一键更新（推荐）

1. 控制台 `部署 → 版本更新` 检查更新；有新版时点击“更新到 vX.Y.Z”。
2. 程序自动：下载到 `data/updates/` → 校验包内版本与目标一致 → 备份当前代码（不含 `data`、`models`、`.venv`、`platforms` 等运行时，存到 `data/updates/backups/workbench-<旧版本>-<时间>.zip`）→ 停止服务 → 替换程序文件 → 启动并等待健康检查版本等于目标版本 → 写 `data/updates/status.json`。
3. 升级期间不要关闭窗口/不要断电；升级完成后刷新浏览器。
4. **数据保留**：`data/`（数据库、配置、上传、备份等）、`models/`、`downloads/`、`platforms/`、`.venv` 不会被替换；数据库迁移在启动时自动执行（当前 schema 最新 47）。
5. **升级失败自动回滚**：如果新版本下载/版本不符/启动失败/健康检查版本不符，执行器会停止新服务，恢复更新前代码备份，按原端口重启旧版本，并写 `restored=true` 与失败原因；查看 `data/updates/status.json`、`data/updates/apply.log`。

### 9.3 命令行一键更新（Windows / Linux / macOS）

在程序目录执行（脚本内部调用 `.venv` 里的 Python 与 `backend.services.update_cli`）：

```powershell
.\update.bat            # 交互：有新版本就询问并更新；无新版时询问是否回滚
.\update.bat --auto     # 无人值守：有新版就装，没有就退出（适合计划任务）
.\update.bat --list     # 列出可回滚的代码备份
.\update.bat --restore  # 回滚到上一次更新前的版本（交互选择）
.\update.bat --restore workbench-0.21.11.0-20261220-100000.zip   # 指定备份名
```

Linux/macOS 使用 `./update.sh`（参数相同）；macOS 可双击 `update.command`。若服务以自定义端口启动，T6 起 `update_cli` 会优先读取 `data/workbench.port` 来显示实际端口与健康检查（此前只读 `config.json` 默认 9100，属于 T6 修复项）。

> 若当前机器无法访问 GitHub，`--auto` 会报“检查更新失败”；不影响已运行服务。此时请手动下载 Release 包，按 9.4 或第 10 节手动流程处理。

### 9.4 手动升级（离线/无法自助更新）

1. 停止服务：`stop.ps1`（或 `stop.sh`）。
2. 备份当前整个程序目录（至少备份代码与 `data/`）。
3. 解压新版完整程序包到临时目录。
4. 保留旧目录的 `data/`、`models/`、`downloads/`、`platforms/`、`.venv/`（如 Python 版本未变可复用；若依赖清单变化，删除 `.venv` 让新版启动时重装）。
5. 用新版程序文件覆盖旧目录（排除上述保留目录），重新启动；启动时会自动运行数据库迁移。
6. 验证健康检查版本、登录、历史会话、知识库、Provider 测试。

## 10. 回滚指南

### 10.1 一键回滚（推荐，仅回退代码）

- 前提：该机器曾成功执行过至少一次在线更新，`data/updates/backups/` 中存在 `workbench-<版本>-<时间>.zip`。
- 步骤：`update.bat --list` 查看备份 → `update.bat --restore`（或 `--restore <备份文件名>`）→ 按提示输入 `y` 确认（跨大版本会要求输入 `yes`）。
- 行为：停止当前服务 → 恢复旧代码 → 按原端口启动并做健康检查；**`data/` 数据、模型、配置不会被覆盖**。旧版本启动时不会降级数据库，已执行的迁移保留；若回滚跨度大或旧版本不兼容新 schema，请先看备份版本提示或改用整库备份恢复。
- Linux/macOS：`./update.sh --list`、`./update.sh --restore [name]`。
- 回滚状态与日志：`data/updates/status.json`、`data/updates/apply.log`。

### 10.2 手动回滚（无代码备份或一键回滚不可用）

1. 停止服务。
2. 将当前程序目录整个改名备份（如 `LocalAIWorkbench.failed-20261220`），不要删除。
3. 解压升级前备好的整机备份或旧版程序目录到原路径；恢复对应的 `data/`、`models/`、`platforms/`、`.venv`（注意旧版本可能需要旧 `.venv`）。
4. 启动并检查 `/api/health` 版本、登录、历史数据。
5. 若升级过程中数据库已迁移到新 schema 且旧版无法打开，使用升级前的整库备份按第 8 节恢复（ConfirmDanger 或离线手工恢复）。

T5 真实升级/回滚证据见 `t5-deploy-upgrade-rollback.md`（v0.21.11.0 → 0.21.12.0 成功、失败自动回滚、手动回滚、ConfirmDanger 整库恢复）。T6 不重复破坏性升级，仅在隔离安装实例复核了备份恢复与 `update.bat --list` 可用性。

## 11. 故障排查指南

| 现象 | 排查与处理 |
|---|---|
| 双击 `start.bat` 闪退/提示找不到 Python | 安装 Python 3.10–3.13 并勾选 “Add python.exe to PATH”，重开终端执行 `python --version`；安装器启动时也会提示。 |
| 首次启动卡在安装依赖 | 看 `data\logs\start-<端口>.out/.err` 的 pip 输出；检查网络/代理；可设置 `PIP_INDEX_URL` 后重新启动；不要强行关闭 pip 进程导致 `.venv` 半成品（删掉 `.venv` 重来）。 |
| 端口 9100 被占用 | 换端口启动：`.\start.ps1 -Port 9210`；旧实例可能仍在运行，先 `stop.ps1` 或换端口。 |
| 页面打不开但端口有监听 | 访问 `http://127.0.0.1:<端口>/api/health`；若健康正常，清理浏览器缓存/换无痕窗口；若 502 检查是否经过反向代理。 |
| 忘管理员密码 | 停机后运行 `reset-password.bat`（Linux/macOS `./reset-password.sh`），脚本自动备份数据库。 |
| 管理员看不到控制台/角色丢失 | 本机运行 `.\.venv\Scripts\python.exe recover-admin-role.py --list`，再按需 `--username <账号> --bind-super --confirm`。 |
| Provider 测试失败 | 检查 `base_url` 是否能从本机访问（本地 `curl http://127.0.0.1:<端口>/v1/models`）、模型名是否一致、API Key 是否有效；鉴权错误不会自动重试，429/超时可重试。 |
| 升级失败或被中断 | 看 `data/updates/status.json` 的 `state/message/restored/current` 与 `data/updates/apply.log`；`restored=true` 表示已自动回旧版；若卡在 `applying`，按第 10 节手动回滚。 |
| 数据库损坏/误删数据 | 停止服务，保留现场 `data/` 副本，用最近整库备份按第 8 节恢复；不要直接对 `workbench.db` 执行破坏性 SQL。 |
| 卸载后重装桌面图标没自动出现 | 确认 `data/.desktop_shortcuts` 已被卸载清理；若手工保留过 data，删除该隐藏标记后重启即可重建；或执行 `open.ps1` 重新创建。 |

## 12. 日志定位指南

| 日志 | 路径 | 内容 |
|---|---|---|
| 服务启动输出/错误 | `data/logs/start-<端口>.out`、`start-<端口>.err` | 启动脚本拉起 `.venv` Python、pip 安装输出、启动异常堆栈 |
| 应用日志 | `data/logs/app.log` | 后端请求/异常/升级等滚动日志（UTF-8） |
| 更新执行日志 | `data/updates/apply.log` | 下载校验、代码备份、替换、重启、失败回滚全过程 |
| 更新状态 | `data/updates/status.json` | 当前更新状态（idle/downloading/…/done/error、current、restored、message） |
| 桌面图标打开日志 | `data/logs/desktop-open.log` | `open.ps1` 探测/拉起服务记录（存在时） |
| 审计日志 | 控制台 `审计` 页面 / 数据库 `audit_logs` 表 | 登录、危险操作预览/执行、恢复、SQL 执行等审计记录 |
| Linux/macOS 前台日志 | 终端输出；systemd 用 `journalctl --user -u local-ai-workbench -f` | 启动脚本输出 |

排查命令示例：

```powershell
Get-Content .\data\logs\app.log -Tail 100 -Encoding UTF8
Get-Content .\data\logs\start-9100.err -Tail 100 -Encoding UTF8
Get-Content .\data\updates\apply.log -Tail 100 -Encoding UTF8
Get-Content .\data\updates\status.json -Raw -Encoding UTF8
```

日志中不打印明文密码/API Key；如果怀疑泄露，不要直接外发整份日志，先脱敏。

## 13. 卸载指南

> **先备份再卸载**：整库备份不会自动包含 `data/uploads` 等文件；卸载前请阅读下表中两种卸载方式对数据的差异。

### 13.1 Windows 安装器安装的版本（推荐方式）

1. 进 Windows “设置 → 应用 → 已安装的应用”（或控制面板“程序和功能”），找到“本地 AI 工作台”，选择卸载；也可运行安装目录下 `unins000.exe`。
2. 卸载器会先执行 `stop.ps1` 停止服务，然后删除程序文件、`backend`、`frontend`、`agent`、`deploy`、`plugins`、`docs`、`.venv`、`data\cache`、`data\logs`、`__pycache__`、桌面/开始菜单快捷方式和自启项，并清理默认桌面入口 `AI 工作台.wbapp` 与 `.wbapp`/`AIWorkbench.App` 注册表文件类型（T6 修复）。
3. **卸载器保留用户数据**：`data\workbench.db`、`data\secret.key`、`data\config.json`、`data\uploads`、`data\backups` 等整个 `data\` 其余内容、`models\`、`downloads\`、`platforms\` 全部保留，不会被静默删除。重装到同一目录会继续使用这些数据；确认不再需要时手动删除安装目录。
4. T6 实测证据：卸载后 `data/workbench.db`、`secret.key`、`config.json`、`uploads`、`models`、`downloads` 均在；`.venv`、`data\logs`、`data\cache` 已清理；修复后桌面 `.wbapp` 与注册表类型也已清除（见 t6-runtime-operations.md）。

### 13.2 绿色版 / 整机卸载脚本（uninstall.bat / uninstall.sh）

在程序目录执行：

| 参数（Windows / Linux-macOS） | 行为 |
|---|---|
| `uninstall.bat -DryRun` / `./uninstall.sh --dry-run` | 只打印将删除/保留清单，不改任何文件，**卸载脚本保留**（T6 修复） |
| `uninstall.bat` / `./uninstall.sh` | 先显示会删/会保留什么，再要求手输 **`UNINSTALL`** 才继续；直接回车或输错 = 取消，不删任何东西，脚本保留 |
| `uninstall.bat -KeepData` / `./uninstall.sh --keep-data` | 删程序、`.venv`、platforms、models（除非同时 `-KeepModels`），**保留整个 `data\`**（账号、知识库、对话、配置、上传、备份） |
| `uninstall.bat -KeepModels` / `./uninstall.sh --keep-models` | 保留 `models\` 与各引擎自己的 `models` 目录，其余按规则删除 |
| `-KeepData -KeepModels` 同时使用 | 只删程序本体、依赖和日志等，保留 data 与模型 |
| `-Yes` / `--yes` | 跳过 `UNINSTALL` 手输确认（仅脚本调用；仍会按 Keep 参数保护数据） |

卸载前会：停止服务、结束工作台目录内拉起的引擎进程、撤开机自启与桌面/开始菜单图标/注册表文件类型。**不碰**系统里另行安装的 Ollama / LM Studio。

T6 发现并修复的缺陷：旧版 `uninstall.bat` 在 `-DryRun`/取消时也会删除 `uninstall.ps1` 与自身；更严重的是 `-KeepData` 时 PowerShell 保留了 `data`，批次脚本却因“程序目录已删”继续 `rmdir /s /q` 把保留的数据一起删掉。T6 修复后：只有程序、data、models、downloads、platforms 全部清空时才清理脚本和目录；DryRun/取消/KeepData/KeepModels 均保留脚本，KeepData 真实保留 `data\`（已实测）。Linux/macOS 的 `uninstall.sh --keep-data` 未在实机执行（本阶段无 Linux/macOS 环境，**NOT_RUN**）。

## 14. 数据迁移注意事项

### 14.1 同机迁移目录 / 换盘

1. 停止服务。
2. 把整个程序目录复制/移动到新路径（保留 `data/`、`models/`、`downloads/`、`platforms/`、`.venv/` 如路径不变；路径变了建议删除 `.venv` 让启动脚本重建，避免虚拟环境里旧绝对路径失效）。
3. 在新路径运行 `start.ps1`/`start.sh`。首次启动会按新目录写回默认路径配置；如果旧路径仍存在且你希望模型继续用旧路径，可在 `config.json` 修改 `models_dir`/`llama_dir` 等后重启。
4. 验证登录、历史会话、知识库、上传附件；若桌面 `.wbapp` 指向旧目录，删除后通过 `open.ps1` 或控制台重建。

### 14.2 换机迁移（推荐用整机迁移包）

1. 旧机停止服务，创建整机迁移包（含程序 + 数据库/配置 + uploads/audio/exports 等，具体以 manifest 为准）。
2. 把迁移包 + `models/`（如需离线使用相同模型）+ `data/backups/` 历史备份 + 供应商密钥说明拷到新机（U 盘/内网共享；**不要通过不可信公网盘传输含密钥的包**）。
3. 新机解压到目标目录，确认 Python 版本满足，运行 `start.ps1`（首次会重建 `.venv` 并安装依赖）。
4. 验证 `/api/health`、管理员登录、历史会话、知识库检索、附件下载、Provider 测试。
5. 如果只拷了 `workbench.db` 没拷 `secret.key`：账号密码仍可用，但已保存的供应商 API Key 无法解密，需要重新填写。
6. 时间/时区：应用以本机系统时间和时区展示时间；跨时区迁移后数据库时间戳仍为 UTC epoch 数值，显示会按新机时区转换，属正常。

### 14.3 数据库迁移边界

- 工作台运行时主库固定为 **SQLite**（`data/workbench.db`），启动时自动执行迁移（当前最新 47）；不支持把运行时主库切换为 MySQL/PostgreSQL（T5 已核验为 **NOT_APPLICABLE**）。
- 控制台“数据库中心”可管理外部 MySQL/MariaDB、PostgreSQL 连接与 SQL 执行，但本机无外部数据库实例，T5 将其真实连接/迁移标记 **BLOCKED**；不要在没有测试实例时对外部库执行迁移或危险 SQL。
- 升级/换机前必须备份 `data/workbench.db`（推荐整库备份 zip，包含 secret/config）并保留 `data/uploads` 等文件目录。

## 15. 安全配置与生产部署注意事项

1. **网络暴露面**：默认监听 `0.0.0.0:9100`（Windows `start.ps1` 与 Linux/macOS `start.sh` 默认值），同一局域网可直接访问，启动时控制台也会打印局域网地址。不要把 9100 直接映射到公网；只在本机使用时用 `start.ps1 -HostAddr 127.0.0.1` 或 `HOST=127.0.0.1 ./start.sh`；局域网共享优先使用控制台的局域网分享功能并设置访问控制。
2. **反向代理**：生产建议放在 Nginx/Caddy 等 HTTPS 反向代理后，只代理到 `127.0.0.1:9100`，正确设置 `Host`、`X-Forwarded-For`/`X-Real-IP`；为管理控制台加来源 IP 白名单或 VPN。HTTPS 证书由代理管理，更新/续期后重载代理。
3. **管理员口令**：初始化后立即使用强密码；不要把密码写进脚本、快捷方式或提交到 Git。多人使用请按人员创建普通账号并分配角色，不要共用超级管理员。
4. **注册与分享**：不需要公开注册时保持 `allow_register=false`；公开分享链接设置有效期/口令（如页面支持），用完关闭。
5. **密钥文件**：`data/secret.key`、`data/auth_providers.json`、`config.json`、整库备份 zip 均属敏感数据；限制操作系统文件权限为仅运行账号可读写；不要放进公开仓库、聊天记录或截图。
6. **备份加密**：整库备份含 `secret.key` 和供应商密钥配置，离线备份请加密存放；恢复旧备份会回退数据库和配置，恢复前先用 ConfirmDanger 流程（错误短语/取消无副作用）。
7. **SQL 控制台**：危险 SQL（DROP/TRUNCATE 等）与外部库写操作必须走 ConfirmDanger；不要把生产库连接配置给无权限用户；只读账号与读写账号分离。SQL 执行与危险确认会写入审计日志。
8. **更新与扩展**：仅从可信 Release/本地可信扩展源更新或安装扩展；扩展安装有 SHA256 校验，校验失败会清理失败文件；不要把扩展市场指向不可信第三方源。
9. **TLS 与集群**：多机集群/节点证书签发撤销当前单机环境 **BLOCKED**；如启用集群，必须配置真实 TLS 证书、校验指纹与节点权限隔离，不要用明文或自签默认值直接上公网。
10. **生产运行**：定期检查 `data/logs/app.log`、磁盘空间、`data/backups` 保留策略；升级前备份；卸载前备份并确认 Keep 参数；不要删除 `.venv` 之外的程序文件。

---

## 附：本阶段真实边界（T5/T6 汇总）

- 已真实验证（Windows）：安装器/绿色版干净安装、首次启动依赖安装、管理员初始化、登录/退出、8 工作区 39 页加载、真实本地 `llama.cpp` 流式对话、文件上传下载、知识库写入/检索、SQLite 持久化、停止/重启、整库备份 + ConfirmDanger 恢复 + 恢复后继续业务、Inno 卸载保留数据、绿色版 uninstall DryRun/取消/KeepData 数据保护（修复后回归）。
- 真实环境 **BLOCKED**：云端 AI Provider（无测试账号/Key）；GPU 推理（无 CUDA 版运行时）；外部 MySQL/PostgreSQL 实例（无服务）；Android/iOS 真机与真麦克风（无设备/无录音端点）；多机集群与 TLS（单机无第二节点）。这些项目不得用模拟结果写成 PASS。
- 本阶段仅做正式交付与部署验收，不启动独立代码审查、架构审查、安全审查，不合并 PR。