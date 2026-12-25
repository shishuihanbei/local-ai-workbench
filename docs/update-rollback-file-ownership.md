# 升级 / 回滚的文件归属契约（T28）

本文回答一个问题：**升级后、回滚时，每一类文件该留还是该删？**
原则只有两句：**版本必须能真正回退到旧版本；任何情况下都不能误删用户数据。**

实现位置：`backend/services/update_runner.py`（文件事务）、`update_journal.py`（事务日志与启动恢复）。
本文与 `tests/test_t28_rollback_file_retention.py`、`tests/test_t28_kill_prune.py` 一一对应。

---

## 1. 文件分类

升级事务只处理**程序根目录的顶层条目**（`backend/`、`frontend/`、`run.py`、`VERSION.txt` 等），
并显式跳过 `PROTECTED` 集合与 `PROTECTED_SUFFIX` 后缀（见 `update_runner.py`）：

| 分类 | 典型路径 | 归属 | 回滚行为 |
| --- | --- | --- | --- |
| A 程序版本文件 | `backend/`、`frontend/`、`agent/`、`run.py`、`VERSION.txt`、`update_journal.py`、`README.md` 等顶层条目 | 版本绑定 | 按“备份清单”整体换回旧版本；逐字节恢复 |
| B 用户数据 | `data/`（数据库、会话、设置、上传/生成内容）、`downloads/` | 用户 | **永不进入事务**，不读不写不删 |
| C 运行时数据 | `models/`、`platforms/`、`.venv/`、日志、`*.db*`、`*.pid`、`*.port`、`*.tmp` | 运行环境 | 同上，事务跳过 |
| D 未知/冲突 | 程序根目录下不在备份清单、也不是本次升级新增的文件；用户改过的版本文件 | 不明 | **默认保留**，并在状态/日志里报告，绝不按文件名/时间猜测 |

`data/updates/` 属于事务自身的工作区（`prepare-*`、`swap-old/`、`update-transaction.json`），
由事务生命周期管理，不属于 A/B/C/D 任何一类。

## 2. 升级：记录“谁新增了什么”

交换阶段完成后，执行器把**升级前不存在、由更新包新增**的顶层条目写进事务日志：

```json
{
  "phase": "swapped",
  "upgrade_created": ["T24-DRILL-UPGRADE.txt"],
  "upgrade_digests": {"T24-DRILL-UPGRADE.txt": "<sha256>"},
  "upgrade_created_at": 1798100877.05
}
```

- `upgrade_created`：升级前该路径不存在 ⇒ 这个条目只可能来自更新包（用户文件若同名，会在交换时被覆盖，不会进入该清单）。
- `upgrade_digests`：条目内容的稳定摘要（文件=SHA-256；目录=“相对路径+大小+内容哈希”树摘要）。
- 升级 `journal.finish()` 后日志保留为 `phase=done`，作为下一次回滚的归属证据。

## 3. 回滚：只删“有证据 + 未被改动”的新增条目

回滚先按备份清单把旧版本文件换回原位，然后处理“上次升级新增、备份里没有”的顶层条目，规则是三条同时满足才移除：

1. 在上次升级的 `upgrade_created` 里；
2. 不在本次回滚的备份清单里（旧版本本来就没有它）；
3. 当前摘要 == `upgrade_digests` 记录的摘要（升级后没人改过）。

处理方式与主交换一致：先写 `current=<name>` → rename 进 `swap-old/<name>` → 追加进 `swapped`/`pruned`。
因此：

- 回滚中途被强杀 → 启动恢复 `undo()` 把这次回滚整体撤销，被移出的条目原样挪回，程序回到回滚前的版本；
- 回滚失败（健康检查不符）→ 同一 `undo()` 路径；
- 回滚过了提交点 → 只收尾，`swap-old` 被清理，新增条目确定消失。

不满足条件的条目**保留并报告**（`pruned_kept`，同时写进控制台状态 `rollback_kept`）：

| 情况 | 处理 | 报告原因 |
| --- | --- | --- |
| 用户升级后改过该文件（摘要不符） | 保留 | `modified` |
| T28 之前的老日志只有 `created`、没有摘要 | 保留 | `unknown_provenance` |
| 用户已经自己删掉了 | 跳过 | 不记录 |
| 摘要计算失败（权限/占用） | 保留 | `digest_failed` |
| 没有事务日志（例如手工替换过程序文件） | 全部保留 | 无 |

## 4. 逐条回答任务书第三节的问题

1. **旧版本原有、升级被覆盖的程序文件**：回滚按备份逐字节恢复（顶层目录整体换位）。
2. **新版本新增的程序文件**：有归属证据且未被改动 → 移除；否则保留（见第 3 节）。
3. **用户升级后新建的文件**：不在 `upgrade_created` 里 → 永不触碰。
4. **新版本新增的用户数据目录**：`data/` 下的一切都不在事务范围，保留。
5. **新版本新增的运行时数据**：`models/`、日志、`*.db*` 等被 `PROTECTED` 跳过，保留。
6. **新版本文件被用户修改**：摘要不符 → 保留，控制台/日志可见。
7. **新增文件与用户已有文件路径冲突**：升级交换时旧文件先进 `swap-old`，用户内容可回滚恢复；若用户在该路径上新建了文件且升级也新增同名条目（同名不可能同时成立），回滚撤销时若发现同名路径被重新占用，`undo()` 保留现场并转人工（`needs_manual`），不覆盖。
8. **升级中途强杀**：靠 `update-transaction.json` 的 `phase/swapped/current/created` + `swap-old` 恢复旧版本（T13/T14/T23 已有能力，本轮未改）。
9. **回滚中途强杀**：`operation=rollback` + `swapped`/`pruned` 让启动恢复撤销这次回滚，回到回滚前版本（T24-02 + 本轮新增 `pruned` 恢复）。
10. **回滚后重启如何证明旧版本完整、用户数据未丢**：`VERSION.txt`/`backend/version.py` 降回目标版本、程序文件逐字节等于备份、`data/` 与 `downloads/` 文件数与哈希不变、`PRAGMA integrity_check` 通过、服务 health 返回旧版本（见 T28-07/09 证据）。

## 5. 明确的边界（本轮不做）

- **程序目录内部的用户改动**（例如用户手工往 `backend/` 里放文件）会随目录整体换位消失。程序目录属于版本绑定区域，用户数据应放 `data/`；这是既有语义，不在本轮改动范围。
- **T28 之前完成的升级**没有摘要证据，回滚只会报告 `unknown_provenance` 并保留文件；升级一次到本版本后，后续回滚才会完全按契约清理。
- 备份/恢复（`data/` 内数据）与升级事务是两套机制；本轮未改备份恢复语义。
- Windows 上并发读取 `update-transaction.json` 可能让 `os.replace` 短暂失败（`JournalWriteError`），此时升级/回滚会安全中止而不是继续替换；控制台只读 `status.json`，不读事务日志。
