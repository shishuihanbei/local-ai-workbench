/* 控制台 · 版本更新：检查 GitHub Release、一键更新、重启后自动恢复 */
(function () {
  const UPDATE_BUSY_STATES = new Set(["downloading", "checking", "backup", "applying", "restarting", "restoring"]);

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
    btn.classList.remove("warn", "bad", "busy");
    dot && (dot.hidden = true);
    if (busy) {
      const pct = Math.max(0, Math.min(100, Number(status.progress) || 0));
      text.textContent = `更新中 ${pct}%`;
      btn.classList.add("busy");
      btn.disabled = true;
      btn.title = "更新正在进行，服务会自动重启";
      return;
    }
    btn.disabled = false;
    if (state === "error") {
      text.textContent = "更新失败 · 重试";
      btn.classList.add("bad");
      btn.title = (status && (status.error || status.message)) || "上次更新失败，点一下重试";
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
      (UPDATE_BUSY_STATES.has(status.state) || status.state === "done" || status.state === "error");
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
    if (current) current.textContent = (info && info.current) || "—";
    if (latestWrap) latestWrap.hidden = !(info && info.latest);
    if (latest) latest.textContent = (info && info.latest && info.latest.name) || (info && info.latest && info.latest.tag) || "—";
    if (notes) {
      const body = info && info.latest && info.latest.body ? String(info.latest.body).trim() : "";
      notes.textContent = body;
      notes.hidden = !body;
    }
    const runtimeNote = $("updateRuntimeNote");
    if (runtimeNote) {
      const reason = runtimeBlocked(info) ? info.runtime.reason : "";
      runtimeNote.textContent = reason;
      runtimeNote.hidden = !reason;
    }
    if (applyBtn) {
      applyBtn.hidden = !(info && info.has_update && !runtimeBlocked(info));
      applyBtn.textContent = info && info.latest ? `立即更新到 ${info.latest.tag}` : "立即更新";
    }
    if (!info) return;
    if (info.has_update) setBadge("有新版本", "warn");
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
    const busy = !!status.busy || UPDATE_BUSY_STATES.has(status.state);
    const hasUpdate = !!(S.update && S.update.has_update);
    if (applyBtn) {
      applyBtn.disabled = busy;
      if (hasUpdate) applyBtn.hidden = false;
    }
    if (checkBtn) checkBtn.disabled = busy;
    if (status.state === "done") {
      if (hasUpdate) {
        setBadge("有新版本", "warn");
      } else {
        setBadge("已更新", "good");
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
      setBadge("更新失败", "bad");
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
        if (st.state === "done" || st.state === "error") await loadUpdatePanel(false);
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
    const ok = await confirmInline(
      `更新到 ${tag}？更新过程中服务会停止约 10–30 秒，完成后自动重启。模型、平台、账号数据都会保留。`,
      "开始更新");
    if (!ok) return;
    const btn = $("updateApplyBtn");
    if (btn) { btn.disabled = true; btn.textContent = "正在准备…"; }
    try {
      const r = await api("/api/system/update/apply", { method: "POST", body: { tag } });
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
    if (S.updateBusy) { uiToast("更新正在进行，请稍候", "warn"); return; }
    if (runtimeBlocked(S.update)) { uiToast(S.update.runtime.reason, "warn"); return; }
    if (S.update && S.update.has_update) {
      applyUpdate();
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
    if (t.id === "updateApplyBtn") {
      applyUpdate();
      return;
    }
    if (t.id === "updateRetryBtn") {
      setError("");
      S.updateStatus = null;
      loadUpdatePanel(true);
    }
  });

  window.loadUpdatePanel = loadUpdatePanel;
  window.pollUpdateStatus = pollUpdateStatus;
  window.initHeaderUpdate = initHeaderUpdate;
})();
