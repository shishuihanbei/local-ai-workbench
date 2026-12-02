/* 控制台 · 国际化骨架（ES Module）
 * 目录由后端 /api/i18n/locales 提供，前端只负责渲染静态占位与切换语言。
 * 骨架阶段：已用 data-i18n 标注的静态文案随语言切换；面板里动态拼出的
 * 中文文案后续逐页迁到 t(key)，不在本批一次性重写。
 */
import { api } from "./api.js";
import { $, esc } from "./dom.js";

const state = { locale: "", catalog: {}, locales: [] };

/** 取一条译文；缺键回落 fallback，再回落 key 本身。 */
export function t(key, fallback) {
  if (state.catalog[key] != null) return state.catalog[key];
  return fallback ?? key;
}

export function currentLocale() { return state.locale; }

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
  renderStatic();
  fillSelect();
  document.documentElement.setAttribute("data-locale", state.locale);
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
