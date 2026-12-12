# 后台与用户前端整合实施报告

- 实施日期：2026-12-12
- 仓库：`shishuihanbei/local-ai-workbench`
- 本地目录：`D:\nasbsdp\local-ai-workbench`
- 实施分支：`feat/backend-frontend-integration-20261212`
- 基线 main：`e86b8257bd36e45b26378a4afc0962f4aee6ca82`
- 规格分支：`docs/backend-frontend-integration-audit-20261212`
- 规格 HEAD：`ed347fb461fb148f6819a3efd1e3136721769e01`
- 规格文件 SHA256：`57F02953B330A7C1D35808800E41309598CFB409B2F176F2ED57319B84E1ED8D`

## 1. 实施结论

本轮把控制台原有 6 个平铺分组收敛为 8 个业务工作区，39 个页签 ID 全部保留，没有新增第 40 个一级页签。用户前端补齐“对话 | 工作 | 代码”三模式中的“代码（规划中）”禁用占位，并修复管理员登录后侧栏“管理控制台”入口缺失的问题。后端权限分组同步为同一套 8 工作区口径，服务端路径权限规则未放宽。

本轮没有删除任何页签、API、数据库表、字段、历史数据或用户文件。没有发现可以仅凭 UI 判断安全删除的重复功能，因此按规格要求保留全部旧入口，并通过工作区首页和子导航降低重复感。

## 2. 控制台信息架构

| 工作区 | 首页 | 页签数 | 成员 |
| --- | --- | --- | --- |
| 运行与诊断 | `overview` | 4 | `overview`、`requests`、`diagnose`、`perf` |
| 模型中心 | `models` | 4 | `models`、`downloads`、`deploy`、`cluster` |
| 模型接入与路由 | `providers` | 3 | `providers`、`routes`、`smart` |
| AI 能力中心 | `agents` | 7 | `agents`、`skills`、`tools`、`presets`、`prompts`、`market`、`plugins` |
| 知识与内容资产 | `kb` | 4 | `kb`、`library`、`memory`、`parsing` |
| 用户与协作 | `users` | 6 | `users`、`partners`、`squads`、`announcements`、`tickets`、`conv-shares` |
| 门户、安全与接入 | `org` | 7 | `org`、`front`、`moderation`、`auth`、`api`、`network`、`websearch` |
| 系统运维 | `backup` | 4 | `backup`、`audit`、`database`、`share` |

合计 39 个页签。每个工作区都有明确首页，首页必须在成员内，侧栏当前工作区有高亮，页签切换写入 `aria-current="page"`。

## 3. 具体变更

### 3.1 控制台导航与工作区入口

- `backend/console/nav-map.js`：改为 8 工作区 IA 3.0；保留 39 个旧 ID、旧中文名和搜索别名；新增 `short`、`summary`、`home`、`WORKSPACE_HOME`、`navGroupSummary()`；`navSelfCheck()` 增加首页归属校验。
- `backend/console/core.js`：渲染 8 个工作区分组，显示工作区用途说明与 `aria-label`；首页按钮增加 `data-workspace-home`；保留 39 个静态兜底按钮。
- `backend/console/tabs.js`：页签切换时标记 `aria-current="page"`，给当前工作区加 `active` 类；新增 `ensureWorkspaceStrip()`，在工作区首页顶部生成子页面导览条，列出本工作区成员、用途和当前首页。
- `backend/console/console-ui.css`：新增当前工作区高亮、工作区导览条、页签 chips、窄屏纵向布局样式。
- `backend/console/index.html`：导航注释由“六组”改为“八个业务工作区”，39 个 `data-tab` 未删除。

### 3.2 用户前端

- `frontend/index.html`：模式切换改为“对话 / 工作 / 代码”；“代码”按钮 `disabled`、`aria-disabled="true"`，标注“规划中”，不执行代码、文件写入或 Shell；侧栏补上 `consoleEntry`“管理控制台”按钮，默认隐藏。
- `frontend/models.js`：模式高亮改为“有工作台模板才高亮工作，否则高亮对话”；“代码”永不高亮，避免旧逻辑同时点亮“对话”和“代码”。
- `frontend/app.ui.css`：模式切换宽度调整为 `min(430px, 92%)`，增加禁用态和“规划中”徽标样式。

“管理控制台”入口不是新增装饰：`frontend/auth.js` 已有管理员显隐判断，`frontend/events.js` 已有跳转绑定，原 `index.html` 缺少目标元素，导致该入口不可见。本轮补齐元素后，管理员登录可直达控制台。

### 3.3 后端权限分组

- `backend/security.py`：`PERMISSION_GROUPS` 与 `PERMISSION_GROUP_ORDER` 从旧的“概览 / 模型与资源 / 用户与协作 / 系统与安全”改为 8 工作区分组。
- 33 个权限模块全部归组，无遗漏。实际分组数量为 `[2,3,2,5,4,6,7,4]`。
- `ADMIN_PATH_PERMISSIONS`、`permission_for_path()` 和默认拒绝策略未改动，服务端鉴权边界没有放宽。

### 3.4 文档与测试同步

- `README.md`：把“六组导航”更新为 8 个工作区，并修正控制台巡览文案。
- `docs/architecture-handbook.md`：基线改为 `v0.21.12.0`，控制台页签数改为 39，新增 IA 3.0 的 8 工作区清单和导航唯一权威说明。
- `tests/test_console_nav.py`：更新为 8 组、`[4,4,3,7,4,6,7,4]`、新工作区名和 8 个首页；新增首页必须在成员内的静态校验。
- `tests/test_plugin_governance.py`：`plugins` 权限分组断言改为“AI 能力中心”。

## 4. 合并、删除与新增

- 合并：原来的 6 个平铺分组收敛为 8 个业务工作区；这是导航入口归并，不合并数据对象、权限或生命周期。
- 删除：没有删除任何页签、API、数据库表、字段、历史数据或用户文件。没有确认可安全删除的重复 UI。
- 新增：工作区首页导览条、当前工作区高亮、`aria-current`、用户端“代码（规划中）”占位、管理员侧栏“管理控制台”入口。
- 优化：工作区用途说明、窄屏导览布局、模式切换高亮、权限分组展示顺序、导航文档口径。

## 5. 验证结果

- Node `v22.23.2`：`node --check` 覆盖 `backend/console` 与 `frontend` 共 45 个 JS 文件，全部通过。
- Python AST：解析 `backend` 与 `tests` 共 301 个 Python 文件，0 语法错误，未写字节码。
- `navSelfCheck()` 实际运行：`{"count":39,"groups":8,"problems":[]}`。
- 静态导航测试：直接 import 运行 `tests/test_console_nav.py` 的 6 个测试函数，6/6 通过。
- `py_compile`：`backend/security.py`、`tests/test_console_nav.py`、`tests/test_plugin_governance.py` 通过。
- API 冒烟：在隔离临时实例上以管理员登录，47 个 GET 接口全部返回 200，覆盖 8 个工作区。
- 未登录访问 `/api/admin/overview`、`/api/users`、`/api/admin/database/overview`、`/api/system/backup`，全部返回 401。
- 生产数据库未变更：958,464 B，SHA256 `7B25C034CE6DF8F60392A1A30F89EE73321CD96B6701FE12D88F056733235649`。

## 6. 尚未执行

- 未运行完整 pytest、E2E、数据库迁移或生产服务启动；原因是 G2-A 未通过、测试依赖安装未获批准、生产 venv 没有 pytest。
- 未执行真实浏览器全流程回归，只完成控制台与用户前端关键界面检查。
- 未生成移动端截图；内置浏览器截图在当前前端滚动容器上存在合成限制，桌面截图通过临时固定层完成，未改源码。
- 已提交、已推送并创建 PR：提交 `77c6d6d`，PR `https://github.com/shishuihanbei/local-ai-workbench/pull/6`。后续文档同步提交会追加到同一分支。

## 7. 截图

![控制台 8 工作区与运行与诊断首页](images/backend-frontend-integration-console.png)

![用户前端三模式与管理员入口](images/backend-frontend-integration-user-frontend.png)

前端截图在捕获前对滚动容器应用了仅用于截图的固定层定位，页面源码未改，截图后已重载恢复。

## 8. 边界

- 未安装、卸载或升级任何依赖；未执行 G2-B；唯一已批准索引仍为华为云。
- 未安装或下载 OpenCode、Node/Bun；未启动 Docker；未实现代码执行、文件写入、Shell 或 Docker Broker；P1 继续 NO-GO。
- 未修改 Provider、生产配置、数据库迁移或业务代码以外的部署状态。
- 未部署、未发布、未合并 PR。
