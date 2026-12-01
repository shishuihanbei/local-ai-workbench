/* 控制台 · 预设助手：列表 + 编辑（提示词、知识库、建议参数下限） */
/* 已迁到 ES Module：共享请求层 / DOM 工具从 shared 直接 import；其余对外符号走文件末尾的兼容桥。 */
import { api } from "../shared/api.js";
import { esc, uiToast, $ } from "../shared/dom.js";

let PRESET_ROWS = [];
let PRESET_SELECTED = "";

function presetMinText(minB) {
  const b = Number(minB) || 0;
  return b > 0 ? `≥${b}B` : "不限";
}

function presetRowHtml(it) {
  return `<tr>
    <td><b>${esc(it.name)}</b><div class="hint">${esc(it.slug)}</div></td>
    <td>${esc(it.note || "—")}</td>
    <td>${it.use_kb ? '<span class="badge good">强制检索</span>' : "跟随会话"}</td>
    <td>${presetMinText(it.min_b)}</td>
    <td>${esc(String(it.sort || 0))}</td>
    <td>${it.enabled ? '<span class="badge good">显示</span>' : '<span class="badge bad">隐藏</span>'}</td>
    <td class="right"><button class="btn small" data-preset-edit="${esc(it.slug)}">编辑</button></td>
  </tr>`;
}

async function loadPresetsAdmin() {
  const d = await api("/api/admin/presets");
  PRESET_ROWS = d.items || [];
  const rows = $("presetRows");
  if (rows) {
    rows.innerHTML = PRESET_ROWS.length
      ? PRESET_ROWS.map(presetRowHtml).join("")
      : '<tr><td colspan="7" class="hint">还没有助手，先运行一次升级迁移</td></tr>';
  }
  if (PRESET_SELECTED) {
    const hit = PRESET_ROWS.find((it) => it.slug === PRESET_SELECTED);
    if (hit) fillPresetForm(hit);
  }
}

function fillPresetForm(it) {
  PRESET_SELECTED = it.slug;
  $("presetName").value = it.name || "";
  $("presetNote").value = it.note || "";
  $("presetPrompt").value = it.prompt || "";
  $("presetSort").value = String(it.sort || 0);
  $("presetUseKb").checked = !!it.use_kb;
  $("presetEnabled").checked = !!it.enabled;
  $("presetMinB").value = String(Number(it.min_b) || 0);
  $("presetEditorTitle").textContent = `编辑助手：${it.name}`;
  $("presetEditorHint").textContent = `slug=${it.slug} · 保存后下一条消息生效；提示词不会下发到浏览器`;
  $("savePreset").disabled = false;
}

async function savePreset() {
  if (!PRESET_SELECTED) throw new Error("先点列表里的「编辑」选一个助手");
  const body = {
    name: $("presetName").value.trim(),
    note: $("presetNote").value.trim(),
    prompt: $("presetPrompt").value.trim(),
    use_kb: $("presetUseKb").checked,
    enabled: $("presetEnabled").checked,
    min_b: Number($("presetMinB").value) || 0,
    sort: Number($("presetSort").value) || 0,
  };
  if (!body.name) throw new Error("名称不能为空");
  if (!body.prompt) throw new Error("提示词不能为空");
  await api(`/api/admin/presets/${PRESET_SELECTED}`, { method: "PATCH", body: JSON.stringify(body) });
  uiToast("助手已保存");
  await loadPresetsAdmin();
}

document.addEventListener("click", (ev) => {
  const edit = ev.target.closest("[data-preset-edit]");
  if (!edit) return;
  const hit = PRESET_ROWS.find((it) => it.slug === edit.dataset.presetEdit);
  if (hit) fillPresetForm(hit);
});

const presetRefreshBtn = $("refreshPresets");
if (presetRefreshBtn) presetRefreshBtn.addEventListener("click", () => loadPresetsAdmin().catch((e) => uiToast(e.message, "bad")));
const presetSaveBtn = $("savePreset");
if (presetSaveBtn) presetSaveBtn.addEventListener("click", () => savePreset().catch((e) => uiToast(e.message, "bad")));

/* ---- ESM 兼容桥：迁移期把其它脚本还要按老名字调用的符号挂回 window ---- */
Object.assign(window, { loadPresetsAdmin });

export { PRESET_ROWS, PRESET_SELECTED, fillPresetForm, loadPresetsAdmin, presetMinText, presetRefreshBtn, presetRowHtml, presetSaveBtn, savePreset };
