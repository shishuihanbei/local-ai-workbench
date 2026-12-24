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
        ? '<span class="composer-state-dot" aria-hidden="true"></span><span>正在生成</span><em>可继续输入；Ctrl+Enter 停止并发送</em>'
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

  function streamError(message, kind, code = "") {
    const e = new Error(message || "生成失败");
    e.kind = kind || "server";
    e.code = code || "";
    return e;
  }

  /* 服务端错误码 → 前端错误类别；认不出来的码保持空，交给文案规则判断。 */
  function kindFromCode(code) {
    const c = String(code || "");
    if (c === "admission_limited") return "busy";
    if (c === "content_blocked") return "content";
    if (c === "upstream_network") return "network";
    if (c === "upstream_timeout") return "timeout";
    if (c === "upstream_server" || c === "upstream_interrupted") return "server";
    /* 上游明确拒绝（鉴权失败、模型不存在、参数不合法）重试也没用；
       结果没落库是“保存”问题，两者都不能混进“服务端错误 · 可重试”。 */
    if (c === "upstream_rejected") return "config";
    if (c === "persist_failed") return "persist";
    if (c === "terminal_error") return "server";
    return "";
  }

  function classifyStreamFailure(e) {
    const kind = String((e && e.kind) || "");
    const code = String((e && e.code) || "");
    const raw = String((e && e.message) || "生成失败");
    if (kind === "network") return { kind, message: `网络连接中断：${raw}。请检查网络后重试。`, toast: "网络中断", retry: true };
    if (kind === "timeout" || /超时|timed out|没有任何返回/i.test(raw)) {
      return { kind: "timeout", message: `上游长时间没有响应：${raw}。模型可能卡住或过慢，可稍后重试或换更小的模型。`, toast: "上游超时", retry: true };
    }
    if (kind === "busy" || code === "admission_limited") {
      return { kind: "busy", message: `服务繁忙：${raw}。稍等几秒再重试，或换一个模型。`, toast: "服务繁忙，请稍后重试", retry: true };
    }
    if (kind === "content" || code === "content_blocked") {
      return { kind: "content", message: `内容未能通过检查：${raw}`, toast: raw, retry: false };
    }
    if (kind === "model" || /所有候选模型都失败|所有节点都失败|模型不可用|没有可用模型|model.*(not|unavailable)|no models/i.test(raw)) {
      return { kind: "model", message: `模型暂时不可用：${raw}。可换一个模型或稍后重试。`, toast: "模型不可用", retry: true };
    }
    if (kind === "network" || /Failed to fetch|Load failed|NetworkError|network error|ECONN|连接被重置|网络/i.test(raw)) {
      return { kind: "network", message: `网络连接中断：请检查网络后重试（${raw}）`, toast: "网络中断", retry: true };
    }
    if (kind === "server" || /服务端|服务器|HTTP 5\d\d|500|502|503|504/i.test(raw)) {
      return { kind: "server", message: `服务端错误：${raw}。这不是你的输入问题，可直接重试。`, toast: "服务端错误", retry: true };
    }
    return { kind: "server", message: `生成失败：${raw}`, toast: raw, retry: true };
  }

  function currentMaxMessageId() {
    let maxId = 0;
    document.querySelectorAll("[data-message-id]").forEach((row) => {
      const id = Number(row.dataset.messageId) || 0;
      if (id > maxId) maxId = id;
    });
    return maxId;
  }

  function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
  }

  /* 停止后不能猜“350ms 一定写完”。轮询服务端消息，直到新助手消息真正落库。 */
  async function waitForAssistantPersisted(cid, afterId, timeoutMs = 8000) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
      try {
        const res = await fetch(`/api/chat/conversations/${cid}/messages`, {
          credentials: "same-origin",
        });
        if (!res.ok) return { ok: false, reason: `http_${res.status}` };
        const data = await res.json();
        const assistants = (data.items || []).filter((m) => m.role === "assistant");
        const last = assistants[assistants.length - 1];
        if (last && Number(last.id) > afterId) {
          const meta = last.meta && typeof last.meta === "object" ? last.meta : {};
          const status = String(meta.status || (meta.stopped ? "stopped" : "done"));
          /* running 是流开始时创建的占位行，不能当成“已保存”提前重载。 */
          if (status !== "running") {
            return { ok: true, status, message: last };
          }
        }
      } catch (e) {
        if (Date.now() >= deadline) return { ok: false, reason: "network" };
      }
      await sleep(250);
    }
    return { ok: false, reason: "timeout" };
  }

  function markSaveUnconfirmed(assistant, text) {
    if (!assistant || !assistant.parentNode) return;
    let note = assistant.querySelector(".persist-note");
    if (!note) {
      note = document.createElement("div");
      note.className = "file-note persist-note";
      $(".body", assistant).appendChild(note);
    }
    note.textContent = text;
  }

  function retryLastStream() {
    if (!S.lastUserMessage) return toast("没有可重试的消息");
    if (S.stream || S.sending) return toast("正在生成，请先停止或等待完成后再重试");
    const replay = S.lastRequest ? { ...S.lastRequest } : null;
    sendMessage(S.lastUserMessage, replay ? { regenerate: true, replay } : { regenerate: true });
  }

  function sendMessage(text, opts = {}) {
    /* 入口同步占位：任何 await 之前就把本次发送标成 in-flight，避免快速双击
       在 S.stream 建立前启动两个请求。真正状态在 finally 里按序号释放。 */
    if (S.stream || S.sending) {
      toast("正在生成，请先停止或等待完成后再发送");
      return Promise.resolve(false);
    }
    const seq = (S.sendSeq || 0) + 1;
    S.sendSeq = seq;
    S.sending = true;
    return sendMessageInner(text, opts, seq).finally(() => {
      if (S.sendSeq === seq) S.sending = false;
    });
  }

  async function sendMessageInner(text, opts = {}, sendSeq = 0) {
    if (S.stream) {
      return toast("正在生成，请先停止或等待完成后再发送");
    }
    if (S.uploading) return toast("附件还在上传或解析，请等待全部完成后再发送");
    if (typeof attachmentsBlocking === "function" && attachmentsBlocking()) {
      return toast("有附件上传或解析失败，请重试或移除后再发送");
    }
    if (!S.user) return showAuth();
    /* 清单为空先别判死：可能只是 /api/models 瞬时失败（后台模型正在启动、网关抖动）。
       同步复核一次，仍然为空才拒绝，并给出与状态机一致的原因（T26 R6）。 */
    if (!S.models.length) {
      const recovered = typeof ensureModelsFresh === "function" ? await ensureModelsFresh(2500) : false;
      if (!recovered) {
        return toast(typeof modelUnavailableReason === "function"
          ? modelUnavailableReason()
          : "当前账号没有可用模型，请联系管理员分配");
      }
    }
    const replay = (opts.replay && typeof opts.replay === "object") ? opts.replay : null;
    if (replay && replay.conversationId != null
        && Number(replay.conversationId) !== Number(S.cid || 0)) {
      return toast("请求快照属于另一个会话，已阻止跨会话重试");
    }
    let autoMode = (S.prefs && S.prefs.model) === AUTO_MODEL;
    if (replay && replay.modelKey) autoMode = replay.modelKey === AUTO_MODEL;
    const imageCount = (opts.regenerate ? [] : S.attachments).filter((f) => f.kind === "image").length;
    let model = autoMode ? autoPickModel(imageCount > 0) : selectedModel();
    if (replay && replay.modelKey && replay.modelKey !== AUTO_MODEL) {
      model = (S.models || []).find((m) => m.key === replay.modelKey) || model;
    }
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
    const skill = replay ? (replay.skill || null) : (regen ? (S.lastSkill || S.skill) : S.skill);
    const web = replay ? !!replay.web : (regen ? S.lastWeb : S.web);
    const agentMode = replay ? !!replay.agentMode : (regen ? S.lastAgentMode : S.agentMode);
    const deep = replay ? !!replay.deep : (regen ? S.lastDeep : S.deep);
    const outFormat = replay ? String(replay.outputFormat || "") : (regen ? (S.lastOutputFormat || S.outputFormat) : S.outputFormat);
    const agent = replay && replay.agentId
      ? (S.agents.find((a) => Number(a.id) === Number(replay.agentId)) || null)
      : (S.agentId ? (S.agents.find((a) => Number(a.id) === Number(S.agentId)) || null) : null);
    const request = replay ? { ...replay } : {
      modelKey: currentModel() || (model && model.key) || "",
      temperature: Number(S.prefs.temperature) || 0.7,
      maxTokens: Number(S.prefs.maxTokens) || 2048,
      useKb: !!S.prefs.useKb,
      kbDocIds: [...S.kbMentions].map((m) => Number(m.id)).filter(Boolean),
      libraryDocs: [...S.librarySelected],
      skill,
      web,
      agentMode,
      deep,
      outputFormat: outFormat,
      agentId: S.agentId || null,
      preset: (S.prefs && S.prefs.preset) || null,
      vision: (autoMode ? imageCount > 0 : !!model.vision) && !!model.vision,
      systemPrompt: S.cid ? S.convSystemPrompt : (S.prefs.systemPrompt || ""),
      message,
      conversationId: S.cid || null,
    };
    if (!regen || !replay) S.lastRequest = { ...request };
    if (!message && attachments.length) message = "请阅读这些附件并总结要点。";
    if (!message) return;
    if (S.lastRequest && !replay) S.lastRequest.message = message;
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

    const beforeMessageId = currentMaxMessageId();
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
    let doneStatus = "";
    let doneFinish = "";
    let doneTruncated = false;
    let doneError = "";
    let doneCode = "";
    let doneStreamEnd = "";
    /* 服务端给的“值不值得重试”：只有 4xx 配置类错误会明确说 false，
       缺省按可重试处理，保持老服务端兼容。 */
    let doneRetryable = true;
    let pendingError = null;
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
    const streamSeq = S.openedConversation;
    S.abort = controller;
    S.stream = { assistant, controller, seq: streamSeq };
    const streamIsCurrent = () => (
      streamSeq === S.openedConversation
      && !!S.stream
      && S.stream.assistant === assistant
      && S.stream.controller === controller
    );

    streamingOn(true);
    const csrf = cookie("wb_csrf");
    const clientRequestId = (typeof crypto !== "undefined" && crypto.randomUUID)
      ? crypto.randomUUID()
      : `${Date.now()}-${sendSeq}-${Math.random().toString(16).slice(2)}`;
    const payload = {
      message,
      model: request.modelKey || null,
      conversation_id: S.cid || null,
      client_request_id: clientRequestId,
      temperature: Number(request.temperature) || 0.7,
      max_tokens: Number(request.maxTokens) || 2048,
      use_kb: !!request.useKb,
      kb_doc_ids: [...(request.kbDocIds || [])],
      library_docs: [...(request.libraryDocs || [])],
      regenerate: regen,
      cont: cont,
      attachments: (regen || cont) ? [] : (typeof sendAttachmentsPayload === "function"
        ? sendAttachmentsPayload() : attachments.map((f) => f.id)),
      vision: !!request.vision,
      skill: request.skill ? request.skill.id : null,
      preset: request.preset || null,
      web: !!request.web,
      agent_mode: !!request.agentMode,
      agent_id: request.agentId || null,
      output_format: request.outputFormat || null,
      assist_reason: request.deep ? "用户开启深度增强" : "",
    };
    S.lastSkill = skill || null;
    S.lastWeb = !!web;
    S.lastAgentMode = !!agentMode;
    S.lastDeep = !!deep;
    S.lastOutputFormat = outFormat || "";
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
      let res;
      try {
        res = await fetch("/api/chat/stream", {
          method: "POST",
          credentials: "same-origin",
          headers: {
            "Content-Type": "application/json",
            "X-CSRF-Token": csrf,
          },
          body: JSON.stringify(payload),
          signal: controller.signal,
        });
      } catch (e) {
        /* 用户主动停止/空闲超时也算 AbortError：只在非主动取消时标记服务状态条 */
        if (e.name !== "AbortError" && typeof noteNetFailure === "function") noteNetFailure(0, e);
        throw e;
      }
      if (res.status >= 500 && typeof noteNetFailure === "function") noteNetFailure(res.status, null);
      else if (res.ok && (S.netState || "online") !== "online" && typeof setNetState === "function") setNetState("online");
      if (res.status === 401) { showAuth(); throw streamError("登录已失效，请重新登录", "auth", "unauthorized"); }
      if (!res.ok) {
        let data = null;
        const raw = await res.text();
        try { data = JSON.parse(raw); } catch {}
        const kind = res.status === 429 ? "busy" : (res.status >= 500 ? "server" : "request");
        throw streamError(errorText(data, `请求失败（${res.status}）`), kind, `http_${res.status}`);
      }
      /* 服务端已接受请求后才释放本地附件队列；网络失败时附件仍留在队列里可重试。 */
      if (!regen) {
        if (typeof releaseSentAttachments === "function") releaseSentAttachments();
        else S.attachments = [];
        renderAttachments();
        setSkill(null);
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buf = "";
      while (true) {
        const { value, done: eof } = await reader.read();
        if (eof) break;
        if (!streamIsCurrent()) {
          controller.abort();
          break;
        }
        lastEventAt = Date.now();
        buf += decoder.decode(value, { stream: true });
        const events = buf.split(/\r?\n\r?\n/);
        buf = events.pop() || "";
        for (const ev of events) {
          if (!streamIsCurrent()) {
            controller.abort();
            break;
          }
          const dataLines = ev.split(/\r?\n/).filter((x) => x.startsWith("data:"));
          if (!dataLines.length) continue;
          const raw = dataLines.map((x) => x.slice(5).trim()).join("\n");
          let evt = null;
          try { evt = JSON.parse(raw); } catch { continue; }
          if (evt.type === "meta") {
            if (!streamIsCurrent()) {
              controller.abort();
              break;
            }
            if (evt.conversation_id) {
              const wasNew = !S.cid;
              S.cid = evt.conversation_id;
              if (S.lastRequest && !replay) S.lastRequest.conversationId = S.cid;
              syncChatUrl(S.cid);
              renderConversations();
              if (typeof renderShareButton === "function") renderShareButton();
              if ($("#msgFindBtn")) $("#msgFindBtn").hidden = false;
              if ($("#clearMessagesBtn")) $("#clearMessagesBtn").hidden = false;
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
            const code = String(evt.code || "");
            const kind = kindFromCode(code) || (/所有候选模型都失败|所有节点都失败|模型不可用|没有可用模型/.test(String(evt.message || ""))
              ? "model" : "server");
            /* 先记住错误，继续读 done：终态以服务端 done.status 为准；
               只有流结束仍没有 done 时才用 error 事件兜底。 */
            pendingError = streamError(evt.message || "生成失败", kind, code);
          } else if (evt.type === "done") {
            done = true;
            doneStatus = String(evt.status || (content ? "ok" : "error"));
            doneFinish = String(evt.finish_reason || "");
            doneTruncated = !!evt.truncated || doneFinish === "length";
            doneError = String(evt.error || "服务端未能完成这次生成");
            doneCode = String(evt.error_code || "");
            doneStreamEnd = String(evt.stream_end || "");
            doneRetryable = evt.retryable !== false;
            stopped = doneStatus === "stopped";
            pendingError = null;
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
            if (evt.persist_error) {
              markSaveUnconfirmed(assistant, "服务端没有保存这条回答；当前内容只存在于页面。"
                + "请复制留存，或稍后重试。");
              S.lastErrorKind = "server";
              toast("服务端未保存回答");
            }
            if (doneStatus !== "ok" && doneStatus !== "stopped") {
              /* 终态类别以服务端 error_code 为准：截断/超时/断网不能被说成笼统的服务端错误。 */
              S.lastErrorKind = kindFromCode(doneCode) || "server";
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
        if (!done && pendingError) throw pendingError;
      }
    } catch (e) {
      if (e.name === "AbortError" && idleKilled) {
        const msg = `上游 ${idleSeconds} 秒没有任何返回，已自动中断。`
          + "模型可能卡在 NAS / CPU 上：重启那边的 Ollama，或换一个更小的模型再试；"
          + "也可以在控制台「通用助手」里关掉「上游空闲超时保护」，让它继续等。";
        renderErrorCard(assistant, msg, true, "timeout");
        toast("上游超时，已中断");
        S.lastErrorKind = "timeout";
      } else if (e.name === "AbortError") {
        stopped = true;
        S.lastErrorKind = "user_stopped";
      } else {
        const info = classifyStreamFailure(e);
        S.lastErrorKind = info.kind;
        renderErrorCard(assistant, info.message, info.retry, info.kind);
        toast(info.toast || "生成失败");
      }
    } finally {
      if (timer) clearTimeout(timer);
      if (waitTimer) { clearInterval(waitTimer); waitTimer = 0; }
      if (!streamIsCurrent()) {
        const ownsThisStream = !!S.stream
          && S.stream.assistant === assistant
          && S.stream.controller === controller;
        if (ownsThisStream) {
          /* 会话已切走、还没有新流接管：必须把旧的全局流状态清掉，否则新会话无法发送。 */
          S.stream = null;
          S.abort = null;
          streamingOn(false);
          if (typeof updateAttachmentComposerState === "function") updateAttachmentComposerState();
        }
        return;
      }
      finishAssistantThinking(assistant);
      const meta = $("#currentMeta");
      const failLabel = {
        network: "网络错误",
        server: "服务端错误",
        model: "模型不可用",
        busy: "服务繁忙",
        content: "内容未通过检查",
        timeout: "上游超时",
        config: "上游拒绝了这次请求",
        persist: "结果未保存",
      }[String(S.lastErrorKind || "")] || "生成中断";
      meta.textContent = done
        ? (doneStatus !== "ok" && doneStatus !== "stopped"
          ? `${failLabel}${doneRetryable ? " · 可重试" : " · 需检查模型配置"}`
          : doneStatus === "stopped" ? "已停止"
          /* 缺 [DONE] 有三种事实：finish_reason 已收尾、连接提前结束、长度截断。
             按服务端 stream_end 标签分开说，不能一律说成“已截断”或“服务端错误”。 */
          : doneStreamEnd === "finish_without_done" ? "上游未发送结束标记 · 内容已收尾"
          : doneStreamEnd === "eof_without_done" ? "上游提前结束 · 内容可能不完整"
          : doneTruncated ? "回答已截断 · 可继续"
          : `已完成 · 用时 ${Math.max(1, Math.round((Date.now() - waitStarted) / 1000))}s`)
        : (stopped ? "已停止" : `${failLabel} · 可重试`);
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
      if (done && doneStatus !== "ok" && doneStatus !== "stopped") {
        renderErrorCard(assistant, doneError, doneRetryable, S.lastErrorKind || "server");
        toast("生成未完成");
      } else if (done && doneTruncated && !fileDone) {
        const note = document.createElement("div");
        note.className = "file-note";
        note.textContent = doneStreamEnd === "eof_without_done"
          ? "上游连接在结束标记前断开，已收到的内容可能不完整；可以重发或点“继续”补齐。"
          : doneStreamEnd === "finish_without_done"
          ? "上游没有发送结束标记，但已给出结束原因；内容按已收正文保存。"
          : "回答因长度限制被截断，内容可能不完整；可以点“继续”接着写。";
        $(".body", assistant).appendChild(note);
      }
      S.stream = null;
      S.abort = null;
      streamingOn(false);
      if (typeof updateAttachmentComposerState === "function") updateAttachmentComposerState();
      if (S.cid) {
        updateConversationLater();
        if (stopped && !resend) {
          const stopCid = S.cid;
          const stopSeq = streamSeq;
          if (meta) meta.textContent = "已停止 · 等待服务端确认保存";
          waitForAssistantPersisted(stopCid, beforeMessageId, 8000).then((saved) => {
            if (S.cid !== stopCid || S.stream || S.openedConversation !== stopSeq) return;
            if (!saved.ok) {
              if (meta) meta.textContent = "已停止 · 服务端未确认保存";
              markSaveUnconfirmed(assistant, "服务端未确认保存。请稍后刷新会话；如果仍然看不到，"
                + "说明上一轮没有落库，可直接重试。");
              toast("服务端未确认保存，请刷新查看");
              return;
            }
            if (saved.status === "error") {
              markSaveUnconfirmed(assistant, "已停止，但服务端保存时发生错误；请刷新查看已保存的部分。");
            }
            openConversation(stopCid);
          }).catch(() => {
            if (meta) meta.textContent = "已停止 · 服务端未确认保存";
            markSaveUnconfirmed(assistant, "查询保存状态失败，请刷新会话查看。");
          });
        }
      }
      if (resend) setTimeout(() => sendMessage(resend), 30);
    }
  }

  /* 错误卡片：一句话说明 + 两个动作（重试 / 换个模型），不弹横幅 */
  function renderErrorCard(assistant, message, allowRetry = false, kind = "") {
    if (!assistant) return;
    const body = $(".body", assistant);
    if (!body) return;
    const box = document.createElement("div");
    box.className = "msg-error";
    if (kind) box.dataset.errorKind = kind;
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
        if (S.stream || S.sending) return toast("正在生成，请稍候");
        if (last && last === row) last.remove();
        retryLastStream();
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
    if (S.stream || S.sending) return toast("正在生成，请稍候");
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
    saveComposerDraft();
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
  let ctxSeq = 0;
  function scheduleContextBar() {
    clearTimeout(ctxTimer);
    ctxTimer = setTimeout(() => { updateContextBar().catch(() => {}); }, 600);
  }

  async function updateContextBar() {
    const meter = $("#ctxMeter");
    if (!meter) return;
    const seq = ++ctxSeq;
    renderParamChips();
    const draft = ($("#messageInput")?.value || "").trim();
    if (!S.cid && !draft) { meter.hidden = true; return; }
    try {
      const q = new URLSearchParams();
      if (S.cid) q.set("cid", String(S.cid));
      if (draft) q.set("draft", draft.slice(0, 2000));
      const d = await api("/api/chat/context?" + q.toString());
      // 请求期间用户可能已清空输入或又改了草稿：丢弃过期结果，避免把上下文条按旧状态显示/隐藏。
      if (seq !== ctxSeq) return;
      if (!S.cid && !($("#messageInput")?.value || "").trim()) { meter.hidden = true; return; }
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
