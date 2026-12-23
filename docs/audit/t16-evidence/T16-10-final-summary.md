# T16-10 最终总结（T15 发现项定点修复与发布补证）

## 1. 本轮做了什么

| 编号 | 来源 | 处理 |
| --- | --- | --- |
| **T15-F01** | 迁移包/分享包缺 `update_journal.py`，解包部署的机器升级被强杀后不能自愈 | **已修**：`backup.APP_ROOT_FILES` 纳入该文件（清单 248→249）；`update_runner.apply_tree_transactional` 缺模块时改为 fail-closed 拒绝替换；以真实迁移包解包部署做“强杀 → 启动钩子恢复 → 幂等 → 再升级”端到端验证 |
| **T15-F02** | 发布说明称 MySQL/PG “无适配层”，与 `database_admin.py` 事实不符 | **已修**：`docs/release-notes-t14.md` 改为“运行时主库只支持 SQLite；控制台具备外部库连接适配与 SQL 导出/一键复制，但不构成主库支持，无真实实例验收”；补“迁移包不含 `data/media`”；新增 `docs/release-notes-t16.md`；`CHANGELOG.md` 增 T16 段 |
| **T15-F03** | 日志持续故障下仍盲目回滚，可能二次写失败并虚报“已回滚” | **已修**：`write_status` 返回结果 + `safe_status` 失败落 `apply.log`；失败分支先判定“文件是否一个都没换”，未换则跳过回滚直接启动旧版本并如实标注；已换才回滚，且只有旧版本健康应答才写 `restored=True`；回滚再失败标 `needs_manual` + 三步恢复指引；`update_journal` 对 `phase=recovered` 补状态（`status_reconciled`） |
| **F-08** | 下载接口未复用统一路径守卫 | **已修 CLOSED**：改用 `attachments.upload_file_path(row)`，非法存储名 → `403 file_invalid` |
| **F-09** | 上传落盘无 fsync | **已修 CLOSED（机制级）**：`flush + fsync + os.replace`，POSIX 再 fsync 目录，失败清理不留半截文件 |
| **F-04 / F-06 / F-07** | T13 遗留，本轮复核 | 保持 **STILL_OPEN**，未擅自修改（理由见 T16-05） |

## 2. 逐项状态

| 项目 | 状态 | 依据 |
| --- | --- | --- |
| **F01** | **CLOSED** | `T16-02`、`T16-07`：真实迁移包 258 entries、manifest 257 files 含 `update_journal.py`、包内字节 sha256 与仓库一致（`4e572cf8…`）；解包副本强杀后 `run.py` 钩子恢复旧版本、`data/marker.txt=KEEP`、二次恢复 `action=none`、恢复后可正常升级 |
| **F02** | **CLOSED** | `T16-03`：逐条比对 `database_admin.py` 实现（存在连接测试与导出能力，但无主库集成、无真实实例验收），三处文档表述已对齐，无把“有适配”写成“已支持主库” |
| **F03** | **CLOSED** | `T16-04`：8 个故障时点全部 PASS（含“恢复时日志持续不可写→重启后日志可写→再恢复”），无数据丢失、无混合版本、无虚假成功，T14 的 committed/owner/幂等机制未改动 |
| **F-04** | **STILL_OPEN**（Medium） | `llama.py:245`、`:408-411` 无 JobObject / 进程组；修复需真实 GGUF 环境验收，本轮无该环境 |
| **F-06** | **STILL_OPEN**（Low） | `system.py:226` 用 `current_user` 返回 `_settings_payload`；修复必然改 `/api/system/info` 对普通用户的响应契约，超本轮授权 |
| **F-07** | **STILL_OPEN**（Low） | `main.py:422-424` 回显 `exc.errors()` 的 `input`；剥离即改 422 错误契约 |
| **F-08** | **CLOSED**（Low） | 403 路径与合法下载同用例覆盖 |
| **F-09** | **CLOSED**（Low，机制级） | fsync 调用点 + 失败清理 + 字节一致；**真实断电未测**，边界保留 |

## 3. 新增问题

| 等级 | 数量 | 说明 |
| --- | --- | --- |
| Critical | 0 | — |
| High | 0 | — |
| Medium | 0 | — |
| Low | 0 | — |
| Observation | 3 | O-1：迁移包不含 `reset-password.py`/`install.*` 等运维辅助脚本（既有打包策略，非升级事务链路，未改）；O-2：`github.com` git 协议被链路阻断，本轮推送走 REST API，API 侧产生 2 个不可达 commit 对象（`fb781df`、`ef65b1b`，不在任何 ref 上）；O-3：F-09 仅有机制级证据，真实断电注入无法在本机执行 |

## 4. 测试结果（修复前后）

| 套件 | T15 基线 | T16 | 差值 |
| --- | --- | --- | --- |
| 全量非 E2E（Windows 本地） | 1670 passed / 80 skipped | **1686 passed / 80 skipped / 664.74s / EXIT=0** | +16 passed，skip 不变 |
| 定向回归（28 文件） | — | **249 passed / 204.47s / EXIT=0** | 新增 |
| CI Linux test (3.10) | 1669 / 81 | **1685 passed / 81 skipped** | +16，skip 不变 |
| CI Linux test (3.12) | 1669 / 81 | **1685 passed / 81 skipped** | +16，skip 不变 |
| CI 全部 job | 5/5 success（`50959517778`） | **5/5 success（`51083278466`）**：frontend / test(3.10) / test(3.12) / e2e / mobile-voice | — |
| 静态检查 | — | js 17 文件 `node --check` 0 失败、`compileall` exit 0、`git diff --check` exit 0 | — |

新增 16 条全部为覆盖增强（7 打包 + 4 日志故障回滚 + 5 遗留修复）；两条既有断言按行为变更**收紧**（未删除断言、未扩大 skip、未屏蔽异常）。

## 5. 交付物核验（真实产物）

| 产物 | 大小 | SHA256 | 关键结论 |
| --- | --- | --- | --- |
| 迁移包 `workbench-migrate-20261222-222248-641fbe.zip` | 2,091,462 B | `fc0f426b407e9ad60fa95dc37f2cd2cba4750c671107ba9079452d30c2ff3a8a` | 258 entries；根目录含 `update_journal.py`；manifest 257 files 含该文件；字节与仓库一致 |
| 分享包 `workbench-share-20261222-222250-9ae8dd.zip` | 2,087,232 B | `8e3cb4961d5f5e9f41024ec51e13f5d5d7993bbfd86ba488e7bda0fb420e85fe` | 含 `update_journal.py`，不含数据库（设计如此） |

升级强杀恢复：`kill rc=9` → journal `phase=swapping`、README 已换新、requirements.txt 缺失、用户数据完好 → 部署副本自带 `run.py` 钩子恢复 → `phase=recovered`、两文件均还原、`restored=true`、`swap-old`/`prepare-*` 清理 → 二次 `action=none` → 再升级成功。

## 6. Git / PR / CI

```
本地 HEAD   32fd8bac02d57c09ba144df82ad186d8bbaf4a03
tree        03900d93a490c1bf49eee55228477e31bef8749a
parent      6ffbb1827394f47ba6ecf9cc80c55bd4cbe70c55
远端 ref    32fd8ba…（快进更新，force=false）
origin/main 55c115c（未动）
PR #24      state=open, merged=false, head=32fd8ba…, base=feat/confirm-danger-complete-20261217
CI          51083278466 → completed / success，5/5 job success
```

未合并、未关闭 PR、未改 PR 描述、未强推、未改写历史、未删除分支、未改 `main`、未改依赖文件。详见 `T16-09-git-pr-status.md`。

## 7. 真实环境边界（未升级）

| 项 | 状态 |
| --- | --- |
| Linux systemd 守护 / 开机自启 / `ProtectSystem=full` | **BLOCKED** |
| Linux 24 小时长稳 | **NOT_RUN** |
| macOS / NAS 实机 | **BLOCKED** |
| Docker 真实部署 | **PARTIAL**（保留原结论） |
| arm64 / Windows Server | **BLOCKED** |
| Android/iOS 真机、真麦克风 | **BLOCKED** |
| MySQL/PG 作为运行时主库 | **NOT_APPLICABLE** |
| 多机集群 | **BLOCKED** |
| 真实断电（F-09） | 未验证（仅机制级） |
| 真实 GGUF / llama.cpp（F-04） | 未验证 |

`CI 全绿` 只代表 Linux runner + Windows 桌面通过测试，**不等于**全平台安装验收。

## 8. 最终结论

- **软件侧最终审查结论：`PASS_WITH_CONDITIONS`**
  条件：① F-04（Medium）、F-06（Low）、F-07（Low）作为已知限制写入发布说明并在后续阶段处理；② F-09 的真实断电验证与 F-04 的真实 GGUF 验证列入后续真实环境阶段。
- **PR #24 合并准入建议：达到合并准入（有条件）**——代码、测试、CI 一致，F01/F02/F03/F-08/F-09 已关闭；上述三条 STILL_OPEN 均非安全失陷或数据破坏，不构成阻断，但必须在发布说明中保留。**本轮不合并 PR #24，等待用户指令。**
- **迁移包对外发布准入：达到（Windows 桌面 + 解包部署证据）**；跨平台安装（Linux/macOS/NAS）仍 BLOCKED，不得对外宣称全平台通过。
- **正式生产发布准入：未达到**——systemd 守护、24h 长稳、真实断电等真实环境项仍为 BLOCKED/NOT_RUN。
- **是否需要 T17 定点修复：需要（非阻断）**——建议下一阶段专门做 F-04（JobObject/进程组 + 真实 GGUF 验收）与 F-06/F-07（契约变更评审后实施），并补 Linux 实机与 24h 长稳。

本轮到此停止：不合并 PR、不发布版本、不改 PR 描述，等待下一步指令。
