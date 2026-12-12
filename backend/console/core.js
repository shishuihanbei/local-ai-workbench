/* 控制台 · 全局状态、登录与外壳、品牌水印、导航与权限 | 原 console.js 第 1–265 行
 * 已迁到 ES Module：请求层与 DOM 工具直接 import shared，不再保留同名转发；
 * 本文件的状态与函数在末尾挂回 window，供迁移期其它模块按老名字调用。
 */
import { token } from "./shared/api.js";
import { $ } from "./shared/dom.js";
/* 导航的唯一权威（分组、页签名、别名）都在 nav-map.js，本文件只负责渲染与交互 */
import { NAV_GROUPS, TAB_LABEL, TAB_ALIASES, TAB_META, GROUP_OF, WORKSPACE_HOME, tabMatches, navSelfCheck } from "./nav-map.js";

/* 管理控制台（后端自带）：硬件探测、平台部署、模型清单与建议 */
const REMEMBER_USER_KEY = "wb_console_username";
const REMEMBER_FLAG_KEY = "wb_console_remember";

function rememberedConsoleUser() {
  try {
    if (localStorage.getItem(REMEMBER_FLAG_KEY) === "0") return "";
    return localStorage.getItem(REMEMBER_USER_KEY) || "";
  } catch (e) { return ""; }
}

function saveConsoleUser(name) {
  try {
    const box = $("rememberUser");
    const on = !box || box.checked;
    localStorage.setItem(REMEMBER_FLAG_KEY, on ? "1" : "0");
    if (on) localStorage.setItem(REMEMBER_USER_KEY, name);
    else localStorage.removeItem(REMEMBER_USER_KEY);
  } catch (e) { /* 隐私模式忽略 */ }
}
const S = { hw: null, models: null, install: null, timer: null, installing: false, localBusy: false, localEnabled: true, modelCategory: "all", modelSearch: "", modelPlatform: "", modelOnlyReady: false, cluster: null, clusterEditNode: 0, clusterEditPool: 0, clusterMembers: [], cookieSession: false };
const MODEL_CATEGORY_ORDER = [
  ["text", "文字 / 对话"], ["code", "代码 / 编程"], ["vision", "多模态 / 视觉"],
  ["ocr", "OCR / 文档"], ["image", "绘画 / 图像"], ["video", "视频生成"],
  ["audio", "语音 / 音频"], ["embedding", "向量 / 检索"], ["rerank", "重排序"],
];

/* 请求层、DOM 小工具已经搬到 shared/ 的 ES Module 里，本文件按名 import 使用；
 * 其它模块也直接 import，window 上的同名兼容由 shared/bridge.js 负责。 */

function signedIn() { return !!(token() || S.cookieSession); }

function showLogin(setup = false) {
  S.setupMode = !!setup;
  if (S.tunnelTimer) { clearInterval(S.tunnelTimer); S.tunnelTimer = null; }
  try {
    if (location.hash || location.search) history.replaceState(null, "", location.pathname);
  } catch {}
  const brandName = S.branding && S.branding.org_name ? S.branding.org_name : "本地 AI 工作台";
  document.title = `管理控制台 · ${brandName}`;
  const wm = $("wbWatermark");
  if (wm) wm.remove();
  $("loginWrap").hidden = false;
  $("main").hidden = true;
  $("tabs").hidden = true;
  $("navToggle").hidden = true;
  const navSearch = $("navSearch");
  if (navSearch) navSearch.value = "";
  closeNav();
  $("refreshBtn").hidden = true;
  $("refreshBtn").disabled = false;
  $("refreshBtn").textContent = "刷新数据";
  $("logoutBtn").hidden = true;
  const headerUpdate = $("headerUpdateBtn");
  if (headerUpdate) headerUpdate.hidden = true;
  $("frontendBtn").hidden = true;
  $("tunnelBtn").hidden = true;
  const pageGuideBtn = $("pageGuideBtn");
  if (pageGuideBtn) pageGuideBtn.hidden = true;
  closePageGuide(false);
  $("loginTitle").textContent = setup ? "初始化管理员" : "登录控制台";
  $("loginDesc").textContent = setup
    ? "这台机器还没有管理员账号：下面预填的 admin 就是即将创建的第一个管理员，可以改成别的用户名"
    : "使用工作台管理员账号";
  $("confirmRow").hidden = !setup;
  const rememberRow = $("rememberRow");
  if (rememberRow) rememberRow.hidden = setup;
  $("loginBtn").textContent = setup ? "初始化并进入" : "进入";
  $("alert").textContent = "";
  const rememberBox = $("rememberUser");
  if (rememberBox) {
    try { rememberBox.checked = localStorage.getItem(REMEMBER_FLAG_KEY) !== "0"; } catch (e) { rememberBox.checked = true; }
  }
  $("u").value = setup ? "admin" : rememberedConsoleUser();
  $("p").value = "";
  $("p2").value = "";
  $("p").focus();
}
function showMain() {
  $("loginWrap").hidden = true;
  $("main").hidden = false;
  $("tabs").hidden = false;
  $("navToggle").hidden = false;
  $("refreshBtn").hidden = false;
  $("logoutBtn").hidden = false;
  $("frontendBtn").hidden = false;
  const pageGuideBtn = $("pageGuideBtn");
  if (pageGuideBtn) pageGuideBtn.hidden = false;
  $("tunnelBtn").hidden = false;
  loadFrontendSettings().catch(() => {});
}

function applyBranding(branding, username) {
  if (!branding) return;
  S.branding = branding;
  const name = String(branding.org_name || "本地 AI 工作台").trim() || "本地 AI 工作台";
  document.title = `管理控制台 · ${name}`;
  document.querySelectorAll("[data-brand-name]").forEach((el) => { el.textContent = name; });
  renderWatermark(branding, username);
}

function renderWatermark(branding, username) {
  const old = $("wbWatermark");
  if (old) old.remove();
  if (!branding || !branding.watermark_enabled || !username) return;
  const org = String(branding.org_name || "本地 AI 工作台");
  const text = String(branding.watermark_text || "{user} · {org}")
    .replaceAll("{user}", username).replaceAll("{org}", org)
    .replaceAll("{date}", new Date().toLocaleDateString("zh-CN"));
  const layer = document.createElement("div");
  layer.id = "wbWatermark";
  layer.className = "watermark-layer";
  layer.setAttribute("aria-hidden", "true");
  for (let i = 0; i < 60; i++) {
    const span = document.createElement("span");
    span.textContent = text;
    span.style.left = ((i % 6) * 18 - 8) + "%";
    span.style.top = (Math.floor(i / 6) * 13 - 6) + "%";
    layer.appendChild(span);
  }
  document.body.appendChild(layer);
}

const TAB_MODULES = {
  overview: "overview", org: "org", moderation: "moderation", requests: "requests", users: "users", skills: "skills",
  prompts: "prompts",
  presets: "prompts",
  tools: "agents",
  front: "front",
  agents: "agents", partners: "partners", squads: "squads", announcements: "announcements",
  tickets: "tickets", "conv-shares": "conv_shares",
  auth: "auth", providers: "providers", routes: "routes", smart: "routes", api: "api",
  network: "network", websearch: "websearch", parsing: "parsing",
  deploy: "deploy", cluster: "cluster", models: "models",
  kb: "kb", library: "library", memory: "memory", backup: "backup",
  audit: "audit", database: "database", share: "share",
  plugins: "plugins", market: "plugins", perf: "overview", downloads: "models",
  diagnose: "overview",
};

function applyAdminPermissions(user) {
  S.me = user || null;
  if (!user || user.role !== "admin") {
    S.adminPermissions = null;
    document.querySelectorAll("#tabs .tab").forEach((btn) => { btn.hidden = false; });
    updateNavGroups();
    return;
  }
  S.adminPermissions = Array.isArray(user.admin_permissions) ? user.admin_permissions : [];
  document.querySelectorAll("#tabs .tab").forEach((btn) => {
    const module = TAB_MODULES[btn.dataset.tab];
    btn.hidden = !!module && !S.adminPermissions.includes(module);
  });
  updateNavGroups();
}

function updateNavGroups() {
  const groups = [...document.querySelectorAll("#tabs .nav-group")];
  groups.forEach((group) => {
    const visible = [...group.querySelectorAll(".tab")].filter((btn) => !btn.hidden && !btn.classList.contains("nav-away"));
    group.hidden = visible.length === 0;
  });
  const empty = $("navEmpty");
  if (empty) empty.hidden = groups.some((group) => !group.hidden);
}

/* ------------------------------------------------ 侧边栏渲染（分组 / 折叠 / 搜索） */
/* 三种状态互不干扰：
 * 1) 折叠——用户在桌面端手动收起某个分组，记进 localStorage；
 * 2) 搜索——有查询词时临时展开全部分组，只留命中项；
 * 3) 抽屉——窄屏用 body.nav-open，折叠状态在这时一律不生效。
 */
const NAV_COLLAPSE_KEY = "wb_console_nav_collapsed";

function navCollapsedSet() {
  try {
    const raw = JSON.parse(localStorage.getItem(NAV_COLLAPSE_KEY) || "[]");
    return new Set(Array.isArray(raw) ? raw.filter((x) => typeof x === "string") : []);
  } catch (e) { return new Set(); }
}

function saveNavCollapsed(set) {
  try { localStorage.setItem(NAV_COLLAPSE_KEY, JSON.stringify([...set])); } catch (e) {}
}

function navIsMobile() {
  try { return window.matchMedia("(max-width: 980px)").matches; } catch (e) { return false; }
}

function applyNavCollapse() {
  const collapsed = navCollapsedSet();
  document.querySelectorAll("#navGroups .nav-group").forEach((group) => {
    const on = !navIsMobile() && collapsed.has(group.dataset.group);
    group.classList.toggle("collapsed", on);
    const head = group.querySelector(".nav-group-head");
    if (head) head.setAttribute("aria-expanded", on ? "false" : "true");
  });
}

function toggleNavGroup(key) {
  if (!key) return;
  const set = navCollapsedSet();
  if (set.has(key)) set.delete(key);
  else set.add(key);
  saveNavCollapsed(set);
  applyNavCollapse();
}

/* 切页时把所在分组展开，避免「点到了但看不见」 */
function expandNavGroupOf(tab) {
  const key = GROUP_OF[tab];
  if (!key) return;
  const set = navCollapsedSet();
  if (!set.has(key)) return;
  set.delete(key);
  saveNavCollapsed(set);
  applyNavCollapse();
}

/* 导航图标：按八个业务工作区给统一线性图标，不额外引入图标库 */
const NAV_GROUP_ICONS = {
  run: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 12h4l2.5-6 4.5 12 3-6H21"/></svg>`,
  models: `<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="7" y="7" width="10" height="10" rx="2"/><path d="M10 3v2M14 3v2M10 19v2M14 19v2M3 10h2M3 14h2M19 10h2M19 14h2"/></svg>`,
  routing: `<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="6" cy="6" r="2.2"/><circle cx="18" cy="18" r="2.2"/><path d="M8.2 6h4.3a3 3 0 0 1 3 3v6M10 18h-2.8a3 3 0 0 1-3-3V9"/><path d="M15.5 13.5l2.5 2.5 2.5-2.5"/></svg>`,
  capability: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3l2.4 6.6L21 12l-6.6 2.4L12 21l-2.4-6.6L3 12l6.6-2.4L12 3z"/></svg>`,
  knowledge: `<svg viewBox="0 0 24 24" aria-hidden="true"><ellipse cx="12" cy="6" rx="7" ry="2.8"/><path d="M5 6v6c0 1.5 3.1 2.8 7 2.8s7-1.3 7-2.8v-6"/><path d="M5 12v6c0 1.5 3.1 2.8 7 2.8s7-1.3 7-2.8v-6"/></svg>`,
  people: `<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="9" cy="8" r="3"/><path d="M3 19c.6-4 3-6 6-6s5.4 2 6 6"/><path d="M16 6.5c1.7.2 3 1.6 3 3.5M18 14c2 .7 3 2.2 3 5"/></svg>`,
  portal: `<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="8.5"/><path d="M3.5 12h17M12 3.5c2.4 2.3 3.6 5.2 3.6 8.5s-1.2 6.2-3.6 8.5c-2.4-2.3-3.6-5.2-3.6-8.5S9.6 5.8 12 3.5z"/></svg>`,
  ops: `<svg viewBox="0 0 24 24" aria-hidden="true"><ellipse cx="12" cy="6" rx="8" ry="3"/><path d="M4 6v6c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12v6c0 1.7 3.6 3 8 3s8-1.3 8-3v-6"/></svg>`,
};

function navIconNode(key) {
  const span = document.createElement("span");
  span.className = "nav-ico";
  span.innerHTML = NAV_GROUP_ICONS[key] || NAV_GROUP_ICONS.ops;
  return span;
}

/* 把 navSource 里的 39 个按钮按 nav-map 摆进八个业务工作区；显示名、提示、别名都从这里注入 */
function renderNav() {
  const host = $("navGroups");
  const source = $("navSource");
  if (!host || !source) return;
  const buttons = new Map();
  source.querySelectorAll(".tab").forEach((btn) => { buttons.set(btn.dataset.tab, btn); });
  host.textContent = "";
  NAV_GROUPS.forEach((group) => {
    const section = document.createElement("div");
    section.className = "nav-group";
    section.dataset.group = group.key;

    const head = document.createElement("button");
    head.type = "button";
    head.className = "nav-group-head";
    head.dataset.groupToggle = group.key;
    head.setAttribute("aria-expanded", "true");
    head.title = group.summary ? `${group.label}：${group.summary}` : (group.hint ? `${group.label}：${group.hint}` : group.label);
    head.setAttribute("aria-label", `${group.label}，${group.tabs.length} 个页面`);
    const title = document.createElement("span");
    title.className = "nav-group-title";
    const icon = document.createElement("span");
    icon.className = "nav-group-icon";
    icon.innerHTML = NAV_GROUP_ICONS[group.key] || NAV_GROUP_ICONS.ops;
    title.appendChild(icon);
    title.appendChild(document.createTextNode(group.label));
    const count = document.createElement("span");
    count.className = "nav-group-count";
    count.textContent = String(group.tabs.length);
    const caret = document.createElement("span");
    caret.className = "nav-group-caret";
    caret.setAttribute("aria-hidden", "true");
    head.appendChild(title);
    head.appendChild(count);
    head.appendChild(caret);

    const body = document.createElement("div");
    body.className = "nav-group-body";
    group.tabs.forEach((tab) => {
      const btn = buttons.get(tab);
      if (!btn) return;
      const meta = TAB_META[tab] || {};
      btn.textContent = "";
      btn.appendChild(navIconNode(group.key));
      const label = document.createElement("span");
      label.className = "nav-label";
      label.textContent = TAB_LABEL[tab] || tab;
      btn.appendChild(label);
      btn.title = (WORKSPACE_HOME[group.key] === tab ? "工作区首页 · " : "") + (meta.hint || TAB_LABEL[tab] || tab);
      btn.dataset.group = group.key;
      btn.dataset.workspaceHome = String(WORKSPACE_HOME[group.key] === tab);
      btn.dataset.alias = (TAB_ALIASES[tab] || []).join(" ");
      if (!btn.getAttribute("type")) btn.setAttribute("type", "button");
      body.appendChild(btn);
    });

    section.appendChild(head);
    section.appendChild(body);
    host.appendChild(section);
  });
  source.hidden = true;
  applyNavCollapse();
  const check = navSelfCheck();
  if (check.problems.length) console.warn("[nav] 导航自检异常", check.problems);
}

function filterNav() {
  const input = $("navSearch");
  if (!input) return;
  const query = String(input.value || "").trim().toLowerCase();
  document.querySelectorAll("#tabs .tab").forEach((btn) => {
    const hit = tabMatches(btn.dataset.tab, query);
    btn.classList.toggle("nav-away", !!query && !hit);
  });
  const host = $("navGroups");
  if (host) host.classList.toggle("nav-filtering", !!query);
  updateNavGroups();
}

/* 折叠按钮的点击要在其它模块之前拦下，避免落到「未知按钮」分支 */
document.addEventListener("click", (ev) => {
  const head = ev.target.closest("[data-group-toggle]");
  if (!head) return;
  ev.preventDefault();
  ev.stopPropagation();
  toggleNavGroup(head.dataset.groupToggle);
}, true);

function closeNav() {
  document.body.classList.remove("nav-open");
  const scrim = $("navScrim");
  if (scrim) scrim.hidden = true;
  const toggle = $("navToggle");
  if (toggle) toggle.setAttribute("aria-expanded", "false");
  const input = $("navSearch");
  if (input && input.value) {
    input.value = "";
    filterNav();
  }
}

function openNav() {
  if (!window.matchMedia("(max-width: 980px)").matches) return;
  document.body.classList.add("nav-open");
  const scrim = $("navScrim");
  if (scrim) scrim.hidden = false;
  const toggle = $("navToggle");
  if (toggle) toggle.setAttribute("aria-expanded", "true");
  filterNav();
}

function tabAllowed(name) {
  if (!S.adminPermissions) return true;
  const module = TAB_MODULES[name];
  return !module || S.adminPermissions.includes(module);
}

function firstAllowedTab() {
  const btn = [...document.querySelectorAll("#tabs .tab")].find((b) => !b.hidden);
  return btn ? btn.dataset.tab : "";
}
/* 模块加载即渲染导航（模块脚本在 DOM 解析完才执行，这里按钮一定已就绪） */
renderNav();

/* ---- ESM 兼容桥：其它模块仍按老名字调用这些状态与函数 ---- */
Object.assign(window, { S, MODEL_CATEGORY_ORDER, TAB_MODULES, signedIn, showLogin, showMain, applyBranding, renderWatermark, applyAdminPermissions, updateNavGroups, filterNav, closeNav, openNav, tabAllowed, firstAllowedTab, rememberedConsoleUser, saveConsoleUser, renderNav, toggleNavGroup, applyNavCollapse, expandNavGroupOf, navIsMobile, navCollapsedSet });

export { S, MODEL_CATEGORY_ORDER, TAB_MODULES, signedIn, showLogin, showMain, applyBranding, renderWatermark, applyAdminPermissions, updateNavGroups, filterNav, closeNav, openNav, tabAllowed, firstAllowedTab, rememberedConsoleUser, saveConsoleUser, renderNav, toggleNavGroup, applyNavCollapse, expandNavGroupOf, navIsMobile, navCollapsedSet };
