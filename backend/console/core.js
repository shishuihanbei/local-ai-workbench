/* 控制台 · 全局状态、登录与外壳、品牌水印、导航与权限 | 原 console.js 第 1–265 行
 * 已迁到 ES Module：请求层与 DOM 工具直接 import shared，不再保留同名转发；
 * 本文件的状态与函数在末尾挂回 window，供迁移期其它模块按老名字调用。
 */
import { token } from "./shared/api.js";
import { $ } from "./shared/dom.js";
/* 导航的唯一权威（分组、页签名、别名）都在 nav-map.js，本文件只负责渲染与交互 */
import { NAV_GROUPS, TAB_LABEL, TAB_ALIASES, TAB_META, GROUP_OF, tabMatches, navSelfCheck } from "./nav-map.js";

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

/* 把 navSource 里的 39 个按钮按 nav-map 摆进六组；显示名、提示、别名都从这里注入 */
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
    if (group.hint) head.title = `${group.label}：${group.hint}`;
    const title = document.createElement("span");
    title.className = "nav-group-title";
    title.textContent = group.label;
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
      btn.textContent = TAB_LABEL[tab] || tab;
      btn.title = meta.hint || TAB_LABEL[tab] || tab;
      btn.dataset.group = group.key;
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
