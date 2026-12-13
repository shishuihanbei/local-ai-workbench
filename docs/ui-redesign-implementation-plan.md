> **状态：L2 参考/历史记录。唯一权威实施规格是 `docs/ui-redesign-final-spec.md`；与本文冲突时以该文件为准。**

# UI 重设计实施计划

- 基线：设计审阅分支 `docs/ui-redesign-review-20261212`，基于 PR #5 head `9fc4de3cb14b76477ad891ecd4975bd1026b0c57`
- 对照 main：`e86b8257bd36e45b26378a4afc0962f4aee6ca82`
- 状态：只读审阅阶段产出的实施准备，不包含任何业务代码、数据库、依赖或部署变更

## 1. 实施前提

### 1.1 必须先闭合的设计契约

1. 确认结论 B 的 8 项前置条件（见 `ui-redesign-review-report.md` 第 7 节）。
2. 确认 `ui-redesign-page-coverage.md` 中 39 个页签的子视图归属和页面负责人。
3. 确认 Composer 的最终控件分组，并补一张展开态设计稿。
4. 确认旧 hash `#<tab-id>` 作为唯一稳定路由；8 工作区只是视觉容器。
5. 确认不新增收藏；最近访问继续使用 `wb_console_recent_tabs`。
6. 确认 `ConfirmDanger` 升级为焦点陷阱模态，默认焦点在“取消”。

### 1.2 分支与合并策略

- 本阶段只在 `docs/ui-redesign-review-20261212` 提交设计文档和 SVG，不改业务代码。
- 用户验收后再创建唯一实施分支：`feat/ui-redesign-implementation-20261212`。
- 实施分支从“已确认的设计基线”创建，不直接推 main，不合并 PR。
- PR #4 与 PR #5 都包含 `docs/backend-frontend-integration-spec.md`。实施前必须指定**单一规格源**：
  - 方案 A：PR #4 先合并规格，PR #5 rebase 后删除重复文件，只保留设计系统与 SVG。
  - 方案 B：两个 PR 都不合并，先建一个集成分支同时包含规格和设计，再从其创建实施分支。
- 无论选 A 还是 B，实施 PR 只能有一个规格文件，避免两份 510 行文档分叉。
- 不允许把 39 个页签拆给多个 AI 分别改相邻文件；导航、路由、权限、页面模块必须由同一实施任务维护。

## 2. 阶段计划

### P0：审阅与决策（已完成，等待验收）

- 产出：5 份报告、修订后的设计系统、6 张 SVG。
- 退出条件：用户选择 A/B/C；当前建议 B，并批准修订后的设计基线。
- 不写业务代码。

### P1：契约锁定（0.5–1 天）

- 锁定 8 工作区 → 39 页签映射。
- 锁定旧 hash 归一化规则和未知 hash 回退规则。
- 锁定 Composer 控件分组和“更多/能力”语义。
- 锁定 token 唯一源和旧变量别名。
- 锁定 ConfirmDanger、TaskState、SecretField 的 API。
- 产出：设计决策记录（可追加到 `ui-redesign-design-system.md` 的“决策”小节）。
- 退出条件：产品、设计、后端、前端对上述 5 项无异议。

### P2：基础层（1–2 天）

- 新增 `frontend/ui/tokens.css`，作为 Light/Dark 唯一 token 源。
- 旧 `--brand/--muted/--ui-*` 映射为别名；删除 `app.ui.css` 第 637 行重复 `:root`。
- 统一字号、线性图标、焦点环、圆角、阴影、状态色。
- 只改 token 和基础样式，不改页面结构。
- 退出条件：
  - 4 个主 CSS 文件加载顺序不变；
  - 没有同名 token 多值；
  - Light/Dark 对比度全部达到 AA；
  - 1280/1024/390 三档无布局回归。

### P3：壳层与共享组件（2–3 天）

- 用户 AppShell：顶栏、侧栏、主区、移动抽屉。
- 后台 AdminShell：250px 侧栏、页头、工作区子导航、内容。
- `WorkspaceTabs`：8 个工作区，固定顺序，窄屏可折叠。
- 基础组件：Button、IconButton、Field、Input、Select、Switch、SearchField、FilterBar、StatusPill、EmptyState、Skeleton、ErrorPanel、Toast、InlineNotice、ConfirmDanger、SecretField。
- 退出条件：
  - 组件在用户端和后台各有一个演示页；
  - 键盘、焦点、Esc、焦点返回通过；
  - 无 `window.confirm`；
  - 无字符图标。

### P4：用户端主流程（3–4 天）

顺序：

1. 登录/注册/初始化空态。
2. 主对话壳与消息流。
3. 会话侧栏与当前会话。
4. Composer、ModelPicker、CapabilityPopover、AttachmentTray。
5. 发送/停止/重试/重新生成/错误态。
6. 工作台、定时任务、文件管理。
7. 设置、API Key、协作分享。
8. 深色、移动端、软键盘。

每步必须对应真实 API；不得只在界面层绕过。重点验收：

- 模型不可用/未加载/无权限不能发送。
- 附件解析失败有明确原因，图片模型不支持视觉时有提示。
- 停止生成后输入框恢复，重试不重复提交。
- 工作台任务状态来自后端，不伪造进度。
- 设置保存失败回滚，未保存离页有提示。
- 分享撤销后立即失效。

### P5：后台 8 工作区迁移（5–7 天）

迁移顺序按“高流量、低写风险 → 高写风险”：

1. **运行与诊断**：`overview/requests/diagnose/perf`。先总览，再调用日志、诊断、资源监控。
2. **模型中心**：`models/downloads/deploy/cluster`。先模型仓库，再下载队列、引擎部署、节点。
3. **模型接入与路由**：`providers/routes/smart`。先供应商，再静态路由，最后智能策略。
4. **AI 能力中心**：`agents/skills/tools/presets/prompts/market/plugins`。按“对象 → 资产 → 运行时”顺序。
5. **知识与内容资产**：`kb/library/memory/parsing`。先知识库/资料库，再记忆，最后解析流水线。
6. **用户与协作**：`users/partners/squads/announcements/tickets/conv-shares`。先账号/组织，再团队/公告/工单/分享。
7. **门户、安全与接入**：`org/front/moderation/auth/api/network/websearch`。先品牌/前台，再安全/认证/API/网络/检索。
8. **系统运维**：`backup/audit/database/share`。备份/数据库最后，必须独立确认与回滚演练。

每个工作区完成定义：

- 工作区首页有导览、主要操作、状态说明。
- 子导航与旧 ID 一一对应。
- 所有旧入口仍可通过旧 hash 打开。
- 列表页有搜索、筛选、分页、空/错/载。
- 详情/编辑页有字段校验、脏检查、保存反馈。
- 任务页有真实状态和终态。
- 危险操作有 ConfirmDanger。
- 权限不足显示原因，不伪装成“无数据”。
- 无新增第 40 个一级页签。

### P6：后端一致性（与 P4/P5 并行，1–2 天）

只修 UI 暴露出的真实业务错误，不扩展范围。逐项核对：

- 身份认证、管理员权限、CSRF、资源隔离。
- 数据写入、事务一致性、重复提交。
- 操作审计、文件安全、状态机、错误码。
- 异步任务、删除与恢复。
- 权限必须在服务端执行；前端隐藏只是显示层。

当前已知边界：

- `security.py:463-480` 的 `admin_user()` 已做服务端模块权限；未登记路径 403。
- `SAFE_ADMIN_PATHS={"/api/system/settings"}`，字段级授权在 `system.py`。
- `core.js` 的 `applyAdminPermissions()` 只隐藏页签，不是授权。
- 不扩大任何用户权限；不删除数据库表、历史数据、用户文件。

### P7：回归与证据（2–3 天）

- 39 个页签逐页走查：路由、权限、主要操作、保存、错误、空态、危险操作。
- 用户端 12 条主流程走查。
- 1280×960、1024×768、390×844 三档截图。
- Light/Dark 两套截图。
- 键盘、焦点、200% 缩放。
- 静态检查：HTML 解析、39/39 pane、`navSelfCheck()`、SVG 解析、CSS 解析、对比度脚本。
- 运行时测试按授权执行；未授权项在报告中写“未执行”，不能写“通过”。

### P8：交付与验收

- 39 页整合清单。
- 用户端整改清单。
- 后端 API/权限清单。
- 删除/合并清单及依据。
- 修改文件清单。
- 测试与 CI 结果。
- 桌面/移动截图。
- 数据库与兼容报告。
- 回滚方案。
- 完整 PR 地址。
- 停止，等待用户验收；不合并、不部署、不发布。

## 3. 页面迁移批次

| 批次 | 工作区 | 页签 | 原因 |
|---|---|---|---|
| B1 | 运行与诊断 | `overview/requests/diagnose/perf` | 读多写少，先验证壳层和表格 |
| B2 | 模型中心 | `models/downloads/deploy/cluster` | 有现成设计稿，验证任务状态 |
| B3 | 模型接入与路由 | `providers/routes/smart` | 配置写入，验证密钥和表单 |
| B4 | AI 能力中心 | `agents/skills/tools/presets/prompts/market/plugins` | 7 个对象，先统一编辑器 |
| B5 | 知识与内容资产 | `kb/library/memory/parsing` | 数据权限和解析状态 |
| B6 | 用户与协作 | `users/partners/squads/announcements/tickets/conv-shares` | 权限矩阵和分享撤销 |
| B7 | 门户、安全与接入 | `org/front/moderation/auth/api/network/websearch` | 安全配置，最后做认证/API |
| B8 | 系统运维 | `backup/audit/database/share` | 不可逆操作，最后做备份/数据库 |

## 4. 文件影响预估

只列预计修改范围，不是本轮已修改：

- 设计/文档：`docs/ui-redesign-design-system.md`、`docs/ui-mockups/*.svg`、5 份报告。
- 导航：`backend/console/nav-map.js`、`backend/console/tabs.js`、`backend/console/shell.js`、`backend/console/index.html`。
- 后台页面：`backend/console/tabs/*.js` 中 39 个页面对应模块；共享 `shared/dom.js`、`shared/*`。
- 后台样式：`backend/console/console.css`、`console-ui.css`；新增 `frontend/ui/tokens.css`。
- 用户端：`frontend/index.html`、`frontend/app.css`、`frontend/app.ui.css`、`frontend/media.css`、`frontend/core.js`、`models.js`、`composer-tools.js`、`workbench.js`、`settings.js`。
- 后端：只在发现真实业务错误时改对应路由/服务；不做数据库迁移。
- 不修改：Provider 配置、OpenCode P1、G2-B、PyPI 索引、Node/Bun 安装。

## 5. 测试方案

### 5.1 本阶段已执行

- `navSelfCheck()`：39/6/0。
- `index.html`：39 个 `data-tab`、39 个 `pane-*`、无缺失。
- 6 张 SVG XML 解析、最小字号 11、无字符图标。
- 1280×960 内置浏览器渲染检查。
- 对比度计算。

### 5.2 实施阶段必须执行

| 层级 | 项目 | 工具/方式 | 通过标准 |
|---|---|---|---|
| 静态 | 39/39 路由与 pane | HTML 解析 | 无缺失、无重复 |
| 静态 | 导航映射 | Node `navSelfCheck()` | 8 组、39 页、0 问题 |
| 静态 | CSS 解析 | 浏览器 CSSOM / 解析器 | 无语法错误、无同名 token 多值 |
| 静态 | SVG | XML 解析 | 6/6 可解析、字号 ≥11 |
| 视觉 | Light/Dark | 浏览器截图 | 对比度 AA、无裁切 |
| 视觉 | 1280/1024/390 | 浏览器截图 | 无横向溢出、触控 ≥44 |
| 交互 | 键盘/焦点 | 手工 | Tab 顺序、Esc、焦点返回 |
| 接口 | 登录/权限/CSRF | 现有环境 | 未授权 401/403，不泄露数据 |
| 接口 | 保存/失败/重复提交 | 现有环境 | 状态一致、无假成功 |
| 任务 | 下载/解析/备份 | 现有环境 | 状态机终态正确、可取消/重试 |
| 用户 | 12 条主流程 | 手工/可用性 | 无阻断、错误有原因 |
| 移动 | 软键盘/安全区 | 真机或模拟 | Composer 不被遮挡 |

### 5.3 明确不执行

- 不安装 pytest、Playwright 或其他测试依赖。
- 不修改生产虚拟环境。
- 不执行未经授权的数据库迁移。
- G2-A 未通过前，不能声称后端单测/E2E 通过。
- OpenCode P1/G2-B 不进入本计划。

CI 可执行时，提交 PR 后等待结果；失败必须修复或明确标注，不得伪造通过。

## 6. 回滚方案

| 回滚点 | 范围 | 操作 | 数据影响 |
|---|---|---|---|
| R1 | token/基础层 | 回退 `tokens.css` 与 CSS 引入行 | 无 |
| R2 | 导航/壳层 | 回退 `nav-map.js`、`tabs.js`、`shell.js`、`index.html` | 无；旧 hash 恢复 |
| R3 | 用户端 | 回退 `frontend/index.html`、`app.css`、`app.ui.css`、`media.css`、相关 JS | 无；会话数据不动 |
| R4 | 后台页面 | 按工作区回退对应 `tabs/*.js` 与 CSS 段 | 无；配置和数据库不动 |
| R5 | 后端逻辑 | 只回退本次修改的路由/服务 | 无 schema 变更 |

原则：

- 不删除数据库表、字段、历史会话、用户文件、配置。
- 不做破坏性迁移；如未来必须迁移，单独备份、恢复演练、审批。
- 部署回滚另行审批；本阶段不部署。

## 7. 里程碑与验收

| 里程碑 | 产出 | 验收 |
|---|---|---|
| M0 | 本阶段 5 份报告 + 设计修订 | 用户确认 B 及修订基线 |
| M1 | P1 契约 | 5 项无异议 |
| M2 | P2 + P3 | token 唯一、组件演示通过 |
| M3 | P4 用户端 | 12 条主流程无阻断 |
| M4 | P5 后台 B1–B8 | 39 页逐页清单签字 |
| M5 | P6 + P7 | 权限、状态、截图、静态检查通过 |
| M6 | P8 | 完整 PR，等待验收；不合并 |

## 8. 当前结论

本计划可执行，但**现在不能开始 P2**，因为页面级视觉覆盖、Composer 展开态、hash 归一化、token 所有权和 ConfirmDanger 契约尚未正式确认。完成 P1 后再进入实施。
