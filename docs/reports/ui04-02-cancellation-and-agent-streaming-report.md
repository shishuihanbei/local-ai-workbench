# UI-04-02 真实流式与取消安全专项报告

日期：2026-12-14  
分支：`feat/ui-redesign-20261214-ui04-02`  
仓库：`shishuihanbei/local-ai-workbench`  
状态：**代码、自动化测试、真实本地模型复验、PR #12 与 CI 已完成。未合并，未部署生产。**

## 1. Git 基线及最终 SHA

| 项目 | 值 |
| --- | --- |
| UI-03 合并基线 / 远程 main | `266e853536351082395dccde6343842f2d22c19d`（PR #11） |
| UI-04-02 分支基线 | `266e853536351082395dccde6343842f2d22c19d` |
| 代码最终 HEAD | `1604009` |
| 报告首版提交 | `cf746e96562ab6f355a652c358f9e466d4ae486b` |
| PR 最新提交 | 以 PR #12 页面 `head.sha` 为准 |
| PR | **#12** `https://github.com/shishuihanbei/local-ai-workbench/pull/12` |
| 实施工作区 | `D:\nasbsdp\ui-redesign-impl` |
| 禁止使用的主工作区 | `D:\nasbsdp\local-ai-workbench`（仍在 PR #6 分支 `b44bcbf5535559ead63c0ffeb3b8d41dfdf2557b`，全程未切换、未清理） |

本地提交链：

| 提交 | 阶段 | 内容 |
| --- | --- | --- |
| `8c6a7e0` | P0-1 初版 | 助手消息持久化改为取消安全事务 |
| `55d3e49` | P0-2 初版 | 默认 Agent 最终回答流式 |
| `2179add` | P1 | 停止后等待服务端持久化、暴露生成状态 |
| `5ddb24e` | P2 | 请求快照绑定会话 |
| `3d290a8` | P0-1/P0-2 补强 | 线程同步事务、取消快照、半自主材料首轮流式 |
| `1604009` | P1 补强 | 轮询只认终态、取消时同步快照 |

变更范围：9 个文件，+1236 / -199。

```
backend/application/chat_run.py
backend/db.py
backend/services/agent.py
frontend/conversations.js
frontend/generation.js
frontend/messages.js
tests/test_agent_streaming.py
tests/test_p0_01_cancellation_safety.py
tests/test_ui04_02_frontend_contracts.py
```

## 2. 隔离环境及隔离证明

| 项目 | 值 |
| --- | --- |
| 应用目录 | `D:\nasbsdp\ui-redesign-impl` |
| 隔离根目录 | `D:\nasbsdp\ui04-02-test` |
| 数据目录 | `D:\nasbsdp\ui04-02-test\data` |
| 数据库 | `D:\nasbsdp\ui04-02-test\data\workbench.db` |
| 应用端口 | 9145（仅 127.0.0.1） |
| llama.cpp 端口 | 8081 |
| 测试账号 | `admin`（独立创建，密码保存在本地 `private.json`，未进入报告/截图/Git） |
| 密钥 | 独立测试值，来自本地 `private.json`；未输出、未截图、未提交 |
| 生产数据核对 | 生产 `data\config.json` 最后修改 2026-12-11 23:15:46，`workbench.db` 2026-12-12 09:34:19，测试前后未变化 |

隔离确认：

- 测试库位于独立目录，未连接生产 `data`。
- 配置只含本地 llama.cpp 上游，不含生产 Provider 地址。
- 测试中临时制造 401 只修改隔离配置，测试后已用 `private.json.upstream_key` 恢复并重启。
- 测试产生的 `config-before-401.json` 备份含测试 Key，已删除。
- 所有证据只保留本地，未上传云端；PR 只提交代码与报告，不提交日志、数据库、密钥、截图原图。

## 3. 模型信息

| 模型 | 文件 | 大小 | 应用 Key | 实测速度 |
| --- | --- | --- | --- | --- |
| DeepSeek-R1-Distill-Qwen-1.5B Q4_K_M | `D:\models\DeepSeek-R1-Distill-Qwen-1.5B-Q4_K_M.gguf` | 1,117,320,512 B | `import-deepseek-r1-distill-qwen-1.5b` | 约 14–20 tok/s |
| DeepSeek-R1-0528-Qwen3-8B Q4_K_M | `D:\models\DeepSeek-R1-0528-Qwen3-8B-Q4_K_M.gguf` | 5,027,782,720 B | `import-deepseek-r1-0528-qwen3-8b` | 约 3.0–3.3 tok/s |

运行环境：32GB RAM，GTX 650 约 1GB 显存，纯 CPU；`ctx=4096`、`threads=8`、`gpu_layers=0`。8B 加载约 25 秒。

## 4. 启动及健康检查

| 检查 | 结果 |
| --- | --- |
| llama.cpp 进程 | 正常，PID 记录在 `llama.pid` |
| `/v1/models` | 返回实际模型 ID |
| 应用 `/api/health` | 200 |
| 应用到 llama.cpp 链路 | 真实 HTTP 请求成功，SSE 有 `meta` 与正文 delta |
| 模型加载 | 1.5B 正常；8B 正常，约 25 秒 |

## 5. P0-1：SQLite 取消安全

### 5.1 根因

UI-04-01 已复现：停止后会话只有用户消息、无助手消息，独立登录 500，日志出现 `sqlite3.OperationalError: database is locked`。根因是 `chat_run.py` 的 `finally` 在取消路径执行 `execute` 插入助手消息，而 `db.py` 的 `execute` 先 `await db.execute` 再 `await db.commit`，取消恰好落在两者之间，共享连接遗留未提交写事务，其他连接被全局写锁阻塞。

### 5.2 修复机制

1. `backend/db.py` 新增同步事务入口 `run_write_transaction_sync(callback)`：独立 `sqlite3.connect(..., timeout=15)`、`PRAGMA busy_timeout=15000`、`BEGIN IMMEDIATE`，回调成功 `commit`，异常 `rollback`，`finally close`。线程不参与协程取消，等待方被取消时事务仍会完成。
2. `db.py` 的 `execute`、`executemany`、`write_transaction` 外层使用 `anyio.CancelScope(shield=True)`，commit/close 使用取消安全等待，异常执行 `_rollback_quiet`，锁错误映射为 409。
3. `chat_run.py` 抽出 `assistant_write_fn(...)` 同步事务回调，`persist_assistant_message` 改为 `await asyncio.to_thread(run_write_transaction_sync, ...)`。
4. `chat_run.py` 在 `event_stream` 开头创建 `running` 助手占位行，`checkpoint_assistant()` 每 2 秒写回部分正文/推理；持久化优先 UPDATE 占位行，避免刷新后出现两条助手消息。
5. `finally` 开头、创建 `finalize_task` 之前，对取消/刷新路径执行同步快照：`run_write_transaction_sync(assistant_write_fn(...))`，状态写 `stopped`/原状态，`stopped=True`，`error="stopped"`，并保留 `trace_id`、`provider`、`agent_mode`、`agent_plan`、tokens。这样即使 finalize 任务尚未被调度就被 anyio 取消，占位行也不会永久 `running`。
6. 正常完成仍走独立 `finalize_stream` 任务，`asyncio.shield` 等待；普通路径在任务内写完整 meta（文件、trace、usage、moderation 等）。
7. 持久化失败时 `final_status="error"`、`msg_id=0` 并记录日志，不伪装成功。

### 5.3 真实停止证据

`stop-direct-1.5b-thread.json`：

| 指标 | 值 |
| --- | --- |
| 会话 | cid 18 |
| 停止时已收到 | 5 个 delta，10 字 |
| 停止耗时 | 21.282 秒 |
| 停止后可见助手消息 | 21.683 秒（0.396 秒） |
| 助手消息 | id 22，10 字 |
| 状态 | `meta.status=stopped`、`stopped=true`、`error="stopped"` |
| 已接收正文前缀 | 一致（`match_prefix=true`） |
| 独立连接写入 | 200，新会话 id 19 |
| 停止后登录 | 200 |

`stop-resend-1.5b.json`：cid 24，停止 30.308 秒、5 delta/11 字；0.443 秒后 assistant id 32 落库 11 字 `status=stopped`；同会话再发 `done_status=ok`、assistant_count=2、最后 status ok；独立写 200、登录 200。

`consecutive-stops-1.5b.json`：连续三次停止（cid 35/36/37），每次 8 秒关闭，三个助手占位行均 `status=stopped`、`stopped=true`；之后独立创建会话 201（id 38），无 `database is locked`。

`resend-after-stop.json`：cid 34，停止后再次发送，8.61 秒返回正文 `\n\n1+1等于2。`，`message_id=52`、`status=ok`，数据库 assistant 9 字 `ok`。

### 5.4 浏览器停止与刷新

- 停止截图 `browser-ui04-02-stop.png`：停止后 meta 为 `import-deepseek-r1-distill-qwen-1.5b · 592 tokens · 已停止`，保留正文 `天空之所以呈现蓝色，`，停止按钮隐藏、发送按钮可见。
- 刷新截图 `browser-ui04-02-refresh.png`：生成中 16.767 秒触发刷新；刷新后正文 `水循环是指水在`，meta 为 `16.2s · 51 输入 · 266 tokens · 16.8 tok/s · 工具 4 轮 · 已停止`，无永久 loading，发送按钮可见。
- 数据库 cid 30/31 assistant 均 `status=stopped`；无 `database is locked`。
- 修复前 cid 29 曾出现 assistant 0 字 `status=running`，修复后未再复现。

### 5.5 自动化测试

`tests/test_p0_01_cancellation_safety.py`：7 passed。覆盖正常提交、停止后部分正文落库、`execute` 后 `commit` 前取消、刷新收尾、连续停止、持久化异常、应用关闭。

**P0-1 结论：PASS。** 停止/刷新不再造成 SQLite 全局写锁，部分生成内容可可靠持久化，独立连接可写。

## 6. P0-2：默认 Agent 真正流式输出

### 6.1 根因

`backend/services/agent.py` 上游请求显式 `"stream": False`，最终回答由 `chat_run.py` 一次性作为 delta 返回。UI-04-01 实测 8B 228.859 秒才出现第一个正文 delta，且仅 1 个；短问题 0 个正文 delta。

### 6.2 设计

1. `agent.py` 新增 `AgentDelta`、`_merge_tool_call_fragment`、`_consume_openai_stream(lines, on_delta, stream_reasoning=False)`、`default_stream_caller(payload, stream_reasoning=False)`。
2. 流解析支持 `data:`/`[DONE]`、`error`、`usage`、`delta.content`、`delta.reasoning_content`/`reasoning`、`delta.tool_calls`、`finish_reason`。
3. 正文在确认当前轮无工具调用后逐块回调；工具调用参数按 index 合并，不进入正文；正文已输出后又出现 `tool_calls` 抛协议错误。
4. reasoning 默认缓存，首个正文前一次性 flush；最终回答轮 `with_tools=False` 时 `stream_reasoning=True`，reasoning 分片也实时下发。
5. `call_once` 的 `stream_enabled = bool(on_delta) and caller is None and allow_stream`；流式时 `call_stream` 调 `default_stream_caller(..., stream_reasoning=not with_tools)`；非流式保留 `caller/default_caller`。
6. `default_stream_caller` 保留 429 原地重试、401/403/404/5xx 翻译，返回完整 message/usage。
7. `run_agent` 新增 `fallback_in_context: bool=False`；无工具调用且 `fallback_in_context` 时直接 `finish_with(first)`，不再发第二次非流式请求；否则保留旧逻辑注入 fallback prompt 后再调一次。
8. `chat_run.py` 在 `candidate_agent` 时把 `semi_result` 完整放入 `context_semi`，并传 `fallback_in_context=True`，让强模型首轮就带半自主材料流式生成。
9. 外层取消时 `agent_task.cancel()`，上游流被取消。

### 6.3 8B 真实默认 Agent 结果

| 场景 | 指标 | 结果 |
| --- | --- | --- |
| `probe-agent-8b-copy`（cid 22） | 378.617 秒，68 事件，61 正文 delta，首正文 329.009 秒，正文 120 字，reasoning 749 字，DB 28 号 120 字 `ok` | **PASS：真实逐块输出，内容与数据库一致** |
| `probe-agent-8b-short`（cid 20） | 212.043 秒，2 正文 delta，正文 2 字，reasoning 380 字，DB 24 号 2 字 `ok` | PASS：多 delta，但正文极短 |
| `probe-agent-8b-long`（cid 21） | 291.159 秒，0 正文 delta，reasoning 1208 字，正文 0，DB 26 号 0 字 `ok` | **BLOCKED：700 token 预算被 reasoning 耗尽，未生成正文** |
| `probe-agent-8b-tool`（cid 23） | 224.918 秒，52 正文 delta，正文 101 字，DB 30 号 101 字 `ok`；`agent_plan=semi`，`agent_trace` 为 4 个 skip，模型未输出 `tool_calls` | **BLOCKED：真实 8B 工具调用未触发** |

`probe-agent-8b-copy` 证明默认 Agent 最终回答阶段已从单次 delta 变为 61 个真实增量；`probe-agent-8b-tool` 的正文流式正确，但不能冒充真实工具调用验收。

### 6.4 1.5B 与直连基线

| 场景 | 指标 | 结果 |
| --- | --- | --- |
| 1.5B 直连 `probe-direct-1.5b`（cid 1） | 33.473 秒，223 事件，53 正文 delta，164 reasoning；首 reasoning 4.318 秒，首正文 26.615 秒；正文 87 字，DB 2 号 87 字 `ok` | **PASS** |
| 1.5B 半自主长文 `probe-agent-1.5b-long`（cid 3） | 58.922 秒，458 事件，155 正文 delta，297 reasoning；首正文 43.913 秒；正文 275 字，DB 6 号 275 字 `ok` | **PASS** |
| 1.5B 短问答 `probe-agent-1.5b` | 35.04 秒，0 正文 delta，reasoning 385 字 | 1.5B 被 `model_fit.is_light` 判为轻量，`candidate_agent=False`，不进入真 Agent，短预算下正文被 reasoning 挤占 |

### 6.5 自动化测试

`tests/test_agent_streaming.py`：6 passed。覆盖普通问答多 delta、reasoning、usage；工具调用分片合并与结果进下一轮；多轮工具；流中 error；生成中取消；`fallback_in_context` 单轮（断言不发第二次请求、首正文在结束前）。

**P0-2 结论：部分 PASS、部分 BLOCKED。** 默认 Agent 最终回答已真实流式；真实 8B 长正文和真实 8B `tool_calls` 未取得证据，不能标 PASS。

## 7. P1：前端停止与刷新状态

### 7.1 修复

- `frontend/generation.js` 新增 `currentMaxMessageId()`、`sleep()`、`waitForAssistantPersisted(cid, afterId, timeoutMs=8000)`、`markSaveUnconfirmed()`。
- 关键点：`waitForAssistantPersisted` 拿到 `last.id > afterId` 后仍读 `meta.status`，只有 `status !== "running"` 才返回成功；`running` 占位行继续轮询。
- 停止 `finally` 删除固定 350ms，显示“已停止 · 等待服务端确认保存”并轮询；超时/网络失败显示“已停止 · 服务端未确认保存”+ `.persist-note` + toast；只有 `S.cid===stopCid && !S.stream && S.openedConversation===stopSeq` 才 `openConversation`；确认前保留已接收正文。
- `done` 事件 `evt.persist_error` 显示 `.persist-note`，`S.lastErrorKind="server"`。
- `messages.js` `renderMetaLine`：`running`→“上次生成未完成 · 已保存部分内容”，`stopped`→“已停止”，`error`→“生成失败”；`conversations.js` 回放 assistant 传 `status: meta.status`。

### 7.2 验证

`tests/test_ui04_02_frontend_contracts.py`：4 passed。断言无固定 350ms、有轮询/未确认提示、`if (status !== "running")`、历史状态文案、`conversationId`/跨会话拦截。

浏览器停止与刷新结果见 5.4。刷新后能恢复已持久化部分正文，不出现永久 loading。

**P1 结论：PASS。**

## 8. P2：请求快照会话隔离

- `frontend/generation.js` 请求快照增加 `conversationId: S.cid || null`。
- `sendMessage` 开头比较 `Number(replay.conversationId) !== Number(S.cid || 0)`，不一致时 toast“请求快照属于另一个会话，已阻止跨会话重试”。
- `meta` 收到 `conversation_id` 时，若 `S.lastRequest && !replay`，更新 `S.lastRequest.conversationId = S.cid`。
- `frontend/conversations.js` `openConversation` 设置新 `S.cid` 前，若 `S.lastRequest.conversationId` 与新 id 不一致则 `S.lastRequest = null`。

契约测试 4 passed 覆盖上述行为；`node --check` 通过。

**P2 结论：PASS（契约层）；真实浏览器跨会话重试未单独执行，标 NOT RUN。**

## 9. 异常测试

| 场景 | 证据 | 结果 |
| --- | --- | --- |
| 真实 401 | `sse-auth-401.json`：HTTP 200、0.78 秒；SSE `error`“上游鉴权失败（401）…”；`done status=error`；DB assistant 0 字 `error` | **PASS**，测试后已恢复 Key 并重启 |
| 上游不可用 | `sse-upstream-down.json`：停 8081，HTTP 200、2.66 秒；SSE `meta`、4 个 `agent_action`、`error`“所有候选模型都失败…”；`done status=error`；DB assistant 0 字 `error` | **PASS** |
| 429 限流 | 无云端 Provider，`providers` 表为空 | **BLOCKED：无可用真实云端 Provider** |
| 超时 | 真实环境无法稳定复现 | **BLOCKED** |
| SSE 接收期间断网 | 未执行 | **NOT RUN** |
| 请求发起前断网 | 未单独执行（上游不可用已覆盖服务端失败路径） | **NOT RUN** |

## 10. 重试、重新生成、刷新

| 项目 | 结果 |
| --- | --- |
| 停止后再次发送 | **PASS**（`stop-resend-1.5b.json`、`resend-after-stop.json`） |
| 失败后重试 | **NOT RUN**（自动化覆盖协议错误，未做真实 UI 重试） |
| 正常生成后重新生成 | **PASS（契约层）**：`test_ui04_02_frontend_contracts.py` 覆盖 `S.lastRequest`/`conversationId`；真实点击“重新生成”未单独执行 |
| 会话 A 生成期间切到 B，旧流不污染 B | **PASS（契约层）**：`conversationId` 绑定与 `openConversation` 清理；真实浏览器 A/B 并发未执行，标 NOT RUN |
| 生成期间刷新 | **PASS**（浏览器证据 + DB `stopped`） |
| 刷新后永久 loading/丢消息 | **PASS**（未复现） |

## 11. 完整回归与 CI

| 项目 | 结果 |
| --- | --- |
| `pytest -q` | **1277 passed, 58 skipped, 108 warnings in 263.11s**（最后两次一致） |
| `WORKBENCH_E2E=1 pytest tests\test_e2e_smoke.py -q` | **9 passed，36.24 秒** |
| `node --check frontend/generation.js` | PASS |
| `py_compile` 变更 Python 文件 | PASS |
| `git diff --check` | PASS（仅 CRLF 提示，无空白错误） |
| GitHub PR CI | **PASS**：PR #12，frontend、test (3.10)、test (3.12)、e2e 全部 success |
| Docker build/smoke | **BLOCKED：当前环境无 `docker` 命令** |

58 个 skip 主要是缺少 `pytest-asyncio` 的 async 用例和默认跳过的 E2E；未删除原有测试，未降低原有断言。

## 12. 未完成事项

1. 真实 8B `tool_calls` 未触发：`agent_plan=semi`，模型未输出工具调用；真实 Agent 工具闭环仍需强模型或调整提示后复验。**BLOCKED。**
2. 8B 长正文 0 字：700 token 预算被 reasoning 耗尽；需 `max_tokens ≥900–1000` 并接受 6 分钟级耗时。**BLOCKED。**
3. 真实云端 429：无 Provider 凭据。**BLOCKED。**
4. 超时、SSE 接收期间断网：未稳定复现/未执行。**BLOCKED / NOT RUN。**
5. Docker build/smoke：无 Docker。**BLOCKED。**
6. GitHub CI：PR #12 全部 4 个 job success，已补齐；未合并。
7. 真实浏览器跨会话 A/B 并发、失败后 UI 重试、重新生成点击：仅契约测试覆盖，未做真实点击。**NOT RUN。**

## 13. 风险与回滚

### 风险

- `asyncio.to_thread` 持久化线程在进程强制退出时无法 join；正常关闭测试已覆盖，但异常断电仍可能留下线程。当前线程事务自带 `busy_timeout` 和 `close`，不会留下共享连接事务。
- 半自主材料放入 `context_semi` 会增加首轮上下文长度，8B 在 4096 ctx 下可能更慢；已有 1.5B/8B 实测通过。
- reasoning 在最终回答轮实时下发，前端事件量增大；已有 1.5B 458 事件实测通过。
- `running` 占位行会让历史列表短暂出现“生成中”；刷新后由状态文案兜底。

### 回滚

- 代码回滚：`git revert 1604009 3d290a8 5ddb24e 2179add 55d3e49 8c6a7e0`，回到 `266e853`。
- 无数据库 schema 变更，无迁移，回滚不需要数据修复。
- 前端回滚后恢复固定 350ms 与单 delta 行为，不影响已有数据。
- 测试环境可整目录保留；生产配置未改动。

## 14. 证据索引（本地）

| 文件 | 内容 |
| --- | --- |
| `D:\nasbsdp\ui04-02-test\artifacts\sse-probe-agent-8b-copy.json` | 8B 默认 Agent 61 delta / 120 字 |
| `...\sse-probe-agent-8b-tool.json` | 8B 工具提示 52 delta，无真实 tool_calls |
| `...\sse-probe-agent-8b-short.json` | 8B 短问答 2 delta |
| `...\sse-probe-agent-8b-long.json` | 8B 长文 reasoning 耗尽 |
| `...\sse-probe-direct-1.5b.json` | 1.5B 直连 53 delta |
| `...\sse-probe-agent-1.5b-long.json` | 1.5B 半自主 155 delta |
| `...\stop-direct-1.5b-thread.json` | 停止后 10 字落库、独立写 200 |
| `...\stop-resend-1.5b.json` | 停止后同会话续发 |
| `...\consecutive-stops-1.5b.json` | 连续三次停止无锁 |
| `...\resend-after-stop.json` | 停止后再发正常回答 |
| `...\sse-auth-401.json` | 真实 401 |
| `...\sse-upstream-down.json` | 上游不可用 |
| `...\browser-ui04-02-stop-refresh.json` | 浏览器停止/刷新 |
| `...\browser-ui04-02-stop.png` | 停止截图 |
| `...\browser-ui04-02-refresh.png` | 刷新截图 |

敏感文件 `private.json`、`data\config.json`、`workbench.db`、`llama-*.err.log`（含 `--api-key`）未进入报告、截图或 Git。

## 15. 结论

| 问题 | 结论 |
| --- | --- |
| 默认 Agent 是否真实增量输出 | **是**：8B 61 个正文 delta、120 字、DB 一致；但长正文与真实工具调用 BLOCKED |
| 直连是否真实增量输出 | **是**：1.5B 53 个正文 delta、87 字 |
| 停止是否真正终止上游推理 | **部分**：应用取消 `agent_task` 并取消上游流；未直接观测 llama.cpp 进程停止 token 生成，标 BLOCKED |
| 350ms 重载是否有落库竞态 | **已消除**：改为终态轮询，停止后 0.396–0.443 秒可见落库 |
| 真实错误是否显示 | **是**：401、上游不可用均显示 error 卡并退出 loading |
| 会话隔离与刷新恢复 | 刷新 **PASS**；会话隔离契约 **PASS**，真实 A/B 并发 **NOT RUN** |

**总体：P0-1 PASS；P0-2 流式核心 PASS（长正文/真实工具调用 BLOCKED）；P1 PASS；P2 契约 PASS。未合并、未部署生产。**
