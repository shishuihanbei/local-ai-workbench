/* 用户端 · 会话列表、新建 / 重命名 / 删除 | 原 app.js 第 1426–1645 行 */
"use strict";
  /* ------------------------------------------------------------------ 会话列表 */
  async function loadConversations(q = "") {
    try {
      const d = await api("/api/chat/conversations" + (q ? `?q=${encodeURIComponent(q)}` : ""));
      S.conversations = d.items || [];
      renderConversations();
    } catch (e) {
      if (!String(e.message).includes("登录")) toast(e.message);
    }
  }

  function convBucket(ts) {
    const now = new Date();
    const t = new Date(Number(ts || 0) * 1000);
    const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    const startOfYesterday = startOfToday - 86400000;
    const startOfWeek = startOfToday - ((now.getDay() + 6) % 7) * 86400000;
    const t0 = t.getTime();
    if (t0 >= startOfToday) return "今天";
    if (t0 >= startOfYesterday) return "昨天";
    if (t0 >= startOfWeek) return "本周";
    return "更早";
  }

  function convItemHtml(c) {
    const active = Number(c.id) === Number(S.cid);
    const pinned = Number(c.pinned);
    const picked = S.convPick.has(String(c.id));
    const manage = !!S.convManage;
    return `
      <div class="conv-item ${active ? "active" : ""} ${picked ? "picked" : ""}" data-cid="${c.id}" tabindex="0" role="button">
        ${manage ? `<input class="conv-check" type="checkbox" data-pickcid="${c.id}" ${picked ? "checked" : ""} aria-label="选择对话">` : `<svg class="conv-ico">${pinned ? '<use href="#i-pin"/>' : '<use href="#i-spark"/>'}</svg>`}
        <span class="conv-text"><b>${esc(c.title || "新对话")}</b><small>${relTime(c.updated_at)}</small></span>
        <span class="conv-tools">
          <button class="conv-act ${pinned ? "on" : ""}" data-pincid="${c.id}" data-pinned="${pinned ? 1 : 0}" title="${pinned ? "取消置顶" : "置顶"}"><svg><use href="#i-pin"/></svg></button>
          <button class="conv-act" data-rnamecid="${c.id}" title="重命名"><svg><use href="#i-edit"/></svg></button>
          <button class="conv-act danger" data-delcid="${c.id}" title="删除"><svg><use href="#i-trash"/></svg></button>
        </span>
      </div>`;
  }

  function renderConversations() {
    const box = $("#convList");
    const bulk = $("#convBulk");
    if (bulk) bulk.hidden = !S.convManage;
    const manageBtn = $("#convManageBtn");
    if (manageBtn) manageBtn.classList.toggle("on", !!S.convManage);
    if (!S.conversations.length) {
      box.innerHTML = `<div class="conv-empty">还没有对话。<br>点上方「对话」开始。</div>`;
      return;
    }
    const pinned = S.conversations.filter((c) => Number(c.pinned));
    const rest = S.conversations.filter((c) => !Number(c.pinned));
    const buckets = { "今天": [], "昨天": [], "本周": [], "更早": [] };
    rest.forEach((c) => buckets[convBucket(c.updated_at)].push(c));
    let html = "";
    if (pinned.length) {
      html += `<div class="conv-group">置顶</div>` + pinned.map(convItemHtml).join("");
    }
    for (const name of Object.keys(buckets)) {
      if (!buckets[name].length) continue;
      html += `<div class="conv-group">${name}</div>` + buckets[name].map(convItemHtml).join("");
    }
    box.innerHTML = html;
  }

  function toggleConvManage(on) {
    S.convManage = on === undefined ? !S.convManage : !!on;
    if (!S.convManage) S.convPick.clear();
    renderConversations();
  }

  function toggleConvPick(id) {
    const key = String(id);
    if (S.convPick.has(key)) S.convPick.delete(key);
    else S.convPick.add(key);
    renderConversations();
  }

  async function togglePin(id) {
    const conv = S.conversations.find((x) => Number(x.id) === Number(id));
    if (!conv) return;
    const next = !Number(conv.pinned);
    try {
      await api(`/api/chat/conversations/${id}`, { method: "PATCH", body: { pinned: next } });
      conv.pinned = next ? 1 : 0;
      S.conversations.sort((a, b) => (Number(b.pinned) - Number(a.pinned))
        || (Number(b.updated_at) - Number(a.updated_at)));
      renderConversations();
    } catch (e) { toast(e.message); }
  }

  async function deleteSelectedConversations() {
    const ids = [...S.convPick].map(Number).filter(Boolean);
    if (!ids.length) return toast("先勾选要删除的对话");
    try {
      const res = await ConfirmDanger.open({
        operation: "chat.conversations.batch_delete",
        target_id: ids.join(","),
        payload: { ids },
        toast: false,
      });
      if (!res.confirmed) return;
      const d = res.result || {};
      if (ids.includes(Number(S.cid))) newChat();
      S.convPick.clear();
      S.convManage = false;
      await loadConversations($("#convSearch").value.trim());
      toast(`已删除 ${d.deleted || ids.length} 个对话`);
    } catch (e) { toast(e.message); }
  }

  /* 会话内查找：在已经渲染的消息里按文本顺序循环定位 */
  function msgFindRows() {
    const q = ($("#msgFindInput")?.value || "").trim().toLowerCase();
    if (!q) return { rows: [], q: "" };
    const rows = $$("#messages .msg").filter((row) => (row.textContent || "").toLowerCase().includes(q));
    return { rows, q };
  }

  function msgFindStep(dir = 1) {
    const { rows, q } = msgFindRows();
    const counter = $("#msgFindCount");
    if (!q) { if (counter) counter.textContent = ""; return; }
    if (!rows.length) { if (counter) counter.textContent = "无结果"; return; }
    S.msgFindIdx = (S.msgFindIdx + dir + rows.length) % rows.length;
    const row = rows[S.msgFindIdx];
    $$("#messages .msg.find-hit").forEach((el) => el.classList.remove("find-hit"));
    row.classList.add("find-hit");
    row.scrollIntoView({ block: "center", behavior: "smooth" });
    if (counter) counter.textContent = `${S.msgFindIdx + 1} / ${rows.length}`;
  }

  function openMsgFind() {
    if (!S.cid) return toast("先在左侧打开一段对话");
    const bar = $("#msgFind");
    bar.hidden = false;
    S.msgFindIdx = -1;
    $("#msgFindInput").focus();
    $("#msgFindInput").select();
  }

  function closeMsgFind() {
    $("#msgFind").hidden = true;
    $$("#messages .msg.find-hit").forEach((el) => el.classList.remove("find-hit"));
    S.msgFindIdx = -1;
  }

  const CHAT_PATH_RE = /^\/chat\/(\d+)\/?$/;

  function chatIdFromUrl() {
    const m = location.pathname.match(CHAT_PATH_RE);
    return m ? Number(m[1]) : null;
  }

  function syncChatUrl(id, push = false) {
    const target = id ? `/chat/${Number(id)}` : "/";
    if (location.pathname === target) return;
    const state = { chatId: id ? Number(id) : null };
    if (push) history.pushState(state, "", target);
    else history.replaceState(state, "", target);
  }

  function newChat(syncUrl = true) {
    if (S.stream && S.abort) S.abort.abort();
    saveComposerDraft();
    clearKbMentions();
    closeComposerPop();
    S.cid = null;
    S.messages = [];
    S.lastUserMessage = "";
    S.lastSkill = null;
    S.convSystemPrompt = "";
    S.openedConversation++;
    clearPendingAttachments();
    setSkill(null);
    $("#messages").innerHTML = "";
    $("#welcome").hidden = false;
    $("#currentTitle").textContent = "新对话";
    $("#currentMeta").textContent = "开始一段新的对话";
    $("#convSearch").value = "";
    renderConversations();
    if (S.prefs) $("#setSystemPrompt").value = S.prefs.systemPrompt || "";
    $("#sysPromptScope").textContent = "（用于新对话）";
    restoreComposerDraft();
    autoResizeInput();
    if (syncUrl) syncChatUrl(null);
    renderShareButton();
    if ($("#msgFindBtn")) $("#msgFindBtn").hidden = true;
    if ($("#clearMessagesBtn")) $("#clearMessagesBtn").hidden = true;
    closeMsgFind();
    updateContextBar();
    if (window.innerWidth <= 900) closeSidebar();
    setTimeout(() => $("#messageInput").focus(), 80);
  }

  async function openConversation(id, syncUrl = true) {
    if (!id) return;
    if (S.stream && S.abort) S.abort.abort();
    saveComposerDraft();
    clearKbMentions();
    closeComposerPop();
    S.openedConversation++;
    const seq = S.openedConversation;
    $("#messageInput").value = "";
    autoResizeInput();
    if (S.lastRequest && Number(S.lastRequest.conversationId || 0) !== Number(id)) {
      S.lastRequest = null;
    }
    S.cid = Number(id);
    if (syncUrl) syncChatUrl(S.cid, true);
    S.lastUserMessage = "";
    S.lastSkill = null;
    S.convSystemPrompt = "";
    clearPendingAttachments();
    setSkill(null);
    renderConversations();
    $("#welcome").hidden = true;
    if ($("#clearMessagesBtn")) $("#clearMessagesBtn").hidden = true;
    $("#messages").innerHTML = `<div class="empty-line">加载对话中…</div>`;
    try {
      const d = await api(`/api/chat/conversations/${id}/messages`);
      if (seq !== S.openedConversation) return;
      S.messages = d.items || [];
      S.convSystemPrompt = (d.conversation && d.conversation.system_prompt) || "";
      if (d.conversation && d.conversation.agent_id) {
        S.agentId = Number(d.conversation.agent_id) || null;
        renderAgentPicker();
      }
      $("#currentTitle").textContent = (d.conversation && d.conversation.title) || "对话";
      $("#currentMeta").textContent = `${S.messages.length} 条消息 · ${relTime(d.conversation && d.conversation.updated_at)}`;
      $("#messages").innerHTML = "";
      for (const m of S.messages) {
        if (m.role === "user") {
          const meta = typeof m.meta === "object" ? (m.meta || {}) : {};
          S.lastUserMessage = m.content || "";
          S.lastSkill = meta.skill && meta.skill.name ? meta.skill : null;
          S.lastWeb = !!meta.web;
          addUserMessage(m.content || "", false, Object.assign({}, meta, { message_id: m.id }));
        } else if (m.role === "assistant") {
          const meta = typeof m.meta === "object" ? (m.meta || {}) : {};
          addAssistantMessage({
            content: m.content || "",
            reasoning: m.reasoning || "",
            model: meta.model || "",
            agent: meta.agent || null,
            kb: meta.kb || [],
            web: meta.web || null,
            agent_trace: Array.isArray(meta.agent_trace) ? meta.agent_trace : [],
            tool_images: Array.isArray(meta.tool_images) ? meta.tool_images : [],
            tool_media: Array.isArray(meta.tool_media) ? meta.tool_media : [],
            files: meta.files || [],
            model_switch: meta.model_switch || null,
            auto: meta.auto || null,
            feedback: meta.feedback || null,
            messageId: m.id,
            ttft_ms: meta.ttft_ms || 0,
            total_ms: meta.total_ms || 0,
            tokens_in: meta.tokens_in || 0,
            tokens_out: meta.tokens_out || 0,
            tool_rounds: meta.tool_rounds || 0,
            tokens: m.tokens || 0,
            status: meta.status || (meta.stopped ? "stopped" : "done"),
            error_code: meta.error_code || "",
            truncated: !!meta.truncated || String(meta.finish_reason || "") === "length",
            finish_reason: meta.finish_reason || "",
            actions: true,
          });
        }
      }
      const last = S.messages[S.messages.length - 1];
      if (last && last.role === "user") S.lastUserMessage = last.content || "";
      if (S.prefs) {
        $("#setSystemPrompt").value = S.convSystemPrompt;
        $("#sysPromptScope").textContent = "（当前对话）";
      }
      scrollBottom(true);
      renderShareButton();
      if ($("#msgFindBtn")) $("#msgFindBtn").hidden = false;
      if ($("#clearMessagesBtn")) $("#clearMessagesBtn").hidden = false;
      restoreComposerDraft();
      updateContextBar();
      if (window.innerWidth <= 900) closeSidebar();
    } catch (e) {
      if (seq !== S.openedConversation) return;
      $("#messages").innerHTML = `<div class="empty-line">${esc(e.message)}</div>`;
    }
  }

  async function renameConversation(id) {
    const conv = S.conversations.find((x) => Number(x.id) === Number(id));
    if (!conv) return toast("没有找到这段对话");
    const row = $(`#convList .conv-item[data-cid="${id}"]`);
    const titleEl = row && $(".conv-text b", row);
    if (!titleEl) return;
    const current = conv.title || "新对话";
    const input = document.createElement("input");
    input.className = "conv-rename";
    input.value = current;
    input.maxLength = 60;
    titleEl.replaceWith(input);
    input.focus();
    input.select();
    let settled = false;
    const finish = async (save) => {
      if (settled) return;
      settled = true;
      const name = input.value.trim();
      if (!save || !name || name === current) {
        await loadConversations($("#convSearch").value.trim());
        return;
      }
      try {
        await api(`/api/chat/conversations/${id}`, { method: "PATCH", body: { title: name } });
        if (Number(id) === Number(S.cid)) $("#currentTitle").textContent = name;
        await loadConversations($("#convSearch").value.trim());
        toast("已重命名");
      } catch (e) {
        toast(e.message);
        await loadConversations($("#convSearch").value.trim());
      }
    };
    input.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") { ev.preventDefault(); ev.stopPropagation(); finish(true); }
      if (ev.key === "Escape") { ev.preventDefault(); ev.stopPropagation(); finish(false); }
    });
    input.addEventListener("blur", () => finish(true));
    input.addEventListener("click", (ev) => ev.stopPropagation());
  }

  async function renameCurrent() {
    if (!S.cid) return toast("当前还没有对话，发消息后自动创建");
    return renameConversation(S.cid);
  }

  async function deleteConversation(id) {
    if (!id) return;
    try {
      const res = await ConfirmDanger.open({
        operation: "chat.conversation.delete",
        target_id: String(id),
        toast: false,
      });
      if (!res.confirmed) return;
      if (Number(id) === Number(S.cid)) newChat();
      await loadConversations($("#convSearch").value.trim());
      toast("对话已删除");
    } catch (e) { toast(e.message); }
  }

  async function clearConversationMessages(id) {
    if (!id || clearConversationMessages._busy) return;
    clearConversationMessages._busy = true;
    try {
      const res = await ConfirmDanger.open({
        operation: "chat.messages.clear",
        target_id: String(id),
        toast: false,
      });
      if (!res.confirmed) return;
      const deleted = Number((res.result || {}).deleted_count || 0);
      if (Number(id) === Number(S.cid)) {
        S.messages = [];
        S.lastUserMessage = "";
        S.lastSkill = null;
        closeMsgFind();
        $("#messages").innerHTML = "";
        $("#currentMeta").textContent = "0 条消息";
        await openConversation(id, false);
      }
      await loadConversations($("#convSearch").value.trim());
      toast(deleted ? `已清空 ${deleted} 条消息` : "会话消息已清空");
    } catch (e) {
      toast(e.message);
    } finally {
      clearConversationMessages._busy = false;
    }
  }

  function armDeleteButton(btn) {
    if (!btn) return false;
    if (btn.dataset.armed === "1") return true;
    $$("#convList .conv-act.armed").forEach((old) => {
      old.classList.remove("armed");
      old.dataset.armed = "";
      old.title = "删除";
      const oldRow = old.closest(".conv-item");
      if (oldRow && oldRow.dataset.wasText) {
        const small = $(".conv-text small", oldRow);
        if (small) small.textContent = oldRow.dataset.wasText;
      }
    });
    const row = btn.closest(".conv-item");
    const small = row && $(".conv-text small", row);
    if (small) {
      row.dataset.wasText = small.textContent;
      small.textContent = "再点一次删除";
    }
    btn.classList.add("armed");
    btn.dataset.armed = "1";
    btn.title = "再点一次删除";
    clearTimeout(armDeleteButton._t);
    armDeleteButton._t = setTimeout(() => {
      btn.classList.remove("armed");
      btn.dataset.armed = "";
      btn.title = "删除";
      if (row && row.dataset.wasText && small) small.textContent = row.dataset.wasText;
    }, 3200);
    return false;
  }

