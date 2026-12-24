/* 控制台 · 版本更新：检查 GitHub Release / Tag、一键更新、重启后自动恢复 */
/* 已迁到 ES Module：共享请求层 / DOM 工具从 shared 直接 import；其余对外符号走文件末尾的兼容桥。 */
import { api } from "./shared/api.js";
import { uiToast, confirmInline, $ } from "./shared/dom.js";
import { confirmDanger } from "./shared/danger.js";
const UPDATE_BUSY_STATES = new Set(["downloading", "checking", "backup", "applying", "restarting", "restoring", "cancelling"]);
const UPDATE_CANCELLABLE_STATES = new Set(["downloading", "checking", "backup"]);

function setBadge(text, kind) {
  const badge = $("updateBadge");
  if (!badge) return;
  badge.textContent = text;
  badge.className = "badge" + (kind ? " " + kind : "");
}

function runtimeBlocked(info) {
  return !!(info && info.runtime && info.runtime.supported === false);
}

function renderHeader(info, status) {
  const btn = $("headerUpdateBtn");
  const text = $("headerUpdateText");
  const dot = $("headerUpdateDot");
  const tag = $("apiTag");
  if (!btn || !text) return;
  const cur = (info && info.current) || (status && status.current) || "";
  if (tag && cur) tag.textContent = `API ${cur}`;
  const state = status && status.state;
  const busy = !!(status && (status.busy || UPDATE_BUSY_STATES.has(state)));
  btn.classList.remove("warn", "bad", "busy", "cancel");
  dot && (dot.hidden = true);
  if (busy) {
    const pct = Math.max(0, Math.min(100, Number(status.progress) || 0));
    const cancellable = UPDATE_CANCELLABLE_STATES.has(state) || state === "cancelling";
    if (state === "cancelling") text.textContent = "正在取消…";
    else if (cancellable) text.textContent = `取消更新 ${pct}%`;
    else text.textContent = `更新中 ${pct}%`;
    btn.classList.add(cancellable ? "cancel" : "busy");
    btn.disabled = !cancellable;
    btn.title = cancellable
      ? "更新还没开始替换代码，点一下取消；已下载的临时文件会清理，当前版本不变"
      : "代码替换或重启已经开始，不能中断；完成后会自动刷新";
    return;
  }
  btn.disabled = false;
  if (state === "cancelled") {
    text.textContent = "更新已取消";
    btn.classList.add("warn");
    btn.title = "已取消更新，当前版本没有被改动；点一下重新检查";
    return;
  }
  if (state === "error") {
    text.textContent = "更新失败 · 重试";
    btn.classList.add("bad");
    btn.title = (status && (status.error || status.message)) || "上次更新失败，点一下重试";
    return;
  }
  if (state === "done" && status && status.restored && !(info && (info.has_update || info.skipped))) {
    text.textContent = status.target ? `已回滚到 ${status.target}` : "已回滚";
    btn.title = "上次更新已回滚到备份版本；点一下重新检查新版本";
    return;
  }
  if (runtimeBlocked(info)) {
    text.textContent = "容器部署";
    btn.title = info.runtime.reason || "容器部署请在宿主机更新镜像";
    return;
  }
  if (info && info.has_update && info.latest) {
    text.textContent = `更新到 ${info.latest.tag}`;
    btn.classList.add("warn");
    if (dot) dot.hidden = false;
    btn.title = `发现新版本 ${info.latest.tag}，点一下立即更新`;
  } else if (info && info.skipped && info.latest) {
    text.textContent = `已跳过 ${info.latest.tag}`;
    btn.title = `已跳过这个版本；要去引擎与引擎与部署页点「取消跳过」或「仍要更新」才会装`;
  } else if (info) {
    text.textContent = "已是最新";
    btn.title = "已经是最新版本，点一下重新检查";
  } else {
    text.textContent = "检查更新";
  }
}

function setProgress(status) {
  const progress = $("updateProgress");
  const bar = $("updateBar");
  const text = $("updateStatus");
  if (!progress || !bar || !text) return;
  const pct = Math.max(0, Math.min(100, Number(status && status.progress) || 0));
  const show = !!status && (!!status.message || pct > 0) &&
    (UPDATE_BUSY_STATES.has(status.state) || status.state === "done" ||
     status.state === "error" || status.state === "cancelled");
  progress.hidden = !show;
  bar.style.width = pct + "%";
  text.textContent = (status && status.message) || "";
}

function setError(message) {
  const el = $("updateError");
  if (!el) return;
  el.textContent = message || "";
  el.hidden = !message;
}

function renderInfo(info) {
  const current = $("updateCurrent");
  const latestWrap = $("updateLatestWrap");
  const latest = $("updateLatest");
  const notes = $("updateNotes");
  const applyBtn = $("updateApplyBtn");
  const skipBtn = $("updateSkipBtn");
  const resumeBtn = $("updateResumeBtn");
  if (current) current.textContent = (info && info.current) || "—";
  if (latestWrap) latestWrap.hidden = !(info && info.latest);
  if (latest) {
    const l = info && info.latest;
    latest.textContent = l ? (l.name || l.tag || "—") : "—";
  }
  if (notes) {
    const raw = info && info.latest && info.latest.body ? String(info.latest.body).trim() : "";
    notes.textContent = raw;
    notes.hidden = !raw;
  }
  const runtimeNote = $("updateRuntimeNote");
  if (runtimeNote) {
    const reason = runtimeBlocked(info) ? info.runtime.reason : "";
    runtimeNote.textContent = reason;
    runtimeNote.hidden = !reason;
  }
  if (applyBtn) {
    const canApply = !!(info && (info.has_update || info.skipped) && !runtimeBlocked(info));
    applyBtn.hidden = !canApply;
    applyBtn.textContent = info && info.latest
      ? (info.skipped ? `仍要更新到 ${info.latest.tag}` : `立即更新到 ${info.latest.tag}`)
      : "立即更新";
  }
  if (skipBtn) skipBtn.hidden = !(info && info.has_update && !runtimeBlocked(info));
  if (resumeBtn) resumeBtn.hidden = !(info && info.skipped);
  if (!info) return;
  const restoredDone = !!(S.updateStatus && S.updateStatus.state === "done" && S.updateStatus.restored
    && !info.has_update && !info.skipped);
  if (restoredDone) setBadge("已回滚", "good");
  else if (info.has_update) setBadge("有新版本", "warn");
  else if (info.skipped) setBadge("已跳过此版本", "warn");
  else setBadge("已是最新", "good");
  renderHeader(info, S.updateStatus);
}

function renderStatus(status) {
  if (!status) return;
  const current = $("updateCurrent");
  if (current && status.current) current.textContent = status.current;
  setProgress(status);
  setError(status.state === "error" ? (status.error || status.message || "更新失败") : "");
  const retry = $("updateRetryBtn");
  if (retry) retry.hidden = status.state !== "error";
  const applyBtn = $("updateApplyBtn");
  const checkBtn = $("updateCheckBtn");
  const skipBtn = $("updateSkipBtn");
  const resumeBtn = $("updateResumeBtn");
  const rollbackBtn = $("updateRollbackBtn");
  const cancelBtn = $("updateCancelBtn");
  const busy = !!status.busy || UPDATE_BUSY_STATES.has(status.state);
  const cancellable = UPDATE_CANCELLABLE_STATES.has(status.state) || status.state === "cancelling";
  const hasUpdate = !!(S.update && S.update.has_update);
  const skipped = !!(S.update && S.update.skipped);
  if (applyBtn) {
    applyBtn.disabled = busy;
    if (hasUpdate || skipped) applyBtn.hidden = false;
  }
  if (checkBtn) checkBtn.disabled = busy;
  if (skipBtn) skipBtn.disabled = busy;
  if (resumeBtn) resumeBtn.disabled = busy;
  if (rollbackBtn) rollbackBtn.disabled = busy;
  if (cancelBtn) {
    cancelBtn.hidden = !cancellable;
    cancelBtn.disabled = status.state === "cancelling";
    cancelBtn.textContent = status.state === "cancelling" ? "正在取消…" : "取消更新";
  }
  if (status.state === "done") {
    if (hasUpdate) {
      setBadge("有新版本", "warn");
    } else {
      setBadge(status.restored ? "已回滚" : "已更新", "good");
      if (applyBtn) applyBtn.hidden = true;
    }
    if (!hasUpdate && status.target) {
      const key = "wb_update_reloaded_" + status.target;
      let already = false;
      try { already = sessionStorage.getItem(key) === "1"; } catch (e) { /* 忽略 */ }
      const fresh = (Date.now() / 1000 - Number(status.updated_at || 0)) < 900;
      if (fresh && !already) {
        try { sessionStorage.setItem(key, "1"); } catch (e) { /* 忽略 */ }
        setTimeout(() => location.reload(), 1200);
      }
    }
  } else if (status.state === "error") {
    // T24-02：回滚相关失败要按回滚语义显示，不能一律写成“更新失败/回滚到旧版本”。
    if (status.rollback_state === "interrupted") setBadge("回滚未完成", "warn");
    else if (status.rollback_state === "failed" || status.rollback_state === "needs_manual") setBadge("回滚失败", "bad");
    else setBadge("更新失败", "bad");
  } else if (status.state === "cancelled") {
    setBadge("已取消", "warn");
  } else if (busy) {
    setBadge(`更新中 ${Math.max(0, Math.min(100, Number(status.progress) || 0))}%`, "warn");
  }
  S.updateBusy = busy;
  renderHeader(S.update, status);
}

function stopUpdatePoll() {
  if (S.updateTimer) {
    clearInterval(S.updateTimer);
    S.updateTimer = null;
  }
  S.updateRestartProbe = false;
}

function startUpdatePoll() {
  if (S.updateTimer) return;
  S.updateRestartProbe = false;
  S.updateTimer = setInterval(pollUpdateStatus, 1500);
}

async function probeRestarted() {
  const target = S.updateStatus && S.updateStatus.target;
  if (!target || S.updateRestartProbe) return;
  S.updateRestartProbe = true;
  setBadge("正在重启", "warn");
  setProgress({ state: "restarting", progress: 96, message: "服务正在重启，等待新版本上线…" });
  const key = "wb_update_reloaded_" + target;
  const started = Date.now();
  const tick = async () => {
    if (!S.updateRestartProbe) return;
    try {
      const sr = await fetch("/api/system/update/status", { cache: "no-store", credentials: "same-origin" });
      if (sr.ok) {
        const st = await sr.json();
        if (st.state === "error") {
          S.updateStatus = st;
          S.updateRestartProbe = false;
          renderStatus(st);
          await loadUpdatePanel(false);
          return;
        }
      }
      const r = await fetch("/api/health", { cache: "no-store", credentials: "same-origin" });
      const d = await r.json();
      if (d && d.version && String(d.version).replace(/^v/i, "") === String(target).replace(/^v/i, "")) {
        try { sessionStorage.setItem(key, "1"); } catch (e) { /* 忽略 */ }
        setBadge("已更新", "good");
        setProgress({ state: "done", progress: 100, message: "新版本已上线，正在刷新页面…" });
        setTimeout(() => location.reload(), 1200);
        return;
      }
    } catch (e) { /* 服务还在重启 */ }
    if (Date.now() - started > 120000) {
      S.updateRestartProbe = false;
      setBadge("重启超时", "bad");
      setError("更新后服务没有在 2 分钟内恢复。请查看 data\\updates\\apply.log，或手动运行 start.bat。");
      return;
    }
    setTimeout(tick, 2000);
  };
  setTimeout(tick, 1000);
}

async function pollUpdateStatus() {
  try {
    const st = await api("/api/system/update/status");
    S.updateStatus = st;
    renderStatus(st);
    const busy = !!st.busy || UPDATE_BUSY_STATES.has(st.state);
    if (!busy) {
      stopUpdatePoll();
      if (st.state === "done" || st.state === "error" || st.state === "cancelled") await loadUpdatePanel(false);
    }
  } catch (e) {
    if (S.updateStatus && UPDATE_BUSY_STATES.has(S.updateStatus.state)) {
      stopUpdatePoll();
      probeRestarted();
    }
  }
}

async function loadUpdateStatus() {
  try {
    const st = await api("/api/system/update/status");
    S.updateStatus = st;
    renderStatus(st);
    const busy = !!st.busy || UPDATE_BUSY_STATES.has(st.state);
    if (busy) startUpdatePoll();
  } catch (e) { /* 页面可能刚重启，下一次加载再取 */ }
}

async function loadUpdatePanel(force) {
  const now = Date.now();
  if (!force && S.update && now - (S.updateLoadedAt || 0) < 60000) {
    renderInfo(S.update);
    loadRollback().catch(() => {});
    return true;
  }
  const checkBtn = $("updateCheckBtn");
  const old = checkBtn ? checkBtn.textContent : "";
  if (checkBtn) {
    checkBtn.disabled = true;
    checkBtn.textContent = "检查中…";
  }
  try {
    const info = await api("/api/system/update/check" + (force ? "?force=1" : ""));
    S.update = info;
    S.updateLoadedAt = Date.now();
    renderInfo(info);
    setError("");
    await loadUpdateStatus();
    await loadRollback();
    return true;
  } catch (e) {
    setBadge("检查失败", "bad");
    setError(e.message || "检查更新失败，请检查网络或 GitHub 加速设置");
    return false;
  } finally {
    if (checkBtn) {
      checkBtn.disabled = false;
      checkBtn.textContent = old || "检查更新";
    }
  }
}

async function applyUpdate() {
  const info = S.update;
  if (!info || !info.latest) { uiToast("请先检查更新", "bad"); return; }
  if (runtimeBlocked(info)) { uiToast(info.runtime.reason, "warn"); return; }
  const tag = info.latest.tag;
  const btn = $("updateApplyBtn");
  if (btn) { btn.disabled = true; btn.textContent = "正在准备…"; }
  try {
    const res = await confirmDanger({
      operation: "system.update.apply",
      target_id: String(tag),
      payload: { tag },
    });
    if (!res.confirmed) {
      if (btn) { btn.disabled = false; btn.textContent = `立即更新到 ${tag}`; }
      return;
    }
    const r = res.result || {};
    if (!r.ok) {
      uiToast(r.msg || "无法开始更新", "bad");
      if (btn) { btn.disabled = false; btn.textContent = `立即更新到 ${tag}`; }
      return;
    }
    uiToast(r.msg || "已开始更新", "good");
    S.updateStatus = { state: "downloading", progress: 1, target: tag, message: "正在下载更新包…", busy: true };
    renderStatus(S.updateStatus);
    startUpdatePoll();
  } catch (e) {
    uiToast(e.message, "bad");
    if (btn) { btn.disabled = false; btn.textContent = `立即更新到 ${tag}`; }
  }
}

async function cancelUpdate() {
  const st = S.updateStatus || {};
  if (st.state === "cancelling") { uiToast("正在取消更新，请稍候", "warn"); return; }
  if (!UPDATE_CANCELLABLE_STATES.has(st.state)) {
    uiToast("代码替换或重启已经开始，不能安全取消；请等待完成", "warn");
    return;
  }
  const tag = st.target || (S.update && S.update.latest && S.update.latest.tag) || "";
  const ok = await confirmInline(
    `取消更新${tag ? ` ${tag}` : ""}？已经下载的临时文件会清理，当前版本不会改动。`,
    "取消更新");
  if (!ok) return;
  const btn = $("updateCancelBtn");
  if (btn) { btn.disabled = true; btn.textContent = "正在取消…"; }
  try {
    const r = await api("/api/system/update/cancel", { method: "POST", body: {} });
    if (!r.ok) {
      uiToast(r.msg || "无法取消更新", "bad");
      renderStatus(S.updateStatus);
      return;
    }
    uiToast(r.msg || "正在取消更新", "good");
    S.updateStatus = { ...(S.updateStatus || {}), state: "cancelling",
      message: "正在取消更新，清理已下载的临时文件…" };
    renderStatus(S.updateStatus);
    startUpdatePoll();
  } catch (e) {
    uiToast(e.message, "bad");
    renderStatus(S.updateStatus);
  }
}

async function skipCurrent() {
  const latest = S.update && S.update.latest;
  if (!latest) { uiToast("请先检查更新", "bad"); return; }
  const ok = await confirmInline(
    `跳过 ${latest.tag}？之后有新版本仍会提醒；也可以随时点「取消跳过」。`,
    "跳过此版本");
  if (!ok) return;
  try {
    const r = await api("/api/system/update/skip", { method: "POST", body: { tag: latest.tag } });
    if (!r.ok) { uiToast(r.msg || "跳过失败", "bad"); return; }
    S.update = { ...(S.update || {}), has_update: false, skipped: true, skipped_tag: latest.tag };
    renderInfo(S.update);
    uiToast(r.msg || "已跳过这个版本", "good");
  } catch (e) {
    uiToast(e.message, "bad");
  }
}

async function resumeSkipped() {
  try {
    const r = await api("/api/system/update/skip", { method: "DELETE" });
    uiToast(r.msg || "已取消跳过", "good");
    await loadUpdatePanel(true);
  } catch (e) {
    uiToast(e.message, "bad");
  }
}

async function loadRollback() {
  const box = $("updateRollbackBox");
  const text = $("updateRollbackText");
  if (!box) return;
  try {
    const r = await api("/api/system/update/backups");
    const items = (r && r.items) || [];
    if (!items.length) {
      box.hidden = true;
      S.rollbackBackup = null;
      return;
    }
    S.rollbackBackup = items[0];
    box.hidden = false;
    if (text) {
      text.textContent = `上次更新前备份：${items[0].label}。回滚只替换程序代码，模型、平台、账号和数据库都保留。`;
    }
  } catch (e) {
    box.hidden = true;
  }
}

async function rollbackCurrent() {
  const b = S.rollbackBackup;
  if (!b) { uiToast("没有可用的更新前备份", "bad"); return; }
  if (S.updateBusy) { uiToast("更新/回滚正在进行，请稍候", "warn"); return; }
  const btn = $("updateRollbackBtn");
  if (btn) { btn.disabled = true; btn.textContent = "正在准备…"; }
  try {
    const res = await confirmDanger({
      operation: "system.update.rollback",
      target_id: String(b.name),
      payload: { backup: b.name },
    });
    if (!res.confirmed) {
      if (btn) { btn.disabled = false; btn.textContent = "回滚到这个备份"; }
      return;
    }
    const r = res.result || {};
    if (!r.ok) {
      uiToast(r.msg || "无法开始回滚", "bad");
      if (btn) { btn.disabled = false; btn.textContent = "回滚到这个备份"; }
      return;
    }
    uiToast(r.msg || "已开始回滚", "good");
    S.updateStatus = { state: "restoring", progress: 2, target: `v${b.version || ""}`, message: "正在准备回滚…", busy: true };
    renderStatus(S.updateStatus);
    startUpdatePoll();
  } catch (e) {
    uiToast(e.message, "bad");
    if (btn) { btn.disabled = false; btn.textContent = "回滚到这个备份"; }
  }
}

let headerTimer = null;
async function initHeaderUpdate() {
  const btn = $("headerUpdateBtn");
  if (!btn) return;
  btn.hidden = false;
  renderHeader(S.update, S.updateStatus);
  try {
    await loadUpdatePanel(false);
  } catch (e) { /* 网络异常时仍保留顶栏手动检查 */ }
  if (!headerTimer) {
    headerTimer = setInterval(() => {
      if (S.updateBusy) return;
      loadUpdatePanel(true).catch(() => {});
    }, 10 * 60 * 1000);
  }
}

function headerUpdateClick() {
  const btn = $("headerUpdateBtn");
  const label = $("headerUpdateText");
  if (S.updateBusy) {
    const st = S.updateStatus || {};
    if (st.state === "cancelling") { uiToast("正在取消更新，请稍候", "warn"); return; }
    if (UPDATE_CANCELLABLE_STATES.has(st.state)) { cancelUpdate(); return; }
    uiToast("代码替换或重启已经开始，不能安全取消；请等待完成", "warn");
    return;
  }
  if (runtimeBlocked(S.update)) { uiToast(S.update.runtime.reason, "warn"); return; }
  if (S.update && S.update.has_update) {
    applyUpdate();
    return;
  }
  if (S.update && S.update.skipped && S.update.latest) {
    uiToast(`已跳过 ${S.update.latest.tag}；去引擎与引擎与部署页点「仍要更新」可取消跳过`, "warn");
    return;
  }
  if (btn) btn.disabled = true;
  if (label) label.textContent = "检查中…";
  loadUpdatePanel(true).then((ok) => {
    if (!ok) {
      uiToast("检查更新失败，请检查网络或 GitHub 连接", "bad");
      return;
    }
    if (S.update && S.update.has_update) {
      applyUpdate();
    } else if (S.update && S.update.skipped && S.update.latest) {
      uiToast(`已跳过 ${S.update.latest.tag}；去引擎与引擎与部署页点「仍要更新」可取消跳过`, "warn");
    } else {
      uiToast("当前已经是最新版本", "good");
    }
  }).finally(() => {
    if (btn) btn.disabled = false;
    renderHeader(S.update, S.updateStatus);
  });
}

document.addEventListener("click", (ev) => {
  const t = ev.target.closest("button");
  if (!t) return;
  if (t.id === "headerUpdateBtn") {
    headerUpdateClick();
    return;
  }
  if (t.id === "updateCheckBtn") {
    loadUpdatePanel(true);
    return;
  }
  if (t.id === "updateCancelBtn") {
    cancelUpdate();
    return;
  }
  if (t.id === "updateApplyBtn") {
    applyUpdate();
    return;
  }
  if (t.id === "updateSkipBtn") {
    skipCurrent();
    return;
  }
  if (t.id === "updateResumeBtn") {
    resumeSkipped();
    return;
  }
  if (t.id === "updateRollbackBtn") {
    rollbackCurrent();
    return;
  }
  if (t.id === "updateRetryBtn") {
    setError("");
    S.updateStatus = null;
    loadUpdatePanel(true);
  }
});

/* ---- ESM 兼容桥：其他脚本按老名字调用这三个入口 ---- */
Object.assign(window, { initHeaderUpdate, loadUpdatePanel, pollUpdateStatus });

export { applyUpdate, cancelUpdate, headerUpdateClick, initHeaderUpdate, loadRollback, loadUpdatePanel, loadUpdateStatus, pollUpdateStatus, probeRestarted, renderHeader, renderInfo, renderStatus, resumeSkipped, rollbackCurrent, runtimeBlocked, setBadge, setError, setProgress, skipCurrent, startUpdatePoll, stopUpdatePoll };
