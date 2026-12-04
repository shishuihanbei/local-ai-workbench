"""穿透客户端的下载与安装：把组件拉进工作台，不再让用户自己找安装包。

两类组件分开处理：
- 便携单文件（cloudflared、frpc）：下载即安装，直接落到 platforms/<组件>/；
- 系统安装包（Tailscale、ZeroTier、NetBird）：先下载到 platforms/installers/，
  状态变「已下载」，再点一次「安装」才执行静默安装（这一步需要管理员权限）。

网络条件类方案（IPv6、公网 IPv4、国内 frp 服务商）没有可下载的组件，
这里直接返回不可下载，由前端说明“需自备条件”。
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import httpx

from ..config import CREATE_NO_WINDOW, IS_WINDOWS, load_config
from . import frp_client, platform_store, tunnel
from .proc_text import decode_console

SPECS: dict[str, dict[str, Any]] = {
    "cloudflare": {
        "mode": "portable",
        "label": "cloudflared",
    },
    "frp": {
        "mode": "portable",
        "label": "frpc",
    },
    "tailscale": {
        "mode": "installer",
        "label": "Tailscale 安装包",
        "filename": "tailscale-setup-amd64.msi",
        "urls": ["https://pkgs.tailscale.com/stable/tailscale-setup-latest-amd64.msi"],
        "install": ["msiexec", "/i", "{file}", "/qn", "/norestart"],
        "note": "装好后还需要在 Tailscale 里登录账号才算可用",
    },
    "zerotier": {
        "mode": "installer",
        "label": "ZeroTier One 安装包",
        "filename": "ZeroTierOne.msi",
        "urls": ["https://download.zerotier.com/dist/ZeroTier%20One.msi"],
        "install": ["msiexec", "/i", "{file}", "/qn", "/norestart"],
        "note": "装好后还要 join 网络并在 ZeroTier 后台授权本机",
    },
    "netbird": {
        "mode": "installer",
        "label": "NetBird 安装包",
        "filename": "netbird-installer.exe",
        "urls": ["https://pkgs.netbird.io/windows/x64"],
        "install": ["{file}", "/quiet"],
        "note": "装好后还要 netbird up 登录账号或填 setup key",
    },
}

_CODE_HINTS = {
    1602: "安装被取消",
    1603: "安装被中止，通常是缺少管理员权限，请右键以管理员身份重新打开工作台",
    1618: "另一个安装程序正在运行，稍后重试",
    1625: "被本机组策略禁止，需要管理员权限或联系管理员",
    1638: "这个版本已经装过或更高版本已存在",
    1641: "安装完成，需要重启系统",
    3010: "安装完成，需要重启系统才彻底生效",
}


def installer_dir(cfg: dict[str, Any] | None = None) -> Path:
    return platform_store.target(cfg or load_config(), "installers")


def spec(pid: str) -> dict[str, Any] | None:
    return SPECS.get(pid)


def downloadable(pid: str) -> bool:
    s = SPECS.get(pid)
    if not s:
        return False
    if s["mode"] == "installer" and not IS_WINDOWS:
        return False      # 系统安装包只做 Windows；Linux/mac 交给官方包管理器
    return True


def package_path(pid: str, cfg: dict[str, Any] | None = None) -> Path | None:
    s = SPECS.get(pid)
    if not s or s["mode"] != "installer":
        return None
    return installer_dir(cfg) / s["filename"]


def downloaded(pid: str, cfg: dict[str, Any] | None = None) -> bool:
    """安装包已经躺在 platforms/installers 里，随时可以装。"""
    path = package_path(pid, cfg)
    return bool(path and path.is_file() and path.stat().st_size > 0)


async def _fetch_installer(pid: str, force: bool = False) -> dict[str, Any]:
    s = SPECS[pid]
    dest = package_path(pid)
    assert dest is not None
    if dest.is_file() and dest.stat().st_size > 0 and not force:
        return {"ok": True, "stage": "downloaded", "package": str(dest),
                "msg": f"{s['label']} 已在本地（{dest.stat().st_size // 1024 // 1024} MB），可直接安装"}
    dest.parent.mkdir(parents=True, exist_ok=True)
    errors: list[str] = []
    for url in s["urls"]:
        part = dest.with_name(dest.name + ".part")
        try:
            async with httpx.AsyncClient(timeout=None, follow_redirects=True) as http:
                async with http.stream("GET", url) as resp:
                    if resp.status_code != 200:
                        errors.append(f"HTTP {resp.status_code}")
                        continue
                    with open(part, "wb") as fh:
                        async for chunk in resp.aiter_bytes(1024 * 512):
                            fh.write(chunk)
            if part.stat().st_size == 0:
                errors.append("下载到的文件是空的")
                continue
            part.replace(dest)
        except Exception as e:
            errors.append(f"{type(e).__name__}: {str(e)[:120]}")
            continue
        finally:
            part.unlink(missing_ok=True)
        size = dest.stat().st_size
        return {"ok": True, "stage": "downloaded", "package": str(dest),
                "msg": f"{s['label']} 已下载（{size // 1024 // 1024} MB），点“安装”完成安装"}
    return {"ok": False, "stage": "none",
            "msg": "下载失败，可能是网络问题：" + "；".join(errors[-2:] or ["未知错误"]),
            "errors": errors}


def _run_installer(pid: str) -> tuple[bool, str]:
    s = SPECS[pid]
    path = package_path(pid)
    if not path or not path.is_file():
        return False, "安装包还没下载好，先点“下载”"
    args = [a.format(file=str(path)) for a in s["install"]]
    try:
        proc = subprocess.run(args, capture_output=True, timeout=600,
                              creationflags=CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return False, "安装超时（超过 10 分钟），请手动运行安装包"
    except Exception as e:
        return False, f"安装命令没跑起来：{str(e)[:120]}"
    code = proc.returncode
    if code in (0, 1641, 3010):
        return True, "安装完成" + ("，需要重启系统" if code in (1641, 3010) else "")
    detail = (decode_console(proc.stderr) or decode_console(proc.stdout)).strip().splitlines()
    hint = _CODE_HINTS.get(code, "")
    msg = f"安装包返回 {code}" + (f"：{hint}" if hint else "")
    if detail:
        msg += f"（{detail[-1][:120]}）"
    msg += f"。也可以手动双击 {path}"
    return False, msg


async def run(pid: str, action: str = "auto", force: bool = False) -> dict[str, Any]:
    """按方案决定下载或安装；返回 stage=installed / downloaded / none。

    action：download 只拉安装包（标签变“已下载”）；install 装本地已有的包；
    auto 包不在就先下载、包在就直接装。
    """
    s = SPECS.get(pid)
    if not s or not downloadable(pid):
        return {"ok": False, "stage": "none",
                "msg": "这个方案没有可下载的组件，需要你自备网络条件或服务商账号"}
    if s["mode"] == "portable":
        if pid == "cloudflare":
            out = await tunnel.download_cloudflared()
        else:
            out = await frp_client.install(force)
        return {"ok": bool(out.get("ok")), "stage": "installed" if out.get("ok") else "none",
                "msg": out.get("msg", ""), "package": out.get("binary", "")}
    path = package_path(pid)
    have = bool(path and path.is_file() and path.stat().st_size)
    if action == "download" or (action == "auto" and not have) or force:
        fetched = await _fetch_installer(pid, force)
        if not fetched.get("ok") or action == "download":
            return fetched
    ok, msg = _run_installer(pid)
    if ok:
        return {"ok": True, "stage": "installed", "msg": msg, "package": str(path)}
    # 装失败但安装包在本地，前端会显示“已下载”，可以再点一次重试或手动双击
    return {"ok": False, "stage": "downloaded" if have or downloaded(pid) else "none",
            "msg": msg, "package": str(path)}
