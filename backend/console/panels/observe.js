/* 控制台 · 概览、调用日志、供应商、路由 | 原 console.js 第 2682–2956 行 */
/* ---------------------------------------------------------------- 概览 */
/* 已迁到 ES Module：共享请求层 / DOM 工具从 shared 直接 import；其余对外符号走文件末尾的兼容桥。 */
import { api, token } from "../shared/api.js";
import { esc, uiToast, $ } from "../shared/dom.js";

/* 状态文案：ok/error 保持原样，stopped 说人话——那是用户自己按的停止，不是故障 */
function reqStatusText(status) {
  if (status === "stopped") return "已停止";
  if (status === "error") return "失败";
  return status || "—";
}

/* ---------------------------------------------------------------- 首页控制中心 */
const HOME_STATE_TEXT = {
  queued: "排队中", pending: "等待中", running: "执行中", paused: "已暂停",
  probing: "探测中", verifying: "校验中", done: "已完成", success: "已完成",
  error: "失败", failed: "失败", canceled: "已取消", cancelled: "已取消",
  ok: "正常", stopped: "已停止",
};

function homeNum(v, digits = 1) {
  if (v === null || v === undefined || v === "" || Number.isNaN(Number(v))) return null;
  return Number(v).toFixed(digits);
}

function homeLeaf(obj, key) {
  const leaf = obj && obj[key];
  if (leaf && typeof leaf === "object" && "v" in leaf) return leaf.v;
  return leaf;
}

function homePct(v) {
  const n = Number(v);
  return Number.isFinite(n) ? Math.max(0, Math.min(100, n)) : 0;
}

function homeBytesMB(mb) {
  const n = Number(mb);
  if (!Number.isFinite(n)) return "—";
  return n >= 1024 ? `${(n / 1024).toFixed(1)} GB` : `${Math.round(n)} MB`;
}

function homeState(status) {
  return HOME_STATE_TEXT[String(status || "").toLowerCase()] || status || "—";
}

function homeMediaKind(kind) {
  return { image: "图片", video: "视频", audio: "音频", file: "文件" }[String(kind || "").toLowerCase()] || kind || "媒体";
}

function homeTaskRow({ title, type, status, progress, time, tab }) {
  const pct = progress === null || progress === undefined ? null : homePct(progress);
  const tone = /失败|error|failed/i.test(status) ? "bad"
    : /完成|done|success|正常|ok/i.test(status) ? "good"
      : /执行|运行|running|排队|等待|探测|校验|queued|pending/i.test(status) ? "ok" : "";
  return `<tr>
    <td><div class="name" title="${esc(title)}">${esc(title || "未命名任务")}</div></td>
    <td>${esc(type)}</td>
    <td><span class="badge ${tone}">${esc(status)}</span></td>
    <td>${pct === null ? '<span class="sub">—</span>' : `<div class="progress"><i style="width:${pct}%"></i></div><div class="sub">${pct}%</div>`}</td>
    <td class="mono">${esc(time || "—")}</td>
    <td>${tab ? `<button class="btn small ghost" type="button" data-home-tab="${esc(tab)}">查看</button>` : '<span class="sub">—</span>'}</td>
  </tr>`;
}

function homeAttention(dashboard) {
  if (!dashboard || !Array.isArray(dashboard.attention)) return null;
  const warn = dashboard.attention.filter((a) => a && a.level === "warn").length;
  return { total: dashboard.attention.length, warn, info: dashboard.attention.length - warn };
}

function renderHomeStatus({ info, telemetry, deploy, jobs, downloads, dashboard, access, failed }) {
  const box = $("homeStatus");
  if (!box) return;
  const chips = [];
  const add = (label, value, tone = "") => chips.push(`<span class="hs-chip ${tone}"><i></i>${esc(label)} <b>${esc(value)}</b></span>`);
  const infoOk = !!info;
  const engine = deploy && deploy.server || {};
  const platforms = (deploy && deploy.platforms) || [];
  const runningEngine = !!engine.running || platforms.some((p) => p && p.healthy);
  const stats = jobs && jobs.stats || {};
  const dlTasks = downloads && downloads.tasks || [];
  const queue = Number(stats.pending || 0) + Number(stats.running || 0)
    + dlTasks.filter((t) => ["queued", "probing", "running", "paused", "verifying"].includes(String(t.state || ""))).length;
  const att = homeAttention(dashboard);
  add("控制台", infoOk ? "在线" : "未获取", infoOk ? "good" : "warn");
  add("运行环境", info && info.app ? String(info.app.platform || "本机") : "未获取", info ? "good" : "warn");
  add("模型服务", runningEngine ? "运行中" : (platforms.some((p) => p && p.installed) ? "已安装未运行" : (deploy ? "未检测到" : "未获取")),
    runningEngine ? "good" : (deploy ? "warn" : ""));
  add("任务队列", queue ? String(queue) : "0", queue ? "warn" : "good");
  add("异常提醒", att === null ? "未获取" : (att.warn ? String(att.warn) : "无"), att === null ? "warn" : (att.warn ? "bad" : "good"));
  const local = access && typeof access.local === "boolean" ? (access.local ? "本地访问" : "远程访问") : (info && info.app ? "本机" : "未获取");
  add("访问方式", local, "good");
  if (failed) add("数据接口", `${failed} 项失败`, "warn");
  box.innerHTML = `<span class="hs-label">系统状态</span>${chips.join("")}<button class="btn small ghost hs-refresh" type="button" data-home-refresh>刷新</button>`;
  const refresh = box.querySelector("[data-home-refresh]");
  if (refresh) refresh.addEventListener("click", () => refreshHomeControl());
}

function renderHomeHardware(telemetry) {
  const box = $("homeHardware");
  if (!box) return;
  const snap = telemetry && (telemetry.snap || telemetry);
  const cpu = (snap && snap.cpu) || {};
  const mem = (snap && snap.mem) || {};
  const io = (snap && snap.io) || {};
  const disk = (snap && snap.disk) || {};
  const gpus = (snap && snap.gpus) || [];
  const gpu = gpus[0] || null;
  const fields = gpu && gpu.fields || {};
  const cpuPct = homeLeaf(cpu, "usage");
  const memPct = homeLeaf(mem, "percent");
  const diskUsed = homeLeaf(disk, "used");
  const diskTotal = homeLeaf(disk, "total");
  const diskPct = diskUsed && diskTotal ? (Number(diskUsed) / Number(diskTotal)) * 100 : null;
  const gpuPct = homeLeaf(fields, "util");
  const vramUsed = homeLeaf(fields, "mem_used");
  const vramTotal = homeLeaf(fields, "mem_total");
  const rx = homeLeaf(io, "net_rx");
  const tx = homeLeaf(io, "net_tx");
  const metric = (label, value, sub = "", pct = null, tone = "") => `<div class="home-metric">
    <div class="hm-k">${esc(label)}</div>
    <div class="hm-v">${esc(value || "未获取")}</div>
    <div class="hm-s">${esc(sub || "")}</div>
    ${pct === null ? "" : `<div class="ui-mini-bar"><i class="${esc(tone)}" style="width:${homePct(pct)}%"></i></div>`}
  </div>`;
  box.innerHTML = [
    metric("CPU", cpuPct === null ? "未获取" : `${homeNum(cpuPct)} %`, cpuPct === null ? "遥测未返回" : "整机占用", cpuPct),
    metric("GPU", !gpu ? "未检测到" : (gpuPct === null ? "未获取" : `${homeNum(gpuPct)} %`), gpu ? esc(gpu.name || "显卡") : "没有显卡数据", gpuPct, "good"),
    metric("显存", vramUsed === null || vramTotal === null ? "未获取" : `${homeBytesMB(vramUsed)} / ${homeBytesMB(vramTotal)}`, vramUsed === null ? "设备或驱动未提供" : "已用 / 总量", vramUsed && vramTotal ? (vramUsed / vramTotal) * 100 : null, "good"),
    metric("内存", memPct === null ? "未获取" : `${homeNum(memPct)} %`, memPct === null ? "遥测未返回" : "整机占用", memPct),
    metric("磁盘", diskPct === null ? "未获取" : `${homeNum(diskPct)} %`, diskPct === null ? "容量未返回" : `${homeBytesMB((Number(diskUsed) || 0) * 1024)} 已用`, diskPct),
    metric("网络", rx === null && tx === null ? "未获取" : `↓ ${homeNum(rx, 2) ?? "—"} MB/s`, tx === null ? "" : `↑ ${homeNum(tx, 2) ?? "—"} MB/s`),
  ].join("");
}

function renderHomeWork({ deploy, jobs, downloads, dashboard }) {
  const box = $("homeWork");
  if (!box) return;
  const engine = deploy && deploy.server || {};
  const platforms = (deploy && deploy.platforms) || [];
  const running = platforms.filter((p) => p && p.healthy);
  const stats = jobs && jobs.stats || {};
  const items = (jobs && jobs.items) || [];
  const dlTasks = (downloads && downloads.tasks) || [];
  const dlRunning = dlTasks.filter((t) => ["running", "probing", "verifying", "queued", "paused"].includes(String(t.state || "")));
  const serviceRunning = !!engine.running || running.length > 0;
  const model = (deploy && deploy.model) || engine.model || engine.model_name || engine.current_model
    || (running[0] && running[0].model) || "";
  const att = homeAttention(dashboard);
  const rows = [
    ["模型服务", serviceRunning ? `运行中 · ${engine.port ? "端口 " + engine.port : (running[0] && running[0].name ? running[0].name : "本地引擎")}` : (platforms.length ? "未运行" : "未获取"), serviceRunning ? "good" : "warn"],
    ["当前模型", model || "未加载", model ? "" : "warn"],
    ["生成任务", `${Number(stats.running || 0)} 执行 · ${Number(stats.pending || 0)} 等待`, (Number(stats.running || 0) + Number(stats.pending || 0)) ? "warn" : "good"],
    ["下载队列", `${dlRunning.length} 个进行中 · ${dlTasks.length} 个任务`, dlRunning.length ? "warn" : "good"],
    ["异常提醒", att === null ? "未获取" : (att.warn ? `${att.warn} 项` : "无"), att === null ? "warn" : (att.warn ? "bad" : "good")],
  ];
  const recent = items.slice(0, 3).map((it) => {
    const pct = homePct(it.progress);
    return `<div class="home-task">
      <div class="ht-main"><div class="ht-title" title="${esc(it.prompt || it.id || "")}">${esc(homeMediaKind(it.kind))} · ${esc((it.prompt || it.id || "任务"))}</div>
      <div class="ht-meta">${esc(homeState(it.status))} · ${esc(it.provider || it.model || "本地任务")}</div>
      <div class="ht-progress ui-mini-bar"><i style="width:${pct}%"></i></div></div>
      <span class="badge ${/失败|error|failed/i.test(it.status) ? "bad" : /完成|done|success/i.test(it.status) ? "good" : "ok"}">${esc(homeState(it.status))}</span>
    </div>`;
  }).join("");
  box.innerHTML = `${rows.map(([k, v, tone]) => `<div class="home-work-row"><span class="hw-k">${esc(k)}</span><span class="hw-v">${esc(v)}</span></div>`).join("")}
    ${recent ? `<div class="home-task-list">${recent}</div>` : `<div class="home-empty">当前没有正在执行的媒体任务</div>`}`;
}

function renderHomeRecent({ jobs, downloads }) {
  const rows = $("homeRecentRows");
  if (!rows) return;
  const items = (jobs && jobs.items) || [];
  const dlTasks = (downloads && downloads.tasks) || [];
  const media = items.map((it) => ({
    title: it.prompt || it.id || "媒体任务",
    type: homeMediaKind(it.kind),
    status: homeState(it.status),
    progress: it.progress,
    time: it.elapsed_ms ? `耗时 ${fmtMs(it.elapsed_ms)}` : (it.stage || "—"),
    tab: "tools",
    order: Number(it.id) || 0,
  }));
  const dl = dlTasks.map((t) => ({
    title: t.filename || t.url || "下载任务",
    type: "下载",
    status: homeState(t.state),
    progress: t.progress,
    time: t.created ? fmtTime(t.created) : "—",
    tab: "downloads",
    order: Number(t.id) || 0,
  }));
  const all = media.concat(dl).sort((a, b) => (b.order - a.order)).slice(0, 6);
  const hint = $("homeRecentHint");
  if (hint) hint.textContent = `媒体任务 ${items.length} 个 · 下载任务 ${dlTasks.length} 个`;
  rows.innerHTML = all.length ? all.map(homeTaskRow).join("")
    : `<tr><td colspan="6" style="color:var(--ui-muted)">暂无媒体或下载任务；生成作品或新建下载后会出现在这里。</td></tr>`;
}

async function loadHomeControl() {
  const host = $("homeStatus");
  if (!host || !$("homeHardware") || !$("homeWork") || !$("homeRecentRows")) {
    await loadDashboard();
    return;
  }
  const safe = (p) => p.catch((e) => ({ __error: e }));
  const allowed = (tab) => typeof window.tabAllowed !== "function" || window.tabAllowed(tab);
  const canDeploy = allowed("deploy");
  const canModels = allowed("models");
  const skip = () => Promise.resolve({ __error: "forbidden", __skipped: true });
  const [infoR, telemetryR, deployR, jobsR, downloadsR, dashboardR, accessR] = await Promise.all([
    api("/api/system/info"),
    api("/api/admin/telemetry/now"),
    canDeploy ? api("/api/system/local-deploy") : skip(),
    api("/api/media/jobs?limit=12"),
    canModels ? api("/api/admin/downloads") : skip(),
    api("/api/admin/dashboard?days=7"),
    api("/api/system/local-access"),
  ].map(safe));
  const info = !infoR.__error ? infoR : null;
  const telemetry = !telemetryR.__error ? telemetryR : null;
  const deploy = !deployR.__error ? deployR : null;
  const jobs = !jobsR.__error ? jobsR : null;
  const downloads = !downloadsR.__error ? downloadsR : null;
  const dashboard = !dashboardR.__error ? dashboardR : null;
  const access = !accessR.__error ? accessR : null;
  const skippedCount = (canDeploy ? 0 : 1) + (canModels ? 0 : 1);
  const failed = Math.max(0, [info, telemetry, deploy, jobs, downloads, dashboard, access].filter((v) => !v).length - skippedCount);
  renderHomeStatus({ info, telemetry, deploy, jobs, downloads, dashboard, access, failed });
  renderHomeHardware(telemetry);
  renderHomeWork({ deploy, jobs, downloads, dashboard });
  renderHomeRecent({ jobs, downloads });
  if (dashboard) renderDashboard(dashboard);
}

let homeControlBound = false;
function bindHomeControl() {
  if (homeControlBound) return;
  homeControlBound = true;
  document.addEventListener("click", (ev) => {
    const target = ev.target && ev.target.closest ? ev.target.closest("[data-home-tab], [data-home-refresh], #homeRefresh") : null;
    if (!target) return;
    if (target.id === "homeRefresh" || target.hasAttribute("data-home-refresh")) {
      refreshHomeControl();
      return;
    }
    const tab = target.dataset.homeTab;
    if (!tab) return;
    const section = target.dataset.homeSection;
    if (tab === "tools" && section) S.toolsUiGroup = "create";
    window.switchTab(tab);
  });
}

function refreshHomeControl() {
  const btn = $("homeRefresh");
  if (btn) { btn.disabled = true; btn.textContent = "刷新中…"; }
  loadHomeControl().catch((e) => uiToast("首页刷新失败：" + (e && e.message ? e.message : e))).finally(() => {
    if (btn) { btn.disabled = false; btn.textContent = "刷新状态"; }
  });
}

async function loadOverview() {
  bindHomeControl();
  const homePromise = loadHomeControl();
  const d = await api("/api/admin/overview?days=1");
  const perCall = d.count ? Math.round(d.tokens / d.count) : 0;
  const cards = [
    ["调用次数", fmtInt(d.count), `本地 ${fmtInt(d.local_calls)} · 云端 ${fmtInt(d.cloud_calls)}`],
    ["Token", fmtInt(d.tokens), `单次均 ${fmtInt(perCall)}`],
    ["成本", fmtCost(d.cost), "按供应商单价折算"],
    ["错误率", (d.error_rate || 0) + "%", `${fmtInt(d.errors)} 次失败${d.stopped ? ` · 主动停止 ${fmtInt(d.stopped)} 次` : ""}`],
    ["首字 P50 / P95", fmtMs(d.p50_ttft) + " / " + fmtMs(d.p95_ttft), "TTFT，越小越好"],
    ["总耗时 P50 / P95", fmtMs(d.p50_total) + " / " + fmtMs(d.p95_total), "含排队与推理"],
    ["缓存命中", fmtInt(d.cache_hits), "M4 预留"],
  ];
  $("statCards").innerHTML = cards.map(([k, v, s]) =>
    `<div class="card"><div class="k">${esc(k)}</div><div class="v" style="font-size:20px">${esc(v)}</div><div class="s">${esc(s)}</div></div>`).join("");

  const total = d.series.reduce((a, x) => a + (x.c || 0), 0);
  $("seriesHint").textContent = `最近 24 小时 · ${fmtInt(total)} 次调用`;
  if (!d.series.length) {
    $("chart").innerHTML = `<div class="chart-empty">还没有调用数据，先去对话页发一条消息</div>`;
  } else {
    const max = Math.max(...d.series.map((x) => x.c || 0), 1);
    $("chart").innerHTML = d.series.map((x) => {
      const dt = new Date((x.t || Date.now() / 1000) * 1000);
      const hh = String(dt.getHours()).padStart(2, "0") + ":00";
      const pct = Math.max(3, Math.round((x.c / max) * 100));
      return `<div class="col" title="${esc(fmtInt(x.c))} 次 · ${esc(fmtInt(x.tk))} token">
        <div class="bar2" style="height:${pct}%"></div><div class="lbl">${hh}</div></div>`;
    }).join("");
  }

  $("usageRows").innerHTML = d.models.length ? d.models.map((m) => `<tr>
      <td>${esc(m.model || "—")}</td><td>${fmtInt(m.c)}</td><td>${fmtInt(m.tk)}</td>
      <td>${fmtCost(m.cost)}</td><td>${fmtMs(m.ttft)}</td></tr>`).join("")
    : `<tr><td colspan="5" style="color:var(--muted)">暂无数据</td></tr>`;
  /* 首页控制中心会在自己的加载流程里渲染看板；这里只等待它结束，避免重复请求 */
  await homePromise.catch(() => {});
}

/* 运行看板：今天在用吗 / 哪里在出错，一屏说完 */
function renderDashboard(d) {
  if (!$("dashCards")) return;
  const days = Number(($("dashDays") || {}).value) || 7;
  const today = d.today || {}, win = d.window || {}, kb = d.kb || {}, tasks = d.tasks || {};
  const cards = [
    ["今日对话", fmtInt(today.conversations), `${fmtInt(today.users)} 位用户 · ${fmtInt(today.tokens)} token`],
    [days + " 天调用", fmtInt(win.requests), `${fmtInt(win.users)} 位用户 · 失败率 ${win.error_rate || 0}%${win.stopped ? ` · 停止 ${fmtInt(win.stopped)} 次` : ""}`],
    ["工具成功率", (win.tool_rate == null ? 100 : win.tool_rate) + "%", `${fmtInt(win.tool_calls)} 次调用 · 跳过 ${fmtInt(win.tool_skip)} 次 · 失败 ${fmtInt(win.tool_fail)} 次`],
    ["知识库", fmtInt(kb.docs) + " 篇", `${fmtInt(kb.chars)} 字 · 公共库 ${fmtInt(kb.global_docs)} 篇`],
    ["定时任务", fmtInt(tasks.enabled) + " 个启用", `${days} 天跑了 ${fmtInt(tasks.runs)} 次 · 成功 ${fmtInt(tasks.ok)}`],
    ["生成文件", fmtInt(win.files), `${days} 天内落盘`],
  ];
  $("dashHint").textContent = `最近 ${days} 天 · 今天 ${fmtInt(today.conversations)} 次对话`;
  $("dashCards").innerHTML = cards.map(([k, v, s]) =>
    `<div class="card"><div class="k">${esc(k)}</div><div class="v" style="font-size:20px">${esc(v)}</div><div class="s">${esc(s)}</div></div>`).join("");
  const att = d.attention || [];
  $("dashAttention").innerHTML = att.length
    ? att.map((a) => `<div class="attention-item ${esc(a.level || "info")}"><span class="badge ${a.level === "warn" ? "bad" : ""}">${a.level === "warn" ? "要留意" : "提示"}</span> ${esc(a.text)}</div>`).join("")
    : '<div class="attention-item info"><span class="badge good">正常</span> 没有发现需要处理的异常</div>';
  const rows = d.series || [];
  $("dashSeriesRows").innerHTML = rows.length ? rows.map((r) => `<tr>
      <td class="nowrap">${esc(r.date)}</td><td class="right">${fmtInt(r.requests)}</td>
      <td class="right">${fmtInt(r.users)}</td><td class="right">${fmtInt(r.tokens)}</td>
      <td class="right">${fmtInt(r.tools)}</td><td class="right">${fmtInt(r.tool_skip)}</td>
      <td class="right">${fmtInt(r.tool_fail)}</td>
      <td class="right">${fmtInt(r.files)}</td></tr>`).join("")
    : `<tr><td colspan="8" style="color:var(--muted)">这段时间没有数据</td></tr>`;
}

async function loadDashboard() {
  if (!$("dashCards")) return;
  const days = Number(($("dashDays") || {}).value) || 7;
  const d = await api(`/api/admin/dashboard?days=${days}`);
  renderDashboard(d);
  return d;
}

/* ---------------------------------------------------------------- 调用日志 */
async function loadRequests() {
  const q = new URLSearchParams({ page: S.reqPage, size: 20 });
  if ($("fq").value.trim()) q.set("q", $("fq").value.trim());
  if ($("fmodel").value.trim()) q.set("model", $("fmodel").value.trim());
  if ($("fstatus").value) q.set("status", $("fstatus").value);
  if ($("fprovider").value) q.set("provider", $("fprovider").value);
  const d = await api("/api/admin/requests?" + q.toString());
  S.reqTotal = d.total;
  $("reqHint").textContent = `共 ${fmtInt(d.total)} 条 · 第 ${d.page} 页`;
  $("pageInfo").textContent = `${d.page} / ${Math.max(1, Math.ceil(d.total / d.size))}`;
  $("reqRows").innerHTML = d.items.length ? d.items.map((r) => `<tr data-rid="${r.id}" style="cursor:pointer">
      <td class="mono" style="font-size:12px">${esc(fmtTime(r.created_at))}</td>
      <td>${r.user_id ? `<div class="name">${esc(r.username || "已删除用户")}</div><div class="sub mono">#${esc(r.user_id)}</div>` : "—"}</td>
      <td class="req-conv">${r.conversation_id ? `<div class="req-conv-title" title="${esc(r.conversation_title || '未命名对话')}">${esc(r.conversation_title || "未命名对话")}</div><div class="sub mono">#${esc(r.conversation_id)}</div>` : "—"}</td>
      <td><div class="name">${esc(r.model || "—")}</div><div class="sub mono">${esc(r.trace_id || "")}</div></td>
      <td><span class="src ${esc(r.provider || "")}">${esc(r.provider || "—")}</span></td>
      <td>${agentCell(r)}</td>
      <td>${fmtInt(r.total_tokens)}${r.tokens_estimated ? `<div class="sub">估算</div>` : ""}</td>
      <td>${fmtMs(r.ttft_ms)}</td><td>${fmtMs(r.total_ms)}</td><td>${fmtCost(r.cost)}</td>
      <td class="status-${esc(r.status)}">${esc(reqStatusText(r.status))}${r.error && r.status !== "stopped" ? `<div class="sub" title="${esc(r.error)}">${esc(r.error.slice(0, 24))}</div>` : ""}</td>
    </tr>`).join("")
    : `<tr><td colspan="11" style="color:var(--muted)">没有匹配的记录</td></tr>`;
}

async function loadFeedback() {
  const body = $("feedbackRows");
  if (!body) return;
  try {
    const d = await api("/api/admin/feedback?limit=20");
    const items = d.items || [];
    const hint = $("feedbackHint");
    if (hint) hint.textContent = `用户对回答的 👍/👎 与备注，最近 ${items.length} 条`;
    body.innerHTML = items.length ? items.map((r) => `
      <tr>
        <td class="mono" style="font-size:12px">${esc(fmtTime(r.created_at))}</td>
        <td>${esc(r.username || "已删除用户")}</td>
        <td class="req-conv">${r.conv_id ? `<div class="req-conv-title" title="${esc(r.conv_title || "未命名对话")}">${esc(r.conv_title || "未命名对话")}</div><div class="sub mono">#${esc(r.conv_id)}</div>` : "—"}</td>
        <td>${r.score === 1 ? '<span class="badge good">👍 赞</span>' : '<span class="badge warn">👎 踩</span>'}</td>
        <td class="req-conv" title="${esc(r.content || "")}">${esc((r.content || "").slice(0, 60)) || "—"}</td>
        <td>${esc(r.comment || "") || "—"}</td>
      </tr>`).join("")
      : `<tr><td colspan="6" style="color:var(--muted)">暂无反馈</td></tr>`;
  } catch (e) {
    body.innerHTML = `<tr><td colspan="6" style="color:var(--muted)">${esc(e.message)}</td></tr>`;
  }
}

/* 列表里标出这条回答走的是通用助手工具闭环，还是半自主兜底检索 */
function agentCell(r) {  let attrs = {};
  try {
    attrs = typeof r.llm_attrs === "string" ? JSON.parse(r.llm_attrs) : (r.llm_attrs || {});
  } catch {
    attrs = {};
  }
  const tools = Number(r.tool_count || 0);
  if (attrs && attrs.agent_plan === "semi") {
    return `<span class="badge ${tools ? "good" : "ok"}">兜底检索${tools ? " · " + tools + " 步" : ""}</span>`
      + `<div class="sub">固定顺序检索${(attrs.agent_tools || []).length ? " · " + (attrs.agent_tools || []).length + " 级" : ""}</div>`;
  }
  if (!attrs || attrs.agent_mode !== true) return '<span class="sub">—</span>';
  const names = (attrs.agent_tools || []).length;
  return `<span class="badge ${tools ? "good" : "ok"}">通用助手${tools ? " · " + tools + " 次工具" : ""}</span>`
    + `<div class="sub">${names} 个工具可用${attrs.agent_turns ? " · " + attrs.agent_turns + " 轮" : ""}</div>`;
}

async function loadRequestDetail(rid) {
  const d = await api("/api/admin/requests/" + rid);
  const r = d.request;
  $("reqDetail").hidden = false;
  $("detailHint").textContent = "trace " + (r.trace_id || "") + " · 推理摘录 / 工具轨迹 / 请求上下文";
  const toolSpans = (d.spans || []).filter((s) => s.kind === "tool");
  const llmSpan = (d.spans || []).find((s) => s.kind === "llm");
  const llmAttrs = llmSpan ? parseSpanAttrs(llmSpan) : {};
  const kv = [
    ["状态", reqStatusText(r.status)], ["模型", r.model], ["来源", r.provider + (r.provider_id ? " #" + r.provider_id : "")],
    ["Prompt Token", fmtInt(r.prompt_tokens)], ["Completion Token", fmtInt(r.completion_tokens)],
    ["总 Token", fmtInt(r.total_tokens) + (r.tokens_estimated ? "（估算）" : "")],
    ["成本", fmtCost(r.cost) + `（$${r.price_in}/$${r.price_out} 每百万）`],
    ["首字", fmtMs(r.ttft_ms)], ["总耗时", fmtMs(r.total_ms)], ["排队", fmtMs(r.queue_ms)],
    ["用户", r.user_id ? `${r.username || "已删除用户"} · #${r.user_id}` : "—"],
    ["会话", r.conversation_id ? `#${r.conversation_id} · ${r.conversation_title || "未命名对话"}` : "—"], ["Prompt 版本", r.prompt_version || "—"],
    ["Prompt Hash", r.prompt_hash || "—"], ["路由决策", r.decision_json || "—"],
    ["参数", r.params_json || "—"], ["错误", r.error || "—"],
  ];
  kv.push(["通用助手", llmAttrs.agent_mode === true
    ? `开启 · ${(llmAttrs.agent_tools || []).length} 个工具可用 · ${toolSpans.length} 次调用`
      + `${llmAttrs.agent_turns ? " · " + llmAttrs.agent_turns + " 轮" : ""}`
    : (llmAttrs.agent_plan === "semi"
        ? `兜底检索 · 固定顺序 · ${toolSpans.length} 步` : "未启用")],
  ["可用工具", (llmAttrs.agent_tools || []).map(toolLabel).join("、") || "—"]);
  const spans = d.spans.map((s) => `<span class="badge off">${esc(s.kind)} · ${esc(s.name || "")} ${fmtMs(s.dur_ms)}</span>`).join(" ");
  const reasoningText = String(llmAttrs.reasoning_summary || "");
  const reasoningChars = Number(llmAttrs.reasoning_chars || 0);
  const reasoningMore = reasoningChars > reasoningText.length;
  const reasoningBlock = `<div class="reason-card">
    <div class="reason-head"><b>推理摘录</b><span>${reasoningText
      ? `${reasoningChars} 字${reasoningMore ? ` · 仅展示开头 ${reasoningText.length} 字` : ""}`
      : "模型未返回"}</span></div>
    ${reasoningText
      ? `<div class="reason-text">${esc(reasoningText)}</div>`
      : `<div class="reason-empty">${llmAttrs.agent_mode
          ? "这次模型没有返回 reasoning_content，无法展示思考过程；工具执行轨迹仍可在下方查看。"
          : "这条请求未启用通用助手，模型也没有返回 reasoning_content。旧记录升级前可能没有这项数据。"}</div>`}
  </div>`;
  const planText = llmAttrs.agent_plan === "semi" ? "兜底检索"
    : (llmAttrs.agent_mode === true ? "通用助手工具闭环" : "普通对话");
  const okCalls = toolSpans.filter((s) => parseSpanAttrs(s).status === "ok").length;
  const skipCalls = toolSpans.filter((s) => parseSpanAttrs(s).status === "skip").length;
  const failCalls = toolSpans.length - okCalls - skipCalls;
  const traceBlock = `<div class="trace-card">
    <div class="trace-head"><b>工具执行轨迹</b><span>${toolSpans.length
      ? `计划 · ${esc(planText)} · 共 ${toolSpans.length} 步 · 成功 ${okCalls} / 跳过 ${skipCalls} / 失败 ${failCalls}`
      : (llmAttrs.agent_mode ? "本次未调用工具，模型直接回答" : "本次未启用通用助手")}</span></div>
    ${toolSpans.length ? `<div class="trace-list">${toolSpans.map((s, i) => {
      const a = parseSpanAttrs(s);
      const turnText = a.turn ? `第 ${a.turn} 轮` : "检索";
      const callState = a.status === "error" ? ["bad", "失败"] : (a.status === "skip" ? ["off", "跳过"] : ["good", "成功"]);
      return `<div class="trace-call">
        <span class="trace-index">${i + 1}</span>
        <div class="trace-main">
          <div class="trace-title"><b>${esc(toolLabel(s.name))}</b><span class="badge ${callState[0]}">${callState[1]}</span><span class="hint">${esc(turnText)} · ${esc(fmtMs(s.dur_ms))}${a.count ? ` · ${esc(a.count + " 条")}` : ""}</span></div>
          ${a.summary ? `<div class="trace-summary">${esc(a.summary)}</div>` : ""}
          <div class="trace-args mono">${esc(JSON.stringify(a.arguments || {}))}</div>
          ${a.error ? `<div class="trace-error">${esc(a.error)}</div>` : ""}
          ${(a.sources || []).length ? `<div class="trace-sources">${a.sources.map((x) => esc(x.title || x.url || "来源")).join(" · ")}</div>` : ""}
        </div>
      </div>`;
    }).join("")}</div>` : ""}
  </div>`;
  $("detailBody").innerHTML = kv.map(([k, v]) => `<div class="kv"><b>${esc(k)}</b><span>${esc(String(v ?? "—"))}</span></div>`).join("")
    + reasoningBlock + traceBlock
    + `<div class="kv" style="grid-column:1/-1"><b>Span</b><span>${spans || "—"}</span></div>`
    + `<details class="raw-detail"><summary>原始 Prompt</summary><pre>${esc(r.prompt_rendered || "（未记录 prompt）")}</pre></details>`;
  $("reqDetail").scrollIntoView({ behavior: "smooth", block: "nearest" });
  if (r.trace_id) loadTraceTimeline(r.trace_id).catch(() => {});
}

/* 轻量编排视图：一条 trace 的请求 → 检索/工具 → 审计，按时间排成一条链路 */
async function loadTraceTimeline(traceId) {
  const d = await api("/api/admin/trace/" + encodeURIComponent(traceId));
  const box = $("detailBody");
  if (!box) return;
  const events = d.events || [];
  const counts = d.counts || {};
  const rows = events.map((e) => {
    const kindLabel = { request: "请求", llm: "模型", retrieval: "检索", tool: "工具", audit: "审计" }[e.kind] || e.kind;
    const taste = e.status === "error" || e.status === "fail" ? "bad"
      : (e.status === "skip" ? "off" : (e.kind === "request" ? "ok" : "good"));
    return `<div class="trace-call">
      <span class="trace-index">${e.offset_ms ? "+" + e.offset_ms + "ms" : "起点"}</span>
      <div class="trace-main">
        <div class="trace-title"><b>${esc(e.title)}</b><span class="badge ${taste}">${esc(kindLabel)}</span><span class="hint">${esc(fmtTime(e.at))}</span></div>
        ${e.detail ? `<div class="trace-summary">${esc(e.detail)}</div>` : ""}
      </div>
    </div>`;
  }).join("");
  const block = `<div class="trace-card" id="traceTimeline">
    <div class="trace-head"><b>全链路时间线</b><span>trace ${esc(d.trace_id)} · ${fmtInt(counts.spans || 0)} 个 span · ${fmtInt(counts.tools || 0)} 次工具 · ${fmtInt(counts.audits || 0)} 条审计</span></div>
    ${events.length ? `<div class="trace-list">${rows}</div>` : `<div class="reason-empty">这条 trace 还没有 span 或审计记录。</div>`}
  </div>`;
  const old = $("traceTimeline");
  if (old) old.remove();
  box.insertAdjacentHTML("beforeend", block);
}

function parseSpanAttrs(span) {
  try {
    const v = typeof span.attrs_json === "string" ? JSON.parse(span.attrs_json) : (span.attrs_json || {});
    return v && typeof v === "object" ? v : {};
  } catch {
    return {};
  }
}

function toolLabel(name) {
  return {
    search_knowledge_base: "检索知识库",
    search_library: "检索资料库",
    search_web: "联网检索",
    read_attachments: "读取附件",
  }[name] || (name || "工具");
}

/* ---------------------------------------------------------------- 供应商 */
const PROVIDER_PRESETS = [
  { key: "deepseek", label: "DeepSeek", name: "deepseek", base: "https://api.deepseek.com/v1",
    models: "deepseek-chat,deepseek-reasoner", note: "DeepSeek 官方 API，Key 在 platform.deepseek.com 创建。" },
  { key: "dashscope", label: "阿里云百炼 / 通义千问", name: "dashscope", base: "https://dashscope.aliyuncs.com/compatible-mode/v1",
    models: "qwen-plus,qwen-max,qwen-turbo", note: "使用百炼的 OpenAI 兼容模式，Key 在阿里云百炼控制台创建。" },
  { key: "moonshot", label: "月之暗面 Kimi", name: "moonshot", base: "https://api.moonshot.cn/v1",
    models: "moonshot-v1-8k,moonshot-v1-32k,moonshot-v1-128k", note: "Kimi 官方 OpenAI 兼容接口。" },
  { key: "zhipu", label: "智谱 GLM", name: "zhipu", base: "https://open.bigmodel.cn/api/paas/v4",
    models: "glm-5.3-flash,glm-4.7",
    options: "glm-5.3-flash,glm-4.7,glm-5-turbo,glm-4.5-air,glm-5.3-flashx,glm-5.4",
    note: "智谱开放平台的 OpenAI 兼容接口。免费模型（flash 系列）高峰期可能 429；模型名以上游为准，可在下方「拉取上游模型」核对。" },
  { key: "ark", label: "火山方舟 / 豆包", name: "ark", base: "https://ark.cn-beijing.volces.com/api/v3",
    models: "", note: "模型列表要填火山方舟的推理接入点 ID（ep-...），不是模型展示名。" },
  { key: "qianfan", label: "百度千帆 / 文心", name: "qianfan", base: "https://qianfan.baidubce.com/v2",
    models: "ernie-4.0-8k-latest,ernie-speed-128k", note: "使用千帆 v2 的 OpenAI 兼容接口。" },
  { key: "hunyuan", label: "腾讯混元", name: "hunyuan", base: "https://api.hunyuan.cloud.tencent.com/v1",
    models: "hunyuan-turbos-latest", note: "混元 OpenAI 兼容接口，模型名以控制台为准。" },
  { key: "siliconflow", label: "硅基流动 SiliconFlow", name: "siliconflow", base: "https://api.siliconflow.cn/v1",
    models: "deepseek-ai/DeepSeek-V3,Qwen/Qwen2.5-72B-Instruct", note: "聚合平台，模型名可直接从模型广场复制。" },
  { key: "openai", label: "OpenAI", name: "openai", base: "https://api.openai.com/v1",
    models: "gpt-4o-mini,gpt-4o", note: "OpenAI 官方接口。" },
  { key: "openrouter", label: "OpenRouter", name: "openrouter", base: "https://openrouter.ai/api/v1",
    models: "deepseek/deepseek-chat,openai/gpt-4o-mini", note: "聚合很多模型，模型名带供应商前缀。" },
  { key: "groq", label: "Groq", name: "groq", base: "https://api.groq.com/openai/v1",
    models: "llama-3.3-70b-versatile", note: "Groq 的 OpenAI 兼容接口，速度快。" },
  { key: "together", label: "Together AI", name: "together", base: "https://api.together.xyz/v1",
    models: "meta-llama/Llama-3.3-70B-Instruct-Turbo", note: "Together 的 OpenAI 兼容接口。" },
  { key: "mistral", label: "Mistral AI", name: "mistral", base: "https://api.mistral.ai/v1",
    models: "mistral-large-latest,mistral-small-latest", note: "Mistral 官方接口。" },
  { key: "ollama", label: "Ollama 本地", name: "ollama", base: "http://127.0.0.1:11434/v1",
    models: "qwen2.5:7b,llama3.1:8b", note: "本机 Ollama 的 OpenAI 兼容入口，API Key 可留空。" },
  { key: "vllm", label: "vLLM 本地", name: "vllm", base: "http://127.0.0.1:8000/v1",
    models: "", note: "vLLM 启动后默认提供 OpenAI 兼容接口，模型名填启动参数里的模型。" },
  { key: "lmstudio", label: "LM Studio 本地", name: "lmstudio", base: "http://127.0.0.1:1234/v1",
    models: "", note: "LM Studio 开启本地服务后使用，API Key 可留空。" },
  { key: "custom", label: "自定义 / 其他 OpenAI 兼容接口", name: "", base: "", models: "",
    note: "自己填写名称、Base URL 和模型；只要对方提供 OpenAI 兼容的 /v1 接口即可。" },
];

function renderProviderPresets() {
  const sel = $("pvPreset");
  if (!sel || sel.dataset.ready) return;
  sel.innerHTML = `<option value="">选择常见供应商（可修改）</option>` + PROVIDER_PRESETS.map((p) =>
    `<option value="${esc(p.key)}">${esc(p.label)}</option>`).join("");
  sel.dataset.ready = "1";
}

let providerModelOptions = [];
let providerModelSelected = new Set();

function splitProviderModels(value) {
  const out = [];
  String(value || "").split(/[,\n，]/).forEach((x) => {
    const v = x.trim();
    if (v && !out.includes(v)) out.push(v);
  });
  return out;
}

function syncProviderModelValue() {
  const picked = Array.from(document.querySelectorAll("#pvModelChecks input[type=checkbox]:checked"))
    .map((x) => x.value);
  if ($("pvModels")) $("pvModels").value = picked.join(",");
  if ($("pvModelCount")) $("pvModelCount").textContent = `已选 ${picked.length} 个`;
}

function bindProviderModelPicker() {
  const box = $("pvModelChecks");
  if (!box || box.dataset.bound) return;
  box.dataset.bound = "1";
  box.addEventListener("change", (ev) => {
    if (ev.target.matches('input[type="checkbox"]')) syncProviderModelValue();
  });
  $("pvModelAll").addEventListener("click", () => {
    box.querySelectorAll('input[type="checkbox"]').forEach((x) => { x.checked = true; });
    syncProviderModelValue();
  });
  $("pvModelNone").addEventListener("click", () => {
    box.querySelectorAll('input[type="checkbox"]').forEach((x) => { x.checked = false; });
    syncProviderModelValue();
  });
  $("pvModelAdd").addEventListener("click", addProviderModel);
  $("pvModelCustom").addEventListener("keydown", (ev) => {
    if (ev.key !== "Enter" || ev.isComposing) return;
    ev.preventDefault();
    addProviderModel();
  });
}

function renderProviderModelPicker(options, selected) {
  providerModelOptions = splitProviderModels(options);
  providerModelSelected = new Set(splitProviderModels(selected));
  providerModelSelected.forEach((m) => {
    if (!providerModelOptions.includes(m)) providerModelOptions.push(m);
  });
  const box = $("pvModelChecks");
  if (!box) return;
  bindProviderModelPicker();
  box.innerHTML = providerModelOptions.length ? providerModelOptions.map((m) => `
    <label title="${esc(m)}"><input type="checkbox" value="${esc(m)}" ${providerModelSelected.has(m) ? "checked" : ""}>
      <span>${esc(m)}</span></label>`).join("")
    : `<div class="empty">暂无预置模型，在下方输入模型名后点“添加”。</div>`;
  syncProviderModelValue();
}

function addProviderModel() {
  const input = $("pvModelCustom");
  if (!input) return;
  const names = splitProviderModels(input.value);
  if (!names.length) return;
  names.forEach((m) => {
    if (!providerModelOptions.includes(m)) providerModelOptions.push(m);
    providerModelSelected.add(m);
  });
  input.value = "";
  renderProviderModelPicker(providerModelOptions, [...providerModelSelected]);
  input.focus();
}

function clearProviderModelPicker() {
  providerModelOptions = [];
  providerModelSelected = new Set();
  if ($("pvModelCustom")) $("pvModelCustom").value = "";
  renderProviderModelPicker([], []);
}

function initProviderModelPicker() {
  if (!$("pvModelChecks")) return;
  bindProviderModelPicker();
  if ($("pvModels").dataset.ready) return;
  $("pvModels").dataset.ready = "1";
  renderProviderModelPicker([], []);
}

function applyProviderPreset(key) {
  const preset = PROVIDER_PRESETS.find((p) => p.key === key);
  const note = $("pvPresetNote");
  if (!preset) {
    clearProviderModelPicker();
    if (note) note.textContent = "选择常见供应商会自动列出常用模型，勾选后添加；不在列表里就选最后一项“自定义”。";
    return;
  }
  $("pvName").value = preset.name;
  $("pvBase").value = preset.base;
  renderProviderModelPicker(preset.options || preset.models, preset.models);
  $("pvModelCustom").value = "";
  $("pvModelCustom").placeholder = "没有列出的模型，输入后回车添加";
  $("pvIn").value = "";
  $("pvOut").value = "";
  if (note) note.textContent = preset.note;
}

function providerModelCell(p) {
  const declared = splitProviderModels(p.models);
  const h = (S.providerHealth || {})[String(p.id)] || {};
  const stale = Array.isArray(h.stale_models) ? h.stale_models : [];
  if (!declared.length) return `<span class="badge off" title="还没有配置任何模型，启用后也路由不到">未配置</span>`;
  const names = declared.join("、");
  const staleBadge = stale.length
    ? ` <span class="badge bad" title="上游已不再提供：${esc(stale.join("、"))}">${stale.length} 个失效</span>`
    : "";
  return `<span class="mono" style="font-size:12px" title="${esc(names)}">${declared.length} 个</span>${staleBadge}`;
}

async function loadProviders() {
  renderProviderPresets();
  initProviderModelPicker();
  const d = await api("/api/admin/providers");
  S.providers = d.items;
  $("providerRows").innerHTML = d.items.length ? d.items.map((p) => `<tr>
      <td><div class="name">${esc(p.name)}</div><div class="sub">${esc(p.note || p.kind)}</div></td>
      <td>${esc(p.kind)}</td><td class="mono" style="font-size:12px">${esc(p.base_url)}</td>
      <td class="mono">${esc(p.api_key_masked || "—")}</td>
      <td>${providerModelCell(p)}</td>
      <td>$${Number(p.price_in || 0).toFixed(2)} / $${Number(p.price_out || 0).toFixed(2)}</td>
      <td>${p.enabled ? `<span class="badge good">启用</span>` : `<span class="badge off">停用</span>`}${providerHealthBadge(p.id)}</td>
      <td class="right"><div class="row-actions provider-actions">
        <button class="btn small${p.enabled ? "" : " primary"}" data-ptoggle="${p.id}"
          title="${p.enabled ? "停用后不再参与路由和云端补强，配置与 Key 保留" : "重新启用，恢复参与路由和云端补强"}">${p.enabled ? "停用" : "启用"}</button>
        <button class="btn small" data-pmedit="${p.id}" title="查看并修改这个供应商的模型清单">模型</button>
        <button class="btn small" data-ptest="${p.id}">测试</button>
        <button class="btn small" data-pdel="${p.id}">删除</button>
      </div></td></tr>`).join("")
    : `<tr><td colspan="8" style="color:var(--muted)">还没有接入第三方供应商，默认走本地模型</td></tr>`;
}

function providerHealthBadge(id) {
  const h = (S.providerHealth || {})[String(id)];
  if (!h) return "";
  if (h.state === "disabled") return ` <span class="badge off">未探测</span>`;
  return h.ok
    ? ` <span class="badge good" title="${esc(String(h.models || 0))} 个模型 · ${esc(String(h.ms || 0))}ms">健康 ${esc(String(h.ms || 0))}ms</span>`
    : ` <span class="badge bad" title="${esc(h.detail || "无法连接")}">不可达</span>`;
}

async function probeProviders() {
  const btn = $("providerProbe");
  if (btn) { btn.disabled = true; btn.textContent = "探测中…"; }
  $("providerHealthSum").textContent = "正在并发探测全部启用的供应商…";
  try {
    const r = await api("/api/admin/providers/health");
    S.providerHealth = {};
    for (const it of r.items || []) S.providerHealth[String(it.id)] = it;
    const s = r.summary || {};
    $("providerHealthSum").textContent = s.enabled
      ? `${s.enabled} 个启用 · 健康 ${s.ok} / 失败 ${s.fail} · 平均 ${s.avg_ms}ms${s.stale ? ` · ${s.stale} 个模型名已失效` : ""}`
      : "没有启用的供应商";
    await loadProviders();
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "全部探测"; }
  }
}

async function testProvider(id) {
  const r = await api(`/api/admin/providers/${id}/test`, { method: "POST" });
  S.providerHealth = S.providerHealth || {};
  S.providerHealth[String(id)] = {
    id, ok: !!r.ok, state: r.ok ? "ok" : "fail", ms: r.ms || 0,
    models: (r.models || []).length, detail: r.detail || "",
  };
  await loadProviders();
  uiToast(r.ok ? `连通，${r.ms}ms，发现 ${(r.models || []).length} 个模型` : `失败 ${r.status || "?"}：${r.detail || "无法连接"}`);
}

/* ------------------------------------------------- 供应商模型清单弹窗 */
/* 用途：让用户看得见「这个供应商配了哪些模型」、并能按上游真实列表改。
 * 原则：不自动替换模型名。探测只拉清单，勾选与保存都由人点。 */
let PM = null; // { id, name, selected:Set, upstream:[], probed, probing }

function ensureProviderModelsModal() {
  if ($("provModelModal")) return;
  const box = document.createElement("div");
  box.className = "db-modal";
  box.id = "provModelModal";
  box.hidden = true;
  box.innerHTML = `
    <div class="db-modal-card pm-card">
      <div class="db-modal-head">
        <div>
          <h2 id="provModelTitle">模型清单</h2>
          <span class="hint" id="provModelSub"></span>
        </div>
        <button class="btn small" id="provModelClose" type="button">关闭</button>
      </div>
      <div class="db-modal-body" id="provModelBody"></div>
      <div class="db-modal-foot">
        <div class="db-modal-right">
          <button class="btn" id="provModelCancel" type="button">取消</button>
          <button class="btn primary" id="provModelSave" type="button">保存模型清单</button>
        </div>
      </div>
      <div class="db-form-status" id="provModelStatus"></div>
    </div>`;
  document.body.appendChild(box);
  box.addEventListener("click", (ev) => {
    if (ev.target.id === "provModelModal") closeProviderModels();
  });
  box.addEventListener("change", (ev) => {
    const opt = ev.target.closest("input[data-pmopt]");
    if (!opt) return;
    toggleProviderModel(opt.dataset.pmopt, opt.checked);
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && box.hidden === false) {
      ev.preventDefault();
      closeProviderModels();
    }
  }, true);
  box.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && ev.target.id === "provModelCustom" && !ev.isComposing) {
      ev.preventDefault();
      addProviderModelToSelection();
    }
  });
}

function renderProviderModelsDialog() {
  if (!PM || !$("provModelBody")) return;
  $("provModelTitle").textContent = `模型清单 · ${PM.name}`;
  const h = (S.providerHealth || {})[String(PM.id)] || {};
  $("provModelSub").textContent = PM.probed
    ? `上游返回 ${PM.upstream.length} 个模型${PM.probing ? "（正在刷新…）" : ""}`
    : (h.ok ? `上次探测 ${h.ms}ms · 上游 ${h.models} 个模型，还没拉取名单` : "还没探测过上游；点「拉取上游可用模型」拿真实名单");
  const selected = [...PM.selected];
  const upstreamSet = new Set(PM.upstream);
  const chips = selected.map((m) => {
    const bad = PM.probed && !upstreamSet.has(m);
    return `<span class="pm-chip${bad ? " bad" : ""}" title="${bad ? "上游已不再提供这个模型名" : esc(m)}">${esc(m)}
      <button type="button" class="pm-chip-x" data-pmrm="${esc(m)}" aria-label="移除 ${esc(m)}">×</button></span>`;
  }).join("");
  const stale = PM.probed ? selected.filter((m) => !upstreamSet.has(m)) : [];
  const grid = PM.upstream.length
    ? PM.upstream.map((m) => `<label class="pm-item" title="${esc(m)}">
        <input type="checkbox" data-pmopt="${esc(m)}" ${PM.selected.has(m) ? "checked" : ""}><span>${esc(m)}</span></label>`).join("")
    : `<div class="empty">${PM.probed ? "上游没有返回模型列表，可直接在下面手动添加。" : "先点「拉取上游可用模型」，别照着旧文档猜模型名。"}</div>`;
  $("provModelBody").innerHTML = `
    <div class="pm-block">
      <div class="pm-head">
        <b>这个供应商配了 <span class="hint" id="pmSelCount">${selected.length} 个</span></b>
        <button class="btn small" type="button" data-pmprobe="1" ${PM.probing ? "disabled" : ""}>${PM.probing ? "正在拉取…" : "拉取上游可用模型"}</button>
      </div>
      <div class="pm-chips">${chips || `<span class="hint">还没有模型。勾选下面的上游模型，或手动添加。</span>`}</div>
      ${stale.length ? `<div class="pm-warn">有 ${stale.length} 个模型名上游已经不提供了（${esc(stale.join("、"))}）。保存前建议去掉，否则发过去只会报错。</div>` : ""}
    </div>
    <div class="pm-block">
      <div class="pm-head">
        <b>上游可用 <span class="hint">${PM.upstream.length ? PM.upstream.length + " 个" : "未拉取"}</span></b>
        <div class="row-actions">
          <button class="btn small ghost" type="button" data-pmall="1">全选</button>
          <button class="btn small ghost" type="button" data-pmnone="1">清空</button>
        </div>
      </div>
      <div class="pm-grid">${grid}</div>
      <div class="provider-model-add">
        <input id="provModelCustom" placeholder="上游没列出来的模型名，输入后回车添加">
        <button class="btn small" type="button" data-pmadd="1">添加</button>
      </div>
    </div>`;
}

function openProviderModels(id) {
  const p = (S.providers || []).find((x) => String(x.id) === String(id));
  if (!p) return;
  ensureProviderModelsModal();
  PM = { id: p.id, name: p.name, selected: new Set(splitProviderModels(p.models)),
         upstream: [], probed: false, probing: false };
  $("provModelStatus").textContent = "";
  $("provModelModal").hidden = false;
  renderProviderModelsDialog();
}

function closeProviderModels() {
  PM = null;
  if ($("provModelModal")) $("provModelModal").hidden = true;
}

async function probeProviderModels() {
  if (!PM || PM.probing) return;
  PM.probing = true;
  renderProviderModelsDialog();
  $("provModelStatus").textContent = "正在向上游要模型列表…";
  try {
    const r = await api(`/api/admin/providers/${PM.id}/test`, { method: "POST" });
    PM.probing = false;
    PM.probed = true;
    PM.upstream = Array.isArray(r.models) ? r.models.slice() : [];
    S.providerHealth = S.providerHealth || {};
    S.providerHealth[String(PM.id)] = {
      id: PM.id, ok: !!r.ok, state: r.ok ? "ok" : "fail", ms: r.ms || 0,
      models: PM.upstream.length, detail: r.detail || "",
      declared_models: [...PM.selected],
      stale_models: r.ok ? [...PM.selected].filter((m) => !PM.upstream.includes(m)) : [],
    };
    renderProviderModelsDialog();
    $("provModelStatus").textContent = r.ok
      ? `已拉取：上游 ${PM.upstream.length} 个模型；不在这个列表里的已标红。`
      : `拉取失败（${r.status || "?"}）：${r.detail || "无法连接"}；也可手动填写模型名。`;
  } catch (e) {
    PM.probing = false;
    renderProviderModelsDialog();
    $("provModelStatus").textContent = "拉取失败：" + e.message;
  }
}

function toggleProviderModel(name, checked) {
  if (!PM) return;
  if (checked) PM.selected.add(name); else PM.selected.delete(name);
  renderProviderModelsDialog();
}

function setAllProviderModels(all) {
  if (!PM) return;
  if (all) PM.upstream.forEach((m) => PM.selected.add(m));
  else PM.selected.clear();
  renderProviderModelsDialog();
}

function removeProviderModel(name) {
  if (!PM) return;
  PM.selected.delete(name);
  renderProviderModelsDialog();
}

function addProviderModelToSelection() {
  if (!PM) return;
  const input = $("provModelCustom");
  const names = splitProviderModels(input ? input.value : "");
  if (!names.length) return;
  names.forEach((m) => PM.selected.add(m));
  renderProviderModelsDialog();
  const next = $("provModelCustom");
  if (next) next.focus();
}

async function saveProviderModels() {
  if (!PM) return;
  const name = PM.name;
  const models = [...PM.selected].join(",");
  const btn = $("provModelSave");
  btn.disabled = true;
  $("provModelStatus").textContent = "正在保存…";
  try {
    await api(`/api/admin/providers/${PM.id}`, {
      method: "PATCH", body: JSON.stringify({ models }),
    });
    closeProviderModels();
    await loadProviders();
    uiToast(`已更新 ${name} 的模型清单（${models ? models.split(",").length : 0} 个）`, "good");
  } catch (e) {
    $("provModelStatus").textContent = "保存失败：" + e.message;
  } finally {
    btn.disabled = false;
  }
}

/* ---------------------------------------------------------------- 云端补强 */
function renderAssistLogs(logs) {
  const body = $("assistLogRows");
  if (!body) return;
  body.innerHTML = (logs && logs.length) ? logs.map((r) => {
    const t = r.created_at ? new Date(Number(r.created_at) * 1000).toLocaleString("zh-CN", { hour12: false }) : "—";
    const tok = `${Number(r.tokens_in || 0)} / ${Number(r.tokens_out || 0)}`;
    return `<tr>
      <td class="mono" style="font-size:12px">${esc(t)}</td>
      <td>${esc(r.provider || "")}<div class="sub">${esc(r.model || "")}</div></td>
      <td>${esc(r.reason || "")}${r.error ? `<div class="sub" style="color:#c0392b">${esc(r.error)}</div>` : ""}</td>
      <td class="mono">${tok}</td><td class="mono">${Number(r.latency_ms || 0)}ms</td>
      <td>${r.status === "ok" ? `<span class="badge good">成功</span>` : `<span class="badge off">${esc(r.status || "失败")}</span>`}</td>
    </tr>`;
  }).join("") : `<tr><td colspan="6" class="hint">暂无补强记录</td></tr>`;
}

function assistModels(provider) {
  return String(provider && provider.models || "")
    .split(",").map((x) => x.trim()).filter(Boolean);
}

function syncAssistModelOptions(fillFirst) {
  const sel = $("asProvider");
  const input = $("asModel");
  const list = $("asModelList");
  if (!sel || !input || !list) return;
  const pid = Number(sel.value || 0);
  const provider = ((S.assist && S.assist.providers) || [])
    .find((p) => Number(p.id) === pid);
  const models = assistModels(provider);
  list.innerHTML = models.map((m) => `<option value="${esc(m)}"></option>`).join("");
  if (fillFirst) input.value = pid ? (models[0] || "") : "";
  input.placeholder = pid
    ? (models.length ? `留空=用 ${provider.name} 的第一个模型` : "这个供应商还没填模型，可以手动填")
    : "留空=自动目标里的第一个模型";
}

async function loadAssist() {
  const d = await api("/api/admin/assist");
  S.assist = d;
  const sel = $("asProvider");
  if (sel) {
    const cur = String(d.provider_id || 0);
    const auto = (cur === "0" && d.active)
      ? `自动选择（当前：${d.active_provider} · ${d.active_model}；默认豆包，也可手动切换）`
      : (d.providers || []).length
        ? "自动选择（默认豆包，也可选下方其他供应商）"
        : "自动选择（默认豆包；先在上方添加其他供应商）";
    sel.innerHTML = `<option value="0">${esc(auto)}</option>` +
      (d.providers || []).map((p) =>
        `<option value="${p.id}"${p.enabled ? "" : " disabled"}>${esc(p.name)}`
        + `${p.enabled ? "" : "（已停用）"} · ${esc(String(p.models || "未填模型").slice(0, 40))}</option>`
      ).join("");
    sel.value = [...sel.options].some((o) => o.value === cur && !o.disabled) ? cur : "0";
  }
  $("asEnabled").checked = !!d.enabled;
  $("asModel").value = d.model || "";
  syncAssistModelOptions(false);
  $("asThreshold").value = Number(d.auto_threshold || 0);
  $("asDaily").value = Number(d.daily_tokens || 0);
  $("asSensitive").value = d.sensitive_words || "";
  $("asAttach").checked = !!d.allow_attachments;
  $("asOpen").checked = !!d.open_to_all;
  const usage = d.usage || {};
  $("asUsage").textContent = `今日用量：${Number(usage.requests || 0)} 次 / ${Number(usage.tokens || 0)} tokens`
    + (d.daily_tokens ? `（预算 ${Number(d.daily_tokens)}）` : "（不限预算）");
  $("assistState").textContent = d.active
    ? `${Number(d.provider_id || 0) ? "当前补强目标" : "自动补强目标"}：${d.active_provider} · ${d.active_model}；复杂任务与本地失败会自动升级`
    : "还没有可用的补强目标：在上面的供应商表单添加豆包、DeepSeek 或任意 OpenAI 兼容云端供应商并启用，再回这里选择供应商与模型";
  $("assistState").className = "hint" + (d.active ? " ok" : " warn");
  renderAssistLogs(d.logs || []);
  if (!$("saveAssist").dataset.ready) {
    $("saveAssist").dataset.ready = "1";
    $("saveAssist").addEventListener("click", saveAssist);
    $("refreshAssist").addEventListener("click", () => loadAssist().catch((e) => uiToast(e.message, true)));
    $("asProvider").addEventListener("change", () => syncAssistModelOptions(true));
  }
}

async function saveAssist() {
  const pid = Number($("asProvider").value || 0);
  const body = {
    enabled: $("asEnabled").checked,
    provider_id: pid,
    model: $("asModel").value.trim(),
    auto_threshold: Number($("asThreshold").value || 0),
    daily_tokens: Number($("asDaily").value || 0),
    allow_attachments: $("asAttach").checked,
    open_to_all: $("asOpen").checked,
    sensitive_words: $("asSensitive").value.trim(),
  };
  try {
    const r = await api("/api/admin/assist", { method: "PUT", body: JSON.stringify(body) });
    uiToast(r.active
      ? `已保存，${pid ? "当前" : "自动"}补强目标：${r.active_provider} · ${r.active_model}`
      : "已保存，但还没有可用的补强目标");
    await loadAssist();
  } catch (e) {
    uiToast(e.message, true);
  }
}

/* ---------------------------------------------------------------- 路由 */

function routeProviderName(providerId, strategy) {
  if (!providerId) return strategy === "cloud_first" ? "云端自动（未绑定）" : "本地 / 不绑定";
  const p = (S.routeProviders || []).find((x) => Number(x.id) === Number(providerId));
  return p ? p.name : `#${providerId}`;
}

function routeCloudModels(provider) {
  return String(provider && provider.models || "")
    .split(",").map((x) => x.trim()).filter(Boolean);
}

function renderRouteProviderOptions() {
  const select = $("rtProvider");
  if (!select) return;
  const current = select.value || "local";
  const locals = S.routeModels || [];
  const providers = S.routeProviders || [];
  const localText = locals.length ? ` · ${locals.length} 个文字/代码模型` : "";
  let html = `<optgroup label="本地">`;
  html += `<option value="local">本地部署（Ollama / llama.cpp）${esc(localText)}</option></optgroup>`;
  if (providers.length) {
    html += `<optgroup label="云端供应商">`;
    for (const p of providers) {
      const models = routeCloudModels(p);
      const suffix = models.length ? ` · ${models.length} 个模型` : " · 未填模型";
      html += `<option value="${p.id}">${esc(p.name)}${esc(suffix)}</option>`;
    }
    html += `</optgroup>`;
  } else {
    html += `<optgroup label="云端供应商"><option value="" disabled>还没有接入云端供应商</option></optgroup>`;
  }
  select.innerHTML = html;
  const exists = [...select.options].some((o) => o.value === current);
  select.value = exists ? current : "local";
}

async function loadRouteOptions() {
  try {
    const [models, providers] = await Promise.all([api("/api/models"), api("/api/admin/providers")]);
    const items = models.items || [];
    S.routeModels = items.filter((m) => m.installable && ["text", "code"].includes(m.category || "text"));
    S.routeLocalEnabled = models.local_enabled !== false;
    S.routeDefaultModel = String(models.default_model || "").trim();
    S.routeProviders = providers.items || [];
    renderRouteProviderOptions();
    renderRouteModelPicker();
  } catch (e) {
    $("rtMapHint").className = "hint form-note warn";
    $("rtMapHint").textContent = "读取供应商失败：" + e.message;
  }
}

function routeMapChips(raw) {
  let map = {};
  try { map = JSON.parse(raw || "{}") || {}; } catch (e) { map = {}; }
  const parts = Object.entries(map).map(([key, value]) => {
    const label = String(key) === String(value) ? String(value) : `${key} → ${value}`;
    return `<span class="model-pill" title="${esc(key)}">${esc(label)}</span>`;
  });
  return parts.length ? parts.join("") : `<span class="sub">未设置</span>`;
}

let routeModelBound = false;

function bindRouteModelPicker() {
  if (routeModelBound) return;
  routeModelBound = true;
  const box = $("rtModelChecks");
  if (!box) return;
  box.addEventListener("change", (ev) => {
    if (ev.target.matches('input[type="checkbox"]')) syncRouteModelValue();
  });
  $("rtModelAll").addEventListener("click", () => {
    box.querySelectorAll('input[type="checkbox"]').forEach((x) => { x.checked = true; });
    syncRouteModelValue();
  });
  $("rtModelNone").addEventListener("click", () => {
    box.querySelectorAll('input[type="checkbox"]').forEach((x) => { x.checked = false; });
    syncRouteModelValue();
  });
}

function syncRouteModelValue() {
  const picked = Array.from(document.querySelectorAll("#rtModelChecks input[type=checkbox]:checked"))
    .map((x) => x.value);
  const mapping = {};
  if (picked.length) {
    const primary = picked[0];
    if (S.routeDefaultModel) mapping[S.routeDefaultModel] = primary;
    picked.forEach((m) => { mapping[m] = m; });
  }
  if ($("rtMap")) $("rtMap").value = JSON.stringify(mapping);
  if ($("rtModelCount")) $("rtModelCount").textContent = `已选 ${picked.length} 个`;
  const provider = (S.routeProviders || []).find((p) => String(p.id) === String($("rtProvider").value));
  if (!provider) return;
  $("rtMapHint").className = "hint form-note " + (picked.length ? "ok" : "warn");
  if (!picked.length) {
    $("rtMapHint").textContent = `请至少勾选一个 ${provider.name} 的云端模型。`;
    return;
  }
  $("rtMapHint").textContent = `已选 ${picked.length} 个模型；自动转发默认用 ${picked[0]}。`;
}

function renderRouteModelPicker() {
  const field = $("rtModelField");
  const select = $("rtProvider");
  if (!field || !select) return;
  bindRouteModelPicker();
  const pid = String(select.value || "local");
  const provider = (S.routeProviders || []).find((p) => String(p.id) === pid);
  if (!provider) {
    field.hidden = true;
    if ($("rtMap")) $("rtMap").value = "{}";
    $("rtMapHint").className = "hint form-note";
    $("rtMapHint").textContent = "已选择本地部署，不需要选择云端模型；需要云端时再选供应商。";
    return;
  }
  const models = routeCloudModels(provider);
  field.hidden = false;
  $("rtModelChecks").innerHTML = models.length ? models.map((m, i) => `
    <label title="${esc(m)}"><input type="checkbox" value="${esc(m)}" ${i === 0 ? "checked" : ""}>
      <span>${esc(m)}</span></label>`).join("")
    : `<div class="empty">${esc(provider.name)} 还没有保存模型，请先到“供应商”页勾选模型并保存。</div>`;
  syncRouteModelValue();
}

async function loadRoutes() {
  await loadRouteOptions();
  const d = await api("/api/admin/routes");
  S.routes = d.items || [];
  $("routeRows").innerHTML = d.items.length ? d.items.map((r) => `<tr>
      <td><div class="name">${esc(r.name)}</div><div class="sub">${esc(r.note || "")}</div></td>
      <td><span class="badge ok">${esc(r.strategy)}</span></td>
      <td><span class="badge ${r.provider_id ? "good" : "off"}">${esc(routeProviderName(r.provider_id, r.strategy))}</span></td>
      <td>${routeMapChips(r.model_map)}</td>
      <td>${r.enabled ? `<span class="badge good">启用</span>` : `<span class="badge off">停用</span>`}</td>
      <td class="right"><button class="btn small" data-rtdel="${r.id}">删除</button></td></tr>`).join("")
    : `<tr><td colspan="6" style="color:var(--muted)">还没有路由策略，当前默认 local_first</td></tr>`;
}


/* ---------------------------------------------------------------- 智能路由 */
function smartTagsHtml(tags) {
  const list = Array.isArray(tags) ? tags : [];
  return list.map((t) => `<span class="smart-tag">${esc(t)}</span>`).join("");
}

function renderSmartCandidates(items) {
  const box = $("smartCandidates");
  if (!box) return;
  if (!items.length) {
    box.innerHTML = `<div class="empty">还没有可用模型。先到「模型仓库」或「模型供应商」页接入至少一个模型。</div>`;
    return;
  }
  box.innerHTML = items.map((c) => `
    <article class="smart-candidate ${c.kind === "provider" ? "cloud" : "local"}">
      <div class="smart-candidate-head">
        <b title="${esc(c.model)}">${esc(c.model)}</b>
        <span class="badge ${c.kind === "provider" ? "ok" : "good"}">${esc(c.source || c.provider)}</span>
      </div>
      <div class="smart-tags">${smartTagsHtml(c.tag_labels) || `<span class="smart-tag muted">通用</span>`}</div>
      <div class="smart-candidate-meta">
        <span>上下文：${c.tags.context_tokens ? `${Math.round(c.tags.context_tokens / 1024)}K` : "未标注"}</span>
        <span>参数：${c.tags.params_b ? `${c.tags.params_b}B` : "未标注"}</span>
      </div>
    </article>`).join("");
}

function renderSmartRecent(items) {
  const box = $("smartLogRows");
  if (!box) return;
  if (!items.length) {
    box.innerHTML = `<tr><td colspan="6" class="hint">还没有智能路由记录。开启总开关并发一条消息后，这里会出现选择理由。</td></tr>`;
    return;
  }
  box.innerHTML = items.map((r) => `<tr>
    <td class="nowrap">${fmtTime(r.time)}</td>
    <td title="${esc(r.prompt)}">${esc(r.prompt || "—")}</td>
    <td><span class="badge ok">${esc(r.intent)}</span>${r.switched ? `<div class="smart-switch-flag">已切换备用</div>` : ""}</td>
    <td><div class="name">${esc(r.model || "—")}</div><div class="sub">${esc(r.provider || "")}</div></td>
    <td title="${esc(r.reason)}">${esc((r.signals || []).slice(0, 2).join("；") || r.reason || "—")}</td>
    <td><span class="badge ${r.status === "ok" ? "good" : "off"}">${r.status === "ok" ? "成功" : esc(r.status)}</span></td>
  </tr>`).join("");
}

function renderSmartState(enabled) {
  const badge = $("smartStateBadge");
  const note = $("smartSwitchNote");
  if (badge) {
    badge.className = "badge " + (enabled ? "good" : "off");
    badge.textContent = enabled ? "已开启" : "未开启";
  }
  if (note) {
    note.textContent = enabled
      ? "已开启：新请求会按输入自动选模型；关闭后立即恢复原来的模型选择。"
      : "默认关闭。先看下面的模型标签和试算结果，确认没问题再开启。";
    note.className = "smart-master-note " + (enabled ? "on" : "");
  }
}

async function loadSmartRoute() {
  const d = await api("/api/admin/smart-routing");
  S.smartRoute = d;
  const enabled = !!d.enabled;
  if ($("smartEnabled")) $("smartEnabled").checked = enabled;
  renderSmartState(enabled);
  const stats = d.stats || {};
  $("smartStats").innerHTML = [
    ["可用模型", stats.total || 0],
    ["本地", stats.local || 0],
    ["云端", stats.cloud || 0],
    ["视觉", stats.vision || 0],
    ["代码", stats.code || 0],
  ].map(([k, v]) => `<span><b>${v}</b>${k}</span>`).join("");
  renderSmartCandidates(d.candidates || []);
  renderSmartRecent(d.recent || []);
}

async function setSmartRouting(enabled) {
  const before = !!($("smartEnabled") && !$("smartEnabled").checked);
  renderSmartState(enabled);
  try {
    await api("/api/admin/smart-routing", { method: "PUT", body: { enabled } });
    uiToast(enabled ? "智能路由已开启" : "智能路由已关闭");
    await loadSmartRoute();
  } catch (e) {
    if ($("smartEnabled")) $("smartEnabled").checked = !enabled;
    renderSmartState(!enabled);
    uiToast(e.message);
  }
}

async function runSmartPreview() {
  const text = ($("smartPreviewText").value || "").trim();
  if (!text) { uiToast("先填一段要试算的问题"); return; }
  const btn = $("smartPreviewBtn");
  const box = $("smartPreviewResult");
  btn.disabled = true;
  box.className = "smart-preview-result";
  box.textContent = "正在试算…";
  try {
    const d = await api("/api/admin/smart-routing/preview", {
      method: "POST",
      body: {
        message: text,
        vision: !!($("smartPreviewVision") && $("smartPreviewVision").checked),
      },
    });
    const p = d.primary;
    if (!p) {
      box.className = "smart-preview-result warn";
      box.textContent = "这次没有可选的模型：可能没有视觉模型，或当前账号没有可用模型。";
      return;
    }
    const fb = (d.fallbacks || []).map((x) => esc(x.model)).join("、") || "无";
    box.className = "smart-preview-result";
    box.innerHTML = `
      <div class="smart-preview-intent"><b>${esc(d.intent_label || d.intent)}</b>
        <span>${esc((d.signals || []).join("；"))}</span></div>
      <div class="smart-preview-pick">
        <div><span>主模型</span><b>${esc(p.model)}</b><small>${esc(p.source || p.provider)} · ${esc((p.tag_labels || []).join(" / ") || "通用")}</small></div>
        <div><span>备用</span><b>${fb}</b><small>主模型首包失败时按顺序尝试</small></div>
      </div>`;
  } catch (e) {
    box.className = "smart-preview-result warn";
    box.textContent = "试算失败：" + e.message;
  } finally {
    btn.disabled = false;
  }
}



/* 运行看板：时间范围切换与手动刷新 */
const dashDaysSel = $("dashDays");
if (dashDaysSel) dashDaysSel.addEventListener("change", () => loadDashboard().catch((e) => uiToast(e.message, "bad")));
const dashRefreshBtn = $("refreshDashboard");
if (dashRefreshBtn) dashRefreshBtn.addEventListener("click", () => loadDashboard().catch((e) => uiToast(e.message, "bad")));

/* ---- ESM 兼容桥：迁移期把其它脚本还要按老名字调用的符号挂回 window ---- */
Object.assign(window, { applyProviderPreset, clearProviderModelPicker, loadAssist, loadFeedback, loadOverview, loadProviders, loadRequestDetail, loadRequests, loadRoutes, loadSmartRoute, probeProviders, renderRouteModelPicker, runSmartPreview, setSmartRouting, testProvider,
  openProviderModels, closeProviderModels, probeProviderModels, saveProviderModels, toggleProviderModel, setAllProviderModels, removeProviderModel, addProviderModelToSelection });

export { PROVIDER_PRESETS, addProviderModel, addProviderModelToSelection, agentCell, applyProviderPreset, assistModels, bindProviderModelPicker, bindRouteModelPicker, clearProviderModelPicker, closeProviderModels, dashDaysSel, dashRefreshBtn, ensureProviderModelsModal, initProviderModelPicker, loadAssist, loadDashboard, loadFeedback, loadOverview, loadProviders, loadRequestDetail, loadRequests, loadRouteOptions, loadRoutes, loadSmartRoute, loadTraceTimeline, openProviderModels, parseSpanAttrs, probeProviderModels, probeProviders, providerHealthBadge, providerModelCell, providerModelOptions, providerModelSelected, removeProviderModel, renderAssistLogs, renderProviderModelPicker, renderProviderModelsDialog, renderProviderPresets, renderRouteModelPicker, renderRouteProviderOptions, renderSmartCandidates, renderSmartRecent, renderSmartState, routeCloudModels, routeMapChips, routeModelBound, routeProviderName, runSmartPreview, saveAssist, saveProviderModels, setAllProviderModels, setSmartRouting, smartTagsHtml, splitProviderModels, syncAssistModelOptions, syncProviderModelValue, syncRouteModelValue, testProvider, toggleProviderModel, toolLabel };
