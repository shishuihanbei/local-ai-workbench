# 发布说明（T14 候选版本）

- 生成时间：2026-12-22（UTC+8）
- 分支：`feat/t2-full-danger-20261217`
- 版本号：**未冻结**（`backend/version.py` 仍为 0.21.12.0，正式发版时统一递增）
- 关联审查：T13 独立审查结论 `PASS_WITH_CONDITIONS`，本说明对应放行条件 **C-5（恢复边界）** 与 **C-6（环境验收边界）**

## 一、本版修复

| 编号 | 内容 | 影响面 |
| --- | --- | --- |
| C-1 | 升级事务引入 **committed 提交点**：新服务健康检查通过后先落提交点，再写成功状态与收尾；提交点之后被强杀只收尾、**不回退** | 自动升级 |
| C-2 | 事务日志记录持有者 **进程启动时间戳**（Windows `GetProcessTimes` / Linux `/proc/<pid>/stat`），PID 复用不再把事务冻结为“进行中” | 自动升级恢复 |
| C-3 | 事务日志写入失败改为**显式失败**（`JournalWriteError`）：进入替换前写不进去就中止升级，状态标 `journal_write_failed`，不再“日志没落盘但文件继续换” | 自动升级 |
| C-4 | 测试依赖补 `pytest-asyncio`，**53 条异步用例真正执行**（此前被静默跳过） | 测试与 CI |
| C-5 | 备份/恢复范围与文档对齐：数据库备份**不含**附件与媒体 | 文档 |
| C-6 | 发布说明列出真实环境验收缺口，CI 全绿 ≠ 全平台验收 | 文档 |

## 二、备份与恢复的范围（C-5）

**明确结论：数据库备份不是业务文件备份。**

| 能恢复 | 不能恢复 |
| --- | --- |
| `workbench.db`（用户、会话、知识库元数据、任务记录、权限等） | `data/uploads`（用户上传的附件本体） |
| `secret.key`（会话签名密钥） | `data/audio`（语音/合成产物） |
| `config.json`（站点与模型配置） | `data/exports`（导出文件） |
| `auth_providers.json`（登录方式配置） | `data/media`（媒体素材） |
| | `models/`（模型权重，需重新下载或手动复制） |

- 恢复接口（`POST /api/danger/execute` 的 `system.restore`）只覆盖数据库与三个配置文件，成功后返回 `restart_required: true`。
- 恢复前系统会自动生成 `pre-restore-<时间>.zip` 安全备份；失败会回滚数据库与配置。
- 需要“连附件一起搬”的场景，请使用**整机迁移包**（含 `uploads/audio/exports`；**不含** `data/media`，需要时请手动复制该目录），或手动复制上述目录。
- 详细步骤与告警见 `docs/deployment-runbook.md` 第 7、8 节。

## 三、真实环境验收边界（C-6）

**软件自动化测试通过 ≠ 全平台验收完成。** CI（Linux runner）只覆盖代码正确性，不代表下列平台可用。

| 项 | 状态 | 说明 / 还缺什么 |
| --- | --- | --- |
| Windows 10/11 x64 桌面 | **已完成（实测）** | 真实 uvicorn + SQLite + SSE 进程级用例在 Windows 10 19045 上通过 |
| Linux（CI runner，非 systemd） | **已完成（CI）** | 单元/集成/E2E 在 Ubuntu runner 上通过 |
| Linux systemd 服务管理 | **BLOCKED** | 需要 PID1=systemd 的 root 宿主；容器内无法验证 |
| Linux 开机自启 | **BLOCKED** | 同上，且需要重启验证 |
| `ProtectSystem=full` | **BLOCKED** | `systemd-analyze security` 需要真实 systemd |
| Linux 24 小时长稳 | **NOT_RUN** | 仅有 6 小时采样（不可拼接成 24h） |
| macOS | **BLOCKED** | 无 macOS 设备；`install-launchd.sh` 未在真机执行 |
| NAS（群晖等） | **BLOCKED** | 无 NAS 设备 |
| Docker 构建 | **已通过（历史 main）** | `docker.yml` 仅在 main/v* 触发，功能分支无容器证据 |
| Docker 真实部署 | **PARTIAL** | 只有镜像构建与 amd64 smoke，无真实宿主 + 卷/反代部署 |
| arm64 | **BLOCKED** | 只有构建产物，无 arm64 硬件运行 |
| Windows Server | **BLOCKED** | 本机是 Windows 10 专业版（10.0.19045），非 Server SKU |
| 真机语音 / 真实麦克风 | **BLOCKED** | 现有验收全部是 `SIMULATED_DEVICE` / `SIMULATED_MICROPHONE` |
| 移动端软键盘 / 真机布局 | **BLOCKED** | 模拟设备通过，真机未验 |
| MySQL / PostgreSQL | **NOT_APPLICABLE** | 运行时主库**只支持 SQLite**（`data/workbench.db`）。控制台「数据库中心」具备**外部库连接适配**（MySQL/MariaDB、PostgreSQL 连接测试与记录浏览）和**SQL 导出/一键复制**能力，但这些**不构成运行时主库支持**：本机无外部实例、无真实连接与迁移验收，导入导出也未做跨库兼容验证。不得把 SQLite 结果写成 MySQL/PG 通过 |
| 多机集群 | **BLOCKED** | 只有单机模拟（discovery/TLS/分片需第二台机器） |
| 真实外部 Provider（云 API） | **未验证** | 未配置真实密钥 |
| 真实本地大模型（GGUF） | **未验证（本版）** | 历史 T8 的 8B 证据不适用于本版结论 |

发布对外描述要求：

- 可以写“软件自动化测试通过（Linux CI + Windows 桌面实测）”。
- 不得写“全平台验收完成”“生产就绪”“已在 Linux 服务器 / NAS / macOS 上线”。
- 上述 BLOCKED / NOT_RUN / PARTIAL 项必须原样保留在发布说明中。

## 四、升级与回滚行为变化（运维需知）

1. 升级成功的判定点是**新服务健康检查通过 + committed 日志落盘**；此后即使执行器被杀，下次启动也只会收尾，不会退回旧版本。
2. 若升级日志停在 `committed`，启动日志会出现 `[update-recovery] completed`，状态页显示“升级已完成（收尾阶段被中断，已自动收尾）”。
3. 若日志写入失败，升级会**在替换文件前中止**，状态页显示 `journal_write_failed`，控制台提示事务日志写入失败；此时不会出现半新半旧的程序目录。
4. 手工回滚仍可用 `data/updates/apply_update.py --restore <更新前备份>`；该路径同样走事务替换。
