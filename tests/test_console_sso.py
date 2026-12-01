"""控制台免二次登录（同源 cookie 复用）与管理员入口位置。

这些断言只读源码，防止以后改回去：
- 用户端不再有「本地模式」提示卡；
- 管理控制台入口在登录页和「更多」功能中心，不再塞回侧栏账号行；
- 控制台启动引导先认 cookie 会话，不再以 localStorage 令牌为唯一条件；
- 控制台请求在只有 cookie 时带上 CSRF 头。
"""
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
CONSOLE = ROOT / "backend" / "console"


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def test_user_sidebar_has_no_local_mode_card():
    html = _read(FRONTEND / "index.html")
    assert "localModeCard" not in html
    assert "本地模式" not in html
    assert "对话与文件不离开这台电脑" not in html


def test_console_entry_is_reachable_from_login_and_feature_center():
    html = _read(FRONTEND / "index.html")
    foot = html.split('class="sidebar-foot"', 1)[1].split("</aside>", 1)[0]
    assert 'class="user-row"' in foot
    assert 'id="userChip"' in foot
    # 豆包式侧栏只留账号行，管理员入口改到登录页与「更多」功能中心
    assert 'id="consoleEntry"' not in foot
    assert "console-chip" not in foot
    assert 'id="toConsole"' in html

    skills = _read(FRONTEND / "skills.js")
    assert "data-console-link" in skills
    assert "管理控制台" in skills


def test_console_boot_accepts_cookie_session():
    boot = _read(CONSOLE / "boot.js")
    assert "/api/auth/me" in boot
    assert "cookieSession" in boot
    # 不再因为 localStorage 没令牌就直接弹登录
    assert "if (!token()) { showLogin(); return; }" not in boot
    assert "showLogin(true)" in boot  # 未初始化仍走初始化引导


def test_console_api_sends_csrf_with_cookie_session():
    core = _read(CONSOLE / "core.js")
    api_mod = _read(CONSOLE / "shared" / "api.js")
    assert "function signedIn()" in core
    # 请求实现已抽到 shared/api.js，CSRF 头与 cookie 读取应在模块里
    assert 'cookieValue("wb_csrf")' in api_mod
    assert '"X-CSRF-Token"' in api_mod
    # core.js 现在是 ES Module：直接用 import 拿请求层，不再保留 window.WBShared 转发
    assert 'import { token } from "./shared/api.js"' in core
    assert "window.WBShared" not in core


def test_console_tab_switch_uses_signed_in():
    tabs = _read(CONSOLE / "tabs.js")
    assert "if (!token()) { showLogin(); return; }" not in tabs
    assert "if (!token()) { showLogin(); return { ok: false" not in tabs
    assert "signedIn()" in tabs
