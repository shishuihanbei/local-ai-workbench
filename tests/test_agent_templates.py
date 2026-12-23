"""Agent 模板（Workbench Agent Template Manifest）：schema 校验、落成智能体与冲突处理。"""
from __future__ import annotations

import json

import pytest

from tests.conftest import run_danger


def _payload(res):
    body = res.json()
    return body.get("result") if isinstance(body.get("result"), dict) else body


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


def manifest(**over) -> dict:
    base = {
        "schema": "workbench.agent/v1",
        "slug": "research-analyst",
        "name": "投研助手",
        "description": "按行业拆解财报，先给结论再给证据",
        "avatar": "📈",
        "model": "",
        "system_prompt": "你是严谨的投研分析师。先给结论，再列证据和反例，数字必须标出处。",
        "skills": ["summary"],
        "tools": {"web": True, "kb": True, "docgen": "docx"},
        "greeting": "把公司或行业发我，我先拆成关键问题。",
        "suggestions": ["拆解这份年报", "对比两家同行"],
        "permissions": [],
        "version": "1.0.0",
        "license": "MIT",
    }
    base.update(over)
    return base


def test_import_approve_creates_agent(client, admin_token, tmp_path):
    h = auth(admin_token)
    res = client.post("/api/admin/agent-templates/import", headers=h,
                      json={"source": json.dumps(manifest(), ensure_ascii=False)})
    assert res.status_code == 200, res.text
    item = res.json()
    assert item["slug"] == "research-analyst"
    assert item["status"] == "pending"
    assert item["agent_id"] is None
    assert item["warnings"] == [] or all("模型" in w for w in item["warnings"])

    # 待审批不进智能体列表
    agents = client.get("/api/admin/agents", headers=h).json()["items"]
    assert all(a["name"] != "投研助手" for a in agents)

    approved = client.post("/api/admin/agent-templates/research-analyst/approve", headers=h)
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"
    agent_id = approved.json()["agent_id"]
    assert agent_id

    agents2 = client.get("/api/admin/agents", headers=h).json()["items"]
    row = [a for a in agents2 if a["id"] == agent_id]
    assert row, "批准后应生成智能体"
    assert row[0]["name"] == "投研助手"
    assert "投研分析师" in row[0]["system_prompt"]
    assert "可用技能" in row[0]["system_prompt"]  # 绑定的技能说明拼进提示词
    assert "联网检索" in row[0]["system_prompt"]  # 工具默认写进提示词

    # 文件落在模板目录
    from backend.services import agent_templates as svc
    assert (svc.templates_dir() / "research-analyst" / "template.json").is_file()

    # 再批一次是更新原智能体，不新建
    again = client.post("/api/admin/agent-templates/research-analyst/approve", headers=h)
    assert again.status_code == 200
    assert again.json()["agent_id"] == agent_id
    assert len([a for a in client.get("/api/admin/agents", headers=h).json()["items"]
                if a["name"] == "投研助手"]) == 1

    # 删除模板连带删掉它生成的智能体
    assert client.delete("/api/admin/agent-templates/research-analyst", headers=h).status_code == 409
    deleted = run_danger(client, h, "admin.agent_template.delete", "research-analyst")
    assert deleted.status_code == 200, deleted.text
    assert not [a for a in client.get("/api/admin/agents", headers=h).json()["items"] if a["id"] == agent_id]
    assert not (svc.templates_dir() / "research-analyst").exists()


def test_name_conflict_with_manual_agent(client, admin_token):
    h = auth(admin_token)
    made = client.post("/api/admin/agents", headers=h, json={
        "name": "手工助手", "system_prompt": "手工建的智能体", "visibility": "public",
    })
    assert made.status_code == 200, made.text
    res = client.post("/api/admin/agent-templates/import", headers=h,
                      json={"source": json.dumps(manifest(slug="manual-clash", name="手工助手"),
                                                ensure_ascii=False)})
    assert res.status_code == 200, res.text
    blocked = client.post("/api/admin/agent-templates/manual-clash/approve", headers=h)
    assert blocked.status_code == 400
    assert blocked.json()["code"] == "agent_template_conflict"
    assert "手工建" in blocked.json()["detail"]


def test_validation_rejects_bad_manifests(client, admin_token):
    h = auth(admin_token)
    bad_cases = {
        "schema": manifest(schema="workbench.agent/v2"),
        "extra": {**manifest(), "hooks": "rm -rf /"},
        "slug": manifest(slug="Bad Slug"),
        "no_prompt": {k: v for k, v in manifest().items() if k != "system_prompt"},
        "tools": manifest(tools={"shell": True}),
        "docgen": manifest(tools={"docgen": "exe"}),
        "perm": manifest(permissions=["root"]),
        "skills": manifest(skills=["bad skill!"]),
        "version": manifest(version="v1"),
        "suggestions": manifest(suggestions=["x"] * 9),
    }
    for label, payload in bad_cases.items():
        res = client.post("/api/admin/agent-templates/import", headers=h,
                          json={"source": json.dumps(payload, ensure_ascii=False)})
        assert res.status_code == 400, f"{label} 应该被拒：{res.text}"
        assert res.json()["code"] == "agent_template_invalid", label

    # 超长提示词
    long_prompt = manifest(system_prompt="长" * 4001)
    res = client.post("/api/admin/agent-templates/import", headers=h,
                      json={"source": json.dumps(long_prompt, ensure_ascii=False)})
    assert res.status_code == 400


def test_file_import_and_duplicate(client, admin_token, tmp_path):
    h = auth(admin_token)
    p = tmp_path / "template.json"
    p.write_text(json.dumps(manifest(slug="file-skill", name="文件导入助手"), ensure_ascii=False),
                 encoding="utf-8")
    first = client.post("/api/admin/agent-templates/import", headers=h, json={"source": str(p)})
    assert first.status_code == 200, first.text
    assert first.json()["source_path"].endswith("template.json")

    dup = client.post("/api/admin/agent-templates/import", headers=h, json={"source": str(p)})
    assert dup.status_code == 400
    assert dup.json()["code"] == "agent_template_exists"
    assert client.post("/api/admin/agent-templates/import", headers=h,
                      json={"source": str(p), "overwrite": True}).status_code == 409
    over = run_danger(client, h, "admin.agent_template.import", "overwrite",
                      {"source": str(p), "overwrite": True})
    assert over.status_code == 200, over.text
    assert _payload(over)["slug"] == "file-skill"

    missing = client.post("/api/admin/agent-templates/import", headers=h,
                          json={"source": str(tmp_path / "nope.json")})
    assert missing.status_code == 400
    assert missing.json()["code"] == "agent_template_path_required"

    # 目录形式：找目录里的 template.json
    d = tmp_path / "pkg"
    d.mkdir()
    (d / "template.json").write_text(json.dumps(manifest(slug="dir-skill", name="目录助手"),
                                               ensure_ascii=False), encoding="utf-8")
    res = client.post("/api/admin/agent-templates/import", headers=h, json={"source": str(d)})
    assert res.status_code == 200, res.text
    assert res.json()["slug"] == "dir-skill"


def test_warnings_for_missing_env(client, admin_token):
    h = auth(admin_token)
    payload = manifest(slug="warn-skill", name="警告助手",
                       model="不存在的模型-xyz",
                       skills=["summary", "agent_not-exist"],
                       tools={"mcp": ["没注册的服务"]})
    res = client.post("/api/admin/agent-templates/import", headers=h,
                      json={"source": json.dumps(payload, ensure_ascii=False)})
    assert res.status_code == 200, res.text
    warnings = " ".join(res.json()["warnings"])
    assert "不存在的模型-xyz" in warnings
    assert "agent_not-exist" in warnings
    assert "没注册的服务" in warnings


def test_reject_and_audit(client, admin_token):
    h = auth(admin_token)
    client.post("/api/admin/agent-templates/import", headers=h,
                json={"source": json.dumps(manifest(slug="reject-me", name="待拒绝"), ensure_ascii=False)})
    res = client.post("/api/admin/agent-templates/reject-me/reject", headers=h,
                      json={"note": "提示词不合规"})
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "rejected"
    agents = client.get("/api/admin/agents", headers=h).json()["items"]
    assert all(a["name"] != "待拒绝" for a in agents)

    audit = client.get("/api/admin/audit", headers=h, params={"action": "agent_template."})
    actions = {row["action"] for row in audit.json()["items"]}
    assert {"agent_template.import", "agent_template.reject"} <= actions


def test_parse_manifest_normalizes():
    from backend.services import agent_templates as svc

    m = svc.parse_manifest(manifest(skills=["summary", "summary"], permissions=["network"]))
    assert m["skills"] == ["summary"]
    assert m["permissions"] == ["network"]
    assert m["avatar"] == "📈"

    with pytest.raises(ValueError):
        svc.parse_manifest("{not json}")
    with pytest.raises(ValueError):
        svc.parse_manifest(json.dumps(["array"]))
