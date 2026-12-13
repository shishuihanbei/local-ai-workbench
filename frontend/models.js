/* 用户端 · 模型下拉、模型切换与加载保护 | 原 app.js 第 754–1051 行 */
"use strict";
  /* ------------------------------------------------------------------ 模型 */
  function modelLabel(m) {
    const base = String(m.label || m.key || "").trim() || m.key;
    const tags = [m.vision ? "视觉" : "", m.light ? "轻量测试" : ""].filter(Boolean);
    const tag = tags.length ? `（${tags.join(" · ")}）` : "";
    return (m.source_platform ? `${base} · ${m.source_platform}` : base) + tag;
  }

  function modelRunnable(m) {
    return !!m && m.downloaded !== false && m.loaded === true;
  }

  /* 用户端只列“现在真能选”的模型：
     - 已经启动并可达的平台（含 Ollama / vLLM 等）由 /api/models 带 platform_key；
     - 算力池另外调度；
     - 本地 GGUF 必须装了 llama.cpp，否则选了也会在 /select 报“需要独立引擎”。 */
  function modelSelectable(m, d) {
    if (!m) return false;
    if (m.platform_key || m.owned_by === "platform" || m.owned_by === "cluster") return true;
    const engine = String(m.engine || "llama.cpp").toLowerCase();
    if (engine !== "llama.cpp") return false;
    const hw = (d && d.hardware) || {};
    return hw.llama_installed === true || m.loaded === true;
  }

  async function loadModels() {
    try {
      const d = await api("/api/models");
      S.localEnabled = d.local_enabled !== false;
      const usable = (m) => m.available !== false && m.downloaded !== false
        && ["text", "code", "vision"].includes(m.category || "text");
      S.models = (d.items || []).filter((m) => usable(m) && modelSelectable(m, d));
      /* 供应商/算力池被停用后，模型还在目录里但标了 available=false：
         留住它们，才能告诉用户“你选的那个为什么用不了”，而不是让它凭空消失。 */
      S.modelsUnavailable = (d.items || []).filter((m) => m.available === false
        && m.downloaded !== false
        && ["text", "code", "vision"].includes(m.category || "text"));
      S.serverModel = S.localEnabled ? ((d.server && d.server.model) || "") : "";
    } catch {
      S.models = [];
      S.modelsUnavailable = [];
    }
    try {
      const p = await api("/api/chat/presets");
      S.presets = p.items || [];
    } catch {
      S.presets = [];
    }
    try {
        const wanted = new URLSearchParams(location.search).get("model");
        const normTag = (v) => String(v || "").trim().toLowerCase().replace(/:latest$/, "");
        const picked = wanted ? S.models.find((m) => m.key === wanted || normTag(m.key) === normTag(wanted)) : null;
        if (picked) {
          savePrefs({ model: picked.key });
          const url = new URL(location.href);
          url.searchParams.delete("model");
          history.replaceState({}, "", url.pathname + url.search + url.hash);
        }
      } catch (e) { /* 忽略 */ }
    renderModelOptions();
    updateWelcome();
  }

  /* 选择器最上面的一项：用户显式选「自动」才会按任务换模型 */
  const AUTO_MODEL = "auto";
  const AUTO_LABEL = "自动 · 按任务";

  function unavailableModel(key) {
    return ((S.modelsUnavailable || []).find((m) => m.key === key)) || null;
  }

  /* 只在“选中的模型被停用”时提示一句；不弹横幅、也不悄悄改选别的模型。 */
  function renderModelHint(off) {
    const el = $("#modelHint");
    const blocked = !!off || !(S.models || []).length;
    S.modelBlocked = blocked;
    const composer = $("#composer");
    composer?.classList.toggle("model-unavailable", blocked);
    if (typeof syncSendState === "function") syncSendState();
    if (!el) return;
    if (!off) {
      if (!(S.models || []).length) {
        el.hidden = false;
        el.textContent = "暂无可用模型 · 请联系管理员分配模型，或启动本地模型后重试";
        el.title = "当前账号没有可用模型，请联系管理员分配或启动本地模型。";
        return;
      }
      el.hidden = true;
      el.textContent = "";
      el.title = "";
      return;
    }
    el.hidden = false;
    const reason = off.unavailable_reason || "供应商或算力池已停用";
    el.textContent = `不可用：${reason.replace(/^.*?」/, "").trim() || reason}`;
    el.title = `${off.label || off.key}（不可用）：${reason}。到控制台启用后即可继续用这个模型。`;
  }

  function syncSendState() {
    const btn = $("#sendBtn");
    if (!btn) return;
    const input = $("#messageInput");
    const hasText = !!String(input?.value || "").trim();
    const hasAttachment = !!((S.attachments || []).length);
    const attachmentBusy = typeof attachmentsProcessing === "function" && attachmentsProcessing();
    const attachmentBlocked = typeof attachmentsBlocking === "function" && attachmentsBlocking();
    const blocked = !!S.modelBlocked || !!S.uploading || attachmentBusy || attachmentBlocked;
    btn.disabled = blocked || (!hasText && !hasAttachment) || !!S.stream;
    btn.title = blocked
      ? (attachmentBlocked
        ? "有附件还在上传/解析或已失败，请等待完成、重试或移除后再发送"
        : "当前模型不可用或附件仍在处理，暂时不能发送")
      : (!hasText && !hasAttachment) ? "输入内容或添加附件后才能发送" : "发送";
  }

  function renderModelOptions() {
    const select = $("#modelSelect");
    const autoOpt = `<option value="${AUTO_MODEL}">${AUTO_LABEL}</option>`;
    const current = (S.prefs && S.prefs.model) || "";
    const off = current && current !== AUTO_MODEL ? unavailableModel(current) : null;
    const offOpt = off
      ? `<option value="${esc(off.key)}" data-unavailable="1">`
        + `${esc(modelLabel(off))} · 不可用</option>`
      : "";
    const modelOpts = S.models.map((m) => `<option value="${esc(m.key)}">${esc(modelLabel(m))}</option>`).join("");
    select.innerHTML = (modelOpts || offOpt)
      ? autoOpt + modelOpts + offOpt
      : autoOpt + `<option value="">暂无可用模型</option>`;
    if (current === AUTO_MODEL) {
      select.value = AUTO_MODEL;
    } else if (off) {
      /* 用户存的那个模型只是被停用了：保持他的选择，并显式说明原因 */
      select.value = off.key;
    } else {
      /* 用户存的模型只要还在列表里就照用，不再因为「它是轻量模型」就悄悄改选别的。 */
      let pick = current;
      if (!pick || !S.models.some((m) => m.key === pick)) {
        const fallback = S.models.find((m) => modelRunnable(m) && !m.light)
          || S.models.find((m) => modelRunnable(m))
          || S.models.find((m) => m.downloaded !== false && !m.light)
          || S.models.find((m) => m.downloaded !== false)
          || S.models[0];
        pick = (fallback && fallback.key) || S.serverModel || "";
      }
      if (pick && S.models.some((m) => m.key === pick)) select.value = pick;
    }
    const selected = select.options[select.selectedIndex];
    select.title = selected ? selected.textContent : "";
    renderModelHint(off);
    renderPresetOptions();
    if (typeof syncAgentModelLock === "function") syncAgentModelLock();
  }

  /* 自动模式这一轮用哪个模型“代表”去检查就绪状态、能不能看图 */
  function autoPickModel(withVision) {
    const all = (S.models || []).filter((m) => (!withVision || m.vision));
    const ready = all.filter((m) => modelRunnable(m));
    const pool = ready.length ? ready : all;
    return pool.find((m) => !m.light) || pool[0] || null;
  }


  /* 助手和模型是两个并列的下拉：助手只加提示词，真正跑的还是模型那个 */
  function renderPresetOptions() {
    const wrap = $("#presetWrap");
    const sel = $("#presetSelect");
    if (!wrap || !sel) return;
    const items = S.presets || [];
    if (!items.length) {
      wrap.hidden = true;
      sel.innerHTML = "";
      updatePresetHint(null);
      return;
    }
    wrap.hidden = false;
    sel.innerHTML = `<option value="">不用助手</option>`
      + items.map((p) => `<option value="${esc(p.slug)}">${esc(p.name)}</option>`).join("");
    const cur = (S.prefs && S.prefs.preset) || "";
    const on = items.some((p) => p.slug === cur);
    sel.value = on ? cur : "";
    const row = on ? items.find((p) => p.slug === cur) : null;
    sel.title = row
      ? `助手：${row.note || row.name}；只加用途提示词，不换模型`
      : "助手：只加用途提示词，不换模型";
    updatePresetHint(row);
  }

  /* 只在“选了助手 + 当前模型偏小”时提示一句，不弹横幅、不改模型 */
  function updatePresetHint(row) {
    const el = $("#presetHint");
    if (!el) return;
    const minB = Number(row && row.min_b) || 0;
    const picked = selectedModel();
    /* 自动模式自己会按任务挑模型，别在这里再劝他换 */
    const auto = (S.prefs && S.prefs.model) === AUTO_MODEL;
    if (!row || auto || minB <= 0 || !picked || !picked.light) {
      el.hidden = true;
      el.textContent = "";
      return;
    }
    el.hidden = false;
    el.textContent = `建议 ≥${minB}B 的模型`;
  }

  function setModel(key, persist = true) {
    if (key === AUTO_MODEL) {
      $("#modelSelect").value = AUTO_MODEL;
      if (persist) savePrefs({ model: AUTO_MODEL });
      $("#modelSelect").title = `自动 · 按任务：轻活沿用默认模型，重活挑你能用的最大模型`;
      renderModelHint(null);
      updatePresetHint((S.presets || []).find((p) => p.slug === (S.prefs && S.prefs.preset)));
      if (typeof syncAgentModelLock === "function") syncAgentModelLock();
      updateWelcome();
      return;
    }
    const off = unavailableModel(key);
    /* 被停用的模型也允许“选中”，用来保住用户原来的选择并说明原因，不换别的 */
    if (!off && !S.models.some((m) => m.key === key)) return;
    $("#modelSelect").value = key;
    if (persist) savePrefs({ model: key });
    $("#modelSelect").title = off
      ? `${off.label || off.key}（不可用：${off.unavailable_reason || "供应商或算力池已停用"}）`
      : ($("#modelSelect").selectedOptions[0] || {}).textContent || key;
    renderModelHint(off);
    const picked = S.models.find((m) => m.key === key);
    if (picked && picked.light) toast("轻量测试模型只适合短问答，复杂任务建议换更大的模型");
    updatePresetHint((S.presets || []).find((p) => p.slug === (S.prefs && S.prefs.preset)));
    if (typeof syncAgentModelLock === "function") syncAgentModelLock();
    updateWelcome();
  }

  /* 选中助手：只记用途，不动模型；选“不用助手”即清空。 */
  function setPreset(slug, persist = true) {
    const row = slug ? (S.presets || []).find((p) => p.slug === slug) : null;
    if (slug && !row) return;
    const sel = $("#presetSelect");
    if (sel) sel.value = row ? row.slug : "";
    if (persist) savePrefs({ preset: row ? row.slug : null });
    if (sel) {
      sel.title = row
        ? `助手：${row.note || row.name}；只加用途提示词，不换模型`
        : "助手：只加用途提示词，不换模型";
    }
    updatePresetHint(row);
  }

  /* 本地 llama.cpp 一次只加载一个模型，切换会重启进程；
     别人正在回答时先提示，让切换方自己选等待、强制还是取消。 */
  function busyRowsHtml(items) {
    return (items || []).map((it) => {
      const users = (it.users || []).join("、") || "其他账号";
      const secs = it.seconds ? ` · 已 ${it.seconds} 秒` : "";
      return `<li><b>${esc(it.model)}</b> · ${it.count || 1} 个回答 · ${esc(users)}${secs}</li>`;
    }).join("");
  }

  function askBusySwitch(items) {
    return new Promise((resolve) => {
      const mask = document.createElement("div");
      mask.className = "wb-mask";
      mask.innerHTML = `<div class="wb-dialog" role="dialog" aria-modal="true">
        <h3>本地模型正在被使用</h3>
        <p class="wb-busy-tip">本机同一时间只能加载一个模型。现在有别人的回答正在生成，直接切换会把它中断。</p>
        <ul class="wb-busy-list">${busyRowsHtml(items)}</ul>
        <div class="wb-dialog-actions">
          <button type="button" class="btn ghost" data-act="cancel">取消</button>
          <button type="button" class="btn danger" data-act="force">强制切换</button>
          <button type="button" class="btn primary" data-act="wait">等它说完</button>
        </div>
      </div>`;
      const onKey = (e) => { if (e.key === "Escape") done("cancel"); };
      const done = (v) => {
        document.removeEventListener("keydown", onKey);
        mask.remove();
        resolve(v);
      };
      document.addEventListener("keydown", onKey);
      mask.addEventListener("click", (e) => {
        if (e.target === mask) return done("cancel");
        const act = e.target.closest("[data-act]");
        if (act) done(act.dataset.act);
      });
      document.body.appendChild(mask);
    });
  }

  function openWaitMask(items) {
    const mask = document.createElement("div");
    mask.className = "wb-mask";
    mask.innerHTML = `<div class="wb-dialog" role="dialog" aria-modal="true">
      <h3>正在等对方说完</h3>
      <p class="wb-busy-tip">回答结束后会自动切到新模型。等待期间对方的回答不会被打断。</p>
      <ul class="wb-busy-list">${busyRowsHtml(items)}</ul>
      <div class="wb-dialog-actions">
        <button type="button" class="btn ghost" data-act="cancel">取消等待</button>
      </div>
    </div>`;
    document.body.appendChild(mask);
    const list = mask.querySelector(".wb-busy-list");
    const ctl = {
      cancelled: false,
      update(next) { list.innerHTML = busyRowsHtml(next); },
      close() { mask.remove(); },
    };
    mask.addEventListener("click", (e) => {
      if (e.target === mask || e.target.closest('[data-act="cancel"]')) {
        ctl.cancelled = true;
        ctl.close();
      }
    });
    return ctl;
  }

  async function waitForFree(ctl) {
    let last = [];
    for (let i = 0; i < 240 && !ctl.cancelled; i += 1) {
      try {
        const d = await api("/api/models/in-use");
        last = d.busy || [];
      } catch {
        last = last || [];
      }
      if (!ctl.cancelled && !last.length) return true;
      if (!ctl.cancelled) ctl.update(last);
      await new Promise((r) => setTimeout(r, 2000));
    }
    return false;
  }

  async function ensureModelLoaded(key) {
    const model = S.models.find((m) => m.key === key);
    if (!model || model.loaded === true || S.modelSwitching) return;
    if (model.owned_by === "platform" || model.platform_key) {
      setModel(key);
      return;
    }
    const previous = (S.prefs && S.prefs.model) || "";
    S.modelSwitching = true;
    const select = $("#modelSelect");
    select.disabled = true;
    toast("正在切换模型…");
    let force = false;
    let givenUp = false;
    try {
      while (true) {
        try {
          await api("/api/models/select", { method: "POST", body: { key, force } });
          await loadModels();
          toast("模型已就绪");
          return;
        } catch (e) {
          const detail = (e && e.data && e.data.detail) || {};
          if (e.status !== 409 || detail.code !== "model_busy") throw e;
          const items = detail.items || [];
          const act = await askBusySwitch(items);
          if (act === "cancel") { givenUp = true; break; }
          if (act === "force") { force = true; continue; }
          force = false;
          const ctl = openWaitMask(items);
          const free = await waitForFree(ctl);
          ctl.close();
          if (!free) { givenUp = true; break; }
        }
      }
      if (givenUp) {
        if (previous) setModel(previous);
        await loadModels();
        toast("已取消切换，保持原来的模型");
      }
    } catch (e) {
      const loaded = S.models.find((m) => modelRunnable(m));
      if (loaded) setModel(loaded.key);
      await loadModels();
      toast(e.message || "模型加载失败");
    } finally {
      S.modelSwitching = false;
      select.disabled = false;
    }
  }

  function selectedModel() {
    const key = (S.prefs && S.prefs.model) || $("#modelSelect").value || "";
    if (key === AUTO_MODEL) return null;   /* 自动不是某个具体模型 */
    return S.models.find((m) => m.key === key) || null;
  }

  function modelIsAuto() {
    return ((S.prefs && S.prefs.model) || $("#modelSelect").value || "") === AUTO_MODEL;
  }

  function renderWelcomeDate() {
    const el = $("#welcomeDate");
    if (!el) return;
    const d = new Date();
    const week = "日一二三四五六"[d.getDay()];
    el.textContent = `${d.getMonth() + 1} 月 ${d.getDate()} 日 周${week}`;
  }

  function renderWelcomeHome() {
    const welcome = $("#welcome");
    const box = $("#suggestions");
    if (!welcome || !box) return;
    const tpl = wbTemplateOf();
    const mark = $("#welcomeMark");
    const badge = $("#welcomeWorkbench");
    const title = $("#welcomeTitle");
    const sub = $("#welcomeSub");
    const caps = $("#welcomeCaps");

    renderWelcomeDate();
    welcome.classList.toggle("is-workbench", !!tpl);
    welcome.dataset.tone = tpl ? (tpl.tone || "custom") : "";
    if (tpl) {
      mark.classList.add("emoji");
      mark.innerHTML = tpl.icon ? `<span>${esc(tpl.icon)}</span>` : `<svg viewBox="0 0 24 24" aria-hidden="true"><use href="#i-puzzle"/></svg>`;
      badge.hidden = false;
      badge.textContent = `正在使用 · ${tpl.name}`;
      title.textContent = tpl.welcome || `今天想在「${tpl.name}」里做什么？`;
      sub.textContent = tpl.welcomeSub || tpl.desc || "选一个推荐任务开始，也可以直接描述你的需求。";
      sub.hidden = false;
      const names = wbSkillNamesOf(tpl).slice(0, 3);
      const plugins = (tpl.plugins || []).map(wbPluginName);
      const chips = [
        names.length ? `<span>技能 · ${esc(names.join(" / "))}</span>` : "",
        plugins.length ? `<span>插件 · ${esc(plugins.join(" / "))}</span>` : "",
      ].join("");
      caps.innerHTML = chips;
      caps.hidden = !chips;
    } else {
      mark.classList.remove("emoji");
      mark.innerHTML = `<svg><use href="#i-spark"/></svg>`;
      badge.hidden = true;
      badge.textContent = "";
      title.textContent = "有什么我能帮你的吗？";
      sub.textContent = "";
      sub.hidden = true;
      caps.innerHTML = "";
      caps.hidden = true;
    }

    const mode = $("#chatModeSwitch");
    if (mode) {
      mode.querySelectorAll("[data-chat-mode]").forEach((btn) => {
        const on = (btn.dataset.chatMode === "work") === !!tpl;
        btn.classList.toggle("active", on);
        btn.setAttribute("aria-selected", String(on));
      });
    }

    const genericSuggestions = [
      { label: "写一份工作总结", desc: "进度、问题和下周计划", text: "帮我写一份本周工作总结，包含进度、问题和下周计划" },
      { label: "解释一个技术概念", desc: "用简单例子讲清楚", text: "用简单的例子解释一下什么是 RAG，适合新手" },
      { label: "帮我润色一段文字", desc: "更正式、更简洁", text: "把下面这段话润色得更正式、简洁：" },
      { label: "写一个 Python 脚本", desc: "批量重命名图片", text: "给我一个 Python 脚本，用来批量重命名文件夹里的图片" },
    ];
    const items = tpl ? (tpl.quick || []).slice(0, 8) : genericSuggestions;
    const formatName = { docx: "Word", xlsx: "Excel", pptx: "PPT" };
    box.classList.toggle("pills", !!tpl);
    box.hidden = false;
    box.innerHTML = items.map((x) => {
      const fmt = formatName[x.format] || "";
      if (tpl) {
        return `<button type="button" data-suggest="${esc(x.text)}" data-suggest-format="${esc(x.format || "")}">`
          + `<span class="suggest-pill-dot" aria-hidden="true"></span>${esc(x.label)}`
          + (fmt ? `<em>${fmt}</em>` : "") + `</button>`;
      }
      return `<button type="button" data-suggest="${esc(x.text)}">`
        + `<b>${esc(x.label)}</b><small>${esc(x.desc || "")}</small></button>`;
    }).join("");
  }


  function emptyModelHint() {
    if (!S.localEnabled) {
      return "本地部署已在管理控制台关闭：打开「部署」页重新开启即可恢复使用。";
    }
    if (S.user && S.user.role === "admin") {
      return '还没有可用模型：<a href="/console#deploy">打开部署页</a>一键启动 Ollama，'
        + '再在「模型」页拉取一个模型。';
    }
    return "当前账号还没有可用模型，请联系管理员在控制台启动 Ollama 并拉取模型。";
  }

  function updateWelcome() {
    renderWelcomeHome();
    const note = $("#welcomeNote");
    if (!note) return;
    const prefKey = (S.prefs && S.prefs.model) || $("#modelSelect").value || "";
    const off = prefKey && prefKey !== AUTO_MODEL ? unavailableModel(prefKey) : null;
    if (off) {
      /* 不是“没有模型”，而是“你选的那个被停用了”：把话说清楚，并给一条能走的路 */
      const reason = off.unavailable_reason || "供应商或算力池已停用";
      note.hidden = false;
      const act = (S.user && S.user.role === "admin")
        ? ' <a href="/console#providers">去启用</a>'
        : "";
      note.innerHTML = `${esc(off.label || off.key)} 现在不可用：${esc(reason)}。`
        + `启用后就能接着用它。${act}`;
      return;
    }
    const m = selectedModel();
    if (m || modelIsAuto()) {
      note.textContent = "";
      note.hidden = true;
      return;
    }
    note.hidden = false;
    note.innerHTML = emptyModelHint();
  }
