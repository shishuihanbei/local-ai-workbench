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

## UI-03 附件队列、消息链路与任务状态

状态：**代码实施与本地测试完成，待 GitHub PR 评审**。

开工基线：远端 `main=8cc3418a4d871dfbc59bcd7a85407db8ba529e92`，分支 `feat/ui-redesign-20261213-ui03`。

### 开工核对

1. 本地主仓库 `D:\nasbsdp\local-ai-workbench` 当前在 `feat/backend-frontend-integration-20261212`，工作区无 UI-03 改动；UI-03 在独立 worktree `D:\nasbsdp\ui-redesign-impl` 从最新 `origin/main` 创建。
2. PR #7、#8、#9、#10 均已合并；唯一 Open PR 是 #6。
3. PR #6 base=`main`，head=`feat/backend-frontend-integration-20261212` / `b44bcbf5`；相对 UI-03 起点 merge-base `e86b8257`，24 个文件 +1394/−78。
4. PR #6 与用户前端的重叠只有管理控制台入口、代码模式占位和少量样式；不包含附件队列、消息流、工作台任务状态或设置保存逻辑。UI-03 不吸收 #6，也未合并 #6。

### 附件上传与解析队列

原流程是逐文件 `POST /api/chat/files`，请求一直阻塞到解析结束，前端只有一个全局 `S.uploading`。本批次在不破坏旧接口的前提下做了兼容扩展：

1. 数据库迁移 45 `attachment_parse_queue`：
   - `uploads` 新增 `parse_state`、`parse_state_at`、`library_json`、`client_token`。
   - 建 `(user_id, client_token)` 部分唯一索引，空 token 不占用；旧记录回填 `done` 和原解析时间。
2. 新接口：
   - `POST /api/chat/files/queue`：落盘后立即返回 `pending`，解析异步执行。
   - `GET /api/chat/files/{id}/status`：返回真实 `pending/parsing/done/failed`、错误、字数和下次轮询建议。
   - `POST /api/chat/files/{id}/reparse`：单项重试，只对已结束项生效，避免重复排队。
   - 原同步上传、下载、删除接口保持不变。
3. 进程内 `asyncio` 解析队列：
   - 并发默认 2，`WORKBENCH_PARSE_CONCURRENCY` 可调；未引入 Redis / Celery。
   - 同一 `file_id` 不重复排队；单文件失败只写自己的状态。
   - 启动时把中断的 `parsing` 恢复为 `pending` 并重新排队。
   - `strict_docs=True` 重解析遇到损坏 Office/PDF 结构时明确失败，不再静默当成“没有正文”。
   - 异常统一翻译成中文可操作提示，不把 `File is not a zip file` 直接抛给用户。
4. 前端队列：
   - 单次最多 5 个、单文件 20MB；上传并发 2。
   - 进度条来自 `XMLHttpRequest.upload.onprogress`，解析状态来自后端轮询，没有前端定时器造进度。
   - 单项状态：`queued/uploading/pending/parsing/done/failed/removing`。
   - 单项失败隔离、单项重新上传/重新解析、单项移除；失败附件阻止发送。
   - `client_token` 防网络重传重复落盘；服务端接受消息请求后才释放已发送附件。
   - `sessionStorage` 保存未提交队列，刷新后恢复并继续查询后端状态；已提交附件不恢复。
5. 并发与恢复测试覆盖：
   - 真实队列上传并解析成功。
   - token 幂等与用户越权隔离。
   - 双附件一成功一失败的隔离与单项重试。
   - 删除 `pending` 附件。
   - 同一文件重复 schedule 不重复执行。

### 消息流式、停止、重试与重新生成

1. 错误分七类：`network / server / model / busy / content / timeout / user_stopped`；错误卡片写 `dataset.errorKind`，页面顶部状态显示“网络错误 / 服务端错误 / 模型不可用 / 服务繁忙 / 内容未通过检查 / 上游超时”，不再统一叫“生成失败”。
2. 每次发送保存 `S.lastRequest` 快照；重试按快照恢复模型、温度、KB、资料库、技能、联网、智能体、深度增强和输出格式，不依赖当前已被用户改过的控件。
3. 流所有权用 `streamSeq` 和当前 assistant/controller 双重校验。切会话后旧流不能再往里追加，旧流退出时会清理自己的全局状态，避免新会话永久 loading。
4. 停止按钮只在真实生成期间显示；停止后不再追加旧内容，状态落为“已停止”。
5. UI-02 的“生成中可继续输入、发送按钮隐藏、普通 Enter 拒绝”保持不变；新增 `Ctrl/Cmd+Enter` 作为显式“停止并发送”入口，避免恢复旧的“Enter 直接打断”语义，也没有永久删除用户的中断能力。
6. 普通 Enter 在生成中提示先停止或等待，Ctrl/Cmd+Enter 才会中断并发送；该交互由源码契约测试覆盖。
7. 发送前附件必须是 `done`；有上传中、解析中或失败附件时发送被拒绝，避免把尚未解析完成的文件当成上下文。
8. 服务端返回 401、4xx/5xx、429、SSE `error`、断网、空闲超时分别生成不同错误类型；可重试错误提供“重试”，内容违规不提供无意义重试。

### 工作台任务状态

1. 启动时 `recover_running()` 把上次进程遗留的 `running` 运行记录和任务行标为失败，错误写明“服务重启，任务执行被中断”。
2. `reconcile_stale(2h)` 在 overview/tasks 读取前兜底回收超 2 小时仍未收尾的运行记录，防止界面永久显示执行中。
3. `tasks` 返回前用最近一条已结束运行记录修正任务行残留的 `last_status=running`，页面显示以运行记录为准。
4. 前端 10 分钟观察窗口超时不再当成失败或完成，改为提示“任务仍在运行，刷新会重新读取服务端状态”，并重新拉取工作台。

### 设置页导航与保存反馈

1. 设置分类写入 `wb.drawerTab`，刷新后仍高亮上次分类。
2. `chatPrefsDirty` 标记未保存改动；切换分类不覆盖表单，保存成功后才清除。
3. 保存按钮使用真实 `保存中…`，服务端 PATCH 成功后才写本地 `savePrefs`；失败保留用户输入并显示“保存失败”。
4. `chatPrefsSaving` 防重复点击，重复点击只提示“正在保存”，不会发第二个请求。
5. 不涉及 Provider 密钥或生产配置。

### Composer、语音与移动端

1. 关键状态截图已重拍并提交到 `docs/images/ui03/`：
   - 空输入、已输入、上传中（真实 48%）、已解析、解析失败、生成中、已停止、断网错误、390×844 移动端附件。
   - 生成中截图可见“正在输出…”、流式光标和停止按钮；停止截图可见半截回答、“已停止生成”提示和恢复后的发送按钮。
   - 解析失败截图为中文说明 + “重新解析”，不再显示英文 zip 异常。
2. 语音输入只做了源码核验：浏览器不支持、麦克风权限拒绝、无识别结果、`onresult`、`onend` 分支均存在；本批次没有可用麦克风权限的真实录音，不声称语音端到端通过。
3. 移动端只做了 390×844 浏览器模拟：附件卡不遮挡输入框，Composer 保留底部安全距离，`visualViewport` 写入 `--kb-inset`。未做真机软键盘测试，不声称真机通过。
4. AA 对比度仍未逐页测量。

### 本地测试结果

| 检查 | 方式 | 结果 |
|---|---|---|
| UI-03 专项 | 本机 `.venv` Python 3.12 + 临时 pytest | 15 passed（附件 6、工作台 3、前端契约 6） |
| 旧断言适配 | `test_auto_model` + `test_core_api` 两条契约用例 | 2 passed（按新实现更新断言） |
| 全量 pytest | 本机 `.venv` Python 3.12，`pytest -q tests` | 1314 passed, 4 skipped（耗时 312.72s） |
| JS 语法 | `node --check frontend/*.js` | 0 失败 |
| 空白/冲突 | `git diff --check` | 通过 |
| 浏览器 QA | 本机 Chrome headless CDP，9133 应用 + 9134 OpenAI 兼容 stub | 9 张截图，console errors 为空 |
| E2E | 本机临时安装 Playwright 1.66 + 系统 Chromium，`WORKBENCH_E2E=1` | 9 passed（含新增 3 项），44.45s |
| 流式/停止 | 浏览器真实 SSE 慢流 | 生成中截图与停止后截图均有效 |
| 断网 | 浏览器拦截网络 | 错误卡 `data-error-kind=network`，可重试 |

全量测试首轮有 3 个失败：其中 2 个是旧断言仍匹配 UI-02 前的 `const autoMode` / `web: !!web` 写法，已按新实现更新断言；另 1 个 `test_gen_jobs_persist.py::test_memory_only_keeps_active_and_few_recent` 为既有异步收尾竞态，单测重跑通过，全量复跑也通过，未改生产代码。

### 已知风险与未完成

1. 真实模型端到端只在本机 OpenAI 兼容 stub 上验证了 SSE 传输、增量、停止、断网和重试；没有生产模型账号，不把 stub 结果写成“真实模型验收通过”。
2. 附件并发删除与解析任务竞态没有单独压测；已覆盖删除 `pending`、重试、去重和用户隔离。
3. 设置页刷新高亮、保存失败保留输入、重复点击防抖只有源码契约测试；浏览器 E2E 只覆盖切换分类保留脏输入和保存落库。
4. 语音和真机软键盘未执行；移动端为浏览器模拟。
5. AA 对比度未逐页测量。
6. PR #6 保持 Open，未合并，也未吸收其管理控制台改动。

### 回滚

- 回滚本批次：`git revert <UI-03 merge sha>`。
- 数据库迁移 45 只新增列和索引，旧代码读取原字段不受影响；回滚代码后新列可保留，不需要删表或清库。
- 若需彻底撤销迁移，只能人工备份后删除新列/索引；本批次不自动执行任何数据库回滚。

## IMP-01 统一 CSRF 门禁（2026-12-17）

状态：**已实现并通过定向测试**。

### 已完成

1. `backend/security.py` 新增 `normalize_api_path()`、`csrf_required()`：安全方法（GET/HEAD/OPTIONS/TRACE）放行；登录/初始化/注册/OTP/OAuth 回调、公开节点代理端点与 `/v1/*` 豁免；其余携带 `wb_session` Cookie 的请求必须通过 `check_csrf()`（匹配 `wb_csrf` 与 `X-CSRF-Token`，Bearer 令牌按现有规则豁免）。
2. `backend/main.py` 新增 `csrf_gate` 中间件：统一拦截所有 Cookie 鉴权写请求，失败返回 403 `{"detail": "CSRF 校验失败，请刷新页面重试", "code": "csrf_invalid"}` 并写应用日志；`/api/v1` 别名先归一化，不能绕过。
3. 前端现有请求层（`core.js`、`shared/api.js`、`session.js`、`attachments.js` 等）已发送 `X-CSRF-Token`，无需改业务页面。
4. 新增 `tests/test_security_csrf_gate.py` 7 条：无头/错头拒绝且不落库、PATCH/DELETE 拒绝、正确头放行、Bearer 豁免、登录入口豁免、`/api/v1` 别名、公开代理端点；并复跑 `test_ui04_09_transcribe.py::test_12_csrf_required_for_cookie_session`。
5. 文档同步：`docs/security.md`、`docs/architecture-handbook.md`、`docs/ui-redesign-permission-audit-matrix.md`、`docs/ui-redesign-final-acceptance-checklist.md`、`docs/ui-redesign-final-spec.md`、`docs/ui-redesign-design-change-log.md`。

### 已执行检查

- `pytest -q tests/test_security_csrf_gate.py tests/test_ui04_09_transcribe.py::test_12_csrf_required_for_cookie_session`：**8 passed**（2026-12-17）。
- 回归测试另记于交付报告。

## 下一批次

UI-04 剩余：后台 8 工作区与 39 页签运行时回归、ConfirmDanger 危险操作服务端预览/版本/幂等/审计，以及剩余 AA 对比度和真机移动端验收。
