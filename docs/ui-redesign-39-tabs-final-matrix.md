# 39 个后台页签最终矩阵

- 状态：`ui-redesign-final-spec.md` 的规范性附录 A
- 基线：`e86b8257...`；已核对 `data-tab` 39/39、`pane-*` 39/39、`navSelfCheck()` 39/6/0
- 说明：本表是**设计与实施映射**，不是运行时验收记录。API 为源码中出现的接口前缀；具体 handler 必须在实施时逐个确认。

## 0. 图例

- 模板：O=Overview，L=Resource List，D=Detail，E=Editor，T=Task Center，S=Security Center，M=Maintenance，R=Read-only List。
- 状态：L=Loading，E=Empty，F=Error，S=Success。每格写的是该页**必须**呈现的真实状态，不是通用占位。
- 危险：L1=轻确认（可撤销、单对象）；L2=标准 ConfirmDanger（对象+范围+可恢复性）；L3=输入对象名/确认词+服务端二次校验；L4=高危维护（备份+预览令牌+超级管理员+审计）。完整规范见 `ui-redesign-dangerous-action-spec.md`。
- 移动：A=全功能；B=列表/卡片+全屏详情；C=只读/桌面编辑；D=桌面优先，移动端禁止高危动作。
- 权限：模块键来自 `security.py` 的 `PERMISSION_MODULES`；所有后台路由还需管理员身份；未登记路径 403。`diagnose/bundle` 额外要求 `audit`。
- 路由：所有页签旧 hash 均为 `#<id>`，例如 `#models`、`#conv-shares`；工作区不新增必须依赖的 URL。详见 `ui-redesign-route-compatibility.md`。

## 1. 总览

| 指标 | 结果 |
|---|---:|
| 旧页签 ID | 39 |
| 已映射工作区 | 8 |
| 已定义页面模板 | 39/39 |
| 已定义主要信息/操作 | 39/39 |
| 已定义 API 前缀/权限 | 39/39 |
| 已定义 L/E/F/S | 39/39 |
| 已定义危险级别/移动方式 | 39/39 |
| 有独立页面稿或子页稿 | 7/39 |
| 以工作区首页为设计锚点 | 32/39 |
| 有任一页面级设计引用 | 39/39 |
| 有工作区首页稿 | 8/8 |
| 运行时验收 | 0/39（未执行） |


## 2. 运行与诊断

| ID / hash | 页面 / 子视图 | 模板 | 主要信息 | 主要操作 | API 依赖 | 权限模块 | L / E / F / S | 危险 | 移动 | 设计稿 |
|---|---|---|---|---|---|---|---|---|---|---|
| `overview`<br>`#overview` | 运行总览<br>总览 | O | 24h 请求量、Token、成本、延迟、失败率；趋势；健康项；待处理 | 切时间范围；下钻调用/诊断；刷新 | /api/admin/overview；/api/admin/dashboard；/api/admin/telemetry/*；/api/admin/feedback | overview | L KPI/图骨架；E 窗口无数据→说明并切范围；F 单卡错误+重试；S 刷新时间/数据源 | 无 | A 全功能；KPI 单列、图横向滚动 | 页面：admin-overview.svg / admin-overview-dark.svg |
| `requests`<br>`#requests` | 调用日志<br>调用明细 | L+D | 请求级事实：时间、用户、模型、Token、延迟、成本、状态、trace | 组合筛选；分页；详情抽屉；复制 trace | /api/admin/requests；/api/admin/trace/{id} | requests | L 表骨架；E 无请求→清筛选；F 加载失败+retry+trace；S 详情字段一致 | 无 | B 卡片列表；trace 可复制 | 工作区首页：admin-overview.svg；子页否，按本表字段与状态 |
| `diagnose`<br>`#diagnose` | 系统诊断<br>体检 | S+L | 数据库、磁盘、端口、模型链路、GPU、运行时后端；严重度与建议 | 运行检查；分组折叠；下载脱敏诊断包 | /api/admin/diagnose；/api/admin/diagnose/bundle | overview（bundle→audit） | L 分组骨架；E 未运行→开始；F 单项失败保留其余；S 完成时间/严重度 | L1 诊断包导出（敏感，bundle 需 audit 权限） | A 全功能；检查项折叠；诊断包下载 | 工作区首页：admin-overview.svg；子页否，按本表字段与状态 |
| `perf`<br>`#perf` | 资源监控<br>资源曲线 | O | CPU、内存、每卡显存、采样间隔、数据新鲜度、不支持标记 | 切范围/分辨率；暂停轮询；查看 GPU 策略 | /api/admin/telemetry/*；/api/admin/gpu/policy | overview | L 图骨架；E 无遥测/不支持；F 采样失败/过期；S 最后采样时间 | L2 GPU 策略写入 | A 单图 + 时间选择；离开停轮询 | 工作区首页：admin-overview.svg；子页否，按本表字段与状态 |


## 3. 模型中心

| ID / hash | 页面 / 子视图 | 模板 | 主要信息 | 主要操作 | API 依赖 | 权限模块 | L / E / F / S | 危险 | 移动 | 设计稿 |
|---|---|---|---|---|---|---|---|---|---|---|
| `models`<br>`#models` | 模型仓库<br>模型目录 | L+D | 模型卡：名称、来源、大小、量化、适配建议、加载状态、磁盘预算 | 搜索筛选；导入；下载；加载/停止；删除 | /api/models；/api/admin/models；/api/admin/downloads | models | L 卡片骨架；E 无模型→导入/在线找；F 加载失败原因；S 状态回读 | L3 删除模型文件；L2 停止运行 | B 卡片列表；危险操作入更多菜单 | 页面：admin-model-center.svg；detail：admin-model-detail.svg |
| `downloads`<br>`#downloads` | 下载任务<br>下载队列 | T | 任务：来源、进度、速度、剩余、哈希、错误、并发 | 暂停/继续/取消/重试；清理已完成 | /api/admin/downloads | models | L 队列表骨架；E 无任务；F 失败原因+重试；S 完成+哈希 | L2 取消/删除；L3 清理已完成 | B 任务卡；取消/重试 | 页面：admin-download-tasks.svg |
| `deploy`<br>`#deploy` | 引擎与部署<br>引擎部署 | T+E | 引擎/平台、版本、来源、目录、运行状态、日志、安装进度 | 安装/启动/停止/重启；查看日志；校验 | /api/engines；/api/system/local-deploy；/api/system/install-*；/api/system/hardware；/api/system/logs | deploy | L 状态骨架；E 未安装→向导；F 安装/启动失败；S 运行状态+版本 | L2 安装/重启；L3 卸载 | B 状态卡 + 只读日志 | 工作区首页：admin-model-center.svg；安装向导按本表字段与状态 |
| `cluster`<br>`#cluster` | 多机算力池<br>节点与副本 | L+D | 节点、配对、证书、心跳、负载、副本池、离线/维护 | 配对；审批；维护；移除；查看证书 | /api/admin/cluster；/api/admin/cluster/* | cluster | L 节点骨架；E 无节点→配对；F 离线/证书错误；S 心跳时间 | L3 移除节点/重置证书 | B 节点卡；移除移动端禁用 | 工作区首页：admin-model-center.svg；子页否，按本表字段与状态 |


## 4. 模型接入与路由

| ID / hash | 页面 / 子视图 | 模板 | 主要信息 | 主要操作 | API 依赖 | 权限模块 | L / E / F / S | 危险 | 移动 | 设计稿 |
|---|---|---|---|---|---|---|---|---|---|---|
| `providers`<br>`#providers` | 模型供应商<br>供应商 | L+E | 类型、BaseURL、Key 状态、模型清单、价格/能力、健康 | 新增/编辑；测试连接；启停；删除；拉取模型清单 | /api/admin/providers；/api/admin/provider* | providers | L 卡片骨架；E 无供应商→添加；F 测试失败；S 测试与保存分离 | L3 删除供应商；L3 替换 Key | B 列表 + 全屏编辑；密钥只写 | 页面：admin-provider-editor.svg |
| `routes`<br>`#routes` | 模型路由<br>静态路由 | E | 本地/云端顺序、模型映射 JSON、备用策略、解析预览 | 编辑；校验；预览；保存；重置 | /api/admin/routes | routes | L 表单骨架；E 无路由→创建；F JSON/冲突错误；S 解析预览 | L2 覆盖现有路由 | C 只读预览；编辑桌面 | 工作区首页：admin-routing-home.svg；子页否 |
| `smart`<br>`#smart` | 智能路由<br>智能策略 | E | 规则优先级、模型标签、冲突、回退顺序、命中解释 | 新增规则；排序；模拟请求；启停 | /api/admin/smart-routing | routes | L 规则骨架；E 无规则→模板；F 冲突/模拟失败；S 命中链 | L2 覆盖策略 | C 规则只读；编辑桌面 | 工作区首页：admin-routing-home.svg；子页否 |


## 5. AI 能力中心

| ID / hash | 页面 / 子视图 | 模板 | 主要信息 | 主要操作 | API 依赖 | 权限模块 | L / E / F / S | 危险 | 移动 | 设计稿 |
|---|---|---|---|---|---|---|---|---|---|---|
| `agents`<br>`#agents` | 智能体管理<br>智能体 | L+E | 人格、提示词、推荐模型、可见范围、版本、启停 | 新建/编辑/复制/启停/删除/版本 | /api/admin/agents；/api/admin/agent-templates | agents | L 列表骨架；E 无智能体；F 保存/版本失败；S 已保存/生效 | L2 删除/停用 | B 列表 + 全屏编辑 | 工作区首页：admin-capability-home.svg；子页否 |
| `skills`<br>`#skills` | 技能管理<br>技能 | L+E | 来源、提示词注入、前台可见性、启用权限、版本 | 导入/编辑/启停/删除 | /api/admin/skills；/api/admin/agent-skills | skills | L 表骨架；E 无技能；F 导入失败；S 已启用 | L2 删除/禁用 | B 卡片列表 + 编辑 | 工作区首页：admin-capability-home.svg；子页否，按本表字段与状态 |
| `tools`<br>`#tools` | 工具与媒体<br>工具与媒体 | L+E | HTTP 工具/MCP/生图视频/素材；URL、方法、超时、角色、密钥、权限 | 新增；试跑；审批；启停；删除；素材浏览 | /api/admin/tools；/api/admin/mcp/*；/api/media/*；/api/admin/image/* | agents + mcp | L 分区骨架；E 无工具；F 试跑/加载失败；S 工具结果/审批状态 | L2 删除工具；L3 MCP 授权 | B 列表 + 全屏编辑/试跑 | 工作区首页：admin-capability-home.svg；子页否，按本表字段与状态 |
| `presets`<br>`#presets` | 助手预设<br>助手预设 | L+E | 用途、模型门槛、知识库策略、排序、前台显示 | 新建/编辑/排序/启停/删除 | /api/admin/presets | prompts | L 列表骨架；E 无预设；F 保存失败；S 前端入口更新 | L2 删除/停用 | B 列表 + 编辑 | 工作区首页：admin-capability-home.svg；子页否，按本表字段与状态 |
| `prompts`<br>`#prompts` | 提示词中心<br>提示词资产 | L+E | 资产分组、草稿、版本、生效来源、热更新、回滚 | 编辑；预览；发布；回滚；对比 | /api/admin/prompts；/api/admin/agent-prompts | prompts | L 版本骨架；E 无资产；F 发布冲突；S 生效版本 | L3 发布/回滚 | C 只读版本；编辑桌面 | 工作区首页：admin-capability-home.svg；子页否，按本表字段与状态 |
| `market`<br>`#market` | 扩展市场<br>市场 | L+D | 来源、版本、SHA256、审批、安装、更新、卸载 | 刷新源；批准/驳回；安装/更新/卸载 | /api/admin/marketplace；/api/admin/marketplace/* | plugins | L 列表骨架；E 无包；F 下载/校验失败；S 安装状态 | L3 安装/卸载/批准 | B 卡片；安装桌面 | 工作区首页：admin-capability-home.svg；子页否，按本表字段与状态 |
| `plugins`<br>`#plugins` | 插件管理<br>插件运行时 | L+E | 总开关、单插件、来源、钩子、加载错误、超时 | 启停；重载；查看日志；卸载 | /api/admin/plugins | plugins | L 插件骨架；E 未发现/默认关；F 加载错误；S 运行状态 | L2 卸载/重载 | B 卡片 | 工作区首页：admin-capability-home.svg；子页否，按本表字段与状态 |


## 6. 知识与内容资产

| ID / hash | 页面 / 子视图 | 模板 | 主要信息 | 主要操作 | API 依赖 | 权限模块 | L / E / F / S | 危险 | 移动 | 设计稿 |
|---|---|---|---|---|---|---|---|---|---|---|
| `kb`<br>`#kb` | 知识库管理<br>知识库 | L+D | 公共/个人、切块、嵌入、索引、配额、检索测试 | 创建；导入；重建索引；检索测试；删除 | /api/kb；/api/kb/* | kb | L 知识库骨架；E 无知识库；F 嵌入/索引失败；S 索引版本/时间 | L3 删除/重建 | B 列表 + 详情 | 工作区首页：admin-knowledge-home.svg；子页否 |
| `library`<br>`#library` | 资料库管理<br>资料库 | L+D | 总库/个人库、分类、去重、引用、预览、权限 | 上传/导入/编辑/删除/预览 | /api/library；/api/library/* | library | L 列表骨架；E 无资料；F 上传/解析失败；S 引用数 | L3 删除被引用资料 | B 列表 + 预览 | 工作区首页：admin-knowledge-home.svg；子页否，按本表字段与状态 |
| `memory`<br>`#memory` | 长期记忆<br>个人记忆 | L+D | 默认关、用户隔离、来源/时间、条数、可见范围 | 总开关；逐条删除；清空 | /api/admin/memory；/api/admin/memory/* | memory | L 列表骨架；E 未启用/空；F 读取失败；S 开关生效 | L3 清空记忆 | B 列表；清空桌面 | 工作区首页：admin-knowledge-home.svg；子页否，按本表字段与状态 |
| `parsing`<br>`#parsing` | 附件解析<br>解析流水线 | T | 附件、OCR/解析、重试、失败、大小/格式、队列、原文关联 | 上传；重试；查看原文/提取；删除 | /api/admin/uploads；/api/file；/api/chat/file | parsing | L 队列表骨架；E 无任务；F 失败原因；S 提取完成 | L2 删除原件/重试 | B 任务卡 | 工作区首页：admin-knowledge-home.svg；子页否，按本表字段与状态 |


## 7. 用户与协作

| ID / hash | 页面 / 子视图 | 模板 | 主要信息 | 主要操作 | API 依赖 | 权限模块 | L / E / F / S | 危险 | 移动 | 设计稿 |
|---|---|---|---|---|---|---|---|---|---|---|
| `users`<br>`#users` | 用户管理<br>人员账号 | L+D | 账号、角色、模型权限、配额、会话、状态、数据保留 | 创建/编辑/禁用/删除/重置密码/查看会话 | /api/admin/users；/api/admin/roles；/api/admin/groups；/api/users | users | L 表骨架；E 无用户；F 保存/删除冲突；S 回读状态 | L3 删除/禁用/重置密码 | B 列表 + 全屏详情 | 页面：admin-users-home.svg；permission：admin-permission-matrix.svg |
| `partners`<br>`#partners` | 组织成员<br>组织目录 | L+D | 部门、管理员角色、所属团队、身份关系；与账号去重 | 编辑关系；分配角色；移除 | /api/admin/partners | partners | L 组织骨架；E 无成员；F 角色冲突；S 关系保存 | L3 移除管理员角色 | B 列表 + 详情 | 工作区首页：admin-users-home.svg；子页否，按本表字段与状态 |
| `squads`<br>`#squads` | 团队管理<br>团队 | L+D | 成员、智能体、共享对话、访问权限 | 建队；加成员；移除；共享 | /api/admin/squads | squads | L 团队骨架；E 无团队；F 移除失败；S 成员即时失效 | L2 移除成员；L3 删除团队 | B 卡片 + 详情 | 工作区首页：admin-users-home.svg；子页否，按本表字段与状态 |
| `announcements`<br>`#announcements` | 公告管理<br>公告 | L+E | 草稿/发布/置顶/到期/撤回；已读状态分离 | 新建/编辑/发布/置顶/撤回 | /api/admin/announcements | announcements | L 列表骨架；E 无公告；F 发布失败；S 发布状态 | L2 撤回/删除 | B 列表 + 编辑 | 工作区首页：admin-users-home.svg；子页否，按本表字段与状态 |
| `tickets`<br>`#tickets` | 工单中心<br>服务台 | T+D | 提交、分派、回复、关闭、重开、附件、通知 | 分派；回复；关闭；重开 | /api/admin/tickets | tickets | L 工单骨架；E 无工单；F 回复失败；S 状态更新 | L1 关闭工单 | B 列表 + 详情 | 工作区首页：admin-users-home.svg；子页否，按本表字段与状态 |
| `conv-shares`<br>`#conv-shares` | 对话分享管理<br>对话分享 | L+D | 快照、公开/团队、有效期、撤销、访问审计 | 查看；撤销；清理过期 | /api/admin/shares | conv_shares | L 分享骨架；E 无分享；F 撤销失败；S 链接失效 | L2 撤销分享 | B 列表 + 详情 | 工作区首页：admin-users-home.svg；子页否，按本表字段与状态 |


## 8. 门户、安全与接入

| ID / hash | 页面 / 子视图 | 模板 | 主要信息 | 主要操作 | API 依赖 | 权限模块 | L / E / F / S | 危险 | 移动 | 设计稿 |
|---|---|---|---|---|---|---|---|---|---|---|
| `org`<br>`#org` | 品牌与外观<br>品牌 | E | 品牌名、Logo、主题、备案、法务链接、安全水印 | 上传/预览/保存/重置 | /api/admin/org；/api/admin/org/logo | org | L 表单骨架；E 默认品牌；F 图片校验失败；S 预览/生效 | L2 替换 Logo/重置品牌 | A 分组表单 | 工作区首页：admin-portal-security-home.svg；子页否 |
| `front`<br>`#front` | 前台配置<br>前台功能 | E | 功能注册表、排序、图标、可见性、权限、生效预览 | 开关；排序；预览；保存 | /api/admin/front-features；/api/admin/front-icons | front | L 注册表骨架；E 无功能；F 保存失败；S 前端预览 | L2 关闭前台功能 | A 开关列表 | 工作区首页：admin-portal-security-home.svg；子页否，按本表字段与状态 |
| `moderation`<br>`#moderation` | 内容安全<br>内容安全 | S+L | 输入/输出规则、命中记录、误报、优先级、启停 | 增删规则；启停；处理命中 | /api/admin/moderation；/api/admin/moderation/* | moderation | L 规则骨架；E 无规则；F 保存失败；S 命中记录 | L2 删除规则 | B 列表 + 编辑 | 工作区首页：admin-portal-security-home.svg；子页否，按本表字段与状态 |
| `auth`<br>`#auth` | 登录认证<br>登录方式 | S+E | QQ/微信/手机/邮箱、回调、密钥掩码、保底密码 | 配置；测试；启停；密钥轮换 | /api/admin/auth-providers | auth | L 分步骨架；E 未配置；F 回调/测试失败；S 测试通过 | L3 替换 Secret/停用登录方式 | A 分步表单；密钥只写 | 工作区首页：admin-portal-security-home.svg；子页否，按本表字段与状态 |
| `api`<br>`#api` | API 接入<br>API 凭证 | S+L | Key、作用域、最后使用、示例、轮换、撤销 | 创建；复制一次；轮换；撤销 | /api/api-keys | api | L Key 骨架；E 无 Key；F 创建失败；S 仅显示一次 | L3 撤销/轮换 | B Key 卡 + 创建全屏 | 工作区首页：admin-portal-security-home.svg；子页否，按本表字段与状态 |
| `network`<br>`#network` | 网络接入<br>网络发布 | E+S | 本地/反代/穿透/公网、探测、凭证、日志 | 配置；探测；启停隧道；查看日志 | /api/tunnel；/api/tunnel/* | network | L 状态骨架；E 未启用；F 探测失败；S 真实连通 | L2 停止隧道；L3 替换凭证 | C 只读状态；编辑桌面 | 工作区首页：admin-portal-security-home.svg；子页否，按本表字段与状态 |
| `websearch`<br>`#websearch` | 联网检索<br>外部检索 | E | 总开关、来源、超时、抓取测试、数据出站提示 | 开关；编辑；测试 | /api/system/websearch | websearch | L 设置骨架；E 默认关；F 抓取失败；S 关闭即失效 | L1 关闭联网 | A 设置卡 | 工作区首页：admin-portal-security-home.svg；子页否，按本表字段与状态 |


## 9. 系统运维

| ID / hash | 页面 / 子视图 | 模板 | 主要信息 | 主要操作 | API 依赖 | 权限模块 | L / E / F / S | 危险 | 移动 | 设计稿 |
|---|---|---|---|---|---|---|---|---|---|---|
| `backup`<br>`#backup` | 备份与恢复<br>备份 | M | 自动/手动、校验、保留策略、恢复预览、回滚点 | 创建；校验；恢复；删除；下载 | /api/system/backup*；/api/system/restore；/api/system/migration | backup | L 备份骨架；E 无备份；F 校验失败；S 恢复点/校验结果 | L4 恢复；L3 删除备份 | D 只读；恢复桌面；高危禁用 | 页面：admin-backup-database.svg |
| `audit`<br>`#audit` | 操作审计<br>审计 | R | 操作者、对象、结果、时间、trace；只读 | 筛选；分页；查看；受权导出 | /api/admin/audit；/api/system/audit | audit | L 表骨架；E 无记录；F 加载失败；S 只读事实 | 无（只读；导出受审计） | B 卡片列表 | 工作区首页：admin-ops-home.svg；子页否 |
| `database`<br>`#database` | 数据库管理<br>数据库 | M | SQLite/外部、迁移、表、大小、quick_check、外迁 | 测试连接；迁移；备份；只读查询 | /api/admin/database；/api/admin/database/* | database | L 状态骨架；E 无外部库；F 连接/迁移失败；S 检查通过 | L4 迁移/SQL/导入 | D 只读；SQL 桌面；高危禁用 | 页面：admin-backup-database.svg |
| `share`<br>`#share` | 程序分发包<br>程序包 | T+L | 干净包、manifest、版本、SHA256、兼容范围；不含账号/密钥/DB | 生成；校验；下载；删除 | /api/system/share* | share | L 包骨架；E 无包；F 构建/校验失败；S SHA/清单 | L2 删除包 | B 状态卡；生成桌面 | 工作区首页：admin-ops-home.svg；子页否，按本表字段与状态 |

## 10. 覆盖结论

- **39/39 有旧 ID、旧 hash、工作区、子视图、模板、信息、操作、API 前缀、权限、L/E/F/S、危险级别、移动方式、设计稿判断。**
- 39/39 保留旧 ID；没有删除、改名或新增第 40 个一级页签。
- 7/39 有独立页面稿或子页稿：`overview`、`models`、`downloads`、`providers`、`users`、`backup`、`database`。
- 其余 32/39 以工作区首页为设计锚点：运行与诊断、模型中心、模型接入与路由、AI 能力中心、知识与内容资产、用户与协作、门户安全、系统运维 8 个工作区均已有首页稿。
- 合计 39/39 有页面级设计引用；但“工作区首页锚点”不等于该子页已有独立稿，子页必须按本表字段、操作和状态逐项实现与验收。
- 运行时 0/39：本阶段未启动应用、未点击页面、未验证真实 API/权限/数据库；实施阶段必须逐页补证据。

## 11. 差异保留原则

相同模板只复用布局和组件，以下内容禁止被模板抹平：

1. 对象主键与生命周期不同：模型、下载任务、供应商、用户、备份、数据库不能共用一套状态词。
2. 权限模块不同：`diagnose/bundle` 需要 `audit`，`tools` 同时涉及 `agents` 与 `mcp`，`presets` 归 `prompts`，`market` 归 `plugins`。
3. 危险等级不同：模型删除是 L3，备份恢复/数据库迁移是 L4，关闭工单是 L1。
4. 移动能力不同：密钥、SQL、恢复、证书等敏感编辑在移动端只读或禁用。
5. 设计稿覆盖不同：有独立稿的页面按稿验收；无独立稿的页面按本表字段和状态逐项验收。

## 12. 关联文件

- 权威规格：`ui-redesign-final-spec.md`
- 用户流程：`ui-redesign-user-journey-final.md`
- 权限审计：`ui-redesign-permission-audit-matrix.md`
- 路由：`ui-redesign-route-compatibility.md`
- 危险操作：`ui-redesign-dangerous-action-spec.md`
- 验收：`ui-redesign-final-acceptance-checklist.md`
