"""插件收口：权限模块、诊断可见性、前端来源标识。"""
from __future__ import annotations

from pathlib import Path

from tests.conftest import auth

ROOT = Path(__file__).resolve().parent.parent


def test_permission_catalog_includes_plugins():
    from backend.security import PERMISSION_MODULES, permission_catalog, permission_paths

    assert PERMISSION_MODULES.get("plugins") == "插件扩展"
    entry = next(x for x in permission_catalog() if x["key"] == "plugins")
    assert entry["group"] == "AI 能力中心"
    assert set(permission_paths("plugins")) == {"/api/admin/plugins", "/api/admin/marketplace"}


def test_permission_for_path_maps_plugin_routes():
    from backend.security import permission_for_path

    assert permission_for_path("/api/admin/plugins") == "plugins"
    assert permission_for_path("/api/admin/plugins/refresh") == "plugins"
    assert permission_for_path("/api/admin/plugins/example-hello") == "plugins"


def _make_restricted_admin(client, token, username, permissions):
    gid = client.post("/api/users/groups", headers=auth(token),
                      json={"name": f"{username}-组", "description": "pytest"}).json()["id"]
    rid = client.post("/api/users/roles", headers=auth(token),
                      json={"name": f"{username}-角色", "permissions": permissions}).json()["id"]
    r = client.post("/api/users", headers=auth(token), json={
        "username": username, "password": "Plugin-pass-2026",
        "role": "admin", "group_id": gid, "admin_role_id": rid,
    })
    assert r.status_code == 200, r.text
    login = client.post("/api/auth/login",
                        json={"username": username, "password": "Plugin-pass-2026"})
    assert login.status_code == 200, login.text
    return login.json()["access_token"]


def test_restricted_admin_without_plugin_permission_gets_403(client, admin_token):
    token = _make_restricted_admin(client, admin_token, "no-plugin-admin", ["overview"])
    r = client.get("/api/admin/plugins", headers=auth(token))
    assert r.status_code == 403, r.text
    assert "插件扩展" in r.json()["detail"]


def test_restricted_admin_with_plugin_permission_can_read(client, admin_token):
    token = _make_restricted_admin(client, admin_token, "plugin-admin", ["overview", "plugins"])
    r = client.get("/api/admin/plugins", headers=auth(token))
    assert r.status_code == 200, r.text
    assert "items" in r.json()
    # 只给了概览与插件权限，不该顺带拿到用户管理
    assert client.get("/api/users", headers=auth(token)).status_code == 403


def test_diagnose_reports_plugins_group(client, admin_token):
    h = auth(admin_token)
    items = client.get("/api/admin/diagnose", headers=h).json()["items"]
    plugin_items = [i for i in items if i["group"] == "插件"]
    assert plugin_items, "诊断结果里应该有一组插件检查"
    assert plugin_items[0]["status"] in {"ok", "warn", "fail"}


def test_diagnose_flags_broken_plugin(monkeypatch, client, admin_token):
    from backend.services import plugins as plugin_host

    monkeypatch.setattr(plugin_host, "state", lambda: {
        "enabled": True, "dirs": [], "stages": [],
        "items": [{"id": "broken-one", "error": "清单读取失败：坏 JSON", "loaded": False,
                   "enabled": True, "hooks": []}],
    })
    h = auth(admin_token)
    items = client.get("/api/admin/diagnose", headers=h).json()["items"]
    item = next(i for i in items if i["group"] == "插件")
    assert item["status"] == "fail"
    assert "broken-one" in item["detail"]
    assert "重新扫描" in item["hint"]


def test_diagnose_ok_when_switch_off(monkeypatch, client, admin_token):
    from backend.services import plugins as plugin_host

    monkeypatch.setattr(plugin_host, "state", lambda: {
        "enabled": False, "dirs": [], "stages": [],
        "items": [{"id": "example-hello", "error": "", "loaded": False,
                   "enabled": False, "hooks": ["before_call"]}],
    })
    h = auth(admin_token)
    items = client.get("/api/admin/diagnose", headers=h).json()["items"]
    item = next(i for i in items if i["group"] == "插件")
    assert item["status"] == "ok"
    assert "关闭" in item["detail"]
    assert "example-hello" not in item["detail"]


def test_diagnose_tab_is_routable_and_binds_button():
    tabs = (ROOT / "backend" / "console" / "tabs.js").read_text(encoding="utf-8")
    assert "diagnose: [" in tabs, "诊断页必须登记在 TITLES，否则点页签会被退回概览"
    core = (ROOT / "backend" / "console" / "core.js").read_text(encoding="utf-8")
    assert 'diagnose: "overview"' in core
    panel = (ROOT / "backend" / "console" / "panels" / "diagnose.js").read_text(encoding="utf-8")
    assert 'getElementById' in panel and 'q("#diagRun")' in panel, \
        "诊断页要能真的取到按钮，否则「开始体检」点了没反应"


def test_frontend_plugin_tab_is_permission_gated():
    core = (ROOT / "backend" / "console" / "core.js").read_text(encoding="utf-8")
    assert 'plugins: "plugins"' in core, "插件页必须挂到 plugins 权限模块上"
    panel = (ROOT / "backend" / "console" / "panels" / "plugins.js").read_text(encoding="utf-8")
    assert "位置：" in panel and "程序自带" in panel and "数据目录" in panel
