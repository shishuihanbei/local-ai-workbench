"""T3 / UI-03 八工作区迁移静态与契约测试。

不启动服务、不依赖浏览器：核对八工作区名称/职责/页签归属、39 页唯一覆盖、
index.html 工作区壳层 DOM、workspace.css 桌面与移动端样式、路由归一化函数
resolveTabId 的实际行为（Node 执行 nav-map.js）、浏览器历史与无权限页逻辑，
以及 T1 CSRF 与 T2 ConfirmDanger 集成标记未被绕过。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CONSOLE = ROOT / "backend" / "console"

EXPECTED_WORKSPACES = [
    ("observe", "运行与诊断", ["overview", "requests", "diagnose", "perf"]),
    ("models", "模型中心", ["models", "downloads", "deploy", "cluster"]),
    ("routing", "模型接入与路由", ["providers", "routes", "smart"]),
    ("capability", "AI 能力中心", ["agents", "skills", "tools", "presets", "prompts", "market", "plugins"]),
    ("knowledge", "知识与内容资产", ["kb", "library", "memory", "parsing"]),
    ("people", "用户与协作", ["users", "partners", "squads", "announcements", "tickets", "conv-shares"]),
    ("portal", "门户、安全与接入", ["org", "front", "moderation", "auth", "api", "network", "websearch"]),
    ("ops", "系统运维", ["backup", "audit", "database", "share"]),
]
EXPECTED_TABS = [tab for _, _, tabs in EXPECTED_WORKSPACES for tab in tabs]


def _read(name: str) -> str:
    return (CONSOLE / name).read_text(encoding="utf-8")


def _run_node(code: str) -> str:
    node = shutil.which("node")
    if not node:
        pytest.skip("本机无 Node.js，跳过 JS 运行时契约测试")
    proc = subprocess.run(
        [node, "--input-type=module", "-e", code],
        cwd=str(CONSOLE), capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode == 0, f"Node 断言失败：\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return proc.stdout.strip()


def test_eight_workspaces_cover_39_tabs_uniquely():
    src = _read("nav-map.js")
    keys = re.findall(r'key: "([a-z]+)"', src)
    assert keys == [k for k, _, _ in EXPECTED_WORKSPACES], f"工作区 key/顺序不符：{keys}"
    blocks = re.findall(r'tabs: \[([^\]]*)\]', src)
    parsed = [[t.strip().strip('"') for t in b.split(",") if t.strip()] for b in blocks]
    assert parsed == [tabs for _, _, tabs in EXPECTED_WORKSPACES], f"工作区页签归属不符：{parsed}"
    flat = [t for g in parsed for t in g]
    assert len(flat) == len(set(flat)) == 39
    assert set(flat) == set(EXPECTED_TABS)
    for _, label, _ in EXPECTED_WORKSPACES:
        assert f'label: "{label}"' in src, f"缺少正式工作区名：{label}"


def test_nav_map_exports_and_selfcheck_pass_in_node():
    out = _run_node(
        "import { navSelfCheck, NAV_GROUPS, workspaceOf, workspaceTabs } from './nav-map.js';"
        "const r = navSelfCheck();"
        "if (r.count !== 39 || r.groups !== 8 || r.problems.length) throw new Error(JSON.stringify(r));"
        "if (workspaceOf('conv-shares') !== 'people') throw new Error('conv-shares 归属错误');"
        "if (workspaceOf('unknown')) throw new Error('未知页签不应归属工作区');"
        "if (workspaceTabs('observe').join(',') !== 'overview,requests,diagnose,perf') throw new Error('observe tabs');"
        "console.log(JSON.stringify(r));"
    )
    assert json.loads(out) == {"count": 39, "groups": 8, "problems": []}


def test_resolve_tab_id_normalizes_legacy_hash_aliases_and_workspace_paths():
    out = _run_node(
        "import { resolveTabId } from './nav-map.js';"
        "const cases = [[\"#models\",\"models\"],[\"#MODELS\",\"models\"],[\"#Models?x=1\",\"models\"],"
        "[\"#模型仓库\",\"models\"],[\"#%E6%A8%A1%E5%9E%8B%E4%BB%93%E5%BA%93\",\"models\"],"
        "[\"#observe/models\",\"models\"],[\"#workspace/MODELS\",\"models\"],[\"#conv-shares\",\"conv-shares\"],"
        "[\"#对话分享\",\"conv-shares\"],[\"#share\",\"share\"],[\"\",\"\"],[\"#not-a-real-tab\",\"\"],[\"#\",\"\"],"
        "[null,\"\"]];"
        "for (const [raw, want] of cases) { const got = resolveTabId(raw); if (got !== want) throw new Error(`${raw} => ${got}, want ${want}`); }"
        "console.log('ok');"
    )
    assert out == "ok"


def test_index_html_has_workspace_shell_and_no_permission_pane():
    html = _read("index.html")
    for ident in (
        'id="workspaceNav"', 'id="workspaceNavIcon"', 'id="workspaceNavTitle"',
        'id="workspaceNavHint"', 'id="workspaceNavToggle"', 'id="workspaceSubnav"',
        'id="pane-no-permission"', 'id="noPermTitle"', 'id="noPermDesc"', 'id="noPermBack"',
    ):
        assert ident in html, f"index.html 缺少 {ident}"
    assert '/console/workspace.css?v=__ASSET_VERSION__&r=workspace' in html
    assert html.index('danger.css') < html.index('workspace.css'), "workspace.css 应在 danger.css 之后"
    assert 'data-tab="' in html
    assert len(re.findall(r'data-tab="([\w-]+)"', html)) == 39


def test_workspace_css_covers_desktop_mobile_and_collapse():
    css = _read("workspace.css")
    for marker in (
        ".nav-workspace", ".nav-workspace.active", ".nav-workspace-pages",
        ".nav-groups.nav-filtering .nav-workspace-pages",
        ".workspace-nav", ".workspace-subnav", ".workspace-tab",
        ".workspace-tab.active", ".workspace-nav.collapsed .workspace-subnav",
        ".workspace-search-hit", ".workspace-nav.denied", ".no-permission-pane",
        ".crumb-home", "@media (max-width: 980px)", "prefers-reduced-motion",
    ):
        assert marker in css, f"workspace.css 缺少 {marker}"


def test_core_renders_eight_workspaces_sidebar_subnav_and_workspace_switch():
    core = _read("core.js")
    for marker in (
        "renderWorkspaceNav", "openWorkspace", "rememberWorkspaceTab",
        "workspaceAllowedTabs", "wb_console_workspace_last",
        "nav-workspace", "nav-workspace-pages", "workspace-search-hit",
        "workspace-tab", "workspaceSubnav", "workspaceNavToggle",
        "NAV_GROUP_BY_KEY", "workspaceTabs", "denied:", "crumb-home",
    ):
        assert marker in core, f"core.js 缺少 {marker}"


def test_tabs_route_history_and_permission_denied_flow():
    tabs = _read("tabs.js")
    data = _read("panels/data.js")
    for marker in (
        "resolveTabId", "showPermissionDenied", "pane-no-permission",
        "noPermTitle", "noPermBack", "pushState", "replaceState",
        "renderWorkspaceNav", "rememberWorkspaceTab",
        "tabAllowed(S.tab)", "showPermissionDenied(S.tab)",
    ):
        assert marker in tabs, f"tabs.js 缺少 {marker}"
    assert "fromHistory: true" in data
    assert 'addEventListener("hashchange", handleHistoryTabChange)' in data
    assert 'addEventListener("popstate", handleHistoryTabChange)' in data
    assert "firstAllowedTab" in data and "replaceHistory: true" in data
    assert "switchTab(initialTab(), { replaceHistory: true })" in _read("boot.js")
    assert "switchTab(initialTab(), { replaceHistory: true })" in _read("session.js")


def test_permission_modules_unchanged_and_unique_coverage():
    core = _read("core.js")
    block = core.split("const TAB_MODULES = {", 1)[1].split("};", 1)[0]
    mapping = dict(re.findall(r'"?([\w-]+)"?: "([a-z_]+)"', block))
    assert set(mapping) == set(EXPECTED_TABS)
    assert len(mapping) == 39
    # 迁移不得扩权：智能路由沿用 routes、预设沿用 prompts、扩展市场/插件沿用 plugins
    assert mapping["smart"] == "routes"
    assert mapping["presets"] == "prompts"
    assert mapping["market"] == mapping["plugins"] == "plugins"
    assert mapping["diagnose"] == mapping["perf"] == "overview"
    assert mapping["downloads"] == "models"


def test_workspace_migration_keeps_t1_csrf_and_t2_confirm_danger():
    html = _read("index.html")
    api_js = CONSOLE / "shared" / "api.js"
    assert api_js.exists(), "Cookie 写请求 CSRF 统一入口 shared/api.js 不得被移除"
    assert "csrf" in api_js.read_text(encoding="utf-8").lower()
    assert "./shared/api.js" in _read("tabs.js")
    assert "danger.js" in html or "shared/danger.js" in html or "shared/danger.js" in _read("panels/content.js")
    assert (CONSOLE / "shared" / "danger.js").exists()
    content = _read("panels/content.js")
    assert "confirmDanger" in content
    # 侧栏/顶部子导航只调用统一 switchTab，禁止恢复原生 confirm 驱动危险操作
    core = _read("core.js")
    assert "window.confirm(" not in core
    assert "window.confirm(" not in _read("tabs.js")


def test_overview_home_probes_respect_admin_permissions():
    """运行总览的跨模块后台探测不得给无权限管理员制造 403 噪声。"""
    src = _read("panels/observe.js")
    assert 'allowed("deploy")' in src and "canDeploy ? api(\"/api/system/local-deploy\") : skip()" in src
    assert 'allowed("models")' in src and "canModels ? api(\"/api/admin/downloads\") : skip()" in src


def test_migrated_console_panels_have_no_legacy_window_confirm():
    # 记录现状：T2 已迁移的面板不得回退到 window.confirm
    src = _read("panels/content.js")
    assert "window.confirm(" not in src
    frontend = ROOT / "frontend" / "workbench.js"
    assert "ConfirmDanger" in frontend.read_text(encoding="utf-8")
    assert "window.confirm(" not in frontend.read_text(encoding="utf-8")