/* 用户端 · 流式生成、停止 / 重生成、排队与错误 | 原 app.js 第 1932–2187 行 */
"use strict";
  /* ------------------------------------------------------------------ 生成 */
  function streamingOn(on) {
    $("#sendBtn").hidden = on;
    $("#stopBtn").hidden = !on;
    $("#stopBtn").disabled = false;
    /* 回答期间仍可继续输入，但不能直接发送；先停止或等待完成。 */
    $("#messageInput").disabled = false;
    $("#messageInput").placeholder = on
      ? "回答中，可继续输入，停止后可发送…"
      : "给 AI 一个任务，或粘贴一段文字…";
    $("#modelSelect").disabled = on && false;
    $("#composer").classList.toggle("busy", on);
    $("#composer").classList.toggle("is-generating", on);
    $("#composer").setAttribute("aria-busy", String(!!on));
    const state = $("#composerState");
    if (state) {
      state.hidden = !on;
      state.innerHTML = on
        ? '<span class="composer-state-dot" aria-hidden="true"></span><span>正在生成</span><em>可继续输入；停止后恢复发送</em>'
        : "";
    }
    if (typeof syncSendState === "function") syncSendState();
  }

  function currentModel() {
    if (typeof modelIsAuto === "function" && modelIsAuto()) return AUTO_MODEL;
    const m = selectedModel();
    if (m && m.key) return m.key;
    const v = $("#modelSelect").value || "";
    return v.startsWith("preset:") ? "" : v;   /* 助手不是模型，别把它当模型名发出去 */
  }

  async function sendMessage(text, opts = {}) {
    if (S.uploading) return toast("文件还在上传，请稍候");
    if (S.stream) {
      return toast("正在生成，请先停止或等待完成后再发送");
    }
    if (!S.user) return showAuth();
    if (!S.models.length) return toast("当前账号没有可用模型，请联系管理员分配");
    const autoMode = (S.prefs && S.prefs.model) === AUTO_MODEL;
    const imageCount = (opts.regenerate ? [] : S.attachments).filter((f) => f.kind === "image").length;
    let model = autoMode ? autoPickModel(imageCount > 0) : selectedModel();
    if (autoMode && !model) {
      return toast(imageCount > 0 ? "自动模式下没有能看图的模型，请手动选一个" : "自动模式下没有可用模型");
    }
    if (!model) return toast("请先选择模型");
    if (!autoMode && !modelRunnable(model)) {
      await ensureModelLoaded(model.key);
      model = selectedModel();
      if (!modelRunnable(model)) return toast("模型尚未就绪，请重新选择");
    }
    let message = String(text || "").trim();
    const regen = !!opts.regenerate;
    const cont = !!opts.continue;
    const attachments = (regen || cont) ? [] : S.attachments.slice();
    const skill = regen ? (S.lastSkill || S.skill) : S.skill;
    const web = regen ? S.lastWeb : S.web;
    const agentMode = regen ? S.lastAgentMode : S.agentMode;
    const deep = regen ? S.lastDeep : S.deep;
    const outFormat = regen ? (S.lastOutputFormat || S.outputFormat) : S.outputFormat;
    const agent = S.agentId ? (S.agents.find((a) => Number(a.id) === Number(S.agentId)) || null) : null;
    if (!message && attachments.length) message = "请阅读这些附件并总结要点。";
    if (!message) return;
    let idleGuard = true;
    let idleSeconds = 200;
    try {
      const meta = await (await fetch("/api/meta", { credentials: "same-origin" })).json();
      idleGuard = meta.stream_idle_guard !== false;
      idleSeconds = Math.max(30, Math.min(1800, Number(meta.stream_idle_seconds || 200)));
    } catch { /* 读不到就按默认保护，不能让页面无限转 */ }
    if (imageCount && !model.vision) {
      toast("当前模型不能直接看图：本轮只带 OCR 文字，换视觉模型后可看原图");
    }

    if (!regen && !cont) {
      S.lastUserMessage = message;
      addUserMessage(message, true, { attachments, skill, web, agent, output_format: outFormat });
    }
    $("#welcome").hidden = true;
    if (!cont) {
      $("#messageInput").value = "";
      autoResizeInput();
      clearComposerDraft(S.cid);
      clearKbMentions();
      closeComposerPop();
    }

    const assistant = addAssistantMessage({ streaming: true, model: currentModel(), agent });
    scrollBottom(false);
    if (outFormat) {
      setAssistantText(assistant, `正在整理 ${OUT_FORMATS[outFormat]}…`, true);
    }
    const textEl = $(".msg-text", assistant);
    let content = "";
    let reasoning = "";
    let done = false;
    let stopped = false;
    let fileMode = !!outFormat;
    let fileDone = false;
    let timer = 0;
    let pending = false;
    let waitTimer = 0;
    let waitStarted = 0;
    let gotDelta = false;
    let lastEventAt = Date.now();
    let idleKilled = false;
    const IDLE_LIMIT_MS = idleGuard ? idleSeconds * 1000 : 0; /* 0 = 后台关掉了空闲超时保护 */
    const controller = new AbortController();
    S.abort = controller;
    S.stream = { assistant, controller };

    streamingOn(true);
    const csrf = cookie("wb_csrf");
    const payload = {
      message,
      model: currentModel() || null,
      conversation_id: S.cid || null,
      temperature: Number(S.prefs.temperature) || 0.7,
      max_tokens: Number(S.prefs.maxTokens) || 2048,
      use_kb: !!S.prefs.useKb,
      kb_doc_ids: [...S.kbMentions].map((m) => Number(m.id)).filter(Boolean),
      library_docs: [...S.librarySelected],
      regenerate: regen,
      cont: cont,
      attachments: attachments.map((f) => f.id),
      vision: (autoMode ? imageCount > 0 : !!model.vision) && !!model.vision,
      skill: skill ? skill.id : null,
      preset: (S.prefs && S.prefs.preset) || null,
      web: !!web,
      agent_mode: !!agentMode,
      agent_id: S.agentId || null,
      output_format: outFormat || null,
      assist_reason: deep ? "用户开启深度增强" : "",
    };
    S.lastSkill = skill || null;
    S.lastWeb = !!web;
    S.lastAgentMode = !!agentMode;
    S.lastDeep = !!deep;
    S.lastOutputFormat = outFormat || "";
    if (!regen) {
      S.attachments = [];
      renderAttachments();
      setSkill(null);
    }
    if (S.cid) {
      if (S.convSystemPrompt) payload.system_prompt = S.convSystemPrompt;
    } else if (S.prefs.systemPrompt) {
      payload.system_prompt = S.prefs.systemPrompt;
    }

    waitStarted = Date.now();
    const showWait = () => {
      if (!S.stream) return;
      const sec = Math.floor((Date.now() - waitStarted) / 1000);
      const meta = $("#currentMeta");
      if (meta) meta.textContent = sec >= 5 ? `正在生成… 已等待 ${sec} 秒` : "正在生成…";
      if (IDLE_LIMIT_MS && !idleKilled && Date.now() - lastEventAt > IDLE_LIMIT_MS) {
        idleKilled = true;
        controller.abort();
      }
    };
    showWait();
    waitTimer = setInterval(showWait, 1000);

    try {
      const res = await fetch("/api/chat/stream", {
        method: "POST",
        credentials: "same-origin",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": csrf,
        },
        body: JSON.stringify(payload),
        signal: controller.signal,
      });
      if (res.status === 401) { showAuth(); throw new Error("登录已失效，请重新登录"); }
      if (!res.ok) {
        let data = null;
        const raw = await res.text();
        try { data = JSON.parse(raw); } catch {}
        throw new Error(errorText(data, `请求失败（${res.status}）`));
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buf = "";
      while (true) {
        const { value, done: eof } = await reader.read();
        if (eof) break;
        lastEventAt = Date.now();
        buf += decoder.decode(value, { stream: true });
        const events = buf.split(/\r?\n\r?\n/);
        buf = events.pop() || "";
        for (const ev of events) {
          const dataLines = ev.split(/\r?\n/).filter((x) => x.startsWith("data:"));
          if (!dataLines.length) continue;
          const raw = dataLines.map((x) => x.slice(5).trim()).join("\n");
          let evt = null;
          try { evt = JSON.parse(raw); } catch { continue; }
          if (evt.type === "meta") {
            if (evt.conversation_id) {
              const wasNew = !S.cid;
              S.cid = evt.conversation_id;
              syncChatUrl(S.cid);
              renderConversations();
              if (wasNew) {
                $("#currentTitle").textContent = message.replace(/\n/g, " ").slice(0, 30) || "新对话";
                $("#currentMeta").textContent = "正在生成…";
                updateConversationLater();
              }
            }
            if (evt.kb && evt.kb.length) renderKbTags(assistant, evt.kb);
            if (evt.auto) renderAutoModel(assistant, evt.auto);
            if (evt.model_switch) {
              renderModelSwitch(assistant, evt.model_switch);
              /* 真被换过就把选择器同步成实际用的模型，别让上面写着 0.5B、回答却来自 9B。 */
              if (evt.model_switch.to) setModel(evt.model_switch.to, false);
            }
            if (evt.assist && evt.assist.state === "assist") {
              renderModelSwitch(assistant, {
                from: "本地模型",
                to: `${evt.assist.provider || "云端"} · ${evt.assist.model || ""}`,
                reason: evt.assist.reason,
              });
            } else if (evt.assist && evt.assist.state === "local" && deep) {
              toast(evt.assist.reason || "本次没有上云");
            }
            if (evt.file_mode) {
              fileMode = true;
              setAssistantText(assistant, `正在整理 ${OUT_FORMATS[evt.output_format] || "文档"}…`, true);
            } else if (evt.web) {
              renderWebTags(assistant, evt.web);
              scrollBottom(false);
            }
          } else if (evt.type === "agent_action") {
            renderAgentAction(assistant, evt.action);
            scrollBottom(false);
          } else if (evt.type === "assist") {
            renderModelSwitch(assistant, {
              from: "本地模型",
              to: `${evt.provider || "云端"} · ${evt.model || ""}`,
              reason: evt.reason || "本地失败，已由云端补强",
            });
          } else if (evt.type === "route_switch") {
            renderModelSwitch(assistant, {
              from: evt.from,
              to: `${evt.provider || "备用"} · ${evt.to || ""}`,
              reason: evt.reason || "主模型首包失败，已自动切换备用模型",
            });
          } else if (evt.type === "reasoning") {
            reasoning += evt.text || "";
            setAssistantReasoning(assistant, reasoning);
            scrollBottom(false);
          } else if (evt.type === "delta") {
            content += evt.text || "";
            pending = true;
            if (!gotDelta) {
              gotDelta = true;
              collapseAssistantThinking(assistant);
              if (waitTimer) { clearInterval(waitTimer); waitTimer = 0; }
              const meta = $("#currentMeta");
              if (meta) meta.textContent = "正在输出…";
            }
            if (!timer) {
              timer = setTimeout(() => {
                timer = 0;
                if (pending && S.stream) {
                  pending = false;
                  if (fileMode) {
                    setAssistantText(assistant, `正在排版 ${OUT_FORMATS[outFormat] || "文档"}，已接收 ${content.length} 字…`, true);
                  } else {
                    setAssistantText(assistant, content, true);
                  }
                  scrollBottom(false);
                }
              }, fileMode ? 180 : 60);
            }
          } else if (evt.type === "error") {
            throw new Error(evt.message || "生成失败");
          } else if (evt.type === "done") {
            done = true;
            stopped = !!evt.stopped;
            if (waitTimer) { clearInterval(waitTimer); waitTimer = 0; }
            const actionOpts = {
              messageId: evt.message_id,
              model: currentModel(),
              ttft_ms: evt.ttft_ms || 0,
              total_ms: evt.total_ms || 0,
              tokens_in: evt.tokens_in || 0,
              tokens_out: evt.tokens_out || 0,
              tokens: evt.tokens || 0,
              tool_rounds: evt.tool_rounds || 0,
            };
            const files = Array.isArray(evt.files) ? evt.files : [];
            if (files.length) {
              fileDone = true;
              content = evt.summary || `已生成${files[0].label || "文件"}，点击下方卡片下载。`;
              setAssistantText(assistant, content, false);
              renderFiles(assistant, files);
              renderActions(assistant, content, actionOpts);
            } else if (fileMode && evt.file_error) {
              setAssistantText(assistant, content || "（没有返回内容）", false);
              const note = document.createElement("div");
              note.className = "file-note";
              note.textContent = `${evt.file_error}。以上正文可直接复制。`;
              $(".body", assistant).appendChild(note);
              renderActions(assistant, content, actionOpts);
            } else {
              setAssistantText(assistant, content, false);
              renderActions(assistant, content, actionOpts);
            }
            if (evt.ttft_ms) {
              const tin = Number(evt.tokens_in || 0);
              const tout = Number(evt.tokens_out || 0);
              const totalMs = Number(evt.total_ms || 0);
              const genMs = Math.max(1, totalMs - Number(evt.ttft_ms || 0));
              const speed = tout > 0 && totalMs > 0 ? `${(tout / (genMs / 1000)).toFixed(1)} tok/s` : "—";
              $("#currentMeta").textContent =
                `首字 ${(evt.ttft_ms / 1000).toFixed(1)}s · 输入 ${tin} · 输出 ${tout} · ${speed}`;
            }
            finishAssistantThinking(assistant);
            updateContextBar().catch(() => {});
            scrollBottom(fileDone);
          }
        }
      }
    } catch (e) {
      if (e.name === "AbortError" && idleKilled) {
        const msg = `上游 ${idleSeconds} 秒没有任何返回，已自动中断。`
          + "模型可能卡在 NAS / CPU 上：重启那边的 Ollama，或换一个更小的模型再试；"
          + "也可以在控制台「通用助手」里关掉「上游空闲超时保护」，让它继续等。";
        renderErrorCard(assistant, msg, true);
        toast("上游超时，已中断");
      } else if (e.name === "AbortError") {
        stopped = true;
      } else {
        renderErrorCard(assistant, e.message || "生成失败", true);
        toast(e.message);
      }
    } finally {
      finishAssistantThinking(assistant);
      if (timer) clearTimeout(timer);
      if (waitTimer) { clearInterval(waitTimer); waitTimer = 0; }
      const meta = $("#currentMeta");
      if (meta && (meta.textContent.startsWith("正在生成") || meta.textContent.startsWith("正在输出"))) {
        meta.textContent = done
          ? `已完成 · 用时 ${Math.max(1, Math.round((Date.now() - waitStarted) / 1000))}s`
          : (stopped ? "已停止" : "已中断");
      }
      const resend = S.resendAfterStop || "";
      S.resendAfterStop = "";
      if (content) {
        if (!fileDone) setAssistantText(assistant, content, false);
        renderActions(assistant, content);
      } else if (resend && assistant && assistant.parentNode) {
        /* 被打断且一个字都没出：直接去掉这条空回答，别留一个空头像块。 */
        assistant.remove();
      } else if (stopped) {
        setAssistantText(assistant, "（已停止）", false);
      } else {
        setAssistantText(assistant, done ? "（没有返回内容）" : "（生成中断）", false);
      }
      S.stream = null;
      S.abort = null;
      streamingOn(false);
      if (S.cid) {
        updateConversationLater();
        if (stopped && !resend) setTimeout(() => openConversation(S.cid), 350);
      }
      if (resend) setTimeout(() => sendMessage(resend), 30);
    }
  }

  /* 错误卡片：一句话说明 + 两个动作（重试 / 换个模型），不弹横幅 */
  function renderErrorCard(assistant, message, allowRetry = false) {
    if (!assistant) return;
    const body = $(".body", assistant);
    if (!body) return;
    const box = document.createElement("div");
    box.className = "msg-error";
    const text = document.createElement("div");
    text.className = "msg-error-text";
    text.textContent = message;
    box.appendChild(text);
    if (allowRetry) {
      const acts = document.createElement("div");
      acts.className = "msg-error-acts";
      acts.innerHTML = `<button type="button" class="btn sm" data-retry-last>重试</button>`;
      box.appendChild(acts);
      acts.addEventListener("click", (ev) => {
        if (!ev.target.closest("[data-retry-last]")) return;
        box.remove();
        const row = assistant;
        const last = $$("#messages .msg-assistant").pop();
        if (S.stream) return toast("正在生成，请稍候");
        if (last && last === row) last.remove();
        if (S.lastUserMessage) sendMessage(S.lastUserMessage, { regenerate: true });
        else toast("没有可重试的消息");
      });
    }
    body.appendChild(box);
  }

  /* 回答中继续发送：先中断当前流，收尾后立刻把这条新消息发出去，输入框不再被锁。 */
  function interruptAndSend(text) {
    const msg = String(text || "").trim();
    if (!msg) return;
    $("#messageInput").value = "";
    autoResizeInput();
    if (!S.abort) {
      S.stream = null;
      sendMessage(msg);
      return;
    }
    S.resendAfterStop = msg;
    toast("已中断当前回答，正在发送新消息");
    S.abort.abort();
  }

  function updateConversationLater() {
    clearTimeout(updateConversationLater._t);
    updateConversationLater._t = setTimeout(() => {
      loadConversations($("#convSearch").value.trim());
      if (S.cid) {
        const c = S.conversations.find((x) => Number(x.id) === Number(S.cid));
        if (c && $("#currentTitle").textContent === "新对话") $("#currentTitle").textContent = c.title || "对话";
      }
    }, 220);
  }

  async function regenerate() {
    if (S.stream) return toast("正在生成，请稍候");
    let lastUser = S.lastUserMessage;
    if (!lastUser) {
      const rows = $$("#messages .msg-user .msg-text");
      lastUser = rows.length ? rows[rows.length - 1].textContent : "";
    }
    if (!lastUser) return toast("没有可重新生成的消息");
    const assistants = $$("#messages .msg-assistant");
    const last = assistants[assistants.length - 1];
    if (!last) return toast("最后一条不是模型回复");
    last.remove();
    await sendMessage(lastUser, { regenerate: true });
  }

  function stopStream() {
    if (!S.abort) return;
    const btn = $("#stopBtn");
    if (btn) {
      btn.disabled = true;
      btn.title = "正在停止…";
    }
    const state = $("#composerState");
    if (state) {
      state.hidden = false;
      state.innerHTML = '<span class="composer-state-dot" aria-hidden="true"></span><span>正在停止生成</span><em>保留已生成内容</em>';
    }
    S.abort.abort();
    toast("已停止生成");
  }


  /* ------------------------------------------------ 上下文用量条与参数预设 */
  const TEMP_PRESETS = {
    precise: { temperature: 0.2, maxTokens: 1024, label: "精准" },
    balanced: { temperature: 0.7, maxTokens: 2048, label: "均衡" },
    creative: { temperature: 1.0, maxTokens: 4096, label: "创意" },
  };

  function fmtTokens(n) {
    const v = Number(n) || 0;
    if (v < 1000) return String(v);
    return `${(v / 1000).toFixed(v < 10000 ? 1 : 0)}k`;
  }

  function currentTempPreset() {
    const prefs = S.prefs || PREF_DEFAULT;
    for (const [key, p] of Object.entries(TEMP_PRESETS)) {
      if (Math.abs(Number(prefs.temperature) - p.temperature) < 0.12) return key;
    }
    return "";
  }

  function renderParamChips() {
    const box = $("#paramChips");
    if (!box) return;
    const active = currentTempPreset();
    $$("button", box).forEach((b) => b.classList.toggle("on", b.dataset.tempPreset === active));
  }

  function applyTempPreset(name) {
    const p = TEMP_PRESETS[name];
    if (!p) return;
    savePrefs({ temperature: p.temperature, maxTokens: p.maxTokens });
    if ($("#setTemp")) {
      $("#setTemp").value = String(p.temperature);
      if ($("#tempValue")) $("#tempValue").textContent = p.temperature.toFixed(1);
    }
    if ($("#setMaxTokens")) $("#setMaxTokens").value = String(p.maxTokens);
    renderParamChips();
    toast(`已切到「${p.label}」：温度 ${p.temperature} · 上限 ${p.maxTokens}`);
  }

  let ctxTimer = 0;
  function scheduleContextBar() {
    clearTimeout(ctxTimer);
    ctxTimer = setTimeout(() => { updateContextBar().catch(() => {}); }, 600);
  }

  async function updateContextBar() {
    const meter = $("#ctxMeter");
    if (!meter) return;
    renderParamChips();
    const draft = ($("#messageInput")?.value || "").trim();
    if (!S.cid && !draft) { meter.hidden = true; return; }
    try {
      const q = new URLSearchParams();
      if (S.cid) q.set("cid", String(S.cid));
      if (draft) q.set("draft", draft.slice(0, 2000));
      const d = await api("/api/chat/context?" + q.toString());
      const ctx = Number(d.ctx) || 8192;
      const used = Number(d.used) || 0;
      const ratio = ctx ? used / ctx : 0;
      meter.hidden = false;
      const fill = $("#ctxFill");
      if (fill) {
        fill.style.width = `${Math.min(100, ratio * 100).toFixed(1)}%`;
        fill.classList.toggle("warn", ratio >= 0.75);
      }
      const text = $("#ctxText");
      if (text) text.textContent = `上下文 ${fmtTokens(used)} / ${fmtTokens(ctx)}`;
    } catch (e) {
      meter.hidden = true;
    }
  }
