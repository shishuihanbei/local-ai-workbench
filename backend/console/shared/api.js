/* 控制台 · 请求层（ES Module）
 * 抽出来的目的：以后换 Vite/打包、换鉴权方式（token → cookie/CSRF）只改这一处。
 * 兼容期由 shared/bridge.js 挂回 window.api / window.token 等老名字，
 * 现有 IIFE 面板脚本一行都不用改。
 */
export const TOKEN_KEY = "wb_token";

export function token() {
  try { return localStorage.getItem(TOKEN_KEY) || ""; } catch (e) { return ""; }
}

/** 读 cookie（用户端登录后浏览器自带 wb_session / wb_csrf，控制台复用同一个会话，不再要求二次登录） */
export function cookieValue(name) {
  try {
    const hit = document.cookie.split(";").map((s) => s.trim())
      .find((s) => s.startsWith(name + "="));
    return hit ? decodeURIComponent(hit.slice(name.length + 1)) : "";
  } catch (e) { return ""; }
}

/** 把后端错误体转成一句可读文案：字符串、校验数组、结构化 detail 都支持。 */
export function errorMessage(d, fallback = "请求失败") {
  if (!d) return fallback;
  if (typeof d === "string") return d;
  if (Array.isArray(d.detail)) return d.detail.map((x) => x.msg || String(x)).join("；");
  if (d.detail && typeof d.detail === "object") return String(d.detail.message || d.detail.code || fallback);
  if (d.detail) return String(d.detail);
  if (d.message) return String(d.message);
  return fallback;
}

export async function api(path, opts = {}) {  const o = { ...opts, headers: { ...(opts.headers || {}) }, credentials: "same-origin" };
  if (o.body && typeof o.body === "string") {
    o.headers["Content-Type"] = "application/json";
  } else if (o.body && typeof o.body === "object"
             && !(o.body instanceof FormData) && !(o.body instanceof Blob)
             && !(o.body instanceof URLSearchParams)) {
    // fetch 不会自动序列化普通对象，直接传对象会变成 "[object Object]"，
    // 后端因此报 “Input should be a valid dictionary...”。
    o.body = JSON.stringify(o.body);
    o.headers["Content-Type"] = "application/json";
  }
  const tk = token();
  if (tk) o.headers["Authorization"] = "Bearer " + tk;
  else {
    const csrf = cookieValue("wb_csrf");
    if (csrf && (o.method || "GET").toUpperCase() !== "GET") o.headers["X-CSRF-Token"] = csrf;
  }
  const r = await fetch(path, o);
  if (r.status === 401) {
    try { localStorage.removeItem(TOKEN_KEY); } catch (e) { /* 隐私模式忽略 */ }
    if (typeof window !== "undefined") {
      if (window.S) window.S.cookieSession = false;
      if (typeof window.showLogin === "function") window.showLogin();
    }
    throw new Error("未登录");
  }
  const ct = r.headers.get("content-type") || "";
  const d = ct.includes("json") ? await r.json() : await r.text();
  if (!r.ok) {
    const e = new Error(errorMessage(d));
    e.status = r.status;
    e.code = (d && d.code) || "";
    e.data = d;
    throw e;
  }
  return d;
}

/** 下载接口：证书/zip 这类二进制不能走 api()，否则会被当文本读坏。 */
export async function apiBlob(path, opts = {}) {
  const o = { ...opts, headers: { ...(opts.headers || {}) }, credentials: "same-origin" };
  if (o.body && typeof o.body === "object" && !(o.body instanceof FormData)
      && !(o.body instanceof Blob) && !(o.body instanceof URLSearchParams)) {
    o.body = JSON.stringify(o.body);
    o.headers["Content-Type"] = "application/json";
  }
  const tk = token();
  if (tk) o.headers["Authorization"] = "Bearer " + tk;
  else {
    const csrf = cookieValue("wb_csrf");
    if (csrf && (o.method || "GET").toUpperCase() !== "GET") o.headers["X-CSRF-Token"] = csrf;
  }
  const r = await fetch(path, o);
  if (!r.ok) {
    const ct = r.headers.get("content-type") || "";
    let d = null;
    try { d = ct.includes("json") ? await r.json() : await r.text(); } catch (e) { d = null; }
    throw new Error(errorMessage(d, `下载失败（HTTP ${r.status}）`));
  }
  const cd = r.headers.get("content-disposition") || "";
  const hit = /filename=\"?([^\";]+)\"?/i.exec(cd);
  return { blob: await r.blob(), filename: hit ? hit[1] : "download.bin" };
}

/** 带查询参数的 GET，少写一层 encodeURIComponent */
export function getJSON(path, params = {}) {
  const qs = new URLSearchParams();
  Object.entries(params).forEach(([k, v]) => {
    if (v !== undefined && v !== null && v !== "") qs.set(k, String(v));
  });
  const q = qs.toString();
  return api(q ? `${path}${path.includes("?") ? "&" : "?"}${q}` : path);
}
