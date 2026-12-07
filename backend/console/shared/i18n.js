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

const state = {
  locale: "", catalog: {}, locales: [], dict: {}, index: {}, tpl: [], tplBuckets: new Map(),
  parts: [], applying: false, observer: null,
};

/* 代码、预排版和输入框里的内容不翻：翻了就破坏复制/编辑语义。 */
const SKIP_TAGS = new Set(["SCRIPT", "STYLE", "CODE", "PRE", "TEXTAREA", "NOSCRIPT"]);
const ATTRS = ["title", "placeholder", "aria-label", "alt"];
const NUM = /\d+(?:\.\d+)?/g;
const CJK = /[\u4e00-\u9fa5]/;
/* 用户自己写的内容所在容器：只认整句精确命中，片段层不许动里面的字。 */
const USER_DATA = ".req-conv-title,.msg-text,.bubble,.conv-title,.file-name,.prompt-text,.agent-desc";

function inUserData(el) {
  return !!(el && el.closest && el.closest(USER_DATA));
}

/** 正则元字符转义：模板的字面量段要当纯文本匹配。 */
function escRe(s) { return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"); }

/**
 * 编译拼接文案模板：「已选 {} 个」→ /^已选 (.+?) 个$/。
 * 按字面量总长降序，锚点越长的模式越具体，先试它。
 * 没有字面量前缀（以 {} 开头）的兜底模式单独放一组，最后试。
 */
function compileTemplates(table) {
  const list = [];
  for (const [key, value] of Object.entries(table || {})) {
    const parts = key.split("{}");
    if (parts.length < 2) continue;
    let rx;
    try {
      rx = new RegExp(`^${parts.map(escRe).join("(.+?)")}$`, "s");
    } catch { continue; }
    list.push({ rx, value, weight: parts.join("").length, lead: parts[0].slice(0, 1) });
  }
  list.sort((a, b) => b.weight - a.weight);
  state.tpl = list;
  const buckets = new Map();
  for (const item of list) {
    if (!buckets.has(item.lead)) buckets.set(item.lead, []);
    buckets.get(item.lead).push(item);
  }
  state.tplBuckets = buckets;
}

/** 只查整句与数字归一键（不递归模板），给模板里的「参数」补译用。 */
function lookupExact(text) {
  const key = String(text == null ? "" : text).trim();
  if (!key) return null;
  let hit = state.dict[key];
  if (hit == null) {
    hit = state.index[normKey(key)];
    if (hit != null) {
      const src = key.match(NUM) || [];
      const dst = hit.match(NUM) || [];
      if (src.length && dst.length !== src.length) hit = null;
      else if (src.length) { let i = 0; hit = hit.replace(NUM, () => src[i++]); }
    }
  }
  return hit == null || hit === key ? null : hit;
}

/** 一条模板命中后，把原文里的片段按顺序塞回译文。 */
function applyTpl(item, key) {
  const m = item.rx.exec(key);
  if (!m || m.length < 2) return null;
  const value = item.value;
  const chunks = value.split("{}");
  if (chunks.length - 1 !== m.length - 1) return null;
  let out = chunks[0];
  for (let i = 1; i < m.length; i++) {
    // 模板里的参数本身可能是中文界面词（「当前页面：概览 · …」），先单独译一次
    out += (CJK.test(m[i]) ? lookupExact(m[i]) ?? m[i] : m[i]) + chunks[i];
  }
  return out === key ? null : out;
}

function matchTpl(key) {
  if (!state.tpl.length || !CJK.test(key) || key.length > 240) return null;
  const first = state.tplBuckets.get(key.slice(0, 1));
  if (first) {
    for (const item of first) {
      const hit = applyTpl(item, key);
      if (hit != null) return hit;
    }
  }
  const rest = state.tplBuckets.get("");
  if (rest) {
    for (const item of rest) {
      const hit = applyTpl(item, key);
      if (hit != null) return hit;
    }
  }
  return null;
}

/** 片段词表：把「独显」「运行中」这类小标签编译成按最长优先替换的正则。# 是数字位。 */
function compileParts(table) {
  const list = [];
  for (const [key, value] of Object.entries(table || {})) {
    if (!key) continue;
    const chunks = key.split("#");
    if (chunks.length - 1 !== (value.split("#").length - 1)) continue;
    let rx;
    try {
      rx = new RegExp(chunks.map(escRe).join("(\\d+(?:\\.\\d+)?)"), "g");
    } catch { continue; }
    list.push({ rx, key, value, weight: key.length });
  }
  list.sort((a, b) => b.weight - a.weight);
  state.parts = list;
}

/**
 * 整句查不到时的最后一招：按片段替换。
 * 只有「替换后中文字符确实变少」才采用，避免把用户自己的文字改得面目全非。
 */
function applyParts(text) {
  if (!state.parts.length || !CJK.test(text) || text.length > 400) return null;
  const before = (text.match(/[\u4e00-\u9fa5]/g) || []).length;
  let out = text;
  for (const item of state.parts) {
    if (!item.rx.test(out)) { item.rx.lastIndex = 0; continue; }
    item.rx.lastIndex = 0;
    out = out.replace(item.rx, (...args) => {
      const nums = args.slice(1, -2);
      const glued = item.value.split("#");
      let res = glued[0];
      for (let i = 0; i < nums.length; i++) res += nums[i] + (glued[i + 1] ?? "");
      return res;
    });
  }
  if (out === text) return null;
  const after = (out.match(/[\u4e00-\u9fa5]/g) || []).length;
  if (after >= before) return null;
  return out;
}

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

function swap(text, exactOnly) {
  const key = text.trim();
  if (!key) return null;
  let hit = state.dict[key];
  if (hit == null) {
    // 计数、天数这类文案会变数字（已选 3 个 / 最近 30 天），按归一化键兜住，
    // 再把原文里的数字按顺序搬到译文里（"0 selected" → "5 selected"）。
    hit = state.index[normKey(key)];
    if (hit != null) {
      const src = key.match(NUM) || [];
      const dst = hit.match(NUM) || [];
      if (src.length && dst.length === src.length) {
        let i = 0;
        hit = hit.replace(NUM, () => src[i++]);
      }
    }
  }
  // 用户自己写的内容（会话标题、提问、文件名）到此为止：
  // 只认整句命中，不让模板层和片段层去改里面的字。
  // 模板层：值会变的拼接文案（已选 3 个 / 耗时 128 ms）只能按模式匹配。
  if (hit == null && !exactOnly) hit = matchTpl(key);
  // 片段层：英文中间夹着中文小标签的拼接串（GTX 650 ×2 · 独显 · 984MB）。
  if (hit == null && !exactOnly) hit = applyParts(key);
  if (hit == null || hit === key) return null;
  // 保住原有的前后空白与缩进，避免把排版挤在一起
  const lead = text.slice(0, text.length - text.trimStart().length);
  const tail = text.slice(text.trimEnd().length);
  return lead + hit + tail;
}

/** 渲染代码里拼装文案时用：翻一个字符串，翻不到原样返回。 */
export function translate(text) {
  const raw = String(text == null ? "" : text);
  const key = raw.trim();
  if (!key) return raw;
  const hit = swap(key);
  return hit == null ? key : hit;
}

/** 兼容桥：老代码与内联脚本可以直接 window.WB_T("…")。 */
window.WB_T = translate;

function walkText(node) {
  const next = swap(node.nodeValue, inUserData(node.parentNode));
  if (next != null) node.nodeValue = next;
}

function walkAttrs(el) {
  const exactOnly = inUserData(el);
  for (const name of ATTRS) {
    const v = el.getAttribute && el.getAttribute(name);
    if (!v) continue;
    const next = swap(v, exactOnly);
    if (next != null) el.setAttribute(name, next);
  }
}

/** 有没有装词表：默认语言下 dict 与 tpl 都是空的，整条链路直接跳过。 */
function active() {
  return Object.keys(state.dict).length > 0 || state.tpl.length > 0 || state.parts.length > 0;
}

/** 就地翻译一棵子树（含自身属性）。 */
function translateTree(root) {
  if (!root) return;
  if (!active()) return;
  if (root.nodeType === 3) {
    if (!skipped(root.parentNode)) walkText(root);
    return;
  }
  if (root.nodeType !== 1) return;
  // TEXTAREA 的正文是用户输入，必须跳过；但它的 placeholder 仍然是界面文案，
  // 所以属性先翻，再决定要不要继续走进子树。
  walkAttrs(root);
  if (skipped(root)) return;
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT, {
    acceptNode: (n) => {
      if (n.nodeType !== 1) return NodeFilter.FILTER_ACCEPT;
      // TEXTAREA 要进来翻 placeholder；它的正文由 walkText 的 skipped() 挡住。
      if (n.tagName === "TEXTAREA") return NodeFilter.FILTER_ACCEPT;
      return SKIP_TAGS.has(n.tagName) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT;
    },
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
  if (!active()) return;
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
  compileTemplates(d.tpl || {});
  compileParts(d.parts || {});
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
  } catch (e) {
    fillSelect();
    throw e;
  }
  // 整页翻译是「中文原文 → 译文」的单向替换，切回中文时原句已经找不回来了，
  // 所以换语言后整页重载，保证任何方向切换都不会留下半中半英。
  location.reload();
}
