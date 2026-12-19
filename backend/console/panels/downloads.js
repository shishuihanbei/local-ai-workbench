/* 控制台 · 下载任务：多源下载、分段并发、断点续传、限速 */
import { api } from "../shared/api.js";
import { $, confirmInline, esc, uiToast } from "../shared/dom.js";
import { confirmDanger } from "../shared/danger.js";

const S = { data: null, timer: null, busy: false, creating: false, kind: "https" };

const STATE_LABEL = {
  queued: "排队中", probing: "探测中", running: "下载中", paused: "已暂停",
  verifying: "校验中", done: "已完成", error: "失败", canceled: "已取消",
};

const KIND_LABEL = {
  https: "直链 https", github: "GitHub Release", modelscope: "ModelScope", huggingface: "Hugging Face",
};

function fmtBytes(n) {
  const v = Number(n) || 0;
  if (v >= 1073741824) return `${(v / 1073741824).toFixed(2)} GB`;
  if (v >= 1048576) return `${(v / 1048576).toFixed(1)} MB`;
  if (v >= 1024) return `${(v / 1024).toFixed(0)} KB`;
  return `${v.toFixed(0)} B`;
}

function fmtSpeed(n) {
  const v = Number(n) || 0;
  if (!v) return "—";
  return `${fmtBytes(v)}/s`;
}

function fmtEta(sec) {
  if (sec === null || sec === undefined) return "—";
  const s = Math.max(0, Math.round(Number(sec)));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
}

function stateBadge(state) {
  const tone = state === "done" ? "good" : state === "error" ? "bad"
    : (state === "running" || state === "verifying") ? "warn" : "";
  return `<span class="badge ${tone}">${esc(STATE_LABEL[state] || state)}</span>`;
}

function taskRow(t) {
  const pct = t.total ? Math.min(100, (t.done / t.total) * 100) : 0;
  const actions = [];
  if (t.state === "running" || t.state === "probing" || t.state === "queued") {
    actions.push(`<button class="btn small" data-dl-act="pause" data-id="${t.id}">暂停</button>`);
  }
  if (t.state === "paused" || t.state === "error") {
    actions.push(`<button class="btn small primary" data-dl-act="resume" data-id="${t.id}">继续</button>`);
  }
  if (t.state !== "done" && t.state !== "canceled") {
    actions.push(`<button class="btn small" data-dl-act="cancel" data-id="${t.id}">取消</button>`);
  }
  actions.push(`<button class="btn small" data-dl-act="remove" data-id="${t.id}">删除</button>`);
  const note = t.note ? `<span class="hint">${esc(t.note)}</span>` : "";
  const err = t.error ? `<span class="badge bad">${esc(t.error)}</span>` : "";
  const segs = (t.segments || []).length;
  const meta = t.state === "running"
    ? `<span>${fmtSpeed(t.speed)}</span><span>剩余</span><span>${fmtEta(t.eta)}</span><span>${segs}</span><span>段</span><span>${t.retries || 0}</span><span>次重试</span>`
    : `<span>${fmtBytes(t.done)}</span><span>/</span><span>${t.total ? fmtBytes(t.total) : "未知"}</span><span>${segs}</span><span>段</span>`;
  return `<article class="dl-row">
    <div class="dl-main">
      <div class="dl-head"><b>${esc(t.name || t.id)}</b>${stateBadge(t.state)}${err}${note}</div>
      <div class="dl-sub"><span>${esc(t.provider || "")}</span>${meta}</div>
      <div class="dl-progress"><span style="width:${pct.toFixed(1)}%"></span></div>
      <div class="dl-path" title="${esc(t.dest || "")}">${esc(t.dest || "")}</div>
    </div>
    <div class="dl-actions">${actions.join("")}</div>
  </article>`;
}

function renderSettings() {
  const d = S.data || {};
  const s = d.settings || {};
  const mode = $("dlLimitMode");
  const value = $("dlLimitValue");
  const total = $("dlTotalSpeed");
  if (mode) mode.value = s.limit_mode || "unlimited";
  if (value) {
    value.value = s.limit_value || 0;
    value.disabled = (s.limit_mode || "unlimited") === "unlimited";
  }
  if (total) total.textContent = fmtSpeed(d.total_speed);
  const hint = $("dlDefaultDir");
  if (hint) hint.textContent = d.default_dir || "";
}

function renderList() {
  const list = $("dlList");
  if (!list) return;
  const items = (S.data && S.data.tasks) || [];
  list.innerHTML = items.length ? items.map(taskRow).join("")
    : `<div class="dl-empty">还没有下载任务。上面的地址填好，点「开始下载」。</div>`;
}

function render() {
  renderSettings();
  renderList();
}

function syncKindFields() {
  const kind = ($("dlKind") && $("dlKind").value) || "https";
  S.kind = kind;
  document.querySelectorAll("[data-dl-kind]").forEach((el) => {
    el.hidden = el.dataset.dlKind !== kind;
  });
  const nameHint = $("dlNameHint");
  if (nameHint) nameHint.textContent = kind === "https" ? "留空则用 URL 最后一段" : "留空则用仓库里的文件名";
}

async function loadDownloads(force = false) {
  if (S.busy || (!force && document.hidden)) return;
  S.busy = true;
  try {
    S.data = await api("/api/admin/downloads");
    render();
  } catch (e) {
    if (e.message !== "未登录") uiToast(e.message, "bad");
  } finally {
    S.busy = false;
  }
}

function sourceBody() {
  const val = (id) => ($(id) ? String($(id).value || "").trim() : "");
  const kind = val("dlKind") || "https";
  const source = { kind };
  if (kind === "https") source.url = val("dlUrl");
  if (kind === "github") {
    source.repo = val("dlRepo");
    source.tag = val("dlTag");
    source.asset = val("dlAsset");
  }
  if (kind === "modelscope" || kind === "huggingface") {
    source.repo = val("dlRepo2");
    source.file = val("dlFile");
    source.revision = val("dlRevision");
  }
  return {
    source,
    filename: val("dlName"),
    dest_dir: val("dlDest"),
    sha256: val("dlSha"),
  };
}

async function createTask() {
  if (S.creating) return;
  const body = sourceBody();
  if (body.source.kind === "https" && !body.source.url) throw new Error("请填写下载地址");
  if (body.source.kind !== "https" && !body.source.repo) throw new Error("请填写仓库名");
  S.creating = true;
  const btn = $("dlCreate");
  if (btn) { btn.disabled = true; btn.dataset.label = btn.textContent; btn.textContent = "提交中…"; }
  try {
    await api("/api/admin/downloads", { method: "POST", body });
    uiToast("已加入下载队列");
    await loadDownloads(true);
  } finally {
    S.creating = false;
    if (btn) { btn.disabled = false; btn.textContent = btn.dataset.label || "开始下载"; }
  }
}

async function act(action, id) {
  if (action === "remove") {
    const res = await confirmDanger({ operation: "admin.download.delete", target_id: String(id) });
    if (!res.confirmed) return;
  } else {
    await api(`/api/admin/downloads/${id}/${action}`, { method: "POST" });
  }
  await loadDownloads(true);
}

async function saveLimit() {
  const mode = ($("dlLimitMode") && $("dlLimitMode").value) || "unlimited";
  const value = Number(($("dlLimitValue") && $("dlLimitValue").value) || 0);
  await api("/api/admin/downloads/settings", { method: "POST", body: { mode, value } });
  uiToast("限速设置已保存");
  await loadDownloads(true);
}

export async function loadDownloadsPage() {
  syncKindFields();
  await loadDownloads(true);
  if (S.timer) clearInterval(S.timer);
  S.timer = setInterval(() => loadDownloads(), 1500);
}

export function stopDownloadsPage() {
  if (S.timer) clearInterval(S.timer);
  S.timer = null;
}

document.addEventListener("change", (ev) => {
  if (ev.target && ev.target.id === "dlKind") syncKindFields();
  if (ev.target && ev.target.id === "dlLimitMode") {
    const value = $("dlLimitValue");
    if (value) value.disabled = ev.target.value === "unlimited";
  }
});

document.addEventListener("click", (ev) => {
  if (ev.target.closest("#dlCreate")) {
    createTask().catch((e) => uiToast(e.message, "bad"));
  }
  if (ev.target.closest("#dlSaveLimit")) {
    saveLimit().catch((e) => uiToast(e.message, "bad"));
  }
  if (ev.target.closest("#dlRefresh")) loadDownloads(true).catch((e) => uiToast(e.message, "bad"));
  const btn = ev.target.closest("[data-dl-act]");
  if (btn) act(btn.dataset.dlAct, btn.dataset.id).catch((e) => uiToast(e.message, "bad"));
});

Object.assign(window, { loadDownloadsPage, stopDownloadsPage });
export { S as DOWNLOAD_STATE };
