# 发布说明（T16 定点修复）

- 生成时间：2026-12-22（UTC+8）
- 分支：`feat/t2-full-danger-20261217`
- 版本号：**未冻结**（`backend/version.py` 仍为 0.21.12.0，正式发版时统一递增）
- 上游依据：T15 最终独立复核结论 `PASS_WITH_CONDITIONS`（条件项 T15-F01 / F02 / F03）

## 一、本版修复

| 编号 | 内容 | 影响面 |
| --- | --- | --- |
| F01 | **迁移包 / 分享包补齐 `update_journal.py`**：`backend/services/backup.py` 的 `APP_ROOT_FILES` 增加该文件，迁移包与分享包都带上；同时 `apply_tree_transactional` 在拿不到事务日志模块时**直接拒绝升级**，不再静默退化成“无日志替换” | 打包 / 迁移 / 自动升级 |
| F02 | **修正 MySQL / PostgreSQL 表述**：原文“无适配层”与代码不符。控制台「数据库中心」确有外部库连接适配（MySQL/MariaDB、PostgreSQL 连接测试与记录浏览）和 SQL 导出 / 一键复制能力，但**运行时主库仍只支持 SQLite**，且没有任何真实外部实例验收 | 文档（发布说明 / 运维手册） |
| F03 | **日志持续故障下的失败处理**：升级失败时先读事务日志判断“程序文件是否一个都没换”；确认未换过就跳过无效回滚、直接启动旧版本并给出准确的检查项；确实换过文件则照常回滚，但只有旧版本健康检查真的应答才写“已回滚”；回滚本身再失败时落 `needs_manual`，写明根因与恢复步骤（重启自动恢复 / `apply_update.py --restore` / 重装旧版本） | 自动升级 / 自动回滚 |
| F-08 | 文件下载改用统一路径守卫 `attachments.upload_file_path()`，与预览 / 删除 / 导出保持一致 | 附件下载 |
| F-09 | 附件落盘 `fsync` 后再原子改名（POSIX 另 fsync 目录项），断电场景不再出现“库里有记录、正式文件是空/半截” | 附件上传 |

## 二、升级与回滚行为（运维需知）

1. **迁移包部署的机器现在也能恢复**：包内根目录一定带 `update_journal.py`，`run.py` 启动钩子与 `data/updates/apply_update.py` 都能导入；升级被强杀后启动时会自动把旧文件挪回原位。
2. **缺 `update_journal.py` 会拒绝升级**：如果程序目录被手工裁剪过，升级会直接失败并提示“请用完整安装包 / 迁移包重新部署后再升级”，不会在无事务保护的情况下替换文件。
3. **日志目录不可写时**：若还没替换任何文件，升级失败后会自动重新启动旧版本，状态里给出 `files_untouched=true` 与检查项（`data/updates` 磁盘空间与写权限）；若已开始替换则照常回滚。
4. **回滚也失败时**：状态标记 `needs_manual=true` 并写入 `manual_steps`，服务保持停止，不会再出现“升级失败且回滚失败，请手动覆盖安装”这种没有诊断信息的提示。

## 三、真实环境验收边界（未因本轮软件修复改变）

**软件自动化测试通过 ≠ 全平台验收完成。** CI（Linux runner）只覆盖代码正确性。

| 项 | 状态 | 说明 |
| --- | --- | --- |
| Windows 10/11 x64 桌面 | 已完成（实测） | 真实 uvicorn + SQLite + SSE 进程级用例 |
| Linux（CI runner，非 systemd） | 已完成（CI） | 单元/集成/E2E 在 Ubuntu runner 上通过 |
| Linux systemd / 开机自启 / `ProtectSystem=full` | **BLOCKED** | 需要 PID1=systemd 的 root 宿主与重启验证 |
| Linux 24 小时长稳 | **NOT_RUN** | 仅有 6 小时采样，不可拼接 |
| macOS / NAS | **BLOCKED** | 无实机；`install-launchd.sh` 未在真机执行 |
| Docker 构建 | 已通过（历史 main） | 功能分支无容器证据 |
| Docker 真实部署 | **PARTIAL** | 仅镜像构建 + amd64 smoke |
| arm64 / Windows Server | **BLOCKED** | 无对应硬件（本机 Win10 专业版，非 Server SKU） |
| 真机语音 / 真实麦克风 | **BLOCKED** | 现有验收全部是 `SIMULATED_DEVICE` / `SIMULATED_MICROPHONE` |
| 移动端软键盘 / 真机布局 | **BLOCKED** | 模拟设备通过，真机未验 |
| MySQL / PostgreSQL 作为**运行时主库** | **NOT_APPLICABLE** | 主库只支持 SQLite；外部库连接/导出能力存在但未做真实实例验收 |
| 多机集群 | **BLOCKED** | 只有单机模拟 |
| 真实外部 Provider（云 API） | 未验证 | 无真实密钥 |
| 真实本地大模型（GGUF） | 未验证（本版） | 历史 T8 的 8B 证据不适用于本版 |

发布对外描述约束：

- 可以写“软件自动化测试通过（Linux CI + Windows 桌面实测）”。
- 不得写“全平台验收完成”“生产就绪”“已在 Linux 服务器 / NAS / macOS 上线”。
- 上表 BLOCKED / NOT_RUN / PARTIAL / NOT_APPLICABLE 必须原样保留。

## 四、仍未关闭的遗留项

| 编号 | 级别 | 状态 | 说明 |
| --- | --- | --- | --- |
| F-04 | Medium | **STILL_OPEN** | 强杀后遗留 `llama-server` 子进程无 Job Object / 无进程组；确认需真实 GGUF 运行时，本轮不改 |
| F-06 | Low | **STILL_OPEN** | `/api/system/info` 对任意登录用户返回配置；修复会改变该接口对普通用户的响应契约，需产品决策 |
| F-07 | Low | **STILL_OPEN** | 422 校验错误回显 `input`；修复会改变错误响应结构，需产品决策 |

F-08、F-09 已在本轮关闭（见第一节）。
