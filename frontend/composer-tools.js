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

 /* ---------------------------------------------------------------- 语音
    两条路径共用同一个互斥槽位 CT_ASR：
    - 浏览器支持 Web Speech API 时走原有 SpeechRecognition（行为不变）；
    - 不支持 SpeechRecognition 且 /api/meta 的 transcribe.enabled 为真时，用 MediaRecorder
      录一段音频 POST /api/transcribe（服务端转写，UI-04-09）；两条路径不会同时存在。
    CT_VOICE_EPOCH 用来作废旧会话的异步结果，避免旧转写覆盖新输入。 */
 var CT_ASR = null;
 var CT_VOICE_EPOCH = 0;
 var CT_VOICE_PENDING = false;
 var CT_VOICE_PENDING_EPOCH = 0;
 var CT_TRANSCRIBE_META = null;
 var CT_VOICE_MAX_WAIT_MS = 60000;

 async function ctLoadTranscribeMeta() {
   if (CT_TRANSCRIBE_META) return CT_TRANSCRIBE_META;
   try {
     const res = await fetch("/api/meta", { credentials: "same-origin" });
     if (res.ok) {
       const data = await res.json();
       if (data && data.transcribe) CT_TRANSCRIBE_META = data.transcribe;
     }
   } catch {}
   return CT_TRANSCRIBE_META || { enabled: false };
 }

 function ctSetMicState(on) {
   const btn = $("#micBtn");
   if (!btn) return;
   btn.classList.toggle("listening", !!on);
   btn.setAttribute("aria-pressed", on ? "true" : "false");
   btn.title = on ? "正在听，说完再点一次结束" : "语音输入：说完自动转成文字";
   /* 显式语音状态：idle / listening（Web Speech 识别中）/ recording / transcribing（服务端转写） */
   btn.dataset.voiceState = on ? "listening" : "idle";
   if (!on) btn.removeAttribute("aria-busy");
 }

 function ctSetVoicePhase(phase, title) {
   const btn = $("#micBtn");
   if (!btn) return;
   btn.dataset.voiceState = phase;
   if (phase === "transcribing") btn.setAttribute("aria-busy", "true");
   else btn.removeAttribute("aria-busy");
   if (title) btn.title = title;
 }

 function ctReleaseStream(stream) {
   if (!stream || typeof stream.getTracks !== "function") return;
   for (const track of stream.getTracks()) { try { track.stop(); } catch {} }
 }

 /* 语音错误码：写在 #micBtn[data-voice-error]，成功启动时清空，便于自动化与诊断区分失败原因。 */
 function ctSetVoiceError(code) {
   const btn = $("#micBtn");
   if (!btn) return;
   if (code) btn.dataset.voiceError = code;
   else btn.removeAttribute("data-voice-error");
 }

 /* 把 getUserMedia / DOMException 的 name 映射成「独立错误码 + 面向用户的中文」。
    NotAllowedError（权限拒绝）、NotFoundError（无采集设备）、NotSupportedError（环境不支持）、
    NotReadableError（设备被占用/硬件读取失败）、AbortError（启动被中断）各自单独归类，
    不再笼统合并成「没有可用设备或被浏览器禁用」。 */
 function ctGumErrorInfo(err) {
   const name = (err && err.name) || "";
   if (name === "NotAllowedError" || name === "SecurityError" || name === "PermissionDeniedError") {
     return { code: "mic_permission_denied", message: "需要麦克风权限：请在浏览器地址栏允许使用麦克风" };
   }
   if (name === "NotFoundError" || name === "DevicesNotFoundError") {
     return { code: "mic_not_found", message: "无法使用麦克风：未检测到可用的采集设备" };
   }
   if (name === "NotReadableError" || name === "TrackStartError") {
     return { code: "mic_unreadable", message: "无法使用麦克风：设备被占用或硬件读取失败" };
   }
   if (name === "NotSupportedError") {
     return { code: "mic_unsupported", message: "无法使用麦克风：当前浏览器或环境不支持麦克风录音" };
   }
   if (name === "AbortError") {
     return { code: "mic_aborted", message: "无法使用麦克风：录音启动被中断，请重试" };
   }
   return { code: "mic_unknown", message: "麦克风打开失败：" + (name || "未知错误") };
 }

 function ctRecorderOptions() {
   const MR = window.MediaRecorder;
   if (!MR || typeof MR.isTypeSupported !== "function") return {};
   for (const mime of ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus", "audio/mp4"]) {
     if (MR.isTypeSupported(mime)) return { mimeType: mime };
   }
   return {};
 }

 function ctStartVoice() {
   const btn = $("#micBtn");
   const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
   if (!SR) { ctStartVoiceFallback(); return; }
   const epoch = ++CT_VOICE_EPOCH;
   const cid = S.cid;
   const el = $("#messageInput");
   /* base 是原文，用来在没听到内容/出错时原样回滚；committed 是「原文 + 一个空格」，
      避免新说的话粘在已有文字后面。两者分开，回滚才不会把多余空格留在草稿里。 */
   const base = el.value;
   let committed = base && !/\s$/.test(base) ? base + " " : base;
   let got = false;
   let rec;
   try { rec = new SR(); } catch { toast("语音输入初始化失败"); return; }
   /* 旧识别的异步回调（onresult/onerror/onend）在停止、切换会话或重新开始识别后
      仍可能到达：必须同时校验实例身份、epoch 与会话 id，过期回调不得产生任何副作用。 */
   const isCurrentTask = () => CT_ASR === rec && epoch === CT_VOICE_EPOCH && S.cid === cid;
   /* 结束/取消当前识别会话的 UI 收尾：只有仍属于同一会话时才写输入框/草稿，
     避免切换会话后旧任务污染新会话。 */
   const finishTask = () => {
     CT_ASR = null;
     ctSetMicState(false);
     if (S.cid !== cid) return;
     if (got) { saveComposerDraft(); el.focus(); } else { el.value = base; autoResizeInput(); }
   };
   /* 供 ctStopVoice 在作废旧任务后同步收尾：浏览器 onend 可能异步到达，
     若只等 onend 会在 M-1 守卫下被丢弃，导致临时识别文本残留在输入框。 */
   rec.__ctFinish = finishTask;
   rec.lang = "zh-CN";
   rec.interimResults = true;
   rec.continuous = false;
   rec.maxAlternatives = 1;
   rec.onresult = (ev) => {
     if (!isCurrentTask()) return;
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
     if (!isCurrentTask()) return;
     const reason = ev.error === "not-allowed" || ev.error === "service-not-allowed"
       ? "需要麦克风权限：请在浏览器地址栏允许使用麦克风"
       : ev.error === "no-speech" ? "没听到声音，再点一次试试" : ("语音识别失败：" + ev.error);
     toast(reason);
   };
   rec.onend = () => {
     if (!isCurrentTask()) return;
     finishTask();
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
   /* 停止并复位。页面隐藏/切走时必须调用：否则识别继续跑，麦克风一直处于使用状态。
      服务端转写会话在这里按「取消」处理：不上传半截音频，直接释放麦克风与请求。
      CT_VOICE_EPOCH 无条件递增：即使语音还没建立（正在等 /api/meta 或 getUserMedia），
      也要让正在进行的异步启动流程失效，避免页面隐藏/会话切换后又把麦克风打开。 */
   if (CT_VOICE_PENDING) CT_VOICE_PENDING = false;
   CT_VOICE_EPOCH++;
   if (!CT_ASR) return;
   const rec = CT_ASR;
   CT_ASR = null;
   if (rec && rec.kind === "server") { ctServerAbort(rec); return; }
   try { rec.stop(); } catch {}
   if (typeof rec.__ctFinish === "function") rec.__ctFinish();
   else ctSetMicState(false);
 }

 function ctToggleVoice() {
   if (CT_ASR) {
     if (CT_ASR.kind === "server") { ctServerTap(CT_ASR); return; }
     ctStopVoice();
     return;
   }
   ctStartVoice();
 }

 /* ---- 服务端转写（POST /api/transcribe）---- */
 async function ctStartVoiceFallback() {
   if (CT_ASR || CT_VOICE_PENDING) return;
   CT_VOICE_PENDING = true;
   const epoch = ++CT_VOICE_EPOCH;
   CT_VOICE_PENDING_EPOCH = epoch;
   try {
     const meta = await ctLoadTranscribeMeta();
     if (epoch !== CT_VOICE_EPOCH) return;
     if (!meta || !meta.enabled) { ctSetVoiceError("server_disabled"); toast("当前浏览器不支持语音输入，请用 Chrome 或 Edge"); return; }
     await ctStartServerVoice(meta, epoch);
     if (epoch !== CT_VOICE_EPOCH) return;
   } finally {
     /* 只清理属于本次启动流程的 pending 标记：若期间被停止又重新开始，
        新的启动流程有自己的 epoch，旧任务收尾不得把它的 pending 清掉。 */
     if (CT_VOICE_PENDING_EPOCH === epoch) {
       CT_VOICE_PENDING = false;
       CT_VOICE_PENDING_EPOCH = 0;
     }
   }
 }

 async function ctStartServerVoice(meta, startEpoch) {
   const epoch = typeof startEpoch === "number" ? startEpoch : ++CT_VOICE_EPOCH;
   if (CT_ASR || epoch !== CT_VOICE_EPOCH) return;
   if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== "function"
       || typeof window.MediaRecorder !== "function") {
     ctSetVoiceError("mic_unsupported");
     toast("当前浏览器不支持语音输入，请用 Chrome 或 Edge");
     return;
   }
   let stream;
   try {
     stream = await navigator.mediaDevices.getUserMedia({ audio: true });
   } catch (err) {
     if (epoch !== CT_VOICE_EPOCH) return;
     const info = ctGumErrorInfo(err);
     ctSetVoiceError(info.code);
     toast(info.message);
     return;
   }
   if (epoch !== CT_VOICE_EPOCH || CT_ASR) { ctReleaseStream(stream); return; }
   const el = $("#messageInput");
   const session = {
     kind: "server", phase: "recording", epoch, stream, recorder: null, chunks: [],
     abort: null, cancelled: false, base: el ? el.value : "", meta: meta || {},
   };
   /* 录音过程中设备被拔出/驱动失效：轨道触发 ended，立刻终止并释放本次会话，不再上传半截音频。 */
   const onTrackEnded = () => {
     if (session.cancelled || CT_ASR !== session) return;
     ctServerAbort(session);
     ctSetVoiceError("mic_lost");
     toast("麦克风已断开或不可用，请检查设备后重试");
   };
   for (const track of (typeof stream.getTracks === "function" ? stream.getTracks() : [])) {
     try { track.addEventListener("ended", onTrackEnded); } catch {}
   }
   let rec;
   try {
     rec = new window.MediaRecorder(stream, ctRecorderOptions());
   } catch {
     ctReleaseStream(stream);
     toast("语音输入启动失败，稍后再试");
     return;
   }
   session.recorder = rec;
   rec.ondataavailable = (ev) => { if (ev.data && ev.data.size) session.chunks.push(ev.data); };
   rec.onstop = () => {
     ctReleaseStream(session.stream);
     session.stream = null;
     if (session.cancelled || CT_ASR !== session) return;
     ctServerUpload(session);
   };
   rec.onerror = () => {
     if (CT_ASR === session) { CT_ASR = null; }
     session.cancelled = true;
     CT_VOICE_EPOCH++;
     session.chunks = [];
     ctReleaseStream(session.stream);
     session.stream = null;
     ctSetMicState(false);
     ctSetVoiceError("recorder_error");
     toast("录音失败：" + ((rec.error && rec.error.name) || "未知错误"));
   };
   CT_ASR = session;
   try {
     rec.start();
   } catch {
     CT_ASR = null;
     ctReleaseStream(stream);
     session.stream = null;
     ctSetMicState(false);
     ctSetVoiceError("recorder_error");
     toast("语音输入启动失败，稍后再试");
     return;
   }
   ctSetVoiceError("");
   ctSetMicState(true);
   ctSetVoicePhase("recording", "正在录音，再点一次结束并转写");
   toast("正在录音…再点一次结束并转写");
 }

 function ctServerTap(session) {
   /* 录音中再点：结束录音并上传转写；转写中再点：取消上传并释放资源。 */
   if (session.phase === "recording") {
     session.phase = "stopping";
     try { if (session.recorder && session.recorder.state !== "inactive") session.recorder.stop(); } catch {}
     return;
   }
   if (session.phase === "transcribing" || session.phase === "stopping") {
     ctServerAbort(session);
     toast("已取消语音转写");
   }
 }

 function ctServerAbort(session) {
   /* 取消/释放：作废旧会话、停止录音、中止上传、释放麦克风轨道。幂等。 */
   session.cancelled = true;
   CT_VOICE_EPOCH++;
   if (CT_ASR === session) CT_ASR = null;
   try { if (session.recorder && session.recorder.state !== "inactive") session.recorder.stop(); } catch {}
   if (session.abort) { try { session.abort.abort(); } catch {} session.abort = null; }
   ctReleaseStream(session.stream);
   session.stream = null;
   ctSetMicState(false);
 }

 async function ctServerUpload(session) {
   const el = $("#messageInput");
   if (session.cancelled || session.epoch !== CT_VOICE_EPOCH) { ctServerAbort(session); return; }
   session.phase = "transcribing";
   ctSetVoicePhase("transcribing", "正在转写，再点一次取消");
   toast("正在转写…");
   const chunks = session.chunks;
   session.chunks = [];
   const mime = (session.recorder && session.recorder.mimeType) || "audio/webm";
   const blob = new Blob(chunks, { type: mime });
   if (!blob.size) { ctServerAbort(session); ctSetVoiceError("empty_audio"); toast("没听到声音，再点一次试试"); return; }
   const meta = session.meta || {};
   if (meta.max_bytes && blob.size > meta.max_bytes) {
     ctServerAbort(session);
     ctSetVoiceError("too_long");
     toast("录音太长了，请缩短后再试");
     return;
   }
   const ext = /\/(mp4|m4a)/i.test(mime) ? "m4a" : /\/(ogg|opus)/i.test(mime) ? "ogg" : "webm";
   const form = new FormData();
   form.append("file", blob, "voice." + ext);
   form.append("language", meta.default_language || "zh");
   form.append("client_request_id", "v" + Date.now().toString(36) + Math.random().toString(36).slice(2, 8));
   const abort = new AbortController();
   session.abort = abort;
   let timer = 0;
   try {
     timer = setTimeout(() => { try { abort.abort(); } catch {} }, CT_VOICE_MAX_WAIT_MS);
     let res, data;
     try {
       res = await fetch("/api/transcribe", {
         method: "POST", body: form, signal: abort.signal, credentials: "same-origin",
         headers: { "X-CSRF-Token": cookie("wb_csrf") },
       });
       data = await res.json().catch(() => ({}));
     } catch (err) {
       if (session.cancelled || session.epoch !== CT_VOICE_EPOCH) { return; }
       const timedOut = err && err.name === "AbortError";
       ctServerAbort(session);
       ctSetVoiceError(timedOut ? "transcribe_timeout" : "network_error");
       toast(timedOut ? "转写超时，请稍后重试" : "网络异常，转写失败，请检查网络后重试");
       return;
     }
     if (session.cancelled || session.epoch !== CT_VOICE_EPOCH || CT_ASR !== session) return;
     if (!res.ok) {
       ctServerAbort(session);
       ctSetVoiceError("server_error_" + res.status);
       const msg = (data && typeof data.detail === "string" && data.detail) || "语音转写失败，请稍后再试";
       toast(msg);
       return;
     }
     if (data && data.simulated) {
       /* 测试桩/模拟结果绝不写进输入框，避免把 stub 包装成真实转写 */
       ctServerAbort(session);
       ctSetVoiceError("simulated_result");
       toast("转写服务返回的是测试桩结果，未写入输入框");
       return;
     }
     const text = String((data && data.text) || "").trim();
     ctServerAbort(session);
     if (!text) { ctSetVoiceError("empty_result"); toast("没听到声音，再点一次试试"); return; }
     ctSetVoiceError("");
     if (el) {
       /* 只追加、不覆盖：转写期间用户新输入的内容必须保留 */
       const cur = el.value;
       const glue = cur && !/\s$/.test(cur) ? " " : "";
       el.value = cur + glue + text;
       autoResizeInput();
       saveComposerDraft();
       el.focus();
     }
     toast("已转成文字");
   } finally {
     clearTimeout(timer);
     if (session.abort === abort) session.abort = null;
   }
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
