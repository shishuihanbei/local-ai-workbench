/* 用户端 · 全局事件分发 bindEvents | 原 app.js 第 3262–3645 行 */
"use strict";
  function setCapMenu(open, returnFocus = false) {
    const menu = $("#capMenu");
    const btn = $("#capBtn");
    if (!menu) return;
    menu.hidden = !open;
    btn?.setAttribute("aria-expanded", String(!!open));
    btn?.classList.toggle("active", !!open);
    if (!open) {
      setSkillMenu(false);
      setLibMenu(false);
      if (returnFocus) btn?.focus();
    }
  }

  function clearCapability(kind) {
    if (kind === "skill" && typeof setSkill === "function") setSkill("none");
    if (kind === "lib" && typeof clearLibSelection === "function") clearLibSelection();
    if (kind === "agent" && typeof setAgentMode === "function") setAgentMode(false);
    if (kind === "agent_sel") {
      const sel = $("#agentSelect");
      if (sel) sel.value = "";
      S.agentId = null;
      if (typeof syncComposerCap === "function") syncComposerCap();
    }
    if (kind === "deep" && typeof setDeep === "function") setDeep(false);
    if (kind === "web" && typeof setWeb === "function") setWeb(false);
    if (kind === "format" && typeof setOutputFormat === "function") setOutputFormat("");
  }

  /* ------------------------------------------------------------------ 事件 */
  function bindEvents() {
    document.addEventListener("click", (ev) => {
      const img = ev.target.closest("[data-img-preview]");
      if (img) openImagePreview(img.dataset.imgPreview, img.dataset.imgName);
      const cite = ev.target.closest("[data-kb-cite]");
      if (cite) {
        let terms = [];
        try { terms = JSON.parse(cite.dataset.terms || "[]"); } catch { terms = []; }
        openKbCitation(cite.dataset.kbCite, cite.dataset.kbTitle, terms);
      }
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        closeImagePreview();
        closeKbCitation();
        if ($("#capMenu") && !$("#capMenu").hidden) {
          ev.preventDefault();
          setCapMenu(false, true);
        }
      }
    });
    document.addEventListener("keydown", (ev) => {
      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "f" && S.cid && S.user) {
        ev.preventDefault();
        openMsgFind();
      }
    });
    $("#authForm").addEventListener("submit", submitAuth);
    $("#otpForm").addEventListener("submit", submitOtp);
    $("#otpSend").addEventListener("click", sendOtp);
    $$("[data-authmode]").forEach((b) => b.addEventListener("click", () => setAuthMode(b.dataset.authmode)));
    $$("[data-authmethod]").forEach((b) => b.addEventListener("click", () => setAuthMethod(b.dataset.authmethod)));
    $("#toConsole").addEventListener("click", () => { window.location.href = "/console/"; });
    document.querySelector("#consoleEntry")?.addEventListener("click", () => { window.location.href = "/console/"; });

    $("#newChatBtn").addEventListener("click", newChat);
    $("#newTaskBtn")?.addEventListener("click", () => {
      openWorkbench("tasks");
      setTimeout(() => $("#wbNewTask")?.click(), 0);
    });
    $("#sideSearchBtn")?.addEventListener("click", () => {
      const wrap = $("#sideSearchWrap");
      const open = wrap.hidden;
      wrap.hidden = !open;
      $("#sideSearchBtn").setAttribute("aria-expanded", String(open));
      if (open) $("#convSearch").focus();
    });
    $("#allFeaturesBtn")?.addEventListener("click", openFeatureCenter);
    $("#featureCenter")?.addEventListener("click", (ev) => {
      if (ev.target.closest("[data-close-feature-center]")) {
        closeFeatureCenter();
        return;
      }
      if (ev.target.closest("[data-console-link]")) {
        window.location.href = "/console/";
        return;
      }
      const item = ev.target.closest("[data-feature-run]");
      if (!item) return;
      const meta = FEATURE_CENTER_META[item.dataset.featureRun];
      closeFeatureCenter();
      if (!meta) return;
      try { meta.run(); } catch (e) { toast(e.message || "打开失败"); }
    });
    $("#welcomeAllWorkbench")?.addEventListener("click", () => openWorkbench("overview"));
    $("#welcomeContinue")?.addEventListener("click", (ev) => {
      const card = ev.target.closest("[data-wb-home]");
      if (!card) return;
      openWbHome(card.dataset.wbHome);
    });
    $("#sideLibraryBtn")?.addEventListener("click", () => openSettings("library"));
    $("#sideScheduleBtn")?.addEventListener("click", () => openWorkbench("tasks"));
    $("#sideFilesBtn")?.addEventListener("click", () => openWorkbench("files"));
    $("#attachBtn").addEventListener("click", () => $("#fileInput").click());
    $("#fileInput").addEventListener("change", (ev) => uploadFiles(ev.target.files));
    $("#composer").addEventListener("paste", (ev) => {
      const files = [...(ev.clipboardData?.items || [])]
        .filter((x) => x.kind === "file" && x.type.startsWith("image/"))
        .map((x) => x.getAsFile())
        .filter(Boolean);
      if (!files.length) return;
      ev.preventDefault();
      uploadFiles(files);
    });
    $("#composer").addEventListener("dragover", (ev) => {
      if (!ev.dataTransfer || ![...ev.dataTransfer.types].includes("Files")) return;
      ev.preventDefault();
      $("#composer").classList.add("dragover");
    });
    $("#composer").addEventListener("dragleave", (ev) => {
      if (!ev.relatedTarget || !$("#composer").contains(ev.relatedTarget)) $("#composer").classList.remove("dragover");
    });
    $("#composer").addEventListener("drop", (ev) => {
      if (!ev.dataTransfer || !ev.dataTransfer.files.length) return;
      ev.preventDefault();
      $("#composer").classList.remove("dragover");
      uploadFiles(ev.dataTransfer.files);
    });
    $("#messageInput").addEventListener("paste", (ev) => {
      const files = [...((ev.clipboardData && ev.clipboardData.files) || [])];
      if (!files.length) return;
      ev.preventDefault();
      uploadFiles(files);
    });
    $("#attachList").addEventListener("click", (ev) => {
      const rm = ev.target.closest("[data-att-remove]");
      if (rm) {
        removeAttachment(rm.dataset.attRemove);
        return;
      }
      const retry = ev.target.closest("[data-att-retry]");
      if (retry) retryAttachment(retry.dataset.attRetry);
    });
    $("#skillBtn").addEventListener("click", (ev) => {
      ev.stopPropagation();
      setSkillMenu($("#skillMenu").hidden);
      if (!$("#skillMenu").hidden) setLibMenu(false);
    });
    $("#libBtn").addEventListener("click", (ev) => {
      ev.stopPropagation();
      if ($("#libMenu").hidden) setSkillMenu(false);
      openLibMenu();
    });
    $("#libPickerSearch").addEventListener("input", () => {
      S.libraryQuery = $("#libPickerSearch").value;
      renderLibPicker();
    });
    $("#libPickerFolder").addEventListener("change", renderLibPicker);
    $("#libPickerTag").addEventListener("change", renderLibPicker);
    $("#libPickerList").addEventListener("change", (ev) => {
      const box = ev.target.closest("[data-lib-pick]");
      if (box) toggleLibDoc(box.dataset.libPick, box.checked);
    });
    $("#libClear").addEventListener("click", (ev) => {
      ev.stopPropagation();
      clearLibSelection();
    });
    $("#capBtn")?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      const opening = $("#capMenu").hidden;
      setCapMenu(opening);
      if (opening) {
        const first = [...$("#capMenu").querySelectorAll(".cap-row")]
          .find((el) => !el.hasAttribute("data-front-off") && !el.hidden && !el.disabled);
        first?.focus({ preventScroll: true });
      }
    });
    $("#capClose")?.addEventListener("click", () => setCapMenu(false, true));
    $("#capMoreBtn")?.addEventListener("click", () => {
      setCapMenu(false);
      openFeatureCenter();
    });
    $("#capMenu")?.addEventListener("click", (ev) => {
      const clear = ev.target.closest("[data-cap-clear]");
      if (!clear) return;
      ev.stopPropagation();
      clearCapability(clear.dataset.capClear);
    });
    $("#capChips")?.addEventListener("click", (ev) => {
      const clear = ev.target.closest("[data-cap-clear]");
      if (!clear) return;
      ev.stopPropagation();
      clearCapability(clear.dataset.capClear);
    });
    $("#webBtn").addEventListener("click", (ev) => {
      ev.stopPropagation();
      setWeb(!S.web);
      toast(S.web ? "强制联网已开启：本条先搜索网页" : "强制联网已关闭");
    });
    $("#agentBtn").addEventListener("click", () => {
      setAgentMode(!S.agentMode);
      toast(S.agentMode ? "通用助手已开启：自动检索资料后再回答" : "通用助手已关闭：本轮按普通对话生成");
    });
    $("#deepBtn").addEventListener("click", () => {
      setDeep(!S.deep);
      toast(S.deep ? "深度增强已开启：复杂任务优先云端补强，不是自主思考" : "深度增强已关闭：恢复本地优先");
    });
    $("#formatSelect").addEventListener("change", (ev) => {
      setOutputFormat(ev.target.value);
      ev.target.blur();
    });
    $("#skillList").addEventListener("click", (ev) => {
      const item = ev.target.closest("[data-skill-id]");
      if (item) setSkill(item.dataset.skillId);
    });
    document.addEventListener("click", (ev) => {
      const preview = ev.target.closest("[data-preview-file]");
      if (preview) {
        openFilePreview(preview.dataset.previewFile, preview.dataset.fileName || "");
        return;
      }
      if (ev.target.closest("[data-close-preview]")) {
        closeFilePreview();
        return;
      }
      if (!ev.target.closest("#skillBtn") && !ev.target.closest("#skillMenu")) setSkillMenu(false);
      if (!ev.target.closest("#libBtn") && !ev.target.closest("#libMenu")) setLibMenu(false);
      if (!ev.target.closest("#capMenu") && !ev.target.closest("#capBtn")) setCapMenu(false);
    });
    $("#refreshConv").addEventListener("click", () => loadConversations($("#convSearch").value.trim()));
    $("#convManageBtn")?.addEventListener("click", () => toggleConvManage());
    $("#convManageExit")?.addEventListener("click", () => toggleConvManage(false));
    $("#convDelSel")?.addEventListener("click", () => deleteSelectedConversations());
    $("#convSelAll")?.addEventListener("click", () => {
      const all = S.conversations.map((c) => String(c.id));
      const full = all.length && all.every((id) => S.convPick.has(id));
      S.convPick.clear();
      if (!full) all.forEach((id) => S.convPick.add(id));
      renderConversations();
    });
    $("#msgFindBtn")?.addEventListener("click", () => openMsgFind());
    $("#msgFindClose")?.addEventListener("click", () => closeMsgFind());
    $("#msgFindPrev")?.addEventListener("click", () => msgFindStep(-1));
    $("#msgFindNext")?.addEventListener("click", () => msgFindStep(1));
    $("#msgFindInput")?.addEventListener("input", () => { S.msgFindIdx = -1; msgFindStep(1); });
    $("#msgFindInput")?.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") { ev.preventDefault(); msgFindStep(ev.shiftKey ? -1 : 1); }
      if (ev.key === "Escape") { ev.preventDefault(); closeMsgFind(); }
    });
    $("#convSearch").addEventListener("input", () => {
      clearTimeout(S.searchTimer);
      S.searchTimer = setTimeout(() => loadConversations($("#convSearch").value.trim()), 260);
    });
    $("#convList").addEventListener("click", (ev) => {
      if (ev.target.closest(".conv-rename")) return;
      const pick = ev.target.closest("[data-pickcid]");
      if (pick) {
        ev.stopPropagation();
        toggleConvPick(pick.dataset.pickcid);
        return;
      }
      const pin = ev.target.closest("[data-pincid]");
      if (pin) { ev.stopPropagation(); togglePin(pin.dataset.pincid); return; }
      const rename = ev.target.closest("[data-rnamecid]");
      if (rename) { ev.stopPropagation(); renameConversation(rename.dataset.rnamecid); return; }
      const del = ev.target.closest("[data-delcid]");
      if (del) {
        ev.stopPropagation();
        if (armDeleteButton(del)) deleteConversation(del.dataset.delcid);
        return;
      }
      const item = ev.target.closest("[data-cid]");
      if (item) openConversation(item.dataset.cid);
    });
    $("#convList").addEventListener("keydown", (ev) => {
      if (ev.key !== "Enter" || ev.target.closest(".conv-rename")) return;
      const item = ev.target.closest("[data-cid]");
      if (item) openConversation(item.dataset.cid);
    });

    $("#userChip").addEventListener("click", () => openSettings("account"));
    $("#closeSidebar").addEventListener("click", closeSidebar);
    $("#openSidebar").addEventListener("click", openSidebar);
    $("#scrim").addEventListener("click", closeSidebar);
    $$("[data-close-settings]").forEach((el) => el.addEventListener("click", closeSettings));

    $("#messageInput").addEventListener("input", autoResizeInput);
    $("#messageInput").addEventListener("input", () => scheduleContextBar());
    $("#messageInput").addEventListener("input", () => syncSendState());
    $("#paramChips")?.addEventListener("click", (ev) => {
      const chip = ev.target.closest("[data-temp-preset]");
      if (chip) applyTempPreset(chip.dataset.tempPreset);
    });
    $("#messageInput").addEventListener("keydown", (ev) => {
      if (composerPopKeydown(ev)) return;
      if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) {
        ev.preventDefault();
        /* 生成中普通回车仍只提示；Ctrl/Cmd+Enter 是明确的中断并发送入口。 */
        if (S.stream && (ev.ctrlKey || ev.metaKey)) {
          interruptAndSend($("#messageInput").value);
          return;
        }
        sendMessage($("#messageInput").value);
      }
    });
    $("#sendBtn").addEventListener("click", () => sendMessage($("#messageInput").value));
    $("#stopBtn").addEventListener("click", stopStream);
    $("#suggestions").addEventListener("click", (ev) => {
      const b = ev.target.closest("[data-suggest]");
      if (!b) return;
      $("#messageInput").value = b.dataset.suggest;
      if (b.hasAttribute("data-suggest-format")) setOutputFormat(b.dataset.suggestFormat || "", true);
      autoResizeInput();
      $("#messageInput").focus();
    });

    $("#messages").addEventListener("click", (ev) => {
      const codeCopy = ev.target.closest("[data-copy-code]");
      if (codeCopy) {
        const card = codeCopy.closest(".md-code");
        const code = card ? $("code", card)?.textContent || "" : "";
        copyText(code, codeCopy);
        return;
      }
      const codeWrap = ev.target.closest("[data-wrap-code]");
      if (codeWrap) {
        const card = codeWrap.closest(".md-code");
        if (card) {
          const on = card.classList.toggle("wrap");
          codeWrap.classList.toggle("on", on);
        }
        return;
      }
      const codeDl = ev.target.closest("[data-dl-code]");
      if (codeDl) {
        const card = codeDl.closest(".md-code");
        const code = card ? $("code", card)?.textContent || "" : "";
        const langEl = card ? $(".md-code-lang", card) : null;
        const rawLang = (langEl ? langEl.textContent : "txt").trim().toLowerCase();
        const EXT = { python: "py", py: "py", javascript: "js", js: "js", typescript: "ts",
          ts: "ts", shell: "sh", bash: "sh", sh: "sh", powershell: "ps1", json: "json",
          sql: "sql", html: "html", css: "css", go: "go", java: "java", c: "c", cpp: "cpp",
          rust: "rs", yaml: "yml", yml: "yml", text: "txt", txt: "txt", markdown: "md" };
        const ext = EXT[rawLang] || "txt";
        try {
          const blob = new Blob([code], { type: "text/plain;charset=utf-8" });
          const a = document.createElement("a");
          a.href = URL.createObjectURL(blob);
          a.download = `code-${Date.now()}.${ext}`;
          a.click();
          setTimeout(() => URL.revokeObjectURL(a.href), 2000);
          toast("代码已下载");
        } catch (e) {
          toast("下载失败：" + e.message);
        }
        return;
      }
      const copy = ev.target.closest("[data-copy-text]");
      if (copy) {
        const actions = copy.closest(".msg-actions");
        const text = actions ? actions.dataset.content : "";
        copyText(text, copy);
        return;
      }
      const copyUser = ev.target.closest("[data-copy-user]");
      if (copyUser) {
        const row = copyUser.closest(".msg");
        const textEl = row ? $(".msg-text", row) : null;
        copyText(textEl ? textEl.textContent : "", copyUser);
        return;
      }
      const edit = ev.target.closest("[data-edit-msg]");
      if (edit) {
        startEditUserMessage(edit.closest(".msg"));
        return;
      }
      const ttsBtn = ev.target.closest("[data-tts]");
      if (ttsBtn) {
        playAssistantSpeech(ttsBtn.closest(".msg"), ttsBtn);
        return;
      }
      const likeBtn = ev.target.closest("[data-like]");
      if (likeBtn) { submitFeedback(likeBtn, 1); return; }
      const dislikeBtn = ev.target.closest("[data-dislike]");
      if (dislikeBtn) { submitFeedback(dislikeBtn, -1); return; }
      const mdBtn = ev.target.closest("[data-md-export]");
      if (mdBtn) { exportMessageMd(mdBtn); return; }
      if (ev.target.closest("[data-web-retry]")) {
        setWeb(true);
        S.lastWeb = true;
        regenerate();
        return;
      }
      if (ev.target.closest("[data-continue]")) {
        if (!S.cid) return toast("续写需要先有一个正在进行的对话");
        sendMessage("继续", { continue: true });
        return;
      }
      if (ev.target.closest("[data-regen]")) regenerate();
    });

    /* 自动滚动：滚轮/拖动时更新跟随状态，右下角按钮可一键回到底部 */
    $("#chatScroll")?.addEventListener("scroll", () => syncScrollFollow(), { passive: true });
    $("#jumpLatest")?.addEventListener("click", () => {
      S.scrollFollow = true;
      scrollBottom(true);
      showJumpLatest(false);
    });
    $("#followBtn")?.addEventListener("click", () => {
      S.scrollFollow = !S.scrollFollow;
      $("#followBtn").classList.toggle("on", S.scrollFollow);
      if (S.scrollFollow) { scrollBottom(true); showJumpLatest(false); }
      else showJumpLatest(true);
      toast(S.scrollFollow ? "已开启自动跟随最新" : "已关闭自动跟随，可自由上滑看历史");
    });

    const presetSelect = $("#presetSelect");
    if (presetSelect) {
      presetSelect.addEventListener("change", () => {
        setPreset(presetSelect.value || "");
      });
    }
    $("#modelSelect").addEventListener("change", () => {
      const key = $("#modelSelect").value || "";
      if (!key) return;
      setModel(key);
      if (key === AUTO_MODEL) return;   /* 自动不是具体模型，不用预加载 */
      ensureModelLoaded(key).catch((e) => toast(e.message || "模型加载失败"));
    });

    $$("#drawerTabs button").forEach((b) => b.addEventListener("click", () => selectDrawerTab(b.dataset.dtab)));
    $("#myKbAdd").addEventListener("click", addMyKbText);
    $("#myKbUrlAdd").addEventListener("click", importMyKbUrl);
    $("#myKbFile").addEventListener("change", () => uploadMyKb($("#myKbFile").files));
    $("#myKbSearchBtn").addEventListener("click", searchMyKb);
    $("#myKbSearch").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") { ev.preventDefault(); searchMyKb(); }
    });
    $("#myKbList").addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-kb-del]");
      if (btn) deleteMyKb(btn.dataset.kbDel, btn);
    });
    $("#myKbToggle").addEventListener("change", async () => {
      const on = $("#myKbToggle").checked;
      await saveMyKbSettings({ personal_enabled: on }).catch(() => {});
    });
    $("#myKbUsePublic").addEventListener("change", async () => {
      await saveMyKbSettings({ use_public: $("#myKbUsePublic").checked }).catch(() => {});
    });
    $("#myKbUsePersonal").addEventListener("change", async () => {
      await saveMyKbSettings({ use_personal: $("#myKbUsePersonal").checked }).catch(() => {});
    });
    $("#myLibAdd").addEventListener("click", addMyLibText);
    $("#myLibFile").addEventListener("change", () => uploadMyLib($("#myLibFile").files));
    $("#myLibFolderFilter").addEventListener("change", renderMyLibDocs);
    $("#myLibTagFilter").addEventListener("change", renderMyLibDocs);
    $("#myLibSearchBtn").addEventListener("click", searchMyLib);
    $("#myLibSearch").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") { ev.preventDefault(); searchMyLib(); }
    });
    $("#myLibResults").addEventListener("click", (ev) => {
      const hit = ev.target.closest("[data-lib-hit]");
      if (hit) openMyLibDoc(hit.dataset.libHit).catch((e) => toast(e.message));
    });
    $("#myLibList").addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-lib-del]");
      if (btn) { deleteMyLib(btn.dataset.libDel, btn); return; }
      const org = ev.target.closest("[data-lib-org]");
      if (org) { openMyLibOrg(org.dataset.libOrg); return; }
      const open = ev.target.closest("[data-lib-open]");
      if (open) openMyLibDoc(open.dataset.libOpen).catch((e) => toast(e.message));
    });
    $("#myLibOrgSave").addEventListener("click", saveMyLibOrg);
    $("#myLibOrgCancel").addEventListener("click", closeMyLibOrg);
    $("#myLibOrgClose").addEventListener("click", closeMyLibOrg);
    $("#myLibViewClose").addEventListener("click", () => { $("#myLibView").hidden = true; });
    $("#myLibToggle").addEventListener("change", async () => {
      await saveMyLibSettings({ personal_enabled: $("#myLibToggle").checked }).catch(() => {});
    });
    $("#myLibUseGlobal").addEventListener("change", async () => {
      await saveMyLibSettings({ use_global: $("#myLibUseGlobal").checked }).catch(() => {});
    });
    $("#myLibUsePersonal").addEventListener("change", async () => {
      await saveMyLibSettings({ use_personal: $("#myLibUsePersonal").checked }).catch(() => {});
    });
    $("#myMemToggle").addEventListener("change", () => toggleMyMemory($("#myMemToggle").checked));
    $("#myMemAdd").addEventListener("click", addMyMemory);
    $("#myMemClear").addEventListener("click", () => clearMyMemory($("#myMemClear")));
    $("#myMemList").addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-mem-del]");
      if (btn) deleteMyMemory(btn.dataset.memDel, btn);
    });
    $("#pwForm").addEventListener("submit", changePassword);
    $("#identityList").addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-bind]");
      if (btn) openBind(btn.dataset.bind);
    });
    $("#bindForm").addEventListener("submit", submitBind);
    $("#bindSend").addEventListener("click", sendBindCode);
    $("#bindCancel").addEventListener("click", closeBind);
    $("#revokeOthers").addEventListener("click", revokeOthers);
    $("#logoutBtn").addEventListener("click", logout);

    $("#keyName").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") { ev.preventDefault(); createApiKey(); }
    });
    $("#createKeyBtn").addEventListener("click", createApiKey);
    $("#hideSecret").addEventListener("click", () => {
      $("#secretBox").hidden = true;
      $("#secretValue").value = "";
    });
    $("#copySecret").addEventListener("click", () => {
      copyText($("#secretValue").dataset.copy || $("#secretValue").value, $("#copySecret"));
    });
    $("#dpanel-api").addEventListener("click", (ev) => {
      const copy = ev.target.closest("[data-copy-value]");
      if (copy) { copyText(copy.dataset.copyValue, copy); return; }
      if (ev.target.closest("#copyBase")) {
        const base = S.apiCtx && S.apiCtx.api ? S.apiCtx.api.recommended_base : "";
        copyText(base, ev.target.closest("button"));
        return;
      }
      const rev = ev.target.closest("[data-revoke-key]");
      if (rev) revokeKey(rev.dataset.revokeKey, rev);
      const cp = ev.target.closest("[data-copy-target]");
      if (cp) copyText(S.apiDocs[cp.dataset.copyTarget] || "", cp);
    });

    $("#setTemp").addEventListener("input", () => { $("#tempValue").textContent = Number($("#setTemp").value).toFixed(1); markChatPrefsDirty(); });
    $("#setMaxTokens").addEventListener("input", markChatPrefsDirty);
    $("#setSystemPrompt").addEventListener("input", markChatPrefsDirty);
    $("#setKb").addEventListener("change", markChatPrefsDirty);
    $("#saveChatPrefs").addEventListener("click", saveChatPrefs);
    $("#resetChatPrefs").addEventListener("click", resetChatPrefs);

    $$("#themeGrid button").forEach((b) => b.addEventListener("click", () => {
      const mode = b.dataset.themeChoice;
      saveAppearance({ theme: mode });
      applyTheme(mode);
      $$("#themeGrid button").forEach((x) => x.classList.toggle("active", x === b));
    }));
    $("#fontScale").addEventListener("input", () => {
      const n = Number($("#fontScale").value);
      applyFontScale(n);
      $("#fontScaleValue").textContent = `${n}%`;
      saveAppearance({ fontScale: n });
    });

    $("#exportData").addEventListener("click", exportData);
    $("#clearAllData").addEventListener("click", (ev) => {
      const btn = ev.currentTarget;
      if (btn.dataset.armed === "1") {
        btn.dataset.armed = "";
        btn.classList.remove("armed");
        btn.innerHTML = `<svg><use href="#i-trash"/></svg>清空`;
        clearAllConversations();
        return;
      }
      btn.dataset.armed = "1";
      btn.classList.add("armed");
      btn.textContent = "再点一次清空全部";
      clearTimeout(clearAllConversations._t);
      clearAllConversations._t = setTimeout(() => {
        btn.dataset.armed = "";
        btn.classList.remove("armed");
        btn.innerHTML = `<svg><use href="#i-trash"/></svg>清空`;
      }, 3200);
    });

    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        if (!$("#featureCenter")?.hidden) closeFeatureCenter();
        else if (!$("#skillMenu").hidden) setSkillMenu(false);
        else if ($("#sideSearchWrap") && !$("#sideSearchWrap").hidden) {
          $("#sideSearchWrap").hidden = true;
          $("#sideSearchBtn")?.setAttribute("aria-expanded", "false");
        }
        else if (!$("#settingsDrawer").hidden) closeSettings();
        else if (window.innerWidth <= 900 && $("#appView").classList.contains("side-open")) closeSidebar();
      }
    });

    window.addEventListener("resize", () => {
      if (window.innerWidth > 900) closeSidebar();
    });
    bindViewportInset();
    initComposerTools();
  }

  function bindViewportInset() {
    const apply = () => {
      const vv = window.visualViewport;
      const kb = vv ? Math.max(0, window.innerHeight - vv.height - vv.offsetTop) : 0;
      document.documentElement.style.setProperty("--kb-inset", `${Math.round(kb)}px`);
      document.documentElement.classList.toggle("is-keyboard", kb > 80);
    };
    apply();
    if (window.visualViewport) {
      window.visualViewport.addEventListener("resize", apply);
      window.visualViewport.addEventListener("scroll", apply);
    }
    window.addEventListener("orientationchange", () => setTimeout(apply, 120));
  }

  async function copyText(text, btn) {
    if (!text) return toast("没有可复制的内容");
    const done = () => {
      toast("已复制");
      if (btn) {
        const old = btn.dataset.label || btn.innerHTML;
        btn.dataset.label = old;
        btn.innerHTML = `<span class="toast-mini">已复制</span>`;
        setTimeout(() => { btn.innerHTML = old; }, 1100);
      }
    };
    const legacy = () => {
      const area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.cssText = "position:fixed;left:-9999px;top:0;opacity:0";
      document.body.appendChild(area);
      area.select();
      let ok = false;
      try { ok = document.execCommand("copy"); } catch {}
      area.remove();
      if (ok) done();
      else toast("复制失败，请手动选择文本");
      return ok;
    };
    try {
      if (!navigator.clipboard) throw new Error("clipboard unavailable");
      await Promise.race([
        navigator.clipboard.writeText(text),
        new Promise((_, reject) => setTimeout(() => reject(new Error("clipboard timeout")), 1200)),
      ]);
      done();
    } catch {
      legacy();
    }
  }

  // 监听系统主题变化，只在“跟随系统”时即时生效
  if (window.matchMedia) {
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const handler = () => {
      let a = {};
      try { a = JSON.parse(localStorage.getItem("wb.appearance") || "{}"); } catch {}
      if ((a.theme || "light") === "system") applyTheme("system");
    };
    if (mq.addEventListener) mq.addEventListener("change", handler);
    else if (mq.addListener) mq.addListener(handler);
  }

  window.addEventListener("popstate", () => {
    if (!S.user || $("#appView").hidden) return;
    const cid = chatIdFromUrl();
    if (cid) openConversation(cid, false);
    else newChat(false);
  });

