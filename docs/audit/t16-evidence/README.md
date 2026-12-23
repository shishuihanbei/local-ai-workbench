# T16 审查与修复证据（docs/audit/t16-evidence）

本目录是 **T16：T15 独立复核发现项定点修复与发布补证** 阶段的完整交付报告，原样归档，不改写正文。

## 基线

| 项 | 值 |
| --- | --- |
| 仓库 | `shishuihanbei/local-ai-workbench` |
| 功能分支 | `feat/t2-full-danger-20261217` |
| T16 修复提交（本目录的父提交） | `32fd8ba`（父 `6ffbb18`，tree `03900d93…`） |
| PR | #24，OPEN，未合并 |
| 全量非 E2E 测试 | 1686 passed / 80 skipped（T15 基线 1670 / 80） |
| CI | run `51083278466`，5/5 success |

## 报告清单

| 文件 | 用途 |
| --- | --- |
| `T16-01-baseline.md` | 开工基线核验：HEAD/父提交/tree/分支/`origin/main`/PR #24/CI，与任务书预期逐项比对 |
| `T16-02-F01-runtime-package.md` | F01：迁移包/分享包补齐 `update_journal.py`，含 `_runtime_files()` 调用面梳理与 fail-closed 改动 |
| `T16-03-F02-documentation.md` | F02：MySQL/PG 表述与 `database_admin.py` 实现逐条对照，列出原文与改后内容 |
| `T16-04-F03-journal-failure.md` | F03：日志持续故障下的回滚安全性，含 `JournalWriteError` 调用链与 8 个故障时点矩阵 |
| `T16-05-legacy-findings.md` | T13 遗留 F-04、F-06～F-09 逐项复核与裁决（含修复前后证据） |
| `T16-06-regression.md` | 回归：全量/定向/静态检查，测试数量增减逐项解释，相对 T15 基线 |
| `T16-07-package-verification.md` | 真实迁移包与分享包产物核验：大小、SHA256、清单、解包升级强杀恢复、幂等、再升级 |
| `T16-08-environment-boundaries.md` | 真实环境边界（BLOCKED / NOT_RUN / PARTIAL / NOT_APPLICABLE），未因软件修复升级 |
| `T16-09-git-pr-status.md` | 提交、推送路径（含 REST API 原因与处理）、远端回读、PR 状态、CI 结果 |
| `T16-10-final-summary.md` | 最终总结：各项状态、新增问题、准入判断、后续建议 |

## 结论

软件侧最终结论：`PASS_WITH_CONDITIONS`。F01、F02、F03、F-08、F-09 已 CLOSED；F-04（Medium）、F-06（Low）、F-07（Low）保持 STILL_OPEN 作为已知限制。PR #24 达到有条件合并准入但**未合并**；正式生产发布仍未达到（systemd、24h 长稳、真实断电等真实环境项仍 BLOCKED/NOT_RUN）。
