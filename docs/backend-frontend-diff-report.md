# 后台与用户前端整合差异报告

- 对比基线：`main @ e86b8257bd36e45b26378a4afc0962f4aee6ca82`
- 对比对象：当前工作区 `feat/backend-frontend-integration-20261212`
- 日期：2026-12-12
- 说明：本次差异已形成提交 `77c6d6d`，并推送到 PR `https://github.com/shishuihanbei/local-ai-workbench/pull/6`；表格统计为代码与文档主提交对 main 的差异。

## 1. 汇总

| 项目 | 数量 |
| --- | --- |
| 修改文件 | 13 |
| 新增文件 | 7 个交付文档 + 2 张截图 + 1 份规格副本 |
| 新增行 | 261 |
| 删除行 | 78 |
| 页签 ID 变更 | 0 |
| API 路径变更 | 0 |
| 数据库迁移 | 0 |

## 2. 文件级差异

| 文件 | 新增 | 删除 | 说明 |
| --- | ---: | ---: | --- |
| `README.md` | 2 | 2 | 六组导航改为 8 工作区，控制台巡览文案更新 |
| `backend/console/console-ui.css` | 25 | 1 | 当前工作区高亮、工作区导览条、chips、窄屏样式 |
| `backend/console/core.js` | 11 | 7 | 8 组图标、工作区提示、`aria-label`、首页标记 |
| `backend/console/index.html` | 1 | 1 | 导航注释改为八个业务工作区 |
| `backend/console/nav-map.js` | 86 | 29 | IA 3.0：8 工作区、`home`、`summary`、首页归属校验 |
| `backend/console/tabs.js` | 60 | 5 | `aria-current`、当前工作区 `active`、工作区首页导览条 |
| `backend/security.py` | 18 | 15 | `PERMISSION_GROUPS` 与顺序对齐 8 工作区 |
| `docs/architecture-handbook.md` | 16 | 5 | 基线版本、39 页签、IA 3.0 清单 |
| `frontend/app.ui.css` | 19 | 2 | 三模式宽度、禁用态、规划中徽标 |
| `frontend/index.html` | 3 | 1 | 代码模式占位、管理员控制台入口 |
| `frontend/models.js` | 6 | 1 | 模式高亮修复，代码项永不高亮 |
| `tests/test_console_nav.py` | 13 | 8 | 8 组、新尺寸、新首页、首页归属校验 |
| `tests/test_plugin_governance.py` | 1 | 1 | 插件权限分组改为 AI 能力中心 |

## 3. 新增交付物

- `docs/backend-frontend-integration-spec.md`：正式规格副本，38,296 B。
- `docs/backend-frontend-implementation-report.md`。
- `docs/backend-frontend-page-api-permission-matrix.md`。
- `docs/backend-frontend-regression-report.md`。
- `docs/backend-frontend-rollback-guide.md`。
- `docs/backend-frontend-diff-report.md`。
- `docs/backend-frontend-consistency-review.md`。
- `docs/backend-frontend-open-items.md`。
- `docs/backend-frontend-sha256.txt`。
- `docs/images/backend-frontend-integration-console.png`。
- `docs/images/backend-frontend-integration-user-frontend.png`。

## 4. 未产生差异的部分

- 39 个页签 ID 未改。
- `TAB_MODULES` 映射未改。
- `ADMIN_PATH_PERMISSIONS` 的服务端路径权限前缀未改。
- 数据库表、字段、迁移版本未改。
- Provider、requirements、constraints、PyPI 索引未改。
- 未安装依赖，未下载 OpenCode，未启动 Docker。
- 未新增第 40 个页签。

## 5. 审查提示

- 差异以提交 `77c6d6d` 后的分支实况为准；后续文档同步提交不改变代码差异。
- `docs/architecture-handbook.md` 仍有历史测试数、旧文件行数等过期内容，未在本轮全量重写。
- `docs/.admin-permission-paths.tmp.json` 是调查用临时数据，不应作为正式交付；最终以矩阵文档和 `backend/security.py` 为准。
