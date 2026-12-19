"""核心接口回归测试：健康、初始化登录、模型清单、备份恢复。"""
from __future__ import annotations

import io
import json
import zipfile


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


from tests.conftest import run_danger


def test_health_is_public(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["service"] == "workbench-api"


def test_xiaomi_integration_is_removed(client, admin_token):
    r = client.get("/api/meta")
    assert r.status_code == 200
    assert "xiaogpt" not in r.json()["features"]
    r = client.get("/api/xiaogpt/status", headers=auth(admin_token))
    assert r.status_code == 404


def test_setup_admin_and_login(client, admin_token):
    assert admin_token
    r = client.post("/api/auth/login", json={
        "username": "admin", "password": "Pytest-pass-2026",
    })
    assert r.status_code == 200, r.text
    assert r.json()["user"]["role"] == "admin"
    assert r.json()["access_token"]


def test_models_need_login(client):
    client.cookies.clear()
    r = client.get("/api/models")
    assert r.status_code == 401


def test_models_catalog_has_categories(client, admin_token):
    r = client.get("/api/models", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    data = r.json()
    assert len(data["items"]) >= 52
    categories = {m["category"] for m in data["items"]}
    assert {"text", "code", "image", "video", "audio", "embedding", "rerank"}.issubset(categories)
    assert any(m["installable"] for m in data["items"])
    assert any(not m["installable"] for m in data["items"])
    vision = [m for m in data["items"] if m["key"] == "qwen25-vl-7b"][0]
    assert vision["engine_repo"] == "Qwen/Qwen2.5-VL-7B-Instruct"
    assert vision["engine_recommend"]
    assert vision["engine_recommend_key"] == "transformers"
    assert "engines" in data
    assert any(e["key"] == "transformers" for e in data["engine_catalog"])


def test_engine_catalog_has_install_guide(client, admin_token):
    r = client.get("/api/engines", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    items = {e["key"]: e for e in r.json()["items"]}
    tr = items["transformers"]
    assert tr["site"].startswith("https://")
    assert tr["download"].startswith("https://")
    assert "pip install" in tr["install"]
    assert tr["one_click"] is True


def test_engine_install_rejects_unknown_and_manual(client, admin_token, monkeypatch):
    # 这台机器上是否真的装了 ComfyUI 不该影响这条断言：把探测结果钉成「都没装」
    from backend.services import engines
    monkeypatch.setattr(engines, "status", lambda: {"installed": {}, "platform": ""})
    r = client.post("/api/engines/no-such-engine/install", headers=auth(admin_token))
    assert r.status_code == 404
    r = client.post("/api/engines/comfyui/install", headers=auth(admin_token))
    assert r.status_code == 400
    assert "手动安装" in r.json()["detail"]


def test_engine_install_starts(client, admin_token, monkeypatch):
    from backend.routers import engines as engines_router
    monkeypatch.setattr(engines_router.engine_install, "start",
                        lambda key: {"ok": True, "msg": "已开始安装", "state": {"key": key}})
    r = client.post("/api/engines/transformers/install", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    assert r.json()["msg"] == "已开始安装"
    p = client.get("/api/engines/transformers/install-progress", headers=auth(admin_token))
    assert p.status_code == 200


def test_every_independent_model_maps_to_engine_catalog(client, admin_token):
    r = client.get("/api/models", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    data = r.json()
    keys = {e["key"] for e in data.get("engine_catalog", [])}
    missing = [m["key"] for m in data["items"]
               if m.get("installable") is False
               and m.get("owned_by") not in ("api", "cluster")
               and m.get("engine") != "provider"
               and m.get("engine_recommend_key") not in keys]
    assert not missing, missing


def test_platform_models_appear_in_catalog(client, admin_token, monkeypatch):
    from backend.services import platform_models
    async def fake_reachable(cfg=None, **kw):
        return [{
            "key": "mock-platform-model", "label": "mock-platform-model",
            "family": "Mock Platform", "category": "text", "category_label": "文字 / 对话",
            "engine": "custom", "installed": False, "engine_ready": True,
            "engine_recommend": "Mock Platform", "engine_recommend_key": "custom",
            "engine_package": "", "engine_gpu": False, "engine_text": "",
            "downloaded": True, "partial": False, "bytes": 0, "pct": 100,
            "available": True, "loaded": True, "owned_by": "platform",
            "source_platform": "Mock Platform", "platform_key": "custom",
            "base_url": "http://127.0.0.1:18001/v1",
            "advice": {"level": "good", "label": "Mock Platform", "text": "已检测到"},
        }]
    monkeypatch.setattr(platform_models, "reachable", fake_reachable)
    r = client.get("/api/models", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    item = next((m for m in r.json()["items"] if m["key"] == "mock-platform-model"), None)
    assert item and item["owned_by"] == "platform"
    assert item["source_platform"] == "Mock Platform"


def test_platform_model_routes_to_its_service(monkeypatch):
    from backend.services import platform_models, routing
    async def fake_reachable(cfg=None, **kw):
        return [{
            "key": "mock-platform-model", "source_platform": "Mock Platform",
            "platform_key": "custom", "base_url": "http://127.0.0.1:18001/v1",
        }]
    monkeypatch.setattr(platform_models, "reachable", fake_reachable)
    body = type("Body", (), {"model": "mock-platform-model"})()
    decision = __import__("asyncio").run(routing.resolve(body))
    assert decision["strategy"] == "platform"
    assert decision["base"] == "http://127.0.0.1:18001/v1"
    assert decision["model"] == "mock-platform-model"


def test_configured_default_platform_model_routes_to_its_service(monkeypatch):
    from backend.services import platform_models, routing
    async def fake_reachable(cfg=None, **kw):
        return [{
            "key": "mock-platform-model", "source_platform": "Mock Platform",
            "platform_key": "custom", "base_url": "http://127.0.0.1:18001/v1",
        }]
    monkeypatch.setattr(platform_models, "reachable", fake_reachable)
    body = type("Body", (), {"model": ""})()
    cfg = {"model": "mock-platform-model", "local_enabled": True}
    decision = __import__("asyncio").run(routing.resolve(body, cfg))
    assert decision["strategy"] == "platform"
    assert decision["base"] == "http://127.0.0.1:18001/v1"
    assert decision["model"] == "mock-platform-model"


def test_platform_model_select_does_not_start_llama(client, admin_token, monkeypatch):
    from backend.services import platform_models
    async def fake_reachable(cfg=None, **kw):
        return [{
            "key": "mock-platform-model", "source_platform": "Mock Platform",
            "platform_key": "custom", "base_url": "http://127.0.0.1:18001/v1",
            "downloaded": True, "loaded": True, "owned_by": "platform",
        }]
    monkeypatch.setattr(platform_models, "reachable", fake_reachable)
    r = client.post("/api/models/select", headers=auth(admin_token),
                    json={"key": "mock-platform-model"})
    assert r.status_code == 200, r.text
    assert r.json()["status"]["healthy"] is True


def test_independent_model_download_needs_engine(client, admin_token, monkeypatch):
    from backend.routers import models as models_router
    monkeypatch.setattr(models_router.engines, "ready_for", lambda engine, state=None: False)
    r = client.post("/api/models/qwen25-vl-7b/download", headers=auth(admin_token))
    assert r.status_code == 400
    assert "没安装" in r.json()["detail"]


def test_independent_model_download_starts_when_engine_ready(client, admin_token, monkeypatch):
    from backend.routers import models as models_router
    monkeypatch.setattr(models_router.engines, "ready_for", lambda engine, state=None: True)
    monkeypatch.setattr(models_router.hf_models, "start",
                        lambda key, repo: {"ok": True, "msg": "已开始下载", "state": {"key": key}})
    r = client.post("/api/models/qwen25-vl-7b/download", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    assert r.json()["msg"] == "已开始下载"


def test_model_usage_tracks_and_scopes_by_user():
    from backend.services import model_usage

    model_usage.clear()
    model_usage.begin("1.5b", "alice")
    model_usage.begin("1.5b", "bob")
    snap = model_usage.snapshot()
    assert len(snap) == 1 and snap[0]["count"] == 2
    assert snap[0]["users"] == ["alice", "bob"]

    mine = model_usage.busy("alice")
    assert len(mine) == 1 and mine[0]["count"] == 1 and mine[0]["users"] == ["bob"]
    assert model_usage.busy("carol")[0]["count"] == 2

    model_usage.end("1.5b", "alice")
    assert model_usage.busy("alice")[0]["users"] == ["bob"]
    model_usage.end("1.5b", "bob")
    assert model_usage.snapshot() == []
    assert model_usage.busy("carol") == []


def test_select_refuses_while_another_user_generating(client, admin_token, monkeypatch, tmp_path):
    import asyncio

    from backend.db import execute
    from backend.routers import models as models_router
    from backend.services import model_usage

    fake = tmp_path / "model.gguf"
    fake.write_bytes(b"x" * 16)
    monkeypatch.setattr(models_router, "model_row_path", lambda cfg, row: fake)
    old_bytes = asyncio.run(_model_total_bytes("7b"))
    asyncio.run(execute("UPDATE models SET total_bytes=0 WHERE key='7b'"))

    async def fake_status():
        return {"healthy": True, "running": True, "model": "1.5b"}

    monkeypatch.setattr(models_router.llama.server, "status", fake_status)

    model_usage.clear()
    model_usage.begin("1.5b", "someone-else")
    try:
        r = client.post("/api/models/select", headers=auth(admin_token), json={"key": "7b"})
        assert r.status_code == 409, r.text
        detail = r.json()["detail"]
        assert detail["code"] == "model_busy"
        assert detail["items"][0]["users"] == ["someone-else"]

        called = {"start": 0}

        async def fake_start(key):
            called["start"] += 1
            return True, "ok"

        monkeypatch.setattr(models_router.llama.server, "start", fake_start)
        r = client.post("/api/models/select", headers=auth(admin_token),
                        json={"key": "7b", "force": True})
        assert r.status_code == 200, r.text
        assert called["start"] == 1
    finally:
        model_usage.clear()
        asyncio.run(execute("UPDATE models SET total_bytes=? WHERE key='7b'", (old_bytes,)))


async def _model_total_bytes(key: str) -> int:
    from backend.db import fetch_one
    row = await fetch_one("SELECT total_bytes FROM models WHERE key=?", (key,))
    return int(row["total_bytes"] or 0)


def test_in_use_endpoint_lists_other_sessions(client, admin_token):
    from backend.services import model_usage

    model_usage.clear()
    model_usage.begin("R1-Distill-Qwen-1.5B", "someone-else")
    try:
        r = client.get("/api/models/in-use", headers=auth(admin_token))
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["busy"] and body["busy"][0]["model"] == "R1-Distill-Qwen-1.5B"
        assert body["busy"][0]["users"] == ["someone-else"]
    finally:
        model_usage.clear()


def test_backup_requires_login(client):
    client.cookies.clear()
    r = client.get("/api/system/backup")
    assert r.status_code == 401


def test_backup_contains_secret_and_manifest(client, admin_token):
    r = client.get("/api/system/backup", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/zip")
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        names = set(z.namelist())
        assert {"workbench.db", "secret.key", "config.json", "manifest.json"}.issubset(names)
        manifest = json.loads(z.read("manifest.json"))
        assert manifest["format"] == "workbench-backup"
        assert manifest["format_version"] == 1
        assert "workbench.db" in manifest["files"]
        assert len(manifest["files"]["workbench.db"]["sha256"]) == 64
        assert "xiaogpt_dir" not in json.loads(z.read("config.json"))


def test_restore_accepts_own_backup(client, admin_token):
    r = client.get("/api/system/backup", headers=auth(admin_token))
    assert r.status_code == 200
    files = {"file": ("backup.zip", r.content, "application/zip")}
    # 旧恢复接口不允许直接绕过确认流程
    legacy = client.post("/api/system/restore", headers=auth(admin_token), files=files)
    assert legacy.status_code == 409, legacy.text
    assert legacy.json().get("code") == "danger_confirmation_required"
    # 正确流程：暂存 → 服务端预览 → 确认短语 → 执行
    files = {"file": ("backup.zip", r.content, "application/zip")}
    staged = client.post("/api/system/restore/stage", headers=auth(admin_token), files=files)
    assert staged.status_code == 200, staged.text
    stage_id = staged.json()["stage_id"]
    pv = client.post("/api/danger/preview", headers=auth(admin_token),
                     json={"operation": "system.restore", "target_id": stage_id})
    assert pv.status_code == 200, pv.text
    p = pv.json()
    assert p["confirm_mode"] == "phrase" and p["confirm_phrase"] == "恢复数据"
    wrong = client.post("/api/danger/execute", headers=auth(admin_token),
                        json={"preview_id": p["preview_id"], "idempotency_key": "restore-wrong-1",
                              "confirm_text": "错误短语"})
    assert wrong.status_code == 400, wrong.text
    ex = client.post("/api/danger/execute", headers=auth(admin_token),
                     json={"preview_id": p["preview_id"], "idempotency_key": "restore-ok-1",
                           "confirm_text": "恢复数据"})
    assert ex.status_code == 200, ex.text
    body = ex.json()
    assert body["ok"] is True
    assert body["restart_required"] is True
    # 恢复的是刚导出的同一份数据，服务应继续正常响应
    assert client.get("/api/health").status_code == 200


def test_api_docs_use_local_assets(client):
    """接口文档必须自带 Swagger UI 资源，断网也能打开，不能依赖 CDN。"""
    r = client.get("/api/docs")
    assert r.status_code == 200
    body = r.text
    assert "/api/docs-assets/swagger-ui-bundle.js" in body
    assert "/api/docs-assets/swagger-ui.css" in body
    assert "cdn.jsdelivr.net" not in body
    assert "script-src 'self' 'unsafe-inline'" in r.headers["content-security-policy"]
    assert "no-store" in r.headers["cache-control"]

    js = client.get("/api/docs-assets/swagger-ui-bundle.js")
    assert js.status_code == 200
    assert len(js.content) > 500_000
    css = client.get("/api/docs-assets/swagger-ui.css")
    assert css.status_code == 200
    assert len(css.content) > 50_000


def test_storage_paths_default_to_program_root(client, admin_token, tmp_path):
    from backend import config as cfgmod

    cfg = cfgmod.load_config()
    keys = ("models_dir", "platforms_dir", "llama_dir", "llama_bin")
    old = {k: cfg.get(k) for k in keys}
    try:
        r = client.get("/api/system/storage", headers=auth(admin_token))
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["defaults"]["models_dir"] == str(cfgmod.BASE_DIR / "models")
        assert body["defaults"]["platforms_dir"] == str(cfgmod.BASE_DIR / "platforms")
        assert not body["defaults"]["models_dir"].startswith("D:\\AI\\models"), body

        models = tmp_path / "models"
        platforms = tmp_path / "platforms"
        r = client.put("/api/system/storage", headers=auth(admin_token),
                       json={"models_dir": str(models), "platforms_dir": str(platforms)})
        assert r.status_code == 409
        from tests.conftest import run_danger
        r = run_danger(client, auth(admin_token), "system.storage.update", "storage",
                       {"models_dir": str(models), "platforms_dir": str(platforms)})
        assert r.status_code == 200, r.text
        body = r.json().get("result", r.json())
        assert body["models_dir"] == str(models) and models.is_dir()
        assert body["platforms_dir"] == str(platforms) and platforms.is_dir()
        assert body["llama_dir"] == str(platforms / "llama.cpp")

        r = client.post("/api/danger/preview", headers=auth(admin_token), json={
            "operation": "system.storage.update", "target_id": "storage",
            "payload": {"models_dir": "relative/models"}})
        bad = client.put("/api/system/storage", headers=auth(admin_token),
                         json={"models_dir": "relative/models"})
        assert bad.status_code == 409
    finally:
        cfg = cfgmod.load_config()
        for key, value in old.items():
            if value is not None:
                cfg[key] = value
        cfgmod.save_config(cfg)


def test_frontend_settings_follow_access_host(client, admin_token):
    import pytest

    from backend import config as cfgmod
    from backend.services import netinfo

    lan_ip = netinfo.lan_ip()
    if not lan_ip:
        pytest.skip("当前环境没有可用的局域网地址")

    cfg = cfgmod.load_config()
    old = cfg.get("serve_frontend")
    old_port = cfg.get("port")
    cfg["serve_frontend"] = True
    cfg["port"] = 9100
    cfg["shortcut_mode"] = "lan"
    cfg["shortcut_lan_ip"] = lan_ip
    cfgmod.save_config(cfg)
    try:
        r = client.get("/api/system/settings", headers={
            **auth(admin_token),
            "Host": f"{lan_ip}:9100",
        })
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["frontend_url"] == f"http://{lan_ip}:9100/"
        assert body["frontend_url_auto"] is True

        r = client.get("/api/system/settings", headers={
            **auth(admin_token),
            "Host": "127.0.0.1:9100",
        })
        assert r.status_code == 200, r.text
        body = r.json()
        # 本机打开控制台时，前端按钮默认走局域网（跟随桌面图标地址偏好）
        assert body["frontend_url"] == f"http://{lan_ip}:9100/"
        assert body["request_origin"] == "http://127.0.0.1:9100"

        r = client.get("/api/system/settings", headers={
            **auth(admin_token),
            "Host": "ai.example.com",
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "ai.example.com",
        })
        assert r.status_code == 200, r.text
        assert r.json()["frontend_url"] == "https://ai.example.com/"
    finally:
        cfg = cfgmod.load_config()
        cfg["serve_frontend"] = bool(old)
        if old_port is not None:
            cfg["port"] = old_port
        cfgmod.save_config(cfg)


def test_model_select_requires_downloaded_file(client, admin_token, tmp_path):
    from backend import config as cfgmod

    cfg = cfgmod.load_config()
    old = cfg.get("models_dir")
    cfg["models_dir"] = str(tmp_path / "models")
    tmp_path.joinpath("models").mkdir()
    cfgmod.save_config(cfg)
    try:
        r = client.post("/api/models/select", headers=auth(admin_token), json={"key": "1.5b"})
        assert r.status_code == 400, r.text
        assert "下载" in r.json()["detail"]
    finally:
        cfg = cfgmod.load_config()
        cfg["models_dir"] = old
        cfgmod.save_config(cfg)


def test_frontend_model_dropdown_contract():
    """模型下拉只能展示已下载模型，且不再出现加载状态后缀。"""
    from pathlib import Path

    source = "".join(p.read_text(encoding="utf-8") for p in sorted((Path(__file__).parents[1] / "frontend").glob("*.js")))
    assert "m.downloaded !== false" in source
    assert "modelState(" not in source
    assert "未加载" not in source
    assert "先在控制台加载" not in source
    assert "/api/models/select" in source
    assert "body: JSON.stringify({ key })" not in source


def test_platform_multimodal_labels():
    from backend.services.platforms import PLATFORMS

    labels = {k: v.get("multimodal", "") for k, v in PLATFORMS.items()}
    assert labels["vllm"] == "多模态"
    assert labels["ollama"] == "多模态（部分）"
    assert labels["lmstudio"] == "多模态（部分）"
    assert labels["llama.cpp"] == ""


def test_frontend_web_toggle_contract():
    from pathlib import Path

    root = Path(__file__).parents[1]
    html = (root / "frontend" / "index.html").read_text(encoding="utf-8")
    js = "".join(p.read_text(encoding="utf-8") for p in sorted((root / "frontend").glob("*.js")))
    assert 'id="webBtn"' in html
    assert "联网" in html
    assert "web: !!request.web" in js
    assert "renderWebTags" in js
    assert "renderWebNote" in js
    assert "正在思考" in js


def test_frontend_home_suggestions_contract():
    """对话模式首页应保留四条通用入门建议。"""
    from pathlib import Path

    root = Path(__file__).parents[1]
    js = "".join(p.read_text(encoding="utf-8") for p in sorted((root / "frontend").glob("*.js")))
    for label in ["写一份工作总结", "解释一个技术概念", "帮我润色一段文字", "写一个 Python 脚本"]:
        assert label in js


def test_frontend_chat_deep_link_contract():
    """每一段对话都应能通过 /chat/<id> 直接打开。"""
    from pathlib import Path

    root = Path(__file__).parents[1]
    js = "".join(p.read_text(encoding="utf-8") for p in sorted((root / "frontend").glob("*.js")))
    html = (root / "frontend" / "index.html").read_text(encoding="utf-8")
    main = (root / "backend" / "main.py").read_text(encoding="utf-8")
    assert "chatIdFromUrl" in js
    assert "syncChatUrl" in js
    assert 'history.pushState' in js
    assert 'addEventListener("popstate"' in js
    assert 'href="/app.css' in html
    assert 'src="/core.js' in html
    assert '@app.get("/chat/{conversation_id}")' in main


def test_chat_deep_link_route_registered(client):
    r = client.get("/chat/1", follow_redirects=False)
    assert r.status_code in (307, 308)
    assert "/console" in r.headers.get("location", "")


def test_admin_requests_search_by_conversation_id(client, admin_token):
    """调用记录可以按 conversation_id 和会话名称搜索，并返回会话标题。"""
    import asyncio
    import time

    from backend.db import execute

    title = "这是一个用于后台检索的超长会话名称"

    async def insert():
        now = time.time()
        cid = await execute(
            "INSERT INTO conversations(user_id,title,model,system_prompt,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?)", (1, title, "test-model", "", now, now))
        rid = await execute(
            "INSERT INTO requests(trace_id,user_id,conversation_id,provider,model,status,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            ("uatconv0001", 1, cid, "local", "test-model", "ok", now))
        return cid, rid

    cid, rid = asyncio.run(insert())
    try:
        for q in (str(cid), f"#{cid}", "后台检索的超长会话"):
            r = client.get("/api/admin/requests", params={"q": q}, headers=auth(admin_token))
            assert r.status_code == 200, r.text
            assert r.json()["total"] == 1
            row = r.json()["items"][0]
            assert row["conversation_id"] == cid
            assert row["conversation_title"] == title
            assert row["username"] == "admin"
        # 其他用例可能也留下 admin 的调用记录，这里只验证能搜到目标行。
        r = client.get("/api/admin/requests", params={"q": "admin"}, headers=auth(admin_token))
        assert r.status_code == 200, r.text
        assert any(x["conversation_id"] == cid for x in r.json()["items"])
        detail = client.get(f"/api/admin/requests/{rid}", headers=auth(admin_token))
        assert detail.status_code == 200, detail.text
        req = detail.json()["request"]
        assert req["username"] == "admin"
        assert req["conversation_title"] == title
    finally:
        asyncio.run(execute("DELETE FROM requests WHERE id=?", (rid,)))
        asyncio.run(execute("DELETE FROM conversations WHERE id=?", (cid,)))


def test_admin_overview_counts_platform_calls_as_local(client, admin_token):
    """直接命中 Ollama 等本地平台的 provider 是平台名，概览不能算成云端。"""
    import asyncio
    import time

    from backend.db import execute

    before = client.get("/api/admin/overview", headers=auth(admin_token)).json()

    async def insert():
        now = time.time()
        return await execute(
            "INSERT INTO requests(trace_id,user_id,provider,model,status,decision_json,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            ("uatlocal0001", 1, "Ollama", "qwen2.5:0.5b", "ok",
             json.dumps({"strategy": "platform", "provider": "Ollama"}), now))

    rid = asyncio.run(insert())
    try:
        after = client.get("/api/admin/overview", headers=auth(admin_token)).json()
        assert after["count"] == before["count"] + 1
        assert after["local_calls"] == before["local_calls"] + 1
        assert after["cloud_calls"] == before["cloud_calls"]
    finally:
        asyncio.run(execute("DELETE FROM requests WHERE id=?", (rid,)))


def test_runtime_port_prefers_listen_port_over_stale_config(monkeypatch):
    from backend.services import netinfo, scheduler

    monkeypatch.setenv("WORKBENCH_PORT", "9200")
    assert netinfo.runtime_port({"port": 9000}) == 9200
    assert scheduler._local_api_base() == "http://127.0.0.1:9200"


def test_lan_api_address_is_not_loopback(monkeypatch):
    from starlette.requests import Request

    from backend.services import netinfo

    monkeypatch.setenv("WORKBENCH_PORT", "9100")
    monkeypatch.setattr(netinfo, "lan_ip", lambda: "192.168.5.38")
    scope = {
        "type": "http", "method": "GET", "scheme": "http", "path": "/api/api-keys/context",
        "query_string": b"", "headers": [(b"host", b"127.0.0.1:9100")],
        "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", 9100),
    }
    data = netinfo.detect(Request(scope))
    assert data["scope"] == "local"
    assert data["local_base"] == "http://127.0.0.1:9100/v1"
    assert data["lan_base"] == "http://192.168.5.38:9100/v1"



def test_backup_list_and_existing_download(client, admin_token):
    r = client.get("/api/system/backups", headers=auth(admin_token))
    assert r.status_code == 200
    items = r.json()["items"]
    assert items
    name = items[0]["name"]
    r2 = client.get("/api/system/backups/" + name, headers=auth(admin_token))
    assert r2.status_code == 200
    assert r2.headers["content-type"].startswith("application/zip")


def test_migration_archive_has_app_and_data(client, admin_token):
    r = client.post("/api/system/migration", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        names = set(z.namelist())
        assert {"run.py", "backend/main.py", "data/workbench.db", "data/secret.key", "migrate.ps1", "一键迁移-双击我.bat"}.issubset(names)
        manifest = json.loads(z.read("migration-manifest.json"))
        assert manifest["format"] == "workbench-migration"
        assert manifest["includes_models"] is False
        assert "data/workbench.db" in manifest["files"]
        assert not any("xiaogpt" in name.lower() for name in names)
        cfg = json.loads(z.read("data/config.json"))
        assert "xiaogpt_dir" not in cfg


def test_local_platforms_have_individual_deploy_actions(client, admin_token):
    r = client.get("/api/system/local-deploy", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["github_proxy"] == "auto"
    items = {p["key"]: p for p in data["platforms"]}
    assert {"llama.cpp", "ollama", "vllm", "lmstudio", "custom"}.issubset(items)
    for key, item in items.items():
        assert "install" in item
        assert "action_label" in item
        assert "deployable" in item
        if key != "custom":
            assert item["action"] in ("install", "start", "running", "unsupported", "manual", "guide")
    assert items["custom"]["action"] == "test"


def test_platform_deploy_endpoint_accepts_audit(client, admin_token, monkeypatch):
    from backend.services import platform_deploy
    calls = []

    async def fake_deploy(key, force=False, endpoint=""):
        calls.append((key, force, endpoint))
        return {"ok": True, "msg": "ok"}

    monkeypatch.setattr(platform_deploy, "deploy", fake_deploy)
    r = client.post("/api/system/local-platforms/custom/deploy?endpoint=http%3A%2F%2F127.0.0.1%3A9999",
                    headers=auth(admin_token))
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    r = client.post("/api/system/local-platforms/nope/deploy", headers=auth(admin_token))
    assert r.status_code == 404


def test_platform_progress_rejects_unknown(client, admin_token):
    r = client.get("/api/system/local-platforms/nope/progress", headers=auth(admin_token))
    assert r.status_code == 404


def test_platform_cancel_endpoint(client, admin_token):
    r = client.post("/api/system/local-platforms/nope/cancel", headers=auth(admin_token))
    assert r.status_code == 404
    r = client.post("/api/system/local-platforms/ollama/cancel", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is False and "没有在部署" in body["msg"]


def test_migration_archive_accepts_legacy_get(client, admin_token):    # 旧版控制台缓存用 GET，新版用 POST；两种都要能生成迁移包。
    r = client.get("/api/system/migration", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/zip")


def test_migration_saves_to_default_folder(client, admin_token):
    r = client.post("/api/system/migration?save=1", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["kind"] == "migration"
    assert d["name"].startswith("workbench-migrate-")
    assert d["directory"].endswith("migrations")
    assert d["path"].endswith(d["name"])
    from pathlib import Path
    path = Path(d["path"])
    assert path.exists() and path.stat().st_size > 0
    r2 = client.get(d["download_url"], headers=auth(admin_token))
    assert r2.status_code == 200
    assert r2.headers["content-type"].startswith("application/zip")


def test_share_package_has_code_but_no_user_data(client, admin_token):
    r = client.post("/api/system/share?save=1", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["kind"] == "share"
    assert d["includes_data"] is False
    assert d["directory"].endswith("shares")
    with zipfile.ZipFile(io.BytesIO(client.get(d["download_url"], headers=auth(admin_token)).content)) as z:
        names = set(z.namelist())
        assert {"backend/main.py", "frontend/index.html", "run.py", "start.ps1", "一键开始-双击我.bat"}.issubset(names)
        for forbidden in ("data/workbench.db", "data/secret.key", "data/config.json", "data/auth_providers.json"):
            assert forbidden not in names
        assert not any(name.startswith(("models/", ".venv/", "llama/", "data/")) for name in names)
        assert not any("xiaogpt" in name.lower() for name in names)
        manifest = json.loads(z.read("share-manifest.json"))
        assert manifest["format"] == "workbench-share"
        assert manifest["includes_data"] is False
        assert manifest["includes_models"] is False


def test_kb_text_search_settings_and_delete(client, admin_token):
    client.cookies.clear()
    r = client.get("/api/kb", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    before = r.json()["count"]

    r = client.post("/api/kb/text", headers=auth(admin_token), data={
        "title": "退款政策 FAQ",
        "content": "退款申请通过后，一般三到五个工作日到账。\n\n超过七天未到账，请联系客服核查。",
    })
    assert r.status_code == 200, r.text
    doc = r.json()
    assert doc["chunks"] >= 1

    r = client.post("/api/kb/text", headers=auth(admin_token), data={
        "title": "售后会议纪要",
        "content": "会议结论：退款审核时限从 48 小时缩短到 24 小时。",
    })
    assert r.status_code == 200, r.text
    other = r.json()

    r = client.get("/api/kb/search", headers=auth(admin_token), params={"q": "退款几天到账？"})
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert items and items[0]["doc_id"] == doc["id"]
    assert items[0]["title"] == "退款政策 FAQ"
    assert "到账" in items[0]["snippet"]
    assert any(x["doc_id"] == other["id"] for x in items)

    r = client.post("/api/kb/settings", headers=auth(admin_token), params={"enabled": "true", "top_k": 3})
    assert r.status_code == 200, r.text
    assert client.get("/api/kb", headers=auth(admin_token)).json()["enabled"] is True

    # 备份 -> 删除 -> 恢复：同名文档在恢复时跳过，避免重复。
    r = client.get("/api/kb/export", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    backup = r.json()
    assert backup["format"] == "workbench-kb-backup"
    assert backup["count"] >= 2
    assert any(d["title"] == "退款政策 FAQ" and "到账" in d["content"] for d in backup["docs"])

    for doc_id in (doc["id"], other["id"]):
        r = client.delete(f"/api/kb/{doc_id}", headers=auth(admin_token))
        assert r.status_code == 409, r.text
        assert r.json()["code"] == "danger_confirmation_required"
        r = run_danger(client, auth(admin_token), "admin.kb.delete", str(doc_id))
        assert r.status_code == 200, r.text
    assert client.get("/api/kb", headers=auth(admin_token)).json()["count"] == before

    backup_bytes = json.dumps(backup, ensure_ascii=False).encode()
    r = client.post("/api/kb/restore", headers=auth(admin_token),
                    files={"file": ("kb-backup.json", backup_bytes, "application/json")})
    assert r.status_code == 200, r.text
    restored = r.json()
    assert restored["added"] >= 2
    assert restored["failed"] == 0
    assert client.get("/api/kb", headers=auth(admin_token)).json()["count"] == before + restored["added"]

    # 再恢复一次应全部跳过，不会产生重复文档。
    r = client.post("/api/kb/restore", headers=auth(admin_token),
                    files={"file": ("kb-backup.json", backup_bytes, "application/json")})
    assert r.status_code == 200, r.text
    assert r.json()["skipped"] >= 2

    # 清理：只删本次测试恢复出来的两篇文档。
    rows = client.get("/api/kb", headers=auth(admin_token)).json()["docs"]
    for row in rows:
        if row["title"] in ("退款政策 FAQ", "售后会议纪要"):
            old = client.delete(f"/api/kb/{row['id']}", headers=auth(admin_token))
            assert old.status_code == 409 and old.json()["code"] == "danger_confirmation_required"
            ok = run_danger(client, auth(admin_token), "admin.kb.delete", str(row["id"]))
            assert ok.status_code == 200, ok.text
    assert client.get("/api/kb", headers=auth(admin_token)).json()["count"] == before
