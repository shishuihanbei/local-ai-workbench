"""导航信息架构（IA 3.0）一致性测试。

只读静态文件，不启动服务：核对 39 个页签 ID、八个业务工作区、工作区首页、
显示名、旧名别名、权限映射表与 TITLES 是否彼此对得上。
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONSOLE = ROOT / "backend" / "console"

EXPECTED_TABS = {
    "overview", "requests", "diagnose", "perf",
    "models", "downloads", "providers", "routes", "smart", "deploy", "cluster",
    "agents", "skills", "tools", "presets", "prompts", "market", "kb", "library", "memory", "plugins",
    "users", "partners", "squads", "announcements", "tickets", "conv-shares",
    "org", "front", "moderation", "auth", "api", "network", "websearch",
    "parsing", "backup", "audit", "database", "share",
}

EXPECTED_GROUP_SIZES = [4, 4, 3, 7, 4, 6, 7, 4]
EXPECTED_GROUP_LABELS = ["运行与诊断", "模型中心", "模型接入与路由", "AI 能力中心", "知识与内容资产", "用户与协作", "门户、安全与接入", "系统运维"]
EXPECTED_HOMES = ["overview", "models", "providers", "agents", "kb", "users", "org", "backup"]

# 旧中文名必须继续可用（侧栏搜索与 Ctrl+K 都认）
OLD_NAMES = {
    "overview": "概览", "requests": "调用记录", "diagnose": "诊断", "perf": "性能",
    "models": "模型", "downloads": "下载", "providers": "供应商", "routes": "路由",
    "smart": "智能路由", "deploy": "部署", "cluster": "算力",
    "agents": "智能体", "skills": "技能", "tools": "工具", "presets": "预设",
    "prompts": "提示词", "market": "市场", "kb": "知识库", "library": "资料",
    "memory": "记忆", "plugins": "插件",
    "users": "用户", "partners": "伙伴", "squads": "小队", "announcements": "公告",
    "tickets": "服务台", "conv-shares": "对话分享",
    "org": "外观", "front": "前台功能", "moderation": "安全", "auth": "登录",
    "api": "API", "network": "网络", "websearch": "联网",
    "parsing": "解析", "backup": "备份", "audit": "审计", "database": "数据库", "share": "分享",
}


def _read(name: str) -> str:
    return (CONSOLE / name).read_text(encoding="utf-8")


def test_index_html_keeps_39_tab_ids():
    html = _read("index.html")
    ids = re.findall(r'data-tab="([\w-]+)"', html)
    assert len(ids) == 39, f"页签数量应为 39，实际 {len(ids)}"
    assert set(ids) == EXPECTED_TABS, f"页签 ID 有增减：{set(ids) ^ EXPECTED_TABS}"
    assert len(set(ids)) == len(ids), "页签 ID 有重复"
    # 静态清单必须都在 navSource 里，交给 nav-map 渲染
    assert 'id="navSource"' in html and 'id="navGroups"' in html
    # 面包屑容器与副标题并存
    assert 'id="crumb"' in html and 'id="crumbGroup"' in html and 'id="crumbName"' in html
    assert 'id="subtitle"' in html


def test_nav_map_groups_and_count():
    src = _read("nav-map.js")
    blocks = re.findall(r'tabs: \[([^\]]*)\]', src)
    assert len(blocks) == 8, "导航应为八个业务工作区"
    groups = [[t.strip().strip('"') for t in b.split(",") if t.strip()] for b in blocks]
    assert [len(g) for g in groups] == EXPECTED_GROUP_SIZES, f"工作区数量应为 4+4+3+7+4+6+7+4，实际 {[len(g) for g in groups]}"
    union = set().union(*[set(g) for g in groups])
    assert union == EXPECTED_TABS, f"分组覆盖与页签清单不一致：{union ^ EXPECTED_TABS}"
    total = sum(len(g) for g in groups)
    assert total == 39 == len(union), "分组内不得重复页签"
    for label in EXPECTED_GROUP_LABELS:
        assert f'label: "{label}"' in src, f"缺少工作区名：{label}"
    homes = re.findall(r'home: "([\w-]+)"', src)
    assert homes == EXPECTED_HOMES, f"工作区首页应为 {EXPECTED_HOMES}，实际 {homes}"
    for home in homes:
        assert f'"{home}"' in src, "工作区首页必须是该工作区成员"


def test_every_tab_has_label_and_old_alias():
    src = _read("nav-map.js")
    entries = re.findall(
        r'^\s{2}"?([\w-]+)"?: \{ label: "([^"]+)", hint: "([^"]+)", old: "([^"]+)", aliases: \[([^\]]*)\] \},?$',
        src,
        re.MULTILINE,
    )
    assert len(entries) == 39, f"TAB_META 应有 39 条，实际 {len(entries)}"
    seen = {}
    for tab, label, hint, old, aliases in entries:
        seen[tab] = (label, hint, old, aliases)
    assert set(seen) == EXPECTED_TABS, f"TAB_META 键与页签不一致：{set(seen) ^ EXPECTED_TABS}"
    labels = [v[0] for v in seen.values()]
    assert len(set(labels)) == 39, f"显示名重复：{[x for x in labels if labels.count(x) > 1]}"
    for tab, old in OLD_NAMES.items():
        label, hint, old_in_meta, aliases = seen[tab]
        assert old_in_meta == old, f"{tab} 旧名应为 {old}，实际 {old_in_meta}"
        # 旧名一定在别名集合里（别名是去掉 label/old/ID 后的同义词，交集由 tabMatches 负责）
        joined = old_in_meta + " " + aliases
        assert old in joined, f"{tab} 别名里找不到旧名 {old}"
        assert label and not label.isascii(), f"{tab} 显示名应为中文：{label}"
        assert hint, f"{tab} 缺少提示文案"


def test_titles_match_nav_labels():
    src = _read("tabs.js")
    block = src.split("const TITLES = {", 1)[1].split("\n};", 1)[0]
    pairs = re.findall(r'^\s{2}"?([\w-]+)"?: \["([^"]*)", "([^"]*)"\],?$', block, re.MULTILINE)
    assert len(pairs) == 39, f"TITLES 应有 39 条，实际 {len(pairs)}"
    titles = {tab: (sub, name) for tab, sub, name in pairs}
    assert set(titles) == EXPECTED_TABS, f"TITLES 键与页签不一致：{set(titles) ^ EXPECTED_TABS}"

    nav_src = _read("nav-map.js")
    meta = dict(re.findall(r'^\s{2}"?([\w-]+)"?: \{ label: "([^"]+)"', nav_src, re.MULTILINE))
    mismatched = [t for t in EXPECTED_TABS if titles[t][1] != meta[t]]
    assert not mismatched, f"顶栏名称与导航显示名不一致：{mismatched}"


def test_permission_map_still_covers_all_tabs():
    src = _read("core.js")
    block = src.split("const TAB_MODULES = {", 1)[1].split("};", 1)[0]
    mapping = dict(re.findall(r'"?([\w-]+)"?: "([a-z_]+)"', block))
    assert set(mapping) == EXPECTED_TABS, f"权限映射缺页签：{set(mapping) ^ EXPECTED_TABS}"


def test_palette_and_collapse_features_present():
    core = _read("core.js")
    shell = _read("shell.js")
    css = _read("console.css")
    assert "wb_console_nav_collapsed" in core, "折叠状态应持久化到本地存储"
    assert "renderNav" in core and "navGroups" in core
    assert "wb_console_recent_tabs" in shell, "最近访问应持久化"
    assert "RECENT_MAX = 5" in shell, "最近访问最多 5 个"
    assert "tabMatches" in shell, "命令面板应支持别名搜索"
    assert ".nav-group.collapsed .nav-group-body" in css, "缺少分组折叠样式"
    assert "nav-filtering" in css, "缺少搜索时临时展开样式"
