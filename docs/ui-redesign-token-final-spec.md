# Design Token 最终规格

- 状态：`ui-redesign-final-spec.md` 的规范性附录 E
- 唯一 Token 权威：本文件；`ui-redesign-design-system.md` 只作视觉说明
- 目标：解决 `app.css`、`app.ui.css`、`console-ui.css` 等文件的同名变量、重复 `:root` 和级联冲突
- 本阶段不修改业务 CSS，只定义实施规则
- 实施状态（2026-12-13）：`frontend/ui/tokens.css` 已建立并接入用户端/控制台；旧 CSS 中的重复 `:root` 与 Token 块已在本实施分支删除，详见 `ui-redesign-implementation-log.md` 的 UI-01

## 1. 现状证据

| 文件 | 行数 / 字节 | 已确认问题 |
|---|---:|---|
| `frontend/app.css` | 1715 / 114,612 | 定义 `--brand #4f6ef7`、`--muted #8a90a2` 等旧变量 |
| `frontend/app.ui.css` | 1179 / 52,374 | 第 2 行和第 637 行各定义一次 `:root`；`--ui-text/#58657a` 与 `--ui-text/#424a58`、`--ui-muted/#8f9aab` 与 `--ui-muted/#8b93a3` 同名不同值 |
| `frontend/media.css` | 274 / 5,650 | 响应式，未定义 token |
| `backend/console/console.css` | 3165 / 206,090 | 后台基础布局与旧变量引用 |
| `backend/console/console-ui.css` | 775 / 37,575 | `--ui-brand #4f6ef7`、`--ui-brand-strong #3855dc`、`--ui-muted #5d6a80`；暗色 `#6f86ff/#8c98aa` |

加载顺序：

- 用户端：`app.css → app.ui.css → media.css`
- 控制台：`console.css → console-ui.css`

当前至少三套变量在同一页面级联：`--brand/--muted`、`--ui-ink/--ui-text/--ui-muted`、`--ui-blue/--ui-brand/--ui-brand-strong`。直接套新色会让部分组件回退到旧色。

## 2. 唯一 Token 源

新增 `frontend/ui/tokens.css`，作为两端唯一语义值来源。加载顺序：

用户端：

```
tokens.css → app.css → app.ui.css → media.css
```

控制台：

```
tokens.css → console.css → console-ui.css
```

规则：

1. `tokens.css` 只定义语义 token 和主题覆盖，不写组件规则。
2. 旧文件不得再定义同名根变量；必须删除或改为 `var(--ui-*)` 引用。
3. 旧变量保留兼容别名一个版本，随后删除；别名只能指向新 token，不能保留旧值。
4. 不允许新增 `--ui-*` 的第三套定义；所有页面引用同一语义。
5. 不允许用 `!important` 或新增第 5 个全局 CSS 层压住旧规则。
6. 主题切换继续用 `html[data-theme="dark"]`；两端口令语义一致，主题存储分开。

## 3. 核心 Token

### 3.1 Light

| Token | 值 | 用途 |
|---|---|---|
| `--ui-bg` | `#F5F7FB` | 页面底色 |
| `--ui-surface` | `#FFFFFF` | 主面板 |
| `--ui-surface-2` | `#F8FAFD` | 次级面板/输入区 |
| `--ui-text` | `#202B3D` | 主文字 |
| `--ui-text-2` | `#59677C` | 次级文字 |
| `--ui-muted` | `#657184` | 辅助文字 |
| `--ui-border` | `#E5EAF1` | 分隔/边框 |
| `--ui-brand` | `#6678EE` | 品牌装饰、大字号强调、图形 |
| `--ui-brand-strong` | `#5266DA` | 主按钮底色、焦点 |
| `--ui-brand-ink` | `#4F5FD1` | 浅底上的品牌文字/链接 |
| `--ui-brand-soft` | `#EEF1FF` | 选中背景 |
| `--ui-on-brand` | `#FFFFFF` | 主按钮文字 |
| `--ui-success` | `#1D7755` | 成功 |
| `--ui-warning` | `#8C5D1A` | 警告 |
| `--ui-danger` | `#B84149` | 危险 |
| `--ui-info` | `#2F6BA8` | 信息 |

### 3.2 Dark

| Token | 值 | 用途 |
|---|---|---|
| `--ui-bg` | `#0E1420` | 页面底色 |
| `--ui-surface` | `#171F2D` | 主面板 |
| `--ui-surface-2` | `#1D2737` | 次级面板/输入区 |
| `--ui-text` | `#E8EDF6` | 主文字 |
| `--ui-text-2` | `#B7C2D3` | 次级文字 |
| `--ui-muted` | `#8794A8` | 辅助文字 |
| `--ui-border` | `#2A3547` | 分隔/边框 |
| `--ui-brand` | `#8998FF` | 品牌装饰、大字号强调、图形 |
| `--ui-brand-strong` | `#A7B1FF` | 主按钮底色、焦点 |
| `--ui-brand-ink` | `#A7B1FF` | 深底上的品牌文字/链接 |
| `--ui-brand-soft` | `#242D4A` | 选中背景 |
| `--ui-on-brand` | `#0E1420` | 主按钮文字（浅紫底用深字） |
| `--ui-success` | `#55C99A` | 成功 |
| `--ui-warning` | `#E4B765` | 警告 |
| `--ui-danger` | `#F07B83` | 危险 |
| `--ui-info` | `#79B5F0` | 信息 |

## 4. 旧变量映射

| 旧变量 | 旧值 / 位置 | 新映射 | 迁移动作 |
|---|---|---|---|
| `--brand` | `#4f6ef7`（`app.css`，`app.ui.css:637 #2f6bff`） | `--ui-brand-strong` | 按钮/链接先映射；组件替换后删除别名 |
| `--ui-blue` | `#4f6ef7` | `--ui-brand-strong` | 同上 |
| `--ui-brand` | `#4f6ef7`（`console-ui.css`） | `--ui-brand-strong` 用于按钮；装饰改 `--ui-brand` | 按使用点拆分，不能一刀切 |
| `--ui-brand-strong` | `#3855dc`（`console-ui.css`） | `--ui-action` = `--ui-brand-strong` | 删除旧定义 |
| `--ui-muted` | `#8f9aab`、`#8b93a3`、`#5d6a80`、`#8c98aa` | `#657184` / Dark `#8794A8` | 删除重复根，统一引用 |
| `--ui-text` | `#58657a`、`#424a58` | `#59677C` / Dark `#B7C2D3` | 同上 |
| `--ui-ink` | `#182945`、`#17191f` | `--ui-text` | 同上 |
| `--ui-line` | `#e4e9f2` | `--ui-border` | 同上 |
| `--ui-soft` | `#f4f7fc` | `--ui-surface-2` | 同上 |
| `--muted` | `#8a90a2` | `--ui-muted` | 同上 |

### 4.1 品牌色语义拆分

现有 `--ui-brand` 同时承担“装饰色”和“按钮底色”，直接改会改变按钮对比度。实施时拆成：

- `--ui-brand`: 装饰、图标、强调文字（大字号）。
- `--ui-action`: 主按钮底色，指向 `--ui-brand-strong`。
- `--ui-on-brand`: 主按钮文字色。
- `--ui-brand-ink`: 浅底文字链接。

语义：

- Light：`--ui-action #5266DA` + `--ui-on-brand #FFFFFF` = 4.92:1。
- Dark：`--ui-action #A7B1FF` + `--ui-on-brand #0E1420` = 9.10:1。
- 禁止 Dark 用白字压 `#A7B1FF`（1.8:1 级别，不合格）。

## 5. 对比度实测

| 组合 | 对比度 | 结论 |
|---|---:|---|
| Light text / bg | 13.28:1 | 通过 |
| Light text-2 / surface | 5.74:1 | 通过 |
| Light muted / surface | 4.94:1 | 通过 |
| Light muted / surface-2 | 4.73:1 | 通过 |
| Light brand-ink / surface | 5.40:1 | 通过 |
| White / brand-strong | 4.92:1 | 通过（主按钮） |
| Dark text / bg | 15.69:1 | 通过 |
| Dark text-2 / surface | 9.19:1 | 通过 |
| Dark muted / surface | 5.38:1 | 通过 |
| Dark brand-strong / brand-soft | 6.70:1 | 通过 |
| White / dark brand-strong | 2.63:1 | **不通过**；必须用深字 |
| Dark text / brand-strong | 9.10:1 | 通过 |
| 原 `#8B96A8` / white | 2.99:1 | 禁止 |
| 原 `#6678EE` / white | 3.83:1 | 禁止作小字 |
| 原 status `#24875F` / `#EAF7F0` | 4.05:1 | 禁止 |
| 新 `#1D7755` / `#EAF7F0` | 4.99:1 | 通过 |
| 原 warning `#A87527` / `#FFF5E5` | 3.71:1 | 禁止 |
| 新 `#8C5D1A` / `#FFF5E5` | 5.26:1 | 通过 |

## 6. 字号、间距、圆角

| 项 | 规范 |
|---|---|
| 字体 | Inter（本地）+ PingFang SC / Microsoft YaHei / Noto Sans CJK SC 回退 |
| 页面标题 | 22–26px / 600–700 |
| 区块标题 | 14–16px / 600 |
| 正文 | 后台 13–14px；用户端 14–16px |
| 辅助 | 11–12px；禁止 9/10px 正文/说明 |
| 间距 | 4/8/12/16/20/24/32/40/48 |
| 圆角 | 控件 8–10；面板 12–16；大容器 18–22 |
| 控件高度 | 桌面 36–40；移动 ≥44 |
| 阴影 | 仅浮层/抽屉；普通卡片用边框分层 |
| 图标 | 16/18/20 线性 SVG；字符图标禁止进入实现 |

## 7. CSS 清理步骤

1. 新增 `tokens.css`，只写 token；先在隐藏演示页验证，不替换页面。
2. 删除 `app.ui.css` 第 637 行重复 `:root`，保留第 2 行但改为引用 token。
3. 删除 `console-ui.css` 中 `--ui-brand/#4f6ef7`、`--ui-brand-strong/#3855dc`、`--ui-muted/#5d6a80` 等旧定义。
4. 把按钮的 `--ui-brand` 引用改为 `--ui-action`；装饰保留 `--ui-brand`。
5. 把 `--ui-muted` 全部改为 `var(--ui-muted)`；删除 `--muted/#8a90a2` 旧值。
6. 每替换一个组件，删除对应旧规则；不保留“补丁层”。
7. 用 CSSOM/浏览器检查每个选择器的最终变量值；同一变量只能有一个根定义。
8. 删除旧 `!important`；无法删除的列入技术债，不作为新规则。
9. 最后跑 Light/Dark 对比度和 1280/1024/390 三档截图。

## 8. 禁止事项

- 不新增第 5 个全局样式层“压住”旧样式。
- 不在页面/JS 内联颜色和字号。
- 不复制 39 份页面色值。
- 不把 `--ui-brand` 当按钮底色继续用。
- 不使用 9/10px 正文。
- 不使用字符图标。
- 不以“看起来差不多”替代对比度实测。

## 9. 验收

- 4 个主 CSS + 1 个 token 源的加载顺序正确。
- 同名 token 只有一处定义。
- Light/Dark 文字/按钮/状态对比度达到 AA。
- 旧变量别名可回退一个版本。
- 1280/1024/390 无裁切。
- 未执行实际浏览器检查前，不得标记“CSS 改造通过”。

## 10. 关联文件

- 权威规格：`ui-redesign-final-spec.md`
- 组件契约：`ui-redesign-component-final-contract.md`
- 设计说明：`ui-redesign-design-system.md`
- 验收：`ui-redesign-final-acceptance-checklist.md`
