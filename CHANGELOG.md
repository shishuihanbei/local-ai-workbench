# 更新日志

## 0.20.8.0 — 2026-12-07

界面只保留简体中文：英文词表、语言下拉和切换接口整套删掉，不再维护两份文案。

### 删掉的东西

- 词表：`backend/console/i18n/`（`en.json` 4,380 条 + `en.tpl.json` 480 条 + `en.parts.json` 96 条）整个目录删除。
- 后端：`backend/services/i18n.py`（locale 解析、词表加载与缓存）与 `backend/routers/i18n.py`（`GET /api/i18n/locales`、`PATCH /api/i18n/admin/locale`）删除，`main.py` 不再挂载。
- 配置与错误码：默认配置去掉 `app_locale`；错误码 `language_unsupported`（含常量、文案、清单）一并删除。
- 工具与文档：`scripts/console_i18n_coverage.py`、`scripts/console_i18n_templates.py`、`docs/i18n-progress.md` 删除，架构手册里 i18n 模块的两行表格与「整页词表」章节改写为下线说明。

### 界面

- 顶栏语言下拉与 `.locale-select` 样式移除，`index.html` 里 9 处 `data-i18n` / `data-i18n-title` 标注清掉，标题、副标题、刷新、退出、导航等直接写中文。
- `backend/console/shared/i18n.js` 从翻译引擎缩成直通 shim：保留 `translate / t / currentLocale / dictSize / initI18n / setLocale` 导出名（几百处 `tr(...)` 调用点一处没动），一律原样返回中文；不再请求 `/api/i18n`、不再逐节点替换。
- `boot.js` 去掉词表初始化；`panels/cluster.js` 的算力池示例与 `update.js` 的更新面板收敛成中文单路，删掉 `en` 分支与「英文界面只显示版本号」这类特例。

### 测试

- 新增 `tests/test_zh_only_ui.py`（6 例）：词表文件不存在、`/api/i18n/*` 返回 404、控制台 HTML/CSS 无语言开关、`shared/i18n.js` 不再拉词表也不再挂观察器、配置无 `app_locale`、错误码表无 `language_unsupported`。
- `tests/test_p3_i18n.py` 整文件删除（它测的就是被删掉的词表与 READY_LOCALES）；`tests/test_p2_e7d_error_codes.py` 去掉 `LANGUAGE_UNSUPPORTED` 常量与切语言用例。

## 0.20.7.0 — 2026-12-07

补齐「别人拿到能装能用」这一环：出 Windows 安装器和绿色版压缩包，不用先装 Git、不用会命令行。

### 安装器

- `scripts/build_release.ps1`：从 `backend\version.py` 读版本，把 `agent\ backend\ frontend\ deploy\ plugins\` 和启动/停止/更新/卸载/重置密码脚本、README/CHANGELOG/LICENSE 收进 `dist\payload`（排除 `__pycache__`、`data`、`tests`、`*.pyc`、`config.json`、`secret.key`），预建空的 `data` / `models` / `platforms` 目录并写 `VERSION.txt`；再压出 `dist\LocalAIWorkbench-<版本>-win-x64.zip` 与同名 `.sha256`。`-NoZip` 只准备 payload。
- `deploy/windows/local-ai-workbench.iss`（Inno Setup 6）：装到 `%LOCALAPPDATA%\Local AI Workbench`，`PrivilegesRequired=lowest`，不需要管理员；开始菜单快捷方式 + 可选桌面图标 + 可选开机自启（HKCU Run）；安装完直接调 `start.ps1` 自举启动，`skipifsilent` 保证静默安装不弹浏览器；卸载先跑 `stop.ps1` 再删文件，`[UninstallDelete]` 清 `.venv`、`data\cache`、`data\logs`、`__pycache__`，保留 `models\`、`downloads\` 和对话库。
- 绿色版入口：payload 根目录生成 `首次安装并启动.bat`，双击即走和源码一样的自举流程。

### 验证

- 打包：payload 244 个文件 / 6.6 MB；zip 2 MB，SHA-256 `24f45241…c2cfdb`。
- 安装器：ISCC 编译 2.9 秒通过；静默安装到临时目录 246 个文件、`VERSION.txt` = 0.20.7.0；在装好的目录里跑 `start.ps1 -Port 9199 -NoBrowser`，自动建出 `.venv`（453 MB / 160 个包），`/api/health`、`/api/meta` 都返回 0.20.7.0，`/console/` 返回 200（199 KB）；`stop.ps1` 正常停服释放端口。
- 卸载：程序文件清干净，只剩 `data\cache` 里的 pip 缓存（本次已加进 `[UninstallDelete]`），`models\`、`downloads\`、`platforms\` 空壳保留，符合「卸载不删用户模型和数据」的约定。

## 0.20.6.0 — 2026-12-07

新增「导入本地模型」：在别处已经下好的 GGUF 可以登记进模型清单，只记绝对路径，不复制、不移动原文件；后台下载的模型仍留在原目录，不受影响。

### 导入本地模型

- 扫描入口：模型页工具栏「导入本地模型」，填文件夹或单个 `.gguf` 文件路径，可选「包含子目录」；扫描只读，跳过 Windows / Program Files / 回收站 / `.git` 等目录，单次最多返回 300 条。
- 自动识别：读文件头确认真 GGUF，解析量化（Q4_K_M / Q5_K_S / Q8_0 / BF16 / IQ 系等）、猜测用途类别、按量化后缀生成显示名，可在导入前改名。
- 只登记路径：`models` 表新增 `file_path` 列（迁移 37），导入行的 `source_kind='import'`，所有读模型文件的地方改走 `model_row_path()`（有 `file_path` 用绝对路径，否则回落模型目录）。
- 不误删：导入行没有「删除副本」，只有「移出清单」——只删记录，永远不碰原盘文件；原文件丢失时清单显示「文件找不到」并提示原盘可能没接上，接回或重新导入即可。
- 语义保护：导入行不允许再走下载（提示本来就是外部文件）；`/api/models/cleanup-partials` 不会把它们当残片清理。

### 顺带修掉的两处

- 老库升级补 `source_kind` 列（迁移 38）：0.20.5.0 的在线下载依赖这列，但只有建库时才有，老库升级后插入会报 `no such column`。
- 模型列表「使用中」误标：本地服务没跑时 `status.model` 为空串，`"" in (key, alias)` 对 `alias` 为空的每一行都成立；现在要求当前模型名非空才算使用中。

## 0.20.5.0 — 2026-12-07

新增「在线找模型」：同时检索魔搭 ModelScope 与 Hugging Face 镜像（hf-mirror），按本机内存 / 显存判断适不适合跑，列出优缺点；适合的 GGUF 文本 / 代码模型可直接下载进本地清单。

### 在线搜索与适配评估

- 双源并发检索：ModelScope OpenAPI 列表与 Hugging Face 镜像 `/api/models`；单个源失败不影响另一个，错误随结果带回。
- 文件清单解析：自动排除分卷 GGUF（`-00001-of-00002`），按 Q4_K_M → Q4_0 → Q5_K_M → Q6_K → Q8_0 → Q3 系优先级挑单文件量化。
- 用途分类：按任务 / 标签 / 仓库名识别代码、视觉、语音、绘画、视频、向量、重排序与对话模型；复用现有 `hardware.advise` 给内存 / 显存适配结论，复用 `model_guides.guide_for` 给优缺点兜底。
- 可下载判定：有单文件 GGUF、非 gated、且属于本机 llama.cpp 能跑的文本 / 代码类才开放下载按钮；其余类别（视觉 / 绘画 / 语音 / 向量等）只展示并注明需要独立引擎。

### 下载闭环与数据结构

- 在线结果可一键下载：落库到 models 表后复用现有分段下载器；新增 `source_kind` 列区分 ModelScope / Hugging Face 来源，HF 行按镜像 resolve 链路下载，旧库自动迁移补列。
- 模型页工具栏新增「在线找模型」入口与结果面板：来源徽标、适配等级、优缺点双栏、项目链接、不可下载原因；中英文案补齐，英文界面无中文残留。

### 测试

- 新增在线搜索单元测试：GGUF 挑选与分卷排除、分类、gated / 缺文件 / 非本地类别的不可下载判定、双源聚合去重与适配挂载、空查询兜底。
- 全量回归 **1075 passed / 2 skipped**（271.49s，约 4 分 31 秒）；`models.js` 通过 `node --check`，英文静态词表与动态模板覆盖率保持 100%；双源真实检索冒烟通过（ModelScope 正常返回，HF 镜像偶发限流时按单源降级）。

## 0.20.4.0 — 2026-12-07

把 GPU 探测和后端选择从「认本机这几张卡」改成跨机器通用：换一台有不同厂商核显 / 独显 / 老卡的机器，也能自动识别候选后端并在缺后端时回退 CPU，不再因为厂商不在白名单就误判成纯 CPU。

### 通用设备探测

- 设备分类不再绑死厂商：读不到厂商时按显存证据归类（无专用显存、全靠共享内存判为核显）；NVIDIA 读不到专用显存仍保守标 unknown，不误判。
- 后端能力按专用栈绑定：CUDA 仅 NVIDIA、SYCL 仅 Intel、Metal 仅 Apple；Vulkan 作为跨厂商通用后端，已知厂商和读不到厂商的非软件设备都先列为候选，新增 `guess` 标记表示未实测、待启动日志确认。
- DXGI 漏枚举的显示设备由注册表 / WMI 补齐，标 `source=registry`、`confidence=estimate`；跨来源按厂商 + 型号简写去重，同一张卡不会被账本算两遍；同 `vendor+device_id+名称` 的重复 adapter 只保留预算更大的一条。

### 构建选择与已装后端识别

- `auto` 选构建：Intel 核显优先 SYCL，其余（含未知厂商、老卡）走 Vulkan，没有可用后端才回退 CPU；显式配置可透传任意构建，不再只认 cpu / vulkan / sycl。
- 新增已装后端运行库扫描：按 llama.cpp 目录里的 `ggml-*.dll / *.so` 识别 cuda / vulkan / sycl / metal / hip；部署页显示「已装后端」，检测到 GPU 候选但装的是 CPU 构建时给出重装提示。
- 装载计划后端优先级改为 Metal > SYCL > Vulkan > CUDA，按设备能力取第一个可用；层数为 0 一律记 CPU。Vulkan 排在 CUDA 前，避免在没带 CUDA runtime 的构建上误判。

### 测试

- 新增未知厂商 Vulkan 候选、未知厂商核显归类、注册表补漏、同 device_id 去重、不同 device_id 保留、简写名跨来源去重、SYCL / Vulkan / Metal 后端选择、已装后端扫描、CPU-only 空识别、缺目录空识别、未知厂商 auto 选 Vulkan 等用例。
- 全量回归 **1068 passed / 2 skipped**（约 4 分 36 秒）；`models.js` 通过 `node --check`，英文静态词表与动态模板覆盖率保持 100%。

## 0.20.3.0 — 2026-12-07

修复「编辑重发」按钮点了没反应的问题。

### 编辑重发

- 截断接口原来拼的是 `S.conversationId`，前台状态里根本没有这个字段，请求实际打到 `/api/chat/conversations/undefined/truncate`，服务端返回 404，界面只弹一句“重发失败”，看起来像按钮坏了。现在改用会话状态里真实存在的 `S.cid`。
- 内容没有改动时也允许重发：以前 `text === original.trim()` 会直接关闭编辑框，用户点“重发”没有任何请求，像是按钮失效；要退出可以点“取消”。
- 新增静态回归用例，锁住 `S.cid` 路径，并禁止再出现 `S.conversationId` 和“未修改就静默关闭”的写法。

### 测试

- `node --check frontend/messages.js` 通过。
- 新增“编辑重发使用当前会话 ID”用例；全量回归 **1055 passed / 2 skipped**（约 4 分 24 秒）。

## 0.20.2.0 — 2026-12-07

这一版让一键更新可以中途反悔：下载、校验、备份阶段都能点“取消更新”，取消后清理临时文件、当前版本保持不变；代码替换开始后明确拒绝取消，避免留下半替换目录。

### 更新可取消

- 顶栏和部署页的更新按钮在 `downloading / checking / backup` 阶段显示为“取消更新 X%”，点击并确认后调用 `POST /api/system/update/cancel`。
- 取消只删下载包、`.part` 断点和 `stage-*` 临时解压目录，不动程序代码，也不删更新前备份（仍可回滚）；状态写为 `cancelled`，文案“已取消更新，当前版本未改动”。
- `applying / restarting / restoring` 阶段返回 409，前端提示“代码替换或重启已经开始，不能安全取消”，不提供强制杀进程。
- 取消请求与“写 applying + 启动执行器”用同一把锁互斥，避免界面显示已取消、执行器却已经开始替换。
- 服务若在 `cancelling` 状态被杀或重启，超过 60 秒自动收口为 `cancelled`，界面不会永远停在“正在取消…”。
- 中文 / 英文词表补齐取消相关静态文案与动态模板，覆盖率保持 100%。

### 测试

- 新增下载阶段取消、代码替换后拒绝取消、取消接口写 `cancelling`、卡住的 `cancelling` 自动收口、页面取消按钮存在性用例。
- 全量回归 **1054 passed / 2 skipped**（约 4 分 30 秒），`updater.py` / `update.py` 通过 `py_compile`，`update.js` 通过 `node --check`。

## 0.20.1.0 — 2026-12-07

这一版补聊天可观测性和“卡住时到底等不等”的选择权：回答底部拆开显示输入 / 输出 token 与解码速度；上游空闲超时做成控制台开关，关掉后慢模型可以一直等，不影响其他用户。

### 聊天元信息

- 每条回答底部由“总 token”改为 `输入 X · 输出 Y tokens`，并追加整体出字速度 `Z tok/s`；速度按 `输出 token / (总用时 − 首字延迟)` 计算，首字延迟缺失时退回总用时。工具调用与排队时间也计入分母，所以这是“整轮出字速度”，不冒充纯解码速度。
- 生成中的状态条同步显示首字耗时、输入 / 输出 token 和实时速度；模型、总用时、工具轮次继续保留。
- 旧会话没有 `tokens_in` / `tokens_out` 时退回原来的总 token，不会出现空白或 `NaN`。

### 上游空闲超时开关

- 控制台「通用助手」新增「上游空闲超时保护（200 秒无返回自动中断）」，默认开启；配置项为 `stream_idle_guard`，通过 `/api/system/settings` 保存。
- 关闭后，后端不再设置流式读超时（`httpx` 的 `read` 传空），前端也不再 200 秒 abort；适合 NAS / 纯 CPU 上加载大模型的慢启动，但界面可能长时间停在“正在生成”，需要用户自己判断。
- 开启时后端读超时仍比前端早 20 秒（默认 180 秒），先由后端返回中文错误，避免前端先掐断后只看到一句“已自动中断”。
- `/api/meta` 暴露 `stream_idle_guard` 与 `stream_idle_seconds`，前端每次发送前读取，后台改完下一条消息即生效，不必重启服务。
- 错误文案补充“可在控制台「通用助手」里关掉保护”，不再让用户只能重启 Ollama。

### 界面与测试

- 控制台英文词表新增开关标题与说明，静态覆盖率保持 100%。
- 修复英文模式下 `textarea` 的 placeholder 仍显示中文：属性翻译现在先于「跳过用户输入正文」执行，text area 里的既有内容仍不会被改动。
- 新增「上游空闲开关往返」与「聊天元信息拆分」测试；前端 `generation.js` / `messages.js` 通过 `node --check`。
- 全量回归与部署验收见发布记录。

## 0.20.0.0 — 2026-12-06

这一版把模型下载补齐到任务书 P 组，并把 L 组剩下的两个“读不到”讲清楚：HF 整仓库下载固定 revision、镜像与官方交叉校验，GGUF 统一走分段下载器；CPU 温度用 ACPI 热区兜底，DXGI 显存预算不可用时给出人话解释。

### 模型下载：固定 revision + 镜像一致性（P 组）

- 接入官方 `huggingface_hub 1.33.0` 与 `hf_xet 1.8.0`，并写进 `requirements.txt`；新机器安装后不再缺少整仓库下载依赖。
- 下载前先解析仓库的 commit sha，把 `revision` 钉死，下载过程中内容不会漂移；镜像和官方都能返回 sha 时交叉校验，二者不一致直接拒绝下载，不拿“能连通”当可信。
- 官方源连不上时继续用镜像，但结果里明确写“官方未交叉校验”，不谎称已经校验；能拿到官方 sha 时即使镜像没有返回 sha，也会把官方 sha 钉进镜像下载。
- `hf_xet` 只在官方源自动启用；镜像不转发 Xet CAS 地址，自动切回普通 HTTP，避免卡在 CAS 连接上。`HF_XET_HIGH_PERFORMANCE=1` 只在用户明确打开极限模式时设置，默认不拉满 CPU / 网络。
- 下载完成后写 `.workbench-downloaded` 标记，记录 repo、revision、endpoint、是否交叉校验、文件数与字节数；半截目录不会再被当成完整模型。
- 模型页新增「核对版本」：拿本地标记里的 revision 与当前源站比对，源站已更新就明确提示重新下载。
- 下载进度、取消、删除副本、半截清理继续走原有任务面板；磁盘不足在下载前就会拦下。

### GGUF 下载统一走分段下载器（P 组）

- `llama.download_model()` 不再自己写单流 `httpx` 下载，统一接入 `downloader`：Range 探测、2–8 段并发、动态并发回退、429 / 503 退避、暂停 / 继续 / 取消、任务落盘和崩溃恢复。
- 读取 `ETag` / `x-linked-etag`，只有 64 位十六进制（可带 `sha256:` 前缀）才当作 SHA-256；MD5 和弱 ETag 不冒充校验值。
- 断点续传时如果源文件 ETag 或总大小变化，直接丢弃旧分段重下，绝不把两个版本拼成一个文件。
- 下载完成按大小 + SHA-256 校验，不符就删除临时文件、不落盘、不标记成功；失败原因原样回传界面。

### L 组：CPU 温度与 DXGI 预算说明

- Windows 上 `psutil` 读不到温度时，用 ACPI 热区探针兜底（`MSAcpi_ThermalZoneTemperature`），30 秒刷新一次，只在监控页可见时起子进程；读到的值标注 `src=acpi`、置信度 medium，并说明“主板/机箱附近，不是核心温度”。
- 权限被拒绝时标 `permission_denied`，不填 0、不伪装成正常读数。
- DXGI 显存预算不可用时，性能页改为解释“这张显卡或驱动不提供 WDDM 2.0 显存预算（老卡常见），不是工作台故障；模型页按估算值显示”，不再只显示一个生硬的“不可用”。

### 英文界面

- 英文模型页的「能装进 …；日常对话建议 …」改为整句模板翻译，不再先按中文分号拆开导致半句中文残留；引擎状态、平台筛选、分类徽章、安装命令和教程提示也统一走 `tr()`。
- `boot.js` 在进后台前先等词表就绪，避免首屏由 `tr()` 拼出来的句子在词表未加载时仍是中文。

### 测试

- 新增 `tests/test_p_group_downloads.py`：ETag→SHA-256 只认 64 位十六进制、HF URL 固定 revision 与路径编码、镜像/官方 sha 一致与冲突分支、官方不可达时不谎称校验、完成标记读写。
- 遥测新增 ACPI 兜底与权限拒绝两条用例；全量 **1047 passed / 2 skipped**（约 3 分 46 秒）。
- 中英文词表静态 **3456 / 3456**、动态模板 **552 / 552**，英文控制台截图验收无中文残留。
- 真机下载：`hf-internal-testing/tiny-random-bert` 经 hf-mirror 下载 28,183,154 字节，23 秒完成；revision 固定为镜像 sha，`hf_xet` 在镜像下自动关闭，标记与「核对版本」均通过。

## 0.19.0.0 — 2026-12-05

节点代理不再只靠一枚共享令牌：每个节点一张自己的客户端证书，可单独吊销、轮换；浏览器继续走原来的 9100，不受影响。

### TLS / mTLS 独立入口（M4）

- 新增独立 mTLS 端口（默认 9101），只转发 `/api/cluster/agent/register|claim|heartbeat`。主端口 9100 继续给浏览器、OpenAI 兼容 API 和旧代理用，不需要给 Uvicorn 换证书，也不会因为客户端证书把网页登录挡在外面。
- 网关只认握手拿到的客户端证书：按 SHA-256 指纹查节点、核对吊销状态，再决定是否转发。主进程只信任带进程内随机代理密钥的请求，公网伪造 `X-Workbench-*` 头无效；节点一旦绑定证书，拿令牌走主端口也会被 401 拒绝。
- 首次开启自动生成本地 CA（10 年）、网关服务端证书（825 天，SAN 自动带本机回环 / 局域网地址）。CA 私钥 `600` 落盘，只用于签发节点证书。
- mTLS 配对的节点在管理员批准时签一张 365 天客户端证书，凭证明文只在 claim 响应里出现一次；数据库只存证书 PEM 和用 `secrets_store` 加密的私钥暂存，领走即清空。
- 节点表新增证书状态（指纹、签发 / 到期、是否吊销），每行可「换证书 / 吊销」。下载的 zip 含 `ca.pem`、`client.pem`、`client.key`、README 和 `node.json`；换证书后旧证书立即失效，代理覆盖文件并重启即可。
- 「强制所有代理节点带证书」是单独开关：默认关闭时，没证书的旧节点继续用令牌上报，不会升级后集体掉线；打开后只凭令牌的节点会收到明确提示。
- 控制台「算力」页新增「节点安全（TLS / 证书）」面板：启停入口、改端口、下载 CA、看 CA 指纹和已签发 / 吊销数量；节点状态里直接显示「证书 指纹前 12 位」「仅令牌」「已吊销 / 已过期」。
- 生成配对命令时，开启 mTLS 会自动改成 `https://<控制台IP>:9101` 并带上 `--ca ca.pem`，不用用户自己拼。

### 代理端 0.19.0.0

- 新增 `--ca`、`--tls-dir`：https 控制台先校验证书链；配对成功后把 `ca.pem / client.pem / client.key` 存进 tls 目录，令牌文件记录路径，下次启动直接带证书心跳。
- 证书被吊销 / 不匹配时不再误删令牌文件，而是提示去控制台重新下载证书；只有真正的令牌失效才清令牌重配对。

### 测试

- 新增 `tests/test_cluster_mtls.py`：mTLS 配对签发证书、claim 只给一次私钥、绑定后主端口令牌不可绕过、吊销后拒绝、重新签发换指纹、强制模式拦截纯令牌节点、zip 内容、代理密钥头校验。
- 真实链路已跑通：独立 Uvicorn + 9101 TLS 网关，TLS 配对 → 批准 → claim 证书 → 带证书心跳 200；同令牌走 9100 返回 401；吊销后带证书心跳 403。代理脚本 `--once` 也完成过同样的配对、存证书和首次上报。
- 全量 **1039 passed / 2 skipped**，中英文词表静态 3449/3449、动态 553/553。

## 0.18.0.0 — 2026-12-05

算力页看得到整组机器的资源，副本池也把「哪份副本能用、哪份已跑满」说清楚了。

### 集群资源总览（M14）

- `cluster.resource_summary()` 只合计**在线且真的上报了遥测**的节点：汇总在线上报台数、CPU 平均、内存已用/总量、显卡块数、显存已用/总量。
- 手工填地址、没有 CPU / 内存数据的节点不按 0 计入，避免把平均值拉低；离线节点保留的最后一帧遥测已经过期，也不计入。
- 「算力」页节点卡片下方新增资源条，明确标注「只合计在线且上报遥测的节点，不含本机单机资源」；没有对应数据的项直接不显示，不写「0 块 / 0 B」冒充。
- `/api/admin/cluster` 的 `stats.resources` 对外提供同一份汇总。

### 副本池语义收口（M9）

- 池列表为每个成员补 `available`、`cooling_seconds`、`maintenance`、`has_agent`；池级补 `replicas`、`available`、`degraded`。只有「成员启用 + 节点启用 + 在线 + 非维护 + 不在冷却」才算可用副本。
- 控制台池名下方统一显示「副本 M/N 可用」；降级时悬停说明「有副本暂不可用，请求只会派给可用副本」，全部可用时悬停说明「所有副本都可用」。成员徽标按可用状态着色，标题里带当前并发 / 上限。
- 调度新增一层过滤：只要还有没跑满的副本，就不把新请求排到已满的副本；所有副本都满时才保留它们，让请求按并发上限排队，而不是直接报「没有节点」。
- 池接口返回前剔除 `token_hash`、`cooldown_until`、`fail_count`、`node_enabled` 等内部字段，不把节点令牌哈希带到前端。
- 新增 3 条测试：资源汇总忽略离线 / 空遥测、三副本轮询各接一次、维护副本不计入可用且跑满副本在有闲置副本时被跳过。全量 **1034 passed / 2 skipped**。
- 顺带修了英文界面的三处漏译 / 误译：`显存` 由 `Memory` 改成 `VRAM`、GPU 数量不再显示成 `GPU 1 GPUs`、节点「未读取到模型」补上 `No models reported`。
- 中英文词表补齐新增动态文案，静态 3433/3433、动态 541/541，英文界面无中文。

## 0.17.0.2 — 2026-12-05

断流重试只认「用户已经看到内容」，不再把角色包当成已输出。

- 以前 OpenAI 兼容流的第一包只有 `role`，屏幕还是空的；节点这时掉线，工作台会以为已经输出过，直接报错，不再换备用副本。现在按 SSE 内容判定：正文、思考（`reasoning_content`）、工具调用、切换提示出现后才算「已输出」，此前的空包、usage 收尾、`finish_reason` 都不算。
- 同一判定同时用于网页聊天（`/api/chat/stream`）和 OpenAI 兼容 API（`/v1/chat/completions`）的算力池路径：未输出时换节点重试，已输出时保留半句并明确报错，避免同一段回答被写两遍。
- 顺手修了 `openai_api.py` 里局部变量 `upstream` 遮蔽模块名的问题：节点请求体改名 `node_payload`，SSE 判定统一走 `backend/services/upstream.py` 的 `sse_has_visible_output()`。
- 新增 `tests/test_pool_retry_stage.py`：模拟「只回 role 就断流」与「吐了内容再断流」两种节点，覆盖网页聊天和 API 两条链路；全量 **1031 passed / 2 skipped**。

## 0.17.0.1 — 2026-12-05

老显卡的利用率不再只能写「不支持」：驱动不给的数字，用系统自己的 GPU 计数器补上。

- `nvidia-smi` 对 utilization 返回 `[N/A]`（如 GTX 650 + 456 驱动）时，单卡机器改读 Windows「GPU 引擎」计数器（任务管理器同一来源）：纯 ctypes 调 PDH，`PdhAddEnglishCounterW` 在中文系统上也认英文计数器名，两次采样间隔 0.45 秒，取各引擎里最忙的一个。
- 估算值和驱动直读分开标：界面显示 `≈31%`，悬停说明「驱动读不到利用率，这里按系统 GPU 计数器估算」；读不到仍写「利用率不支持」，不冒充 0%。
- 多卡机器分不清计数器属于哪张卡（LUID 与卡序不对应），不硬套，保留「不支持」，避免把 A 卡的占用写到 B 卡头上。
- 代理端版本 0.17.0.1；本机实测 GTX 650 能拿到 2.8%，单次采集约 1.2 秒。
- 测试仍为 **1027 passed / 2 skipped**；`test_cluster_agent.py` 补了「系统计数器也拿不到时标读不到」和「补到值标 pdh 来源」两段断言。

## 0.17.0.0 — 2026-12-05

多机集群补上 Node Agent：另一台机器跑一条命令接进来，CPU / 内存 / 显卡自动上报。

### 节点代理（M2 / M3 / M6 / M7）

- 新增 `agent/workbench_agent.py`：单文件、只用标准库的代理。它**只往外连**控制台，不监听端口、不执行远程命令、不读写控制台数据目录；装了 `psutil` 能看 CPU / 内存，有 `nvidia-smi` 能看显卡，都没有也不影响心跳。
- 加入流程改成「短时配对码 + 人工批准」：控制台生成 6 位码（10 分钟、一次性、按来源 IP 限流），代理带码注册后落一条 `pending` 节点，管理员在「算力」页点批准，代理 3 秒内轮询领到令牌并存到本机，重启不用再配对。
- 令牌安全：库里只存 `sha256`；代理还没来领之前用可逆加密暂存，领走立即清空。心跳带 Bearer 令牌，令牌不对一律 401，不泄露节点信息。
- 状态以心跳为准：代理节点不再用 `/v1/models` 探测判活（省掉关机节点每 5 分钟一次 8 秒超时），90 秒没心跳记离线并写明原因。
- 遥测：节点表直接显示 CPU 占用、内存已用/总量、第一块显卡利用率与显存、心跳距今多久；数值做了范围收紧，异常输入不会把页面搞崩。
- 老显卡（如 GTX 650 + 456 驱动）的利用率返回 `[N/A]` 时不再整张卡丢掉：显存和温度照报，界面写「利用率不支持」而不是假装 0%。
- 维护态：节点可一键「维护」，维护中不参与调度、心跳照收但状态不会被改回在线，恢复后按最近心跳回到在线/离线；进入维护时写的备注会在恢复时自动清掉，不会一直挂着「维护中，暂不接活」。

### 控制台

- 「算力」页新增「节点代理（自动上报）」面板：生成配对码、给出可直接复制的启动命令、列出待批准机器（批准 / 拒绝），有待批准时每 15 秒自动刷新一次。
- 节点表新增「维护 / 恢复」按钮、代理版本徽标与遥测行；状态徽标补上「维护中」「等批准」。
- 节点表加宽列宽，机器名和地址不再被挤成一列一个字；卡片上的台数改成纯数字，避免英文出现 “1 machines”。
- 切换界面语言后整页重载：整页翻译是「中文原文 → 译文」的单向替换，切回中文时原句已经找不回来，不重载会留下半中半英。
- 英文词表补齐节点代理相关文案（约 30 条），英文界面不再夹中文；代理/配对命令里的中文占位也给出英文写法。

### 测试

- 新增 `tests/test_cluster_agent.py` 7 条：配对码一次性与限流、注册 → 批准 → 领令牌、库里只存哈希、心跳写入遥测与状态、维护态不被心跳改回在线且调度跳过、超时无心跳记离线、代理节点不进 HTTP 探测、老显卡 `[N/A]` 利用率仍保留显卡。
- 全量回归 **1027 passed / 2 skipped**，中英文词表检查 100%（静态 3431 条、动态 539 条）。

## 0.16.1.0 — 2026-12-05

把剩下的「每 30 秒一轮」改成事件驱动，后台真闲下来了。

- 本机平台检测（`platform_deploy.detect`）缓存从 30 秒改成 10 分钟，只在安装 / 卸载 / 启停后由 `invalidate_detect()` 显式失效，不再按时钟重扫 PATH。
- 引擎版本号按可执行文件缓存：`_cached_version()` 用 `(路径, mtime, 大小)` 做键，文件没变就不起 `--version` 子进程；重装换了文件才重问。
- `invalidate_detect()` 连 `_WHICH_CACHE`（PATH 查找结果）一起清空，装完立刻能查到新装的命令。
- 顺带修掉三处「每 10 秒重算」：`engines.status()` 的装没装检测缓存 5 分钟、`load_config()` 按 1 秒缓存、`/api/models` 的探测上下文缓存 25 秒并把序列化换成 `json.dumps`（该接口 CPU 0.11–0.20s → 0.06–0.08s）；模型页轮询改成有任务 2 秒、闲着 30 秒。
- 实测：空闲 5 分钟单核 **1.64% → 0.24%**（整机 0.029%），最小化 1.71% → 0.21%，监控页 2.52% → 0.33%，模型页开着（30 秒刷新）0.94%。
- 新增 4 条回归测试（检测 TTL ≥ 300 且失效时清 PATH 缓存、版本按文件缓存只跑一次子进程、引擎清单缓存与失效、配置缓存保存后立即可见）。

## 0.16.0.0 — 2026-12-05

这个版本把「性能预算」这件事做实：先量，再逐条修，最后给出可复现的对照报告。

### 空闲 CPU 从 4.83% 降到 1.64%（单核口径）

上一版首次实测发现后台空闲偏高，用 py-spy 逐线程采样后定位并修掉三处真实浪费：

- `logbus` 批处理 worker 在队列空时每 20ms 空转一圈，改为直接等队列（`asyncio.wait_for`），不再空转。
- 探测本机/局域网平台时每次都新建 `httpx.AsyncClient`；Windows 上新建客户端会重新加载系统证书库，单次几百毫秒。新增 `backend/services/probe_http.py`：明文 `http://` 地址不建 SSL 上下文，`https` 仍走证书校验。集群节点探测同时加退避：在线 30 秒一探，离线或冷却中的节点 5 分钟一探。
- `hardware.profile()` 每次都会起一次 `nvidia-smi` 子进程枚举显卡；现在型号类信息（显卡、CPU、指令集）缓存 5 分钟，内存与磁盘占用仍每次现取，界面上不会看到过期容量。

同一口径复测：空闲 1.64%（整机 0.20%）、监控页可见 2.52%（整机 0.32%）、最小化 1.71%（整机 0.21%），常驻内存 80.9–87.9MB，均在预算内。

### 新增「工作台自身」指标

性能页多一行：控制服务自己的 CPU、内存（Private / RSS）、线程数与当前采样间隔，数据来自 `GET /api/admin/telemetry/self`，和预算页口径一致，方便用户当场对账。监控页可见时轮询间隔 2 秒。

### 测量工具与报告

- `scripts/perf_budget.py`：按监听端口找服务进程树，排除 Ollama / llama.cpp 等推理引擎与 conhost，逐秒采样，输出单核/整机 CPU 均值、p95、峰值与内存。
- `scripts/infer_bench.py`：固定提示词与 `num_predict`，测流式首字（TTFT）与生成 TPS。
- `scripts/perf_report.py`：汇总五份 JSON 生成 `docs/performance-report.md`。
- 报告结论：开监控页对 TPS 的影响为 -0.1%（TTFT 无变化），在噪声范围内。

### 测试

- 新增 `tests/test_probe_perf.py`：明文探测不建 SSL 上下文、https 仍校验、离线节点退避规则、型号缓存只扫一次。
- 新增 `test_self_usage_shape`：自身用量接口字段形状与两次调用行为。

## 0.15.0.0 — 2026-12-05

这个版本补两块底座：**实时硬件监控（L 组）** 和 **高速分段下载器（P 组）**，都配了新控制台页面。

### 硬件监控：读不到就说读不到，不拿 0 冒充

新增 `backend/services/telemetry.py` 与 `/api/admin/telemetry/{now,caps,series,activity}`：

- 每个采样值统一成 `{v, st, src, cf}`：值和状态一起返回，`st` 只会是 `ok / unsupported / permission_denied / stale / unavailable` 之一。驱动不支持的字段 `v` 为 `null`，界面上直说“设备不支持”，不会显示成 0。
- **自适应采样**：前台 1 秒、窗口可见 2 秒、最小化或无人看 15 秒；原始点保留 600 个，1 分钟 / 5 分钟两档聚合落 SQLite，重启后回读，所以历史曲线不会因为重启变空。
- **按能力探测显卡**：NVML 初始化时逐设备探 7 项（利用率 / 显存 / 温度 / 风扇 / 核心频率 / 显存频率 / 功耗），只把真能读的字段标成可用。本机 2×GTX 650（驱动 456.71）实测只有显存 / 温度 / 风扇能读，其余三项明确 `unsupported`。
- **DXGI 显存预算**放在独立子进程里跑（8 秒超时、15 秒缓存、只在监控页可见时执行），查询失败如实返回原因，不影响主进程。
- 新增控制台「性能」页：CPU / 内存 / 每块显卡的多色实时曲线，5 档时间范围，整机卡片（CPU、内存、网络上下行、磁盘读写与容量）与逐卡卡片（利用率、显存、温度、风扇、频率、功耗、共享显存上限），并在顶部标出采集通道各自的状态。

### 高速下载器：分段并发、断点续传、校验后再落地

新增 `backend/services/downloader.py` 与 `/api/admin/downloads`：

- 先探测（HEAD + `Range: bytes=0-0` 量 RTT / TTFB / 是否 206 / 总大小），支持分段且 ≥8MB 才切 2–8 段并发，否则老老实实单流；服务器中途不认 Range 会自动退回单流并记一条 note。
- 每个分段 6 次指数退避 + 抖动重试；遇到 429 / 503 计入压力值，实时把并发砍半，恢复后再加回来。
- 限速支持不限速 / 按测得带宽百分比 / 固定 MB/s 三档，令牌桶在分段写入处生效。
- 断点续传：任务与分段都落盘，进程重启后 `start()` 会把未完成任务接着跑；暂停保留已下载字节，取消则清理分段。
- 下载先写 `<目标>.part`，大小与 SHA-256 校验通过才改名落地；校验不过直接删文件并标记 `checksum_mismatch`。
- 来源支持直链、GitHub Release 资产、ModelScope、Hugging Face（`resolve/{rev}/{file}`）。
- 新增控制台「下载」页：四来源表单按类型显隐字段、文件名 / 目录 / SHA 可填、限速设置、任务列表（进度条、状态、速度、ETA、段数、重试、错误原因、暂停 / 继续 / 取消 / 删除）。

### 界面

- 网络与磁盘速率统一按 MB/s 显示（此前把字节/秒直接标成了 MB/s，差 6 个数量级）。
- 磁盘容量补上百分比与“已用 / 总量”。
- 显卡卡片标题、采集通道徽标拆成独立文本节点，不再粘成 `GPU0-GeForce GTX 650` 或半中半英。
- 曲线图例改成可翻译标签（CPU 占用 / 内存占用 / 显卡 N 利用率），不再直接显示 `cpu.usage` 这类内部键名。
- 两页文案中英文各补一轮，`console_i18n_coverage.py --strict` 静态 3411/3411、`console_i18n_templates.py check` 528/528 均 100%，英文界面无中文残留。

### 测试

新增 `tests/test_telemetry.py`（7 条）与 `tests/test_downloader.py`（8 条）：未知值不为 0、unsupported 原样透传、GPU 曲线别名、range 映射、采样间隔自适应、聚合跨桶落库与冷启动回读、能力清单形状；分段下载字节精确、SHA 不符删文件、服务器不支持 Range 退回单流、429 退避后完成、暂停再续传、取消清理分段、限速设置持久化、Provider URL 生成。

### 已知边界

- 本机 GTX 650 的 DXGI 显存预算查询恒返回 `DXGI_ERROR_INVALID_CALL`，页面显示“该系统不支持查询显存预算”；字段与探针已实现，换支持 WDDM 2.0 预算查询的驱动/显卡才能拿到真实数字。
- `hf_xet` 官方加速下载尚未接入，Hugging Face 目前走 `resolve` 直链的分段 HTTPS。


## 0.14.0.2 — 2026-12-05

### 修掉部署页上一条永远不退场的旧版本提示

`data/updates/status.json` 只在走一键更新时才会被重写。手工换代码（解压新版本、直接改 `VERSION`）
之后，文件里还留着上一次「已更新到 v0.13.0.7，页面即将自动刷新」的记录，部署页就一直挂着这条过期
提示，版本号还是旧的。

现在 `get_status()` 会核对记录里的 `to_version` 与当前 `VERSION`：对不上就按「什么都没发生」返回
（`state=idle`、不显示进度条），并打一个 `stale` 标记，方便排查。走正常更新流程的记录不受影响。

### 测试

新增两条用例：不同版本的 done 记录被丢弃、同版本的 done 记录保留。全量 **996 passed / 2 skipped**。

## 0.14.0.1 — 2026-12-05


### 英文界面收尾：把最后 6 处界面中文也清掉

- 各页顶部那块装饰性字母块（`backup-hero-mark`）原本写的是「人 / 组 / 告 / 帮 / 链」，虽然样式里已经
  隐藏，但仍在 DOM 里。改成 `MEM / TEAM / ANN / HELP / LINK`，形制和同页的 `AES`、`API`、`KB` 一致。
- **更新说明不整段搬中文**：部署页的更新面板原来直接显示 GitHub Release 正文，切到英文后会把整篇中文
  说明铺在页面上。现在英文界面下只显示版本号，说明区改为一句话加 Release 链接（说明本身仍用中文写在
  GitHub 上，要看点链接）。
- 实机 36 页签扫描：残留从 59 处降到 **54 处，界面文案 0 条**，其余全是用户数据（对话标题 `你是`、提问
  原话、上传文件名、工具入参 JSON、上游 429 原文）。

### 测试

全量 **994 passed / 2 skipped**（前端模板与词表未改动逻辑，只改了渲染内容）。

## 0.14.0.0 — 2026-12-05

### 英文界面正式放出：切到 English 后界面零中文

上一版把「整页词表 + 运行时替换」的机制搭了起来，但只翻了 3.4%，英文一直关着。这一版把控制台
36 个页签的文案全部翻完并放出 `en`，语言下拉现在有「简体中文 / English」两项，切过去不会再出现
半中半英。做法仍是词表驱动，没有把上千处渲染改写成 `t(key)`：

- **四层匹配**，从精确到宽松依次尝试：整句词表（4,247 条）→ 数字归一（`0 selected` 覆盖任意数字）→
  拼接模板词表（454 条，`已选 {} 个` 这类运行时拼出来的串）→ 片段词表（95 条，`GTX 650 ×2 · 独显 · 984MB`
  这种「英文 + 中文小标签」）。前一层命中就不走下一层，性能不受影响。
- **模板捕获组内再翻一次**：`当前页面：{} · 打开页面导航` 这类「模板套界面词」的串，先把 `{}` 里的中文
  单独译掉再回填，否则整句永远查不到。
- **用户数据保护**：会话标题、提问正文、文件名所在容器（`.req-conv-title` / `.msg-text` / `.file-name` 等）
  只走整句精确匹配，模板层和片段层不许进去改字，避免把用户自己写的话翻花。
- **模型的「推荐」标签**：模型页平台下拉改成 `Ollama (Recommended)`，不再残留中文后缀。

### 验收

真机 headless Chrome 逐页签扫描（36 个页签，文本节点 + `title` / `placeholder` / `aria-label` / `alt`），
中文从 1,214 处降到 **59 处**，其中 **0 条是界面文案**：

- 6 条是头像首字和会话标题截断（`人` / `组` / `帮` / `链` / `告` / `你是`），来自用户自己的昵称和对话；
- 17 条是用户数据：对话标题、用户提问原话、上传的文件名、工具入参 JSON、上游 429 的原始报错。

字体、排版、按钮宽度与中文模式一致；控制台无 JS 报错；`/api/i18n/locales` 在 `en` 下下发
`dict=4247 / tpl=454 / parts=95`，切回 `zh-CN` 三张表都为空（零开销）。

### 测试

契约测试补了片段层与用户数据保护：`parts>50`、`parts` 键值 `#` 数配平、译文不含中文、默认语言不下发
`parts`、前端 `compileParts` / `applyParts` 接线。全量 **994 passed / 2 skipped**。

## 0.13.0.8 — 2026-12-04

### 英文界面：把「整页翻译」的机制搭起来（还没放出英文）

控制台的文案绝大多数直接写在 HTML / JS 里（3,545 条静态文案，另有 532 条带 `${}` 的运行时拼接），
靠手写 `data-i18n` 一个个迁移不现实。这一版换了做法：

- **词表下发**：`backend/console/i18n/en.json` 存「中文原文 → 英文」，随 `/api/i18n/locales` 一起给前端；默认语言下不发，前端零开销。
- **运行时整页替换**：`shared/i18n.js` 遍历文本节点和 `title` / `placeholder` / `aria-label` / `alt`，按原文查表换掉；`script` / `style` / `code` / `pre` / `textarea` 和可编辑区域跳过，避免破坏复制和编辑。动态渲染出来的中文用 `MutationObserver` 攒一帧再翻，表格批量渲染也不会卡。
- **放出闸门**：新增 `scripts/console_i18n_coverage.py`，按与前端一致的统计口径算出覆盖率，`--strict` 有缺译就退出码 1；配套测试断言「`en` 出现在 `READY_LOCALES` 的前提是缺译数为 0」，杜绝再出现半中半英。
- **第一批词表**：外壳（顶栏、左侧导航、命令面板）加概览页，121 条，比如 `概览 → Overview`、`调用观测 · 混合路由 · 本地部署 → Observability · Hybrid routing · On-premise`。
- **英文仍然不放出**：全局覆盖率 3.4%，远不到能切的程度。语言下拉现在只有「简体中文」，切 `en` 依旧返回 400 并说明原因。后续按页补词表，覆盖到 100% 再把 `en` 加进 `READY_LOCALES`，届时不改一行渲染代码。

### 顺手修掉诊断探针的 GBK 解码

DXGI 探针和 `vulkaninfo` 的输出/报错没有指定编码，在 UTF-8 模式的 Python 下用 `text=True` 会在 reader 线程抛 `UnicodeDecodeError`，探针结果被吞掉。改成按字节收、用 `decode_console()` 依次尝试 UTF-8 与本地代码页。

### 发布纪律

README 写清：小版本只打 `v<版本号>` 的 Tag，不建 Release；只有大版本（`x.y.0.0`）才发 Release。更新链路本来就同时读 Releases 和 Tags，小版本照样能一键更新，Releases 页面不再被补丁版刷屏。

### 验收

全量 **985 passed / 2 skipped**（约 3 分钟）；`python scripts/console_i18n_coverage.py` 输出 3,545 条静态文案 / 121 条已译 / 3.4%，`--strict` 退出码 1（即英文继续关着）。

## 0.13.0.7 — 2026-12-04

### 根目录多了一个「双击就能更新 / 恢复」的文件

以前更新只有一条路：先打开控制台登录管理员，再点顶栏的更新按钮。服务本身起不来、或者只是想退回上一版时，这条路走不通。现在根目录直接放了三个入口，双击就行：

- **`update.bat`（Windows）/ `update.command`（macOS 双击）/ `update.sh`（Linux、macOS 终端）**：打开一个小菜单——`1` 检查并更新到最新版本，`2` 回滚到更新前的代码备份，`3` 看看有哪些可回滚的备份，直接回车就是 `1`。窗口只在双击（不带参数）时停住让你看结果，被脚本调用时跑完即退。
- **全过程有进度**：`[██████··] 42% 正在下载更新包 5.1/12.4 MB`，替换文件、重启服务、健康检查都逐条写出来，不再对着黑屏等。
- **复用控制台那套链路**，没有第二套实现：检查同时读 Release 与 Tag、更新前把程序代码压成 `data/updates/backups` 里的 zip、执行器脱离服务进程树去停服务换代码、新版本健康检查不过自动回滚旧代码再启动。`data / models / platforms / .venv` 一律不动。
- **回滚也能手动触发**：菜单 `2` 会先列出所有备份让你按编号挑（回车=最新），告诉你退到哪一版、跨度差多少，确认后才动手。本机现存备份是 0.10.1.x 时代留下的，所以备份版本和当前差到次版本号时要求手打 `yes` 才执行，不会被误点退掉整批功能。找不到备份时直接说明「只有成功走过一次更新才会留下快照」，不会假装成功。
- **命令行同样可用**：`update.bat --auto` 无人值守（有新版本就装，没有就退出 0），`update.bat --restore` 直接回滚，`update.bat --list` 只列备份，方便做成计划任务。
- **不会误报失败**：Windows 上执行器由 WMI 创建，刚起来那一两秒查 PID 可能查不到。以前一查到「进程不在」就把状态改成「上次更新已中断」，可真实更新还在跑，界面和终端却报失败。现在给 30 秒宽限，终端这边遇到这种结论会再等 3 秒复查，真在跑就继续跟进度。
- 版本号、数据、模型不受影响；容器部署会明确拒绝在容器内替换代码，提示去宿主机重建。

### 验收

- 新增 25 例（菜单默认项与回滚分支、按编号挑备份、跨大版本回滚必须手打 `yes`、备份列表空/非空、已是最新、更新成功、失败带自动回滚提示、回滚确认与取消、未知备份名、容器拒绝、参数解析、进度条文案、三个入口文件存在且调到同一个 CLI、`update.bat` 的 UTF-8 与 pause、执行器 PID 宽限与误报复查、完成后的版本号以健康检查为准）。全量 **981 passed / 2 skipped**（约 3 分钟）。
- 现场冒烟：在部署目录执行 `update.bat --auto`，真实查询 GitHub 返回「最新版本 v0.13.0.6 / 已经是最新版本」，`--list` 在无备份时给出说明，退出码 0。

## 0.13.0.6 — 2026-12-04

### 界面语言只放出翻完的，别再出现「顶栏英文、正文中文」

现象：把界面语言切成 English 后，控制台顶栏和左侧导航变成英文（`Admin Console`、`Overview`、`Refresh`、`Sign out`），正文却还是中文，比全中文更难看懂。

- **根因**：`app_locale` 曾被切成 `en`，但英文目录只有 12 个键（顶栏、概览、知识库、检索存储这些），控制台其余几百条文案仍写死在中文里。目录是「骨架阶段」的最小集合，切过去必然是半中半英。
- **不再暴露未就绪的语言**：`i18n.READY_LOCALES` 只放 `zh-CN`，语言下拉框只列翻完的语言；切到 `en` 会被明确拒绝并说明「这个语言的界面文案还没翻完」，不再给一个半成品界面。
- **老配置自动回正**：`current_locale()` 发现配置里留着未就绪的语言（早期切过 `en`）时直接按默认中文渲染，不用手动改配置。
- 英文目录本身保留，翻完把 `en` 加进 `READY_LOCALES` 即可放出。

### 顺手修掉日志里那条 UTF-8 解码 traceback

中文 Windows 上 `schtasks`、`wmic` 这类工具吐 GBK，而本机 Python 跑在 UTF-8 模式（`sys.flags.utf8_mode == 1`），`subprocess.run(..., text=True)` 会在 reader 线程里抛 `UnicodeDecodeError`，输出被吞、stderr 留一段没人处理的 traceback。新增 `proc_text.decode_console()`：先按 UTF-8 解，失败再按 `mbcs`（Windows 本地代码页）解，最后兜底替换；`hardware._run()` 与 `autostart._run()` 改走它。请求本来就不会失败，这次是让日志干净、输出不再丢。

### 验收

- 新增 3 例：未就绪语言不列出且配置回正、切换被拒、GBK/UTF-8/空/坏字节四种解码。全量 **956 passed / 2 skipped**。
- 现场验收：控制台语言下拉只剩「简体中文」，`/api/i18n/locales` 的 `current` 为 `zh-CN`，顶栏与导航全中文。
## 0.13.0.5 — 2026-12-04

### 三处「要有机器才能验」的能力，先把口径和代码补齐

手头没有可用 N 卡 / 核显机 / mac，这一批不假装验证过真机，而是把**能落地的判定与降级**写完，真机到手时直接生效：

- **运行时设备枚举**：`llama.runtime_devices()` 从本轮启动日志里读 llama.cpp 自己打印的设备清单（Vulkan / CUDA / SYCL / Metal 的「found N devices」与逐行设备名、`uma` 标记），状态接口带 `devices`，诊断 GPU 分组新增「运行时设备」行（引擎没跑时也留一行写「本地 llama.cpp 未运行」，不留空位）。日志里没有枚举就明写「运行日志里没有设备枚举」，不按显卡型号补齐。
- **mac 统一内存口径**：Apple Silicon 单独成为 `kind=unified`，不再被当成独显。预算固定取「总内存 × 0.6」，且不再二次扣 `vram_reserve_gb`（否则 16G 机器凭空少 1G）；预算给 Metal，给 CUDA/Vulkan 一律 false。无头环境 `system_profiler` 不给显卡时，按内存补一块统一内存设备，并标 `ram-estimate`。
- **Ollama 设备策略**：新增 `engine_device_env()`，把 `gpu_policy` / `gpu_device` 翻成 Ollama 认的环境变量——CPU 模式发 `OLLAMA_LLM_LIBRARY=cpu` + `CUDA_VISIBLE_DEVICES=-1`；指定某块 NVIDIA 卡时按 NVIDIA 自己的序号发 `CUDA_VISIBLE_DEVICES`（我们的 `gpu2` 可能是第二块 N 卡，序号要单独数）。启动成功的消息会带上「已按 GPU 策略限制为纯 CPU」或「只暴露 GPU 1」。非 NVIDIA、索引越界一律不接管，不瞎指。
- LM Studio 仍不接管设备选择：它没有稳定的按请求选卡接口，界面与文档都写清楚，留给后续。

### 验收与边界

- 新增 9 例：统一内存的设备类型/预算/不重复扣预留、`plan` 在统一内存上走 Metal、运行时设备解析（Vulkan 双卡含 `uma`、CUDA 单卡、无枚举返回空）、状态带 `devices`、Ollama 的 CPU 策略与 NVIDIA 序号映射、非 NVIDIA 不接管。全量 **954 passed / 2 skipped**。
- 本机只有两块不可用的 GTX 650，这一批的真机结论仍待硬件：设备枚举在真卡上会显示实际名字，本次只能证明「无证据时不乱写」。

## 0.13.0.4 — 2026-12-04

### 账本对账：按真正装载的层数记，进程没了就清，诊断顺序与装载一致

一轮只读核对把「界面说的」与「实际发生的」逐条对齐，修掉三处会让人误判显存占用的地方：

- **按实际层数登记**：装载成功后用「真正生效的层数 × 单层体积 + KV + 运行时」登记预留。降档后（例如规划 24 层、实际 12 层）账本金额随之变小，备注写实际层数；不再按计划值记账。
- **纯 CPU 回退不记账**：一路降到 0 层、实际跑在 CPU 上时返回 0，不再凭空登记一笔。
- **运行时自陈 CPU 也不记账**：进程活着不等于用上了 GPU。启动成功后读一次运行时后端，日志里写着「找不到可用 GPU」就不登记，并在装载消息里说明。0.13.0.2 那次「运行时明确是纯 CPU、界面却显示已预留 743MB」正是这条，本机（Kepler + 老驱动）可复现。
- **孤儿预留自愈**：`status()` 发现进程已不在、却还挂着本模型的预留（任务管理器强杀 pythonw、llama-server 崩溃）时主动释放，诊断页刷新即归零，不用重启工作台。
- **诊断「装载优先」改用真实挑卡顺序**：`placement()` 返回 `ranking`，诊断直接照它渲染，并在每块卡后写出能放几层。此前诊断按「剩余预算占比」另算一套，两卡能力不同时会给出与真实装载相反的推荐。
- **`plan()` 形状统一**：`cpu` 策略、无设备分支也带 `per_layer_mb` / `runtime_mb` / `layers` / `candidates` / `ranking`，调用方不用分支判断。

### 文档

- 手写手册数字全部按实测重算：29 个 router 文件 / 34 个 APIRouter 对象 / 441 个装饰器级操作、真 app 373 条路径 / 454 个操作、80 个 service、121 个配置键、54 张业务表（`sqlite_master` 共 61 项，另含 `kb_fts` 与 5 张影子表、`sqlite_sequence`）。
- 附录 A–D 重写：A 补 `i18n` / `media` / `onboarding` / `plugins` / `update` 五行并刷新全部行数与端点数；B 从 46 个补到 80 个，职责列取自各模块 docstring 首句；C 按 54 张表逐张重新归组；D 换成 24 组、121 键。
- 新增 H.13 记录本批对账结论；H.12 里「诊断按空闲预算排序」改为「按 `placement().ranking`」，与实现一致。

### 验收

- 新增 5 例：降档按实际层数登记、纯 CPU 不登记、运行时自陈 CPU 不登记、孤儿预留释放、诊断排序与挑卡一致。全量 **945 passed / 2 skipped**。

## 0.13.0.3 — 2026-12-04

### 多卡挑卡：先看能放几层，再看谁已经占了

- **挑卡逻辑**：`gpu_memory.placement()` 对每块卡按「能放几层 → 已被占多少 → 设备固有顺序」打分，模型放不下整张卡时也挑能放最多层的卡，而不是默认第一张。
- **不塞满卡**：已被其它引擎预留的显存会从该卡预算里先扣掉，选卡时自然避开；改派时把原因写进计划（「选 gpu1（24/24 层）；gpu0 已占 7300MB，放不下更多层」），随装载提示一起显示。
- **指定设备照办**：配置里填了 `gpu_device` 就按指定卡规划，不再自动改派。
- **诊断可见**：多卡机器在 GPU 分组多一行「装载优先」，按当前空闲预算排出挑卡顺序。

### 边界（不夸口）

- llama.cpp 是单实例，同一时刻只能跑一个服务，本批不做「两张卡各跑一个模型」；做的是单模型挑哪块卡、以及不把模型塞进已被占满的卡。
- 挑卡结论在本机可验证（两卡同名 GTX 650 的真实预算），但真机 GPU 是否真能用仍取决于驱动，运行时后端判定照旧以日志为准。

### 验收

- 新增 2 例：空卡默认第一张 / 第一张占满后改投第二张并给原因 / 指定设备不改派；plan 透出候选与选卡理由。

## 0.13.0.2 — 2026-12-04

### 显存预留上界面：谁占了哪块卡，一眼看见

- **占用汇总**：`gpu_memory.usage(device_id)` 按设备合计预留，列出占用方、MB、备注，按金额倒序；同 owner 覆盖不叠加，停止后自动消失。
- **诊断页**：GPU 分组每块卡的明细后追加「已预留 xxxMB」，再逐条列出「预留 · 模型key」，写明设备、金额、占该卡预算比例与层数/后端备注；没有预留时明说「当前没有引擎登记预留」，不留空白。
- **本地状态行**：平台清单里 llama.cpp 条目带出 `reservation`，运行中且登记过预留时状态行追加「显存已预留 xxxMB」。
- **模型服务摘要**：llama.cpp 一行追加「已预留 x.x GB · gpu0 · 9 层 · vulkan」；没登记预留时不显示。
- **缓存一致**：装载 / 切换 / 卸载后主动失效部署页状态缓存，界面不再滞后 45 秒。

### 验收

- 新增 `test_usage_groups_by_device`（按设备合计、倒序、过滤、覆盖、释放归零）与 `test_diagnose_lists_gpu_reservation`（登记后诊断列出占用方与金额）；诊断分组断言补「预留行」。

## 0.13.0.1 — 2026-12-03

### 一键诊断补 GPU 设备与运行时后端

- `/api/admin/diagnose` 新增「GPU」分组：逐块列出设备类型（核显/独显）、专用显存、可用预算与探测到的后端；本地 llama.cpp 运行时再标明**实际后端**（纯 CPU / Vulkan / CUDA / SYCL / 未确认），运行时退回 CPU 时标关注并附原因。
- 前端诊断面板按分组通用渲染，无需改 JS；未检测到 GPU 时给「走纯 CPU」提示。
- 诊断不做后端设备枚举与驱动门槛判定，那部分仍留后续版本。

## 0.13.0.0 — 2026-12-03

### 显存预留接入 llama 引擎生命周期

- **装载占预算**：`gpu_memory.plan()` 透出估算的 GPU 占用（`need_gpu_mb` / `kv_mb`）；llama.cpp 装载成功后按 `owner=模型 key` 在目标设备上登记预留，避免同一笔显存被两个引擎各分一次。
- **停止 / 换模型释放**：`stop()` 释放该 owner 的预留；切换模型时先释放旧模型再登记新模型，同一 owner 重复装载覆盖不叠加。预留账本是进程内 dict，进程重启自动清空，不写库。
- **状态可对账**：`status()` 带出当前预留（设备、MB、备注）；预留登记失败不影响已起来的服务（best-effort）。

### 本批未做（仍留后续）

- NVIDIA CUDA 构建选择、mac 统一内存口径、Ollama/LM Studio 设备控制；真实后端设备枚举与驱动门槛探测。
- 多卡同时装载的调度仍未接。

### 验收

- 新增 `tests/test_p13_reserve.py` 3 例：plan 透出 GPU 预算；启动登记、停止释放；换模型释放旧 owner 并登记新 owner。

## 0.12.2.2 — 2026-12-03

### 运行时实际后端可见：不再把“计划用 Vulkan”当成“真在用 Vulkan”

- **日志判定实际后端**：`llama.runtime_backend()` 只认运行时自己写进 `llama.log` 的证据——明确报「no usable GPU found / compiled without GPU support / 层数被忽略」才判 **纯 CPU**；出现某后端初始化线索才标对应后端（CUDA/Vulkan/SYCL）；都没有就 `unknown`，绝不按 DXGI 探测到的能力反过来猜。判定只取最后一段启动记录，上一轮的旧警告不影响本轮。
- **状态与界面透传**：`llama.server.status()` 增加 `backend` / `backend_note`；平台清单 llama.cpp 条目带出这两个字段，运行时退回 CPU 时本地状态行与「模型服务」摘要都会写明「实际：纯 CPU」及原因，而不是挂着「VULKAN 版」的计划口径。
- **边界不变**：正向后端（CUDA/Vulkan/SYCL）的日志关键词在本机无可用 GPU 的机器上无法真机复核，命中不了就显示「后端未确认」；真实后端枚举与驱动门槛探测仍留 0.13。

### 验收

- 新增 6 例解析器单测：无 GPU 警告判 CPU、干净日志 unknown、空日志 unknown、多段日志只取本轮、Vulkan/CUDA 正向线索命中。

## 0.12.2.1 — 2026-12-03

### 真机冒烟收尾的两处界面修正

- llama.cpp 装好后，部署页不再残留「将安装：X 版」字样（已就绪状态只显示路径与版本）。
- 安装成功后不再挂着满格进度条，状态行已能说明「备用已就绪」，蓝条不再像还在下载。

### 真机冒烟记录（本机 GTX 650 / i7-3770 / 32GB）

- 真实安装链路跑通：自动选中 `llama-b12935-bin-win-vulkan-x64.zip`，下载解压落配置，`llama-server.exe` 在 Ivy Bridge 上正常启动（包内自带 ivybridge CPU 指令集运行时）。
- 加载复用的 Qwen2.5-0.5B GGUF：账本规划 9/24 层（vulkan，KV 96MB），命令行带 `-ngl 9`，`/health` 200，完成一轮对话补全。
- 已知边界：本机 Kepler 显卡 + 456.71 驱动的 Vulkan 运行时初始化不出可用 GPU，运行时把 `-ngl` 忽略、退回纯 CPU 推理（进程未退出，未触发降档重试）。真实 GPU 后端可用性探测列入 0.13。

## 0.12.2.0 — 2026-12-03

### llama.cpp 按能力挑构建，层数自己算，放不下自己退

- **构建矩阵**：`installer.asset_flavor()` 从资产名读后端，`resolve_build()` 决定装哪版——显式 `llama_build` 优先；`auto` 时 Intel 核显走 **SYCL**、NVIDIA/AMD 走 **Vulkan**、没卡走 **CPU**（CUDA 构建留 0.13，不拖 CUDART 体积）；`_pick_asset()` 按平台 + 架构 + 目标后端打分，cudart/rocm/hip/openvino/arm 一律降权，目标后端没有时退到 CPU 包而不是乱装。
- **层数不再写死 0**：`LlamaServer._plan_layers()` 启动前按设备账本算层数（`gpu_memory.plan`），`gpu_policy=cpu` 直接 0 层；显式 `gpu_layers>0` 仍优先，老配置行为不变。
- **失败自动降档**：`_layer_candidates()` 给出「全量 → 一半 → 0 层」序列，启动失败（进程退出/健康检查超时）自动降一档重试，最终退到纯 CPU 并把降档原因写进返回消息与状态，不再一次失败就放弃。
- **启动日志可对账**：`llama.log` 每次启动都记完整命令行（含 `-ngl`），出问题能直接看到这次到底给了几层。
- **控制台**：部署页 llama.cpp 一栏多一行「将安装：VULKAN 版（原因）」，装之前就知道会拿哪一版。

### 验收

- 全量 pytest：927 passed / 2 skipped（新增 `tests/test_p12_2_build.py` 21 例：后端识别、Vulkan/CPU/SYCL 选取、平台过滤、无目标后端退 CPU、auto 跟随设备、层数降档序列、CPU 策略、显式层数优先、启动命令含 `-ngl`）。
- 顺手修：审计写库失败不再连累模型启动（之前 audit 表异常会让加载直接抛错）。

## 0.12.1.0 — 2026-12-03

### 核显不再被当成“无显卡”，推荐与界面按真实分账说话

- **核显进推荐口径**：`deploy_advice` 优先读 0.12.0 的设备账本；之前 `_vram_gb()` 显式过滤 `integrated`，机器只有 Intel/AMD 核显时界面直接写成“无独显”。现在核显单列：`gpu_shared` 标记 + `shared_vram_gb`（共享内存可用预算），分级文案改成“核显 ×× 与系统内存共用一笔预算”，警告里明确提示大模型会挤占可用内存；核显共享内存**不拿来冒充独立显存档位**，选型仍按内存线走。
- **账本优先、注册表兜底**：接口先挂设备账本再算推荐，`advice(prof)` 收到 `gpu_ledger` 时用它，没带账本的老调用方仍走旧注册表口径，行为不变。
- **控制台显存卡补第三段**：显存预算卡除“可用 / 专用还是共享”外，再列“系统可用内存”；同名同型号显卡合并成 `×N`，备注各块独立不合并。
- **本次装载计划卡**：显示计划设备名（独显/核显）、后端、层数与原因；当前模型不是本地 GGUF 时不显示。

### 验收

- 全量 pytest：906 passed / 2 skipped（`test_deploy_advice.py` 新增 3 例：核显账本被命名且不被过滤、独显账本预算驱动档位、无账本回退注册表口径）。

## 0.12.0.0 — 2026-12-03

### 先认清设备：核显不再被当成 CPU，显存预算不再被虚标

- **设备身份统一探测**：新增 `backend/services/inference_devices.py`，Windows 走随包发布的 `dxgi_probe.ps1`（DXGI/WDDM 真实预算），Linux 走 `vulkaninfo`，mac 复用 `system_profiler`；探针不可用时整体回退旧的注册表口径，绝不抛异常。
- **厂商按 PCI vendor id 判，不靠名字**：`0x10DE` NVIDIA / `0x1002` AMD / `0x8086` Intel / `0x106B` Apple，名字只作兜底；判不出来标 `unknown`，不猜。软件渲染器（Microsoft Basic Render Driver，vendor `0x1414`）直接过滤。
- **两块同型号显卡是两个设备**：按 LUID 区分，`scan()` 稳定排序后分配 `gpu0/gpu1`，顺序不会因为枚举顺序变化而漂。
- **核显识别修正**：专用显存为固件 carve-out、共享显存才是真预算的（Intel 核显 / AMD APU），判为 `integrated`；2GB 入门独显不会被误判成核显。
- **显存账本 `gpu_memory.ledger()`**：独显只计专用（LOCAL）预算，共享（NON_LOCAL）不参与"能放权重"；核显取 `min(共享预算, 系统可用内存 - 预留)`，因为那是同一笔钱；统一 ×0.9 安全系数，缺数据标 `estimate` 而不是 0。
- **预留账本**：`reserve / release / reserved_mb`（线程安全、同 owner 幂等覆盖），同一笔显存不会被两个引擎各算一次。
- **层数估算**：纯 struct 读 GGUF 头拿 `block_count / embedding_length / head_count(_kv)`，按预算算能放几层、KV 要多少、放不下就明确说走 CPU；读不到结构时按体积保守估并标 `estimate`。
- **接口**：`GET /api/system/hardware` 在原字段基础上新增 `devices` / `gpu_ledger` / `memory_telemetry` / `memory_warnings` / `gpu_plan`，老字段一个不少，前端老代码照常跑。
- **配置**：新增 `gpu_policy`（auto/gpu/cpu）、`gpu_device`、`vram_reserve_gb`、`llama_build`，默认值都等于现有行为，升级不改变启动参数。

### 控制台

- 部署页「本机配置」显卡卡改成按设备列（名称 · 独显/核显 · 显存），并新增「显存预算」卡（可用多少、专用还是共享、是实测还是估算）；有当前模型时多一张「本次装载计划」（后端 · 层数 · 原因）。

### 验收

- 全量 pytest：903 passed / 2 skipped（新增 `tests/test_p12_devices.py` 32 例：vendor_id 优先、核显/独显判定、同名多卡按 LUID、软件适配器过滤、探针失败回退、预算不加总、预留幂等、GGUF 解析、KV 随 ctx 增长、计划分支、接口向后兼容）。
- 实机：DXGI 探针在本机读到两块同名 GTX 650（专用 984MB / 共享 16364MB / LOCAL 预算 836MB / NON_LOCAL 15596MB），`scan()` 返回 `telemetry=dxgi` 与 `gpu0`、`gpu1`。

## 0.11.3.0 — 2026-12-02

### 视频 / 生图都能挂多条 API：按描述复杂度自动挑，失败自动换下一条

- **服务池**：`video_gen` / `image_gen` 的配置块从「单条」扩成 `services` 列表（每条有自己的 `provider` / `base_url` / `model` / `api_key` / 参数 / `enabled` / `priority`），最多 12 条，旧的单条配置自动折成一条 `svc-main`，不用手动迁移。
- **透明复杂度规则**：`complexity()` 给每条描述打分（视频：描述 ≥60 字 / 运镜叙事关键词（命中两个以上直接算复杂）/ 时长 ≥10 秒 / 长边 ≥1920；图片：描述 ≥40 字 / 关键词 / 长边 ≥2048），≥2 分判 `complex`，规则可解释、不猜。
- **自动调度**：`route()` 在 `auto` 模式下「简单描述先用免费/本地（ComfyUI / SD WebUI / 自定义工具），复杂描述先用按量付费（方舟 / OpenAI / 通用模板）」，同层按 `priority` 排序；也支持 `fixed` 固定用某一条，其余仍作兜底。
- **失败自动换下一条**：`generate()` 拆成调度层 + 单条执行 `_generate_one()`：按 `route()` 顺序逐条试，首个成功即返回，结果上带 `service`（实际用的哪条）与 `route`（为什么选它）；全失败把每条错误拼成一句给用户，不静默降级。显式传 `provider`（控制台试跑、工具直调）仍然只跑那一条。
- **每条独立 Key**：保存时「不传＝保持、传值＝覆盖、`api_key_clear`＝清除」逐条生效；控制台与接口只回「有没有 + 尾四位」。
- **接口**：`/api/media/config` 与 `/api/admin/image/config` 支持 `services` / `mode` / `fixed_id` 整池提交；新增 `POST /api/media/route/preview`（只解释「这次会用哪条」不生成）；`/api/media/video/test` 与探活接口透传 `service_id`，Key 留空时自动用该条已存的 Key。

### 控制台

- 生图 / 视频面板顶部各加「服务池」：一行一条（名称 / 类型 / 免费-付费 / Key 状态 / 启用开关 / ↑↓ / 删除），点名称即切到该条编辑，`+ 加一条服务` 从卡片挑类型。
- 调度区：`自动调度（按描述复杂度挑）` / `固定用 <下拉>` 两种，改完自动保存；输入画面描述后实时提示「这次会先用哪条、为什么」。

### 验收

- 全量 pytest：871 passed / 2 skipped（新增 `tests/test_p11_3_pool.py` 18 例：旧配置折叠、逐条 Key 掩码/保持/清除、复杂度规则、simple 走免费 / complex 走付费、fixed 置前仍兜底、停用跳过、失败自动换下一条、全失败汇总、显式 provider 直通、非法输入拒绝、条数上限、fixed 模式下顶层字段作用于指定那条）。
- 手工验收：控制台服务池增删改与上下移、调度切换、`route/preview` 预览、两条服务下试跑能与 mock 服务端到端出片。

## 0.11.2.0 — 2026-12-02

### 生图也对齐成一套统一入口（和视频同一套做法）

- **四张服务卡片**：`image_gen` 从三引擎扩到四种（`openai` OpenAI Images 兼容 / `comfyui` 本地工作流 / `sdwebui` SD WebUI / `custom` 自定义工具），每张带一句话说明、价格标签和三步引导，控制台点卡片就选好，不用记概念。
- **终于能填 Key 了**：原先 OpenAI 兼容分支完全不带鉴权，接中转站/官方一律 401；现在 `api_key` 存在本机配置，`/api/admin/image/config` 只回「有没有 + 尾四位」，保存留空＝保持，`api_key_clear` 才清除，试跑可带临时 Key 不落库。
- **测试连接**：新增 `POST /api/admin/image/probe`，OpenAI 兼容探 `/v1/models`、ComfyUI 探 `/system_stats`、SD WebUI 探 `/sdapi/v1/options`；200/401-403/404/405 分别给人话提示，自定义工具只查存在且启用。不出图、不烧额度。
- **ComfyUI 自定义工作流**：`workflow` 留空走内置文生图模板；粘「Save (API Format)」导出的 JSON 也可，占位符 `{{prompt}} {{negative}} {{width}} {{height}} {{steps}} {{ckpt}}`，保存前校验 JSON 合法性。
- **自定义工具出图**：`custom` 分支复用「自定义工具」登记过的 HTTP 工具，产出类型为图片的地址统一缓存到本机再返回。
- **配置落盘**：`image_gen` 早在 0.11.1.0 补进 `DEFAULTS` 白名单，本批起 Key 与工作流也一并持久化；`current()` 同时认整份 cfg 与 `save()` 返回的扁平配置。

### 控制台

- 「生图接口」面板与视频面板完全同构：服务卡片 → Key（password，留空＝不改，附获取入口）→ 高级折叠（尺寸 / 步数 / 超时 / ckpt / 反向提示词 / 自定义工具名 / ComfyUI 工作流，按所选服务自动显隐）→ 描述 + 保存 / 测试连接 / 试跑。

### 验收

- 全量 pytest：853 passed / 2 skipped（新增 `tests/test_p11_2_image.py` 19 例：预设完整性、Key 掩码与保留/清除、扁平配置、非法 provider、custom 必填工具、坏工作流拒绝、占位符替换、探活本地校验、接口面）。同步把旧断言 `id="imgProvider"` 改成 `id="imgPresets"`。
- 手工验收：控制台生图面板四卡片 + Key + 高级折叠、`/api/admin/image/config` 不回明文 Key、`/api/media/config` 的 image 段走 public、`/api/media/providers` 带 image presets。

## 0.11.1.0 — 2026-12-02

### 视频统一入口：一套 API 接五种服务
- **服务预设**：`video_gen` 从三 provider 扩到五种（`comfyui` 本地工作流 / `ark` 火山方舟·即梦 Seedance / `openai` 兼容接口 / `custom` 自定义工具 / `generic` 通用 HTTP 轮询）。每种都带一句话说明、价格标签和三步操作说明，控制台按卡片选，不用记概念。
- **新增方舟方言**：`POST {base}/api/v3/contents/generations/tasks` 提交、`GET .../tasks/{id}` 轮询，从 `content.video_url` 取片；模型 ID 不在代码里写死，缺了就明确提示去「模型广场」复制，不偷偷替换用户选的模型。
- **新增通用方言（高级）**：自填提交路径、轮询路径（`{{task_id}}`）和 JSON 请求体模板（`{{prompt}} {{size}} {{seconds}} {{model}} {{width}} {{height}}`），任何「提交任务 → 拿 id → 轮询」的服务都能接进来；没填模板时退化成最朴素的 `{prompt,model,size,seconds}`。
- **密钥管理**：视频 API Key 存在本机配置，`/api/media/config` 只回 `api_key_set` + 后四位；保存时留空即保持原 Key，`api_key_clear` 才是清除。试跑可以带临时 Key，不落库。
- **测试连接（不烧额度）**：新增 `POST /api/media/video/probe`，ComfyUI 探 `/system_stats`、OpenAI 兼容探 `/models`、方舟探 `/api/v3/models`，200/401/403/404/405 分别给人话提示；自定义工具只查是否存在且启用。
- **修复 0.11.0.0 隐藏缺陷**：`image_gen` / `video_gen` 的配置原先不会被 `save_config` 落盘（顶层 `DEFAULTS` 白名单里没有这两个键），重启即丢；本批补上 `image_gen` / `video_gen` / `media_tools` 三个白名单占位，配置现在真正持久化。
- **接口面**：`/api/media/providers` 带 `presets`；`GET /api/media/config` 直接给全预设清单。

### FFmpeg 工具层（转码 / 分段拼接 / 抽封面）
- 新增 `backend/services/video_tools.py`：按「配置指定 → `platforms/ffmpeg` → PATH」探测 ffmpeg；`probe()` 解析时长与分辨率、`thumbnail()` 抽帧做封面、`normalize()` 统一转 H.264 mp4、`concat()` 多段先规整再拼。
- **自动收口**：视频生成返回前走 `finalize()`——多段结果自动合并成一条 mp4，源容器不是 mp4（webm/mov 等）一律真转码成 H.264 mp4，`mime` 与文件名同步纠正成 `video/mp4` / `.mp4`，并抽一帧写进媒体条目的 `preview`（前端 `<video poster>` 直接生效）、回填准确时长。没装 FFmpeg 时安全降级，只在 `meta.needs_ffmpeg` 上标记，不影响出片。
- **一键安装**：`POST /api/media/ffmpeg/install` 后台下载（BtbN / gyan.dev 两个源，失败自动换），解压出 `ffmpeg.exe` 放到 `platforms/ffmpeg`；`GET /api/media/ffmpeg` 给出进度、版本、路径；装不上时提示手动放文件，`POST /api/media/ffmpeg/path` 可指定任意路径。
- **控制台新增「媒体工具」面板**：状态条（已就绪 / 安装进度 / 没检测到）、一键下载安装、重新检测、手动路径，装好后提示「多段自动合并」。

### 控制台与前端
- 「视频生成」面板重排为小白流程：① 选服务（卡片，带说明/价格/三步引导）→ ② 填 Key（password，标注「留空＝不改」，附获取入口）→ ③ 写描述、保存 / 测试连接 / 试跑；接口地址、分辨率、时长、帧率、超时、工作流、自定义工具、通用模板全部收进「高级设置」折叠，且按所选服务自动显隐。
- 用户端 `/视频` 弹窗保持三项（描述 / 时长 / 比例），不暴露任何服务概念。

### 验收
- 全量 pytest：834 passed / 2 skipped（新增 `tests/test_p11_1_video.py` 22 例：预设完整性、Key 掩码与保留/清除、ark 与 generic 请求体、探活本地校验、FFmpeg 解析与降级、接口面）。
- 手工验收：控制台视频面板（服务卡片 + Key + 高级折叠）、媒体工具面板（FFmpeg 状态）、接口 `/api/media/config` `/api/media/providers` `/api/media/ffmpeg` 全部 200，配置保存后重启仍在。
- 端到端（本地 mock 视频服务）：`provider=openai` 走 `/v1/videos` 提交 → 轮询 → 下载 webm 源，经 FFmpeg 收口后产出 `video.mp4`（`mime=video/mp4`、`duration=3.0`、`preview=.jpg`、`meta.converted=true`），素材库可预览可下载。

## 0.11.0.0 — 2026-12-02

### 统一媒体生成层（3.4.4 从「生图接口归一」扩到图片 / 视频 / 音频 / 文件）
- **媒体契约**：新增 `backend/services/media.py`，四类产出统一成 `{type,url,name,mime,size,duration,preview,asset_id,meta}`；本地落盘到 `data/media`，对外走 `/api/media/file/<hash>`，按类型设死上限（图片 12MB / 视频 512MB / 音频 64MB / 文件 256MB），文件名强制清洗防目录穿越；远程地址支持 `data:base64` 与流式下载。
- **任务状态机**：新增 `backend/services/gen_jobs.py`，`pending → running → succeeded/failed/cancelled`，带 `progress`/`stage`，按类型限并发（图片 4 / 视频 1 / 音频 3 / 文件 3），结束任务只保留 60 条；失败可重试，其余状态拒绝重试。
- **视频三引擎**：新增 `backend/services/video_gen.py`，支持 `openai`（`POST /v1/videos`，同步返地址或返任务 id 再轮询）、`comfyui`（工作流模板占位符 `{{prompt}} {{negative}} {{width}} {{height}} {{seconds}} {{fps}} {{seed}}`，提交 `/prompt` 后轮询 `/history`）、`custom`（复用同名自定义 HTTP 工具）。配置在控制台「视频生成」面板读写，数字项自动夹到合法区间。
- **语音双引擎**：Edge TTS 优先；被微软限流/断网（实测 403）时自动退到本机 Windows SAPI（`tts.synthesize_local`，走 `System.Speech`，出 16k wav），离线也能出声，产出同样落盘归档、计入素材库。音色按名字映射到本机已装的中文语音（Huihui / Yaoyao / Kangkang）。
- **自定义工具扩产出类型**：`custom_tools` 新增 `output_media`（text/image/video/audio/file/any），`collect_media()` 能从返回值里认出 mp4/webm/mov/mkv/m4v/mp3/wav/m4a/ogg/flac 并转成站内长期地址；内置模板补 `text_to_video`（默认停用）。
- **Agent 可主动生成**：新增 `generate_video` / `generate_audio` 两个函数工具（同步等结果、落盘归档），开关 `cfg["agent_tool_media"]` 默认开；自定义工具产出的媒体统一 `stabilize` 后入库，trace 里多一条 `media`。
- **前端 MediaCard**：新增 `frontend/media.js` + `media.css`，图片复用原放大预览、视频原生播放器加下载、音频播放器、文件卡片；生成中显示进度卡（1.5s 轮询 / 20 分钟上限），失败卡片可重试或删除。斜杠命令新增 `/视频`、`/语音` 打开轻量弹窗。
- **素材库**：新表 `media_assets`（迁移 034），控制台新增「素材库」面板：按类型/关键词/收藏筛选，缩略图预览、下载、收藏、删除（删库同时清磁盘文件）。
- **接口**：新增 `backend/routers/media.py`（`/api/media` 下 config / video / video/test / audio / jobs / jobs/{id} / retry / library / file / providers）。
- **错误码**：新增 7 个业务码（`media_job_not_found` `media_job_not_retryable` `media_asset_not_found` `media_file_not_found` `media_kind_unsupported` `video_config_invalid` `media_generate_failed`），业务码总数 202 → 209，目录 222。

### 验收
- 全量 pytest：811 passed / 2 skipped（新增 28 例，覆盖媒体契约、任务状态机、三 provider 纯函数、自定义工具产出识别、上述接口与错误码）。
- 三个随本批变化的旧断言已同步：`build_tools` 默认多两条媒体工具、迁移表最新号变为 34。

## 0.10.35.0 — 2026-12-02

### 错误契约收口（P2-E7）：剩余小路由全量换业务码
- `backend/errors.py` 再补 49 个业务码与中文标签：工作台自动化/定时任务/快捷按钮/分享 11 个，提示词资产 7 个，内网穿透 5 个，附件解析与附件 6 个，更新 4 个，数据库迁移 5 个，前台图标/算力池/独立引擎/密钥/插件/初始化/语言/Logo 11 个。
- 14 个小路由（`workbench` `prompts` `ops` `upload_admin` `update` `database` `front` `cluster` `engines` `apikeys` `plugins` `onboarding` `i18n` `branding`）约 85 处裸抛全部换成 `error(...业务码...)`；状态码与中文文案不变，这些文件不再直接抛 `HTTPException`（`models.py` 仍保留 2 处 detail 为 dict 的 `model_busy` 结构化抛错）。

### 验收
- 全量 pytest 通过（新增 9 例：14 路由无裸抛、49 个新码进目录且有标签、提示词/节点/密钥/插件/工作台分享/Logo/语言等接口实测 code）。

## 0.10.34.0 — 2026-12-02

### 错误契约续（P2-E7）：管理面与协作域
- `backend/errors.py` 再补 49 个业务码与中文标签：管理面 26 个（调用记录 / trace / 供应商 / 技能 / 联系人 / 品牌标识 / 敏感词 / 提示词 / 助手 / 工具 / MCP / 图像配置），协作域 23 个（字段校验、可见范围、公告级别、工单状态/优先级、智能体、小队、成员、公告、工单、分享）。
- `backend/routers/admin.py`（40 处）、`collab.py`（43 处）全部换成 `error(...业务码...)`；状态码与中文文案不变，两文件不再直接抛 `HTTPException`。

### 验收
- 774 passed / 2 skipped（新增 4 例：两路由无裸抛、49 个新码进目录且有标签、调用记录/trace/工具/MCP/小队/工单/分享等接口实测）。

## 0.10.33.0 — 2026-12-02

### 错误契约续（P2-E7）：系统设置 / 备份 / 部署平台 / 模型管理
- `backend/errors.py` 再补 28 个业务码与中文标签：系统域 12 个（日志不存在、设置项不合法、备份包生成失败、备份不存在、备份格式不合法、备份过大、开机自启失败、桌面图标失败、平台不认识、检索参数不合法、检索已关闭、检索失败），模型域 16 个（模型不存在、未下载、下载不完整、无下载源、引擎未就绪、下载失败、磁盘不足、取消不支持、本地部署关闭、独立引擎、启动失败、类型不支持、文件过大、下载/拉取中、副本仍在、删除副本失败）。
- `backend/routers/system.py`（37 处）、`models.py`（37 处裸抛，另保留 2 处 detail 为 dict 的 `model_busy` 结构化抛错）全部换成 `error(...业务码...)`；状态码与中文文案不变。

### 验收
- 770 passed / 2 skipped（新增 4 例：两路由无裸抛字符串、28 个新码进目录且有标签、未知日志/备份不存在/检索参数越界/平台不认识/模型不存在等接口实测）。

## 0.10.32.0 — 2026-12-02

### 错误契约续（P2-E7）：认证 / 登录方式配置 / 用户管理
- `backend/errors.py` 再补 32 个业务码与中文标签：登录注册 18 个（`system_not_initialized` / `already_initialized` / `auth_provider_unsupported` / `auth_provider_not_enabled` / `auth_provider_not_ready` / `auth_provider_config_incomplete` / `otp_channel_invalid` / `otp_send_failed` / `otp_code_invalid` / `otp_target_not_bound` / `otp_test_target_required` / `otp_test_failed` / `identity_already_bound` / `username_taken` / `password_unacceptable` / `password_incorrect` / `csrf_invalid`），用户与权限管理 14 个（用户组 / 管理员角色 / 部门 / 权限项 / 角色非法 / 最后一个管理员 / 自操作 / 重名 / 角色占用 / 默认角色等）。
- `backend/routers/auth.py`（32 处）、`auth_admin.py`（9 处）、`users.py`（32 处）全部换成 `error(...业务码...)`；状态码与中文文案不变，三个路由不再直接抛 `HTTPException`（`auth.py` 仅保留 `except HTTPException` 用于兼容第三方回调异常）。
- 初始化页不再只认文案：`session.js` 把响应 `code` 挂到错误对象上，初始化时若命中 `already_initialized`（并发打开、别人已建好管理员）自动切回登录态并刷新，不再让人对着「系统已完成初始化」反复试。

### 验收
- 766 passed / 2 skipped（新增 9 例：三路由无直接 HTTPException、32 个新码有标签且进目录、初始化重复调用与错密与旧密码错、第三方登录不支持与 OTP 渠道非法与通道未启用、登录方式保存/测试缺配置、建用户重名/非法角色/弱密码、禁用自己与删不存在用户、用户组与管理员角色重名/空权限/删除 404、前端按码切登录）。

## 0.10.31.0 — 2026-12-02

### 错误契约续（P2-E7）：资料库 / 长期记忆
- `backend/errors.py` 再补 7 个业务码：资料库 `library_doc_not_found` / `library_quota_exceeded` / `library_content_required` / `library_backup_invalid`，记忆 `memory_not_found` / `memory_content_required`，外加通用 `user_not_found`；标签与 `/api/v1/errors/codes` 同步。
- `backend/routers/library.py`（17 处）、`memory.py`（4 处）、`my_memory.py`（4 处）全部换成 `error(...业务码...)`；状态码与中文文案不变，三文件不再出现直接 `HTTPException`。
- 控制台按新码做了三处真实分支：资料详情取不到时（`library_doc_not_found`）关掉空面板、刷新列表并提示「这篇资料已经不在了」；手动加记忆内容太短（`memory_content_required`）在输入框下就地提示，不弹红 toast；删记忆发现已不存在（`memory_not_found`）时清掉确认态、刷新列表再提示。

### 验收
- 757 passed / 2 skipped（新增 10 例：三路由无 HTTPException、7 个新码有标签、资料详情/整理/删除 404、备份后缀与坏 JSON、资料正文为空与个人库配额、个人资料 404、记忆目标用户 404 与空内容、后台/个人删除记忆 404、前端三处按码分支）。

## 0.10.30.0 — 2026-12-02

### 错误契约收紧（P2-E7）：聊天 / 附件 / 知识库改用业务码
- `backend/errors.py` 新增 24 个业务码与中文标签（`/api/v1/errors/codes` 自动收录，`CODE_LABELS` 同步补全）：文件域 9 个（过大 / 类型不支持 / 空文件 / 格式不合要求 / 处理失败 / 不存在 / 已清理 / 已过期 / 图片不存在）、对话域 6 个（会话 / 消息不存在、消息角色不对、反馈对象不对、TTS 失败、音频不存在）、知识库域 9 个（文档不存在 / 篇数上限 / 正文提取失败 / 导入失败 / 正文为空 / 标题为空 / 备份不合法 / 段落不存在 / 向量模型不可用）。
- `backend/routers/chat.py`（13 处）、`files.py`（12 处）、`kb.py`（28 处）的 `HTTPException(detail=str)` 全部换成 `error(status, 原文案, 业务码)`：状态码和中文文案保持原样，`detail` 仍是字符串，老前端读法不破；`chat.py` 里 TTS 音频接口的 401 统一写 `unauthorized`。
- 控制台提示词页不再靠中文判断：`panels/prompts.js` 的 `String(e.message).includes("不存在")` 改成 `e.code === "not_found" || e.status === 404`（`shared/api.js` 本来就把响应里的 `code` 挂到 Error 上），改后端文案不会再把「提示词不存在」的空态打丢。
- `backend/errors.py` 文件头那句「338 处 HTTPException」改成不写死数字，避免再次过时。

### 验收
- 747 passed / 2 skipped（新增 12 例：三路由不再直接抛 HTTPException、24 个新码都有标签且无重复、catalog 输出带 label、error() 的 code/extra、会话 404、消息不存在与角色不对、反馈对象不对、空附件 / 附件不存在、工具图名不合法、KB 后缀 / 文档 404 / 重建需确认 / 备份不合法、个人库配额与空标题、前端按 code 分支）。

## 0.10.29.0 — 2026-12-02

### 插件收口：权限、诊断、来源可见
- 权限表新增 `plugins`（「插件扩展」），并把 `/api/admin/plugins` 全部子路径挂上去：以前任何受限管理员都能打开插件页（接口只校验了「是不是 admin」），现在必须被授予该模块才看得到页面、调得通接口；超级管理员不受影响。
- 控制台 `TAB_MODULES` 同步加 `plugins: "plugins"`，导航按权限隐藏插件页；没权限的角色即使手输 URL，接口也会返回 403 并说明缺哪个权限。
- 一键诊断新增「插件」组：总开关关着时报「关闭 + 扫到几个」；清单/入口有错时直接把出问题的插件 id 列出来并给「修好后重新扫描」的提示；正常启用时报「已加载 N/M 个」。
- 插件卡片补一行「位置：程序自带 / 数据目录 / 其他位置 · 目录名」（悬停可看完整路径），排查「到底扫的是哪份插件」不用再猜。
- 顺带修掉诊断页的两个老问题：① 页签没登记进 `TITLES`，点「诊断」会被 `switchTab` 退回概览，整页实际打不开（`#diagnose` 深链同样失效）；② 页面模块里用 `$()` 查 `diagRun` 拿到空值，「开始体检」按钮点了没反应，改成 `getElementById` 之后正常出结果（现在能看到新增的「插件」组）。

### 验收
- 735 passed / 2 skipped（新增 9 例：权限目录含 plugins 与路径映射、受限管理员无权限 403 且文案含「插件扩展」、有权限可读但不能顺带读用户管理、诊断有插件组、清单坏掉时诊断 fail 并点名、总开关关闭时诊断 ok 且不列具体插件、诊断页签登记、前端导航接线与来源标识）。

## 0.10.28.0 — 2026-12-02

### 插件化扩展骨架（P3-4）
- `backend/pipeline.py` 的三个钩子（`before_render` / `before_call` / `after_call`）从空壳变成真能用的扩展点：新增 `backend/services/plugins.py`，扫 `plugins/` 与数据目录 `plugins/` 两个位置，读 `plugin.json` 清单，用 `importlib` 从入口文件加载，把 `register(api)` 里声明的函数挂到对应阶段。
- 双重开关：`plugins_enabled`（默认关闭）+ `plugins_enabled_ids`（单独启用的 id 列表）。任一不满足就不 import 插件代码；停用后会把注册的 wrapper 从 hooks 列表里摘掉，提示词立刻恢复原样。
- 插件异常与超时只记进当轮 `ctx["hook_errors"]` 与该插件自己的 `last_error`（单次执行 2 秒上限），对话照常返回；`pipeline.run` 改为遍历 hooks 的副本，避免插件在运行中被停用时列表被改坏。
- `chat_run` 在 `before_call` 之后回读 `ctx["prompt"]`：插件改提示词现在真的生效，改过才重算 `prompt_hash`，没改保持原哈希，调用记录里能看出是否被改过。
- 接口：`GET /api/admin/plugins`（清单 + 钩子占用 + 超时值）、`POST /api/admin/plugins/refresh`（重扫）、`POST /api/admin/plugins/global`（总开关）、`PATCH /api/admin/plugins/{id}`（单个启停，未知 id 404）。启停与重扫都写审计。
- 控制台新增「插件」页：总开关、重新扫描、每个插件的说明/版本/声明的钩子/加载状态/最近错误与启停按钮，底部「钩子占用」按三个阶段显示当前挂了几个、分别是谁。
- 随版本带一个示例插件 `plugins/example-hello`（默认不启用）：启用后在回答末尾追加一句要点总结，用来现场验证「钩子真的接进了主链路」。同目录 `plugins/README.md` 写清清单字段与三个阶段能改什么。
- 明确不做：插件市场、在线安装、重型低代码；插件就是管理员自己放的本机代码，信任边界等同管理员，没有沙箱隔离。

### 验收
- 726 passed / 2 skipped（新增 15 例：示例清单可扫、非法 id / 缺入口 / 未知钩子报错、同 id 先扫到的优先、总开关关着时单个开关不生效、加载后钩子生效且提示词被改写、停用后钩子摘干净、装配抛错不留残钩、钩子异常被吞并记 last_error、慢钩子超时、钩子占用汇总、清单端点默认关闭、总开关与单个启停闭环、未知插件 404、未登录拒绝、重扫端点、chat_run 回读提示词、前端接线）。

## 0.10.27.0 — 2026-12-02

### 更新通道不再依赖 GitHub Release
- 以前检查更新只读 `/releases`，仓库里最后一个 Release 是 `v0.10.1.28`，所以即使代码已经推进到 0.10.26.0，控制台永远显示「已是最新」，别的机器也拿不到新版本。
- 现在同时读 Releases 与 Tags 两路并合并：同一个 tag 两边都有时以 Release 为准（保留更新说明），没建 Release 的 tag 也能直接更新；Tag 名必须是 `v<版本号>` 形式，非版本 tag（如 `backup-2026`）忽略。
- 下载地址仍是 `archive/refs/tags/<tag>.zip`，与是否发 Release 无关；解压后照旧校验包内 `backend/version.py` 的版本必须与 tag 一致，不一致直接拒绝，不会装错版本。
- 只有两路都取不到时才报错，错误信息里分别写 Release 与 Tag 的失败原因（限流、超时、直连与加速都不通）。
- 发版口径随之简化：`git tag -a vX.Y.Z.W && git push origin vX.Y.Z.W` 即完成发布；`gh release create` 变成可选，只用来附更新说明。README 与架构手册已同步。

### 验收
- 711 passed / 2 skipped（新增 8 例：Tag 伪 Release 结构、非版本 tag 过滤、Release 为空回落 Tag、同 tag 时 Release 优先、仅 Tag 时旧版本识别为可更新、同版本不算更新、两路都挂时错误信息、Release 接口挂掉仍走 Tag）。

## 0.10.26.0 — 2026-12-02

### 国际化骨架（P3-3）
- 新增 `backend/services/i18n.py`：消息目录、locale 归一化与回退链——目标 locale 缺译先回退中文基准，再回退 key 本身；默认 `zh-CN`，已登记 `en`。
- `GET /api/i18n/locales` 公开返回当前语言、可选清单与合并目录；`PATCH /api/i18n/admin/locale` 仅管理员可切换，非法语言返回 400，切换写入审计。配置项 `app_locale` 默认 `zh-CN`。
- 控制台新增 `shared/i18n.js`：启动拉取目录、渲染 `data-i18n` / `data-i18n-title` 静态占位；顶栏加语言下拉，切换后持久化到后端，失败自动还原。
- 骨架阶段只接通顶栏标题/副标题、导航、检索存储等少量静态文案；面板动态拼出的中文后续逐页迁到 `t(key)`，本批不做全量翻译，也不接入联网翻译服务或 CDN 词表。

### 验收
- 703 passed / 2 skipped（新增 8 例：locale 归一化与非法回落、译文回退链、目录合并、默认配置、公开目录端点、管理员切换持久化与非法拒绝、未登录拒绝、前端占位接线）。

## 0.10.25.0 — 2026-12-02

### 外部向量库适配器骨架（P3-2）
- 把「文档块写入 / 检索 / 删除」抽成统一的 `VectorStore` 接口，现有 SQLite FTS5 + LIKE 混合检索作为默认实现原样保留：默认路径的召回、排序、父子块行为零变化。
- 预留 Qdrant / Chroma 适配器注册位：没配连接时在控制台标「预留、不可用」，不联网探测、不安装重依赖、不作为运行时依赖；配了地址也只是标记已配置，真正接入留到后续批次。
- 新增 `GET /api/kb/stores` 与 `/api/kb/tuning` 中的 `store` 段，按可用性列出全部后端；知识库「切块与检索」面板多了「检索存储」一栏，标明当前后端与预留适配器状态。
- 注册表支持 `register_store` 后续接入自定义适配器；配置项 `kb_vector_store` 默认 `sqlite`，未知 key 自动回落到 SQLite，保证检索不断。

### 验收
- 695 passed / 2 skipped（新增 10 例：默认清单与回落、外部桩方法未实现、已配置≠可用、自定义适配器注册与调用、默认配置声明、SQLite 存储检索/删除走既有链路、`/stores` 与 `/tuning` 端点接线）。

## 0.10.24.0 — 2026-12-02

### 供应商的模型清单，看得见也改得动
- 以前控制台只能看到供应商「有没有启用」，看不到它到底配了哪几个模型；`zhipu` 里存着 `glm-4.7-flash`、`glm-4.6v-flash`，可上游早就不提供这两个名字了，界面上没有任何地方能改。
- 供应商表新增「模型」列：显示已配置个数，鼠标悬停看完整名单；一个都没配时标「未配置」（这种供应商启用后也路由不到任何模型）。
- 每行多了「模型」按钮，打开模型清单弹窗：
  - 上方是当前已配置的模型，可逐个点 × 移除；
  - 点「拉取上游可用模型」会按供应商的 `/models` 真实返回列出全部模型，已配置的自动勾上；
  - 上游已经不再提供的模型名会标红并单独提示「上游已不提供」，保存前建议去掉；
  - 也可以手动输入模型名添加（上游没列全或走的是代理网关时用）。
- 保存只写 `models` 字段，不碰 Key、不碰价格、不自动替换任何模型名——仍然是「你点保存才改」。

### 后端
- `POST /api/admin/providers/{id}/test` 返回完整模型名单（最多 200 个），不再截断到 30 个：以前模型多的供应商永远只显示 30 个，容易误判「上游没有这个模型」。
- `GET /api/admin/providers/health` 每行新增 `declared_models`、`model_list`、`stale_models`，汇总新增 `stale`（几个供应商存在失效模型名）。「全部探测」的结果里会直接说「N 个模型名已失效」。
- 新建与修改供应商时统一规范化 `models`：中文逗号、顿号、换行都认，去掉空白与重复，最多 64 个；只做格式收敛，不改模型名本身。`/api/admin/providers` 同时返回 `models_list`。

### 预设更新
- 智谱预设从 `glm-4.7-flash,glm-4.6v-flash` 改为当前上游真实存在的 `glm-5.3-flash,glm-4.7`，备选补上 `glm-5-turbo / glm-4.5-air / glm-5.3-flashx / glm-5.4`；提示里写明「模型名以上游为准，可点拉取核对」。
- 只改新建供应商时的默认勾选，不动已保存的供应商配置。

### 验收
- 685 passed / 2 skipped（新增 9 例：清单切分与规范化、容量上限、新建/修改落库规范化、探测 45 个模型不截断、健康面板失效模型标记、停用供应商也给出清单、控制台模型列与弹窗接线、智谱预设与上游一致）。
- 控制台真机：`zhipu` 行「模型」列显示「2 个」；点「模型」→「拉取上游可用模型」后，`glm-4.7-flash`、`glm-4.6v-flash` 标红提示上游已不提供，勾选 `glm-5.3-flash` 保存即生效（停用状态下也能打开弹窗看清单，探测只在你点按钮时发一次）。

## 0.10.23.0 — 2026-12-02

### 供应商/算力池停用后，不再悄悄把消息丢给本机模型
- 现场那条 `All connection attempts failed` 是这么来的：`zhipu` 供应商被停用（`enabled=0`），但用户存的模型还是 `glm-4.7-flash`；路由找不到挂这个模型的启用供应商，就一路回落到 `local`，最后 llama.cpp 没起、报一句连不上。
- 现在解析入口先看模型归属：挂着「已停用」的供应商或算力池时，直接回一句人话——`模型 X 属于供应商「zhipu」，它现在是停用状态。到控制台「模型」页启用「zhipu」，或换一个能用的模型。`。不再改走本机。
- 判断不会误伤：本地真有同名模型（`models` 表里有）就照走本机；另有启用供应商也挂这个名字时，照常走那个供应商。
- 统一错误码新增 `provider_disabled`（`502/503` 之外的业务码，`CODE_LABELS` 里叫「所用供应商或算力池已停用」）。`/api/chat/stream` 与 OpenAI 兼容的 `/v1/chat/completions` 都带这个码，脚本能按码分支。

### 用户端：选择器里保留“你选的那个”，并说明为什么不能用
- `/api/models` 现在把停用供应商、停用算力池的模型也列出来，标 `available=false` + `unavailable_reason`（如「供应商「zhipu」已停用」）。以前这些模型直接消失，用户以为是被删了。
- 模型下拉遇到这种情况，会保留用户原来的选择并显示 `xxx · 不可用`，下面挂一句 `glm-4.7-flash 不可用：供应商「zhipu」已停用`。不会像以前那样悄悄换成另一个能用的模型——这一直是最让人不舒服的地方。
- 停用的模型不计入「按平台筛选」的数量，避免看起来还能选。

### 验收
- 676 passed / 2 skipped（新增 10 例：停用供应商/停用池的报错、同名本地模型不被误挡、启用供应商照常命中、目录里 `available=false` 与原因、错误码注册、聊天与 OpenAI 两条链路返回 `provider_disabled`、前端提示元素存在）。

### 补丁（资产版本 0.10.23.1，仅前端）
- 首页那句「`glm-4.7-flash` 现在不可用：供应商「zhipu」已停用。启用后就能接着用它。」后面补了一个「去启用」链接，直达 `/console#providers`（管理员可见）。原来只说「启用后就能用」，但没说去哪儿启用。
- 顶栏提示从整句压成最短状态词（`已停用`），完整原因放进 `title`——顶栏宽度不够，整句会被截成 `不可用: 供应商「zhipu...`。
- `ASSET_VERSION` 单独前进到 `0.10.23.1`，避免浏览器继续用缓存的旧 `models.js`；`VERSION` 仍是 `0.10.23.0`。

## 0.10.22.0 — 2026-12-02

### 智谱免费模型 429：原地等一会儿，绝不偷偷换模型
- 现场 17 条失败里最常见的一条是 `上游返回 429: {"error":{"code":"1305","message":"该模型当前访问量过大，请您稍后再试"}}`。智谱的免费模型（`glm-4.7-flash`、`glm-4.6v-flash`）高峰期就这个样，不是配错了。
- 根因是入口不对：Agent 模式默认开着，`chat_run.upstream_lines()` 会直接早退，真正发请求的是 `agent.default_caller`，所以原来写在 `chat_run` 里的候选模型兜底一次都没跑到。
- 现在两条链路都认 429（以及 1305、`访问量过大`、`rate_limit` 这类同义返回），同一个模型**原地**等 1.5 秒、再等 4 秒重试；仍然 429 就明说「被上游限流（429）：这个模型当前访问量过大，已原地重试 2 次仍未恢复。稍等 10–30 秒再发一次，或换一个模型 / 用本机模型」，不再吐一串 JSON。
- 刻意**不自动换模型**：用户选的是哪个就发哪个。只有用户自己在供应商里配了备用模型（`smart_fallbacks`），才会切，并且照旧先发一条 `route_switch` 告诉前端「从哪个换到了哪个」。
- 云端补强的 429 也走同一套文案。

### 算力池：卡死节点自动摘除冷却
- 原来节点超时只标 `offline`，可是 `refresh_all` 每 30 秒探一次 `/models`，一探测通就标回 `online`，于是下一条消息又被派给这个已经卡死的节点、又等满 180 秒。现场那条 `所有节点都失败：上游 nas 180 秒没有任何返回` 就是这么反复出现的。
- 迁移 33 给 `cluster_nodes` 加 `fail_count`、`cooldown_until`。判定卡死（`TimeoutException`）起步冷却 5 分钟，普通失败起步 60 秒，连续失败按 2 倍翻（封顶 30 分钟）；`cooldown_until` **不会**被探测成功清零，只有真的跑成功一次才清零。
- `candidates()` 在还有健康节点时，直接把冷却中的节点摘出候选；全部都在冷却时不清空池子，按剩余冷却时间从短到长排，给用户留一次机会。
- 真失败时错误信息会点名：`所有节点都失败（nas 已暂时摘除，冷却期内不会再派活）：…`。
- 控制台算力池面板每行多了「暂时摘除 M:SS」「连续失败 N 次」徽标，页面要点里也会写「N 台暂时摘除（失败/卡死后冷却）」。

### 验收
- 666 passed / 2 skipped（新增 10 例：429 判定与话术、真链路 429 两次后成功且请求数正好 3 次、一直 429 时的可读报错、迁移 33、冷却翻倍与成功清零、冷却节点不派活/全冷却仍可派、控制台徽标）。
- 顺手把 5 个老测试里「最后一个迁移必须是 32」的断言改成「迁移 32 存在」，以后加迁移不会再连带改测试。

## 0.10.21.0 — 2026-12-01

### 观测口径（先修尺子，再修机器）
- 看板上的「错误率 27.9%」「工具成功率 4.6%」不是故障率，是口径错：把用户自己点停止（`stopped`）和工具按设计跳过（`skip`）都算成了失败。
- `/api/admin/dashboard` 与 `/api/admin/overview` 现在分开统计 `ok / stopped / error`，失败率只按真正的 `error` 算；工具调用单列 `tool_ok / tool_skip / tool_fail`，成功率不再被「本轮没有附件」「知识库没命中」「没开联网」这类正常跳过拉低。
- 看板提示改成说人话：真实失败才标黄，另外单独一句「另有 N 次是你自己点了停止，没算进失败率」「工具按设计跳过 N 次，不计入失败」。
- 调用记录的状态列与详情把 `stopped` 显示为「已停止」（橙色），7 日趋势表加了一列「跳过」。

### 上游请求头收口
- 新增 `backend/services/upstream.py`：只有真的配了 Key 才发 `Authorization`，空串、纯空白、全角空格一律不发。
- 以前各处 `f"Bearer {key}"` 直接拼，Key 为空时 `httpx/httpcore` 会在发请求前就抛 `LocalProtocolError: Illegal header value b'Bearer '`——看起来像上游崩了，实际是本地把空格当令牌。现场 11-30 12:37 那两条就是这个报错的来源。
- 已替换 10 处调用点：`chat_run.py` 两处、`openai_api.py` 两处、`agent.py`、`assist.py`、`cluster.py`、`llama.py` 两处、`scheduler.py`、`admin.py` 供应商探测。现在整个后端只剩 `upstream.py` 一处拼 `Bearer`，测试里加了静态扫描防回归。

### 失败原因兜底
- 状态是 `error` 但错误信息为空时，落库补一句「上游没有返回内容就断了（连接中断或模型进程退出），细节见 data/logs/app.log」，看板上不再有空白失败行。
- 成功与主动停止不写假原因。

### 验收
- 656 passed / 2 skipped（新增 9 例：请求头空 Key、静态扫描、状态归一、看板增量计数、前端字段适配）。

## 0.10.20.0 — 2026-12-01

### 前端模块化收尾（E8 完成）
- 控制台剩下的 16 个经典脚本一次性转成 ES Module：`core.js`、`models.js`、`update.js`、`setup-wizard.js`、`shell.js` 以及 `panels/` 下 11 个面板脚本。`index.html` 里不再有 `<script src="...">` 这种经典加载，全部走 `type="module"`，执行顺序仍按文档顺序，兼容老代码的时序假设。
- `core.js` 删掉了 9 个同名转发函数，改成直接 `import` shared 层；`update.js` 去掉了最后一层 IIFE 外壳，改成正常模块作用域。
- 跨文件调用沿用「兼容桥」过渡：每个模块在文件末尾 `export` 自己的全部对外符号，同时把其它脚本仍在按老名字调用的那一批挂回 `window`；`let` 类型的跨文件读写（`AUTH_ITEMS`）用 `Object.defineProperty` 的 get/set 桥接，避免读到旧快照。

### 安全与首屏
- 控制台头部那段「先套主题再渲染」的内联脚本以前一直被 CSP（`script-src 'self'`）拦着，深色模式用户会先看到一帧白底；现在按文件内容算 sha256 加进 CSP，脚本能正常执行，改内容时 hash 自动跟着变。

### 验收
- 647 passed / 2 skipped；用真实管理员会话在无头 Chrome 里逐个切完 35 个页签，零 JS 报错，兼容桥 48 个关键符号全部就位。

## 0.10.19.3 — 2026-12-01

### 前端模块化（E8 第四步）
- 页签路由 `tabs.js` 改成 ES Module：`switchTab`、`refreshCurrent`、`initialTab`、页签标题、页面教程、`fmtTime/fmtInt/fmtCost/fmtMs` 全部改为模块导出，同时挂回 `window` 供还没迁移的经典脚本按老名字调用。
- 修掉一个迁移期的时序坑：`panels/data.js` 在解析期把 `openPageGuide` 直接当值传给 `addEventListener`，模块晚于经典脚本执行会拿不到；改成懒引用 `() => openPageGuide()`，并在测试里加了防回归断言。

### 验收
- Chrome DevTools 协议实测：模块加载后 `window.switchTab`、`window.fmtMs`、`window.openPageGuide`、`WBTabs` 都在，错误账号登录仍能正确显示「用户名或密码错误」，说明页签模块与请求层、登录链路一起工作正常。

## 0.10.19.2 — 2026-12-01

### 前端模块化（E8 第三步）
- 事件入口 `session.js` 改成 ES Module：从 `shared/api.js` 与 `shared/dom.js` 直接 import `api/token/errorMessage` 和 `$/esc/uiToast/confirmInline`，不再依赖全局同名函数。
- 该文件本身没有定义全局函数，只是注册 input/change/click 等文档级监听，所以改动对其它脚本零影响；入口 HTML 同步换成 `type="module"`。

### 验收
- 用 Chrome DevTools 协议实测真实页面：模块加载后全局 `showLogin` 可用，填错误账号点「进入」后接口 401 被 `api.js` 解析，登录卡片正确显示「用户名或密码错误」——证明模块化后的登录链路可用，不是只看加载无报错。

## 0.10.19.1 — 2026-12-01

### 前端模块化（E8 第二步）
- 启动引导 `boot.js` 改成 ES Module：直接 `import { api, token }` 消费请求层，不再靠全局函数；入口 HTML 用 `type="module"` 加载，模块排在所有经典脚本之后，加载顺序与原来一致。
- 首次登录/未初始化/非管理员/正常进入四种分支的行为保持不变；`showLogin`、`switchTab`、`S` 等仍读取前面脚本的全局绑定。

### 说明
- 这一步证明"老 IIFE 脚本 + 新 ES Module 混跑"可行：模块能读经典脚本的全局词法绑定，经典脚本也能用兼容桥挂出来的 `window.api`。后续按同样方式逐个迁 `session.js` / `tabs.js` / 面板脚本。

## 0.10.19.0 — 2026-12-01

### 前端模块化（E8 第一步）
- 控制台请求层从 `core.js` 抽成 ES Module：`backend/console/shared/api.js` 管 token/cookie 鉴权、CSRF 头、错误体解析、401 回登录页；`shared/dom.js` 管 `$`、`esc`、`uiToast`、`confirmInline`、`gb/mb`。
- 新增兼容桥 `shared/bridge.js`：模块导出的老名字挂回 `window`，现有十几份 IIFE 面板脚本一行未改，视觉与交互零变化；迁移期每把一个页面脚本模块化，就从桥里删一条导出。
- 入口 HTML 用 `type="module"` 引入兼容桥，仍由后端 `render_page()` 注入 `?v=__ASSET_VERSION__`，无 CDN 依赖，CSP 仍为 `script-src 'self'`。

### 说明
- 这一步只搬了"请求 + DOM 工具"两层，页面脚本仍是 IIFE；真正的 Vite 构建保留为后续选项，等页面脚本都改成 import 再引入打包器，避免一次性切换导致视觉回退。
- `core.js` 里保留同名薄转发（`api` / `esc` / `uiToast` 等），调用方式与返回值完全不变。

## 0.10.18.0 — 2026-12-01

### 架构偿还（P2-D）
- 用例层拆分（E1）：聊天生成整条链路（上下文组装 → 上游调用 → 落库 → SSE 事件）搬到 `backend/application/chat_run.py`，出入参模型搬到 `backend/application/schemas.py`；`routers/chat.py` 只剩鉴权、参数解析与转发，从 1411 行降到 208 行，`/api/chat/stream`、`/api/chat/tts` 的路径、请求体字段与 SSE 事件结构完全不变（OpenAPI 快照比对通过）。
- 代码沙箱（3.2.5）：新增 `backend/services/code_sandbox.py`，每次运行起独立 `python -I -S` 子进程，工作目录是本次专用临时目录（结束后删除），超时强杀、输出截断；`os`/`subprocess`/`socket`/`ctypes` 等模块在导入层直接拦死，文件读写被限制在临时目录，Linux/macOS 额外限制虚拟内存。通用助手只在管理员打开「代码沙箱」后才拿到 `run_code` 工具，默认只给管理员账号，默认关闭。

### 控制台
- 「通用助手」面板新增代码沙箱开关、仅管理员开关、超时秒数与内存上限；保存后下一条消息生效，接口仍走同一个 `PUT /api/system/settings`。

### 说明
- 沙箱不是绝对安全隔离（Windows 无 cgroup / 无内存上限），定位是"防模型误操作、防顺手越界"，只在可信本机按需开启；开启页的说明文字已写明这一点。
- 沙箱默认关闭时，工具清单与之前完全一致，不改变任何现有对话行为。

## 0.10.17.0 — 2026-12-01

### 工程偿还（P2-C）
- 备份/迁移/分享统一（3.6）：三类包改用同一套数据快照、文件索引、清单写入、打包与保留清理；`GET /api/system/backups` 一次返回三类包的数量、体积与保留上限，备份页顶部直接显示「整库备份 3 份 · 整机迁移 2 份 · 分享包 1 份，合计多少 MB」；删除与下载按文件名在三类目录里统一查找，历史旧包照常识别。
- 权限枚举收敛（3.5）：权限模块、中文标签、所属分组、实际管辖路径集中到 `security.py` 一处；新增导入自检（路径表里出现未登记模块或模块没有对应路径时直接报错），角色接口返回带分组与路径的目录，控制台角色编辑按「概览 / 模型与资源 / 用户与协作 / 系统与安全」分组勾选。
- 观测数据访问层（E3）：新增 `backend/repo/`，把调用记录、单条详情、trace 记录、审计分页、反馈汇总的 SQL 从路由里抽出来，路由只做参数校验与返回结构；后续换 PG（P3）时改动集中在这一层。
- 测试隔离（E6）：整轮测试固定一个临时数据目录（重复导入 conftest 也不会再各建一个），每个用例开始前校验数据目录仍在临时区，结束后关闭专用线程池、共享连接并清空临时目录，不再往系统临时区留垃圾。

### 说明
- 三类包的清单字段已对齐，都带 `app_version`、`app_schema`（迁移包与备份包）与文件 sha256 索引；`manifest.json` / `migration-manifest.json` / `share-manifest.json` 名字保留，旧包仍可被识别、下载与恢复。
- 保留策略仍按类型分别保留 10 份，不合并计数，避免整机迁移包挤掉日常备份。
- 权限自检在模块导入时执行，配错会直接导致服务起不来，属于有意为之：宁可启动失败，也不要静默放行越权路径。

## 0.10.16.0 — 2026-12-01

### 工程偿还与检索（P2-B）
- API 版本化：所有接口同时支持 `/api/...` 与 `/api/v1/...`，脚本固定写 v1 即可；`/api/meta` 返回 `api_version`、可用前缀和错误码表地址。`/v1/...`（OpenAI 兼容）保持原样不动。
- 错误码表外置：新增 `GET /api/errors/codes`，列出状态码默认码与业务码（含中文含义、是否按状态码兜底），前端与排障文档共用一份码表。
- 轻量编排视图：新增 `GET /api/admin/trace/{trace_id}`，把一条 trace 的请求、检索/工具 span、审计条目按时间排成一条链路；调用记录详情页展开后自动显示「全链路时间线」。
- 父子块检索（3.3.3）：命中子块后自动带出同文档相邻块（前后各 1 段，最多 900 字），对话与 `search_knowledge_base` 工具都用父上下文作答；控制台「切块检索」新增「父子块」开关，可随时关掉回到只给命中块。

### 说明
- 父子块只补文本，不改排序、不改 `snippet` 与来源卡片展示；单段文档不补，避免重复占用上下文。
- `/api/v1` 是同一份路由的别名，不额外维护第二套实现；换版本号时只需改 `backend/errors.py` 的 `API_VERSION`。
- 错误码表的“是否按状态码兜底”表示：该码会被未显式指定 `code` 的接口自动使用。

## 0.10.15.0 — 2026-12-01

### 工程偿还（P2-A）
- 专用阻塞线程池：OCR/正文抽取、文档渲染、数据库中心管理操作、引擎安装、硬件画像等同步阻塞任务改走独立 4 线程池（`wb-blocking`），不再挤占默认 executor；默认池只留轻量同步调用，重活并发时事件循环调度更稳。
- 审计 Trace 串联：`audit_logs` 新增 `trace_id` 列；对话内工具与 MCP 调用的审计带上本轮 trace_id，后台审计表新增 Trace 列并支持按 Trace 搜索，可和调用记录、spans 串成一条排查链路。

### 说明
- 登录、用户、知识库等管理动作本身不在某条对话链路上，`trace_id` 留空；只有对话触发的工具/MCP 调用会带上本轮 trace。
- 独立线程池上限固定 4；批量导入/导出仍按单请求串行，并发拆分留到后续批次。

## 0.10.14.0 — 2026-12-01

### 新增
- MCP 客户端（3.2.2）：控制台登记 MCP 服务器，支持 stdio（本机起子进程）与 streamable HTTP（POST JSON-RPC + SSE 响应）；「探测工具」拉到 tools/list，「试跑」直接 tools/call 看返回。
- MCP 工具接入通用助手：探测到的工具自动加 `mcp<服务器 id>_<工具名>` 前缀进模型工具清单，与内置工具、自定义 HTTP 工具同名也不会撞；服务器可设「所有账号 / 仅管理员 / 仅普通用户」。
- 生图接口归一（3.4）：OpenAI Images 兼容、ComfyUI、SD WebUI 三种后端统一到一个入口，控制台一处配置地址、模型、尺寸、步数、ckpt 与超时，试跑生成的图片先落到本机再回填。
- 运行看板（3.5）：概览页新增今日对话与活跃用户、窗口内调用与错误率、工具成功率、知识库篇数与字数、定时任务成功/失败、生成文件数，附按天趋势表与「需留意」清单（错误率、整台供应商全失败、失败工具、定时任务失败）。

### 说明
- MCP 只做工具（tools/list、tools/call），不做资源与提示模板；stdio 每次调用新起子进程，冷启动会慢一点，但不会在后台常驻占资源。
- HTTP 传输目前支持 streamable HTTP（POST + SSE 响应）；老式 GET `/sse` + endpoint 事件的服务端暂不支持，会明确报错。
- MCP 工具清单缓存 10 分钟；改配置、启停、删除会清对应缓存，新建/改完下一轮对话生效。
- ComfyUI 走默认 KSampler 工作流（CheckpointLoader → CLIPTextEncode → EmptyLatentImage → KSampler → VAEDecode → SaveImage），需要填对 ckpt 文件名。
- 运行看板按本机时区自然日聚合；「今日」从零点算起，不跟随 24 小时滚动窗口。

## 0.10.13.0 — 2026-12-01

### 新增
- 输入框斜杠命令：输入 `/` 直接列出可用命令，`↑↓` 选择、`Enter` 执行——`/联网`、`/深度`、`/技能`、`/资料库`、`/清空`、`/新对话`、`/Word`、`/Excel`、`/PPT`，每项显示当前状态，执行的都是已有开关，不新增隐式行为。
- 输入框 @ 提及：输入 `@` 弹出候选，列出个人知识库、公共知识库与资料库文档（标题 + 字数 + 归属）；选中知识库文档变成可删除的引用胶囊，本轮把该文档原文（前 3 块、3000 字以内）一并送入，回答里也会出现可点开的引用；选资料库文档则加入「资料库」引用。一轮最多引用 6 篇知识库文档。
- 按会话保存草稿：边打边存（400ms 防抖），切走会话、新建对话、刷新页面都还在；发送后自动清掉，切到别的会话不会串稿。
- 语音输入：输入框麦克风按钮，边说边转文字，说完自动填入并保存草稿；浏览器不支持或没给麦克风权限时明确提示，不静默失败。

### 说明
- @ 提及只认标题匹配（最多 10 条候选），不做全文检索；候选来自 `/api/my/kb/mention`，20 秒内复用缓存。
- 引用胶囊只对当前一轮生效，发出去后清空；切会话也会清空，避免上一段对话的引用漏到下一段。
- 语音走浏览器自带的语音识别（Chrome / Edge 可用），本机不额外依赖在线 STT 服务；识别失败会保留原输入。

## 0.10.12.0 — 2026-12-01

### 新增
- 知识库从网址导入：填一个网页地址，抓正文、按网页标题（或自填标题）入库，自动切块；公共库与个人库都支持。
- 知识库从 ZIP 导入：压缩包里的 txt / md / csv / json / log / py / html 逐篇入库，同名跳过，逐个报失败原因；个人库导入受 200 篇上限约束。
- 用户端个人知识库增加「从网址导入」入口，上传文件也接受 ZIP。
- 自定义工具「从内置模板填入」：下拉选一个内置模板（文生图 / ComfyUI 文生图），一键填好地址、参数 schema 与请求体模板，工具名自动避重。
- 自定义工具按角色可见：新增 `custom_tools.roles`（空=所有账号，`admin` / `user` 可选），对话只把当前账号能用的工具交给模型。
- 工具页新增「最近调用」：来自对话的 tool span，列出时间、工具、账号、模型、成败、耗时与参数摘要。
- 每次自定义工具执行写一条 `tool.call` 审计，记录状态码、成败与耗时。

### 说明
- 网页导入只取静态正文：需要登录、纯图片页或完全由脚本渲染的页面抓不到，会给出明确提示。
- ZIP 只认纯文本后缀，单文件 4MB、整包 40MB 上限；PDF/图片请直接上传文件。
- 已有工具默认 `roles` 为空，升级后行为与之前一致。

## 0.10.11.0 — 2026-12-01

### 新增
- 知识库「切块与检索」面板：切块字数（160–1200，默认 420）与返回段数可在线调整，写入配置并审核留痕。
- 切块预览：粘贴任意正文就能看到会切成几块、每块的编号与字数，不落库。
- 检索试验：真实走一遍召回与排序，展示每条命中块的文档、块号、命中方式（语义/关键词/混合/字面）、分数与整体耗时。
- 一键重建分块：改完切块字数后按新值重切全部文档，正文不动、分块替换（需二次确认）。
- 模型卡片规格条：每个模型自动标出参数量、量化方式、上下文、体积、运行引擎与模态（支持图片输入/纯文本/云端 API）。
- 供应商健康面板：一键并发探测全部启用的第三方供应商，给出健康/失败数、平均延迟，每行标出健康耗时或不可达。
- 控制台深色模式：顶栏一键切换、刷新后保持；全站中性色收敛为主题变量，深色下卡片、表格、标签、hero 均为同一套观感。
- 控制台命令面板：Ctrl/Cmd+K 唤出，↑↓ 选择、Enter 执行，可跳转任意页签或执行刷新、供应商探测、主题切换、打开用户端等动作。

### 改进
- 控制台样式把硬编码白色与中性灰换成变量（`--card` / `--card-2` / `--line-soft` / `--topbar` 等），后续换肤只需改变量。
## 0.10.10.0 — 2026-12-01

### 新增
- 控制台「工具」页每个工具都有独立「试跑」按钮：一键填好该工具配置直接发一次真实请求，面板展示状态码、耗时、轮询次数、脱敏请求头、入参、请求体与响应；密钥类请求头统一打码。
- 试跑结果同时写入 ComfyUI 轮询次数，长任务能看出到底等了几轮。

### 说明
- 试跑不落库，只验证配置是否可用；内置模板改完地址即可试跑。

## 0.10.9.0 — 2026-12-01

### 新增
- 会话列表支持置顶、按「今天/昨天/本周/更早」分组，并可在管理模式下多选批量删除；置顶状态写入 `conversations.pinned`，列表接口按 `pinned DESC, updated_at DESC` 排序。
- 会话内查找：顶栏放大镜或 `Ctrl/Cmd+F` 打开查找条，命中消息滚到视野并高亮，支持上一处/下一处与计数。
- 输入框上方新增上下文用量条：显示「已用 / 窗口」与占用比例，超 75% 变红；旁边三档参数预设（精准 0.2/1024、均衡 0.7/2048、创意 1.0/4096），一键写入偏好并同步设置面板。
- Markdown 代码块支持轻量语法高亮（Python/JS/TS/JSON/Shell/PS/SQL/HTML/CSS 的关键字、字符串、注释、数字），工具条给出语言、行数、复制、自动换行与下载。
- 助手操作条新增「续写」：后端 `cont=true` 不插入新的用户消息，只接着上一条回答往下写；没有可续写的回答时直接拒绝。
- 自动滚动开关与「回到底部」：上滑看历史不再被强行拽回底部，顶栏「跟随」可显式开关。
- 生成失败或上游超时的错误卡片带「重试」按钮，一键重跑同一条提问。
- 控制台新增「诊断」页：一键实测数据库迁移、库文件与 WAL、磁盘剩余与可写、端口监听、版本一致性、供应商与 Ollama 可达、已装模型、关键配置与密钥、日志新鲜度，按红黄绿分组列出并给下一步动作。

### 说明
- 会话内查找是纯前端匹配已渲染消息，不额外打后端；批量删除只作用于当前用户自己的会话。
- 参数预设直接写入本地偏好，不新增数据表；上下文窗口取自运行配置 `ctx`。

## 0.10.8.0 — 2026-12-01

### 新增
- 助手消息支持 👍/👎 反馈：点击落库到 `message_feedback`，再点同方向取消；刷新会话后反馈状态回显，只能反馈自己会话里的助手消息。
- 回答下方显示元信息行：模型名、总耗时、Token 用量、工具调用轮次；历史会话回放同样带出这些字段。
- 单条回答可直接导出 Markdown 文件；后台新增 `GET /api/admin/feedback` 汇总最近反馈，供检索👍/👎与备注。

### 说明
- 反馈表按 `(message_id, user_id)` 唯一约束，重复点击走更新；`score=0` 表示清除。
- 引用回复、消息收藏属于消息树改造，留到后续版本。

## 0.10.7.0 — 2026-12-01

### 新增
- ComfyUI 真正闭环：工具地址是 `/prompt` 时，后端拿到 `prompt_id` 后自动轮询 `/history/{prompt_id}`，把 SaveImage 节点生成的文件拼成 `/view` 地址取回，最长等约 90 秒；控制台「试跑」和对话里都会直接出图。
- 工具返回的图片统一缓存到本机 `data/tool_images/`，回答里用站内地址 `/api/files/tool-images/<哈希>.<扩展名>` 展示，不再依赖可能过期的外链。

### 说明
- 缓存只认内容哈希文件名，目录穿越和其它路径一律 404；单张上限 8 MB。
- data:image 与普通 http(s) 图片地址同样走缓存；缓存失败时退回原地址并明确标注「可能过期」。

## 0.10.6.0 — 2026-12-01

### 新增
- 知识库来源可点开：回答下方「知识库 · 标题」胶囊变成按钮，点开看到命中的那一段原文、文档信息、「第 2 段，共 9 段」，并能上一段/下一段翻、复制原文；命中词会高亮。
- 检索结果新增块级定位：返回 `chunk_id / chunk_index / chunk_total / terms`，引用能精确到段落而不是只到文档；新增 `GET /api/my/kb/chunk/{chunk_id}` 与 `GET /api/kb/chunk/{chunk_id}`（个人库只给本人看，管理员可看全部）。

### 改进
- 检索改为块级混合召回：FTS 的 bm25 名次与逐词 LIKE 的命中词数用 RRF 融合，不再出现「FTS 命中一条就跳过 LIKE」导致中文长问题漏资料的情况；开启向量重排时按块取余弦分，再与关键词分加权。
- 摘要改为围绕首个命中词截取，长文档里能直接看出为什么命中。

## 0.10.5.0 — 2026-12-01

### 新增
- 控制台新增「工具」页：把任意 HTTP 接口登记成助手的工具（工具名、地址、请求头、参数 schema、body 模板、超时、允许主机），带「试跑一次」按钮，成功与否当场看得见。
- 通用助手现在会调用这些自定义工具：模型按 schema 填参，后端真发请求，返回的图片直接铺在回答里，点开可放大；对话历史里也会保留。
- 内置两条禁用模板：OpenAI Images 兼容的「文生图」与 ComfyUI 的「文生图」工作流，改完地址勾上启用即可用——这就是 Qwen3-8B 这类纯文本模型「让别的服务帮它画图」的通路。
- 用户消息新增「编辑重发」：就地改内容，确认后删掉这条之后的问答再重发（服务端新增 truncate 接口）。
- 回答操作新增「朗读」：走已有 /api/chat/tts 合成语音，播放中可停止。

### 改进
- 自定义工具默认不启用，填了更敏感地址也不会被误调；单工具可用 allow_hosts 限定只允许本机/局域网。

## 0.10.4.0 — 2026-12-01

### 新增
- 模型下拉新增「自动 · 按任务」：只有你把它选中，才允许按任务挑模型——轻任务沿用默认模型，重任务（长文、写报告、做 PPT 等）挑你能用的模型里参数最大的那个；回答只在作者行尾加一句「自动 · 用了哪个」，不弹横幅、不改你选的东西。
- 自动模式下带图片，这一轮会挑能看图的模型，不会把选择器偷偷改成某个视觉模型。
- 智能体自带模型时不走自动：智能体固定用它的模型。

## 0.10.3.0 — 2026-12-01

### 新增
- 控制台新增「预设」页：可改助手的名称、用途、提示词、是否强制知识库、建议参数下限和排序，保存后下一条消息生效；提示词全文只留在服务端。
- 预设改存数据库（`model_presets` 表，迁移 27 自动播种 5 个内置助手），以后可以停用某个助手而不删代码。
- 每个助手可设置「建议参数下限」，用户端只在「选了助手 + 当前模型偏小」时提示一句「建议 ≥N B 的模型」，不弹横幅、不改模型。

### 优化
- 助手从模型下拉里独立出来：模型下拉重新只显示模型，旁边新增一个紧凑的「助手」下拉，默认「不用助手」，两者互不干扰。
- 助手与模型可以自由组合，例如「写代码 + 9B」「读长文 + 9B」；不再出现「写代码 · 助手」这种重复后缀。

## 0.10.2.4 — 2026-12-01

### 新增
- 模型下拉顶部新增「助手」分组：写代码 / 改文档 / 看图片 / 读长文 / 讲题 5 个中文预设，选中后只给模型补一段用途约束；**调用哪个模型仍由下面选的模型决定**，不会被替换。再选具体模型时助手自动取消。
- 预设只追加提示词，不改参数、不改路由；`/api/chat/presets` 只返回名称和用途，不暴露提示词全文。

### 修复
- 助手与模型分开记：选择器显示「写代码 · 助手」时，请求体仍带真实模型名，避免把 `preset:code` 当成模型发给上游。

## 0.10.2.3 — 2026-11-30

### 优化
- 思考区去掉正文里重复的「正在思考…」占位，只保留顶部一条思考胶囊；回答首字到达后才显示正文。
- 联网状态收进思考区：跳过、失败提示和「开启联网并重试」不再在回答下方单独占一行；成功检索的来源仍以「来源」标签保留。
- 思考条展开后按豆包风格显示简短步骤，例如「搜索到 5 个网页」「知识库命中 3 条」；折叠时显示用时，并在后面补一句「搜索 N 个关键词，参考 M 篇资料」。
- 思考条会在回答首字出现时立即收起，正文开始输出后不再停留在展开的「正在思考」。
- 历史对话也会按同样的折叠样式还原思考步骤和联网提示。
- 联网来源改成紧凑编号站点卡片，长标题截断并保留域名和完整标题悬停提示，减少回答下方的纵向占用。
- 模型下拉补充全称悬停提示；触屏设备下复制、重新生成按钮保持浅可见，不再只能悬停触发。
- 对话模式首页补回四条通用入门建议卡片，空态不再留白，点击即可填入对应任务。
- 检索来源在「正在检索」阶段收进思考面板，不再在空白的正文区单独悬一排；回答开始后才回到正文下方。
- 回答生成期间不再锁住输入框：可以继续打字，直接发送会中断当前回答并立刻发出新消息。
- 中断时如果原回答一个字都没输出，会直接移除那条空回答，不留下空头像块；主动停止的空回答显示「（已停止）」。
- 来源胶囊只保留编号和标题，域名让位给标题，一行能读更多字；新消息产生时自动贴底滚动，来源不会被输入框盖住。
- 上游卡死不再无限转圈：后端给流式请求加了 180 秒读超时，前端再加 200 秒空转兜底，都会中断并直接说明「上游 N 秒没有任何返回，多半是模型卡在 NAS/CPU 上」，不再让「正在思考」一直挂着。

### 修复
- 不再替用户偷偷换模型：`model_fit` 的「小模型自动换强模型」改为默认关闭（配置项 `model_fit_enabled`，默认 `false`），选了哪个模型就用哪个，不再出现「只有一个模型也弹已自动改用某某模型」的横幅；若以后主动开启，真发生切换时顶部模型下拉也会同步成实际使用的模型，界面与实际一致。

## 0.10.2.2 — 2026-11-30

### 优化
- 控制台「第三方供应商」状态列保留启用/停用标识，操作列新增「停用 / 启用」按钮；停用后立即退出路由和云端补强，配置与加密 Key 原样保留，可随时恢复。

## 0.10.2.1 — 2026-11-30

### 优化
- 聊天回复不再平铺展示「读取附件 / 检索知识库 / 检索资料库 / 联网检索 · 跳过」等工具步骤，跳过项完全不显示，错误项只收进思考摘要。
- 思考区改成豆包式折叠条：生成时显示「正在思考」，结束后收起为「已思考 N 秒」，点开可看模型返回的 reasoning；模型没有返回思考内容时，只保留真正执行过的检索摘要。
- 移除轻量测试模型回复上方的黄色提示横幅，减少正文干扰。

## 0.10.2.0 — 2026-11-30

### 新增
- 控制台新增「智能路由」页：总开关默认关闭，关闭时完全沿用原来的模型选择，不改变现有路由。
- 按图片、长文、代码、简单问答、复杂推理五类输入自动挑模型；可用模型按视觉、代码、推理、上下文、参数和本地/云端打标签，规则和选择理由都能在页面看到。
- 支持试算：只做选择，不调用真实模型，方便先看结果再决定是否开启。
- 聊天首包失败自动切备用：主模型还没输出任何内容就报错时，按顺序尝试 1–2 个备用模型，并在对话里显示“已切换备用”。
- 最近 7 天的智能路由记录会展示识别类型、最终模型、原因和状态。

### 说明
- 智能路由只接管非算力池请求；算力池仍按原逻辑直接返回。
- 开启后会覆盖前端手选的模型；关闭总开关立即恢复原行为，不需要删配置。
- OpenAI 兼容接口 `/v1` 已接入智能选择，本轮备用重试只在聊天入口生效。

### 修复
- 桌面图标的局域网地址不再使用已经失效的旧 IP：切换有线/无线网络后自动跟随当前在用网卡，下拉只显示 Up 状态网卡，保存时也会校验地址是否仍属于本机。

## 0.10.1.28 — 2026-11-30

### 修复
- 修复安装目录带空格（如 `E:\AI Local`）时后台启动失败：`Start-Process` 传参未加引号，`run.py` 被截成 `E:\AI`，报 `can't open file`。
- 桌面快捷方式的 `open.ps1` 同步修复同类问题，带空格目录也能正常拉起工作台。

### 验证
- 全量测试：488 passed, 2 skipped。
- 启动脚本与桌面启动脚本均通过 PowerShell 语法检查。

## 0.10.1.27 — 2026-11-30

### 修复
- OCR 组件从旧版 `rapidocr-onnxruntime` 迁到新版 `rapidocr`，补上 Python 3.13 支持；只有 Python 3.13 的机器不再提示“OCR 暂不可用”。
- 启动脚本允许使用 Python 3.10–3.13；已有旧版 OCR 组件的 3.12 环境继续兼容，不需要重装。
- 控制台附件解析页的 OCR 安装提示同步改为 `rapidocr`。

### 验证
- Python 3.12 实测新版 OCR 正常识别中文截图；旧版 `rapidocr-onnxruntime` 兼容路径保留。

## 0.10.1.26 — 2026-11-30

### 改进
- 路由新建表单不再要求手填模型映射 JSON：选中云端供应商后，直接多选它在供应商页保存的模型。
- 勾选的模型自动生成映射；列表第一个勾选项用于自动转发，支持全选/清空。
- 路由列表的模型映射改为可读标签，不再显示整段 JSON。

## 0.10.1.25 — 2026-11-30

### 修复
- 修复路由列表“删除”按钮复用了管理员角色删除事件的问题：点路由删除会错误调用角色删除接口，导致删除无效或误删角色。
- 路由删除改用独立事件并增加二次确认，删除后自动刷新列表。

## 0.10.1.24 — 2026-11-30

### 新增
- 控制台“第三方供应商”的模型字段改为多选面板：选中常见供应商后自动列出常用模型，可逐项勾选、全选或清空。
- 支持手动添加未列出的模型，输入后回车即可加入勾选列表。
- 智谱预设更新为 `glm-4.7-flash`、`glm-4.6v-flash` 等常用模型。

## 0.10.1.23 — 2026-11-30

### 修复
- 第三方视觉模型补齐 `vision` 与 `modalities` 标记：`glm-4.6v-flash` 这类模型在前台会被识别为视觉模型，粘贴图片时能自动切换并直接读图。
- 第三方模型补齐引擎状态字段，模型卡片不再显示成“需先装引擎”。

## 0.10.1.22 — 2026-11-30

### 新增
- 控制台添加的第三方 OpenAI 兼容供应商，其模型现在会进入用户端模型下拉和模型页，可直接选中聊天；以前只能在 `/v1` API 里手写模型名。
- 模型页新增“第三方 API”平台筛选；`glm-4.6v` 这类命名会自动归到多模态，其余按文字、图像、视频、语音、向量粗分。
- 供应商模型会标注来源供应商，不占本地显存；调用仍走控制台配置的 Base URL 和 Key。

### 验证
- 实测智谱 `glm-4.7-flash` 经工作台 `/v1/chat/completions` 正常返回；补供应商目录测试。

## 0.10.1.21 — 2026-11-30

### 修复
- 工作台启动便携版 Ollama 时默认把上下文从 4096 提升到 8192：WorkBuddy 的长 Agent 提示、工具定义和工具结果叠加后不再被截断，减少空回复与答非所问。
- 补测试：启动 Ollama 时确认 `OLLAMA_CONTEXT_LENGTH=8192` 已注入。

## 0.10.1.20 — 2026-11-30

### 修复
- 兼容 WorkBuddy 等客户端把 `<system-reminder>`、时间元数据和 `[model changed: ...]` 当作 `user` 消息追加在真实提问之后：现在会把这些控制信息提升到 `system`，让真正的用户问题保持在最后，避免小模型把“会话说明”误当成任务、答非所问。
- 补测试：真实提问、会话提醒、时间元数据、模型切换通知混排时，归一化后最后一条仍是用户原始问题。

## 0.10.1.19 — 2026-11-30

### 修复
- OpenAI Chat Completions 不再因为客户端传入较大的 `max_tokens`（如 16384）直接返回 400；超过 8192 时自动收敛到 8192，0 或空值按 2048 处理，避免 WorkBuddy 等客户端整轮失败。
- 补测试：`max_tokens=16384` 仍能正常对话，上游实际收到 `max_tokens=8192`。

## 0.10.1.18 — 2026-11-30

### 新增
- 支持 **OpenAI Responses API**：`POST /v1/responses`，兼容 Cherry Studio 等把协议选成“OpenAI Responses”的客户端；支持非流式与流式（`response.output_text.delta` / `response.completed`），文本对话可用。

### 修复
- Ollama 目录里的模型键（如 `ollama-phi4-mini`）会映射到真实平台 tag（如 `phi4-mini:latest`）再调用，不再落到未启动的 llama.cpp 端口返回 502。
- `/v1/models` 兼容 POST；直连本地上游无 Key 时不再发送空 `Authorization` 头。

## 0.10.1.17 — 2026-11-30

### 修复
- OpenAI 兼容对话直连本地上游且上游没配置 Key 时，不再发送空的 `Authorization: Bearer`，修复 502“上游连接失败：Illegal header value b'Bearer '”；有 Key 时照常发送。
- 补测试：未配置 Key 的直连上游能正常完成非流式对话，并确认请求里没有空鉴权头。

## 0.10.1.16 — 2026-11-30

### 修复
- `/v1/models` 同时接受 GET 和 POST：部分手机端、桌面端或自建脚本在“测试连接/刷新模型”时会直接 POST，原来会返回 405 `Method Not Allowed`，导致整轮调用失败；现在按同一套 API Key 鉴权返回模型列表。

## 0.10.1.15 — 2026-11-30

### 修复
- API Key 的 `/v1/models` 只列已经下载完整的本地模型和已启用的 API 直连模型，不再把没下载的清单项冒充成可用模型。
- 用 API Key 请求未下载的本地模型时直接返回 `model_not_downloaded`，明确提示去控制台下载；API 调用不会触发任何自动拉取。
- 「自定义 OpenAI 兼容」按 API Key 直连处理：模型页标记“API 直连”，不显示下载/拉取/删除副本，也不计入“我的模型/已下载”；前台仍可直接选中使用，不占本地模型盘。

## 0.10.1.14 — 2026-11-30

### 修复
- 回滚之后如果远端又有新版本，顶栏恢复显示“更新到 vX”和橙色提醒，不再一直停在“已回滚到…”让用户以为没有更新。

## 0.10.1.13 — 2026-11-30

### 修复
- 前台按 `?model=` 选模型时把 `phi4-mini` 和 `phi4-mini:latest` 视为同一个 tag，Ollama 模型从控制台“去聊天”进来能正确选中，并清掉 URL 里的 `?model=` 避免刷新覆盖用户后续选择。

## 0.10.1.12 — 2026-11-30

### 修复
- 模型盘统计把平台里已拉取的 Ollama 模型也算进去，和页头“已下载 N 个”保持一致；文案改为“本地文件 / Ollama 已拉取”，避免 0 个本地文件被误读成没有模型。
- “去聊天”对 Ollama 清单行改用 registry tag 打开，前台能真正选中并清掉 `?model=`，不会再落到默认模型上。
- 平台自动接入的模型不再显示“删除副本”（清单里没有对应行，点了只会 404）；算力池同理。
- 把没真正拉取到本地的 Ollama 模型设为默认会被拒绝，不再出现“默认模型不可用”。

## 0.10.1.11 — 2026-11-30

### 新增
- 模型页新增「我的模型」筛选，只显示已下载 / 已拉取的模型；已下载模型置顶逻辑保持不变。
- 已就绪模型补齐使用闭环：可直接「设为默认」「去聊天」（打开聊天页并自动选中该模型），本地部署关闭时给出醒目提示和「去部署页开启」入口。
- 模型页新增模型盘统计：已下载占用、半截文件占用、磁盘剩余，并提供「清理半截下载」。
- 新增「删除本地副本」：GGUF 删文件、独立引擎删仓库目录、Ollama 调 `/api/delete`（服务没开时按 manifest 兜底），清单行保留，可重新下载；正在使用或下载中会拒绝。
- 下载前按实际体积预检磁盘余量，空间不够直接返回 507，不会下到一半写满盘。
- 模型页新增统一下载任务条，显示进度、取消和继续；GGUF 与 Ollama 拉取支持真正取消，已下载分片保留，整仓库线程无法中断时如实标注。
- 版本更新支持「跳过此版本」，顶栏和更新卡都不再提醒该版本，但可随时取消跳过或仍要更新。
- 更新卡新增「回滚到上次更新前备份」：复用更新时自动生成的代码备份，只替换程序代码，模型、平台、账号和数据库保留。

### 修复
- 删除模型不再无条件删清单行：本地副本还在时拒绝只删清单，避免用户误以为文件已删除。
- 更新前备份和回滚路径只允许 `data/updates/backups` 内的 zip，拒绝目录穿越。

### 验证
- 新增空间统计、默认模型、删除副本、磁盘预检、半截清理、跳过版本、备份路径校验和页面入口测试。
- 全量测试：`467 passed, 2 skipped`。

## 0.10.1.10 — 2026-11-30

### 优化
- 模型列表按“本机已有”优先排序：使用中的模型排最前，其次是已下载 / 已拉取，再到下载中、下过一半和未下载；同一优先级保持原顺序，刷新不会跳来跳去。
- 分类标题会显示“已下载 N 个置顶”，一眼能看到本机已有的模型。
- 已下载模型不再因为“本地部署已关闭”被状态列盖成“本地已关闭”：仍然显示绿色“已下载”，并提示点“加载并开启”即可使用。

## 0.10.1.9 — 2026-11-30

### 新增
- 控制台顶栏 `API x.x.x` 旁新增版本更新按钮：发现新版本时显示“更新到 vX”并亮橙点；点一下直接检查、确认并自动安装；没有新版本时显示“已是最新”，点一下重新检查。
- 顶栏每 10 分钟自动检查一次 Release，和部署页「版本更新」卡共用同一份状态与进度。
- 一键更新不再只支持 Windows：Linux / macOS 用独立会话启动更新执行器，调用 `stop.sh` / `start.sh` 完成停止和重启；三平台共用下载、校验、备份、替换、健康检查和回滚逻辑。
- 容器部署会识别为“容器部署”，不执行容器内替换，提示在宿主机更新镜像。

### 修复
- 更新成功后状态文件清掉上一次的 `error` / `restored` 并写入新版本号，避免重启后短暂显示旧版本或旧报错。
- 启动/停止脚本输出按 UTF-8 / GBK 自动识别，Windows 更新日志里的中文不再乱码。

### 验证
- 新增 POSIX 启动脚本、GBK/UTF-8 日志读取、POSIX 执行器脱离服务进程、顶栏入口存在性测试。
- 全量测试与旧机 0.10.1.8 → 0.10.1.9 实测见发布说明。

## 0.10.1.8 — 2026-11-30

### 修复
- `stop.ps1` 恢复 UTF-8 BOM。Windows PowerShell 5.1 读取无 BOM 的中文注释时会按 ANSI 解码，吞掉换行并把 `param()` 块解析坏；自动更新会因此报 `stop.ps1 退出码 1`。
- 控制台版本徽标在“上一次更新已完成、但远端又有新版本”时保持“有新版本”，不再被旧 `done` 状态覆盖成“已更新”并隐藏更新按钮。

### 验证
- 两个 `stop.ps1` 均已用 Windows PowerShell 5.1 解析通过。
- 新增脚本 BOM 断言；全量测试通过。

## 0.10.1.7 — 2026-11-30

### 修复
- 更新执行器不再用管道捕获 `start.ps1` 的输出，改为写临时文件。此前新服务可能继承管道，`start.ps1` 已退出但执行器还在等 EOF，状态会卡在 `restarting`。
- 停止、启动脚本的完整输出仍写入 `data/updates/apply.log`，失败时保留退出码和最近输出。

### 验证
- 新增“执行脚本不使用管道”测试；专项测试 12 项通过。
- 旧机实测：`v0.10.1.1 → v0.10.1.7` 可完成下载、备份、停止、替换、启动和版本确认。

## 0.10.1.6 — 2026-11-30

### 修复
- 更新状态记录执行器 PID；服务启动或页面刷新时会检查该进程是否还活着。
- 更新进程被系统结束、机器断电或服务被手动重启后，`applying` 状态会自动转成失败提示，不再一直卡在“更新中”。
- 状态文件里没有 PID 且超过 2 分钟的旧 `applying` 记录也按中断处理。

### 验证
- 新增执行器存活/中断状态识别测试；专项测试 11 项通过。

## 0.10.1.5 — 2026-11-30

### 修复
- Windows 上改用 WMI 创建更新执行器，让它挂在 `WmiPrvSE` 下而不是工作台服务的子进程树里；停止旧服务时不会再连带结束更新进程。
- 更新执行器直接使用基础 Python 解释器，避开 venv 启动器的二次子进程，减少一层被进程树清理误伤的风险。
- 保留 `stop.ps1 -KeepPid` 作为兜底保护。

### 验证
- 临时进程树验证：WMI 创建的进程在父进程被结束后仍存活。
- 全量测试与专项更新测试通过。

## 0.10.1.4 — 2026-11-30

### 修复
- 更新执行器启动后立即释放后端更新锁。此前更新失败且旧服务没有重启时，内存锁一直为占用状态，控制台会卡在“正在更新”，重试按钮不可用。
- 控制台重启探活会先读更新状态：确认失败后直接显示原因和重试，不再等满 2 分钟超时。

### 验证
- 新增更新锁释放测试；专项测试 9 项通过。

## 0.10.1.3 — 2026-11-30

### 修复
- 自动更新停止旧服务时，`stop.ps1` 的进程树清理会把更新执行器一起结束；改为跳过执行器自身 PID，确保停止、替换、启动能完整走完。
- 回滚时健康检查不再固定等 90 秒；旧版本一恢复就立刻更新状态，失败提示能及时显示在控制台。

### 验证
- 新增更新执行器并发保护与回滚健康检查测试；专项测试 8 项通过。

## 0.10.1.2 — 2026-11-30

### 新增

- 控制台部署页新增「版本更新」面板：显示当前版本和 GitHub 最新 Release，支持手动检查更新和一键更新。
- 一键更新会自动下载源码包、校验版本、备份当前程序代码，再由独立进程停止旧服务、替换代码并启动新版本；过程中显示下载和安装进度，重启后自动刷新页面。
- 更新只替换程序代码，`data`、`models`、`platforms`、`.venv` 不会被覆盖；账号、数据库、模型和平台配置都保留。
- 更新失败会自动尝试从备份回滚；回滚也失败时在面板和 `data/updates/apply.log` 中给出明确提示。

### 安全

- 更新接口仅管理员可调用，只从固定的 GitHub 仓库读取 Release，不接受任意下载地址。
- 更新包必须包含 `backend/version.py`，且版本号与 Release 标签一致，否则拒绝安装。

### 验证

- 新增版本比较、Release 选择、更新包校验、接口权限和运行时目录保护测试。

## 0.10.1.1 — 2026-11-30

### 新增

- 模型页新增「按部署平台筛选」下拉框：默认选中推荐平台 Ollama，另有全部平台、llama.cpp、LM Studio、vLLM、Transformers、ComfyUI、其他独立引擎。
- 下拉只展示实际有模型支持的平台并带数量；平台筛选与用途分类、搜索框叠加生效，分类计数会按当前平台重新计算。
- 控制台部署页新增「查看启动日志」入口，可查看 llama.cpp / Ollama / 隧道 / 应用日志尾部，无需再去桌面找日志文件。

### 修复

- 修复 llama.cpp 选中视觉模型时把 `models` 目录当成 GGUF 文件加载、报 `Permission denied` 的问题；现在只接受 `installable=1` 且扩展名为 `.gguf` 的模型，没有可用 GGUF 时启动前明确提示。
- llama.cpp 启动端口增加真实试绑与自动回退，避开被 Hyper-V / WSL / 其他程序占用的 `8080`，依次尝试 `8081`、`8082`、`8083`、`18080`、`18081`；进程退出时回显日志尾部。
- 修复 Ollama 拉取时临时分片被提前改名/删除导致的 `remove ...partial-0: The system cannot find the file specified`；遇到该错误自动重试一次，不清分片、保留断点续传，重试仍失败时给出清理旧分片的明确提示。
- 修复控制台部署请求体被序列化成 `"[object Object]"` 导致的 `Input should be a valid dictionary or object to extract fields from`；普通对象自动 JSON 序列化，`FormData` / `Blob` / `URLSearchParams` 保持原样。
- 修复部署结束或失败后平台状态缓存仍显示「未安装」的问题；部署完成、失败和开关切换后都会清理平台探测与检测缓存。
- 「关闭本地部署」现在会停止工作台自己托管的 llama.cpp、Ollama、LM Studio、vLLM；外部手动启动的服务不强制结束，只在提示中说明。

### 性能

- 控制台轮询降频，页面隐藏时暂停；部署状态增加 TTL 缓存，平台探测、`llama-server --version`、`shutil.which` PATH 查询均增加缓存。
- SQLite 调整为 `synchronous=NORMAL`、`busy_timeout=5000`，httpx / httpcore 日志降级。
- 实测 `/api/models` 热请求从约 `0.797s` 降到 `0.083s`，空闲 60 秒 CPU 增量从约 `1.8–2.1s` 降到约 `1.0s`。

### 升级说明

- 直接覆盖程序文件后重启即可，无需迁移数据库。
- 新机如果仍是从旧的 `v0.10.1.0` 包安装，需要重新拉取本版本或覆盖安装，才能获得 llama.cpp、Ollama 分片重试、启动日志和模型平台筛选修复。

### 验证

- 全量测试：`441 passed, 2 skipped`
- 控制台实测：平台下拉默认 `Ollama（推荐）`，显示 26 个；切到全部平台显示 65 个；切到 llama.cpp 显示 15 个，分类计数同步变化。

## 0.10.1.0 — 2026-11-29

### 新增

- 首次部署向导迁入管理控制台：顶栏「部署向导」入口、硬件体检、平台与模型推荐、一键部署和拉模型，全部在一个弹窗里完成。
- 向导会识别本机已安装的平台，显示「平台已部署」并禁用重复部署；硬件体检区同时列出已部署平台和默认模型。
- 平台已部署时收起平台选择区，模型已下载时收起模型区，新机器仍保留完整的两步选择。
- 部署过程中可以关闭弹窗，顶栏显示「部署中 xx%」进度胶囊并持续轮询；点击胶囊可随时回到进度页。
- 部署向导只对管理员首次进入控制台时自动弹出一次，之后从顶栏按钮手动打开；看过标记保存在 `onboarding_done_users`，可通过接口重置。

### 调整

- 用户端移除部署向导入口、弹窗、进度胶囊和相关样式，导航更干净，也避免普通用户误触部署操作。
- README 更新到 0.10.1.0，补充控制台部署向导说明、`/api/onboarding` 接口和 `onboarding_done_users` 配置项。
- 新增本更新日志，后续版本按此格式记录。

### 升级说明

- 直接覆盖程序文件后重启即可，无需手动迁移数据库；`onboarding_done_users` 不存在时按空列表处理。
- `onboarding_done_users` 中的账号不会再自动弹出；如果旧版前台向导已经记过，控制台也不会重复弹，需要重看可调用 `POST /api/onboarding/reset` 清空标记。

