"""FastAPI 应用入口（纯 API 服务，可独立部署）。

前后端分离模式（默认）：本服务只提供 /api/*，前端由任意静态服务器托管。
单进程模式：设置 serve_frontend=true，本服务顺带托管 frontend/ 目录。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import logging
import os
import re
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .config import BASE_DIR, FRONTEND_DIR, LOG_DIR, load_config
from .services import platform_store
from .errors import DEFAULT_CODE_BY_STATUS, API_VERSION, CSRF_INVALID, catalog, error_body
from .version import ASSET_VERSION, VERSION
from .security import csrf_required
from . import logbus
from .db import init_db, close_shared
from .routers import (admin, agent_skills as agent_skills_api, agent_templates as agent_templates_api,
                      marketplace as marketplace_api, media_manifests as media_manifests_api,
                      gpu_policy as gpu_policy_api, media_center as media_center_api,
                      media_curated as media_curated_api, media_comfy as media_comfy_api,
                      apikeys, auth, auth_admin, branding, chat, cluster,
                      cluster_agent, collab, database, danger,
                      downloads, engines,
                      files, front as front_admin, kb,
                      library, media as media_api, memory,
                      models, my_memory, onboarding, openai_api, ops, plugins, prompts as prompt_admin, system,
                      telemetry as telemetry_api, transcribe as transcribe_api,
                      update, upload_admin, users, workbench)

LOG_DIR.mkdir(parents=True, exist_ok=True)
# Hugging Face / pip 的下载缓存也落回工作台，避免写用户目录
os.environ.setdefault("HF_HOME", str(platform_store.hf_home()))
os.environ.setdefault("PIP_CACHE_DIR", str(platform_store.pip_cache()))
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
    handlers=[logging.FileHandler(LOG_DIR / "app.log", encoding="utf-8"),
              logging.StreamHandler()],
)
log = logging.getLogger("workbench")
# httpx 默认会把每次平台探测按 INFO 写一行，空闲轮询时会持续刷日志；
# 只保留警告，减少磁盘写入和日志线程唤醒。
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        from .services import storage, platform_deploy, tunnel
        st = storage.ensure()
        log.info("存储目录：模型 %s；平台 %s", st["models_dir"], st["platforms_dir"])
        # 老库升级：把 Ollama / LM Studio 的模型目录收进 models 根下
        platform_deploy.ensure_model_layout()
        # 老版本把 cloudflared 放在程序目录外，升级时搬进 platforms/cloudflared
        moved = tunnel.ensure_cloudflared_layout()
        if moved:
            log.info("内网穿透组件已收进工作台：%s", moved)
    except Exception:
        log.exception("存储目录初始化失败，将使用配置里的原路径")
    await init_db()
    try:
        from .application.chat_run import PROCESS_STARTED_AT, reconcile_stale_running_messages
        await reconcile_stale_running_messages(PROCESS_STARTED_AT)
    except Exception:
        log.exception("收敛遗留 running 助手消息失败")
    try:
        from .services import attachment_queue
        recovered_uploads = await attachment_queue.recover()
        if recovered_uploads:
            log.info("恢复了 %s 个未完成的附件解析任务", recovered_uploads)
    except Exception:
        log.exception("附件解析队列恢复失败，已有附件仍可查看和重新解析")
    try:
        from .services import scheduler
        stale_tasks = await scheduler.recover_running()
        if stale_tasks:
            log.info("上次有 %s 个工作台任务没跑完，已标成中断", stale_tasks)
    except Exception:
        log.exception("工作台任务收尾失败，历史任务仍可查看")
    try:
        from .services import gen_jobs
        stale = await gen_jobs.recover()
        if stale:
            log.info("上次有 %s 个生成任务没跑完，已标成中断（可在任务列表看到原因）", stale)
    except Exception:
        log.exception("生成任务收尾失败，历史任务仍可查看")
    try:
        from .services import prompts as prompt_registry
        seeded = await prompt_registry.seed_defaults(load_config().get("system_prompt") or "")
        if seeded:
            log.info("提示词中心已同步 %s 个内置资产", seeded)
    except Exception:
        log.exception("提示词中心种子写入失败，将使用代码默认值")
    try:
        from .services import transcribe as transcribe_service
        removed = transcribe_service.cleanup_stale()
        if removed:
            log.info("已清理 %s 个上次残留的转写临时文件", removed)
    except Exception:
        log.exception("转写临时文件清理失败，不影响其它功能")
    try:
        from .services import front_features
        created = await front_features.seed_defaults(load_config())
        if created:
            log.info("前台功能注册表已补齐 %s 个入口", created)
    except Exception:
        log.exception("前台功能注册表初始化失败，将使用代码默认值")
    try:
        from .services import secrets_store
        moved = await secrets_store.migrate()
        if moved:
            log.info("已把 %s 个供应商 Key 迁移为加密存储", moved)
    except Exception:
        log.exception("供应商 Key 迁移失败，仍可按明文兼容读取")
    try:
        from .services import auth_providers
        enc = auth_providers.migrate_secrets()
        if enc:
            log.info("已把 %s 个登录方式密钥迁移为加密存储", enc)
    except Exception:
        log.exception("登录方式密钥迁移失败，仍可按明文兼容读取")
    logbus.start()
    try:
        from .services import telemetry
        await telemetry.start()
        log.info("硬件遥测已启动（自适应采样，未打开监控页不跑 DXGI 探针）")
    except Exception:
        log.exception("硬件遥测启动失败，监控页将显示不可用")
    try:
        from .services import downloader
        await downloader.start()
    except Exception:
        log.exception("下载器恢复失败，未完成任务需要手动重新开始")
    try:
        from .services import plugins as plugin_host
        plugin_host.boot()
        st = plugin_host.state()
        loaded = [i["id"] for i in st["items"] if i.get("loaded")]
        log.info("插件骨架：扫描 %s 个，已加载 %s 个%s", len(st["items"]), len(loaded),
                 f"（{'、'.join(loaded)}）" if loaded else "")
    except Exception:
        log.exception("插件初始化失败，按未启用处理")
    try:
        from .services import cluster
        cluster.start_monitor()
    except Exception:
        log.exception("算力池健康检查启动失败")
    try:
        from .services import agent_tls
        await agent_tls.start_from_config()
        if agent_tls.status().get("enabled"):
            log.info("节点 mTLS 入口已启动：%s", agent_tls.status().get("port"))
    except Exception:
        log.exception("节点 mTLS 入口启动失败，可稍后在控制台重试")
    cfg = load_config()
    log.info("workbench 启动 port=%s cors=%s frontend=%s", cfg.get("port"),
             cfg.get("cors_origins"), cfg.get("serve_frontend"))

    async def _restore_local_model() -> None:
        try:
            from .services.llama import server
            ok, msg = await server.restore()
            if msg:
                log.info("恢复上次模型：%s（%s）", "成功" if ok else "跳过", msg)
        except Exception:
            log.exception("恢复上次模型失败")

    async def _warm_default_engine() -> None:
        """本地部署开着时，启动服务顺便拉起默认 Ollama，不用再点一次“启动”。"""
        try:
            from .services import platform_deploy
            res = await platform_deploy.ensure_default_engine(load_config())
            msg = str(res.get("msg") or "")
            if msg:
                log.info("默认引擎：%s", msg)
        except Exception:
            log.exception("自动启动默认引擎失败")

    app.state.model_task = asyncio.create_task(_restore_local_model())
    app.state.platform_task = asyncio.create_task(_warm_default_engine())
    try:
        from .services import retention
        await retention.start()
    except Exception:
        log.exception("生成文档自动清理启动失败")
    try:
        from .services import attachments
        removed = attachments.cleanup_partial_uploads()
        if removed:
            log.info("已清理上传半成品文件 %s 个", removed)
    except Exception:
        log.exception("清理上传半成品文件失败")
    try:
        from .services import scheduler
        await scheduler.start()
    except Exception:
        log.exception("定时任务调度器启动失败")
    try:
        from .services import shortcuts
        res = shortcuts.ensure_once()
        if res and res.get("ok"):
            log.info("已在桌面创建前台/后台快捷方式")
    except Exception:
        log.exception("桌面快捷方式创建失败，可在控制台部署页手动创建")
    yield
    try:
        from .services import downloader
        await downloader.stop()
    except Exception:
        pass
    try:
        from .services import telemetry
        await telemetry.stop()
    except Exception:
        pass
    try:
        from .services import retention
        await retention.stop()
    except Exception:
        pass
    try:
        from .services import scheduler
        await scheduler.stop()
    except Exception:
        pass
    try:
        from .services import agent_tls
        await agent_tls.stop_proxy()
    except Exception:
        pass
    for attr in ("model_task", "platform_task"):
        task = getattr(app.state, attr, None)
        if task and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
    await logbus.stop()
    try:
        await close_shared()
    except Exception:
        pass
    try:
        from .services import cluster
        await cluster.stop_monitor()
    except Exception:
        pass
    try:
        from .services.llama import server
        from .services.tunnel import tunnel
        await server.stop()
        tunnel.stop()
    except Exception:
        pass


app = FastAPI(title="本地 AI 工作台 API", version=VERSION, docs_url=None,
              redoc_url=None, openapi_url="/api/openapi.json", lifespan=lifespan)
STARTED_AT = time.time()

DOCS_DIR = Path(__file__).resolve().parent / "static" / "swagger"
if DOCS_DIR.is_dir():
    app.mount("/api/docs-assets", StaticFiles(directory=DOCS_DIR), name="api-docs-assets")


@app.get("/api/docs", include_in_schema=False)
async def api_docs():
    """离线可用的接口文档：Swagger UI 资源随程序一起分发，不依赖 CDN。"""
    return get_swagger_ui_html(
        openapi_url=app.openapi_url,
        title=f"{app.title} - Swagger UI",
        swagger_js_url="/api/docs-assets/swagger-ui-bundle.js",
        swagger_css_url="/api/docs-assets/swagger-ui.css",
        swagger_favicon_url="/api/docs-assets/favicon.png",
    )


def _origins() -> list[str]:
    raw = str(load_config().get("cors_origins") or "")
    if raw.strip() == "*":
        return ["*"]
    return [o.strip() for o in raw.split(",") if o.strip()]


app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins(),
    allow_credentials=False,          # 使用 Bearer 令牌，不依赖跨站 Cookie
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["X-Request-Id"],
    max_age=600,
)


@app.middleware("http")
async def api_version_alias(request: Request, call_next):
    """`/api/v1/...` 与 `/api/...` 等价。

    对外脚本和第三方集成固定写 v1，内部路由不必复制一份；`/v1/...` 是 OpenAI
    兼容端点，不能动。改写 scope 而不是发重定向，客户端拿到的仍是同一个响应。
    """
    path = request.scope.get("path", "")
    if path == "/api/v1" or path.startswith("/api/v1/"):
        request.scope["path"] = "/api" + path[len("/api/v1"):]
    return await call_next(request)


@app.middleware("http")
async def csrf_gate(request: Request, call_next):
    """统一 Cookie 写请求 CSRF 门禁（IMP-01）。

    检查放在独立中间件里，新增路由不会因为忘记显式调用 check_csrf 而裸奔；
    登录/注册、Bearer 令牌与 /v1 兼容接口按规则豁免。
    """
    if csrf_required(request):
        client = request.client.host if request.client else "-"
        log.warning("CSRF 校验失败：%s %s ip=%s", request.method, request.url.path, client)
        return JSONResponse(
            {"detail": "CSRF 校验失败，请刷新页面重试", "code": CSRF_INVALID},
            status_code=403,
        )
    return await call_next(request)


def _console_inline_script_hash() -> str:
    """控制台 HTML 里那段「先套主题再渲染」的内联脚本，用 hash 放行。

    CSP 是 `script-src 'self'`，内联脚本默认会被拦掉——深色模式的用户在首屏
    就会先看到一帧白底。这里按文件内容算 sha256，内容一改 hash 自动跟着变，
    不需要人工维护 nonce。
    """
    try:
        html = (BASE_DIR / "backend" / "console" / "index.html").read_text("utf-8")
        match = re.search(r"<script>(.*?)</script>", html, re.S)
        if not match:
            return ""
        digest = base64.b64encode(hashlib.sha256(match.group(1).encode()).digest()).decode()
        return f"'sha256-{digest}'"
    except Exception:  # 文件缺失或读不了时宁可不放行，也不能放行错的东西
        return ""


CONSOLE_INLINE_HASH = _console_inline_script_hash()


@app.middleware("http")
async def security_headers(request: Request, call_next):
    start = time.time()
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    # 语音输入要用麦克风：策略写成 microphone=() 等于把自家页面的麦克风一路封死
    # （getUserMedia 与 SpeechRecognition 都会直接 NotAllowedError）。这里只放行同源，
    # 地理定位与摄像头仍然全禁。
    response.headers.setdefault(
        "Permissions-Policy", "geolocation=(), microphone=(self), camera=()")
    response.headers.setdefault("X-API-Version", VERSION)
    if request.url.path.startswith("/console") or request.url.path == "/api/docs":
        response.headers["Cache-Control"] = "no-store, max-age=0"
    if request.url.path == "/api/docs":
        # Swagger UI 页面自带一小段初始化脚本；只在这一页放行内联脚本。
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
            "connect-src 'self'; font-src 'self' data:; frame-ancestors 'none'")
    elif not request.url.path.startswith("/api/tts/audio"):
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data: blob:; media-src 'self' blob:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self'"
            + (" " + CONSOLE_INLINE_HASH if CONSOLE_INLINE_HASH else "") + "; connect-src 'self'; "
            "font-src 'self' data:; frame-ancestors 'none'")
    cost = time.time() - start
    if cost > 2:
        log.warning("慢请求 %s %s %.1fs", request.method, request.url.path, cost)
    return response


@app.exception_handler(Exception)
async def on_error(request: Request, exc: Exception):
    log.exception("未处理异常 %s: %s", request.url.path, exc)
    return JSONResponse({"detail": "服务器内部错误", "code": "internal_error"}, status_code=500)


@app.exception_handler(StarletteHTTPException)
async def on_http_error(request: Request, exc: StarletteHTTPException):
    """所有 HTTPException 统一补齐 `code`，前端可按码分支，不依赖中文文案。"""
    if request.url.path.startswith("/v1/"):
        # OpenAI 兼容端点保持自己的错误格式，只补 code 不改外壳。
        detail = exc.detail
        message = detail.get("message") if isinstance(detail, dict) else detail
        code = getattr(exc, "code", None) or DEFAULT_CODE_BY_STATUS.get(exc.status_code, "error")
        payload = {"error": {"message": message, "type": "api_error", "code": code}}
        return JSONResponse(payload, status_code=exc.status_code, headers=getattr(exc, "headers", None))
    return JSONResponse(
        error_body(exc, exc.status_code),
        status_code=exc.status_code,
        headers=getattr(exc, "headers", None),
    )


_ECHO_SECRET_HINTS = (
    "password", "passwd", "secret", "token", "api_key", "apikey", "authorization",
    "cookie", "credential", "private_key", "session",
)
_ECHO_MASK = "****"
_ECHO_MAX_CHARS = 120


def _redact_validation_item(item: dict) -> dict:
    """422 明细只保留 type/loc/msg/url，回显值按风险裁剪（T17 F-07）。

    - 结构型回显（dict/list，可能是整个 body）直接丢弃，避免连带回显同包敏感字段；
    - 字段名命中敏感词时改为掩码；
    - 其余标量保留但截断，便于排障。
    """
    loc = item.get("loc") or ()
    names = [str(p).lower() for p in loc]
    sensitive = any(hint in name for name in names for hint in _ECHO_SECRET_HINTS)
    out = {k: v for k, v in item.items() if k not in ("input", "ctx")}
    if "ctx" in item and isinstance(item["ctx"], dict):
        out["ctx"] = {k: v for k, v in item["ctx"].items() if not isinstance(v, BaseException)}
    if "input" in item:
        raw = item["input"]
        if isinstance(raw, (dict, list, tuple, set)):
            pass  # 整体丢弃结构型回显
        elif sensitive:
            out["input"] = _ECHO_MASK
        else:
            text = raw if isinstance(raw, str) else repr(raw)
            out["input"] = text if len(text) <= _ECHO_MAX_CHARS else text[:_ECHO_MAX_CHARS] + "…"
    return out


@app.exception_handler(RequestValidationError)
async def on_validation_error(request: Request, exc: RequestValidationError):
    errors = [_redact_validation_item(e) for e in exc.errors()]
    return JSONResponse(
        {"detail": jsonable_encoder(errors), "code": "validation_error"},
        status_code=422,
    )


for r in (auth.router, auth_admin.router, branding.router, users.router, chat.router, files.router, files.exports_router,
          models.router, kb.router, kb.my_router, library.admin_router, library.my_router,
          ops.router, system.router, admin.router, apikeys.router, cluster.router,
          cluster_agent.router,
          database.router, openai_api.router, memory.router, my_memory.router,
          prompt_admin.router,
          front_admin.router, front_admin.admin_router,
          engines.router,
          collab.router, collab.admin_router, workbench.router, upload_admin.router,
          onboarding.router, update.router, plugins.router, media_api.router,
          telemetry_api.router, downloads.router, agent_skills_api.router,
          agent_templates_api.router, marketplace_api.router, media_manifests_api.router,
        media_center_api.router, media_curated_api.router, media_comfy_api.router,
          gpu_policy_api.router, transcribe_api.router, danger.router):
    app.include_router(r)


@app.get("/api/health")
async def health():
    """免登录健康检查，供探针与前端探测后端。"""
    return {"status": "ok", "ts": time.time(), "service": "workbench-api", "version": VERSION}


@app.get("/api/meta")
async def meta():
    cfg = load_config()
    from .services import transcribe_provider as _tp
    ts = _tp.current_settings(cfg)
    t_ready, _ = _tp.provider_ready(ts)
    return {
        "name": "本地 AI 工作台",
        "version": VERSION,
        "asset_version": ASSET_VERSION,
        "mode": "single-process" if cfg.get("serve_frontend") else "api-only",
        "api_version": API_VERSION,
        "api_prefixes": ["/api", f"/api/{API_VERSION}"],
        "error_codes": f"/api/{API_VERSION}/errors/codes",
        "features": ["chat", "models", "kb", "memory", "tts", "transcribe", "tunnel", "users", "audit",
                     "api_keys", "openai_api", "cluster", "workbench", "scheduled_tasks",
                     "generated_files", "plugins"],
        "token_auth": True,
        "stream_idle_guard": bool(cfg.get("stream_idle_guard", True)),
        "stream_idle_seconds": int(cfg.get("stream_idle_seconds") or 200),
        # 服务端语音转写：只告诉前端「能不能用 + 大小/时长上限」，不暴露供应商地址与密钥
        "transcribe": {
            "enabled": bool(ts.enabled and t_ready),
            "max_bytes": ts.max_bytes,
            "max_seconds": ts.max_seconds,
            "default_language": ts.default_language,
        },
    }


@app.get("/api/errors/codes")
async def error_codes():
    """错误码清单：前端按 code 分支、排障对照文案时查这里。"""
    return {"api_version": API_VERSION, "items": catalog()}


def render_page(path: Path) -> HTMLResponse:
    """返回 HTML 时把 `?v=__ASSET_VERSION__` 换成真实资源版本。

    这样前端不用手写版本号，升级只改 `backend/version.py`，也不会出现
    HTML 与 JS/CSS 版本错位导致的缓存旧代码问题。
    """
    html = (path.read_text(encoding="utf-8")
            .replace("__ASSET_VERSION__", ASSET_VERSION)
            .replace("__VERSION__", VERSION))
    return HTMLResponse(html, headers={"Cache-Control": "no-store, max-age=0"})


CONSOLE_DIR = BASE_DIR / "backend" / "console"
if CONSOLE_DIR.exists():
    @app.get("/console", include_in_schema=False)
    @app.get("/console/", include_in_schema=False)
    @app.get("/console/index.html", include_in_schema=False)
    async def console_index():
        page = CONSOLE_DIR / "index.html"
        if not page.exists():
            return RedirectResponse("/")
        return render_page(page)

    # 静态资源（console.js / console.css / favicon）继续由 mount 提供，
    # 只有入口 HTML 经过上面的路由，以便注入资源版本。
    app.mount("/console", StaticFiles(directory=str(CONSOLE_DIR), html=True), name="console")


@app.get("/ui/tokens.css", include_in_schema=False)
async def design_tokens():
    """唯一设计 Token 源：即使用户前端未挂载，控制台也能加载。"""
    path = FRONTEND_DIR / "ui" / "tokens.css"
    if not path.is_file():
        return JSONResponse({"detail": "缺少 frontend/ui/tokens.css"}, status_code=404)
    return FileResponse(path, media_type="text/css",
                        headers={"Cache-Control": "no-cache, max-age=0"})

@app.get("/chat/{conversation_id}")
async def frontend_chat(conversation_id: int):
    """让对话有可收藏、可分享的地址：/chat/123 直接打开同一段对话。"""
    if str(load_config().get("serve_frontend", False)).lower() not in ("1", "true", "yes", "on"):
        return RedirectResponse("/console")
    index = FRONTEND_DIR / "index.html"
    if not index.exists():
        return RedirectResponse("/console")
    return render_page(index)


@app.get("/share/{token}")
async def shared_conversation_page(token: str):
    """只读分享页：/share/<token> 可直接在浏览器打开。"""
    page = BASE_DIR / "frontend" / "share.html"
    if not page.exists():
        return RedirectResponse("/console")
    return render_page(page)


@app.get("/wb/{token}")
async def shared_workbench_page(token: str):
    """工作台分享页：/wb/<token> 可直接在浏览器打开。"""
    page = BASE_DIR / "frontend" / "workbench-share.html"
    if not page.exists():
        return RedirectResponse("/console")
    return render_page(page)


if str(load_config().get("serve_frontend", False)).lower() in ("1", "true", "yes", "on") and FRONTEND_DIR.exists():
    @app.get("/", include_in_schema=False)
    @app.get("/index.html", include_in_schema=False)
    async def frontend_home():
        index = FRONTEND_DIR / "index.html"
        if not index.exists():
            return RedirectResponse("/console")
        return render_page(index)

    # 单进程模式：其余前端文件直接挂在根路径
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
else:
    @app.get("/")
    async def root():
        # 纯后端模式：根路径直接进入「管理控制台」
        return RedirectResponse("/console")


@app.get("/favicon.ico")
@app.get("/favicon.svg")
async def favicon():
    for p in (CONSOLE_DIR / "favicon.svg", FRONTEND_DIR / "favicon.svg"):
        if p.exists():
            return FileResponse(p, media_type="image/svg+xml")
    return JSONResponse({}, status_code=204)










