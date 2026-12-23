# T16-01 基线核验

- 生成时间：2026-12-22（UTC+8）
- 仓库：`shishuihanbei/local-ai-workbench`（私有）
- 本地工作副本：`D:\nasbsdp\t2-full-danger-impl`
- 目标分支：`feat/t2-full-danger-20261217`（PR #24 头分支，**不合并**）

## 1. Git 状态（本轮开工时实测）

| 项 | 实测值 |
| --- | --- |
| 当前分支 | `feat/t2-full-danger-20261217` |
| HEAD | `6ffbb1827394f47ba6ecf9cc80c55bd4cbe70c55` |
| HEAD 父提交 | `3918e979fda59b70684156f50635ce65d8436d1c` |
| HEAD tree | `dc07bfccadad5e516b4d321d3b2ff7fe74aba610` |
| HEAD author | `shishuihanbei <255824885+shishuihanbei@users.noreply.github.com>` 1797908570 +0800 |
| 上游跟踪 | `origin/feat/t2-full-danger-20261217` = `6ffbb18` |
| `origin/main` | `55c115c99d3f88c575c08468b3e6a0e8cfb6c5be` |
| 工作区（开工时） | `git status --porcelain` 0 行（干净） |

T16 任务书给出的预期基线（HEAD=`6ffbb18`、父=`3918e97`、`origin/main`=`55c115c`）与实际**完全一致**，无偏差。

## 2. PR #24（gh api 回读）

| 项 | 值 |
| --- | --- |
| state | `open` |
| merged | `false` |
| head | `6ffbb1827394f47ba6ecf9cc80c55bd4cbe70c55` |
| base | `feat/confirm-danger-complete-20261217` |
| commits | 38 |
| changed_files | 171 |
| updated_at | `2026-12-22T03:15:49Z` |

## 3. CI（分支 head 上的 check-runs）

| job | 状态 | 结论 |
| --- | --- | --- |
| frontend | completed | success |
| mobile-voice | completed | success |
| test (3.10) | completed | success |
| test (3.12) | completed | success |
| e2e | completed | success |

即 T14 记录的 run `50959517778`：5/5 success，head 仍是 `6ffbb18`，说明开工时没有别人推过新提交。

## 4. T15 复核结论（本轮比较基准）

| 项 | 值 |
| --- | --- |
| T15 最终结论 | `PASS_WITH_CONDITIONS` |
| T15 条件项 | T15-F01（Medium）、T15-F02（Low）、T15-F03（Low） |
| T15 全量非 E2E | 1670 passed / 80 skipped（687.57s） |
| T15 异步 53 条 | 53 passed / 0 skipped |
| T15 结论文件 | `D:\nasbsdp\ui03\t15-evidence\t15-final-review.md` |

## 5. 运行环境

| 项 | 值 |
| --- | --- |
| OS | Windows 10/11 x64（`os.name=nt`） |
| 测试解释器 | `D:\nasbsdp\.venvs\.venv-test\Scripts\python.exe`（Python 3.12、pytest 8.3.4、pytest-asyncio 0.24.0） |
| pytest 配置 | 仅 `pytest.ini`（`asyncio_mode=strict`、`testpaths=tests`），无 setup.cfg/pyproject/tox.ini |
| 代理 | mihomo + WARP，mixed-port `127.0.0.1:7892`；`api.github.com` 可达，`github.com` 的 git over HTTPS 被 TLS 阻断 |

## 6. 本轮改动前的“未解释变更”检查

开工时工作区干净；T16 的改动全部由本轮产生（见 `T16-09-git-pr-status.md` 的变更清单）。不存在需要停止审查的既存脏状态。

## 7. 环境边界（沿用，不因本轮修复改变）

Linux systemd/自启/`ProtectSystem=full`、macOS/NAS、arm64、Windows Server、Android/iOS 真机与真麦克风、多机集群 = **BLOCKED**；Linux 24h 长稳 = **NOT_RUN**；Docker 真实部署 = **PARTIAL**；MySQL/PG 作为运行时主库 = **NOT_APPLICABLE**。详见 `T16-08-environment-boundaries.md`。
