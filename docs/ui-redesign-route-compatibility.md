# 路由与深链兼容规格

- 状态：`ui-redesign-final-spec.md` 的规范性附录 D
- 目标：39 个旧页签、旧 hash、浏览器收藏、最近访问、搜索别名、权限映射全部保持可解析
- 原则：**旧 ID 是稳定路由，8 工作区只是展示层**

## 1. 当前事实

| 事实 | 证据 |
|---|---|
| 页面路由是 hash | `tabs.js`：`rememberTab(name)` 写 `#` + `name` |
| hash 解析只认旧 ID | `tabNameFromHash()` 用 `TITLES[name]` |
| 初始页只能是旧 ID 或 `overview` | `initialTab()` |
| 导航名称/别名权威 | `nav-map.js` 的 `TAB_META` |
| 权限映射权威 | `core.js` 的 `TAB_MODULES` + `security.py` 的 `ADMIN_PATH_PERMISSIONS` |
| 最近访问 | `wb_console_recent_tabs`，最多 5 条 |
| 无应用内导航收藏 | 代码只有最近访问；不新增空“收藏”功能 |

## 2. 规范路由

### 2.1 唯一公开路由

```
#<tab-id>
```

示例：`#overview`、`#models`、`#conv-shares`、`#backup`。

- 工作区不新增必须依赖的 `#workspace/sub` URL。
- 如果未来出现层级化展示，只能作为前端内部映射，并立即归一化回 `#<tab-id>`。
- 不把工作区名写进公开 hash；否则会制造第二套路由。

### 2.2 解析顺序

1. 读取 `location.hash`，去掉 `#`。
2. 精确匹配 39 个 `TITLES` 之一 → 打开对应页签。
3. 匹配大小写归一化/URL 解码后的 ID → 归一化并写回旧 hash。
4. 匹配旧中文名或 `TAB_META.aliases` → 打开对应页签；搜索别名不等于 hash 别名，不能反向生成新 hash。
5. 未知/空 hash → 打开当前管理员有权限的第一个页签；无权限 → 显示“无权限”页，不空白。
6. 无权限访问有权限页签 → 由服务端 API 返回 401/403；UI 显示原因，不静默跳走。

### 2.3 浏览器收藏和最近访问

- 用户浏览器收藏的 `https://host/console#models` 必须继续打开模型仓库。
- `wb_console_recent_tabs` 继续存旧 ID，最多 5 条；读取时过滤不存在/无权限 ID；写回不改变顺序中的旧 ID。
- 不新增应用内“收藏”数据表或 localStorage 键；如果未来做，必须使用旧 ID 并先补服务端持久化与权限过滤。
- 命令面板 Ctrl/Cmd+K 命中结果仍返回旧 ID；显示工作区名作为辅助，不改变路由。

## 3. 39 个 hash 映射

| 工作区 | 子页签（hash） |
|---|---|
| 运行与诊断 | `#overview`、`#requests`、`#diagnose`、`#perf` |
| 模型中心 | `#models`、`#downloads`、`#deploy`、`#cluster` |
| 模型接入与路由 | `#providers`、`#routes`、`#smart` |
| AI 能力中心 | `#agents`、`#skills`、`#tools`、`#presets`、`#prompts`、`#market`、`#plugins` |
| 知识与内容资产 | `#kb`、`#library`、`#memory`、`#parsing` |
| 用户与协作 | `#users`、`#partners`、`#squads`、`#announcements`、`#tickets`、`#conv-shares` |
| 门户、安全与接入 | `#org`、`#front`、`#moderation`、`#auth`、`#api`、`#network`、`#websearch` |
| 系统运维 | `#backup`、`#audit`、`#database`、`#share` |

合计 39，无新增、无删除、无改名。

## 4. 权限与深链

### 4.1 服务端

- 每个后台 API 仍由 `admin_user()` 鉴权。
- `permission_for_path()` 命中模块；未登记路径返回 `None` → 403，fail-closed。
- `diagnose/bundle` 额外要求 `audit`；`tools` 涉及 `agents` 与 `mcp`；`presets` 归 `prompts`；`market` 归 `plugins`。
- 超级管理员只由 `is_super=1` 获得全部模块；未登记路径仍然 403。
- 前端隐藏页签不等于授权；深链打开后 API 仍必须 401/403。

### 4.2 前端

- `TAB_MODULES` 只决定页签是否显示，不决定 API 是否可调用。
- 无权限页签：不显示在侧栏/子导航；直接深链打开时显示“需要 XX 权限”，不加载页面数据。
- 权限刷新后，已打开页面重新拉取 `/api/auth/me`；已撤权动作不再执行。
- 不把“无权限”伪装成“无数据”。

## 5. 归一化与回退规则

| 输入 | 行为 | 输出 |
|---|---|---|
| `#models` | 直接打开模型仓库 | hash 不变 |
| `#MODELS` | 大小写归一化 | 写回 `#models` |
| `#模型仓库` | 旧中文名匹配 | 打开 `#models`，写回旧 ID |
| `#models?x=1` | 只取 ID 部分，忽略查询 | `#models` |
| `#workspace/models` | 仅作为内部实验；归一化 | `#models` |
| `#unknown` | 找首个有权限页 | 写回该页旧 ID |
| 空 hash | 同上 | 同上 |

不新增 301/302 服务器重定向；控制台是 SPA，由前端归一化。

## 6. 兼容测试清单

实施阶段必须逐项执行：

| 检查 | 方法 | 通过标准 |
|---|---|---|
| 39 个 hash | 逐个打开 `#<id>` | 正确 pane，不空白 |
| 39 个旧中文名 | 用 `TAB_META.old` 搜索/命令面板 | 命中正确页 |
| 别名 | 抽查 `总览/模型/供应商/分享` 等 | 命中正确页 |
| 浏览器收藏 | 模拟直接输入完整 URL + hash | 打开正确页 |
| 最近访问 | 打开 5 个页签后刷新 | 5 条旧 ID 仍在 |
| 无权限深链 | 用无模块管理员打开 `#users` | 显示无权限，API 403 |
| 未知 hash | 输入 `#not-exist` | 回退有权限首屏 |
| 权限刷新 | 撤权后刷新 | 页签消失，动作 403 |
| 旧页面跳转 | 页面内 `switchTab("models")` | 正常 |

本阶段未执行上述运行时测试；静态只核对 ID/pane/映射数量。

## 7. 关联文件

- 权威规格：`ui-redesign-final-spec.md`
- 39 页矩阵：`ui-redesign-39-tabs-final-matrix.md`
- 权限审计：`ui-redesign-permission-audit-matrix.md`
- 验收：`ui-redesign-final-acceptance-checklist.md`
