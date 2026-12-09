/* 控制台 · 性能监控：CPU / 内存 / 每块显卡的实时曲线，读不到的数字明确标注不可用 */
import { api } from "../shared/api.js";
import { $, esc, uiToast } from "../shared/dom.js";
import { translate } from "../shared/i18n.js";

const S = { snap: null, series: null, range: "1m", timer: null, loading: false, caps: null, self: null };

const RANGE_LABEL = { "1m": "1 分钟", "5m": "5 分钟", "1h": "1 小时", "24h": "24 小时", "7d": "7 天" };
const STATUS_LABEL = {
  ok: "正常",
  unsupported: "设备不支持",
  permission_denied: "无权限",
  stale: "数据过期",
  unavailable: "不可用",
};
const PROVIDER_LABEL = { nvml: "NVIDIA 驱动", dxgi: "DXGI 显存预算", psutil: "系统采集", acpi: "ACPI 温度" };

function num(v, digits = 1) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "—";
  return Number(v).toFixed(digits);
}

function leafText(leaf, unit = "", digits = 1) {
  if (!leaf) return "—";
  if (leaf.v === null || leaf.v === undefined) return STATUS_LABEL[leaf.st] || "不可用";
  return `${num(leaf.v, digits)}${unit}`;
}

function diskPct(disk, raw = false) {
  const used = disk && disk.used && disk.used.v;
  const total = disk && disk.total && disk.total.v;
  if (!used || !total) return raw ? 0 : "—";
  const pct = (used / total) * 100;
  return raw ? pct : `${num(pct, 1)} %（${num(used, 0)} / ${num(total, 0)} GB）`;
}

function bar(percent, tone = "") {
  const p = Math.max(0, Math.min(100, Number(percent) || 0));
  return `<div class="perf-bar"><span class="${tone}" style="width:${p.toFixed(1)}%"></span></div>`;
}

function selfText() {
  const s = S.self;
  if (!s) return "—";
  const cpu = s.cpu === null || s.cpu === undefined ? "—" : `${s.cpu.toFixed(1)} %`;
  const mem = s.private_mb === null || s.private_mb === undefined ? "—" : `${num(s.private_mb, 0)} MB`;
  return `${cpu} · ${mem}`;
}

function providerChips() {
  const p = (S.snap && S.snap.providers) || {};
  return ["psutil", "nvml", "dxgi", "acpi"].map((key) => {
    const item = p[key] || {};
    const ok = item.status === "ok";
    const title = item.error ? esc(item.error) : esc(PROVIDER_LABEL[key] || key);
    return `<span class="badge ${ok ? "good" : "warn"}" title="${title}">
      <span>${esc(PROVIDER_LABEL[key] || key)}</span><span>·</span><span>${esc(STATUS_LABEL[item.status] || item.status || "未知状态")}</span></span>`;
  }).join(" ");
}

function cpuBlock() {
  const snap = S.snap || {};
  const cpu = snap.cpu || {};
  const mem = snap.mem || {};
  const io = snap.io || {};
  const disk = snap.disk || {};
  return `<section class="perf-card">
    <div class="perf-card-head"><h3>整机</h3><span class="hint">采样间隔随前后台自动切换，前台更密</span></div>
    <div class="perf-grid">
      <div class="perf-metric"><span>CPU 占用</span><b>${leafText(cpu.usage, " %")}</b>${bar(cpu.usage && cpu.usage.v)}</div>
      <div class="perf-metric"><span>CPU 温度</span><b>${leafText(cpu.temp, " °C")}</b><em class="hint">${esc(cpu.temp && cpu.temp.st === "ok" ? (cpu.temp.src === "acpi" ? "ACPI 热区，主板/机箱附近，不是核心温度" : "") : "驱动或权限不提供温度传感器")}</em></div>
      <div class="perf-metric"><span>内存占用</span><b>${leafText(mem.percent, " %")}</b>${bar(mem.percent && mem.percent.v)}</div>
      <div class="perf-metric"><span>内存已用</span><b>${leafText(mem.used, " GB")}</b></div>
      <div class="perf-metric"><span>网络下行</span><b>${leafText(io.net_rx, " MB/s", 2)}</b></div>
      <div class="perf-metric"><span>网络上行</span><b>${leafText(io.net_tx, " MB/s", 2)}</b></div>
      <div class="perf-metric"><span>磁盘读</span><b>${leafText(io.disk_read, " MB/s", 2)}</b></div>
      <div class="perf-metric"><span>磁盘写</span><b>${leafText(io.disk_write, " MB/s", 2)}</b></div>
      <div class="perf-metric"><span>磁盘容量</span><b>${diskPct(disk)}</b>${bar(diskPct(disk, true))}</div>
      <div class="perf-metric"><span>工作台自身</span><b>${selfText()}</b></div>
    </div>
  </section>`;
}

function gpuBlock(gpu) {
  const f = gpu.fields || {};
  const dxgi = gpu.dxgi || {};
  const used = f.mem_used && f.mem_used.v;
  const total = f.mem_total && f.mem_total.v;
  const pct = used && total ? (used / total) * 100 : 0;
  const dxgiNote = dxgi.budget && dxgi.budget.v === null
    ? `<em class="hint">${esc(dxgi.budget.error || "这张显卡或驱动不提供 WDDM 2.0 显存预算（老卡常见），不是工作台故障；模型仓库页按估算值显示")}</em>` : "";
  return `<section class="perf-card">
    <div class="perf-card-head">
      <h3><span>显卡</span><span>${gpu.index}</span><span>·</span><span>${esc(gpu.name || "未命名")}</span></h3>
      <span class="hint">NVML</span>
    </div>
    <div class="perf-grid">
      <div class="perf-metric"><span>利用率</span><b>${leafText(f.util, " %")}</b>${bar(f.util && f.util.v)}</div>
      <div class="perf-metric"><span>显存</span><b>${used && total ? `${num(used, 0)} / ${num(total, 0)} MB` : "—"}</b>${bar(pct, "good")}</div>
      <div class="perf-metric"><span>温度</span><b>${leafText(f.temp, " °C")}</b></div>
      <div class="perf-metric"><span>风扇</span><b>${leafText(f.fan, " %")}</b></div>
      <div class="perf-metric"><span>核心频率</span><b>${leafText(f.clock_core, " MHz")}</b></div>
      <div class="perf-metric"><span>显存频率</span><b>${leafText(f.clock_mem, " MHz")}</b></div>
      <div class="perf-metric"><span>功耗</span><b>${leafText(f.power, " W")}</b></div>
      <div class="perf-metric"><span>系统共享显存上限</span><b>${leafText(dxgi.shared_total, " MB")}</b></div>
      <div class="perf-metric"><span>独占显存</span><b>${leafText(dxgi.dedicated_total, " MB")}</b></div>
    </div>
    ${dxgiNote}
  </section>`;
}

function drawChart() {
  const canvas = $("perfChart");
  const data = S.series;
  if (!canvas || !data) return;
  const ctx = canvas.getContext("2d");
  const ratio = window.devicePixelRatio || 1;
  const width = canvas.clientWidth || 640;
  const height = 220;
  canvas.width = width * ratio;
  canvas.height = height * ratio;
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, width, height);
  ctx.strokeStyle = "rgba(127,127,127,.25)";
  ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i += 1) {
    const y = 10 + (height - 30) * (i / 4);
    ctx.beginPath();
    ctx.moveTo(34, y);
    ctx.lineTo(width - 8, y);
    ctx.stroke();
    ctx.fillStyle = "rgba(127,127,127,.75)";
    ctx.font = "11px system-ui";
    ctx.fillText(String(100 - i * 25), 6, y + 4);
  }
  const keys = Object.keys(data.series || {});
  if (!keys.length) {
    ctx.fillStyle = "rgba(127,127,127,.8)";
    ctx.fillText("还没有曲线数据", 40, height / 2);
    return;
  }
  let minTs = Infinity;
  let maxTs = -Infinity;
  keys.forEach((k) => (data.series[k].points || []).forEach((p) => {
    minTs = Math.min(minTs, p[0]);
    maxTs = Math.max(maxTs, p[0]);
  }));
  if (!Number.isFinite(minTs) || maxTs <= minTs) return;
  const palette = ["#4f7cff", "#22a06b", "#e0a03a", "#d4507a", "#7a5af8", "#00a3b5", "#c25d17"];
  keys.forEach((key, idx) => {
    const pts = data.series[key].points || [];
    if (!pts.length) return;
    ctx.strokeStyle = palette[idx % palette.length];
    ctx.lineWidth = 1.8;
    ctx.beginPath();
    pts.forEach((p, i) => {
      const x = 34 + ((p[0] - minTs) / (maxTs - minTs)) * (width - 46);
      const y = 10 + (height - 30) * (1 - Math.max(0, Math.min(100, Number(p[1]))) / 100);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();
    ctx.fillStyle = palette[idx % palette.length];
    ctx.fillRect(40 + idx * 110, 2, 8, 8);
    ctx.fillStyle = "rgba(127,127,127,.95)";
    ctx.fillText(legendLabel(key), 52 + idx * 110, 10);
  });
}

function legendLabel(key) {
  if (key === "cpu.usage") return translate("CPU 占用");
  if (key === "mem.percent") return translate("内存占用");
  const m = /^gpu\.(\d+)\.util$/.exec(key);
  if (m) return `${translate("显卡")} ${m[1]} ${translate("利用率")}`;
  return key;
}

function render() {
  const box = $("perfBody");
  if (!box) return;
  const snap = S.snap;
  if (!snap) return;
  const gpus = snap.gpus || [];
  box.innerHTML = cpuBlock() + (gpus.length ? gpus.map(gpuBlock).join("")
    : `<section class="perf-card"><div class="perf-empty">没有检测到 NVIDIA 显卡，只有整机数据。</div></section>`);
  const badge = $("perfProviders");
  if (badge) badge.innerHTML = providerChips();
  drawChart();
}

async function loadPerf(force = false) {
  if (S.loading) return;
  if (!force && document.hidden) return;
  S.loading = true;
  try {
    const snap = await api("/api/admin/telemetry/now");
    S.snap = snap;
    S.self = await api("/api/admin/telemetry/self");
    const keys = ["cpu.usage", "mem.percent"];
    (snap.gpus || []).forEach((g, i) => keys.push(`gpu.${i}.util`));
    S.series = await api(`/api/admin/telemetry/series?range=${encodeURIComponent(S.range)}&keys=${encodeURIComponent(keys.join(","))}`);
    render();
  } catch (e) {
    if (e.message !== "未登录") uiToast(e.message, "bad");
  } finally {
    S.loading = false;
  }
}

async function loadGpuPolicy() {
  const box = $("gpuModes");
  if (!box) return;
  const d = await api("/api/admin/gpu/policy");
  S.gpu = d;
  box.innerHTML = (d.modes || []).map((m) => `<button class="btn small${m.value === d.mode ? " active" : ""}"
    data-gpu-mode="${esc(m.value)}" title="${esc(m.help || "")}">${esc(m.label)}</button>`).join("")
    + `<span class="hint">${esc(d.help || "")}</span>`;
  const free = d.free || {};
  const res = d.reserved || {};
  const parts = [
    `当前：${d.label || d.mode}`,
    `显存预留 ${Math.round(Number(res.total_mb || 0))} MB（对话 ${Math.round(Number(res.chat_mb || 0))} / 创作 ${Math.round(Number(res.creation_mb || 0))}）`,
    free.mb === undefined ? "" : `可用 ${Math.round(Number(free.mb || 0))} MB`,
    free.note || "",
    d.note || "",
  ].filter(Boolean);
  $("gpuReserved").textContent = parts.join(" · ");
}

export async function loadPerfPage() {
  await loadPerf(true);
  loadGpuPolicy().catch(() => {});
  if (S.timer) clearInterval(S.timer);
  S.timer = setInterval(() => loadPerf(), 2000);
}

export function stopPerfPage() {
  if (S.timer) clearInterval(S.timer);
  S.timer = null;
}

document.addEventListener("click", (ev) => {
  const r = ev.target.closest("[data-perf-range]");
  if (r) {
    S.range = r.dataset.perfRange;
    document.querySelectorAll("[data-perf-range]").forEach((b) => b.classList.toggle("active", b.dataset.perfRange === S.range));
    loadPerf(true).catch((e) => uiToast(e.message, "bad"));
  }
  if (ev.target.closest("#perfRefresh")) loadPerf(true).catch((e) => uiToast(e.message, "bad"));
  const mode = ev.target.closest("[data-gpu-mode]");
  if (mode) {
    api("/api/admin/gpu/policy", { method: "PUT", body: JSON.stringify({ mode: mode.dataset.gpuMode }) })
      .then((d) => {
        S.gpu = d;
        uiToast("调度策略已切到「" + (d.label || d.mode) + "」");
        return loadGpuPolicy();
      })
      .catch((e) => uiToast(e.message, "bad"));
  }
});

Object.assign(window, { loadPerfPage, stopPerfPage });
export { S as PERF_STATE };
