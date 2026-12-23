"""P15：Agent Skill 导入、校验、权限审批与聊天接入。"""
from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from tests.conftest import run_danger


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


def make_skill(root: Path, slug: str = "pdf-report", *, extra_meta: str = "",
               body: str = "先读原文，再按章节输出要点，保留页码。") -> Path:
    d = root / slug
    (d / "references").mkdir(parents=True, exist_ok=True)
    (d / "scripts").mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(
        "---\n"
        f"name: {slug}\n"
        "description: 把 PDF 整理成带页码的要点清单\n"
        "version: 1.2.0\n"
        "license: MIT\n"
        "permissions:\n"
        "  - filesystem.read\n"
        "  - shell\n"
        f"{extra_meta}"
        "---\n\n"
        f"{body}\n",
        encoding="utf-8",
    )
    (d / "references" / "format.md").write_text("# 输出格式\n- 章节\n- 页码\n", encoding="utf-8")
    (d / "scripts" / "run.py").write_text("print('这个脚本永远不会被工作台执行')\n", encoding="utf-8")
    return d


def test_import_dir_pending_then_approve(client, admin_token, tmp_path):
    h = auth(admin_token)
    src = make_skill(tmp_path)

    res = client.post("/api/admin/agent-skills/import", headers=h, json={"path": str(src)})
    assert res.status_code == 200, res.text
    item = res.json()
    assert item["slug"] == "pdf-report"
    assert item["status"] == "pending"
    assert item["enabled"] is False
    assert item["version"] == "1.2.0" and item["license"] == "MIT"
    assert "filesystem.read" in item["permissions"] and "shell" in item["permissions"]
    assert item["has_scripts"] is True
    assert item["missing"] == []

    # 待审批时不进聊天清单
    public = client.get("/api/chat/skills", headers=h).json()["items"]
    assert all(s["id"] != "agent_pdf-report" for s in public)

    approved = client.post("/api/admin/agent-skills/pdf-report/approve", headers=h, json={
        "granted": ["filesystem.read"],
    })
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"
    assert approved.json()["granted"] == ["filesystem.read"]

    public2 = client.get("/api/chat/skills", headers=h).json()["items"]
    hit = [s for s in public2 if s["id"] == "agent_pdf-report"]
    assert hit and hit[0]["name"] == "pdf-report"

    from backend.services import skills
    got = skills.get("agent_pdf-report")
    assert got and "保留页码" in got["prompt"]
    assert "不能执行脚本" in got["prompt"]

    # 停用后立即不可见
    off = client.post("/api/admin/agent-skills/pdf-report/enabled", headers=h, json={"enabled": False})
    assert off.status_code == 200, off.text
    public3 = client.get("/api/chat/skills", headers=h).json()["items"]
    assert all(s["id"] != "agent_pdf-report" for s in public3)

    # 未批准不能直接启用
    rej = client.post("/api/admin/agent-skills/pdf-report/reject", headers=h, json={"note": "先不用"})
    assert rej.status_code == 409, rej.text
    rej = run_danger(client, h, "admin.agent_skill.reject", "pdf-report", {"note": "先不用"})
    assert rej.status_code == 200, rej.text
    blocked = client.post("/api/admin/agent-skills/pdf-report/enabled", headers=h, json={"enabled": True})
    assert blocked.status_code == 400
    assert blocked.json()["code"] == "agent_skill_status_invalid"


def test_import_zip_and_delete(client, admin_token, tmp_path):
    h = auth(admin_token)
    src = make_skill(tmp_path / "src", "zip-skill")
    zpath = tmp_path / "zip-skill.zip"

    def _write_zip(entries: list[tuple[str, bytes]]) -> None:
        with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, data in entries:
                zf.writestr(name, data)

    md = (src / "SKILL.md").read_bytes().replace(b"name: zip-skill", b"name: zip-skill")
    _write_zip([
        ("zip-skill/SKILL.md", md),
        ("zip-skill/references/a.md", b"ref"),
    ])
    res = client.post("/api/admin/agent-skills/import", headers=h, json={"path": str(zpath)})
    assert res.status_code == 200, res.text
    assert res.json()["source_kind"] == "zip"
    assert res.json()["slug"] == "zip-skill"

    # 重名默认拒绝，勾选覆盖才替换
    dup = client.post("/api/admin/agent-skills/import", headers=h, json={"path": str(zpath)})
    assert dup.status_code == 400
    assert dup.json()["code"] == "agent_skill_exists"
    legacy_over = client.post("/api/admin/agent-skills/import", headers=h,
                              json={"path": str(zpath), "overwrite": True})
    assert legacy_over.status_code == 409
    over = run_danger(client, h, "admin.agent_skill.import", "import",
                      {"path": str(zpath), "overwrite": True})
    assert over.status_code == 200, over.text

    deleted = client.delete("/api/admin/agent-skills/zip-skill", headers=h)
    assert deleted.status_code == 409, deleted.text
    deleted = run_danger(client, h, "admin.agent_skill.delete", "zip-skill")
    assert deleted.status_code == 200, deleted.text
    from backend.services import agent_skills as svc2
    assert not (svc2.skills_dir() / "zip-skill").exists()
    assert (tmp_path / "src" / "zip-skill").exists()  # 删除技能不动导入源

    audit = client.get("/api/admin/audit", headers=h, params={"action": "agent_skill."})
    assert audit.status_code == 200, audit.text
    actions = {row["action"] for row in audit.json()["items"]}
    assert {"agent_skill.import", "agent_skill.approve"} <= actions
    danger_audit = client.get("/api/admin/audit", headers=h, params={"action": "danger."})
    assert danger_audit.status_code == 200, danger_audit.text
    assert any("admin.agent_skill.delete" in str(r.get("detail") or "")
               for r in danger_audit.json()["items"]), danger_audit.text


@pytest.mark.parametrize("name", [
    "../escape/SKILL.md",
    "/etc/SKILL.md",
    "C:/Windows/SKILL.md",
])
def test_zip_traversal_rejected(client, admin_token, tmp_path, name):
    h = auth(admin_token)
    zpath = tmp_path / "evil.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr(name, "---\nname: x\ndescription: y\n---\nbody")
    res = client.post("/api/admin/agent-skills/import", headers=h, json={"path": str(zpath)})
    assert res.status_code == 400, res.text
    assert res.json()["code"] == "agent_skill_invalid"
    assert not (tmp_path / "escape").exists()


def test_frontmatter_and_symlink_rules(tmp_path):
    from backend.services import agent_skills as svc

    meta, body = svc.parse_frontmatter(
        "---\nname: demo\ndescription: 说明\npermissions:\n  - shell\n"
        "allowed-tools:\n  - Read\n  - Bash\n---\n正文"
    )
    assert meta["name"] == "demo" and body == "正文"
    perms = svc.permissions_from_meta(meta)
    assert perms["declared"] == ["shell", "filesystem.read"]
    assert svc.permissions_from_meta({"permissions": ["root", "network"]})["unknown"] == ["root"]

    with pytest.raises(ValueError):
        svc.parse_frontmatter("name: no-frontmatter")
    with pytest.raises(ValueError):
        svc.parse_frontmatter("---\ndescription: |\n  多行\n---\n")

    # 缺 description 必须拒绝导入
    bad = tmp_path / "bad-skill"
    bad.mkdir()
    (bad / "SKILL.md").write_text("---\nname: bad-skill\n---\n正文", encoding="utf-8")
    with pytest.raises(ValueError):
        svc.import_path(str(bad))

    # 符号链接目录拒绝
    real = tmp_path / "real" / "link-skill"
    real.mkdir(parents=True)
    (real / "SKILL.md").write_text("---\nname: link-skill\ndescription: d\n---\n正文", encoding="utf-8")
    target = tmp_path / "link"
    target.mkdir()
    try:
        (target / "link-skill").symlink_to(real, target_is_directory=True)
    except (OSError, NotImplementedError):  # Windows 无权限建链接就跳过这一条
        pytest.skip("当前环境不能创建符号链接")
    with pytest.raises(ValueError):
        svc.import_path(str(target))


def test_import_writes_nothing_when_invalid(client, admin_token, tmp_path):
    h = auth(admin_token)
    bad = tmp_path / "no-md"
    bad.mkdir()
    (bad / "readme.txt").write_text("nothing", encoding="utf-8")
    res = client.post("/api/admin/agent-skills/import", headers=h, json={"path": str(bad)})
    assert res.status_code == 400
    assert "SKILL.md" in res.json()["detail"]

    from backend.services import agent_skills as svc
    leftovers = [p.name for p in svc.skills_dir().iterdir() if p.name.startswith(".staging-")]
    assert leftovers == []


def test_dangerous_permissions_are_not_granted_by_default(client, admin_token, tmp_path):
    h = auth(admin_token)
    src = make_skill(tmp_path, "danger-skill",
                     extra_meta="allowed-tools:\n  - Bash\n  - WebFetch\n")
    res = client.post("/api/admin/agent-skills/import", headers=h, json={"path": str(src)})
    assert res.status_code == 200, res.text
    item = res.json()
    assert set(item["permissions"]) == {"filesystem.read", "shell", "network"}
    assert item["granted"] == []

    approved = client.post("/api/admin/agent-skills/danger-skill/approve", headers=h, json={})
    assert approved.status_code == 200, approved.text
    assert approved.json()["granted"] == []

    # 只能授予作者声明过的权限
    only_declared = client.post("/api/admin/agent-skills/danger-skill/approve", headers=h,
                                json={"granted": ["system", "shell"]})
    assert only_declared.json()["granted"] == ["shell"]


def test_approve_survives_transient_write_lock(client, admin_token, tmp_path):
    """备份/大事务这类短时写锁不应让管理员「批准」立刻 500。

    T20 全量跑出现过 database is locked：approve 走的同步 sqlite3 连接默认只等
    5 秒，一旦别的写事务多占一会儿就抛 OperationalError。这里用真实连接持锁
    （BEGIN IMMEDIATE）7 秒再释放，模拟可复现的写竞争，断言请求最终成功。
    """
    import sqlite3
    import threading
    import time

    from backend.config import DB_PATH

    h = auth(admin_token)
    src = make_skill(tmp_path, "lock-skill")
    res = client.post("/api/admin/agent-skills/import", headers=h, json={"path": str(src)})
    assert res.status_code == 200, res.text

    holder = sqlite3.connect(str(DB_PATH), timeout=5, check_same_thread=False)
    holder.execute("BEGIN IMMEDIATE")

    def _release() -> None:
        time.sleep(7.0)
        holder.rollback()

    thread = threading.Thread(target=_release, daemon=True)
    thread.start()
    try:
        started = time.monotonic()
        approved = client.post("/api/admin/agent-skills/lock-skill/approve", headers=h, json={})
        waited = time.monotonic() - started
    finally:
        thread.join(timeout=15)
        holder.close()

    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"
    # 确实等过写锁，而不是恰好没有竞争
    assert waited >= 1.0, waited
