"""系统信息、日志、设置、审计、备份。"""
from __future__ import annotations

import json
import platform
import re
import shutil
import socket
import sys
import time
from urllib.parse import urlsplit, urlunsplit

import psutil
from fastapi import APIRouter, Depends, File, Query, Request, UploadFile
from .danger import reject_legacy_danger
from ..errors import (
    APIError, AUTOSTART_FAILED, BACKUP_FILE_INVALID, BACKUP_NOT_FOUND, BACKUP_PACKAGE_FAILED,
    BACKUP_TOO_LARGE, CONFIG_INVALID, DANGER_CONFIRMATION_REQUIRED, FORBIDDEN, LOG_NOT_FOUND,
    NOT_LOCAL, PLATFORM_UNKNOWN, SHORTCUT_FAILED, UNAUTHORIZED, WEBSEARCH_DISABLED,
    WEBSEARCH_FAILED, WEBSEARCH_PARAM_INVALID, error,
)
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from ..config import BASE_DIR, DATA_DIR, LOG_DIR, load_config, model_file_path, model_row_path, save_config
from ..db import audit, fetch_all, fetch_one
from .. import ollama_tags
from ..version import VERSION
from ..security import (PERMISSION_MODULES, admin_permissions, admin_user, any_user_or_none,
                        current_user, permission_for_path, resolve_admin_role_context,
                        user_from_any_token)
from ..services import (autostart, backup, deploy_advice, gpu_memory, hardware, inference_devices,
                        installer, llama, netinfo, platform_deploy, platform_models,
                        platform_store, platforms, retention, shortcuts, storage, websearch)

router = APIRouter(prefix="/api/system", tags=["system"])

# 部署状态会被控制台定时刷新；平台探测有 2.5 秒超时，缓存 45 秒，
# 避免空闲时反复扫全部平台。scan=1 用于打开部署页/装完平台后强制刷新。
_LOCAL_DEPLOY_CACHE: tuple[float, tuple, dict] = (0.0, (), {})
_LOCAL_DEPLOY_TTL = 45.0


def _invalidate_local_deploy_cache() -> None:
    global _LOCAL_DEPLOY_CACHE
    _LOCAL_DEPLOY_CACHE = (0.0, (), {})
    platform_deploy.invalidate_detect()


async def _admin_from_request(request: Request, token: str | None = None) -> dict:
    user = await user_from_any_token(token) if token else None
    auth = request.headers.get("authorization", "")
    if not user and auth.lower().startswith("bearer "):
        user = await user_from_any_token(auth.split(" ", 1)[1].strip())
    if not user:
        user = await any_user_or_none(request)
    if not user:
        raise error(401, "未登录或令牌已失效", UNAUTHORIZED)
    if user["role"] != "admin":
        raise error(403, "需要管理员权限", FORBIDDEN)
    permissions = await admin_permissions(user)
    module = permission_for_path(request.url.path)
    if module is None or module not in permissions:
        label = PERMISSION_MODULES.get(module or "", module or "未知")
        raise error(403, f"当前管理员角色没有「{label}」权限", FORBIDDEN)
    user["admin_permissions"] = permissions
    return user
START_TS = time.time()

SETTING_KEYS = [
    "upstream_base", "upstream_key", "upstream_port", "ctx", "threads", "gpu_layers",
    "system_prompt", "tts_voice", "session_hours", "models_dir", "llama_dir", "llama_bin",
    "tunnel_target", "tunnel_provider", "tunnel_token", "tunnel_domain", "github_proxy", "kb_enabled", "kb_top_k",
    "library_enabled", "library_max_chars", "library_max_docs",
    "stream_idle_guard", "stream_idle_seconds",
    "agent_mode_enabled", "agent_max_turns",
    "agent_tool_kb", "agent_tool_library", "agent_tool_web", "agent_tool_attachments",
    "agent_semi_enabled",
    "code_sandbox_enabled", "code_sandbox_timeout", "code_sandbox_memory_mb", "code_sandbox_admin_only",
    "frontend_url", "allow_register",
    "org_name", "org_short_name", "org_domain", "org_industry", "org_size",
    "org_contact_name", "org_contact_email",
    "watermark_enabled", "watermark_text",
]

# 敏感设置：GET 永远不返回明文，PUT 必须由对应模块的管理员角色操作。
SENSITIVE_SETTING_KEYS = {"upstream_key", "tunnel_token"}
SECRET_MASK = "****"

# 设置字段与权限模块的对应关系：PUT 时逐字段校验，避免任一管理员角色改全局安全配置。
SETTING_PERMISSIONS: dict[str, str] = {
    "upstream_base": "providers", "upstream_key": "providers", "upstream_port": "providers",
    "system_prompt": "agents", "tts_voice": "front",
    "session_hours": "users", "allow_register": "users",
    "models_dir": "deploy", "llama_dir": "deploy", "llama_bin": "deploy",
    "ctx": "deploy", "threads": "deploy", "gpu_layers": "deploy", "github_proxy": "deploy",
    "tunnel_target": "network", "tunnel_provider": "network", "tunnel_token": "network",
    "tunnel_domain": "network",
    "kb_enabled": "kb", "kb_top_k": "kb",
    "library_enabled": "library", "library_max_chars": "library", "library_max_docs": "library",
    "stream_idle_guard": "agents", "stream_idle_seconds": "agents",
    "agent_mode_enabled": "agents", "agent_max_turns": "agents",
    "agent_tool_kb": "agents", "agent_tool_library": "agents",
    "agent_tool_web": "agents", "agent_tool_attachments": "agents",
    "agent_semi_enabled": "agents",
    "code_sandbox_enabled": "agents", "code_sandbox_timeout": "agents",
    "code_sandbox_memory_mb": "agents", "code_sandbox_admin_only": "agents",
    "frontend_url": "front",
    "org_name": "org", "org_short_name": "org", "org_domain": "org", "org_industry": "org",
    "org_size": "org", "org_contact_name": "org", "org_contact_email": "org",
    "watermark_enabled": "org", "watermark_text": "org",
}


def _setting_permission(key: str) -> str | None:
    # 没有显式登记的字段默认拒绝，避免以后新增设置悄悄落到 deploy 权限
    return SETTING_PERMISSIONS.get(key)


def _is_masked_secret(value: object) -> bool:
    """前端回传的脱敏占位符不能当成真实密钥写入。"""
    text = str(value or "").strip()
    compact = text.replace(" ", "")
    return bool(compact) and (set(compact) <= {"*", "•", "·"} or text == "已配置")


def _can_write_setting(user: dict, key: str) -> bool:
    return _setting_permission(key) in set(user.get("admin_permissions") or [])


URL_SETTING_KEYS = {"upstream_base", "github_proxy", "frontend_url"}


def _redact_url_userinfo(value: object) -> str:
    """把 URL 里的 user:password@ 隐藏掉；普通地址保持原样。"""
    text = str(value or "")
    # 没有 scheme 的代理地址（如 user:pass@host）也要遮住 userinfo。
    # 先做这一步：urlsplit 会把 "user:pass@host" 误判成 scheme="user"，拿不到 netloc。
    # 用贪婪匹配取 authority 里最后一个 @：口令里没转义的 @ 也不能把后半段漏出来。
    match = re.match(r"(//)?[^/?#\s]+@", text)
    if match:
        return (match.group(1) or "") + "***@" + text[match.end():]
    try:
        parts = urlsplit(text)
        if parts.scheme and parts.netloc and "@" in parts.netloc:
            host = parts.netloc.rsplit("@", 1)[1]
            return urlunsplit((parts.scheme, "***@" + host, parts.path, parts.query, parts.fragment))
    except ValueError:
        pass
    return text


def _is_unchanged_placeholder(key: str, value: object) -> bool:
    """脱敏占位符只表示“保持原值”，不能写回配置。"""
    if key in SENSITIVE_SETTING_KEYS:
        return value is None or not str(value).strip() or _is_masked_secret(value)
    if key in URL_SETTING_KEYS and "***@" in str(value or ""):
        return True
    return False


def _settings_payload(cfg: dict) -> dict:
    """设置读取的唯一出口：敏感字段只给是否配置，URL 里的账号密码也脱敏。"""
    data = {k: cfg.get(k) for k in SETTING_KEYS}
    for key in URL_SETTING_KEYS:
        data[key] = _redact_url_userinfo(cfg.get(key))
    for key in SENSITIVE_SETTING_KEYS:
        raw = str(cfg.get(key) or "").strip()
        data[key] = SECRET_MASK if raw else ""
        data[key + "_set"] = bool(raw)
    return data


class SettingsBody(BaseModel):
    pass


class LocalDeployBody(BaseModel):
    enabled: bool
    platforms: list[str] | None = None
    endpoints: dict[str, str] | None = None
    github_proxy: str | None = None


class OllamaPullBody(BaseModel):
    tag: str = ""


class LocalPlatformsBody(BaseModel):
    platforms: list[str] | None = None
    endpoints: dict[str, str] | None = None
    github_proxy: str | None = None


class WebsearchBody(BaseModel):
    enabled: bool | None = None
    max_sources: int | None = None
    max_pages: int | None = None


class WebsearchTestBody(BaseModel):
    query: str = ""
    max_sources: int | None = None
    max_pages: int | None = None


class FileRetentionBody(BaseModel):
    days: int


# T18 F06：/api/system/info 只对控制台管理员返回内部部署细节。
# 普通用户保留全部键与类型（前端零改动），但路径/内网地址/组织联系人/系统提示词一律留空，
# 避免普通账号拿到本机目录结构与内网拓扑；密钥仍走 _settings_payload 的掩码逻辑。
_INTERNAL_CONFIG_KEYS = (
    "models_dir", "llama_dir", "llama_bin",
    "upstream_base", "github_proxy",
    "system_prompt", "org_contact_name", "org_contact_email",
)


async def _sees_internal_info(user: dict) -> bool:
    """是否是控制台管理员（角色已绑定且有效）；无效/未绑定角色按普通用户处理。"""
    if str(user.get("role") or "") != "admin":
        return False
    try:
        return not (await resolve_admin_role_context(user)).error
    except Exception:
        return False


def _restrict_system_info(payload: dict) -> dict:
    """把内部部署细节裁成空值；键集合与类型保持不变。"""
    app = dict(payload.get("app") or {})
    app["data_dir"] = ""
    app["ips"] = []
    payload["app"] = app
    config = dict(payload.get("config") or {})
    for key in _INTERNAL_CONFIG_KEYS:
        if key in config:
            config[key] = ""
    payload["config"] = config
    tunnel = dict(payload.get("tunnel") or {})
    if "target" in tunnel:
        tunnel["target"] = ""
    payload["tunnel"] = tunnel
    return payload


def _local_ips() -> list[str]:
    ips = []
    try:
        for name, addrs in psutil.net_if_addrs().items():
            if any(k in name for k in ("Loopback", "蓝牙", "Bluetooth", "vEthernet", "VMware", "Virtual")):
                continue
            for a in addrs:
                if a.family == socket.AF_INET and not a.address.startswith(("127.", "169.254.")):
                    ips.append(f"{a.address} ({name})")
    except Exception:
        pass
    return ips


@router.get("/info")
async def info(user: dict = Depends(current_user)):
    cfg = load_config()
    disk = shutil.disk_usage(str(DATA_DIR))
    mem = psutil.virtual_memory()
    cpu_percent = psutil.cpu_percent(interval=0.3)
    status = await llama.server.status()
    from ..services.tunnel import tunnel
    tunnel_status = tunnel.status()
    tunnel_status["frontend_url"] = _redact_url_userinfo(tunnel_status.get("frontend_url"))
    payload = {
        "app": {
            "version": VERSION,
            "uptime": round(time.time() - START_TS, 1),
            "panel_port": cfg["port"],
            "python": sys.version.split()[0],
            "platform": f"{platform.system()} {platform.release()}",
            "ips": _local_ips(),
            "data_dir": str(DATA_DIR),
        },
        "host": {
            "cpu_percent": cpu_percent,
            "cpu_count": psutil.cpu_count(),
            "mem_total": mem.total,
            "mem_used": mem.used,
            "mem_percent": mem.percent,
            "disk_total": disk.total,
            "disk_free": disk.free,
            "disk_percent": round(disk.used * 100 / disk.total, 1),
            "boot_time": psutil.boot_time(),
        },
        "model": status,
        "tunnel": tunnel_status,
        "config": _settings_payload(cfg),
    }
    if not await _sees_internal_info(user):
        payload = _restrict_system_info(payload)
    return payload


@router.get("/stats")
async def stats(user: dict = Depends(current_user)):
    mem = psutil.virtual_memory()
    cpu = psutil.cpu_percent(interval=0.2)
    return {"cpu": cpu, "mem": mem.percent, "mem_used": mem.used, "mem_total": mem.total}


LOG_FILES = {
    "llama": LOG_DIR / "llama.log",
    "ollama": LOG_DIR / "ollama.log",
    "tunnel": LOG_DIR / "tunnel.log",
    "app": LOG_DIR / "app.log",
}


@router.get("/logs")
async def logs(file: str = Query("llama"), tail: int = 200, plain: int = 0,
               user: dict = Depends(admin_user)):
    p = LOG_FILES.get(file)
    if not p:
        raise error(404, "未知日志", LOG_NOT_FOUND)
    lines = []
    if p.exists():
        text = p.read_bytes()[-300_000:].decode("utf-8", "replace")
        lines = text.splitlines()[-min(tail, 1000):]
    if plain:
        body = "\n".join(lines) or "暂无日志"
        return PlainTextResponse(body, headers={"Cache-Control": "no-store"})
    return {"lines": lines, "file": file}


@router.get("/settings")
async def get_settings(request: Request, user: dict = Depends(admin_user)):
    cfg = load_config()
    data = _settings_payload(cfg)
    origin = netinfo.origin(request)
    configured = str(cfg.get("frontend_url") or "").strip()
    auto = bool(cfg.get("serve_frontend", False) and origin)
    if auto:
        # 本机打开控制台时，前端按钮默认走局域网（跟随桌面图标地址偏好）；
        # 已经通过局域网/域名访问的，就沿用当前访问地址。
        host = (urlsplit(origin).hostname or "").lower()
        if host in ("127.0.0.1", "localhost", "::1", ""):
            base = shortcuts.base_url().rstrip("/") or origin
        else:
            base = origin
        data["frontend_url"] = f"{base}/"
    data["frontend_url_auto"] = auto
    data["frontend_url_configured"] = _redact_url_userinfo(configured)
    data["request_origin"] = origin
    data["client_ip"] = netinfo.client_ip(request)
    return data


@router.get("/local-access")
async def local_access(request: Request, user: dict = Depends(current_user)):
    """当前浏览器是否运行在工作台这台电脑上（决定“打开文件夹”类按钮可用）。

    注意：本机通过局域网地址访问也算本机——只认 127.0.0.1 会误判。
    """
    return {
        "local": netinfo.is_local_request(request),
        "client_ip": netinfo.client_ip(request),
        "origin": netinfo.origin(request),
    }


@router.put("/settings")
async def put_settings(body: dict, user: dict = Depends(admin_user)):
    cfg = load_config()
    # 先做整批授权检查，避免部分字段已经写入后才报 403
    denied = []
    for k, v in (body or {}).items():
        if k not in SETTING_KEYS:
            continue
        if _is_unchanged_placeholder(k, v):
            # 空值/脱敏占位符代表“不修改”，防止回传页面时误清空密钥
            continue
        if not _can_write_setting(user, k):
            denied.append(k)
    if denied:
        raise error(403, "当前管理员角色不能修改这些设置：" + "、".join(denied), FORBIDDEN)

    changed = []
    for k, v in (body or {}).items():
        if k not in SETTING_KEYS:
            continue
        if _is_unchanged_placeholder(k, v):
            continue
        if k == "frontend_url" and v:
            v = str(v).strip()
            if not v.startswith(("http://", "https://")):
                raise error(400, "frontend_url 只支持 http/https 地址", CONFIG_INVALID)
        default = cfg.get(k)
        if isinstance(default, bool):
            v = bool(v)
        elif isinstance(default, int) and v not in (None, ""):
            try:
                v = int(v)
            except (TypeError, ValueError):
                raise error(400, f"{k} 需要整数", CONFIG_INVALID)
        cfg[k] = v
        changed.append(k)
    save_config(cfg)
    # 审计只记字段名，不记值，避免密钥进入日志
    await audit(user, "settings.update", detail=",".join(changed))
    return {"ok": True, "changed": changed}


@router.get("/storage")
async def storage_status(user: dict = Depends(admin_user)):
    """模型目录、部署平台目录，以及默认位置。"""
    return storage.status()


@router.put("/storage")
async def storage_update(body: dict, request: Request, user: dict = Depends(admin_user)):
    """保存自定义模型目录 / 部署平台目录；只改路径，不自动搬文件。"""
    reject_legacy_danger("system.storage.update")
    try:
        result = await run_in_threadpool(
            storage.set_paths,
            (body or {}).get("models_dir"),
            (body or {}).get("platforms_dir"),
        )
    except ValueError as exc:
        raise error(400, str(exc), CONFIG_INVALID) from exc
    await audit(user, "settings.storage", detail=json.dumps(
        {"models_dir": result.get("models_dir"), "platforms_dir": result.get("platforms_dir")},
        ensure_ascii=False))
    return result


@router.get("/audit")
async def audit_list(page: int = 1, size: int = 30, action: str = "", user: dict = Depends(admin_user)):
    where, params = "", []
    if action:
        where = "WHERE action LIKE ?"
        params.append(f"%{action}%")
    total = await fetch_one(f"SELECT COUNT(*) c FROM audit_logs {where}", params)
    rows = await fetch_all(
        f"SELECT * FROM audit_logs {where} ORDER BY ts DESC LIMIT ? OFFSET ?",
        params + [size, (page - 1) * size])
    return {"items": rows, "total": (total or {}).get("c", 0), "page": page, "size": size}


@router.get("/backup")
async def backup_download(request: Request, token: str | None = None):
    user = await _admin_from_request(request, token)
    try:
        path = await run_in_threadpool(backup.create_backup)
    except backup.BackupError as exc:
        raise error(400, str(exc), BACKUP_PACKAGE_FAILED) from exc
    await audit(user, "system.backup", path.name)
    return FileResponse(path, filename=path.name, media_type="application/zip")


@router.get("/backups")
async def backup_list(request: Request, user: dict = Depends(admin_user)):
    summary = await run_in_threadpool(backup.package_summary)
    return {
        "items": await run_in_threadpool(backup.list_backups),
        "summary": summary,
        "kinds": [{"kind": k["kind"], "label": k["label"], "keep": k["keep"],
                   "directory": k["directory"]} for k in summary["kinds"]],
        "backup_dir": str(backup.BACKUP_DIR),
        "migration_dir": str(backup.MIGRATION_DIR),
        "share_dir": str(backup.SHARE_DIR),
    }


@router.get("/file-retention")
async def file_retention(user: dict = Depends(admin_user)):
    """生成文档保留周期与磁盘占用，供备份页展示。"""
    return await retention.stats()


@router.put("/file-retention")
async def set_file_retention(body: FileRetentionBody, user: dict = Depends(admin_user)):
    reject_legacy_danger("system.retention.update")
    days = retention.clamp_days(body.days)
    if not retention.MIN_DAYS <= body.days <= retention.MAX_DAYS:
        raise error(400, f"保留天数需在 {retention.MIN_DAYS}–{retention.MAX_DAYS} 天之间", CONFIG_INVALID)
    cfg = load_config()
    cfg["generated_file_retention_days"] = days
    save_config(cfg)
    result = await retention.apply_days(days)
    await audit(user, "files.retention.update", detail=f"{days}天，清理{result['removed']}个")
    return {"ok": True, "result": result, **await retention.stats(days)}


@router.post("/file-retention/cleanup")
async def cleanup_file_retention(request: Request, user: dict = Depends(admin_user)):
    reject_legacy_danger("system.retention.cleanup")
    result = await retention.cleanup_once()
    await audit(user, "files.retention.cleanup", detail=f"清理{result['removed']}个")
    return {"ok": True, "result": result, **await retention.stats()}


@router.get("/migration")
@router.post("/migration")
async def migration_download(request: Request, token: str | None = None, save: bool = False):
    # GET 兼容旧版控制台缓存；新版控制台统一用 POST。
    user = await _admin_from_request(request, token)
    try:
        path = await run_in_threadpool(backup.create_migration_package)
    except backup.BackupError as exc:
        raise error(400, str(exc), BACKUP_PACKAGE_FAILED) from exc
    await audit(user, "system.migration", path.name)
    if save:
        return {
            "ok": True,
            "kind": "migration",
            "name": path.name,
            "path": str(path),
            "directory": str(path.parent),
            "size": path.stat().st_size,
            "download_url": f"/api/system/backups/{path.name}",
        }
    return FileResponse(path, filename=path.name, media_type="application/zip")


@router.post("/open-migration-folder")
async def open_migration_folder(request: Request, token: str | None = None):
    await _admin_from_request(request, token)
    if not netinfo.is_local_request(request):
        raise APIError(403, "只能在运行工作台的电脑上打开这个文件夹（本机用局域网地址访问也可以）", NOT_LOCAL)
    try:
        path = await run_in_threadpool(backup.open_migration_folder)
    except backup.BackupError as exc:
        raise error(400, str(exc), BACKUP_PACKAGE_FAILED) from exc
    return {"ok": True, "path": path}


@router.get("/shares")
async def share_list(request: Request, user: dict = Depends(admin_user)):
    return {
        "items": await run_in_threadpool(backup.list_shares),
        "share_dir": str(backup.SHARE_DIR),
    }


@router.get("/share")
@router.post("/share")
async def share_download(request: Request, token: str | None = None, save: bool = False):
    user = await _admin_from_request(request, token)
    try:
        path = await run_in_threadpool(backup.create_share_package)
    except backup.BackupError as exc:
        raise error(400, str(exc), BACKUP_PACKAGE_FAILED) from exc
    await audit(user, "system.share", path.name)
    if save:
        return {
            "ok": True,
            "kind": "share",
            "name": path.name,
            "path": str(path),
            "directory": str(path.parent),
            "size": path.stat().st_size,
            "download_url": f"/api/system/shares/{path.name}",
            "includes_data": False,
        }
    return FileResponse(path, filename=path.name, media_type="application/zip")


@router.post("/open-share-folder")
async def open_share_folder(request: Request, token: str | None = None):
    await _admin_from_request(request, token)
    if not netinfo.is_local_request(request):
        raise APIError(403, "只能在运行工作台的电脑上打开这个文件夹（本机用局域网地址访问也可以）", NOT_LOCAL)
    try:
        path = await run_in_threadpool(backup.open_share_folder)
    except backup.BackupError as exc:
        raise error(400, str(exc), BACKUP_PACKAGE_FAILED) from exc
    return {"ok": True, "path": path}


@router.get("/shares/{name}")
async def share_file(name: str, request: Request, user: dict = Depends(admin_user)):
    try:
        path = backup.share_path(name)
    except backup.BackupError as exc:
        raise error(404, str(exc), BACKUP_NOT_FOUND) from exc
    return FileResponse(path, filename=path.name, media_type="application/zip")


@router.delete("/shares/{name}")
async def share_delete(name: str, request: Request, user: dict = Depends(admin_user)):
    reject_legacy_danger("system.share.delete")
    try:
        backup.delete_share(name)
    except backup.BackupError as exc:
        raise error(404, str(exc), BACKUP_NOT_FOUND) from exc
    await audit(user, "system.share.delete", name)
    return {"ok": True}


@router.get("/backups/{name}")
async def backup_file(name: str, request: Request, user: dict = Depends(admin_user)):
    try:
        path = backup.backup_path(name)
    except backup.BackupError as exc:
        raise error(404, str(exc), BACKUP_NOT_FOUND) from exc
    return FileResponse(path, filename=path.name, media_type="application/zip")


@router.delete("/backups/{name}")
async def delete_backup_file(name: str, request: Request, user: dict = Depends(admin_user)):
    reject_legacy_danger("system.backup.delete")
    try:
        backup.delete_backup(name)
    except backup.BackupError as exc:
        raise error(404, str(exc), BACKUP_NOT_FOUND) from exc
    await audit(user, "system.backup.delete", name)
    return {"ok": True}


@router.post("/restore/stage")
async def stage_restore_backup(
    request: Request,
    file: UploadFile = File(...),
    user: dict = Depends(admin_user),
):
    """暂存并校验备份包，返回 stage_id 供 ConfirmDanger 预览/确认执行。"""
    if not (file.filename or "").lower().endswith(".zip"):
        raise error(400, "只支持备份 zip 文件", BACKUP_FILE_INVALID)
    tmp = DATA_DIR / f"restore-upload-{int(time.time() * 1000)}.zip"
    total = 0
    try:
        with tmp.open("wb") as out:
            while chunk := await file.read(1024 * 1024):
                total += len(chunk)
                if total > backup.MAX_RESTORE_BYTES:
                    raise error(413, "备份文件超过 1GB", BACKUP_TOO_LARGE)
                out.write(chunk)
        meta = await run_in_threadpool(backup.stage_restore_upload, tmp, file.filename or "")
    except backup.BackupError as exc:
        raise error(400, str(exc), BACKUP_FILE_INVALID) from exc
    finally:
        tmp.unlink(missing_ok=True)
    await audit(user, "system.restore.stage", meta["filename"], meta["stage_id"])
    return {
        "ok": True,
        "stage_id": meta["stage_id"],
        "filename": meta["filename"],
        "size": meta["size"],
        "staged_at": meta["staged_at"],
    }


@router.delete("/restore/stage/{stage_id}")
async def discard_restore_stage(stage_id: str, request: Request,
                                user: dict = Depends(admin_user)):
    removed = await run_in_threadpool(backup.discard_staged_restore, stage_id)
    if removed:
        await audit(user, "system.restore.discard", stage_id)
    return {"ok": True, "discarded": bool(removed)}


@router.post("/restore")
async def restore_backup(
    request: Request,
    file: UploadFile | None = File(None),
    user: dict = Depends(admin_user),
):
    """旧恢复接口已关闭直调入口，必须走暂存 → ConfirmDanger 预览 → 确认执行。"""
    raise APIError(
        409,
        "恢复操作必须通过确认流程执行：请先上传到 /api/system/restore/stage，再经 /api/danger/preview 与 /api/danger/execute 确认",
        DANGER_CONFIRMATION_REQUIRED,
        extra={"operation": "system.restore"},
    )


@router.post("/restart-hint")
async def restart_hint(user: dict = Depends(admin_user)):
    """前端提示用：某些设置需要重启服务生效。"""
    return {"ok": True, "msg": "部分设置（端口、目录）需要重启服务后生效"}


@router.get("/autostart")
async def get_autostart(user: dict = Depends(admin_user)):
    """开机自启状态：是否已开启、用哪种机制、具体文件路径。"""
    return autostart.status()


@router.post("/autostart")
async def post_autostart(user: dict = Depends(admin_user)):
    """一键开启开机自启（Windows 启动项 / systemd / launchd / crontab）。"""
    res = await run_in_threadpool(autostart.enable)
    if not res.get("ok"):
        raise error(400, res.get("message") or "开启失败", AUTOSTART_FAILED)
    await audit(user, "system.autostart.on", res.get("mechanism", ""), res.get("path", ""))
    return res


@router.delete("/autostart")
async def delete_autostart(request: Request, user: dict = Depends(admin_user)):
    """关闭开机自启，只删注册项，不影响当前运行的服务。"""
    reject_legacy_danger("system.autostart.disable")
    res = await run_in_threadpool(autostart.disable)
    if not res.get("ok"):
        raise error(400, res.get("message") or "关闭失败", AUTOSTART_FAILED)
    await audit(user, "system.autostart.off", res.get("mechanism", ""), res.get("path", ""))
    return res


@router.get("/shortcuts")
async def get_shortcuts(user: dict = Depends(admin_user)):
    """桌面图标状态：是否已放好、双击进哪个地址、可选的前后台地址。"""
    return shortcuts.status()


@router.post("/shortcuts")
async def post_shortcuts(user: dict = Depends(admin_user)):
    """在桌面放一个应用图标：双击进后台，右键可选打开前台 / 打开后台。"""
    res = await run_in_threadpool(shortcuts.create)
    if not res.get("ok"):
        raise error(400, res.get("message") or "创建桌面图标失败", SHORTCUT_FAILED)
    await audit(user, "system.shortcuts.create", res.get("desktop", ""), res.get("urls", {}).get("console", ""))
    return res


@router.put("/shortcuts/settings")
async def put_shortcuts_settings(payload: dict, user: dict = Depends(admin_user)):
    """保存图标打开哪个地址：本机 / 局域网 IP / 自定义外网地址。下次双击生效。"""
    mode = str(payload.get("mode") or "local")
    lan_ip = str(payload.get("lan_ip") or "")
    custom_url = str(payload.get("custom_url") or "")
    try:
        res = await run_in_threadpool(lambda: shortcuts.save_settings(mode, lan_ip, custom_url))
    except ValueError as exc:
        raise error(400, str(exc), CONFIG_INVALID)
    await audit(user, "system.shortcuts.settings", mode, res.get("urls", {}).get("console", ""))
    return res


@router.delete("/shortcuts")
async def delete_shortcuts(request: Request, user: dict = Depends(admin_user)):
    """删除桌面上的工作台图标（不影响服务运行）。"""
    reject_legacy_danger("system.shortcuts.remove")
    res = await run_in_threadpool(shortcuts.remove)
    if not res.get("ok"):
        raise error(400, res.get("message") or "删除桌面图标失败", SHORTCUT_FAILED)
    await audit(user, "system.shortcuts.remove", res.get("desktop", ""), "")
    return res


# ------------------------------------------------------------------ 部署检测 / 一键安装
@router.get("/hardware")
async def hardware_profile(user: dict = Depends(admin_user)):
    """本机配置：CPU、内存、磁盘、GPU、显存账本、llama.cpp 状态、模型目录。"""
    # profile 会采 0.5 秒 CPU，放线程池，避免阻塞其他接口。
    prof = await run_in_threadpool(hardware.profile)
    await _attach_devices(prof)
    prof["deploy_advice"] = deploy_advice.advice(prof)
    prof["install"] = installer.status()
    return prof


async def _attach_devices(prof: dict) -> None:
    """补设备清单与显存账本。任何异常都不影响原有字段：前端按老结构也能跑。"""
    try:
        scanned = await run_in_threadpool(inference_devices.scan, prof)
        devices = list(scanned.get("devices") or [])
        entries = gpu_memory.ledger(devices, ram_free_mb=int(float(prof.get("ram_free_gb") or 0) * 1024))
        prof["devices"] = inference_devices.public(devices)
        prof["gpu_ledger"] = entries
        prof["memory_telemetry"] = scanned.get("telemetry") or "unavailable"
        prof["memory_warnings"] = list(scanned.get("warnings") or [])
        prof["gpu_plan"] = await _plan_for_current_model(
            devices, int(float(prof.get("ram_free_gb") or 0) * 1024))
    except Exception as exc:  # 探测失败只降级，不让部署页整页打不开
        prof.setdefault("devices", [])
        prof.setdefault("gpu_ledger", [])
        prof["memory_telemetry"] = "unavailable"
        prof["memory_warnings"] = [f"设备探测失败：{str(exc)[:120]}"]
        prof["gpu_plan"] = None


async def _plan_for_current_model(devices: list[dict], ram_free_mb: int = 0) -> dict | None:
    """只读计划：当前选中的本地 GGUF 模型能放几层。没有模型就返回 None。"""
    cfg = load_config()
    key = str(cfg.get("model") or "").strip()
    if not key or not devices:
        return None
    try:
        row = await fetch_one("SELECT * FROM models WHERE key=?", (key,))
    except Exception:
        return None
    if not row:
        return None
    filename = str(row.get("filename") or "")
    if not filename.lower().endswith(".gguf"):
        return None
    path = model_row_path(cfg, row)
    if not path.exists():
        return None
    try:
        return await run_in_threadpool(
            lambda: gpu_memory.plan(devices, path, int(cfg.get("ctx") or 8192),
                                    policy=str(cfg.get("gpu_policy") or "auto"),
                                    preferred=str(cfg.get("gpu_device") or ""),
                                    ram_free_mb=ram_free_mb))
    except Exception:
        return None


@router.get("/install-status")
async def install_status(user: dict = Depends(admin_user)):
    return installer.status()


@router.get("/engine-home")
async def engine_home(user: dict = Depends(admin_user)):
    """所有下载/安装产物落在哪：给控制台“文件都在哪”面板用的目录清单。"""
    cfg = load_config()
    rows = await run_in_threadpool(platform_store.summary, cfg)
    bat = BASE_DIR / "uninstall.bat"
    ps1 = BASE_DIR / "uninstall.ps1"
    return {"ok": True, "root": str(BASE_DIR), "dirs": rows,
            "platforms_dir": str(platform_store.platforms_root(cfg)),
            "limits": {
                "downloads": str(platform_store.downloads(cfg)),
                "tmp": str(platform_store.tmp_root(cfg)),
                "cache": str(platform_store.cache_root()),
            },
            "uninstall": {"bat": str(bat), "ps1": str(ps1),
                          "exists": bat.exists() or ps1.exists()}}


@router.post("/install-llama")
async def install_llama(force: bool = False, user: dict = Depends(admin_user)):
    """后台自动下载并安装 llama.cpp（Windows/Linux 预编译包）。"""
    import asyncio
    if installer.STATE.get("running"):
        return {"ok": False, "msg": "安装已在进行中"}
    if hardware.llama_info()["installed"] and not force:
        return {"ok": False, "msg": "本机已安装 llama.cpp；如需覆盖重装请使用 force=true"}
    asyncio.create_task(installer.install_llama())
    await audit(user, "system.install_llama", "start")
    return {"ok": True, "msg": "已开始安装，可轮询进度"}


@router.get("/install-progress")
async def install_progress(user: dict = Depends(admin_user)):
    return installer.STATE


def _clean_github_proxy(value: str | None) -> str | None:
    if value is None:
        return None
    raw = str(value).strip()[:300]
    if raw.lower() in ("off", "direct", "none", "auto", ""):
        return raw.lower() if raw else "auto"
    if not raw.startswith(("http://", "https://")):
        raw = "https://" + raw
    return raw.rstrip("/") + "/"


async def _platform_items(cfg: dict, selected: list[str], srv: dict, scan: bool = False) -> list[dict]:
    items = await platforms.status(cfg, selected, srv, probe_all=scan)
    # enrich 里会扫 PATH、查进程、采 0.5 秒 CPU，放线程池，别堵住事件循环。
    return await run_in_threadpool(platform_deploy.enrich, items)


async def _pick_local_model(cfg: dict) -> dict | None:
    """优先当前配置模型，否则取第一个下载完整的本地模型。"""
    rows = await fetch_all("SELECT * FROM models ORDER BY sort,key")
    preferred = str(cfg.get("model") or "")
    if preferred:
        rows = [r for r in rows if preferred in (r["key"], r.get("alias"), r.get("label"))] + \
               [r for r in rows if preferred not in (r["key"], r.get("alias"), r.get("label"))]
    for row in rows:
        if not int(row.get("installable", 1)):
            continue
        filename = str(row.get("filename") or "")
        if not filename.lower().endswith(".gguf"):
            continue
        path = model_row_path(cfg, row)
        expected = int(row["total_bytes"] or 0)
        if not path.exists():
            continue
        if expected and path.stat().st_size + 1024 < expected:
            continue
        return row
    return None


def _adopt_deployed_platforms(cfg: dict, items: list[dict]) -> list[str]:
    """把已经装好/在跑的平台自动加进“启用的平台”，别让开关只认一个引擎。

    只补一次：记在 platform_auto_added 里，用户之后手动取消勾选会被尊重，
    不会每次刷新又被塞回去；重装/新装另一个平台时会再补新增的那个。
    """
    autoed = {str(x) for x in (cfg.get("platform_auto_added") or []) if str(x)}
    fresh = [i["key"] for i in items
             if i["key"] not in ("llama.cpp", "custom")
             and i.get("compatible") is not False
             and (i.get("installed") or i.get("healthy"))
             and i["key"] not in autoed]
    selected = platforms.normalize_selected(cfg.get("deploy_platforms"))
    if not fresh:
        return selected
    merged = selected + [k for k in fresh if k not in selected]
    cfg["deploy_platforms"] = merged
    cfg["platform_auto_added"] = sorted(autoed | set(fresh))
    save_config(cfg)
    platform_models.invalidate()
    return merged


@router.get("/local-deploy")
async def local_deploy_status(scan: bool = Query(False), user: dict = Depends(admin_user)):
    """本地部署总开关、平台选择与各平台实际状态；会顺带发现已装/在跑的平台。

    以前只探测勾选的平台：装了 LM Studio 没勾选就显示“未选中，不检测”，
    开关里也只列 Ollama。现在每次打开部署页都扫一遍全部平台，
    并把新发现的已装平台自动并入启用列表。
    """
    global _LOCAL_DEPLOY_CACHE
    cfg = load_config()
    key = (tuple(platforms.normalize_selected(cfg.get("deploy_platforms"))),
           bool(cfg.get("local_enabled", True)),
           tuple(sorted(platforms.endpoints(cfg).items())))
    if (not scan and _LOCAL_DEPLOY_CACHE[2] and _LOCAL_DEPLOY_CACHE[1] == key
            and time.time() - _LOCAL_DEPLOY_CACHE[0] <= _LOCAL_DEPLOY_TTL):
        return _LOCAL_DEPLOY_CACHE[2]
    selected = platforms.normalize_selected(cfg.get("deploy_platforms"))
    srv = await llama.server.status()
    items = await _platform_items(cfg, selected, srv, scan)
    selected = _adopt_deployed_platforms(cfg, items)
    for item in items:
        item["selected"] = item["key"] in selected
    result = {
        "enabled": bool(cfg.get("local_enabled", True)),
        "installed": hardware.llama_info()["installed"],
        "model": srv.get("model") or cfg.get("model") or "",
        "server": srv,
        "selected": selected,
        "platforms": items,
        "endpoints": platforms.endpoints(cfg),
        "github_proxy": cfg.get("github_proxy") or "auto",
    }
    if not scan:
        _LOCAL_DEPLOY_CACHE = (time.time(), key, result)
    return result


@router.put("/local-platforms")
async def save_local_platforms(body: LocalPlatformsBody, user: dict = Depends(admin_user)):
    """只保存平台选择和外部平台地址，不改变本地部署开关。"""
    cfg = load_config()
    selected = platforms.normalize_selected(
        body.platforms if body.platforms is not None else cfg.get("deploy_platforms"))
    cfg["deploy_platforms"] = selected
    if body.endpoints is not None:
        cfg["platform_endpoints"] = platforms.clean_endpoints(body.endpoints, cfg)
    platform_models.invalidate()
    proxy = _clean_github_proxy(body.github_proxy)
    if proxy is not None:
        cfg["github_proxy"] = proxy
    save_config(cfg)
    _invalidate_local_deploy_cache()
    srv = await llama.server.status()
    items = await _platform_items(cfg, selected, srv)
    await audit(user, "system.local.platforms", detail=",".join(selected))
    return {"ok": True, "enabled": bool(cfg.get("local_enabled", True)),
            "selected": selected, "platforms": items,
            "endpoints": platforms.endpoints(cfg), "github_proxy": cfg.get("github_proxy") or "auto",
            "server": srv}


@router.post("/local-platforms/{key}/cancel")
async def cancel_platform(key: str, user: dict = Depends(admin_user)):
    """取消正在进行的部署：下载停下保留 .part，安装子进程直接结束。"""
    if key not in platforms.PLATFORMS:
        raise error(404, "未知平台", PLATFORM_UNKNOWN)
    result = platform_deploy.request_cancel(key)
    await audit(user, "system.platform.cancel", key, detail=result.get("msg", ""))
    return result


@router.post("/local-platforms/{key}/start")
async def start_platform(key: str, endpoint: str = Query(""), user: dict = Depends(admin_user)):
    """已安装平台的一键启动：不重新安装、不下载，只拉起服务。"""
    import asyncio
    if key not in platforms.PLATFORMS:
        raise error(404, "未知平台", PLATFORM_UNKNOWN)
    if platform_deploy.is_running(key):
        return {"ok": False, "msg": "这个平台正在启动，请稍等", "state": platform_deploy.get_state(key)}
    if not platform_deploy.detect(key).get("installed"):
        return {"ok": False, "msg": "还没有安装，请先点“一键部署”", "state": platform_deploy.get_state(key)}
    if key == "llama.cpp" and not await _pick_local_model(load_config()):
        return {"ok": False,
                "msg": "llama.cpp 需要 GGUF 模型：请先在「模型」页下载一个 .gguf 文件，下载完整后再点启动；当前没有可加载的 GGUF。",
                "state": platform_deploy.get_state(key)}
    platform_models.invalidate()
    _invalidate_local_deploy_cache()
    asyncio.create_task(platform_deploy.start(key, endpoint=(endpoint or "").strip()[:300]))
    await audit(user, "system.platform.start", key)
    return {"ok": True, "msg": "已开始启动", "key": key}


@router.post("/local-platforms/{key}/stop")
async def stop_platform(key: str, user: dict = Depends(admin_user)):
    """停掉工作台自己拉起的服务；系统托盘里启动的不动。"""
    if key not in platforms.PLATFORMS:
        raise error(404, "未知平台", PLATFORM_UNKNOWN)
    result = await platform_deploy.stop(key)
    _invalidate_local_deploy_cache()
    platform_models.invalidate()
    await audit(user, "system.platform.stop", key, detail=str(result.get("msg", ""))[:300])
    return result


@router.post("/local-platforms/{key}/deploy")
async def deploy_platform(key: str, force: bool = Query(False), endpoint: str = Query(""),
                          user: dict = Depends(admin_user)):
    """单个平台一键部署：已安装就跳过下载，仍会尝试启动/连接。"""
    import asyncio
    if key not in platforms.PLATFORMS:
        raise error(404, "未知平台", PLATFORM_UNKNOWN)
    if platform_deploy.is_running(key):
        return {"ok": False, "msg": "这个平台正在部署，请稍等", "state": platform_deploy.get_state(key)}
    endpoint = (endpoint or "").strip()[:300]
    platform_models.invalidate()
    _invalidate_local_deploy_cache()
    asyncio.create_task(platform_deploy.deploy(key, force=force, endpoint=endpoint))
    await audit(user, "system.platform.deploy", key, detail=f"force={bool(force)}")
    return {"ok": True, "msg": "已开始部署", "key": key,
            "skipped": True if (platform_deploy.detect(key).get("installed") and not force) else False}


@router.post("/local-platforms/ollama/adopt-models")
async def adopt_ollama_models(user: dict = Depends(admin_user)):
    """把系统目录（~/.ollama/models）里的模型搬到 platforms/ollama/models。"""
    result = await platform_deploy.adopt_ollama_models()
    await audit(user, "system.platform.ollama.adopt", detail=str(result.get("msg", ""))[:300])
    platform_models.invalidate()
    _invalidate_local_deploy_cache()
    return result


@router.post("/local-platforms/{key}/uninstall")
async def uninstall_platform(key: str, request: Request, user: dict = Depends(admin_user)):
    """卸载工作台装进 platforms/ 的程序：停进程、关端口、删程序与下载缓存，
    保留 Ollama 的 models 目录和 data/installers 里的安装包。"""
    reject_legacy_danger("system.platform.uninstall")
    if key not in platforms.PLATFORMS:
        raise error(404, "未知平台", PLATFORM_UNKNOWN)
    result = await platform_deploy.uninstall(key)
    _invalidate_local_deploy_cache()
    platform_models.invalidate()
    await audit(user, "system.platform.uninstall", key, detail=str(result.get("msg", ""))[:300])
    return result


@router.post("/local-platforms/ollama/pull")
async def pull_ollama_model(body: OllamaPullBody, user: dict = Depends(admin_user)):
    """按 Ollama 的 tag 拉模型（qwen2.5:7b 这类），落到 platforms/ollama/models。"""
    try:
        tag = ollama_tags.normalize_tag(body.tag)
    except ValueError as exc:
        raise error(400, str(exc), CONFIG_INVALID) from exc
    result = await platform_deploy.ollama_pull(tag)
    await audit(user, "system.platform.ollama.pull", tag, detail=str(result.get("msg", ""))[:300])
    return result


@router.get("/local-platforms/ollama/pull")
async def pull_ollama_status(tag: str | None = None, user: dict = Depends(admin_user)):
    return platform_deploy.pull_state(tag)


@router.post("/local-platforms/ollama/pull/cancel")
async def cancel_ollama_pull(body: OllamaPullBody | None = None, user: dict = Depends(admin_user)):
    """取消当前 Ollama 拉取，已下载分片保留，可继续拉取。"""
    tag = str((body.tag if body else "") or "")
    if tag:
        try:
            tag = ollama_tags.normalize_tag(tag)
        except ValueError as exc:
            raise error(400, str(exc), CONFIG_INVALID) from exc
    result = await platform_deploy.cancel_pull(tag)
    await audit(user, "system.platform.ollama.cancel", tag, detail=str(result.get("msg", ""))[:300])
    return result


@router.post("/local-platforms/ollama/cleanup")
async def cleanup_ollama_partials(request: Request, user: dict = Depends(admin_user)):
    """清理没有被任何 manifest 引用的旧下载分片，给模型盘腾空间。"""
    reject_legacy_danger("system.platform.ollama.cleanup")
    result = platform_deploy.cleanup_orphan_partials()
    await audit(user, "system.platform.ollama.cleanup",
                detail=f"{result.get('count', 0)} 个 / {result.get('bytes', 0)} bytes")
    return result


@router.get("/local-platforms/{key}/progress")
async def platform_progress(key: str, user: dict = Depends(admin_user)):
    if key not in platforms.PLATFORMS:
        raise error(404, "未知平台", PLATFORM_UNKNOWN)
    return {"state": platform_deploy.get_state(key)}


@router.get("/network-check")
async def network_check(user: dict = Depends(admin_user)):
    """检查 GitHub 直连/加速、PyPI 镜像和官网是否可达。"""
    return await installer.network_check()


@router.get("/websearch")
async def get_websearch(user: dict = Depends(admin_user)):
    """联网检索后台配置与运行状态。"""
    return websearch.settings()


@router.put("/websearch")
async def put_websearch(body: WebsearchBody, user: dict = Depends(admin_user)):
    cfg = load_config()
    changed: list[str] = []
    if body.enabled is not None:
        cfg["websearch_enabled"] = bool(body.enabled)
        changed.append("enabled=" + ("on" if body.enabled else "off"))
    if body.max_sources is not None:
        if not 1 <= body.max_sources <= 10:
            raise error(400, "搜索结果数量需在 1–10 条之间", WEBSEARCH_PARAM_INVALID)
        cfg["websearch_max_sources"] = int(body.max_sources)
        changed.append(f"sources={body.max_sources}")
    if body.max_pages is not None:
        if not 0 <= body.max_pages <= 4:
            raise error(400, "抓取网页数量需在 0–4 篇之间", WEBSEARCH_PARAM_INVALID)
        cfg["websearch_max_pages"] = int(body.max_pages)
        changed.append(f"pages={body.max_pages}")
    save_config(cfg)
    websearch.clear_cache()
    await audit(user, "websearch.settings", detail=", ".join(changed) or "未变更")
    return websearch.settings()


@router.post("/websearch/test")
async def test_websearch(body: WebsearchTestBody, user: dict = Depends(admin_user)):
    """用真实检索验证当前开关和抓取设置，返回来源与耗时。"""
    q = body.query.strip()
    if len(q) < 2:
        raise error(400, "请输入至少 2 个字的检索词", WEBSEARCH_PARAM_INVALID)
    current = websearch.settings()
    if not current["enabled"]:
        raise error(400, "联网检索当前已关闭，请先打开总开关", WEBSEARCH_DISABLED)
    started = time.time()
    try:
        web = await websearch.research(
            q,
            limit=body.max_sources or current["max_sources"],
            pages=body.max_pages if body.max_pages is not None else current["max_pages"],
        )
    except Exception as e:
        raise error(400, f"检索失败：{str(e)[:160]}", WEBSEARCH_FAILED)
    cost = int((time.time() - started) * 1000)
    sources = [{"title": s.get("title") or s.get("url", ""), "url": s.get("url", ""),
                "snippet": (s.get("snippet") or "")[:240]}
               for s in (web.get("sources") or [])]
    await audit(user, "websearch.test", q, f"{len(sources)} 条 / {cost}ms",
                "ok" if sources else "fail")
    return {"ok": bool(sources), "query": web.get("query") or q, "sources": sources,
            "error": web.get("error") or "", "ms": cost}


@router.post("/websearch/cache/clear")
async def clear_websearch_cache(user: dict = Depends(admin_user)):
    websearch.clear_cache()
    await audit(user, "websearch.cache.clear")
    return {"ok": True, "cache_entries": websearch.settings()["cache_entries"]}


@router.post("/local-deploy")
async def set_local_deploy(body: LocalDeployBody, user: dict = Depends(admin_user)):
    """开启/关闭本地部署；可同时选择多个平台，不选则默认 Ollama。"""
    if body.enabled is False:
        reject_legacy_danger("system.local_deploy.disable")
    return await _set_local_deploy_impl(body, user)


async def _set_local_deploy_impl(body: LocalDeployBody, user: dict):
    """本地部署开关的实际执行（旧路由与 ConfirmDanger execute 共用）。"""
    cfg = load_config()
    selected = platforms.normalize_selected(
        body.platforms if body.platforms is not None else cfg.get("deploy_platforms"))
    if body.endpoints is not None:
        cfg["platform_endpoints"] = platforms.clean_endpoints(body.endpoints, cfg)
    platform_models.invalidate()
    proxy = _clean_github_proxy(body.github_proxy)
    if proxy is not None:
        cfg["github_proxy"] = proxy
    cfg["deploy_platforms"] = selected

    if not body.enabled:
        cfg["local_enabled"] = False
        save_config(cfg)
        await llama.server.stop()
        srv = await llama.server.status()
        # 总开关关掉就该把工作台自己拉起的引擎一起停掉，否则 Ollama 等还在后台占 CPU/内存。
        # 只停“工作台托管”的进程；系统/外部启动的服务不杀，只在提示里说明。
        probe_keys = [k for k in platforms.PLATFORMS if k != "custom"]
        before = await _platform_items(cfg, probe_keys, srv, True)
        stopped: list[str] = []
        leftovers: list[str] = []
        for item in before:
            key = str(item.get("key") or "")
            if key in ("custom", "llama.cpp"):
                continue
            if not (item.get("healthy") or item.get("process_alive")):
                continue
            res = await platform_deploy.stop(key, platforms.endpoints(cfg).get(key, ""))
            if res.get("ok"):
                stopped.append(str(item.get("name") or key))
            else:
                leftovers.append(f"{item.get('name') or key}：{res.get('msg') or '未停止'}")
        platform_deploy.invalidate_detect()
        platform_models.invalidate()
        srv = await llama.server.status()
        items = await _platform_items(cfg, selected, srv)
        notes: list[str] = []
        if stopped:
            notes.append("已停止 " + "、".join(stopped))
        if srv.get("healthy") and srv.get("external"):
            notes.append("外部 llama-server 仍在运行，工作台未强制结束")
        if leftovers:
            notes.append("外部启动未强制结束：" + "；".join(leftovers))
        msg = "本地部署已关闭" + ("；" + "；".join(notes) if notes else "")
        await audit(user, "system.local.disable", detail=msg)
        return {"ok": True, "enabled": False, "started": False, "msg": msg,
                "server": srv, "selected": selected, "platforms": items, "stopped": stopped,
                "leftovers": leftovers}

    cfg["local_enabled"] = True
    save_config(cfg)
    _invalidate_local_deploy_cache()
    srv = await llama.server.status()
    notes: list[str] = []

    if "llama.cpp" in selected:
        if srv.get("healthy"):
            notes.append("llama.cpp 已在运行")
        elif not hardware.llama_info()["installed"]:
            notes.append("llama.cpp 还没安装，请在平台卡点“一键部署”")
        else:
            row = await _pick_local_model(cfg)
            if not row:
                notes.append("还没有下载完整的 GGUF 模型，llama.cpp 暂未启动")
            else:
                ok, msg = await llama.server.start(row["key"])
                notes.append(msg if ok else f"llama.cpp 启动失败：{msg}")

    srv = await llama.server.status()
    items = await _platform_items(cfg, selected, srv, True)
    # 开关不只管 llama.cpp：已经装好的 Ollama / LM Studio / vLLM 也一起拉起来
    import asyncio
    starting: list[str] = []
    for p in items:
        if p["key"] in ("llama.cpp", "custom") or not p.get("selected"):
            continue
        if p.get("compatible") is False:
            continue  # 本机 CPU 不支持的平台不要“开了开关就乱试”，卡片已标原因
        if p.get("installed") and not p.get("healthy") and not platform_deploy.is_running(p["key"]):
            asyncio.create_task(platform_deploy.start(p["key"]))
            starting.append(p["name"])
    if starting:
        notes.append("正在启动：" + "、".join(starting) + "（进度见平台卡）")
    srv = await llama.server.status()
    healthy_external = [p["name"] for p in items
                        if p["kind"] == "external" and p["selected"] and p["healthy"]]
    if healthy_external:
        notes.append("外部平台已连接：" + "、".join(healthy_external))
    started = bool(srv.get("healthy")) or bool(healthy_external)
    if not started:
        notes.append("当前没有检测到可用的本地平台，请先启动平台服务")

    msg = "；".join(notes)
    await audit(user, "system.local.enable" if started else "system.local.enable",
                detail=f"平台 {','.join(selected)}；{msg}")
    return {"ok": True, "enabled": True, "started": started, "msg": msg,
            "server": srv, "selected": selected, "platforms": items}









