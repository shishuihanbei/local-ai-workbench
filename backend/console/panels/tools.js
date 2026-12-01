/* 控制台 · 自定义 HTTP 工具：让助手真的能调外部接口（文生图等） */
let TOOL_ROWS = [];
let TOOL_SELECTED = 0;
let TOOL_IS_BUILTIN = false;

const DEFAULT_TOOL_SCHEMA = '{"type":"object","properties":{},"required":[]}';

function toolRowHtml(it) {
  return `<tr>
    <td><b>${esc(it.name)}</b><div class="hint">${esc(it.title || "—")}</div></td>
    <td>${esc(it.description || "—")}</td>
    <td><span class="badge">${esc(it.method)}</span><div class="hint">${esc(it.url)}</div></td>
    <td>${esc(String(Number(it.timeout) || 20))}s</td>
    <td>${it.builtin ? '<span class="badge">内置模板</span>' : "自建"}</td>
    <td>${it.enabled ? '<span class="badge good">启用</span>' : '<span class="badge bad">停用</span>'}</td>
    <td class="right">
      <button class="btn small" data-tool-try="${esc(String(it.id))}">试跑</button>
      <button class="btn small" data-tool-edit="${esc(String(it.id))}">编辑</button>
      ${it.enabled ? `<button class="btn small" data-tool-off="${esc(String(it.id))}">停用</button>` : `<button class="btn small" data-tool-on="${esc(String(it.id))}">启用</button>`}
      ${it.builtin ? "" : `<button class="btn small" data-tool-del="${esc(String(it.id))}">删除</button>`}
    </td>
  </tr>`;
}

async function loadToolsAdmin() {
  const d = await api("/api/admin/tools");
  TOOL_ROWS = d.items || [];
  const rows = $("toolRows");
  if (rows) {
    rows.innerHTML = TOOL_ROWS.length
      ? TOOL_ROWS.map(toolRowHtml).join("")
      : '<tr><td colspan="7" class="hint">还没有工具，点右上角「新建工具」</td></tr>';
  }
  if (TOOL_SELECTED) {
    const hit = TOOL_ROWS.find((it) => it.id === TOOL_SELECTED);
    if (hit) fillToolForm(hit);
  }
}

function fillToolForm(it) {
  TOOL_SELECTED = it.id;
  TOOL_IS_BUILTIN = !!it.builtin;
  $("toolName").value = it.name || "";
  $("toolTitle").value = it.title || "";
  $("toolMethod").value = it.method || "POST";
  $("toolUrl").value = it.url || "";
  $("toolTimeout").value = String(Number(it.timeout) || 20);
  $("toolAllowHosts").value = it.allow_hosts || "";
  $("toolSort").value = String(it.sort || 0);
  $("toolEnabled").checked = !!it.enabled;
  $("toolDesc").value = it.description || "";
  $("toolSchema").value = it.params_schema || DEFAULT_TOOL_SCHEMA;
  $("toolHeaders").value = it.headers || "{}";
  $("toolBody").value = it.body_template || "";
  $("toolEditorTitle").textContent = `编辑工具：${it.title || it.name}`;
  $("toolEditorHint").textContent = it.builtin
    ? `内置模板 · 改完地址或模型名后勾上「启用」保存，就变成可用工具`
    : `id=${it.id} · 保存后下一条消息生效`;
  $("saveTool").disabled = false;
}

function blankToolForm() {
  TOOL_SELECTED = 0;
  TOOL_IS_BUILTIN = false;
  $("toolName").value = "";
  $("toolTitle").value = "";
  $("toolMethod").value = "POST";
  $("toolUrl").value = "";
  $("toolTimeout").value = "20";
  $("toolAllowHosts").value = "";
  $("toolSort").value = "0";
  $("toolEnabled").checked = true;
  $("toolDesc").value = "";
  $("toolSchema").value = DEFAULT_TOOL_SCHEMA;
  $("toolHeaders").value = '{"Content-Type":"application/json"}';
  $("toolBody").value = "";
  $("toolEditorTitle").textContent = "新建工具";
  $("toolEditorHint").textContent = "工具名用英文；body 模板里用 {{参数名}} 取模型填的参数";
  $("saveTool").disabled = false;
  $("toolTestPanel").hidden = true;
}

function readToolForm() {
  return {
    name: $("toolName").value.trim(),
    title: $("toolTitle").value.trim(),
    description: $("toolDesc").value.trim(),
    method: $("toolMethod").value,
    url: $("toolUrl").value.trim(),
    headers: $("toolHeaders").value.trim() || "{}",
    params_schema: $("toolSchema").value.trim() || DEFAULT_TOOL_SCHEMA,
    body_template: $("toolBody").value,
    timeout: Number($("toolTimeout").value) || 20,
    allow_hosts: $("toolAllowHosts").value.trim(),
    enabled: $("toolEnabled").checked,
    sort: Number($("toolSort").value) || 0,
  };
}

async function saveTool() {
  const body = readToolForm();
  if (!body.name) throw new Error("工具名不能为空");
  if (!body.url) throw new Error("接口地址不能为空");
  if (TOOL_SELECTED) {
    await api(`/api/admin/tools/${TOOL_SELECTED}`, { method: "PATCH", body: JSON.stringify(body) });
  } else {
    await api("/api/admin/tools", { method: "POST", body: JSON.stringify(body) });
  }
  uiToast(body.enabled ? "工具已保存并启用" : "工具已保存（未启用）");
  await loadToolsAdmin();
}

async function toggleTool(id, enabled) {
  await api(`/api/admin/tools/${id}`, { method: "PATCH", body: JSON.stringify({ enabled }) });
  uiToast(enabled ? "已启用" : "已停用");
  await loadToolsAdmin();
}

async function deleteTool(id) {
  if (!confirm("删除后要重新配一遍，确定删？")) return;
  await api(`/api/admin/tools/${id}`, { method: "DELETE" });
  uiToast("已删除");
  TOOL_SELECTED = 0;
  await loadToolsAdmin();
}

async function testTool() {
  const spec = readToolForm();
  let args = {};
  const raw = ($("toolTestArgs").value || "").trim();
  if (raw) {
    try { args = JSON.parse(raw); } catch (e) { throw new Error("试跑参数不是合法 JSON"); }
  }
  $("toolTestPanel").hidden = false;
  $("toolTestOut").textContent = "请求中…";
  const r = await api("/api/admin/tools/test", { method: "POST", body: JSON.stringify({ spec, args }) });
  const head = [
    r.ok ? "✅ 成功" : "❌ 失败",
    r.status ? `HTTP ${r.status}` : "",
    r.dur_ms ? `${r.dur_ms} ms` : "",
    r.polls ? `轮询 ${r.polls} 次` : "",
    r.error ? `错误：${r.error}` : "",
  ].filter(Boolean).join(" · ");
  const req = r.request ? [
    `\n请求：${r.request.method} ${r.request.url}`,
    Object.keys(r.request.headers || {}).length
      ? `请求头：${Object.entries(r.request.headers).map(([k, v]) => `${k}: ${v}`).join(" · ")}`
      : "",
    Object.keys(r.request.args || {}).length
      ? `入参：${JSON.stringify(r.request.args, null, 0)}`
      : "",
    r.request.body ? `请求体：${r.request.body}` : "",
  ].filter(Boolean).join("\n") : "";
  const text = (r.text || "").slice(0, 2000);
  $("toolTestOut").textContent = `${head}${req}\n\n${text}`;
  (r.images || []).slice(0, 4).forEach((src) => {
    const img = document.createElement("img");
    img.className = "tool-test-img";
    img.src = src;
    $("toolTestOut").appendChild(img);
  });
  if (r.ok && !(r.images || []).length) {
    $("toolTestOut").textContent += "\n\n（响应里没识别到图片。ComfyUI 的 /prompt 会自动去 /history 轮询取图，最多等约 90 秒；其它只回任务 id 的接口仍需要中间层再查一次结果）";
  }
}

document.addEventListener("click", (ev) => {
  const tryBtn = ev.target.closest("[data-tool-try]");
  if (tryBtn) {
    const hit = TOOL_ROWS.find((it) => it.id === Number(tryBtn.dataset.toolTry));
    if (!hit) return;
    fillToolForm(hit);
    if ($("toolTestArgs")) $("toolTestArgs").value = "";
    if ($("toolTestPanel")) $("toolTestPanel").hidden = false;
    testTool().catch((e) => uiToast(e.message, "bad"));
    return;
  }
  const edit = ev.target.closest("[data-tool-edit]");
  if (edit) {
    const hit = TOOL_ROWS.find((it) => it.id === Number(edit.dataset.toolEdit));
    if (hit) fillToolForm(hit);
    return;
  }
  const on = ev.target.closest("[data-tool-on]");
  if (on) { toggleTool(Number(on.dataset.toolOn), true).catch((e) => uiToast(e.message, "bad")); return; }
  const off = ev.target.closest("[data-tool-off]");
  if (off) { toggleTool(Number(off.dataset.toolOff), false).catch((e) => uiToast(e.message, "bad")); return; }
  const del = ev.target.closest("[data-tool-del]");
  if (del) deleteTool(Number(del.dataset.toolDel)).catch((e) => uiToast(e.message, "bad"));
});

const toolRefreshBtn = $("refreshTools");
if (toolRefreshBtn) toolRefreshBtn.addEventListener("click", () => loadToolsAdmin().catch((e) => uiToast(e.message, "bad")));
const toolNewBtn = $("newTool");
if (toolNewBtn) toolNewBtn.addEventListener("click", () => blankToolForm());
const toolSaveBtn = $("saveTool");
if (toolSaveBtn) toolSaveBtn.addEventListener("click", () => saveTool().catch((e) => uiToast(e.message, "bad")));
const toolTestBtn = $("testTool");
if (toolTestBtn) toolTestBtn.addEventListener("click", () => testTool().catch((e) => uiToast(e.message, "bad")));
