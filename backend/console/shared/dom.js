/* 控制台 · 共享 DOM 小工具（ES Module）
 * 这些函数原先散落在 core.js 里，抽成模块后由 shared/bridge.js 挂回 window，
 * 兼容期内的 IIFE 脚本仍按老名字（$ / esc / uiToast / confirmInline / gb / mb）调用。
 */
export const $ = (id) => document.getElementById(id);

export function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

let _toastTimer = null;
export function uiToast(text, kind = "info") {
  let el = $("uiToast");
  if (!el) {
    el = document.createElement("div");
    el.id = "uiToast";
    el.setAttribute("role", "status");
    document.body.appendChild(el);
  }
  el.textContent = text;
  el.className = `ui-toast ${kind}`;
  el.hidden = false;
  clearTimeout(_toastTimer);
  _toastTimer = setTimeout(() => { el.hidden = true; }, kind === "bad" ? 4200 : 2600);
}

export function confirmInline(message, okText = "确认") {
  return new Promise((resolve) => {
    const old = $("inlineConfirm");
    if (old) old.remove();
    const bar = document.createElement("div");
    bar.id = "inlineConfirm";
    bar.className = "inline-confirm";
    const text = document.createElement("span");
    text.textContent = message;
    const cancel = document.createElement("button");
    cancel.type = "button";
    cancel.className = "btn";
    cancel.textContent = "取消";
    const ok = document.createElement("button");
    ok.type = "button";
    ok.className = "btn danger";
    ok.textContent = okText;
    const close = (value) => {
      document.removeEventListener("keydown", onKey, true);
      bar.remove();
      resolve(value);
    };
    const onKey = (ev) => {
      if (ev.key === "Escape") { ev.preventDefault(); close(false); }
      if (ev.key === "Enter") { ev.preventDefault(); close(true); }
    };
    cancel.addEventListener("click", () => close(false));
    ok.addEventListener("click", () => close(true));
    bar.append(text, cancel, ok);
    document.body.appendChild(bar);
    document.addEventListener("keydown", onKey, true);
    ok.focus();
  });
}

export function gb(n) { return (Number(n || 0)).toFixed(1) + " GB"; }
export function mb(n) { return (Number(n || 0) / 2 ** 20).toFixed(0) + " MB"; }
