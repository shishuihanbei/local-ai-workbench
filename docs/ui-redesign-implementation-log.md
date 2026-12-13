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

## 下一批次

UI-02：用户端整体布局与 Composer。先收敛重复入口，再按组件契约实现默认/展开/生成中/附件/模型不可用/移动端六态，并保留现有全部真实控件与 API。
