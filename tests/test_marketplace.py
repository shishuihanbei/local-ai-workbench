"""扩展市场：Registry 校验、固定 ref、sha256、ZIP 安全、安装待审批与更新检测。"""
from __future__ import annotations

import hashlib
import io
import json
import zipfile

import pytest

from backend.services import marketplace
from tests.conftest import auth, run_danger


def install(client, h, slug, type=""):
    return run_danger(client, h, "admin.market.install", slug, {"type": type})


def uninstall(client, h, slug, type=""):
    return run_danger(client, h, "admin.market.uninstall", slug, {"type": type})


def delete_registry(client, h, rid):
    return run_danger(client, h, "admin.market.registry.delete", rid)


def reset(client, h) -> None:
    """测试库是会话级共享的：每个用例先把上一轮的源和安装记录清干净。"""
    for reg in client.get("/api/admin/marketplace", headers=h).json()["registries"]:
        delete_registry(client, h, reg["id"])
    for inst in client.get("/api/admin/marketplace", headers=h).json()["installed"]:
        uninstall(client, h, inst["slug"], inst["type"])


def registry(items: list[dict], name: str = "测试源") -> str:
    return json.dumps({"schema": marketplace.SCHEMA, "name": name, "items": items}, ensure_ascii=False)


def skill_item(**over) -> dict:
    base = {
        "slug": "note-taker",
        "type": "skill",
        "name": "笔记助手",
        "description": "把聊天整理成笔记",
        "version": "1.0.0",
        "tags": ["办公"],
        "source": {"kind": "inline", "files": {
            "SKILL.md": "---\nname: note-taker\ndescription: 整理笔记\nversion: 1.0.0\n---\n\n# 笔记\n\n按主题整理。\n",
            "references/tips.md": "先分层再合并。\n",
        }},
    }
    base.update(over)
    return base


def agent_item(**over) -> dict:
    base = {
        "slug": "market-agent",
        "type": "agent",
        "name": "市场智能体",
        "description": "市场里装的智能体",
        "version": "2.0.0",
        "tags": ["写作"],
        "source": {"kind": "inline", "manifest": {
            "schema": "workbench.agent/v1",
            "slug": "market-agent",
            "name": "市场智能体",
            "system_prompt": "你是市场安装的助手。先给结论再给理由。",
            "version": "2.0.0",
        }},
    }
    base.update(over)
    return base


def zip_bytes(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return buf.getvalue()


# ---------------------------------------------------------------- 目录解析

def test_featured_catalog_offline(client, admin_token):
    h = auth(admin_token)
    data = client.get("/api/admin/marketplace", headers=h).json()
    slugs = {i["slug"] for i in data["items"]}
    assert "doc-outline" in slugs and "weekly-report" in slugs
    assert all(i["_registry_name"] == "精选" for i in data["items"])
    assert data["items"][0]["installed"] is False


def test_parse_registry_rejects_bad_ref():
    bad = skill_item(source={"kind": "github", "repo": "o/r", "ref": "main"})
    with pytest.raises(ValueError) as exc:
        marketplace.parse_registry(registry([bad]))
    assert "固定 tag" in str(exc.value)


def test_parse_registry_requires_sha_for_url():
    item = skill_item(source={"kind": "url", "url": "https://x/y.zip"})
    with pytest.raises(ValueError) as exc:
        marketplace.parse_registry(registry([item]))
    assert "sha256" in str(exc.value)


def test_parse_registry_schema_and_limits():
    with pytest.raises(ValueError):
        marketplace.parse_registry('{"schema":"other","items":[]}')
    with pytest.raises(ValueError):
        marketplace.parse_registry(json.dumps({"schema": marketplace.SCHEMA, "items": "no"}))
    ok = marketplace.parse_registry(registry([skill_item()]))
    assert ok["items"][0]["slug"] == "note-taker"


# ---------------------------------------------------------------- 自定义源

def test_custom_registry_file_source_and_search(client, admin_token, tmp_path):
    h = auth(admin_token)
    reset(client, h)
    path = tmp_path / "reg.json"
    path.write_text(registry([skill_item(), agent_item()]), encoding="utf-8")

    res = client.post("/api/admin/marketplace/registries", headers=h,
                      json={"name": "本地源", "kind": "file", "url": str(path)})
    assert res.status_code == 200, res.text
    rid = res.json()["id"]

    data = client.get("/api/admin/marketplace", headers=h).json()
    assert "本地源" in {r["name"] for r in data["registries"]}
    assert {"note-taker", "market-agent"} <= {i["slug"] for i in data["items"]}

    only_agent = client.get("/api/admin/marketplace", headers=h, params={"type": "agent"}).json()
    assert [i["slug"] for i in only_agent["items"] if i["_registry_name"] == "本地源"] == ["market-agent"]

    hit = client.get("/api/admin/marketplace", headers=h, params={"q": "笔记"}).json()
    assert {i["slug"] for i in hit["items"] if i["_registry_name"] == "本地源"} == {"note-taker"}

    detail = client.get("/api/admin/marketplace/items/note-taker", headers=h)
    assert detail.status_code == 200
    assert detail.json()["type"] == "skill"

    assert client.get("/api/admin/marketplace/items/nope", headers=h).status_code == 404

    # 停用后目录里不再出现
    assert client.patch(f"/api/admin/marketplace/registries/{rid}", headers=h,
                        json={"enabled": False}).status_code == 200
    data2 = client.get("/api/admin/marketplace", headers=h).json()
    assert "note-taker" not in {i["slug"] for i in data2["items"]}

    assert client.delete(f"/api/admin/marketplace/registries/{rid}", headers=h).status_code == 409
    assert delete_registry(client, h, rid).status_code == 200
    assert client.delete(f"/api/admin/marketplace/registries/{rid}", headers=h).status_code == 409


def test_add_registry_validation(client, admin_token, tmp_path):
    h = auth(admin_token)
    reset(client, h)
    assert client.post("/api/admin/marketplace/registries", headers=h,
                       json={"name": "", "kind": "json", "url": "https://a/b"}).status_code == 400
    assert client.post("/api/admin/marketplace/registries", headers=h,
                       json={"name": "x", "kind": "json", "url": "ftp://a/b"}).status_code == 400
    assert client.post("/api/admin/marketplace/registries", headers=h,
                       json={"name": "x", "kind": "file", "url": str(tmp_path / "no.json")}).status_code == 400


# ---------------------------------------------------------------- 安装

def test_install_inline_skill_pending_then_approve(client, admin_token, tmp_path):
    h = auth(admin_token)
    reset(client, h)
    path = tmp_path / "reg.json"
    path.write_text(registry([skill_item()]), encoding="utf-8")
    rid = client.post("/api/admin/marketplace/registries", headers=h,
                      json={"name": "本地源", "kind": "file", "url": str(path)}).json()["id"]
    assert rid

    assert client.post("/api/admin/marketplace/install", headers=h, json={"slug": "note-taker"}).status_code == 409
    res = install(client, h, "note-taker")
    assert res.status_code == 200, res.text
    body = res.json()
    payload = body.get("result") if isinstance(body.get("result"), dict) else body
    assert payload.get("status") == "pending"
    assert payload.get("approve_path") == "skills"

    skills = client.get("/api/admin/agent-skills", headers=h).json()["items"]
    row = [s for s in skills if s["slug"] == "note-taker"]
    assert row, "安装后应出现在技能列表"
    assert row[0]["status"] in ("pending", "approved")

    data = client.get("/api/admin/marketplace", headers=h).json()
    row = [i for i in data["items"] if i["slug"] == "note-taker"][0]
    assert row["installed"] is True

    inst = [i for i in data["installed"] if i["slug"] == "note-taker"][0]
    assert inst["type"] == "skill" and inst["status"] == "pending"
    assert len(inst["sha256"]) == 64

    # 卸载 = 连同技能一起删掉
    assert client.delete("/api/admin/marketplace/installed/note-taker", headers=h).status_code == 409
    assert uninstall(client, h, "note-taker").status_code == 200
    assert not [s for s in client.get("/api/admin/agent-skills", headers=h).json()["items"]
                if s["slug"] == "note-taker"]
    assert client.delete("/api/admin/marketplace/installed/note-taker", headers=h).status_code == 409


def test_install_inline_agent_creates_template(client, admin_token, tmp_path):
    h = auth(admin_token)
    reset(client, h)
    path = tmp_path / "reg.json"
    path.write_text(registry([agent_item()]), encoding="utf-8")
    client.post("/api/admin/marketplace/registries", headers=h,
                json={"name": "本地源", "kind": "file", "url": str(path)})

    res = install(client, h, "market-agent")
    assert res.status_code == 200, res.text
    assert res.json().get("approve_path") == "agents"
    templates = client.get("/api/admin/agent-templates", headers=h).json()["items"]
    assert [t["slug"] for t in templates if t["slug"] == "market-agent"]

    approved = client.post("/api/admin/agent-templates/market-agent/approve", headers=h)
    assert approved.status_code == 200, approved.text
    assert approved.json()["agent_id"]

    data = client.get("/api/admin/marketplace", headers=h).json()
    inst = [i for i in data["installed"] if i["slug"] == "market-agent"][0]
    assert inst["status"] == "approved"


def test_update_detection(client, admin_token, tmp_path):
    h = auth(admin_token)
    reset(client, h)
    path = tmp_path / "reg.json"
    path.write_text(registry([skill_item()]), encoding="utf-8")
    client.post("/api/admin/marketplace/registries", headers=h,
                json={"name": "本地源", "kind": "file", "url": str(path)})
    assert install(client, h, "note-taker").status_code == 200

    path.write_text(registry([skill_item(version="1.2.0")]), encoding="utf-8")
    assert client.post("/api/admin/marketplace/refresh", headers=h).status_code == 200
    data = client.get("/api/admin/marketplace", headers=h).json()
    row = [i for i in data["items"] if i["slug"] == "note-taker"][0]
    assert row["update_available"] is True
    assert row["installed_version"] == "1.0.0"


def test_install_zip_github_style_layout(client, admin_token, tmp_path, monkeypatch):
    """GitHub 包结构：<repo>-<ref>/SKILL.md，用猴子补丁顶掉网络。"""
    h = auth(admin_token)
    payload = zip_bytes({
        "demo-v1.0.0/SKILL.md": "---\nname: zip-skill\ndescription: 从包安装\nversion: 1.0.0\n---\n\n正文\n",
        "demo-v1.0.0/references/a.md": "参考\n",
    })
    sha = hashlib.sha256(payload).hexdigest()

    def fake_download(url, dest, expect_sha=""):
        dest.write_bytes(payload)
        return sha

    monkeypatch.setattr(marketplace, "_download", fake_download)
    item = skill_item(slug="zip-skill", name="包技能", source={
        "kind": "url", "url": "https://example.com/demo.zip", "sha256": sha})
    path = tmp_path / "reg.json"
    path.write_text(registry([item]), encoding="utf-8")
    client.post("/api/admin/marketplace/registries", headers=h,
                json={"name": "本地源", "kind": "file", "url": str(path)})

    res = install(client, h, "zip-skill")
    assert res.status_code == 200, res.text
    body = res.json().get("result", res.json())
    assert body["target_slug"] == "zip-skill"
    assert [s for s in client.get("/api/admin/agent-skills", headers=h).json()["items"]
            if s["slug"] == "zip-skill"]


def test_install_zip_rejects_traversal(client, admin_token, tmp_path, monkeypatch):
    h = auth(admin_token)
    reset(client, h)
    payload = zip_bytes({"SKILL.md": "---\nname: evil\ndescription: x\n---\n", "../../evil.txt": "x"})
    sha = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(marketplace, "_download",
                        lambda url, dest, expect_sha="": (dest.write_bytes(payload), sha)[1])
    item = skill_item(slug="evil", source={"kind": "url", "url": "https://e/x.zip", "sha256": sha})
    path = tmp_path / "reg.json"
    path.write_text(registry([item]), encoding="utf-8")
    client.post("/api/admin/marketplace/registries", headers=h,
                json={"name": "本地源", "kind": "file", "url": str(path)})
    res = install(client, h, "evil")
    assert res.status_code == 400 or res.status_code == 500
    assert not [s for s in client.get("/api/admin/agent-skills", headers=h).json()["items"]
                if s["slug"] == "evil"]


def test_download_sha_mismatch(tmp_path, monkeypatch):
    payload = b"hello"

    class Resp:
        status_code = 200

        def iter_bytes(self, n):
            yield payload

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    class Client:
        def __init__(self, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def stream(self, *a, **kw):
            return Resp()

    monkeypatch.setattr(marketplace.httpx, "Client", Client)
    dest = tmp_path / "a.zip"
    with pytest.raises(RuntimeError) as exc:
        marketplace._download("https://x/y.zip", dest, "0" * 64)
    assert "sha256" in str(exc.value)
    assert not dest.exists()
