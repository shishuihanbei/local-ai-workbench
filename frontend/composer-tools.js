/* 用户端 · 输入框增强：斜杠命令、@提及、草稿、语音输入
   斜杠命令只切换已有开关，不新增能力；@ 提及把文档真正带进本轮上下文。 */
"use strict";

 /* ---------------------------------------------------------------- 斜杠命令 */
 var CT_SLASH = [
   { id: "web", label: "/联网", keys: ["联网", "搜索"], hint: "本条消息先用网页搜索再回答",
     state: () => (S.web ? "已开启" : "未开启"),
     run: () => { setWeb(!S.web); toast(S.web ? "强制联网已开启" : "强制联网已关闭"); } },
   { id: "deep", label: "/深度", keys: ["深度", "增强"], hint: "复杂任务优先云端补强（不是自主思考）",
     state: () => (S.deep ? "已开启" : "未开启"),
     run: () => { setDeep(!S.deep); toast(S.deep ? "深度增强已开启" : "深度增强已关闭"); } },
   { id: "skill", label: "/技能", keys: ["技能", "skill"], hint: "打开技能列表，只作用于本条消息",
     state: () => (S.skill && S.skill.name ? "当前：" + S.skill.name : "默认不使用"),
     run: () => { setSkillMenu(true); } },
   { id: "lib", label: "/资料库", keys: ["资料", "资料库", "引用"], hint: "挑几篇资料随每条消息带入",
     state: () => (S.librarySelected.length ? `已选 ${S.librarySelected.length} 篇` : "默认不选"),
     run: () => { openLibMenu(); } },
   { id: "clear", label: "/清空", keys: ["清空", "重置"], hint: "清空输入框和待发送附件",
     state: () => "只清当前草稿",
     run: () => {
       $("#messageInput").value = "";
       autoResizeInput();
       saveComposerDraft();
       if (typeof clearPendingAttachments === "function") clearPendingAttachments().catch(() => {});
       toast("已清空输入框");
     } },
   { id: "new", label: "/新对话", keys: ["新对话", "新会话", "new"], hint: "结束当前上下文，从空白开始",
     state: () => "保留历史会话",
     run: () => { newChat(); } },
   { id: "video", label: "/视频", keys: ["视频", "video", "生成视频"], hint: "填写画面描述，直接出一段短视频",
     state: () => "按当前生成服务配置",
     run: () => { if (window.MediaUI) MediaUI.openVideoDialog(); } },
   { id: "voice", label: "/语音", keys: ["语音", "配音", "朗读"], hint: "把一段文字念成语音并返回音频",
     state: () => "默认中文女声",
     run: () => { if (window.MediaUI) MediaUI.openVoiceDialog(); } },
   { id: "docx", label: "/Word", keys: ["word", "docx", "文档"], hint: "本轮回答直接生成 Word 文件",
     state: () => (S.outputFormat === "docx" ? "已选" : "自动"),
     run: () => { setOutputFormat("docx", true); toast("输出格式：Word"); } },
   { id: "xlsx", label: "/Excel", keys: ["excel", "xlsx", "表格"], hint: "本轮回答直接生成 Excel 文件",
     state: () => (S.outputFormat === "xlsx" ? "已选" : "自动"),
     run: () => { setOutputFormat("xlsx", true); toast("输出格式：Excel"); } },
   { id: "pptx", label: "/PPT", keys: ["ppt", "pptx", "幻灯片"], hint: "本轮回答直接生成 PPT 文件",
     state: () => (S.outputFormat === "pptx" ? "已选" : "自动"),
     run: () => { setOutputFormat("pptx", true); toast("输出格式：PPT"); } },
 ];

 function ctSlashQuery() {
   const el = $("#messageInput");
   const v = el.value;
   if (!v || v[0] !== "/" || /\s/.test(v) || v.length > 18) return null;
   return v.slice(1).toLowerCase();
 }

 function ctMatchSlash(q) {
   return CT_SLASH.filter((c) => {
     if (!q) return true;
     const low = q.toLowerCase();
     return c.label.slice(1).toLowerCase().startsWith(low)
       || c.keys.some((k) => k.toLowerCase().includes(low));
   });
 }

 /* ---------------------------------------------------------------- @ 提及 */
 function ctMentionQuery() {
   const el = $("#messageInput");
   if (!el.selectionStart && el.selectionStart !== 0) return null;
   const caret = el.selectionStart;
   const head = el.value.slice(0, caret);
   const m = head.match(/@([^\s@]{0,24})$/);
   if (!m) return null;
   const at = caret - m[0].length;
   const before = at > 0 ? head[at - 1] : "";
   if (before && !/[\s（(，,、:：；;]/.test(before)) return null;
   return { q: m[1], start: at, end: caret };
 }

 async function ctMentions() {
   if (S.mentionCache && Date.now() - (S.mentionCacheAt || 0) < 20000) return S.mentionCache;
   const [kd, ld] = await Promise.all([
     api("/api/my/kb/mention").catch(() => ({ items: [] })),
     api("/api/my/library/picker").catch(() => ({ items: [] })),
   ]);
   const items = [];
   for (const x of (kd.items || [])) {
     items.push({ kind: "kb", id: Number(x.id), title: x.title, scope: x.scope || "personal",
                  chars: Number(x.chars || 0) });
   }
   for (const x of (ld.items || [])) {
     items.push({ kind: "lib", id: Number(x.id), title: x.title, scope: x.scope || "personal",
                  chars: Number(x.chars || 0) });
   }
   S.mentionCache = items;
   S.mentionCacheAt = Date.now();
   return items;
 }

 /* ---------------------------------------------------------------- 浮层 */
 function ctPopHead(title, note) {
   return `<b>${esc(title)}</b><span>${esc(note)}</span>`;
 }

 function ctPickRow(item, idx) {
   if (item.kind === "slash") {
     return `<button type="button" class="pick-row ${idx === S.pick.idx ? "active" : ""}" data-ct-pick="${idx}">
       <span class="pick-mark">/</span>
       <span class="pick-copy"><b>${esc(item.title)}</b><em>${esc(item.note)}</em></span>
       <span class="pick-state">${esc(item.state || "")}</span>
     </button>`;
   }
   const tag = item.kind === "kb"
     ? (item.scope === "global" ? "公共库" : "个人库")
     : (item.scope === "global" ? "总资料库" : "个人资料");
   const already = item.kind === "kb"
     ? S.kbMentions.some((m) => Number(m.id) === item.id && m.scope === item.scope)
     : S.librarySelected.some((x) => String(x) === String(item.id));
   return `<button type="button" class="pick-row ${idx === S.pick.idx ? "active" : ""} ${already ? "on" : ""}" data-ct-pick="${idx}">
     <span class="pick-mark ${item.kind === "lib" ? "lib" : ""}">${item.kind === "lib" ? "料" : "库"}</span>
     <span class="pick-copy"><b>${esc(item.title)}</b><em>${esc(tag)} · ${Number(item.chars || 0).toLocaleString()} 字${already ? " · 已引用" : ""}</em></span>
     <span class="pick-go">${already ? '<svg viewBox="0 0 24 24" aria-hidden="true"><use href="#i-check"/></svg>' : '<svg viewBox="0 0 24 24" aria-hidden="true"><use href="#i-chevron-right"/></svg>'}</span>
   </button>`;
 }

 function renderComposerPop() {
   const pop = $("#composerPop");
   if (!S.pick) { pop.hidden = true; return; }
   pop.hidden = false;
   $("#composerPopHead").innerHTML = ctPopHead(S.pick.title, S.pick.note);
   const list = $("#composerPopList");
   if (!S.pick.items.length) {
     list.innerHTML = `<div class="pick-empty">${esc(S.pick.empty || "没有匹配项")}</div>`;
     return;
   }
   list.innerHTML = S.pick.items.map((it, i) => ctPickRow(it, i)).join("");
   const active = list.querySelector(".pick-row.active");
   if (active && active.scrollIntoView) active.scrollIntoView({ block: "nearest" });
 }

 function closeComposerPop() {
   S.pick = null;
   $("#composerPop").hidden = true;
 }

 function ctOpenSlash(q) {
   const items = ctMatchSlash(q).map((c) => ({
     kind: "slash", id: c.id, title: c.label, note: c.hint,
     state: typeof c.state === "function" ? c.state() : "",
     run: c.run,
   }));
   if (!items.length) { closeComposerPop(); return; }
   const keep = S.pick && S.pick.kind === "slash" ? S.pick.idx : 0;
   S.pick = { kind: "slash", title: "斜杠命令", note: "↑↓ 选择，Enter 执行，Esc 关闭",
              items, idx: Math.min(keep, items.length - 1) };
   renderComposerPop();
 }

 function ctOpenMention(q, range) {
   ctMentions().then((all) => {
     const now = ctMentionQuery();
     if (!now || now.start !== range.start) return;
     const low = q.toLowerCase();
     const items = all.filter((x) => !q || String(x.title || "").toLowerCase().includes(low));
     if (!items.length) {
       S.pick = { kind: "mention", title: "引用文档", note: "没有匹配文档，可直接继续输入",
                  items: [], idx: -1, range,
                  empty: "没有匹配的知识库或资料库文档，换个关键词试试" };
       renderComposerPop();
       return;
     }
     if (S.pick && S.pick.kind === "mention" && S.pick.q === q) return;
     S.pick = { kind: "mention", title: "引用文档", note: "选中后把该文档带进本轮回答",
                items: items.slice(0, 10), idx: 0, range, q };
     renderComposerPop();
   }).catch(() => {});
 }

 function ctReplaceRange(start, end, text) {
   const el = $("#messageInput");
   const v = el.value;
   el.value = v.slice(0, start) + text + v.slice(end);
   const caret = start + text.length;
   try { el.setSelectionRange(caret, caret); } catch {}
   autoResizeInput();
   saveComposerDraft();
 }

 function ctApplyPick(idx) {
   if (!S.pick) return;
   const item = S.pick.items[idx === undefined ? S.pick.idx : idx];
   if (!item) return;
   if (item.kind === "slash") {
     $("#messageInput").value = "";
     autoResizeInput();
     closeComposerPop();
     if (typeof item.run === "function") item.run();
     saveComposerDraft();
     $("#messageInput").focus();
     return;
   }
   const range = S.pick.range || { start: 0, end: 0 };
   closeComposerPop();
   if (item.kind === "lib") {
     ctReplaceRange(range.start, range.end, "");
     if (typeof toggleLibDoc === "function") toggleLibDoc(item.id, true);
     toast(`已引用资料：${item.title}`);
     $("#messageInput").focus();
     return;
   }
   if (!S.kbMentions.some((m) => Number(m.id) === item.id && m.scope === item.scope)) {
     if (S.kbMentions.length >= 6) {
       ctReplaceRange(range.start, range.end, "");
       toast("一轮最多引用 6 篇知识库文档，先去掉一篇再选");
       return;
     }
     S.kbMentions.push({ id: item.id, title: item.title, scope: item.scope });
   }
   ctReplaceRange(range.start, range.end, "");
   renderMentionChips();
   toast(`已引用知识库：${item.title}`);
   $("#messageInput").focus();
 }

 function renderMentionChips() {
   const box = $("#mentionChips");
   if (!S.kbMentions.length) {
     box.hidden = true;
     box.innerHTML = "";
     return;
   }
   box.hidden = false;
   box.innerHTML = S.kbMentions.map((m, i) => `
     <span class="mention-chip" title="${esc(m.title)}">
       <svg><use href="#i-book"/></svg>
       <b>${esc(m.title)}</b>
       <em>${m.scope === "global" ? "公共" : "个人"}</em>
       <button type="button" data-ct-mention-del="${i}" title="不再引用">×</button>
     </span>`).join("");
 }

 function clearKbMentions() {
   S.kbMentions = [];
   renderMentionChips();
 }

 /* ---------------------------------------------------------------- 键盘与联动 */
 function composerPopKeydown(ev) {
   if (!S.pick || $("#composerPop").hidden) return false;
   if (ev.isComposing) return false;
   const n = S.pick.items.length;
   if (!n) {
     if (ev.key === "Escape") { closeComposerPop(); return true; }
     return false;
   }
   if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
     ev.preventDefault();
     const step = ev.key === "ArrowDown" ? 1 : -1;
     S.pick.idx = (S.pick.idx + step + n) % n;
     renderComposerPop();
     return true;
   }
   if (ev.key === "Enter" || ev.key === "Tab") {
     ev.preventDefault();
     ctApplyPick(S.pick.idx);
     return true;
   }
   if (ev.key === "Escape") {
     ev.preventDefault();
     closeComposerPop();
     return true;
   }
   return false;
 }

 function syncComposerPops() {
   const sq = ctSlashQuery();
   if (sq !== null) { ctOpenSlash(sq); return; }
   const mq = ctMentionQuery();
   if (mq) { ctOpenMention(mq.q, { start: mq.start, end: mq.end }); return; }
   closeComposerPop();
 }

 /* ---------------------------------------------------------------- 草稿 */
 function ctDraftKey(cid) {
   return "wb.draft." + (cid ? Number(cid) : "new");
 }

 function saveComposerDraft() {
   const el = $("#messageInput");
   if (!el) return;
   const cid = S.cid || (typeof chatIdFromUrl === "function" ? chatIdFromUrl() : null);
   const text = el.value || "";
   try {
     if (text.trim()) localStorage.setItem(ctDraftKey(cid), text);
     else localStorage.removeItem(ctDraftKey(cid));
   } catch {}
 }

 function restoreComposerDraft() {
   const el = $("#messageInput");
   if (!el) return;
   let text = "";
   try { text = localStorage.getItem(ctDraftKey(S.cid)) || ""; } catch {}
   el.value = text;
   autoResizeInput();
 }

 function clearComposerDraft(cid) {
   try { localStorage.removeItem(ctDraftKey(cid === undefined ? S.cid : cid)); } catch {}
 }

 var CT_DRAFT_TIMER = 0;
 function scheduleDraftSave() {
   clearTimeout(CT_DRAFT_TIMER);
   CT_DRAFT_TIMER = setTimeout(saveComposerDraft, 400);
 }

 /* ---------------------------------------------------------------- 语音 */
 var CT_ASR = null;

 function ctSetMicState(on) {
   const btn = $("#micBtn");
   if (!btn) return;
   btn.classList.toggle("listening", !!on);
   btn.setAttribute("aria-pressed", on ? "true" : "false");
   btn.title = on ? "正在听，说完再点一次结束" : "语音输入：说完自动转成文字";
 }

 function ctStartVoice() {
   const btn = $("#micBtn");
   const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
   if (!SR) { toast("当前浏览器不支持语音输入，请用 Chrome 或 Edge"); return; }
   const el = $("#messageInput");
   /* base 是原文，用来在没听到内容/出错时原样回滚；committed 是「原文 + 一个空格」，
      避免新说的话粘在已有文字后面。两者分开，回滚才不会把多余空格留在草稿里。 */
   const base = el.value;
   let committed = base && !/\s$/.test(base) ? base + " " : base;
   let got = false;
   let rec;
   try { rec = new SR(); } catch { toast("语音输入初始化失败"); return; }
   rec.lang = "zh-CN";
   rec.interimResults = true;
   rec.continuous = false;
   rec.maxAlternatives = 1;
   rec.onresult = (ev) => {
     let interim = "";
     for (let i = ev.resultIndex; i < ev.results.length; i++) {
       const res = ev.results[i];
       if (res.isFinal) { committed += res[0].transcript; got = true; }
       else interim += res[0].transcript;
     }
     el.value = committed + interim;
     autoResizeInput();
   };
   rec.onerror = (ev) => {
     const reason = ev.error === "not-allowed" || ev.error === "service-not-allowed"
       ? "需要麦克风权限：请在浏览器地址栏允许使用麦克风"
       : ev.error === "no-speech" ? "没听到声音，再点一次试试" : ("语音识别失败：" + ev.error);
     toast(reason);
   };
   rec.onend = () => {
     CT_ASR = null;
     ctSetMicState(false);
     if (got) { saveComposerDraft(); el.focus(); } else { el.value = base; autoResizeInput(); }
   };
   CT_ASR = rec;
   try {
     rec.start();
     ctSetMicState(true);
   } catch {
     CT_ASR = null;
     ctSetMicState(false);
     toast("语音输入启动失败，稍后再试");
   }
 }

 function ctStopVoice() {
   /* 停止并复位。页面隐藏/切走时必须调用：否则识别继续跑，麦克风一直处于使用状态。 */
   if (!CT_ASR) return;
   const rec = CT_ASR;
   CT_ASR = null;
   try { rec.stop(); } catch {}
   ctSetMicState(false);
 }

 function ctToggleVoice() {
   if (CT_ASR) {
     ctStopVoice();
     return;
   }
   ctStartVoice();
 }

 /* ---------------------------------------------------------------- 初始化 */
 function initComposerTools() {
   const input = $("#messageInput");
   input.addEventListener("input", scheduleDraftSave);
   input.addEventListener("input", syncComposerPops);
   input.addEventListener("click", () => { if (!S.pick) syncComposerPops(); });
   input.addEventListener("blur", () => {
     setTimeout(() => {
       if (!S.pick) return;
       const active = document.activeElement;
       if (active && (active.closest("#composerPop") || active.id === "messageInput")) return;
       closeComposerPop();
     }, 0);
   });

   $("#composerPopList").addEventListener("click", (ev) => {
     const row = ev.target.closest("[data-ct-pick]");
     if (!row) return;
     ctApplyPick(Number(row.dataset.ctPick));
   });

   $("#mentionChips")?.addEventListener("click", (ev) => {
     const del = ev.target.closest("[data-ct-mention-del]");
     if (!del) return;
     S.kbMentions.splice(Number(del.dataset.ctMentionDel), 1);
     renderMentionChips();
   });

   /* 初始态显式写一次：按钮是 toggle，读屏和自动化都得能读到 aria-pressed=false，
      否则「未在录音」这件事只能靠 class 缺失来推断。 */
   ctSetMicState(false);
   $("#micBtn")?.addEventListener("click", ctToggleVoice);

   document.addEventListener("click", (ev) => {
     if (!S.pick) return;
     if (ev.target.closest("#composerPop") || ev.target.id === "messageInput") return;
     closeComposerPop();
   });

   window.addEventListener("pagehide", () => { ctStopVoice(); saveComposerDraft(); });
   document.addEventListener("visibilitychange", () => {
     /* 切到后台就停止识别：不占麦克风、不把后台噪音继续转成文字。 */
     if (document.visibilityState === "hidden") { ctStopVoice(); saveComposerDraft(); }
   });
 }
