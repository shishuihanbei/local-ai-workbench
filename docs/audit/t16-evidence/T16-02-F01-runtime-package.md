# T16-02 F01：迁移包 / 分享包补齐 `update_journal.py`

## 1. 问题（T15 发现）

T15 实测：`backup._runtime_files()` 返回 **248** 项，清单里**没有** `update_journal.py`。用整机迁移包部署出来的机器因此缺该文件：

- `run.py:15-30` 启动钩子 `import update_journal` 失败 → 只打印 `[update-recovery] skipped`；
- `backend/services/update_runner.py:196-209 journal_module(root)` 拿不到模块返回 `None`；
- `updater._runner_path()` 把 `backend/services/update_runner.py` 复制成 `data/updates/apply_update.py` 运行，依赖根目录的 `update_journal.py`。

结果：迁移包形态在线升级被强杀后**没有自动恢复能力**（旧文件留在 `swap-old`、程序目录半新半旧）。原契约测试 `tests/test_t6_delivery_packaging.py:13-33` 只断言 `scripts/build_release.ps1` 与 `Dockerfile` 含该文件，从未断言迁移包。

## 2. 调用面梳理（实际使用 `_runtime_files()` 的路径）

| 路径 | 位置 | 说明 |
| --- | --- | --- |
| 整机迁移包 | `backend/services/backup.py:create_migration_package`（`:375-407`） | `_collect_data(tmp/"data", include_media=True)` + 逐项拷贝 `_runtime_files()` |
| 网站分享包 | `backend/services/backup.py:create_share_package` | 同样逐项拷贝 `_runtime_files()`，不含数据库 |
| 运行时清单本身 | `backup.py:APP_ROOT_FILES`（`:262-269`）+ `_runtime_files()`（`:272-288`） | 根目录白名单 + `backend/`、`frontend/` 全量（排除 `__pycache__`/`.pyc`） |

`_collect_data` 只带 `data/workbench.db`、`secret.key`、`config.json`、`auth_providers.json` 与 `uploads/audio/exports`，**不会**带根目录 Python 文件，因此必须在 `APP_ROOT_FILES` 里显式登记。

## 3. 修改

`backend/services/backup.py:262-269`：

```python
APP_ROOT_FILES = (
    # T16 F01：update_journal.py 是升级事务恢复的入口（run.py 启动钩子与
    # data/updates/apply_update.py 都 import 它）。少了它，迁移包部署的机器
    # 在线升级被强杀后没有自动恢复能力，因此必须随迁移包/分享包一起发布。
    "run.py", "update_journal.py", "requirements.txt", "README.md",
    ...
)
```

实测：`_runtime_files()` 由 **248 → 249** 项，`update_journal.py` 命中。

## 4. 顺带补的 fail-closed（同一问题链）

原实现 `apply_tree_transactional` 在 `journal_module(root) is None` 时**静默退化为“无日志替换”**：文件照样换，但没有任何事务现场，被强杀后无法恢复——这正是 F01 在“缺文件”时的真实后果。

`backend/services/update_runner.py:250-256`：

```python
journal = journal_module(root)
if journal is None:
    # T16 F01：缺 update_journal.py 时旧实现会静默退化成“无日志替换”，
    # 被强杀后既没有事务现场也没有启动恢复。宁可直接拒绝升级。
    raise RuntimeError(
        "程序目录缺少 update_journal.py（升级事务日志模块），无法安全替换文件；"
        "请用完整安装包 / 迁移包重新部署后再升级")
```

验证：`tests/test_t16_packaging.py::test_apply_refuses_when_journal_module_missing` —— 程序目录只有 `backend/`、无 `update_journal.py` 时，`apply_tree_transactional` 抛 `RuntimeError`，`app.py` 仍是旧内容（一个文件都没动），错误文案含“重新部署”。

## 5. 其他可能被漏掉的事务恢复依赖（核查结论）

| 文件 | 是否在 `_runtime_files()` | 是否事务恢复必需 | 结论 |
| --- | --- | --- | --- |
| `update_journal.py` | 本轮已加入 | 是（`run.py` 钩子 + `apply_update.py`） | 已修 |
| `backend/services/update_runner.py` | 是（`backend/` 整目录） | 是 | 无问题 |
| `run.py` | 是（原白名单） | 是（启动钩子） | 无问题 |
| `start/stop/restart` 脚本 | 是（原白名单，存在的才带） | 是（升级前后起停） | 无问题 |
| `reset-password.py`、`recover-admin-role.py`、`install.*`、`uninstall.*`、`open.*`、`update.*`、`start-macos.command` | **否** | 否（运维辅助脚本，不属于在线升级事务链路） | 记为 **Observation O-1**：迁移包不含这些辅助脚本，属既有打包策略，本轮不改 |

## 6. 真实产物验证

见 `T16-07-package-verification.md`：真实生成迁移包/分享包、解包列出清单、SHA256、把解包目录当“已部署机器”做升级强杀 + 启动钩子恢复 + 幂等 + 再升级回归。对应测试 `tests/test_t16_packaging.py` 7 条全部通过。

## 7. 结论

**F01：CLOSED。** 修复落在真实交付产物（`APP_ROOT_FILES` → 迁移包/分享包），并有“解包后真实升级被强杀 → 启动钩子恢复旧版本”的端到端证据；同时缺文件时改为拒绝升级，不再静默降级。
