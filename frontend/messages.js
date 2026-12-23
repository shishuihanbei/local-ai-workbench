/* 用户端 · 消息渲染、Markdown、推理折叠、文件卡片 | 原 app.js 第 1646–1931 行 */
"use strict";
  /* ------------------------------------------------------------------ 消息渲染 */
  function addUserMessage(text, animate = true, meta = {}) {
    $("#welcome").hidden = true;
    const atts = Array.isArray(meta.attachments) ? meta.attachments : [];
    const skill = meta.skill && meta.skill.name ? meta.skill : null;
    const agent = meta.agent && meta.agent.name ? meta.agent : null;
    const row = document.createElement("div");
    row.className = "msg msg-user";
    const skillHtml = skill ? `<div class="msg-skill">技能 · ${esc(skill.name)}</div>` : "";
    const agentHtml = agent ? `<div class="msg-agent">${esc(agent.avatar || "🤖")} ${esc(agent.name)}</div>` : "";
    const webHtml = meta.web ? `<div class="msg-web"><svg><use href="#i-search"/></svg>联网检索</div>` : "";
    const fmtHtml = meta.output_format && OUT_FORMATS[meta.output_format]
      ? `<div class="msg-web"><svg><use href="#i-file"/></svg>${esc(OUT_FORMATS[meta.output_format])}</div>` : "";
    const images = atts.filter((f) => f.kind === "image" && f.url);
    const docs = atts.filter((f) => f.kind !== "image");
    const imagesHtml = images.length
      ? `<div class="msg-images">${images.map((f) => `<button type="button" class="msg-image" data-img-preview="${esc(f.url)}" data-img-name="${esc(f.name || "图片")}" title="点击放大"><img src="${esc(f.url)}" alt="${esc(f.name || "图片")}" loading="lazy"></button>`).join("")}</div>`
      : "";
    const filesHtml = docs.length
      ? `<div class="msg-doc-chips">${docs.map((f) => `<span class="msg-file"><svg><use href="#i-file"/></svg><span>${esc(f.name || "附件")}</span></span>`).join("")}</div>`
      : "";
    const mid = Number(meta.message_id) || 0;
    if (mid) row.dataset.messageId = String(mid);
    const actionsHtml = mid
      ? `<div class="msg-actions msg-actions-user">
          <button type="button" data-edit-msg><svg><use href="#i-edit"/></svg>编辑重发</button>
          <button type="button" data-copy-user><svg><use href="#i-copy"/></svg>复制</button>
        </div>`
      : "";
    row.innerHTML = `<div class="bubble">${agentHtml}${skillHtml}${webHtml}${fmtHtml}${imagesHtml}${filesHtml}<div class="msg-text">${esc(text)}</div>${actionsHtml}</div>`;
    if (!animate) row.style.animation = "none";
    $("#messages").appendChild(row);
    scrollBottom(true);
    return row;
  }

  function addAssistantMessage(opts = {}) {
    $("#welcome").hidden = true;
    const agent = opts.agent && opts.agent.name ? opts.agent : null;
    const row = document.createElement("div");
    row.className = "msg msg-assistant";
    row.innerHTML = `
      <div class="msg-avatar${agent ? " has-agent" : ""}">${esc(agent ? (agent.avatar || "AI") : "AI")}</div>
      <div class="body">
        <div class="msg-author"><b>${esc(agent ? agent.name : "AI 助手")}</b>${agent ? '<span class="msg-author-tag">智能体</span>' : ""}</div>
        <details class="reasoning" hidden>
          <summary>
            <svg class="reasoning-icon"><use href="#i-brain"/></svg>
            <span class="reasoning-label">思考过程</span>
            <span class="reasoning-dots"><i></i><i></i><i></i></span>
            <span class="reasoning-time"></span>
            <span class="reasoning-brief"></span>
            <svg class="reasoning-arrow"><use href="#i-chevron-right"/></svg>
          </summary>
          <pre></pre>
          <div class="reasoning-steps" hidden></div>
          <div class="reasoning-notes" hidden></div>
          <div class="reasoning-sources" hidden></div>
        </details>
        <div class="msg-text ${opts.streaming ? "streaming" : ""}"></div>
        <div class="kb-tags" hidden></div>
        <div class="web-tags" hidden></div>
        <div class="msg-files" hidden></div>
        <div class="msg-actions"></div>
      </div>`;
    const textEl = $(".msg-text", row);
    if (opts.reasoning) renderAssistantReasoning(row, opts.reasoning, { done: true });
    if (opts.auto) renderAutoModel(row, opts.auto);
    if (opts.model_switch) renderModelSwitch(row, opts.model_switch);
    if (opts.streaming) startAssistantThinking(row);
    if (opts.content && !opts.streaming) {
      textEl.classList.remove("streaming");
      textEl.innerHTML = renderMarkdown(opts.content);
    } else if (opts.streaming) {
      textEl.innerHTML = "";
    }
    if (opts.kb && opts.kb.length) renderKbTags(row, opts.kb);
    if (opts.agent_trace && opts.agent_trace.length) {
      opts.agent_trace.forEach((action) => noteAssistantAction(row, action));
      renderThinkingSteps(row);
    }
    if (opts.tool_images && opts.tool_images.length) appendToolImages(row, opts.tool_images);
    if (opts.tool_media && opts.tool_media.length && window.MediaUI) MediaUI.append(row, opts.tool_media);
    if (opts.web) renderWebTags(row, opts.web);
    if (opts.files && opts.files.length) renderFiles(row, opts.files);
    if (opts.actions) renderActions(row, opts.content || "", opts);
    if (opts.truncated && !(opts.files && opts.files.length)) {
      const note = document.createElement("div");
      note.className = "file-note";
      note.textContent = "回答因长度限制被截断，内容可能不完整；可以点“继续”接着写。";
      $(".body", row).appendChild(note);
    }
    if (!opts.streaming) finishAssistantThinking(row, { seconds: 0 });
    $("#messages").appendChild(row);
    scrollBottom(true);
    return row;
  }

  function setAssistantText(row, text, streaming) {
    const el = $(".msg-text", row);
    if (!el) return;
    if (streaming) {
      el.classList.add("streaming");
      el.innerHTML = renderMarkdown(text, { streaming: true });
    } else {
      el.classList.remove("streaming");
      el.innerHTML = renderMarkdown(text);
    }
  }

  function startAssistantThinking(row) {
    const box = $(".reasoning", row);
    if (!box) return;
    row._thinkingStarted = Date.now();
    row._thinkingFinished = false;
    row._agentActions = [];
    box.hidden = false;
    box.dataset.state = "thinking";
    box.open = false;
    $(".reasoning-label", box).textContent = "正在思考";
    $(".reasoning-time", box).textContent = "";
    $(".reasoning-brief", box).textContent = "";
    const pre = $(".reasoning pre", box);
    if (pre) pre.textContent = "";
    const steps = $(".reasoning-steps", box);
    if (steps) {
      steps.hidden = true;
      steps.innerHTML = "";
    }
    const notes = $(".reasoning-notes", box);
    if (notes) {
      notes.hidden = true;
      notes.innerHTML = "";
    }
  }

  function renderAssistantReasoning(row, text, opts = {}) {
    if (!text) return;
    const box = $(".reasoning", row);
    const pre = $(".reasoning pre", row);
    if (!box || !pre) return;
    const first = !pre.textContent;
    box.hidden = false;
    pre.textContent = text;
    if (opts.done) {
      box.dataset.state = "done";
      box.open = false;
      $(".reasoning-label", box).textContent = "已思考";
      const sec = Number(opts.seconds || 0);
      $(".reasoning-time", box).textContent = sec > 0 ? `${sec} 秒` : "";
    } else {
      box.dataset.state = "thinking";
      if (first) box.open = true;
      $(".reasoning-label", box).textContent = "正在思考";
      $(".reasoning-time", box).textContent = "";
    }
  }

  const THINKING_TOOL_LABELS = {
    search_knowledge_base: "知识库",
    search_library: "资料库",
    search_web: "联网",
    read_attachments: "附件",
  };

  const THINKING_TOOL_ICONS = {
    search_knowledge_base: "i-book",
    search_library: "i-folder",
    search_web: "i-search",
    read_attachments: "i-file",
  };

  function actionQuery(action) {
    const q = action && (action.query || (action.arguments && action.arguments.query));
    return String(q || "").trim();
  }

  function thinkingToolSteps(actions) {
    const seen = new Set();
    const out = [];
    (actions || []).forEach((a) => {
      if (!a || !a.tool || a.status === "skip") return;
      if (a.tool === "search_web" && a.status === "error") return; // 失败说明统一放在联网提示里
      const count = Number(a.count || 0);
      const status = a.status || "ok";
      let text = "";
      if (a.tool === "search_web") {
        text = count ? `搜索到 ${count} 个网页` : "联网检索完成";
      } else if (a.tool === "search_knowledge_base") {
        text = status === "error" ? "知识库检索失败" : (count ? `知识库命中 ${count} 条` : "知识库已检索");
      } else if (a.tool === "search_library") {
        text = status === "error" ? "资料库检索失败" : (count ? `资料库命中 ${count} 篇` : "资料库已检索");
      } else if (a.tool === "read_attachments") {
        if (status !== "error" && !count) return; // 没有附件时不再显示空步骤
        text = status === "error" ? "附件读取失败" : `读取了 ${count} 个附件`;
      } else {
        text = `${THINKING_TOOL_LABELS[a.tool] || a.tool}${status === "error" ? "检索失败" : "已检索"}`;
      }
      const key = `${a.tool}|${status}|${count}|${actionQuery(a)}`;
      if (seen.has(key)) return;
      seen.add(key);
      out.push({ text, icon: THINKING_TOOL_ICONS[a.tool] || "i-search", status });
    });
    return out;
  }

  function thinkingWebBrief(actions) {
    const ok = (actions || []).filter((a) => a && a.tool === "search_web" && (a.status || "ok") === "ok");
    if (!ok.length) return "";
    const queries = new Set();
    const sources = new Set();
    ok.forEach((a) => {
      const q = actionQuery(a);
      if (q) queries.add(q);
      (a.sources || []).forEach((s) => {
        const key = (s && (s.url || s.title)) || "";
        if (key) sources.add(key);
      });
    });
    const qCount = queries.size || ok.length;
    const sCount = sources.size;
    return `搜索 ${qCount} 个关键词${sCount ? `，参考 ${sCount} 篇资料` : ""}`;
  }

  function renderThinkingSteps(row) {
    const box = $(".reasoning", row);
    const wrap = $(".reasoning-steps", row);
    if (!box || !wrap) return;
    const steps = thinkingToolSteps(row._agentActions || []);
    if (!steps.length) {
      wrap.hidden = true;
      wrap.innerHTML = "";
      return;
    }
    wrap.hidden = false;
    wrap.innerHTML = steps.map((s) => (
      `<div class="reasoning-step${s.status === "error" ? " error" : ""}">` +
      `<svg><use href="#${s.icon}"/></svg><span>${esc(s.text)}</span></div>`
    )).join("");
    const live = !!row._thinkingStarted && !row._thinkingFinished;
    if (live) {
      box.hidden = false;
      box.open = true;
      box.dataset.state = "thinking";
    }
  }

  function setReasoningNote(row, html, opts = {}) {
    const box = $(".reasoning", row);
    const notes = $(".reasoning-notes", row);
    if (!box || !notes) return;
    notes.hidden = false;
    notes.innerHTML = html;
    box.hidden = false;
    const live = !!row._thinkingStarted && !row._thinkingFinished;
    if (live) {
      box.dataset.state = "thinking";
      $(".reasoning-label", box).textContent = "正在思考";
      $(".reasoning-time", box).textContent = "";
      if (opts.open !== false) box.open = true;
    } else {
      box.dataset.state = "done";
      $(".reasoning-label", box).textContent = "已思考";
    }
  }

  function renderWebNote(row, web) {
    if (!web) return;
    if (web.skipped) {
      const retry = String(web.skipped).includes("未开启联网")
        ? `<button type="button" class="web-retry" data-web-retry>开启联网并重试</button>` : "";
      setReasoningNote(row,
        `<span class="reasoning-note"><svg><use href="#i-search"/></svg><span>联网 · 已跳过：${esc(web.skipped)}</span>${retry}</span>`,
        { open: !row._thinkingFinished });
      return;
    }
    if (web.error) {
      setReasoningNote(row,
        `<span class="reasoning-note fail"><svg><use href="#i-search"/></svg><span>联网 · ${esc(web.error)}</span></span>`,
        { open: !row._thinkingFinished });
    }
  }

  function thinkingToolSummary(actions) {
    const seen = new Set();
    const parts = [];
    (actions || []).forEach((a) => {
      if (!a || !a.tool || a.status === "skip") return;
      const label = THINKING_TOOL_LABELS[a.tool] || a.tool;
      const count = Number(a.count || 0);
      const status = a.status || "ok";
      const key = `${a.tool}|${status}|${count}|${a.query || ""}`;
      if (seen.has(key)) return;
      seen.add(key);
      if (status === "error") parts.push(`${label}检索失败`);
      else if (a.tool === "read_attachments" && count) parts.push(`读取了 ${count} 个附件`);
      else if (count) parts.push(`${label}命中 ${count} 条`);
      else parts.push(`${label}已检索`);
    });
    return parts.length ? parts.join("，") : "";
  }

  function noteAssistantAction(row, action) {
    if (!row._agentActions) row._agentActions = [];
    row._agentActions.push(action);
  }

  function finishAssistantThinking(row, opts = {}) {
    const box = $(".reasoning", row);
    if (!box || row._thinkingFinished) return;
    row._thinkingFinished = true;
    const pre = $(".reasoning pre", box);
    const steps = $(".reasoning-steps", box);
    const notes = $(".reasoning-notes", box);
    const reasoning = pre ? pre.textContent.trim() : "";
    const stepText = steps && !steps.hidden ? steps.textContent.trim() : "";
    const noteText = notes && !notes.hidden ? notes.textContent.trim() : "";
    const toolText = thinkingToolSummary(row._agentActions || []);
    const body = reasoning || stepText || noteText || toolText;
    if (!body) {
      box.hidden = true;
      box.removeAttribute("open");
      placeWebSources(row);
      return;
    }
    if (!reasoning && !stepText && pre && toolText) pre.textContent = toolText;
    box.hidden = false;
    box.dataset.state = "done";
    box.open = false;
    $(".reasoning-label", box).textContent = "已思考";
    const sec = opts.seconds !== undefined
      ? Math.max(0, Number(opts.seconds) || 0)
      : Math.max(1, Math.round((Date.now() - (row._thinkingStarted || Date.now())) / 1000));
    $(".reasoning-time", box).textContent = sec > 0 ? `${sec} 秒` : "";
    $(".reasoning-brief", box).textContent = thinkingWebBrief(row._agentActions || []);
    placeWebSources(row);
  }

  function setAssistantReasoning(row, text) {
    renderAssistantReasoning(row, text, { done: false });
  }

  function collapseAssistantThinking(row) {
    const box = $(".reasoning", row);
    row._answerStarted = true;
    placeWebSources(row);
    if (!box || box.hidden) return;
    box.open = false;
    box.dataset.state = "done";
    $(".reasoning-label", box).textContent = "已思考";
    const sec = Math.max(1, Math.round((Date.now() - (row._thinkingStarted || Date.now())) / 1000));
    $(".reasoning-time", box).textContent = `${sec} 秒`;
    $(".reasoning-brief", box).textContent = thinkingWebBrief(row._agentActions || []);
  }

  /* 自动模式下实际用了哪个模型：只在作者行尾加个小字，不弹横幅、不改选择器 */
  function renderAutoModel(row, info) {
    if (!row || !info) return;
    const author = $(".msg-author", row);
    if (!author) return;
    let tag = $(".msg-author-model", author);
    if (!tag) {
      tag = document.createElement("span");
      tag.className = "msg-author-model";
      author.appendChild(tag);
    }
    const name = String(info.model || "").trim();
    if (!name) {
      tag.hidden = true;
      return;
    }
    tag.hidden = false;
    tag.textContent = `自动 · ${name}`;
    tag.title = info.reason || "自动按任务挑的模型";
  }

  function renderModelSwitch(row, sw) {
    if (!row || !sw || !sw.to) return;
    let el = $(".msg-notice", row);
    if (!el) {
      el = document.createElement("div");
      el.className = "msg-notice";
      const text = $(".msg-text", row);
      if (text) $(".body", row).insertBefore(el, text);
      else $(".body", row).appendChild(el);
    }
    el.innerHTML = `<svg><use href="#i-refresh"/></svg><span>${esc(sw.reason || "已自动切换到更适合任务的模型")}：<b>${esc(sw.to)}</b></span>`;
  }

  function kbChipHtml(x) {
    if (typeof x === "string") return `<span>知识库 · ${esc(x)}</span>`;
    const title = x.title || "资料";
    const label = `知识库 · ${esc(title)}`;
    const chunkId = Number(x.chunk_id || 0);
    if (!chunkId) return `<span>${label}</span>`;
    const pos = x.chunk_index ? `第 ${x.chunk_index}/${x.chunk_total || "?"} 段` : "命中片段";
    const terms = JSON.stringify(Array.isArray(x.terms) ? x.terms : []);
    return `<button type="button" class="kb-cite" data-kb-cite="${chunkId}" data-kb-title="${esc(title)}"` +
      ` data-terms="${esc(terms)}" title="${esc(pos + (x.snippet ? " · " + x.snippet : ""))}">` +
      `${label}<span class="kb-cite-pos">${esc(pos)}</span></button>`;
  }

  /* meta.kb 与 Agent 轨迹里的知识库来源合并渲染，同一段落只出现一次。 */
  function renderKbTags(row, items) {
    const box = $(".kb-tags", row);
    if (!box || !items || !items.length) return;
    const store = row._kbCites || (row._kbCites = []);
    items.forEach((item) => {
      const x = typeof item === "string" ? { title: item } : item;
      if (!x || !x.title) return;
      const key = x.chunk_id ? `c${x.chunk_id}` : `t${x.title}`;
      if (!store.some((y) => (y.chunk_id ? `c${y.chunk_id}` : `t${y.title}`) === key)) store.push(x);
    });
    box.hidden = false;
    box.innerHTML = store.map(kbChipHtml).join("");
  }

  function sourceHost(url) {
    try { return new URL(url).hostname.replace(/^www\./, ""); } catch { return ""; }
  }

  function sourceLabel(s) {
    let title = String(s.title || "").replace(/^【[^】]*】/, "").replace(/^[_-\s]+/, "").replace(/[_-\s]+$/, "").trim();
    const host = sourceHost(s.url || "");
    const short = title.length > 16 ? `${title.slice(0, 16)}…` : title;
    return { title: title || s.url || "来源", short: short || host || "来源", host };
  }

  function webTagsHtml(sources) {
    return `<span class="web-label"><svg><use href="#i-search"/></svg>来源</span>` + sources.map((s, i) => {
      const href = s.url || "";
      const label = sourceLabel(s);
      const title = `${label.title}${href ? ` ${href}` : ""}`;
      const inner = `<span class="web-no">${i + 1}</span><span class="web-title">${esc(label.short)}</span>` +
        (label.host ? `<span class="web-host">${esc(label.host)}</span>` : "");
      if (!/^(https?:\/\/|\/)/i.test(href)) {
        return `<span class="web-link" title="${esc(title)}">${inner}</span>`;
      }
      return `<a href="${esc(href)}" target="_blank" rel="noopener noreferrer" title="${esc(title)}">${inner}</a>`;
    }).join("");
  }

  function thinkingLive(row) {
    return !!row && !!row._thinkingStarted && !row._thinkingFinished && !row._answerStarted;
  }

  /* 思考未结束时，来源留在思考区里；回答开始或结束后再挪到正文下方。 */
  function placeWebSources(row) {
    const live = $(".reasoning-sources", row);
    const body = $(".web-tags", row);
    if (!live || !body) return;
    if (thinkingLive(row)) {
      if (!body.innerHTML) return;
      live.innerHTML = body.innerHTML;
      live.hidden = false;
      body.innerHTML = "";
      body.hidden = true;
      const box = $(".reasoning", row);
      if (box) {
        box.hidden = false;
        box.open = true;
        const label = $(".reasoning-label", box);
        if (label) label.textContent = "正在检索";
      }
      return;
    }
    if (live.innerHTML) {
      body.innerHTML = live.innerHTML;
      live.innerHTML = "";
      live.hidden = true;
    }
    body.hidden = !body.innerHTML;
  }

  function renderWebTags(row, web) {
    const box = $(".web-tags", row);
    if (!box || !web) return;
    if (web.skipped) {
      renderWebNote(row, web);
      return;
    }
    const sources = Array.isArray(web.sources) ? web.sources : [];
    if (web.error) renderWebNote(row, web);
    if (!sources.length) {
      placeWebSources(row);
      return;
    }
    box.innerHTML = webTagsHtml(sources);
    placeWebSources(row);
  }

  function renderAgentAction(row, action = {}) {
    if (!row || !action || !action.tool) return;
    noteAssistantAction(row, action);
    renderThinkingSteps(row);
    if (action.images && action.images.length) appendToolImages(row, action.images);
    if (action.media && action.media.length && window.MediaUI) MediaUI.append(row, action.media);
    if (action.status !== "skip" && Array.isArray(action.sources) && action.sources.length) {
      const kbItems = action.sources
        .filter((s) => s && s.chunk_id)
        .map((s) => ({ title: s.title, chunk_id: s.chunk_id }));
      if (kbItems.length) renderKbTags(row, kbItems);
    }
    const box = $(".reasoning", row);
    if (box && action.status !== "skip" && !$(".reasoning pre", box).textContent.trim()) {
      box.hidden = false;
      box.dataset.state = "thinking";
      $(".reasoning-label", box).textContent = "正在检索";
    }
  }

  /* 工具产出的图片（例如文生图）直接铺在回答里，点开可放大 */
  function appendToolImages(row, urls = []) {
    const seen = row._toolImages || (row._toolImages = new Set());
    const fresh = urls.filter((u) => typeof u === "string" && u && !seen.has(u));
    if (!fresh.length) return;
    let box = $(".msg-tool-images", row);
    if (!box) {
      box = document.createElement("div");
      box.className = "msg-images msg-tool-images";
      const textEl = $(".msg-text", row);
      if (textEl) textEl.after(box);
      else $(".body", row).insertBefore(box, $(".msg-actions", row));
    }
    fresh.forEach((u) => seen.add(u));
    box.insertAdjacentHTML("beforeend", fresh.map((u, i) => {
      const name = `生成图 ${seen.size - fresh.length + i + 1}`;
      return `<button type="button" class="msg-image" data-img-preview="${esc(u)}" data-img-name="${esc(name)}" title="点击放大"><img src="${esc(u)}" alt="${esc(name)}" loading="lazy"></button>`;
    }).join(""));
  }

  /* 编辑重发：就地改成输入框，确认后截断后续消息再重新发送 */
  function startEditUserMessage(row) {
    if (!row || row._editing) return;
    if (S.stream) return toast("正在生成，请稍候");
    const mid = Number(row.dataset.messageId) || 0;
    if (!mid) return toast("这条消息还没有记录 ID，刷新页面后再试");
    const textEl = $(".msg-text", row);
    const actions = $(".msg-actions", row);
    if (!textEl) return;
    const original = textEl.textContent;
    row._editing = true;
    textEl.hidden = true;
    if (actions) actions.hidden = true;
    const box = document.createElement("div");
    box.className = "msg-edit";
    box.innerHTML = `<textarea class="msg-edit-input" rows="3"></textarea>
      <div class="msg-edit-actions">
        <button type="button" class="btn sm primary" data-edit-send>重发</button>
        <button type="button" class="btn sm" data-edit-cancel>取消</button>
        <span class="hint">重发会删掉这条之后的问答</span>
      </div>`;
    $(".bubble", row).appendChild(box);
    const input = $(".msg-edit-input", box);
    input.value = original;
    input.style.height = "auto";
    input.style.height = Math.min(200, input.scrollHeight + 4) + "px";
    input.focus();
    input.setSelectionRange(original.length, original.length);

    const close = () => {
      row._editing = false;
      box.remove();
      textEl.hidden = false;
      if (actions) actions.hidden = false;
    };

    $("[data-edit-cancel]", box).addEventListener("click", close);
    $("[data-edit-send]", box).addEventListener("click", async () => {
      const text = input.value.trim();
      if (!text) return toast("内容不能为空");
      const btn = $("[data-edit-send]", box);
      btn.disabled = true;
      btn.textContent = "处理中…";
      try {
        const res = await ConfirmDanger.open({
          operation: "chat.message.truncate",
          target_id: `${S.cid}:${mid}`,
          toast: false,
        });
        if (!res.confirmed) {
          btn.disabled = false;
          btn.textContent = "重发";
          return;
        }
        let node = row;
        while (node) { const next = node.nextElementSibling; node.remove(); node = next; }
        sendMessage(text, {});
      } catch (e) {
        btn.disabled = false;
        btn.textContent = "重发";
        toast(e.message || "重发失败");
      }
    });
    input.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") close();
      if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey)) $("[data-edit-send]", box).click();
    });
  }

  /* 朗读：走已有的 /api/chat/tts，播放期间按钮变成「停止」 */
  function playAssistantSpeech(row, btn) {
    if (row._audio && !row._audio.paused) {
      row._audio.pause();
      row._audio = null;
      if (btn) btn.innerHTML = '<svg><use href="#i-voice"/></svg>朗读';
      return;
    }
    if (row._ttsBusy) return;
    const textEl = $(".msg-text", row);
    const text = (textEl ? textEl.innerText : "").trim();
    if (!text) return toast("这条回答还没有内容");
    row._ttsBusy = true;
    const label = btn ? btn.innerHTML : "";
    if (btn) { btn.disabled = true; btn.textContent = "合成中…"; }
    api("/api/chat/tts", { method: "POST", body: { text: text.slice(0, 2000) } })
      .then((d) => {
        const audio = new Audio(d.url);
        row._audio = audio;
        if (btn) {
          btn.disabled = false;
          btn.innerHTML = '<svg><use href="#i-stop"/></svg>停止';
        }
        audio.onended = () => {
          row._audio = null;
          if (btn) { btn.disabled = false; btn.innerHTML = label; }
        };
        audio.onerror = () => {
          row._audio = null;
          if (btn) { btn.disabled = false; btn.innerHTML = label; }
          toast("音频播放失败");
        };
        return audio.play().catch(() => toast("浏览器拦截了自动播放，请再点一次"));
      })
      .catch((e) => {
        if (btn) { btn.disabled = false; btn.innerHTML = label; }
        toast(e.message || "语音合成失败");
      })
      .finally(() => { row._ttsBusy = false; });
  }

  function fileExpiry(f, nowMs = Date.now()) {
    const exp = Number(f && f.expires_at) || 0;
    const deleted = Number(f && f.deleted_at) || 0;
    if ((f && f.cleaned) || deleted > 0) {
      return { state: "cleaned", download: false, badge: "已清理",
        text: `已于 ${f.deleted_text || fmtTime(deleted)} 自动清理`, title: "文件已到期并被自动清理，请重新生成" };
    }
    if ((f && f.expired) || (exp > 0 && exp * 1000 <= nowMs)) {
      return { state: "expired", download: false, badge: "已过期",
        text: `已于 ${f.expires_text || fmtTime(exp)} 到期`, title: "文件已过期，下载入口已关闭" };
    }
    if (!exp) return { state: "none", download: true, badge: "", text: "", title: "" };
    const days = Math.max(0, Math.ceil((exp * 1000 - nowMs) / 86400000));
    const warn = Number(f.warn_days) || 3;
    if (days <= warn) {
      return { state: "soon", download: true, badge: `剩 ${days} 天`,
        text: `仅剩 ${days} 天 · ${f.expires_text || fmtTime(exp)} 到期`, title: "到期后会自动删除，请尽快下载" };
    }
    return { state: "active", download: true, badge: "",
      text: `有效至 ${f.expires_text || fmtTime(exp)} · 剩 ${days} 天`, title: "" };
  }

  function renderFiles(row, files) {
    const box = $(".msg-files", row);
    if (!box || !files || !files.length) return;
    box.hidden = false;
    box.innerHTML = files.map((f) => {
      const kind = (f.kind || "docx").toLowerCase();
      const expiry = fileExpiry(f);
      const body = `<span class="file-ico">${esc(f.short || kind.toUpperCase())}</span>
        <span class="file-meta"><b>${esc(f.name)}</b><span>${esc(f.label || "文件")} · ${fmtBytes(Number(f.size) || 0)}</span>
        ${expiry.text ? `<span class="file-expiry">${esc(expiry.text)}</span>` : ""}</span>`;
      if (!expiry.download) {
        return `<div class="file-card ${expiry.state}" title="${esc(expiry.title)}">${body}
          <span class="file-dl">${esc(expiry.badge)}</span></div>`;
      }
      return `<div class="file-card ${expiry.state}" data-kind="${esc(kind)}" title="${esc(expiry.title)}">${body}
        <span class="file-actions">
          <button type="button" class="file-act" data-preview-file="${esc(f.id)}" data-file-name="${esc(f.name)}">
            <svg><use href="#i-file"/></svg>预览</button>
          <a class="file-dl" href="${esc(f.url)}" download="${esc(f.name)}" title="${esc(expiry.title || `下载 ${f.name}`)}">
            <svg><use href="#i-download"/></svg>下载</a>
        </span></div>`;
    }).join("");
  }

  function openFilePreview(fileId, name, base = "/api/files/generated") {
    closeFilePreview();
    const safeBase = String(base || "/api/files/generated").replace(/[^a-zA-Z0-9_\-/]/g, "");
    const wrap = document.createElement("div");
    wrap.className = "file-preview-wrap";
    wrap.innerHTML = `
      <div class="file-preview-scrim" data-close-preview></div>
      <div class="file-preview-panel" role="dialog" aria-modal="true" aria-label="文件预览">
        <div class="file-preview-head">
          <span class="file-preview-title"><svg><use href="#i-file"/></svg><b>${esc(name || "文件预览")}</b></span>
          <span class="file-preview-acts">
            <a class="btn ghost sm" href="${esc(safeBase)}/${esc(fileId)}" download>下载</a>
            <button type="button" class="btn ghost sm" data-close-preview aria-label="关闭">关闭</button>
          </span>
        </div>
        <div class="file-preview-body"><div class="file-preview-loading">正在打开预览…</div>
          <iframe title="文件预览" src="${esc(safeBase)}/${esc(fileId)}/preview?embed=1"></iframe>
        </div>
        <div class="file-preview-foot">看到排版不满意，直接回对话里点“重新生成”即可。</div>
      </div>`;
    document.body.appendChild(wrap);
    const frame = $("iframe", wrap);
    if (frame) frame.addEventListener("load", () => {
      const loading = $(".file-preview-loading", wrap);
      if (loading) loading.remove();
    });
    document.addEventListener("keydown", filePreviewEsc);
  }

  function closeFilePreview() {
    $$(".file-preview-wrap").forEach((el) => el.remove());
    document.removeEventListener("keydown", filePreviewEsc);
  }

  function filePreviewEsc(ev) {
    if (ev.key === "Escape") closeFilePreview();
  }

  function renderActions(row, content, opts = {}) {
    const box = $(".msg-actions", row);
    if (!box) return;
    const fb = opts.feedback && (opts.feedback.score === 1 || opts.feedback.score === -1)
      ? opts.feedback.score : 0;
    box.innerHTML = `
      <button type="button" data-like class="${fb === 1 ? "active" : ""}" title="有帮助">${'<svg><use href="#i-like"/></svg>'}赞</button>
      <button type="button" data-dislike class="${fb === -1 ? "active" : ""}" title="没帮助">${'<svg><use href="#i-dislike"/></svg>'}踩</button>
      <button type="button" data-copy-text>${'<svg><use href="#i-copy"/></svg>'}复制</button>
      <button type="button" data-tts>${'<svg><use href="#i-voice"/></svg>'}朗读</button>
      <button type="button" data-md-export title="导出 Markdown">${'<svg><use href="#i-download"/></svg>'}导出</button>
      <button type="button" data-continue title="接着往下写">${'<svg><use href="#i-chevron-down"/></svg>'}续写</button>
      <button type="button" data-regen>${'<svg><use href="#i-refresh"/></svg>'}重新生成</button>`;
    box.dataset.content = content;
    if (opts.messageId) box.dataset.messageId = String(opts.messageId);
    box.dataset.feedback = String(fb);
    renderMetaLine(row, opts);
  }

  function renderMetaLine(row, opts = {}) {
    const body = $(".body", row);
    if (!body) return;
    const old = $(".msg-meta", row);
    if (old) old.remove();
    const parts = [];
    if (opts.model) parts.push(String(opts.model));
    const ms = Number(opts.total_ms || opts.ttft_ms || 0);
    if (ms > 0) parts.push(`${(ms / 1000).toFixed(1)}s`);
    const tin = Number(opts.tokens_in || 0);
    const tout = Number(opts.tokens_out || 0);
    const tok = tin + tout || Number(opts.tokens || 0);
    if (tin > 0 || tout > 0) {
      parts.push(`输入 ${tin.toLocaleString()} · 输出 ${tout.toLocaleString()} tokens`);
      const totalMs = Number(opts.total_ms || 0);
      if (tout > 0 && totalMs > 0) {
        const genMs = Math.max(1, totalMs - Number(opts.ttft_ms || 0));
        parts.push(`${(tout / (genMs / 1000)).toFixed(1)} tok/s`);
      }
    } else if (tok > 0) {
      parts.push(`${tok.toLocaleString()} tokens`);
    }
    if (Number(opts.tool_rounds || 0) > 0) parts.push(`工具 ${opts.tool_rounds} 轮`);
    const status = String(opts.status || "");
    if (status === "running") parts.push("上次生成未完成 · 已保存部分内容");
    else if (status === "stopped") parts.push("已停止");
    else if (status === "error") {
      const code = String(opts.error_code || "");
      parts.push(code === "upstream_timeout" ? "上游超时"
        : code === "upstream_network" ? "网络中断"
        : (code === "upstream_server" || code === "upstream_interrupted") ? "上游异常"
        : "生成失败");
    }
    if (opts.truncated || String(opts.finish_reason || "") === "length") {
      parts.push("回答已截断");
    }
    if (!parts.length) return;
    const line = document.createElement("div");
    line.className = "msg-meta";
    line.textContent = parts.join(" · ");
    const box = $(".msg-actions", row);
    body.insertBefore(line, box ? box.nextSibling : null);
  }

  function setFeedbackState(row, score) {
    const box = $(".msg-actions", row);
    if (!box) return;
    const like = $("[data-like]", box);
    const dislike = $("[data-dislike]", box);
    if (like) like.classList.toggle("active", score === 1);
    if (dislike) dislike.classList.toggle("active", score === -1);
    box.dataset.feedback = String(score);
  }

  async function submitFeedback(btn, score) {
    const row = btn.closest(".msg");
    const box = $(".msg-actions", row);
    const mid = box && box.dataset.messageId;
    if (!mid) { toast("回答还没落库，稍候再反馈"); return; }
    const current = Number(box.dataset.feedback || 0);
    const next = current === score ? 0 : score;
    try {
      const data = await api(`/api/chat/messages/${mid}/feedback`, {
        method: "POST", body: { score: next },
      });
      setFeedbackState(row, Number(data.score ?? next));
    } catch (e) { toast(e.message); }
  }

  function exportMessageMd(btn) {
    const row = btn.closest(".msg");
    const box = $(".msg-actions", row);
    const text = (box && box.dataset.content) || ($(".msg-text", row)?.textContent) || "";
    if (!text.trim()) { toast("没有可导出的内容"); return; }
    const title = ($("#currentTitle")?.textContent || "回答")
      .replace(/[\\/:*?"<>|]/g, "").trim().slice(0, 40) || "回答";
    const blob = new Blob([text], { type: "text/markdown;charset=utf-8" });
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = `${title}.md`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }

  /* 自动滚动：用户上滑看历史时不再强行把视口拽回底部，改为右下角「回到底部」。 */
  function scrollBottom(force = false) {
    const sc = $("#chatScroll");
    if (!sc) return;
    const near = sc.scrollHeight - sc.scrollTop - sc.clientHeight < 160;
    const go = () => { sc.scrollTop = sc.scrollHeight; };
    if (S.scrollFollow === false && !force) {
      showJumpLatest(true);
      return;
    }
    if (force || near) {
      go();
      S.scrollFollow = true;
      showJumpLatest(false);
      if (force) requestAnimationFrame(() => requestAnimationFrame(go));
    } else {
      showJumpLatest(true);
    }
  }

  function showJumpLatest(on) {
    const btn = $("#jumpLatest");
    if (btn) btn.hidden = !on;
  }

  function syncScrollFollow() {
    const sc = $("#chatScroll");
    if (!sc) return;
    const gap = sc.scrollHeight - sc.scrollTop - sc.clientHeight;
    S.scrollFollow = gap < 120;
    showJumpLatest(!S.scrollFollow && sc.scrollHeight > sc.clientHeight + 60);
  }

  /* 轻量 Markdown：先转义，再处理常用语法；不执行 HTML/脚本。 */
  function mdLang(lang) {
    const key = String(lang || "").toLowerCase();
    const map = {
      py: "Python", python: "Python", js: "JavaScript", javascript: "JavaScript",
      ts: "TypeScript", typescript: "TypeScript", sh: "Shell", bash: "Shell", shell: "Shell",
      ps1: "PowerShell", powershell: "PowerShell", json: "JSON", html: "HTML",
      css: "CSS", sql: "SQL", yml: "YAML", yaml: "YAML", md: "Markdown",
      java: "Java", go: "Go", rust: "Rust", c: "C", cpp: "C++", csharp: "C#",
    };
    return map[key] || (key ? key.toUpperCase() : "代码");
  }

  /* 轻量语法高亮：先整体转义，再把注释/字符串抽成占位符，最后标记关键字与数字。 */
  const HL_RULES = {
    py: { kw: "def class import from as return if elif else for while try except finally with lambda and or not in is None True False pass break continue global nonlocal yield assert raise async await del", cmt: ["#"], str: "sqdq" },
    js: { kw: "const let var function return if else for while do switch case break continue new class extends import export from as await async try catch finally throw typeof instanceof delete in of null undefined true false this super yield", cmt: ["//", "/*"], str: "sqdqb" },
    ts: { kw: "const let var function return if else for while do switch case break continue new class extends import export from as await async try catch finally throw typeof instanceof delete in of null undefined true false this super yield interface type enum implements public private readonly", cmt: ["//", "/*"], str: "sqdqb" },
    json: { kw: "true false null", cmt: [], str: "d" },
    sh: { kw: "if then else elif fi for in do done while until case esac function return export local echo cd exit", cmt: ["#"], str: "sqd" },
    ps1: { kw: "function param if else elseif foreach for while return try catch finally throw filter where select begin process end", cmt: ["#"], str: "sqd" },
    sql: { kw: "select from where join left right inner outer group by order having limit offset insert into values update set delete create table index view as and or not null is distinct union all case when then else end on", cmt: ["--"], str: "sqd", ci: true },
    html: { kw: "", cmt: ["<!--"], str: "sqd" },
    css: { kw: "", cmt: ["/*"], str: "sqd" },
  };

  function hlFamily(lang) {
    const key = String(lang || "").toLowerCase();
    if (key === "javascript") return "js";
    if (key === "typescript") return "ts";
    if (key === "python") return "py";
    if (key === "bash" || key === "shell" || key === "zsh" || key === "console") return "sh";
    if (key === "powershell" || key === "ps") return "ps1";
    if (key === "yml" || key === "yaml" || key === "ini" || key === "conf") return "sh";
    return HL_RULES[key] ? key : "";
  }

  const STR_PATTERNS = {
    sq: /'([^'\\\n]|\\.)*'/g,
    dq: /"([^"\\\n]|\\.)*"/g,
    sqdq: /'([^'\\\n]|\\.)*'|"([^"\\\n]|\\.)*"/g,
    sqdqb: /'([^'\\\n]|\\.)*'|"([^"\\\n]|\\.)*"|`([^`\\]|\\.)*`/g,
    d: /"([^"\\\n]|\\.)*"/g,
  };

  function highlightCode(code, lang) {
    const fam = hlFamily(lang);
    let text = esc(String(code || ""));
    if (!fam) return text;
    const rules = HL_RULES[fam];
    const stash = [];

    /* 1. 注释整体摘下 */
    for (const mark of rules.cmt) {
      if (mark === "/*" || mark === "<!--") {
        const close = mark === "/*" ? "\\*/" : "--&gt;";
        const open = mark === "/*" ? "\\/\\*" : "&lt;!--";
        text = text.replace(new RegExp(`${open}[\\s\\S]*?${close}`, "g"), (m) => {
          stash.push(`<span class="tok-cmt">${m}</span>`);
          return `\u0001${stash.length - 1}\u0001`;
        });
      } else if (mark === "--") {
        text = text.replace(/(^|\n)([^\n]*?)(--[^\n]*)/g, (m, head, pre, tail) => {
          stash.push(`<span class="tok-cmt">${tail}</span>`);
          return `${head}${pre}\u0001${stash.length - 1}\u0001`;
        });
      } else {
        const esc_mark = mark === "#" ? "#" : mark;
        text = text.replace(new RegExp(`(^|\\n)([^\\n]*?)(${esc_mark}[^\\n]*)`, "g"),
          (m, head, pre, tail) => {
            stash.push(`<span class="tok-cmt">${tail}</span>`);
            return `${head}${pre}\u0001${stash.length - 1}\u0001`;
          });
      }
    }
    /* 2. 字符串 */
    const strRe = STR_PATTERNS[rules.str] || STR_PATTERNS.sqdq;
    if (strRe) {
      text = text.replace(strRe, (m) => {
        stash.push(`<span class="tok-str">${m}</span>`);
        return `\u0001${stash.length - 1}\u0001`;
      });
    }
    /* 3. 关键字（整词） */
    if (rules.kw) {
      const words = rules.kw.split(/\s+/).filter(Boolean);
      const flags = rules.ci ? "gi" : "g";
      const re = new RegExp(`(^|[^\\w$&\\u0001])((${words.map(w => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")}))(?=[^\\w$]|$)`, flags);
      text = text.replace(re, (m, head, word) => `${head}<span class="tok-kw">${word}</span>`);
    }
    /* 4. 数字 */
    text = text.replace(/(^|[^\w.])(\d+(?:\.\d+)?)(?![\w.])/g,
      (m, head, num) => `${head}<span class="tok-num">${num}</span>`);
    /* 5. 还原占位符 */
    return text.replace(/\u0001(\d+)\u0001/g, (m, i) => stash[Number(i)] || "");
  }

  function mdCode(lang, code, open = false) {
    const body = String(code || "").replace(/^\n+|\n+$/g, "");
    if (open) {
      return `<div class="md-code is-open"><div class="md-code-head">` +
        `<span class="md-code-lang">${esc(mdLang(lang))}</span>` +
        `<span class="md-code-lines">输出中…</span></div>` +
        `<pre><code>${esc(body)}</code></pre></div>`;
    }
    const lines = body ? body.split("\n").length : 0;
    const html = highlightCode(body, lang);
    return `<div class="md-code"><div class="md-code-head">` +
      `<span class="md-code-lang">${esc(mdLang(lang))}</span>` +
      `<span class="md-code-lines">${lines} 行</span>` +
      `<span class="md-code-tools">` +
      `<button type="button" class="md-code-btn" data-copy-code><svg><use href="#i-copy"/></svg>复制</button>` +
      `<button type="button" class="md-code-btn" data-wrap-code title="切换自动换行"><svg><use href="#i-menu"/></svg>换行</button>` +
      `<button type="button" class="md-code-btn" data-dl-code title="下载这段代码"><svg><use href="#i-download"/></svg>下载</button>` +
      `</span></div><pre><code>${html}</code></pre></div>`;
  }

  function mdInline(text) {
    return text
      .replace(/`([^`\n]+)`/g, "<code>$1</code>")
      .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
        '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>')
      .replace(/\*\*([^*\n]+)\*\*/g, "<strong>$1</strong>")
      .replace(/~~([^~\n]+)~~/g, "<del>$1</del>")
      .replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, "$1<em>$2</em>");
  }

  function renderMarkdown(src, opts = {}) {
    let text = String(src || "");
    const blocks = [];
    text = text.replace(/```([a-zA-Z0-9_+.-]*)[ \t]*\r?\n?([\s\S]*?)```/g, (_, lang, code) => {
      const i = blocks.length;
      blocks.push(mdCode(lang, code));
      return `\n\u0000BLOCK${i}\u0000\n`;
    });
    if (opts.streaming) {
      const openAt = text.lastIndexOf("```");
      if (openAt >= 0) {
        const tail = text.slice(openAt + 3);
        const lang = (tail.match(/^[a-zA-Z0-9_+.-]*/) || [""])[0];
        const code = tail.slice(lang.length).replace(/^\r?\n/, "");
        const i = blocks.length;
        blocks.push(mdCode(lang, code, true));
        text = `${text.slice(0, openAt)}\n\u0000BLOCK${i}\u0000\n`;
      }
    }
    const work = esc(text);
    const lines = work.split(/\r?\n/);
    const out = [];
    let list = null;
    const closeList = () => { if (list) { out.push(`</${list}>`); list = null; } };
    const isTableSep = (s) => /^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$/.test(s);
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i].trimEnd();
      if (!line.trim()) { closeList(); continue; }
      const codeBlock = line.match(/^\u0000BLOCK(\d+)\u0000$/);
      if (codeBlock) {
        closeList();
        out.push(blocks[Number(codeBlock[1])] || "");
        continue;
      }
      const h = line.match(/^(#{1,4})\s+(.*)$/);
      if (h) {
        closeList();
        const n = h[1].length;
        out.push(`<h${n}>${mdInline(h[2])}</h${n}>`);
        continue;
      }
      if (/^\s*(?:---+|___+|\*\*\*+)\s*$/.test(line)) {
        closeList();
        out.push("<hr>");
        continue;
      }
      if (/^\s*\|.*\|\s*$/.test(line) && i + 1 < lines.length && isTableSep(lines[i + 1])) {
        closeList();
        const cells = (s) => s.trim().replace(/^\||\|$/g, "").split("|").map((x) => x.trim());
        const head = cells(line);
        const rows = [];
        i += 2;
        while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) {
          rows.push(cells(lines[i]));
          i++;
        }
        i--;
        out.push(`<div class="md-table-wrap"><table><thead><tr>${head.map((c) => `<th>${mdInline(c)}</th>`).join("")}</tr></thead><tbody>${rows.map((r) => `<tr>${head.map((_, c) => `<td>${mdInline(r[c] || "")}</td>`).join("")}</tr>`).join("")}</tbody></table></div>`);
        continue;
      }
      const ul = line.match(/^\s*[-*]\s+(.*)$/);
      const ol = line.match(/^\s*\d+\.\s+(.*)$/);
      if (ul || ol) {
        const type = ul ? "ul" : "ol";
        if (list !== type) { closeList(); out.push(`<${type}>`); list = type; }
        out.push(`<li>${mdInline((ul || ol)[1])}</li>`);
        continue;
      }
      if (/^\s*&gt;\s+/.test(line)) {
        closeList();
        out.push(`<blockquote>${mdInline(line.replace(/^\s*&gt;\s+/, ""))}</blockquote>`);
        continue;
      }
      closeList();
      out.push(`<p>${mdInline(line)}</p>`);
    }
    closeList();
    const html = out.join("").replace(/\u0000BLOCK(\d+)\u0000/g, (_, i) => blocks[Number(i)] || "");
    return `<div class="md">${html}${opts.streaming ? '<span class="md-caret" aria-hidden="true"></span>' : ""}</div>`;
  }

  function kbHighlight(text, terms) {
    const list = (Array.isArray(terms) ? terms : [])
      .filter((t) => t && String(t).trim().length > 1)
      .sort((a, b) => String(b).length - String(a).length)
      .slice(0, 6);
    if (!list.length) return esc(text);
    let out = "", i = 0;
    while (i < text.length) {
      let hit = null;
      for (const raw of list) {
        const term = String(raw);
        const idx = text.indexOf(term, i);
        if (idx >= 0 && (!hit || idx < hit.idx)) hit = { idx, term };
      }
      if (!hit) { out += esc(text.slice(i)); break; }
      out += esc(text.slice(i, hit.idx)) + `<mark>${esc(hit.term)}</mark>`;
      i = hit.idx + hit.term.length;
    }
    return out;
  }

  function closeKbCitation() {
    document.querySelector(".kb-cite-viewer")?.remove();
  }

  function kbCiteRender(box, data, terms) {
    const title = $(".kb-cite-title", box);
    const meta = $(".kb-cite-meta", box);
    const body = $(".kb-cite-body", box);
    const prev = $("[data-kb-prev]", box);
    const next = $("[data-kb-next]", box);
    title.textContent = data.title || "引用原文";
    const bits = [];
    if (data.scope === "personal") bits.push(`个人库${data.username ? " · " + data.username : ""}`);
    else bits.push("公共库");
    bits.push(data.index ? `第 ${data.index} 段，共 ${data.total} 段` : `共 ${data.total} 段`);
    if (data.folder) bits.push(`文件夹 ${data.folder}`);
    if (data.tags) bits.push(`标签 ${data.tags}`);
    meta.textContent = bits.join(" · ");
    body.innerHTML = `<pre>${kbHighlight(String(data.content || ""), terms)}</pre>`;
    prev.disabled = !data.prev_chunk_id;
    next.disabled = !data.next_chunk_id;
    prev.dataset.to = data.prev_chunk_id || "";
    next.dataset.to = data.next_chunk_id || "";
    box._kbTerms = terms || box._kbTerms || [];
    box._kbCopy = data.content || "";
  }

  async function loadKbCitation(box, chunkId) {
    const body = $(".kb-cite-body", box);
    body.innerHTML = `<pre class="kb-cite-loading">加载中…</pre>`;
    try {
      const data = await api(`/api/my/kb/chunk/${encodeURIComponent(chunkId)}`);
      kbCiteRender(box, data, box._kbTerms);
    } catch (err) {
      body.innerHTML = `<pre>读取失败：${esc(err.message || "该段落已不存在")}</pre>`;
    }
  }

  async function openKbCitation(chunkId, title, terms) {
    closeKbCitation();
    const box = document.createElement("div");
    box.className = "kb-cite-viewer";
    box.innerHTML = `<div class="kb-cite-card" role="dialog" aria-modal="true" aria-label="引用原文">
      <header><div class="kb-cite-title">${esc(title || "引用原文")}</div>
        <button type="button" class="kb-cite-close" aria-label="关闭"><svg viewBox="0 0 24 24" aria-hidden="true"><use href="#i-close"/></svg></button></header>
      <div class="kb-cite-meta"></div>
      <div class="kb-cite-body"><pre class="kb-cite-loading">加载中…</pre></div>
      <footer>
        <button type="button" class="btn sm" data-kb-prev disabled>上一段</button>
        <button type="button" class="btn sm" data-kb-next disabled>下一段</button>
        <button type="button" class="btn sm" data-kb-copy>复制原文</button>
      </footer>
    </div>`;
    box._kbTerms = Array.isArray(terms) ? terms : [];
    box.addEventListener("click", (ev) => {
      if (ev.target === box || ev.target.closest(".kb-cite-close")) { closeKbCitation(); return; }
      const nav = ev.target.closest("[data-kb-prev],[data-kb-next]");
      if (nav && nav.dataset.to) { loadKbCitation(box, nav.dataset.to); return; }
      if (ev.target.closest("[data-kb-copy]")) {
        const text = box._kbCopy || "";
        navigator.clipboard?.writeText(text).then(() => {
          const btn = ev.target.closest("[data-kb-copy]");
          btn.textContent = "已复制";
          setTimeout(() => { btn.textContent = "复制原文"; }, 1500);
        }).catch(() => { const btn = ev.target.closest("[data-kb-copy]"); btn.textContent = "复制失败"; });
      }
    });
    document.body.appendChild(box);
    await loadKbCitation(box, chunkId);
  }

  function closeImagePreview() {
    document.querySelector(".img-viewer")?.remove();
  }

  function openImagePreview(src, name) {
    closeImagePreview();
    const box = document.createElement("div");
    box.className = "img-viewer";
    box.innerHTML = `<button type="button" class="img-viewer-close" aria-label="关闭"><svg viewBox="0 0 24 24" aria-hidden="true"><use href="#i-close"/></svg></button>
      <img src="${esc(src)}" alt="${esc(name || "图片")}">
      <div class="img-viewer-name">${esc(name || "图片")}</div>`;
    box.addEventListener("click", (ev) => {
      if (ev.target.closest(".img-viewer-close") || ev.target === box) closeImagePreview();
    });
    document.body.appendChild(box);
  }
