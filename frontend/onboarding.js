/* 用户端 · 部署向导：硬件体检 + 平台 / 模型推荐 + 一键部署安装
   - 只在管理员第一次登录（还没看过）时自动弹一次
   - 顶栏常驻「部署向导」按钮，随时可以再打开
   - 部署时把弹窗关掉也没关系：顶栏出现进度条，点它就能看到实时状态 */
  "use strict";

  const OB = {
    data: null,
    platform: "",
    tag: "",
    poll: 0,
    bg: 0,
    running: false,
    done: false,
    last: null,
    deploying: "",
  };

  const OB_FIT_TEXT = { good: "合适", ok: "能用", warn: "勉强", bad: "不建议" };

  function obEl(id) { return $("#" + id); }
  function obAdmin() { return !!(S.user && S.user.role === "admin"); }

  function obScoreText(grade) {
    if (!grade) return "";
    return `${grade.level} · ${grade.label}`;
  }

  function obHardwareRows(hw) {
    const gpu = hw.gpu
      ? `${hw.gpu}${hw.gpu_more ? "（多卡）" : ""} · ${hw.vram_gb || 0}GB 显存`
      : (hw.integrated_only ? "只有核显，按 CPU 跑" : "没有独立显卡，按 CPU 跑");
    const rows = [
      ["处理器", `${hw.cpu}${hw.cores ? ` · ${hw.cores} 线程` : ""}`],
      ["内存", `${hw.ram_total_gb}GB（当前可用 ${hw.ram_free_gb}GB）`],
      ["显卡", gpu],
      ["模型盘", `剩余 ${hw.disk_free_gb}GB`],
      ["系统", `${hw.os}${hw.avx2 ? " · 支持 AVX2" : " · 不支持 AVX2"}`],
    ];
    return rows.map(([k, v]) => `
      <div class="ob-hw-item"><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join("");
  }

  function obPlatformCard(p) {
    const on = p.key === OB.platform;
    const tag = p.recommended ? `<i class="ob-tag rec">推荐</i>`
      : (p.installed ? `<i class="ob-tag ok">已安装</i>` : `<i class="ob-tag">备选</i>`);
    return `<label class="ob-platform${on ? " on" : ""}" data-ob-platform="${esc(p.key)}">
      <div class="ob-platform-head">
        <input type="radio" name="obPlatform" value="${esc(p.key)}"${on ? " checked" : ""}>
        <b>${esc(p.name)}</b>${tag}
      </div>
      <div class="ob-cols">
        <div><span class="ob-col-title">优点</span><ul>${p.pros.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>
        <div><span class="ob-col-title bad">缺点</span><ul>${p.cons.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>
      </div>
      ${p.recommended && p.reason ? `<p class="ob-platform-note">${esc(p.reason)}</p>` : ""}
    </label>`;
  }

  function obModelChip(m) {
    const on = m.tag === OB.tag;
    return `<button type="button" class="ob-chip${on ? " on" : ""}" data-ob-model="${esc(m.tag)}">
      <b>${esc(m.label || m.tag)}</b>
      <span>${esc(m.size_gb ? `${m.size_gb}GB` : "—")} · ${esc(OB_FIT_TEXT[m.fit] || "能用")}</span>
    </button>`;
  }

  function obModelDetail() {
    const box = obEl("obModelDetail");
    if (!box) return;
    const group = (OB.data?.models?.groups || [])[0];
    const m = (group?.options || []).find((x) => x.tag === OB.tag);
    if (!m) {
      box.innerHTML = "";
      return;
    }
    const need = m.min_vram ? `需要 ${m.min_vram}GB 显存` : `纯 CPU 需要 ${m.min_ram}GB 内存`;
    box.innerHTML = `
      <div class="ob-cols">
        <div><span class="ob-col-title">优点</span><ul>${m.pros.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>
        <div><span class="ob-col-title bad">缺点</span><ul>${m.cons.map((x) => `<li>${esc(x)}</li>`).join("")}</ul></div>
      </div>
      <p class="ob-platform-note">${esc(m.label || m.tag)} · ${esc(need)} · 适配度：${esc(OB_FIT_TEXT[m.fit] || "能用")}</p>`;
  }

  function obRender() {
    const d = OB.data;
    if (!d) return;
    const grade = d.grade || {};
    obEl("obGrade").textContent = obScoreText(grade);
    obEl("obGrade").className = `ob-badge lv-${String(grade.level || "d").toLowerCase().replace(/[^a-z0-9]/g, "")}`;
    obEl("obGradeText").textContent = grade.text || "";
    obEl("obHw").innerHTML = obHardwareRows(d.hardware || {});
    const warn = d.warnings || [];
    obEl("obWarn").hidden = !warn.length;
    obEl("obWarn").innerHTML = warn.map((x) => `<p>· ${esc(x)}</p>`).join("");

    obEl("obPlatforms").innerHTML = (d.platform?.options || []).map(obPlatformCard).join("");
    const group = (d.models?.groups || [])[0];
    obEl("obModels").innerHTML = group
      ? `<div class="ob-chips">${group.options.map(obModelChip).join("")}</div>
         <p class="ob-sub">${esc(group.label || "")}${group.why ? `：${esc(group.why)}` : ""}</p>`
      : `<p class="ob-sub">没有读到模型推荐，可稍后到控制台「部署」页处理。</p>`;
    obModelDetail();

    const plat = (d.platform?.options || []).find((p) => p.key === OB.platform);
    const model = (group?.options || []).find((m) => m.tag === OB.tag);
    const size = model ? `${model.size_gb || 0}GB` : "";
    obEl("obHint").textContent = OB.running ? "正在部署，关掉弹窗也会接着装"
      : `将安装 ${plat ? plat.name : "平台"}${model ? `，并下载 ${model.tag}（约 ${size}）` : ""}`;
    obEl("obDeploy").disabled = OB.running;
    obEl("obDeploy").textContent = OB.running ? "部署中…" : (OB.done ? "开始使用" : "一键部署安装");
  }

  function obSetProgress(pct, msg, tone) {
    const wrap = obEl("obProgress");
    if (!wrap) return;
    wrap.hidden = false;
    wrap.classList.toggle("failed", tone === "danger");
    obEl("obProgressBar").style.width = `${Math.max(3, Math.min(100, Number(pct) || 0))}%`;
    obEl("obProgressMsg").textContent = msg || "";
  }

  function obOpen() {
    const modal = obEl("obModal");
    if (!modal) return;
    modal.hidden = false;
    document.body.style.overflow = "hidden";
  }

  function obClose() {
    const modal = obEl("obModal");
    if (modal) modal.hidden = true;
    document.body.style.overflow = "";
    if (OB.poll) { clearInterval(OB.poll); OB.poll = 0; }
  }

  /* ---------------------------------------------------------------- 顶栏入口 */
  function obChip(text, tone) {
    const chip = obEl("obChip");
    if (!chip) return;
    if (!text) { chip.hidden = true; return; }
    chip.hidden = false;
    chip.classList.toggle("danger", tone === "danger");
    chip.classList.toggle("ok", tone === "ok");
    obEl("obChipText").textContent = text;
  }

  function obJobChip(job) {
    if (!job) { obChip(""); return; }
    if (job.running) {
      obChip(`部署中 ${Math.max(3, Math.round(Number(job.pct) || 0))}%`);
      return;
    }
    if (job.error) { obChip("部署失败", "danger"); return; }
    if (job.ok) {
      obChip("部署完成", "ok");
      setTimeout(() => { if (!OB.running) obChip(""); }, 30000);
      return;
    }
    obChip("");
  }

  function obAfterDone(job) {
    OB.running = false;
    obLoadModels(job);
    toast(job.ok ? "部署完成，模型已就绪" : "部署没完成，点顶部状态看原因");
  }

  async function obLoadModels(job) {
    try {
      await loadModels();
      const tag = OB.deploying || (OB.data?.models?.default_tag || "");
      if (!tag) return;
      const hit = (S.models || []).find((m) => m.key === tag || (m.key || "").includes(tag.split(":")[0]));
      if (hit) setModel(hit.key, true);
    } catch (e) { /* 模型列表刷新失败不影响使用 */ }
  }

  /* 弹窗关掉以后继续盯着任务：顶栏进度就是靠它更新的 */
  function obBackgroundPoll() {
    if (OB.bg) return;
    OB.bg = setInterval(async () => {
      let job = null;
      try { job = await api("/api/onboarding/progress"); } catch (e) { return; }
      OB.last = job;
      obJobChip(job);
      if (!job.running) {
        clearInterval(OB.bg);
        OB.bg = 0;
        obAfterDone(job);
      }
    }, 5000);
  }

  async function obFinish(silent) {
    try { await api("/api/onboarding/done", { method: "POST", body: {} }); } catch (e) { /* 记不上不影响使用 */ }
    OB.done = true;
    if (!silent) toast("已记录，下次登录不再自动弹这个向导");
  }

  async function loadOnboarding() {
    const d = await api("/api/onboarding");
    OB.data = d;
    OB.platform = d.platform?.recommended || "ollama";
    OB.tag = d.models?.default_tag || "";
    OB.running = !!(d.job && d.job.running);
    return d;
  }

  function obShowEntry() {
    const btn = obEl("obOpen");
    if (btn) btn.hidden = !obAdmin();
  }

  /* 按任务状态决定弹窗里怎么显示 */
  function obApplyJob(job) {
    if (!job) return;
    OB.last = job;
    OB.running = !!job.running;
    if (job.running) {
      obSetProgress(job.pct || 5, job.msg || "正在部署…");
      obEl("obDeploy").textContent = "部署中…";
      obEl("obDeploy").disabled = true;
      obEl("obHint").textContent = "正在部署，关掉弹窗也会接着装";
      return;
    }
    if (job.error) {
      OB.done = false;
      obSetProgress(100, job.error, "danger");
      obEl("obDeploy").textContent = "重试部署";
      obEl("obDeploy").disabled = false;
      obEl("obHint").textContent = "刚才没装完，重试会接着用已下载的部分";
      return;
    }
    if (job.ok && job.finished_at) {
      OB.done = true;
      obSetProgress(100, job.msg || "部署完成，可以开始用了");
      obEl("obDeploy").textContent = "开始使用";
      obEl("obDeploy").disabled = false;
      obEl("obHint").textContent = "部署完成，可以开始用了";
      return;
    }
    OB.done = false;
    OB.running = false;
    obEl("obProgress").hidden = true;
    obEl("obDeploy").textContent = "一键部署安装";
    obEl("obDeploy").disabled = false;
  }

  async function obOpenWizard() {
    try {
      await loadOnboarding();
    } catch (e) {
      toast("读不到部署向导，稍后再试", 5000);
      return;
    }
    obRender();
    let job = OB.last;
    try { job = await api("/api/onboarding/progress"); } catch (e) { /* 用缓存的 */ }
    obApplyJob(job);
    obJobChip(job);
    obOpen();
    if (job && job.running) {
      OB.deploying = OB.deploying || OB.tag;
      obPollProgress();
    }
  }

  async function maybeShowOnboarding() {
    if (!S.user) return;
    obShowEntry();
    try {
      const d = await loadOnboarding();
      obJobChip(d.job);
      if (d.job && d.job.running) obBackgroundPoll();
      if (!d.show) return;
      obRender();
      obApplyJob(d.job);
      obOpen();
      if (d.job && d.job.running) obPollProgress();
    } catch (e) {
      /* 读不到向导不影响聊天 */
    }
  }

  function obPollProgress() {
    if (OB.poll) clearInterval(OB.poll);
    OB.poll = setInterval(async () => {
      let job = null;
      try { job = await api("/api/onboarding/progress"); } catch (e) { return; }
      obApplyJob(job);
      obJobChip(job);
      if (!job.running) {
        clearInterval(OB.poll);
        OB.poll = 0;
        if (job.ok) {
          OB.done = true;
          await obFinish(true);
          await obLoadModels(job);
          const btn = obEl("obDeploy");
          if (btn) { btn.textContent = "开始使用"; btn.disabled = false; }
          toast("部署完成，模型已就绪");
        } else {
          toast(job.error || job.msg || "部署没完成", 6000);
        }
      }
    }, 2500);
  }

  async function obStartDeploy() {
    if (OB.done && OB.last && OB.last.ok) { obClose(); return; }
    const btn = obEl("obDeploy");
    btn.disabled = true;
    btn.textContent = "正在启动…";
    try {
      const r = await api("/api/onboarding/deploy", {
        method: "POST", body: { platform: OB.platform, tag: OB.tag },
      });
      if (!r.ok) throw new Error(r.msg || "部署没启动");
      OB.running = true;
      OB.deploying = OB.tag;
      OB.last = { running: true, pct: 6, msg: r.msg || "已开始部署…" };
      obSetProgress(6, r.msg || "已开始部署…");
      obEl("obHint").textContent = "正在部署，关掉弹窗也会接着装";
      obJobChip(OB.last);
      toast(r.msg || "已开始部署");
      obPollProgress();
      obBackgroundPoll();
    } catch (e) {
      toast(e.message || "部署没启动", 5000);
      btn.disabled = false;
      btn.textContent = "一键部署安装";
      if (OB.last && OB.last.error) obSetProgress(100, OB.last.error, "danger");
    }
  }

  document.addEventListener("click", (ev) => {
    const plat = ev.target.closest("[data-ob-platform]");
    if (plat) {
      OB.platform = plat.dataset.obPlatform;
      obRender();
      return;
    }
    const chip = ev.target.closest("[data-ob-model]");
    if (chip) {
      OB.tag = chip.dataset.obModel;
      obRender();
    }
  });

  /* 关掉 = 最小化：记下“已看过”，之后不再自动弹；进度留在顶栏 */
  function obDismiss() {
    const wasRunning = OB.running;
    obClose();
    obFinish(wasRunning);
    if (wasRunning) {
      obBackgroundPoll();
      toast("已最小化，顶部会一直显示部署进度，点它随时看");
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    const close = obEl("obClose");
    if (close) close.addEventListener("click", obDismiss);
    const later = obEl("obLater");
    if (later) later.addEventListener("click", obDismiss);
    const deploy = obEl("obDeploy");
    if (deploy) deploy.addEventListener("click", obStartDeploy);
    const open = obEl("obOpen");
    if (open) open.addEventListener("click", obOpenWizard);
    const chip = obEl("obChip");
    if (chip) chip.addEventListener("click", obOpenWizard);
  });
