# 组件最终契约

- 状态：`ui-redesign-final-spec.md` 的规范性附录 C
- 目标：统一用户端与后台的组件语义、状态、可访问性和复用边界
- 约束：静态 HTML/CSS/ES modules；不引入 React/Vue/Vite；不新增业务页签

## 1. 分层

| 层 | 组件 | 共用范围 |
|---|---|---|
| 基础 | Token、Typography、Icon、Button、IconButton、Field、Input、Textarea、Select、Switch、Checkbox、Search、StatusPill、Progress、Empty、Skeleton、ErrorPanel、Toast、InlineNotice | 两端 |
| 数据 | DataTable、FilterBar、ResourceCard、DetailDrawer、EditorForm、TaskRow/TaskState、SecretField、ConfirmDanger、PermissionMatrix、MaintenanceWizard | 主要后台；Confirm/Secret/Task 两端 |
| 用户 | AppShell、SidebarNav、ConversationItem、MessageBubble、MessageActions、Composer、ModelPicker、CapabilityPopover、AttachmentTray、WorkbenchTaskCard、SettingsPanel、ShareDialog、ThemeToggle | 用户端 |
| 后台 | AdminShell、WorkspaceTabs、PageHeader、KpiCard、ChartCard、HealthList、AlertList、ProviderRow、RouteEditor、IntegrationCard、BackupWizard、AuditTable、DatabasePanel | 后台 |

共享基础层不共享页面壳；同一个语义只能有一个组件实现。

## 2. 状态契约

所有数据组件至少覆盖：

- `loading`：骨架或明确加载，不显示空数据。
- `empty`：说明为什么空 + 主操作；无权限不能说成无数据。
- `error`：页内错误 + 重试 + trace/错误码；不能只 toast。
- `ready`：真实数据。
- `disabled`：不可用原因可见。
- `dirty`：有未保存修改（表单/编辑器）。
- `saving`：防重复提交。
- `saved`：回读服务端成功。
- `conflict`：版本/更新时间冲突，提供刷新/覆盖选择。

异步任务再加 `queued/running/succeeded/failed/cancelled/timeout/unknown`。任务进度只来自后端；未知时显示“进行中（进度未知）”。

## 3. 基础组件

| 组件 | 结构 / API | 状态 | 可访问性 | 复用与禁止 |
|---|---|---|---|---|
| `Button` | `variant=primary/secondary/ghost/danger`；`size=sm/md`；`loading` | default/hover/focus/active/disabled/loading | 真实 `<button>`；loading 时 `aria-busy` | 一个页面只保留一套按钮样式；禁止伪按钮 |
| `IconButton` | `label` 必填，`icon` 线性 SVG | default/pressed/disabled | `aria-label` + tooltip；焦点可见 | 不允许无标签图标按钮 |
| `Field` | `label`、`hint`、`error`、`required`、`counter` | idle/focus/error/readonly | label 关联；错误 `aria-describedby` | 错误必须贴近字段 |
| `Input/Textarea/Select` | 统一高度 36–40；移动 44 | 同上 | 键盘、粘贴、IME | 禁止每页自定义高度 |
| `Switch` | 即时生效；`pending` 状态 | on/off/loading/error | `role=switch`、`aria-checked` | 保存失败必须回滚 |
| `Search` | 输入 + 清除 + 快捷键提示 | idle/typing/loading/results/empty | 搜索框 label | 搜索无结果与空库分开 |
| `StatusPill` | `tone=success/warning/danger/info/neutral`；文本必填 | — | 文本 + 颜色；不颜色独用 | 不用 emoji 代替状态 |
| `Progress` | 确定/不确定；`source=backend` | determinate/indeterminate/unknown | `role=progressbar` + 文本 | 禁止本地定时器伪造 |
| `Empty` | 图标 + 标题 + 说明 + 主操作 | empty/no-permission/not-configured/search-empty | 标题可读 | 无权限必须单独文案 |
| `Skeleton` | 行/卡/详情骨架 | loading | `aria-busy` | 不阻塞导航 |
| `ErrorPanel` | 标题 + 原因 + 重试 + trace | network/permission/validation/server | 错误摘要可聚焦 | 不把错误吞成 toast |
| `Toast` | 成功/失败/警告；3–5 秒 | show/hide | `aria-live=polite` | 不替代字段错误和页内错误 |
| `InlineNotice` | info/warning/danger + 操作 | persistent | 可读 | 与 toast 语义分开 |

## 4. 数据与安全组件

| 组件 | 结构 / API | 状态 | 可访问性 | 复用与禁止 |
|---|---|---|---|---|
| `DataTable` | 列配置、排序、分页、选择、行操作 | loading/empty/error/ready | 表头语义、键盘排序、分页 | 窄屏卡片化；不隐藏关键列 |
| `FilterBar` | 搜索 + 筛选 chips + 清除 + 计数 | idle/applied/empty | 每个 chip 可移除 | 筛选应可回到 URL/状态 |
| `ResourceCard` | 名称、来源、元信息、状态、主操作 | ready/loading/error | 卡片可聚焦 | 卡片不堆成墙；列表优先 |
| `DetailDrawer` | 右侧抽屉；`title`、`onClose` | open/loading/error | `role=dialog`、焦点陷阱、Esc、焦点返回 | 抽屉内不再套抽屉 |
| `EditorForm` | 分组、字段、校验、保存栏 | dirty/saving/saved/error/conflict | 错误摘要、未保存提示 | 关闭前必须提示未保存 |
| `TaskState` | `{state, progress, startedAt, updatedAt, error, cancelable}` | queued/running/succeeded/failed/cancelled/timeout/unknown | 文本状态 + 时间 | 未知不显示 0%；终态必须回读 |
| `SecretField` | 只写、掩码、创建仅显示一次、复制、轮换 | empty/configured/revealed-once | 不读取明文；复制反馈 | 禁止回显 Key/Secret |
| `ConfirmDanger` | 见危险操作规格 | open/confirming/executing/error | `role=alertdialog`、默认焦点取消、焦点陷阱、Esc | 禁止 `window.confirm` |
| `PermissionMatrix` | 模块 × 角色，服务端目录驱动 | loading/ready/error | 表头、勾选可键盘 | 前端勾选不等于授权；保存需服务端 |
| `MaintenanceWizard` | 步骤、前置检查、影响预览、执行、结果 | checking/preview/confirming/running/failed/succeeded | 步骤可读、危险默认取消 | 不跳过预览和备份 |

## 5. 用户端组件

| 组件 | 结构 / API | 状态 | 关键约束 | 设计稿 |
|---|---|---|---|---|
| `AppShell` | 顶栏 + 侧栏 + 主区；移动抽屉 | desktop/tablet/mobile | 主内容不被滚动层裁切 | `user-chat-*` |
| `SidebarNav` | 对话、工作台、更多、最近对话 | expanded/collapsed/mobile | 一级不超过 3 项；不新增“能力中心” | `user-chat-workspace.svg` |
| `ConversationItem` | 标题、时间、当前、更多 | active/hover/menu | 删除/重命名有确认 | `user-chat-conversation.svg` |
| `MessageBubble` | 用户/助手/系统/工具四角色 | streaming/error/edited | 长文、代码、表格不溢出 | `user-chat-conversation.svg` |
| `MessageActions` | 复制、编辑、重试、重新生成、引用 | hover/focus/disabled | 流式中禁用；操作有反馈 | 同上 |
| `Composer` | 输入、附件、模型、能力、发送/停止、语音 | 六态见用户流程 | 常驻只 5 类；禁止重复菜单 | `user-composer-states.svg` |
| `ModelPicker` | 模型名、来源、能力、不可用原因 | ready/unavailable/loading/no-permission | 不可用不能发送 | 同上 |
| `CapabilityPopover` | 技能、资料库、助手、深度、联网、格式 | open/selected/disabled | 每个开关写明作用范围 | 同上 |
| `AttachmentTray` | 文件行、缩略图、解析、移除 | uploading/parsing/ready/failed | 图片模型不支持视觉时有提示 | `user-attachments.svg` |
| `WorkbenchTaskCard` | 任务名、状态、进度、下一步、取消 | queued/running/failed | 真实进度；未知不伪造 | `user-workbench.svg` |
| `SettingsPanel` | 左侧分组 + 右侧表单 + 保存栏 | dirty/saving/error | 未保存离页提示 | `user-settings.svg` |
| `ShareDialog` | 范围、密码、有效期、复制、撤销 | creating/created/revoked | 撤销后链接失效 | `user-collab-share.svg` |
| `ThemeToggle` | Light/Dark/System | 即时切换 | 持久化；对比度不回退 | 用户端深色稿 |

## 6. 后台组件

| 组件 | 结构 / API | 状态 | 关键约束 | 设计稿 |
|---|---|---|---|---|
| `AdminShell` | 250px 侧栏 + 页头 + 子导航 + 内容 | desktop/narrow | 8 工作区；不新增第 40 | `admin-*` |
| `WorkspaceTabs` | 8 工作区，当前项高亮 | active/disabled/overflow | 旧 ID 仍是路由；侧栏不重复 39 项 | 所有后台稿 |
| `PageHeader` | 标题、说明、主/次操作、面包屑 | default/loading/error | 主操作只一个 | 所有后台稿 |
| `KpiCard` | 指标、值、单位、趋势、时间范围 | ready/no-data/error | 缺失值不显示 0 | `admin-overview.svg` |
| `ChartCard` | 标题、图例、时间轴、tooltip | loading/empty/error | 不用假曲线 | 同上 |
| `HealthList` | 名称、状态、说明、操作 | healthy/warning/down | 与异常列表分开 | 同上 |
| `AlertList` | 严重度、对象、时间、处理 | new/ack/ignored | “备份完成”不进异常 | 同上 |
| `ProviderRow` | 类型、BaseURL、Key 状态、测试 | configured/untested/error | Key 不回显 | `admin-provider-editor.svg` |
| `RouteEditor` | 顺序、映射、备用、预览 | valid/invalid/saving | 保存前校验/预览 | `admin-routing-home.svg` |
| `IntegrationCard` | 配置状态、测试、保存 | unconfigured/ok/fail | 测试不能假成功 | `admin-portal-security-home.svg` |
| `BackupWizard` | 创建/校验/恢复预览/执行 | checking/preview/running/failed | L4；备份+预览令牌 | `admin-backup-database.svg` |
| `AuditTable` | 只读事实表 | loading/empty/error | 不提供编辑/删除 | `admin-ops-home.svg` |
| `DatabasePanel` | 引擎、迁移、SQL、quick_check | connected/error | 移动只读；L4 | `admin-backup-database.svg` |

## 7. 事件与数据契约

1. 组件的 loading/error 状态必须由请求结果驱动，不由组件内部超时推断。
2. 所有写操作返回 `ok` 与资源版本/更新时间；前端保存成功后回读或使用返回值，不用本地假设。
3. 删除/恢复/发布/密钥/备份/数据库操作必须带 `previewToken` 或等价的服务端确认凭证；没有预览不得执行。
4. 表格分页/排序/筛选使用服务端参数；前端不一次性加载全量。
5. 组件不自行判断权限；权限由 API 返回 401/403，UI 只显示原因。
6. 每个弹层/抽屉打开时记录触发元素，关闭后焦点返回。
7. 每个不可逆动作完成后给结果和审计 id；失败保留错误码和 trace。

## 8. 可访问性与响应式

- 键盘可达；焦点可见；模态焦点陷阱；Esc 关闭；关闭后焦点返回。
- 图标按钮有 `aria-label`；装饰图标 `aria-hidden`。
- 状态有文本；错误有字段关联；动态消息 `aria-live=polite`。
- 触控目标移动端 ≥44×44；不以 hover 为唯一入口。
- 200% 缩放不裁切关键操作；窄屏表格卡片化。
- 深色/浅色共用同一语义 token，不各自写一套颜色。

## 9. 组件验收

每个组件至少通过：

1. 静态结构/HTML 解析。
2. Light/Dark 对比度。
3. 键盘/焦点/Esc/焦点返回。
4. loading/empty/error/disabled/ready 五态。
5. 成功、失败、超时、重复提交。
6. 1280/1024/390 三档截图。

未执行运行时检查前，不得标记“组件验收通过”。

## 10. 关联文件

- 权威规格：`ui-redesign-final-spec.md`
- 用户流程：`ui-redesign-user-journey-final.md`
- Token：`ui-redesign-token-final-spec.md`
- 危险操作：`ui-redesign-dangerous-action-spec.md`
- 验收：`ui-redesign-final-acceptance-checklist.md`
