/* 控制台 · 全局状态、登录与外壳、品牌水印、导航与权限 | 原 console.js 第 1–265 行
 * 已迁到 ES Module：请求层与 DOM 工具直接 import shared，不再保留同名转发；
 * 本文件的状态与函数在末尾挂回 window，供迁移期其它模块按老名字调用。
 */
import { token } from "./shared/api.js";
import { $ } from "./shared/dom.js";
/* 导航的唯一权威（分组、页签名、别名）都在 nav-map.js，本文件只负责渲染与交互 */
import { NAV_GROUPS, NAV_GROUP_BY_KEY, TAB_LABEL, TAB_ALIASES, TAB_META, GROUP_OF, tabMatches, navSelfCheck, workspaceTabs } from "./nav-map.js";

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
  const host = $("navGroups");
  const filtering = !!host && host.classList.contains("nav-filtering");
  document.querySelectorAll("#navGroups .nav-workspace-group").forEach((section) => {
    const key = section.dataset.workspace;
    const allowed = workspaceAllowedTabs(key);
    const hits = [...section.querySelectorAll(".workspace-search-hit")].filter((btn) => {
      const tab = btn.dataset.searchTab;
      return tabAllowed(tab) && (!filtering || !btn.classList.contains("nav-away"));
    });
    section.hidden = filtering ? hits.length === 0 : allowed.length === 0;
    const main = section.querySelector(".nav-workspace");
    const active = !!S.tab && GROUP_OF[S.tab] === key;
    if (main) {
      main.classList.toggle("active", active);
      if (active) main.setAttribute("aria-current", "page");
      else main.removeAttribute("aria-current");
    }
    const count = section.querySelector(".nav-workspace-count");
    if (count) count.textContent = String(allowed.length);
  });
  const empty = $("navEmpty");
  if (empty) {
    const any = [...document.querySelectorAll("#navGroups .nav-workspace-group")].some((s) => !s.hidden);
    empty.hidden = any || !host || !host.children.length;
  }
  if (typeof renderWorkspaceNav === "function") {
    renderWorkspaceNav(S.tab || "", { denied: !!S.tab && !tabAllowed(S.tab) });
  }
}

/* ------------------------------------------------ 侧边栏渲染（分组 / 折叠 / 搜索） */
/* 三种状态互不干扰：
 * 1) 折叠——用户在桌面端手动收起某个分组，记进 localStorage；
 * 2) 搜索——有查询词时临时展开全部分组，只留命中项；
 * 3) 抽屉——窄屏用 body.nav-open，折叠状态在这时一律不生效。
 */
const NAV_COLLAPSE_KEY = "wb_console_nav_collapsed";
const WORKSPACE_LAST_KEY = "wb_console_workspace_last";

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
  const key = S.tab ? GROUP_OF[S.tab] : "";
  const nav = $("workspaceNav");
  const on = !!key && collapsed.has(key);
  if (nav) nav.classList.toggle("collapsed", on);
  const toggle = $("workspaceNavToggle");
  if (toggle) {
    toggle.setAttribute("aria-expanded", on ? "false" : "true");
    toggle.textContent = on ? "展开子菜单" : "收起子菜单";
  }
}

function toggleNavGroup(key) {
  const target = key || (S.tab ? GROUP_OF[S.tab] : "");
  if (!target) return;
  const set = navCollapsedSet();
  if (set.has(target)) set.delete(target);
  else set.add(target);
  saveNavCollapsed(set);
  applyNavCollapse();
}

/* 切页时把所在工作区的子导航展开，避免「点到了但看不见」 */
function expandNavGroupOf(tab) {
  const key = GROUP_OF[tab];
  if (!key) return;
  const set = navCollapsedSet();
  if (!set.has(key)) return;
  set.delete(key);
  saveNavCollapsed(set);
  applyNavCollapse();
}

function workspaceAllowedTabs(key) {
  return workspaceTabs(key).filter((tab) => tabAllowed(tab));
}

function workspaceLastMap() {
  try {
    const raw = JSON.parse(localStorage.getItem(WORKSPACE_LAST_KEY) || "{}");
    return raw && typeof raw === "object" ? raw : {};
  } catch (e) { return {}; }
}

function rememberWorkspaceTab(tab) {
  const key = GROUP_OF[tab];
  if (!key) return;
  const map = workspaceLastMap();
  map[key] = tab;
  try { localStorage.setItem(WORKSPACE_LAST_KEY, JSON.stringify(map)); } catch (e) {}
}

function openWorkspace(key) {
  const allowed = workspaceAllowedTabs(key);
  if (!allowed.length) return;
  const last = workspaceLastMap()[key];
  const target = allowed.includes(last) ? last : allowed[0];
  if (window.switchTab) window.switchTab(target);
}

/* 八个工作区的统一线性图标（不使用字符图标） */
const NAV_GROUP_ICONS = {
  observe: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 12h4l2.5-6 4.5 12 3-6H21"/></svg>`,
  models: `<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="7" y="7" width="10" height="10" rx="2"/><path d="M10 3v2M14 3v2M10 19v2M14 19v2M3 10h2M3 14h2M19 10h2M19 14h2"/></svg>`,
  routing: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h9a3 3 0 0 1 3 3v7"/><path d="M13 14l3 3 3-3"/><circle cx="4" cy="7" r="1.6"/><circle cx="4" cy="17" r="1.6"/><path d="M4 17h5"/></svg>`,
  capability: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3l2.4 6.6L21 12l-6.6 2.4L12 21l-2.4-6.6L3 12l6.6-2.4L12 3z"/></svg>`,
  knowledge: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 5.5A2.5 2.5 0 0 1 7.5 3H19v16H7.5A2.5 2.5 0 0 0 5 21.5V5.5z"/><path d="M5 18.5A2.5 2.5 0 0 1 7.5 16H19"/></svg>`,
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

/* 侧栏只渲染 8 个工作区；搜索时才在工作区下展开命中页面。页签仍留在隐藏的 navSource 中。 */
function renderNav() {
  const host = $("navGroups");
  const source = $("navSource");
  if (!host || !source) return;
  host.textContent = "";
  NAV_GROUPS.forEach((group) => {
    const section = document.createElement("div");
    section.className = "nav-workspace-group";
    section.dataset.workspace = group.key;

    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "nav-workspace";
    btn.dataset.workspace = group.key;
    btn.setAttribute("aria-controls", "workspaceNav");
    if (group.hint) btn.title = `${group.label}：${group.hint}`;
    btn.appendChild(navIconNode(group.key));
    const text = document.createElement("span");
    text.className = "nav-workspace-text";
    const title = document.createElement("span");
    title.className = "nav-workspace-title";
    title.textContent = group.label;
    const hint = document.createElement("span");
    hint.className = "nav-workspace-hint";
    hint.textContent = group.hint || "";
    text.appendChild(title);
    text.appendChild(hint);
    btn.appendChild(text);
    const count = document.createElement("span");
    count.className = "nav-workspace-count";
    count.textContent = String(group.tabs.length);
    btn.appendChild(count);
    btn.addEventListener("click", () => openWorkspace(group.key));
    section.appendChild(btn);

    const pages = document.createElement("div");
    pages.className = "nav-workspace-pages";
    group.tabs.forEach((tab) => {
      const hit = document.createElement("button");
      hit.type = "button";
      hit.className = "workspace-search-hit";
      hit.dataset.searchTab = tab;
      hit.textContent = TAB_LABEL[tab] || tab;
      hit.title = (TAB_META[tab] && TAB_META[tab].hint) || hit.textContent;
      hit.addEventListener("click", () => { if (window.switchTab) window.switchTab(tab); });
      pages.appendChild(hit);
    });
    section.appendChild(pages);
    host.appendChild(section);
  });
  source.hidden = true;
  applyNavCollapse();
  updateNavGroups();
  const check = navSelfCheck();
  if (check.problems.length) console.warn("[nav] 导航自检异常", check.problems);
}

/* 顶部工作区子导航：只显示当前工作区与当前管理员有权限的页面 */
function renderWorkspaceNav(name, opts = {}) {
  const nav = $("workspaceNav");
  if (!nav) return;
  const key = GROUP_OF[name] || "";
  const group = NAV_GROUP_BY_KEY[key];
  if (!group) { nav.hidden = true; return; }
  nav.hidden = false;
  nav.dataset.workspace = key;
  const title = $("workspaceNavTitle");
  const hint = $("workspaceNavHint");
  const icon = $("workspaceNavIcon");
  if (title) title.textContent = group.label;
  if (hint) hint.textContent = group.hint || "";
  if (icon) icon.innerHTML = NAV_GROUP_ICONS[key] || NAV_GROUP_ICONS.ops;
  const sub = $("workspaceSubnav");
  if (!sub) return;
  sub.textContent = "";
  const allowed = workspaceAllowedTabs(key);
  if (!allowed.length) {
    const empty = document.createElement("span");
    empty.className = "workspace-subnav-empty";
    empty.textContent = "当前管理员角色没有可访问的页面";
    sub.appendChild(empty);
  }
  allowed.forEach((tab) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "workspace-tab";
    btn.dataset.workspaceTab = tab;
    btn.textContent = TAB_LABEL[tab] || tab;
    btn.title = (TAB_META[tab] && TAB_META[tab].hint) || btn.textContent;
    const active = !opts.denied && tab === name;
    btn.classList.toggle("active", active);
    if (active) btn.setAttribute("aria-current", "page");
    btn.addEventListener("click", () => { if (window.switchTab) window.switchTab(tab); });
    sub.appendChild(btn);
  });
  if (opts.denied) nav.classList.add("denied");
  else nav.classList.remove("denied");
  applyNavCollapse();
}

function filterNav() {
  const input = $("navSearch");
  if (!input) return;
  const query = String(input.value || "").trim().toLowerCase();
  document.querySelectorAll("#navGroups .workspace-search-hit").forEach((btn) => {
    const hit = tabMatches(btn.dataset.searchTab, query);
    btn.classList.toggle("nav-away", !!query && !hit);
  });
  const host = $("navGroups");
  if (host) host.classList.toggle("nav-filtering", !!query);
  updateNavGroups();
}

/* 工作区子导航展开/收起 + 顶栏面包屑返回工作区首页 */
document.addEventListener("click", (ev) => {
  const btn = ev.target.closest("#workspaceNavToggle");
  if (!btn) return;
  ev.preventDefault();
  ev.stopPropagation();
  toggleNavGroup();
});
(function initWorkspaceNavControls() {
  const crumb = $("crumbGroup");
  if (!crumb) return;
  crumb.classList.add("crumb-home");
  crumb.setAttribute("role", "button");
  crumb.setAttribute("tabindex", "0");
  crumb.title = "返回当前工作区首页";
  const go = () => {
    const key = S.tab ? GROUP_OF[S.tab] : "";
    const allowed = workspaceAllowedTabs(key);
    if (allowed.length && window.switchTab) window.switchTab(allowed[0]);
  };
  crumb.addEventListener("click", go);
  crumb.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); go(); }
  });
})();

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
  for (const group of NAV_GROUPS) {
    for (const tab of group.tabs) {
      if (tabAllowed(tab)) return tab;
    }
  }
  return "";
}
/* 模块加载即渲染导航（模块脚本在 DOM 解析完才执行，这里按钮一定已就绪） */
renderNav();

/* ---- ESM 兼容桥：其它模块仍按老名字调用这些状态与函数 ---- */
Object.assign(window, { S, MODEL_CATEGORY_ORDER, TAB_MODULES, signedIn, showLogin, showMain, applyBranding, renderWatermark, applyAdminPermissions, updateNavGroups, filterNav, closeNav, openNav, tabAllowed, firstAllowedTab, rememberedConsoleUser, saveConsoleUser, renderNav, renderWorkspaceNav, openWorkspace, workspaceAllowedTabs, rememberWorkspaceTab, toggleNavGroup, applyNavCollapse, expandNavGroupOf, navIsMobile, navCollapsedSet });

export { S, MODEL_CATEGORY_ORDER, TAB_MODULES, signedIn, showLogin, showMain, applyBranding, renderWatermark, applyAdminPermissions, updateNavGroups, filterNav, closeNav, openNav, tabAllowed, firstAllowedTab, rememberedConsoleUser, saveConsoleUser, renderNav, renderWorkspaceNav, openWorkspace, workspaceAllowedTabs, rememberWorkspaceTab, toggleNavGroup, applyNavCollapse, expandNavGroupOf, navIsMobile, navCollapsedSet };
