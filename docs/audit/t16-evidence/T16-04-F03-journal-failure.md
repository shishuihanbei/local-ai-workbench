# T16-04 F03：日志持续故障下的回滚安全性

## 1. 问题（T15 发现）

`journal_write_failed` 之后仍走自动回滚，而回滚本身也要写事务日志（`undo()` 写 `phase=undone`、`finish()` 写 `phase=done`）。磁盘持续故障时会出现：

- 回滚前/回滚中写日志再次失败；
- 旧实现无论回滚是否真的成功，都把状态写成“已回滚到旧版本”；
- 一个文件都没换时也去做“从备份恢复”，而备份恢复本身也要写状态/日志，等于在故障磁盘上做无意义的二次写入。

## 2. 调用链梳理（`JournalWriteError` 从产生到最终处理）

| 环节 | 位置 | 行为 |
| --- | --- | --- |
| 产生 | `update_journal.write()`（`:82-104`） | `.tmp` 写入 + `fsync` + `os.replace`，任何异常 → `log()` + `raise JournalWriteError` |
| 升级侧捕获 | `update_runner.main()` 的 `except`（`:436-540`） | 判断 `journal_write_failed`；读事务日志判断“是否换过文件”；决定“直接起旧版本”或“回滚” |
| 文件替换中止 | `apply_tree_transactional()`（`:267/286/295/307/312`） | 进入 swapping 前写失败即抛错，`root` 未动 |
| 回退侧 | `update_journal.undo()`（`:124-184`） | 先搬文件；`write(phase=undone)` 失败只记日志，**不让启动崩掉**，返回 `restored/removed/missing` |
| 恢复侧 | `update_journal.recover_incomplete()`（`:355-430`） | `phase=committed` 只收尾；`stash_missing` → `needs_manual`；成功后 `status=error/restored=True` |
| 状态写入 | `update_runner.write_status()` → `safe_status()`（`:44-72`） | 失败返回 `False`，`safe_status` 写 `apply.log`（不再静默） |

## 3. 修改（`backend/services/update_runner.py`）

### 3.1 状态写入失败必须留痕

```python
def write_status(...) -> bool:   # 成功 True
def safe_status(status, log_path, state, message, progress, extra=None) -> bool:
    ok = write_status(...)
    if not ok:
        log(log_path, f"状态文件写入失败（{state}）：{message}")
    return ok
```

`main()` 的成功/进度/失败/回滚分支全部改用 `safe_status`。

### 3.2 失败分支先判断“文件是否一个都没换”

```python
j_phase, j_swapped, j_current = ...   # journal.read(root)；读失败按未知
journal_file_exists = journal.journal_path(root).exists()
files_untouched = (j_phase in ("preparing","prepared") and not j_swapped and not j_current) \
                  or (not journal_file_exists and not j_swapped and not j_current)
```

- `not journal_file_exists` 覆盖“连 preparing 都写不进去”的情形；
- “日志存在但读不出来”**不**当成未动过文件（可能已经换了一半），仍走回滚。

### 3.3 未换过文件：跳过无效回滚，直接拉起旧版本

```python
if untouched:
    log(log_path, "程序文件未被替换，跳过回滚，直接启动旧版本")
    run_script(root, start...)            # 不碰 backup，不再写事务日志
    old = wait_health(port, "")
    safe_status(status, log_path, "error",
        f"升级在写事务日志时失败，程序文件未被替换（程序目录仍是旧版本 {old or '启动待确认'}）：{exc}。"
        "请检查 data/updates 的磁盘空间与写权限后重试升级。", 0,
        {... "restored": False, "files_untouched": True, "untouched": True ...})
```

启动旧版本也失败 → `needs_manual=True` + 三步人工指引（查磁盘/权限、手动执行 start、看 apply.log）。

### 3.4 已换过文件：回滚但只有真的健康才算“已回滚”

```python
old = wait_health(port, "")
safe_status(..., f"更新失败，已回滚到旧版本（{old}）：{exc}" if old else
                  f"更新失败，文件已恢复为旧版本，但旧版本没有确认启动：{exc}", 0,
            {... "restored": bool(old), "files_untouched": False ...})
```

回滚再失败 → `needs_manual=True`、`restored=False`、`journal_write_failed=True`、`manual_steps`（修磁盘/权限 → 重启让启动钩子自动挪回 → `apply_update.py --restore <备份>` 或重装旧版本）。

### 3.5 日志写成功但状态写失败：启动时补齐

`update_journal.py` 新增 `_reconcile_recovered_status()`：`phase=recovered` 且 `status` 不是 `error/done` 时补齐 `status=error/restored=True`，避免界面永远停在“正在替换程序文件”。`recover_incomplete()` 对 `phase=recovered` 走该函数（`:369-374`）。

## 4. 失败时点矩阵（本轮实测）

测试文件：`tests/test_t16_journal_failure_rollback.py`（4 条）、`tests/test_t14_upgrade_completion.py`（更新 1 条语义）。

| 时点 | 注入方式 | 期望 | 实测 |
| --- | --- | --- | --- |
| 写 `preparing` 失败 | t14 child `journal_fail_preparing` | 中止、旧树不动、`journal_write_failed` | PASS |
| 写 `swapping` 失败（已 prepared） | t14 child `journal_fail_swapping` | 旧树不动、`files_untouched/untouched=True`、**不从备份恢复**、旧版本重启、`restored=False` | PASS |
| 回滚期间 `rename` 失败 | t14 child `replace_fail` | 回滚到完整旧树、`restored=True` | PASS |
| 提交点写入失败（文件已换） | t16 child `main_commit_fail` | 回滚到旧版本、`restored=True`、`files_untouched=False`、`journal_write_failed=True`、journal `done+restored` | PASS |
| 恢复时日志**持续**写不进去 | t16 child `recover_log_fail` | 旧文件仍被挪回、journal 保持 `swapping`、`status=error/restored=True`、可继续恢复 | PASS |
| 日志恢复可写后再恢复 | t16 child `recover` | `phase=recovered`、文件不变、第二次 `action=none`（幂等） | PASS |
| `phase=recovered` + 状态缺失 | 手写日志 + `recover` | `status_reconciled`，`status=error/restored=True` | PASS |
| 状态文件不可写 | `safe_status` 指向“文件当目录”的路径 | 返回 `False`，`apply.log` 含“状态文件写入失败” | PASS |

## 5. 数据安全结论

- `data/` 目录在升级事务中始终不被替换（`apply_tree_transactional` 只处理 `should_copy()` 白名单，`data/**` 被 `PROTECTED` 排除）；本轮所有故障注入用例都断言 `data/marker.txt == "KEEP"`。
- 不出现“新旧混合 + 报告成功”：未换过文件时状态明确写“程序目录仍是旧版本”；回滚未确认健康时 `restored=False`；回滚失败一律 `needs_manual=True` + 诊断信息。
- 不会删除唯一可恢复版本：`undo()` 在 `stash_missing` 时保留 `swap-old` 并标 `needs_manual`；`restore_backup` 先把备份解到 `restore-*` 再换。

## 6. 结论

**F03：CLOSED。** 日志持续故障下：未换文件 → 不起回滚、直接跑旧版本并给出检查项；已换文件 → 回滚且只有健康应答才写 `restored=True`；回滚再失败 → `needs_manual` + 可执行恢复步骤；状态写入失败不再静默。T14 已验证的 `committed` 提交点、owner 身份、恢复幂等机制均未改动（对应测试全通过）。
