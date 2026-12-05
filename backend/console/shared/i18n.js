/* 控制台 · 国际化（ES Module）
 * 目录由后端 /api/i18n/locales 提供，前端负责两件事：
 *  1. data-i18n / data-i18n-title 标注的静态文案按 key 换；
 *  2. 整页翻译：后端下发「中文原文 → 译文」词表（dict），按文本节点与
 *     title / placeholder / aria-label / alt 属性就地替换，并用 MutationObserver
 *     兜住后续动态渲染出来的中文，不用把几千处渲染代码逐一改成 t(key)。
 * 默认语言（简体中文）dict 为空表，这里整条链路不做任何事，零开销。
 */
import { api } from "./api.js";
import { $, esc } from "./dom.js";

const state = { locale: "", catalog: {}, locales: [], dict: {}, index: {}, applying: false, observer: null };

/* 代码、预排版和输入框里的内容不翻：翻了就破坏复制/编辑语义。 */
const SKIP_TAGS = new Set(["SCRIPT", "STYLE", "CODE", "PRE", "TEXTAREA", "NOSCRIPT"]);
const ATTRS = ["title", "placeholder", "aria-label", "alt"];
const NUM = /\d+(?:\.\d+)?/g;

/** 归一化键：数字折成 #、空白折成一个空格，和后端覆盖率脚本同口径。 */
function normKey(text) {
  return text.replace(NUM, "#").replace(/\s+/g, " ").trim();
}

function buildIndex() {
  const index = {};
  for (const [key, value] of Object.entries(state.dict)) {
    const norm = normKey(key);
    if (!(norm in index)) index[norm] = value;
  }
  state.index = index;
}

/** 取一条译文；缺键回落 fallback，再回落 key 本身。 */
export function t(key, fallback) {
  if (state.catalog[key] != null) return state.catalog[key];
  return fallback ?? key;
}

export function currentLocale() { return state.locale; }

/** 已加载的词条数，给自检/调试用。 */
export function dictSize() { return Object.keys(state.dict).length; }

function skipped(el) {
  for (let n = el; n && n.nodeType === 1; n = n.parentNode) {
    if (SKIP_TAGS.has(n.tagName)) return true;
    if (n.isContentEditable) return true;
  }
  return false;
}

function swap(text) {
  const key = text.trim();
  if (!key) return null;
  let hit = state.dict[key];
  if (hit == null) {
    // 计数、天数这类文案会变数字（已选 3 个 / 最近 30 天），按归一化键兜住，
    // 再把原文里的数字按顺序搬到译文里（"0 selected" → "5 selected"）。
    hit = state.index[normKey(key)];
    if (hit == null) return null;
    const src = key.match(NUM) || [];
    const dst = hit.match(NUM) || [];
    if (src.length && dst.length === src.length) {
      let i = 0;
      hit = hit.replace(NUM, () => src[i++]);
    }
  }
  if (hit === key) return null;
  // 保住原有的前后空白与缩进，避免把排版挤在一起
  const lead = text.slice(0, text.length - text.trimStart().length);
  const tail = text.slice(text.trimEnd().length);
  return lead + hit + tail;
}

function walkText(node) {
  const next = swap(node.nodeValue);
  if (next != null) node.nodeValue = next;
}

function walkAttrs(el) {
  for (const name of ATTRS) {
    const v = el.getAttribute && el.getAttribute(name);
    if (!v) continue;
    const hit = state.dict[v.trim()];
    if (hit != null && hit !== v) el.setAttribute(name, hit);
  }
}

/** 就地翻译一棵子树（含自身属性）。 */
function translateTree(root) {
  if (!root) return;
  if (!Object.keys(state.dict).length) return;
  if (root.nodeType === 3) {
    if (!skipped(root.parentNode)) walkText(root);
    return;
  }
  if (root.nodeType !== 1) return;
  if (skipped(root)) return;
  walkAttrs(root);
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT, {
    acceptNode: (n) => (n.nodeType === 1 && SKIP_TAGS.has(n.tagName)
      ? NodeFilter.FILTER_REJECT
      : NodeFilter.FILTER_ACCEPT),
  });
  const batch = [];
  while (walker.nextNode()) batch.push(walker.currentNode);
  for (const node of batch) {
    if (node.nodeType === 3) walkText(node);
    else walkAttrs(node);
  }
}

/** 动态节点：攒一帧再翻，避免表格批量渲染时每条都触发一次遍历。 */
function watch() {
  if (state.observer) state.observer.disconnect();
  if (!Object.keys(state.dict).length) return;
  let pending = [];
  let timer = 0;
  const flush = () => {
    timer = 0;
    if (state.applying) return;
    const batch = pending;
    pending = [];
    state.applying = true;
    try {
      for (const node of batch) {
        if (!node.isConnected) continue;
        translateTree(node);
      }
    } finally {
      state.applying = false;
    }
  };
  state.observer = new MutationObserver((records) => {
    if (state.applying) return;
    for (const r of records) {
      if (r.type === "characterData") pending.push(r.target);
      else if (r.type === "attributes") pending.push(r.target);
      else for (const n of r.addedNodes) pending.push(n);
    }
    if (pending.length && !timer) timer = setTimeout(flush, 30);
  });
  state.observer.observe(document.body, {
    childList: true, subtree: true, characterData: true,
    attributes: true, attributeFilter: ATTRS,
  });
}

function renderStatic() {
  document.querySelectorAll("[data-i18n]").forEach((el) => {
    const v = state.catalog[el.dataset.i18n];
    if (v != null) el.textContent = v;
  });
  document.querySelectorAll("[data-i18n-title]").forEach((el) => {
    const v = state.catalog[el.dataset.i18nTitle];
    if (v != null) el.title = v;
  });
}

function fillSelect() {
  const sel = $("localeSelect");
  if (!sel) return;
  sel.innerHTML = state.locales
    .map((l) => `<option value="${esc(l.code)}">${esc(l.label)}</option>`).join("");
  sel.value = state.locale;
  sel.onchange = () => { void setLocale(sel.value); };
}

/** 拉取目录并渲染；启动时调用一次。 */
export async function initI18n() {
  const d = await api("/api/i18n/locales");
  state.locale = d.current;
  state.catalog = d.catalog || {};
  state.locales = d.locales || [];
  state.dict = d.dict || {};
  buildIndex();
  document.documentElement.setAttribute("data-locale", state.locale);
  renderStatic();
  translateTree(document.body);
  watch();
  fillSelect();
}

/** 切换语言并持久化到后端；失败时还原下拉框。 */
export async function setLocale(code) {
  try {
    await api("/api/i18n/admin/locale", { method: "PATCH", body: { locale: code } });
    await initI18n();
  } catch (e) {
    fillSelect();
    throw e;
  }
}
