> **状态：L2 参考/历史记录。唯一权威实施规格是 `docs/ui-redesign-final-spec.md`；与本文冲突时以该文件为准。**

# 前后端 UI 视觉重设计稿与实施规范

> 文档性质：UI/UX 设计基线与可实施视觉规格；不是已完成的前端代码，也不是运行截图。
> 对应功能整合规格：[backend-frontend-integration-spec.md](./backend-frontend-integration-spec.md)
> 代码审计基线：main @ e86b8257bd36e45b26378a4afc0962f4aee6ca82
> 审阅报告：[ui-redesign-review-report.md](./ui-redesign-review-report.md)
> 页面覆盖：[ui-redesign-page-coverage.md](./ui-redesign-page-coverage.md)
> 组件矩阵：[ui-redesign-component-matrix.md](./ui-redesign-component-matrix.md)
> 实施计划：[ui-redesign-implementation-plan.md](./ui-redesign-implementation-plan.md)
> 风险登记：[ui-redesign-risk-register.md](./ui-redesign-risk-register.md)

## 1. 总体设计方向

**Modern AI Workspace：清晰、安静、可信、效率优先。**

- 不做传统后台的密集蓝色按钮与大面积边框表格。
- 不做过度渐变、玻璃拟态、霓虹发光和无意义装饰。
- 中性灰白/深石墨为基础，蓝紫作为品牌强调色；状态色只表达真实状态。
- 卡片用于分组，不把每个字段都装进卡片；避免卡片墙。
- 图标统一线性风格；核心功能图标不使用 Emoji。
- 动效轻量，优先反馈和可理解性；尊重减少动态效果偏好。

### 两端定位

| 维度 | 用户前端 | 管理控制台 |
|---|---|---|
| 核心目标 | 完成对话、文件和任务 | 配置、观察、管理和排障 |
| 视觉密度 | 中低，强调专注 | 中高，强调扫描效率 |
| 主导航 | 对话、工作台、更多（能力发现）；最近任务在工作台内 | 8 个业务工作区 + 子导航 |
| 主要布局 | 会话侧栏 + 对话主区 + 辅助面板 | 工作区侧栏 + 页面头部 + 内容区 |
| 核心控件 | Composer、消息、模型选择、抽屉 | 数据表、筛选器、配置表单、状态面板 |

## 2. 设计令牌 Design Tokens

以下为第一版建议值，实施前可做小范围视觉校准；两端不得各自重新定义一套。

### 颜色

| Token | Light | Dark | 用途 |
|---|---|---|---|
| --ui-bg | #F5F7FB | #0E1420 | 页面底色 |
| --ui-surface | #FFFFFF | #171F2D | 主面板 |
| --ui-surface-2 | #F8FAFD | #1D2737 | 次级面板/输入区 |
| --ui-text | #202B3D | #E8EDF6 | 主文字 |
| --ui-text-2 | #59677C | #B7C2D3 | 次级文字 |
| --ui-muted | #657184 | #8794A8 | 辅助文字 |
| --ui-border | #E5EAF1 | #2A3547 | 分隔/边框 |
| --ui-brand | #6678EE | #8998FF | 品牌装饰、大字号强调、图形 |
| --ui-brand-strong | #5266DA | #A7B1FF | 主按钮底色/焦点 |
| --ui-on-brand | #FFFFFF | #0E1420 | 主按钮文字 |
| --ui-brand-ink | #4F5FD1 | #A7B1FF | 白底/浅底上的品牌文字与链接 |
| --ui-brand-soft | #EEF1FF | #242D4A | 选中背景 |
| --ui-success | #1D7755 | #55C99A | 成功 |
| --ui-warning | #8C5D1A | #E4B765 | 警告 |
| --ui-danger | #B84149 | #F07B83 | 危险 |
| --ui-info | #2F6BA8 | #79B5F0 | 信息 |

- 状态色必须配合文字/图标，不得只靠颜色表达。
- Light/Dark 两套主题以 WCAG 2.2 AA 为对比度目标：普通文本至少 4.5:1，大文本至少 3:1，界面边界/图形至少 3:1。
- `--ui-brand` 不作为 13–16px 白底正文颜色；浅底正文链接统一用 `--ui-brand-ink`，主按钮用 `--ui-brand-strong` 配 `--ui-on-brand`。深色主按钮 `#A7B1FF` 配 `#0E1420`，不得强行使用白字。
- 以下对比度按 WCAG 2.2 相对亮度公式实测（2026-12-12，sRGB）：

| 组合 | 对比度 | 结论 |
|---|---:|---|
| Light text / bg | 13.28:1 | 通过 |
| Light text-2 / surface | 5.74:1 | 通过 |
| Light muted / surface | 4.94:1 | 通过（辅助文字 11–12px） |
| Light muted / surface-2 | 4.73:1 | 通过 |
| Light brand-ink / surface | 5.40:1 | 通过 |
| White / brand-strong | 4.92:1 | 通过（主按钮） |
| Dark text / bg | 15.69:1 | 通过 |
| Dark text-2 / surface | 9.19:1 | 通过 |
| Dark muted / surface | 5.38:1 | 通过 |
| Dark brand-strong / brand-soft | 6.70:1 | 通过 |
| Light success / surface | 5.49:1 | 通过 |
| Light warning / surface | 5.68:1 | 通过 |
| Light danger / surface | 5.40:1 | 通过 |
| Light info / surface | 5.54:1 | 通过 |
| Dark success / surface | 8.04:1 | 通过 |
| Dark warning / surface | 8.86:1 | 通过 |
| Dark danger / surface | 6.19:1 | 通过 |
| Dark info / surface | 7.62:1 | 通过 |

- `#8B96A8` 白底仅 2.99:1、`#6678EE` 白底仅 3.83:1，均不得继续作为小字号文字色。若实现中改回旧值，视为对比度回归。
- 主题切换保留用户手动选择，尊重系统偏好，避免首屏闪白。
- 先盘点两个 CSS 文件的级联关系和旧组件依赖，不可只追加高优先级覆盖规则。

### 字体、间距与形态

| 项目 | 规范 |
|---|---|
| 字体 | Inter（本地可用时）+ PingFang SC / Microsoft YaHei / Noto Sans CJK SC 回退 |
| 页面标题 | 22–26px / 600–700 |
| 区块标题 | 14–16px / 600 |
| 正文 | 后台 13–14px；用户端 14–16px |
| 辅助信息 | 11–12px；关键说明不得过小，禁止 9/10px 正文/说明 |
| 间距 | 4 / 8 / 12 / 16 / 20 / 24 / 32 / 40 / 48px |
| 圆角 | 控件 8–10px；面板 12–16px；大容器 18–22px |
| 控件高度 | 桌面 36–40px；移动触控目标至少 44px |
| 阴影 | 仅浮层/抽屉使用；普通卡片优先边框分层 |
| 图标 | 16/18/20px 线性图标，同一语义同一图标；静态 SVG 中的字符占位不得进入实现 |

## 3. 用户前端 UI

### 3.1 信息架构
- 一级入口：对话、工作台、更多（能力发现）。最近任务、任务、文件属于工作台子视图，不单独做一级入口。
- 会话历史属于对话列表，不与工作台任务混在一起。
- “更多”聚合技能、资料库、知识库、联网和工具；区分“本条对话临时启用”与“账户级配置”。
- 协作、公告、工单、分享按权限放在更多/账户区域，不挤占聊天输入区。
- 账户设置按账号安全、对话偏好、模型/API、知识与记忆、外观、数据管理分组。
- 代码模式可预留入口；OpenCode P1 未获授权和运行验收前必须隐藏或禁用，不得展示假功能。
- 信息架构必须与功能整合规格一致：保留现有“更多”作为能力发现入口，不新增“能力中心”一级页面；`最近任务` 归入工作台的“任务/最近”子视图，不单独占用一级导航。
- “对话 / 工作 / 代码”是对话模式切换，不与左侧工作空间导航混为同一级。

### 3.2 主对话桌面布局

![用户端对话工作区设计稿](./ui-mockups/user-chat-workspace.svg)

- 左侧导航建议 260–280px，可折叠；顶部品牌区和新建对话清晰。
- 主内容最大宽度建议 820–900px，长消息阅读不随超宽屏无限拉伸；本设计稿按 820px 执行。
- 空状态提供欢迎语、常用任务卡和最近能力入口。
- Composer 固定在主内容底部安全区域。常驻控件只保留：输入框、附件、模型、能力、发送/停止；语音放在输入框次操作区，不重复占一行。
- “能力”弹层统一承载技能、资料库、通用助手、深度增强、强制联网、输出格式；“更多”菜单不再另做一套同义入口。
- Composer 上方持续显示真实启用状态：当前模型、通用助手、已选资料数、联网状态、附件数；状态来自实际选择/API，不显示模板默认值。
- 模型选择必须显示本地/云端、能力标签（工具、视觉、长上下文）和不可用原因；不得只显示“模型”两个字。
- 工作台/设置采用统一抽屉容器，统一尺寸、关闭方式和焦点管理。
- 消息区显示流式状态、停止生成、重试、复制、编辑、错误原因和上下文状态；状态必须来自真实 API/事件。

### 3.3 用户端状态设计

| 状态 | 视觉与交互 |
|---|---|
| 首次使用 | 欢迎标题、任务入口、隐私/数据说明 |
| 无会话 | 清晰空状态和新建按钮，不展示伪造历史 |
| 加载中 | 骨架屏；保留必要导航 |
| 生成中 | 显示模型/阶段/停止，避免按钮跳动 |
| 失败 | 错误原因、重试、复制诊断信息；不能显示成功 |
| 离线 | 顶部轻量状态条；区分服务不可达与模型不可用 |
| 无权限 | 说明所需权限，不展示必然失败的按钮 |
| 文件处理 | 上传、解析、入库分阶段显示，失败可追踪 |
| 未保存 | 离开设置面板前提示丢失风险 |

### 3.4 移动端
- 小于 900px：会话侧栏改抽屉，主内容占满宽度。
- 小于 600px：导航收敛为顶部菜单/底部轻导航；Composer 工具进入可滚动工具栏。
- 输入区适配 safe-area-inset-bottom 和软键盘。
- 消息操作放入单条消息更多菜单；抽屉全屏或近全屏。
- 关键触控目标至少 44×44px；不以 hover 作为唯一入口。

## 4. 管理控制台 UI

### 4.1 8 个业务工作区

| 工作区 | 首页 | 子视图（旧页签 ID 保留） |
|---|---|---|
| 运行与诊断 | 运行总览 | 运行总览 `overview`、调用日志 `requests`、系统诊断 `diagnose`、资源监控 `perf` |
| 模型中心 | 模型仓库 | 模型仓库 `models`、下载任务 `downloads`、引擎与部署 `deploy`、多机算力池 `cluster` |
| 模型接入与路由 | 模型供应商 | 模型供应商 `providers`、模型路由 `routes`、智能路由 `smart` |
| AI 能力中心 | 智能体管理 | 智能体 `agents`、技能 `skills`、工具与媒体 `tools`、助手预设 `presets`、提示词 `prompts`、扩展市场 `market`、插件 `plugins` |
| 知识与内容资产 | 知识库管理 | 知识库 `kb`、资料库 `library`、长期记忆 `memory`、附件解析 `parsing` |
| 用户与协作 | 用户管理 | 用户 `users`、组织成员 `partners`、团队 `squads`、公告 `announcements`、工单 `tickets`、对话分享 `conv-shares` |
| 门户、安全与接入 | 品牌与外观 | 品牌外观 `org`、前台配置 `front`、内容安全 `moderation`、登录认证 `auth`、API 接入 `api`、网络接入 `network`、联网检索 `websearch` |
| 系统运维 | 备份与恢复 | 备份恢复 `backup`、操作审计 `audit`、数据库 `database`、程序分发包 `share` |

- 左侧只显示工作区；进入后顶部显示子导航。每个工作区必须有首页、说明、子导航、主操作和状态说明。
- 搜索、Ctrl/Cmd+K、最近访问共用同一份导航元数据。当前产品没有“收藏”数据模型，本设计不新增收藏；若后续要做，必须先有服务端持久化、权限过滤和兼容方案。
- 工作区不新增第 40 个一级业务页签；旧 39 个 ID 是不可删除的稳定路由标识。
- 工作区侧栏不重复显示全部子页签；当前项在顶部子导航中高亮，侧栏仅显示工作区。

### 4.2 页面模板

| 模板 | 使用场景 | 标准结构 |
|---|---|---|
| Overview | 运行总览、工作区首页 | 标题/范围 → 指标 → 趋势 → 健康/待处理 |
| Resource List | 模型、用户、插件、知识资产 | 标题/主操作 → 搜索筛选 → 表格/卡片 → 分页 |
| Detail | 用户、模型、插件、任务详情 | 面包屑 → 对象摘要 → 子视图 → 操作区 |
| Editor | Provider、路由、智能体、提示词 | 标题/状态 → 分组表单 → 校验/预览 → 保存 |
| Task Center | 下载、解析、部署、备份任务 | 状态筛选 → 任务队列 → 进度/日志 → 重试/取消 |
| Security Center | 认证、API Key、网络、权限 | 风险说明 → 凭证/策略 → 验证 → 审计 |
| Maintenance | 数据库、备份恢复 | 前置检查 → 影响预览 → 二次确认 → 结果 |

### 4.3 管理台关键交互
- 工作区标题下说明“这里管理什么”，不要只放孤立标题。
- 同一工作区内使用横向子导航或二级导航，不再平铺 39 项。
- 表格统一排序、筛选、分页、行操作和空/加载/错误状态；窄屏切对象卡片或横向滚动。
- 搜索支持页面名、旧别名和对象内容，结果标注所在工作区。
- 列表行点击进入详情；危险操作放入明确的更多菜单。
- 长任务展示真实状态、阶段和更新时间；未知状态显示未知，不伪造 0% 或成功。
- 保存操作区分保存中、已保存、保存失败；离开未保存编辑器需提示。
- API Key/Provider Secret 只展示掩码；创建时明示仅显示一次，不允许回读明文。
- 删除、恢复、密钥轮换、发布、部署、备份恢复和数据库维护必须展示影响范围并二次确认。
- 审计日志只读，不提供普通修改/删除操作。

### 4.4 39 个旧页签兼容
- `nav-map.js` 的 39 个 ID 必须保留；旧 URL hash 仍能打开对应子视图。
- 规范路由仍为 `#<tab-id>`（如 `#models`、`#conv-shares`）。工作区只是视觉容器，不另造一套必须依赖的新 URL；如需层级化展示，只允许内部映射并在 `hashchange` 时归一化回旧 ID。
- 原页签名称保留为搜索别名；`TAB_MODULES`、`ADMIN_PATH_PERMISSIONS`、`wb_console_recent_tabs` 本地键和命令面板命中结果不得丢失。
- 工作区导航是新展示层，旧 ID 是稳定路由标识。未知 hash 回退到有权限的首个页，不显示空白页。
- 不新增第 40 个一级业务页签；新工作区是导航容器，不删除原子能力。
- 不允许因整合扩大权限：隐藏子导航不等于授权；所有写操作仍由服务端 `ADMIN_PATH_PERMISSIONS` + 角色校验执行。
- 不因 UI 合并删除 API、数据库表、字段、历史数据或审计记录。

## 5. 共用组件规范

必须统一 Button、Input/Select/Textarea、Search/FilterBar、Tabs/Breadcrumb、DataTable、StatusPill、EmptyState/Skeleton/ErrorState、Drawer/Dialog、Toast/InlineNotice、ConfirmDanger、SecretField、TaskProgress。

用户端还必须统一：ModelPicker、Composer、AttachmentTray、CapabilityPopover、ConversationItem、MessageActions、WorkbenchTaskCard。
管理端还必须统一：WorkspaceTabs、ResourceCard/List、DetailDrawer、EditorForm、TaskState、PermissionMatrix、MaintenanceWizard。

- 按钮状态：default / hover / focus / active / disabled / loading。loading 时禁止重复提交，文案保持动作语义。
- `ConfirmDanger` 必须显示对象名、影响范围、是否可恢复和取消路径；不得用 `window.confirm` 或一闪而过的 toast 代替。
- 对话框/抽屉需管理焦点：打开聚焦首控件，Tab 不逃逸，Esc 关闭后焦点返回触发控件；危险操作默认焦点在“取消”。
- 表单错误贴近字段；长任务显示真实进度、更新时间、阶段和失败原因；未知状态显示“未知”，不得伪造 0% 或成功。
- SecretField 只显示掩码；创建时说明“仅显示一次”，关闭后不可回读明文；复制动作给明确反馈。
- 表格必须有排序/筛选/分页/空态/加载/错误/行操作；窄屏切卡片或允许横向滚动，不隐藏关键列。
- 图标按钮必须有 accessible name；键盘可操作所有导航和动作。
- 焦点轮廓可见；颜色对比达到 WCAG 2.2 AA 目标。
- 尊重 prefers-reduced-motion；触屏操作不依赖 hover。
- 字符图标（`◉`、`▦`、`✧`、`♙` 等）只允许作为线框占位，U1 必须替换为统一线性 SVG 图标集，同一语义只保留一个图标。

## 6. 技术约束
- 保持当前静态 HTML + CSS + JavaScript ES modules；不擅自引入 React/Vue/Vite/Node 构建链。
- 现状有 4 个主样式文件：`frontend/app.css`（1715 行）、`frontend/app.ui.css`（1179 行）、`backend/console/console.css`（3165 行）、`backend/console/console-ui.css`（775 行）。四者各自定义 token，`console-ui.css` 还把一批旧变量别名到 `--ui-*`；必须先做变量所有权和级联审计，禁止继续追加覆盖规则。
- 设计令牌集中管理：建议新增 `frontend/ui/tokens.css` 作为两端唯一 token 源，旧变量只保留兼容别名；用户端 `app.css`/`app.ui.css` 与控制台 `console.css`/`console-ui.css` 只允许引用 token，不再各自定义同名值。具体文件位置在 U1 入口评审时确认，不能靠复制第三套。
- 保持 API、关键 DOM ID、事件委托、hash 导航和资源加载顺序兼容；改 ID 前做全仓引用审计。
- 控制台导航元数据只有一个权威来源；不复制 8 套菜单数组。
- 用户端与控制台主题分别持久化，但令牌语义一致。
- 不引入新数据库、Redis、消息队列或构建依赖。
- 本设计稿不授权代码修改、依赖安装、数据库迁移、OpenCode P1、Provider 调整、部署或发布。

## 7. 实施顺序与验收

### U0 设计确认
确认品牌色、主题默认值、移动端导航；核对本设计稿与功能整合规格。进入 U1 前必须完成：浅色/深色/手机用户端基线与后台深色基线确认、Composer 控件归属确认、8 工作区子导航确认、旧 hash 归一化确认、token 所有权确认。任一未确认，U1 只能做隔离样式实验，不得合并主分支。

### U1 设计系统
建立 tokens、按钮/输入/状态/表格/弹层/空态；验证 Light/Dark、键盘、对比度和窄屏。

### U2 后台壳层
实现 8 工作区、子导航、旧 hash 兼容、搜索/命令面板；逐一验证 39 个旧 ID。

### U3 后台页面
按页面模板迁移 39 页签；每页完成 API/权限/状态/错误/审计矩阵，不允许只换 CSS。

### U4 用户端
先主对话与 Composer，再会话、工作台、“更多”能力面板、设置和协作；覆盖桌面、平板、手机。

### U5 回归门禁
自动化测试、关键路径手工测试、视觉回归；未执行项目必须标为未验证。旧 URL、权限、API、数据和深色主题通过后才可合并。

### 验收清单
- [ ] 用户端桌面/平板/手机主路径可用（含深色）。
- [ ] Light/Dark 对比度通过（以本文件实测表为最低门槛）。
- [ ] 后台 8 工作区清晰，39 个旧 ID 与旧 hash 全部兼容。
- [ ] 每个工作区有子导航和首页，且不新增第 40 个一级页签。
- [ ] 页面模板一致，列表/表单/详情/任务状态统一。
- [ ] 所有按钮都有真实动作，失败时不显示成功。
- [ ] 服务端权限、CSRF、审计和危险操作确认保持有效。
- [ ] 无无效链接、空白页、死按钮、伪造指标或未解释状态。
- [ ] 键盘可达、焦点可见、移动触控尺寸合格。
- [ ] API、数据库、历史数据和配置兼容。
- [ ] 测试与视觉回归报告基于实际执行结果。

## 8. 设计稿资产
- 用户端：[浅色桌面](./ui-mockups/user-chat-workspace.svg)、[深色桌面](./ui-mockups/user-chat-workspace-dark.svg)、[浅色手机](./ui-mockups/user-chat-mobile.svg)
- 后台：[运行与诊断浅色](./ui-mockups/admin-overview.svg)、[运行与诊断深色](./ui-mockups/admin-overview-dark.svg)、[模型中心](./ui-mockups/admin-model-center.svg)

SVG 是结构和视觉方向示意，不是当前产品截图；示意数据不可在实施中伪装成真实运行数据。当前视觉稿覆盖用户端对话空态和后台 2 个工作区；其余用户流程与 6 个工作区以本文件的 7 类页面模板和组件契约表达，正式重构前需按 `ui-redesign-page-coverage.md` 补齐页面级验收稿。

## 9. 与功能整合规格的关系
本文件定义界面视觉、布局和交互反馈；backend-frontend-integration-spec.md 定义功能整合、API/权限/数据兼容。两份文件必须一起执行，不能只完成视觉层而遗漏业务逻辑。
