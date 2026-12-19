/* 知识库切块与检索可视化：策略说明、切块预览、检索试验、重建分块。 */
/* 已迁到 ES Module：共享请求层 / DOM 工具从 shared 直接 import；其余对外符号走文件末尾的兼容桥。 */
import { api } from "../shared/api.js";
import { esc, uiToast, $ } from "../shared/dom.js";
import { confirmDanger } from "../shared/danger.js";

async function loadRagPanel() {
  if (!$("ragSize")) return;
  const t = await api("/api/kb/tuning").catch(() => null);
  if (!t) return;
  $("ragSize").value = t.chunk_size;
  $("ragTopK").value = t.top_k;
  if ($("ragParent")) $("ragParent").checked = t.parent_context !== false;
  $("ragHint").textContent = `切 ${t.chunk_size} 字 · 返回 ${t.top_k} 段 · ${t.vector ? "向量重排已开" : "关键词召回"}`
    + `${t.parent_context === false ? " · 父子块已关" : " · 父子块已开"}`;
  $("ragPipe").innerHTML = (t.pipeline || []).map((s, i) => `
    <li><span class="rag-step">${i + 1}</span><span>${esc(s)}</span></li>`).join("");
  const store = t.store || { current: "sqlite", items: [] };
  if ($("ragStores")) {
    $("ragStores").innerHTML = store.items.map((s) => `
      <div class="rag-store">
        <span class="badge ${s.available ? "good" : "off"}">${esc(s.label)}</span>
        <span class="hint">${esc(s.detail)}</span>
        ${s.current ? '<span class="badge good">当前</span>' : ""}
      </div>`).join("");
  }
  S.rag = t;
}

async function saveRagParam() {
  const size = Math.max(160, Math.min(1200, Number($("ragSize").value) || 420));
  const topK = Math.max(1, Math.min(10, Number($("ragTopK").value) || 3));
  const parent = $("ragParent") ? $("ragParent").checked : undefined;
  await api("/api/kb/tuning", { method: "POST", body: { chunk_size: size, top_k: topK, parent_context: parent } });
  uiToast(`已保存：切 ${size} 字、返回 ${topK} 段${parent === undefined ? "" : (parent ? "、父子块开" : "、父子块关")}`);
  await loadKbPage();
}

async function previewChunks() {
  const text = $("ragPreviewText").value.trim();
  if (!text) { uiToast("先粘一段正文"); return; }
  const size = Number($("ragSize").value) || 420;
  const r = await api("/api/kb/chunk-preview", { method: "POST", body: { text, size } });
  const items = r.items || [];
  $("ragPreviewSum").textContent = `${fmtInt(r.chars)} 字 → ${r.total} 块 · 每块目标 ${r.size} 字`;
  $("ragChunks").innerHTML = items.map((it) => `
    <article class="rag-chunk">
      <div class="rag-chunk-head"><span>第 ${it.index} 块</span><span>${fmtInt(it.chars)} 字</span></div>
      <p>${esc(it.text)}${it.chars > it.text.length ? "…" : ""}</p>
    </article>`).join("") || `<div class="hint">没有切出内容</div>`;
}

async function runRagSearch() {
  const q = $("ragQuery").value.trim();
  if (!q) { uiToast("先输入要检索的问题"); return; }
  $("ragSearchBtn").disabled = true;
  const topK = Number($("ragTopK").value) || 3;
  try {
    const r = await api("/api/kb/search-preview", { method: "POST", body: { query: q, top_k: topK } });
    const items = r.items || [];
    $("ragSearchSum").textContent = items.length
      ? `${items.length} 条命中 · 耗时 ${r.elapsed_ms} ms · top_k ${r.top_k} · ${r.vector ? "含向量重排" : "纯关键词"}`
      : `没有命中 · 耗时 ${r.elapsed_ms} ms`;
    $("ragHits").innerHTML = items.map((it) => `
      <article class="rag-hit">
        <div class="rag-hit-head">
          <strong>${esc(it.title || "未命名")}</strong>
          <span class="badge">${esc(it.match || "")}</span>
          <span class="rag-score">${Number(it.score || 0).toFixed(2)}</span>
        </div>
        <div class="rag-hit-meta">${esc(it.scope === "personal" ? `个人库 · ${it.username || ""}` : "公共库")} · 块 #${esc(String(it.chunk_id || ""))}</div>
        <p>${esc(it.snippet || "")}</p>
      </article>`).join("");
  } finally {
    $("ragSearchBtn").disabled = false;
  }
}

async function rebuildChunks() {
  const size = Number($("ragSize").value) || 420;
  const res = await confirmDanger({
    operation: "admin.kb.rechunk",
    target_id: "all",
    payload: { size },
  });
  if (!res.confirmed) return;
  const r = res.result || {};
  uiToast(`已重建 ${r.docs || 0} 篇 / ${r.chunks || 0} 块（${r.size || size} 字）`);
  await loadKbPage();
}

/* ---- ESM 兼容桥：迁移期把其它脚本还要按老名字调用的符号挂回 window ---- */
Object.assign(window, { loadRagPanel, previewChunks, rebuildChunks, runRagSearch, saveRagParam });

export { loadRagPanel, previewChunks, rebuildChunks, runRagSearch, saveRagParam };
