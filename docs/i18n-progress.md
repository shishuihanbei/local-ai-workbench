# 控制台英文翻译 · 进度与续做清单

统计口径：`python scripts/console_i18n_coverage.py`（HTML 文本节点 + HTML 属性 + JS 字符串字面量，去重归一）。
放出条件：覆盖率 100% 后把 `"en"` 加进 `backend/services/i18n.py` 的 `READY_LOCALES`，前端一行渲染代码都不用改。

## 当前进度（进行中，尚未放出 en）

| 项 | 数量 |
| --- | --- |
| 静态文案总数 | 3,545 |
| 已翻译（外壳 + 概览 + 部署/数据库/工具/知识库 + tabs.js 页签说明全量） | 1,927（54.4%） |
| 待翻译 | 1,618 |
| 动态模板（含 `${}`，需改代码，另排期） | 532 |

`en` 仍不在 `READY_LOCALES`，语言下拉只有「简体中文」；切 `en` 返回 400。

## 待翻译清单（按文件，缺译条数降序）

| 文件 | 缺译 | 说明 |
| --- | --- | --- |
| `backend/console/index.html` | 604 | 30 个 pane 的静态文案；外壳 + 概览已做完，剩余 28 个 pane |
| `backend/console/tabs.js` | 725 | 页签切换、命令面板、各类长提示 |
| `backend/console/models.js` | 174 | 模型页卡片、下载/加载状态与提示 |
| `backend/console/panels/data.js` | 134 | 备份 / 迁移 / 数据库 / 审计 |
| `backend/console/panels/observe.js` | 125 | 调用记录、诊断 |
| `backend/console/panels/ops.js` | 97 | 部署、算力、网络 |
| `backend/console/panels/content.js` | 105 | 知识库、资料、记忆 |
| `backend/console/panels/people.js` | 77 | 用户、伙伴、小队、服务台 |
| `backend/console/session.js` | 86 | 用户端会话相关（控制台引用部分） |
| `backend/console/panels/tools.js` | 72 | 工具、MCP |
| `backend/console/panels/prompts.js` | 61 | 提示词、预设、技能 |
| `backend/console/setup-wizard.js` | 47 | 部署向导 |
| 其余小文件 | 剩余零头 | `front.js`、`api.js`、`dom.js`、`panels/*` 其他 |

## 建议的批次顺序

1. `index.html` 剩余 pane（每次 3–4 个 pane，约 200–250 条/批）→ 完成后 shell 全站可读。
2. `panels/observe.js` + `panels/data.js`（观测与数据，最常用）。
3. `panels/models.js` + `models.js`。
4. `panels/people.js` + `panels/content.js` + `panels/tools.js` + `panels/prompts.js` + `panels/ops.js`。
5. `tabs.js` 长文案 + 零头。
6. 最后处理 532 条模板串：`${n} 个模型` 这类要改成 `t()` 或加数字归一匹配，单独一个版本做。

## 每批的固定动作

1. 把该批字符串写进 `backend/console/i18n/en.json`（键是中文原文，值是英文；译文里不许留中文，测试会拦）。
2. `python scripts/console_i18n_coverage.py --strict` 看覆盖率变化。
3. `python -m pytest tests/test_p3_i18n.py -q`。
4. 全量 `pytest -q` 后提交；小版本只打 Tag，不建 Release。

## 备忘

- 词表按 `backend/console/i18n/en.json` 的文件 mtime 缓存，改完 JSON 不用重启服务。
- 动态节点由 `MutationObserver` 攒 30ms 一帧再翻；`script/style/code/pre/textarea` 与 `contenteditable` 跳过。
- 术语统一：模型 = model、供应商 = provider、路由 = routing、小队 = squad、资料 = library、算力 = compute、穿透 = tunnel、按量/预留统一用 budget/reservation。
