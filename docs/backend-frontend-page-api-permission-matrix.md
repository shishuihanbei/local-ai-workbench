# 后台页面、API 与权限对照矩阵

- 生成日期：2026-12-12
- 权限权威：`backend/security.py` 的 `ADMIN_PATH_PERMISSIONS`、`permission_for_path()`
- 导航权威：`backend/console/nav-map.js`
- 页签总数：39；工作区数：8；权限模块数：33

说明：下表“主要 API”是页面实际使用的主要前缀，完整前缀清单以 `ADMIN_PATH_PERMISSIONS` 为准。未登记的 `/api/admin/*` 路径默认拒绝。

| # | 工作区 | 页签 ID | 页面名称 | 权限模块 | 主要 API |
| --- | --- | --- | --- | --- | --- |
| 1 | 运行与诊断 | `overview` | 运行总览 | `overview` | `/api/admin/overview`、`/api/admin/dashboard`、`/api/admin/telemetry`、`/api/admin/gpu/policy` |
| 2 | 运行与诊断 | `requests` | 调用日志 | `requests` | `/api/admin/requests`、`/api/admin/trace` |
| 3 | 运行与诊断 | `diagnose` | 系统诊断 | `overview` | `/api/admin/diagnose`、`/api/admin/diagnose/bundle` |
| 4 | 运行与诊断 | `perf` | 资源监控 | `overview` | `/api/admin/telemetry`、`/api/admin/overview` |
| 5 | 模型中心 | `models` | 模型仓库 | `models` | `/api/models`、`/api/admin/downloads` |
| 6 | 模型中心 | `downloads` | 下载任务 | `models` | `/api/admin/downloads` |
| 7 | 模型中心 | `deploy` | 引擎与部署 | `deploy` | `/api/engines`、`/api/system/local-deploy`、`/api/system/local-platforms`、`/api/system/hardware` |
| 8 | 模型中心 | `cluster` | 多机算力池 | `cluster` | `/api/admin/cluster` |
| 9 | 模型接入与路由 | `providers` | 模型供应商 | `providers` | `/api/admin/providers` |
| 10 | 模型接入与路由 | `routes` | 模型路由 | `routes` | `/api/admin/routes`、`/api/admin/smart-routing` |
| 11 | 模型接入与路由 | `smart` | 智能路由 | `routes` | `/api/admin/smart-routing` |
| 12 | AI 能力中心 | `agents` | 智能体管理 | `agents` | `/api/admin/agents`、`/api/admin/agent-templates`、`/api/admin/tools` |
| 13 | AI 能力中心 | `skills` | 技能管理 | `skills` | `/api/admin/agent-skills`、`/api/admin/skills` |
| 14 | AI 能力中心 | `tools` | 工具与媒体 | `agents` | `/api/admin/tools`、`/api/admin/media/manifests`、`/api/admin/image`、`/api/media`、`/api/admin/mcp` |
| 15 | AI 能力中心 | `presets` | 助手预设 | `prompts` | `/api/admin/presets`、`/api/admin/prompts` |
| 16 | AI 能力中心 | `prompts` | 提示词中心 | `prompts` | `/api/admin/prompts` |
| 17 | AI 能力中心 | `market` | 扩展市场 | `plugins` | `/api/admin/marketplace` |
| 18 | AI 能力中心 | `plugins` | 插件管理 | `plugins` | `/api/admin/plugins` |
| 19 | 知识与内容资产 | `kb` | 知识库管理 | `kb` | `/api/kb` |
| 20 | 知识与内容资产 | `library` | 资料库管理 | `library` | `/api/library` |
| 21 | 知识与内容资产 | `memory` | 长期记忆 | `memory` | `/api/admin/memory` |
| 22 | 知识与内容资产 | `parsing` | 附件解析 | `parsing` | `/api/admin/uploads` |
| 23 | 用户与协作 | `users` | 用户管理 | `users` | `/api/users`、`/api/users/roles`、`/api/users/groups`、`/api/users/sessions` |
| 24 | 用户与协作 | `partners` | 组织成员 | `partners` | `/api/admin/partners` |
| 25 | 用户与协作 | `squads` | 团队管理 | `squads` | `/api/admin/squads` |
| 26 | 用户与协作 | `announcements` | 公告管理 | `announcements` | `/api/admin/announcements` |
| 27 | 用户与协作 | `tickets` | 工单中心 | `tickets` | `/api/admin/tickets` |
| 28 | 用户与协作 | `conv-shares` | 对话分享管理 | `conv_shares` | `/api/admin/shares` |
| 29 | 门户、安全与接入 | `org` | 品牌与外观 | `org` | `/api/admin/org` |
| 30 | 门户、安全与接入 | `front` | 前台配置 | `front` | `/api/admin/front-features`、`/api/admin/front-icons` |
| 31 | 门户、安全与接入 | `moderation` | 内容安全 | `moderation` | `/api/admin/moderation` |
| 32 | 门户、安全与接入 | `auth` | 登录认证 | `auth` | `/api/admin/auth-providers` |
| 33 | 门户、安全与接入 | `api` | API 接入 | `api` | `/api/api-keys` |
| 34 | 门户、安全与接入 | `network` | 网络接入 | `network` | `/api/tunnel/status`、`/api/tunnel/options`、`/api/tunnel/*` |
| 35 | 门户、安全与接入 | `websearch` | 联网检索 | `websearch` | `/api/system/websearch` |
| 36 | 系统运维 | `backup` | 备份与恢复 | `backup` | `/api/system/backup`、`/api/system/backups`、`/api/system/restore`、`/api/system/migration` |
| 37 | 系统运维 | `audit` | 操作审计 | `audit` | `/api/admin/audit`、`/api/system/audit`、`/api/admin/diagnose/bundle` |
| 38 | 系统运维 | `database` | 数据库管理 | `database` | `/api/admin/database/overview`、`/api/admin/database/tables`、`/api/admin/database/health` |
| 39 | 系统运维 | `share` | 程序分发包 | `share` | `/api/system/share`、`/api/system/shares`、`/api/system/open-share-folder` |

## 权限分组

| 分组 | 模块 |
| --- | --- |
| 运行与诊断 | `overview`、`requests` |
| 模型中心 | `models`、`deploy`、`cluster` |
| 模型接入与路由 | `providers`、`routes` |
| AI 能力中心 | `agents`、`skills`、`prompts`、`plugins`、`mcp` |
| 知识与内容资产 | `kb`、`library`、`memory`、`parsing` |
| 用户与协作 | `users`、`partners`、`squads`、`announcements`、`tickets`、`conv_shares` |
| 门户、安全与接入 | `org`、`front`、`moderation`、`auth`、`api`、`network`、`websearch` |
| 系统运维 | `backup`、`audit`、`database`、`share` |

## 兼容性

- 39 个页签 ID 均未改名。
- 旧中文名保留在 `aliases`，侧栏搜索和命令面板仍可命中。
- `TAB_MODULES` 映射未改，旧 URL hash 仍指向原页签。
- `ADMIN_PATH_PERMISSIONS` 未放宽；未登记管理路径仍默认拒绝。
- 服务端权限不依赖前端隐藏按钮。
