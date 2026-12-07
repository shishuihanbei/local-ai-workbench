/* 控制台 · 文案（只有简体中文）
 *
 * 这个模块以前是「整页翻译」引擎：拉英文词表，按中文原文替换文本节点，
 * 再逐节点兜住动态渲染。现在界面只有中文，词表、语言下拉、逐节点替换全部下线，
 * 只保留导出名做直通——
 * 几百处渲染代码都写着 `tr(...)` / `translate(...)`，保留直通比挨个改调用点安全。
 *
 * 约定：这里不做任何文本替换，传什么返回什么；想改文案就改源码里的中文。
 */

/** 直通：原样返回，未传入时返回空串（调用点常拼模板，别返回 "null"）。 */
export function translate(text) {
  return text == null ? "" : String(text);
}

/** 取一条文案；没有词表，直接给 fallback，再回落 key 本身。 */
export function t(key, fallback) {
  return fallback ?? key;
}

/** 界面语言固定简体中文。 */
export function currentLocale() { return "zh-CN"; }

/** 词条数：没有词表，恒为 0。 */
export function dictSize() { return 0; }

/** 启动时标一下语言，供 CSS 或调试查看；不再发请求、不挂观察器。 */
export async function initI18n() {
  document.documentElement.setAttribute("data-locale", "zh-CN");
}

/** 兼容旧调用：切换语言已不存在，保留空实现。 */
export async function setLocale() {}

/** 兼容桥：老代码与内联脚本可以直接 window.WB_T("…")。 */
window.WB_T = translate;
