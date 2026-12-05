# 控制台英文翻译 · 进度与续做清单

统计口径：`python scripts/console_i18n_coverage.py`（HTML 文本节点 + HTML 属性 + JS 纯文案字符串；
去重归一，数字折 `#`）。JS 里的 HTML 模板片段、代码拼接残留与含 `${}` 的串归入「动态模板」，
运行时才拼进 DOM，整段作为词表 key 匹配不到纯文本节点，不计入静态分母。

放出条件：静态文案 0 缺译（`--strict` 退出码 0）后，把 `"en"` 加进
`backend/services/i18n.py` 的 `READY_LOCALES`；前端一行渲染代码都不用改。

## 当前进度（静态词表已 100%，尚未放出 en）

| 项 | 数量 |
| --- | --- |
| 静态文案总数 | 3,337 |
| 已翻译 | 3,337（100.0%） |
| 待翻译（静态） | 0 |
| 动态模板 / JS 模板片段（需改渲染代码或加模板词表，另排期） | 740 |

`en` 仍不在 `READY_LOCALES`，语言下拉只有「简体中文」；切 `en` 返回 400。
闸门 `--strict` 退出码 0；`tests/test_p3_i18n.py` 16 passed；全量 `pytest -q` 987 passed / 2 skipped。

## 还没做的一块：740 条动态模板

这些串在 JS 里运行时拼接（含 `${}` 插值，或 innerHTML / badge / 表格行模板片段），
整页词表的纯文本匹配兜不住，切英文后仍可能露中文。放出 `en` 之前必须二选一：

1. 改渲染代码：把插值文案改成 `t(key, fallback)` 或数字归一模板词表；
2. 加一层模板模式匹配（按占位符模式配译文，渲染后回填变量）。

> 这 740 条里，约 532 条是原本就登记的 `${}` 插值模板，另约 208 条是本轮从静态分母
> 剔除的 JS HTML 模板片段 / 代码残留。

## 每批的固定动作

1. 把该批字符串写进 `backend/console/i18n/en.json`（键是中文原文，值是英文；译文里不许留中文，测试会拦）。
2. `python scripts/console_i18n_coverage.py --strict` 看覆盖率变化。
3. `python -m pytest tests/test_p3_i18n.py -q`。
4. 全量 `pytest -q` 后提交；小版本只打 Tag，不建 Release。

## 备忘

- 词表按 `backend/console/i18n/en.json` 的文件 mtime 缓存，改完 JSON 不用重启服务。
- 动态节点由 `MutationObserver` 攒 30ms 一帧再翻；`script/style/code/pre/textarea` 与 `contenteditable` 跳过。
- 术语统一：模型 = model、供应商 = provider、路由 = routing、小队 = squad、资料 = library、算力 = compute、穿透 = tunnel、按量/预留统一用 budget/reservation；资料 = Files、资料库 = Library、知识库 = Knowledge base、技能 = Skills。
