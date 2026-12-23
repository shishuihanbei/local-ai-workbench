# T16-03 F02：MySQL / PostgreSQL 表述与代码实现对齐

## 1. 问题（来自 T15 复核）

T15 指出 `docs/release-notes-t14.md` 的环境边界表把 MySQL / PostgreSQL 写成 **“无适配层”**，与代码不符：控制台「数据库中心」确实实现了外部 MySQL/MariaDB、PostgreSQL 的连接、查询与 SQL 导出适配。

原文（修改前，第 56 行）：

```
| MySQL / PostgreSQL | **NOT_APPLICABLE** | 产品只支持 SQLite 作为主库，无适配层；不得把 SQLite 结果写成 MySQL/PG 通过 |
```

## 2. 代码事实（逐项核对）

文件：`backend/services/database_admin.py`

| 能力 | 代码位置 | 事实 |
| --- | --- | --- |
| 引擎定义 | `:53-75`（`ENGINES`，含 `mysql` / `postgres` / `sqlite`） | 有 MySQL、PostgreSQL 两种外部引擎的显式定义与默认端口、驱动名 |
| 驱动探测 | `:77-92`（`import pymysql` / `import psycopg`） | 缺驱动时给出“运行 start.bat 重新检查依赖”的可操作错误 |
| 连接适配 | `:186-224`（`pymysql.connect(**kwargs)`、`psycopg.connect(...)`） | 真实建连，含超时、`dict_row`/`DictCursor` 适配 |
| 占位符方言 | `:100`（`"%s" if engine in ("mysql","postgres") else "?"`） | SQL 参数占位符按引擎切换 |
| 导出能力 | `backend/routers/database.py:282-290`（`export_sql(target_engine="mysql")` → `dba.export_sql_script`） | 可导出 MySQL / PostgreSQL 方言 SQL 脚本，并写审计 `database.export.sql` |
| 一键复制 | `database_admin.migrate`（控制台“一键迁移”，见 `docs/console-map.md:449-460`） | 把 SQLite 数据复制到目标库，逐表校验行数 |

边界（必须保留的事实）：

1. **运行时主库只支持 SQLite**：`data/workbench.db`，启动自动迁移（当前 47），产品没有把运行时主库切到 MySQL/PG 的路径（`docs/deployment-runbook.md:349`、`README.md:575`）。
2. **没有任何真实外部实例验收**：本机无 MySQL/PostgreSQL 服务，T5 已把“真实连接/迁移”标记 **BLOCKED**（`docs/deployment-runbook.md:350,371`）。
3. 导入导出未做跨库类型/字符集兼容验证；`kb_fts` 等 SQLite 专有能力不随之迁移。

## 3. 修改后文本（`docs/release-notes-t14.md:56`）

```
| MySQL / PostgreSQL | **NOT_APPLICABLE** | 运行时主库**只支持 SQLite**（`data/workbench.db`）。控制台「数据库中心」具备**外部库连接适配**（MySQL/MariaDB、PostgreSQL 连接测试与记录浏览）和**SQL 导出/一键复制**能力，但这些**不构成运行时主库支持**：本机无外部实例、无真实连接与迁移验收，导入导出也未做跨库兼容验证。不得把 SQLite 结果写成 MySQL/PG 通过 |
```

措辞边界：

- 保留 `NOT_APPLICABLE`（针对“MySQL/PG 作为运行时主库”这一项）；
- 把“无适配层”改为“具备外部库连接适配与 SQL 导出/一键复制，但不构成主库支持”；
- 明确“无真实实例验收”，避免把“有适配代码”写成“已支持主库”。

## 4. 同类表述排查（全仓）

命令：

```powershell
Select-String -Path docs\*.md,README.md -Pattern 'MySQL|PostgreSQL|主库'
```

| 文件:行 | 现表述 | 与实现是否一致 |
| --- | --- | --- |
| `docs/deployment-runbook.md:349` | 运行时主库固定 SQLite，不支持切换为 MySQL/PG，T5 核验 `NOT_APPLICABLE` | 一致 |
| `docs/deployment-runbook.md:350` | 控制台可管理外部 MySQL/PG 连接与 SQL 执行，本机无实例、真实连接/迁移 BLOCKED | 一致 |
| `docs/deployment-runbook.md:371` | 外部 MySQL/PostgreSQL 实例：真实环境 BLOCKED | 一致 |
| `README.md:321,571,573,575` | 主库仍是本地 SQLite；外部库用于扩容/备份/管理；导出 MySQL/PG 方言 SQL | 一致 |
| `docs/architecture-handbook.md:259,449` | 外部 MySQL/PG 连接管理、迁移到目标库 | 一致 |
| `docs/console-map.md:455,460` | 外部连接与连接测试；主库始终 SQLite | 一致 |
| `docs/backend-frontend-integration-spec.md:167` | SQLite 主库、外部连接、迁移、SQL 控制台隔离 | 一致 |

唯一的矛盾表述就是 `release-notes-t14.md:56`，已修正；其余文档无需改动。

## 5. 结论

**F02：CLOSED。** 文档不再声称“无适配层”，同时保留“主库只支持 SQLite、无真实实例验收、`NOT_APPLICABLE`”的准确边界。改动仅限文档措辞，未触及任何代码行为。
