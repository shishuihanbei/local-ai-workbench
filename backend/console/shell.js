/* 控制台外壳：深色模式切换 + Ctrl+K 命令面板。 */
/* 已迁到 ES Module：共享请求层 / DOM 工具从 shared 直接 import；其余对外符号走文件末尾的兼容桥。 */
import { esc, uiToast, $ } from "./shared/dom.js";
import { NAV_GROUPS, TAB_LABEL, GROUP_OF, TAB_META, navGroupLabel, tabMatches } from "./nav-map.js";

const THEME_KEY = "wb_console_theme";

const ICON_SUN = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><circle cx="12" cy="12" r="4.2"/><path d="M12 3v2M12 19v2M3 12h2M19 12h2M5.6 5.6l1.4 1.4M17 17l1.4 1.4M18.4 5.6L17 7M7 17l-1.4 1.4"/></svg>`;
const ICON_MOON = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="M20.5 14.2a8.5 8.5 0 0 1-10.7-10.7 8.6 8.6 0 1 0 10.7 10.7Z"/></svg>`;

function currentTheme() {
  const explicit = document.documentElement.getAttribute("data-theme");
  if (explicit === "light") return "light";
  if (explicit === "dark") return "dark";
  try { return localStorage.getItem(THEME_KEY) === "light" ? "light" : "dark"; } catch (e) { return "dark"; }
}

function applyTheme(theme, remember = true) {
  document.documentElement.setAttribute("data-theme", theme === "light" ? "light" : "dark");
  const btn = $("themeBtn");
  const icon = $("themeIcon");
  if (btn) {
    btn.title = theme === "dark" ? "当前深色，点击切回浅色" : "当前浅色，点击切到深色";
    btn.setAttribute("aria-label", theme === "dark" ? "切换浅色模式" : "切换深色模式");
  }
  if (icon) icon.outerHTML = (theme === "dark" ? ICON_SUN : ICON_MOON).replace("<svg ", '<svg id="themeIcon" ');
  if (remember) {
    try { localStorage.setItem(THEME_KEY, theme); } catch (e) {}
  }
}

function toggleTheme() {
  const next = currentTheme() === "dark" ? "light" : "dark";
  applyTheme(next);
  uiToast(next === "dark" ? "已切到深色模式" : "已切回浅色模式");
}

/* ---------------------------------------------------------------- 命令面板 */
const CMD_STATE = { items: [], index: 0, filtered: [] };

/* 最近访问：只存页签 ID，最多 5 个（IA 2.0 要求） */
const RECENT_KEY = "wb_console_recent_tabs";
const RECENT_MAX = 5;

function recentTabs() {
  try {
    const raw = JSON.parse(localStorage.getItem(RECENT_KEY) || "[]");
    return Array.isArray(raw) ? raw.filter((x) => typeof x === "string" && TAB_LABEL[x]) : [];
  } catch (e) { return []; }
}

function rememberRecentTab(name) {
  if (!name || !TAB_LABEL[name]) return;
  const list = recentTabs().filter((x) => x !== name);
  list.unshift(name);
  try { localStorage.setItem(RECENT_KEY, JSON.stringify(list.slice(0, RECENT_MAX))); } catch (e) {}
}
window.rememberRecentTab = rememberRecentTab;
window.recentTabs = recentTabs;

function tabVisible(tab) {
  const btn = document.querySelector(`#tabs .tab[data-tab="${tab}"]`);
  return !!btn && !btn.hidden;
}

function paletteCommands() {
  const nav = [];
  const recent = recentTabs();
  recent.forEach((tab) => {
    if (!tabVisible(tab)) return;
    nav.push({
      group: "最近访问",
      label: TAB_LABEL[tab],
      hint: navGroupLabel(tab),
      icon: "↺",
      tab,
      run: () => switchTab(tab),
    });
  });
  NAV_GROUPS.forEach((group) => {
    group.tabs.forEach((tab) => {
      if (!TAB_LABEL[tab] || !tabVisible(tab)) return;
      nav.push({
        group: group.label,
        label: TAB_LABEL[tab],
        hint: group.label,
        icon: "›",
        tab,
        run: () => switchTab(tab),
      });
    });
  });
  const actions = [];
  const push = (label, hint, icon, run, id) => {
    const el = id ? $(id) : null;
    if (id && (!el || el.hidden)) return;
    actions.push({ group: "快捷动作", label, hint, icon, run });
  };
  push("刷新当前页数据", "只刷数据", "↻", () => $("refreshBtn") && $("refreshBtn").click(), "refreshBtn");
  push("全部探测供应商", "健康检查", "♥", () => (typeof probeProviders === "function"
    ? probeProviders() : uiToast("当前页面没有供应商面板")), "providerProbe");
  push("切到" + (currentTheme() === "dark" ? "浅色模式" : "深色模式"), "外观", "◐", toggleTheme);
  push("打开用户端聊天页", "新窗口", "↗",
    () => window.open("/", "_blank"), "frontendBtn");
  push("检查更新", "版本", "↑",
    () => $("headerUpdateBtn") && $("headerUpdateBtn").click(), "headerUpdateBtn");
  push("部署向导", "硬件与模型推荐", "◎",
    () => $("obWizardBtn") && $("obWizardBtn").click(), "obWizardBtn");
  push("退出登录", "安全", "⏻",
    () => $("logoutBtn") && $("logoutBtn").click(), "logoutBtn");
  return [...nav, ...actions];
}

function renderPalette() {
  const q = ($("cmdInput").value || "").trim().toLowerCase();
  const all = paletteCommands();
  const list = q
    ? all.filter((c) => (c.tab
      ? tabMatches(c.tab, q)
      : (c.label + " " + (c.hint || "")).toLowerCase().includes(q)))
    : all;
  CMD_STATE.filtered = list;
  if (CMD_STATE.index >= list.length) CMD_STATE.index = 0;
  const box = $("cmdList");
  if (!list.length) {
    box.innerHTML = `<div class="cmd-empty">没有匹配的命令，换个关键词试试</div>`;
    return;
  }
  let html = "";
  let lastGroup = "";
  list.forEach((c, i) => {
    if (c.group !== lastGroup) {
      html += `<div class="cmd-group">${esc(c.group)}</div>`;
      lastGroup = c.group;
    }
    html += `<button class="cmd-item${i === CMD_STATE.index ? " active" : ""}" data-cmd="${i}">
      <span class="cmd-item-icon">${esc(c.icon || "•")}</span>
      <span class="cmd-item-text">${esc(c.label)}</span>
      <span class="cmd-item-hint">${esc(c.hint || "")}</span>
    </button>`;
  });
  box.innerHTML = html;
}

function openCommandPalette() {
  const back = $("cmdBackdrop");
  if (!back) return;
  back.hidden = false;
  CMD_STATE.index = 0;
  $("cmdInput").value = "";
  renderPalette();
  $("cmdInput").focus();
}

function closeCommandPalette() {
  const back = $("cmdBackdrop");
  if (back) back.hidden = true;
}

function runPaletteCommand(i) {
  const cmd = CMD_STATE.filtered[i];
  if (!cmd) return;
  closeCommandPalette();
  try { cmd.run(); } catch (e) { uiToast(e.message); }
}

function movePalette(delta) {
  const n = CMD_STATE.filtered.length;
  if (!n) return;
  CMD_STATE.index = (CMD_STATE.index + delta + n) % n;
  renderPalette();
  const active = document.querySelector("#cmdList .cmd-item.active");
  if (active && active.scrollIntoView) active.scrollIntoView({ block: "nearest" });
}

function initConsoleShell() {
  applyTheme(currentTheme(), false);
  const btn = $("themeBtn");
  if (btn) btn.addEventListener("click", toggleTheme);
  const back = $("cmdBackdrop");
  if (back) {
    back.addEventListener("click", (e) => { if (e.target === back) closeCommandPalette(); });
    back.addEventListener("mousedown", (e) => { if (e.target === back) e.preventDefault(); });
  }
  const input = $("cmdInput");
  if (input) {
    input.addEventListener("input", () => { CMD_STATE.index = 0; renderPalette(); });
    input.addEventListener("keydown", (e) => {
      if (e.key === "ArrowDown") { e.preventDefault(); movePalette(1); }
      else if (e.key === "ArrowUp") { e.preventDefault(); movePalette(-1); }
      else if (e.key === "Enter") { e.preventDefault(); runPaletteCommand(CMD_STATE.index); }
      else if (e.key === "Escape") { e.preventDefault(); closeCommandPalette(); }
    });
  }
  const list = $("cmdList");
  if (list) {
    list.addEventListener("click", (e) => {
      const item = e.target.closest("[data-cmd]");
      if (item) runPaletteCommand(Number(item.dataset.cmd));
    });
  }
  document.addEventListener("keydown", (e) => {
    const key = (e.key || "").toLowerCase();
    if ((e.ctrlKey || e.metaKey) && key === "k") {
      e.preventDefault();
      if (!$("cmdBackdrop").hidden) closeCommandPalette();
      else openCommandPalette();
    } else if (key === "escape" && !$("cmdBackdrop").hidden) {
      closeCommandPalette();
    }
  });
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initConsoleShell);
} else {
  initConsoleShell();
}

/* ---- ESM 兼容桥：迁移期把其它脚本还要按老名字调用的符号挂回 window ---- */

export { CMD_STATE, ICON_MOON, ICON_SUN, THEME_KEY, applyTheme, closeCommandPalette, currentTheme, initConsoleShell, movePalette, openCommandPalette, paletteCommands, renderPalette, runPaletteCommand, toggleTheme };
