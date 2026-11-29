/* 用户端 · 首次登录部署向导：硬件体检 + 平台 / 模型推荐 + 一键部署安装
   管理员首次登录后弹一次，选好平台和模型点一下就装好、把模型拉下来。 */
  "use strict";

  const OB = {
    data: null,
    platform: "",
    tag: "",
    poll: 0,
    running: false,
    done: false,
  };

  const OB_FIT_TEXT = { good: "合适", ok: "能用", warn: "勉强", bad: "不建议" };

  function obEl(id) { return $("#" + id); }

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
    obEl("obHint").textContent = OB.running ? "正在部署，别关这个页面…"
      : `将安装 ${plat ? plat.name : "平台"}${model ? `，并下载 ${model.tag}（约 ${size}）` : ""}`;
    obEl("obDeploy").disabled = OB.running;
    obEl("obLater").disabled = OB.running;
  }

  function obSetProgress(pct, msg) {
    const wrap = obEl("obProgress");
    if (!wrap) return;
    wrap.hidden = false;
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

  async function obFinish(silent) {
    try { await api("/api/onboarding/done", { method: "POST", body: {} }); } catch (e) { /* 记不上不影响使用 */ }
    OB.done = true;
    if (!silent) toast("已记录，下次登录不再弹这个向导");
  }

  async function loadOnboarding() {
    const d = await api("/api/onboarding");
    OB.data = d;
    OB.platform = d.platform?.recommended || "ollama";
    OB.tag = d.models?.default_tag || "";
    const job = d.job || {};
    OB.running = !!job.running;
    return d;
  }

  async function maybeShowOnboarding() {
    if (!S.user) return;
    try {
      const d = await loadOnboarding();
      if (!d.show) return;
      if (d.job && d.job.running) {
        obRender();
        obSetProgress(d.job.pct || 5, d.job.msg || "正在部署…");
        obEl("obDeploy").textContent = "部署中…";
        obEl("obDeploy").disabled = true;
        obEl("obLater").disabled = true;
        obOpen();
        obPollProgress();
        return;
      }
      obRender();
      obOpen();
    } catch (e) {
      /* 读不到向导不影响聊天 */
    }
  }

  function obPollProgress() {
    if (OB.poll) clearInterval(OB.poll);
    OB.poll = setInterval(async () => {
      let job = null;
      try { job = await api("/api/onboarding/progress"); } catch (e) { return; }
      OB.running = !!job.running;
      const pct = job.pct ?? 0;
      const pull = job.pull_state || {};
      const msg = job.running
        ? (pull.running && pull.pct ? `${job.msg}（${pull.pct}%）` : job.msg)
        : (job.msg || "");
      obSetProgress(job.running ? pct : 100, msg);
      obEl("obHint").textContent = job.running ? "正在部署，别关这个页面…" : (job.ok ? "部署完成，可以开始用了" : "");
      if (job.running) obEl("obDeploy").textContent = "部署中…";
      obEl("obDeploy").disabled = job.running;
      obEl("obLater").disabled = job.running;
      if (!job.running) {
        clearInterval(OB.poll);
        OB.poll = 0;
        if (job.ok) {
          obEl("obDeploy").textContent = "开始使用";
          obEl("obDeploy").disabled = false;
          OB.done = true;
          await obFinish(true);
          await loadModels().catch(() => {});
          const hit = S.models.find((m) => m.key === OB.tag || (m.key || "").includes(OB.tag.split(":")[0]));
          if (hit) setModel(hit.key, true);
          toast("部署完成，模型已就绪");
        } else {
          obEl("obDeploy").textContent = "重试部署";
          obEl("obDeploy").disabled = false;
          uiErrorToast(job.error || job.msg || "部署失败");
        }
      }
    }, 2500);
  }

  function uiErrorToast(msg) { toast(msg, 6000); }

  async function obStartDeploy() {
    if (OB.done) { obClose(); return; }
    const btn = obEl("obDeploy");
    btn.disabled = true;
    btn.textContent = "正在启动…";
    try {
      const r = await api("/api/onboarding/deploy", {
        method: "POST", body: { platform: OB.platform, tag: OB.tag },
      });
      if (!r.ok) throw new Error(r.msg || "部署没启动");
      OB.running = true;
      obSetProgress(6, r.msg || "已开始部署…");
      toast(r.msg || "已开始部署");
      obPollProgress();
    } catch (e) {
      toast(e.message || "部署没启动", 5000);
      btn.disabled = false;
      btn.textContent = "一键部署安装";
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

  function obDismiss() {
    obClose();
    if (OB.running) {
      toast("部署在后台继续，下次登录还能看到进度");
      return;
    }
    obFinish();
  }

  document.addEventListener("DOMContentLoaded", () => {
    const close = obEl("obClose");
    if (close) close.addEventListener("click", obDismiss);
    const later = obEl("obLater");
    if (later) later.addEventListener("click", obDismiss);
    const deploy = obEl("obDeploy");
    if (deploy) deploy.addEventListener("click", obStartDeploy);
  });
