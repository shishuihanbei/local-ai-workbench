"""口令哈希、会话、CSRF、登录限流与权限依赖。"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass
from typing import Any

from fastapi import Cookie, Depends, HTTPException, Request

from .config import load_config, secret_key
from .db import connect, execute, fetch_one

SESSION_COOKIE = "wb_session"
CSRF_COOKIE = "wb_csrf"
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 14, 8, 1

# ------------------------------------------------------------------ 口令
def hash_password(password: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N,
                        r=SCRYPT_R, p=SCRYPT_P, dklen=32)
    return "scrypt${}${}${}${}${}".format(
        SCRYPT_N, SCRYPT_R, SCRYPT_P,
        base64.b64encode(salt).decode(), base64.b64encode(dk).decode())


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt_b64, hash_b64 = stored.split("$")
        if algo != "scrypt":
            return False
        salt = base64.b64decode(salt_b64)
        dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=int(n),
                            r=int(r), p=int(p), dklen=32)
        return hmac.compare_digest(dk, base64.b64decode(hash_b64))
    except Exception:
        return False


def password_problem(password: str) -> str | None:
    if len(password) < 8:
        return "密码至少 8 位"
    if password.isdigit() or password.isalpha():
        return "密码不能全是数字或全是字母"
    return None


# ------------------------------------------------------------------ 会话
def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def create_session(user_id: int, ip: str, ua: str) -> tuple[str, int]:
    """创建会话，返回 (会话令牌, 会话ID)。"""
    token = secrets.token_urlsafe(40)
    hours = int(load_config().get("session_hours", 72))
    now = time.time()
    db = await connect()
    try:
        cur = await db.execute(
            "INSERT INTO sessions(user_id,token_hash,created_at,expires_at,ip,ua) "
            "VALUES(?,?,?,?,?,?)",
            (user_id, _token_hash(token), now, now + hours * 3600, ip, ua[:300]))
        await db.commit()
        sid = cur.lastrowid
    finally:
        await db.close()
    return token, int(sid)


async def session_user(token: str | None) -> dict[str, Any] | None:
    if not token:
        return None
    row = await fetch_one(
        "SELECT s.id sid, s.expires_at, u.id, u.username, u.role, u.disabled, u.admin_role_id "
        "FROM sessions s JOIN users u ON u.id=s.user_id "
        "WHERE s.token_hash=? AND s.revoked=0",
        (_token_hash(token),))
    if not row:
        return None
    if row["expires_at"] < time.time() or row["disabled"]:
        await execute("UPDATE sessions SET revoked=1 WHERE id=?", (row["sid"],))
        return None
    return {"id": row["id"], "username": row["username"], "role": row["role"],
            "admin_role_id": row["admin_role_id"], "sid": row["sid"]}


async def revoke_session(sid: int) -> None:
    await execute("UPDATE sessions SET revoked=1 WHERE id=?", (sid,))


async def revoke_user_sessions(user_id: int, keep_sid: int | None = None) -> None:
    if keep_sid:
        await execute("UPDATE sessions SET revoked=1 WHERE user_id=? AND id<>?", (user_id, keep_sid))
    else:
        await execute("UPDATE sessions SET revoked=1 WHERE user_id=?", (user_id,))


def new_csrf() -> str:
    return secrets.token_urlsafe(24)


# ------------------------------------------------------------------ Bearer 令牌
def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _b64d(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def create_access_token(user_id: int, sid: int, username: str, role: str,
                        hours: int | None = None) -> tuple[str, int]:
    """返回 (token, 有效期秒)。前后端分离部署时前端用 Bearer 调用。"""
    hours = hours or int(load_config().get("token_hours", 24))
    exp = int(time.time() + hours * 3600)
    payload = {"u": user_id, "s": sid, "n": username, "r": role, "e": exp}
    body = _b64e(json.dumps(payload, separators=(",", ":")).encode())
    sig = _b64e(hmac.new(secret_key().encode(), body.encode(), hashlib.sha256).digest())
    return f"v1.{body}.{sig}", int(hours * 3600)


def verify_access_token(token: str) -> dict[str, Any] | None:
    try:
        prefix, body, sig = token.split(".")
        if prefix != "v1":
            return None
        expect = _b64e(hmac.new(secret_key().encode(), body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expect):
            return None
        payload = json.loads(_b64d(body))
        if int(payload.get("e", 0)) < time.time():
            return None
        return payload
    except Exception:
        return None


async def user_from_any_token(token: str) -> dict[str, Any] | None:
    return await user_from_access_token(token) or await session_user(token)


async def user_from_access_token(token: str) -> dict[str, Any] | None:
    payload = verify_access_token(token)
    if not payload:
        return None
    row = await fetch_one(
        "SELECT s.id sid, s.revoked, s.expires_at, u.username, u.role, u.disabled, u.admin_role_id "
        "FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.id=? AND s.user_id=?",
        (payload["s"], payload["u"]))
    if not row or row["revoked"] or row["disabled"] or row["expires_at"] < time.time():
        return None
    return {"id": payload["u"], "username": row["username"], "role": row["role"],
            "admin_role_id": row["admin_role_id"], "sid": row["sid"]}


def check_csrf(request: Request, csrf_cookie: str | None, csrf_header: str | None) -> bool:
    if csrf_cookie and csrf_header and hmac.compare_digest(csrf_cookie, csrf_header):
        return True
    # 前后端分离：Bearer 令牌本身不受 CSRF 影响
    auth = request.headers.get("authorization", "")
    return auth.lower().startswith("bearer ") and len(auth) > 20


# 统一 CSRF 门禁（IMP-01）：
# - Cookie 会话的非安全方法请求必须同时带 wb_csrf Cookie 与匹配的 X-CSRF-Token；
# - Bearer 令牌、无会话 Cookie 的公开入口与登录/注册类入口不受影响；
# - 路径先按 /api/v1 -> /api 归一化，避免通过版本别名绕过。
CSRF_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})
CSRF_EXEMPT_PATHS = frozenset({
    "/api/auth/setup",
    "/api/auth/login",
    "/api/auth/register",
    "/api/auth/otp/send",
    "/api/auth/otp/login",
    "/api/auth/otp/register",
})
CSRF_EXEMPT_PREFIXES = (
    "/api/auth/oauth/",
    "/api/cluster/agent/",
    "/v1/",
)


def normalize_api_path(path: str) -> str:
    """把 /api/v1/... 归一化成内部路由使用的 /api/...。"""
    if path == "/api/v1":
        return "/api"
    if path.startswith("/api/v1/"):
        return "/api" + path[len("/api/v1"):]
    return path


def csrf_required(request: Request, path: str | None = None) -> bool:
    """判断当前请求是否必须通过统一 CSRF 校验。"""
    if request.method.upper() in CSRF_SAFE_METHODS:
        return False
    actual = normalize_api_path(path if path is not None else request.scope.get("path", ""))
    normalized = actual.rstrip("/") or "/"
    if normalized in CSRF_EXEMPT_PATHS:
        return False
    if any(actual.startswith(prefix) for prefix in CSRF_EXEMPT_PREFIXES):
        return False
    # 只有浏览器 Cookie 会话需要 CSRF；没有会话 Cookie 时交给鉴权层返回 401
    if not request.cookies.get(SESSION_COOKIE):
        return False
    return not check_csrf(
        request,
        request.cookies.get(CSRF_COOKIE),
        request.headers.get("x-csrf-token"),
    )


async def current_user(request: Request,
                       wb_session: str | None = Cookie(default=None, alias=SESSION_COOKIE),
                       ) -> dict[str, Any]:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        raw = auth.split(" ", 1)[1].strip()
        user = await user_from_access_token(raw) or await session_user(raw)
        if user:
            return user
    user = await session_user(wb_session)
    if not user:
        raise HTTPException(status_code=401, detail="未登录或令牌已失效")
    return user


# 管理端模块权限：角色勾选这些模块后，只能访问对应路径。
PERMISSION_MODULES: dict[str, str] = {
    "overview": "概览",
    "org": "企业设置",
    "moderation": "内容安全",
    "requests": "调用记录",
    "users": "用户与组织",
    "auth": "登录方式",
    "providers": "供应商",
    "routes": "路由规则",
    "api": "API Key",
    "network": "网络与穿透",
    "websearch": "联网检索",
    "parsing": "附件解析",
    "deploy": "部署与模型引擎",
    "cluster": "多机算力池",
    "models": "模型目录",
    "kb": "知识库",
    "library": "资料库",
    "memory": "长期记忆",
    "backup": "备份迁移",
    "audit": "审计日志",
    "database": "数据库中心",
    "share": "网站分享",
    "skills": "技能",
    "prompts": "提示词中心",
    "front": "前台功能",
    "agents": "智能体",
    "mcp": "MCP 扩展",
    "partners": "伙伴",
    "squads": "小队",
    "announcements": "公告",
    "tickets": "服务台",
    "conv_shares": "对话分享",
    "plugins": "插件扩展",
}
ALL_PERMISSIONS: list[str] = sorted(PERMISSION_MODULES)

# 权限分组只影响控制台里的勾选顺序，不参与鉴权。
PERMISSION_GROUPS: dict[str, str] = {
    "overview": "概览",
    "providers": "模型与资源", "routes": "模型与资源", "api": "模型与资源",
    "models": "模型与资源", "kb": "模型与资源", "library": "模型与资源",
    "memory": "模型与资源", "skills": "模型与资源", "prompts": "模型与资源",
    "deploy": "模型与资源", "cluster": "模型与资源", "websearch": "模型与资源",
    "parsing": "模型与资源", "network": "模型与资源",
    "users": "用户与协作", "org": "用户与协作", "agents": "用户与协作",
    "mcp": "用户与协作",
    "partners": "用户与协作", "squads": "用户与协作", "announcements": "用户与协作",
    "tickets": "用户与协作", "conv_shares": "用户与协作",
    "auth": "系统与安全", "backup": "系统与安全", "audit": "系统与安全",
    "database": "系统与安全", "share": "系统与安全", "front": "系统与安全",
    "moderation": "系统与安全", "requests": "系统与安全",
    "plugins": "系统与安全",
}
PERMISSION_GROUP_ORDER = ("概览", "模型与资源", "用户与协作", "系统与安全", "其他")

# 顺序很重要：先匹配更长的具体前缀。
ADMIN_PATH_PERMISSIONS: list[tuple[str, str]] = [
    ("/api/admin/overview", "overview"),
    ("/api/admin/dashboard", "overview"),
    ("/api/admin/assist", "overview"),
    ("/api/admin/cache", "overview"),
    ("/api/admin/feedback", "overview"),
    ("/api/admin/telemetry", "overview"),
    ("/api/admin/gpu/policy", "overview"),
    # 诊断包里有日志与配置，导出比"看体检结果"更敏感：单独要求审计权限
    ("/api/admin/diagnose/bundle", "audit"),
    ("/api/admin/diagnose", "overview"),
    ("/api/admin/org", "org"),
    ("/api/admin/moderation", "moderation"),
    # 工具与媒体归 agents；MCP 是独立模块，agents 作为旧角色的兼容别名
    ("/api/admin/mcp", "mcp"),
    ("/api/admin/tools", "agents"),
    ("/api/admin/media/manifests", "agents"),
    ("/api/admin/image", "agents"),
    ("/api/admin/agent-templates", "agents"),
    ("/api/admin/agents", "agents"),
    ("/api/admin/agent-skills", "skills"),
    ("/api/admin/partners", "partners"),
    ("/api/admin/squads", "squads"),
    ("/api/admin/announcements", "announcements"),
    ("/api/admin/tickets", "tickets"),
    ("/api/admin/shares", "conv_shares"),
    ("/api/admin/requests", "requests"),
    ("/api/admin/trace", "requests"),
    ("/api/admin/providers", "providers"),
    ("/api/admin/routes", "routes"),
    ("/api/admin/smart-routing", "routes"),
    ("/api/admin/auth-providers", "auth"),
    ("/api/admin/audit", "audit"),
    ("/api/admin/skills", "skills"),
    ("/api/admin/presets", "prompts"),
    ("/api/admin/prompts", "prompts"),
    ("/api/admin/front-features", "front"),
    ("/api/admin/front-icons", "front"),
    ("/api/admin/cluster", "cluster"),
    ("/api/admin/memory", "memory"),
    ("/api/admin/database", "database"),
    ("/api/admin/plugins", "plugins"),
    ("/api/admin/marketplace", "plugins"),
    ("/api/admin/downloads", "models"),
    ("/api/admin/roles", "users"),
    ("/api/admin/groups", "users"),
    ("/api/admin/users", "users"),
    ("/api/admin/uploads", "parsing"),
    ("/api/users", "users"),
    ("/api/library", "library"),
    ("/api/kb", "kb"),
    ("/api/models", "models"),
    ("/api/engines", "deploy"),
    ("/api/onboarding", "deploy"),
    ("/api/media", "agents"),
    ("/api/system/backup", "backup"),
    ("/api/system/backups", "backup"),
    ("/api/system/restore", "backup"),
    ("/api/system/migration", "backup"),
    ("/api/system/share", "share"),
    ("/api/system/shares", "share"),
    ("/api/system/open-migration-folder", "backup"),
    ("/api/system/open-share-folder", "share"),
    ("/api/system/audit", "audit"),
    ("/api/system/websearch", "websearch"),
    ("/api/system/local-deploy", "deploy"),
    ("/api/system/local-platforms", "deploy"),
    ("/api/system/install-llama", "deploy"),
    ("/api/system/install-status", "deploy"),
    ("/api/system/install-progress", "deploy"),
    ("/api/system/hardware", "deploy"),
    ("/api/system/network-check", "deploy"),
    ("/api/system/engine-home", "deploy"),
    ("/api/system/file-retention", "deploy"),
    ("/api/system/autostart", "deploy"),
    ("/api/system/logs", "deploy"),
    ("/api/system/restart-hint", "deploy"),
    ("/api/system/shortcuts", "deploy"),
    ("/api/system/storage", "deploy"),
    ("/api/system/update", "deploy"),
    ("/api/system/settings", "deploy"),
    ("/api/tunnel", "network"),
    ("/api/api-keys", "api"),
]

# 这些接口被多个页面共用，且只涉及低风险开关；任何管理员角色都可访问。
# 注意：/api/system/settings 的字段级授权在 system.py 内部完成。
SAFE_ADMIN_PATHS = {"/api/system/settings"}


def permission_for_path(path: str) -> str | None:
    for prefix, module in ADMIN_PATH_PERMISSIONS:
        if path == prefix or path.startswith(prefix + "/"):
            return module
    # 未登记的管理接口一律拒绝，不再用 overview 兜底
    return None


def permission_paths(module: str) -> list[str]:
    """该权限实际管辖的路径前缀，控制台角色页可直接展示。"""
    return [prefix for prefix, key in ADMIN_PATH_PERMISSIONS if key == module]


def permission_catalog() -> list[dict[str, Any]]:
    """权限模块的唯一目录：角色勾选、接口返回、页面展示都从这里取。"""
    return [{
        "key": key,
        "label": label,
        "group": _module_group(key),
        "paths": permission_paths(key),
    } for key, label in PERMISSION_MODULES.items()]


def permission_groups() -> list[dict[str, Any]]:
    """按业务分组给出的勾选顺序，避免角色页把几十个模块平铺。"""
    result: list[dict[str, Any]] = []
    for name in PERMISSION_GROUP_ORDER:
        keys = [k for k, g in PERMISSION_GROUPS.items() if g == name and k in PERMISSION_MODULES]
        if keys:
            result.append({"name": name,
                           "modules": [{"key": k, "label": PERMISSION_MODULES[k]} for k in keys]})
    other = [k for k in PERMISSION_MODULES if k not in PERMISSION_GROUPS]
    if other:
        result.append({"name": "其他",
                       "modules": [{"key": k, "label": PERMISSION_MODULES[k]} for k in other]})
    return result


def _module_group(key: str) -> str:
    return PERMISSION_GROUPS.get(key, "其他")


def validate_permissions() -> None:
    """导入时自检：路径表里的模块必须存在于目录，目录里的模块不能没人管路径。"""
    unknown = sorted({m for _, m in ADMIN_PATH_PERMISSIONS if m not in PERMISSION_MODULES})
    if unknown:
        raise RuntimeError(f"权限路径表里有未登记模块：{', '.join(unknown)}")
    orphans = sorted(k for k in PERMISSION_MODULES if not permission_paths(k))
    if orphans:
        raise RuntimeError(f"这些权限没有对应路径：{', '.join(orphans)}")


validate_permissions()


def _with_legacy_aliases(permissions: list[str]) -> list[str]:
    """旧角色只勾了 agents 时，继续保留其 MCP 管理能力（新增 mcp 模块不破兼容）。"""
    values = list(permissions)
    if "agents" in values and "mcp" not in values:
        values.append("mcp")
    return values


def effective_role_permissions(role: dict[str, Any] | None) -> list[str]:
    """把一条 admin_roles 记录解析成实际可用的模块集合。

    系统超级角色只看 is_super；普通角色解析 permissions JSON，并把 agents
    旧别名展开成 mcp。任何损坏的 JSON 都 fail-closed 返回空权限。
    """
    if not role:
        return []
    if role.get("is_super"):
        return list(ALL_PERMISSIONS)
    try:
        parsed = json.loads(role.get("permissions") or "[]")
        if not isinstance(parsed, list):
            return []
        values = [p for p in parsed if isinstance(p, str) and p in PERMISSION_MODULES]
        return sorted(set(_with_legacy_aliases(values)))
    except Exception:
        return []


@dataclass
class AdminRoleContext:
    """一次管理员请求的统一角色解析结果。"""

    role_id: int | None = None
    role_name: str = ""
    permissions: list[str] = None  # type: ignore[assignment]
    is_super: bool = False
    error: str = ""

    def __post_init__(self) -> None:
        if self.permissions is None:
            self.permissions = []


async def resolve_admin_role_context(user: dict[str, Any]) -> AdminRoleContext:
    """解析管理员角色；所有鉴权入口必须共用这套规则。

    空角色、无效角色 ID、损坏的角色数据都默认拒绝，不再把空角色当成
    超级管理员。系统超级角色只由 ``is_super=1`` 授予全部模块。
    """
    if user.get("role") != "admin":
        return AdminRoleContext(error="not_admin")
    role_id = user.get("admin_role_id")
    if not role_id:
        return AdminRoleContext(error="role_missing")
    role = await fetch_one(
        "SELECT id,name,permissions,is_super FROM admin_roles WHERE id=?", (role_id,))
    if not role:
        return AdminRoleContext(role_id=int(role_id), error="role_not_found")
    permissions = effective_role_permissions(role)
    return AdminRoleContext(
        role_id=int(role["id"]),
        role_name=str(role.get("name") or ""),
        permissions=permissions,
        is_super=bool(role.get("is_super")),
    )


async def admin_permissions(user: dict[str, Any]) -> list[str]:
    """当前管理员可访问的模块；空角色和无效角色都默认拒绝。"""
    ctx = await resolve_admin_role_context(user)
    return ctx.permissions


async def admin_user(request: Request,
                     user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
    ctx = await resolve_admin_role_context(user)
    if ctx.error == "not_admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    if ctx.error == "role_missing":
        raise HTTPException(status_code=403, detail="管理员角色未绑定，已默认拒绝；请联系系统超级管理员修复")
    if ctx.error == "role_not_found":
        raise HTTPException(status_code=403, detail="管理员角色不存在，请联系系统超级管理员")
    module = permission_for_path(request.url.path)
    path = request.url.path.rstrip("/")
    if module is None:
        # 未登记的管理接口默认拒绝：权限表漏登记不能再变成"人人可进"
        raise HTTPException(status_code=403, detail="该管理接口未登记权限，已默认拒绝")
    if path not in SAFE_ADMIN_PATHS and module not in ctx.permissions:
        raise HTTPException(
            status_code=403,
            detail=f"当前管理员角色「{ctx.role_name}」没有「{PERMISSION_MODULES.get(module, module)}」权限")
    user["admin_permissions"] = ctx.permissions
    user["admin_role_name"] = ctx.role_name or "未绑定（无管理权限）"
    user["admin_role_is_super"] = ctx.is_super
    return user


async def any_user_or_none(request: Request) -> dict[str, Any] | None:
    token = request.cookies.get(SESSION_COOKIE)
    return await session_user(token)


# ------------------------------------------------------------------ 登录限流
_FAILS: dict[str, list[float]] = {}
MAX_FAILS, WINDOW, LOCK = 5, 600, 900


def login_blocked(key: str) -> int:
    """返回剩余锁定秒数；0 表示可尝试。"""
    now = time.time()
    hist = [t for t in _FAILS.get(key, []) if now - t < WINDOW]
    _FAILS[key] = hist
    if len(hist) >= MAX_FAILS:
        until = hist[-1] + LOCK
        if until > now:
            return int(until - now)
        _FAILS[key] = []
    return 0


def note_login_fail(key: str) -> None:
    _FAILS.setdefault(key, []).append(time.time())


def clear_login_fail(key: str) -> None:
    _FAILS.pop(key, None)


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else ""
