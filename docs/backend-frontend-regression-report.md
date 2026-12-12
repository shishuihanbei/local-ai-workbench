# 后台与用户前端整合回归报告

- 执行日期：2026-12-12
- 分支：`feat/backend-frontend-integration-20261212`
- 环境：Windows，Node `v22.23.2`，生产 Python 3.12.7
- 隔离实例：`http://127.0.0.1:9125/`
- 临时数据目录：`D:\nasbsdp\.tmp-ui-20261212b`

## 1. 已执行

### 1.1 JavaScript 语法检查

命令覆盖 `backend/console` 与 `frontend` 下 45 个 JS 文件，逐个执行 `node --check`。

结果：45/45 通过，0 语法错误。

### 1.2 Python 语法检查

- `py_compile`：`backend/security.py`、`tests/test_console_nav.py`、`tests/test_plugin_governance.py` 通过。
- AST 解析：`backend` 与 `tests` 共 301 个 Python 文件，0 语法错误。使用 AST 避免写入 `__pycache__`。

### 1.3 导航自检

运行 `navSelfCheck()`：

```json
{"count":39,"groups":8,"problems":[]}
```

### 1.4 静态导航测试

直接 import 运行 `tests/test_console_nav.py` 中的 6 个测试函数，6/6 通过。因生产 venv 未安装 pytest，未使用 pytest runner。

覆盖点：

- 8 个工作区名称与顺序。
- 每组页签数量为 `4,4,3,7,4,6,7,4`。
- 39 个页签无重复、无遗漏。
- 8 个工作区首页在成员内。
- 旧中文名与搜索别名仍存在。
- 工作区导览条和 `aria-current` 静态引用存在。

### 1.5 API 冒烟

在隔离临时实例中创建临时管理员并登录，对 8 个工作区的 47 个只读 GET 接口执行请求。

结果：47/47 返回 200，无 401、403、404、500。

代表接口：

- 运行与诊断：`/api/admin/overview`、`/api/admin/requests`、`/api/admin/diagnose`、`/api/admin/dashboard`
- 模型中心：`/api/models`、`/api/admin/providers`、`/api/admin/routes`、`/api/admin/smart-routing`
- AI 能力中心：`/api/admin/agents`、`/api/admin/skills`、`/api/admin/agent-skills`、`/api/admin/tools`、`/api/admin/presets`、`/api/admin/prompts`、`/api/admin/plugins`、`/api/admin/marketplace`
- 知识与内容资产：`/api/kb`、`/api/library`、`/api/admin/memory`、`/api/admin/uploads`
- 用户与协作：`/api/users`、`/api/users/roles`、`/api/users/groups`、`/api/users/sessions`、`/api/admin/partners`、`/api/admin/squads`、`/api/admin/announcements`、`/api/admin/tickets`、`/api/admin/shares`
- 门户、安全与接入：`/api/admin/org`、`/api/admin/front-features`、`/api/admin/front-icons`、`/api/admin/moderation`、`/api/admin/auth-providers`、`/api/api-keys`、`/api/tunnel/status`、`/api/tunnel/options`、`/api/system/websearch`
- 系统运维：`/api/system/backup`、`/api/system/backups`、`/api/admin/audit`、`/api/system/audit`、`/api/admin/database/overview`、`/api/admin/database/tables`、`/api/admin/database/health`、`/api/system/shares`

### 1.6 未登录拒绝

无 Cookie 访问以下接口：

| 接口 | 结果 |
| --- | --- |
| `/api/admin/overview` | 401 |
| `/api/users` | 401 |
| `/api/admin/database/overview` | 401 |
| `/api/system/backup` | 401 |

说明服务端权限不是只靠前端隐藏按钮。

### 1.7 界面检查

- 控制台：实际登录后可见 8 个工作区、39 个页签、运行与诊断首页导览条、当前工作区高亮。
- 用户前端：实际登录后可见侧栏“管理控制台”、三模式“对话 / 工作 / 代码”、代码模式禁用并标注“规划中”、模型选择器、工作台入口和账号设置。
- DOM 核对：`#welcome`、页面标题、快捷卡片和 `#composer` 均存在，`elementFromPoint(500,200)` 返回 `#welcomeTitle`。
- 前端截图：内置浏览器 `tab.screenshot()` 对滚动容器存在合成限制，普通截图只绘制侧栏和固定页脚。为获得可读验收图，捕获前临时把 `#chatScroll` 设为固定层；截图后已重载恢复，源码未修改。该限制已记录，不视为页面功能缺陷。

### 1.8 生产隔离

- 生产数据库：`D:\nasbsdp\local-ai-workbench\data\workbench.db`
- 大小：958,464 B
- SHA256：`7B25C034CE6DF8F60392A1A30F89EE73321CD96B6701FE12D88F056733235649`
- 本轮未迁移、未重建、未清理生产数据库。
- UI 验证使用独立 `WORKBENCH_DATA=D:\nasbsdp\.tmp-ui-20261212b`。

## 2. 未执行及原因

| 项目 | 状态 | 原因 |
| --- | --- | --- |
| 完整 pytest | 未执行 | G2-A 未通过，测试依赖安装未获批准；生产 venv 无 pytest |
| E2E 全流程 | 未执行 | 无浏览器自动化测试依赖；只做人工界面和 API 冒烟 |
| 数据库迁移 | 未执行 | 用户未批准；生产库保持不动 |
| 生产服务启动 | 未执行 | 避免触碰生产数据；改用隔离临时实例 |
| 移动端截图 | 未执行 | 内置浏览器截图合成限制未解决，未用桌面窗口替代 |
| 提交、推送、PR | 已完成 | 提交 `77c6d6d`，PR `https://github.com/shishuihanbei/local-ai-workbench/pull/6` |

## 3. 结论

静态检查、导航自检、静态导航测试、47 个只读接口冒烟和未登录拒绝均通过。未发现导航层、权限分组、管理员入口和模式占位造成回归。完整 pytest、E2E、迁移和移动端仍需在依赖与授权条件满足后补做。

## 4. 证据

- 控制台截图：`docs/images/backend-frontend-integration-console.png`
- 用户前端截图：`docs/images/backend-frontend-integration-user-frontend.png`
- 规格副本：`docs/backend-frontend-integration-spec.md`
