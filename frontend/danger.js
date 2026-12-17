/* T2 / UI-CONFIRM-DANGER: user-facing unified dangerous operation confirmation.
 * 所有展示信息来自服务端预览接口；执行必须带短期预览凭证和独立幂等标识。
 */
(function () {
  "use strict";

  const PREVIEW_TIMEOUT_MS = 12000;
  const EXECUTE_TIMEOUT_MS = 20000;
  const RESET_CODES = new Set([
    "danger_version_conflict",
    "danger_preview_expired",
    "danger_preview_stale",
    "danger_preview_invalid",
    "danger_target_missing",
  ]);
  let active = null;
  let sessionSeq = 0;

  function rid() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return window.crypto.randomUUID();
    }
    return "dg-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 12);
  }

  function apiErrorInfo(e) {
    const data = e && e.data;
    const code = (e && e.code) || (data && (data.code || (data.detail && data.detail.code))) || "";
    let message = (e && e.message) || "请求失败";
    if (data && typeof data.detail === "string" && data.detail) message = data.detail;
    if (data && data.detail && typeof data.detail === "object" && data.detail.message) {
      message = data.detail.message;
    }
    return { code, message, status: e && e.status };
  }

  async function callWithTimeout(path, opts, timeoutMs, controllerOut) {
    const ctrl = new AbortController();
    if (controllerOut) controllerOut.current = ctrl;
    let timedOut = false;
    const timer = setTimeout(() => {
      timedOut = true;
      try { ctrl.abort(); } catch (e) { /* ignore */ }
    }, timeoutMs);
    try {
      return await window.api(path, { ...opts, signal: ctrl.signal });
    } catch (e) {
      if (timedOut) {
        const err = new Error("请求超时，未执行确认操作");
        err.code = "timeout";
        err.timeout = true;
        throw err;
      }
      if (e && e.name === "AbortError") {
        const err = new Error("请求已取消");
        err.code = "aborted";
        throw err;
      }
      throw e;
    } finally {
      clearTimeout(timer);
      if (controllerOut && controllerOut.current === ctrl) controllerOut.current = null;
    }
  }

  function createModal() {
    const overlay = document.createElement("div");
    overlay.className = "dg-overlay";
    overlay.dataset.dangerOverlay = "1";
    overlay.innerHTML = `
      <div class="dg-modal" role="dialog" aria-modal="true"
           aria-labelledby="dgTitle" aria-describedby="dgDesc" tabindex="-1">
        <div class="dg-head">
          <div class="dg-head-main">
            <span class="dg-badge high" id="dgBadge">高风险操作</span>
            <h2 class="dg-title" id="dgTitle">危险操作确认</h2>
          </div>
          <button type="button" class="dg-close" id="dgClose" aria-label="取消并关闭">×</button>
        </div>
        <div class="dg-body">
          <div class="dg-loading" id="dgLoading" role="status">
            <span class="dg-spinner" aria-hidden="true"></span>
            <span id="dgLoadingText">正在向服务端获取操作预览…</span>
          </div>
          <div id="dgContent" hidden>
            <div class="dg-object">
              <b id="dgObjectName"></b>
              <span id="dgObjectMeta"></span>
            </div>
            <p class="dg-summary" id="dgDesc"></p>
            <ul class="dg-scope" id="dgScope"></ul>
            <div class="dg-warning" id="dgConsequence"></div>
            <label class="dg-check" id="dgAckWrap" hidden>
              <input type="checkbox" id="dgAck">
              <span>我已了解该操作的后果，确认继续且知晓操作不可撤销。</span>
            </label>
            <div class="dg-field" id="dgPhraseWrap" hidden>
              <label for="dgPhrase" id="dgPhraseLabel">请输入确认短语</label>
              <input type="text" id="dgPhrase" autocomplete="off" autocapitalize="off"
                     spellcheck="false">
            </div>
          </div>
          <div class="dg-notice dg-hidden" id="dgNotice"></div>
          <div class="dg-error dg-hidden" id="dgError" role="alert"></div>
          <div class="dg-status" id="dgStatus" role="status" aria-live="polite"></div>
        </div>
        <div class="dg-foot">
          <button type="button" class="dg-btn" id="dgCancel">取消</button>
          <button type="button" class="dg-btn primary" id="dgRetryPreview" hidden>重新获取预览</button>
          <button type="button" class="dg-btn" id="dgQuery" hidden>查询结果</button>
          <button type="button" class="dg-btn danger" id="dgConfirm" disabled>确认执行</button>
        </div>
      </div>`;
    document.body.appendChild(overlay);
    return {
      overlay,
      modal: overlay.querySelector(".dg-modal"),
      badge: overlay.querySelector("#dgBadge"),
      title: overlay.querySelector("#dgTitle"),
      closeX: overlay.querySelector("#dgClose"),
      loading: overlay.querySelector("#dgLoading"),
      loadingText: overlay.querySelector("#dgLoadingText"),
      content: overlay.querySelector("#dgContent"),
      objectName: overlay.querySelector("#dgObjectName"),
      objectMeta: overlay.querySelector("#dgObjectMeta"),
      desc: overlay.querySelector("#dgDesc"),
      scope: overlay.querySelector("#dgScope"),
      consequence: overlay.querySelector("#dgConsequence"),
      ackWrap: overlay.querySelector("#dgAckWrap"),
      ack: overlay.querySelector("#dgAck"),
      phraseWrap: overlay.querySelector("#dgPhraseWrap"),
      phraseLabel: overlay.querySelector("#dgPhraseLabel"),
      phrase: overlay.querySelector("#dgPhrase"),
      notice: overlay.querySelector("#dgNotice"),
      error: overlay.querySelector("#dgError"),
      status: overlay.querySelector("#dgStatus"),
      cancel: overlay.querySelector("#dgCancel"),
      retryPreview: overlay.querySelector("#dgRetryPreview"),
      query: overlay.querySelector("#dgQuery"),
      confirm: overlay.querySelector("#dgConfirm"),
    };
  }

  function closeActive(reason = "superseded") {
    if (active && typeof active.cancel === "function") {
      active.cancel({ reason });
    }
  }

  function confirmDanger(options) {
    const opts = options || {};
    if (!opts.operation || typeof opts.operation !== "string") {
      return Promise.resolve({ confirmed: false, error: "missing_operation" });
    }
    // 同一时间只允许一个确认流程，旧流程按取消处理，旧回调不会影响新弹窗
    if (active) closeActive("superseded");
    const session = ++sessionSeq;
    const opener = document.activeElement;
    const ui = createModal();
    const state = {
      phase: "loading", // loading | ready | submitting | error
      preview: null,
      previewId: "",
      idemKey: "",
      confirmText: "",
      closed: false,
      controller: { current: null },
      cancelSent: false,
      lastResultStatus: "",
    };
    let resolvePromise;
    const promise = new Promise((resolve) => { resolvePromise = resolve; });

    function stillAlive() {
      return !state.closed && session === sessionSeq;
    }

    function showError(message, code) {
      ui.error.textContent = message || "操作失败";
      ui.error.classList.remove("dg-hidden");
      ui.error.dataset.code = code || "";
    }

    function clearError() {
      ui.error.textContent = "";
      ui.error.classList.add("dg-hidden");
      delete ui.error.dataset.code;
    }

    function showNotice(text) {
      if (!text) { ui.notice.classList.add("dg-hidden"); ui.notice.textContent = ""; return; }
      ui.notice.textContent = text;
      ui.notice.classList.remove("dg-hidden");
    }

    function setStatus(text) {
      ui.status.textContent = text || "";
    }

    function updateConfirmEnabled() {
      if (state.phase !== "ready" || !state.preview) {
        ui.confirm.disabled = true;
        return;
      }
      const p = state.preview;
      if (p.confirm_mode === "phrase") {
        ui.confirm.disabled = ui.phrase.value.trim() !== (p.confirm_phrase || "");
      } else {
        ui.confirm.disabled = !ui.ack.checked;
      }
    }

    function focusable() {
      return Array.from(ui.modal.querySelectorAll(
        'button:not([disabled]):not([hidden]), input:not([disabled]), [href], select, textarea'
      )).filter((el) => !el.closest("[hidden]") && el.offsetParent !== null);
    }

    function returnFocus() {
      try {
        if (opener && typeof opener.focus === "function" && document.contains(opener)) {
          opener.focus({ preventScroll: true });
        }
      } catch (e) { /* ignore */ }
    }

    function sendCancelBeacon() {
      if (state.cancelSent || !state.previewId || !state.preview) return;
      if (state.previewId && state.phase === "ready") {
        state.cancelSent = true;
        // 取消防护：不等待响应，不影响弹窗关闭
        try {
          window.api("/api/danger/cancel", {
            method: "POST",
            body: { preview_id: state.previewId },
            noAuth: true,
          }).catch(() => {});
        } catch (e) { /* ignore */ }
      }
    }

    function finish(result, cancelServer) {
      if (state.closed) return;
      state.closed = true;
      document.removeEventListener("keydown", onKeyDown, true);
      window.removeEventListener("hashchange", onPageSwitch);
      window.removeEventListener("popstate", onPageSwitch);
      if (state.controller.current) {
        try { state.controller.current.abort(); } catch (e) { /* ignore */ }
        state.controller.current = null;
      }
      if (cancelServer) sendCancelBeacon();
      ui.overlay.remove();
      if (active && active.session === session) active = null;
      returnFocus();
      if (resolvePromise) resolvePromise(result || { confirmed: false, cancelled: true });
    }

    function cancelFlow(reason = "user") {
      const serverCancel = state.phase === "ready";
      finish({ confirmed: false, cancelled: true, reason }, serverCancel);
    }

    function onPageSwitch() {
      if (!state.closed && state.phase !== "submitting") cancelFlow("page_switch");
    }

    function onKeyDown(ev) {
      if (!stillAlive()) return;
      if (ev.key === "Escape") {
        ev.preventDefault();
        if (state.phase !== "submitting") cancelFlow("escape");
        return;
      }
      if (ev.key === "Tab") {
        const list = focusable();
        if (!list.length) { ev.preventDefault(); ui.modal.focus(); return; }
        const first = list[0];
        const last = list[list.length - 1];
        if (ev.shiftKey && (document.activeElement === first || document.activeElement === ui.modal)) {
          ev.preventDefault();
          last.focus();
        } else if (!ev.shiftKey && document.activeElement === last) {
          ev.preventDefault();
          first.focus();
        }
        return;
      }
      // 不使用全局 Enter 直接确认；Enter 仅在焦点位于按钮/输入框时按浏览器默认行为处理
    }

    function resetToPreview() {
      if (state.closed) return;
      if (state.phase === "submitting") return;
      clearError();
      showNotice("");
      setStatus("");
      state.phase = "loading";
      state.preview = null;
      state.previewId = "";
      state.idemKey = rid();
      state.confirmText = "";
      ui.content.classList.add("dg-hidden");
      ui.content.hidden = true;
      ui.loading.hidden = false;
      ui.loading.classList.remove("dg-hidden");
      ui.retryPreview.hidden = true;
      ui.query.hidden = true;
      ui.confirm.disabled = true;
      ui.cancel.disabled = false;
      ui.cancel.textContent = "取消";
      ui.modal.setAttribute("aria-busy", "true");
      ui.phrase.value = "";
      ui.ack.checked = false;
      requestPreview();
    }

    async function requestPreview() {
      const sid = session;
      state.phase = "loading";
      ui.loadingText.textContent = "正在向服务端获取操作预览…";
      ui.modal.setAttribute("aria-busy", "true");
      try {
        const data = await callWithTimeout("/api/danger/preview", {
          method: "POST",
          body: {
            operation: opts.operation,
            target_id: opts.target_id == null ? "" : String(opts.target_id),
            payload: opts.payload || {},
          },
        }, PREVIEW_TIMEOUT_MS, state.controller);
        if (!stillAlive() || sid !== session) return;
        state.preview = data;
        state.previewId = data.preview_id || "";
        state.phase = "ready";
        state.cancelSent = false;
        renderPreview(data);
        ui.modal.setAttribute("aria-busy", "false");
        // 安全默认：取消按钮优先获得焦点，不能默认聚焦确认按钮
        ui.cancel.focus({ preventScroll: true });
      } catch (e) {
        if (!stillAlive()) return;
        if (e && (e.code === "aborted" || e.name === "AbortError")) return;
        state.phase = "error";
        ui.loading.hidden = true;
        ui.content.classList.add("dg-hidden");
        ui.content.hidden = true;
        ui.modal.setAttribute("aria-busy", "false");
        const info = apiErrorInfo(e);
        if (info.code === "timeout") {
          showError("获取服务端预览超时，未执行任何操作。可重试或取消。", "timeout");
        } else {
          showError(info.message || "获取预览失败，未执行任何操作", info.code);
        }
        ui.retryPreview.hidden = false;
        ui.confirm.disabled = true;
        ui.cancel.disabled = false;
        ui.cancel.focus({ preventScroll: true });
      }
    }

    function renderPreview(p) {
      ui.loading.hidden = true;
      ui.loading.classList.add("dg-hidden");
      ui.content.classList.remove("dg-hidden");
      ui.content.hidden = false;
      ui.retryPreview.hidden = true;
      ui.query.hidden = true;
      const high = p.risk === "high";
      ui.badge.className = `dg-badge ${high ? "high" : "medium"}`;
      ui.badge.textContent = high ? "高风险操作" : "需要确认";
      ui.title.textContent = p.title || opts.operation;
      ui.objectName.textContent = p.object_name || "未命名对象";
      const meta = [];
      if (p.impact_count) meta.push(`影响数量：${p.impact_count}`);
      if (p.ttl_seconds) meta.push(`预览 ${p.ttl_seconds} 秒内有效`);
      ui.objectMeta.textContent = meta.join(" · ");
      ui.desc.textContent = p.summary || "请确认是否继续该操作。";
      ui.scope.innerHTML = "";
      (p.impact_scope || []).forEach((line) => {
        const li = document.createElement("li");
        li.textContent = String(line);
        ui.scope.appendChild(li);
      });
      ui.scope.hidden = !(p.impact_scope && p.impact_scope.length);
      ui.consequence.textContent = p.irreversible_consequence || "该操作可能无法撤销。";
      ui.consequence.classList.remove("dg-hidden");
      if (p.confirm_mode === "phrase") {
        ui.ackWrap.hidden = true;
        ui.phraseWrap.hidden = false;
        ui.phraseLabel.textContent = p.confirm_hint || `请输入确认短语「${p.confirm_phrase || ""}」`;
        ui.phrase.value = "";
        ui.phrase.placeholder = p.confirm_phrase || "";
        ui.phrase.oninput = () => {
          updateConfirmEnabled();
          clearError();
          setStatus(ui.phrase.value.trim() === (p.confirm_phrase || "")
            ? "确认短语已匹配，请点击确认执行" : "");
        };
      } else {
        ui.phraseWrap.hidden = true;
        ui.ackWrap.hidden = false;
        ui.ack.checked = false;
        ui.ack.onchange = () => { updateConfirmEnabled(); clearError(); };
      }
      updateConfirmEnabled();
      setStatus("请核对以上信息；取消不会产生任何修改。");
    }

    async function executeFlow() {
      if (state.phase !== "ready" || !state.preview) return;
      const p = state.preview;
      if (p.confirm_mode === "phrase" && ui.phrase.value.trim() !== (p.confirm_phrase || "")) {
        showError("确认短语不匹配，请按提示输入。", "danger_confirm_mismatch");
        return;
      }
      if (p.confirm_mode !== "phrase" && !ui.ack.checked) {
        showError("请先勾选确认项。", "danger_confirmation_required");
        return;
      }
      if (!state.idemKey) state.idemKey = rid();
      state.phase = "submitting";
      clearError();
      ui.modal.setAttribute("aria-busy", "true");
      ui.confirm.disabled = true;
      ui.cancel.disabled = true;
      ui.retryPreview.hidden = true;
      ui.query.hidden = true;
      ui.phrase.disabled = true;
      ui.ack.disabled = true;
      ui.cancel.textContent = "请稍候…";
      setStatus("正在提交确认并等待服务端执行…");
      const confirmText = p.confirm_mode === "phrase" ? ui.phrase.value.trim() : "ack";
      const sid = session;
      try {
        const res = await callWithTimeout("/api/danger/execute", {
          method: "POST",
          body: {
            preview_id: state.previewId,
            idempotency_key: state.idemKey,
            confirm_text: confirmText,
          },
        }, EXECUTE_TIMEOUT_MS, state.controller);
        if (!stillAlive() || sid !== session) return;
        finish({ confirmed: true, result: res, replayed: !!res.replayed, operation: p.operation }, false);
        if (typeof window.toast === "function" && opts.toast !== false) {
          if (res.audit_warning) {
            window.toast(opts.successMessage || res.audit_warning, 3600);
          } else {
            window.toast(opts.successMessage || (res.replayed ? "操作已完成（重复提交已安全拦截）" : "操作已完成"));
          }
        }
      } catch (e) {
        if (!stillAlive() || sid !== session) return;
        if (e && e.code === "aborted") return;
        const info = apiErrorInfo(e);
        state.phase = "error";
        ui.modal.setAttribute("aria-busy", "false");
        setStatus("");
        ui.cancel.disabled = false;
        ui.cancel.textContent = "取消";
        ui.phrase.disabled = false;
        ui.ack.disabled = false;
        if (info.code === "timeout") {
          showError("执行请求超时，服务端可能仍在处理。可查询结果，或用同一幂等标识安全重试；不会自动重复执行。", "timeout");
          ui.query.hidden = false;
          ui.confirm.disabled = false;
          ui.confirm.textContent = "安全重试";
          state.phase = "ready";
        } else if (info.code === "danger_in_progress") {
          showError("操作正在服务端执行中，请查询结果；不会重复执行。", info.code);
          ui.query.hidden = false;
          ui.confirm.disabled = true;
        } else if (RESET_CODES.has(info.code)) {
          showError((info.message || "对象已变化或预览已失效") + "。请重新获取服务端预览后再确认。", info.code);
          ui.retryPreview.hidden = false;
          ui.confirm.disabled = true;
        } else {
          showError(info.message || "执行失败", info.code);
          // 确认短语错误/普通校验失败可原地重试；权限或对象错误需要重新预览
          if (info.code === "danger_confirm_mismatch" || info.code === "danger_confirmation_required") {
            state.phase = "ready";
            updateConfirmEnabled();
          } else {
            ui.confirm.disabled = true;
          }
        }
        if (!ui.confirm.disabled && state.phase === "ready") {
          ui.confirm.textContent = "确认执行";
        }
      }
    }

    async function queryResultFlow() {
      if (!state.previewId || state.phase === "submitting") return;
      clearError();
      ui.query.disabled = true;
      ui.query.textContent = "查询中…";
      try {
        const r = await callWithTimeout(
          `/api/danger/result/${encodeURIComponent(state.previewId)}`, { method: "GET" },
          10000, state.controller);
        if (!stillAlive()) return;
        state.lastResultStatus = r.status || "";
        if (r.status === "succeeded") {
          const result = r.result || {};
          finish({ confirmed: true, result: { ...result, ok: true }, replayed: true,
                   operation: state.preview && state.preview.operation }, false);
          if (typeof window.toast === "function" && opts.toast !== false) {
            window.toast(opts.successMessage || "操作已完成");
          }
          return;
        }
        if (r.status === "failed") {
          showError(`执行未成功：${r.error_message || r.error_code || "未知错误"}。请重新获取预览后再试。`, r.error_code || "failed");
          ui.retryPreview.hidden = false;
          ui.confirm.disabled = true;
        } else if (r.status === "executing") {
          showError("服务端仍在执行，请稍候再次查询结果。", "danger_in_progress");
          ui.query.hidden = false;
        } else {
          showError("该确认尚未执行或已失效，请重新获取预览。", r.status || "danger_preview_stale");
          ui.retryPreview.hidden = false;
          ui.confirm.disabled = true;
        }
      } catch (e) {
        if (!stillAlive()) return;
        const info = apiErrorInfo(e);
        showError(info.message || "查询结果失败", info.code);
      } finally {
        ui.query.disabled = false;
        ui.query.textContent = "查询结果";
      }
    }

    function cancelAndClose() {
      if (state.phase === "submitting") return;
      cancelFlow("user");
    }

    ui.cancel.addEventListener("click", cancelAndClose);
    ui.closeX.addEventListener("click", cancelAndClose);
    ui.confirm.addEventListener("click", () => {
      if (state.phase === "ready") executeFlow();
    });
    ui.retryPreview.addEventListener("click", resetToPreview);
    ui.query.addEventListener("click", queryResultFlow);
    ui.overlay.addEventListener("mousedown", (ev) => {
      if (ev.target === ui.overlay && state.phase !== "submitting") cancelFlow("backdrop");
    });
    document.addEventListener("keydown", onKeyDown, true);
    window.addEventListener("hashchange", onPageSwitch);
    window.addEventListener("popstate", onPageSwitch);

    active = { session, cancel: (arg) => cancelFlow((arg && arg.reason) || "superseded") };
    state.phase = "loading";
    state.idemKey = rid();
    ui.modal.focus({ preventScroll: true });
    requestPreview();
    return promise;
  }

  window.ConfirmDanger = {
    open: confirmDanger,
    confirm: confirmDanger,
    closeActive,
    isOpen: () => !!active,
  };
  window.confirmDanger = confirmDanger;
})();