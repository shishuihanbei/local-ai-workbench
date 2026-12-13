# UI 重构实施记录

- 权威规格：`ui-redesign-final-spec.md`
- 规格基线：PR #7 / `bce621d5486aa7f14484079f79e00ca1a5d6ab3e`
- 实施分支：`feat/ui-redesign-20261213`
- 实施分支基线：`b78dad9`（基于规格分支 `54cbe23`，对齐 PR #7 的 39 页矩阵与验收清单）
- 记录规则：只写实际执行过的检查和真实结果；未执行项明确标注“未执行”。

## UI-01 Token、主题与基础组件

状态：**代码改造完成，待 PR 评审**。未进入 UI-02。

### 已完成

1. 新建唯一 Token 源 `frontend/ui/tokens.css`。
   - 定义浅色/深色语义色、字体、间距、圆角、控件高度、阴影、状态色和层级。
   - 旧变量只保留兼容别名，统一指向新 Token，不再写旧色值。
   - 响应式只调整尺寸型 Token。
2. 用户端 `frontend/index.html` 在 `app.css` 前加载 `/ui/tokens.css`。
3. 控制台 `backend/console/index.html` 在 `console.css` 前加载同一 Token 源。
4. `backend/main.py` 新增只读路由 `GET /ui/tokens.css`，使用 `FileResponse` 返回 CSS，保证 `serve_frontend=false` 时控制台仍可加载。
5. 删除旧 CSS 中重复 Token 根：
   - `frontend/app.css`：顶部 `:root`、深色 Token 块、移动端 `--sidebar-w` 覆盖。
   - `frontend/app.ui.css`：两组 `:root` 与两组深色 Token 块。
   - `backend/console/console.css`：顶部和第二组 `:root`/深色 Token 块。
   - `backend/console/console-ui.css`：原第 7–143 行全部 Token/主题块，以及大屏重复 `:root`。
6. `frontend/app.ui.css` 将旧语义 `--ui-ink` 统一改为 `--ui-text`，旧 `--ui-text` 改为 `--ui-text-2`，避免与新主文字 Token 冲突。
7. 基础控件统一：
   - `.btn` 使用 `--ui-control-h`、`--ui-action`、`--ui-on-brand`。
   - 主按钮不再使用紫色渐变，危险按钮使用 `--ui-danger` 语义组。
   - 输入框统一 40px 高和 `--ui-focus-ring` 聚焦环。
   - badge、提示、note-card、toast 使用统一边框与语义色。
   - 新增全局 `:focus-visible`、`::selection` 和 `prefers-reduced-motion` 降级。
8. 字号下限：
   - 用户端 `app.css`、`app.ui.css`、`media.css`、控制台 `console.css`、`console-ui.css` 中所有 `font-size: <11px` 已提升到 11px 或 11.5px。
   - 复核结果：五个文件 `font-size: <11px` 计数均为 0。
9. 字符图标替换：
   - 用户端 `🧩`、`◧`、`▤`、`✦`、`›`、`→` 改为线性 SVG symbol。
   - 用户端关闭符号 `×`、选择态 `✓/›` 改为 SVG。
   - 控制台关闭符号 `×` 改为内联线性 SVG。
10. 移动端基础修复：
    - `跟随` 按钮不再换行（`flex: 0 0 auto; min-width: 56px; white-space: nowrap`）。
    - `通用助手`/`深度` 在窄屏隐藏文字时只隐藏文本 span，保留 `.front-icon-slot` 图标；补 `aria-label`。
11. 记录与验收清单更新：`ui-redesign-token-final-spec.md` 增加实施状态；`ui-redesign-final-acceptance-checklist.md` 增加 UI-01 证据。

### 修改文件

- `frontend/ui/tokens.css`（新增）
- `frontend/index.html`
- `frontend/app.css`
- `frontend/app.ui.css`
- `frontend/media.css`
- `frontend/composer-tools.js`
- `frontend/messages.js`
- `frontend/media.js`
- `frontend/models.js`
- `backend/main.py`
- `backend/console/index.html`
- `backend/console/console.css`
- `backend/console/console-ui.css`
- `docs/ui-redesign-token-final-spec.md`
- `docs/ui-redesign-final-acceptance-checklist.md`
- `docs/ui-redesign-implementation-log.md`（本文件）

### 已执行检查与真实结果

| 检查 | 命令/方法 | 结果 |
|---|---|---|
| Python 语法 | `python -m py_compile backend/main.py` | 通过 |
| JS 语法 | `node --check` 遍历 `frontend/**.js`、`backend/console/**.js` | 0 失败 |
| CSS 括号平衡 | 脚本去除注释/字符串后统计 `{}` | 6/6 文件平衡 |
| Token 引用 | 提取 `var(--x)` 与定义集合比对 | 0 个未定义变量 |
| Token 别名循环 | 构建变量依赖图并 DFS | 0 个循环 |
| 重复 Token 根 | `Select-String ':root|html[data-theme'` | 非 Token 文件无 Token 根；`console-ui.css` 大屏重复根已删除 |
| 字号下限 | 正则统计 `font-size: <11px` | 5 个 CSS 文件均为 0 |
| Token HTTP | `GET http://127.0.0.1:9123/ui/tokens.css` | 200，`text/css; charset=utf-8` |
| 用户端浅色 | Chrome headless 1440×1000 | 页面完整，无 JS 异常 |
| 用户端深色 | Chrome headless 1440×1000 | 深色 Token 生效，无 JS 异常 |
| 用户端移动端 | Chrome headless 390×844 | Composer 图标恢复、跟随按钮单行，无 JS 异常 |
| 控制台浅色 | Chrome headless 1440×1000 | 页面完整，无 JS 异常 |
| 控制台深色 | Chrome headless 1440×1000 | 深色 Token 生效，无 JS 异常 |
| 控制台模型页 | Chrome headless 1440×1000（浅/深） | 页面可打开，无 JS 异常 |
| 运行时 JS 错误 | `window.error` / `unhandledrejection` 注入后读取 | 8 张截图均为 `[]` |

截图保存在本机临时目录 `C:\Users\Administrator\AppData\Local\Temp\ui-redesign-impl-shots`，不提交仓库。

### 未执行

- `pytest`、E2E、GitHub Actions CI：未执行。当前主仓库 `.venv` 无 pytest。
- 39 个后台页签逐页运行时点击：未执行（属于 UI-05/06）。
- 27 条用户流程运行时回归：未执行（属于 UI-02/03/04）。
- 深色/浅色逐页 AA 对比度测量：未执行；仅首屏人工检查。
- 真实附件上传/解析、语音、流式、停止、重试：未执行。
- 真机软键盘与 `safe-area-inset`：未执行。
- 旧 hash 深链、刷新、前进后退：未执行（属于 UI-05）。
- ConfirmDanger、CSRF、权限与审计运行时验证：未执行（属于 UI-07 与 IMP-01）。

### 已知风险

1. 全局字号提升可能使控制台高密度表格在 1280 宽度出现更多横向滚动，需 UI-06 逐页确认。
2. `console.css` 与 `console-ui.css` 仍保留大量组件级硬编码颜色（如深色 badge），虽不再定义 Token，但未全部改为语义变量。
3. 控制台仍是旧六组导航直接展开 39 页签，8 工作区尚未实施。
4. 用户端 Composer 仍存在重复技能/资料库/输出格式/联网入口，属于 UI-02 收敛项。
5. Token 兼容别名较多，后续需在 UI-08 前统计真实引用并逐步删除未使用别名。
6. 本次只验证首屏无 JS 异常，未覆盖表单提交、流式与权限拒绝路径。

### 回滚

- 回滚本批次：`git revert <UI-01 commit>`。
- 或放弃分支：保留 `b78dad9` 基线，删除 `feat/ui-redesign-20261213` 后重新创建。
- 未修改数据库结构、Provider 配置、依赖或生产数据。

## UI-02 用户端布局与 Composer

状态：**实现完成，已做静态与首屏运行时验证；待独立 PR 评审**。真实生成、附件解析与语音未验证。

### 已完成

1. 侧栏一级项从 4 个收敛为 3 个：`对话`、`工作台`、`更多`。
   - `新建任务` 改为工作台行右侧的 `+` 快捷按钮，不再占用一级导航。
   - 保留全部原有功能入口：工作台、更多功能中心、设置、最近对话、搜索。
2. Composer 控件收敛为一条操作栏：
   - 输入框、语音、附件、模型、能力、发送/停止位于同一 Composer 内。
   - 模型选择从顶栏移入 Composer 左侧，顶栏只保留标题、预设、分享、查找、跟随。
   - 语音按钮移入输入行右侧，不再占用底部按钮位。
3. 新增“本条消息能力”面板 `#capMenu`，作为技能、资料库、智能体、通用助手、深度增强、强制联网、输出格式的唯一入口。
   - 删除旧“更多工具”入口及 `moreBtn`、`toolMenu`、`moreSkillBtn`、`moreLibBtn`、`formatSelectMore`。
   - 技能与资料库子面板从绝对浮层改为能力面板内子面板。
   - 面板支持 Esc 关闭、点击外部关闭、关闭后焦点返回 `#capBtn`。
4. 新增已选能力区与状态反馈：
   - `#capChips` 显示技能、资料库数量、智能体、通用助手、深度、联网、输出格式。
   - `#capBadge` 显示已选数量；点击 chip 可单独移除对应能力。
   - `#composerState` 显示生成中、正在停止、附件上传中，并带“可继续输入”说明。
5. 发送与生成互锁：
   - `syncSendState()` 在无模型、模型不可用、附件上传中、输入为空且无附件、正在生成时禁用发送。
   - 生成中再次发送会被拒绝并 toast，不再静默中断当前生成。
   - 停止按钮在停止过程中禁用并显示“正在停止生成”。
6. 附件上传状态：
   - 上传开始设置 `.is-uploading` 与状态条，结束后清理并重新同步发送状态。
   - 保留原有附件数量、类型、大小与解析流程，未改后端解析契约。
7. 模型不可用提示：
   - 没有可用模型时，在 Composer 内显示“暂无可用模型 · 请联系管理员分配模型，或启动本地模型后重试”。
   - 已停用模型仍保留在选择器中，并显示不可用原因。
8. UI-02 正式样式写入 `frontend/app.ui.css`：
   - 删除原第 380–491 行“输入框”段与原 770–829 行“输入区”段。
   - 新增 Composer、模型簇、能力面板、chips、状态条、发送/停止、侧栏工作台行的正式样式。
   - 移动端能力面板改为底部抽屉，最小控件高度 44px，Composer 适配 `safe-area-inset-bottom`。
   - `app.ui.css` 从 1136 行增至 1469 行。

### 修改文件

- `frontend/index.html`
- `frontend/app.ui.css`
- `frontend/events.js`
- `frontend/skills.js`
- `frontend/models.js`
- `frontend/generation.js`
- `frontend/attachments.js`
- `frontend/settings.js`
- `frontend/collab.js`
- `frontend/conversations.js`
- `docs/ui-redesign-final-acceptance-checklist.md`
- `docs/ui-redesign-implementation-log.md`（本文件）

### 已执行检查与真实结果

| 检查 | 命令/方法 | 结果 |
|---|---|---|
| JS 语法 | `node --check` 遍历 `frontend/**.js` | 0 失败 |
| HTML 解析 | lxml 解析 `frontend/index.html` | 412 个 id，0 重复 |
| CSS 括号 | 6 个 CSS 文件统计 `{}` | 6/6 平衡；`app.ui.css` 589/589 |
| Token 引用 | 提取 6 个 CSS 文件的 `var(--x)` 与 `tokens.css` 定义比对 | 115 个定义，104 个引用，0 缺失 |
| 字号下限 | 6 个 CSS 文件正则统计 `font-size <11px` | 0 |
| 空白/冲突标记 | `git diff --check` | 通过 |
| 首屏浅色 | Chrome headless 1440×1000 | 完整，无 JS 异常 |
| 首屏深色 | Chrome headless 1440×1000 | 完整，无 JS 异常 |
| 1280 桌面 | Chrome headless 1280×900 | 完整，无 JS 异常 |
| 1024 平板 | Chrome headless 1024×768 | 完整，无 JS 异常 |
| 390 移动端 | Chrome headless 390×844 | 完整，无 JS 异常 |
| 能力面板浅/深 | Chrome headless 1440×1000 | 可打开，面板完整，无 JS 异常 |
| 能力面板移动端 | Chrome headless 390×844 | 底部抽屉完整，无横向溢出 |
| 已选能力 | 运行时点击“强制联网” | chip=1，badge=1，`aria-pressed=true` |
| chip 清除 | 运行时点击 chip 关闭图标 | chip=0，`aria-pressed=false` |
| Esc 与焦点 | 打开面板 → Esc | 面板关闭，焦点从 `skillBtn` 返回 `capBtn` |
| 空输入发送 | 运行时读取 | `sendBtn.disabled=true` |
| 运行时 JS 错误 | `window.error` / `unhandledrejection` | 所有截图均为 `[]` |

截图保存在本机临时目录 `C:\Users\Administrator\AppData\Local\Temp\ui02-shots`，不提交仓库。

### GitHub Actions 与 CI 修复

- 首次 PR #9 CI：`frontend`、`e2e` 通过，`test (3.10)`、`test (3.12)` 失败（`1 failed, 1243 passed, 59 skipped`）。
- 失败点：`tests/test_thinking_ui.py::test_can_send_while_thinking` 仍断言旧的“生成中直接发送并打断”行为，与 UI-02 的“生成中可输入、不可发送”契约冲突。
- 修复：将测试改为断言输入框保持可用、发送按钮隐藏、发送入口拒绝，同时保留停止收尾路径；未放宽任何代码行为。
- 修复提交 `63a17c6`，远端 head `98e7052912ba74554a680d767371b6a3b0dc66fa`；复跑 PR #9 四项检查全部成功。

### 未执行

- 真实模型生成、流式、停止、重试：未执行。本地 QA 账号当前没有可用模型，发送按钮按设计禁用。
- 真实附件上传/解析/OCR/移除：未执行；仅验证了上传态代码路径与样式，未上传文件。
- 语音输入、真机软键盘、`safe-area` 真机表现：未执行。
- Composer 六态逐态截图：仅覆盖默认、输入、模型不可用、能力面板、已选能力；生成中、上传中、解析失败未做运行时截图。
- 27 条用户流程运行时回归：未执行。
- 本地 pytest、E2E、GitHub Actions CI：本机未执行（当前 `.venv` 无 pytest）。GitHub Actions 已在 PR #9 真实执行：`frontend`、`e2e`、`test (3.10)`、`test (3.12)` 4/4 通过；合并后 main 的 `smoke`、`build`、`frontend`、`e2e`、`test (3.10)`、`test (3.12)` 6/6 通过。
- AA 对比度测量：未执行；仅人工检查浅/深首屏可读性。
- 智能体选择：QA 账号没有智能体，`#agentWrap` 按真实数据隐藏，未做真实切换。
- 资料库选择：QA 前台功能未启用资料库，`#libBtn` 按真实开关隐藏，未做真实选择。

### 已知风险

1. 本地 QA 数据库没有可用模型，无法在真实生成链路上验证发送、流式、停止与模型切换；不能用截图替代该验收。
2. 附件解析仍沿用原逐文件同步流程，未实现队列、进度和失败重试；UI-03 需继续。
3. 能力面板是非模态 popover，未做完整焦点陷阱；Esc、外部点击和焦点返回已验证。
4. 移动端能力面板是底部抽屉，真机软键盘弹起时的可视区域尚未验证。
5. `app.css` 仍保留旧 `.top-model`、`.skill-wrap`、`.more-wrap` 等未引用样式，未在本批次删除，避免误伤其他页面。
6. 侧栏“更多”仍打开现有功能中心，未重做功能中心信息层级。

### 回滚

- 回滚本批次：`git revert -m 1 546c676392bad73c16ee1debf0fed97be9faf455`，只撤销 UI-02 合并，保留 UI-01 Token 层。
- UI-02 分支基于 UI-01 的 `7c2ab5c`；回滚 UI-02 不影响已合并的 Token 层与规格文档。

## 下一批次

UI-03：消息流、附件解析状态、工作台与设置页。先补真实附件队列与失败重试，再做消息操作与工作台状态一致性。
