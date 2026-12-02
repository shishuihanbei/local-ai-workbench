"""网络：内网穿透。"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ..errors import (
    TUNNEL_CONFIG_INVALID, TUNNEL_MODE_INVALID, TUNNEL_START_FAILED, TUNNEL_TARGET_INVALID, TUNNEL_UNKNOWN_PROVIDER, error,
)
from ..db import audit
from ..security import admin_user
from ..services.tunnel import download_cloudflared, tunnel
from ..services import frp_client as frp
from ..services import tunnel_install as tunnel_client_install
from ..services import tunnel_options as tunnel_catalog

router = APIRouter(prefix="/api", tags=["ops"])


class TunnelBody(BaseModel):
    mode: str = "quick"
    token: str = ""
    target: str | None = None
    domain: str | None = None


class TunnelProviderBody(BaseModel):
    provider: str = "auto"


class TunnelSpeedBody(BaseModel):
    provider: str = "all"


class TunnelInstallBody(BaseModel):
    provider: str = ""
    action: str = "auto"      # download 只下载 / install 装本地包 / auto 自动
    force: bool = False


# ------------------------------------------------------------------ 穿透
@router.get("/tunnel/status")
async def tunnel_status(user: dict = Depends(admin_user)):
    return tunnel.status()


@router.get("/tunnel/options")
async def tunnel_options(user: dict = Depends(admin_user)):
    return tunnel_catalog.catalog()


@router.post("/tunnel/provider")
async def tunnel_set_provider(body: TunnelProviderBody, user: dict = Depends(admin_user)):
    try:
        data = tunnel_catalog.set_provider(body.provider)
    except ValueError as e:
        raise error(400, str(e), TUNNEL_CONFIG_INVALID)
    await audit(user, "tunnel.provider", body.provider)
    return {"ok": True, **data}


@router.post("/tunnel/speedtest")
async def tunnel_speedtest(body: TunnelSpeedBody, user: dict = Depends(admin_user)):
    pid = body.provider or "all"
    if pid not in ("all", "auto") and pid not in tunnel_catalog.provider_ids():
        raise error(400, "未知穿透方案", TUNNEL_UNKNOWN_PROVIDER)
    data = await tunnel_catalog.run_tests("all" if pid in ("all", "auto") else pid)
    await audit(user, "tunnel.speedtest", pid)
    return {"ok": True, **data}


@router.post("/tunnel/start")
async def tunnel_start(body: TunnelBody, user: dict = Depends(admin_user)):
    if body.mode not in ("quick", "token"):
        raise error(400, "模式只能是 quick 或 token", TUNNEL_MODE_INVALID)
    if body.target and body.target not in ("panel", "api", "frontend"):
        raise error(400, "穿透目标只能是管理控制台、模型 API 或本地前端", TUNNEL_TARGET_INVALID)
    from ..config import load_config, save_config
    cfg = load_config()
    if body.target:
        cfg["tunnel_target"] = body.target
    if cfg.get("tunnel_target") not in ("panel", "api", "frontend"):
        cfg["tunnel_target"] = "panel"
    if body.domain is not None:
        domain = body.domain.strip()
        if domain and not domain.startswith(("http://", "https://")):
            domain = "https://" + domain
        cfg["tunnel_domain"] = domain
    if body.token.strip():
        cfg["tunnel_token"] = body.token.strip()
    save_config(cfg)
    ok, msg = tunnel.start(body.mode, body.token)
    await audit(user, "tunnel.start", body.mode, msg, "ok" if ok else "fail")
    if not ok:
        raise error(400, msg, TUNNEL_START_FAILED)
    return {"ok": True, "msg": msg, "status": tunnel.status()}


@router.post("/tunnel/stop")
async def tunnel_stop(user: dict = Depends(admin_user)):
    tunnel.stop()
    await audit(user, "tunnel.stop")
    return {"ok": True, "status": tunnel.status()}


@router.post("/tunnel/download")
async def tunnel_download(user: dict = Depends(admin_user)):
    res = await download_cloudflared()
    await audit(user, "tunnel.download", detail=res.get("msg", ""), status="ok" if res.get("ok") else "fail")
    if not res.get("ok"):
        raise error(400, res.get("msg", "下载失败"), TUNNEL_START_FAILED)
    return res


@router.post("/tunnel/install")
async def tunnel_install_client(body: TunnelInstallBody, user: dict = Depends(admin_user)):
    """按方案下载或安装客户端；网络条件类方案直接告知需自备条件。"""
    pid = (body.provider or "").strip()
    if pid not in tunnel_catalog.provider_ids():
        raise error(400, "未知穿透方案", TUNNEL_UNKNOWN_PROVIDER)
    before = tunnel_catalog.provider_state(pid)
    if before.get("installed"):
        return {"ok": True, "stage": "installed", "msg": "本机已安装，可直接选用", "state": before}
    action = body.action if body.action in ("download", "install", "auto") else "auto"
    result = await tunnel_client_install.run(pid, action, body.force)
    await audit(user, "tunnel.install", f"{pid} {result.get('stage')} {result.get('msg', '')[:80]}",
                status="ok" if result.get("ok") else "fail")
    result["state"] = tunnel_catalog.provider_state(pid)
    return result


@router.get("/tunnel/log")
async def tunnel_log(tail: int = 120, user: dict = Depends(admin_user)):
    from ..config import DATA_DIR
    p = DATA_DIR / "logs" / "tunnel.log"
    if not p.exists():
        return {"lines": []}
    text = p.read_bytes()[-200_000:].decode("utf-8", "replace")
    return {"lines": text.splitlines()[-min(max(tail, 20), 500):]}


# ------------------------------------------------------------------ frp 客户端
class FrpConfigBody(BaseModel):
    server_addr: str = ""
    server_port: int = 7000
    token: str = ""
    remote_port: int = 19100
    local_port: int = 0
    proxy_name: str = "workbench"


class FrpTestBody(BaseModel):
    server_addr: str = ""
    server_port: int = 0


class FrpStartBody(BaseModel):
    server_addr: str = ""
    server_port: int = 7000
    token: str = ""
    remote_port: int = 19100
    local_port: int = 0


def _frp_payload(body: FrpStartBody | FrpConfigBody) -> dict:
    return {"server_addr": body.server_addr, "server_port": body.server_port,
            "token": body.token, "remote_port": body.remote_port,
            "local_port": body.local_port}


@router.get("/tunnel/frp")
async def frp_status(user: dict = Depends(admin_user)):
    return frp.client.status()


@router.post("/tunnel/frp/config")
async def frp_save(body: FrpConfigBody, user: dict = Depends(admin_user)):
    frp.save(_frp_payload(body))
    path = frp.write_toml()
    await audit(user, "tunnel.frp.config", body.server_addr)
    return {"ok": True, "config_path": str(path), "status": frp.client.status()}


@router.post("/tunnel/frp/test")
async def frp_test(body: FrpTestBody, user: dict = Depends(admin_user)):
    return frp.test_server(body.server_addr, body.server_port)


@router.post("/tunnel/frp/install")
async def frp_install(force: bool = False, user: dict = Depends(admin_user)):
    result = await frp.install(force)
    await audit(user, "tunnel.frp.install", detail=result.get("msg", ""),
                status="ok" if result.get("ok") else "fail")
    return result


@router.post("/tunnel/frp/start")
async def frp_start(body: FrpStartBody, user: dict = Depends(admin_user)):
    if body.server_addr.strip() or body.token.strip():
        frp.save(_frp_payload(body))
    ok, msg = frp.client.start()
    await audit(user, "tunnel.frp.start", detail=msg, status="ok" if ok else "fail")
    if not ok:
        raise error(400, msg, TUNNEL_START_FAILED)
    return {"ok": True, "msg": msg, "status": frp.client.status()}


@router.post("/tunnel/frp/stop")
async def frp_stop(user: dict = Depends(admin_user)):
    frp.client.stop()
    await audit(user, "tunnel.frp.stop")
    return {"ok": True, "status": frp.client.status()}


@router.get("/tunnel/frp/log")
async def frp_log(tail: int = 80, user: dict = Depends(admin_user)):
    return {"lines": frp.log_tail(min(max(tail, 20), 500))}

