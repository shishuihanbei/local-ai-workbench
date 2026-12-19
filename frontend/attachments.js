/* 用户端 · 附件上传队列、解析状态、重试与预览
 *
 * 上传和解析是两个真实阶段：
 * 1) XHR 上传到 /api/chat/files/queue，进度来自 xhr.upload.onprogress；
 * 2) 后端返回 pending 后，浏览器轮询 /api/chat/files/{id}/status，状态只读后端。
 * 这里不造假进度：上传结束不等于解析成功，解析中也不会显示百分比。
 */
"use strict";

const ATT_MAX_COUNT = 5;
const ATT_MAX_BYTES = 20 * 1024 * 1024;
const ATT_UPLOAD_CONCURRENCY = 2;
const ATT_STORE_KEY = "wb.attachQueue.v1";
const ATT_IMAGE_RE = /\.(png|jpg|jpeg|webp|gif|bmp|tif|tiff)$/i;
const ATT_TEXT_RE = /\.(txt|md|markdown|csv|json|log|py|js|ts|tsx|jsx|html|htm|css|xml|yaml|yml|ini|conf|sql|sh|bat|ps1)$/i;
let ATT_SEQ = 0;
let ATT_ACTIVE_UPLOADS = 0;

function fmtBytes(n) {
  const size = Number(n) || 0;
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / 1024 / 1024).toFixed(1)} MB`;
}

function attLocalId() {
  ATT_SEQ += 1;
  return `att-${Date.now().toString(36)}-${ATT_SEQ}`;
}

function attToken() {
  try {
    if (window.crypto && typeof window.crypto.randomUUID === "function") return window.crypto.randomUUID();
  } catch {}
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}-${Math.random().toString(36).slice(2)}`;
}

function attGuessKind(name) {
  if (ATT_IMAGE_RE.test(name || "")) return "image";
  if (ATT_TEXT_RE.test(name || "")) return "text";
  if (/\.(pdf|docx|xlsx|xlsm|xls|pptx)$/i.test(name || "")) return "document";
  return "file";
}

function attIsProcessing(f) {
  return ["queued", "uploading", "pending", "parsing", "removing"].includes(String(f && f.state || ""));
}

function attachmentsProcessing() {
  return (S.attachments || []).some(attIsProcessing);
}

function attachmentsBlocking() {
  return (S.attachments || []).some((f) => String(f.state || "") !== "done");
}

function attachmentsReady() {
  return (S.attachments || []).filter((f) => String(f.state || "") === "done" && f.id);
}

function hasImageAttachments() {
  return attachmentsReady().some((f) => f.kind === "image");
}

function renderVisionHint() {
  const hint = $("#attachVisionHint");
  if (!hint) return;
  if (!hasImageAttachments()) {
    hint.hidden = true;
    hint.textContent = "";
    hint.classList.remove("is-warn");
    return;
  }
  hint.hidden = false;
  const auto = (typeof modelIsAuto === "function" && modelIsAuto());
  const vision0 = (S.models || []).find((m) => m.vision && modelRunnable(m));
  if (auto) {
    hint.classList.toggle("is-warn", !vision0);
    hint.textContent = vision0
      ? `自动模式：带图这条会用 ${modelLabel(vision0)} 看图。`
      : "自动模式下没有能看图的模型：先到「模型」页拉取 Qwen2.5-VL 3B 等，或仅用 OCR 文字。";
    return;
  }
  const model = selectedModel();
  if (model && model.vision) {
    hint.classList.remove("is-warn");
    hint.textContent = `当前模型 ${model.label || model.key} 会直接读取图片。`;
    return;
  }
  const vision = (S.models || []).find((m) => m.vision && modelRunnable(m));
  hint.classList.add("is-warn");
  hint.textContent = vision
    ? `当前模型不能看图；可用 ${modelLabel(vision)}。`
    : "当前没有可用的视觉模型：先到「模型」页拉取 Qwen2.5-VL 3B 等，或仅用 OCR 文字。";
}

function preferVisionModel() {
  if (!hasImageAttachments()) return false;
  if (typeof modelIsAuto === "function" && modelIsAuto()) {
    const vision0 = (S.models || []).find((m) => m.vision && modelRunnable(m));
    renderVisionHint();
    return !!vision0;
  }
  const model = selectedModel();
  if (model && model.vision) {
    renderVisionHint();
    return true;
  }
  const vision = (S.models || []).find((m) => m.vision && modelRunnable(m));
  if (vision) {
    setModel(vision.key);
    toast(`已切换到视觉模型 ${modelLabel(vision)} 来读取图片`);
    renderVisionHint();
    return true;
  }
  renderVisionHint();
  return false;
}

function attPreviewUrl(f) {
  if (f.kind !== "image") return "";
  if (f.url) return f.url;
  return f._preview || "";
}

function attStateLabel(f) {
  const state = String(f.state || "");
  if (state === "queued") return "等待上传";
  if (state === "uploading") {
    const pct = Math.max(0, Math.min(100, Math.round(Number(f._progress) || 0)));
    return `上传中 ${pct}%`;
  }
  if (state === "pending") return "等待后端解析";
  if (state === "parsing") return "解析中";
  if (state === "removing") return "正在移除";
  if (state === "failed") {
    return f.id ? "解析失败" : "上传失败";
  }
  if (state === "done") {
    if (Number(f.chars || 0) > 0) return `已解析 · ${Number(f.chars).toLocaleString()} 字`;
    return f.parse_error ? "已保存 · 未提取正文" : "已保存";
  }
  return "处理中";
}

function attStateClass(f) {
  const state = String(f.state || "");
  if (state === "failed") return "is-failed";
  if (state === "done") return (Number(f.chars || 0) > 0 || !f.parse_error) ? "is-done" : "is-warn";
  return "is-processing";
}

function attSubLine(f) {
  const kind = FILE_KINDS[f.kind] || "文件";
  const bits = [kind, fmtBytes(f.size)];
  if (String(f.state || "") === "uploading") {
    const loaded = Number(f._loaded || 0);
    if (loaded > 0) bits.push(`已传 ${fmtBytes(loaded)}`);
  }
  if (String(f.state || "") === "done" && f.parse_ms) bits.push(`解析 ${Math.max(1, Math.round(Number(f.parse_ms) / 1000))}s`);
  return bits.join(" · ");
}

function attCanRetry(f) {
  const state = String(f.state || "");
  if (attIsProcessing(f)) return false;
  if (state === "failed") return !!(f.id || f._file);
  return state === "done" && (!!f.parse_error || Number(f.chars || 0) === 0);
}

function attCanRemove(f) {
  return String(f.state || "") !== "removing";
}

function renderAttachments() {
  const box = $("#attachList");
  if (!box) return;
  box.hidden = !S.attachments.length;
  box.innerHTML = S.attachments.map((f) => {
    const img = attPreviewUrl(f);
    const state = String(f.state || "");
    const progress = Math.max(0, Math.min(100, Number(f._progress) || 0));
    const err = String(f.error || f.parse_error || f.sync_error || "");
    return `
      <div class="attach-card ${attStateClass(f)}" data-att-local="${esc(f._local)}" title="${esc(err)}">
        ${img
          ? `<img src="${esc(img)}" alt="${esc(f.name)}">`
          : `<span class="attach-file-ico"><svg><use href="#i-file"/></svg></span>`}
        <span class="attach-meta">
          <b>${esc(f.name)}</b>
          <span class="attach-sub">${esc(attSubLine(f))}</span>
          <span class="attach-state">
            ${state === "parsing" || state === "pending" ? '<i class="attach-spin" aria-hidden="true"></i>' : ""}
            <em>${esc(attStateLabel(f))}</em>
            ${attCanRetry(f) ? `<button class="attach-retry" type="button" data-att-retry="${esc(f._local)}">${state === "failed" && !f.id ? "重新上传" : "重新解析"}</button>` : ""}
          </span>
          ${state === "uploading" ? `<span class="attach-progress" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${progress}"><i style="width:${progress}%"></i></span>` : ""}
          ${err && (state === "failed" || state === "done") ? `<span class="attach-error">${esc(err)}</span>` : ""}
        </span>
        ${attCanRemove(f) ? `<button class="attach-remove" type="button" data-att-remove="${esc(f._local)}" title="移除"><svg><use href="#i-close"/></svg></button>` : ""}
      </div>`;
  }).join("");
  S.uploading = attachmentsProcessing();
  renderVisionHint();
  updateAttachmentComposerState();
  if (typeof syncSendState === "function") syncSendState();
}

function attachmentSummary() {
  const items = S.attachments || [];
  if (!items.length) return "";
  const counts = { queued: 0, uploading: 0, pending: 0, parsing: 0, failed: 0, done: 0, removing: 0 };
  for (const f of items) counts[String(f.state || "queued")] = (counts[String(f.state || "queued")] || 0) + 1;
  const bits = [];
  if (counts.uploading) bits.push(`上传中 ${counts.uploading}`);
  if (counts.queued) bits.push(`等待上传 ${counts.queued}`);
  if (counts.pending) bits.push(`等待解析 ${counts.pending}`);
  if (counts.parsing) bits.push(`解析中 ${counts.parsing}`);
  if (counts.failed) bits.push(`失败 ${counts.failed}`);
  if (counts.done) bits.push(`已解析 ${counts.done}`);
  return bits.join(" · ");
}

function updateAttachmentComposerState() {
  if (S.stream) return;
  const state = $("#composerState");
  if (!state) return;
  const text = attachmentSummary();
  if (!text) {
    state.hidden = true;
    state.textContent = "";
    return;
  }
  state.hidden = false;
  state.innerHTML = `<span class="composer-state-dot" aria-hidden="true"></span><span>附件 · ${esc(text)}</span><em>状态来自后端</em>`;
}

function saveAttachmentsSession() {
  try {
    const rows = (S.attachments || []).filter((f) => f.id).map((f) => ({
      id: f.id,
      token: f._token || "",
      name: f.name,
      size: f.size,
      kind: f.kind,
      cid: S.cid ? Number(S.cid) : null,
    }));
    if (!rows.length) sessionStorage.removeItem(ATT_STORE_KEY);
    else sessionStorage.setItem(ATT_STORE_KEY, JSON.stringify(rows.slice(-ATT_MAX_COUNT)));
  } catch {}
}

function restoreAttachmentQueue() {
  let rows = [];
  try { rows = JSON.parse(sessionStorage.getItem(ATT_STORE_KEY) || "[]"); } catch { rows = []; }
  try { sessionStorage.removeItem(ATT_STORE_KEY); } catch {}
  if (!Array.isArray(rows) || !rows.length) return;
  const cid = S.cid ? Number(S.cid) : null;
  if (rows.some((r) => (r.cid == null ? null : Number(r.cid)) !== cid)) return;
  for (const r of rows.slice(0, ATT_MAX_COUNT)) {
    if (!r || !Number(r.id)) continue;
    if ((S.attachments || []).some((f) => Number(f.id) === Number(r.id))) continue;
    const item = {
      _local: attLocalId(),
      _token: String(r.token || ""),
      _restored: true,
      id: Number(r.id),
      name: String(r.name || "附件"),
      size: Number(r.size) || 0,
      kind: String(r.kind || attGuessKind(r.name)),
      mime: "",
      chars: 0,
      parse_error: "",
      state: "pending",
      _progress: 100,
      _retryCount: 0,
    };
    S.attachments.push(item);
    pollAttachment(item, 200);
  }
  renderAttachments();
}

function updateItemFromServer(item, data) {
  if (!item || !data) return;
  item.id = Number(data.id) || item.id;
  item.name = data.name || item.name;
  item.mime = data.mime || item.mime;
  item.size = Number(data.size) || item.size;
  item.kind = data.kind || item.kind;
  item.chars = Number(data.chars) || 0;
  item.parse_error = String(data.parse_error || "");
  item.parse_ms = Number(data.parse_ms) || 0;
  item.can_retry = !!data.can_retry;
  item.upload_progress = 100;
  item._progress = 100;
  const state = String(data.parse_state || "");
  if (state === "pending" || state === "parsing" || state === "done" || state === "failed") {
    item.state = state;
  } else {
    item.state = "done";
  }
  item.sync_error = "";
  item._pollFails = 0;
  if (data.library && typeof data.library === "object") {
    item.library = data.library;
  }
}

function notifyLibraryImport(item) {
  const lib = item && item.library;
  if (!lib || lib.status !== "added" || item._libNotified) return;
  item._libNotified = true;
  S.libraryLoadedAt = 0;
  toast(`已同时加入个人资料库：${item.name}`);
}

function pollAttachment(item, delay = 0) {
  clearTimeout(item._pollTimer);
  const tick = async () => {
    if (!S.attachments.includes(item)) return;
    if (!item.id) return;
    try {
      const data = await api(`/api/chat/files/${item.id}/status`);
      if (!S.attachments.includes(item)) return;
      updateItemFromServer(item, data);
      renderAttachments();
      saveAttachmentsSession();
      notifyLibraryImport(item);
      const state = String(item.state || "");
      if (state === "pending" || state === "parsing") {
        const next = Math.max(700, Math.min(5000, Number(data.next_poll_ms) || 1200));
        pollAttachment(item, next);
      } else if (state === "done") {
        preferVisionModel();
      }
    } catch (e) {
      if (!S.attachments.includes(item)) return;
      const msg = String(e && e.message || "");
      if (/不存在|已清理|404/.test(msg)) {
        item.state = "failed";
        item.error = "附件已不存在，可能已被清理；请移除后重新添加";
        item.parse_error = item.error;
        renderAttachments();
        saveAttachmentsSession();
        return;
      }
      item._pollFails = (Number(item._pollFails) || 0) + 1;
      item.sync_error = item._pollFails >= 3
        ? "无法同步解析状态，请检查网络后点「重新解析」或刷新页面"
        : "解析状态同步暂时失败，正在重试…";
      renderAttachments();
      if (item._pollFails < 4) pollAttachment(item, 1500 * item._pollFails);
    }
  };
  item._pollTimer = setTimeout(tick, Math.max(0, delay));
  saveAttachmentsSession();
}

function cleanupAttachment(item) {
  if (!item) return;
  clearTimeout(item._pollTimer);
  try { if (item._xhr) item._xhr.abort(); } catch {}
  item._xhr = null;
  if (item._preview) {
    try { URL.revokeObjectURL(item._preview); } catch {}
    item._preview = "";
  }
}

function removeLocalItem(item) {
  cleanupAttachment(item);
  S.attachments = S.attachments.filter((f) => f !== item);
  saveAttachmentsSession();
  renderAttachments();
}

function attPumpUploads() {
  if (!S.user) return;
  while (ATT_ACTIVE_UPLOADS < ATT_UPLOAD_CONCURRENCY) {
    const next = (S.attachments || []).find((f) => String(f.state || "") === "queued" && f._file);
    if (!next) break;
    attUploadOne(next);
  }
  renderAttachments();
}

function attUploadOne(item) {
  if (!item || !item._file || String(item.state || "") !== "queued") return;
  ATT_ACTIVE_UPLOADS += 1;
  item.state = "uploading";
  item._progress = 0;
  item._loaded = 0;
  item.error = "";
  const seq = S.openedConversation;
  const xhr = new XMLHttpRequest();
  item._xhr = xhr;
  const started = Date.now();
  let lastLoaded = 0;
  let lastAt = started;
  xhr.open("POST", "/api/chat/files/queue");
  xhr.withCredentials = true;
  xhr.setRequestHeader("X-CSRF-Token", cookie("wb_csrf"));
  xhr.upload.onprogress = (ev) => {
    if (!S.attachments.includes(item)) return;
    item._loaded = Number(ev.loaded) || 0;
    item._progress = ev.lengthComputable && ev.total
      ? (item._loaded / Number(ev.total)) * 100
      : 0;
    const now = Date.now();
    if (now - lastAt > 300) {
      const rate = (item._loaded - lastLoaded) / Math.max(0.2, (now - lastAt) / 1000);
      item._rate = rate;
      lastLoaded = item._loaded;
      lastAt = now;
    }
    renderAttachments();
  };
  xhr.onerror = () => {
    ATT_ACTIVE_UPLOADS = Math.max(0, ATT_ACTIVE_UPLOADS - 1);
    item._xhr = null;
    if (!S.attachments.includes(item)) return;
    item.state = "failed";
    item.error = "网络中断，上传失败；可点「重新上传」继续（不会重复落盘）";
    item._progress = 0;
    renderAttachments();
    saveAttachmentsSession();
    attPumpUploads();
  };
  xhr.onabort = () => {
    ATT_ACTIVE_UPLOADS = Math.max(0, ATT_ACTIVE_UPLOADS - 1);
    item._xhr = null;
    if (!S.attachments.includes(item)) return;
    item.state = "failed";
    item.error = "上传已取消";
    renderAttachments();
    attPumpUploads();
  };
  xhr.onload = () => {
    ATT_ACTIVE_UPLOADS = Math.max(0, ATT_ACTIVE_UPLOADS - 1);
    item._xhr = null;
    let data = null;
    try { data = JSON.parse(xhr.responseText || "{}"); } catch {}
    if (xhr.status === 401) {
      if (S.attachments.includes(item)) {
        item.state = "failed";
        item.error = "登录已失效，请重新登录后重试";
        renderAttachments();
      }
      showAuth();
      ATT_ACTIVE_UPLOADS = 0;
      return;
    }
    if (xhr.status < 200 || xhr.status >= 300) {
      if (!S.attachments.includes(item)) return;
      item.state = "failed";
      item.error = errorText(data, `上传失败（${xhr.status}）`);
      item._progress = 0;
      renderAttachments();
      saveAttachmentsSession();
      attPumpUploads();
      return;
    }
    if (!data || !Number(data.id)) {
      if (!S.attachments.includes(item)) return;
      item.state = "failed";
      item.error = "上传响应缺少文件编号，请重试";
      renderAttachments();
      attPumpUploads();
      return;
    }
    if (seq !== S.openedConversation || !S.attachments.includes(item)) {
      // 上传返回时用户已切走：尊重后端删除规则，清掉这条未提交附件。
      fetch(`/api/chat/files/${data.id}/pending`, {
        method: "DELETE", credentials: "same-origin",
        headers: { "X-CSRF-Token": cookie("wb_csrf") },
      }).catch(() => {});
      attPumpUploads();
      return;
    }
    const waited = Math.max(1, Math.round((Date.now() - started) / 1000));
    item._progress = 100;
    item._uploadSeconds = waited;
    updateItemFromServer(item, data);
    item.error = "";
    renderAttachments();
    saveAttachmentsSession();
    notifyLibraryImport(item);
    if (item.state === "pending" || item.state === "parsing") pollAttachment(item, 700);
    else if (item.state === "failed") item.error = item.parse_error || "后端解析失败";
    else preferVisionModel();
    attPumpUploads();
  };
  const fd = new FormData();
  fd.append("file", item._file, item._file.name);
  fd.append("client_token", item._token);
  xhr.send(fd);
  renderAttachments();
}

async function uploadFiles(fileList) {
  const files = [...(fileList || [])];
  const input = $("#fileInput");
  const resetInput = () => { if (input) input.value = ""; };
  if (!files.length) return resetInput();
  if (!S.user) return showAuth();
  const room = Math.max(0, ATT_MAX_COUNT - S.attachments.length);
  if (!room) {
    toast(`一条消息最多带 ${ATT_MAX_COUNT} 个附件`);
    return resetInput();
  }
  const accepted = files.slice(0, room);
  if (files.length > room) toast(`本次只加入前 ${room} 个，单条消息最多 ${ATT_MAX_COUNT} 个附件`);
  for (const file of accepted) {
    const name = String(file.name || "未命名");
    const dup = (S.attachments || []).some((f) =>
      String(f.name || "") === name
      && Number(f.size || 0) === Number(file.size || 0)
      && Number(f._lastModified || 0) === Number(file.lastModified || 0)
      && String(f.state || "") !== "failed");
    if (dup) {
      toast(`《${name}》已经在附件队列里，未重复添加`);
      continue;
    }
    const item = {
      _local: attLocalId(),
      _token: attToken(),
      _file: file,
      _lastModified: Number(file.lastModified || 0),
      _progress: 0,
      _loaded: 0,
      _retryCount: 0,
      id: 0,
      name,
      size: Number(file.size) || 0,
      kind: attGuessKind(name),
      mime: String(file.type || ""),
      chars: 0,
      parse_error: "",
      state: "queued",
      _seq: S.openedConversation,
    };
    if (item.kind === "image") {
      try { item._preview = URL.createObjectURL(file); } catch {}
    }
    if (item.size > ATT_MAX_BYTES) {
      item.state = "failed";
      item.error = `文件超过 ${Math.round(ATT_MAX_BYTES / 1024 / 1024)}MB，请压缩后再上传`;
      item._oversize = true;
      item._file = null;
    }
    S.attachments.push(item);
  }
  renderAttachments();
  resetInput();
  attPumpUploads();
}

async function retryAttachment(localId) {
  const item = (S.attachments || []).find((f) => String(f._local) === String(localId));
  if (!item) return;
  if (attIsProcessing(item)) return toast("附件正在处理，请稍候");
  if (item._oversize) return toast(item.error || "文件过大，请压缩后再上传");
  item.error = "";
  item.parse_error = "";
  item.sync_error = "";
  item._pollFails = 0;
  if (item.id) {
    item.state = "pending";
    renderAttachments();
    try {
      const data = await api(`/api/chat/files/${item.id}/reparse`, { method: "POST", body: {} });
      if (!S.attachments.includes(item)) return;
      updateItemFromServer(item, data);
      renderAttachments();
      saveAttachmentsSession();
      if (item.state === "pending" || item.state === "parsing") pollAttachment(item, 700);
    } catch (e) {
      if (!S.attachments.includes(item)) return;
      item.state = "failed";
      item.error = `重新解析失败：${e.message || "请稍后再试"}`;
      renderAttachments();
    }
    return;
  }
  if (!item._file) return toast("本地文件已不可用，请移除后重新添加");
  item._retryCount = (Number(item._retryCount) || 0) + 1;
  item.state = "queued";
  item._progress = 0;
  renderAttachments();
  attPumpUploads();
  toast("已重新加入上传队列");
}

async function removeAttachment(localId) {
  const item = (S.attachments || []).find((f) => String(f._local) === String(localId));
  if (!item) return;
  const previous = String(item.state || "");
  if (item.state === "removing") return;
  if (!item.id) {
    cleanupAttachment(item);
    removeLocalItem(item);
    return;
  }
  item.state = "removing";
  renderAttachments();
  try {
    const res = await confirmDanger({
      operation: "chat.file.delete",
      target_id: String(item.id),
      toast: false,
    });
    if (!res.confirmed) {
      if (!S.attachments.includes(item)) return;
      item.state = previous || "done";
      item.error = "";
      renderAttachments();
      return;
    }
    removeLocalItem(item);
  } catch (e) {
    if (!S.attachments.includes(item)) return;
    if (Number(e && e.status) === 404) {
      removeLocalItem(item);
      return;
    }
    item.state = previous || "failed";
    item.error = `移除失败：${e.message || "请稍后再试"}`;
    renderAttachments();
    toast(item.error);
  }
}

async function clearPendingAttachments(removeRemote = true) {
  const items = (S.attachments || []).slice();
  const remoteIds = [];
  for (const item of items) {
    if (item.id) remoteIds.push(item.id);
    cleanupAttachment(item);
  }
  S.attachments = [];
  saveAttachmentsSession();
  renderAttachments();
  if (!removeRemote) return;
  await Promise.all(remoteIds.map((id) => fetch(`/api/chat/files/${id}/pending`, {
    method: "DELETE", credentials: "same-origin",
    headers: { "X-CSRF-Token": cookie("wb_csrf") },
  }).catch(() => {})));
}

function releaseSentAttachments() {
  for (const item of (S.attachments || [])) cleanupAttachment(item);
  S.attachments = [];
  saveAttachmentsSession();
}

function sendAttachmentsPayload() {
  return attachmentsReady().map((f) => f.id);
}
