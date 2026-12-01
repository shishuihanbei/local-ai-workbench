"""0.10.12.0：URL / ZIP 入库、工具按角色可见、模板与调用记录。"""
from __future__ import annotations

import asyncio
import io
import json
import zipfile

from backend.services import custom_tools, kb_ingest
from tests.conftest import auth


def _zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return buf.getvalue()


def test_html_to_text_drops_script_and_head():
    title, body = kb_ingest.html_to_text(
        "<html><head><title>退款说明</title><style>.x{}</style></head>"
        "<body><h1>退款政策</h1><script>var a=1</script>"
        "<p>订单支付成功后 7 天内可申请。</p></body></html>")
    assert title == "退款说明"
    assert "退款政策" in body and "7 天" in body
    assert "var a" not in body and ".x{}" not in body


def test_extract_zip_only_text_files():
    raw = _zip({"docs/说明.md": "# 标题\n正文", "docs/图.png": "x", "run.exe": "MZ"})
    items = kb_ingest.extract_zip(raw)
    assert len(items) == 1
    assert items[0]["title"] == "说明.md"


def test_extract_zip_rejects_garbage():
    try:
        kb_ingest.extract_zip(b"not a zip")
    except ValueError as exc:
        assert "ZIP" in str(exc)
    else:
        raise AssertionError("应该拒绝非 ZIP 内容")


def test_migration_030_adds_roles_column(client):
    from backend.db import fetch_all

    cols = asyncio.run(fetch_all("PRAGMA table_info(custom_tools)"))
    assert "roles" in {r["name"] for r in cols}


def test_normalize_roles_and_visibility():
    assert custom_tools.normalize_roles("") == ""
    assert custom_tools.normalize_roles("all") == ""
    assert custom_tools.normalize_roles("user,admin,user") == "admin,user"
    try:
        custom_tools.normalize_roles("guest")
    except ValueError as exc:
        assert "admin" in str(exc)
    else:
        raise AssertionError("未知角色应该报错")

    assert custom_tools.role_allowed({"roles": ""}, "user")
    assert custom_tools.role_allowed({"roles": "admin"}, "admin")
    assert not custom_tools.role_allowed({"roles": "admin"}, "user")


def test_validate_rejects_bad_roles():
    base = {"name": "draw", "url": "http://127.0.0.1:8188/prompt", "headers": "{}",
            "params_schema": '{"type":"object","properties":{}}', "timeout": 20,
            "roles": "guest"}
    assert "角色" in custom_tools.validate(base)
    assert custom_tools.validate({**base, "roles": "user"}) == ""


def test_kb_import_zip_endpoint(client, admin_token):
    files = {"handbook.md": "产品手册：退款要在 7 天内申请。",
             "faq.txt": "常见问题：发票可在订单页下载。"}
    r = client.post("/api/kb/import/zip", headers=auth(admin_token),
                    files={"file": ("docs.zip", _zip(files), "application/zip")})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["added"] == 2 and data["failed"] == 0
    # 再传一次：同名文档跳过，不会重复入库
    r2 = client.post("/api/kb/import/zip", headers=auth(admin_token),
                     files={"file": ("docs.zip", _zip(files), "application/zip")})
    assert r2.status_code == 200, r2.text
    assert r2.json()["skipped"] == 2 and r2.json()["added"] == 0

    docs = client.get("/api/kb?scope=global", headers=auth(admin_token)).json()["docs"]
    assert {"handbook.md", "faq.txt"} <= {d.get("title") for d in docs}


def test_kb_import_url_validation(client, admin_token):
    r = client.post("/api/kb/import/url", headers=auth(admin_token), json={"url": "ftp://x/y"})
    assert r.status_code == 400
    assert "http" in r.json()["detail"]


def test_kb_import_url_adds_document(client, admin_token, monkeypatch):
    async def fake_fetch(url):
        return {"url": "https://example.com/a", "final_url": "https://example.com/a",
                "title": "示例网页", "text": "网页正文：支持七天无理由退货。", "chars": 16}

    monkeypatch.setattr(kb_ingest, "fetch_url_text", fake_fetch)
    r = client.post("/api/kb/import/url", headers=auth(admin_token),
                    json={"url": "https://example.com/a", "title": "网页导入测试"})
    assert r.status_code == 200, r.text
    item = r.json()
    assert item["title"] == "网页导入测试" and item["chunks"] >= 1


def test_tool_templates_endpoint(client, admin_token):
    d = client.get("/api/admin/tools/templates", headers=auth(admin_token)).json()
    names = {x["name"] for x in d["items"]}
    assert {"generate_image", "comfyui_text2image"} <= names
    assert all(x.get("body_template") for x in d["items"])


def test_tool_calls_endpoint_shape(client, admin_token):
    d = client.get("/api/admin/tools/calls?limit=5", headers=auth(admin_token)).json()
    assert isinstance(d["items"], list)
    for it in d["items"]:
        assert {"name", "status", "dur_ms", "username", "created_at"} <= set(it)


def test_tool_roles_roundtrip(client, admin_token):
    body = {
        "name": "pytest_admin_only", "title": "仅管理员", "description": "测试角色可见",
        "method": "POST", "url": "http://127.0.0.1:9/none", "headers": "{}",
        "params_schema": '{"type":"object","properties":{}}', "body_template": "{}",
        "timeout": 5, "allow_hosts": "127.0.0.1", "enabled": True, "sort": 5,
        "roles": "admin",
    }
    r = client.post("/api/admin/tools", headers=auth(admin_token), json=body)
    assert r.status_code == 200, r.text
    tid = r.json()["item"]["id"]
    assert r.json()["item"]["roles"] == "admin"
    users = asyncio.run(custom_tools.list_rows(role="user"))
    assert "pytest_admin_only" not in {x["name"] for x in users}
    admins = asyncio.run(custom_tools.list_rows(role="admin"))
    assert "pytest_admin_only" in {x["name"] for x in admins}
    client.delete(f"/api/admin/tools/{tid}", headers=auth(admin_token))


def test_console_static_tokens(client):
    html = client.get("/console/").text
    assert 'id="kbImportUrl"' in html and 'id="kbImportZip"' in html
    assert 'id="toolRoles"' in html and 'id="toolTemplate"' in html
    assert 'id="toolCallRows"' in html
    js = client.get("/console/panels/tools.js").text
    assert "applyToolTemplate" in js and "loadToolCalls" in js
    content = client.get("/console/panels/content.js").text
    assert "importKbUrl" in content and "importKbZip" in content
