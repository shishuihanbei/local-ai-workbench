"""用户管理（管理员）：账号、用户组、管理员角色和 Token 配额。"""
from __future__ import annotations

import csv
import io
import json
import time
from datetime import datetime

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field

from ..errors import (
    error, ADMIN_ROLE_FOR_USER_DENIED, ADMIN_ROLE_GRANT_DENIED, ADMIN_ROLE_IN_USE,
    ADMIN_ROLE_NAME_REQUIRED, ADMIN_ROLE_NAME_TAKEN, ADMIN_ROLE_NOT_FOUND, ADMIN_ROLE_REQUIRED,
    DEFAULT_ROLE_INVALID, DEPARTMENT_CYCLE, DEPARTMENT_NOT_FOUND, LAST_ADMIN_REQUIRED,
    LAST_SUPER_ADMIN_REQUIRED, PASSWORD_UNACCEPTABLE, PERMISSION_INVALID, PERMISSION_REQUIRED,
    SELF_OPERATION_DENIED, SUPER_ADMIN_ACCOUNT_PROTECTED, SUPER_ADMIN_ROLE_ASSIGN_DENIED,
    SYSTEM_ROLE_IMMUTABLE, USERNAME_TAKEN, USER_GROUP_NAME_TAKEN, USER_GROUP_NOT_FOUND,
    USER_NOT_FOUND, USER_ROLE_INVALID,
)
from ..db import audit, execute, fetch_all, fetch_one, write_transaction
from ..security import (PERMISSION_MODULES, admin_user, client_ip, effective_role_permissions,
                        hash_password, password_problem, permission_catalog, permission_groups,
                        revoke_user_sessions)
from ..services import access, auth_identity
from .danger import reject_legacy_danger

router = APIRouter(prefix="/api/users", tags=["users"])


class UserBody(BaseModel):
    username: str = Field(min_length=2, max_length=32)
    password: str = Field(min_length=8, max_length=128)
    role: str = "user"
    allowed_models: list[str] | None = None
    group_id: int | None = None
    admin_role_id: int | None = None
    daily_token_limit: int = Field(default=0, ge=0)
    monthly_token_limit: int = Field(default=0, ge=0)


class PatchBody(BaseModel):
    role: str | None = None
    disabled: bool | None = None
    new_password: str | None = None
    allowed_models: list[str] | None = None
    group_id: int | None = None
    admin_role_id: int | None = None
    daily_token_limit: int | None = Field(default=None, ge=0)
    monthly_token_limit: int | None = Field(default=None, ge=0)


class GroupBody(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    description: str = Field(default="", max_length=200)
    parent_id: int | None = None
    leader_id: int | None = None
    sort: int = Field(default=0, ge=-9999, le=9999)


class RoleBody(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    permissions: list[str] = Field(default_factory=list)


class RolePatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=40)
    permissions: list[str] | None = None


class ImportBody(BaseModel):
    text: str
    default_group_id: int | None = None
    default_role: str = "user"
    default_admin_role_id: int | None = None
    default_daily_token_limit: int = Field(default=0, ge=0)
    default_monthly_token_limit: int = Field(default=0, ge=0)


def _allowed_out(raw) -> list[str] | str:
    value = access.parse(raw)
    return "*" if value is None else sorted(value)


def _limit(value) -> int:
    try:
        return max(0, int(value or 0))
    except Exception:
        return 0


def _day_start() -> float:
    now = datetime.now()
    return now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def _month_start() -> float:
    now = datetime.now()
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp()


def _role_out(row: dict) -> dict:
    try:
        perms = [p for p in json.loads(row.get("permissions") or "[]") if p in PERMISSION_MODULES]
    except Exception:
        perms = []
    return {"id": row["id"], "name": row["name"], "permissions": perms,
            "is_super": bool(row.get("is_super")), "created_at": row.get("created_at")}


async def _check_group(group_id: int | None) -> int | None:
    if group_id is None:
        return None
    if not await fetch_one("SELECT id FROM user_groups WHERE id=?", (group_id,)):
        raise error(400, "用户组不存在", USER_GROUP_NOT_FOUND)
    return group_id


async def _role_row(role_id: int | None, db=None) -> dict | None:
    """读取角色完整记录；0/None 视为未绑定。"""
    if role_id is None or int(role_id) == 0:
        return None
    sql = "SELECT id,name,permissions,is_super FROM admin_roles WHERE id=?"
    if db is not None:
        cur = await db.execute(sql, (int(role_id),))
        row = await cur.fetchone()
        return dict(row) if row else None
    return await fetch_one(sql, (int(role_id),))


def _operator_permissions(admin: dict) -> set[str]:
    return set(admin.get("admin_permissions") or [])


def _operator_is_super(admin: dict) -> bool:
    return bool(admin.get("admin_role_is_super"))


def _assert_role_assignable(admin: dict, role: dict | None) -> None:
    """普通管理员分配角色时，权限必须是自身权限子集；系统角色仅超级可分配。"""
    if not role:
        raise error(400, "管理员角色不存在", ADMIN_ROLE_NOT_FOUND)
    if role.get("is_super"):
        if not _operator_is_super(admin):
            raise error(403, "只有系统超级管理员能分配系统超级角色", SUPER_ADMIN_ROLE_ASSIGN_DENIED)
        return
    if _operator_is_super(admin):
        return
    target = set(effective_role_permissions(role))
    if not target.issubset(_operator_permissions(admin)):
        raise error(403, "授予的角色权限不能超过你自己的权限", ADMIN_ROLE_GRANT_DENIED)


def _assert_role_editable(admin: dict, role: dict) -> None:
    """系统角色通过 HTTP 完全不可变；普通管理员不能编辑权限更高的角色。"""
    if role.get("is_super"):
        raise error(403, "系统超级角色只能通过本机 CLI 维护", SYSTEM_ROLE_IMMUTABLE)
    if _operator_is_super(admin):
        return
    target = set(effective_role_permissions(role))
    if not target.issubset(_operator_permissions(admin)):
        raise error(403, "不能修改权限高于自己的管理员角色", ADMIN_ROLE_GRANT_DENIED)


def _assert_account_rank(admin: dict, target: dict, target_role: dict | None) -> None:
    """普通管理员不能操作系统超级账号或权限高于自己的管理员账号。"""
    if target.get("role") != "admin":
        return
    if _operator_is_super(admin):
        return
    if not target.get("admin_role_id") or not target_role:
        raise error(403, "不能操作未绑定有效角色的管理员账号，请联系系统超级管理员",
                    SUPER_ADMIN_ACCOUNT_PROTECTED)
    if target_role.get("is_super"):
        raise error(403, "不能操作系统超级管理员账号", SUPER_ADMIN_ACCOUNT_PROTECTED)
    if not set(effective_role_permissions(target_role)).issubset(_operator_permissions(admin)):
        raise error(403, "不能操作权限高于自己的管理员账号", SUPER_ADMIN_ACCOUNT_PROTECTED)


async def _enabled_super_count(db) -> int:
    row = await (await db.execute(
        "SELECT COUNT(*) c FROM users u JOIN admin_roles r ON r.id=u.admin_role_id "
        "WHERE u.role='admin' AND u.disabled=0 AND r.is_super=1")).fetchone()
    return int(row["c"] if row else 0)


async def _check_parent(parent_id: int | None, gid: int | None = None) -> int | None:
    if parent_id is None:
        return None
    if not await fetch_one("SELECT id FROM user_groups WHERE id=?", (parent_id,)):
        raise error(400, "上级部门不存在", DEPARTMENT_NOT_FOUND)
    if gid is not None:
        if parent_id == gid:
            raise error(400, "上级部门不能是自己", DEPARTMENT_CYCLE)
        cur = parent_id
        seen = set()
        while cur:
            if cur in seen:
                break
            seen.add(cur)
            if cur == gid:
                raise error(400, "不能把部门移动到自己的下级", DEPARTMENT_CYCLE)
            row = await fetch_one("SELECT parent_id FROM user_groups WHERE id=?", (cur,))
            cur = (row or {}).get("parent_id")
    return parent_id


async def _check_leader(leader_id: int | None) -> int | None:
    if leader_id is None:
        return None
    if not await fetch_one("SELECT id FROM users WHERE id=?", (leader_id,)):
        raise error(400, "负责人账号不存在", USER_NOT_FOUND)
    return leader_id


def _clean_permissions(values: list[str]) -> list[str]:
    bad = [v for v in values if v not in PERMISSION_MODULES]
    if bad:
        raise error(400, "权限项不存在：" + "、".join(bad[:5]), PERMISSION_INVALID)
    return sorted(set(values))


@router.get("")
async def list_users(admin: dict = Depends(admin_user)):
    rows = await fetch_all(
        "SELECT u.id,u.username,u.role,u.disabled,u.allowed_models,u.group_id,u.admin_role_id,"
        "u.daily_token_limit,u.monthly_token_limit,u.created_at,u.last_login_at,u.last_login_ip,"
        "g.name group_name,r.name admin_role_name "
        "FROM users u LEFT JOIN user_groups g ON g.id=u.group_id "
        "LEFT JOIN admin_roles r ON r.id=u.admin_role_id ORDER BY u.id")
    usage_rows = await fetch_all(
        "SELECT user_id,"
        "COALESCE(SUM(CASE WHEN created_at>=? THEN total_tokens ELSE 0 END),0) today_tokens,"
        "COALESCE(SUM(CASE WHEN created_at>=? THEN total_tokens ELSE 0 END),0) month_tokens "
        "FROM requests WHERE user_id IS NOT NULL GROUP BY user_id",
        (_day_start(), _month_start()))
    usage = {int(r["user_id"]): r for r in usage_rows}
    items = []
    for row in rows:
        item = {**row, "allowed_models": _allowed_out(row.get("allowed_models")),
                "daily_token_limit": _limit(row.get("daily_token_limit")),
                "monthly_token_limit": _limit(row.get("monthly_token_limit"))}
        u = usage.get(int(row["id"])) or {}
        item["today_tokens"] = int(u.get("today_tokens") or 0)
        item["month_tokens"] = int(u.get("month_tokens") or 0)
        if not item.get("admin_role_name") and row.get("role") == "admin":
            item["admin_role_name"] = "未绑定（无管理权限）"
        items.append(item)
    return {"items": items}


@router.post("")
async def create_user(body: UserBody, request: Request, admin: dict = Depends(admin_user)):
    if body.role not in ("admin", "user"):
        raise error(400, "角色只能是 admin 或 user", USER_ROLE_INVALID)
    problem = password_problem(body.password)
    if problem:
        raise error(400, problem, PASSWORD_UNACCEPTABLE)
    if await fetch_one("SELECT id FROM users WHERE username=?", (body.username.strip(),)):
        raise error(400, "用户名已存在", USERNAME_TAKEN)
    group_id = await _check_group(body.group_id)
    role_id = None
    if body.role == "admin":
        if not body.admin_role_id:
            raise error(400, "管理员必须绑定有效角色", ADMIN_ROLE_REQUIRED)
        role_row = await _role_row(body.admin_role_id)
        _assert_role_assignable(admin, role_row)
        role_id = int(body.admin_role_id)
    async with write_transaction() as db:
        cur = await db.execute(
            "INSERT INTO users(username,password_hash,role,allowed_models,group_id,admin_role_id,"
            "daily_token_limit,monthly_token_limit,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (body.username.strip(), hash_password(body.password), body.role,
             access.normalize(body.allowed_models), group_id, role_id,
             body.daily_token_limit, body.monthly_token_limit, time.time()))
        uid = int(cur.lastrowid)
    await auth_identity.link_identity(uid, "username", body.username, body.username)
    await audit(admin, "user.create", body.username,
                f"role={body.role} group={group_id or '-'} admin_role={role_id or '-'}", ip=client_ip(request))
    return {"ok": True, "id": uid}


@router.patch("/{user_id}")
async def patch_user(user_id: int, body: PatchBody, request: Request, admin: dict = Depends(admin_user)):
    fields = body.model_dump(exclude_unset=True)
    if body.new_password:
        problem = password_problem(body.new_password)
        if problem:
            raise error(400, problem, PASSWORD_UNACCEPTABLE)
    revoke_sessions = False
    async with write_transaction() as db:
        row = await (await db.execute("SELECT * FROM users WHERE id=?", (user_id,))).fetchone()
        if not row:
            raise error(404, "用户不存在", USER_NOT_FOUND)
        row = dict(row)
        target_role = fields.get("role", row["role"])
        if target_role not in ("admin", "user"):
            raise error(400, "角色非法", USER_ROLE_INVALID)

        old_role = await _role_row(row.get("admin_role_id"), db)
        _assert_account_rank(admin, row, old_role)

        if target_role == "user":
            if "admin_role_id" in fields and fields["admin_role_id"] is not None:
                raise error(400, "普通用户不能绑定管理员角色", ADMIN_ROLE_FOR_USER_DENIED)
            new_role_id, new_role = None, None
        else:
            if "admin_role_id" in fields:
                if not fields["admin_role_id"]:
                    raise error(400, "管理员必须绑定有效角色", ADMIN_ROLE_REQUIRED)
                new_role_id = int(fields["admin_role_id"])
                new_role = await _role_row(new_role_id, db)
            else:
                if not row.get("admin_role_id"):
                    raise error(400, "管理员必须绑定有效角色", ADMIN_ROLE_REQUIRED)
                new_role_id = int(row["admin_role_id"])
                new_role = old_role
            if not new_role:
                raise error(400, "管理员角色不存在", ADMIN_ROLE_NOT_FOUND)
            _assert_role_assignable(admin, new_role)

        old_is_super = bool(old_role and old_role.get("is_super"))
        new_is_super = bool(new_role and new_role.get("is_super"))
        if row["role"] == "admin" and target_role != "admin":
            admins = await (await db.execute(
                "SELECT COUNT(*) c FROM users WHERE role='admin' AND disabled=0")).fetchone()
            if int(admins["c"] if admins else 0) <= 1:
                raise error(400, "至少要保留一个管理员", LAST_ADMIN_REQUIRED)
        if old_is_super and not new_is_super and not row.get("disabled"):
            if await _enabled_super_count(db) <= 1:
                raise error(400, "至少要保留一个启用的系统超级管理员", LAST_SUPER_ADMIN_REQUIRED)

        if "disabled" in fields and fields["disabled"]:
            if user_id == admin["id"]:
                raise error(400, "不能禁用自己", SELF_OPERATION_DENIED)
            if old_is_super and await _enabled_super_count(db) <= 1:
                raise error(400, "至少要保留一个启用的系统超级管理员", LAST_SUPER_ADMIN_REQUIRED)

        group_id = row.get("group_id")
        if "group_id" in fields:
            group_id = fields["group_id"]
            if group_id is not None:
                g = await (await db.execute(
                    "SELECT id FROM user_groups WHERE id=?", (group_id,))).fetchone()
                if not g:
                    raise error(400, "用户组不存在", USER_GROUP_NOT_FOUND)

        await db.execute(
            "UPDATE users SET role=?,group_id=?,admin_role_id=? WHERE id=?",
            (target_role, group_id, new_role_id, user_id))
        if "disabled" in fields:
            await db.execute("UPDATE users SET disabled=? WHERE id=?",
                             (1 if fields["disabled"] else 0, user_id))
            if fields["disabled"]:
                await db.execute("UPDATE api_keys SET revoked=1 WHERE user_id=?", (user_id,))
                revoke_sessions = True
        if body.new_password:
            await db.execute("UPDATE users SET password_hash=? WHERE id=?",
                             (hash_password(body.new_password), user_id))
            revoke_sessions = True
        if "allowed_models" in fields:
            await db.execute("UPDATE users SET allowed_models=? WHERE id=?",
                             (access.normalize(fields["allowed_models"]), user_id))
        if "daily_token_limit" in fields:
            await db.execute("UPDATE users SET daily_token_limit=? WHERE id=?",
                             (fields["daily_token_limit"], user_id))
        if "monthly_token_limit" in fields:
            await db.execute("UPDATE users SET monthly_token_limit=? WHERE id=?",
                             (fields["monthly_token_limit"], user_id))
    if revoke_sessions:
        await revoke_user_sessions(user_id)
    await audit(admin, "user.update", row["username"],
                str(fields)[:200], ip=client_ip(request))
    return {"ok": True}


@router.delete("/{user_id}")
async def delete_user(user_id: int, request: Request, admin: dict = Depends(admin_user)):
    reject_legacy_danger("admin.user.delete")
    if user_id == admin["id"]:
        raise error(400, "不能删除自己", SELF_OPERATION_DENIED)
    async with write_transaction() as db:
        row = await (await db.execute(
            "SELECT username,role,admin_role_id,disabled FROM users WHERE id=?", (user_id,))).fetchone()
        if not row:
            raise error(404, "用户不存在", USER_NOT_FOUND)
        row = dict(row)
        target_role = await _role_row(row.get("admin_role_id"), db)
        _assert_account_rank(admin, row, target_role)
        if row["role"] == "admin":
            if target_role and target_role.get("is_super") and not row.get("disabled"):
                if await _enabled_super_count(db) <= 1:
                    raise error(400, "至少要保留一个启用的系统超级管理员", LAST_SUPER_ADMIN_REQUIRED)
            admins = await (await db.execute(
                "SELECT COUNT(*) c FROM users WHERE role='admin' AND id<>?", (user_id,))).fetchone()
            if int(admins["c"] if admins else 0) == 0:
                raise error(400, "至少要保留一个管理员", LAST_ADMIN_REQUIRED)
        await db.execute("UPDATE api_keys SET revoked=1 WHERE user_id=?", (user_id,))
        await db.execute("UPDATE user_groups SET leader_id=NULL WHERE leader_id=?", (user_id,))
        await db.execute("DELETE FROM users WHERE id=?", (user_id,))
    await revoke_user_sessions(user_id)
    await audit(admin, "user.delete", row["username"], ip=client_ip(request))
    return {"ok": True}


# ------------------------------------------------------------------ 用户组
@router.get("/groups")
async def list_groups(admin: dict = Depends(admin_user)):
    rows = await fetch_all(
        "SELECT g.id,g.name,g.description,g.parent_id,g.leader_id,g.sort,g.created_at,"
        "p.name parent_name,l.username leader_name,COUNT(u.id) members "
        "FROM user_groups g LEFT JOIN user_groups p ON p.id=g.parent_id "
        "LEFT JOIN users l ON l.id=g.leader_id LEFT JOIN users u ON u.group_id=g.id "
        "GROUP BY g.id ORDER BY g.sort,g.id")
    return {"items": rows}


@router.post("/groups")
async def create_group(body: GroupBody, request: Request, admin: dict = Depends(admin_user)):
    name = " ".join(body.name.split())
    if await fetch_one("SELECT id FROM user_groups WHERE name=?", (name,)):
        raise error(400, "同名用户组已存在", USER_GROUP_NAME_TAKEN)
    parent_id = await _check_parent(body.parent_id)
    leader_id = await _check_leader(body.leader_id)
    gid = await execute(
        "INSERT INTO user_groups(name,description,parent_id,leader_id,sort,created_at) "
        "VALUES(?,?,?,?,?,?)",
        (name, body.description.strip(), parent_id, leader_id, body.sort, time.time()))
    await audit(admin, "group.create", name, f"id={gid} parent={parent_id or '-'}", ip=client_ip(request))
    return {"ok": True, "id": gid}


@router.patch("/groups/{gid}")
async def patch_group(gid: int, body: GroupBody, request: Request, admin: dict = Depends(admin_user)):
    row = await fetch_one("SELECT * FROM user_groups WHERE id=?", (gid,))
    if not row:
        raise error(404, "用户组不存在", USER_GROUP_NOT_FOUND)
    name = " ".join(body.name.split())
    if await fetch_one("SELECT id FROM user_groups WHERE name=? AND id<>?", (name, gid)):
        raise error(400, "同名用户组已存在", USER_GROUP_NAME_TAKEN)
    parent_id = await _check_parent(body.parent_id, gid)
    leader_id = await _check_leader(body.leader_id)
    await execute(
        "UPDATE user_groups SET name=?,description=?,parent_id=?,leader_id=?,sort=? WHERE id=?",
        (name, body.description.strip(), parent_id, leader_id, body.sort, gid))
    await audit(admin, "group.update", name, f"parent={parent_id or '-'} leader={leader_id or '-'}",
                ip=client_ip(request))
    return {"ok": True}


@router.delete("/groups/{gid}")
async def delete_group(gid: int, request: Request, admin: dict = Depends(admin_user)):
    reject_legacy_danger("admin.group.delete")
    row = await fetch_one("SELECT name FROM user_groups WHERE id=?", (gid,))
    if not row:
        raise error(404, "用户组不存在", USER_GROUP_NOT_FOUND)
    await execute("UPDATE users SET group_id=NULL WHERE group_id=?", (gid,))
    await execute("UPDATE user_groups SET parent_id=NULL WHERE parent_id=?", (gid,))
    await execute("DELETE FROM user_groups WHERE id=?", (gid,))
    await audit(admin, "group.delete", row["name"], ip=client_ip(request))
    return {"ok": True}


# ------------------------------------------------------------------ 管理员角色
@router.get("/roles")
async def list_roles(admin: dict = Depends(admin_user)):
    rows = await fetch_all(
        "SELECT r.id,r.name,r.permissions,r.is_super,r.created_at,COUNT(u.id) members "
        "FROM admin_roles r LEFT JOIN users u ON u.admin_role_id=r.id "
        "GROUP BY r.id ORDER BY r.id")
    return {"items": [_role_out(r) | {"members": r["members"]} for r in rows],
            "modules": permission_catalog(),
            "groups": permission_groups()}


@router.post("/roles")
async def create_role(body: RoleBody, request: Request, admin: dict = Depends(admin_user)):
    name = " ".join(body.name.split())
    perms = _clean_permissions(body.permissions)
    if not perms:
        raise error(400, "至少勾选一项权限", PERMISSION_REQUIRED)
    if not _operator_is_super(admin) and not set(perms).issubset(_operator_permissions(admin)):
        raise error(403, "新角色的权限不能超过你自己的权限", ADMIN_ROLE_GRANT_DENIED)
    async with write_transaction() as db:
        if await (await db.execute(
                "SELECT id FROM admin_roles WHERE name=?", (name,))).fetchone():
            raise error(400, "同名管理员角色已存在", ADMIN_ROLE_NAME_TAKEN)
        cur = await db.execute(
            "INSERT INTO admin_roles(name,permissions,is_super,created_at) VALUES(?,?,0,?)",
            (name, json.dumps(perms, ensure_ascii=False), time.time()))
        rid = int(cur.lastrowid)
    await audit(admin, "admin_role.create", name, ",".join(perms), ip=client_ip(request))
    return {"ok": True, "id": rid}


@router.patch("/roles/{rid}")
async def patch_role(rid: int, body: RolePatch, request: Request, admin: dict = Depends(admin_user)):
    data = body.model_dump(exclude_unset=True)
    async with write_transaction() as db:
        row = await (await db.execute("SELECT * FROM admin_roles WHERE id=?", (rid,))).fetchone()
        if not row:
            raise error(404, "管理员角色不存在", ADMIN_ROLE_NOT_FOUND)
        row = dict(row)
        _assert_role_editable(admin, row)
        name = row["name"]
        if "name" in data:
            name = " ".join((data["name"] or "").split())
            if not name:
                raise error(400, "角色名称不能为空", ADMIN_ROLE_NAME_REQUIRED)
            if await (await db.execute(
                    "SELECT id FROM admin_roles WHERE name=? AND id<>?", (name, rid))).fetchone():
                raise error(400, "同名管理员角色已存在", ADMIN_ROLE_NAME_TAKEN)
        if "permissions" in data:
            perms = _clean_permissions(data["permissions"] or [])
            if not perms:
                raise error(400, "至少勾选一项权限", PERMISSION_REQUIRED)
            if not _operator_is_super(admin) and not set(perms).issubset(_operator_permissions(admin)):
                raise error(403, "角色权限不能超过你自己的权限", ADMIN_ROLE_GRANT_DENIED)
        else:
            perms = None
        if "name" in data:
            await db.execute("UPDATE admin_roles SET name=? WHERE id=?", (name, rid))
        if perms is not None:
            await db.execute("UPDATE admin_roles SET permissions=? WHERE id=?",
                             (json.dumps(perms, ensure_ascii=False), rid))
    await audit(admin, "admin_role.update", name, str(data)[:200], ip=client_ip(request))
    return {"ok": True}


@router.delete("/roles/{rid}")
async def delete_role(rid: int, request: Request, admin: dict = Depends(admin_user)):
    reject_legacy_danger("admin.role.delete")
    async with write_transaction() as db:
        row = await (await db.execute("SELECT * FROM admin_roles WHERE id=?", (rid,))).fetchone()
        if not row:
            raise error(404, "管理员角色不存在", ADMIN_ROLE_NOT_FOUND)
        row = dict(row)
        _assert_role_editable(admin, row)
        members = await (await db.execute(
            "SELECT COUNT(*) c FROM users WHERE admin_role_id=?", (rid,))).fetchone()
        if int(members["c"] if members else 0):
            raise error(400, "还有管理员绑定该角色，请先在用户页移除", ADMIN_ROLE_IN_USE)
        await db.execute("DELETE FROM admin_roles WHERE id=?", (rid,))
    await audit(admin, "admin_role.delete", row["name"], ip=client_ip(request))
    return {"ok": True}


# ------------------------------------------------------------------ 导入 / 导出
_IMPORT_ALIASES = {
    "username": "username", "用户名": "username", "账号": "username",
    "password": "password", "密码": "password",
    "role": "role", "角色": "role",
    "group": "group", "用户组": "group", "部门": "group",
    "allowed_models": "models", "可用模型": "models", "模型": "models",
    "daily_token_limit": "daily", "每日配额": "daily", "日配额": "daily",
    "monthly_token_limit": "monthly", "每月配额": "monthly", "月配额": "monthly",
    "admin_role": "admin_role", "管理员角色": "admin_role",
    "disabled": "disabled", "禁用": "disabled",
}


def _csv_value(row: list[str], indexes: dict[str, int], key: str, fallback: int,
               default: str = "") -> str:
    idx = indexes.get(key)
    if idx is not None and idx < len(row):
        return (row[idx] or "").strip()
    if fallback < len(row):
        return (row[fallback] or "").strip()
    return default


@router.post("/import")
async def import_users(body: ImportBody, request: Request, admin: dict = Depends(admin_user)):
    default_group = await _check_group(body.default_group_id)
    if body.default_role not in ("admin", "user"):
        raise error(400, "默认角色只能是 admin 或 user", DEFAULT_ROLE_INVALID)
    default_admin_role = None
    if body.default_admin_role_id:
        default_admin_role = await _role_row(body.default_admin_role_id)
        if not default_admin_role:
            raise error(400, "默认管理员角色不存在", ADMIN_ROLE_NOT_FOUND)
        _assert_role_assignable(admin, default_admin_role)
    text = (body.text or "").replace("\r\n", "\n").replace("\r", "\n")
    rows = list(csv.reader(io.StringIO(text)))
    header_indexes: dict[str, int] = {}
    start = 0
    if rows and rows[0]:
        first = (rows[0][0] or "").strip().lower()
        if first in _IMPORT_ALIASES:
            for i, h in enumerate(rows[0]):
                key = _IMPORT_ALIASES.get((h or "").strip().lower())
                if key:
                    header_indexes[key] = i
            start = 1
    created, skipped, errors = 0, 0, []
    for line_no, row in enumerate(rows[start:], start + 1):
        if not row or not any((x or "").strip() for x in row):
            continue
        username = _csv_value(row, header_indexes, "username", 0)
        password = _csv_value(row, header_indexes, "password", 1)
        role = _csv_value(row, header_indexes, "role", 2, body.default_role) or body.default_role
        group_name = _csv_value(row, header_indexes, "group", 3)
        models_raw = _csv_value(row, header_indexes, "models", 4)
        daily_raw = _csv_value(row, header_indexes, "daily", 5, str(body.default_daily_token_limit))
        monthly_raw = _csv_value(row, header_indexes, "monthly", 6, str(body.default_monthly_token_limit))
        admin_role_name = _csv_value(row, header_indexes, "admin_role", 7)
        disabled_raw = _csv_value(row, header_indexes, "disabled", 99, "0")
        try:
            if len(username) < 2 or len(username) > 32:
                raise ValueError("用户名需要 2–32 位")
            problem = password_problem(password)
            if problem:
                raise ValueError(problem)
            if role not in ("admin", "user"):
                raise ValueError("角色只能是 admin 或 user")
            admin_role_id = None
            if role == "admin":
                if admin_role_name:
                    r = await fetch_one(
                        "SELECT id,name,permissions,is_super FROM admin_roles WHERE name=?",
                        (admin_role_name,))
                elif default_admin_role:
                    r = default_admin_role
                else:
                    raise ValueError("管理员必须绑定有效角色")
                if not r:
                    raise ValueError(f"管理员角色不存在：{admin_role_name or body.default_admin_role_id}")
                _assert_role_assignable(admin, r)
                admin_role_id = r["id"]
            elif admin_role_name:
                raise ValueError("普通用户不能绑定管理员角色")
            group_id = default_group
            if group_name:
                g = await fetch_one("SELECT id FROM user_groups WHERE name=?", (group_name,))
                if not g:
                    raise ValueError(f"用户组不存在：{group_name}")
                group_id = g["id"]
            models = [m.strip() for m in (models_raw or "").replace("；", ",")
                      .replace("，", ",").replace(";", ",").split(",") if m.strip()]
            if not models:
                models = ["*"]
            disabled = 1 if (disabled_raw or "").strip().lower() in (
                "1", "true", "yes", "y", "是", "禁用") else 0
            daily = int(daily_raw or 0)
            monthly = int(monthly_raw or 0)
            if daily < 0 or monthly < 0:
                raise ValueError("配额不能为负数")
            if await fetch_one("SELECT id FROM users WHERE username=?", (username,)):
                skipped += 1
                continue
            uid = await execute(
                "INSERT INTO users(username,password_hash,role,allowed_models,group_id,admin_role_id,"
                "daily_token_limit,monthly_token_limit,disabled,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (username, hash_password(password), role, access.normalize(models), group_id,
                 admin_role_id, daily, monthly, disabled, time.time()))
            await auth_identity.link_identity(uid, "username", username, username)
            created += 1
        except Exception as exc:
            errors.append({"line": line_no, "error": str(exc)})
    await audit(admin, "user.import", detail=f"created={created} skipped={skipped} errors={len(errors)}",
                ip=client_ip(request))
    return {"created": created, "skipped": skipped, "errors": errors}


@router.get("/export")
async def export_users(admin: dict = Depends(admin_user)):
    rows = await fetch_all(
        "SELECT u.username,u.role,u.disabled,u.allowed_models,u.daily_token_limit,"
        "u.monthly_token_limit,u.created_at,u.last_login_at,g.name group_name,r.name admin_role_name "
        "FROM users u LEFT JOIN user_groups g ON g.id=u.group_id "
        "LEFT JOIN admin_roles r ON r.id=u.admin_role_id ORDER BY u.id")
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["username", "role", "group", "admin_role", "disabled", "allowed_models",
                     "daily_token_limit", "monthly_token_limit", "created_at", "last_login_at"])
    for r in rows:
        models = _allowed_out(r.get("allowed_models"))
        models_text = ",".join(models) if isinstance(models, list) else models
        writer.writerow([r["username"], r["role"], r.get("group_name") or "", r.get("admin_role_name") or "",
                         "1" if r.get("disabled") else "0", models_text,
                         r.get("daily_token_limit") or 0, r.get("monthly_token_limit") or 0,
                         r.get("created_at") or "", r.get("last_login_at") or ""])
    return Response(content=out.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="workbench-users.csv"'})


# ------------------------------------------------------------------ 会话# ------------------------------------------------------------------ 会话
@router.get("/sessions")
async def sessions(admin: dict = Depends(admin_user)):
    rows = await fetch_all(
        "SELECT s.id,s.user_id,u.username,s.created_at,s.expires_at,s.ip,s.ua,s.revoked "
        "FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.revoked=0 ORDER BY s.created_at DESC LIMIT 100")
    return {"items": rows}


@router.delete("/sessions/{sid}")
async def kill_session(sid: int, request: Request, admin: dict = Depends(admin_user)):
    reject_legacy_danger("admin.session.revoke")
    row = await fetch_one(
        "SELECT s.id,u.id user_id,u.username,u.role,u.admin_role_id,u.disabled "
        "FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.id=?", (sid,))
    if not row:
        raise error(404, "会话不存在", USER_NOT_FOUND)
    target_role = await _role_row(row.get("admin_role_id"))
    _assert_account_rank(admin, row, target_role)
    await revoke_user_sessions_by_id(sid)
    await audit(admin, "session.revoke", str(sid), ip=client_ip(request))
    return {"ok": True}


async def revoke_user_sessions_by_id(sid: int) -> None:
    await execute("UPDATE sessions SET revoked=1 WHERE id=?", (sid,))

