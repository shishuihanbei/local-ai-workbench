# 控制台英文翻译 · 进度与续做清单

统计口径：`python scripts/console_i18n_coverage.py`（HTML 文本节点 + HTML 属性 + JS 纯文案字符串；
去重归一，数字折 `#`）。JS 里运行时拼接的串（含 `${}`）不计入静态分母，由模板层与片段层兜。

## 当前状态（0.14.0.0：英文已放出）

| 项 | 数量 |
| --- | --- |
| 整句词表 `backend/console/i18n/en.json` | 4,247 |
| 拼接模板词表 `backend/console/i18n/en.tpl.json` | 454 |
| 片段词表 `backend/console/i18n/en.parts.json` | 95 |
| 静态文案缺译 | 0（`--strict` 退出码 0） |

`READY_LOCALES = ("zh-CN", "en")`，语言下拉两项都能切；切回 `zh-CN` 时三张表都不下发，前端零开销。

## 四层匹配（按顺序，命中即停）

1. **整句词表**：文本节点 / `title` / `placeholder` / `aria-label` / `alt` 的整串精确命中。
2. **数字归一键**：原文数字折成 `#` 再查，命中后把原文数字按序搬回译文（`0 selected` → `5 selected`）。
3. **拼接模板**：`已选 {} 个` 这类模式匹配；`{}` 捕获组里如果还有中文，先单独用整句词表再译一次
   （`当前页面：{} · 打开页面导航` 靠这条才通）。
4. **片段词表**：英文 + 中文小标签的混合串，按键长优先逐段替换，且**替换后中文字符数必须变少才采用**。

## 硬规矩（踩过的坑）

- 片段表只放「状态 / 单位 / 明确专名」，别放 `模型 / 用户 / 工具 / 工作台` 这种通用名词：
  片段层是子串替换，会把用户自己写的话改花（`你是什么模型` → `你是什么Models`）。
- `load_templates()` 会过滤掉不含 `{}` 的键，纯静态串写进 tpl 文件等于没写，要放 dict。
- `model_guides.py` 的优缺点是一个短句数组 `join("；")`，必须逐条 `tr()`，不能指望整句命中。
- 用户数据容器（`.req-conv-title` / `.msg-text` / `.bubble` / `.conv-title` / `.file-name` /
  `.prompt-text` / `.agent-desc`）只走整句精确匹配，防止模板层与片段层动用户内容。

## 验收口径（可复跑）

`%TEMP%\en_inventory.py`：往 DB 插一个临时 session，headless Chrome + CDP 写 `localStorage.wb_token`，
遍历 36 个页签，扫文本节点与四个属性，导出残留清单 `%TEMP%\en_leaks_full.json`，并截图
`D:\nasbsdp\console-en-overview.png`。

0.14.0.0 的结果：中文从 1,214 处降到 59 处，其中 **0 条界面文案**——6 条是头像首字 / 会话标题截断，
17 条是用户数据（对话标题、提问原话、文件名、工具入参、上游 429 原文）。

## 每批的固定动作

1. 改词表（dict / tpl / parts 选对层次），值里不许留中文，tpl 的 `{}` 与 parts 的 `#` 数量必须配平。
2. 同步到运行目录 `D:\AI\workbench`，跑一次实机扫描，把新残留分到「界面 / 用户数据」两桶。
3. `python -m pytest tests/test_p3_i18n.py -q`。
4. 全量 `pytest -q` 后提交；小版本只打 Tag，只有大版本（`x.y.0.0`）才发 Release，且发版前先同步 README。
