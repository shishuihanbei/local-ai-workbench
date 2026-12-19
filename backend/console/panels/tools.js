/* 控制台 · 自定义 HTTP 工具：让助手真的能调外部接口（文生图等） */
/* 已迁到 ES Module：共享请求层 / DOM 工具从 shared 直接 import；其余对外符号走文件末尾的兼容桥。 */
import { api } from "../shared/api.js";
import { esc, uiToast, $, confirmInline } from "../shared/dom.js";
import { confirmDanger } from "../shared/danger.js";

let TOOL_ROWS = [];
let TOOL_SELECTED = 0;
let TOOL_IS_BUILTIN = false;

const DEFAULT_TOOL_SCHEMA = '{"type":"object","properties":{},"required":[]}';
let TOOL_TEMPLATES = [];
const RUN_BUSY = { image: false, video: false, tool: false };
let TOOL_TEMPLATES_LOADED = false;
let TOOL_TEMPLATES_LOADING = null;

function roleLabel(roles) {
  if (!roles) return "所有账号";
  return roles.split(",").map((r) => (r === "admin" ? "管理员" : "普通用户")).join(" + ");
}

function toolRowHtml(it) {
  return `<tr>
    <td><b>${esc(it.name)}</b><div class="hint">${esc(it.title || "—")}</div></td>
    <td>${esc(it.description || "—")}</td>
    <td><span class="badge">${esc(it.method)}</span><div class="hint">${esc(it.url)}</div></td>
    <td>${esc(String(Number(it.timeout) || 20))}s</td>
    <td class="nowrap">${esc(roleLabel(it.roles))}</td>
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
      : '<tr><td colspan="8" class="hint">还没有工具，点右上角「新建工具」</td></tr>';
  }
  if (TOOL_SELECTED) {
    const hit = TOOL_ROWS.find((it) => it.id === TOOL_SELECTED);
    if (hit) fillToolForm(hit);
  }
  if (typeof loadToolCalls === "function") {
    try { await loadToolCalls(); } catch (e) { /* 调用日志读不到不影响主表 */ }
  }
  if (typeof loadMcpServers === "function") {
    try { await loadMcpServers(); } catch (e) { /* MCP 表读不到不影响工具主表 */ }
  }
  if (typeof loadImageConfig === "function") {
    try { await loadImageConfig(); } catch (e) { /* 生图配置读不到不影响主表 */ }
  }
  if (typeof loadVideoConfig === "function") {
    try { await loadVideoConfig(); } catch (e) { /* 视频配置读不到不影响主表 */ }
  }
  if (typeof loadMediaLibrary === "function") {
    try { await loadMediaLibrary(); } catch (e) { /* 素材库读不到不影响主表 */ }
  }
  if (typeof loadMediaManifests === "function") {
    try { await loadMediaManifests(); } catch (e) { /* 创作清单读不到不影响主表 */ }
  }
  if (typeof loadFfmpeg === "function") {
    try { await loadFfmpeg(); } catch (e) { /* 媒体工具状态读不到不影响主表 */ }
  }
  if (typeof loadMediaCenter === "function") {
    try { await loadMediaCenter(); } catch (e) { /* 创作中心状态读不到不影响主表 */ }
  }
  // 模板是管理员接口，只能在登录后的工具页初始化时拉；模块加载阶段不请求。
  try { await loadToolTemplates(); } catch (e) { /* 模板读不到不影响新建工具 */ }
}

/* ---------- 创作中心：总开关 + 视频兼容矩阵 ---------- */
async function loadMediaCenter() {
  const body = $("mediaCenterBody");
  const btn = $("mediaCenterToggle");
  if (!body || !btn) return;
  let d;
  try {
    d = await api("/api/media/center");
  } catch (e) {
    body.textContent = "创作中心状态读不到：" + (e.message || e);
    return;
  }
  renderMediaCenter(d);
  loadCurated().catch(() => {});
  loadComfyLifecycle().catch(() => {});
}

async function loadComfyLifecycle() {
  if (!$("mediaComfyState")) return;
  try {
    renderComfyLifecycle(await api("/api/media/comfy"));
  } catch (e) {
    const box = $("mediaComfyState");
    if (box) box.textContent = "引擎状态读不到：" + (e.message || e);
  }
}

function renderComfyLifecycle(d) {
  const box = $("mediaComfyState");
  const start = $("mediaComfyStart");
  const stop = $("mediaComfyStop");
  const idle = $("mediaComfyIdle");
  if (!box) return;
  const dev = d.device === "cpu" ? "CPU 模式（这台机器没有可用显卡）" : (d.device === "cuda" ? "显卡（" + (d.device_name || "CUDA") + "）" : "");
  if (!d.installed) {
    box.textContent = "ComfyUI 还没装：先点上面「下载模型」时会把引擎一起装好";
  } else if (d.running) {
    const mine = !!d.started_by_us;
    box.textContent = `引擎运行中${dev ? " · " + dev : ""}${d.version ? " · 版本 " + d.version : ""}`
      + `${mine && d.idle_seconds != null ? ` · 已空闲 ${Math.round(d.idle_seconds / 60)} 分钟` : ""}`
      + `${mine ? "" : "（这个进程不是产品拉起来的，点「停止」不会动它）"}`;
  } else {
    box.textContent = `引擎没在跑${dev ? " · " + dev : ""}：出图时会自动拉起，也可以直接点「启动」`;
  }
  if (start) { start.disabled = !d.installed || d.running; start.textContent = "启动"; }
  if (stop) { stop.disabled = !d.running; }
  if (idle) idle.value = String(d.auto_stop_minutes || 0);
  const py = $("mediaComfyPython");
  const pyHint = $("mediaComfyPythonHint");
  if (py && document.activeElement !== py) py.value = d.python || "";
  if (pyHint) {
    pyHint.textContent = d.python
      ? `引擎解释器：${d.python}`
      : "引擎解释器：自动找（先看 ComfyUI 目录里的 venv，再看工作台的）";
  }
}

async function comfySavePython() {
  const box = $("mediaComfyPython");
  if (!box) return;
  const path = (box.value || "").trim();
  try {
    const d = await api("/api/media/comfy/python", { method: "PUT", body: JSON.stringify({ path }) });
    renderComfyLifecycle(d);
    uiToast(path ? "解释器已保存" : "已改回自动查找解释器");
  } catch (e) {
    uiToast(e.message || "保存解释器失败", "bad");
  }
}

async function comfyStart() {
  const btn = $("mediaComfyStart");
  if (!btn || btn.disabled) return;
  btn.disabled = true;
  btn.textContent = "启动中…";
  try {
    const d = await api("/api/media/comfy/start", { method: "POST", body: "{}" });
    renderComfyLifecycle(d);
    uiToast("ComfyUI 已经起来了");
  } catch (e) {
    uiToast(e.message || "启动失败", "bad");
    renderComfyLifecycle(await api("/api/media/comfy").catch(() => ({ installed: false })));
  }
}

async function comfyStop() {
  const btn = $("mediaComfyStop");
  if (!btn || btn.disabled) return;
  btn.disabled = true;
  btn.textContent = "停止中…";
  try {
    const d = await api("/api/media/comfy/stop", { method: "POST", body: "{}" });
    renderComfyLifecycle(d);
    uiToast("ComfyUI 已停止，显存/内存已释放");
  } catch (e) {
    uiToast(e.message || "停止失败", "bad");
  }
  loadComfyLifecycle().catch(() => {});
}

async function comfySetIdle(value) {
  try {
    const d = await api("/api/media/comfy/auto-stop", { method: "PUT", body: JSON.stringify({ minutes: Number(value) || 0 }) });
    renderComfyLifecycle(d);
    uiToast(Number(value) ? `空闲 ${value} 分钟后自动停` : "已关闭空闲自动停");
  } catch (e) {
    uiToast(e.message || "设置失败", "bad");
  }
}

function renderMediaCenter(d) {
  const body = $("mediaCenterBody");
  const btn = $("mediaCenterToggle");
  if (!body || !btn) return;
  const on = !!d.enabled;
  btn.disabled = false;
  btn.textContent = on ? "已开启 · 点这里关闭" : "已关闭 · 点这里开启";
  btn.dataset.enabled = on ? "1" : "0";
  const eng = d.engine || {};
  const hw = d.hardware || {};
  const gpus = hw.gpus || [];
  const gpuText = gpus.length
    ? gpus.map((g) => `${esc(g.name || g.id || "显卡")}${g.vram_mb ? `（${Math.round(g.vram_mb / 1024 * 10) / 10}GB）` : "（显存读不到）"}`).join("、")
    : (hw.note || "没有检测到可用显卡");
  const lines = [
    on ? "状态：已开启，允许下载视觉模型并启动本地出图引擎。" : "状态：已关闭，视觉模型不会下载，本地出图引擎不会启动；手动填的 ComfyUI 地址仍可使用。",
    `显卡：${gpuText}`,
    `内存：${hw.ram_free_gb || 0}GB 可用 / ${hw.ram_total_gb || 0}GB 总共`,
    eng.reachable
      ? `ComfyUI：${esc(eng.base_url || "")} 可达${eng.version ? `，版本 ${esc(eng.version)}` : ""}${eng.queue && (eng.queue.running || eng.queue.pending) ? `，队列 ${eng.queue.running || 0} 在跑 / ${eng.queue.pending || 0} 排队` : ""}`
      : `ComfyUI：${esc(eng.base_url || "")} 未连上${eng.note ? `（${esc(eng.note)}）` : ""}`,
  ];
  body.innerHTML = lines.map((t) => `<div>${t}</div>`).join("");
  const ins = $("mediaCenterInstall");
  if (ins && d.install) {
    ins.hidden = false;
    ins.textContent = d.install.comfy_installed
      ? `本地引擎目录：${d.install.comfy_dir}`
      : `本地引擎还没装（${d.install.comfy_dir || "平台目录未配置"}）：开启后会按需安装，不预装。`;
  }
  const wrap = $("mediaMatrixWrap");
  const rows = $("mediaMatrixRows");
  if (wrap && rows && Array.isArray(d.matrix)) {
    wrap.hidden = false;
    const tag = { ok: ["可用", "ok"], warn: ["勉强", "warn"], block: ["不行", "bad"] };
    rows.innerHTML = d.matrix.map((m) => {
      const [txt, cls] = tag[m.verdict] || ["未知", ""];
      const need = m.kind === "cloud"
        ? "云端"
        : `显存 ${m.vram_gb}GB / 内存 ${m.ram_gb}GB`;
      const kind = m.kind === "cloud" ? "云端" : (m.kind === "i2v" ? "图生视频" : "文生视频");
      return `<tr><td>${esc(m.label)}</td><td>${kind}</td><td>${need}</td>`
        + `<td><span class="media-verdict ${cls}">${txt}</span> ${esc(m.reason || "")}</td>`
        + `<td class="hint">${esc(m.note || "")}</td></tr>`;
    }).join("");
  }
}

async function toggleMediaCenter() {
  const btn = $("mediaCenterToggle");
  if (!btn || btn.disabled) return;
  const next = btn.dataset.enabled !== "1";
  btn.disabled = true;
  btn.textContent = next ? "正在开启…" : "正在关闭…";
  try {
    const d = await api("/api/media/center", {
      method: "PUT",
      body: JSON.stringify({ enabled: next }),
    });
    renderMediaCenter(d);
    uiToast(next ? "创作中心已开启" : "创作中心已关闭，之后不会再下载视觉模型");
  } catch (e) {
    btn.disabled = false;
    uiToast("开关没存上：" + (e.message || e));
  }
}

/* ---------- 精选工作流（SD 1.5）：先预检、再下载、下完能直接挂到生图面板 ---------- */
function curBytes(n) {
  const v = Number(n) || 0;
  if (v >= 1073741824) return `${(v / 1073741824).toFixed(2)} GB`;
  if (v >= 1048576) return `${(v / 1048576).toFixed(1)} MB`;
  if (v >= 1024) return `${(v / 1024).toFixed(0)} KB`;
  return `${v.toFixed(0)} B`;
}

async function loadCurated() {
  const box = $("mediaCurated");
  if (!box) return;
  try {
    renderCurated(await api("/api/media/curated"));
  } catch (e) {
    const sum = $("mediaCuratedSummary");
    if (sum) sum.textContent = "精选工作流状态读不到：" + (e.message || e);
  }
}

function renderCurated(d) {
  const btnP = $("mediaCuratedPrepare");
  const btnA = $("mediaCuratedApply");
  if (!btnP || !btnA) return;
  const wf = d.workflow || {};
  const fit = d.fit || {};
  const file = d.file || {};
  const dl = d.download || null;
  const sum = $("mediaCuratedSummary");
  if (sum) {
    sum.textContent = `${wf.name || "精选文生图"} · 节点只用核心集（${(wf.nodes || []).join("、")}）· ${curBytes((d.model || {}).bytes)}`;
  }
  const fitBox = $("mediaCuratedFit");
  if (fitBox) {
    const lv = fit.level || "";
    const need = (fit.required || {}).vram_mb || 0;
    const mine = (fit.hardware || {}).vram_mb || 0;
    if (lv === "block") {
      fitBox.innerHTML = `<span class="media-verdict bad">跑不动</span> ${esc((fit.reasons || []).join("；"))}；不会去下载模型`;
    } else if (lv === "warn") {
      fitBox.innerHTML = `<span class="media-verdict warn">勉强</span> 512×512 建议 ${need}MB 显存，本机 ${mine}MB：${esc((fit.reasons || []).join("；"))}`;
    } else {
      fitBox.innerHTML = `<span class="media-verdict ok">够用</span> 512×512、20 步建议 ${need}MB 显存，本机 ${mine}MB`;
    }
  }
  const fileBox = $("mediaCuratedFile");
  if (fileBox) {
    const name = (d.model || {}).filename || "模型";
    const expected = curBytes((d.model || {}).bytes);
    if (d.ready) {
      fileBox.textContent = `模型已就绪：${name}（${expected}），sha256 已校验，位置 ${file.path}`;
    } else if (dl && ["queued", "probing", "running", "paused", "verifying"].includes(dl.state)) {
      const stateTxt = { queued: "排队", probing: "探测", running: "下载中", paused: "已暂停", verifying: "校验中" }[dl.state] || dl.state;
      fileBox.textContent = `${stateTxt} ${dl.pct || 0}%（${curBytes(dl.done)} / ${curBytes(dl.total || (d.model || {}).bytes)}${dl.speed ? `，${curBytes(dl.speed)}/s` : ""}）`;
    } else if (dl && dl.state === "error") {
      fileBox.textContent = `上次下载失败：${dl.error || "原因没记下来"}；再点一次会重试`;
    } else {
      fileBox.textContent = `模型还没下载：${name}（${expected}），点「下载模型」走统一下载器`;
    }
  }
  const blocked = (fit.level || "") === "block";
  const busy = !!(dl && ["queued", "probing", "running", "paused", "verifying"].includes(dl.state));
  btnP.disabled = busy;
  btnP.textContent = d.ready ? "已就绪 · 重新检查" : (busy ? "下载中…" : (blocked ? "这台机器跑不动" : "下载模型"));
  btnA.disabled = !d.ready;
  btnA.textContent = d.ready ? "挂到生图面板" : "先下模型";
}

async function prepareCurated() {
  const btn = $("mediaCuratedPrepare");
  if (!btn || btn.disabled) return;
  btn.disabled = true;
  btn.textContent = "准备中…";
  try {
    const d = await api("/api/media/curated/prepare", { method: "POST", body: "{}" });
    renderCurated(d);
    uiToast(d.note || "已开始准备精选工作流");
  } catch (e) {
    btn.disabled = false;
    renderCurated(await api("/api/media/curated").catch(() => ({ fit: {}, workflow: {}, model: {}, file: {} })));
    uiToast(e.message || "准备失败", "bad");
  }
  loadMediaCenter().catch(() => {});
}

async function applyCurated() {
  const btn = $("mediaCuratedApply");
  if (!btn || btn.disabled) return;
  btn.disabled = true;
  btn.textContent = "正在挂…";
  try {
    const d = await api("/api/media/curated/apply", { method: "POST", body: "{}" });
    uiToast(d.note || "已挂到生图面板");
    if (typeof loadImageConfig === "function") await loadImageConfig();
  } catch (e) {
    uiToast(e.message || "挂到生图面板失败", "bad");
  }
  btn.disabled = false;
  loadCurated().catch(() => {});
}

async function checkVideoCompat() {
  const box = $("vidCompat");
  if (!box) return;
  const pick = (id, def) => {
    const el = $(id);
    const v = el ? String(el.value || "").trim() : "";
    return v || def;
  };
  const preset = document.querySelector('input[name="vidMode"]:checked');
  const mode = preset ? preset.value : "auto";
  const provider = (mode === "fixed" && $("vidFixed") ? $("vidFixed").value : "") || "";
  let width = 1280, height = 720;
  const size = pick("vidSize", "1280x720");
  const mm = /^(\d{2,4})\s*[x×*]\s*(\d{2,4})$/i.exec(size);
  if (mm) { width = Number(mm[1]); height = Number(mm[2]); }
  const seconds = Number(pick("vidSeconds", "5")) || 5;
  const local = ["comfyui"].includes(String(provider).toLowerCase());
  const model = local ? pick("vidModel", "") : "";
  try {
    const r = await api("/api/media/precheck", {
      method: "POST",
      body: JSON.stringify({ kind: "video", width, height, seconds, model, provider: local ? "comfyui" : provider }),
    });
    const head = r.ok ? (r.level === "warn" ? "⚠ 能试，但可能不稳" : "✔ 这台机器够用") : "✖ 这台机器跑不动";
    box.innerHTML = `<b>${head}</b> ${(r.reasons || []).map(esc).join("；")}`
      + ((r.suggestions || []).length ? `<br>建议：${r.suggestions.map(esc).join("；")}` : "");
    box.dataset.ok = r.ok ? "1" : "0";
    box.dataset.level = r.level || "";
  } catch (e) {
    box.textContent = "预检没做成：" + (e.message || e);
    box.dataset.ok = "1";
  }
}


async function loadToolTemplates() {
  const sel = $("toolTemplate");
  if (!sel) return;
  if (TOOL_TEMPLATES_LOADED) {
    sel.innerHTML = '<option value="">从内置模板填入…</option>' + TOOL_TEMPLATES
      .map((t, i) => `<option value="${esc(String(i))}">${esc(t.title || t.name)}</option>`).join("");
    return;
  }
  if (TOOL_TEMPLATES_LOADING) return TOOL_TEMPLATES_LOADING;

  TOOL_TEMPLATES_LOADING = (async () => {
    try {
      const d = await api("/api/admin/tools/templates");
      TOOL_TEMPLATES = d.items || [];
      TOOL_TEMPLATES_LOADED = true;
    } catch (e) {
      // 失败不标记已加载，下次进入工具页时允许重试；不影响工具主表。
      TOOL_TEMPLATES = [];
    }
    sel.innerHTML = '<option value="">从内置模板填入…</option>' + TOOL_TEMPLATES
      .map((t, i) => `<option value="${esc(String(i))}">${esc(t.title || t.name)}</option>`).join("");
  })().finally(() => {
    TOOL_TEMPLATES_LOADING = null;
  });
  return TOOL_TEMPLATES_LOADING;
}

function uniqueToolName(base) {
  const used = new Set(TOOL_ROWS.map((t) => t.name));
  let name = base, i = 2;
  while (used.has(name)) name = `${base}_${i++}`;
  return name.slice(0, 32);
}

function applyToolTemplate() {
  const sel = $("toolTemplate");
  if (!sel || sel.value === "") return;
  const tpl = TOOL_TEMPLATES[Number(sel.value)];
  if (!tpl) return;
  blankToolForm();
  $("toolName").value = uniqueToolName(tpl.name || "tool");
  $("toolTitle").value = (tpl.title || "").slice(0, 40);
  $("toolMethod").value = tpl.method || "POST";
  $("toolUrl").value = tpl.url || "";
  $("toolTimeout").value = String(Number(tpl.timeout) || 20);
  $("toolAllowHosts").value = tpl.allow_hosts || "";
  $("toolSort").value = String(Number(tpl.sort) || 0);
  $("toolEnabled").checked = false;
  $("toolDesc").value = tpl.description || "";
  $("toolSchema").value = tpl.params_schema || DEFAULT_TOOL_SCHEMA;
  $("toolHeaders").value = tpl.headers || "{}";
  $("toolBody").value = tpl.body_template || "";
  $("toolRoles").value = tpl.roles || "";
  $("toolEditorHint").textContent = "已从内置模板填入：改好地址/模型名后勾「启用」再保存";
  sel.value = "";
}

async function loadToolCalls() {
  const box = $("toolCallRows");
  if (!box) return;
  const d = await api("/api/admin/tools/calls?limit=30");
  const items = d.items || [];
  if (!items.length) {
    box.innerHTML = '<tr><td colspan="7" class="hint">还没有工具调用。用户开启通用助手后，模型调用这里启用的工具就会记一条。</td></tr>';
    return;
  }
  box.innerHTML = items.map((it) => {
    const ok = String(it.status || "").toLowerCase() === "ok";
    const args = Object.keys(it.arguments || {}).length
      ? JSON.stringify(it.arguments).slice(0, 160) : "—";
    const when = it.created_at ? fmtTime(it.created_at) : "—";
    return `<tr>
      <td class="hint nowrap">${esc(when)}</td>
      <td><b>${esc(it.name)}</b>${it.summary ? `<div class="hint">${esc(it.summary)}</div>` : ""}</td>
      <td>${esc(it.username || "—")}</td>
      <td>${esc(it.model || "—")}</td>
      <td><span class="badge ${ok ? "good" : "bad"}">${ok ? "成功" : esc(it.status || "失败")}</span>${it.error ? `<div class="hint">${esc(it.error)}</div>` : ""}</td>
      <td>${esc(String(Number(it.dur_ms) || 0))} ms</td>
      <td class="hint">${esc(args)}</td>
    </tr>`;
  }).join("");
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
  $("toolRoles").value = it.roles || "";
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
  $("toolRoles").value = "";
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
    roles: $("toolRoles").value,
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
  const res = await confirmDanger({ operation: "admin.tool.delete", target_id: String(id) });
  if (!res.confirmed) return;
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
const toolCallsRefreshBtn = $("refreshToolCalls");
if (toolCallsRefreshBtn) toolCallsRefreshBtn.addEventListener("click", () => loadToolCalls().catch((e) => uiToast(e.message, "bad")));
const toolTemplateSel = $("toolTemplate");
if (toolTemplateSel) {
  toolTemplateSel.addEventListener("change", () => applyToolTemplate());
}
const toolNewBtn = $("newTool");
if (toolNewBtn) toolNewBtn.addEventListener("click", () => { blankToolForm(); $("toolTemplate").value = ""; });
const toolSaveBtn = $("saveTool");
if (toolSaveBtn) toolSaveBtn.addEventListener("click", () => saveTool().catch((e) => uiToast(e.message, "bad")));
const toolTestBtn = $("testTool");
if (toolTestBtn) toolTestBtn.addEventListener("click", () => testTool().catch((e) => uiToast(e.message, "bad")));

/* ---------------- MCP 服务器 ---------------- */
let MCP_ROWS = [];
let MCP_SELECTED = 0;
let MCP_TOOLS = [];

function mcpRowHtml(it) {
  const where = it.transport === "http"
    ? esc(it.url || "—")
    : `${esc(it.command || "—")} ${esc(String(it.args || "[]").slice(0, 90))}`;
  return `<tr>
    <td><b>${esc(it.name)}</b><div class="hint">id=${esc(String(it.id))}</div></td>
    <td><span class="badge">${esc(it.transport)}</span></td>
    <td class="hint">${where}<div>超时 ${esc(String(Number(it.timeout) || 30))}s</div></td>
    <td class="nowrap">${esc(roleLabel(it.roles))}</td>
    <td>${it.enabled ? '<span class="badge good">启用</span>' : '<span class="badge bad">停用</span>'}</td>
    <td class="right nowrap">
      <button class="btn small" data-mcp-edit="${esc(String(it.id))}">编辑</button>
      <button class="btn small" data-mcp-${it.enabled ? "off" : "on"}="${esc(String(it.id))}">${it.enabled ? "停用" : "启用"}</button>
      <button class="btn small" data-mcp-del="${esc(String(it.id))}">删除</button>
    </td>
  </tr>`;
}

async function loadMcpServers() {
  const box = $("mcpRows");
  if (!box) return;
  const d = await api("/api/admin/mcp");
  MCP_ROWS = d.items || [];
  box.innerHTML = MCP_ROWS.length
    ? MCP_ROWS.map(mcpRowHtml).join("")
    : '<tr><td colspan="6" class="hint">还没有 MCP 服务器。先填下面的表单，保存后再点「探测工具」。</td></tr>';
  if (MCP_SELECTED) {
    const hit = MCP_ROWS.find((it) => it.id === MCP_SELECTED);
    if (hit) fillMcpForm(hit);
  }
  const hint = $("mcpEditorHint");
  if (hint && !MCP_SELECTED && !MCP_ROWS.length) {
    hint.textContent = "stdio 服务器需要本机已装好 npx / python 等命令；http 服务器要能直接访问到";
  }
}

function fillMcpForm(it) {
  MCP_SELECTED = it.id;
  $("mcpName").value = it.name || "";
  $("mcpTransport").value = it.transport || "stdio";
  $("mcpCommand").value = it.command || "";
  $("mcpArgs").value = it.args || "[]";
  $("mcpUrl").value = it.url || "";
  $("mcpHeaders").value = it.headers || "{}";
  $("mcpTimeout").value = String(Number(it.timeout) || 30);
  $("mcpRoles").value = it.roles || "";
  $("mcpEnabled").checked = !!it.enabled;
  $("mcpGate").checked = !!it.tool_gate;
  $("mcpEditorTitle").textContent = `编辑 MCP 服务器：${it.name}`;
  $("mcpEditorHint").textContent = `id=${it.id} · 保存后下一轮对话重新探测工具`;
  $("deleteMcp").disabled = false;
  // 选中服务器就直接把已登记的工具清单摆出来：审批列不用先点「探测工具」才看得到
  $("mcpProbePanel").hidden = false;
  refreshMcpTools().catch(() => {});
}

function blankMcpForm() {
  MCP_SELECTED = 0;
  $("mcpName").value = "";
  $("mcpTransport").value = "stdio";
  $("mcpCommand").value = "";
  $("mcpArgs").value = "[]";
  $("mcpUrl").value = "";
  $("mcpHeaders").value = "{}";
  $("mcpTimeout").value = "30";
  $("mcpRoles").value = "";
  $("mcpEnabled").checked = false;
  $("mcpGate").checked = false;
  $("mcpEditorTitle").textContent = "新建 MCP 服务器";
  $("mcpEditorHint").textContent = "stdio 例：npx / [\"-y\",\"@modelcontextprotocol/server-filesystem\",\"D:\\\\\"]";
  $("deleteMcp").disabled = true;
  $("mcpProbePanel").hidden = true;
}

function readMcpForm() {
  return {
    name: $("mcpName").value.trim(),
    transport: $("mcpTransport").value,
    command: $("mcpCommand").value.trim(),
    args: $("mcpArgs").value.trim() || "[]",
    url: $("mcpUrl").value.trim(),
    headers: $("mcpHeaders").value.trim() || "{}",
    timeout: Number($("mcpTimeout").value) || 30,
    roles: $("mcpRoles").value,
    enabled: $("mcpEnabled").checked,
  };
}

async function saveMcp() {
  const body = readMcpForm();
  if (!body.name) throw new Error("服务器名不能为空");
  const r = MCP_SELECTED
    ? await api(`/api/admin/mcp/${MCP_SELECTED}`, { method: "PATCH", body: JSON.stringify(body) })
    : await api("/api/admin/mcp", { method: "POST", body: JSON.stringify(body) });
  if (r.item) MCP_SELECTED = r.item.id;
  uiToast(body.enabled ? "MCP 服务器已保存并启用" : "MCP 服务器已保存（未启用）");
  await loadMcpServers();
}

async function probeMcp() {
  if (!MCP_SELECTED) throw new Error("先保存服务器，再探测");
  $("mcpProbePanel").hidden = false;
  $("mcpToolRows").innerHTML = '<tr><td colspan="4" class="hint">连接中…stdio 首次启动可能要几秒</td></tr>';
  const r = await api(`/api/admin/mcp/${MCP_SELECTED}/probe`, { method: "POST" });
  await refreshMcpTools();
  $("mcpEditorHint").textContent = `探测完成：${(r.tools || []).length} 个工具 · ${Number(r.dur_ms) || 0} ms`;
}

const MCP_STATUS = { approved: "已批准", pending: "待审批", rejected: "已驳回" };

async function refreshMcpTools() {
  if (!MCP_SELECTED) return;
  const d = await api(`/api/admin/mcp/${MCP_SELECTED}/tools`);
  MCP_TOOLS = d.tools || [];
  const gate = !!d.gate;
  if ($("mcpGate")) $("mcpGate").checked = gate;
  if ($("mcpGateHint")) {
    $("mcpGateHint").textContent = gate
      ? "逐工具审批已开：只有「已批准」的工具会进模型清单；服务器新冒出来的工具默认待审批，需要在这里放行。"
      : "逐工具审批未开启：所有工具直接可用。打开后当前工具会被当作基线一次性确认，之后新出现的工具默认「待审批」。";
  }
  $("mcpToolRows").innerHTML = MCP_TOOLS.length
    ? MCP_TOOLS.map((t) => {
        const badge = t.status === "approved" ? "good" : t.status === "rejected" ? "bad" : "warn";
        const review = t.status === "approved"
          ? `<button class="btn small" data-mcp-review="rejected" data-mcp-tool="${esc(t.tool)}">撤销</button>`
          : `<button class="btn small primary" data-mcp-review="approved" data-mcp-tool="${esc(t.tool)}">批准</button>`;
        return `<tr>
        <td><b>${esc(t.tool)}</b></td>
        <td>${esc(t.description || "—")}</td>
        <td class="hint">${esc(Object.keys((t.schema || {}).properties || {}).join("、") || "—")}</td>
        <td><span class="badge ${badge}">${MCP_STATUS[t.status] || esc(t.status)}</span></td>
        <td class="right">
          ${review}
          <button class="btn small" data-mcp-try="${esc(t.tool)}">试跑</button>
        </td>
      </tr>`;
      }).join("")
    : '<tr><td colspan="5" class="hint">连上了，但这个服务器没有声明任何工具</td></tr>';
}

async function reviewMcpTool(tool, status) {
  if (!MCP_SELECTED) throw new Error("先选中服务器");
  await api(`/api/admin/mcp/${MCP_SELECTED}/tools/${encodeURIComponent(tool)}/review`,
    { method: "POST", body: JSON.stringify({ status }) });
  await refreshMcpTools();
  uiToast(status === "approved" ? `已批准 ${tool}` : `已撤销 ${tool}`);
}

async function toggleMcpGate(on) {
  if (!MCP_SELECTED) throw new Error("先保存服务器再开逐工具审批");
  const r = await api(`/api/admin/mcp/${MCP_SELECTED}/gate`, {
    method: "POST", body: JSON.stringify({ enabled: !!on }),
  });
  await refreshMcpTools();
  uiToast(on ? `已开启逐工具审批，当前工具按基线放行 ${Number(r.approved) || 0} 个` : "已关闭逐工具审批，所有工具恢复可用");
}

async function approveAllMcpTools() {
  if (!MCP_SELECTED) throw new Error("先选中服务器");
  const r = await api(`/api/admin/mcp/${MCP_SELECTED}/tools/approve-all`, { method: "POST" });
  await refreshMcpTools();
  uiToast(`已批准 ${Number(r.approved) || 0} 个工具`);
}

async function callMcpTool(tool) {
  if (!MCP_SELECTED) throw new Error("先选中服务器");
  let args = {};
  const raw = ($("mcpCallArgs").value || "").trim();
  if (raw) {
    try { args = JSON.parse(raw); } catch (e) { throw new Error("试跑参数不是合法 JSON"); }
  }
  $("mcpCallOut").textContent = `调用 ${tool} …`;
  const r = await api(`/api/admin/mcp/${MCP_SELECTED}/call`, {
    method: "POST", body: JSON.stringify({ tool, arguments: args }),
  });
  $("mcpCallOut").textContent = [
    r.ok ? "✅ 成功" : "❌ 失败",
    `${Number(r.dur_ms) || 0} ms`,
    r.error ? `错误：${r.error}` : "",
    "",
    String(r.text || "").slice(0, 3000),
  ].filter((x) => x !== undefined).join(" ");
}

async function deleteMcpServer() {
  if (!MCP_SELECTED) return;
  const res = await confirmDanger({ operation: "admin.mcp.delete", target_id: String(MCP_SELECTED) });
  if (!res.confirmed) return;
  uiToast("已删除");
  blankMcpForm();
  await loadMcpServers();
}

document.addEventListener("change", (ev) => {
  if (ev.target.id === "mcpGate") toggleMcpGate(ev.target.checked).catch((e) => {
    ev.target.checked = !ev.target.checked;
    uiToast(e.message, "bad");
  });
});

document.addEventListener("click", (ev) => {
  if (ev.target.closest("#mcpApproveAll")) {
    approveAllMcpTools().catch((e) => uiToast(e.message, "bad"));
    return;
  }
  const review = ev.target.closest("[data-mcp-review]");
  if (review) {
    reviewMcpTool(review.dataset.mcpTool, review.dataset.mcpReview).catch((e) => uiToast(e.message, "bad"));
    return;
  }
  const edit = ev.target.closest("[data-mcp-edit]");
  if (edit) {
    const hit = MCP_ROWS.find((it) => it.id === Number(edit.dataset.mcpEdit));
    if (hit) fillMcpForm(hit);
    return;
  }
  const on = ev.target.closest("[data-mcp-on]");
  if (on) {
    api(`/api/admin/mcp/${on.dataset.mcpOn}`, { method: "PATCH", body: JSON.stringify({ enabled: true }) })
      .then(() => loadMcpServers()).catch((e) => uiToast(e.message, "bad"));
    return;
  }
  const off = ev.target.closest("[data-mcp-off]");
  if (off) {
    api(`/api/admin/mcp/${off.dataset.mcpOff}`, { method: "PATCH", body: JSON.stringify({ enabled: false }) })
      .then(() => loadMcpServers()).catch((e) => uiToast(e.message, "bad"));
    return;
  }
  const del = ev.target.closest("[data-mcp-del]");
  if (del) {
    const id = Number(del.dataset.mcpDel);
    confirmDanger({ operation: "admin.mcp.delete", target_id: String(id) }).then((res) => {
      if (!res.confirmed) return;
      if (MCP_SELECTED === id) blankMcpForm();
      return loadMcpServers();
    }).catch((e) => uiToast(e.message, "bad"));
    return;
  }
  const tryBtn = ev.target.closest("[data-mcp-try]");
  if (tryBtn) callMcpTool(tryBtn.dataset.mcpTry).catch((e) => uiToast(e.message, "bad"));
});

const mcpRefreshBtn = $("refreshMcp");
if (mcpRefreshBtn) mcpRefreshBtn.addEventListener("click", () => loadMcpServers().catch((e) => uiToast(e.message, "bad")));
const mcpSaveBtn = $("saveMcp");
if (mcpSaveBtn) mcpSaveBtn.addEventListener("click", () => saveMcp().catch((e) => uiToast(e.message, "bad")));
const mcpProbeBtn = $("probeMcp");
if (mcpProbeBtn) mcpProbeBtn.addEventListener("click", () => probeMcp().catch((e) => uiToast(e.message, "bad")));
const mcpDeleteBtn = $("deleteMcp");
if (mcpDeleteBtn) mcpDeleteBtn.addEventListener("click", () => deleteMcpServer().catch((e) => uiToast(e.message, "bad")));
const mcpNewBtn = $("newMcp");
if (mcpNewBtn) mcpNewBtn.addEventListener("click", () => blankMcpForm());


/* ---------------- 服务池（0.11.3.0）：多条 API 并存 + 自动调度 ---------------- */
let IMG_CONFIG = {};
let IMG_CLEAR_KEY = false;
let IMG_EDIT = "";
let VID_CONFIG = {};
let VID_CLEAR_KEY = false;
let VID_EDIT = "";
let ROUTE_TIMER = null;

function poolCfg(kind) { return kind === "img" ? IMG_CONFIG : VID_CONFIG; }
function poolRows(kind) {
  const rows = poolCfg(kind).services;
  return Array.isArray(rows) ? rows : [];
}
function poolEdit(kind) { return kind === "img" ? IMG_EDIT : VID_EDIT; }
function poolSetEdit(kind, id) { if (kind === "img") IMG_EDIT = id; else VID_EDIT = id; }
function poolEl(kind, name) { return $(kind === "img" ? "img" + name : "vid" + name); }
function poolVal(kind, name) {
  const el = poolEl(kind, name);
  return el ? String(el.value || "").trim() : "";
}
function poolRaw(kind, name) {
  const el = poolEl(kind, name);
  return el ? String(el.value || "") : "";
}
function poolFind(kind, id) {
  return poolRows(kind).find((s) => s.id === (id || poolEdit(kind))) || {};
}
function poolTail(row) {
  return row && row.api_key_set && row.api_key_tail ? `（尾号 ${row.api_key_tail}）` : "";
}
function poolPlain(row) {
  const out = { ...row };
  ["api_key", "api_key_set", "api_key_tail", "api_key_clear"].forEach((k) => { delete out[k]; });
  return out;
}
function poolPreset(kind, id) {
  return (poolCfg(kind).presets || []).find((p) => p.id === id) || {};
}
function poolNewId() { return "svc-" + Math.random().toString(36).slice(2, 7); }

function renderPool(kind) {
  const box = poolEl(kind, "Pool");
  if (!box) return;
  const cfg = poolCfg(kind);
  const rows = poolRows(kind);
  const edit = poolEdit(kind);
  const labels = cfg.labels || {};
  box.innerHTML = rows.length
    ? rows.map((s, i) => `<div class="svc-row${s.id === edit ? " active" : ""}">
        <span class="svc-name" data-svc-edit="${kind}:${esc(s.id)}" title="点一下编辑这条">${esc(s.name || s.provider)}</span>
        <span class="svc-kind">${esc(labels[s.provider] || s.provider)}</span>
        <span class="svc-tier ${esc(s.tier || "paid")}">${s.tier === "free" ? "免费/本地" : "按量付费"}</span>
        <span class="svc-kind">${s.api_key_set ? "Key" + esc(poolTail(s)) : (s.provider === "comfyui" || s.provider === "sdwebui" ? "不用 Key" : "没填 Key")}</span>
        <label class="checkline"><input type="checkbox" data-svc-on="${kind}:${esc(s.id)}"${s.enabled !== false ? " checked" : ""}> 启用</label>
        <span class="svc-ops">
          <button class="btn small" data-svc-up="${kind}:${esc(s.id)}"${i === 0 ? " disabled" : ""}>↑</button>
          <button class="btn small" data-svc-down="${kind}:${esc(s.id)}"${i === rows.length - 1 ? " disabled" : ""}>↓</button>
          <button class="btn small" data-svc-del="${kind}:${esc(s.id)}">删除</button>
        </span>
      </div>`).join("")
    : '<div class="hint">还没有服务：点下面「+ 加一条服务」挑一种接进来</div>';
  const sel = poolEl(kind, "Fixed");
  if (sel) {
    sel.innerHTML = rows.map((s) => `<option value="${esc(s.id)}">${esc(s.name || s.provider)}</option>`).join("");
    sel.value = cfg.fixed_id && rows.some((s) => s.id === cfg.fixed_id) ? cfg.fixed_id : (rows[0] ? rows[0].id : "");
    sel.disabled = (cfg.mode || "auto") !== "fixed";
  }
  document.querySelectorAll(`input[name="${kind}Mode"]`).forEach((el) => {
    el.checked = el.value === (cfg.mode || "auto");
  });
  const nameEl = poolEl(kind, "EditName");
  const cur = poolFind(kind, edit);
  if (nameEl) nameEl.textContent = cur.id ? `正在编辑：${cur.name || cur.provider}` : "";
}

function renderPoolPresets(kind) {
  const box = poolEl(kind, "Presets");
  if (!box) return;
  box.innerHTML = (poolCfg(kind).presets || []).map((p) => `<button type="button" class="vid-preset"
      data-svc-add="${kind}:${esc(p.id)}">
      <b>${esc(p.label)}</b><span>${esc(p.tagline || "")}</span><i>${esc(p.cost || "")}</i>
    </button>`).join("");
}

async function refreshPoolRoute(kind) {
  const hint = poolEl(kind, "RouteHint");
  if (!hint) return;
  const prompt = poolVal(kind, "Prompt");
  if (!prompt) { hint.textContent = ""; return; }
  const body = { kind: kind === "img" ? "image" : "video", prompt,
    size: poolVal(kind, "Size"),
    seconds: Number(poolVal("vid", "Seconds") || 0) };
  try {
    const r = await api("/api/media/route/preview", { method: "POST", body: JSON.stringify(body) });
    const first = (r.order || [])[0];
    hint.textContent = first
      ? `这次会先用「${first.name}」（${r.level === "complex" ? "复杂" : "简单"}：${r.reason}）`
      : r.reason;
  } catch (e) { hint.textContent = ""; }
}

function queuePoolRoute(kind) {
  clearTimeout(ROUTE_TIMER);
  ROUTE_TIMER = setTimeout(() => { refreshPoolRoute(kind).catch(() => {}); }, 400);
}

async function savePool(kind, item) {
  const rows = poolRows(kind).map((s) => (s.id === item.id ? item : poolPlain(s)));
  if (!rows.length) throw new Error("至少留一条服务");
  const cfg = poolCfg(kind);
  const body = { services: rows, mode: cfg.mode || "auto", fixed_id: cfg.fixed_id || "" };
  if (kind === "img") {
    const r = await api("/api/admin/image/config", { method: "POST", body: JSON.stringify(body) });
    IMG_CLEAR_KEY = false;
    fillImageForm(r.config || {});
    return "生图服务池已保存";
  }
  const r = await api("/api/media/config", { method: "POST", body: JSON.stringify({ video: body }) });
  VID_CLEAR_KEY = false;
  fillVideoForm(r.video || {});
  return "视频服务池已保存";
}

function addPoolService(kind, prov) {
  const preset = poolPreset(kind, prov);
  const id = poolNewId();
  const common = { id, provider: prov, name: preset.label || prov, tier: preset.tier || "paid",
    enabled: true, base_url: preset.base_url || "", model: "" };
  const row = kind === "img"
    ? { ...common, size: "1024x1024", steps: 20, timeout: 90, ckpt: "", negative: "", tool: "", workflow: "" }
    : { ...common, size: "1280x720", seconds: 5, fps: 24, timeout: 300, negative: "",
        tool: "", workflow: "", submit_path: "", poll_path: "", body_template: "" };
  poolCfg(kind).services = [...poolRows(kind), row];
  poolSetEdit(kind, id);
  if (kind === "img") IMG_CLEAR_KEY = false; else VID_CLEAR_KEY = false;
  const box = poolEl(kind, "Presets");
  if (box) box.hidden = true;
  if (kind === "img") fillImageEditor(row); else fillVideoEditor(row);
  renderPool(kind);
  uiToast("加了一条新服务：填好参数后点保存");
}

async function poolRowOp(kind, op, id) {
  const cfg = poolCfg(kind);
  const rows = poolRows(kind).slice();
  if (op === "edit") {
    poolSetEdit(kind, id);
    if (kind === "img") fillImageEditor(poolFind(kind, id)); else fillVideoEditor(poolFind(kind, id));
    renderPool(kind);
    return;
  }
  if (op === "del") {
    if (rows.length <= 1) { uiToast("至少要留一条服务", "bad"); return; }
    const res = await confirmDanger({
      operation: "admin.tool_service.delete",
      target_id: `${kind}:${id}`,
      payload: { kind, service_id: id },
    });
    if (!res.confirmed) return;
    uiToast("工具服务已删除", "good");
    if (kind === "img") await loadImageConfig(); else await loadVideoConfig();
    return;
  }
  if (op === "up" || op === "down") {
    const i = rows.findIndex((s) => s.id === id);
    const j = i + (op === "up" ? -1 : 1);
    if (i < 0 || j < 0 || j >= rows.length) return;
    const next = rows.slice();
    const [x] = next.splice(i, 1);
    next.splice(j, 0, x);
    cfg.services = next;
  }
  const item = kind === "img" ? imgItemFromForm() : videoItemFromForm();
  uiToast(await savePool(kind, item));
}

async function poolToggle(kind, id, on) {
  const cfg = poolCfg(kind);
  cfg.services = poolRows(kind).map((s) => (s.id === id ? { ...s, enabled: on } : s));
  const item = kind === "img" ? imgItemFromForm() : videoItemFromForm();
  uiToast(await savePool(kind, item));
}

async function poolSetMode(kind) {
  const cfg = poolCfg(kind);
  const hit = document.querySelector(`input[name="${kind}Mode"]:checked`);
  cfg.mode = hit ? hit.value : "auto";
  const sel = poolEl(kind, "Fixed");
  if (cfg.mode === "fixed" && sel && sel.value) cfg.fixed_id = sel.value;
  if (cfg.mode !== "fixed") cfg.fixed_id = "";
  const item = kind === "img" ? imgItemFromForm() : videoItemFromForm();
  uiToast(await savePool(kind, item));
}

/* ---------------- 生图接口 ---------------- */
function imgPreset(id) { return poolPreset("img", id || poolFind("img").provider); }

function syncImageFields() {
  const row = poolFind("img");
  const prov = row.provider || "openai";
  const preset = imgPreset(prov);
  const need = new Set(preset.need || []);
  const opt = new Set(preset.optional || []);
  const showKey = need.has("api_key") || opt.has("api_key");
  const showBase = need.has("base_url") || prov === "openai";
  const showModel = prov === "openai";
  if ($("imgKeyField")) $("imgKeyField").hidden = !showKey;
  if ($("imgBaseField")) $("imgBaseField").hidden = !showBase;
  if ($("imgModelField")) $("imgModelField").hidden = !showModel;
  if ($("imgBaseLabel")) {
    $("imgBaseLabel").textContent = prov === "comfyui" ? "ComfyUI 地址"
      : prov === "sdwebui" ? "WebUI 地址" : "接口地址";
  }
  document.querySelectorAll(".img-only[data-prov]").forEach((el) => {
    el.hidden = el.dataset.prov !== prov;
  });
  const steps = preset.steps || [];
  if ($("imgGuide")) {
    $("imgGuide").innerHTML = steps.length
      ? `<b>${esc(preset.label || "")}</b> · ${esc(preset.cost || "")}
         <ol>${steps.map((s) => `<li>${esc(s)}</li>`).join("")}</ol>` : "";
  }
  if ($("imgKeyLink")) {
    $("imgKeyLink").hidden = !preset.key_url;
    if (preset.key_url) $("imgKeyLink").href = preset.key_url;
  }
  if ($("imgKeyState")) {
    $("imgKeyState").textContent = row.api_key_set
      ? `已保存 Key${poolTail(row)}，这里留空＝不改动`
      : showKey ? "还没填 Key（服务不需要就留空）" : "这个服务不需要 Key";
  }
  if ($("imgClearKey")) $("imgClearKey").hidden = !row.api_key_set;
}

function fillImageEditor(row) {
  row = row || {};
  if ($("imgBase")) $("imgBase").value = row.base_url || "";
  if ($("imgModel")) $("imgModel").value = row.model || "";
  if ($("imgKey")) $("imgKey").value = "";
  if ($("imgSize")) $("imgSize").value = row.size || "";
  if ($("imgSteps")) $("imgSteps").value = String(Number(row.steps) || 20);
  if ($("imgTimeout")) $("imgTimeout").value = String(Number(row.timeout) || 90);
  if ($("imgCkpt")) $("imgCkpt").value = row.ckpt || "";
  if ($("imgNegative")) $("imgNegative").value = row.negative || "";
  if ($("imgTool")) $("imgTool").value = row.tool || "";
  if ($("imgWorkflow")) $("imgWorkflow").value = row.workflow || "";
  adoptSavedSize(row.size);
  IMG_CLEAR_KEY = false;
  syncImageFields();
}

function fillImageForm(cfg) {
  IMG_CONFIG = cfg || {};
  if (!$("imgPool") && !$("imgPresets") && !$("imgProvider")) return;
  const rows = poolRows("img");
  if (!IMG_EDIT || !rows.some((s) => s.id === IMG_EDIT)) IMG_EDIT = rows[0] ? rows[0].id : "";
  renderPoolPresets("img");
  const box = $("imgPresets");
  if (box) box.hidden = true;
  renderPool("img");
  fillImageEditor(poolFind("img"));
  if ($("imageHint")) {
    const fixed = poolFind("img", IMG_CONFIG.fixed_id);
    const mode = IMG_CONFIG.mode === "fixed"
      ? `固定用「${fixed.name || fixed.provider || "第一条"}」` : "自动调度：简单走免费、复杂走云端";
    $("imageHint").textContent = rows.length
      ? `${rows.length} 条服务 · ${mode}` : "还没配置服务";
  }
}

async function loadImageConfig() {
  if (!$("imgPool") && !$("imgPresets") && !$("imgProvider")) return;
  const d = await api("/api/admin/image/config");
  fillImageForm(d.config || {});
  syncImgSizeHint();
}

function imgItemFromForm() {
  const base = poolFind("img");
  const item = { ...poolPlain(base),
    id: IMG_EDIT || base.id || poolNewId(),
    provider: base.provider || "openai",
    name: base.name || "",
    tier: base.tier || "",
    enabled: base.enabled !== false,
    base_url: poolVal("img", "Base"),
    model: poolVal("img", "Model"),
    size: poolVal("img", "Size") || "1024x1024",
    steps: Number(poolVal("img", "Steps")) || 20,
    timeout: Number(poolVal("img", "Timeout")) || 90,
    ckpt: poolVal("img", "Ckpt"),
    negative: poolRaw("img", "Negative"),
    tool: poolVal("img", "Tool"),
    workflow: poolRaw("img", "Workflow") };
  const key = poolVal("img", "Key");
  if (key) item.api_key = key;
  if (IMG_CLEAR_KEY) item.api_key_clear = true;
  return item;
}

async function saveImageConfig() {
  const item = imgItemFromForm();
  uiToast(await savePool("img", item));
}

async function runImageProbe() {
  const box = $("imagePreview");
  const row = poolFind("img");
  box.innerHTML = '<div class="hint">正在测试连接…（不会消耗生成额度）</div>';
  const r = await api("/api/admin/image/probe", {
    method: "POST",
    body: JSON.stringify({
      provider: row.provider || "openai",
      base_url: poolVal("img", "Base"),
      api_key: poolVal("img", "Key"),
      tool: poolVal("img", "Tool"),
      service_id: row.id || "",
    }),
  });
  const icon = r.ok ? "✅" : "⚠️";
  box.innerHTML = `<div class="hint">${icon} ${esc(r.message || "")}${r.hint ? `<br><small>${esc(r.hint)}</small>` : ""}</div>`;
}

async function runImage() {
  if (RUN_BUSY.image) return;
  const prompt = poolVal("img", "Prompt");
  if (!prompt) throw new Error("先写画面描述");
  const compat = $("imgCompat");
  if (compat && compat.dataset.block === "1") {
    throw new Error("这台机器按当前清晰度跑不动，先往下调一档，或者关掉本机引擎改用云端");
  }
  const runBtn = $("generateImage");
  RUN_BUSY.image = true;
  if (runBtn) { runBtn.disabled = true; runBtn.dataset.label = runBtn.textContent; runBtn.textContent = "提交中…"; }
  try {
  const box = $("imagePreview");
  box.innerHTML = '<span class="hint">提交任务…</span>';
  const image = imgItemFromForm();
  delete image.api_key_clear;
  const body = { ...image, prompt, negative: poolRaw("img", "Negative") };
  ["id", "name", "tier", "enabled", "services", "mode", "fixed_id"].forEach((k) => { delete body[k]; });
  body.size = imgSizeFromForm();
  body.count = Number(($("imgCount") || {}).value || 1);
  if (IMG_REF) body.reference = IMG_REF;
  const job = await api("/api/media/image/test", { method: "POST", body: JSON.stringify(body) });
  await watchJob(job.id, box, "image");
  } finally {
    RUN_BUSY.image = false;
    if (runBtn) { runBtn.disabled = false; runBtn.textContent = runBtn.dataset.label || "生成图片"; }
  }
}

/* ---------- 新手表单：比例 × 清晰度 → 尺寸，张数，参考图 ---------- */

// 比例与清晰度相乘得到像素；长边按档位封顶，短边按比例缩，避免出现 1365x768 这种怪尺寸
const IMG_RATIOS = {
  "1:1": [1, 1], "3:4": [3, 4], "4:3": [4, 3], "16:9": [16, 9], "9:16": [9, 16], "2:3": [2, 3],
};
const IMG_QUALITY = { fast: 512, standard: 768, hd: 1024, ultra: 1536 };
let IMG_REF = "";
// 高级里的「尺寸」只有在用户自己改过之后才算数；否则一直跟着比例+清晰度算
let IMG_SIZE_DIRTY = false;

function imgSizeFromForm() {
  const manual = String(($("imgSize") || {}).value || "").trim();
  if (IMG_SIZE_DIRTY && /^\d{2,4}\s*[x×*]\s*\d{2,4}$/i.test(manual)) {
    const [w, h] = manual.split(/[x×*]/i).map((x) => Number(String(x).trim()));
    if (w >= 64 && h >= 64) return `${w}x${h}`;
  }
  const ratio = IMG_RATIOS[($("imgRatio") || {}).value || "1:1"] || [1, 1];
  const base = IMG_QUALITY[($("imgQuality") || {}).value || "standard"] || 768;
  const [rw, rh] = ratio;
  let w, h;
  if (rw >= rh) { w = base; h = Math.round((base * rh) / rw); }
  else { h = base; w = Math.round((base * rw) / rh); }
  w = Math.max(64, Math.round(w / 8) * 8);
  h = Math.max(64, Math.round(h / 8) * 8);
  return `${w}x${h}`;
}

function syncImgSizeHint() {
  // 没被手改过就把算出来的尺寸写回高级里，保存配置时存的就是这个
  if (!IMG_SIZE_DIRTY && $("imgSize")) $("imgSize").value = imgSizeFromForm();
  checkImageCompat().catch(() => {});
}

function adoptSavedSize(size) {
  // 读回配置时尽量把「比例 + 清晰度」还原成保存时的样子；对不上就尊重手填尺寸
  const text = String(size || "").trim();
  const m = /^(\d{2,4})x(\d{2,4})$/i.exec(text);
  if (!m) { IMG_SIZE_DIRTY = false; return; }
  const w = Number(m[1]);
  const h = Number(m[2]);
  const ratio = Object.keys(IMG_RATIOS).find((k) => {
    const [rw, rh] = IMG_RATIOS[k];
    return Math.abs(w / h - rw / rh) < 0.03;
  });
  const base = Math.max(w, h);
  const quality = Object.keys(IMG_QUALITY).find((k) => Math.abs(IMG_QUALITY[k] - base) <= 16);
  if (ratio && quality) {
    if ($("imgRatio")) $("imgRatio").value = ratio;
    if ($("imgQuality")) $("imgQuality").value = quality;
    IMG_SIZE_DIRTY = false;
  } else {
    IMG_SIZE_DIRTY = true;   // 保存的是自定义尺寸，不能被比例/清晰度悄悄改掉
  }
}

async function checkImageCompat() {
  const box = $("imgCompat");
  if (!box) return;
  const size = imgSizeFromForm();
  const [w, h] = size.split("x").map(Number);
  const steps = Number(($("imgSteps") || {}).value || 20) || 20;
  const row = poolFind("img");
  const prov = (row && row.provider) || "openai";
  // 云端服务不占本机显存，只有本机引擎才需要预检
  if (!["comfyui", "sdwebui"].includes(prov)) {
    box.dataset.block = "0";
    box.innerHTML = `<span class="hint">将生成 ${size}（云端服务，不占本机显卡）</span>`;
    return;
  }
  try {
    const r = await api("/api/media/precheck", {
      method: "POST",
      body: JSON.stringify({ kind: "image", width: w, height: h, steps }),
    });
    const head = r.level === "block" ? "✖ 这台机器跑不动" : (r.level === "warn" ? "⚠ 能试，但可能不稳" : "✔ 这台机器够用");
    box.dataset.block = r.ok ? "0" : "1";
    box.innerHTML = `<b>${head}</b> ${size} · 需要约 ${r.required.vram_mb}MB 显存`
      + (r.reasons && r.reasons.length ? `<br>${r.reasons.map(esc).join("；")}` : "")
      + ((r.suggestions || []).length ? `<br>建议：${r.suggestions.map(esc).join("；")}` : "");
  } catch (e) {
    box.dataset.block = "0";
    box.textContent = "预检没做成：" + (e.message || e);
  }
}

function readRefFile(file) {
  // 只收图片，限 8MB —— 再大就 base64 塞不进去了
  if (!file) return;
  if (!/^image\//.test(file.type || "")) {
    uiToast("参考图要选图片文件（png / jpg / webp）", "bad");
    return;
  }
  if (file.size > 8 * 1024 * 1024) {
    uiToast(`参考图 ${(file.size / 1024 / 1024).toFixed(1)}MB，先压到 8MB 以内`, "bad");
    return;
  }
  const rd = new FileReader();
  rd.onload = () => {
    IMG_REF = String(rd.result || "");
    const pv = $("imgRefPreview");
    if (pv) {
      pv.hidden = false;
      pv.innerHTML = `<img src="${IMG_REF}" alt="参考图"><span class="hint">${esc(file.name || "参考图")} · 已用作图生图</span>`;
    }
    if ($("imgRefClear")) $("imgRefClear").hidden = false;
    uiToast("参考图已选好，生成时会走图生图");
  };
  rd.onerror = () => uiToast("这张图读不出来，换一张试试", "bad");
  rd.readAsDataURL(file);
}

function clearRef() {
  IMG_REF = "";
  if ($("imgRefFile")) $("imgRefFile").value = "";
  if ($("imgRefPreview")) { $("imgRefPreview").hidden = true; $("imgRefPreview").innerHTML = ""; }
  if ($("imgRefClear")) $("imgRefClear").hidden = true;
}



/* ---------------- 视频生成 ---------------- */
function vidPreset(id) { return poolPreset("vid", id || poolFind("vid").provider); }

function syncVideoFields() {
  const row = poolFind("vid");
  const prov = row.provider || "ark";
  const preset = vidPreset(prov);
  const need = new Set(preset.need || []);
  const opt = new Set(preset.optional || []);
  const showKey = need.has("api_key") || opt.has("api_key");
  const showBase = need.has("base_url") || prov === "openai" || prov === "generic";
  const showModel = need.has("model") || opt.has("model") || prov === "comfyui";
  if ($("vidKeyField")) $("vidKeyField").hidden = !showKey;
  if ($("vidBaseField")) $("vidBaseField").hidden = !showBase;
  if ($("vidModelField")) $("vidModelField").hidden = !showModel;
  if ($("vidBaseLabel")) {
    $("vidBaseLabel").textContent = prov === "comfyui" ? "ComfyUI 地址"
      : prov === "openai" ? "接口地址（OpenAI 兼容）" : "接口地址";
  }
  document.querySelectorAll(".vid-only[data-prov]").forEach((el) => {
    el.hidden = el.dataset.prov !== prov;
  });
  const steps = preset.steps || [];
  if ($("vidGuide")) {
    $("vidGuide").innerHTML = steps.length
      ? `<b>${esc(preset.label || "")}</b> · ${esc(preset.cost || "")}
         <ol>${steps.map((s) => `<li>${esc(s)}</li>`).join("")}</ol>` : "";
  }
  if ($("vidKeyLink")) {
    $("vidKeyLink").hidden = !preset.key_url;
    if (preset.key_url) $("vidKeyLink").href = preset.key_url;
  }
  if ($("vidKeyState")) {
    $("vidKeyState").textContent = row.api_key_set
      ? `已保存 Key${poolTail(row)}，这里留空＝不改动`
      : showKey ? "还没填 Key" : "这个服务不需要 Key";
  }
  if ($("vidClearKey")) $("vidClearKey").hidden = !row.api_key_set;
}

function fillVideoEditor(row) {
  row = row || {};
  if ($("vidBase")) $("vidBase").value = row.base_url || "";
  if ($("vidModel")) $("vidModel").value = row.model || "";
  if ($("vidKey")) $("vidKey").value = "";
  if ($("vidSize")) $("vidSize").value = row.size || "1280x720";
  if ($("vidSeconds")) $("vidSeconds").value = String(Number(row.seconds) || 5);
  if ($("vidFps")) $("vidFps").value = String(Number(row.fps) || 24);
  if ($("vidTimeout")) $("vidTimeout").value = String(Number(row.timeout) || 300);
  if ($("vidTool")) $("vidTool").value = row.tool || "";
  if ($("vidWorkflow")) $("vidWorkflow").value = row.workflow || "";
  if ($("vidNegative")) $("vidNegative").value = row.negative || "";
  if ($("vidSubmitPath")) $("vidSubmitPath").value = row.submit_path || "";
  if ($("vidPollPath")) $("vidPollPath").value = row.poll_path || "";
  if ($("vidBodyTemplate")) $("vidBodyTemplate").value = row.body_template || "";
  VID_CLEAR_KEY = false;
  syncVideoFields();
}

function fillVideoForm(cfg) {
  VID_CONFIG = cfg || {};
  if (!$("vidPool") && !$("vidPresets")) return;
  const rows = poolRows("vid");
  if (!VID_EDIT || !rows.some((s) => s.id === VID_EDIT)) VID_EDIT = rows[0] ? rows[0].id : "";
  renderPoolPresets("vid");
  const box = $("vidPresets");
  if (box) box.hidden = true;
  renderPool("vid");
  fillVideoEditor(poolFind("vid"));
  if ($("videoHint")) {
    const fixed = poolFind("vid", VID_CONFIG.fixed_id);
    const mode = VID_CONFIG.mode === "fixed"
      ? `固定用「${fixed.name || fixed.provider || "第一条"}」` : "自动调度：简单走免费、复杂走云端";
    $("videoHint").textContent = rows.length
      ? `${rows.length} 条服务 · ${mode}` : "还没配置服务";
  }
  queuePoolRoute("vid");
}

async function loadVideoConfig() {
  if (!$("vidPool") && !$("vidPresets")) return;
  const d = await api("/api/media/config");
  fillVideoForm(d.video || {});
  checkVideoCompat().catch(() => {});
}

function videoItemFromForm() {  const base = poolFind("vid");
  const item = { ...poolPlain(base),
    id: VID_EDIT || base.id || poolNewId(),
    provider: base.provider || "ark",
    name: base.name || "",
    tier: base.tier || "",
    enabled: base.enabled !== false,
    base_url: poolVal("vid", "Base"),
    model: poolVal("vid", "Model"),
    size: poolVal("vid", "Size") || "1280x720",
    seconds: Number(poolVal("vid", "Seconds")) || 5,
    fps: Number(poolVal("vid", "Fps")) || 24,
    timeout: Number(poolVal("vid", "Timeout")) || 300,
    tool: poolVal("vid", "Tool"),
    workflow: poolRaw("vid", "Workflow"),
    negative: $("vidNegative") ? poolRaw("vid", "Negative") : (base.negative || ""),
    submit_path: poolVal("vid", "SubmitPath"),
    poll_path: poolVal("vid", "PollPath"),
    body_template: poolRaw("vid", "BodyTemplate") };
  const key = poolVal("vid", "Key");
  if (key) item.api_key = key;
  if (VID_CLEAR_KEY) item.api_key_clear = true;
  return item;
}

async function saveVideoConfig() {
  const item = videoItemFromForm();
  uiToast(await savePool("vid", item));
}

async function runVideoProbe() {
  const box = $("videoPreview");
  const row = poolFind("vid");
  box.innerHTML = '<div class="hint">正在测试连接…（不会消耗生成额度）</div>';
  const r = await api("/api/media/video/probe", {
    method: "POST",
    body: JSON.stringify({
      provider: row.provider || "ark",
      base_url: poolVal("vid", "Base"),
      api_key: poolVal("vid", "Key"),
      model: poolVal("vid", "Model"),
      tool: poolVal("vid", "Tool"),
      service_id: row.id || "",
    }),
  });
  const icon = r.ok ? "✅" : "⚠️";
  box.innerHTML = `<div class="hint">${icon} ${esc(r.message || "")}${r.hint ? `<br><small>${esc(r.hint)}</small>` : ""}</div>`;
}

function watchJob(jobId, box, kind) {
  const started = Date.now();
  let job = null;
  const cancelBtn = () => (job && ["pending", "running"].includes(job.status)
    ? '<button class="btn small" data-job-cancel="' + esc(jobId) + '">取消任务</button>' : "");
  const tick = async () => {
    try {
      job = await api(`/api/media/jobs/${jobId}`);
    } catch (e) {
      box.innerHTML = `<div class="hint">❌ ${esc(e.message || "任务查询失败")}</div>`;
      return;
    }
    if (job.status === "succeeded") {
      const media = job.media || [];
      const body = kind === "image"
        ? media.map((m) => `<img class="tool-test-img" src="${esc(m.url)}" alt="生成结果">`).join("")
        : media.map((m) => `<video src="${esc(m.url)}" controls preload="metadata" playsinline
            style="width:100%;max-width:480px;border-radius:10px;background:#000;margin-top:8px"></video>`).join("");
      box.innerHTML = `<div class="hint">✅ 生成完成（${Number(job.elapsed_ms) || 0} 毫秒）</div>${body}`;
      return;
    }
    if (job.status === "failed" || job.status === "cancelled") {
      box.innerHTML = `<div class="hint">${job.status === "cancelled" ? "已取消" : "❌ " + esc(job.error || "生成失败")}</div>`;
      return;
    }
    const pct = Math.max(0, Math.min(100, Number(job.progress) || 0));
    box.innerHTML = `<div class="hint">生成中 ${pct}% · ${esc(job.stage || "排队中")}</div>
      <div style="height:4px;border-radius:4px;background:var(--line);overflow:hidden;margin-top:6px">
        <i style="display:block;height:100%;width:${pct}%;background:var(--brand);transition:width .3s"></i></div>
      <div style="margin-top:8px">${cancelBtn()}</div>`;
    if (Date.now() - started < 25 * 60 * 1000) setTimeout(tick, 1500);
  };
  tick();
}

function watchVideoJob(jobId, box) { watchJob(jobId, box, "video"); }

async function runVideoTest() {
  if (RUN_BUSY.video) return;
  const prompt = poolVal("vid", "Prompt");
  if (!prompt) throw new Error("先写画面描述");
  const box = $("videoPreview");
  const compat = $("vidCompat");
  if (compat && compat.dataset.ok === "0") {
    throw new Error("这台机器跑不动当前设置，先按上面的建议调小分辨率/时长，或换云端服务");
  }
  const runBtn = $("testVideo");
  RUN_BUSY.video = true;
  if (runBtn) { runBtn.disabled = true; runBtn.dataset.label = runBtn.textContent; runBtn.textContent = "提交中…"; }
  try {
  box.innerHTML = '<div class="hint">提交任务…</div>';
  const v = videoItemFromForm();
  delete v.api_key_clear;
  const body = {
    prompt,
    provider: v.provider,
    base_url: v.base_url,
    model: v.model,
    api_key: v.api_key || "",
    size: v.size,
    seconds: v.seconds,
    fps: v.fps,
    timeout: v.timeout,
    tool: v.tool,
    workflow: v.workflow,
    negative: v.negative || "",
    submit_path: v.submit_path,
    poll_path: v.poll_path,
    body_template: v.body_template,
    service_id: v.id,
  };
  const job = await api("/api/media/video/test", { method: "POST", body: JSON.stringify(body) });
  await watchVideoJob(job.id, box);
  } finally {
    RUN_BUSY.video = false;
    if (runBtn) { runBtn.disabled = false; runBtn.textContent = runBtn.dataset.label || "生成视频"; }
  }
}

/* ---------------- 媒体工具（FFmpeg） ---------------- */
let FF_POLL = null;

function renderFfmpeg(d) {
  if (!$("ffState")) return;
  const st = d.state || {};
  if (d.available) {
    $("ffState").innerHTML = `<span class="ff-ok">✔ 已就绪</span>
      <code>${esc(d.version || d.path || "")}</code>
      <small>${esc(d.path || "")}</small>`;
    if ($("ffHint")) $("ffHint").textContent = "多段视频会自动合并成一条，非 mp4 会自动转成 mp4，并自动抽封面。";
    if ($("ffInstall")) $("ffInstall").hidden = true;
    return;
  }
  if ($("ffInstall")) $("ffInstall").hidden = false;
  if (st.running) {
    $("ffState").innerHTML = `<span class="ff-busy">正在安装 ${Number(st.progress) || 0}%</span>
      <div class="ff-bar"><i style="width:${Math.max(2, Number(st.progress) || 0)}%"></i></div>
      <small>${esc(st.stage || "准备中")}${st.source ? ` · ${esc(st.source)}` : ""}</small>`;
  } else if (st.error) {
    $("ffState").innerHTML = `<span class="ff-bad">⚠ 没装上</span><small>${esc(st.error)}</small>`;
  } else {
    $("ffState").innerHTML = '<span class="ff-warn">○ 没检测到 FFmpeg</span><small>装上之后才有转码 / 拼接 / 抽封面</small>';
  }
  if ($("ffHint")) {
    $("ffHint").textContent = d.hint || `安装目录：${d.install_dir || ""}`;
  }
}

async function loadFfmpeg() {
  if (!$("ffState")) return;
  try {
    renderFfmpeg(await api("/api/media/ffmpeg"));
  } catch (e) {
    $("ffState").innerHTML = `<span class="ff-bad">读取失败</span><small>${esc(e.message || "")}</small>`;
  }
}

function pollFfmpeg() {
  if (FF_POLL) clearInterval(FF_POLL);
  FF_POLL = setInterval(async () => {
    try {
      const d = await api("/api/media/ffmpeg");
      renderFfmpeg(d);
      if (!(d.state || {}).running) {
        clearInterval(FF_POLL);
        FF_POLL = null;
        if (d.available) uiToast("FFmpeg 装好了");
      }
    } catch (e) {
      clearInterval(FF_POLL);
      FF_POLL = null;
    }
  }, 1500);
}

async function installFfmpeg() {
  await api("/api/media/ffmpeg/install", { method: "POST", body: "{}" });
  uiToast("开始下载 FFmpeg（约 100 MB，进度看这里）");
  pollFfmpeg();
}

async function saveFfmpegPath() {
  const path = $("ffPath").value.trim();
  if (!path) throw new Error("先填 ffmpeg.exe 的路径");
  const d = await api("/api/media/ffmpeg/path", { method: "POST", body: JSON.stringify({ path }) });
  renderFfmpeg(d);
  uiToast(d.available ? "路径已生效" : "这个路径里没找到 ffmpeg.exe");
}

/* ---------------- 素材库 ---------------- */
function mediaLibItem(it) {
  const kind = String(it.kind || "file");
  const labels = { image: "图片", video: "视频", audio: "音频", file: "文件" };
  let thumb = "📄";
  if (kind === "image" && it.url) thumb = `<img src="${esc(it.url)}" alt="" loading="lazy">`;
  else if (kind === "video") thumb = "🎬";
  else if (kind === "audio") thumb = "🎧";
  const when = it.created_at
    ? new Date(Number(it.created_at) * 1000).toLocaleString("zh-CN", {
        month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false })
    : "";
  const dur = Number(it.duration) > 0 ? ` · ${Math.floor(Number(it.duration) / 60)}:${String(Math.round(Number(it.duration) % 60)).padStart(2, "0")}` : "";
  const size = Number(it.size) ? (Number(it.size) / 1048576).toFixed(2) + " MB" : "—";
  return `<div class="media-lib-item${it.starred ? " starred" : ""}" data-media="${esc(String(it.id))}">
    <div class="media-lib-thumb${kind === "image" ? " has-img" : ""}">${thumb}</div>
    <div class="media-lib-meta">
      <b title="${esc(it.name || "")}">${esc(it.name || labels[kind] || "素材")}</b>
      <span>${esc(labels[kind] || kind)} · ${esc(size)}${esc(dur)} · ${esc(when)}</span>
      ${it.prompt ? `<em title="${esc(it.prompt)}">${esc(it.prompt.slice(0, 60))}</em>` : ""}
      ${it.tags ? `<i>${esc(it.tags)}</i>` : ""}
    </div>
    <div class="media-lib-ops">
      <button class="btn small" data-media-star="${esc(String(it.id))}">${it.starred ? "★" : "☆"}</button>
      <a class="btn small" href="${esc(it.url)}" download="${esc(it.name || "media")}">下载</a>
      <button class="btn small" data-media-del="${esc(String(it.id))}">删除</button>
    </div>
  </div>`;
}

async function loadMediaLibrary() {
  if (!$("mediaLib")) return;
  const params = new URLSearchParams();
  const kind = $("mediaKind") ? $("mediaKind").value : "";
  const q = $("mediaQuery") ? $("mediaQuery").value.trim() : "";
  const starred = $("mediaStar") && $("mediaStar").checked;
  if (kind) params.set("kind", kind);
  if (q) params.set("q", q);
  if (starred) params.set("starred", "true");
  params.set("limit", "80");
  const d = await api(`/api/media/library?${params.toString()}`);
  const items = d.items || [];
  $("mediaLib").innerHTML = items.length
    ? items.map(mediaLibItem).join("")
    : '<div class="hint">没有匹配的素材；生成图片/视频后会自动归档到这里</div>';
  const counts = d.counts || {};
  $("mediaCount").textContent = `本次 ${items.length} 条 · 图片 ${counts.image || 0} · 视频 ${counts.video || 0} · 音频 ${counts.audio || 0} · 文件 ${counts.file || 0}`;
}

async function starMedia(id, on) {
  await api(`/api/media/library/${id}`, { method: "PATCH", body: JSON.stringify({ starred: on }) });
  await loadMediaLibrary();
}

async function deleteMedia(id) {
  const res = await confirmDanger({ operation: "media.asset.delete", target_id: String(id) });
  if (!res.confirmed) return;
  uiToast("素材已删除");
  await loadMediaLibrary();
}


document.addEventListener("click", (ev) => {
  if (ev.target.closest("#saveImage")) saveImageConfig().catch((e) => uiToast(e.message, "bad"));
  if (ev.target.closest("#imgRefClear")) clearRef();
  const chip = ev.target.closest("[data-img-example]");
  if (chip) {
    if ($("imgPrompt")) $("imgPrompt").value = chip.dataset.imgExample || "";
    syncImgSizeHint();
  }
  if (ev.target.closest("#mediaCenterToggle")) toggleMediaCenter().catch((e) => uiToast(e.message, "bad"));
  if (ev.target.closest("#mediaCenterRefresh")) loadMediaCenter().catch((e) => uiToast(e.message, "bad"));
  if (ev.target.closest("#mediaCuratedPrepare")) prepareCurated().catch((e) => uiToast(e.message, "bad"));
  if (ev.target.closest("#mediaCuratedApply")) applyCurated().catch((e) => uiToast(e.message, "bad"));
  if (ev.target.closest("#mediaComfyStart")) comfyStart().catch((e) => uiToast(e.message, "bad"));
  if (ev.target.closest("#mediaComfyStop")) comfyStop().catch((e) => uiToast(e.message, "bad"));
  if (ev.target.closest("#mediaComfyPythonSave")) comfySavePython().catch((e) => uiToast(e.message, "bad"));
  if (ev.target.closest("#generateImage")) runImage().catch((e) => uiToast(e.message, "bad"));
  if (ev.target.closest("#refreshImage")) loadImageConfig().catch((e) => uiToast(e.message, "bad"));
  if (ev.target.closest("#probeImage")) runImageProbe().catch((e) => uiToast(e.message, "bad"));
  if (ev.target.closest("#imgAdd")) {
    const box = $("imgPresets");
    if (box) box.hidden = !box.hidden;
  }
  if (ev.target.closest("#imgClearKey")) {
    IMG_CLEAR_KEY = true;
    if ($("imgKey")) $("imgKey").value = "";
    uiToast("点「保存配置」后才会真正清除");
  }
  if (ev.target.closest("#saveVideo")) saveVideoConfig().catch((e) => uiToast(e.message, "bad"));
  if (ev.target.closest("#testVideo")) runVideoTest().catch((e) => uiToast(e.message, "bad"));
  if (ev.target.closest("#refreshVideo")) loadVideoConfig().catch((e) => uiToast(e.message, "bad"));
  if (ev.target.closest("#probeVideo")) runVideoProbe().catch((e) => uiToast(e.message, "bad"));
  if (ev.target.closest("#vidAdd")) {
    const box = $("vidPresets");
    if (box) box.hidden = !box.hidden;
  }
  if (ev.target.closest("#vidClearKey")) {
    VID_CLEAR_KEY = true;
    if ($("vidKey")) $("vidKey").value = "";
    uiToast("点「保存配置」后才会真正清除");
  }
  const addBtn = ev.target.closest("[data-svc-add]");
  if (addBtn) {
    const [kind, prov] = String(addBtn.dataset.svcAdd || "").split(":");
    if (kind && prov) addPoolService(kind, prov);
  }
  const editBtn = ev.target.closest("[data-svc-edit]");
  if (editBtn) {
    const [kind, id] = String(editBtn.dataset.svcEdit || "").split(":");
    if (kind && id) poolRowOp(kind, "edit", id).catch((e) => uiToast(e.message, "bad"));
  }
  const upBtn = ev.target.closest("[data-svc-up]");
  if (upBtn) {
    const [kind, id] = String(upBtn.dataset.svcUp || "").split(":");
    if (kind && id) poolRowOp(kind, "up", id).catch((e) => uiToast(e.message, "bad"));
  }
  const downBtn = ev.target.closest("[data-svc-down]");
  if (downBtn) {
    const [kind, id] = String(downBtn.dataset.svcDown || "").split(":");
    if (kind && id) poolRowOp(kind, "down", id).catch((e) => uiToast(e.message, "bad"));
  }
  const delPool = ev.target.closest("[data-svc-del]");
  if (delPool) {
    const [kind, id] = String(delPool.dataset.svcDel || "").split(":");
    if (kind && id) poolRowOp(kind, "del", id).catch((e) => uiToast(e.message, "bad"));
  }
  const onPool = ev.target.closest("[data-svc-on]");
  if (onPool) {
    const [kind, id] = String(onPool.dataset.svcOn || "").split(":");
    if (kind && id) poolToggle(kind, id, onPool.checked).catch((e) => uiToast(e.message, "bad"));
  }
  if (ev.target.closest("#ffRedetect")) loadFfmpeg().catch((e) => uiToast(e.message, "bad"));
  if (ev.target.closest("#ffInstall")) installFfmpeg().catch((e) => uiToast(e.message, "bad"));
  if (ev.target.closest("#ffPathSave")) saveFfmpegPath().catch((e) => uiToast(e.message, "bad"));
  const star = ev.target.closest("[data-media-star]");
  if (star) {
    const on = !star.closest(".media-lib-item").classList.contains("starred");
    starMedia(star.dataset.mediaStar, on).catch((e) => uiToast(e.message, "bad"));
  }
  const del = ev.target.closest("[data-media-del]");
  if (del) deleteMedia(del.dataset.mediaDel).catch((e) => uiToast(e.message, "bad"));
  if (ev.target.closest("#loadMedia") || ev.target.closest("#refreshMedia")) {
    loadMediaLibrary().catch((e) => uiToast(e.message, "bad"));
  }
});

document.addEventListener("change", (ev) => {
  const hit = ev.target.closest('input[name="imgMode"], input[name="vidMode"]');
  if (hit) {
    poolSetMode(hit.name === "imgMode" ? "img" : "vid").catch((e) => uiToast(e.message, "bad"));
    return;
  }
  const sel = ev.target.closest("#imgFixed, #vidFixed");
  if (sel) {
    const kind = sel.id === "imgFixed" ? "img" : "vid";
    poolCfg(kind).fixed_id = sel.value;
    poolSetMode(kind).catch((e) => uiToast(e.message, "bad"));
  }
});

document.addEventListener("input", (ev) => {
  if (ev.target.closest("#imgPrompt")) queuePoolRoute("img");
  if (ev.target.closest("#vidPrompt") || ev.target.closest("#vidSeconds") || ev.target.closest("#vidSize")) {
    queuePoolRoute("vid");
  }
  if (ev.target.closest("#imgSize")) queuePoolRoute("img");
});


/* ---- 创作清单（模型 / 工作流）---- */
let MANIFEST_ROWS = [];
const MANIFEST_STATUS = { pending: "待审批", enabled: "已启用", disabled: "已停用" };

function manifestKindLabel(it) {
  const kind = (it.manifest || {}).kind || "";
  return (it.kind === "workflow" ? "工作流 · " : "模型 · ") + (kind || "—");
}

function manifestInspectText(it) {
  if (it.kind !== "workflow") return "—";
  const insp = it.inspection || {};
  const unknown = (insp.unknown_nodes || []).length;
  const warns = (insp.warnings || []).length;
  if (unknown) return `未知节点 ${unknown} 个`;
  if (warns) return `${warns} 条提醒`;
  return `通过 · ${Number(insp.node_count) || 0} 个节点`;
}

async function loadMediaManifests() {
  const box = $("manifestRows");
  if (!box) return;
  const d = await api("/api/admin/media/manifests");
  MANIFEST_ROWS = d.items || [];
  box.innerHTML = MANIFEST_ROWS.length
    ? MANIFEST_ROWS.map((it) => {
        const badge = it.status === "enabled" ? "good" : it.status === "disabled" ? "bad" : "warn";
        const toggle = it.status === "enabled"
          ? `<button class="btn small" data-manifest-off="${esc(String(it.id))}">停用</button>`
          : `<button class="btn small primary" data-manifest-on="${esc(String(it.id))}">启用</button>`;
        return `<tr>
        <td><b>${esc(it.name)}</b><br><small class="hint">${esc(it.slug)}</small></td>
        <td>${esc(manifestKindLabel(it))}</td>
        <td><span class="badge ${badge}">${esc(MANIFEST_STATUS[it.status] || it.status)}</span></td>
        <td class="hint">${esc(manifestInspectText(it))}</td>
        <td class="right">
          ${toggle}
          <button class="btn small" data-manifest-del="${esc(String(it.id))}">删除</button>
        </td>
      </tr>`;
      }).join("")
    : '<tr><td colspan="5" class="hint">还没有清单，把 JSON 粘到上面再点「导入」</td></tr>';
}

function manifestBody() {
  const raw = ($("manifestJson").value || "").trim();
  if (!raw) throw new Error("先把清单 JSON 粘进来");
  let manifest;
  try {
    manifest = JSON.parse(raw);
  } catch (e) {
    throw new Error("JSON 解析失败：" + e.message);
  }
  return { kind: $("manifestKind").value, manifest };
}

async function inspectManifest() {
  const body = manifestBody();
  if (body.kind !== "workflow") throw new Error("模型清单没有节点可体检，直接导入即可");
  const r = await api("/api/admin/media/manifests/inspect", {
    method: "POST", body: JSON.stringify({ workflow: body.manifest.workflow || {} }),
  });
  const insp = r.inspection || {};
  const lines = [
    insp.ok ? "✅ 体检通过" : "⚠️ 体检不通过，暂不能启用",
    `节点 ${insp.node_count || 0} 个：` + ((insp.nodes || []).join("、") || "—"),
    insp.unknown_nodes && insp.unknown_nodes.length
      ? "未知 custom node：" + insp.unknown_nodes.join("、") : "",
    insp.models && insp.models.length ? "用到的模型：" + insp.models.join("、") : "",
    insp.paths && insp.paths.length ? "写死的路径：" + insp.paths.join("、") : "",
    insp.network && insp.network.length ? "联网输入：" + insp.network.join("、") : "",
    ...(insp.warnings || []),
  ].filter(Boolean);
  $("manifestOut").textContent = lines.join("\n");
}

async function importManifest() {
  const body = manifestBody();
  const res = await confirmDanger({
    operation: "admin.media.manifest.import", target_id: body.kind,
    payload: body, toast: false,
  });
  if (!res.confirmed) return;
  const r = res.result || {};
  const item = r.item || {};
  const insp = item.inspection || {};
  const lines = [
    `✅ 已导入「${item.name || item.slug}」，状态：${MANIFEST_STATUS[item.status] || item.status}`,
    item.kind === "workflow" && insp.warnings && insp.warnings.length
      ? "提醒：" + insp.warnings.join("；") : "",
    item.kind === "workflow" && !insp.ok
      ? "含未知节点或联网输入，点「启用」会被拒绝，先换掉这些节点。" : "",
  ].filter(Boolean);
  $("manifestOut").textContent = lines.join("\n");
  await loadMediaManifests();
}

async function setManifestStatus(id, status) {
  const r = await api(`/api/admin/media/manifests/${id}/status`, {
    method: "POST", body: JSON.stringify({ status }),
  });
  uiToast(status === "enabled" ? "已启用" : "已停用");
  $("manifestOut").textContent = `清单已${status === "enabled" ? "启用" : "停用"}：` +
    ((r.item || {}).name || id);
  await loadMediaManifests();
}

async function deleteManifest(id) {
  const res = await confirmDanger({ operation: "admin.media.manifest.delete", target_id: String(id) });
  if (!res.confirmed) return;
  uiToast("已删除");
  await loadMediaManifests();
}

document.addEventListener("click", (ev) => {
  if (ev.target.closest("#refreshManifest")) {
    loadMediaManifests().catch((e) => uiToast(e.message, "bad"));
    return;
  }
  if (ev.target.closest("#inspectManifest")) {
    inspectManifest().catch((e) => { $("manifestOut").textContent = "❌ " + e.message; });
    return;
  }
  if (ev.target.closest("#importManifest")) {
    importManifest().catch((e) => { $("manifestOut").textContent = "❌ " + e.message; });
    return;
  }
  const on = ev.target.closest("[data-manifest-on]");
  if (on) {
    setManifestStatus(on.getAttribute("data-manifest-on"), "enabled")
      .catch((e) => uiToast(e.message, "bad"));
    return;
  }
  const off = ev.target.closest("[data-manifest-off]");
  if (off) {
    setManifestStatus(off.getAttribute("data-manifest-off"), "disabled")
      .catch((e) => uiToast(e.message, "bad"));
    return;
  }
  const del = ev.target.closest("[data-manifest-del]");
  if (del) {
    deleteManifest(del.getAttribute("data-manifest-del")).catch((e) => uiToast(e.message, "bad"));
    return;
  }
  const cancel = ev.target.closest("[data-job-cancel]");
  if (cancel) {
    cancel.disabled = true;
    cancel.textContent = "取消中…";
    confirmDanger({
      operation: "media.job.cancel",
      target_id: String(cancel.dataset.jobCancel),
    }).then((res) => {
      if (!res.confirmed) { cancel.disabled = false; cancel.textContent = "取消任务"; return; }
      uiToast("已请求取消");
    }).catch((e) => {
      uiToast(e.message, "bad");
      cancel.disabled = false;
      cancel.textContent = "取消任务";
    });
  }
});

/* 视频表单改动后重算兼容性：分辨率/时长/服务换了，判定就得跟着变 */
document.addEventListener("change", (ev) => {
  if (!ev.target || !ev.target.closest) return;
  if (ev.target.closest("#vidSize, #vidSeconds, #vidFixed, input[name='vidMode']")) {
    checkVideoCompat().catch(() => {});
  }
  if (ev.target.id === "imgRefFile") {
    readRefFile(ev.target.files && ev.target.files[0]);
  }
  if (ev.target.closest("#imgRatio, #imgQuality, #imgSteps, #imgSize")) {
    if (ev.target.id === "imgSize") IMG_SIZE_DIRTY = true;
    else IMG_SIZE_DIRTY = false;
    syncImgSizeHint();
  }
  if (ev.target.id === "mediaComfyIdle") comfySetIdle(ev.target.value).catch(() => {});
});


/* ---- ESM 兼容桥：迁移期把其它脚本还要按老名字调用的符号挂回 window ---- */
Object.assign(window, { loadToolsAdmin, loadVideoConfig, loadImageConfig, loadMediaLibrary, loadFfmpeg,
  loadMediaManifests, loadMediaCenter, checkVideoCompat, checkImageCompat, syncImgSizeHint,
  imgSizeFromForm, addPoolService, renderPool, refreshPoolRoute,
  loadCurated, prepareCurated, applyCurated, renderCurated, loadComfyLifecycle, renderComfyLifecycle, comfyStart, comfyStop, comfySetIdle, comfySavePython });

export { DEFAULT_TOOL_SCHEMA, IMG_CONFIG, MCP_ROWS, MCP_SELECTED, MCP_TOOLS, TOOL_IS_BUILTIN, TOOL_ROWS, TOOL_SELECTED, TOOL_TEMPLATES, addPoolService, applyToolTemplate, blankMcpForm, blankToolForm, callMcpTool, deleteMcpServer, deleteTool, fillImageForm, fillMcpForm, fillToolForm, fillVideoForm, imgItemFromForm, imgPreset, installFfmpeg, loadFfmpeg, loadImageConfig, loadMcpServers, loadToolCalls, loadToolTemplates, loadToolsAdmin, loadVideoConfig, loadMediaManifests, loadMediaCenter, loadCurated, prepareCurated, applyCurated, renderCurated, loadComfyLifecycle, renderComfyLifecycle, comfyStart, comfyStop, comfySetIdle, comfySavePython, checkVideoCompat, checkImageCompat, syncImgSizeHint, imgSizeFromForm, clearRef, mcpDeleteBtn, mcpNewBtn, mcpProbeBtn, mcpRefreshBtn, mcpRowHtml, mcpSaveBtn, pollFfmpeg, poolRowOp, poolSetMode, poolToggle, probeMcp, readMcpForm, readToolForm, refreshPoolRoute, renderFfmpeg, renderPool, renderPoolPresets, roleLabel, runImage, runImageProbe, runVideoProbe, saveFfmpegPath, saveImageConfig, saveMcp, saveTool, saveVideoConfig, syncImageFields, syncVideoFields, testTool, toggleTool, toolCallsRefreshBtn, toolNewBtn, toolRefreshBtn, toolRowHtml, toolSaveBtn, toolTemplateSel, toolTestBtn, uniqueToolName, videoItemFromForm };
