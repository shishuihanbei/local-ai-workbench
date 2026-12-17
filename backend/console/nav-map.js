/* 控制台 · 导航信息架构（8 工作区）
 *
 * 这里是导航的「唯一权威」：工作区顺序、工作区名、页签显示名、搜索别名。
 * 其它文件（index.html / core.js / tabs.js / shell.js / panels/*.js）
 * 只允许从这里取名字，不要各写一份中文名。
 *
 * 硬约束：
 * 1. 39 个页签 ID 一律沿用旧值：URL hash、权限映射 TAB_MODULES、
 *    ADMIN_PATH_PERMISSIONS、页面内 switchTab("x") 都依赖它，改一个就断链。
 * 2. 每个页签的旧中文名都保留在 aliases 里：侧栏搜索与 Ctrl+K 都认旧名。
 * 3. 只描述「叫什么、放在哪」，不描述「能干什么」——功能仍在各 panel 里。
 */

/* 八个工作区（规范见 docs/ui-redesign-final-spec.md §4.2 与 route-compatibility §3）
 * 4 + 4 + 3 + 7 + 4 + 6 + 7 + 4 = 39；旧页签 ID 仍是唯一稳定路由，工作区只是展示容器 */
const NAV_GROUPS = [
  {
    key: "observe",
    label: "运行与诊断",
    hint: "调用观测、日志、系统诊断与资源监控",
    tabs: ["overview", "requests", "diagnose", "perf"],
  },
  {
    key: "models",
    label: "模型中心",
    hint: "模型仓库、下载任务、引擎部署与多机算力池",
    tabs: ["models", "downloads", "deploy", "cluster"],
  },
  {
    key: "routing",
    label: "模型接入与路由",
    hint: "模型供应商、静态模型路由与智能路由策略",
    tabs: ["providers", "routes", "smart"],
  },
  {
    key: "capability",
    label: "AI 能力中心",
    hint: "智能体、技能、工具、预设、提示词、扩展市场与插件",
    tabs: ["agents", "skills", "tools", "presets", "prompts", "market", "plugins"],
  },
  {
    key: "knowledge",
    label: "知识与内容资产",
    hint: "知识库、资料库、长期记忆与附件解析",
    tabs: ["kb", "library", "memory", "parsing"],
  },
  {
    key: "people",
    label: "用户与协作",
    hint: "用户、组织成员、团队、公告、工单与对话分享",
    tabs: ["users", "partners", "squads", "announcements", "tickets", "conv-shares"],
  },
  {
    key: "portal",
    label: "门户、安全与接入",
    hint: "品牌外观、前台、内容安全、登录认证、API、网络与联网检索",
    tabs: ["org", "front", "moderation", "auth", "api", "network", "websearch"],
  },
  {
    key: "ops",
    label: "系统运维",
    hint: "备份与恢复、操作审计、数据库与程序分发包",
    tabs: ["backup", "audit", "database", "share"],
  },
];

/* label：侧栏与面包屑显示名；hint：鼠标悬停与搜索辅助；old：旧中文名（兼容与别名来源） */
const TAB_META = {
  /* 运行监控 */
  overview: { label: "运行总览", hint: "最近 24 小时调用、成本与延迟汇总", old: "概览", aliases: ["总览", "首页", "仪表盘", "观测"] },
  requests: { label: "调用日志", hint: "请求级事实表 · Token / 延迟 / 成本", old: "调用记录", aliases: ["调用记录", "请求", "日志", "trace"] },
  diagnose: { label: "系统诊断", hint: "数据库、磁盘、端口、模型链路", old: "诊断", aliases: ["诊断", "体检", "诊断包"] },
  perf: { label: "资源监控", hint: "CPU、内存、每块显卡、自适应采样", old: "性能", aliases: ["性能", "硬件", "显卡", "监控"] },

  /* 模型与算力 */
  models: { label: "模型仓库", hint: "本地模型目录 · 分类 · 下载与加载", old: "模型", aliases: ["模型", "模型目录", "在线搜索", "导入"] },
  downloads: { label: "下载任务", hint: "直链 / GitHub / ModelScope / Hugging Face", old: "下载", aliases: ["下载", "下载器", "断点续传", "限速"] },
  providers: { label: "模型供应商", hint: "第三方 OpenAI 兼容接口接入", old: "供应商", aliases: ["供应商", "云端", "key", "接口"] },
  routes: { label: "模型路由", hint: "本地优先 / 云端优先 / 手动", old: "路由", aliases: ["路由", "映射", "本地优先", "云端优先"] },
  smart: { label: "智能路由", hint: "规则 + 模型标签 + 失败备用", old: "智能路由", aliases: ["规则路由", "自动选路", "候选"] },
  deploy: { label: "引擎与部署", hint: "硬件评估 · 平台部署 · 推理引擎状态", old: "部署", aliases: ["部署", "推理引擎", "引擎", "本地部署", "ollama", "llamacpp"] },
  cluster: { label: "多机算力池", hint: "局域网多机 · 同模型副本池 · 统一入口", old: "算力", aliases: ["算力", "集群", "多机", "副本池", "节点"] },

  /* AI 能力与资产 */
  agents: { label: "智能体管理", hint: "人格 · 提示词 · 推荐模型 · 可见范围", old: "智能体", aliases: ["智能体", "人格", "角色", "agent"] },
  skills: { label: "技能管理", hint: "自定义技能 · 提示词注入 · 用户端菜单", old: "技能", aliases: ["技能", "skill"] },
  tools: { label: "工具与媒体", hint: "HTTP 工具 · MCP · 生图视频与素材库", old: "工具", aliases: ["工具", "mcp", "媒体", "生图", "视频", "素材"] },
  presets: { label: "助手预设", hint: "用途提示词与推荐参数", old: "预设", aliases: ["预设", "推荐参数", "用途"] },
  prompts: { label: "提示词中心", hint: "核心提示词 · 技能 · 功能规则 · 热更新", old: "提示词", aliases: ["提示词", "系统提示", "prompt", "模板"] },
  market: { label: "扩展市场", hint: "技能与智能体模板的安装与更新", old: "市场", aliases: ["市场", "扩展", "模板市场", "registry"] },
  kb: { label: "知识库管理", hint: "本地文档 · 自动切块 · 检索增强", old: "知识库", aliases: ["知识库", "检索", "切块", "kb"] },
  library: { label: "资料库管理", hint: "总库 / 个人库 · 重复选用", old: "资料", aliases: ["资料", "资料库", "文档", "总库"] },
  memory: { label: "长期记忆", hint: "默认关闭 · 按账号隔离", old: "记忆", aliases: ["记忆", "偏好", "长期记忆"] },
  plugins: { label: "插件管理", hint: "钩子挂进对话链路 · 总开关默认关闭", old: "插件", aliases: ["插件", "扩展钩子", "plugin"] },

  /* 用户与协作 */
  users: { label: "用户管理", hint: "账号 · 模型权限 · 会话", old: "用户", aliases: ["用户", "账号", "权限", "用户组", "角色"] },
  partners: { label: "组织成员", hint: "账号 · 用户组 · 管理员角色 · 所属小队", old: "伙伴", aliases: ["伙伴", "成员目录", "组织", "部门"] },
  squads: { label: "团队管理", hint: "成员 · 智能体 · 共享对话", old: "小队", aliases: ["小队", "团队", "共享会话"] },
  announcements: { label: "公告管理", hint: "全员公告 · 置顶 · 启停", old: "公告", aliases: ["公告", "通知", "置顶"] },
  tickets: { label: "工单中心", hint: "用户提交 · 分派 · 回复 · 关闭", old: "服务台", aliases: ["服务台", "工单", "客服", "ticket"] },
  "conv-shares": { label: "对话分享管理", hint: "对话快照 · 公开 / 小队 · 撤销", old: "对话分享", aliases: ["对话分享", "分享链接", "快照", "撤销"] },

  /* 门户与访问 */
  org: { label: "品牌与外观", hint: "前端页面 · Logo · 备案 · 安全水印", old: "外观", aliases: ["外观", "品牌", "logo", "备案", "水印"] },
  front: { label: "前台配置", hint: "前台功能开关与图标库", old: "前台功能", aliases: ["前台功能", "入口", "显示开关", "图标"] },
  moderation: { label: "内容安全", hint: "敏感词 · 输入输出检测 · 命中记录", old: "安全", aliases: ["安全", "敏感词", "审核", "拦截"] },
  auth: { label: "登录认证", hint: "QQ / 微信 / 手机号 / 邮箱配置", old: "登录", aliases: ["登录", "注册", "sso", "验证码"] },
  api: { label: "API 接入", hint: "API Key · 内网 / 外网地址 · 调用说明", old: "API", aliases: ["接口", "key", "openai", "调用示例"] },
  network: { label: "网络接入", hint: "本地前端 · 内网穿透 · 公网访问", old: "网络", aliases: ["网络", "穿透", "frp", "公网", "隧道"] },
  websearch: { label: "联网检索", hint: "总开关 · 来源与抓取测试", old: "联网", aliases: ["联网", "搜索", "检索", "抓取"] },

  /* 系统运维与数据 */
  parsing: { label: "附件解析", hint: "附件 OCR · 重新解析 · 解析状态", old: "解析", aliases: ["解析", "ocr", "附件", "重新解析"] },
  backup: { label: "备份与恢复", hint: "备份 · 整机迁移 · 恢复", old: "备份", aliases: ["备份", "迁移", "恢复", "保留策略"] },
  audit: { label: "操作审计", hint: "管理员操作 · 全量留痕 · 只读", old: "审计", aliases: ["审计", "日志", "留痕", "谁改了什么"] },
  database: { label: "数据库管理", hint: "SQLite 主库 · 外部 MySQL/PG · 一键外迁", old: "数据库", aliases: ["数据库", "sql", "外迁", "快照"] },
  share: { label: "程序分发包", hint: "干净程序包 · 对方重建自己的数据", old: "分享", aliases: ["分享", "分享包", "程序包", "干净包"] },
};

/* ---------------- 派生数据：不要在这里再写第二份中文名 ---------------- */

const GROUP_OF = {};
const TAB_LABEL = {};
const TAB_ALIASES = {};
const NAV_GROUP_BY_KEY = {};

NAV_GROUPS.forEach((group) => {
  NAV_GROUP_BY_KEY[group.key] = group;
  group.tabs.forEach((tab) => { GROUP_OF[tab] = group.key; });
});

Object.keys(TAB_META).forEach((tab) => {
  const meta = TAB_META[tab];
  TAB_LABEL[tab] = meta.label;
  /* 旧名永远可用，再叠加常用同义词与页签 ID 本身 */
  const list = [meta.label, meta.old, ...(meta.aliases || []), tab];
  TAB_ALIASES[tab] = [...new Set(list.map((x) => String(x || "").trim()).filter(Boolean))];
});

function navGroupLabel(tab) {
  const group = NAV_GROUP_BY_KEY[GROUP_OF[tab]];
  return group ? group.label : "";
}

function navGroupHint(tab) {
  const group = NAV_GROUP_BY_KEY[GROUP_OF[tab]];
  return group ? group.hint : "";
}

/* 侧栏搜索与命令面板共用：标签、旧名、别名、分组名都算命中 */
function tabMatches(tab, query) {
  const q = String(query || "").trim().toLowerCase();
  if (!q) return true;
  const meta = TAB_META[tab] || {};
  const hay = [TAB_LABEL[tab], meta.hint, meta.old, navGroupLabel(tab), ...(TAB_ALIASES[tab] || [])]
    .join(" ")
    .toLowerCase();
  return hay.includes(q);
}

/* 旧 hash / 别名 / 大小写归一化：按 route-compatibility §2.2 与 §5 解析，
 * 永远返回 39 个规范页签 ID 之一，解析失败返回空串由调用方回退到首个有权限页。 */
function resolveTabId(raw) {
  let text = String(raw == null ? "" : raw).trim();
  try { text = decodeURIComponent(text); } catch (e) { /* 保留原文 */ }
  text = text.replace(/^#/, "").split("?")[0].trim();
  if (!text) return "";
  if (Object.prototype.hasOwnProperty.call(TAB_META, text)) return text;
  const low = text.toLowerCase();
  const byId = Object.keys(TAB_META).find((id) => id.toLowerCase() === low);
  if (byId) return byId;
  const byAlias = Object.keys(TAB_META).find((id) => {
    const names = [id, TAB_LABEL[id], TAB_META[id].old, ...(TAB_META[id].aliases || [])];
    return names.some((name) => String(name || "").trim().toLowerCase() === low);
  });
  if (byAlias) return byAlias;
  if (text.includes("/")) return resolveTabId(text.split("/").filter(Boolean).pop() || "");
  return "";
}

function workspaceTabs(key) {
  const group = NAV_GROUP_BY_KEY[key];
  return group ? group.tabs.slice() : [];
}

function workspaceOf(tab) {
  return GROUP_OF[tab] || "";
}

/* 启动自检：分组总数、每组成员、未知页签、重复页签都必须对得上 */
function navSelfCheck() {
  const problems = [];
  const seen = new Set();
  NAV_GROUPS.forEach((group) => {
    group.tabs.forEach((tab) => {
      if (seen.has(tab)) problems.push(`页签重复：${tab}`);
      seen.add(tab);
      if (!TAB_META[tab]) problems.push(`缺少名称：${tab}`);
    });
  });
  Object.keys(TAB_META).forEach((tab) => {
    if (!seen.has(tab)) problems.push(`未归组：${tab}`);
  });
  return { count: seen.size, groups: NAV_GROUPS.length, problems };
}

export {
  NAV_GROUPS, NAV_GROUP_BY_KEY, TAB_META, GROUP_OF, TAB_LABEL, TAB_ALIASES,
  navGroupLabel, navGroupHint, tabMatches, navSelfCheck,
  resolveTabId, workspaceTabs, workspaceOf,
};
