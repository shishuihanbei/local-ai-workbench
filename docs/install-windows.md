# Windows 安装

适用 Windows 10/11（64 位）。完整运维（配置、Provider、备份恢复、升级回滚、故障排查、日志、卸载、迁移、安全）见 [正式部署与运行维护手册](deployment-runbook.md)。

## 1. 准备 Python

需要 **Python 3.10–3.13**，推荐 3.12（图片 OCR 组件支持 3.10–3.13）。

- 从 [python.org](https://www.python.org/downloads/windows/) 下载 3.12 安装包。
- 安装时勾选 **Add python.exe to PATH**。
- 验证：

```powershell
python --version
```

启动脚本会优先找 3.12、3.11、3.10；只找到 3.13 也能启动，但 OCR 组件不可用。

## 2. 安装或解压

任选一种正式交付形式：

### 2.1 Windows 安装器（推荐普通用户）

双击 `LocalAIWorkbench-<版本>-setup.exe`：
- 默认装到当前用户目录 `%LOCALAPPDATA%\Local AI Workbench`，无需管理员权限；
- 默认创建开始菜单快捷方式，桌面图标和开机自启可在向导里勾选；
- 装完直接启动，第一次会创建 `.venv` 并安装依赖（需要几分钟，取决于网速）。

静默安装（批量/脚本）：

```powershell
Start-Process .\LocalAIWorkbench-0.21.12.0-setup.exe -Wait -ArgumentList @(
  '/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART','/DIR=D:\LocalAI\workbench'
)
```

### 2.2 绿色版 zip

把 `LocalAIWorkbench-<版本>-win-x64.zip` 解压到普通目录（例如 `D:\LocalAI\workbench`），不要直接在压缩包内运行：

```powershell
# 可选：核对 SHA256，与 .sha256 文件中的值一致
Get-FileHash .\LocalAIWorkbench-0.21.12.0-win-x64.zip -Algorithm SHA256
```

建议不要放 `C:\Program Files`、OneDrive 同步目录或含中文的深层路径，避免权限和编码问题。普通目录可以含空格。

### 2.3 源码运行

`git clone` 仓库到普通目录（例如 `D:\LocalAI\workbench`），后续步骤与绿色版相同。

## 3. 一键启动

- 安装器：双击桌面“本地 AI 工作台”或安装目录 `start.bat`。
- 绿色版：双击 `首次安装并启动.bat`（内部调用 `start.ps1`）。

首次启动会自动：
1. 创建 `data/`、日志和上传目录；
2. 创建 `.venv`；
3. 安装 `requirements.txt` 与 `requirements-ocr.txt`（OCR 安装失败只提示，不影响其他功能）；
4. 后台启动服务并等待健康检查通过；
5. 打开 `http://127.0.0.1:9100/`，首次正常启动还会在桌面创建 `AI 工作台.wbapp` 入口（右键可打开前台/控制台）。

命令行也可以：

```powershell
.\start.ps1                  # 后台启动并打开浏览器
.\start.ps1 -NoBrowser       # 不打开浏览器
.\start.ps1 -Foreground      # 前台运行，便于看日志
.\start.ps1 -Port 9200       # 换端口（写入 data\workbench.port）
.\start.ps1 -HostAddr 127.0.0.1   # 只允许本机访问（默认 0.0.0.0 允许局域网）
```

## 4. 首次配置

1. 打开 `http://127.0.0.1:9100/`（或你指定的端口）。
2. 数据库为空时，页面提示初始化管理员，设置账号和强密码（8–128 位，至少含大写/小写/数字/符号三类，且不能与用户名相同）。
3. 登录后进入 `http://127.0.0.1:9100/console/`。
4. 在「供应商」/「模型」页接入模型（本地 llama.cpp / Ollama / LM Studio / vLLM 或云端 OpenAI 兼容服务）。

## 5. 局域网访问

启动脚本默认监听 `0.0.0.0:9100`，同一局域网的设备可以访问：

```text
http://<这台电脑的局域网 IP>:9100/
```

Windows 防火墙首次会弹提示，选择 **专用网络** 允许。只在自己信任的网络里开放；公网访问前先看 [安全部署](security.md) 与手册第 15 节；仅本机使用请设置 `-HostAddr 127.0.0.1`。

## 6. 开机自启（可选）

最省事：安装器向导勾选开机自启，或打开管理控制台 →「部署」页操作；脚本会写入当前用户启动文件夹，登录后隐藏窗口后台启动，不再弹浏览器。

桌面入口：第一次正常启动后桌面生成一个 `AI 工作台.wbapp`（双击打开前台，右键可打开前台/管理控制台，不再生成旧的 `.url` 双图标）。图标被删了可在控制台「部署」页重建，或执行 `open.ps1`。

手动配置时可用任务计划程序：
- 触发器：登录时
- 操作：启动程序 `powershell.exe`
- 参数：`-NoProfile -ExecutionPolicy Bypass -File "D:\LocalAI\workbench\start.ps1" -NoBrowser`
- 起始于：`D:\LocalAI\workbench`

## 7. 停止、重启、升级与回滚

```powershell
.\stop.ps1       # 或 stop.bat
.\restart.ps1    # 或 restart.bat
```

升级（两种方式都保留 `data/`、`models/`、`.venv`，升级前建议先做整库备份）：

1. **一键更新（推荐）**：控制台「部署 → 版本更新」点更新；或命令行运行 `.\update.bat` / `.\update.bat --auto`。失败会自动恢复旧代码并重启旧版本。
2. **手动升级**：先 `.\stop.ps1` → 备份 `data/` → 解压新版程序文件覆盖旧目录（保留 `data/`、`models/`、`platforms/`、`.venv/`）→ `.\start.ps1`，启动时自动迁移数据库（当前 schema 最新 47）。

回滚：
- `.\update.bat --list` 查看更新前代码备份；`.\update.bat --restore`（或 `--restore <备份文件名>`）按提示确认回滚；数据不动。
- 手动回滚：停服务 → 用旧版程序文件/整机备份覆盖 → 启动验证；若数据库已迁移导致旧版打不开，用升级前整库备份按手册第 8 节恢复（ConfirmDanger 或离线覆盖）。

## 8. 备份与恢复

- 控制台「备份迁移」→ 一键整库备份：包含 `workbench.db`、`config.json`、`secret.key`、`auth_providers.json`、`manifest.json`；**不包含** `uploads/audio/exports/media`、模型和日志。
- 恢复必须走页面内的确认流程（上传暂存 → 预览 → 输入确认短语 **`恢复数据`** → 执行）；旧的 `POST /api/system/restore` 直传已关闭（409）。恢复前系统自动生成 `pre-restore-*.zip` 安全备份，恢复后需重启服务。
- 整机迁移包包含程序 + 数据库/配置 + `uploads/audio/exports`，不含模型/`.venv`/日志/media，换机时按需另拷。

## 9. 卸载

- **安装器安装的版本**：Windows「设置 → 应用」或开始菜单「卸载 本地 AI 工作台」/`unins000.exe`。卸载会停服务，删除程序、`.venv`、`data\cache`、`data\logs`、桌面/开始菜单快捷方式、桌面 `.wbapp` 与 `.wbapp` 注册表类型；**保留 `data\workbench.db`、`secret.key`、`config.json`、`uploads`、`backups`、`models\`、`downloads\`**，重装后数据还在。
- **绿色版/整机卸载脚本**：`.\uninstall.bat -DryRun` 只看清单；`.\uninstall.bat` 需手动输入 `UNINSTALL` 才执行；加 `-KeepData` 保留整个 `data\`，加 `-KeepModels` 保留模型，两者都加只删程序。**不加参数会删 data 和 models**，执行前请先备份。`-DryRun`、取消确认、`-KeepData`/`-KeepModels` 不会删除卸载脚本或保留的数据（T6 修复并实测）。

更多细节见 [部署与运行维护手册](deployment-runbook.md)。

## 常见问题

| 现象 | 处理 |
| --- | --- |
| 提示找不到 Python | 安装 3.12 并勾选 PATH，或 `.\start.ps1 -PythonExe "C:\Python312\python.exe"` |
| 端口被占用 | `.\start.ps1 -Port 9200` |
| 页面打不开 | 看 `data\logs\start-9100.err` 和 `data\logs\app.log`，再 `.\stop.ps1` 后重启 |
| 依赖安装很慢 | 设置 `PIP_INDEX_URL` 为国内镜像后重新启动 |
| 杀毒软件拦截 | 将项目目录加入信任；脚本只在本机建 venv 和启动 Python |
| 忘记管理员密码 | 停机后运行 `reset-password.bat`（先自动备份数据库） |
| 想恢复旧数据 | 停服务，按手册第 8 节用整库备份恢复或离线覆盖 `data/`，再启动 |