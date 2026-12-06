# 本地 AI 工作台 · 架构与开发手册

> 用途：这份文档同时是**现状说明书**和**重新架构的设计基线**。任何人（包括另一个 AI 模型）读完它，应该能：
> 1. 知道每个功能在哪里、怎么跑起来的；
> 2. 按既有流程改代码、跑测试、发版本；
> 3. 按第 10–11 章做重构，而不破坏现网。
>
> 文档基准：`main` 分支 `v0.13.0.7`（2026-12-04），测试 **981 passed / 2 skipped**（另有浏览器交互冒烟，`WORKBENCH_E2E=1` 时单独跑），API 版本 `0.13.0.6`。凡是数字（端点数、表数、行数）都是实测值，改动后请同步更新本文；附录 A–D 是逐项清单，正文只给量级。

---

## 1. 项目定位与设计前提

工作台是一个**单机、内网、自带账号体系的 AI 门户**，不是通用云平台。所有设计取舍都来自这四条前提：

| 前提 | 含义 | 带来的约束 |
|---|---|---|
| 单进程部署 | 一个 uvicorn 进程 + 一个事件循环 | 天然适配 SQLite 单写者；不能直接加 `--workers` |
| 数据不出内网 | 会话、文档、密钥都在本机 `data/` | 不做多租户隔离，不做跨机共享存储 |
| 本地模型优先 | llama.cpp 由程序自己拉起和托管 | 单模型串行，切换要重启进程 |
| 管理员即部署者 | 装软件的人和管理员是同一个人 | 控制台承担"安装向导"职责，配置项必须可 GUI 修改 |

**因此**：数据库换 PG 的唯一动机是"要多实例"，不是"性能不够"；模型换云端或 vLLM 的唯一动机是"要并发"，不是"本地跑不动"。

---

## 2. 现状架构（AS-IS）

### 2.1 运行时拓扑

```
浏览器（用户端 /console 控制台 / 共享页）
        │  HTTPS 或 局域网 HTTP，Bearer Token / Cookie 会话
        ▼
┌─────────────────────────────────────────────┐
│ uvicorn 单进程（run.py → backend.main:app）  │
│  ├─ 中间件：CORS、安全响应头、异常兜底        │
│  ├─ 29 个 router 文件、34 个 APIRouter 对象，373 条路径 / 454 个操作 │
│  ├─ 80 个 service（业务逻辑，无状态为主）      │
│  ├─ logbus 后台协程：批量把调用记录写 requests │
│  └─ 共享 SQLite 连接（异步锁串行化）          │
└───────┬──────────────┬──────────────┬────────┘
        │              │              │
   data/workbench.db  llama-server  外部 OpenAI 兼容服务
   （WAL，54 张业务表） （子进程，串行） （供应商 / 算力池节点 / 平台模型）
```

模型层有四种来源，路由优先级见 6.3：
`算力池 → 可达的平台模型（vLLM/Ollama/LM Studio）→ 供应商名单 → 本地 llama.cpp`。

### 2.2 分层与依赖规则（现状）

只有三层，且**没有仓储层**：

```
routers/   —— HTTP 契约：参数校验、鉴权、拼 SQL 或调 service、返回 JSON
services/  —— 业务逻辑：可被多个 router 复用，允许直接 import db 与 config
db.py      —— 数据访问：建表、迁移、fetch_all/fetch_one/execute/executemany/audit
```

依赖方向是单向的：`routers → services → db/config`。反向依赖（service 调 router）是不允许的，目前也没有出现。`pipeline.py` 是横切机制（钩子），`logbus.py` 是异步写队列，两者不依赖业务模块。

> 现状的最大问题：**部分 router 直接写 SQL**（如 `chat.py` 里大量 `INSERT INTO messages ...`），导致"业务规则"散落在 HTTP 层，换表结构或换数据库时要改路由文件。这是第 10 章要解决的第一个问题。

### 2.3 目录与模块地图

```
workbench/
├── run.py                 启动入口：读配置 → 设定 WORKBENCH_PORT → uvicorn.run
├── start.ps1 / start.sh   一键启动：建 venv、装依赖、后台拉起、打印访问地址
├── stop.ps1 / restart.ps1 停止 / 重启
├── backend/
│   ├── main.py            FastAPI 装配：lifespan、中间件、挂载、健康检查、静态页
│   ├── config.py          DEFAULTS（约 70 个键）+ load_config/save_config
│   ├── db.py              建表 SCHEMA / KB_SCHEMA、23 个版本化迁移、共享连接、审计
│   ├── security.py        口令、会话、Token、CSRF、权限装饰器、登录失败限流
│   ├── pipeline.py        生成前后钩子（before_render / before_call / after_call）
│   ├── logbus.py          调用记录（requests/spans）批量落库
│   ├── routers/           29 个模块，见附录 A
│   ├── services/          80 个模块，见附录 B
│   └── console/           管理控制台（index.html + core/models/session/tabs/boot + panels/*.js + console.css，静态挂载）
├── frontend/              用户端（index.html + 12 个域脚本 + app.css + app.ui.css + 共享页）
├── tests/                 31 个文件（含 conftest）：30 个测试模块，219 条用例 + 5 条浏览器冒烟（默认跳过）
├── docs/                  本文档与后续设计说明
├── data/                  运行期数据（见 2.5）
├── models/                本地 GGUF
├── platforms/             本地推理平台安装目录（llama.cpp 等）
└── .github/workflows/     ci.yml（3.10/3.12 矩阵跑 pytest + 前端脚本检查 + e2e 浏览器冒烟）、docker.yml（构建+冒烟+推 GHCR）
```

### 2.4 请求链路

**普通 JSON 请求**

```
HTTP → CORS/安全头中间件 → 路由函数
     → Depends(current_user) 解析 Bearer 或 Cookie 会话（security.session_user）
     → Depends(admin_user) 额外校验角色与 admin_role 权限集
     → 业务逻辑（service 或直接 SQL）
     → JSONResponse（错误统一抛 HTTPException(status, detail)）
```

**流式对话（`POST /api/chat/stream`，最关键的一条链路）**

```
1. 校验：消息非空 / 附件 ≤5 / 配额 quota.check / 模型权限 access.can_use
2. 内容安全：moderation.guard_input（命中则 400）
3. 路由决策：routing.resolve → {provider, base, key, model, strategy, pool_id...}
4. 落库：新建或校验会话 → 写入 user 消息 → 更新会话时间
5. 组装上下文：_build_context（历史消息、知识库、资料库、记忆、技能、附件、联网）
6. 钩子：pipeline.run("before_call")，允许改写 base/key/model（缓存、灰度），也可以改写 prompt（插件）；prompt 改了会重算 prompt_hash
7. 返回 StreamingResponse(event_stream)：
   ├─ 准入控制 admission.enter(用户)  ← 全局信号量 + 每分钟限流
   ├─ 本地则 model_usage.begin(模型, 用户)  ← 切换保护
   ├─ 逐行转发上游 SSE，翻译成 {type: meta|delta|reasoning|error|done}
   ├─ 输出过滤器 moderation.StreamFilter（跨块敏感词）
   └─ finally：落 assistant 消息、生成文档、写 requests/spans、释放准入与占用
```

关键约束：**流一旦开始就无法改 HTTP 状态码**，所以准入拒绝、上游报错都只能以 `data: {"type":"error"}` 事件下发给前端，HTTP 仍是 200。这是排查"聊天没反应"类问题的前提知识。

**插件扩展（P3-4，0.10.28.0）**

- 载体：`plugins/<id>/plugin.json`（清单）+ 入口 py（默认 `plugin.py`，暴露 `register(api)`）。扫描两个位置：程序目录 `plugins/`（随版本分发）与数据目录 `plugins/`（自己放），同 id 先扫到的优先，最多 50 个。
- 加载：`services/plugins.py` 用 `importlib.util.spec_from_file_location` 加载，把 `api.on(stage, fn)` 注册的函数包一层超时（2 秒）与错误记账后交给 `pipeline.register`；停用时从 `pipeline.HOOKS` 里按引用摘除 wrapper，不留残钩。
- 开关：配置 `plugins_enabled`（默认 False）与 `plugins_enabled_ids`（列表）；总开关关闭时即使 id 在列表里也不 import 代码。启动时 `main.lifespan` 调 `plugins.boot()` 恢复。
- 隔离边界：插件是管理员自己写的本机代码，无沙箱、无市场、无在线安装；异常/超时只进当轮 `hook_errors` 与插件 `last_error`，不打断对话。
- 接口：`/api/admin/plugins`（GET 清单 + hooks 汇总）、`/refresh`、`/global`、`PATCH /{id}`，均要求管理员；控制台「插件」页对应这三个动作。

### 2.5 数据层

- 文件：`data/workbench.db`，WAL 模式，`foreign_keys=ON`。
- 54 张业务表（清单见附录 C），按域分为：身份权限、对话内容、模型路由、知识与资料、协作组织、运维审计。
- 迁移：`db.py` 的 `apply_migrations()` 按 `schema_migrations.version` 顺序执行，当前 23 个版本；新增字段/表一律通过新版本迁移，**不改历史迁移函数**。
- 访问方式：`fetch_all/fetch_one/execute/executemany` 走**进程内一条共享连接**，由 `asyncio.Lock` 串行化；`connect()` 仅用于建库、迁移、维护类长任务。
- 一致性维护：`database_admin.health()` 做 `integrity_check` + `foreign_key_check`，异常可用 `repair_foreign_keys()` 清理孤儿行（先自动快照）。

### 2.6 运行期数据目录

```
data/
├── workbench.db (+ -wal/-shm)   主库
├── config.json                  运行配置（控制台改的都在这里）
├── secret.key                   AES-GCM 主密钥（供应商 Key、连接密码加密用）
├── branding/                    Logo 与品牌图
├── uploads/                     聊天附件原文件
├── audio/                       TTS 生成的 mp3
├── exports/                     导出的 CSV / SQL
├── backups/                     整机备份、迁移包
├── database_backups/            数据库中心快照
├── migrations/                  整机迁移包
├── installers/                  离线安装包（llama.cpp zip / ollama-windows-amd64.zip）
├── shares/                      网站分享包
└── logs/                        app.log、llama.log
```

程序侧（`BASE_DIR` 下，可整体搬走）：

```
platforms/
├── llama.cpp/                   llama.cpp 程序（llama-server），安装包缓存在 .downloads/llama.cpp
├── ollama/                      Ollama 便携版（ollama.exe + lib/），模型在 ollama/models
├── lmstudio/                    LM Studio 无界面版 llmster；home/ 是它的 HOME，lms 在 home/.lmstudio/bin
│   └── models/                  LM Studio 自己的模型
├── vllm/                        仅 Linux：.venv/ 是 vLLM 的独立虚拟环境
├── .downloads/<引擎>/           各引擎的安装包 / 压缩包缓存（可随时删）
└── .tmp/                        解压与安装期临时目录（替掉系统 %TEMP%）

data/cache/
├── pip/                         pip 缓存（PIP_CACHE_DIR）
└── huggingface/                 HF 缓存（HF_HOME）
```

- 统一落脚点由 `backend/services/platform_store.py` 提供：`platforms_root()` / `target()` / `models_dir()` / `downloads()` / `tmp_root()` / `workbench_tmp()` / `cache_root()` / `child_env()` / `summary()`。四个可管理引擎写在 `MANAGED_ENGINES`，新引擎接入时只需在这里加 key 并在 `platform_deploy.deploy()` 加分支。
- `child_env()` 把子进程的 `TMP` / `TEMP` / `TMPDIR` / `PIP_CACHE_DIR` / `HF_HOME` / `XDG_CACHE_HOME` 全部改指到上面这些目录（LM Studio 额外把 `HOME` / `USERPROFILE` 指到 `platforms/lmstudio/home`），安装过程不写 `%TEMP%`、`%LOCALAPPDATA%`、`~/.cache`、`~/.ollama`、`~/.lmstudio`。
- `installer.py` 的 llama.cpp 安装包落地 `platforms/.downloads/llama.cpp/`，解压临时目录用 `platform_store.workbench_tmp(cfg, "llama-extract")`；Ollama / LM Studio 同理走 `platform_store.download_dir(cfg, key)`。
- 部署卡片上的 `usage` 由 `platform_deploy.engine_usage()` 生成（API 地址、示例模型、curl、步骤、`frontend_ready`/`frontend_count`），随 `/api/system/local-deploy` 一起返回；`GET /api/system/engine-home` 返回目录清单与体积给控制台「下载与安装目录」面板。
- `platforms_dir` 可从控制台「部署 · 存储位置」改；`ollama_dir` 不落配置，始终 = `<platforms_dir>/ollama`，只有 `WORKBENCH_OLLAMA_DIR` 能覆盖。
- Ollama 启动时显式传 `OLLAMA_MODELS=<ollama_dir>/models`，所以 `ollama pull` 的模型不会跑去 `%USERPROFILE%\.ollama`。
- 系统目录里已装 Ollama 的机器：`detect()` 返回 `managed=false`，卡片显示系统程序目录与它真实的模型目录，并提供「装到工作台目录」（`deploy?force=1` 走便携版）和「迁移旧模型」（`/api/system/local-platforms/ollama/adopt-models`）。

---

## 3. 功能清单（按业务域）

每个域给出：职责、关键实现文件、对外入口。端点全量清单见附录 A。

### 3.1 身份与权限

- 账号：初始化管理员（`/api/auth/setup`）、登录、注册（可关）、改密、会话列表与踢出。
- 登录方式可插拔：用户名口令、手机/邮箱验证码（`otp.py`、`auth_delivery.py`）、QQ/微信 OAuth（`auth_oauth.py`），由 `auth_providers.py` 注册表统一描述，控制台可配。
- 一个账号多身份：`auth_identities` 表，`provider + provider_uid` 唯一。
- 权限三层：`users.role`（admin/user）+ `admin_roles.permissions`（管理员细分权限）+ `users.allowed_models`（模型白名单）。
- 实现：`security.py`（`current_user` / `admin_user` / `permission_for_path` / `check_csrf`），路由 `auth.py`、`users.py`、`auth_admin.py`。

### 3.2 对话与生成

- 会话 CRUD、清空、置顶、重命名；消息带 reasoning、tokens、meta（附件/技能/联网/记忆/生成文件）。
- 流式生成、重新生成、停止、TTS 朗读。
- 上下文组成：最近消息 + 知识库片段 + 资料库文档 + 长期记忆 + 技能提示词 + 附件正文 + 联网摘要。
- 实现：`routers/chat.py`（770 行，最复杂的一个路由）、`services/attachments.py`、`kb.py`、`library.py`、`memory.py`、`skills.py`、`websearch.py`、`docgen.py`。

### 3.3 模型与路由

- 模型清单 52 条内置（九大分类），支持下载 GGUF、上传自有 GGUF、独立引擎仓库下载、删除、改别名。
- 下载来源按引擎分开：llama.cpp 走 GGUF 直链（`models_dir/<filename>`）；Ollama 走 registry tag（`ollama pull <tag>` → `platforms/ollama/models` 的 blobs/manifests）；vLLM/SGLang/ComfyUI 等独立引擎整仓库下到各自目录。同一个模型在多平台下各存一份、格式不互通（`backend/ollama_tags.py` 存“内置 key → Ollama tag”映射，模型列表每条带 `ollama_tag/ollama_ready/ollama_pulled`）。
- 本地 llama.cpp 生命周期：安装 → 加载 → 卸载 → 切换（切换有"别人正在生成"保护）。
- 平台卸载：`POST /api/system/local-platforms/{key}/uninstall` → `platform_deploy.uninstall()`，先停工作台拉起的进程（Ollama serve / llama-server）与端口，再删 `platforms/<key>` 程序、`lib` 与该平台的便携包缓存，**保留** `platforms/ollama/models` 与 `data/installers/`；系统安装的平台（`managed=false`）拒绝并提示手动卸载。
- Ollama 拉模型：`POST /api/system/local-platforms/ollama/pull` 走 Ollama 的 `/api/pull` 流式接口，进度写进 `platform_deploy.PULL`，`GET` 同路径轮询，完成后 `platform_models.invalidate()` 让下拉立刻刷新。
- 平台模型：已勾选且健康的外部 OpenAI 兼容服务，自动把 `/v1/models` 暴露到前端下拉。
- 供应商与路由：`providers`（云端 Key、价格）、`routes`（策略与 fallback），`routing.resolve` 做最终决策。
- 实现：`routers/models.py`、`services/llama.py`、`platforms.py`、`platform_models.py`、`routing.py`、`model_usage.py`、`access.py`。

### 3.4 知识库与资料库

- 共用 `kb_docs` 表，靠 `module` 字段区分 `kb`（知识库）和 `library`（资料库），靠 `scope` 区分 public/personal。
- 知识库：切块 + FTS5 全文检索（无 fts5 退化为 LIKE），`kb_top_k` 控制注入条数。
- 资料库：整篇文档按需选用，受 `library_max_docs` / `library_max_chars` 限制。
- 附件自动入库：聊天上传的可读文件进入用户个人资料库。
- 实现：`services/kb.py`、`library.py`、`attachments.py`，路由 `kb.py`、`library.py`。

### 3.5 内容安全

- 输入拦截 + 输出流式替换/拦截，敏感词可分组、可批量导入，命中写 `moderation_hits`。
- 开关与动作（block/replace/warn）在控制台配置。
- 实现：`services/moderation.py`，接入点在 `chat.py` 和 `/v1/chat/completions`。

### 3.6 协作与组织

- 智能体（agents，带专属提示词与模型）、小队（squads，成员 + 智能体 + 共享会话）、公告、服务台工单、会话分享（token 快照）。
- 用户组与管理员角色（部门树、leader、排序）。
- 实现：`services/collab.py`，路由 `collab.py`、`users.py`。

### 3.7 工作台与定时任务

- 工作台模板（快捷入口、插件、技能）、分享链接、当前激活模板。
- 定时任务：频率（once/daily/weekly/monthly）、到点执行、运行记录、可联网。
- 实现：`routers/workbench.py`、`services/scheduler.py`、`front_features.py`。

### 3.8 文档生成与保留

- 把模型输出的 Markdown 转成 Word/Excel/PPT/PDF/文本，存 `generated_files`，返回下载链接。
- 保留期按 `generated_file_retention_days`，到期物理删除，前端展示剩余时间。
- 实现：`services/docgen.py`（990 行）、`retention.py`。

### 3.9 运维与部署

- 硬件探测、llama.cpp / 平台一键部署、独立引擎 pip 安装与进度。平台程序与模型统一落在 `platforms/`：llama.cpp → `platforms/llama.cpp`；Ollama 便携版 → `platforms/ollama`（模型 `platforms/ollama/models`，下载缓存 `platforms/.downloads`）；已系统安装的 Ollama 可一键接管或迁移模型。部署卡上的「卸载」只删工作台自己装进去的程序与缓存，留着用户 pull 的模型和 `data/installers` 的安装包。
- 开机自启、桌面快捷方式、内网穿透（cloudflared）、网络诊断。
- 备份/恢复/整机迁移/网站分享包、日志查看、系统设置。
- 四个可管理引擎同一套管线：`deploy()` 按 key 分发到 `_deploy_llama/_deploy_ollama/_deploy_lmstudio/_deploy_vllm`，都一样是“检测 → 下载 → 校验 → 解压/安装 → 启动 → 探测 `/v1/models`”，按钮与状态一致。LM Studio 装官方无界面版 llmster（`platforms/lmstudio`，`HOME` 指到 `platforms/lmstudio/home`；`lms server start --port 1234`）；vLLM 只在 Linux 一键装（`platforms/vllm/.venv`），Windows 给 WSL2 / Docker / 社区轮子三条路线。
- 整机卸载：根目录 `uninstall.bat` / `uninstall.sh`（与 `start.bat` / `stop.bat` 同级），`uninstall.ps1` 负责实际动作——停服务、按可执行文件路径结束工作台拉起的引擎进程、撤开机自启（Windows 启动文件夹 `LocalAI-Workbench.cmd` / Linux systemd+crontab / macOS LaunchAgent）、删指向本目录的桌面图标、删目录；支持 `-KeepModels` / `-KeepData` / `-DryRun`，默认手输 `UNINSTALL` 确认。控制台「整机卸载」面板给出本机 `uninstall.bat` 路径。
- 部署卡「接入与使用」：`engine_usage()` 给 API 地址、示例模型、curl、步骤与 `frontend_ready`；平台健康时模型自动进用户端下拉（`platform_models`）。目录清单接口 `GET /api/system/engine-home` 供「下载与安装目录」面板。
- 实现：`services/installer.py`、`platform_deploy.py`、`platform_store.py`、`engine_install.py`、`autostart.py`、`shortcuts.py`、`tunnel.py`、`backup.py`、`netinfo.py`，路由 `system.py`（43 个端点，最大的运维入口）。

### 3.10 数据库中心

- 浏览表/字段/索引/外键，单行增删改、CSV 导出、只读 SQL 控制台。
- 外部 MySQL/PG/SQLite 连接管理（密码 AES-GCM 加密）、连接串解析。
- 一键迁移到外部库（建表、索引、外键、分批复制、逐表行数校验、进度与历史）。
- 健康检查（完整性、外键、空闲页、文件大小）、VACUUM、孤立外键修复、一致性快照。
- 实现：`services/database_admin.py`（1791 行，全项目最大的 service），路由 `database.py`。

### 3.11 可观测

- 每次生成落一条 `requests`（33 列：命中、耗时、ttft、token、成本、路由决策、提示词哈希），并附 `spans`（检索/模型两段）。
- 独立 `audit_logs` 记录管理员动作（谁、对什么、什么时候、IP、成功失败）。
- 实现：`logbus.py`、`db.audit`，控制台「概览」「调用记录」「审计日志」三页。

### 3.12 对外 API

- `/v1/models` 与 `/v1/chat/completions`（OpenAI 兼容），用用户自建 API Key（`apikeys.py`，只存哈希）。
- 同样走路由、内容安全、配额、准入、调用记录。

### 3.13 品牌与前端门面

- Logo、登录文案、页脚、备案号、水印，全部存配置；登录页与用户端实时读取。
- 实现：`services/branding.py`、`routers/branding.py`、`front_features.py`。

---

## 4. 前端与控制台

### 4.1 用户端 `frontend/`

| 文件 | 行数 | 职责 |
|---|---|---|
| index.html | 766 | 页面骨架、侧栏、聊天区、设置弹层 |
| core.js | 300 | 状态 `S`、`$ / $$ / esc / api / toast` 等基础工具、主题偏好 |
| auth.js | 412 | 登录 / 注册 / 初始化、启动引导 `boot` |
| models.js | 281 | 模型下拉、模型切换与加载保护 |
| skills.js | 260 | 技能、前台功能开关与图标 |
| attachments.js | 93 | 附件上传、OCR 状态与预览 |
| conversations.js | 211 | 会话列表、新建 / 重命名 / 删除 |
| messages.js | 274 | 消息渲染、Markdown、推理折叠、文件卡片 |
| generation.js | 248 | 流式生成、停止 / 重生成、排队与错误 |
| settings.js | 999 | 设置：账号、知识库、资料库、选择器、API、对话、数据、输入布局 |
| events.js | 370 | 全局事件分发 `bindEvents` |
| collab.js | 265 | 伙伴、小队、公告、工单、对话分享 |
| workbench.js | 1197 | 工作台模板、定时任务、抽屉；末尾 `bindEvents()` / `boot()` |
| app.css | 1406 | 基础样式与主题变量 |
| app.ui.css | 578 | 新版视觉层 |
| share.html / share.js | 38 / 19 | 会话分享只读页 |
| workbench-share.html / .js | 53 / 92 | 工作台模板分享页 |

代码组织按域分文件（0.8.3.0+）：原 `app.js` 的 IIFE 包裹已去掉，12 个脚本共享同一全局词法作用域，按 `core → auth → … → workbench` 顺序加载；新增功能放进对应域文件，不要另起体系。

### 4.2 管理控制台 `backend/console/`

| 文件 | 行数 | 职责 |
|---|---|---|
| index.html | 2780 | 31 个 tab 的页面骨架，底部按顺序加载 13 个脚本 |
| core.js | 247 | 全局状态 `S`、`api / esc / toast / confirm`、登录与外壳、品牌水印、导航与权限 |
| models.js | 724 | 硬件、平台安装、模型清单与引擎、开机自启、桌面快捷方式 |
| session.js | 370 | `loadAll` / `switchTab`、全局事件入口、登录提交 |
| tabs.js | 1208 | 管理页签框架（M0–M2）、页标题 `TITLES` 与使用说明 `PAGE_TUTORIALS` |
| panels/observe.js | 257 | 概览、调用记录、供应商、路由 |
| panels/people.js | 821 | 用户与模型权限、登录方式、API Key |
| panels/content.js | 1215 | 本地前端与穿透、知识库、网站分享 |
| panels/data.js | 1692 | 数据库中心、表管理、SQL 控制台、连接、备份与迁移 |
| panels/cluster.js | 301 | 多机算力池、自定义技能 |
| panels/prompts.js | 473 | 提示词中心 |
| panels/ops.js | 670 | 审计日志、协作套件、联网检索、附件解析 |
| panels/front.js | 541 | 提示词交互、前台功能与图标库、页面输入事件 |
| boot.js | 21 | 启动引导，**必须最后加载**（首个 await 之后会调用各面板渲染） |
| console.css | 1921 | 控制台样式 |

拆分规则（0.8.3.0+）：只按行区间切片，不改一行代码，因此行为与单文件时期完全等价；所有文件共享同一个全局词法作用域，函数声明可跨文件互相调用，但 `const/let` 的初始化顺序按加载顺序，新增文件不要插到 `core.js` 之前。

31 个 tab：概览、调用记录、用户、合作伙伴、小队、公告、工单、会话分享、模型、供应商、路由、技能、提示词、智能体、知识库、资料库、记忆、机构、前台功能、内容安全、登录方式、API、网络、联网检索、附件解析、部署、算力池、备份、审计、数据库、网站分享。

**事件模型**：`document.addEventListener("click")` 单入口分发，靠 `el.id` 或 `el.closest("[data-xxx]")` 判断；每个 tab 切换时整体重渲染对应 DOM。0.8.3.0+ 起单文件巨石已按页签拆成 13 个文件（见 T1）：改某个页只动 `panels/` 下对应那一个文件。

### 4.3 版本与缓存

版本只有一个来源：`backend/version.py` 的 `VERSION` 与 `ASSET_VERSION`。

- `/api/health`、`/api/meta`、`X-API-Version` 响应头、OpenAPI `info.version`、备份/迁移/分享包清单、导库元数据 `_wb_migration_state` 全部读这个常量。
- 资源版本不写死在 HTML：`backend/console/index.html` 与 `frontend/*.html` 里写 `?v=__ASSET_VERSION__` 占位，后端返回 HTML 时替换（`main.py: render_page()`）。`/console/`、`/console`、`/`、`/index.html`、`/chat/<id>`、`/share/<token>`、`/wb/<token>` 都走注入。
- 升级只改 `version.py` 一处：后端版本、页面资源缓存键、`/api/meta.asset_version` 同步变化。只改前端资源、不动后端时，把 `ASSET_VERSION` 写成比 `VERSION` 更细的值（如 `0.8.3.0.1`）。
- 静态资源本身仍由 `StaticFiles` mount 提供，注入只影响入口 HTML。

历史坑：之前 `main.py` 0.8.1、资源 0.8.2.x、备份清单 0.7.73 三套数字并存，用户报"改了没生效"多半是 HTML 与资源版本错位。

### 4.4 错误码与前端提示

所有错误响应都带 `code`，前端按码分支，不比对中文文案。

- 机制：`backend/errors.py` 提供 `APIError` 与 `DEFAULT_CODE_BY_STATUS`；`main.py` 注册 `StarletteHTTPException`、`RequestValidationError`、`Exception` 三个处理器，统一输出 `{detail, code, ...extra}`。
- 兼容：仓库里 21 处直接 `raise HTTPException(status, "中文")`、以及 800+ 处走 `api_error()` 的写法都不用改，自动拿到状态码对应的默认码；前端读 `detail` 的旧写法继续有效。
- 结构化错误（如模型占用 409）保持 `detail` 为对象，顶层再补一份 `code`，前端既能读 `detail.code` 也能读顶层 `code`。
- 需要前端特殊处理的错误用 `raise APIError(429, "…", RATE_LIMITED, extra={"retry_after": 60})`，`extra` 平铺进响应体。
- 控制台 `api()` 与用户端 `errorText()` 都能解析字符串、校验数组、结构化对象；`Error` 上带 `status` 与 `code`。
- `/v1/*` 保持 OpenAI 错误外壳 `{"error": {"message", "type", "code"}}`，不套本项目的 `{detail, code}`。

---

## 5. 关键流程详解

以下六个流程覆盖了 80% 的故障面。改代码前先在这里找到对应的"正确行为"。

### 5.1 登录与会话

```
POST /api/auth/login
  → login_blocked(ip, username)：10 分钟窗口内失败 5 次即锁定 15 分钟（内存计数，重启清零）
  → verify_password（pbkdf2）
  → create_session：生成随机 token，库里只存 sha256，返回 Cookie(session) + csrf
  → 前端后续写操作带 X-CSRF-Token（check_csrf）
登录态另有一条并行通道：Authorization: Bearer <token>（create_access_token，默认 24h），
给 API/脚本用；user_from_any_token 让两条通道在同一个 Depends 里共存。
```

要点：会话 72 小时（`session_hours`）、令牌 24 小时（`token_hours`）；踢人 = `revoke_session` / `revoke_user_sessions`；Cookie 缺失但 Bearer 存在时不强制 CSRF。

"记住账号"只写 `localStorage`（用户端 `wb_last_username` / `wb_remember_username`，控制台 `wb_console_username` / `wb_console_remember`），不存密码；`showAuth()` / `showLogin()` 先 `reset()` 再回填，所以密码永远是空的。控制台只有在 `setupMode`（库里还没有管理员）才预填 `admin`，并在描述里写明"这是即将创建的第一个管理员"。

控制台与用户端同源（`/` 与 `/console/`），所以**复用同一个 cookie 会话**：`boot.js` 先 `GET /api/auth/me` 判身份，cookie 有效且角色是 admin 就直接进控制台，只在 401 或非管理员时才弹登录页（后者在提示里写明当前账号不是管理员）。只有 localStorage 令牌的旧浏览器仍走 Bearer 分支；`core.js` 的 `api()` 在无令牌时自动带 `X-CSRF-Token`（取 `wb_csrf`），因此登出、保存这类写操作在纯 cookie 会话下也合法。用户端"管理控制台"按钮与账号行并排放在侧栏底部，非管理员不显示。

### 5.2 聊天流式生成（`chat.py` 的骨架）

```
event_stream():
  try:
    token = admission.enter(user_id)          # 全局 4 路 + 每账号 30 条/分钟
    if local: model_usage.begin(model, user)  # 切换保护：有在跑就不许换模型
    async for chunk in upstream:  yield 翻译后的事件
    if 输出内容安全: yield replace/block
  except AdmissionRejected: yield {type:error, code:admission_limited}
  finally:
    落 assistant 消息 / 解析生成文件 / logbus.put(requests+spans)
    admission.leave() / model_usage.end()
```

- 事件协议：`meta`（模型、路由、ttft）→ `delta` / `reasoning` → `error` → `done`。
- 中断：前端断开时 `request.is_disconnected()` 会 break，finally 仍会落库半截内容（这是设计行为，不是 bug）。
- 上下文超预算时按 `_build_context` 的优先级裁剪：附件正文 > 资料库 > 知识库 > 记忆 > 历史。

### 5.3 模型路由与切换保护

```
routing.resolve(user, requested_model):
  1. 算力池（cluster）：pool.enabled → 按权重/轮询选 node → 失败重试 retries 次
  2. 平台模型：platform_models.reachable()（8 秒缓存）→ 取第一个健康节点
  3. 供应商：providers.enabled，按 routes 策略与 fallback
  4. 本地 llama.cpp：需 model_usage 无占用
返回 {provider, base, key, model, pool_id, node_id}
```

切换保护：`model_usage.begin()` 在有活跃生成时抛 `Busy`，控制台提示"正在被 N 个对话使用"；`/api/models/load` 强制参数可覆盖，但要在 UI 二次确认。

**流式重试阶段**（0.17.0.2）：算力池换节点只看「用户是否已经看到内容」，判定收在 `backend/services/upstream.py` 的 `sse_has_visible_output()`。正文、`reasoning_content`、`tool_calls` / `function_call`、`route_switch` 算已输出；`role` 首包、空 delta、usage 收尾、`finish_reason` 都不算。网页聊天（`chat_run.py`）和 OpenAI 兼容 API（`openai_api.py`）共用同一判定：未输出时记录节点失败并换下一位；已输出时保留半句、记失败并报错，不再重试，避免同一段回答写两遍。

**副本池可用性与资源汇总**（0.18.0.0）：`list_pools()` 为每个成员计算 `available`（成员启用 + 节点启用 + 在线 + 非维护 + 不在冷却），池级给出 `replicas` / `available` / `degraded`；`candidates()` 在有未跑满副本时只保留这些副本，全部跑满才让请求按并发上限排队。`resource_summary(nodes)` 只合计在线且真有遥测的节点（离线最后一帧和空遥测都不算），结果放在 `/api/admin/cluster` 的 `stats.resources`，控制台资源条与本机单机资源分开显示。

**节点 mTLS 与独立证书**（0.19.0.0）：`services/agent_tls.py` 管本地 CA、网关服务端证书和每节点客户端证书。浏览器仍走主端口 9100；独立的 9101 TLS 监听只转发 `/api/cluster/agent/*`，握手后按 SHA-256 指纹查 `cluster_nodes.cert_fingerprint` 并核对 `cert_revoked_at`，再用进程内随机 `X-Workbench-Proxy-Key` 转发给主应用；主应用不信任外部伪造的 `X-Workbench-*` 头。mTLS 配对的节点批准时签发 365 天客户端证书，私钥用 `secrets_store` 加密暂存，claim 或管理员下载 zip 后清空；节点一旦有指纹，心跳只能从证书入口来，纯令牌走 9100 会被 401 拒绝。吊销只写 `cert_revoked_at`，换证书重新签发并替换指纹，旧证书立即失效；`agent_tls_enforce` 控制是否连未绑定证书的旧节点也拒绝。

**模型下载统一入口**（0.20.0.0）：单文件 GGUF 走 `services/downloader.py` 的分段任务（Range 探测 → 2–8 段 → 动态并发 → 大小 + SHA-256 校验，失败不落盘），`llama.download_model()` 只负责把模型行映射成任务和写 `downloads` 状态。整仓库走 `services/hf_models.py`：先读镜像 `/api/models/<repo>?blobs=true` 和官方同接口，拿到 commit sha 后钉 `revision` 下载；两边 sha 都有且不同直接拒绝，官方不可达时继续镜像但标记 `mirror_verified=false`，不谎称已校验。`hf_xet` 仅在官方 endpoint 自动启用，镜像设置 `HF_HUB_DISABLE_XET=1` 避免卡 CAS；`HF_XET_HIGH_PERFORMANCE` 默认关闭，只有 `download_xet_high_performance` 明确打开才设。完成写 `.workbench-downloaded`（repo / revision / endpoint / verified / xet / files / bytes），`hf_models.verify()` 拿标记 revision 与源站比对，控制台「核对版本」调用 `/api/models/{key}/verify`。

### 5.4 知识库检索

```
上传 → attachments.parse_upload（文本直读；PDF/Word/Excel/PPT 用 python-docx/pypdf/...）
     → kb.add_document：切块 ~500 字、写 kb_docs + FTS5 索引
提问 → kb.search(query, top_k)：FTS5 MATCH（不可用则 LIKE）→ 取前 N 块
     → 拼成"参考资料"段落注入 system message，并记 message.meta.kb
```

权限：`kb_use_public` / `kb_use_personal` / `library_use_*` 四个开关在 `users` 表，`kb.py` 每次检索前校验；个人文档永不跨账号可见。

### 5.5 文档生成与过期

```
生成结束 → docgen.build(markdown, format)：识别 ```代码块或显式指令
        → 写 generated_files（原文件 + 元信息），返回 /api/chat/files/{id}/download
        过期：retention 定时扫描 expires_at → 物理删除 + 前端灰显"已过期"
```

支持 docx / xlsx / pptx / pdf / txt / csv / md；docgen 内部按标题层级推断结构，不保证复杂表格还原。

### 5.6 备份、迁移、发布包

三条相似但独立的路径，别混用：

| 能力 | 入口 | 产物 | 恢复方式 |
|---|---|---|---|
| 整机备份 | `POST /api/system/backup` | `data/backups/*.zip`（库+配置+上传） | 控制台"备份"页还原 |
| 数据库快照 | `database_admin.create_database_backup` | `data/database_backups/*.db` | 数据库中心还原 |
| 一键迁移 | `database_admin.migrate` | 目标库（MySQL/PG/SQLite） | 改配置指向新库 |
| 网站分享包 | `services/shortcuts` + `data/shares` | 静态站 zip | 解压即用 |

`repair_foreign_keys()` 在删除孤儿行前**一定会先做快照**，这是硬约束，不要改。

---

## 6. 开发流程

### 6.1 环境准备（Windows 开发机）

```powershell
Set-Location D:\AI\workbench
# 依赖（首次）
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip install pytest   # 仓库里的 requirements-dev.txt 只有 pytest
# 跑测试（必须给 secret，且不要指到线上 data 目录）
$env:WORKBENCH_SECRET="pytest-secret-key-do-not-use-in-production"
.\.venv\Scripts\python.exe -m pytest -q          # 期望 981 passed / 2 skipped（约 3 分钟；e2e 自动跳过）

# 浏览器交互冒烟：装内核后单独跑，约 17 秒
.\.venv\Scripts\python.exe -m playwright install chromium
$env:WORKBENCH_E2E="1"
.\.venv\Scripts\python.exe -m pytest -q tests/test_e2e_smoke.py   # 期望 5 passed
```

测试的 `conftest.py` 自己 `mkdtemp` 并固定 `WORKBENCH_DATA`，但**shell 里残留的 `WORKBENCH_DATA` 会污染它**——曾出现 `no such table: auth_identities` 的假失败，根因就是环境变量指到了别的临时目录。跑测试前 `Remove-Item Env:WORKBENCH_DATA`。

### 6.2 本地运行与验收

```powershell
Set-Location D:\AI\workbench
.\stop.ps1; Start-Sleep 2; .\start.ps1 -NoBrowser     # 后台起服务，日志 data\logs\app.log
Invoke-RestMethod http://127.0.0.1:9100/api/health    # {"status":"ok","version":"0.13.0.4"}
```

验收顺序固定：**接口 → 页面 → 截图**。
- 接口：`/api/docs`（Swagger）或直接 curl；
- 页面：`http://127.0.0.1:9100/`（用户端）、`/console/`（控制台）；
- 截图：UI 改动必须给"改前/改后"，因为视觉细节会被当作验收标准。

临时验证不想动线上数据时，用独立端口 + 独立数据目录：

```powershell
Start-Process .\.venv\Scripts\python.exe -ArgumentList "-m","uvicorn","backend.main:app","--host","127.0.0.1","--port","9403"
# 并且备份/指回原 WORKBENCH_DATA，验完 kill 掉进程
```

### 6.3 常见改动的工作流（Recipe）

**A. 新增一个后端接口**

1. 在对应 `routers/*.py` 加函数，`Depends(current_user)` 或 `admin_user`；
2. 复杂逻辑放 `services/`，路由里只做参数与返回；
3. 需要审计就 `await audit(..., action="xxx.yyy")`；
4. 在 `tests/` 补 1 条 happy path + 1 条权限拒绝；
5. 控制台或前端接入点在 4.2/4.1 对应分组里加。

**B. 新增一张表 / 一个字段**

1. 只加**新版本迁移**：`db.py` 的 `apply_migrations()` 里追加 `(N, "name", fn)`，函数内用 `ALTER TABLE` / `CREATE TABLE`；
2. 若表属于知识库域，同步 `KB_SCHEMA`；
3. 迁移必须幂等（先 `PRAGMA table_info` 判断，或 `IF NOT EXISTS`）；
4. 跑测试会自动建新库，另需在**现网库副本**上跑一次迁移验证。

**C. 新增一个控制台页面**

1. `console/index.html` 加 tab 与面板骨架；
2. `backend/console/panels/<域>.js` 里加渲染函数 + 事件分支（单入口 click 分发；不知道放哪个就查 4.2 的表）；
3. 权限：`permission_for_path` 里登记路径前缀，否则普通管理员看不到；
4. 页面必须有"详细说明"入口（项目既有约定）。

**D. 改模型路由或加平台**

1. 平台注册表在 `services/platforms.py`（llama.cpp / ollama / vllm / lmstudio / custom）；
2. 地址配置在 `config.platform_endpoints`，控制台「部署」页可改；
3. 新提供方要能被 `platform_models.reachable()` 探测，就必须实现 `/v1/models`；
4. 改完必须验证：模型下拉能列出、选中能生成、失败能回落。

**E. 改前端样式**

1. 只改 `frontend/app.ui.css` 或 `console.css`，优先走已有 CSS 变量；
2. 改完把 `backend/version.py` 的 `ASSET_VERSION` 上调（页面里的 `?v=__ASSET_VERSION__` 由后端注入，不用手改 HTML）；
3. 窄屏（≤600px）必须自测，历史问题多出在这里。

### 6.4 提交、CI 与发布

```powershell
# git / gh 需要显式指定，或把 git 的 cmd 目录加进 PATH
$env:PATH = "C:\Users\Administrator\AppData\Local\WorkbenchTools\git\cmd;$env:PATH"
$env:HTTP_PROXY="http://127.0.0.1:7890"; $env:HTTPS_PROXY="http://127.0.0.1:7890"
& "C:\Users\Administrator\AppData\Local\WorkbenchTools\git\cmd\git.exe" add -A
& "...\git.exe" commit -m "Short imperative summary"
& "...\git.exe" push origin main
& "C:\Users\Administrator\AppData\Local\WorkbenchTools\gh\bin\gh.exe" run list --limit 3
```

CI 两个工作流：

| 工作流 | 触发 | 内容 | 通过标准 |
|---|---|---|---|
| `ci.yml` | push main / PR | Python 3.10 与 3.12 矩阵 `pip install -r requirements*.txt` + `pytest -q` | 两个版本全绿 |
| `docker.yml` | push main / tag v* | buildx 构建镜像 → 起容器 → 轮询 `/api/health` 30 次 → 校验首页 → 推 GHCR | health 200、首页有内容 |

**发布 = 拉代码 + 重启 + 健康检查**，没有滚动发布：

```
stop.ps1 → git pull → start.ps1 -NoBrowser → /api/health → 打开控制台抽查一个页面
```

**回滚**：`git revert <sha>` 或 `git reset --hard <上一个 tag>` → 重启；数据层回滚用 `data/backups` 的 zip，**不要**用旧代码跑新库（迁移不可逆）。

**发布与镜像标签**

- 产品版本是四段（`0.8.3.0`），**不是合法 semver**（semver 只认 `X.Y.Z`）。镜像版本标签因此不能依赖 `type=semver`，要用 `type=ref,event=tag` 让 tag 名原样成为镜像标签（`v0.8.3.0`）；两条 `type=semver` 保留给未来可能出现的三段 tag。
- 发布顺序：`git tag -a vX.Y.Z.W` → `git push origin vX.Y.Z.W`。**Tag 本身就是发布口径**：控制台更新检查同时读 Releases 与 Tags，只打 tag 不发 Release 也能更新到新版本；Release 仅用于附更新说明（`gh release create` 可选）。打 tag 会同时触发 Docker 工作流的 smoke 和多架构推送。
- `latest` 只在 `main` 分支构建时打，release 不覆盖它。
- tag 打错要挪回：删本地与远端 tag → 在新提交上重建；若之前建过 release，再 `gh release edit <tag> --draft=false`（删 tag 那一刻 release 会变成 draft）。

### 6.5 需求到上线的固定节奏

1. 需求卡：目标一句话 + 验收标准（可勾选）+ 不做什么；
2. 设计：改哪些表/端点/页面，是否影响权限与配额；
3. 实现：后端 → 测试 → 前端 → 联调；
4. 验收：接口 + 页面 + 截图 + 回归（`pytest -q` 195 全绿）；
5. 交付：提交 → CI 绿 → 重启 → 现网抽查 → README/本文档同步。

---

## 7. 工程约定与红线

**必须遵守**

- 迁移只增不改；任何破坏性 SQL 先备份。
- 新端点必须声明鉴权依赖；管理端点用 `admin_user` + 权限键。
- 用户可见的错误用中文、说明"发生了什么 + 能怎么做"，不要暴露堆栈。
- 前端资源版本号同步递增。
- 测试不得依赖真实网络、真实模型、真实外部数据库；外部调用要可 mock（现有测试用 monkeypatch + 临时 SQLite）。
- 长耗时任务（OCR、迁移、备份、下载）必须 `asyncio.to_thread` 或独立进程，绝不阻塞事件循环。

**禁止**

- 在 router 里写跨表事务型业务（现状有，属于待偿技术债，新代码不要再添）。
- 把明文密钥写进 `config.json`（供应商 Key/连接密码走 `secrets_store`，AES-GCM）。
- 直接改 `data/workbench.db`（用控制台或 SQL 控制台）。
- 用 `PRAGMA` 关掉外键来"修复"外键异常。

---

## 8. 已知技术债与风险（带证据）

| 编号 | 问题 | 证据 | 影响 | 建议 |
|---|---|---|---|---|
| T1 | 控制台单文件巨石 | 原 `console.js` 9031 行 / 403 个顶层函数，`index.html` 2780 行 | 改一个按钮要通读大文件；合并冲突高发 | **已解决（0.8.3.0+）**：按页签拆成 13 个文件（core / models / session / tabs / boot + `panels/*.js` 8 个），最大 `panels/data.js` 1692 行；只切行区间不改代码，31 个页签逐一打开无报错（见 4.2） |
| T2 | 用户端同样巨石 | 原 `app.js` 5190 行，`index.html` 766 行 | 同上 | **已解决（0.8.3.0+）**：拆成 12 个域文件，最大 `workbench.js` 1197 行；IIFE 包裹去掉后共享全局词法环境，`bindEvents()` / `boot()` 留在最后一个文件（见 4.1） |
| T3 | 单写者数据层 | 共享连接 + `asyncio.Lock`，SQLite WAL | 无法多实例；长事务会阻塞所有请求 | 抽 repository，迁移 PG 后去掉全局锁 |
| T4 | 业务规则下沉到路由 | `chat.py` 770 行内直接拼 SQL、判配额 | 换库/换表结构要改 HTTP 层 | 引入 `application/` 用例层 |
| T5 | 权限语义分散 | `role` + `admin_roles.permissions` + `allowed_models` + 4 个 kb/library 开关 | 新增权限容易漏配，行为难预测 | 收敛成单一 `Permission` 枚举 + 一张 `user_permissions` |
| T6 | 错误契约不统一 | 部分返回 `{code}` 事件，部分抛 `HTTPException(detail=str)` | 前端只能靠文案判断 | **已解决（0.8.3.0 补 `code`；0.10.30.0–0.10.35.0 把聊天/附件/知识库/资料库/记忆/认证/用户管理/系统/模型/管理面/协作/工作台/提示词/穿透/附件/更新/迁移/前台/算力池/引擎/密钥/插件/向导/语言/Logo 细化到业务码、前端按 `code` 分支）**：`backend/errors.py` + 全局处理器（见 4.4 / 附录 F）；其余路由仍可继续细化 |
| T7 | 无 API 版本化 | 454 个操作平铺在 373 条路径 | 破坏性变更无法灰度、第三方接入会断 | 新能力走 `/api/v2`，旧端点加兼容层 |
| T8 | 本地模型串行 | `services/llama.py` 单进程托管 | 100 人并发时队列化严重 | 短期靠准入限流；中期接算力池/外部 vLLM |
| T9 | 前端零自动化测试 | `tests/` 全为后端用例 | 回归靠人工截图 | **已解决（0.8.3.0+）**：三层兜底——`tests/test_pages_smoke.py` 断言每个入口页引用的 js/css 可达；CI `frontend` job 做 `node --check` 与「每个脚本仍被某页引用」；`tests/test_e2e_smoke.py` 用 Playwright 真点 5 条路径（登录 / 发消息收流式回复 / 设置抽屉切分区 / 控制台登录并改品牌 / 分享页只读），任一条 console 报错即失败，CI `e2e` job 跑 |
| T10 | 版本号三处不一 | `main.py` 0.8.1、`/api/health` 0.8.1、资源 `0.8.2.2` | 无法判断线上跑的是哪版 | **已解决（0.8.3.0）**：`backend/version.py` 单源，资源版本由 `render_page()` 注入（见 4.3） |
| T11 | 重活混在线程池 | OCR/docgen/迁移用默认 executor（32 线程） | 并发上传时挤占事件循环调度 | 独立 `ThreadPoolExecutor(max_workers=4)` 或任务队列 |
| T12 | 三套备份逻辑 | `backup.py`、`database_admin`、`system` 分享 | 语义重叠，恢复路径易混 | 统一 `SnapshotService`，明确三种语义 |
| T13 | 可观测双轨 | `logbus`（requests/spans）与 `audit_logs` 各写一套 | trace_id 无法串起"谁点的、花了多少" | 审计里记录 `request_id`，概览页按 trace 聚合 |
| T14 | 测试共享全局状态 | `conftest` 单库 + 模块级缓存单例 | 偶发顺序依赖失败 | 每模块独立 tmp 库；单例提供 `reset_for_tests()`（`admission` 已有） |
| T15 | ~~容器开关未接线~~（原诊断有误） | `docker.yml` 传 `WORKBENCH_SERVE_FRONTEND=1`；实测 `config.load_config()` 对 DEFAULTS 全部键做 `WORKBENCH_<KEY>` 覆盖，bool 键按 `1/true/yes/on` 解析 | 容器首页其实正常：`WORKBENCH_SERVE_FRONTEND=1` 时 `GET /` 返回 200 且是注入后的 `index.html`（0.8.3.0 实测）；真正的缺口是 `docker.yml` 冒烟用 `curl -f` 且不跟随 307，断言偏弱 | 冒烟改为断言 `GET /` 为 200 且正文含 `<title>`，避免「重定向也算过」 |
| T16 | `/console` 不带尾斜杠时资源 404 | `backend/console/index.html` 原写 `<link href="console.css?v=…">` / `<script src="console.js?v=…">`（相对路径），而 0.8.3.0 起 `GET /console` 也直出 200 | 浏览器把相对路径解析成 `/console.css`、`/console.js` → 404，控制台**无样式且脚本不执行**，看起来像白屏；只有带尾斜杠访问才正常 | **已解决（0.8.3.0+）**：两处改为 `/console/console.css` / `/console/console.js`；`tests/test_pages_smoke.py` 逐个请求页面声明的资源，同类问题在 CI 直接失败 |

风险（非代码）：`GTX 650 1GB`、`gpu_usable=false`，本机只能跑小模型 CPU 推理；千兆内网做张量并行不现实；所以"多机"只应做成"多副本 + 调度"，不做"单模型跨机切分"。

---

## 9. 目标架构（TO-BE）

### 9.1 分层

```
app/
├── main.py                # 组装：中间件、路由注册、lifespan
├── api/                   # HTTP 层
│   ├── deps.py            # current_user / require_permission / trace
│   ├── v1/                # 现有端点原样迁入，路径不变
│   └── schemas/           # pydantic 出入参（现在几乎没有，这是缺口）
├── application/           # 用例层：一个函数 = 一次完整业务动作
│   ├── chat_run.py        # 组装上下文、调模型、落库、发事件
│   ├── model_switch.py
│   ├── kb_index.py
│   ├── snapshot.py        # 备份/迁移统一
│   └── user_admin.py
├── domain/                # 纯规则：配额、权限、路由策略、保留期计算
├── infra/
│   ├── db/                # repository 接口 + sqlite/pg 两个实现
│   ├── llm/               # adapter：llama.cpp / ollama / vllm / openai
│   ├── fs/                # 上传、生成文件、快照
│   └── crypto.py
└── jobs/                  # 后台：logbus、scheduler、retention、parse
```

三条横向原则：

1. **配置单源**：`Settings`（pydantic-settings）从环境变量 + `config.json` 读取，schema 即文档；不再有"默认值散落在 70 个键里没人知道"。
2. **错误单源**：`AppError(code, message, http_status)`，路由层统一转 JSON；流式场景复用同一 `code`。
3. **trace 贯穿**：入口生成 `trace_id`，写进日志、`requests`、`audit_logs`，任何一条用户投诉都能反查到一次完整调用。

### 9.2 多实例化的前置条件（只有真要扩容才做）

| 组件 | 现状 | 需要变成 |
|---|---|---|
| 数据库 | SQLite 文件 | PostgreSQL（唯一硬门槛） |
| 准入限流 | 进程内信号量 | PG advisory lock 或 Redis 计数 |
| 会话 | DB 表（已可共享） | 迁移后天然可用 |
| 文件 | 本地 `data/` | 共享卷或对象存储 |
| 静态资源 | 后端挂载 | 反向代理 / Nginx |
| 日志 | 文件 + 轮转 | stdout 结构化 + 采集 |

判断标准：**只有当"必须横向加机器"时再动**。100 人以内、单机 4 路并发 + 30 rpm 限流是够的，瓶颈在模型不在应用。

### 9.3 前端目标

- 用户端：Vite + ES Module，按域拆分（chat / settings / workbench / collab / share），共享 `api.js` 与 `sse.js`；
- 控制台：按 tab 拆文件，`registry.js` 声明 `{key, title, group, permission, render, mount}`，导航与权限自动生成；
- 保留现有视觉，只换工程结构，避免"重构即改版"的返工。

---

### 9.4 "多进程 / 多机部署"到底指什么

这三个词经常被混着用，但技术含义完全不同，选错方向会白花钱：

| 叫法 | 实际含义 | 瓶颈 | 工作台现状 | 结论 |
|---|---|---|---|---|
| 多进程 | 同一台机器起多个应用进程（`uvicorn --workers 4`） | SQLite 单写者，多进程写同一文件会 `database is locked` | 不支持，`run.py` 固定单 worker | 想做必须先把库换成 PG |
| 多机（多副本） | 两台以上机器各跑一套应用 + 各自/共用一份库 | 数据库与文件共享；模型各自加载 | 有算力池（调度多节点），但不是应用副本 | **100 人并发的正解**：多副本 + 算力池调度 |
| 多机（单模型） | 一个模型被切到多台机器上联合推理（张量并行 / 流水线并行 / RPC 后端） | **互联带宽**：NVLink、InfiniBand、25GbE 起步 | 完全不支持 | 千兆内网下通常比单机更慢，只适合"装得下更大的模型" |

判断口诀：

- 目标是**更多人同时用** → 加应用副本、加推理节点，别切模型；
- 目标是**跑更大的模型**（显存装不下）→ 才考虑跨机切分，且必须先解决网络；
- 目标是**更快的单次回答** → 换更强的单卡，比跨机划算。

如果确实要在这套代码上支持"单模型跨机"，改动点是明确的三处：
1. `services/llama.py` 的 `server.start()` 增加 `--rpc <ip:port>` 参数列表；
2. `config.platform_endpoints` 之外新增 `llama_rpc_nodes`，控制台「部署」页加远程后端管理；
3. `models` 表增加 `backend` 字段（local / rpc），路由决策里区分。

这三处不动，任何"多机跑一个模型"的说法都不成立。

## 10. 重构迁移路线（分阶段、可回滚）

原则：**每一阶段都要能独立上线、独立回滚，且不改变用户可见行为**（除非该阶段目标就是改行为）。

### 阶段 0：冻结基线（0.5 天）
- 打 tag 并发布 Release：**已完成**，`v0.8.3.0` 已推送、Release 已发布（含 Docker 多架构镜像 `:v0.8.3.0` / `:latest`），记录 195 测试基线、CI 与 Docker 两个工作流绿。
- 把本文档提交进仓库（`docs/`），README 增加入口链接：**已完成**（README「## 文档」）。
- 验收：任何人 clone 后能按 6.1 跑出 981 passed / 2 skipped。

### 阶段 1：低风险治理（2–3 天）—— ✅ 已完成（0.8.3.0）
- T10 版本单源：新增 `backend/version.py`，`main.py` / `health` / `meta` / 备份清单 / 导库元数据全部改读常量。
- T6 错误码表：新增 `backend/errors.py` + 三个全局异常处理器；`/api/meta` 与错误体都带 `code`；控制台 `api()` 与用户端 `errorText()` 同步支持结构化错误。
- 资源版本注入：HTML 写 `?v=__ASSET_VERSION__`，`render_page()` 返回时替换；`/api/meta` 增加 `asset_version`。
- 顺手修：`/api/system/migration` 与 `/api/system/share` 的 `api_route` 导致 OpenAPI `operationId` 重复（客户端生成会互相覆盖），已拆成 `@router.get` + `@router.post`。
- 验收：`pytest -q` 954 passed / 2 skipped；控制台与用户端实测资源为 `?v=0.13.0.4`、无 JS 报错；CI + Docker 绿。
- 仍未做：T14 测试隔离（`conftest` 单库仍是共享状态），留到阶段 2 一起处理。
- 回滚：`git revert` 单个 commit。

### 阶段 2：前端拆分（5–7 天，可与阶段 3 并行）
- T1 控制台按 tab 拆文件，先拆 4 个纯展示页（概览、审计、公告、工单），验证 registry 机制；
- T2 用户端拆分：**已完成**，12 个域文件、最大 1197 行；
- 验收：**已完成（0.8.3.0+）**：拆成 13 个文件、最大 1692 行；31 个页签逐一打开、说明与刷新按钮实测无 JS 报错；控制台路径已进 `tests/test_e2e_smoke.py`（登录 + 改品牌）。
- 回滚：保留旧文件一个版本周期，用特性开关切回。

### 阶段 3：后端分层（7–10 天）
- 建 `application/` 与 `infra/db/repository`，**先搬 `chat.py` 的读写**（风险最高、收益最大），再搬 `kb`、`workbench`；
- 路由瘦身到"解析 → 调用例 → 返回"，SQL 只出现在 repository；
- 验收：端点路径与响应结构零变化（用 `/api/docs` 快照 diff）；195 测试 + 新增 repository 单测全绿；`chat.py` < 300 行。
- 回滚：新旧实现并存，配置 `use_legacy_chat=1` 切回。

### 阶段 4：可扩展（按需）
- 数据库适配层接 PG（`infra/db/pg.py`），控制台"数据库中心"已有迁移工具可复用；
- 准入/限流外置；文件存储抽象；静态资源交反向代理；
- 验收：双实例指向同一 PG，同时发消息不报 `database is locked`；`requests` 表在两个实例都写成功。
- 回滚：配置指回 SQLite（保留最近一次快照）。

### 阶段 5：能力扩展（可选，与架构解耦）
- 模型层：接 vLLM/Ollama 做并发（已支持探测），或给 llama.cpp 加 RPC 远程后端（`--rpc ip:port`）；
- 前端：多模态消息、富文本编辑器；
- 运维：容器化单机部署（镜像已能构建）。

**不要做的事**：一次把所有 router 重写；在没有 PG 的情况下加 `--workers`；在没有自动化测试的情况下大改前端。

---

## 11. 换人 / 换 AI 接力的上手说明

### 11.1 读代码顺序（约 1 小时建立心智模型）

1. `README.md`（功能全貌 + 用户视角）
2. 本文档第 2、3 章（架构与域）
3. `backend/main.py`（装配顺序：从 `app = FastAPI(...)` 往下看 lifespan、include_router、mount）
4. `backend/db.py`（`SCHEMA` 开头 + `apply_migrations` 尾部，知道表怎么来的）
5. `backend/routers/chat.py`（最复杂链路；只看 `event_stream` 与 `_build_context`）
6. `backend/services/routing.py` + `llama.py`（模型怎么被选中和执行）
7. `frontend/core.js`（状态对象 `S` 与 API 封装）+ `backend/console/index.html` 的 tab 列表

### 11.2 高频任务速查

| 我想… | 去哪 |
|---|---|
| 加一个配置项 | `config.py` DEFAULTS + 控制台对应页 + `docs` 附录 D |
| 加一个模型分类 | `services/models` 数据（52 条内置清单） + `frontend/models.js` 分类渲染 |
| 让某模型对某用户可见 | `users.allowed_models`，控制台「用户」页 |
| 调并发上限 | `config.chat_max_active` / `chat_rpm`，或环境变量 |
| 查某次调用为什么慢 | `requests` 表的 `queue_ms / ttft_ms / total_ms` + `spans` |
| 查谁改了什么配置 | `audit_logs`，`action` 前缀即模块 |
| 数据库报外键异常 | 控制台「数据库」页 → 健康检查 → 一键清理（自动快照） |
| 换数据库 | 控制台「数据库」页 → 连接管理 → 一键迁移（先快照） |

### 11.3 坑清单（都是真实踩过的）

1. **静态资源版本号**不改 → 页面还是旧的，误判"没生效"。
2. **`WORKBENCH_DATA` 残留** → 测试假失败、临时实例写到线上库。
3. **流式接口的 HTTP 200** → 错误在 SSE 里，别只看状态码。
4. **SQLite 的 `database is locked`** → 说明有多进程/多实例，不是加锁参数问题。
5. **`asyncio` 里调同步重活** → 整个服务卡死，必须 `to_thread`。
6. **改迁移函数** → 老库不会重跑，只有新库生效，导致环境不一致。
7. **控制台单入口 click 分发** → 新按钮必须挂 `data-*` 或在分发里加 `id` 分支。
8. **`platform_models` 8 秒缓存** → 改完平台地址立刻看不到结果，等 8 秒或重启。
9. **模型切换**被保护拦住 → 不是 bug，先看 `model_usage` 是否有活跃生成。
10. **gh 找不到 git** → 必须把 git 的 `cmd` 目录加进 PATH。
11. **推送超时** → 需要 `HTTP_PROXY/HTTPS_PROXY=127.0.0.1:7890`。
12. **CI 与本地 Python 版本不同**（3.10/3.12 都跑）→ 本地 3.12 通过不代表 CI 通过。

### 11.4 交接时至少要交代的三件事

1. 现网入口与凭据在哪（`data/config.json`，管理员账号在 `users` 表）；
2. 回滚方式（代码 revert + `data/backups` 快照）；
3. 当前未完成的重构阶段（阶段 0–4 做到哪一步，开关名是什么）。

---

## 12. 附录

### 附录 A：路由清单（29 个文件 / 34 个 APIRouter 对象，373 条路径 / 441 个操作）

> 路径与操作数是用真 app（`from backend.main import app`）遍历 `app.routes` 实测的：`373` 条唯一路径、`454` 个操作、`2` 个 Mount。下表「端点数」是各文件里 `@xxx_router.<method>` 装饰器的个数，相加为 441；比真 app 少的那些是同一路径多方法合并、以及 `/v1` 兼容层另算。

| 文件 | 行数 | 端点数 | 前缀 | 职责 |
|---|---|---|---|---|
| admin.py | 1756 | 58 | /api/admin | 管理面：概览、调用记录、供应商、路由、诊断、安装与启停 |
| apikeys.py | 103 | 4 | /api | 用户 API Key 增删查与访问地址 |
| auth.py | 535 | 18 | /api/auth | 初始化、注册、登录、退出、会话、改密、数据导出 |
| auth_admin.py | 100 | 4 | /api/admin/auth-providers | 登录方式（身份提供方）配置 |
| branding.py | 24 | 1 | /api/branding | 公开品牌资源（登录页 Logo） |
| chat.py | 252 | 17 | /api | 会话/消息、SSE 流式生成、语音朗读 |
| cluster.py | 202 | 10 | /api/admin/cluster | 多机算力池节点/池/成员 |
| collab.py | 706 | 45 | /api/admin、/api | 智能体、小组、公告、服务台、对话分享 |
| database.py | 437 | 29 | /api/admin/database | 表浏览、SQL、外部连接、迁移、健康、修复 |
| engines.py | 47 | 3 | /api/engines | 独立引擎状态与安装 |
| files.py | 140 | 7 | /api/chat/files、/api/files | 聊天附件上传预览、生成文件列表/下载 |
| front.py | 111 | 6 | /api/front、/api/admin | 前台功能开关与图标库 |
| i18n.py | 43 | 2 | /api/i18n | 界面语言目录与切换 |
| kb.py | 639 | 31 | /api/kb、/api/my/kb | 知识库文档 CRUD 与检索（公共库 + 个人库） |
| library.py | 355 | 18 | /api/library、/api/my/library | 资料库（总库管理员维护，个人库用户维护） |
| media.py | 319 | 19 | /api/media | 统一媒体接口：视频任务、语音、素材库、媒体文件 |
| memory.py | 83 | 5 | /api/admin/memory | 管理端长期记忆 |
| models.py | 1098 | 15 | /api/models | 模型清单、下载、上传、加载、删除 |
| my_memory.py | 92 | 6 | /api/my/memory | 用户自助记忆 |
| onboarding.py | 60 | 5 | /api/onboarding | 首次部署向导 |
| openai_api.py | 954 | 4 | 无 | OpenAI 兼容 `/v1/models`、`/v1/chat/completions` |
| ops.py | 218 | 16 | /api | 内网穿透 |
| plugins.py | 58 | 4 | /api/admin/plugins | 插件清单、开关、重扫、钩子占用 |
| prompts.py | 331 | 8 | /api/admin/prompts | 提示词模板、版本与拼装预览 |
| system.py | 1091 | 58 | /api/system | 概览、设置、日志、审计、备份/迁移、网络、快捷方式、保留期 |
| update.py | 90 | 7 | /api/system/update | 控制台自动更新 |
| upload_admin.py | 159 | 6 | /api/admin/uploads | 附件解析记录与重解析 |
| users.py | 547 | 16 | /api/users | 用户、用户组、管理员角色、Token 配额 |
| workbench.py | 532 | 19 | /api/workbench | 模板、定时任务、运行记录、分享、概览 |

### 附录 B：核心 service（80 个，按体积）

> 「一句话职责」取自各模块自己的 docstring 首句，不是二手描述；改模块职责时顺手改 docstring，这张表就自动是对的。

| 文件 | 行数 | 一句话职责 |
|---|---|---|
| platform_deploy.py | 2107 | 本地平台单平台一键部署：检测、跳过已安装、安装并启动。 |
| database_admin.py | 1792 | 数据库中心：当前 SQLite 管理、外部数据库连接、数据浏览与外部迁移。 |
| docgen.py | 1102 | 把模型输出的 Markdown 排成可下载的 Word / Excel / PPT / PDF / 文本文件。 |
| video_gen.py | 946 | 视频生成统一入口：一个接口，五种接入方式。 |
| scheduler.py | 890 | 定时任务：计划计算、到点执行、运行记录。 |
| kb.py | 783 | 知识库：文本切块 + SQLite FTS5 检索（无 fts5 时退回 LIKE）。 |
| agent.py | 694 | 本地只读工具 Agent 运行时。 |
| websearch.py | 676 | 联网检索：按意图改写检索词，多搜索源取结果，再抓网页正文。 |
| updater.py | 653 | 控制台一键更新：检查 GitHub Release / Tag、下载源码包、备份并交给独立进程替换代码。 |
| backup.py | 652 | 一键备份 / 恢复：数据库快照 + 密钥 + 配置文件。 |
| custom_tools.py | 648 | 自定义 HTTP 工具：后台登记 → 通用助手按 Function Calling 直接调。 |
| image_gen.py | 638 | 生图接口归一：不管后端是 OpenAI Images 兼容、ComfyUI、SD WebUI 还是自定义工具， |
| installer.py | 624 | 本机部署检测、llama.cpp 安装与 GitHub 多线路回退（Windows / Linux）。 |
| tunnel_options.py | 593 | 内网穿透方案目录：优缺点、安装状态与接入测速。 |
| shortcuts.py | 588 | 桌面入口：一个像软件一样的图标，双击进后台，右键可选前台。 |
| smart_routing.py | 581 | 轻量智能路由：规则 + 模型标签 + 失败备用。 |
| attachments.py | 547 | 聊天附件：安全落盘、正文提取、上下文拼接，以及视觉模型的图片输入。 |
| llama.py | 535 | llama.cpp 服务进程管理与模型下载。 |
| prompts.py | 479 | 提示词注册表：把平台提示词统一成可版本化、可热更新的资产。 |
| cluster.py | 442 | 多机算力池：节点注册、统一模型池和加权调度。 |
| video_tools.py | 412 | 本地媒体工具链：FFmpeg 探测、探测元数据、抽封面、转码、多段拼接、一键安装。 |
| frp_client.py | 397 | frp 客户端托管：把 VPS 地址、端口、Token 存进 data/frp.json。 |
| deploy_advice.py | 395 | 按本机硬件给出部署平台与模型推荐。 |
| media.py | 389 | 统一媒体结果层：图片 / 视频 / 音频 / 文件走同一套结构。 |
| engines.py | 386 | 独立推理引擎检测。 |
| gpu_memory.py | 361 | 显存账本与模型装载估算。 |
| autostart.py | 357 | 开机自启：一键把当前这份程序注册成登录/开机自动启动。 |
| mcp_client.py | 344 | MCP 客户端：把外部 MCP 服务器上的工具接进通用助手。 |
| inference_devices.py | 336 | 设备身份与显存探测。 |
| platforms.py | 336 | 本地部署平台：llama.cpp 由工作台管理，其余平台按地址探测是否已启动。 |
| auth_config.py | 335 | 登录方式的管理员配置：字段定义、教程、供应商预设与保存。 |
| hardware.py | 326 | 硬件探测与模型可用性建议。 |
| onboarding.py | 325 | 首次登录部署向导：硬件体检 + 平台 / 模型推荐 + 一键部署安装。 |
| front_features.py | 309 | 前台功能注册表：管理员控制用户端显示哪些入口，并配置每个入口的图标。 |
| tunnel.py | 296 | 内网穿透：cloudflared 临时通道 / 令牌固定域名。 |
| update_runner.py | 295 | 独立更新执行器：停止旧服务 → 替换代码 → 启动新版本。 |
| agent_semi.py | 274 | 半自主检索编排：固定顺序、逐级降级、每步留痕。 |
| auth_delivery.py | 272 | 短信 / 邮件验证码发送。 |
| plugins.py | 269 | 插件化扩展骨架（P3-4）。 |
| memory.py | 249 | 长期记忆：按用户保存稳定事实和偏好，开关关闭时完全不影响短对话。 |
| task_agent.py | 246 | 任务 Agent：把「定时跑一轮对话」升级成 计划 → 执行 → 自检 → 重试 的闭环。 |
| preview.py | 234 | 生成文件的站内预览：把 docx / pptx / xlsx / pdf / 文本转成只读 HTML。 |
| auth_providers.py | 225 | 登录方式注册表与配置。 |
| routing.py | 220 | 路由决策：本地优先 / 云端优先 / 手动指定，带 fallback 链。 |
| vector_store.py | 218 | 外部向量库适配层（P3 骨架，不改变现有检索行为）。 |
| platform_store.py | 216 | 平台安装产物的统一落脚点。 |
| netinfo.py | 201 | 判断访问者在本机、内网还是外网，并给出对应的 API 地址。 |
| retention.py | 200 | 生成文档保留策略：计算到期时间、定时清理物理文件、为前端补充剩余时间。 |
| assist.py | 198 | 云端补强：本地为主，云端只补最难的请求与本地失败。 |
| moderation.py | 198 | 内容安全：敏感词检测、替换、拦截与命中记录。 |
| collab.py | 193 | 协作套件：智能体、小队、公告、服务台和对话分享。 |
| apikeys.py | 191 | 用户自建 API Key：只保存哈希，明文仅在生成时返回一次。 |
| gen_jobs.py | 191 | 生成任务状态机：pending → running → succeeded / failed。 |
| tunnel_install.py | 188 | 穿透客户端的下载与安装：把组件拉进工作台，不再让用户自己找安装包。 |
| presets.py | 186 | 预设助手：把「用途 + 系统提示」包成一项可选的能力。 |
| code_sandbox.py | 185 | 可选代码执行沙箱（3.2.5）。 |
| model_fit.py | 178 | 模型适配：避免用 0.5B 这类玩具模型去接写报告、做 PPT 的真实任务。 |
| kb_embed.py | 177 | 知识库向量重排：用已启动平台上的 embedding 模型给关键词候选重新排序。 |
| platform_models.py | 171 | 可达本地平台模型：把已启动的 OpenAI 兼容服务暴露到前端模型下拉。 |
| hf_models.py | 167 | Hugging Face / ModelScope 整仓库模型下载。 |
| storage.py | 164 | 模型与部署平台的存储位置。 |
| skills.py | 161 | 对话技能：服务端注入提示词，前端只展示名称和说明。 |
| tts.py | 157 | 语音合成（Edge TTS），生成 mp3 供前端播放。 |
| mcp_store.py | 154 | MCP 服务器的登记与校验：控制台增删改查用，协议交互在 mcp_client。 |
| branding.py | 151 | 用户端品牌外观：Logo、登录文案、页脚与备案信息。 |
| kb_ingest.py | 145 | 知识库导入：把网页正文和 ZIP 压缩包里的文本文件取出来。 |
| engine_install.py | 124 | 独立引擎一键安装（pip）。 |
| access.py | 119 | 按用户限制可调用的模型。 |
| otp.py | 111 | 手机号 / 邮箱验证码：发送、限流与校验。 |
| library.py | 107 | 资料库：可反复选用的文档集合，与知识库分开存储但共用文档表。 |
| admission.py | 105 | 聊天生成准入控制：全局并发上限 + 单账号每分钟限流。 |
| auth_oauth.py | 99 | QQ / 微信 OAuth 的真实换取逻辑。 |
| parse_jobs.py | 99 | 后台附件重新解析任务：串行执行，控制台轮询进度。 |
| i18n.py | 95 | 国际化骨架：消息目录、locale 解析与回退。 |
| model_usage.py | 84 | 记录“本机 llama.cpp 正在生成”的会话，避免切换模型时把别人的回答掐断。 |
| auth_identity.py | 70 | 认证身份：一个账号可绑定多种登录方式。 |
| secrets_store.py | 70 | 供应商 API Key 的静态加密。 |
| upstream.py | 49 | 上游请求头：只有真的配了 Key 才发 Authorization。 |
| quota.py | 45 | 每用户 Token 配额：按本地自然日 / 自然月统计 requests 表。 |
| executor.py | 38 | 专用阻塞线程池（P2-E4）。 |

### 附录 C：数据表分组（54 张业务表）

> `sqlite_master` 里实际是 61 项：除下列 54 张业务表，还有 FTS5 的 `kb_fts` 与 5 张影子表（`_config/_content/_data/_docsize/_idx`），以及 SQLite 自增序列表 `sqlite_sequence`。数表时先排除这三类，否则会数成 61。下面是按实测名逐张归组的结果，各组数字相加正好 54 张。

- **身份权限（9）**：users、sessions、auth_identities、api_keys、admin_roles、user_groups、settings、front_features、front_icons
- **对话内容（9）**：conversations、messages、message_feedback、generated_files、uploads、conversation_shares、cache_entries、memories、kb_docs
- **模型路由（9）**：models、model_presets、providers、routes、requests、spans、downloads、experiments、sensitive_words
- **媒体（1）**：media_assets
- **工具与 MCP（2）**：custom_tools、mcp_servers
- **协作组织（8）**：agents、squads、squad_agents、squad_members、squad_conversations、announcements、tickets、ticket_messages
- **辅助与反馈（1）**：assist_logs
- **工作台（5）**：workbench_templates、workbench_active、workbench_shares、scheduled_tasks、task_runs
- **提示词（3）**：prompt_templates、prompt_versions、prompt_releases
- **运维审计（6）**：audit_logs、moderation_hits、schema_migrations、cluster_nodes、cluster_pools、cluster_members
- **技能（1）**：custom_skills

> 精确字段见 `data/workbench.db` 的 `PRAGMA table_info`，或控制台「数据库」页的表浏览。`settings` 表只有 3 行——绝大多数配置在 `data/config.json`，这是「配置双轨」的来源（T3 相关）。

### 附录 D：配置分组（`config.py` DEFAULTS，121 键）

> 键名即 `config.json` 里的键，也是环境变量 `WORKBENCH_<大写键名>`；bool 键认 `1/true/yes/on`。分组只影响阅读，不影响读写。

| 组 | 键 |
|---|---|
| 服务（6） | host、port、log_level、serve_frontend、cors_origins、frontend_url |
| 路径（6） | models_dir、platforms_dir、llama_dir、llama_bin、hf_endpoint、hf_token |
| 模型与上游（8） | model、ctx、threads、gpu_layers、upstream_base、upstream_key、upstream_port、local_enabled |
| GPU 与部署（7） | gpu_policy、gpu_device、vram_reserve_gb、llama_build、deploy_platforms、platform_endpoints、github_proxy |
| 路由与更新（3） | smart_routing_enabled、model_fit_enabled、update_skipped_tag |
| 会话与账号（4） | session_hours、token_hours、allow_register、onboarding_done_users |
| 生成（3） | system_prompt、chat_max_active、chat_rpm |
| 知识库（8） | kb_enabled、kb_top_k、kb_chunk_size、kb_vector_rerank、kb_parent_context、kb_embedding_platform、kb_embedding_model、kb_vector_store |
| 资料库与记忆（6） | library_enabled、library_max_chars、library_max_docs、memory_enabled、memory_max_items、memory_context_chars |
| 插件与界面（3） | plugins_enabled、plugins_enabled_ids、app_locale |
| 媒体与语音（4） | image_gen、video_gen、media_tools、tts_voice |
| 安全审核（5） | moderation_enabled、moderation_input_action、moderation_output_action、moderation_replace、moderation_min_chars |
| 联网检索（3） | websearch_enabled、websearch_max_sources、websearch_max_pages |
| 通用助手（8） | agent_mode_enabled、agent_max_turns、agent_tool_kb、agent_tool_library、agent_tool_web、agent_tool_attachments、agent_custom_tools、agent_semi_enabled |
| 代码沙箱（4） | code_sandbox_enabled、code_sandbox_timeout、code_sandbox_memory_mb、code_sandbox_admin_only |
| 定时任务（5） | task_daily_limit、task_max_concurrent、task_auto_disable_failures、task_heavy_night_only、task_night_window |
| 辅助模型（8） | assist_enabled、assist_provider_id、assist_model、assist_auto_threshold、assist_daily_tokens、assist_allow_attachments、assist_open_to_all、assist_sensitive_words |
| 组织与品牌（7） | org_name、org_short_name、org_domain、org_industry、org_size、org_contact_name、org_contact_email |
| Logo 与登录页（7） | brand_logo、brand_tagline、brand_login_title、brand_login_lead、brand_login_foot、brand_auth_subtitle、brand_primary |
| 备案与页脚（5） | brand_icp、brand_icp_url、brand_police、brand_police_url、brand_copyright |
| 水印（2） | watermark_enabled、watermark_text |
| 穿透（4） | tunnel_target、tunnel_provider、tunnel_token、tunnel_domain |
| 桌面与保留（5） | desktop_shortcuts、shortcut_mode、shortcut_lan_ip、shortcut_custom_url、generated_file_retention_days |

### 附录 E：环境变量

| 变量 | 作用 |
|---|---|
| WORKBENCH_DATA | 数据目录（测试/临时实例必须隔离） |
| WORKBENCH_SECRET | 会话与令牌签名密钥（测试必设） |
| WORKBENCH_MODELS / WORKBENCH_PLATFORMS / WORKBENCH_LLAMA | 模型与平台目录 |
| WORKBENCH_SERVE_FRONTEND | 单进程模式开关（docker-compose / docker.yml 传入）。`load_config()` 对 DEFAULTS 里**每个**键都做 `WORKBENCH_<KEY>` 覆盖，bool 键认 `1/true/yes/on` |
| WORKBENCH_CHAT_MAX_ACTIVE / WORKBENCH_CHAT_RPM | 覆盖并发准入参数 |
| WORKBENCH_HF_ENDPOINT / HF_TOKEN | 模型下载源与令牌 |

> 通用规则：`WORKBENCH_<KEY>` 可覆盖 `config.py` DEFAULTS 里任意一个键（键名大写），非空才生效；优先级高于 `data/config.json`。

### 附录 F：错误码表

响应体统一为 `{detail, code, ...extra}`；`detail` 是人类可读中文，`code` 是稳定契约。

状态码默认码（`DEFAULT_CODE_BY_STATUS`）：

| 状态码 | code | 含义 |
| --- | --- | --- |
| 400 | `bad_request` | 参数不合法 |
| 401 | `unauthorized` | 未登录 / 令牌无效 |
| 403 | `forbidden` | 已登录但无权限 |
| 404 | `not_found` | 资源不存在 |
| 405 | `method_not_allowed` | 方法不对 |
| 409 | `conflict` | 状态冲突（如模型被占用） |
| 413 | `payload_too_large` | 上传过大 |
| 422 | `validation_error` | 请求体校验失败（`detail` 为数组） |
| 429 | `rate_limited` | 限流 / 配额（看 `retry_after`） |
| 500 | `internal_error` | 未处理异常 |
| 501 | `not_implemented` | 功能预留未启用 |
| 502 | `upstream_error` | 上游模型/引擎失败 |
| 503 | `service_unavailable` | 依赖不可用 |

业务码（`backend/errors.py` 顶部常量）：

| code | 状态码 | 触发点 | 前端建议处理 |
| --- | --- | --- | --- |
| `invalid_credentials` | 401 | 用户名或密码错误 | 提示重试，不清空账号 |
| `account_disabled` | 403 | 账号被管理员禁用 | 提示联系管理员 |
| `account_locked` | 429 | 连续失败被锁 | 按 `retry_after` 倒计时 |
| `register_closed` | 403 | 未开放自助注册 | 隐藏注册入口 |
| `rate_limited` | 429 | 登录/注册/发送过频 | 按 `retry_after` 倒计时 |
| `quota_exceeded` | 429 | 用量配额用完 | 展示套餐与重置时间 |
| `model_busy` | 409 | 本地模型正被其他会话占用 | 弹"等待/强制"选择 |
| `model_not_allowed` | 403 | 模型未对该用户开放 | 下拉里不显示该模型 |
| `invalid_api_key` | 401 | `/v1/*` Key 无效 | 提示检查 Key |
| `not_local` | 403 | 远程访问"打开文件夹" | 隐藏该按钮 |
| `confirm_required` | 409 | 破坏性操作需二次确认 | 弹确认条 |

0.10.30.0 起聊天、附件、知识库的错误细化到能直接分支的码（状态码与文案不变）：

| code | 状态码 | 触发点 |
| --- | --- | --- |
| `file_too_large` | 400/413 | 上传/压缩包超过大小上限 |
| `file_type_unsupported` | 400 | 后缀不在白名单 |
| `file_empty` | 400 | 空文件 |
| `file_invalid` | 400 | 附件解析器判定内容不合要求 |
| `file_process_failed` | 400 | 附件保存/解析抛未知异常 |
| `file_not_found` | 404 | 附件或生成文件记录不存在 |
| `file_cleaned` | 404 | 记录在但磁盘文件已被清理 |
| `file_expired` | 410 | 生成文件到期或自动清理 |
| `image_not_found` | 404 | 工具生成图片名不合法或文件不在 |
| `conversation_not_found` | 404 | 会话不存在或不属于当前用户 |
| `message_not_found` | 404 | 消息不存在 |
| `message_role_invalid` | 400 | 编辑重发只能从用户消息开始 |
| `feedback_target_invalid` | 400 | 只能对助手回答反馈 |
| `tts_failed` | 400 | 语音合成失败（`detail` 带原因） |
| `audio_not_found` | 404 | 朗读音频文件不在 |
| `kb_doc_not_found` | 404 | 知识库文档不存在 |
| `kb_quota_exceeded` | 400 | 个人知识库篇数到上限 |
| `kb_extract_failed` | 400 | 编码识别或正文提取失败 |
| `kb_import_failed` | 400 | URL 抓取 / ZIP 解析失败 |
| `kb_content_required` | 400 | 正文为空或切块预览没内容 |
| `kb_title_required` | 400 | 改名时标题为空 |
| `kb_backup_invalid` | 400 | 备份格式 / 编码 / 结构不合法 |
| `kb_segment_not_found` | 404 | 引用段落不存在 |
| `embedding_unavailable` | 400 | 所选向量模型当前不可用 |

0.10.31.0 继续补资料库与长期记忆：

| code | 状态码 | 触发点 |
| --- | --- | --- |
| `library_doc_not_found` | 404 | 资料不存在 / 不属于当前账号 / 总库未对用户开启 |
| `library_quota_exceeded` | 400 | 个人资料库篇数到上限 |
| `library_content_required` | 400 | 资料标题或正文为空 |
| `library_backup_invalid` | 400 | 资料库备份后缀 / 编码 / 结构不合法 |
| `memory_not_found` | 404 | 记忆条目不存在（含后台删、个人删） |
| `memory_content_required` | 400 | 记忆内容太短或为空 |
| `user_not_found` | 404 | 指定的账号不存在 |

0.10.32.0 把认证、登录方式配置与用户管理补齐：

| code | 状态码 | 触发点 |
| --- | --- | --- |
| `system_not_initialized` | 409 | 还没建管理员就尝试登录 / 取登录方式 |
| `already_initialized` | 400 | 已有管理员时再次初始化 |
| `auth_provider_unsupported` | 404 | 第三方登录渠道不认识（用户侧与后台保存都算） |
| `auth_provider_not_enabled` | 501 | 渠道预留但未启用（登录 / 注册 / 绑定） |
| `auth_provider_not_ready` | 501 | 渠道启用但配置不完整 |
| `auth_provider_config_incomplete` | 400 | 保存 / 测试时必填项缺失或密钥解不开 |
| `otp_channel_invalid` | 400 | 验证码渠道不是 phone / email |
| `otp_send_failed` | 400 | 短信 / 邮件发送失败 |
| `otp_code_invalid` | 400 | 验证码错误或过期 |
| `otp_target_not_bound` | 404 | 该手机号 / 邮箱还没绑账号 |
| `otp_test_target_required` | 400 | 后台测试前没填手机号 / 邮箱 |
| `otp_test_failed` | 400 | 后台测试发送失败 |
| `identity_already_bound` | 409 | 该第三方账号 / 手机 / 邮箱已被绑定 |
| `username_taken` | 400 | 用户名被占用（注册与后台建用户共用） |
| `password_unacceptable` | 400 | 密码不满足强度要求 |
| `password_incorrect` | 400 | 改密码时原密码不对 |
| `csrf_invalid` | 403 | 写操作缺 CSRF（Bearer 调用不受影响） |
| `user_group_not_found` | 404/400 | 用户组不存在 |
| `admin_role_not_found` | 404/400 | 管理员角色不存在 |
| `department_not_found` | 400 | 上级部门不存在 |
| `department_cycle` | 400 | 部门挂到自己或自己的下级 |
| `permission_invalid` | 400 | 权限项不认识 |
| `user_role_invalid` | 400 | 角色只能是 admin / user |
| `last_admin_required` | 400 | 不能删 / 降级最后一个管理员 |
| `admin_role_for_user_denied` | 400 | 普通用户不能绑管理员角色 |
| `self_operation_denied` | 400 | 不能禁用 / 删除自己 |
| `user_group_name_taken` | 400 | 用户组重名 |
| `admin_role_name_taken` | 400 | 管理员角色重名 |
| `admin_role_name_required` | 400 | 角色名称为空 |
| `admin_role_in_use` | 400 | 还有管理员绑着这个角色，不能删 |
| `permission_required` | 400 | 新建 / 修改角色时一项权限都没勾 |
| `default_role_invalid` | 400 | 批量导入的默认角色非法 |

0.10.33.0 补齐系统、备份、部署平台与模型管理：

| code | 状态码 | 触发点 |
| --- | --- | --- |
| `log_not_found` | 404 | 日志文件不认识 |
| `config_invalid` | 400 | 设置项 / 目录 / 保留天数 / 标签格式不合法 |
| `backup_package_failed` | 400 | 备份 / 迁移 / 分享包生成或打开失败 |
| `backup_not_found` | 404 | 备份或分享包不存在 |
| `backup_file_invalid` | 400 | 备份非 zip 或恢复内容不合法 |
| `backup_too_large` | 413 | 备份超过 1GB |
| `autostart_failed` | 400 | 开机自启开启 / 关闭失败 |
| `shortcut_failed` | 400 | 桌面图标创建 / 删除失败 |
| `platform_unknown` | 404 | 部署平台 key 不认识 |
| `websearch_param_invalid` | 400 | 检索来源数 / 页数 / 检索词不合法 |
| `websearch_disabled` | 400 | 联网检索总开关未打开 |
| `websearch_failed` | 400 | 联网检索执行失败 |
| `model_not_found` | 404 | 模型清单里没有这个模型 |
| `model_not_downloaded` | 400 | 模型尚未下载 |
| `model_download_incomplete` | 400 | 模型下载不完整 |
| `model_no_download_source` | 400 | 模型没有一键下载源 |
| `engine_not_ready` | 400 | 所需本地引擎未就绪 |
| `model_download_failed` | 400 | 模型下载失败 |
| `disk_insufficient` | 507 | 磁盘剩余空间不足 |
| `model_cancel_not_supported` | 400 | 整仓库下载暂不支持中途取消 |
| `local_deploy_disabled` | 400 | 本地部署已关闭 |
| `model_standalone_engine` | 400 | 模型需要独立引擎，不能在此切换 |
| `model_start_failed` | 400 | 模型启动 / 加载失败 |
| `model_type_unsupported` | 400 | 上传模型不是 .gguf |
| `model_file_too_large` | 413 | 模型文件超过大小上限 |
| `model_download_active` | 409 | 模型正在下载或拉取 |
| `model_copy_present` | 409 | 本地副本仍在 |
| `model_remove_failed` | 409 | 删除模型副本失败 |

0.10.34.0 补齐管理面与协作域（节选，完整清单见 `/api/v1/errors/codes`）：

| code | 状态码 | 触发点 |
| --- | --- | --- |
| `audit_record_not_found` | 404 | 调用记录不存在 |
| `trace_not_found` | 404 | trace 没有记录 |
| `provider_not_found` | 404 | 供应商不存在 |
| `provider_disabled` | 400 | 供应商已停用 |
| `skill_not_found` | 404 | 自定义技能不存在 |
| `sensitive_word_not_found` | 404 | 敏感词不存在 |
| `tool_not_found` | 404 | 工具不存在 |
| `mcp_server_not_found` | 404 | MCP 服务器不存在 |
| `agent_not_found` | 404 | 智能体不存在 |
| `squad_not_found` | 404 | 小队不存在或不在小组内 |
| `ticket_not_found` | 404 | 工单不存在 |
| `notice_not_found` | 404 | 公告不存在 |
| `share_not_found` | 404 | 分享不存在 |
| `share_not_accessible` | 404 | 分享不存在、已失效或无权访问 |
| `squad_forbidden` | 403 | 只有小队长可以操作 |
| `share_not_owned` | 403/404 | 只能操作自己的分享 |

0.10.35.0 收口剩余小路由（节选，完整清单见 `/api/v1/errors/codes`）：

| code | 状态码 | 触发点 |
| --- | --- | --- |
| `task_rule_invalid` | 400 | 自动化规则（重复/触发/事件/条件/投递渠道格式时机地址）不合法 |
| `task_time_invalid` | 400/409 | 定时任务时间不合法或已过 |
| `shortcut_invalid` | 400 | 快捷按钮缺名称/提示词或删除到空 |
| `workbench_not_found` | 404 | 工作台模板不存在 |
| `workbench_share_not_found` | 404 | 工作台分享不存在或已撤销 |
| `workbench_share_expired` | 404 | 工作台分享已过期 |
| `prompt_not_found` | 404 | 提示词不存在 |
| `prompt_version_not_found` | 404 | 提示词版本不存在 |
| `tunnel_unknown_provider` | 400 | 未知内网穿透方案 |
| `tunnel_start_failed` | 400 | 穿透启动或下载失败 |
| `attachment_not_found` | 404 | 附件不存在 |
| `update_no_release` | 404 | 没有可用的 Release |
| `db_migration_running` | 409 | 已有数据库迁移任务在运行 |
| `cluster_node_not_found` | 404 | 算力池节点不存在 |
| `engine_unknown` | 400 | 未知的独立引擎 |
| `apikey_not_found` | 404 | 密钥不存在或无权操作 |
| `plugin_not_found` | 404 | 插件不存在 |
| `language_unsupported` | 400 | 不支持的界面语言 |
| `logo_not_uploaded` | 404 | 尚未上传 Logo |

新增错误时优先 `raise APIError(status, message, code, extra={...})`；不确定就用普通 `HTTPException`，默认码仍然可用。

### 附录 G：本文档维护规则

- 端点数、表数、测试数变化时，改第 2 章与附录对应数字；
- 新增技术债或偿还技术债时，改第 8 章表格（保留编号，标注"已偿还"）；
- 每完成一个重构阶段，在第 10 章该阶段打勾并记录实际耗时与偏差原因。

### 附录 H：统一媒体生成层（0.11.0.0）

原来的生成能力只有图片（`backend/services/image_gen.py`），视频/音频/文件各自缺一段。0.11.0.0 把「产出」这一层统一，生成引擎仍然分开维护：

| 层 | 文件 | 职责 |
| --- | --- | --- |
| 契约 | `backend/services/media.py` | 统一条目 `{type,url,name,mime,size,duration,preview,asset_id,meta}`；落盘 `data/media`，对外 `/api/media/file/<hash>`；按类型设上限、清洗文件名、流式下载 |
| 状态机 | `backend/services/gen_jobs.py` | `pending → running → succeeded/failed/cancelled` + `progress`/`stage`；按类型限并发；结束任务保留 60 条；快照不带 `user_id`，归属校验走 `owner(job_id)` |
| 视频引擎 | `backend/services/video_gen.py` | `openai` / `comfyui` / `custom` 三选一，统一返回"可直接落盘的地址列表" |
| 语音引擎 | `backend/services/tts.py` | Edge TTS 优先；被限流或断网时退到 Windows SAPI（`synthesize_local`），保证离线也能出声 |
| 接口 | `backend/routers/media.py` | `/api/media` 下 config / video / video/test / audio / jobs / library / file / providers |
| 表 | `media_assets`（迁移 034） | 素材库：kind、url、prompt、model、provider、tags、starred、会话归属 |
| 前端 | `frontend/media.js` + `media.css` | 一条消息里渲染图片/视频/音频/文件 + 生成中进度卡 + 失败重试卡 |

约定：

- 任何新的生成引擎，只要能把结果变成 `media.item()` 的形状，就能直接进消息卡和素材库，不需要再改前端；
- 自定义 HTTP 工具用 `output_media` 声明产出类型，`collect_media()` 负责把返回值里的媒体地址收成条目；
- 媒体条目在入库前统一 `stabilize()`（远程地址抓成本地长期地址），避免链接过期后消息变成死图；
- 新错误码：`media_job_not_found` `media_job_not_retryable` `media_asset_not_found` `media_file_not_found` `media_kind_unsupported` `video_config_invalid` `media_generate_failed`。

#### H.1 视频归一与 FFmpeg（0.11.1.0）

0.11.1.0 把「视频引擎」从三选一扩成一套统一入口，差异全部下沉到 **provider 预设 + 协议方言**：

| provider | 协议 | 用户要填什么 |
| --- | --- | --- |
| `ark` | `POST {base}/api/v3/contents/generations/tasks` → `GET .../tasks/{id}` | API Key + 模型 ID（方舟「模型广场」复制） |
| `openai` | `POST {base}/v1/videos`（同步返地址或返 id 再轮询） | 接口地址（+ Key/模型，按服务商） |
| `comfyui` | `POST {base}/prompt` → 轮询 `/history/{id}` | ComfyUI 地址 + 工作流 JSON |
| `custom` | 复用 `custom_tools` 里登记的工具 | 工具名 |
| `generic` | 自填提交/轮询路径 + JSON 请求体模板 | 提交路径、轮询路径（`{{task_id}}`）、模板 |

几条硬约定：

- `/api/media/video` 是唯一入口；`video_gen.generate()` 是唯一调用面，新增厂商只加方言，不改路由和前端。
- 密钥只落本机配置，`/api/media/config` 回 `api_key_set` + 后四位；保存时留空＝保持，`api_key_clear` 才清除；试跑可带临时 Key 不落库。
- 「测试连接」只探活不生成（ComfyUI `/system_stats`、OpenAI 兼容 `/models`、方舟 `/api/v3/models`），404/405 也视为「地址可达」，提示用户直接试跑。
- 模型名不写死、不替换：方舟默认空，缺模型直接报错并指路，任务卡与素材库都记录实际使用的 provider + model。

FFmpeg 收口（`backend/services/video_tools.py`）：

- 探测顺序 `cfg["media_tools"]["ffmpeg_path"]` → `platforms/ffmpeg/` → PATH；没装时所有函数降级，只在条目 `meta.needs_ffmpeg` 打标记，不阻断出片。
- `finalize()`：多段先各自规整（缩放补边 + 定帧率 + H.264）再 concat demuxer 拼接；webm/mov 转 mp4；用 `ffmpeg -i` 解析时长回填；抽第 1 秒一帧做 `preview`（前端 `<video poster>` 直接用）。
- 安装：先试 PyPI 镜像里的 `imageio-ffmpeg` 自带二进制（国内最快），失败再直连 gyan.dev / BtbN；下载用 read timeout 防卡死，进度按已下载 MB 显示；装不上就提示手动放 `platforms/ffmpeg/ffmpeg.exe`，或用 `POST /api/media/ffmpeg/path` 指定路径。

配置落盘补丁：`backend/config.py` 的顶层 `DEFAULTS` 增加了 `image_gen` / `video_gen` / `media_tools` 三个占位键。`save_config()` 只写白名单里的键，缺了这三个，生成服务的配置会「保存成功但重启即丢」——0.11.0.0 存在这个问题，0.11.1.0 修掉。

#### H.2 生图归一（0.11.2.0）

`backend/services/image_gen.py` 与 `video_gen` 同构：provider 差异沉在模块内，上层只调 `generate()`。

| provider | 提交 | 取图 | 鉴权 |
|---|---|---|---|
| `openai` | `POST {base}/v1/images/generations` | `data[].url` 或 `data[].b64_json` | `api_key` → `upstream.json_headers` |
| `comfyui` | `POST {base}/prompt` | 轮询 `/history` → `/view` | 可选 `api_key` |
| `sdwebui` | `POST {base}/sdapi/v1/txt2img` | `images[]`（base64） | 可选 `api_key` |
| `custom` | 复用自定义工具 `call()` | 只收 `type=image` 的产出 | 由工具自己决定 |

硬约定：

- `public()` 只回 `api_key_set` + `api_key_tail`；`save()` 里空 Key＝保持，`api_key_clear` 才清除。
- `probe()` 只探活、不出图：`openai` 探 `/v1/models`、`comfyui` 探 `/system_stats`、`sdwebui` 探 `/sdapi/v1/options`、`custom` 查存在且启用。
- ComfyUI 的 `workflow` 留空走内置文生图模板；填了就按 `{{prompt}} {{negative}} {{width}} {{height}} {{steps}} {{ckpt}}` 替换后解析，保存前校验 JSON。
- `custom` 分支必须填 `tool`，`save()` 直接拒绝空工具名。
- 控制台接口：`GET/POST /api/admin/image/config`（回 public）、`POST /api/admin/image/probe`、`POST /api/admin/image/generate`；`/api/media/config` 的 `image` 段也走 `public()`，`/api/media/providers` 带 `image.presets`。

#### H.3 服务池与自动调度（0.11.3.0）

`video_gen` / `image_gen` 的配置块从单条扩成池，同一套结构：

```jsonc
{
  "mode": "auto | fixed",          // 自动按复杂度挑 / 固定用某条
  "fixed_id": "svc-xxxxx",         // mode=fixed 时生效
  "services": [                    // 最多 12 条，每条字段与旧单条一致 + id/name/enabled/priority
    {"id": "svc-main", "name": "…", "provider": "ark", "tier": "paid",
     "base_url": "…", "model": "…", "api_key": "…", "enabled": true, "priority": 1}
  ],
  // 以下是「当前主用那条」的镜像字段，给旧调用方与界面继续用
  "provider": "ark", "base_url": "…", "api_key": "…"
}
```

硬约定：

- **旧配置零迁移**：只有顶层字段时 `services()` 自动折成一条 `svc-main`；读路径永远拿得到至少一条。
- **复杂度可见**：`complexity()` 是纯函数、规则透明（长度 / 关键词 / 时长或尺寸），≥2 分判 `complex`；不猜、不调模型。
- **调度可解释**：`route()` 返回 `{level, mode, order, reason}`，`order` 是这次会依次尝试的服务；`auto` 下简单走 `free` 层（comfyui / sdwebui / custom）、复杂走 `paid` 层（ark / openai / generic），同层按 `priority`；`fixed` 把头一条置前，其余仍作兜底。
- **失败自动换**：`generate()` 是调度层，`_generate_one()` 是单条执行体；首个成功即返回并在结果上写 `service` / `route`，全失败把每条错误拼成一句。显式传 `provider` 直通单条，行为与 0.11.2.0 一致。
- **逐条 Key**：`services[]` 里每条独立 `api_key`；保存时「不传＝保持 / 传值＝覆盖 / `api_key_clear`＝清除」；`public()` 对每条只回 `api_key_set` + `api_key_tail`。
- **顶层字段指向主用那条**：旧写法（只传 `provider` / `base_url` / …）改的是「`fixed` 指定那条，否则第一条」，避免出现「改了但没生效」。
- **接口**：`/api/media/config`（video 段）与 `/api/admin/image/config` 都接受 `services` / `mode` / `fixed_id`；新增 `POST /api/media/route/preview` 只解释不生成；`/api/media/video/test` 与两侧探活透传 `service_id`，Key 留空时用该条已存的 Key。

#### H.4 设备身份与显存账本（0.12.0.0）

0.11.x 判断「有没有 GPU、显存多大」全靠名字正则 + 注册表 `qword`，核显因此在两条链路上被判成 CPU：`hardware._windows_gpu_registry()` 把核显 `vram_mb` 记 0；`deploy_advice._vram_gb()` 显式过滤 `integrated`。0.12.0.0 拆成两个模块，各自的边界很硬。

`backend/services/inference_devices.py` —— 只回答「有哪几块、什么类型、预算多少」：

| 平台 | 探测方式 | telemetry |
|---|---|---|
| Windows | 随包发布的 `backend/services/dxgi_probe.ps1`（DXGI + WDDM `QueryVideoMemoryInfo`） | `dxgi` |
| Windows（探针失败） | `hardware.gpus()` 的注册表结果 | `registry`（confidence=estimate） |
| Linux | `vulkaninfo --summary` | `vulkaninfo` |
| macOS | `system_profiler` 结果复用 | `system-profiler` |

硬约定：

- **厂商看 `vendor_id`**：`0x10DE/0x1002/0x8086/0x1414/0x106B`，名字只作兜底；判不出标 `unknown`，不许猜。
- **软件适配器不算卡**：`software=true` 或 vendor `0x1414`（Microsoft Basic Render Driver）直接丢。
- **同型号多卡按 LUID 区分**，`scan()` 先按 独显 → 核显 → unknown、再按 LUID 稳定排序后分配 `gpu0/gpu1`，枚举顺序变化不会让 id 漂移。
- **`device_kind()` 用证据组合**：专用 <4GB 且 8 倍小于共享、且厂商是 Intel/AMD → 核显；专用 ≥512MB → 独显；证据矛盾 → `unknown`。2GB 入门独显不会被误判成核显。
- **探针路径跟模块走**：`Path(__file__).parent / "dxgi_probe.ps1"`，源码运行与部署目录（`workbench/backend/services/`）都能找到——用 `BASE_DIR` 拼会少一层 `backend`。
- **失败不抛**：`run_dxgi_probe()` 超时 12s，任何异常/空输出/坏 JSON 都返回 `{"telemetry":"unavailable"}`，由 `scan()` 整体回退旧口径。

`backend/services/gpu_memory.py` —— 只回答「这块卡能放多少、能放几层」：

- `ledger()`：独显只计 LOCAL 预算（NON_LOCAL 走 PCIe 回读，不参与放权重）；核显的共享内存就是系统 RAM，取 `min(non_local-used, ram_free-reserve)`；统一 ×`BUDGET_SAFETY(0.9)`；缺数据标 `estimate`，不补 0。
- `reserve/release/reserved_mb()`：进程内线程安全账本，同 owner 重复登记＝覆盖，避免两个引擎把同一笔显存各算一次。
- `gguf_meta()`：纯 `struct` 解析 GGUF v2+ 头部（不用 llama.cpp 依赖），拿 `block_count / embedding_length / head_count(_kv)`；读不到就按体积保守估 32/40 层并标 `estimate`。
- `estimate()`：`per_layer_mb = 体积/层数`、`kv_mb = 2·layers·kv_heads·head_dim·ctx·2B`、runtime 固定 512MB；`ngl = (可用 - kv - runtime) // per_layer`，返回 `full/partial/cpu` 与 `need_gpu_mb/need_ram_mb`。
- `plan()`：`pick()` 选设备（指定 id 优先，否则独显 > 核显 > 预算大）+ 层数 + 后端；本批 NVIDIA 走 `vulkan`（CUDA 构建留 0.13）。

接口与配置：

- `GET /api/system/hardware` 原字段不动，新增 `devices[]`、`gpu_ledger[]`、`memory_telemetry`、`memory_warnings[]`、`gpu_plan`（当前模型不是本地 GGUF 时为 `null`）。`_attach_devices()` 包在 try 里，探测炸了也只降级。
- `config.DEFAULTS` 新增 `gpu_policy=auto`、`gpu_device=""`、`vram_reserve_gb=1.0`、`llama_build=auto`，默认值等于现有行为。
- 控制台部署页：显卡卡按设备列；新增「显存预算」卡（可用 / 专用还是共享 / 实测还是估算）与「本次装载计划」卡。

#### H.5 核显进推荐与界面分账（0.12.1.0）

0.12.0 把设备摸清了，但 `deploy_advice` 还在按旧口径推荐：`_vram_gb()` 显式丢掉 `integrated`，核显机器被写成“无独显”。0.12.1.0 把推荐口径切到账本上。

- `_ledger_devices(prof)`：有 `gpu_ledger` 时优先用——独显取 `usable_mb` 最大的一块算 `vram_gb`；核显单列 `shared_vram_gb` 并打 `gpu_shared=True`，名字后缀 `（核显）`；没有账本才退回 `_vram_gb()` 注册表口径，老调用方行为不变。
- **两条预算不混档**：核显共享内存和系统 RAM 是同一笔钱，只用于提示和 `shared_vram_gb` 展示，不参与 S/A/B 独立显存档位判定；选型的内存线仍由 `min_ram` 卡。
- 分级文案：核显机器 D+ 档写“核显 ×× 与系统内存共用一笔预算”；警告加一条“核显与系统内存共用一笔预算，大模型会挤占可用内存”。
- 接口顺序：`/api/system/hardware` 先 `_attach_devices()` 挂账本，再 `deploy_advice.advice(prof)`，保证推荐读到新账本。
- 控制台：显存预算卡三段——可用预算 / 专用还是共享（实测或估算）/ 系统可用内存；同名同型号合并 `×N` 并注明各块独立；计划卡带计划设备名与独显/核显标记。

#### H.6 构建矩阵、自动层数与降档回退（0.12.2.0）

0.12.0/0.12.1 让设备"认得出、算得准"，0.12.2 让 llama.cpp 真正按这套结果装和跑。

装哪一版（`backend/services/installer.py`）：

| 场景 | 选择 | 理由 |
|---|---|---|
| `llama_build=cpu/vulkan/sycl` | 照配置 | 管理员显式指定优先 |
| auto + Intel 核显（有 SYCL） | `sycl` | 核显共享内存，SYCL 比 Vulkan 稳 |
| auto + NVIDIA / AMD（有 Vulkan） | `vulkan` | 本批不发 CUDA 构建，避免拖 CUDART |
| auto + 无可用 GPU | `cpu` | 不赌 |

- `asset_flavor(name)` 从资产名读后端（`win-vulkan-x64`、`win-sycl-x64`、`win-cuda-12.4-x64`、`win-cudart-…`），没后端词就是 CPU 包。
- `_pick_asset(assets, system, build)` 打分：平台 + x64 + 目标后端加分，`cudart/rocm/hip/openvino/arm/s390` 与错误平台减分；目标后端不存在时 CPU 包只作兜底，绝不退到 CUDA 资产。

跑几层（`backend/services/llama.py`）：

- `_plan_layers(cfg, path)`：`gpu_policy=cpu` → 0；否则 `inference_devices.scan()` + `gpu_memory.plan()` 算层数；算不出来或显式 `gpu_layers>0` 时用配置值（老行为）。
- `_launch()` 拼命令并记日志（含完整命令行与 `ngl`），审计写库失败不再中断启动。
- `_layer_candidates(ngl)`：`[ngl, ngl//2, 0]` 去重单调递减；任一档启动失败（进程退出或 90s 健康检查超时）自动下一档，成功后返回消息里写"显存不足，已从 N 层降到 M 层"。
- 控制台部署页 llama.cpp 栏展示「将安装：<后端> 版（原因）」，来自 `installer.status()["llama_build"]`。

#### H.7 真机冒烟结论与边界（0.12.2.1）

在 GTX 650（Kepler，驱动 456.71）/ i7-3770 / 32GB 这台旧机上跑通真实链路：

- 安装：`resolve_build` 选出 vulkan 资产，下载解压落配置；vulkan 包内自带各指令集 CPU 运行时（含 `ggml-cpu-ivybridge.dll`），老 CPU 不会因缺 AVX2 起不来。
- 装载：账本规划 9/24 层（vulkan，KV 96MB），命令行带 `-ngl 9`，`/health` 200，完成一轮对话。
- 边界：Kepler + 老驱动的 Vulkan 运行时初始化不出可用 GPU，运行时静默忽略 `-ngl`、退回 CPU；进程未退出，因此不触发我们的降档重试。「运行时后端是否真的可用」目前只能靠启动日志判断，真实 GPU 后端探测（Vulkan/CUDA 设备枚举、驱动版本门槛）列入 0.13。
- 界面修正：装好后不再残留「将安装：X 版」；成功后不再挂满格进度条。

#### H.8 运行时实际后端判定（0.12.2.2）

- 动机：H.7 发现 DXGI 报 `vulkan:true` ≠ 运行时真能用上 GPU。0.12.2.2 起在启动后从 `llama.log` 最后一段记录解析**实际**后端，状态接口带 `backend` / `backend_note`，本地状态行与服务摘要写明「实际：纯 CPU」。
- 判据只认运行时自陈：`no usable GPU found` / `compiled without GPU support` / `gpu-layers option will be ignored` → `cpu`；CUDA/Vulkan/SYCL 正向线索各归各；都不命中 → `unknown`（界面显示「后端未确认」），不按设备能力反推。
- 正向关键词在本机无可用 GPU 的环境无法真机复核；真正的后端设备枚举与驱动门槛探测仍留后续。

#### H.9 显存预留接入引擎生命周期（0.13.0.0）

- 动机：0.12 的 `gpu_memory.reserve` 账本一直没有引擎侧调用方，同一笔显存可能被两个引擎各分一次。0.13.0.0 起把预留接进 llama.cpp 生命周期。
- 装载：`plan()` 透出 `need_gpu_mb` / `kv_mb`；启动成功后 `reserve(owner=模型 key, device_id, mb)` 登记，备注带层数与后端。
- 释放：`stop()` 按 owner 释放；换模型先放旧再登新，同 owner 重复装载覆盖不叠加。账本是进程内 dict + 锁，重启即清空，不写库；登记失败 best-effort，不连累已起来的服务。
- `status()` 带出当前预留供对账。多卡同时装载调度、CUDA 构建、mac 统一内存、Ollama/LM Studio 设备控制仍未接。

#### H.10 一键诊断补 GPU 分组（0.13.0.1）

- `/api/admin/diagnose` 新增「GPU」分组：逐块列类型、专用显存、可用预算与探测后端；本地 llama.cpp 运行时再标实际后端，退回 CPU 标关注并附原因。
- 前端 `diagnose.js` 按 `group` 通用分桶渲染，新增分组无需改 JS。诊断只做采集与运行时日志判定，不做后端设备枚举与驱动门槛探测。

#### H.11 预留账本上界面（0.13.0.2）

- 账本可读：`gpu_memory.usage(device_id)` 按设备合计预留，`items` 列出占用方/金额/备注，按金额倒序；同 owner 覆盖不叠加，释放即消失。
- 三处可见性同一口径：诊断 GPU 分组（每卡「已预留」+ 逐条「预留 · 模型key」含占卡预算比例）、本地引擎状态行（`platforms` llama.cpp 条目带 `reservation`）、模型服务摘要（`reserveSuffix`）。
- 装载/切换/卸载后主动失效 `local-deploy` 缓存，避免界面滞后 45 秒；预留仍只在引擎自报时显示，不从物理显存反推。

#### H.12 多卡挑卡（0.13.0.3）

- `gpu_memory.placement()`：逐卡估算能放几层（估算本身已扣除该卡已有预留），按「层数档位 → 层数 → 已占比例 → 设备顺序」排序取第一；指定 `gpu_device` 时照办不改派。改派理由写进 `plan().reason`，随装载提示显示。
- 边界：llama.cpp 单实例，同一时刻只有一个服务，所以不做多模型并行占卡；`plan()` 额外透出 `candidates` 供诊断与排障。
- 诊断多卡时多一行「装载优先」，按 `placement().ranking` 排（与装载同一套排序），并在每块卡后写出能放几层；单卡不显示该行。

#### H.13 预留对账与诊断一致性（0.13.0.4）

一轮只读核对发现的三处「账本与真实不符」，本批修掉，边界不变：

- **按实际层数登记**：`_reserve_need(plan, layers)` 用「真正装载的层数 × 单层体积 + KV + 运行时」算金额，不再用计划值。降档（如计划 24 层、实际 12 层）后账本金额随之变小，备注里写的是实际层数。
- **纯 CPU 回退不登记**：`layers == 0` 直接返回 0，账本不落这笔。
- **运行时自陈 CPU 也不登记**：进程活着不代表用上了 GPU。启动成功后读一次 `runtime_backend()`，判为 `cpu` 时不登记并在消息里注明。0.13.0.2 那次「运行时明确是纯 CPU、界面却显示已预留 743MB」在 Kepler + 老驱动这台机器上可稳定复现，本批修掉（`unknown` 不猜，仍按计划登记）。
- **孤儿预留自愈**：`status()` 发现「进程已不在、却还挂着本模型的预留」（任务管理器强杀 pythonw / llama-server 崩溃）时主动 release，诊断页下次刷新即归零；不必等重启。
- **诊断排序与装载一致**：`placement()` 现在同时返回 `ranking`（按「层数档位 → 层数 → 已占比例 → 设备顺序」排好的设备 id 序列），诊断「装载优先」直接用它，不再用「剩余预算占比」另算一套。之前的算法在两卡能力不同时会给出与真实装载相反的推荐。
- **`plan()` 形状统一**：`cpu` 策略、无设备、无候选三个分支也带 `per_layer_mb` / `runtime_mb` / `layers` / `candidates` / `ranking`，调用方不必分支判断。
- 验收：新增 5 例（降档按实际层数登记、纯 CPU 不登记、运行时自陈 CPU 不登记、孤儿预留释放、诊断排序与挑卡一致），全量 945 passed / 2 skipped。仍未做：Vulkan/CUDA 真实设备枚举与驱动门槛、mac 统一内存口径、Ollama/LM Studio 设备控制、多实例并行（以上三项已在 H.14 补齐判定与降级，真机结论待硬件；LM Studio 明确不接管）。

#### H.14 运行时设备枚举、统一内存与 Ollama 设备策略（0.13.0.5）

这一批要在「没有可用 GPU / 没有 mac」的前提下把口径定死，所以全部只认证据、不认型号：

- **运行时设备枚举**（`llama.runtime_devices()`）：只读本轮启动日志，`ggml_(vulkan|cuda|sycl|metal)` 的「found N devices」定后端，`0 = 设备名 | uma: 0 …` 逐行取名字与 `uma` 标记（名字只保留 `|` 之前的人类可读部分）。日志没写就是空列表，`status().devices` 返回 `[]`，诊断写「运行日志里没有设备枚举」；引擎根本没跑时这一行也不省略，写「本地 llama.cpp 未运行，暂无运行时设备」。**不拿 DXGI 探测结果去补**——那正是 0.12 踩过的坑（探测支持 ≠ 运行时可用）。
- **Apple 统一内存**：`_from_profile()` 遇 `unified` 标记时 `kind="unified"`、`dedicated_mb=0`、`shared_mb=总内存`、`local_budget_mb=总内存×0.6`；`_capabilities()` 只给 Metal。账本对 `unified` **不再二次扣 `vram_reserve_gb`**（0.6 这个系数已经把系统占用让出来了），`plan()` 后端标 `metal`。无头/远程登录时 `system_profiler` 可能不给显卡，按 `ram_total_gb×0.6` 补一块统一内存设备，来源标 `ram-estimate`。
- **Ollama 设备策略**（`platform_deploy.engine_device_env()`）：Ollama 没有按请求选设备的稳定接口，只能在启动时定：`gpu_policy=cpu` → `OLLAMA_LLM_LIBRARY=cpu` + `CUDA_VISIBLE_DEVICES=-1`；`gpu_device=gpuN` 且该设备是 NVIDIA → `CUDA_VISIBLE_DEVICES=<NVIDIA 自己的序号>`（本工程的 `gpuN` 是「独显优先」排的，不能直接当 CUDA 序号，要单独数 N 卡）。非 NVIDIA、索引越界返回空，不接管。启动成功的消息追加「已按 GPU 策略限制为纯 CPU」/「只暴露 GPU 1」。
- **LM Studio 不接管**：它没有按请求选卡的稳定接口，文档与界面都写清楚，宁可说没做也不发一个猜的环境变量。
- 验收：9 例构造用例（统一内存类型与预算、只扣一次、`plan` 走 Metal、Vulkan 双卡含 `uma`、CUDA 单卡、无枚举返回空、状态带 `devices`、Ollama CPU 策略、NVIDIA 序号映射与非 NVIDIA 不接管），全量 954 passed / 2 skipped。**真机结论仍待硬件**：两块 GTX 650 在本机运行时用不上 GPU，这批只能证明「无证据时不乱写」。

#### H.15 界面语言只放出翻完的，控制台输出按 GBK 兜底（0.13.0.6）

- **半中半英的真因**：i18n 目录是骨架阶段的最小集合，`zh-CN` 与 `en` 各 12 个键；控制台其余几百条文案写死在中文里。把 `app_locale` 切成 `en` 后，只有顶栏和导航被替换成英文，正文仍是中文——比全中文更难读。目录本身没错，错在把没翻完的语言摆到下拉框里。
- **口径**：新增 `i18n.READY_LOCALES`，只列已翻完的语言（当前仅 `zh-CN`）；`available()` 按它过滤下拉框，`ready()` 判断能否切换，`current_locale()` 对配置里残留的未就绪语言（早期切过 `en`）直接回落默认。`PATCH /api/i18n/admin/locale` 切到未就绪语言返回 400 并说明原因。`en` 目录保留，翻完把代码加进 `READY_LOCALES` 即可放出。
- **控制台输出的 GBK 坑**：本机 Python 运行在 UTF-8 模式（`sys.flags.utf8_mode == 1`），`subprocess.run(..., text=True)` 用 UTF-8 解码；而 `schtasks`、`wmic` 在中文 Windows 上吐 GBK，reader 线程抛 `UnicodeDecodeError`，输出被吞、stderr 留下 traceback。新增 `proc_text.decode_console()`（UTF-8 → `mbcs` → 替换兜底），`hardware._run()` 与 `autostart._run()` 改走它。请求本来不会失败，改的是日志干净度与输出完整度。
- 验收：3 例新用例（未就绪语言不列出且配置回正、切换被拒、四种字节串解码），全量 956 passed / 2 skipped；界面验收语言下拉只剩「简体中文」。

#### H.16 根目录双击一键更新 / 恢复（0.13.0.7）

- **问题**：更新此前只有一条入口——登录管理员、进控制台、点顶栏按钮。服务起不来、管理员密码忘了、或者只想退回上一版的时候，用户手上没有可用入口，只能手工覆盖代码。
- **入口**：根目录新增 `update.bat`（Windows 双击）、`update.command`（macOS Finder 双击，转调 shell）、`update.sh`（Linux / macOS 终端）。三者都只做一件事：用工程自带 `.venv` 解释器执行 `python -m backend.services.update_cli`。
- **CLI（`backend/services/update_cli.py`）**：无参数进菜单（`1` 更新 / `2` 回滚 / `3` 列备份 / 回车=1）；`--auto` 无人值守、`--restore [备份名]`、`--list` 供计划任务调用。它**不重复实现更新逻辑**，只调 `updater.check_for_update / start_update / start_rollback / list_backups`，再轮询 `data/updates/status.json` 把进度画成 `[████··] 42% 正在下载更新包 5.1/12.4 MB`。
- **安全性沿用既有约束**：只认固定仓库的版本 Tag/Release；替换前把代码压进 `data/updates/backups`；执行器经 WMI（Windows）或 `setsid`（POSIX）脱离服务进程树；健康检查不过自动回滚并重启旧代码；`data / models / platforms / .venv` 不覆盖；容器环境直接拒绝并提示去宿主机重建。
- **进程误判**：Windows 上执行器由 WMI 创建，刚起来的一两秒 `psutil.pid_exists` 可能返回 False。原逻辑据此立刻把状态改成「上次更新已中断」，真实更新还在跑，界面却报失败（本次真机升级 0.13.0.6→0.13.0.7 时实测踩到）。现在 `get_status()` 只在超过 30 秒没有任何进度更新时才判定中断，CLI 端遇到该结论再等 3 秒复查一次。
- **版本号以服务自陈为准**：`status.json` 里的 `current` 会被执行器的旧进程写成旧版本，结束后一律再问一次 `/api/health`，终端显示的就是真实在跑的版本（本次真机升级时实测到它把 0.13.0.7 报成 0.13.0.6）。
- **失败可读**：回滚不成功时说清是「回滚成功」还是「失败且回滚失败」，并指向 `data/updates/apply.log`；找不到备份时明确「只有成功走过一次更新才会留下快照」，不假装成功。
- 验收：25 例（菜单默认项/回滚分支/按编号挑备份/跨大版本必须打 yes、备份列表空与非空、已是最新、更新成功、失败带自动回滚提示、回滚确认与取消、容器拒绝、参数解析、进度文案、三个入口文件与 `update.bat` 的 UTF-8/pause），全量 981 passed / 2 skipped。现场冒烟：部署目录 `update.bat --auto` 真实查询 GitHub 得到「最新版本 v0.13.0.6 / 已经是最新版本」，`--list` 在无备份时给出说明，退出码 0。

#### H.17 控制台英文：整页词表 + 覆盖率闸门（0.13.0.8）

- **问题**：界面语言入口早就有了，但 `_CATALOGS` 里只有十来个键，切到 `en` 的结果是「顶栏英文、正文中文」。控制台的真实文案量：HTML 文本节点 1,609 条 + JS 字符串字面量 2,495 条，去重归一后 **3,545 条静态文案**（另有 532 条带 `${}` 的模板串，运行时才拼出来）。
- **不选「逐处改成 `t(key)`」**：3,545 处调用点要改 27 个文件、几十个渲染函数，改动面比翻译本身还大，而且以后新写的中文照样会漏。
- **选「整页词表」**：`backend/console/i18n/en.json` 存 `中文原文 → 英文`；`GET /api/i18n/locales` 在非默认语言下额外下发 `dict`；前端 `shared/i18n.js` 遍历文本节点与 `title / placeholder / aria-label / alt` 就地替换，`script / style / code / pre / textarea` 与 `contenteditable` 跳过，`MutationObserver` 把动态渲染的节点攒 30ms 一帧再翻。默认语言下发空表，整条链路直接返回，零开销。
- **闸门**：`scripts/console_i18n_coverage.py` 按与前端一致的口径（strip + 合并空白 + 数字归一）算覆盖率，`--strict` 有缺译即退出码 1；`tests/test_p3_i18n.py` 断言「`en` 在 `READY_LOCALES` ⇔ 缺译 0 条」，以及「词表里不许有中文译文」。所以放出英文不需要改任何渲染代码，只改 `READY_LOCALES` 和词表。
- **现状（0.13.0.8）**：外壳 + 概览 121 条已翻，全局 3.4%，`en` 仍关着。后续按页补：`index.html` 剩余页 → `panels/*.js` 的表格与提示 → `tabs.js` 的长文案。模板串（532 条）单独排期，翻它们必须动渲染代码。
- **顺手修的**：DXGI 探针与 `vulkaninfo` 原文用 `text=True` 收输出，在 UTF-8 模式的 Python 下会在 reader 线程抛 `UnicodeDecodeError` 并吞掉结果；改成按字节收、`decode_console()` 依次尝试 UTF-8 与本地代码页。

（文档结束）


