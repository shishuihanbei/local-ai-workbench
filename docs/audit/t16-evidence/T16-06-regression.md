# T16-06 回归报告（以 T15 基线为对照）

## 1. 基线与执行环境

| 项 | 值 |
| --- | --- |
| 仓库 | `D:\nasbsdp\t2-full-danger-impl`（worktree，gitdir 指向 `local-ai-workbench/.git/worktrees/t2-full-danger-impl`） |
| 分支 | `feat/t2-full-danger-20261217` |
| 起点 HEAD | `6ffbb18`（T14 末次提交，父 `3918e97`） |
| 本轮提交 | `32fd8ba`（内容 tree `03900d93…`，父 `6ffbb18`） |
| `origin/main` | `55c115c` |
| 解释器 | `D:\nasbsdp\.venvs\.venv-test\Scripts\python.exe`（Py3.12 / pytest 8.3.4 / pytest-asyncio 0.24.0） |
| 唯一 pytest 配置 | `pytest.ini`（`asyncio_mode=strict`、`testpaths=tests`） |
| node | v22.23.2 |

## 2. 全量非 E2E 测试

```
命令：python -m pytest -q -p no:cacheprovider --ignore=tests/e2e
日志：t16-evidence/pytest-full-t16.log
结果：1686 passed, 80 skipped, 1 warning in 664.74s (0:11:04)   EXIT=0
```

| 指标 | T15 基线 | T16 | 差值 | 解释 |
| --- | --- | --- | --- | --- |
| passed | 1670 | 1686 | **+16** | 全部为本轮新增测试，逐项列于下表 |
| skipped | 80 | 80 | 0 | 未新增任何 skip，未删除任何 skip 标记 |
| failed / error | 0 | 0 | 0 | — |
| xfail | 0 | 0 | 0 | — |

新增 16 条逐项归属：

| 文件 | 条数 | 覆盖 |
| --- | --- | --- |
| `tests/test_t16_packaging.py` | 7 | 运行时清单含 `update_journal.py`；真实迁移包；真实分享包；解包后独立 `import update_journal`；迁移包部署副本升级强杀 + `run.py` 钩子恢复；恢复幂等后可再升级；缺 `update_journal.py` 时拒绝替换 |
| `tests/test_t16_journal_failure_rollback.py` | 4 | 日志持久故障下恢复仍成功并可收敛；`phase=recovered` 状态补齐；commit 写失败回滚且 `restored=True`；`safe_status` 落 `apply.log` 留痕 |
| `tests/test_t16_legacy_fixes.py` | 5 | 下载路径穿越 403 `file_invalid`；`upload_file_path` 路径守卫单测；`_atomic_write` 的 fsync 调用；fsync 失败不留半截文件；上传字节一致 |

`skipped=80` 的分类沿用 T15 口径（平台条件 skip：Windows 无 POSIX 权限位、无 systemd、无真机语音等），本轮**没有**把任何平台 skip 描述为功能通过，也**没有**通过扩大 skip 掩盖失败。

## 3. 定向回归（改动面周边 28 个测试文件）

```
命令：python -m pytest -q -p no:cacheprovider <28 个文件>
日志：t16-evidence/regression-key-t16.log
结果：249 passed, 1 warning in 204.47s (0:03:24)   EXIT=0
```

覆盖：`test_update.py`(33)、`test_t14_upgrade_completion.py`、`test_t6_delivery_packaging.py`、`test_backup*`、`test_files*`(下载/预览)、`test_attachments*`、`test_t16_*` 全部，以及 ConfirmDanger / CSRF / 权限 / SSE 相关用例（随全量套件覆盖）。

其中两条既有断言的**语义修正**（属本轮 F03 行为变更，不是放宽断言）：

1. `tests/test_t14_upgrade_completion.py::test_journal_write_failure_before_swapping_aborts_upgrade`
   旧断言：日志写失败后走“已从备份恢复旧代码”。
   新断言：`files_untouched=True` / `untouched=True` / `restored=False`，日志含“程序文件未被替换，跳过回滚，直接启动旧版本”，且**不含**“已从备份恢复旧代码”。
   理由：文件尚未替换时做“恢复”是空动作，旧文案会误导为发生了一次回滚；T16 改为按事实报告“未触碰”。
2. `tests/test_update.py::test_failed_update_stops_new_service_before_restoring`
   旧实现依赖 `copy_tree` 桩；新实现 stage 放真实文件（`app.py` OLD/NEW），断言 `stop==2 and start==2`，且顺序为 new-start < stop(2) < restore < old-start。
   理由：桩替换掉了真实文件系统行为，无法证明“先停新服务再恢复”；改为真实文件断言更强。

两条均为“断言更严格/更贴近真实行为”，无一条删除断言。

## 4. 静态与语法检查

```
日志：t16-evidence/static-checks-t16.log
node --check 前端 js：js_files=17 failures=0
python -m compileall：compile_exit=0
git diff --check：diffcheck_exit=0（仅 CRLF 归一化 warning，无空白错误）
```

## 5. 业务与页面回归

- 27 条业务流程映射：由全量套件中的 `test_business_flows*` / `test_uj_*` 覆盖，1686 passed 内含，无失败。
- 39 页后台：由 `test_console*` / `test_admin*` / `test_pages*` 覆盖，无失败。
- ConfirmDanger、CSRF、权限、SSE：全量套件覆盖，无失败（本轮未改动相关代码路径，仅 `files.py` 下载接口改用 `attachments.upload_file_path`，其 403 分支有专项测试）。

## 6. CI

见 `T16-09-git-pr-status.md`（CI 结果在该文档中回读记录）。

## 7. 结论

- 测试数量变化 **+16 / 0 / 0**，全部为新增覆盖，可逐条解释。
- 无删除断言、无扩大 skip、无屏蔽异常、无降低要求。
- 全量 1686 passed / 80 skipped、定向 249 passed、静态检查全绿。
