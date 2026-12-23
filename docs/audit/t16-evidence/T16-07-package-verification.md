# T16-07 迁移包 / 分享包真实产物核验

本文件只记录**真实生成的交付产物**上的证据，不以单元测试替代。

脚本：`D:\nasbsdp\ui03\t16-audit\verify_f01_package.py`
日志：`t16-evidence/f01-package-verification.log`（`EXIT=0`，末行 `DONE`）
隔离数据目录：`WORKBENCH_DATA=D:\nasbsdp\ui03\t16-evidence\data-sandbox`（不触碰真实 `data/`）

## 1. 运行时清单

```
count: 249
has update_journal.py: True
```

T15 时为 248 且不含该文件；本轮 +1 命中。

## 2. 真实迁移包

| 项 | 值 |
| --- | --- |
| 路径 | `data-sandbox\migrations\workbench-migrate-20261222-222248-641fbe.zip` |
| 大小 | 2,091,462 B |
| SHA256 | `fc0f426b407e9ad60fa95dc37f2cd2cba4750c671107ba9079452d30c2ff3a8a` |
| entries | **258** |
| 顶层条目 | `README.md, backend, data, frontend, migrate.ps1, migrate.sh, migration-manifest.json, requirements.txt, restart.bat/ps1/sh, run.py, start.bat/ps1/sh, stop.bat/ps1/sh, update_journal.py, 一键迁移-双击我.bat, 迁移说明.txt` |
| `update_journal.py` 存在 | **True，位于包根（与 `run.py` 同级，正是 `run.py` 钩子与 `apply_update.py` 期望的位置）** |
| manifest | `workbench-migration`，`files: 257`，`has update_journal.py: True` |

字节一致性（证明不是空壳或占位文件）：

```
repo sha256:     4e572cf89fd9e50bc8a1626c854ef8807f4146bc70be3eb8f80187724956ee97
packaged sha256: 4e572cf89fd9e50bc8a1626c854ef8807f4146bc70be3eb8f80187724956ee97
```

## 3. 真实分享包

| 项 | 值 |
| --- | --- |
| 路径 | `data-sandbox\shares\workbench-share-20261222-222250-9ae8dd.zip` |
| 大小 | 2,087,232 B |
| SHA256 | `8e3cb4961d5f5e9f41024ec51e13f5d5d7993bbfd86ba488e7bda0fb420e85fe` |
| `has update_journal.py` | **True** |
| `has database` | False（分享包按设计不含 `data/workbench.db`） |

## 4. 迁移包部署副本上的在线升级强杀 → 启动恢复

部署副本：`D:\nasbsdp\ui03\t16-evidence\pkg-migration`（迁移包解包结果，含 `data/updates/`）。

### 4.1 升级关键阶段强杀

```
子进程：tests/t16_upgrade_child.py swap_kill  T16_KILL_AFTER=3
kill rc: 9   (真实子进程被 SIGKILL/终止)
journal phase: swapping
  swapped: ['README.md']   current: 'requirements.txt'
after kill README.md: 'NEW-README\n'          ← 已换成新内容
after kill requirements.txt exists: False     ← 已被移走，尚未落新文件（半换状态）
data/marker.txt: KEEP                         ← 用户数据未受影响
```

即：程序目录处于“半新半旧”的名副其实的中断态，正是 T15 指出“缺 `update_journal.py` 就无法自愈”的场景。

### 4.2 用部署副本自带的 `run.py` 启动钩子恢复

```
hook rc: 0
journal.phase: recovered
journal.error: interrupted
[update-recovery] recovered: {'action': 'recovered', 'restored': ['requirements.txt', 'README.md'], 'removed': [], 'missing': []}
status: state=error, restored=True,
        message="上次升级在替换文件时被中断，已自动恢复到旧版本（1.0.0）。程序文件完整，数据未受影响，可以重新发起升级。"
README.md restored: True
requirements.txt restored: True
data/marker.txt: KEEP
swap-old exists: False
prepare-* dirs: []
```

关键点：恢复由**包内自身的代码**完成（测试夹具把 `target_root` 置于 `sys.path[0]` 并剔除仓库 `tests` 目录），因此证明的是“迁移包形态部署的机器确实有自愈能力”，而非仓库开发环境的能力。

### 4.3 幂等

```
recover rc: 0 -> {"result": {"action": "none"}, ...}
README.md still old: True
```

第二次恢复不做任何动作，也不改写已恢复文件。

### 4.4 恢复后正常升级无回归

```
apply rc: 0 {"ok": true}
README.md upgraded: True
journal phase: swapped
```

正常路径仍然成功（此处直接调用 `apply_tree_transactional`，未走 `main()` 的 commit 收尾，故 journal 停在 `swapped`，属预期）。

## 5. 与自动化测试的对应

| 证据 | 测试 |
| --- | --- |
| 清单含 `update_journal.py` | `test_t16_packaging.py::test_runtime_files_include_update_journal` |
| 真实迁移包/分享包含该文件且字节一致 | `…::test_migration_package_contains_update_journal`、`…::test_share_package_contains_update_journal` |
| 解包后可独立 import | `…::test_extracted_package_imports_update_journal` |
| 强杀 + 钩子恢复 + 幂等 + 再升级 | `…::test_migration_package_upgrade_kill_and_recover`、`…::test_recover_idempotent_then_upgrade_again` |
| 缺文件时拒绝替换 | `…::test_apply_refuses_when_journal_module_missing` |

## 6. 结论

**F01 在真实交付产物上已验证 CLOSED**：迁移包与分享包均含 `update_journal.py`（位于包根），manifest 已登记，字节与仓库一致；以此包部署的副本在升级被强杀后可自动恢复旧版本、保持用户数据完整、恢复幂等，并能在恢复后正常升级。
