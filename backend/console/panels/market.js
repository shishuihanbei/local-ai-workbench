/* 控制台 · 扩展市场：精选目录、自定义源、安装/更新/卸载 */
/* 安装只把包落到「待审批」，权限仍在技能管理页 / 智能体管理页授予。 */
import { api } from "../shared/api.js";
import { $, confirmInline, esc, uiToast } from "../shared/dom.js";
import { confirmDanger } from "../shared/danger.js";

const TYPE_LABEL = { skill: "技能", agent: "智能体模板" };
const KIND_LABEL = { inline: "内联", github: "GitHub", url: "直链" };
const STATUS_LABEL = { pending: "待审批", approved: "已批准", rejected: "已驳回", missing: "记录缺失" };

let MARKET = {
  items: [],
  registries: [],
  installed: [],
  tags: [],
  featured: null,
  limits: {},
};

let MARKET_FILTER = { q: "", type: "", tag: "" };
let MARKET_TIMER = 0;

function typeBadge(type) {
  return `<span class="badge ${type === "skill" ? "" : "warn"}">${TYPE_LABEL[type] || type}</span>`;
}

function sourceLine(item) {
  const src = item.source || {};
  const kind = KIND_LABEL[src.kind] || src.kind || "?";
  if (src.kind === "github") {
    return `${kind} · ${esc(src.repo)}@${esc(src.ref)}${src.path ? " · " + esc(src.path) : ""}`;
  }
  if (src.kind === "url") {
    return `${kind} · ${esc(String(src.url || "").slice(0, 60))} · sha ${esc(String(src.sha256 || "").slice(0, 8))}`;
  }
  return kind;
}

function itemCard(item) {
  const badges = [];
  badges.push(typeBadge(item.type));
  if (item.installed) {
    badges.push(`<span class="badge good">已安装 ${esc(item.installed_version || item.version || "")}</span>`);
  }
  if (item.update_available) badges.push('<span class="badge warn">有更新</span>');
  const tags = (item.tags || []).map((t) => `<span class="chip">${esc(t)}</span>`).join(" ");
  const installLabel = item.installed ? (item.update_available ? "更新" : "重装") : "安装";
  return `<div class="plugin-card" data-market-slug="${esc(item.slug)}" data-market-type="${esc(item.type)}">
    <div class="plugin-card-main">
      <div class="plugin-card-head">
        <b>${esc(item.name || item.slug)}</b>
        ${badges.join("")}
        <span class="mono">${esc(item.slug)}${item.version ? " · v" + esc(item.version) : ""}</span>
      </div>
      <div class="plugin-card-desc">${esc(item.description || "（没有描述）")}</div>
      <div class="plugin-card-meta">
        <span>来源：${esc(item._registry_name || "精选")}</span>
        <span>${sourceLine(item)}</span>
        ${item.author ? `<span>作者：${esc(item.author)}</span>` : ""}
        ${item.license ? `<span>${esc(item.license)}</span>` : ""}
      </div>
      ${tags ? `<div class="plugin-card-meta">${tags}</div>` : ""}
    </div>
    <div class="plugin-card-side">
      <button class="btn small primary" data-market-install="${esc(item.slug)}" data-market-kind="${esc(item.type)}">${installLabel}</button>
      <button class="btn small" data-market-detail="${esc(item.slug)}" data-market-kind="${esc(item.type)}">详情</button>
      ${item.installed ? `<button class="btn small danger" data-market-remove="${esc(item.slug)}" data-market-kind="${esc(item.type)}">卸载</button>` : ""}
    </div>
  </div>`;
}

function registryRow(reg) {
  const state = reg.enabled ? '<span class="badge good">启用</span>' : '<span class="badge">停用</span>';
  const err = reg.last_error ? `<span class="badge bad">${esc(reg.last_error)}</span>` : "";
  const when = reg.last_fetched ? new Date(reg.last_fetched * 1000).toLocaleString("zh-CN") : "未拉取";
  return `<div class="plugin-card">
    <div class="plugin-card-main">
      <div class="plugin-card-head"><b>${esc(reg.name)}</b>${state}${err}
        <span class="mono">${esc(reg.kind === "file" ? "本机文件" : "JSON 网址")}</span></div>
      <div class="plugin-card-desc mono">${esc(reg.url)}</div>
      <div class="plugin-card-meta"><span>上次拉取：${esc(when)}</span></div>
    </div>
    <div class="plugin-card-side">
      <button class="btn small" data-market-reg-toggle="${reg.id}" data-market-reg-on="${reg.enabled ? 0 : 1}">${reg.enabled ? "停用" : "启用"}</button>
      <button class="btn small danger" data-market-reg-del="${reg.id}">删除</button>
    </div>
  </div>`;
}

function installedRow(inst) {
  const status = STATUS_LABEL[inst.status] || inst.status;
  const good = inst.status === "approved" ? "good" : inst.status === "pending" ? "warn" : "";
  const approve = inst.status === "pending"
    ? `<button class="btn small primary" data-market-approve="${esc(inst.type)}">去审批</button>` : "";
  return `<div class="plugin-card">
    <div class="plugin-card-main">
      <div class="plugin-card-head">
        <b>${esc(inst.slug)}</b>
        ${typeBadge(inst.type)}
        <span class="badge ${good}">${esc(status)}</span>
        <span class="mono">v${esc(inst.live_version || inst.version || "")}</span>
      </div>
      <div class="plugin-card-meta">
        <span>来源：${esc(inst.registry === "featured" ? "精选" : inst.registry)}</span>
        <span>ref：${esc(inst.ref || "inline")}</span>
        <span>sha：${esc(String(inst.sha256 || "").slice(0, 12))}</span>
        <span>本地目录：${esc(inst.target_slug)}</span>
      </div>
    </div>
    <div class="plugin-card-side">
      ${approve}
      <button class="btn small danger" data-market-remove="${esc(inst.slug)}" data-market-kind="${esc(inst.type)}">卸载</button>
    </div>
  </div>`;
}

function renderMarket() {
  const list = $("marketList");
  const regs = $("marketRegs");
  if (!list || !regs) return;

  const count = (MARKET.items || []).length;
  if ($("marketCount")) $("marketCount").textContent = String(count);
  if ($("marketHint")) {
    $("marketHint").textContent = `共 ${count} 个扩展，${(MARKET.registries || []).length} 个自定义源；`
      + `包体上限 ${MARKET.limits?.download_mb || 60}MB，目录缓存 ${Math.round((MARKET.limits?.cache_ttl || 600) / 60)} 分钟。`;
  }

  // 标签下拉：保留当前选择
  const tagSel = $("marketTag");
  if (tagSel) {
    const cur = MARKET_FILTER.tag;
    tagSel.innerHTML = '<option value="">全部标签</option>'
      + (MARKET.tags || []).map((t) => `<option value="${esc(t)}"${t === cur ? " selected" : ""}>${esc(t)}</option>`).join("");
  }

  list.innerHTML = count
    ? (MARKET.items || []).map(itemCard).join("")
    : '<div class="plugin-empty">没有匹配的扩展，换个关键词或添加一个自定义源</div>';

  const regList = MARKET.registries || [];
  if ($("marketRegBadge")) $("marketRegBadge").textContent = `${regList.length} 个`;
  regs.innerHTML = regList.length
    ? regList.map(registryRow).join("")
    : '<div class="plugin-empty">还没有自定义源；精选目录不需要配置</div>';

  const inst = MARKET.installed || [];
  if ($("marketInstalledBadge")) $("marketInstalledBadge").textContent = `${inst.length} 个`;
  $("marketInstalled").innerHTML = inst.length
    ? inst.map(installedRow).join("")
    : '<div class="plugin-empty">还没装过扩展</div>';
}

async function loadMarketplacePage() {
  const params = new URLSearchParams();
  if (MARKET_FILTER.q) params.set("q", MARKET_FILTER.q);
  if (MARKET_FILTER.type) params.set("type", MARKET_FILTER.type);
  if (MARKET_FILTER.tag) params.set("tag", MARKET_FILTER.tag);
  MARKET = await api("/api/admin/marketplace" + (params.toString() ? "?" + params.toString() : ""));
  renderMarket();
}

async function refreshMarketCatalog() {
  const res = await api("/api/admin/marketplace/refresh", { method: "POST" });
  await loadMarketplacePage();
  if (res.errors && res.errors.length) {
    uiToast(`有 ${res.errors.length} 个源拉取失败：${res.errors[0].name}`, "bad");
  } else {
    uiToast("目录已重新拉取");
  }
}

async function installMarketItem(slug, type) {
  const btn = document.querySelector(`[data-market-install="${slug}"]`);
  if (btn) { btn.disabled = true; btn.textContent = "安装中…"; }
  try {
    const res = await confirmDanger({
      operation: "admin.market.install", target_id: String(slug), payload: { type },
    });
    if (!res.confirmed) return;
    const result = res.result || {};
    await loadMarketplacePage();
    const warns = (result.warnings || []).length ? `；有 ${result.warnings.length} 条提醒，去审批页看` : "";
    uiToast(`已装好 ${slug}，当前状态「待审批」，去 ${result.approve_path === "skills" ? "技能" : "智能体"} 页授权${warns}`);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "安装"; }
  }
}

async function removeMarketItem(slug, type) {
  const res = await confirmDanger({
    operation: "admin.market.uninstall", target_id: String(slug), payload: { type },
  });
  if (!res.confirmed) return;
  await loadMarketplacePage();
  uiToast(`已卸载 ${slug}`);
}

async function addMarketRegistry() {
  const name = ($("marketRegName")?.value || "").trim();
  const kind = $("marketRegKind")?.value || "json";
  const url = ($("marketRegUrl")?.value || "").trim();
  if (!name || !url) { uiToast("源名称和地址都要填", "bad"); return; }
  await api("/api/admin/marketplace/registries", { method: "POST", body: { name, kind, url } });
  if ($("marketRegName")) $("marketRegName").value = "";
  if ($("marketRegUrl")) $("marketRegUrl").value = "";
  await loadMarketplacePage();
  uiToast("源已添加");
}

async function showMarketDetail(slug, type) {
  const item = await api(`/api/admin/marketplace/items/${encodeURIComponent(slug)}?type=${encodeURIComponent(type)}`);
  const src = item.source || {};
  const lines = [
    `名称：${item.name}（${item.slug}）`,
    `类型：${TYPE_LABEL[item.type] || item.type}　版本：${item.version || "未标"}`,
    `来源：${item._registry_name || "精选"} / ${KIND_LABEL[src.kind] || src.kind}`,
    src.kind === "github" ? `仓库：${src.repo}　ref：${src.ref}${src.path ? "　path：" + src.path : ""}` : "",
    src.kind === "url" ? `直链：${src.url}\nsha256：${src.sha256}` : "",
    src.kind === "inline" ? "内联内容随目录发布，不需要联网。" : "",
    `标签：${(item.tags || []).join("、") || "无"}　作者：${item.author || "未标"}　协议：${item.license || "未标"}`,
    item.homepage ? `主页：${item.homepage}` : "",
    item.installed ? `本地状态：已安装 ${item.installed_version || ""}${item.update_available ? "（有新版本）" : ""}` : "本地状态：未安装",
    "",
    item.description || "",
  ].filter(Boolean);
  if ($("marketDetailTitle")) $("marketDetailTitle").textContent = `扩展详情 · ${item.name}`;
  if ($("marketDetailBody")) $("marketDetailBody").textContent = lines.join("\n");
  const panel = $("marketDetailPanel");
  if (panel) { panel.hidden = false; panel.scrollIntoView({ behavior: "smooth", block: "nearest" }); }
}

function scheduleSearch() {
  clearTimeout(MARKET_TIMER);
  MARKET_TIMER = setTimeout(() => {
    MARKET_FILTER.q = ($("marketSearch")?.value || "").trim();
    loadMarketplacePage().catch((e) => uiToast(e.message, "bad"));
  }, 260);
}

document.addEventListener("input", (ev) => {
  if (ev.target.id === "marketSearch") scheduleSearch();
});

document.addEventListener("change", (ev) => {
  if (ev.target.id === "marketType") {
    MARKET_FILTER.type = ev.target.value;
    loadMarketplacePage().catch((e) => uiToast(e.message, "bad"));
  }
  if (ev.target.id === "marketTag") {
    MARKET_FILTER.tag = ev.target.value;
    loadMarketplacePage().catch((e) => uiToast(e.message, "bad"));
  }
});

document.addEventListener("click", (ev) => {
  const t = ev.target;
  if (t.closest("#marketRefreshBtn")) refreshMarketCatalog().catch((e) => uiToast(e.message, "bad"));
  if (t.closest("#marketRegAdd")) addMarketRegistry().catch((e) => uiToast(e.message, "bad"));
  if (t.closest("#marketDetailClose")) { const p = $("marketDetailPanel"); if (p) p.hidden = true; }

  const install = t.closest("[data-market-install]");
  if (install) installMarketItem(install.dataset.marketInstall, install.dataset.marketKind)
    .catch((e) => uiToast(e.message, "bad"));

  const detail = t.closest("[data-market-detail]");
  if (detail) showMarketDetail(detail.dataset.marketDetail, detail.dataset.marketKind)
    .catch((e) => uiToast(e.message, "bad"));

  const remove = t.closest("[data-market-remove]");
  if (remove) removeMarketItem(remove.dataset.marketRemove, remove.dataset.marketKind)
    .catch((e) => uiToast(e.message, "bad"));

  const toggle = t.closest("[data-market-reg-toggle]");
  if (toggle) {
    api(`/api/admin/marketplace/registries/${toggle.dataset.marketRegToggle}`,
      { method: "PATCH", body: { enabled: toggle.dataset.marketRegOn === "1" } })
      .then(() => loadMarketplacePage())
      .then(() => uiToast("已更新源状态"))
      .catch((e) => uiToast(e.message, "bad"));
  }

  const del = t.closest("[data-market-reg-del]");
  if (del) {
    confirmDanger({
      operation: "admin.market.registry.delete", target_id: String(del.dataset.marketRegDel),
    }).then((res) => {
      if (!res.confirmed) return;
      return loadMarketplacePage().then(() => uiToast("源已删除"));
    }).catch((e) => uiToast(e.message, "bad"));
  }

  const approve = t.closest("[data-market-approve]");
  if (approve) {
    const target = approve.dataset.marketApprove === "skill" ? "skills" : "agents";
    if (window.switchTab) window.switchTab(target);
  }
});

/* ---- ESM 兼容桥 ---- */
Object.assign(window, { loadMarketplacePage });

export { loadMarketplacePage, renderMarket, installMarketItem };
