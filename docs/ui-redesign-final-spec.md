# local-ai-workbench 正式 UI 实施规格

> 状态：**唯一权威实施规格**（Single Source of Truth）
> 版本：FINAL-1，2026-12-12
> 适用仓库：`https://github.com/shishuihanbei/local-ai-workbench`
> 基线：`main @ e86b8257bd36e45b26378a4afc0962f4aee6ca82`
> 性质：设计基线与实施约束。本文不表示任何业务代码、数据库、依赖或运行环境已经修改。

## 0. 这份文档的地位

从本文件生效起，UI 重构只能以本文件为权威。其他材料按以下层级处理：

| 层级 | 文件 | 地位 |
|---|---|---|
| L0 | `docs/ui-redesign-final-spec.md` | 唯一权威实施规格 |
| L1 | `ui-redesign-39-tabs-final-matrix.md` 等 9 份附录 | 由本文引用的规范性附录；只解释细节，不另立规则 |
| L2 | `backend-frontend-integration-spec.md`、`ui-redesign-design-system.md`、审阅报告、旧设计稿 | 功能参考、视觉说明或历史记录；与本文冲突时以本文为准 |
| L3 | `docs/ui-mockups/*.svg` | 设计附件；用于结构和视觉验收，不代表运行截图 |

本文与附录冲突时，以本文为准；附录之间冲突时，按“本文 → 矩阵/契约/专项规格 → 设计说明”的顺序裁决。任何新决定必须写入本文和 `ui-redesign-design-change-log.md`，不能只在某个页面或某份旧文档里改一句。

## 1. 范围与边界

### 1.1 本次覆盖

- 后台 39 个稳定页签、8 个业务工作区、页面模板、组件、权限、状态、危险操作和移动端。
- 用户端登录/注册、对话、消息、Composer、附件、模型、技能、资料库、工作台、设置、协作分享、深色和移动端。
- 旧 URL hash、旧中文别名、`TAB_MODULES`、`ADMIN_PATH_PERMISSIONS`、`wb_console_recent_tabs` 的兼容。
- UI 实施前的设计验收、实现顺序、测试和回滚。

### 1.2 明确不做

- 不修改业务代码、数据库、依赖、Provider、测试环境、生产虚拟环境。
- 不安装 OpenCode、Node/Bun、Docker 镜像或 pytest。
- 不实现 OpenCode P1、Shell、文件写入、Docker Broker、G2-B。
- 不合并 PR、不部署、不发布、不直接修改 main。
- 不因 UI 合并删除 API、数据库表、字段、历史会话、用户文件、备份、密钥或审计记录。

## 2. 已核验基线

2026-12-12 通过 GitHub API 与本地 ref 核对：

| 对象 | 实际状态 |
|---|---|
| `main` | `e86b8257bd36e45b26378a4afc0962f4aee6ca82` |
| PR #4 | open / draft / 未合并；head `ed347fb461fb148f6819a3efd1e3136721769e01`；base `e86b8257...`；1 个文件 |
| PR #5 | open / draft / 未合并；head `9fc4de3cb14b76477ad891ecd4975bd1026b0c57`；base `e86b8257...`；5 个文件 |
| 审阅分支 | `docs/ui-redesign-review-20261212`；提交 `a3ac754f73650b60b84f789b7b5a8aa51954e535` |
| 本规格分支 | `docs/ui-redesign-final-spec-20261212`，从审阅提交创建 |
| 后台页签 | `data-tab` 39、去重 39；`pane-*` 39、去重 39；无缺失 |
| 导航自检 | `navSelfCheck()`：`{"count":39,"groups":6,"problems":[]}`；这是现状，不是目标 8 组已实现 |
| 权限模块 | `PERMISSION_MODULES` 33 个；未登记管理路径 fail-closed 403 |
| 关键服务端入口 | `admin_user()`、`permission_for_path()`、`resolve_admin_role_context()` |

## 3. 8 项 GATE 状态

| GATE | 条件 | 状态 | 证据 / 未闭合事项 |
|---|---|---|---|
| GATE-01 | 39 页全部有工作区、模板、信息、操作、API、权限、状态、危险、移动映射 | **CLOSED（规格）** | `ui-redesign-39-tabs-final-matrix.md`：39/39 |
| GATE-02 | Composer 真实控件、展开态、异常态、移动态全部设计 | **CLOSED（规格）** | `ui-redesign-user-journey-final.md` + `user-composer-states.svg` |
| GATE-03 | 旧 hash、深链、浏览器收藏、最近访问、权限映射不失效 | **CLOSED（规格）** | `ui-redesign-route-compatibility.md`：39/39 映射 |
| GATE-04 | 唯一 token 权威、清理重复 `:root`/同名变量、禁止无限覆盖 | **CLOSED（规格）** | `ui-redesign-token-final-spec.md` |
| GATE-05 | ConfirmDanger 全字段、焦点、Esc、服务端二次校验、审计 | **CLOSED（规格）** | `ui-redesign-dangerous-action-spec.md` |
| GATE-06 | 任务状态全部来自后端，未知不伪装成功 | **CLOSED（规格）** | 本文第 8.4 节 + 组件契约 |
| GATE-07 | 唯一正式规格，PR #4/#5/审阅重复内容归并 | **CLOSED** | 本文第 0 节 + 第 10 节 |
| GATE-08 | 用户/管理员/超级管理员/CSRF/API/审计/删除/恢复/发布/密钥/备份/数据库边界 | **CLOSED（规格，含实施义务）** | `ui-redesign-permission-audit-matrix.md`；CSRF 覆盖缺口列为 IMP-01 |

**结论：8 项 GATE 在规格层面全部闭合，可以进入正式 UI 重构实施阶段；生产合并、部署仍为 NO-GO，必须等实施和运行时验收。**

## 4. 信息架构

### 4.1 用户端

一级只有三项：

1. **对话**：默认主路径。会话列表、消息流、Composer、附件、模型、生成状态。
2. **工作台**：任务、定时任务、文件、模板、最近任务、执行记录。
3. **更多**：能力发现面板。技能、资料库、知识库、联网、工具、协作、公告、工单、分享入口。这不是新的“能力中心”一级页面。
4. 账户区：设置、API Key、主题、退出。

“对话 / 工作 / 代码”是对话模式切换，不是左侧工作空间导航。代码模式只预留位置；OpenCode P1 NO-GO 时不可显示可执行入口。

### 4.2 后台

一级只有 8 个工作区，不新增第 40 个：

| 工作区 | 子页签 |
|---|---|
| 运行与诊断 | `overview/requests/diagnose/perf` |
| 模型中心 | `models/downloads/deploy/cluster` |
| 模型接入与路由 | `providers/routes/smart` |
| AI 能力中心 | `agents/skills/tools/presets/prompts/market/plugins` |
| 知识与内容资产 | `kb/library/memory/parsing` |
| 用户与协作 | `users/partners/squads/announcements/tickets/conv-shares` |
| 门户、安全与接入 | `org/front/moderation/auth/api/network/websearch` |
| 系统运维 | `backup/audit/database/share` |

侧栏只显示 8 个工作区；进入工作区后顶部显示子导航。子导航与旧页签一一对应；旧页签 ID 是唯一稳定路由，工作区是视觉容器。

## 5. 视觉系统

完整 Token 以 `ui-redesign-token-final-spec.md` 为规范性附录，本节只定原则：

- 浅色：`--ui-bg #F5F7FB`、`--ui-surface #FFFFFF`、`--ui-text #202B3D`、`--ui-muted #657184`、`--ui-brand #6678EE`、`--ui-brand-strong #5266DA`、`--ui-brand-ink #4F5FD1`。
- 深色：`--ui-bg #0E1420`、`--ui-surface #171F2D`、`--ui-text #E8EDF6`、`--ui-muted #8794A8`、`--ui-brand #8998FF`、`--ui-brand-strong #A7B1FF`。
- 主按钮不是白字压在浅紫上：浅色用 `#5266DA` + 白字（4.92:1），深色用 `#A7B1FF` + `#0E1420` 字（9.10:1）。新增 `--ui-on-brand` 表达按钮文字色。
- 正文不低于 13px；辅助信息 11–12px；禁止 9/10px 正文和说明。
- 图标统一线性 SVG，字符图标不得进入实现。
- 卡片用于分组，不把每个字段装进卡片；后台中高密度，用户端中低密度。
- 禁止大面积渐变、玻璃拟态、霓虹发光、无意义徽标和装饰图标。
- 状态必须同时有文字，不靠颜色单独表达。
- 动效尊重 `prefers-reduced-motion`。

## 6. Composer 契约

Composer 是用户端唯一输入入口，必须覆盖以下真实控件，不得遗漏：

| 控件 | 位置 | 触发 | 状态 | 反馈 |
|---|---|---|---|---|
| 输入框 | 主区 | 点击/聚焦 | idle/typing/disabled | 草稿、Enter 发送、Shift+Enter 换行 |
| 附件 | 左下 | 点击/拖拽/粘贴 | uploading/parsing/ready/failed | 文件行、解析状态、移除、图片视觉警告 |
| 模型 | 左下 | 点击 | ready/unavailable/loading/no-permission | 模型名、来源、能力标签、不可用原因 |
| 能力 | 左下 | 点击 | 0–N 已选 | 技能、资料库、通用助手、深度、联网、输出格式 |
| 语音 | 输入框内右侧 | 按住/点击 | idle/recording/processing/error | 波形、取消、转文字 |
| 发送/停止 | 右下 | 点击/Enter | ready/generating/disabled | 停止后恢复输入；防重复提交 |
| 更多 | 能力弹层内 | 点击 | 展开 | 低频工具、协作、管理入口；不重复技能/资料库 |
| 上下文用量 | 输入框上方 | 自动 | 正常/接近上限/超限 | 百分比、模型上限、压缩说明 |
| 参数预设 | 输入框上方 | 点击 | 精准/均衡/创意 | 只影响本条消息 |
| @ 提及/斜杠命令 | 输入框 | 输入触发 | 搜索/选中/无结果 | 可移除 chip、命令说明 |

常驻控件只保留：**输入框、附件、模型、能力、发送/停止**。语音在输入框内次操作区。低频项进入“能力”或“更多”，不能出现两套同义菜单。

完整六态见 `user-composer-states.svg`：默认、展开、生成中、附件上传、模型不可用、移动端。

## 7. 页面模板与 39 页

7 类模板：

1. **Overview**：范围 → KPI → 趋势 → 健康/待处理。
2. **Resource List**：标题/主操作 → 搜索筛选 → 表格/卡片 → 分页。
3. **Detail**：面包屑 → 对象摘要 → 子视图 → 操作区。
4. **Editor**：标题/状态 → 分组表单 → 校验/预览 → 保存栏。
5. **Task Center**：状态筛选 → 队列 → 真实进度/日志 → 重试/取消。
6. **Security Center**：风险说明 → 凭证/策略 → 验证 → 审计。
7. **Maintenance**：前置检查 → 影响预览 → 二次确认 → 结果。

39 个页签的逐项信息、操作、API、权限、四个状态、危险操作、移动适配和独立设计稿判断，见 `ui-redesign-39-tabs-final-matrix.md`。不允许只用“套用模板”四个字结案。

## 8. 跨页面硬规则

### 8.1 导航与路由

- 规范路由永远是 `#<tab-id>`，例如 `#models`、`#conv-shares`。
- 8 工作区只是展示层，不新建必须依赖的层级 URL。
- 旧中文名保留为搜索别名；`TAB_META` 是名称/别名唯一来源。
- 未知 hash 回退到有权限的首个页；无权限不显示空白页。
- 浏览器收藏的旧 `#<tab-id>` 必须继续可用。
- 当前没有应用内导航收藏数据模型；不新增“收藏”空功能。`wb_console_recent_tabs` 保留最近访问。
- 完整规则见 `ui-redesign-route-compatibility.md`。

### 8.2 权限

- 服务端 `admin_user()` + `permission_for_path()` 是授权边界；前端隐藏按钮只改善体验。
- 未登记管理路径一律 403，不用 `overview` 兜底。
- 超级管理员只由 `is_super=1` 授予全部模块；仍需路径已登记。
- 不因 UI 合并扩大权限模块，不合并不同权限域。
- CSRF 现状只在 logout/password 处显式校验；其他 cookie 写请求必须补统一 CSRF 门禁。该缺口记为 IMP-01，实施阶段必须先修。（**2026-12-17 实施状态：已由 `main.py` 的 `csrf_gate` 中间件与 `security.csrf_required()` 修复，测试见 `tests/test_security_csrf_gate.py`。**）
- 完整矩阵见 `ui-redesign-permission-audit-matrix.md`。

### 8.3 危险操作

危险操作统一 `ConfirmDanger`：对象名、影响范围、数量、可恢复性、不可逆后果、取消、默认焦点、Esc、焦点陷阱、焦点返回、服务端二次校验、审计。禁止 `window.confirm`。完整规范见 `ui-redesign-dangerous-action-spec.md`。

### 8.4 任务状态

统一状态机：

`queued → running → succeeded | failed | cancelled | timeout`

- 所有状态、阶段、进度、更新时间、失败原因来自后端任务对象或事件流。
- 前端不得用定时器、随机数、本地百分比伪造进度。
- 后端没有进度时显示“进行中（进度未知）”，不得显示 0% 或 100%。
- 未知状态显示“未知”，不得当作成功。
- 取消/重试必须有真实 API 结果；失败保留 trace id。
- 任务结束后刷新一次权威状态，不能只改本地 UI。

## 9. 实施顺序

1. **I0 规格冻结**：确认本文和附录，记录基线 SHA。
2. **I1 基础设施**：token 唯一源、字体、图标、焦点、基础组件。
3. **I2 壳层与导航**：8 工作区、子导航、旧 hash 归一化、命令面板/最近访问。
4. **I3 后台 B1–B8**：按工作区迁移，先读多写少，最后备份/数据库。
5. **I4 用户端**：登录 → 对话 → Composer → 附件 → 工作台 → 更多 → 设置 → 协作 → 深色/移动。
6. **I5 后端一致性**：CSRF、权限、审计、状态机、重复提交、错误码。只修 UI 暴露的真实错误，不扩大范围。
7. **I6 验收**：39 页逐项、27 条用户流程、三档截图、键盘/读屏/对比度、静态检查、可执行 CI。
8. **I7 交付**：完整 PR、截图、兼容/回滚报告；不合并、不部署。

详细工作包、文件和退出条件见 `ui-redesign-implementation-plan.md`（历史计划）与本文附录 `ui-redesign-final-acceptance-checklist.md`；发生冲突时以本文为准。

## 10. 规格归并决定

- PR #4 的功能整合规格：产品功能、39 页整改、API/权限要求被吸收进本文第 4、7、8 节和 39 页矩阵；原文件降为功能参考。
- PR #5 的设计系统：视觉、token、组件被吸收进本文第 5、6 节和 token/component 附录；原文件降为视觉说明。
- 审阅分支的 5 份报告：缺陷、覆盖、风险被吸收进 GATE、验收和风险清单；原文件保留为历史审阅记录。
- 两份 510 行规格不再各自作为权威；只保留一份 `backend-frontend-integration-spec.md` 作为参考副本，文件头标注“参考，不是权威”。
- 任何后续变更先改本文和变更日志，再改附录；不允许在页面代码或 SVG 中私自改规则。

## 11. 进入实施的条件与 NO-GO 边界

**可以进入正式 UI 重构实施**，因为 8 项 GATE 已在规格层面闭合。但以下仍为 NO-GO：

- 直接合并到 main。
- 生产部署/发布。
- 数据库迁移。
- Provider 密钥修改。
- OpenCode P1/G2-B。
- 在 IMP-01（统一 CSRF 门禁）修复前，开放任何新的 cookie 鉴权写操作 UI。
- 在运行时验收前声称 39 页已通过。

## 12. 附录索引

1. `ui-redesign-39-tabs-final-matrix.md`
2. `ui-redesign-user-journey-final.md`
3. `ui-redesign-component-final-contract.md`
4. `ui-redesign-route-compatibility.md`
5. `ui-redesign-token-final-spec.md`
6. `ui-redesign-dangerous-action-spec.md`
7. `ui-redesign-permission-audit-matrix.md`
8. `ui-redesign-final-acceptance-checklist.md`
9. `ui-redesign-design-change-log.md`

设计稿清单与尺寸见 `ui-redesign-final-acceptance-checklist.md` 第 4 节。
