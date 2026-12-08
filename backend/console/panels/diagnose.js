/* 控制台 · 一键诊断：把 /api/admin/diagnose 的结果按分组渲染成红黄绿清单 */
/* 已迁到 ES Module：共享请求层 / DOM 工具从 shared 直接 import；其余对外符号走文件末尾的兼容桥。 */
import { api, apiBlob } from "../shared/api.js";
import { esc, uiToast } from "../shared/dom.js";

"use strict";

const DIAG_ICON = { ok: "✓", warn: "!", fail: "×" };
/* 本页的 id 查询统一走 getElementById：传进来带不带 # 都能命中。 */
const q = (id) => document.getElementById(String(id).replace(/^#/, ""));

async function loadDiagnosePage() {
  const run = q("#diagRun");
  if (run && !run.dataset.bound) {
    run.dataset.bound = "1";
    run.addEventListener("click", () => runDiagnose());
  }
  const bundle = q("#diagBundle");
  if (bundle && !bundle.dataset.bound) {
    bundle.dataset.bound = "1";
    bundle.addEventListener("click", () => downloadDiagnoseBundle());
  }
  const box = q("#diagGroups");
  if (box && !box.dataset.items) {
    box.innerHTML = `<div class="diag-empty">还没有检查结果，点「开始体检」。</div>`;
  }
}

/** 生成并下载脱敏诊断包：先 POST 拿文件名，再用 apiBlob 取二进制，避免 cookie/CSRF 干扰。 */
async function downloadDiagnoseBundle() {
  const btn = q("#diagBundle");
  if (btn) { btn.disabled = true; btn.textContent = "正在打包…"; }
  try {
    const r = await api("/api/admin/diagnose/bundle", { method: "POST", body: {} });
    if (!r || !r.name) throw new Error("没拿到诊断包文件名");
    const { blob } = await apiBlob(`/api/admin/diagnose/bundle/${encodeURIComponent(r.name)}`);
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = r.name;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 5000);
    const kb = Math.max(1, Math.round((r.size_bytes || blob.size || 0) / 1024));
    uiToast(`诊断包已下载：${kb} KB，打码 ${r.redactions || 0} 处`);
  } catch (e) {
    uiToast(e.message || "诊断包没生成成功", "bad");
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "下载诊断包"; }
  }
}

async function runDiagnose() {
  const btn = q("#diagRun");
  const groups = q("#diagGroups");
  if (btn) { btn.disabled = true; btn.textContent = "正在检查…"; }
  try {
    const d = await api("/api/admin/diagnose");
    renderDiagnose(d);
    if (d.summary && d.summary.fail) uiToast(`发现 ${d.summary.fail} 个必须处理的问题`);
    else if (d.summary && d.summary.warn) uiToast(`有 ${d.summary.warn} 项建议关注`);
    else uiToast("全部检查通过");
  } catch (e) {
    if (groups) groups.innerHTML = `<div class="diag-empty">检查失败：${esc(e.message)}</div>`;
    uiToast(e.message);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "重新体检"; }
  }
}

function renderDiagnose(d) {
  const sum = d.summary || {};
  const sumEl = q("#diagSum");
  if (sumEl) {
    const level = sum.fail ? "fail" : (sum.warn ? "warn" : "ok");
    sumEl.className = `diag-sum ${level}`;
    sumEl.innerHTML = `<b>${sum.ok || 0}</b> 项通过 · <b>${sum.warn || 0}</b> 项关注 · `
      + `<b>${sum.fail || 0}</b> 项待处理 · 用时 ${(sum.elapsed_ms || 0) / 1000}s`;
  }
  const when = q("#diagWhen");
  if (when) when.textContent = d.generated_at ? `检查于 ${d.generated_at}` : "";

  const groups = q("#diagGroups");
  if (!groups) return;
  const items = d.items || [];
  groups.dataset.items = "1";
  if (!items.length) {
    groups.innerHTML = `<div class="diag-empty">没有检查项。</div>`;
    return;
  }
  const buckets = [];
  const index = new Map();
  for (const it of items) {
    if (!index.has(it.group)) { index.set(it.group, []); buckets.push(it.group); }
    index.get(it.group).push(it);
  }
  groups.innerHTML = buckets.map((g) => {
    const rows = index.get(g);
    const worst = rows.some((r) => r.status === "fail") ? "fail"
      : rows.some((r) => r.status === "warn") ? "warn" : "ok";
    return `<div class="diag-group">
      <div class="diag-group-head"><span class="diag-dot ${worst}"></span>${esc(g)}</div>
      ${rows.map((r) => `<div class="diag-row ${r.status}">
        <span class="diag-badge ${r.status}">${DIAG_ICON[r.status] || "?"}</span>
        <span class="diag-label">${esc(r.label)}</span>
        <span class="diag-detail">${esc(r.detail || "")}</span>
        ${r.hint ? `<span class="diag-hint">${esc(r.hint)}</span>` : ""}
      </div>`).join("")}
    </div>`;
  }).join("");
}

/* ---- ESM 兼容桥：迁移期把其它脚本还要按老名字调用的符号挂回 window ---- */
Object.assign(window, { loadDiagnosePage });

export { DIAG_ICON, downloadDiagnoseBundle, loadDiagnosePage, renderDiagnose, runDiagnose };
