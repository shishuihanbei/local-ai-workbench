/* 管理控制台 · 首次部署向导
   只出现在控制台：硬件体检 + 平台推荐 + 模型推荐 + 一键部署。
   - 管理员第一次进控制台自动弹一次；之后靠顶栏「部署向导」按钮打开
   - 平台已装好时按钮显示「平台已部署」，模型没下好可以单独点「下载所选模型」
   - 部署中关掉弹窗也没关系：顶栏出现进度胶囊，点它回来看状态 */
/* 已迁到 ES Module：共享请求层 / DOM 工具从 shared 直接 import；其余对外符号走文件末尾的兼容桥。 */
import { api } from "./shared/api.js";
import { esc, uiToast, $ } from "./shared/dom.js";

const WOB = { data: null, platform: "", tag: "", poll: 0, chipTimer: 0, running: false, done: false, deploying: "", last: null };

const WOB_FIT = { good: "合适", ok: "能用", warn: "勉强", bad: "不建议" };

function wobEl(id) { return $(id); }

function wobFmtSize(n) { return n ? `${Number(n).toFixed(1)}GB` : "—"; }

function wobShowChip(text, tone) {
  const chip = wobEl("obWizardChip");
  if (!chip) return;
  if (!text) { chip.hidden = true; chip.className = "btn ghost obw-status"; return; }
  chip.hidden = false;
  chip.className = "btn ghost obw-status" + (tone ? " " + tone : "");
  wobEl("obWizardChipText").textContent = text;
}

function wobChipFromJob(job) {
  if (!job) { wobShowChip(""); return; }
  if (job.running) { wobShowChip(`部署中 ${Math.max(3, Math.round(Number(job.pct) || 0))}%`); return; }
  if (job.error) { wobShowChip("部署失败", "bad"); return; }
  if (job.ok) {
    wobShowChip("部署完成", "good");
    clearTimeout(WOB.chipTimer);
    WOB.chipTimer = setTimeout(() => { if (!WOB.running) wobShowChip(""); }, 30000);
    return;
  }
  wobShowChip("");
}

function wobPlatform() {
  return (WOB.data?.platform?.options || []).find((p) => p.key === WOB.platform) || {};
}

function wobModel() {
  return ((WOB.data?.models?.groups || [])[0]?.options || []).find((m) => m.tag === WOB.tag) || {};
}

function wobDeployedPlatforms(d) {
  return ((d && d.platform && d.platform.options) || []).filter((p) => p && p.installed);
}

function wobDeployedText(d) {
  const list = wobDeployedPlatforms(d);
  if (!list.length) return "还没有部署任何平台";
  return list.map((p) => {
    const ver = String(p.version || "").replace(/^.*?version is\s*/i, "").trim();
    return ver ? `${p.name} ${ver}` : p.name;
  }).join("、");
}

function wobHardwareRows(hw, d, m) {
  const gpu = hw.gpu
    ? `${hw.gpu}${hw.gpu_more ? "（多卡）" : ""} · ${hw.vram_gb || 0}GB 显存`
    : (hw.integrated_only ? "只有核显，按 CPU 跑" : "没有独立显卡，按 CPU 跑");
  return [
    ["处理器", `${hw.cpu}${hw.cores ? ` · ${hw.cores} 线程` : ""}`],
    ["内存", `${hw.ram_total_gb}GB（当前可用 ${hw.ram_free_gb}GB）`],
    ["显卡", gpu],
    ["模型盘", `剩余 ${hw.disk_free_gb}GB`],
    ["系统", `${hw.os}${hw.avx2 ? " · 支持 AVX2" : " · 不支持 AVX2"}`],
    ["已部署平台", wobDeployedText(d)],
    ["默认模型", m && m.tag ? `${m.tag} · ${m.installed ? "已下载" : "还没下载"}` : "未选择"],
  ].map(([k, v]) => `<div class="obw-hw-item"><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join("");
}

function wobPlatformCard(p) {
  const on = p.key === WOB.platform;
  const badge = p.recommended ? `<i class="obw-tag rec">推荐</i>`
    : (p.installed ? `<i class="obw-tag ok">已安装</i>` : `<i class="obw-tag">备选</i>`);
  return `<label class="obw-platform${on ? " on" : ""}" data-wob-platform="${esc(p.key)}">
    <div class="obw-platform-head">
      <input type="radio" name="wobPlatform" value="${esc(p.key)}"${on ? " checked" : ""}>
      <b>${esc(p.name)}</b>${badge}
    </div>
    <div class="obw-cols">
      <div><span class="obw-col-title">优点</span><ul>${(p.pros || []).map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>
      <div><span class="obw-col-title bad">缺点</span><ul>${(p.cons || []).map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>
    </div>
    ${p.recommended && p.reason ? `<p class="obw-note">${esc(p.reason)}</p>` : ""}
  </label>`;
}

function wobModelChip(m) {
  const on = m.tag === WOB.tag;
  const state = m.installed ? "已下载" : (WOB_FIT[m.fit] || "能用");
  return `<button type="button" class="obw-chip${on ? " on" : ""}" data-wob-model="${esc(m.tag)}">
    <b>${esc(m.label || m.tag)}</b>
    <span>${esc(wobFmtSize(m.size_gb))} · ${esc(state)}</span>
  </button>`;
}

function wobRender() {
  const d = WOB.data;
  if (!d) return;
  const grade = d.grade || {};
  const installed = wobDeployedPlatforms(d);
  if (installed.length && !installed.some((p) => p.key === WOB.platform)) WOB.platform = installed[0].key;
  const deployed = installed.length > 0;
  const title = $("obWizardTitle");
  if (title) title.textContent = deployed ? "这台机器已经部署好了" : "先给这台机器配个合适的模型";
  const lead = document.querySelector(".obw-lead");
  if (lead) lead.textContent = deployed
    ? "硬件体检和已部署的平台都在下面；模型还没下好可以直接补，不用再选平台。"
    : "硬件体检、部署平台、默认模型都在这儿选好，点一次就开始装；装的时候可以关掉，顶部会显示进度。";
  $("obWizardGrade").textContent = grade.level ? `${grade.level} · ${grade.label}` : "";
  $("obWizardGradeText").textContent = grade.text || "";
  const m = wobModel();
  $("obWizardHw").innerHTML = wobHardwareRows(d.hardware || {}, d, m);
  // 平台已装好就不用再让用户挑一遍；模型下好了也一样收起
  $("obWizardPlatformSec").hidden = deployed;
  $("obWizardModelSec").hidden = !!m.installed;
  const modelStep = document.querySelector("#obWizardModelSec .obw-sec-head b");
  if (modelStep) modelStep.textContent = deployed ? "2 · 默认模型" : "3 · 默认模型";
  const warn = d.warnings || [];
  $("obWizardWarn").hidden = !warn.length;
  $("obWizardWarn").innerHTML = warn.map((x) => `<p>· ${esc(x)}</p>`).join("");
  $("obWizardPlatforms").innerHTML = (d.platform?.options || []).map(wobPlatformCard).join("");

  const group = (d.models?.groups || [])[0];
  $("obWizardModels").innerHTML = group
    ? `<div class="obw-chips">${group.options.map(wobModelChip).join("")}</div>
       <p class="obw-sub">${esc(group.label || "")}${group.why ? `：${esc(group.why)}` : ""}</p>`
    : `<p class="obw-sub">没有读到模型推荐，可到「引擎与部署」页手动处理。</p>`;

  $("obWizardModelDetail").innerHTML = m.tag ? `
    <div class="obw-cols">
      <div><span class="obw-col-title">优点</span><ul>${(m.pros || []).map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>
      <div><span class="obw-col-title bad">缺点</span><ul>${(m.cons || []).map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>
    </div>
    <p class="obw-note">${esc(m.label || m.tag)} · ${m.min_vram ? `需要 ${m.min_vram}GB 显存` : `纯 CPU 需要 ${m.min_ram}GB 内存`} · 适配度：${esc(WOB_FIT[m.fit] || "能用")}</p>` : "";
  wobButtons();
}

function wobButtons() {
  const p = wobPlatform();
  const m = wobModel();
  const dep = $("obWizardDeploy");
  const dl = $("obWizardModel");
  if (!dep) return;
  const running = WOB.running;
  if (p.installed) {
    dep.textContent = "平台已部署";
    dep.disabled = true;
  } else {
    dep.textContent = running ? "部署中…" : "一键部署安装";
    dep.disabled = running;
  }
  if (dl) {
    const needModel = !!p.installed && !!WOB.tag && !m.installed;
    dl.hidden = !(needModel && !running);
    dl.disabled = running;
    dl.textContent = `下载 ${WOB.tag}`;
  }
  const later = $("obWizardLater");
  if (later) later.textContent = (p.installed && m.installed) ? "关闭" : "稍后再说";
  $("obWizardHint").textContent = running
    ? "正在部署，关掉弹窗也会接着装，顶部会显示进度"
    : (p.installed
      ? (m.tag && m.installed ? `${p.name} 和 ${m.tag} 都已就绪` : `${p.name} 已部署，所选模型还没下载`)
      : `将安装 ${p.name || "平台"}${WOB.tag ? `，并下载 ${WOB.tag}` : ""}`);
}

function wobProgress(pct, msg, tone) {
  const wrap = $("obWizardProgress");
  if (!wrap) return;
  wrap.hidden = false;
  wrap.classList.toggle("failed", tone === "bad");
  $("obWizardProgressBar").style.width = `${Math.max(3, Math.min(100, Number(pct) || 0))}%`;
  $("obWizardProgressMsg").textContent = msg || "";
}

function wobOpenModal() {
  const modal = $("obWizardModal");
  if (!modal) return;
  modal.classList.add("open");
  modal.hidden = false;
  document.body.classList.add("guide-open");
}

function wobCloseModal(keepPoll) {
  const modal = $("obWizardModal");
  if (!modal) return;
  modal.classList.remove("open");
  modal.hidden = true;
  document.body.classList.remove("guide-open");
  if (!keepPoll && WOB.poll) { clearInterval(WOB.poll); WOB.poll = 0; }
}

async function wobLoad() {
  const d = await api("/api/onboarding");
  WOB.data = d;
  WOB.platform = d.platform?.recommended || "ollama";
  WOB.tag = d.models?.default_tag || "";
  WOB.running = !!(d.job && d.job.running);
  return d;
}

function wobApplyJob(job) {
  if (!job) return;
  WOB.last = job;
  WOB.running = !!job.running;
  if (job.running) {
    wobProgress(job.pct || 5, job.msg || "正在部署…");
    $("obWizardDeploy").textContent = "部署中…";
    $("obWizardDeploy").disabled = true;
    $("obWizardHint").textContent = "正在部署，关掉弹窗也会接着装，顶部会显示进度";
    return;
  }
  if (job.error) {
    wobProgress(100, job.error, "bad");
    $("obWizardDeploy").textContent = "重试部署";
    $("obWizardDeploy").disabled = false;
    $("obWizardHint").textContent = "上次没装完，重试会接着用已下载的部分";
    return;
  }
  if (job.ok && job.finished_at) {
    wobProgress(100, job.msg || "部署完成，可以开始用了");
    $("obWizardDeploy").textContent = "开始使用";
    $("obWizardDeploy").disabled = false;
    $("obWizardHint").textContent = "部署完成，可以开始用了";
    return;
  }
  wobButtons();
}

async function wobOpen() {
  wobShowChip();
  try { await wobLoad(); } catch (e) { uiToast("读不到部署向导，请稍后再试", "bad"); return; }
  wobRender();
  let job = null;
  try { job = await api("/api/onboarding/progress"); } catch (e) { /* 用已有状态 */ }
  wobApplyJob(job);
  wobChipFromJob(job);
  wobOpenModal();
  if (job && job.running) {
    WOB.deploying = WOB.deploying || WOB.tag;
    wobPoll();
  }
}

function wobPoll() {
  if (WOB.poll) clearInterval(WOB.poll);
  WOB.poll = setInterval(async () => {
    let job = null;
    try { job = await api("/api/onboarding/progress"); } catch (e) { return; }
    wobApplyJob(job);
    wobChipFromJob(job);
    if (!job.running) {
      clearInterval(WOB.poll);
      WOB.poll = 0;
      if (job.ok) {
        WOB.done = true;
        wobMarkDone(true);
        uiToast("部署完成，模型已就绪");
        if (typeof loadDeployment === "function") loadDeployment().catch(() => {});
      } else {
        uiToast(job.error || job.msg || "部署没完成", "bad");
      }
    }
  }, 2500);
}

async function wobMarkDone(silent) {
  try { await api("/api/onboarding/done", { method: "POST", body: {} }); } catch (e) { /* 记不上不影响使用 */ }
  WOB.done = true;
  if (!silent) uiToast("已记录，下次进控制台不再自动弹这个向导");
}

async function wobDeploy(onlyModel) {
  const dep = $("obWizardDeploy");
  const dl = $("obWizardModel");
  if (WOB.done && WOB.last && WOB.last.ok && !onlyModel) { wobCloseModal(); return; }
  [dep, dl].forEach((b) => { if (b) b.disabled = true; });
  if (!onlyModel) dep.textContent = "正在启动…";
  if (onlyModel) dl.textContent = "正在启动下载…";
  try {
    const r = await api("/api/onboarding/deploy", { method: "POST", body: { platform: WOB.platform, tag: WOB.tag } });
    if (!r.ok) throw new Error(r.msg || "部署没启动");
    WOB.running = true;
    WOB.deploying = WOB.tag;
    WOB.last = { running: true, pct: 6, msg: r.msg || "已开始部署…" };
    wobProgress(6, r.msg || "已开始部署…");
    wobChipFromJob(WOB.last);
    uiToast(r.msg || "已开始部署");
    wobPoll();
  } catch (e) {
    uiToast(e.message || "部署没启动", "bad");
    wobButtons();
    if (WOB.last && WOB.last.error) wobProgress(100, WOB.last.error, "bad");
  }
}

function wobDismiss() {
  const wasRunning = WOB.running;
  wobCloseModal(wasRunning);
  wobMarkDone(wasRunning);
  if (wasRunning) uiToast("已最小化，顶部会显示部署进度，点它随时回来看");
}

document.addEventListener("click", (ev) => {
  const plat = ev.target.closest("[data-wob-platform]");
  if (plat) {
    WOB.platform = plat.dataset.wobPlatform;
    wobRender();
    return;
  }
  const chip = ev.target.closest("[data-wob-model]");
  if (chip) {
    WOB.tag = chip.dataset.wobModel;
    wobRender();
    return;
  }
  if (ev.target.closest("[data-obw-close]")) wobDismiss();
});

document.addEventListener("DOMContentLoaded", () => {
  const close = wobEl("obWizardClose");
  if (close) close.addEventListener("click", wobDismiss);
  const later = wobEl("obWizardLater");
  if (later) later.addEventListener("click", wobDismiss);
  const dep = wobEl("obWizardDeploy");
  if (dep) dep.addEventListener("click", () => wobDeploy(false));
  const dl = wobEl("obWizardModel");
  if (dl) dl.addEventListener("click", () => wobDeploy(true));
  const btn = wobEl("obWizardBtn");
  if (btn) btn.addEventListener("click", wobOpen);
  const chipBtn = wobEl("obWizardChip");
  if (chipBtn) chipBtn.addEventListener("click", wobOpen);
  setTimeout(wobMaybeFirstRun, 1200);
});

/* 第一次进控制台自动弹一次；没登录就先等登录态 */
function wobMaybeFirstRun() {
  let tries = 0;
  const tick = async () => {
    tries += 1;
    if (!signedIn()) {
      if (tries < 20) setTimeout(tick, 1500);
      return;
    }
    let d = null;
    try { d = await api("/api/onboarding"); } catch (e) { return; }
    WOB.data = d;
    if (!d.show) { return; }
    WOB.platform = d.platform?.recommended || "ollama";
    WOB.tag = d.models?.default_tag || "";
    wobRender();
    wobApplyJob(d.job);
    wobChipFromJob(d.job);
    wobOpenModal();
    if (d.job && d.job.running) wobPoll();
  };
  tick();
}

/* ---- ESM 兼容桥：迁移期把其它脚本还要按老名字调用的符号挂回 window ---- */

export { WOB, WOB_FIT, wobApplyJob, wobButtons, wobChipFromJob, wobCloseModal, wobDeploy, wobDeployedPlatforms, wobDeployedText, wobDismiss, wobEl, wobFmtSize, wobHardwareRows, wobLoad, wobMarkDone, wobMaybeFirstRun, wobModel, wobModelChip, wobOpen, wobOpenModal, wobPlatform, wobPlatformCard, wobPoll, wobProgress, wobRender, wobShowChip };
