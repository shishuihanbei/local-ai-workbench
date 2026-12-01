"""0.10.17.0：备份统一、权限目录收敛、观测数据访问层、测试隔离。"""
from __future__ import annotations

import asyncio
import json
import zipfile

import pytest

from backend.repo import observability
from backend.services import backup
from tests.conftest import auth


# ---------------------------------------------------------------- 备份统一
def test_create_backup_writes_unified_manifest(client):
    path = backup.create_backup()
    try:
        with zipfile.ZipFile(path) as z:
            manifest = json.loads(z.read("manifest.json").decode("utf-8"))
        assert manifest["format"] == backup.BACKUP_FORMAT
        assert manifest["app_version"] == backup.APP_VERSION
        assert manifest["app_schema"] >= 1
        assert "workbench.db" in manifest["files"]
    finally:
        path.unlink(missing_ok=True)


def test_packages_lists_all_three_kinds(tmp_path):
    # 直接按三类目录构造最小 zip，验证清单统一按 kind 分类
    for kind, manifest_name in (("backup", "manifest.json"),
                                ("migration", "migration-manifest.json"),
                                ("share", "share-manifest.json")):
        folder = backup.KIND_DIRS[kind]
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"workbench-{kind}-test.zip"
        payload = {"format": backup.KIND_FORMATS[kind], "app_version": "9.9.9",
                   "created_ts": 1000 + len(kind), "files": {"a": {}}}
        with zipfile.ZipFile(path, "w") as z:
            z.writestr(manifest_name, json.dumps(payload))
        z.close()
    items = backup.packages()
    kinds = {it["kind"] for it in items}
    assert {"backup", "migration", "share"} <= kinds
    for it in items:
        assert it["kind_label"] == backup.KIND_LABELS[it["kind"]]
    summary = backup.package_summary()
    assert summary["total"] == len(items)
    assert [k["kind"] for k in summary["kinds"]] == list(backup.KIND_LABELS)
    for kind in backup.KIND_LABELS:
        for path in backup.KIND_DIRS[kind].glob("workbench-*-test.zip"):
            path.unlink(missing_ok=True)


def test_delete_backup_finds_package_in_any_kind_dir():
    folder = backup.KIND_DIRS["share"]
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "workbench-share-delete-me.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("share-manifest.json", json.dumps({"format": backup.SHARE_FORMAT}))
    assert backup.backup_path(path.name) == path
    backup.delete_backup(path.name)
    assert not path.exists()
    with pytest.raises(backup.BackupError):
        backup.backup_path(path.name)


def test_backup_list_endpoint_reports_summary(client, admin_token):
    r = client.get("/api/system/backups", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["summary"]["total"] == len(backup.packages())
    assert {k["kind"] for k in data["kinds"]} == {"backup", "migration", "share"}


# ---------------------------------------------------------------- 权限目录
def test_permission_catalog_covers_every_module():
    from backend.security import (PERMISSION_MODULES, permission_catalog,
                                  permission_groups, validate_permissions)

    validate_permissions()
    catalog = permission_catalog()
    assert {m["key"] for m in catalog} == set(PERMISSION_MODULES)
    for module in catalog:
        assert module["paths"], module["key"]
        assert module["label"] == PERMISSION_MODULES[module["key"]]
    grouped = {m["key"] for g in permission_groups() for m in g["modules"]}
    assert grouped == set(PERMISSION_MODULES)


def test_roles_endpoint_returns_grouped_modules(client, admin_token):
    r = client.get("/api/users/roles", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["modules"] and data["groups"]
    assert all("paths" in m for m in data["modules"])


# ---------------------------------------------------------------- 观测数据层
def test_observability_requests_and_trace():
    from backend.db import execute, fetch_one

    async def setup():
        rid = await execute(
            "INSERT INTO requests(trace_id,provider,model,status,created_at,"
            "prompt_tokens,completion_tokens,total_tokens,ttft_ms,total_ms) "
            "VALUES(?,?,?,?,?,?,?,?,?,?)",
            ("trace-repo-1", "ollama", "qwen2.5:0.5b", "ok", 1700000000.0,
             10, 20, 30, 12, 345))
        await execute(
            "INSERT INTO spans(request_id,trace_id,kind,name,start_ms,dur_ms,attrs_json,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (rid, "trace-repo-1", "tool", "kb.search", 5, 40,
             json.dumps({"count": 3}), 1700000001.0))
        return rid

    rid = asyncio.run(setup())
    rows, total = asyncio.run(observability.requests_page(1, 10, q="trace-repo-1"))
    assert total == 1 and rows[0]["id"] == rid
    detail = asyncio.run(observability.request_detail(rid))
    assert detail and len(detail["spans"]) == 1
    req, spans, audits = asyncio.run(observability.trace_records("trace-repo-1"))
    assert req and req["id"] == rid
    assert spans[0]["name"] == "kb.search"
    audits, audit_total = asyncio.run(observability.audit_page(q="trace-repo-1"))
    assert isinstance(audits, list) and audit_total >= 0
    assert asyncio.run(observability.request_detail(999999)) is None


# ---------------------------------------------------------------- 测试隔离
def test_data_dir_stays_inside_temp_root():
    import os

    from backend.config import DATA_DIR

    assert str(DATA_DIR).startswith(os.environ["WORKBENCH_DATA"])
