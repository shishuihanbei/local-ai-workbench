"""管理员超级权限残余风险（D 方案）的回归测试。"""
from __future__ import annotations

import asyncio
import uuid

import aiosqlite
import pytest

from backend.security import hash_password
from tests.conftest import auth


def _name(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _create_role(client, token, name, perms):
    r = client.post("/api/users/roles", headers=auth(token), json={
        "name": name, "permissions": perms,
    })
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _create_admin(client, token, username, role_id, password="Phase0-pass-2026"):
    r = client.post("/api/users", headers=auth(token), json={
        "username": username, "password": password, "role": "admin",
        "admin_role_id": role_id,
    })
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _login(client, username, password="Phase0-pass-2026"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def test_setup_admin_is_system_super(client, admin_token):
    r = client.get("/api/auth/me", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    user = r.json()["user"]
    assert user["admin_is_super"] is True
    assert user["admin_role_name"] == "系统超级管理员"
    assert user["admin_role_id"]


def test_create_admin_without_role_rejected(client, admin_token):
    r = client.post("/api/users", headers=auth(admin_token), json={
        "username": _name("no-role"), "password": "Phase0-pass-2026", "role": "admin",
    })
    assert r.status_code == 400, r.text
    assert r.json()["code"] == "admin_role_required"


def test_patch_admin_to_empty_role_rejected(client, admin_token):
    role_id = _create_role(client, admin_token, _name("front-role"), ["front"])
    uid = _create_admin(client, admin_token, _name("normal-admin"), role_id)
    r = client.patch(f"/api/users/{uid}", headers=auth(admin_token), json={"admin_role_id": None})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == "admin_role_required"


def test_api_key_admin_cannot_escalate_via_roles(client, admin_token):
    users_role = _create_role(client, admin_token, _name("users-only"), ["users"])
    admin_name = _name("users-admin")
    _create_admin(client, admin_token, admin_name, users_role)
    token = _login(client, admin_name)
    full_role = _create_role(client, admin_token, _name("full-role"),
                             ["overview", "users", "front", "api", "org"])

    r = client.post("/api/users/roles", headers=auth(token), json={
        "name": _name("escalated"), "permissions": ["users", "front"],
    })
    assert r.status_code == 403, r.text
    assert r.json()["code"] == "admin_role_grant_denied"

    me = client.get("/api/users", headers=auth(token))
    assert me.status_code == 200, me.text
    uid = next(x["id"] for x in me.json()["items"] if x["username"] == admin_name)
    r = client.patch(f"/api/users/{uid}", headers=auth(token), json={"admin_role_id": full_role})
    assert r.status_code == 403, r.text
    assert r.json()["code"] == "admin_role_grant_denied"


def test_users_admin_cannot_assign_system_role_or_touch_super(client, admin_token):
    users_role = _create_role(client, admin_token, _name("users-only-2"), ["users"])
    admin_name = _name("users-admin-2")
    _create_admin(client, admin_token, admin_name, users_role)
    token = _login(client, admin_name)

    roles = client.get("/api/users/roles", headers=auth(token))
    assert roles.status_code == 200, roles.text
    super_role = next(r["id"] for r in roles.json()["items"] if r["is_super"])
    r = client.post("/api/users", headers=auth(token), json={
        "username": _name("should-not-exist"), "password": "Phase0-pass-2026",
        "role": "admin", "admin_role_id": super_role,
    })
    assert r.status_code == 403, r.text
    assert r.json()["code"] == "super_admin_role_assign_denied"

    users = client.get("/api/users", headers=auth(token)).json()["items"]
    super_id = next(x["id"] for x in users if x["username"] == "admin")
    r = client.patch(f"/api/users/{super_id}", headers=auth(token), json={"disabled": True})
    assert r.status_code == 403, r.text
    assert r.json()["code"] == "super_admin_account_protected"

    r = client.patch(f"/api/users/{super_id}", headers=auth(token),
                     json={"new_password": "Hijack-pass-2026"})
    assert r.status_code == 403, r.text
    assert r.json()["code"] == "super_admin_account_protected"


def test_system_role_is_http_immutable(client, admin_token):
    roles = client.get("/api/users/roles", headers=auth(admin_token)).json()["items"]
    super_role = next(r["id"] for r in roles if r["is_super"])
    r = client.patch(f"/api/users/roles/{super_role}", headers=auth(admin_token),
                     json={"permissions": ["front"]})
    assert r.status_code == 403, r.text
    assert r.json()["code"] == "system_role_immutable"
    r = client.delete(f"/api/users/roles/{super_role}", headers=auth(admin_token))
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "danger_confirmation_required"
    r = client.post("/api/danger/preview", headers=auth(admin_token), json={
        "operation": "admin.role.delete", "target_id": str(super_role), "payload": {}})
    assert r.status_code == 403, r.text
    assert r.json()["code"] == "system_role_immutable"


def test_last_enabled_super_admin_is_protected(client, admin_token):
    normal_role = _create_role(client, admin_token, _name("front-only"), ["front"])
    users = client.get("/api/users", headers=auth(admin_token)).json()["items"]
    admin_id = next(x["id"] for x in users if x["username"] == "admin")
    _create_admin(client, admin_token, _name("other-admin"), normal_role)
    r = client.patch(f"/api/users/{admin_id}", headers=auth(admin_token), json={"role": "user"})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == "last_super_admin_required"


def test_null_role_admin_is_denied_by_all_admin_entries(client):
    from backend.db import write_transaction

    username = _name("legacy-null")

    async def insert():
        async with write_transaction() as db:
            await db.execute(
                "INSERT INTO users(username,password_hash,role,admin_role_id,allowed_models,created_at) "
                "VALUES(?,?,?,?,?,?)",
                (username, hash_password("Phase0-pass-2026"), "admin", None, "*", 0))

    asyncio.run(insert())
    token = _login(client, username)
    r = client.get("/api/users", headers=auth(token))
    assert r.status_code == 403, r.text
    assert "管理员角色未绑定" in r.json()["detail"]
    me = client.get("/api/auth/me", headers=auth(token))
    assert me.status_code == 200, me.text
    assert me.json()["user"]["admin_permissions"] == []
    assert me.json()["user"]["admin_is_super"] is False


def test_invalid_role_admin_is_denied(client):
    from backend.db import write_transaction

    username = _name("legacy-invalid")

    async def insert():
        async with write_transaction() as db:
            await db.execute(
                "INSERT INTO users(username,password_hash,role,admin_role_id,allowed_models,created_at) "
                "VALUES(?,?,?,?,?,?)",
                (username, hash_password("Phase0-pass-2026"), "admin", 999999, "*", 0))

    asyncio.run(insert())
    token = _login(client, username)
    r = client.get("/api/users", headers=auth(token))
    assert r.status_code == 403, r.text
    assert "管理员角色不存在" in r.json()["detail"]


def test_csv_import_admin_requires_explicit_role(client, admin_token):
    role_id = _create_role(client, admin_token, _name("import-role"), ["users"])
    text = f"{_name('import-no-role')},Phase0-pass-2026,admin,,,,,"
    r = client.post("/api/users/import", headers=auth(admin_token), json={
        "text": text, "default_role": "admin",
    })
    assert r.status_code == 200, r.text
    assert r.json()["created"] == 0
    assert r.json()["errors"] and "管理员必须绑定有效角色" in r.json()["errors"][0]["error"]

    text = f"{_name('import-ok')},Phase0-pass-2026,admin,,,,,"
    r = client.post("/api/users/import", headers=auth(admin_token), json={
        "text": text, "default_role": "admin", "default_admin_role_id": role_id,
    })
    assert r.status_code == 200, r.text
    assert r.json()["created"] == 1, r.json()


def test_users_admin_cannot_edit_higher_role(client, admin_token):
    full_role = _create_role(client, admin_token, _name("higher-role"), ["users", "front"])
    users_role = _create_role(client, admin_token, _name("users-only-3"), ["users"])
    admin_name = _name("users-admin-3")
    _create_admin(client, admin_token, admin_name, users_role)
    token = _login(client, admin_name)
    r = client.patch(f"/api/users/roles/{full_role}", headers=auth(token),
                     json={"name": _name("renamed")})
    assert r.status_code == 403, r.text
    assert r.json()["code"] == "admin_role_grant_denied"


def test_users_admin_cannot_delete_super_account(client, admin_token):
    users_role = _create_role(client, admin_token, _name("users-only-4"), ["users"])
    admin_name = _name("users-admin-4")
    _create_admin(client, admin_token, admin_name, users_role)
    token = _login(client, admin_name)
    users = client.get("/api/users", headers=auth(token)).json()["items"]
    super_id = next(x["id"] for x in users if x["username"] == "admin")
    r = client.delete(f"/api/users/{super_id}", headers=auth(token))
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "danger_confirmation_required"
    r = client.post("/api/danger/preview", headers=auth(token), json={
        "operation": "admin.user.delete", "target_id": str(super_id), "payload": {}})
    assert r.status_code == 403, r.text
    assert r.json()["code"] == "super_admin_account_protected"


def test_users_admin_csv_cannot_default_to_system_role(client, admin_token):
    users_role = _create_role(client, admin_token, _name("users-only-5"), ["users"])
    admin_name = _name("users-admin-5")
    _create_admin(client, admin_token, admin_name, users_role)
    token = _login(client, admin_name)
    roles = client.get("/api/users/roles", headers=auth(token)).json()["items"]
    super_role = next(r["id"] for r in roles if r["is_super"])
    text = f"{_name('import-super')},Phase0-pass-2026,admin,,,,,"
    r = client.post("/api/users/import", headers=auth(token), json={
        "text": text, "default_role": "admin", "default_admin_role_id": super_role,
    })
    assert r.status_code == 403, r.text
    assert r.json()["code"] == "super_admin_role_assign_denied"


async def _legacy_db(tmp_path, monkeypatch, *, disabled: int = 0, invalid_id: int | None = None):
    from backend import db as backend_db

    path = tmp_path / "workbench.db"
    monkeypatch.setattr(backend_db, "DB_PATH", path)
    conn = await aiosqlite.connect(path)
    conn.row_factory = aiosqlite.Row
    await conn.executescript("""
    CREATE TABLE users(id INTEGER PRIMARY KEY, username TEXT, role TEXT,
                       admin_role_id INTEGER, disabled INTEGER DEFAULT 0,
                       password_hash TEXT DEFAULT '');
    CREATE TABLE admin_roles(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE,
                             permissions TEXT, is_super INTEGER DEFAULT 0, created_at REAL);
    CREATE TABLE schema_migrations(version INTEGER PRIMARY KEY, name TEXT, applied_at REAL);
    CREATE TABLE audit_logs(id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, user_id INTEGER,
                            username TEXT, action TEXT, target TEXT, detail TEXT,
                            status TEXT DEFAULT 'ok', ip TEXT, trace_id TEXT);
    """)
    if invalid_id is None:
        await conn.execute(
            "INSERT INTO users(username,role,admin_role_id,disabled) VALUES(?,?,?,?)",
            ("legacy", "admin", None, disabled))
    else:
        await conn.execute(
            "INSERT INTO users(username,role,admin_role_id,disabled) VALUES(?,?,?,?)",
            ("legacy-invalid", "admin", invalid_id, disabled))
    await conn.commit()
    return conn


def test_migration_44_binds_legacy_and_is_idempotent(tmp_path, monkeypatch):
    from backend import db as backend_db

    async def run():
        conn = await _legacy_db(tmp_path, monkeypatch)
        try:
            await backend_db._migration_044_admin_role_hardening(conn)
            await backend_db._migration_044_admin_role_hardening(conn)
            role = await (await conn.execute(
                "SELECT id,is_super FROM admin_roles WHERE is_super=1 ORDER BY id")).fetchone()
            user = await (await conn.execute(
                "SELECT admin_role_id,disabled FROM users WHERE username='legacy'")).fetchone()
            assert role and role["is_super"] == 1
            assert user["admin_role_id"] == role["id"]
            assert user["disabled"] == 0
            versions = await (await conn.execute(
                "SELECT COUNT(*) c FROM schema_migrations WHERE version=44")).fetchone()
            assert versions["c"] == 1
            events = await (await conn.execute(
                "SELECT COUNT(*) c FROM admin_role_migrations WHERE action='legacy_bind'")).fetchone()
            assert events["c"] == 1
            backups = list(tmp_path.glob("workbench.db.bak-admin-role-*"))
            assert len(backups) == 2
        finally:
            await conn.close()

    asyncio.run(run())


def test_migration_44_keeps_disabled_admin_disabled(tmp_path, monkeypatch):
    from backend import db as backend_db

    async def run():
        conn = await _legacy_db(tmp_path, monkeypatch, disabled=1)
        try:
            await backend_db._migration_044_admin_role_hardening(conn)
            user = await (await conn.execute(
                "SELECT disabled,admin_role_id FROM users WHERE username='legacy'")).fetchone()
            assert user["disabled"] == 1
            assert user["admin_role_id"]
        finally:
            await conn.close()

    asyncio.run(run())


def test_migration_44_records_invalid_role_without_binding(tmp_path, monkeypatch):
    from backend import db as backend_db

    async def run():
        conn = await _legacy_db(tmp_path, monkeypatch, invalid_id=999999)
        try:
            await backend_db._migration_044_admin_role_hardening(conn)
            user = await (await conn.execute(
                "SELECT admin_role_id FROM users WHERE username='legacy-invalid'")).fetchone()
            assert user["admin_role_id"] == 999999
            events = await (await conn.execute(
                "SELECT action FROM admin_role_migrations ORDER BY rowid")).fetchall()
            assert any(e["action"] == "invalid_role" for e in events)
        finally:
            await conn.close()

    asyncio.run(run())


def test_migration_44_aborts_if_backup_fails(tmp_path, monkeypatch):
    from backend import db as backend_db

    def fail_backup():
        raise RuntimeError("backup failed")

    monkeypatch.setattr(backend_db, "_backup_database_for_migration_044", fail_backup)

    async def run():
        conn = await _legacy_db(tmp_path, monkeypatch)
        try:
            with pytest.raises(RuntimeError, match="backup failed"):
                await backend_db._migration_044_admin_role_hardening(conn)
            role = await (await conn.execute(
                "SELECT COUNT(*) c FROM admin_roles")).fetchone()
            assert role["c"] == 0
        finally:
            await conn.close()

    asyncio.run(run())


def test_migration_44_rolls_back_on_midway_failure(tmp_path, monkeypatch):
    from backend import db as backend_db

    original = backend_db.ensure_system_super_role

    async def fail_after_role(db):
        await original(db)
        raise RuntimeError("midway failure")

    monkeypatch.setattr(backend_db, "ensure_system_super_role", fail_after_role)

    async def run():
        conn = await _legacy_db(tmp_path, monkeypatch)
        try:
            with pytest.raises(RuntimeError, match="midway failure"):
                await backend_db._migration_044_admin_role_hardening(conn)
            roles = await (await conn.execute(
                "SELECT COUNT(*) c FROM admin_roles")).fetchone()
            versions = await (await conn.execute(
                "SELECT COUNT(*) c FROM schema_migrations WHERE version=44")).fetchone()
            user = await (await conn.execute(
                "SELECT admin_role_id FROM users WHERE username='legacy'")).fetchone()
            assert roles["c"] == 0
            assert versions["c"] == 0
            assert user["admin_role_id"] is None
        finally:
            await conn.close()

    asyncio.run(run())


def test_migration_44_reuses_existing_super_and_keeps_multiple_super_rows(tmp_path, monkeypatch):
    from backend import db as backend_db

    async def run():
        conn = await _legacy_db(tmp_path, monkeypatch)
        try:
            await conn.execute(
                "INSERT INTO admin_roles(name,permissions,is_super,created_at) "
                "VALUES('已有超级1','[]',1,0)")
            await conn.execute(
                "INSERT INTO admin_roles(name,permissions,is_super,created_at) "
                "VALUES('已有超级2','[]',1,0)")
            await conn.commit()
            await backend_db._migration_044_admin_role_hardening(conn)
            super_rows = await (await conn.execute(
                "SELECT id,name FROM admin_roles WHERE is_super=1 ORDER BY id")).fetchall()
            user = await (await conn.execute(
                "SELECT admin_role_id FROM users WHERE username='legacy'")).fetchone()
            assert len(super_rows) == 2
            assert user["admin_role_id"] == super_rows[0]["id"]
        finally:
            await conn.close()

    asyncio.run(run())


def test_migration_44_avoids_name_conflict_with_normal_role(tmp_path, monkeypatch):
    from backend import db as backend_db

    async def run():
        conn = await _legacy_db(tmp_path, monkeypatch)
        try:
            await conn.execute(
                "INSERT INTO admin_roles(name,permissions,is_super,created_at) "
                "VALUES('系统超级管理员','[]',0,0)")
            await conn.commit()
            await backend_db._migration_044_admin_role_hardening(conn)
            normal = await (await conn.execute(
                "SELECT id,name,is_super FROM admin_roles WHERE name='系统超级管理员'")).fetchone()
            super_rows = await (await conn.execute(
                "SELECT id,name FROM admin_roles WHERE is_super=1 ORDER BY id")).fetchall()
            user = await (await conn.execute(
                "SELECT admin_role_id FROM users WHERE username='legacy'")).fetchone()
            assert normal["is_super"] == 0
            assert len(super_rows) == 1
            assert super_rows[0]["name"] == "系统超级管理员-2"
            assert user["admin_role_id"] == super_rows[0]["id"]
        finally:
            await conn.close()

    asyncio.run(run())
