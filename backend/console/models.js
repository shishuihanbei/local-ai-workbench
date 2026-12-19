/* 控制台 · 硬件、平台安装、模型清单与引擎、开机自启、桌面快捷方式 | 原 console.js 第 266–1033 行 */
/* ---------------------------------------------------------------- 硬件 */
/* 已迁到 ES Module：共享请求层 / DOM 工具从 shared 直接 import；其余对外符号走文件末尾的兼容桥。 */
import { api } from "./shared/api.js";
import { esc, uiToast, gb, mb, $ } from "./shared/dom.js";
import { confirmDanger } from "./shared/danger.js";
import { translate as tr } from "./shared/i18n.js";

function adviceFit(fit) {
  return ({ good: ["good", "很合适"], ok: ["ok", "可用"], warn: ["warn", "勉强"], bad: ["bad", "不建议"] })[fit]
    || ["unknown", "需确认"];
}

function cleanVersion(v) {
  return String(v || "").trim()
    .replace(/^Warning:\s*/i, "")
    .replace(/^client version is\s*/i, "version: ")
    .replace(/^ollama version is\s*/i, "version: ");
}

/* 运行时实际后端：只显示日志里能确认到的结果，拿不准不替它猜 */
function backendLabel(be) {
  return ({ cpu: "纯 CPU", vulkan: "Vulkan", cuda: "CUDA", sycl: "SYCL",
    external: "外部进程", unknown: "后端未确认" })[String(be || "unknown").toLowerCase()]
    || String(be);
}

function runtimeSuffix(srv) {
  if (!srv || !srv.backend || srv.backend === "unknown") return "";
  const label = ` · 实际：${backendLabel(srv.backend)}`;
  return srv.backend_note ? `${label} · ${esc(srv.backend_note)}` : label;
}

/* 显存预留：只在引擎真的登记过占用时才说，没登记就什么都不加 */
function reserveMbText(n) {
  const v = Number(n || 0);
  return v >= 1024 ? (v / 1024).toFixed(1) + " GB" : Math.round(v) + " MB";
}

function reserveSuffix(srv) {
  const r = srv && srv.reservation;
  if (!r || !Number(r.mb)) return "";
  const bits = [reserveMbText(r.mb)];
  if (r.device_id) bits.push(esc(r.device_id));
  if (r.note) bits.push(esc(r.note));
  return ` · 已预留 ${bits.join(" · ")}`;
}

function renderDeployAdvice(hw, platforms) {
  const box = $("deployAdviceBody");
  if (!box) return;
  const adv = hw && hw.deploy_advice;
  if (!adv) { box.innerHTML = `<div class="hint">没有拿到推荐数据，点“重新检测”再试。</div>`; return; }
  const grade = adv.grade || {};
  const plat = adv.platform || {};
  const primary = plat.primary || {};
  const models = (adv.models || {}).functions || [];
  const scene = (adv.models || {}).scene || {};
  const gcls = String(grade.level || "unknown").toLowerCase().replace(/[^a-z0-9]/g, "");
  const ollama = (platforms || []).find((p) => p.key === "ollama") || {};
  const ollamaReady = !!ollama.healthy;
  const specs = [
    scene.gpu ? `显卡 ${scene.gpu} · ${scene.vram_gb}GB` : "无独显 · CPU 推理",
    `内存 ${gb(scene.ram_gb || 0)}`,
    `模型盘剩 ${gb(scene.disk_free_gb || 0)}`,
    `CPU ${scene.cores || "—"} 线程${scene.avx2 === false ? " · 无 AVX2" : ""}`,
  ];
  const warning = (plat.warnings || []).length
    ? `<ul class="advice-warnings">${plat.warnings.map((w) => `<li>${esc(w)}</li>`).join("")}</ul>` : "";
  const alt = (plat.alternatives || []).map((x) => `
    <div class="advice-alt-row"><b>${esc(x.name)}</b><span>${esc(x.when)}</span><p>${esc(x.reason)}</p></div>`).join("");
  const modelCards = models.map((f) => {
    const [fitCls, fitLabel] = adviceFit(f.fit);
    const cpuFallback = f.fit !== "bad" && f.min_vram && Number(scene.vram_gb || 0) < f.min_vram;
    const vramText = f.min_vram
      ? (cpuFallback ? ` · 建议显存 ${f.min_vram}GB（本机走 CPU）` : ` · 显存 ${f.min_vram}GB 起`) : "";
    const pull = f.action === "ollama_pull" && f.target
      ? (ollamaReady
          ? `<button class="btn small" data-opull="${esc(f.target)}">拉取 ${esc(f.target)}</button>`
          : `<button class="btn small" disabled title="先在下方 Ollama 平台卡点“一键部署”">先部署 Ollama</button>`)
      : `<button class="btn small ghost" data-advice-models>去模型仓库页</button>`;
    const alternates = (f.alternates || []).filter((x) => x.target && x.fit !== "bad");
    return `<div class="advice-model fit-${esc(fitCls)}">
      <div class="advice-model-head"><b>${esc(f.label)}</b><span class="badge ${esc(fitCls)}">${esc(fitLabel)}</span></div>
      <div class="advice-model-target mono">${esc(f.target || "—")}</div>
      <div class="advice-model-meta">${esc(f.engine)}${f.size_gb ? ` · 约 ${f.size_gb}GB` : ""}${vramText}${!f.min_vram && f.min_ram ? ` · 内存 ${f.min_ram}GB 起` : ""}</div>
      <p>${esc(f.reason || f.why || "")}</p>
      ${alternates.length ? `<div class="advice-model-alt">备选：${alternates.map((x) => esc(x.label || x.target)).join("、")}</div>` : ""}
      <div class="advice-model-actions">${pull}</div>
    </div>`;
  }).join("");
  box.innerHTML = `
    <div class="advice-overview">
      <div class="advice-grade grade-${esc(gcls)}">
        <span class="grade-letter">${esc(grade.level || "?")}</span>
        <div><b>${esc(grade.label || "需确认")}</b><p>${esc(grade.text || "")}</p></div>
      </div>
      <div class="advice-specs">${specs.map((s) => `<span>${esc(s)}</span>`).join("")}</div>
    </div>
    <div class="advice-platform">
      <div class="advice-platform-main">
        <span class="eyebrow">默认部署平台</span>
        <h3>${esc(primary.name || "Ollama")} <span class="badge good">推荐</span></h3>
        <p>${esc(primary.reason || "")}</p>
        <div class="advice-run">
          <span>首选模型 <b>${esc(primary.model || "—")}</b></span>
          <span>量化 <b>${esc(primary.quant || "—")}</b></span>
          <span>上下文 <b>${Number(primary.context || 0).toLocaleString()} tokens</b></span>
          <span>并发 <b>${esc(primary.concurrency || "—")}</b></span>
        </div>
      </div>
      <details class="advice-alt">
        <summary>什么时候换平台<span>llama.cpp / vLLM / LM Studio</span></summary>
        ${alt}
      </details>
    </div>
    ${warning}
    <div class="advice-model-headline"><b>按全部功能推荐</b><span>已按本机显存和内存挑到能比较舒服跑的一档；备选不自动下载</span></div>
    <div class="advice-model-grid">${modelCards}</div>`;
}

function gpuKindLabel(kind) {
  return kind === "integrated" ? "核显（共享内存）" : (kind === "discrete" ? "独显" : "类型未知");
}

function memText(mb) {
  const n = Number(mb) || 0;
  if (n <= 0) return "—";
  return n >= 1024 ? `${(n / 1024).toFixed(1)}GB` : `${Math.round(n)}MB`;
}

function renderHardware(hw, platforms) {
  const devices = Array.isArray(hw.devices) ? hw.devices : [];
  const grouped = {};
  for (const d of devices) {
    const mem = d.memory || {};
    const cap = d.kind === "integrated" ? mem.non_local_budget_mb : mem.dedicated_mb;
    const key = `${d.name}|${d.kind}|${cap || 0}`;
    grouped[key] = grouped[key] || { d, cap, n: 0 };
    grouped[key].n += 1;
  }
  const gpuText = devices.length
    ? Object.values(grouped).map(({ d, cap, n }) =>
        `${d.name}${n > 1 ? ` ×${n}` : ""} · ${gpuKindLabel(d.kind)}${cap ? " · " + memText(cap) : ""}`
      ).join("；")
    : (hw.gpus && hw.gpus.length
      ? hw.gpus.map((g) => `${g.name} · ${(g.vram_mb / 1024).toFixed(0)}GB`).join("；")
      : "未检测到可用显卡（CPU 推理）");
  const disk = (hw.disks || []).map((d) => `${d.path} 剩 ${gb(d.free_gb)}`).join("；");
  const list = platforms || (S.deployData && S.deployData.platforms) || S.platforms || [];
  const ollama = list.find((p) => p && p.key === "ollama") || {};
  const ollamaOn = !!(ollama.installed || ollama.healthy);
  const ollamaAddr = String(ollama.base_url || "").replace(/^https?:\/\//, "").replace(/\/v1$/, "");
  const ollamaDetail = ollama.healthy
    ? `运行中${ollamaAddr ? " · " + ollamaAddr : ""}`
    : (ollamaOn ? "未启动" : "默认部署平台，点 Ollama 卡一键部署");
  const cards = [
    ["CPU", hw.cpu, `${hw.cores} 线程 · 当前占用 ${hw.cpu_percent}%`],
    ["内存", `${gb(hw.ram_total_gb)}`, `可用 ${gb(hw.ram_free_gb)}`],
    ["显卡", gpuText, devices.length
      ? (hw.memory_telemetry === "dxgi" ? "驱动预算已读取" : "未读到驱动预算，按估算显示")
      : (hw.gpus && hw.gpus.length ? (Math.max(...hw.gpus.map(g=>g.vram_mb))/1024 < 4 ? "显存较小，建议 CPU 推理" : "可开启 GPU 加速") : "使用 CPU 推理")],
    ["磁盘", disk || "—", `模型目录 ${hw.models_dir}`],
    ["系统", hw.os, `Python ${hw.python}`],
    ["Ollama（默认）", ollamaOn ? "已安装" : "未安装",
      [cleanVersion(ollama.version), ollamaDetail].filter(Boolean).join(" · ")],
  ];
  const ledger = Array.isArray(hw.gpu_ledger) ? hw.gpu_ledger : [];
  if (ledger.length) {
    const usables = ledger.map((e) => Number(e.usable_mb) || 0);
    const same = usables.every((u) => u === usables[0]);
    const caps = [...new Set(ledger.map((e) => `${e.kind === "integrated" ? "共享" : "专用"} ${memText(e.local_budget_mb || e.non_local_budget_mb)}${e.confidence === "measured" ? "" : "（估算）"}`))];
    const capDetail = caps.join("；");
    const ramSeg = hw.ram_free_gb ? `系统可用 ${memText(Math.round(hw.ram_free_gb * 1024))}` : "";
    cards.splice(3, 0, [
      "显存预算",
      same
        ? `${memText(usables[0])} 可用${ledger.length > 1 ? ` ×${ledger.length} 块` : ""}`
        : ledger.map((e) => `${memText(e.usable_mb)} 可用`).join("；"),
      [capDetail, ramSeg].filter(Boolean).join(" · "),
    ]);
  }
  const plan = hw.gpu_plan;
  if (plan && plan.device_id) {
    const dev = devices.find((d) => d.id === plan.device_id) || {};
    cards.splice(4, 0, [
      "本次装载计划",
      `${String(plan.backend || "cpu").toUpperCase()} · ${plan.ngl || 0} 层`,
      `计划设备 ${dev.name || plan.device_id}（${dev.kind === "integrated" ? "核显" : "独显"}）；${plan.reason || ""}`,
    ]);
  }
  $("hwCards").innerHTML = cards.map(([k, v, s]) => `
    <div class="card"><div class="k">${esc(k)}</div><div class="v">${esc(v)}</div><div class="s">${esc(s)}</div></div>
  `).join("");
}

/* ---------------------------------------------------------------- 安装 */
function renderInstall(st) {
  S.install = st;
  const llama = st.llama;
  // 这块现在叫“本地部署状态”：装了 Ollama / LM Studio 的用户也能看到自己的引擎
  const panel = $("installPanel");
  if (panel) panel.hidden = false;
  const showLlama = !!llama.installed || !!st.install.running;
  if ($("installRow")) $("installRow").hidden = !showLlama;
  if ($("depsRow")) $("depsRow").hidden = !showLlama;
  const build = st.llama_build || {};
  const buildText = build.build
    ? `将安装：${String(build.build).toUpperCase()} 版（${build.reason || ""}）`
    : "";
  // 没装的时候就先把“会装哪一版”摆出来，别等点下去才知道
  if ($("buildInfo")) {
    $("buildInfo").hidden = !buildText || !!llama.installed;
    $("buildInfo").textContent = buildText;
  }
  const buildLine = (!llama.installed && build.build)
    ? `<div class="mono">将安装：${esc(String(build.build).toUpperCase())} 版（${esc(build.reason || "")}）</div>`
    : "";
  const installedBackends = Array.isArray(st.installed_backends) ? st.installed_backends : [];
  const backendLine = llama.installed
    ? (installedBackends.length
      ? `<div class="mono">已装后端：${installedBackends.map((b) => esc(String(b).toUpperCase())).join(" / ")}</div>`
      : `<div class="mono">已装：CPU 构建（未带 GPU 后端运行库）</div>`)
    : "";
  const mismatchLine = (llama.installed && !installedBackends.length && build.build && build.build !== "cpu")
    ? `<div class="mono">检测到可用 GPU 候选，但当前是 CPU 构建，建议重新安装 ${esc(String(build.build).toUpperCase())} 版</div>`
    : "";
  $("installInfo").innerHTML = `
    <div class="status-line"><span class="dot ${llama.installed ? "on" : ""}"></span>
      <b>${llama.installed ? "llama.cpp 备用已就绪" : "llama.cpp 备用安装中"}</b></div>
    <div class="mono">${esc(llama.installed ? (llama.path + (llama.version ? " · " + cleanVersion(llama.version) : "")) : "安装后会写入 " + llama.llama_dir)}</div>
    ${buildLine}
    ${backendLine}
    ${mismatchLine}
    <div class="mono">模型目录：${esc(st.models_dir)} ${st.models_dir_exists ? "（存在）" : "（不存在，会自动创建）"}</div>`;

  $("installBtn").hidden = !!llama.installed || !st.supported;
  $("installBtn").textContent = "备用安装 llama.cpp";
  $("installBtn").disabled = !!st.install.running;
  $("installHint").textContent = st.install.running ? "llama.cpp 安装进行中…"
    : "已装的引擎逐个列在这里，未安装的去上方平台卡部署";

  $("depsRow").innerHTML = Object.entries(st.python_packages || {}).map(([k, ok]) =>
    `<span class="chip ${ok ? "ok" : "miss"}">${esc(k)} ${ok ? "已安装" : "缺失"}</span>`).join("")
    + `<span class="chip ${st.supported ? "ok" : "miss"}">${esc(st.platform)} ${st.supported ? "支持一键部署" : "仅手动"}</span>`;

  const pr = st.install;
  // 成功后不再挂着进度条：状态行已经写“备用已就绪”，留着蓝条像还在装
  const showBar = pr.running || (pr.ok === false && pr.error);
  $("installProgress").hidden = !showBar;
  $("installBar").style.width = (pr.pct || 0) + "%";
  $("installText").textContent = `${pr.step || ""} ${pr.msg || ""}`.trim();
}

let installPolling = false;

function renderLocalStatus(platforms) {
  const box = $("localStatusRows");
  if (!box) return;
  const list = (platforms || []).filter((p) => p && p.key !== "custom");
  const rows = list.filter((p) => p.installed || p.healthy);
  const idle = list.filter((p) => !p.installed && !p.healthy).map((p) => p.name || p.key);
  if (!rows.length) {
    box.innerHTML = `<div class="hint">本机还没有装任何本地引擎：在平台卡点“一键部署”，装好后这里会逐个列出状态。</div>`;
    return;
  }
  box.innerHTML = rows.map((p) => {
    const live = !!p.healthy;
    const state = live ? "运行中" : (p.process_alive ? "进程在·端口不通" : "已装未跑");
    const n = (p.models || []).length;
    const detailText = p.detail || (live ? "已连接" : "已安装，未启动");
    const detail = [detailText, n && !String(detailText).includes("个模型") ? n + " 个模型" : ""]
      .filter(Boolean).join(" · ");
    return `<div class="local-status-row">
      <span class="dot ${live ? "on" : "warn"}"></span>
      <b>${esc(p.name || p.key)}</b>
      <span class="badge ${live ? "good" : "warn"}">${state}</span>
      <span class="mono">${esc(detail)}</span>
    </div>`;
  }).join("");
  if (idle.length) box.innerHTML += `<p class="hint">未安装：${esc(idle.join("、"))}（在平台卡点“一键部署”）</p>`;
}

async function pollInstall() {
  if (installPolling) return;
  installPolling = true;
  try {
    const pr = await api("/api/system/install-progress");
    renderInstall({ ...S.install, install: pr });
    if (pr.running) { setTimeout(pollInstall, 1500); }
    else if (pr.ok) { await loadAll(); }
  } finally {
    installPolling = false;
  }
}

async function pollModelDownload(key) {
  for (let i = 0; i < 720; i += 1) {
    await new Promise((resolve) => setTimeout(resolve, 2000));
    let p;
    try { p = await api(`/api/models/${encodeURIComponent(key)}/progress`); }
    catch (e) { continue; }
    await loadAll();
    if (!p || p.status === "running") continue;
    if (p.status === "interrupted") { uiToast("下载已中断，可点「继续下载」续传"); return; }
    if (p.status === "error" || p.error) { uiToast(`下载失败：${p.error || "网络中断"}`); return; }
    if (p.exists) { uiToast("下载完成，可以加载了"); return; }
    return;
  }
}

async function pollEngineInstall(key) {
  for (let i = 0; i < 900; i += 1) {
    await new Promise((resolve) => setTimeout(resolve, 2000));
    let p;
    try { p = await api(`/api/engines/${encodeURIComponent(key)}/install-progress`); }
    catch (e) { continue; }
    const box = document.querySelector(`[data-engine-progress="${key}"]`);
    if (box) {
      box.hidden = false;
      const head = box.querySelector("span");
      const bar = box.querySelector(".engine-bar i");
      const log = box.querySelector(".engine-log");
      if (head) head.textContent = `${tr(p.step || "安装中")} ${p.pct || 0}%`;
      if (bar) bar.style.width = `${Math.max(0, Math.min(100, Number(p.pct || 0)))}%`;
      if (log) log.textContent = p.msg || "";
    }
    if (!p || p.running) continue;
    await loadAll();
    if (p.error) uiToast(`安装失败：${p.error}`);
    else if (p.ok) uiToast(p.msg || "安装完成");
    return;
  }
}

/* ---------------------------------------------------------------- 模型 */
function statusBadge(m) {
  const d = m.download || {};
  const st = m.ollama_state || {};
  if (m.download_method === "api" || m.api_direct) {
    return `<span class="badge ok">API 直连</span><div class="sub">Key 直连远程模型，不下载到本机</div>`;
  }
  if (m.engine === "Ollama") {
    if (m.ollama_pulled) {
      return `<span class="badge good">已拉取</span>${m.available === false ? `<div class="sub warn-text">本地部署已关闭，去聊天前先在侧栏「引擎与部署」开启</div>` : ""}`;
    }
    if (st.running) return `<span class="badge ok">拉取中 ${st.pct || 0}%</span>`;
    if (st.resumable || m.ollama_partial) return `<span class="badge warn">已中断 ${st.pct || 0}%</span>`;
    if (m.ollama_ready) return `<span class="badge ok">可拉取</span>`;
    return m.ollama_installed
      ? `<span class="badge warn">Ollama 未启动</span>`
      : `<span class="badge warn">需先装 Ollama</span>`;
  }
  if (d.state === "running") return `<span class="badge warn">下载中 ${m.pct || d.pct || 0}%</span>`;
  if (d.state === "error" && !m.downloaded) return `<span class="badge bad">下载失败</span>`;
  if (m.installable === false) {
    if (m.downloaded) return `<span class="badge good">已下载</span>`;
    if (d.state === "interrupted" || m.partial) return `<span class="badge warn">已中断${m.pct ? " " + m.pct + "%" : ""}</span>`;
    return m.engine_ready
      ? `<span class="badge ok">引擎就绪</span>`
      : `<span class="badge warn">需独立引擎</span>`;
  }
  if (m.available === false && !m.downloaded) return `<span class="badge off">本地已关闭</span>`;
  if (m.downloaded) {
    return `<span class="badge good">已下载</span>${m.available === false ? `<div class="sub">本地部署已关闭，点“加载并开启”即可使用</div>` : ""}`;
  }
  if (d.state === "interrupted" || m.partial) return `<span class="badge warn">已中断 ${m.pct || 0}%</span>`;
  return `<span class="badge off">未下载</span>`;
}

function adviceBadge(a) {
  const lvl = a && a.level ? a.level : "unknown";
  const label = a ? tr(a.label) : tr("未知");
  // 后端把“能不能跑得动 / 日常建议 / Ollama 状态”用中文分号拼成一句。
  // 前两段是一个整体模板（“能装进 …；日常对话建议 …”），不能先拆开翻，
  // 否则模板匹配不上，会留下半句中文。
  const raw = a ? String(a.text || "") : "";
  const segs = raw.split("；");
  let text = raw ? "" : tr("下载后可评估");
  if (segs.length >= 2) {
    text = tr(segs[0] + "；" + segs[1]);
    for (let i = 2; i < segs.length; i++) text += "; " + tr(segs[i]);
    if (/[\u4e00-\u9fa5]/.test(text)) text = segs.map((x) => tr(x)).join("; ");
  } else if (raw) {
    text = tr(raw);
  }
  return `<span class="badge ${esc(lvl)}">${esc(label)}</span>
          <div class="advice-text">${esc(text)}</div>`;
}

function ollamaStatusLine(m) {
  const st = m.ollama_state || {};
  const pct = Math.max(0, Math.min(100, Number(st.pct || 0)));
  if (m.engine === "Ollama") return "";  // 状态列已经写了拉取中/已中断
  if (m.ollama_pulled) {
    return `<div class="sub ollama-state good">Ollama 已拉取，不会重复下载</div>`;
  }
  if (st.running) {
    return `<div class="sub ollama-state running">Ollama 拉取中 ${pct}% · ${esc(st.msg || "")}</div>`;
  }
  if (st.resumable || m.ollama_partial) {
    const part = m.ollama_partial ? `已存 ${mb(m.ollama_partial)}，` : "";
    return `<div class="sub ollama-state warn">Ollama 拉取中断，${part}可断点续传</div>`;
  }
  if (m.ollama_satisfied) {
    return `<div class="sub ollama-state">Ollama 副本未拉取；本地 GGUF 已下载，Ollama 仍需单独拉取</div>`;
  }
  return "";
}

function ollamaAction(m) {
  const st = m.ollama_state || {};
  const pct = Math.max(0, Math.min(100, Number(st.pct || 0)));
  if (m.ollama_pulled && !st.running) return "";
  if (st.running) {
    return `<button class="btn small ghost" disabled title="同一 tag 不重复拉取">Ollama 拉取中 ${pct}%</button>`;
  }
  if (st.resumable || m.ollama_partial) {
    const tip = `继续拉取 ${m.ollama_tag}，已下载的分片会复用，不会从头再来`;
    return `<button class="btn small ghost" data-opull="${esc(m.ollama_tag)}" ${m.ollama_ready ? "" : "disabled"} title="${esc(tip)}">继续拉取${m.ollama_partial ? " " + mb(m.ollama_partial) : ""}</button>`;
  }
  return `<button class="btn small ghost" data-opull="${esc(m.ollama_tag)}" ${m.ollama_ready ? "" : "disabled"} title="${esc(`执行 ollama pull ${m.ollama_tag}，落到 Ollama 的模型目录`)}">用 Ollama 拉取</button>`;
}

function modelReady(m) {
  // API Key 直连的远程模型不算“我的模型/已下载”，它不占本地模型盘，也没有下载入口
  return m.download_method !== "api" && !!(m.downloaded || m.ollama_pulled);
}

function humanBytes(n) {
  n = Math.max(0, Number(n || 0));
  if (n >= 2 ** 30) return `${(n / 2 ** 30).toFixed(2)} GB`;
  if (n >= 2 ** 20) return `${Math.round(n / 2 ** 20)} MB`;
  if (n >= 2 ** 10) return `${Math.round(n / 2 ** 10)} KB`;
  return `${n} B`;
}

function renderModelStorage(st) {
  const box = $("modelStorage");
  if (!box) return;
  if (!st) { box.hidden = true; return; }
  box.hidden = false;
  const free = Number(st.disk_free || 0);
  const total = Number(st.disk_total || 0);
  const usedPct = total ? Math.min(100, Math.round((1 - free / total) * 100)) : 0;
  const partial = Number(st.partial_count || 0);
  box.innerHTML = `<div class="model-storage-head">
      <b>模型盘</b>
      <span>本地文件 ${st.download_count || 0} 个 · ${esc(st.download_text || "0 B")}`
      + `${st.ollama_count ? ` · Ollama 已拉取 ${st.ollama_count} 个` : ""}`
      + `${partial ? ` · 半截 ${partial} 个占 ${esc(st.partial_text)}` : " · 没有半截文件"}`
      + ` · 磁盘剩 ${esc(humanBytes(free))}${total ? ` / ${esc(humanBytes(total))}` : ""}</span>
    </div>
    <div class="model-storage-bar" title="整块磁盘已用 ${usedPct}%"><i style="width:${usedPct}%"></i></div>
    <div class="model-storage-foot">
      <span>${esc(st.models_dir || "")}</span>
      ${partial ? `<button class="btn small ghost" id="modelCleanBtn" title="删除没下完的 .part 文件和半截仓库目录，不影响已下载模型">清理半截下载 ${esc(st.partial_text)}</button>` : ""}
    </div>`;
}

function renderModelTasks(data) {
  const box = $("modelTasks");
  if (!box) return;
  const tasks = (data && data.tasks) || [];
  if (!tasks.length) { box.hidden = true; box.innerHTML = ""; return; }
  box.hidden = false;
  box.innerHTML = `<div class="model-tasks-head"><b>下载任务</b><span>${tasks.length} 个进行中/可继续</span></div>`
    + tasks.map((t) => {
      const pct = Math.max(0, Math.min(100, Number(t.pct || 0)));
      const kind = t.kind === "ollama" ? `Ollama ${t.tag || ""}` : (t.kind === "repo" ? "整仓库" : "GGUF");
      const state = t.state === "running" ? `下载中 ${pct}%` : "已中断";
      const size = t.total ? ` · ${humanBytes(t.bytes)} / ${humanBytes(t.total)}` : (t.bytes ? ` · ${humanBytes(t.bytes)}` : "");
      let action = "";
      if (t.state === "running") {
        action = t.cancelable
          ? `<button class="btn small ghost" data-mcancel="${esc(t.key)}">取消</button>`
          : `<span class="sub" title="整仓库下载线程无法安全中断，等下载完可删除">不可中途取消</span>`;
      } else if (t.kind === "ollama") {
        action = `<button class="btn small ghost" data-opull="${esc(t.tag)}">继续拉取</button>`;
      } else if (t.cancelable) {
        action = `<button class="btn small ghost" data-dl="${esc(t.key)}">继续下载</button>`;
      }
      return `<div class="model-task">
        <div class="model-task-main"><b>${esc(t.label || t.key)}</b><span class="sub">${esc(kind)} · ${esc(state)}${esc(size)}${t.error ? " · " + esc(t.error) : ""}</span></div>
        <div class="model-task-bar"><i style="width:${pct}%"></i></div>
        <div class="model-task-actions">${action}</div>
      </div>`;
    }).join("");
}

/* 模型列表优先展示本机已有的：使用中 → 已下载 / 已拉取 → 正在下载 → 下过一半 → 其余。
   同一优先级的模型保持原有顺序，避免每次刷新都跳来跳去。 */
function modelPriority(m) {
  if (m.loaded) return 0;
  if (modelReady(m)) return 1;
  const dl = m.download || {};
  const os = m.ollama_state || {};
  if (dl.state === "running" || os.running) return 2;
  if (dl.state === "interrupted" || m.partial || os.resumable || m.ollama_partial) return 3;
  return 4;
}

function prioritizeModels(list) {
  return list
    .map((m, idx) => ({ m, idx, p: modelPriority(m) }))
    .sort((a, b) => a.p - b.p || a.idx - b.idx)
    .map((x) => x.m);
}

function modelCategoryLabel(key) {
  const found = MODEL_CATEGORY_ORDER.find((x) => x[0] === key);
  return found ? found[1] : (key || "其他");
}

function modelHaystack(m) {
  return [
    m.label, m.key, m.family, m.note, m.category_label, m.engine,
    ...(Array.isArray(m.pros) ? m.pros : []),
    ...(Array.isArray(m.cons) ? m.cons : []),
  ].filter(Boolean).join(" ").toLowerCase();
}

function modelSpecChips(m) {
  const chips = ((m.spec && m.spec.chips) || []).filter(Boolean);
  if (!chips.length) return "";
  return `<div class="model-spec">${chips.map((c) => `<span>${esc(c)}</span>`).join("")}</div>`;
}

function modelPoints(m) {
  const pros = (Array.isArray(m.pros) ? m.pros : []).filter(Boolean);
  const cons = (Array.isArray(m.cons) ? m.cons : []).filter(Boolean);
  if (!pros.length && !cons.length) return "";
  return `<div class="model-pc">
    ${pros.length ? `<div class="model-pro">＋ ${pros.map((x) => esc(tr(x))).join("; ")}</div>` : ""}
    ${cons.length ? `<div class="model-con">－ ${cons.map((x) => esc(tr(x))).join("; ")}</div>` : ""}
  </div>`;
}

function renderModelReco(reco) {
  const box = $("modelReco");
  if (!box) return;
  const picks = (reco && reco.picks) || [];
  if (!reco || !picks.length) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  box.hidden = false;
  box.innerHTML = `<div class="reco-head"><b>按这台机器推荐</b><span>${esc(reco.machine || "")}</span></div>
    <div class="reco-picks">${picks.map((p) => `<div class="reco-pick">
      <div class="reco-pick-top"><span class="badge ${esc(p.level || "ok")}">${esc(p.role || "推荐")}</span>${p.downloaded ? '<span class="badge good">已下载</span>' : ""}</div>
      <b>${esc(p.label || p.key)}</b>
      <div class="reco-reason">${esc(p.reason || "")}</div>
    </div>`).join("")}</div>
    <div class="reco-note">${esc(reco.note || "")}</div>`;
}

function renderModelFilters(items) {
  const box = $("modelFilters");
  if (!box) return;
  const platform = S.modelPlatform || "all";
  const scope = platform === "all"
    ? items
    : items.filter((m) => (m.platform_keys || []).includes(platform));
  const counts = {};
  for (const m of scope) counts[m.category || "text"] = (counts[m.category || "text"] || 0) + 1;
  const chips = [["all", "全部", scope.length]].concat(
    MODEL_CATEGORY_ORDER.filter(([k]) => counts[k]).map(([k, label]) => [k, label, counts[k]]));
  const ready = scope.filter(modelReady).length;
  box.innerHTML = chips.map(([key, label, n]) =>
    `<button class="model-filter ${S.modelCategory === key && !S.modelOnlyReady ? "active" : ""}" data-mcat="${esc(key)}">${esc(label)} <b>${n}</b></button>`).join("")
    + `<button class="model-filter model-ready-filter ${S.modelOnlyReady ? "active" : ""}" data-mready="1" title="只显示已经下载或已经拉取的模型">我的模型 <b>${ready}</b></button>`;
}

function renderModelPlatformFilter(data) {
  const sel = $("modelPlatform");
  if (!sel) return;
  const filters = (data.platform_filters || []).slice();
  if (!filters.length) filters.push({ key: "all", label: tr("全部平台"), count: (data.items || []).length });
  const rec = data.recommended_platform || "ollama";
  if (!S.modelPlatform || !filters.some((f) => f.key === S.modelPlatform)) {
    S.modelPlatform = filters.some((f) => f.key === rec) ? rec : "all";
  }
  sel.innerHTML = filters.map((f) => {
    const base = tr(f.label);
    const label = f.key === rec ? `${base} (${tr("推荐")})` : base;
    return `<option value="${esc(f.key)}">${esc(label)} · ${Number(f.count || 0)}</option>`;
  }).join("");
  sel.value = S.modelPlatform;
}

function renderModelRows() {
  const data = S.models || { items: [] };
  const items = data.items || [];
  const q = String(S.modelSearch || "").trim().toLowerCase();
  const countEl = $("modelCount");
  if (!items.length) {
    if (countEl) countEl.textContent = "共 0 个模型";
    $("modelRows").innerHTML = `<tr><td colspan="7" style="color:#6b7280">还没有模型清单</td></tr>`;
    return;
  }
  const platform = S.modelPlatform || "all";
  const platformLabel = tr(((data.platform_filters || []).find((f) => f.key === platform) || {}).label || "全部平台");
  let filtered = S.modelCategory === "all"
    ? items
    : items.filter((m) => (m.category || "text") === S.modelCategory);
  if (platform !== "all") {
    // 导入的模型是用户自己盘上的 GGUF，和平台筛选无关，别让它刚导入就从列表里看不到
    filtered = filtered.filter((m) => m.imported || (m.platform_keys || []).includes(platform));
  }
  if (S.modelOnlyReady) filtered = filtered.filter(modelReady);
  if (q) filtered = filtered.filter((m) => modelHaystack(m).includes(q));
  if (countEl) {
    countEl.textContent = `共 ${items.length} 个模型 · 平台 ${platformLabel} · 当前显示 ${filtered.length} 个`
      + (S.modelOnlyReady ? " · 只看已下载" : "")
      + (q ? ` · 搜索“${S.modelSearch.trim()}”` : "");
  }
  if (!filtered.length) {
    $("modelRows").innerHTML = `<tr><td colspan="7" style="color:#6b7280">${S.modelOnlyReady ? "还没有已下载的模型：在下面选一个点「下载」或「用 Ollama 拉取」" : "当前平台没有匹配的模型，换个平台、关键词，或点「全部平台」看完整清单"}</td></tr>`;
    return;
  }
  const groups = S.modelCategory === "all"
    ? MODEL_CATEGORY_ORDER.map(([k, label]) => [k, label])
    : [[S.modelCategory, modelCategoryLabel(S.modelCategory)]];
  const html = [];
  for (const [cat, label] of groups) {
    const list = prioritizeModels(filtered.filter((m) => (m.category || "text") === cat));
    if (!list.length) continue;
    if (S.modelCategory === "all") {
      const ready = list.filter(modelReady).length;
      html.push(`<tr class="model-group"><td colspan="7"><span>${esc(tr(label))}</span><em>${list.length} ${tr("个")}${ready ? ` · ${tr("已下载")} ${ready} ${tr("个")}` : ""}</em></td></tr>`);
    }
    for (const m of list) {
      const act = [];
      const dl = m.download || {};
      const running = dl.state === "running";
      const failed = dl.state === "error";
      const isDefault = !!(data.default_model && data.default_model === m.key);
      if (m.imported) {
        // 导入的外部模型：文件在用户自己的盘上，动作只有「加载」和「移出清单」
        if (m.loaded) act.push(`<span class="badge ok">${tr("使用中")}</span>`);
        else if (m.downloaded) act.push(`<button class="btn small" data-load="${esc(m.key)}" title="${m.available === false ? "加载模型会重新开启本地部署" : ""}">${m.available === false ? tr("加载并开启") : tr("加载")}</button>`);
        else act.push(`<span class="badge off" title="导入时记录的是别的盘上的路径；把盘接回来或重新导入即可">${tr("文件找不到")}</span>`);
      } else if (m.download_method === "api" || m.api_direct) {
        act.push(`<span class="badge ok" title="远程 API 模型：只传请求，不下载模型文件">API 直连</span>`);
        if (m.available !== false) {
          act.push(`<a class="btn small ghost" href="/?model=${encodeURIComponent(m.key)}" target="_blank" rel="noreferrer" title="打开聊天页并选中这个远程模型">去聊天</a>`);
        }
      } else if (m.installable === false) {
        if (m.engine_repo) {
          const tip = m.engine_ready
            ? `用 ${m.engine_recommend || "独立引擎"} 下载整仓库到模型目录`
            : `先在「引擎与部署」页安装 ${m.engine_recommend || "独立引擎"}，装好后才能下载`;
          const label = running
            ? tr("下载中…")
            : tr(m.downloaded ? "重新下载" : (failed ? "重试下载" : (m.partial ? "继续下载" : "下载")));
          act.push(`<button class="btn small" data-dl="${esc(m.key)}" ${(m.engine_ready && !running) ? "" : "disabled"} title="${esc(tr(tip))}">${esc(label)}</button>`);
        }
        if (m.downloaded && m.engine_repo && !running) {
          act.push(`<button class="btn small ghost" data-mverify="${esc(m.key)}" title="${esc(tr("核对版本"))}">${esc(tr("核对版本"))}</button>`);
        }
        if (m.homepage) act.push(`<a class="btn small" href="${esc(m.homepage)}" target="_blank" rel="noreferrer">${esc(tr("查看项目"))}</a>`);
        else if (!m.engine_repo) act.push(`<span class="badge off">${esc(tr("未接入"))}</span>`);
      } else {
        if (running) {
          act.push(dl.cancelable
            ? `<button class="btn small ghost" data-mcancel="${esc(m.key)}">取消下载</button>`
            : `<button class="btn small" disabled>下载中…</button>`);
        } else if (!m.downloaded) act.push(`<button class="btn small" data-dl="${esc(m.key)}">${failed ? "重试下载" : (m.partial ? "继续下载" : "下载")}</button>`);
        if (m.downloaded && !m.loaded && m.engine === "llama.cpp" && m.engine_ready === false) {
          act.push(`<button class="btn small" disabled title="本机未安装 llama.cpp；到「引擎与部署」页安装后才能加载这个本地 GGUF">需装 llama.cpp</button>`);
        } else if (m.downloaded && !m.loaded) {
          act.push(`<button class="btn small" data-load="${esc(m.key)}" title="${m.available === false ? "加载模型会重新开启本地部署" : ""}">${m.available === false ? "加载并开启" : "加载"}</button>`);
        }
        if (m.loaded) act.push(`<span class="badge ok">使用中</span>`);
      }
      // 已就绪的模型给出明确闭环：设为默认 + 去聊天；本地部署关闭时在这里直接提示
      if (modelReady(m) && m.owned_by !== "cluster") {
        if (isDefault) act.push(`<span class="badge good">默认</span>`);
        else act.push(`<button class="btn small ghost" data-mdefault="${esc(m.key)}" title="设为默认后，用户端新会话和 API Key 默认用它">设为默认</button>`);
        if (m.available !== false) {
          // 前端只列平台实际可选的模型的 key：Ollama 清单行用 registry tag 才能对上
          const chatKey = String(m.engine || "").toLowerCase() === "ollama" && m.ollama_tag ? m.ollama_tag : m.key;
          act.push(`<a class="btn small ghost" href="/?model=${encodeURIComponent(chatKey)}" target="_blank" rel="noreferrer" title="打开聊天页并在模型下拉里选中这个模型">去聊天</a>`);
        }
      }
      if (!m.imported && m.loaded && m.owned_by !== "cluster" && m.owned_by !== "platform") act.push(`<button class="btn small danger" disabled title="正在使用中，先加载别的模型或卸载再删除">删除副本</button>`);
      else if (m.owned_by !== "cluster" && m.owned_by !== "platform" && m.imported) {
        // 导入的模型属于用户自己的目录：只移出清单，永远不删原文件
        act.push(`<button class="btn small ghost" data-mrm="${esc(m.key)}" title="只是从这个清单里去掉，硬盘上的原文件不会被删除">${tr("移出清单")}</button>`);
      }
      else if (m.owned_by !== "cluster" && m.owned_by !== "platform" && (modelReady(m) || m.partial || m.ollama_partial)) {
        act.push(`<button class="btn small danger" data-mdel="${esc(m.key)}" title="${m.partial && !modelReady(m) ? "清理没下完的分片" : "删除本地副本，清单保留，可重新下载"}">${m.partial && !modelReady(m) ? "清理半截" : "删除副本"}</button>`);
      }
      // Ollama 用 registry tag 取模型：只有 Ollama 里真的拉到了才隐藏拉取按钮；
      // 本地有同名 GGUF 不代表 Ollama 能用，仍然允许单独拉取/续传。
      if (m.ollama_tag && (m.engine === "Ollama" || m.ollama_ready)) {
        if (m.ollama_pulled) {
          act.push(`<span class="badge ok" title="Ollama 里已经有这个模型">Ollama 已拉取</span>`);
        } else {
          const extra = ollamaAction(m);
          if (extra) act.push(extra);
        }
      }
      const ost = m.ollama_state || {};
      const opct = Math.max(0, Math.min(100, Number(ost.pct || 0)));
      const oTagState = m.ollama_pulled ? " · 已拉取"
        : (ost.running ? ` · 拉取中 ${opct}%`
          : ((ost.resumable || m.ollama_partial) ? " · 已中断"
            : (m.ollama_satisfied
              ? (m.engine === "Ollama" ? " · 本地已下载" : " · Ollama 未拉取，本地 GGUF 已下载")
              : (m.ollama_ready ? "" : " · 服务未启动"))));
      const oTag = m.ollama_tag
        ? `<div class="sub">${m.engine === "Ollama" ? tr("tag：") : tr("Ollama：")}${esc(m.ollama_tag)}${esc(tr(oTagState))}</div>`
        : "";
      html.push(`<tr>
        <td>
          <div class="name">${esc(m.label || m.key)}</div>
          <div class="sub">${esc(m.key)}${m.family && m.family !== m.label ? " · " + esc(tr(m.family)) : ""}${m.filename ? " · " + esc(m.filename) : ""}</div>
          ${m.note ? `<div class="model-desc">${esc(tr(m.note))}</div>` : ""}
          ${m.imported ? `<div class="sub model-import-path">${esc(tr("原文件"))}${tr("：")}${esc(m.file_path)}${m.file_missing ? ` · <b class="bad">${tr("文件找不到，原盘可能没接上")}</b>` : ""}</div>` : ""}
          ${modelSpecChips(m)}
          ${modelPoints(m)}
        </td>
        <td><span class="badge cat">${esc(tr(m.category_label || modelCategoryLabel(m.category)))}</span></td>
        <td><div>${esc(m.engine || "—")}</div>${m.installable === false && m.engine !== "Ollama" ? `<div class="sub">${tr("推荐")} ${esc(m.engine_recommend || "独立引擎")} · ${m.engine_ready ? tr("已安装") : tr("未安装")}</div>` : ""}${oTag}</td>
        <td>${m.bytes ? mb(m.bytes) : (m.total_bytes ? `${esc(tr("约"))} ${mb(m.total_bytes)}` : "—")}</td>
        <td>${statusBadge(m)}${ollamaStatusLine(m)}</td>
        <td>${adviceBadge(m.advice)}</td>
        <td class="right"><div class="row-actions">${act.join("")}</div></td>
      </tr>`);
    }
  }
  $("modelRows").innerHTML = html.join("");
}

function renderPlatforms(data) {
  const box = $("platformCards");
  if (!box) return;
  if (data) S.deployData = data;
  const d = S.deployData || {};
  if (!S.platformDirty) {
    S.platformSelected = (d.selected || []).slice();
    S.platformEndpoints = { ...(d.endpoints || {}) };
  }
  if (d.github_proxy && !S.platformDirty) S.platformProxy = d.github_proxy;
  const proxyEl = $("githubProxy");
  if (proxyEl && document.activeElement !== proxyEl) proxyEl.value = S.platformProxy || "auto";
  const items = d.platforms || S.platforms || [];
  S.platforms = items;
  const selected = new Set(S.platformSelected);
  box.innerHTML = items.map((p) => {
    const on = selected.has(p.key);
    const blocked = p.compatible === false;
    const state = blocked
      ? `<span class="badge bad" title="${esc(p.block_reason || "")}">硬件不支持</span>`
      : p.healthy
        ? `<span class="badge good">已连接</span>`
        : p.installed
          ? `<span class="badge warn">已安装</span>`
          : p.installable
            ? `<span class="badge off">可部署</span>`
            : `<span class="badge off">未安装</span>`;
    const urlValue = S.platformDirty
      ? (S.platformEndpoints[p.key] || p.base_url || "")
      : (p.base_url || "");
    const url = p.editable
      ? `<input class="platform-url" data-platform-url="${esc(p.key)}" value="${esc(urlValue)}" placeholder="http://127.0.0.1:端口">`
      : `<input class="platform-url" value="工作台管理（由本机启动）" disabled>`;
    const link = p.homepage
      ? `<a class="sub" href="${esc(p.homepage)}" target="_blank" rel="noreferrer">打开官网</a>`
      : "";
    const fit = p.suitability || { level: "unknown", label: "需确认", text: "" };
    const mm = p.multimodal ? `<span class="badge mm">${esc(p.multimodal)}</span>` : "";
    const types = (p.model_types || []).map((x) => `<span class="chip">${esc(x)}</span>`).join("");
    const installedText = blocked
      ? (p.installed ? "已安装，但本机 CPU 无法运行" : "本机 CPU 不支持，不能安装")
      : p.installed
        ? `已安装${p.version ? " · " + cleanVersion(p.version) : ""}`
        : (p.installable ? "尚未安装，可一键部署" : "需要手动安装");
    // 没装过的平台不要显示“端口未开放 / 进程已退出”，那是装过但没启动的语义
    const detailText = (!p.installed && !p.healthy && p.installable)
      ? "点下方“一键部署”安装并启动"
      : (p.detail || "");
    const paths = [];
    if (p.installed && p.install_path) paths.push(["程序", p.install_path]);
    if (p.installed && p.models_path) paths.push(["模型", p.models_path]);
    if (!p.installed && p.target_path) paths.push(["将装到", p.target_path]);
    if (p.legacy_models_path) paths.push(["旧模型", p.legacy_models_path]);
    const pathRows = paths.map(([k, v]) => `<div class="platform-path"><span>${esc(k)}</span><code title="${esc(v)}">${esc(v)}</code><button class="link" data-copy-path="${esc(v)}">复制</button></div>`).join("");
    const label = p.action_label || "一键部署";
    const disabled = blocked || p.deployable === false || (p.install && p.install.running);
    const manage = p.can_manage && !blocked && !(p.install && p.install.running)
      ? `<button class="btn small ghost" data-pdeploy-manage="${esc(p.key)}">装到工作台目录</button>`
      : "";
    const adopt = (p.managed && p.legacy_models_path) && !(p.install && p.install.running)
      ? `<button class="btn small ghost" data-adopt-models="${esc(p.key)}">迁移旧模型</button>`
      : "";
    // 只有工作台自己装进 platforms/ 的平台才给“卸载”；系统安装的会由后端拒绝并说明
    const removable = p.installed && (p.managed || p.key === "llama.cpp");
    const uninstall = removable && !(p.install && p.install.running)
      ? `<button class="btn small danger" data-puninstall="${esc(p.key)}" title="停掉进程与端口，删掉工作台装的程序和下载缓存；保留你下载的模型和 data\\installers 里的安装包">卸载</button>`
      : "";
    // 已经跑起来的工作台托管服务，给一个“停止”；llama.cpp 也一样
    const stop = p.healthy && p.managed && !(p.install && p.install.running)
      ? `<button class="btn small ghost" data-pstop="${esc(p.key)}">停止</button>`
      : "";
    const action = p.key === "custom"
      ? `<button class="btn small" data-pdeploy="${esc(p.key)}">${esc(label)}</button>
         <button class="btn small ghost" data-custom-guide>接入说明</button>`
      : `<button class="btn small ${p.action === "install" ? "primary" : ""}" data-pdeploy="${esc(p.key)}" ${disabled ? "disabled" : ""} title="${esc(blocked ? (p.block_reason || label) : "")}">${esc(label)}</button>${manage}${adopt}${stop}${uninstall}`;
    const logFile = p.key === "llama.cpp" ? "llama" : (p.key === "ollama" ? "ollama" : "");
    const logLink = p.installed && logFile
      ? `<a class="link" href="/api/system/logs?file=${logFile}&tail=300&plain=1" target="_blank" rel="noreferrer">查看启动日志</a>`
      : "";
    const u = p.usage || {};
    const frontBadge = u.frontend_ready
      ? `<span class="badge good" title="服务健康时，这些模型会自动出现在用户端模型下拉">已接入用户端 · ${u.frontend_count} 个模型</span>`
      : (p.healthy ? `<span class="badge warn">服务在跑，还没加载模型</span>` : "");
    // 装了/在跑之后，卡片里直接给“怎么用”：接口地址、模型名、curl、步骤
    const usage = !blocked && (p.installed || p.healthy) ? `
      <details class="platform-usage" ${p.healthy ? "open" : ""}>
        <summary>接入与使用<span>${esc(u.api_base || "服务健康后自动接入用户端")}</span></summary>
        <div class="platform-usage-body">
          ${u.api_base ? `<div class="platform-path"><span>API</span><code title="${esc(u.api_base)}">${esc(u.api_base)}</code><button class="link" data-copy-path="${esc(u.api_base)}">复制</button></div>` : ""}
          ${u.sample_model ? `<div class="platform-path"><span>模型</span><code>${esc(u.sample_model)}</code><button class="link" data-copy-path="${esc(u.sample_model)}">复制</button></div>` : ""}
          <ol class="usage-steps">${(u.steps || []).map((s) => `<li>${esc(s)}</li>`).join("")}</ol>
          ${u.curl ? `<pre class="usage-code">${esc(u.curl)}</pre>` : ""}
          <div class="usage-actions">
            <a class="btn small" href="/" target="_blank" rel="noreferrer">打开用户端试用</a>
            ${u.chat_url ? `<button class="link" data-copy-path="${esc(u.chat_url)}">复制接口地址</button>` : ""}
            ${u.curl ? `<button class="link" data-copy-path="${esc(u.curl)}">复制 curl</button>` : ""}
          </div>
        </div>
      </details>` : "";
    return `<div class="platform-card ${on ? "on" : ""} ${p.recommended ? "recommended" : ""}">
      <div class="platform-head">
        <label><input type="checkbox" data-platform="${esc(p.key)}" ${on ? "checked" : ""}><b>${esc(p.name)}</b>${p.recommended ? `<span class="badge good">默认推荐</span>` : ""}${mm}</label>
        ${state}${frontBadge}
      </div>
      <div class="platform-note">${esc(p.note || "")}</div>
      <div class="platform-detail">${esc(detailText)} ${link}</div>
      <div class="platform-installed">${esc(installedText)}</div>
      ${pathRows ? `<div class="platform-paths">${pathRows}</div>` : ""}
      <div class="platform-suit"><span class="badge ${esc(fit.level || "unknown")}">${esc(fit.label || "需确认")}</span><span>${esc(fit.text || "")}</span></div>
      <div class="platform-types">${types || `<span class="chip">未标注</span>`}</div>
      ${url}
      ${usage}
      <div class="platform-actions">${action}${logLink}</div>
      <div class="platform-progress" data-platform-progress="${esc(p.key)}" hidden>
        <div class="bar"><i data-platform-bar="${esc(p.key)}"></i></div>
        <div class="progress-text" data-platform-text="${esc(p.key)}"></div>
        <button class="btn small ghost" data-pcancel="${esc(p.key)}" hidden>取消部署</button>
      </div>
    </div>`;
  }).join("");

  items.forEach((p) => {
    if (p.install && (p.install.finished_at || p.install.running)) renderPlatformProgress(p.key, p.install);
  });

  if (!S.platformSelected.length) {
    $("platformNote").textContent = "没有勾选平台；保存或开启时会自动使用默认 Ollama。";
  } else {
    const names = items.filter((p) => selected.has(p.key)).map((p) => p.name);
    $("platformNote").textContent = `已选择：${names.join("、")}。“保存选择”只保存勾选和地址；每张卡里的“一键部署”才会安装并启动。`;
  }
  renderLocalStatus(items);
}

function platformSelection() {
  const checked = [...document.querySelectorAll("#platformCards [data-platform]:checked")].map((x) => x.dataset.platform);
  return checked.length ? checked : ["ollama"];
}

function platformEndpointValues() {
  const out = { ...S.platformEndpoints };
  document.querySelectorAll("#platformCards [data-platform-url]").forEach((el) => {
    out[el.dataset.platformUrl] = el.value.trim();
  });
  return out;
}

function renderPlatformProgress(key, st) {
  const box = document.querySelector(`[data-platform-progress="${key}"]`);
  const bar = document.querySelector(`[data-platform-bar="${key}"]`);
  const text = document.querySelector(`[data-platform-text="${key}"]`);
  if (!box || !st) return;
  const hasState = st.running || st.finished_at || st.ok !== null;
  box.hidden = !hasState;
  if (!hasState) return;
  if (bar) bar.style.width = `${Math.max(0, Math.min(100, st.pct || 0))}%`;
  if (text) {
    const skipped = st.skipped ? " · 已安装，跳过下载" : "";
    text.textContent = `${st.step || ""} ${st.msg || ""}${skipped}`.trim();
    text.className = "progress-text " + (st.ok === false ? "bad" : st.ok === true ? "good" : "");
  }
  const cancel = document.querySelector(`[data-pcancel="${key}"]`);
  if (cancel) {
    cancel.hidden = !st.running;
    if (st.running) {
      cancel.disabled = !!st.cancel;
      cancel.textContent = st.cancel ? "取消中…" : "取消部署";
    }
  }
}

async function pollPlatform(key) {
  if (S.platformPolling[key]) return;
  S.platformPolling[key] = true;
  let last = null;
  try {
    for (;;) {
      const r = await api(`/api/system/local-platforms/${encodeURIComponent(key)}/progress`);
      last = r.state || {};
      renderPlatformProgress(key, last);
      if (!last.running) break;
      await new Promise((resolve) => setTimeout(resolve, 1200));
    }
  } catch (e) {
    uiToast(e.message);
  } finally {
    S.platformPolling[key] = false;
  }
  if (last) {
    if (last.cancelled) uiToast(`已取消部署：${last.msg || ""}`);
    else uiToast(`${last.ok ? "部署完成" : "部署失败"}：${last.msg || ""}`);
    if ((last.ok || last.cancelled) && !S.platformDirty) {
      try {
        const d = await api("/api/system/local-deploy?scan=1");
        S.deployData = { ...(S.deployData || {}), ...d };
        renderPlatforms(S.deployData);
      } catch (_) {}
    }
    return last;
  }
  return null;
}

/* 本机实际部署了哪些引擎：只列已安装/已连通的，没装的不占位。 */
function engineLines(platforms, onlyRunning) {
  return (platforms || [])
    .filter((p) => p && p.key !== "custom" && (onlyRunning ? p.healthy : (p.installed || p.healthy)))
    .map((p) => {
      const addr = String(p.base_url || "").replace(/^https?:\/\//, "").replace(/\/v1$/, "");
      const n = (p.models || []).length;
      const state = onlyRunning ? "" : (p.healthy ? " · 运行中" : " · 未启动");
      return `${p.name || p.key}${addr ? " · " + addr : ""}${n ? " · " + n + " 个模型" : ""}${state}`;
    });
}

function renderLocalDeploy(data) {
  const on = data.local_enabled !== false;
  const srv = data.server || {};
  const platforms = data.platforms || [];
  const installed = !!(data.hardware && data.hardware.llama_installed);
  S.localEnabled = on;
  const btn = $("localDeployBtn");
  if (!btn) return;
  btn.dataset.next = on ? "off" : "on";
  btn.textContent = on ? "关闭本地部署" : "开启本地部署";
  btn.className = on ? "btn danger" : "btn primary";
  btn.disabled = !!S.localBusy;

  const dot = $("localDeployDot");
  const badge = $("localDeployBadge");
  const running = engineLines(platforms, true);
  const deployed = engineLines(platforms, false);
  const deployedNames = (platforms || [])
    .filter((p) => p && p.key !== "custom" && (p.installed || p.healthy))
    .map((p) => p.name || p.key);
  const installedIdle = (platforms || [])
    .filter((p) => p && p.key !== "custom" && p.installed && !p.healthy && p.compatible !== false)
    .map((p) => p.name || p.key);
  const blockedIdle = (platforms || [])
    .filter((p) => p && p.key !== "custom" && p.installed && !p.healthy && p.compatible === false)
    .map((p) => p.name || p.key);
  let title, desc, meta;
  if (on && running.length) {
    dot.className = "dot on"; badge.className = "badge good"; badge.textContent = "运行中";
    title = `本地部署已开启 · 引擎 ${running.length} 个`;
    desc = "用户端和 OpenAI 接口可以调用这些平台上的模型。关闭后本地模型会立即从可用列表移除，拒绝本地模型请求，并停止工作台托管的引擎。";
    meta = `${tr("引擎")} ${running.join("; ")}${installedIdle.length ? `; ${tr("已装未跑")}: ${installedIdle.join(", ")} (${tr("开开关会自动拉起")})` : ""}${blockedIdle.length ? `; ${tr("本机不兼容")}: ${blockedIdle.join(", ")} (${tr("不会自动启动")})` : ""}`;
  } else if (on && srv.running) {
    dot.className = "dot warn"; badge.className = "badge warn"; badge.textContent = "启动中";
    title = "本地部署已开启，服务正在启动";
    desc = "llama-server 进程已创建，正在等待模型加载完成。";
    meta = `模型 ${srv.model || "—"} · 端口 ${srv.port || 8080}`;
  } else if (on) {
    dot.className = "dot warn"; badge.className = "badge warn"; badge.textContent = "待运行";
    title = "本地部署已开启，还没有引擎在跑";
    desc = deployed.length
      ? `开关会把已装的 ${deployedNames.join("、")} 一起拉起来；起不来时去对应平台卡看进度和报错。`
      : "本机还没有部署任何本地引擎：先在上方平台卡点一个“一键部署”（Ollama、llama.cpp、LM Studio 任选其一），装好的平台会自动加进开关。";
    meta = deployed.length ? `已装 ${deployed.join("；")}` : (installed ? `模型目录 ${data.models_dir || "—"}` : "未检测到已部署引擎");
  } else {
    dot.className = "dot"; badge.className = "badge off"; badge.textContent = "已关闭";
    title = "本地部署已关闭";
    desc = "用户端不会显示本地模型，OpenAI 接口也会拒绝本地模型请求；工作台托管的 Ollama、llama.cpp 等引擎会一起停止，外部手动启动的服务不会被强制结束。";
    if (srv.external || srv.healthy) {
      meta = "检测到 8080 端口仍有外部 llama-server 运行，工作台不会强制结束它。";
    } else {
      const externalRunning = platforms.filter((p) => p && p.key !== "custom" && p.healthy && !p.managed);
      meta = externalRunning.length
        ? `本地部署已关闭；外部服务仍在运行：${externalRunning.map((p) => p.name || p.key).join("、")}（工作台不会强制结束）`
        : (deployed.length ? `已部署但已停用：${deployed.join("；")}` : "本机没有已部署的本地引擎。");
    }
  }
  $("localDeployTitle").textContent = title;
  $("localDeployDesc").textContent = desc;
  $("localDeployMeta").textContent = meta;
}

function renderModels(data) {
  S.models = data;
  const srv = data.server || {};
  const enabled = data.local_enabled !== false;
  const items = data.items || [];
  const ready = items.filter(modelReady).length;
  const defaultKey = data.default_model || "";
  const defaultItem = defaultKey ? items.find((m) => m.key === defaultKey) : null;
  const ollama = data.ollama || {};
  const engineText = ollama.running
    ? "Ollama 运行中"
    : (srv.running ? `llama.cpp${srv.model ? " " + srv.model : ""} 运行中` : "暂无运行中的引擎");
  $("modelHint").textContent = `${tr("本地")}${tr(enabled ? "已开启" : "已关闭")} · ${tr(engineText)} · ${items.length} ${tr("个模型")} · ${tr("已下载")} ${ready}`
    + (defaultItem ? ` · ${tr("默认")} ${defaultItem.label || defaultKey}` : "")
    + ` · ${tr("单模型运行，点“加载”会切换当前模型")}`;
  const warn = $("modelDeployWarn");
  if (warn) warn.hidden = enabled;
  renderModelStorage(data.storage);
  renderModelTasks(data);
  renderModelPlatformFilter(data);
  renderModelFilters(items);
  renderModelReco(data.recommendation);
  renderModelRows();
  renderEngineSummary(items);
  renderOllamaPull();
}

/* Ollama 模型已收进内置清单（engine=Ollama），这里保留一个“清单外 tag”入口：
   清单里没有的版本仍可手动拉，拉完自动进模型下拉；装了 Ollama 才显示。 */
function ollamaPlatform() {
  const info = (S.models && S.models.ollama) || null;
  if (info) return info;
  // 老接口没有这个字段时退回引擎与部署页数据
  const list = ((S.deployData && S.deployData.platforms) || S.platforms || []);
  return list.find((x) => x.key === "ollama") || null;
}

function renderOllamaPull() {
  const box = $("ollamaPullBox");
  if (!box) return;
  const p = ollamaPlatform();
  const have = !!(p && (p.managed || p.installed));
  box.hidden = !have;
  const st = (S.models && S.models.ollama && S.models.ollama.pull) || S.ollamaPull || {};
  const partial = (S.models && S.models.ollama && S.models.ollama.partial) || {};
  const orphan = (S.models && S.models.ollama && S.models.ollama.orphan) || {};
  const cleanBtn = $("ollamaCleanupBtn");
  if (cleanBtn) {
    const mb = Number(orphan.bytes || 0) / 2 ** 20;
    cleanBtn.textContent = mb > 0 ? `清理孤儿分片 ${mb >= 1024 ? (mb / 1024).toFixed(2) + " GB" : Math.round(mb) + " MB"}` : "清理孤儿分片";
    cleanBtn.disabled = !(Number(orphan.count || 0) > 0) || !!st.running;
    cleanBtn.title = cleanBtn.disabled
      ? (st.running ? "拉取中不能清理，避免误删当前分片" : "没有需要清理的旧分片")
      : (orphan.msg || "只删除没有被任何模型引用的旧分片");
  }
  const note = $("ollamaPullNote");
  if (note && p) {
    const base = p.running
      ? `Ollama 服务在跑，模型目录 ${p.models_path || ""}`
      : (p.installed ? "Ollama 已安装但服务没在跑：先在「引擎与部署」页点“启动”，再来拉模型" : "");
    const partText = (!st.running && partial.bytes && !orphan.bytes) ? ` · ${partial.msg}` : "";
    note.textContent = base + partText;
    note.title = base + partText;
  }
  renderOllamaPullState(st);
  if (!box.hidden && st.running) pollOllamaWatch();
}

/* 轻量轮询：只在拉取进行中才真的转起来，避免模型仓库页每 3 秒都多打一个请求 */
async function syncModelCatalogForPull() {
  try {
    const data = await api("/api/models");
    S.models = data;
    renderModelRows();
  } catch (e) { /* 拉取过程中接口短暂失败不打断进度条 */ }
}

async function pollOllamaWatch() {
  if (S.pullWatching) return;
  S.pullWatching = true;
  try {
    for (let i = 0; i < 40; i += 1) {
      await new Promise((r) => setTimeout(r, 3000));
      let st;
      try { st = await api("/api/system/local-platforms/ollama/pull"); }
      catch (e) { continue; }
      if (st && st.running) {
        S.ollamaPull = st;
        renderOllamaPullState(st);
        await syncModelCatalogForPull();
      }
      else if (st && S.ollamaPull && S.ollamaPull.running) {
        S.ollamaPull = st;
        renderOllamaPullState(st);
        await loadAll();
        return;
      }
    }
  } finally {
    S.pullWatching = false;
  }
}

function renderOllamaPullState(st) {
  const box = $("ollamaPullProgress");
  if (!box) return;
  const show = !!st && (st.running || st.finished_at || st.ok !== null);
  box.hidden = !show;
  if (!show) return;
  const bar = $("ollamaPullBar");
  if (bar) bar.style.width = `${Math.max(0, Math.min(100, Number(st.pct || 0)))}%`;
  const text = $("ollamaPullText");
  if (text) {
    const head = st.running ? `${st.step || "拉取中"} ${st.pct || 0}%`
      : (st.ok ? (st.step === "已存在" ? "已拉取过" : "拉取完成")
        : (st.step || "失败"));
    text.textContent = `${head} · ${st.msg || ""}`.replace(/\s+/g, " ").trim();
  }
}

async function pollOllamaPull() {
  if (S.pullPolling) return;
  S.pullPolling = true;
  try {
    for (let i = 0; i < 1800; i += 1) {
      let st;
      try { st = await api("/api/system/local-platforms/ollama/pull"); }
      catch (e) { await new Promise((r) => setTimeout(r, 2000)); continue; }
      S.ollamaPull = st;
      renderOllamaPullState(st);
      if (i % 2 === 0) await syncModelCatalogForPull();
      if (!st.running) {
        await loadAll();
        uiToast(st.ok ? (st.msg || "拉取完成") : (st.msg || "拉取失败"));
        return;
      }
      await new Promise((r) => setTimeout(r, 1500));
    }
  } finally {
    S.pullPolling = false;
  }
}

function renderEngineSummary(items) {
  const box = $("engineSummary");
  if (!box) return;
  const need = items.filter((m) => m.installable === false);
  if (!need.length) {
    box.innerHTML = `<div class="engine-empty">当前没有需要独立引擎的模型。</div>`;
    return;
  }
  const catalog = {};
  for (const e of ((S.models && S.models.engine_catalog) || [])) catalog[e.key] = e;
  const groups = new Map();
  for (const m of need) {
    const engine = m.engine || "未标注";
    if (!groups.has(engine)) groups.set(engine, []);
    groups.get(engine).push(m);
  }
  const rows = [...groups.entries()].sort((a, b) => b[1].length - a[1].length || a[0].localeCompare(b[0], "zh-CN"));
  box.innerHTML = rows.map(([engine, list]) => {
    const rec = list.find((m) => m.engine_recommend) || {};
    const ready = list.some((m) => m.engine_ready);
    const info = catalog[rec.engine_recommend_key] || null;
    const hint = rec.engine_text || `需要 ${engine} 独立引擎`;
    let guide = "";
    if (info) {
      const p = info.progress || {};
      const running = !!p.running;
      let action = `<span class="badge ok">已安装</span>`;
      if (!info.installed && info.one_click) {
        action = `<button class="btn small" data-engine-install="${esc(info.key)}" ${running ? "disabled" : ""}>${running ? "安装中…" : "一键安装"}</button>`;
      }
      else if (!info.installed) {
        action = `<button class="btn small" disabled title="${esc(info.blocked || info.install)}">一键安装</button>`;
      }
      guide = `
        <div class="engine-links"><a href="${esc(info.site)}" target="_blank" rel="noreferrer">官网</a><a href="${esc(info.download)}" target="_blank" rel="noreferrer">下载地址</a></div>
        <div class="engine-cmd"><code>${esc(tr(info.install))}</code><button class="btn tiny" data-copy-engine="${esc(info.key)}">复制</button></div>
        <div class="engine-note">${esc(tr(info.note))}</div>
        ${info.blocked ? `<div class="engine-note warn">${esc(info.blocked)}</div>` : ""}
        <div class="engine-actions">${action}</div>
        <div class="engine-progress" data-engine-progress="${esc(info.key)}" ${running ? "" : "hidden"}>
          <span>${esc(tr(p.step || "安装中"))} ${p.pct || 0}%</span>
          <div class="engine-bar"><i style="width:${Math.max(0, Math.min(100, Number(p.pct || 0)))}%"></i></div>
          <div class="engine-log">${esc(tr(p.msg || ""))}</div>
        </div>`;
    }
    return `
    <div class="engine-item">
      <div class="engine-head"><b>${esc(engine)}</b><span>${list.length} 个模型</span></div>
      <div class="engine-rec ${ready ? "ok" : "warn"}">推荐：${esc(rec.engine_recommend || engine)} · ${ready ? "已安装" : "未安装，下载按钮不可用"}</div>
      <div class="engine-models">${list.map((m) => esc(m.label || m.key)).join(" · ")}</div>
      <div class="advice-text">${esc(hint)}</div>
      ${guide}
    </div>`;
  }).join("");
}

function renderService(hw, data, platforms) {
  const srv = data.server || {};
  const hardware = hw || {};
  const list = platforms || ((S.deployData && S.deployData.platforms) || []);
  const lines = [];
  const hasLlama = list.some((p) => p && p.key === "llama.cpp");
  for (const p of list) {
    if (!p || p.key === "custom") continue;
    if (!p.installed && !p.healthy) continue;
    if (p.key === "llama.cpp") {
      lines.push(`llama.cpp · 端口 ${esc(srv.port || 8080)} · ${p.healthy ? "运行中" : "未启动"}${srv.external ? "（外部进程）" : ""}${runtimeSuffix(srv)}${reserveSuffix(srv)}`);
      continue;
    }
    const addr = String(p.base_url || "").replace(/^https?:\/\//, "").replace(/\/v1$/, "");
    lines.push(`${esc(p.name || p.key)} · ${esc(addr || "—")} · ${p.healthy ? "运行中" : "未启动"}`);
  }
  if (!hasLlama && (srv.running || (hw && hw.llama && hw.llama.installed)
      || (S.install && S.install.llama && S.install.llama.installed))) {
    lines.push(`llama.cpp · 端口 ${esc(srv.port || 8080)} · ${srv.running ? "运行中" : "未启动"}${srv.external ? "（外部进程）" : ""}${runtimeSuffix(srv)}${reserveSuffix(srv)}`);
  }
  $("svcRow").innerHTML = `
    <div class="svc"><h3>模型服务</h3>${lines.length ? lines.map((x) => `<p>${x}</p>`).join("") : "<p>本机还没有部署任何本地引擎</p>"}</div>
    <div class="svc"><h3>接口</h3><p><a href="/api/docs" target="_blank" rel="noreferrer">/api/docs</a> · 健康检查 /api/health</p></div>
    <div class="svc"><h3>本机配置</h3><p>${esc(hardware.cpu || "")} · ${gb(hardware.ram_total_gb || 0)} 内存</p></div>
    <div class="svc"><h3>模型目录</h3><p class="mono">${esc(data.models_dir || (hw && hw.models_dir) || "")}</p></div>`;
}

/* ---------------------------------------------------------------- 加载 */
function renderDeployment(hw, models, deploy) {
  S.hw = hw;
  S.deployModels = models;
  S.lastDeployAt = Date.now();
  renderHardware(hw, (deploy || {}).platforms || []);
  renderInstall(hw.install);
  const localData = { ...hw, ...models, ...(deploy || {}),
    local_enabled: deploy ? deploy.enabled : models.local_enabled,
    hardware: models.hardware || hw,
    models_dir: models.models_dir || hw.models_dir };
  renderLocalDeploy(localData);
  renderService(hw, models, (deploy || {}).platforms);
  renderPlatforms(deploy || { platforms: [], selected: ["ollama"], endpoints: {} });
  renderDeployAdvice(hw, (deploy || {}).platforms || []);
  if (hw.install.install && hw.install.install.running) pollInstall();
}

function renderStorage(st) {
  if (!st) return;
  S.storage = st;
  if ($("storageModels")) $("storageModels").value = st.models_dir || "";
  if ($("storagePlatforms")) $("storagePlatforms").value = st.platforms_dir || "";
  const badge = $("storageBadge");
  if (badge) {
    badge.className = "badge good";
    badge.textContent = "已就绪";
  }
  if ($("storageHint")) {
    const platforms = st.platforms_dir || "";
    $("storageHint").textContent = `平台安装位置：${platforms}${st.platforms_dir_exists ? "（已存在）" : "（保存后自动创建）"}`;
  }
  if ($("storagePanel")) {
    $("storagePanel").dataset.defaults = JSON.stringify(st.defaults || {});
  }
}

async function loadStorage() {
  const st = await api("/api/system/storage");
  renderStorage(st);
}

async function saveStorage() {
  const models = ($("storageModels") && $("storageModels").value.trim()) || "";
  const platforms = ($("storagePlatforms") && $("storagePlatforms").value.trim()) || "";
  const btn = $("storageSave");
  const old = btn.textContent;
  btn.disabled = true;
  btn.textContent = "正在准备…";
  try {
    const res = await confirmDanger({
      operation: "system.storage.update",
      target_id: "storage",
      payload: { models_dir: models, platforms_dir: platforms },
    });
    if (!res.confirmed) { btn.disabled = false; btn.textContent = old; return; }
    const st = res.result || {};
    renderStorage(st);
    if ($("storageMsg")) $("storageMsg").textContent = "已保存；正在运行的服务重启后会按新目录加载模型。";
    uiToast("存储位置已保存");
    btn.textContent = "已保存";
    setTimeout(() => { btn.textContent = old; btn.disabled = false; }, 1800);
  } catch (e) {
    if ($("storageMsg")) $("storageMsg").textContent = e.message;
    uiToast(e.message);
    btn.textContent = "保存失败";
    setTimeout(() => { btn.textContent = old; btn.disabled = false; }, 1800);
  }
}

async function loadDeployment(scan = false) {
  const deployUrl = scan ? "/api/system/local-deploy?scan=1" : "/api/system/local-deploy";
  const [hw, models, deploy, storage, home] = await Promise.all([
    api("/api/system/hardware"),
    api("/api/models"),
    api(deployUrl),
    api("/api/system/storage"),
    api("/api/system/engine-home").catch(() => null),
  ]);
  renderDeployment(hw, models, deploy);
  renderStorage(storage);
  if (home) renderEngineHome(home);
}

/* 所有下载与安装产物落在哪：和“整机卸载”配套，用户能自己核对目录 */
function renderEngineHome(data) {
  S.engineHome = data;
  const box = $("engineHomeRows");
  if (box) {
    box.innerHTML = (data.dirs || []).map((d) => `
      <div class="platform-path">
        <span>${esc(d.label)}</span>
        <code title="${esc(d.path)}">${esc(d.path)}</code>
        <em>${esc(d.human || "")}</em>
        <button class="link" data-copy-path="${esc(d.path)}">复制</button>
      </div>`).join("");
  }
  const hint = $("engineHomeHint");
  if (hint) {
    hint.textContent = `根目录 ${data.root}；安装包在 platforms\\.downloads，临时解压在 platforms\\.tmp，pip / HF 缓存在 data\\cache。整个目录可以直接拷走或删掉，不牵连系统目录。`;
  }
  const up = $("uninstallPath");
  if (up && data.uninstall) {
    up.textContent = data.uninstall.bat || data.uninstall.ps1 || `${data.root}\\uninstall.bat`;
  }
}

/* ---------------------------------------------------------------- 开机自启 */
function renderAutostart(st) {
  const badge = $("autostartBadge");
  if (!badge || !st) return;
  const enabled = !!st.enabled;
  const supported = !!st.supported;
  badge.className = "badge " + (!supported ? "warn" : enabled ? "good" : "ok");
  badge.textContent = !supported ? (st.platform === "docker" ? "容器内无需设置" : "当前系统不支持")
    : enabled ? (st.stale ? "有旧启动项" : "已开启") : "未开启";
  const portEl = $("autostartPort");
  if (portEl) portEl.textContent = st.port ? String(st.port) : "—";
  const on = $("autostartOn");
  const off = $("autostartOff");
  if (on) on.hidden = !supported || (enabled && !st.stale);
  if (off) off.hidden = !enabled;
  if (on && !on.hidden) on.textContent = st.stale ? "重新写入当前目录" : "开启开机自启";
  const detail = $("autostartDetail");
  if (detail) {
    let text = st.message || "";
    if (st.path && supported && (enabled || st.stale)) text += ` 位置：${st.path}`;
    detail.textContent = text;
  }
}

async function loadAutostart() {
  try {
    renderAutostart(await api("/api/system/autostart"));
  } catch (e) { /* 接口异常不影响引擎与部署页其他内容 */ }
}

async function toggleAutostart(on) {
  const btn = $(on ? "autostartOn" : "autostartOff");
  const label = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = on ? "正在写入…" : "正在关闭…"; }
  try {
    let st;
    if (on) {
      st = await api("/api/system/autostart", { method: "POST" });
    } else {
      const res = await confirmDanger({ operation: "system.autostart.disable", target_id: "autostart" });
      if (!res.confirmed) { if (btn) { btn.disabled = false; btn.textContent = label; } return; }
      st = res.result || {};
    }
    renderAutostart(st);
    uiToast(st.message || (on ? "已开启开机自启" : "已关闭开机自启"), "good");
  } catch (e) {
    uiToast(e.message || "操作失败", "bad");
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = label; }
  }
}

/* ---------------------------------------------------------------- 桌面快捷方式 */
function renderShortcuts(st) {
  const badge = $("shortcutsBadge");
  if (!badge || !st) return;
  const supported = !!st.supported;
  const exists = (st.items || []).filter((x) => x.exists).length;
  badge.className = "badge " + (!supported ? "warn" : exists ? "good" : "ok");
  badge.textContent = !supported ? (st.platform === "docker" ? "容器内无桌面" : "当前系统不支持")
    : exists ? "已创建" : "未创建";
  const urls = st.urls || {};
  const frontUrl = $("shortcutFrontUrl");
  const consoleUrl = $("shortcutConsoleUrl");
  if (frontUrl) frontUrl.textContent = urls.front || "—";
  if (consoleUrl) consoleUrl.textContent = urls.console || "—";
  const frontLink = $("shortcutFrontLink");
  const consoleLink = $("shortcutConsoleLink");
  if (frontLink && urls.front) frontLink.href = urls.front;
  if (consoleLink && urls.console) consoleLink.href = urls.console;
  const lanEl = $("shortcutLan");
  if (lanEl) {
    if (st.lan_url) {
      lanEl.hidden = false;
      lanEl.textContent = `手机或别的电脑用这个地址：${st.lan_url}`;
    } else {
      lanEl.hidden = true;
    }
  }
  const createBtn = $("shortcutsCreate");
  const removeBtn = $("shortcutsRemove");
  if (createBtn) createBtn.hidden = !supported;
  if (removeBtn) removeBtn.hidden = !exists;
  renderShortcutMode(st, supported);
  const detail = $("shortcutsDetail");
  if (detail) {
    let text = st.message || "";
    if (supported && exists && st.desktop) text += ` 桌面目录：${st.desktop}`;
    detail.textContent = text;
  }
}

async function loadShortcuts() {
  try {
    renderShortcuts(await api("/api/system/shortcuts"));
  } catch (e) { /* 接口异常不影响引擎与部署页其他内容 */ }
}

function renderShortcutMode(st, supported) {
  const modeSel = $("shortcutMode");
  const lanSel = $("shortcutLanIp");
  const customInput = $("shortcutCustomUrl");
  const saveBtn = $("shortcutSaveMode");
  const mode = st.mode || "local";
  if (modeSel) modeSel.value = mode;
  if (saveBtn) saveBtn.hidden = !supported;
  if (lanSel) {
    const ips = st.lan_ips || [];
    const chosen = st.lan_ip || "";
    lanSel.innerHTML = "";
    const list = ips.length ? ips : (chosen ? [{ ip: chosen, iface: "" }] : []);
    for (const item of list) {
      const opt = document.createElement("option");
      opt.value = item.ip;
      opt.textContent = item.iface ? `${item.ip}（${item.iface}）` : item.ip;
      lanSel.appendChild(opt);
    }
    if (chosen) lanSel.value = chosen;
    lanSel.hidden = mode !== "lan" || !list.length;
  }
  if (customInput) {
    customInput.value = st.custom_url || "";
    customInput.hidden = mode !== "custom";
  }
}

function shortcutModePayload() {
  const modeSel = $("shortcutMode");
  const lanSel = $("shortcutLanIp");
  const customInput = $("shortcutCustomUrl");
  return {
    mode: modeSel ? modeSel.value : "local",
    lan_ip: lanSel ? lanSel.value : "",
    custom_url: customInput ? customInput.value.trim() : "",
  };
}

async function saveShortcutMode() {
  const btn = $("shortcutSaveMode");
  const label = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "保存中…"; }
  try {
    const st = await api("/api/system/shortcuts/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(shortcutModePayload()),
    });
    renderShortcuts(st);
    uiToast("地址已保存，下次双击桌面图标生效", "good");
  } catch (e) {
    uiToast(e.message || "保存失败", "bad");
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = label; }
  }
}

function bindShortcutModeEvents() {
  const modeSel = $("shortcutMode");
  if (modeSel) {
    modeSel.addEventListener("change", () => {
      const mode = modeSel.value;
      const lanSel = $("shortcutLanIp");
      const customInput = $("shortcutCustomUrl");
      if (lanSel) lanSel.hidden = mode !== "lan" || !lanSel.options.length;
      if (customInput) {
        customInput.hidden = mode !== "custom";
        if (mode === "custom") customInput.focus();
      }
      const hintEl = $("shortcutModeHint");
      if (hintEl) {
        hintEl.textContent = mode === "lan"
          ? "双击后用局域网地址打开，同一内网的手机和别的电脑也能进；换网络后记得回来改。"
          : mode === "custom"
            ? "填穿透或反代后的完整地址（http:// 或 https://），例如 Cloudflare 隧道域名。"
            : "双击后只用本机 127.0.0.1 打开，不依赖网络。";
      }
    });
  }
}

async function createShortcuts() {  const btn = $("shortcutsCreate");
  const label = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "正在创建…"; }
  try {
    const st = await api("/api/system/shortcuts", { method: "POST" });
    renderShortcuts(st);
    uiToast(st.message || "已创建桌面快捷方式", "good");
  } catch (e) {
    uiToast(e.message || "创建失败", "bad");
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = label; }
  }
}

async function removeShortcuts() {
  const btn = $("shortcutsRemove");
  const label = btn ? btn.textContent : "";
  if (btn) { btn.disabled = true; btn.textContent = "正在删除…"; }
  try {
    const res = await confirmDanger({ operation: "system.shortcuts.remove", target_id: "shortcuts" });
    if (!res.confirmed) { if (btn) { btn.disabled = false; btn.textContent = label; } return; }
    const st = res.result || {};
    renderShortcuts(st);
    uiToast(st.message || "已删除桌面快捷方式", "good");
  } catch (e) {
    uiToast(e.message || "删除失败", "bad");
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = label; }
  }
}

async function loadModelsTab() {
  const models = await api("/api/models");
  S.lastModelsAt = Date.now();
  S.tasks = models.tasks || [];
  renderModels(models);
  if (!S.timer) S.timer = setInterval(refreshLight, 2500);
}

async function loadAll() {
  await loadDeployment(true);
  await loadAutostart();
  await loadShortcuts();
  if (typeof loadUpdatePanel === "function") loadUpdatePanel(false).catch(() => {});
  S.lastModelsAt = Date.now();
  renderModels(S.deployModels);
  clearInterval(S.timer);
  S.timer = setInterval(refreshLight, 2500);
}

async function refreshLight() {
  if (document.hidden) return;
  try {
    if (S.tab === "models") {
      // 有下载/拉取任务时 2 秒一次，闲时 30 秒一次：模型仓库页只是看着，不必每 10 秒重建整页。
      const running = (S.tasks || []).length > 0;
      const gap = running ? 2000 : 30000;
      if (Date.now() - (S.lastModelsAt || 0) < gap) return;
      const m = await api("/api/models");
      S.lastModelsAt = Date.now();
      S.tasks = m.tasks || [];
      renderModels(m);
    } else if (S.tab === "deploy" && Date.now() - (S.lastDeployAt || 0) > 30000) {
      await loadDeployment(false);
    }
  } catch (e) { /* 忽略轮询失败 */ }
}

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) refreshLight();
});

/* ------------------------------------------------------------ 在线找模型 */
const ONLINE_SRC_LABEL = { modelscope: "魔搭 ModelScope", huggingface: "Hugging Face" };

function onlineSelectedSources() {
  const ms = $("onlineSrcMs"), hf = $("onlineSrcHf");
  const out = [];
  if (ms && ms.checked) out.push("modelscope");
  if (hf && hf.checked) out.push("huggingface");
  return out;
}

function openOnlineModal() {
  const m = $("onlineModelModal");
  if (!m) return;
  m.hidden = false;
  m.classList.add("open");
  document.body.classList.add("guide-open");
  setTimeout(() => { const q = $("onlineQuery"); if (q) q.focus(); }, 30);
}

function closeOnlineModal() {
  const m = $("onlineModelModal");
  if (!m) return;
  m.hidden = true;
  m.classList.remove("open");
  document.body.classList.remove("guide-open");
}

function onlineSrcLabel(src) { return ONLINE_SRC_LABEL[src] || String(src || ""); }

async function searchOnlineModels() {
  const q = ($("onlineQuery") && $("onlineQuery").value || "").trim();
  const box = $("onlineResults"), status = $("onlineStatus"), btn = $("onlineSearchBtn");
  if (!q) { if (status) status.textContent = tr("先输入关键词再搜索"); return; }
  const sources = onlineSelectedSources();
  if (!sources.length) { if (status) status.textContent = tr("至少勾选一个模型来源"); return; }
  if (btn) btn.disabled = true;
  if (status) status.textContent = tr("正在检索魔搭和 Hugging Face 镜像…");
  if (box) box.innerHTML = "";
  try {
    const params = new URLSearchParams({ q, source: sources.join(",") });
    const data = await api(`/api/models/online-search?${params}`);
    const items = data.items || [];
    const errs = (data.errors || []).length
      ? ` · ${tr("部分来源不可用")}: ${(data.errors || []).join(", ")}` : "";
    if (status) {
      status.textContent = items.length
        ? `${tr(`找到 ${items.length} 个候选；按本机内存、显存评估适配`)}${errs}`
        : `${tr("没有找到匹配的模型，换个关键词试试")}${errs}`;
    }
    renderOnlineResults(items);
  } catch (e) {
    if (status) status.textContent = `${tr("检索失败")}：${e.message || e}`;
  } finally {
    if (btn) btn.disabled = false;
  }
}

function renderOnlineResults(items) {
  const box = $("onlineResults");
  if (!box) return;
  S.onlineItems = items || [];
  if (!S.onlineItems.length) { box.innerHTML = ""; return; }
  box.innerHTML = S.onlineItems.map((it, i) => {
    const advice = it.advice || {};
    const pros = (it.pros || []).map((p) => `<li>${esc(p)}</li>`).join("");
    const cons = (it.cons || []).map((c) => `<li>${esc(c)}</li>`).join("");
    const meta = [
      tr(modelCategoryLabel(it.category)),
      it.size_bytes ? humanBytes(it.size_bytes) : "",
      it.downloads ? `${it.downloads} ${tr("下载")}` : "",
      it.likes ? `${it.likes} ${tr("赞")}` : "",
      it.license ? String(it.license) : "",
    ].filter(Boolean).join(" · ");
    const reasonText = (it.reason_items || []).map(tr).join("; ");
    const dl = it.downloadable
      ? `<button class="btn small primary" data-odl="${i}">${tr("下载到本机")}</button>`
      : `<span class="badge off" title="${esc(reasonText)}">${tr("暂不能下载")}${reasonText ? ` · ${esc(reasonText)}` : ""}</span>`;
    const home = it.homepage
      ? `<a class="btn small ghost" href="${esc(it.homepage)}" target="_blank" rel="noreferrer">${tr("查看项目")}</a>` : "";
    return `<div class="online-card">
      <div class="online-card-head">
        <div class="online-card-title">
          <b>${esc(it.label || it.repo)}</b>
          <span class="badge ok">${esc(tr(onlineSrcLabel(it.source)))}</span>
          ${adviceBadge(advice)}
        </div>
      </div>
      <div class="online-card-meta">${esc(meta)}</div>
      <div class="online-proscons">
        <div class="online-col"><b>${tr("优点")}</b><ul>${pros || `<li>${tr("暂无")}</li>`}</ul></div>
        <div class="online-col"><b>${tr("缺点 / 注意")}</b><ul>${cons || `<li>${tr("暂无")}</li>`}</ul></div>
      </div>
      <div class="online-actions">${home}${dl}</div>
    </div>`;
  }).join("");
}

async function onlineDownload(it, btn) {
  btn.disabled = true;
  const old = btn.textContent;
  btn.textContent = tr("下载中…");
  try {
    const r = await api("/api/models/online-download", {
      method: "POST",
      body: JSON.stringify({
        source: it.source, repo: it.repo, filename: it.filename,
        size_bytes: it.size_bytes || 0, category: it.category || "text",
        label: it.label || it.repo, note: it.note || "", homepage: it.homepage || "",
      }),
    });
    if (r && r.msg) uiToast(r.msg);
    closeOnlineModal();
    await loadModelsTab();
  } catch (e) {
    uiToast(e.message || "下载失败", "bad");
    btn.disabled = false;
    btn.textContent = old;
  }
}

function bindOnlineEvents() {
  const open = $("onlineModelBtn"), close = $("onlineModelClose"), modal = $("onlineModelModal");
  const query = $("onlineQuery"), search = $("onlineSearchBtn");
  if (open) open.addEventListener("click", openOnlineModal);
  if (close) close.addEventListener("click", closeOnlineModal);
  if (modal) modal.addEventListener("click", (ev) => {
    if (ev.target.closest("[data-online-close]")) closeOnlineModal();
    const btn = ev.target.closest("[data-odl]");
    if (btn) {
      const it = (S.onlineItems || [])[Number(btn.dataset.odl)];
      if (it) onlineDownload(it, btn);
    }
  });
  if (search) search.addEventListener("click", searchOnlineModels);
  if (query) query.addEventListener("keydown", (ev) => { if (ev.key === "Enter") searchOnlineModels(); });
}

bindOnlineEvents();

/* ------------------------------------------------------------ 导入本地模型 */
function openImportModal() {
  const m = $("importModelModal");
  if (!m) return;
  m.hidden = false;
  m.classList.add("open");
  document.body.classList.add("guide-open");
  setTimeout(() => { const p = $("importPath"); if (p) p.focus(); }, 30);
}

function closeImportModal() {
  const m = $("importModelModal");
  if (!m) return;
  m.hidden = true;
  m.classList.remove("open");
  document.body.classList.remove("guide-open");
}

function importPickedItems() {
  return (S.importItems || []).filter((x) => x._pick && x.valid && !x.already);
}

function updateImportPicked() {
  const n = importPickedItems().length;
  const label = $("importPicked"), btn = $("importConfirmBtn");
  if (label) label.textContent = tr(`已选 ${n} 个`);
  if (btn) btn.disabled = n === 0;
}

async function scanImportPath() {
  const path = (($("importPath") && $("importPath").value) || "").trim();
  const box = $("importResults"), status = $("importStatus"), btn = $("importScanBtn");
  if (!path) { if (status) status.textContent = tr("先填一个文件夹或 GGUF 文件的路径"); return; }
  const recursive = !!($("importRecursive") && $("importRecursive").checked);
  if (btn) btn.disabled = true;
  if (status) status.textContent = tr("正在扫描，单个大文件夹可能要等一会儿…");
  if (box) box.innerHTML = "";
  S.importItems = [];
  updateImportPicked();
  try {
    const data = await api("/api/models/import-scan", {
      method: "POST", body: JSON.stringify({ path, recursive }),
    });
    const items = data.items || [];
    S.importItems = items.map((it) => ({ ...it, _pick: it.valid && !it.already }));
    const bad = items.filter((x) => !x.valid).length;
    if (status) {
      status.textContent = items.length
        ? `${tr(`扫描到 ${items.length} 个 GGUF 文件`)}${bad ? ` · ${tr(`其中 ${bad} 个不可用`)}` : ""}${data.truncated ? tr("；结果太多只显示前 300 个") : ""}`
        : tr("这个路径下没有找到 .gguf 文件");
    }
    renderImportResults();
    updateImportPicked();
  } catch (e) {
    if (status) status.textContent = `${tr("扫描失败")}：${e.message || e}`;
  } finally {
    if (btn) btn.disabled = false;
  }
}

function importParentDir(p) {
  const s = String(p || "");
  const i = Math.max(s.lastIndexOf("\\"), s.lastIndexOf("/"));
  return i > 0 ? s.slice(0, i) : s;
}

function renderImportResults() {
  const box = $("importResults");
  if (!box) return;
  const items = S.importItems || [];
  if (!items.length) { box.innerHTML = ""; return; }
  box.innerHTML = items.map((it, i) => {
    const tags = [];
    if (it.quant) tags.push(`<span class="badge cat">${esc(it.quant)}</span>`);
    if (it.already) tags.push(`<span class="badge ok">${tr("已在清单")}</span>`);
    else if (!it.valid) tags.push(`<span class="badge off">${tr("不可用")}</span>`);
    const cls = it.valid && !it.already ? "" : " disabled";
    const checked = it._pick ? " checked" : "";
    return `<label class="import-row${cls}">
      <input type="checkbox" data-ipick="${i}"${checked}${cls ? " disabled" : ""}>
      <span class="import-main">
        <b>${esc(it.name || it.path)}</b>
        <span class="sub">${esc(importParentDir(it.path))}</span>
        ${it.reason ? `<span class="import-why">${esc(tr(it.reason))}</span>` : ""}
      </span>
      <span class="import-meta">${it.size_bytes ? humanBytes(it.size_bytes) : ""}${tags.join("")}</span>
    </label>`;
  }).join("");
}

async function importSelected() {
  const picked = importPickedItems();
  if (!picked.length) return;
  const btn = $("importConfirmBtn");
  if (btn) { btn.disabled = true; btn.textContent = tr("导入中…"); }
  try {
    const r = await api("/api/models/import", {
      method: "POST",
      body: JSON.stringify({
        items: picked.map((x) => ({ path: x.path, label: x.label || "", note: x.note || "",
          category: x.category || "" })),
      }),
    });
    uiToast(r.msg || tr("已导入"), r.skipped && r.skipped.length ? "bad" : "good");
    closeImportModal();
    await loadAll();
  } catch (e) {
    uiToast(e.message || tr("导入失败"), "bad");
    if (btn) { btn.disabled = false; btn.textContent = tr("导入选中"); }
  }
}

function bindImportEvents() {
  const open = $("importModelBtn"), close = $("importModelClose"), modal = $("importModelModal");
  const scan = $("importScanBtn"), ok = $("importConfirmBtn"), path = $("importPath");
  if (open) open.addEventListener("click", openImportModal);
  if (close) close.addEventListener("click", closeImportModal);
  if (modal) {
    modal.addEventListener("click", (ev) => {
      if (ev.target.closest("[data-import-close]")) closeImportModal();
    });
    modal.addEventListener("change", (ev) => {
      const box = ev.target.closest("[data-ipick]");
      if (!box) return;
      const item = (S.importItems || [])[Number(box.dataset.ipick)];
      if (item) item._pick = !!box.checked;
      updateImportPicked();
    });
  }
  if (scan) scan.addEventListener("click", scanImportPath);
  if (ok) ok.addEventListener("click", importSelected);
  if (path) path.addEventListener("keydown", (ev) => { if (ev.key === "Enter") scanImportPath(); });
}

bindImportEvents();

/* ---- ESM 兼容桥：迁移期把其它脚本还要按老名字调用的符号挂回 window ---- */
Object.assign(window, { bindShortcutModeEvents, createShortcuts, loadAll, loadDeployment, loadModelsTab, platformEndpointValues, platformSelection, pollEngineInstall, pollInstall, pollModelDownload, pollOllamaPull, pollOllamaWatch, pollPlatform, removeShortcuts, renderModelFilters, renderModelRows, renderPlatforms, saveShortcutMode, saveStorage, toggleAutostart });

export { adviceBadge, adviceFit, bindShortcutModeEvents, cleanVersion, createShortcuts, engineLines, humanBytes, installPolling, loadAll, loadAutostart, loadDeployment, loadModelsTab, loadShortcuts, loadStorage, modelCategoryLabel, modelHaystack, modelPoints, modelPriority, modelReady, modelSpecChips, ollamaAction, ollamaPlatform, ollamaStatusLine, platformEndpointValues, platformSelection, pollEngineInstall, pollInstall, pollModelDownload, pollOllamaPull, pollOllamaWatch, pollPlatform, prioritizeModels, refreshLight, removeShortcuts, renderAutostart, renderDeployAdvice, renderDeployment, renderEngineHome, renderEngineSummary, renderHardware, renderInstall, renderLocalDeploy, renderLocalStatus, renderModelFilters, renderModelPlatformFilter, renderModelReco, renderModelRows, renderModelStorage, renderModelTasks, renderModels, renderOllamaPull, renderOllamaPullState, renderPlatformProgress, renderPlatforms, renderService, renderShortcutMode, renderShortcuts, renderStorage, reserveSuffix, saveShortcutMode, saveStorage, shortcutModePayload, statusBadge, syncModelCatalogForPull, toggleAutostart };
