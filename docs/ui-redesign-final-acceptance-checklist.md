# 最终验收清单

- 状态：`ui-redesign-final-spec.md` 的规范性附录 H
- 用途：设计定稿验收 + 实施阶段逐项验收
- 结论规则：**只有 8 项 GATE 全部闭合，才能说“可以进入正式 UI 重构”；生产合并/部署另设 NO-GO**

## 1. 设计阶段结论口径

本轮是只读审阅 + 文档/SVG 定稿，不启动应用、不点 39 页、不跑 27 流程回归、不做权限/CSRF/上传/备份/数据库运行时测试。因此：

- 可以说：规格层 GATE-01–08 闭合；设计稿覆盖关键复杂交互；可进入正式 UI 重构。
- 不能说：运行时功能全部通过；生产已合规；39 页已逐页验收。
- 生产合并/部署继续 **NO-GO**，直到 P0 实施项完成。

## 2. 8 项 GATE

| GATE | 闭合标准 | 当前状态 | 证据 | 剩余风险 |
|---|---|---|---|---|
| GATE-01 页面覆盖 | 39/39 页签有工作区、模板、信息、操作、API、权限、四态、危险、移动、设计稿判断 | 规格闭合 | `ui-redesign-39-tabs-final-matrix.md` 39 行；STATIC 39/39；pane 39/39 | 运行时未逐页点击 |
| GATE-02 Composer | 真实控件、六态、权限、反馈闭合 | 规格闭合 | `ui-redesign-final-spec.md` Composer 契约；`ui-redesign-user-journey-final.md` 六态；`user-composer-states.svg` | 未做真实附件/语音/流式测试 |
| GATE-03 路由 | 旧 hash、39 映射、收藏/最近/别名/回退 | 规格闭合 | `ui-redesign-route-compatibility.md`；39 hash 表 | 浏览器收藏/深链未运行时验证 |
| GATE-04 Token | 唯一 token 源、旧变量迁移、级联清理、无补丁层 | 规格闭合 | `ui-redesign-token-final-spec.md`；三套冲突已列出 | CSS 未修改；最终变量值需实施验证 |
| GATE-05 ConfirmDanger | 对象/范围/数量/可恢复/后果/取消/焦点/Esc/陷阱/返回/服务端二次校验/审计 | 规格闭合 | `ui-redesign-dangerous-action-spec.md` | 现 `confirmInline` 未改；无运行时测试 |
| GATE-06 真实状态 | 状态只来自后端，未知显示未知 | 规格闭合 | `ui-redesign-final-spec.md` 状态机；组件契约 TaskState | 后端任务状态接口未逐一核验 |
| GATE-07 规格唯一 | 唯一权威 L0；重复内容归并 | 闭合 | `ui-redesign-final-spec.md` 文档层级与归并决定 | 旧文件仍需加“参考/历史”横幅 |
| GATE-08 权限审计 | 角色/模块/CSRF/API/审计/删除/恢复/发布/密钥/备份/数据库边界 | 规格闭合；现状有缺口 | `ui-redesign-permission-audit-matrix.md` | CSRF 统一门禁缺失（IMP-01）；审计逐端点覆盖未核验 |

**GATE-08 说明**：规格层已闭合（每类边界、UI 规则、危险确认、审计字段都有定义）。但“现状已合规”不成立：CSRF 只在 logout/password 显式校验。IMP-01 是生产上线阻断项，不是 UI 重构阻断项。

## 3. 覆盖验收

### 3.1 后台 39 页

- [x] 39/39 旧 ID 均映射，无删除、无新增第 40。
- [x] 39/39 有工作区、模板、主要信息、主要操作、API 前缀、权限模块、四态、危险级别、移动方式。
- [x] 8/8 工作区有首页设计稿。
- [x] 39/39 有页面级设计引用；其中 7 页有独立稿或子页稿，32 页以工作区首页为锚点。
- [ ] 39/39 逐页运行时点击验收（实施阶段）。
- [ ] 39/39 权限/空/错/加载运行时截图（实施阶段）。

### 3.2 用户 27 流程

- [x] 27/27 流程有入口、步骤、UI 状态、API 前缀、权限边界、设计稿/验收方式。
- [x] Composer 六态定义。
- [x] 登录/注册、首次/空会话、正常/多轮、流式/停止/重生成/编辑重发、模型不可用、服务不可用、附件/解析/文件列表、智能体/技能/资料库/通用助手/深度/输出/更多/语音、工作台/最近任务、能力中心、设置、协作/分享、移动软键盘/安全区。
- [ ] 27/27 运行时回归（实施阶段）。
- [ ] 真实软键盘/安全区真机测试（实施阶段）。

## 4. 设计稿验收

### 4.1 用户端

| 设计稿 | 必含 | 状态 |
|---|---|---|
| `user-chat-workspace.svg` | 侧栏、主对话、Composer 默认态、模型、附件 | 已有/已修订 |
| `user-chat-workspace-dark.svg` | 完整深色对话 + Composer | 重绘 |
| `user-chat-mobile.svg` | 390×844 完整对话 + 安全区 | 重绘 |
| `user-chat-conversation.svg` | 多轮、流式、操作、错误 | 新增 |
| `user-composer-states.svg` | 默认/展开/生成中/附件/模型不可用/移动 | 新增 |
| `user-attachments.svg` | 上传/解析/失败/移除/图片限制 | 新增 |
| `user-workbench.svg` | 任务列表/状态/真实进度/最近 | 新增 |
| `user-settings.svg` | 分组/表单/保存/危险 | 新增 |
| `user-auth.svg` | 登录/注册/错误/加载 | 新增 |
| `user-capability-center.svg` | 技能/资料库/助手/搜索/空 | 新增 |
| `user-collab-share.svg` | 分享创建/复制/撤销 | 新增 |

### 4.2 后台

| 设计稿 | 必含 | 状态 |
|---|---|---|
| `admin-overview.svg` | 8 工作区、KPI、图表、健康、异常 | 已有 |
| `admin-overview-dark.svg` | 深色运行诊断 | 已有 |
| `admin-model-center.svg` | 模型仓库列表/筛选/状态 | 已有 |
| `admin-routing-home.svg` | 供应商/路由/智能策略 | 新增 |
| `admin-capability-home.svg` | 智能体/技能/工具/提示词/市场 | 新增 |
| `admin-knowledge-home.svg` | 知识库/资料/记忆/解析 | 新增 |
| `admin-users-home.svg` | 用户/伙伴/团队/公告/工单/分享 | 新增 |
| `admin-portal-security-home.svg` | 组织/前台/审核/登录/API/网络/检索 | 新增 |
| `admin-ops-home.svg` | 备份/审计/数据库/程序包 | 新增 |
| `admin-model-detail.svg` | 详情/版本/引用/危险 | 新增 |
| `admin-provider-editor.svg` | 表单/密钥/测试/路由预览 | 新增 |
| `admin-download-tasks.svg` | 任务状态/进度/取消/重试 | 新增 |
| `admin-permission-matrix.svg` | 模块×角色/保存 | 新增 |
| `admin-backup-database.svg` | 备份/恢复预览/迁移/SQL | 新增 |

### 4.3 已执行的设计稿检查（2026-12-12）

| 检查 | 结果 |
|---|---|
| XML 解析 | 25/25 通过 `xml.etree.ElementTree` |
| Chrome headless 渲染 | 25/25 成功，无失败文件 |
| 最小字号 | 25/25 ≥11 |
| 页面级设计引用 | 39/39；其中 7 个独立稿、32 个工作区首页锚点 |
| 逐像素视觉回归 | 未执行 |
| 全量文字溢出/重叠检测 | 未执行；仅关键页人工检查 |

### 4.4 SVG 技术验收


- [x] 每个文件 XML 可解析（25/25，2026-12-12）。
- [x] viewBox 正确；桌面 1440×900/1010，移动 390×844（25/25）。
- [x] 最小字号 ≥11；25/25 已归一化。
- [ ] 无字符图标/emoji/问号方块；当前仍有 `×`、`▾`、`○` 作为控件文本符号，实施时必须替换为线性 SVG。
- [ ] Light/Dark 对比度符合 token。
- [ ] 文字不溢出、不重叠、不裁切。
- [x] 文件命名与内容一致；矩阵已回填 39/39 页面级引用。
- [x] 不是运行截图；全部带 design 稿 aria-label，并在文档中标注为设计附件。

## 5. 实施阶段 P0 验收

### 5.1 架构兼容

- [x] 仍是静态 HTML/CSS/ES modules。
- [x] 无 React/Vue/Vite/Node 构建链。
- [x] 39 个 `data-tab` 和 `pane-*` 保留。
- [ ] 旧 hash、收藏、最近访问、深链通过。
- [ ] 现有 API、权限、数据库、用户数据不迁移/不破坏。
- [ ] 权限不只靠前端隐藏。
- [ ] 无假成功/假进度/伪造状态。
- [ ] 无无限 CSS 覆盖层。

### 5.2 视觉

- [x] 唯一 token 源；同名变量一处。
- [ ] 浅色/深色都通过 AA。
- [x] 字号层级、密度、留白、图标统一（UI-01：全部 CSS `font-size` ≥11px；字符图标已替换）。
- [ ] 1280/1024/390 三档无裁切。
- [ ] 卡片不过多；列表优先。
- [ ] 主按钮唯一且突出。

### 5.3 交互

- [ ] Composer 六态与真实控件一致。
- [ ] 消息流式/停止/重生成/编辑重发。
- [ ] 附件上传/解析/失败/移除。
- [ ] 模型不可用/服务不可用有明确恢复路径。
- [ ] 任务状态来自后端；未知显示未知。
- [ ] 危险操作 L1–L4 完整确认。
- [ ] 表单未保存/冲突/保存失败。
- [ ] 空/加载/错误/无权限四态。
- [ ] 键盘/Esc/焦点陷阱/焦点返回。

### 5.4 安全

- [x] 统一 CSRF（IMP-01）：2026-12-17 由 `csrf_gate` 中间件实现，`tests/test_security_csrf_gate.py` 覆盖正反向；Cookie 写请求必须带匹配 `X-CSRF-Token`。
- [ ] 角色/模块/未登记路径 403。
- [ ] 超级管理员只 `is_super=1`。
- [ ] 资源跨用户隔离。
- [ ] 密钥不回显。
- [ ] L2–L4 预览令牌/版本/幂等/审计。
- [ ] 审计事件与业务结果一致。
- [ ] 删除/恢复/发布/备份/数据库有专项测试。

### 5.5 已执行的实施批次

| 批次 | 范围 | 状态 | 证据 |
|---|---|---|---|
| UI-01 | Token 唯一源、旧根清理、基础按钮/输入/提示、字号下限、字符图标 | 已完成（待 PR 评审） | `ui-redesign-implementation-log.md`；CSS 括号/变量循环检查 6/6；JS 语法 0 失败；浅/深/移动端 Chrome 截图 8 张；运行时 JS 错误 0 |
| UI-02 | 用户端三侧栏项、Composer 单操作栏、能力面板、chips、发送/生成互锁、模型不可用提示、移动端底部抽屉 | 实现完成；静态与首屏运行时已验证，待 PR 评审 | `ui-redesign-implementation-log.md`；JS 语法 0 失败；HTML 412 id/0 重复；6 文件 Token 0 缺失；1280/1024/390 截图；Esc/焦点/chip 清除运行时通过 |
| UI-03 | 附件真实上传/解析队列、单项失败重试与移除、消息流式/停止/重试、工作台状态回收、设置保存反馈、Composer 状态截图 | 实施与本地测试完成，待 PR 与 CI 评审 | `ui-redesign-implementation-log.md`；全量 pytest 1314 passed/4 skipped；UI-03 专项 15 passed；浏览器 E2E 9 passed；9 张截图在 `docs/images/ui03/` |
| UI-04–UI-08 | 后台 8 工作区、39 页、危险操作、移动端 | 未开始（UI-04-01～UI-04-10 的终态/真实模型/模拟设备/语音专项已形成成果；PR #19 保留不合并；后台 8 工作区与 39 页逐页迁移仍未开始） | UI-04-04～UI-04-10 阶段报告；本文件 5.5 说明 |

> UI-01 只证明基础层可加载、无解析错误和首屏无 JS 异常；不等于 39 页、27 流程、CSRF 或 AA 对比度已验收。UI-02 未在真实生成、附件解析、语音和真机软键盘上验证。UI-03 已完成附件队列和消息状态链路，但真实模型端到端仅在本机 OpenAI 兼容 stub 上执行；语音、真机软键盘和 AA 对比度仍未验收。

## 6. 测试矩阵

| 层级 | 内容 | 本阶段 |
|---|---|---|
| 静态 | XML、HTML、CSS、ID/pane、hash 表、权限表 | 已做部分 |
| 单元 | 路由解析、权限映射、token 解析 | 未做 |
| 集成 | 登录、会话、上传、模型、任务、分享、后台 CRUD | 未做 |
| 安全 | CSRF、越权、密钥、审计、危险操作 | 未做 |
| 视觉 | Light/Dark、1280/1024/390、SVG 渲染 | 未做运行时 |
| 回归 | 39 页 + 27 流程 | 未做 |
| 真机 | 移动软键盘/安全区 | 未做 |

## 7. 通过/不通过

### 设计定稿通过条件

- 8 GATE 规格层全部闭合。
- 39/39 映射、27/27 流程、SVG 清单和引用完整。
- 唯一权威规格明确，旧文档有状态横幅。
- 冲突清单归零或有明确裁决。
- Draft PR 只含 Markdown/SVG。

### 生产上线阻断项

- ~~IMP-01 统一 CSRF 未完成。~~ 已于 2026-12-17 完成（`tests/test_security_csrf_gate.py`）。
- 39 页/27 流程未运行时回归。
- 危险操作未服务端预览/版本/幂等/审计。
- 任务状态仍有前端伪造。
- 深色/移动端未实测。
- 备份/恢复/数据库未演练。

## 8. 关联文件

- 权威规格：`ui-redesign-final-spec.md`
- 39 页：`ui-redesign-39-tabs-final-matrix.md`
- 用户流程：`ui-redesign-user-journey-final.md`
- 组件：`ui-redesign-component-final-contract.md`
- 路由：`ui-redesign-route-compatibility.md`
- Token：`ui-redesign-token-final-spec.md`
- 危险操作：`ui-redesign-dangerous-action-spec.md`
- 权限：`ui-redesign-permission-audit-matrix.md`
- 变更记录：`ui-redesign-design-change-log.md`
