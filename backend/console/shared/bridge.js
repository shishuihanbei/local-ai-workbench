/* 控制台 · 兼容桥（ES Module 入口）
 * 把模块化的共享能力挂回 window 上的老名字，让还没模块化的 IIFE 脚本继续工作。
 * 迁移期每个页面脚本模块化后，从这里删掉对应导出即可；全部迁完后本文件可移除。
 */
import * as dom from "./dom.js";
import * as apiLayer from "./api.js";

const shared = { ...dom, ...apiLayer };

for (const [name, fn] of Object.entries(shared)) {
  window[name] = fn;
}
window.WBShared = shared;

// 模块化代码可以直接 import 用；老代码继续用 window.api / window.esc 等
export default shared;
