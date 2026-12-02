"""P3-4 插件化骨架：清单校验、加载/卸载、钩子生效、异常与超时不打断、接口接线。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.conftest import auth

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def clean_plugins():
    """每个用例前后都把插件从 pipeline 上摘干净，避免用例之间互相污染。"""
    from backend import pipeline
    from backend.services import plugins

    for pid in list(plugins._LOADED):
        plugins._unload(pid)
    yield
    for pid in list(plugins._LOADED):
        plugins._unload(pid)
    assert pipeline.HOOKS["before_call"] == [], "用例结束后应该没有残留钩子"


def make_plugin(root: Path, pid: str, body: str, **manifest) -> Path:
    """在临时目录里造一个插件：写清单 + 入口，返回目录。"""
    d = root / pid
    d.mkdir(parents=True)
    data = {"id": pid, "name": pid, "version": "0.0.1", "description": "测试用",
            "entry": "plugin.py", "hooks": ["before_call"]}
    data.update(manifest)
    (d / "plugin.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    (d / "plugin.py").write_text(body, encoding="utf-8")
    return d


PLAIN_HOOK = '''
def register(api):
    async def hook(ctx):
        ctx["prompt"] = str(ctx.get("prompt") or "") + " +插件"
    api.on("before_call", hook)
'''


# ---------------------------------------------------------------- 清单
def test_bundled_example_manifest_is_valid():
    from backend.services import plugins

    items = {i["id"]: i for i in plugins.scan()}
    assert "example-hello" in items, "随版本分发的示例插件应该能被扫到"
    item = items["example-hello"]
    assert item["error"] == ""
    assert item["hooks"] == ["before_call"]


def test_manifest_errors_are_reported(tmp_path, monkeypatch):
    from backend.services import plugins

    make_plugin(tmp_path, "bad-id", PLAIN_HOOK, id="Bad_ID")          # 大写 + 非法字符
    make_plugin(tmp_path, "no-entry", PLAIN_HOOK, entry="nothere.py")  # 入口不存在
    make_plugin(tmp_path, "bad-hook", PLAIN_HOOK, hooks=["whenever"])  # 未知阶段
    make_plugin(tmp_path, "fine", PLAIN_HOOK)
    monkeypatch.setattr(plugins, "PLUGIN_ROOTS", [tmp_path])

    items = {i["id"]: i for i in plugins.scan()}
    assert items["Bad_ID"]["error"].startswith("id 只能")
    assert items["no-entry"]["error"] == "入口文件不存在"
    assert items["bad-hook"]["error"].startswith("未知钩子阶段")
    assert items["fine"]["error"] == ""


def test_duplicate_id_keeps_first_root(tmp_path, monkeypatch):
    from backend.services import plugins

    root_a, root_b = tmp_path / "a", tmp_path / "b"
    make_plugin(root_a, "dup", PLAIN_HOOK, name="先扫到的")
    make_plugin(root_b, "dup", PLAIN_HOOK, name="后扫到的")
    monkeypatch.setattr(plugins, "PLUGIN_ROOTS", [root_a, root_b])

    items = plugins.scan()
    assert len(items) == 1
    assert items[0]["name"] == "先扫到的"


# ---------------------------------------------------------------- 加载与卸载
def test_enable_loads_hook_and_disable_removes_it(tmp_path, monkeypatch):
    from backend import pipeline
    from backend.services import plugins

    make_plugin(tmp_path, "adder", PLAIN_HOOK)
    monkeypatch.setattr(plugins, "PLUGIN_ROOTS", [tmp_path])

    off = plugins.refresh({"plugins_enabled": False, "plugins_enabled_ids": ["adder"]})
    assert off["enabled"] is False
    assert off["items"][0]["enabled"] is False, "总开关关着，单个开关不生效"
    assert pipeline.HOOKS["before_call"] == []

    on = plugins.refresh({"plugins_enabled": True, "plugins_enabled_ids": ["adder"]})
    assert on["items"][0]["loaded"] is True
    assert on["items"][0]["error"] == ""
    assert len(pipeline.HOOKS["before_call"]) == 1

    import asyncio

    ctx = {"prompt": "原始"}
    asyncio.run(pipeline.run("before_call", ctx))
    assert ctx["prompt"] == "原始 +插件"
    assert ctx["hook_errors"] == []

    plugins.refresh({"plugins_enabled": True, "plugins_enabled_ids": []})
    assert pipeline.HOOKS["before_call"] == [], "停用后必须把注册的 wrapper 摘掉"


def test_register_error_keeps_hook_list_clean(tmp_path, monkeypatch):
    from backend import pipeline
    from backend.services import plugins

    make_plugin(tmp_path, "broken", "def register(api):\n    raise RuntimeError('装不起来')\n")
    monkeypatch.setattr(plugins, "PLUGIN_ROOTS", [tmp_path])

    res = plugins.refresh({"plugins_enabled": True, "plugins_enabled_ids": ["broken"]})
    item = res["items"][0]
    assert item["loaded"] is False
    assert "装不起来" in item["error"]
    assert pipeline.HOOKS["before_call"] == []


def test_hook_exception_is_swallowed(tmp_path, monkeypatch):
    from backend import pipeline
    from backend.services import plugins

    make_plugin(tmp_path, "boom", '''
def register(api):
    async def hook(ctx):
        raise ValueError("钩子炸了")
    api.on("before_call", hook)
''')
    monkeypatch.setattr(plugins, "PLUGIN_ROOTS", [tmp_path])
    plugins.refresh({"plugins_enabled": True, "plugins_enabled_ids": ["boom"]})

    import asyncio

    ctx = {"prompt": "原始"}
    asyncio.run(pipeline.run("before_call", ctx))
    assert ctx["prompt"] == "原始", "异常不能改坏提示词"
    assert ctx["hook_errors"] and "钩子炸了" in ctx["hook_errors"][0]
    # 错误也记到插件自己的 last_error，控制台能看到
    st = plugins.state()
    assert "钩子炸了" in st["items"][0]["last_error"]


def test_slow_hook_times_out(tmp_path, monkeypatch):
    from backend import pipeline
    from backend.services import plugins

    make_plugin(tmp_path, "slow", '''
import asyncio
def register(api):
    async def hook(ctx):
        await asyncio.sleep(5)
        ctx["prompt"] = "不该生效"
    api.on("before_call", hook)
''')
    monkeypatch.setattr(plugins, "PLUGIN_ROOTS", [tmp_path])
    monkeypatch.setattr(plugins, "PLUGIN_TIMEOUT", 0.2)
    plugins.refresh({"plugins_enabled": True, "plugins_enabled_ids": ["slow"]})

    import asyncio

    ctx = {"prompt": "原始"}
    asyncio.run(pipeline.run("before_call", ctx))
    assert ctx["prompt"] == "原始"
    assert ctx["hook_errors"] and "plugin_slow" in ctx["hook_errors"][0]
    # wait_for 抛的 TimeoutError 文本是空的，类型名记在插件自己的 last_error 里
    st = plugins.state()
    assert "TimeoutError" in st["items"][0]["last_error"]


def test_hooks_summary_lists_stage_and_owner(tmp_path, monkeypatch):
    from backend.services import plugins

    make_plugin(tmp_path, "adder", PLAIN_HOOK)
    monkeypatch.setattr(plugins, "PLUGIN_ROOTS", [tmp_path])
    plugins.refresh({"plugins_enabled": True, "plugins_enabled_ids": ["adder"]})

    summary = {s["stage"]: s for s in plugins.hooks_summary()}
    assert summary["before_call"]["count"] == 1
    assert summary["before_call"]["plugins"] == ["adder"]
    assert set(summary) == {"before_render", "before_call", "after_call"}


# ---------------------------------------------------------------- 接口
def test_api_lists_plugins(client, admin_token):
    h = auth(admin_token)
    r = client.get("/api/admin/plugins", headers=h)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["enabled"] is False, "插件默认关闭"
    assert d["timeout_seconds"] > 0
    ids = {i["id"] for i in d["items"]}
    assert "example-hello" in ids
    assert {x["stage"] for x in d["hooks"]} == {"before_render", "before_call", "after_call"}


def test_api_global_switch_and_toggle(client, admin_token):
    from backend import pipeline

    h = auth(admin_token)
    try:
        r = client.post("/api/admin/plugins/global", json={"enabled": True}, headers=h)
        assert r.status_code == 200, r.text
        assert r.json()["enabled"] is True

        r = client.patch("/api/admin/plugins/example-hello", json={"enabled": True}, headers=h)
        assert r.status_code == 200, r.text
        row = next(i for i in r.json()["items"] if i["id"] == "example-hello")
        assert row["loaded"] is True
        assert len(pipeline.HOOKS["before_call"]) == 1

        r = client.patch("/api/admin/plugins/example-hello", json={"enabled": False}, headers=h)
        assert r.status_code == 200
        row = next(i for i in r.json()["items"] if i["id"] == "example-hello")
        assert row["loaded"] is False
        assert pipeline.HOOKS["before_call"] == []
    finally:
        client.patch("/api/admin/plugins/example-hello", json={"enabled": False}, headers=h)
        client.post("/api/admin/plugins/global", json={"enabled": False}, headers=h)


def test_api_unknown_plugin_404(client, admin_token):
    h = auth(admin_token)
    r = client.patch("/api/admin/plugins/nope", json={"enabled": True}, headers=h)
    assert r.status_code == 404


def test_api_requires_admin(client):
    client.cookies.clear()
    r = client.get("/api/admin/plugins")
    assert r.status_code in (401, 403)


def test_rescan_endpoint(client, admin_token):
    h = auth(admin_token)
    r = client.post("/api/admin/plugins/refresh", headers=h)
    assert r.status_code == 200, r.text
    assert "items" in r.json()


# ---------------------------------------------------------------- 主链路与前端接线
def test_chat_run_rereads_prompt_after_hook():
    src = (ROOT / "backend" / "application" / "chat_run.py").read_text(encoding="utf-8")
    assert 'new_prompt = str(ctx.get("prompt") or prompt_text)' in src, \
        "before_call 之后必须回读插件改过的提示词"
    assert 'pipeline.run("before_call"' in src


def test_frontend_plugin_page_wired():
    index = (ROOT / "backend" / "console" / "index.html").read_text(encoding="utf-8")
    assert 'data-tab="plugins"' in index
    assert 'id="pane-plugins"' in index
    assert "/console/panels/plugins.js" in index
    tabs = (ROOT / "backend" / "console" / "tabs.js").read_text(encoding="utf-8")
    assert 'plugins: [' in tabs and 'loadPluginsPage()' in tabs
    panel = (ROOT / "backend" / "console" / "panels" / "plugins.js").read_text(encoding="utf-8")
    assert "/api/admin/plugins" in panel
    assert "data-plugin-toggle" in panel
