/* 控制台 · 启动引导（模块入口，必须最后加载）
 * 已从 IIFE 迁到 ES Module：请求直接 import shared/api.js，
 * 其余界面函数（showLogin / switchTab / S 等）仍来自前面加载的脚本，
 * 模块能读到全局词法绑定，所以调用方式不变。
 */
import { api, token } from "./shared/api.js";
import { initI18n } from "./shared/i18n.js";

let st = null;
try {
  st = await (await fetch("/api/auth/state", { credentials: "same-origin" })).json();
  S.branding = st.branding || S.branding;
  applyBranding(S.branding, "");
  if (!st.initialized) { showLogin(true); }
} catch (e) { /* 后端刚起或网络抖动时走下面的兜底 */ }

// 控制台与用户端同源：先看 /api/auth/state 里有没有 cookie 会话，
// 有就直接认身份进后台，不会再弹一次登录；旧版只有 Bearer 令牌的浏览器仍可用令牌。
if (!st || st.initialized) {
  const hasCookie = !!(st && st.user);
  if (!hasCookie && !token()) {
    showLogin();
  } else {
    try {
      const me = await api("/api/auth/me");
      if (!me || !me.user) throw new Error("未登录");
      if (me.user.role !== "admin") {
        S.cookieSession = false;
        showLogin();
        $("alert").textContent = `当前账号「${me.user.username}」不是管理员，请用管理员账号登录`;
      } else {
        S.cookieSession = hasCookie;
        applyAdminPermissions(me.user);
        applyBranding(S.branding, me.user.username);
        // 词表先就绪再进后台：否则表格首屏由 tr() 拼出来的句子还是中文，
        // MutationObserver 只能逐片段补，容易留下半中半英。
        try { await initI18n(); } catch { /* 目录加载失败不阻塞进后台 */ }
        showMain();
        try {
          const la = await api("/api/system/local-access");
          S.localClient = !!la.local;
        } catch { S.localClient = true; }
        await switchTab(initialTab());
        if (window.initHeaderUpdate) window.initHeaderUpdate();
      }
    } catch (e) {
      S.cookieSession = false;
      showLogin();
    }
  }
}
