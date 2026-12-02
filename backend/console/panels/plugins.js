/* 控制台 · 插件扩展：总开关、单个插件启停、钩子占用 */
/* 已迁到 ES Module：共享请求层 / DOM 工具从 shared 直接 import；对外符号走文件末尾的兼容桥。 */
import { api } from "../shared/api.js";
import { $, esc, uiToast } from "../shared/dom.js";

let PLUGIN_STATE = { enabled: false, items: [], dirs: [], hooks: [], timeout_seconds: 2 };

const STAGE_LABEL = {
  before_render: "组装提示词前",
  before_call: "调模型前",
  after_call: "调用结束后",
};

function globalBadge(on) {
  return `<span class="badge ${on ? "good" : ""}">${on ? "已打开" : "关闭"}</span>`;
}

function pluginBadges(p) {
  const parts = [];
  if (p.loaded) parts.push('<span class="badge good">已加载</span>');
  else if (p.enabled) parts.push('<span class="badge warn">启用但未加载</span>');
  else parts.push('<span class="badge">未启用</span>');
  if (p.error) parts.push(`<span class="badge bad">${esc(p.error)}</span>`);
  else if (p.last_error) parts.push(`<span class="badge warn">${esc(p.last_error)}</span>`);
  return parts.join("");
}

function pluginOrigin(p) {
  const dirs = PLUGIN_STATE.dirs || [];
  const path = String(p.path || "").replace(/\\/g, "/");
  const idx = dirs.map((d) => String(d).replace(/\\/g, "/").toLowerCase())
    .findIndex((d) => d && path.toLowerCase().startsWith(d));
  const label = idx === 0 ? "程序自带" : idx === 1 ? "数据目录" : "其他位置";
  const folder = path.split("/").filter(Boolean).pop() || "";
  return { label, folder };
}

function pluginRow(p) {
  const hooks = (p.hooks || []).map((h) => `<code>${esc(h)}</code>`).join(" ") || '<span class="hint">未声明</span>';
  const toggle = p.enabled ? "停用" : "启用";
  const disabled = PLUGIN_STATE.enabled ? "" : "disabled";
  const origin = pluginOrigin(p);
  return `<article class="plugin-card">
    <div class="plugin-card-main">
      <div class="plugin-card-head">
        <b>${esc(p.name || p.id)}</b>
        <span class="mono">${esc(p.id)}${p.version ? " · " + esc(p.version) : ""}</span>
        ${pluginBadges(p)}
      </div>
      <div class="plugin-card-desc">${esc(p.description || "没有写说明")}</div>
      <div class="plugin-card-meta">
        <span>钩子：${hooks}</span>
        <span title="${esc(p.path || "")}">位置：${origin.label}${origin.folder ? " · " + esc(origin.folder) : ""}</span>
        ${p.author ? `<span>作者：${esc(p.author)}</span>` : ""}
      </div>
    </div>
    <button class="btn small ${p.enabled ? "" : "primary"}" data-plugin-toggle="${esc(p.id)}" ${disabled}>${toggle}</button>
  </article>`;
}

function renderPlugins() {
  const s = PLUGIN_STATE;
  const count = (s.items || []).filter((p) => p.loaded).length;
  const badge = $("pluginsGlobalBadge");
  if (badge) {
    badge.className = "badge " + (s.enabled ? "good" : "");
    badge.textContent = s.enabled ? "已打开" : "关闭";
  }
  const btn = $("pluginsGlobalBtn");
  if (btn) btn.textContent = s.enabled ? "关闭总开关" : "打开总开关";
  const cnt = $("pluginsCount");
  if (cnt) cnt.textContent = String(count);
  const hint = $("pluginsHint");
  if (hint) {
    hint.textContent = (s.dirs || []).length
      ? "扫描目录：" + s.dirs.join("  |  ")
      : "扫描目录还不存在：把插件放进程序目录的 plugins/ 或数据目录的 plugins/";
  }
  const meta = $("pluginsMeta");
  if (meta) {
    meta.textContent = `共 ${(s.items || []).length} 个插件 · 已加载 ${count} 个 · 总开关${s.enabled ? "打开" : "关闭"}时单个开关不生效`;
  }
  const list = $("pluginsList");
  if (list) {
    list.innerHTML = (s.items || []).length
      ? s.items.map(pluginRow).join("")
      : `<div class="plugin-empty">还没有插件。把子目录放进 plugins/，里面放 plugin.json 和 plugin.py 后点「重新扫描」。</div>`;
  }
  const hookBadge = $("pluginsHookBadge");
  if (hookBadge) hookBadge.textContent = `${(s.hooks || []).reduce((n, h) => n + (h.count || 0), 0)} 个钩子`;
  const hooks = $("pluginsHooks");
  if (hooks) {
    hooks.innerHTML = (s.hooks || []).map((h) => {
      const who = (h.plugins || []).length ? h.plugins.map(esc).join("、") : "空闲";
      return `<div class="plugin-hook-line"><code>${esc(h.stage)}</code>
        <span>${STAGE_LABEL[h.stage] || ""}</span>
        <em>${h.count || 0}</em><span class="hint">${who}</span></div>`;
    }).join("");
  }
}

export async function loadPluginsPage() {
  try {
    PLUGIN_STATE = await api("/api/admin/plugins");
    renderPlugins();
  } catch (e) {
    if (e.message !== "未登录") uiToast(e.message, "bad");
  }
}

async function setGlobal() {
  const next = !PLUGIN_STATE.enabled;
  PLUGIN_STATE = await api("/api/admin/plugins/global", { method: "POST", body: { enabled: next } });
  renderPlugins();
  uiToast(next ? "插件总开关已打开" : "插件总开关已关闭");
}

async function rescan() {
  PLUGIN_STATE = await api("/api/admin/plugins/refresh", { method: "POST" });
  renderPlugins();
  uiToast("已重新扫描插件目录");
}

async function togglePlugin(id) {
  const row = (PLUGIN_STATE.items || []).find((p) => p.id === id);
  if (!row) return;
  PLUGIN_STATE = await api("/api/admin/plugins/" + encodeURIComponent(id),
    { method: "PATCH", body: { enabled: !row.enabled } });
  renderPlugins();
  uiToast(row.enabled ? `已停用 ${id}` : `已启用 ${id}`);
}

document.addEventListener("click", (ev) => {
  if (ev.target.closest("#pluginsGlobalBtn")) setGlobal().catch((e) => uiToast(e.message, "bad"));
  if (ev.target.closest("#pluginsRefreshBtn")) rescan().catch((e) => uiToast(e.message, "bad"));
  const t = ev.target.closest("[data-plugin-toggle]");
  if (t) togglePlugin(t.dataset.pluginToggle).catch((e) => uiToast(e.message, "bad"));
});

/* ---- ESM 兼容桥：迁移期把其它脚本还要按老名字调用的符号挂回 window ---- */
Object.assign(window, { loadPluginsPage });

export { PLUGIN_STATE, renderPlugins };
