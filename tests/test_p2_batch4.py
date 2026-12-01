"""E8 前端模块化：shared 层抽取、页面脚本全部转 ES Module、兼容桥与 CSP 放行。

0.10.19.0–0.10.19.3 分批迁完 core/boot/session/tabs，0.10.20.0 一次迁完
models/update/setup-wizard/shell 和 13 个 panels 脚本，现在控制台不再有经典脚本。
"""
from __future__ import annotations

import base64
import hashlib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONSOLE = ROOT / "backend" / "console"

# index.html 里按文档顺序加载的脚本（不含 shared/bridge.js 之外的相对路径特例）
CONSOLE_SCRIPTS = [
    "core.js", "setup-wizard.js", "models.js", "update.js", "session.js", "tabs.js",
    "panels/observe.js", "panels/people.js", "panels/content.js", "panels/rag.js",
    "panels/data.js", "panels/cluster.js", "panels/prompts.js", "panels/presets.js",
    "panels/tools.js", "panels/diagnose.js", "panels/ops.js", "panels/front.js",
    "shell.js", "boot.js",
]


def test_shared_modules_exist():
    for name in ("dom.js", "api.js", "bridge.js"):
        assert (CONSOLE / "shared" / name).exists(), name


def test_bridge_exports_legacy_names():
    src = (CONSOLE / "shared" / "bridge.js").read_text("utf-8")
    assert 'from "./dom.js"' in src
    assert 'from "./api.js"' in src
    assert "window[name] = fn" in src


def test_api_module_owns_request_layer():
    src = (CONSOLE / "shared" / "api.js").read_text("utf-8")
    assert "export async function api(" in src
    assert "X-CSRF-Token" in src
    assert "errorMessage" in src


def test_core_js_no_longer_holds_api_implementation():
    src = (CONSOLE / "core.js").read_text("utf-8")
    assert "await fetch(path, o)" not in src
    assert 'from "./shared/api.js"' in src  # 直接 import，不再留同名转发
    assert "window.WBShared.api(path, opts)" not in src


def test_console_entry_loads_bridge_before_core():
    html = (CONSOLE / "index.html").read_text("utf-8")
    bridge = '<script type="module" src="/console/shared/bridge.js?v=__ASSET_VERSION__"></script>'
    core = '<script type="module" src="/console/core.js?v=__ASSET_VERSION__"></script>'
    assert bridge in html
    assert html.index(bridge) < html.index(core)
    assert "https://" not in bridge  # 无 CDN 依赖


def test_boot_is_module_consumer():
    src = (CONSOLE / "boot.js").read_text("utf-8")
    assert 'import { api, token } from "./shared/api.js";' in src
    assert "function boot()" not in src
    html = (CONSOLE / "index.html").read_text("utf-8")
    assert '<script type="module" src="/console/boot.js?v=__ASSET_VERSION__"></script>' in html
    assert '<script src="/console/boot.js?v=__ASSET_VERSION__"></script>' not in html


def test_session_is_module_and_imports_shared():
    src = (CONSOLE / "session.js").read_text("utf-8")
    assert 'from "./shared/api.js"' in src
    assert 'from "./shared/dom.js"' in src
    assert "document.addEventListener" in src  # 事件入口职责没变
    html = (CONSOLE / "index.html").read_text("utf-8")
    assert '<script type="module" src="/console/session.js?v=__ASSET_VERSION__"></script>' in html
    assert '<script src="/console/session.js?v=__ASSET_VERSION__"></script>' not in html


def test_tabs_is_module_with_compat_bridge():
    src = (CONSOLE / "tabs.js").read_text("utf-8")
    assert 'from "./shared/api.js"' in src
    assert "window.switchTab = switchTab;" in src
    assert "export {" in src
    html = (CONSOLE / "index.html").read_text("utf-8")
    assert '<script type="module" src="/console/tabs.js?v=__ASSET_VERSION__"></script>' in html
    assert '<script src="/console/tabs.js?v=__ASSET_VERSION__"></script>' not in html


def test_panels_do_not_pass_module_functions_directly():
    """模块晚于经典脚本执行：经典脚本不能在解析期把模块函数当值传给 addEventListener。"""
    src = (CONSOLE / "panels" / "data.js").read_text("utf-8")
    assert 'addEventListener("click", openPageGuide)' not in src
    assert 'addEventListener("click", () => openPageGuide())' in src


def test_render_page_injects_module_version(client):
    html = client.get("/console/").text
    assert 'src="/console/shared/bridge.js?v=' in html
    assert "__ASSET_VERSION__" not in html


def test_every_console_script_is_module():
    html = (CONSOLE / "index.html").read_text("utf-8")
    plain = re.findall(r'<script src="(/console/[^"]+)"></script>', html)
    assert plain == [], plain
    for name in CONSOLE_SCRIPTS:
        tag = '<script type="module" src="/console/%s?v=__ASSET_VERSION__"></script>' % name
        assert tag in html, name


def test_each_console_script_declares_imports():
    # session.js 只注册全局事件入口、boot.js 只做启动引导，两者都不对外提供函数，所以没有 export。
    side_effect_only = {"session.js", "boot.js"}
    for name in CONSOLE_SCRIPTS:
        src = (CONSOLE / name).read_text("utf-8")
        assert re.search(r'import \{ .+ \} from "(\.\.?)/shared/', src), name
        if name not in side_effect_only:
            assert re.search(r'export \{', src), name


def test_core_bridges_state_and_entry_points():
    src = (CONSOLE / "core.js").read_text("utf-8")
    for name in ("S", "showLogin", "showMain", "applyAdminPermissions"):
        assert name in src.split("Object.assign(window,")[-1], name


def test_let_bindings_use_accessor_bridge():
    """跨文件读写的 let（AUTH_ITEMS）必须走 get/set，普通赋值会留下旧快照。"""
    src = (CONSOLE / "panels" / "people.js").read_text("utf-8")
    assert 'Object.defineProperty(window, "AUTH_ITEMS"' in src
    assert "set: (v) => { AUTH_ITEMS = v; }" in src


def test_tabs_dispatch_targets_are_bridged():
    """tabs.js 按裸名字调 loadXxxPage，迁移后必须仍能解析到 window 上的同名函数。"""
    tabs = (CONSOLE / "tabs.js").read_text("utf-8")
    names = sorted(set(re.findall(r"await (load\w+Page)\(", tabs)))
    assert len(names) >= 20, names
    bridged = set()
    for panel in (CONSOLE / "panels").glob("*.js"):
        src = panel.read_text("utf-8")
        match = re.search(r"Object\.assign\(window, \{ ([^}]+) \}\)", src)
        if match:
            bridged |= {n.strip() for n in match.group(1).split(",")}
    bridged |= {n.strip() for n in re.findall(r"window\.(load\w+Page) = ", tabs)}
    missing = [n for n in names if n not in bridged]
    assert missing == [], missing


def test_console_csp_allows_theme_bootstrap(client):
    """深色首屏不闪白：头部内联脚本用 hash 放行，且 hash 与文件内容一致。"""
    from backend import main

    html = (CONSOLE / "index.html").read_text("utf-8")
    match = re.search(r"<script>(.*?)</script>", html, re.S)
    assert match, "主题内联脚本不见了"
    digest = base64.b64encode(hashlib.sha256(match.group(1).encode()).digest()).decode()
    assert main.CONSOLE_INLINE_HASH == "'sha256-%s'" % digest

    csp = client.get("/console/").headers["content-security-policy"]
    assert main.CONSOLE_INLINE_HASH in csp
    assert re.search(r"[:;] script-src 'self' 'sha256-", csp)

