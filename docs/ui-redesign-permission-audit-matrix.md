# 权限与审计最终矩阵

- 状态：`ui-redesign-final-spec.md` 的规范性附录 G
- 目标：把用户、管理员、超级管理员、CSRF、API、审计、删除、恢复、发布、密钥、备份、数据库边界写清楚
- 原则：**服务端鉴权是边界；前端隐藏按钮只改善体验**

## 1. 角色

| 角色 | 判定 | 能做什么 | 不能做什么 |
|---|---|---|---|
| 未登录 | 无有效 session/Bearer | 登录、注册、公开分享页 | 任何用户/管理 API |
| 普通用户 | `users.role != admin` | 自己的会话、文件、资料、知识、记忆、API Key、分享 | 管理控制台任何 API |
| 管理员 | `role=admin` + 绑定 `admin_role_id` | 仅 `admin_role.permissions` 中模块对应的路径 | 未授权模块；未登记路径 |
| 超级管理员 | 管理员角色 `is_super=1` | 全部 33 个模块 | 未登记路径仍 403；不能绕过服务端校验 |
| 空角色/坏角色 | `admin_role_id` 空、角色不存在、JSON 损坏 | 无 | 一律 fail-closed |

证据：

- `resolve_admin_role_context()`：非 admin、空角色、角色不存在、坏 JSON 都拒绝。
- `effective_role_permissions()`：`is_super=1` 返回全部模块；普通角色只保留合法模块，`agents` 旧别名展开为 `mcp`。
- `admin_user()`：先校验管理员角色，再按路径模块校验；未登记路径 `permission_for_path()` 返回 `None` → 403。
- `SAFE_ADMIN_PATHS={"/api/system/settings"}`：例外路径仍需在 `system.py` 内做字段级授权。

## 2. 33 个权限模块

`PERMISSION_MODULES` 共 33 个，39 个页签全部映射到其中至少一个：

`overview、org、moderation、requests、users、auth、providers、routes、api、network、websearch、parsing、deploy、cluster、models、kb、library、memory、backup、audit、database、share、skills、prompts、front、agents、mcp、partners、squads、announcements、tickets、conv_shares、plugins`

## 3. 39 页签权限映射

| 工作区 | 页签 → 模块 |
|---|---|
| 运行与诊断 | `overview→overview`、`requests→requests`、`diagnose→overview`（bundle 额外 `audit`）、`perf→overview` |
| 模型中心 | `models→models`、`downloads→models`、`deploy→deploy`、`cluster→cluster` |
| 模型接入与路由 | `providers→providers`、`routes→routes`、`smart→routes` |
| AI 能力中心 | `agents→agents`、`skills→skills`、`tools→agents + mcp`、`presets→prompts`、`prompts→prompts`、`market→plugins`、`plugins→plugins` |
| 知识与内容资产 | `kb→kb`、`library→library`、`memory→memory`、`parsing→parsing` |
| 用户与协作 | `users→users`、`partners→partners`、`squads→squads`、`announcements→announcements`、`tickets→tickets`、`conv-shares→conv_shares` |
| 门户、安全与接入 | `org→org`、`front→front`、`moderation→moderation`、`auth→auth`、`api→api`、`network→network`、`websearch→websearch` |
| 系统运维 | `backup→backup`、`audit→audit`、`database→database`、`share→share` |

注意：

- `tools` 页面可能同时调用 `/api/admin/tools`（`agents`）和 `/api/admin/mcp`（`mcp`）；只有 `agents` 的旧角色通过 `_with_legacy_aliases()` 获得 `mcp` 兼容，但新角色必须明确勾选。
- `diagnose/bundle` 比普通诊断更敏感，服务端要求 `audit`，不能只显示“诊断”权限。
- `presets` 归 `prompts`，`market` 归 `plugins`；UI 合并不能把它们拆成新的宽权限。
- `conv_shares` 与 `share` 不是同一模块；对话分享与程序包不可混用权限。

## 4. 逐类边界

| 类别 | 服务端现状 / 要求 | UI 规则 | 危险确认 | 审计 |
|---|---|---|---|---|
| 用户登录 | `current_user` 支持 Bearer 或 session；失败 401 | 登录页；不显示管理入口 | 无 | 登录/登出审计 |
| 管理员身份 | `admin_user` 先校验 `role=admin`；角色缺失 403 | 非管理员不显示控制台入口 | 无 | 角色变更审计 |
| 模块权限 | `permission_for_path()` 前缀匹配；未登记 403 | 无权限页签隐藏；深链显示原因 | 无 | 授权变更审计 |
| 超级管理员 | 只认 `is_super=1`；不是“空角色默认超级” | UI 显示“超级管理员”，但仍不绕过 API | L4 仍确认 | 所有高危动作 |
| CSRF | 当前显式校验只在 logout/password；登录 cookie `SameSite=Lax` | 所有写操作带 `X-CSRF-Token`；失败显示 403 | 所有写 | 失败也记录 |
| API 鉴权 | Bearer 或 session；越权 401/403 | 不把 403 当网络错误 | 无 | 失败可审计 |
| 资源隔离 | 用户资源按 user_id；管理 API 按模块 | 不显示他人数据；不缓存跨用户 | 删除/恢复 | 对象 id + 操作者 |
| 删除 | 必须定义软/硬删除、关联、保留期 | 显示影响范围/可恢复性 | L2–L4 | 删除结果与数量 |
| 恢复 | 备份恢复/回收站恢复需版本/密钥/一致性 | 恢复预览；不覆盖未备份数据 | L4 | 恢复点/结果 |
| 发布 | 提示词、智能体、技能、公告、市场包 | 显示生效范围/版本 | L3 | 发布版本/操作者 |
| 密钥 | Provider/API/OAuth/隧道/代理 | 只写、掩码、仅显示一次 | L3 | 不回显明文 |
| 备份 | `/api/system/backup*`、restore、migration | 预览/校验/回滚点 | L3/L4 | 创建/恢复/删除 |
| 数据库 | `/api/admin/database` | 迁移/SQL/导入分级 | L4 | SQL 摘要/结果 |
| 文件 | 上传/下载/解析/删除 | 类型/大小/路径/权限 | L2–L3 | 文件操作审计 |
| 审计 | `/api/admin/audit`、`/api/system/audit` 只读 | 不提供编辑/删除 | 无 | 只读事实 |

## 5. CSRF 现状与 IMP-01

**状态：IMP-01 已实现（2026-12-17，T1）。**

实现方式：

- `backend/main.py` 的 `csrf_gate` 中间件与 `backend/security.py` 的 `csrf_required()` 统一拦截所有非 GET/HEAD/OPTIONS/TRACE 请求。
- 只要请求携带 `wb_session` Cookie，且不是 Bearer 令牌、登录/注册/OTP/初始化/OAuth 回调、公开节点代理端点或 `/v1/*` 兼容接口，就必须携带与 `wb_csrf` Cookie 匹配的 `X-CSRF-Token`；否则返回 403 `csrf_invalid` 并写应用日志。
- `/api/v1` 前缀先归一化为 `/api` 再判断，不能通过版本别名绕过。
- 前端 `core.js`、`shared/api.js`、`session.js`、`attachments.js` 等现有请求层已统一发送 `X-CSRF-Token`。
- 确定性测试：`tests/test_security_csrf_gate.py` 覆盖 Cookie 写请求无头/错头/正确头、PATCH/DELETE、Bearer 豁免、登录入口豁免、`/api/v1` 别名与公开代理端点；原 `test_ui04_09_transcribe.py::test_12_csrf_required_for_cookie_session` 保持通过。

历史背景（已修复）：此前 `check_csrf()` 只在 `/logout`、`/password` 与 `/api/transcribe` 显式调用，其他 Cookie 写接口可被跨站请求借用会话执行写操作。该缺口已按 IMP-01 关闭；未登记的 `admin_user()` 路径仍保持 fail-closed 403。

## 6. 审计要求

每个 L2–L4 动作必须记录：

- 操作者 id/用户名、管理员角色、是否超级；
- 动作、对象类型/ID/名称、影响数量；
- 请求 IP、时间、trace id；
- 结果（成功/失败/取消）、错误码；
- 预览令牌摘要、备份/恢复点（适用时）。

审计与业务结果必须一致：业务失败不能写“成功”；审计失败不能静默；审计记录不可由普通管理员编辑/删除。

现状只确认 `audit()` 函数存在和多处调用，未逐端点核对覆盖。实施时必须生成“动作 → API → 审计事件”清单，缺一补一；本阶段不声称审计已全覆盖。

## 7. UI 权限显示规则

1. 无权限页签：侧栏/子导航不显示；直接深链显示“需要 XX 权限”，不加载数据。
2. 无权限按钮：不显示或 disabled + 原因；不能只靠隐藏。
3. 权限刷新：重新拉 `/api/auth/me`；已撤权动作立即失败。
4. 超级管理员：显示角色，但仍显示危险确认和服务端错误。
5. 不以“空数据”掩盖 403；不以“网络错误”掩盖 401。
6. 不把不同权限模块合并成一个“管理”开关。

## 8. 实施检查清单

- [ ] 33 个模块与 39 页签映射无缺失。
- [ ] `diagnose/bundle` 额外 `audit`。
- [ ] `tools` 的 `agents + mcp` 双模块验证。
- [ ] 未登记管理路径 403。
- [ ] 超级管理员只由 `is_super=1`。
- [ ] 所有写请求统一 CSRF（IMP-01）。
- [ ] 所有 L2–L4 动作服务端预览/版本/幂等/审计。
- [ ] 用户资源跨账号访问 403/404。
- [ ] 密钥不回显。
- [ ] 删除/恢复/发布/备份/数据库有独立测试。

本阶段只做静态核对；上述运行时检查未执行。

## 9. 关联文件

- 权威规格：`ui-redesign-final-spec.md`
- 危险操作：`ui-redesign-dangerous-action-spec.md`
- 路由：`ui-redesign-route-compatibility.md`
- 39 页矩阵：`ui-redesign-39-tabs-final-matrix.md`
- 验收：`ui-redesign-final-acceptance-checklist.md`
