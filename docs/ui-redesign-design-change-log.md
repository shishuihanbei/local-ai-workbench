# UI 重设计基线变更记录

- 状态：`ui-redesign-final-spec.md` 的规范性附录 I（变更历史）
- 分支：`docs/ui-redesign-final-spec-20261212`
- 基线：`main @ e86b8257bd36e45b26378a4afc0962f4aee6ca82`
- 上一轮审阅：`docs/ui-redesign-review-20261212 @ a3ac754f73650b60b84f789b7b5a8aa51954e535`
- 性质：只记录文档与设计稿变更；不包含业务代码、数据库、依赖、Provider、部署或发布变更。

## 1. 本轮目标

把 PR #4 的功能整合规格、PR #5 的视觉设计与上一轮审阅报告收敛为**一份唯一权威实施规格**，并把 8 项 GATE、39 个后台页签、27 条用户流程和关键 SVG 闭合到可执行、可验收的程度。

本轮不开始 UI 重构，不修改业务代码，不合并 PR，不直接修改 `main`。

## 2. 权威层级

| 层级 | 文件 | 本轮处理 |
|---|---|---|
| L0 | `ui-redesign-final-spec.md` | 新建；唯一权威实施规格 |
| L1 | 39 页矩阵、用户流程、组件契约、路由、Token、危险操作、权限审计、验收清单、本变更记录 | 新建；只解释 L0 细节 |
| L2 | `backend-frontend-integration-spec.md`、`ui-redesign-design-system.md`、上一轮 5 份审阅报告 | 保留；加“参考/历史”横幅；冲突以 L0 为准 |
| L3 | `docs/ui-mockups/*.svg` | 设计附件；用于结构与视觉验收，不作为运行截图 |

裁决顺序固定为：L0 → L1 专项附录 → L2 功能/视觉说明。任何后续变更必须先改 L0 和本文件，再改附录或 SVG。

## 3. 文档变更清单

| 文件 | 变更 | 主要内容 |
|---|---|---|
| `ui-redesign-final-spec.md` | 新建 | 文档层级、基线、8 GATE、用户/后台 IA、视觉原则、Composer 契约、页面模板、权限/危险/状态硬规则、实施顺序、GO/NO-GO 边界 |
| `ui-redesign-39-tabs-final-matrix.md` | 新建 | 39 行逐页映射；7/39 独立稿，32/39 工作区首页锚点，39/39 页面级引用；0/39 运行时验收 |
| `ui-redesign-user-journey-final.md` | 新建 | 27/27 用户流程 + Composer 六态 |
| `ui-redesign-component-final-contract.md` | 新建 | 基础/数据/用户/后台四层组件；10 种状态；ConfirmDanger、Composer、TaskState、SecretField、PermissionMatrix |
| `ui-redesign-route-compatibility.md` | 新建 | `#<tab-id>` 唯一公开路由；39/39 旧 hash；别名/大小写/未知 hash 归一化 |
| `ui-redesign-token-final-spec.md` | 新建 | `frontend/ui/tokens.css` 唯一语义 token 源；Light/Dark 全表；旧变量迁移；CSS 级联清理 |
| `ui-redesign-dangerous-action-spec.md` | 新建 | L1–L4 分级；对象名/影响数量/可恢复性/不可逆后果；焦点、Esc、二次校验、审计；33 类动作 |
| `ui-redesign-permission-audit-matrix.md` | 新建 | 未登录/普通/管理员/超级管理员；33 模块与 39 页签；CSRF/API/删除/恢复/发布/密钥/备份/数据库规则；CSRF 缺口记为 IMP-01 |
| `ui-redesign-final-acceptance-checklist.md` | 新建 | 8 GATE、39 页、27 流程、SVG 技术验收、P0、测试矩阵、上线阻断项 |
| `ui-redesign-design-change-log.md` | 新建 | 本文件 |
| `backend-frontend-integration-spec.md` | 加横幅 | 标为 L2 功能参考，不再是权威规格 |
| `ui-redesign-design-system.md` | 加横幅；补 `--ui-on-brand` | 标为 L2 视觉说明；浅色白字、深色 `#0E1420` |
| `ui-redesign-review-report.md` 等 5 份审阅报告 | 加横幅 | 标为 L2 历史记录 |

## 4. SVG 变更清单

共 25 张：原有 6 张，新增 19 张（用户端 8 张、后台 11 张）。

### 4.1 原有并修订

- `user-chat-workspace.svg`
- `user-chat-workspace-dark.svg`
- `user-chat-mobile.svg`
- `admin-overview.svg`
- `admin-overview-dark.svg`
- `admin-model-center.svg`

### 4.2 新增用户端

- `user-chat-conversation.svg`
- `user-composer-states.svg`
- `user-attachments.svg`
- `user-workbench.svg`
- `user-settings.svg`
- `user-auth.svg`
- `user-capability-center.svg`
- `user-collab-share.svg`

### 4.3 新增后台

- `admin-routing-home.svg`
- `admin-capability-home.svg`
- `admin-knowledge-home.svg`
- `admin-users-home.svg`
- `admin-portal-security-home.svg`
- `admin-ops-home.svg`
- `admin-model-detail.svg`
- `admin-provider-editor.svg`
- `admin-download-tasks.svg`
- `admin-permission-matrix.svg`
- `admin-backup-database.svg`

### 4.4 本轮修正

| 问题 | 处理 |
|---|---|
| 后台侧栏“知识与内容资产”图标写成固定 `H4` 路径，产生巨大斜线 | 改为基于 `x` 的书籍图标路径，全部后台稿重生成 |
| 下载任务表头与行值列错位 | 表头改为 任务/大小/状态/速度/进度/操作，行值同列对齐 |
| Composer 生成中态重复“给 AI 发消息”和“正在生成” | 生成中态仅保留排队提示与停止，不再重复发送语义 |
| 模型不可用态出现两个发送按钮 | 去掉叠加按钮，统一为禁用态 Composer |
| 附件页 Composer 附件模式与自绘附件卡重叠 | 附件页改用默认 Composer，附件卡独立在输入框上方 |
| 设置页侧栏错误高亮“更多” | 设置页不把“更多”作为当前一级项 |
| 工作台“运行中 2”与第三行“已完成 67%”矛盾 | 三行都改为运行中，KPI 与列表状态一致 |
| 能力中心弹层关闭按钮在弹窗外 | 关闭按钮移入弹层右上角 |
| 移动端软键盘有整行空白键 | 去掉空白行，保留 QWERTY/ASDFGH/Z 三排与空格/换行 |
| 移动端用户消息与助手文字重叠 | 重排为“用户消息 → 助手建议 → 附件卡 → 跳到最新 → Composer + 键盘 + 安全区” |
| 对话页“停止生成”覆盖右侧用户气泡 | 移到左侧生成进度下方，错误卡下移 |
| 移动端安全区说明压住键盘 | 下移并缩短键盘区域 |
| 后台列表底部留白较大且无总数 | 供应商/能力/知识/用户/下载补分页或总数脚注 |
| 供应商 KPI“4 正常 · 2 待测”与 6 行状态不一致 | 改为“4 正常 · 1 待测 · 1 错误”，并补第 6 行 |
| 下载 KPI“等待 3”与列表 2 条等待不一致 | 改为 2 |

## 5. 本轮实际执行的检查

- 25/25 SVG 通过 Python `xml.etree.ElementTree` 解析。
- 25/25 SVG 通过 Chrome headless 按各自 `width/height` 渲染为 PNG，无渲染失败。
- 25/25 SVG 的 `font-size` 均 ≥11。
- 39/39 `data-tab`、39/39 `pane-*`、`navSelfCheck()` 返回 `{"count":39,"groups":6,"problems":[]}`。
- 39 行矩阵 ID 去重后 39 个，无缺失、无新增第 40 个一级页签。
- 关键页人工检查：移动端对话、对话页、Composer 六态、附件页、工作台、后台路由首页、下载任务、供应商编辑、权限矩阵、备份数据库。
- 对比度按 WCAG 2.2 公式复核关键组合；深色主按钮禁止白字。

## 6. 本轮未执行的检查

- 未启动应用，未逐页点击 39 个后台页签。
- 未执行 27 条用户流程运行时回归。
- 未做权限、CSRF、上传、备份、数据库恢复的真实运行时测试。
- 未运行 pytest、E2E、CI。
- 未做真机软键盘/安全区测试。
- 未做 25 张 SVG 的逐像素视觉回归；只做渲染成功与关键页人工检查。
- 未修改任何业务代码来验证设计；需要代码配合的事项记入实施义务。

## 7. 未完成事项与风险

- IMP-01：统一 CSRF 门禁尚未在服务端实现；当前只有 logout/password 显式调用 `check_csrf()`。（**2026-12-17 已修复**：统一 `csrf_gate` 中间件，详见 `ui-redesign-permission-audit-matrix.md` 第 5 节与 `tests/test_security_csrf_gate.py`。）
- 32/39 后台子页以工作区首页为设计锚点，不是独立 SVG；实施时必须按 39 页矩阵逐项补字段、操作和状态。
- 后台只有 `admin-overview-dark.svg` 是完整深色稿；其他后台页深色需按 Token 附录派生，尚无逐页深色稿。
- 移动端只有用户对话页有 390×844 稿；后台移动端按“桌面优先/敏感操作禁用”的规则实施，尚无逐页移动稿。
- 分享撤销、模型不可用、服务不可用等运行时行为未验证。
- 设计稿不是运行截图；不得把 SVG 当作“已实现”证据。

## 8. 结论

- 8 项 GATE 在规格层全部闭合。
- 39/39 后台页签有页面级设计引用；27/27 用户流程有设计映射。
- 唯一权威规格为 `ui-redesign-final-spec.md`。
- 可以进入正式 UI 重构实施；生产合并、部署与发布仍为 NO-GO，必须等实施、运行时验收和 IMP-01 等实施义务完成。
