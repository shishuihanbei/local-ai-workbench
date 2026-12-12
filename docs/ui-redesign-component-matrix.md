> **状态：L2 参考/历史记录。唯一权威实施规格是 `docs/ui-redesign-final-spec.md`；与本文冲突时以该文件为准。**

# UI 重设计组件矩阵

- 基线：PR #5 head `9fc4de3...`，只读核对现有代码
- 目标：统一用户端与后台的组件语义、状态、可访问性和复用边界
- 约束：保留静态 HTML/CSS/ES modules；不引入 React/Vue/Vite；不新增第 40 个后台一级页签

## 1. 复用原则

1. **共享基础层，不共享页面壳。** token、排版、图标、Button、Input、StatusPill、DataTable、Drawer、Toast、ConfirmDanger、SecretField、TaskState 共用；用户 AppShell 与后台 AdminShell 分开。
2. **组件只管展示与交互，权限和真实状态来自 API。** 组件不得自行推断“有权限”“已完成”“进度 100%”。
3. **同一语义只有一个组件。** 不允许用户端一套按钮、后台一套按钮、旧页面再一套按钮。
4. **状态必须穷举。** 每个数据组件至少覆盖 loading、empty、error、ready、disabled；异步任务再加 queued/running/succeeded/failed/cancelled。
5. **危险操作统一走 ConfirmDanger。** 禁止 `window.confirm`、禁止默认焦点落在确认按钮、禁止没有对象名和影响范围。
6. **CSS 只做替换，不做无限追加。** 新组件类替换旧规则；旧类保留别名一个版本，随后删除。

## 2. 组件矩阵

### 2.1 基础组件

| 组件 | 现有实现 / 证据 | 目标形态 | 复用范围 | 关键状态与 API | 风险 | 阶段 |
|---|---|---|---|---|---|---|
| `TokenSource` | `app.css`、`app.ui.css`、`console.css`、`console-ui.css` 各自定义根变量 | 唯一 token 源 + 旧变量别名 | 全部 | Light/Dark、语义色、间距、圆角、阴影、字号 | 同名不同值导致级联覆盖 | U1 |
| `Typography` | 页面各自写字号，SVG 原 9–10px | 6 级字号 + 3 级说明层级 | 全部 | 11/12/13/14/16/20/28；正文不低于 13 | 低对比小字回退 | U1 |
| `Icon` | 字符图标 `◉▦✧♙◇⚙⌕` | 线性 SVG 图标集，16/18/20 | 全部 | `aria-hidden` / 可读 label | 字符图标跨平台错位 | U1 |
| `Button` | `.btn` 多套尺寸和颜色 | primary/secondary/ghost/danger + sm/md | 全部 | default/hover/focus/disabled/loading | 加载中重复提交 | U2 |
| `IconButton` | 顶栏圆按钮、表格行操作 | 32/36px，必须有 tooltip 和 aria-label | 全部 | pressed/disabled | 纯图标不可发现 | U2 |
| `Field` | 各页直接写 `label + input` | Label、说明、错误、必填、计数器 | 全部 | idle/focus/error/disabled/readonly | 错误只 toast，不落到字段 | U2 |
| `Input / Textarea / Select` | 各页原生控件 | 统一高度、边框、焦点环、只读态 | 全部 | 单行/多行/搜索/选择 | 后台密度与用户端不一致 | U2 |
| `Switch / Checkbox` | 设置页和后台混用 | 开关用于即时生效，复选框用于批量选择 | 全部 | on/off/indeterminate/disabled | 开关保存失败不回滚 | U2 |
| `SearchField` | 各页独立搜索框 | 带线性放大镜、清空、快捷键提示 | 后台列表、用户能力搜索 | idle/typing/loading/results | 搜索无结果无说明 | U2 |
| `FilterBar` | 后台筛选分散 | 搜索 + 筛选 chips + 清除 + 结果计数 | 后台列表页 | 多条件、可折叠 | 筛选条件不进入 URL | U3 |
| `Tabs` | 后台页签、工作台子视图、模型中心旧标签 | 一级工作区导航与二级子导航分离 | 后台、工作台 | active/disabled/overflow | 出现第三套标签 | U2 |
| `Breadcrumb` | 后台有面包屑，用户端无 | 工作区 / 子视图，不替代 hash | 后台 | 当前项、可点击祖先 | 与旧 hash 双轨 | U2 |
| `StatusPill` | 多页自写颜色 | success/warning/danger/info/neutral + 文本 | 全部 | 文本必填，不靠颜色 alone | 低对比、只靠颜色 | U1 |
| `Progress` | 下载、任务、备份各自实现 | 确定进度 / 不确定进度两态 | 后台任务、工作台 | value、label、source | 假进度、99% 卡死 | U3 |
| `EmptyState` | 各页文案不一 | 图标 + 标题 + 一句说明 + 主操作 | 全部 | 无数据/无权限/未配置/搜索无结果 | 把无权限说成无数据 | U2 |
| `Skeleton` | 部分页面有 spinner | 列表/卡片/详情骨架 | 全部 | loading | 布局跳动 | U2 |
| `ErrorPanel` | 多数只 toast | 页内错误 + 重试 + trace id | 全部 | 网络/权限/校验/服务异常 | 错误被吞 | U2 |
| `Toast` | 现有全局提示 | 成功/失败/警告，3–5 秒，可关闭 | 全部 | 成功不替代字段错误 | 假成功 | U2 |
| `InlineNotice` | 部分页面有说明条 | info/warning/danger，带操作 | 全部 | 持久说明 | 与 toast 混用 | U2 |
| `ConfirmDanger` | `backend/console/shared/dom.js:27` `confirmInline`：插入条、默认焦点在确认、无焦点陷阱 | 模态：对象名、影响、可恢复性、确认词、取消默认焦点、Esc、焦点返回 | 全部危险操作 | `{title, objectName, impact, recoverable, confirmText}` | 误删、误恢复、误撤销 | U2 |
| `SecretField` | API Key / Provider Key 各页不同 | 只写不读、掩码、显示一次、复制、轮换 | 后台 API/Provider/Auth | 空/已配置/已轮换 | 密钥回显、日志泄露 | U2 |
| `TaskState` | 下载/备份/工单/解析各自状态词 | queued/running/succeeded/failed/cancelled/timeout | 后台任务、工作台 | `{state, progress, startedAt, error, cancelable}` | 状态词不一致、假终态 | U3 |
| `DataTable` | 后台多页各写表格 | 表头、排序、分页、选择、行操作、空/错/载 | 后台列表、审计 | 列配置、固定列、窄屏卡片化 | 横向溢出、操作列丢失 | U3 |
| `DetailDrawer` | 多数用跳页或弹窗 | 右侧抽屉，保留列表上下文 | 后台详情、用户设置 | open/close、Esc、焦点返回、宽屏 | 抽屉内再套弹窗 | U3 |
| `EditorForm` | 各页表单独立 | 分组、字段级校验、脏检查、保存栏 | 后台编辑、用户设置 | dirty/saving/saved/error/conflict | 保存无反馈、离页丢失 | U3 |
| `CommandPalette` | `shell.js` Ctrl/Cmd+K | 搜索页签、旧别名、最近访问 | 后台 | 键盘上下、Enter、Esc | 与工作区导航冲突 | U4 |
| `RecentTabs` | `wb_console_recent_tabs` 最多 5 条 | 最近访问列表，不做收藏 | 后台 | 读写 localStorage | 被误做成收藏 | U4 |
| `PermissionMatrix` | 角色页勾选模块 | 模块 × 角色矩阵，服务端目录驱动 | 后台用户与协作 | granted/denied/loading | 前端勾选即授权 | U5 |
| `MaintenanceWizard` | 备份/恢复/数据库各自流程 | 步骤条、风险提示、校验、执行、结果 | 后台系统运维 | step/validating/running/failed/rollback | 恢复覆盖当前数据 | U5 |

### 2.2 用户端组件

| 组件 | 现有实现 / 证据 | 目标形态 | 关键状态 | 风险 | 阶段 |
|---|---|---|---|---|---|
| `AppShell` | `frontend/index.html` 三段布局 | 顶栏 + 侧栏 + 主区 + 可选右栏 | 桌面/平板/手机 | 主内容被滚动层裁切 | U4 |
| `SidebarNav` | 新工作任务/新对话/工作台/更多 | 新对话/工作台/更多；最近对话分组 | 展开/折叠/移动抽屉 | 入口层级过多 | U4 |
| `ConversationItem` | 最近对话列表 | 标题、时间、当前高亮、更多操作 | active/hover/menu | 删除与切换冲突 | U4 |
| `MessageBubble` | `messages` 消息流 | 用户/助手/系统/工具四种角色 | streaming/error/edited | 长文、代码、表格溢出 | U4 |
| `MessageActions` | 复制/编辑/重试分散 | 复制、编辑、重试、重新生成、引用 | hover/focus/disabled | 流式中误操作 | U4 |
| `Composer` | 9 类控件 + 更多菜单 | 输入、附件、模型、能力、发送/停止 | idle/typing/attaching/streaming/error | 控件过多、重复入口 | U4 |
| `ModelPicker` | 顶部 `modelSelect` + `modelHint` | Composer 内模型按钮 + 弹层 | ready/unavailable/loading/no-permission | 不可用仍可选 | U4 |
| `CapabilityPopover` | 技能/资料库/助手/深度/输出/联网分散 | 一个“能力”弹层 + 已选标签 | open/selected/disabled | 与“更多”重复 | U4 |
| `AttachmentTray` | `attachList`、`attachVisionHint` | 文件行、缩略图、解析状态、移除 | uploading/parsing/ready/failed | 图片模型不支持视觉 | U4 |
| `WorkbenchTaskCard` | 工作台任务列表 | 任务名、状态、进度、下一步、取消 | queued/running/failed | 假进度、无入口 | U4 |
| `SettingsPanel` | 设置抽屉多分组 | 左侧分组 + 右侧表单 + 保存栏 | dirty/saving/error | 设置项无后端 | U4 |
| `ShareDialog` | 分享按钮 + 范围 | 公开/团队/密码/有效期/复制链接 | creating/created/revoked | 撤销后仍可访问 | U4 |
| `ThemeToggle` | 顶栏主题按钮 | Light/Dark/System 三态 | 即时切换、持久化 | 深色对比度回退 | U4 |

### 2.3 后台组件

| 组件 | 现有实现 / 证据 | 目标形态 | 关键状态 | 风险 | 阶段 |
|---|---|---|---|---|---|
| `AdminShell` | `backend/console/index.html` 侧栏 + 主区 | 侧栏 250px + 页头 + 工作区子导航 + 内容 | 桌面/窄屏 | 子导航被塞进侧栏 | U2 |
| `WorkspaceTabs` | 无统一组件；模型中心旧标签 | 8 工作区固定顺序，当前项高亮，overflow 折叠 | active/disabled | 第 40 个一级页签 | U2 |
| `PageHeader` | 各页标题样式不一 | 标题、说明、主操作、次操作、面包屑 | 默认/加载/错误 | 主操作不突出 | U2 |
| `KpiCard` | 总览 4 卡 | 指标、值、单位、趋势、时间范围 | ready/no-data/error | 缺失值显示 0 | U3 |
| `ChartCard` | 总览趋势 | 标题、图例、时间轴、空态、tooltip | loading/empty/error | 用假曲线填充 | U3 |
| `HealthList` | 总览健康项 | 名称、状态、说明、操作 | healthy/warning/down | 与异常列表语义混 | U3 |
| `AlertList` | 总览异常 | 严重度、对象、时间、处理入口 | new/ack/ignored | “备份完成”混进异常 | U3 |
| `ResourceCard` | 模型卡 | 名称、来源、大小、量化、状态、操作 | ready/downloading/error | 卡片墙过密 | U3 |
| `ProviderRow` | 供应商表/卡 | 名称、类型、模型数、Key 状态、测试 | configured/untested/error | Key 回显 | U3 |
| `RouteEditor` | 路由页 JSON/表单 | 本地/云端排序、备用、预览 | valid/invalid/saving | 保存未校验 | U3 |
| `TaskRow` | 下载/部署/备份/解析 | 任务、阶段、进度、耗时、错误、操作 | queued/running/failed | 取消不生效 | U3 |
| `UserRow` | 用户/成员表 | 账号、角色、模型权限、配额、状态 | active/disabled | 组织与账号重复 | U3 |
| `RoleMatrix` | 角色页 | 模块 × 角色，服务端目录 | granted/denied | 越权 | U3 |
| `IntegrationCard` | 品牌/前台/认证/API/网络/检索 | 配置状态、测试、保存、文档链接 | unconfigured/ok/fail | 测试按钮假成功 | U3 |
| `BackupWizard` | 备份页 | 创建、校验、恢复预览、执行、结果 | idle/validating/running/failed | 恢复不可逆 | U5 |
| `AuditTable` | 审计页 | 只读表、过滤、trace | loading/empty | 可编辑 | U5 |
| `DatabasePanel` | 数据库页 | 引擎、迁移、SQL 沙箱、备份 | connected/error | 任意 SQL | U5 |

## 3. 设计稿到组件映射

| 设计稿 | 覆盖组件 | 未覆盖组件 |
|---|---|---|
| `user-chat-workspace.svg` | AppShell、SidebarNav、ConversationItem、Composer、ModelPicker、CapabilityPopover、StatusBar | MessageBubble、MessageActions、AttachmentTray、WorkbenchTaskCard、SettingsPanel |
| `user-chat-workspace-dark.svg` | 同上 + Dark token | 同上 |
| `user-chat-mobile.svg` | AppShell 移动布局、Composer 移动态 | 侧栏抽屉、软键盘、工作台 |
| `admin-overview.svg` | AdminShell、WorkspaceTabs、PageHeader、KpiCard、ChartCard、HealthList、AlertList | DataTable、DetailDrawer、TaskState |
| `admin-overview-dark.svg` | 同上 + Dark token | 同上 |
| `admin-model-center.svg` | AdminShell、WorkspaceTabs、PageHeader、SearchField、ResourceCard、StatusPill、TaskRow（局部） | DataTable、DownloadTask 全页、DetailDrawer |

## 4. CSS 改造方案

### 4.1 现状事实

| 文件 | 行数 | 字节 | 角色 |
|---|---:|---:|---|
| `frontend/app.css` | 1715 | 114,612 | 用户端基础布局 |
| `frontend/app.ui.css` | 1179 | 52,374 | 用户端视觉层，含两处 `:root` |
| `frontend/media.css` | 274 | 5,650 | 用户端响应式 |
| `backend/console/console.css` | 3165 | 206,090 | 后台基础布局 |
| `backend/console/console-ui.css` | 775 | 37,575 | 后台视觉层 |

已确认的冲突：

- `app.ui.css` 第 2 行定义 `--ui-ink/#182945`、`--ui-text/#58657a`、`--ui-muted/#8f9aab`；第 637 行又定义 `--ui-ink/#17191f`、`--ui-text/#424a58`、`--ui-muted/#8b93a3`、`--brand/#2f6bff`。
- `console-ui.css` 定义 `--ui-brand/#4f6ef7`、`--ui-brand-strong/#3855dc`、`--ui-muted/#5d6a80`。
- 设计系统目标为 `--ui-brand/#6678EE`、`--ui-brand-strong/#5266DA`、`--ui-muted/#657184`。
- `frontend/app.css` 还有 `--brand/#4f6ef7`、`--muted/#8a90a2`。

### 4.2 改造顺序

1. **U1：建立唯一 token 源。** 新增 `frontend/ui/tokens.css` 作为 Light/Dark 语义值的唯一来源；在 `frontend/index.html` 与 `backend/console/index.html` 中先于现有 CSS 引入。
2. **U1：旧变量别名。** 把 `--brand`、`--muted`、旧 `--ui-*` 映射到新 token；删除 `app.ui.css` 第 637 行重复 `:root`，不再新增第二套同名变量。
3. **U2：基础组件替换。** 在 `app.ui.css` / `console-ui.css` 内替换旧 `.btn`、`.card`、`.field`、`.table` 规则，不追加“补丁式”覆盖；每替换一类，删除对应旧规则。
4. **U2：壳层。** 用户 AppShell、后台 AdminShell、WorkspaceTabs 用低特异性类实现；页面只组合组件，不重写壳。
5. **U3：数据组件。** DataTable、DetailDrawer、EditorForm、TaskState、ConfirmDanger、SecretField 先在后台 3 个代表页（models、users、backup）落地，再推广。
6. **U4：用户端。** Composer、MessageBubble、AttachmentTray、WorkbenchTaskCard、SettingsPanel 按真实控件顺序替换。
7. **U5：收口。** 删除旧选择器、旧字符图标、旧 9/10px 字号、旧颜色常量；跑 CSS 级联审计，确保无同名多值。

### 4.3 禁止事项

- 不新增第 5 个通用 CSS 层来“压住”旧样式。
- 不使用 `!important` 作为常规覆盖手段。
- 不在 JS 里内联颜色和字号。
- 不把 39 个页签的样式复制 39 份；页面只使用组件类 + 少量布局类。
- 不删除旧类名，直到确认没有模板、脚本或用户自定义主题引用。

## 5. 可访问性与测试契约

每个组件必须满足：

- 键盘可操作，焦点可见；模态有焦点陷阱、Esc、焦点返回。
- 图标按钮有 `aria-label`；装饰图标 `aria-hidden`。
- 状态不只靠颜色，必须有文本。
- 表单错误关联到字段，`aria-describedby`；错误摘要可聚焦。
- 表格有表头语义；排序、选择、分页可用键盘。
- 动态消息用 `aria-live=polite`；危险确认用 `role=dialog` + `aria-modal`。
- 触控目标不小于 44×44（移动端）。
- 深色和浅色都跑同一组对比度检查。

组件验收顺序：

1. 静态 HTML 结构。
2. CSS token 和对比度。
3. 键盘与焦点。
4. 空/载/错/禁用状态。
5. 真实 API 成功、失败、超时、重复提交。
6. 1280/1024/390 三档截图。

未执行上述运行时检查前，不得在报告或 PR 中标记“组件验收通过”。
