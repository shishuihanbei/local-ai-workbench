"""内网穿透方案目录：优缺点、安装状态与接入测速。

只负责“给用户看清选项、测接入延迟”，不擅自安装或启动第三方客户端。
Cloudflare 的实际启停仍由 services/tunnel.py 负责；Tailscale、ZeroTier、
Netbird、frp、IPv6/IPv4 直连只做检测与说明，选择后保存为默认方案。
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import shutil
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx

from ..config import BASE_DIR, CREATE_NO_WINDOW, IS_WINDOWS, load_config, save_config
from . import netinfo, tunnel

_PROVIDERS: list[dict[str, Any]] = [
    {
        "id": "tailscale",
        "name": "Tailscale（P2P 直连）",
        "kind": "p2p",
        "tag": "最快推荐",
        "tone": "good",
        "summary": "WireGuard 点对点组网，打洞成功时流量不经过中转，手机、笔记本访问本机最合适。",
        "pros": [
            "直连成功时速度接近本机上行，延迟低",
            "不用公网 IP，也不用在路由器上开端口",
            "跨 Windows / macOS / 手机，装好登录同一账号即可",
        ],
        "cons": [
            "每台访问设备都要安装并登录，不能直接给陌生人一个公开网址",
            "对称 NAT 或运营商 CGNAT 打洞失败时会退回 DERP 中继，速度会下降",
            "国内控制节点偶尔需要多等几秒才连上",
        ],
        "steps": [
            "在手机 / 笔记本和本机都安装 Tailscale，并登录同一账号",
            "本机执行 tailscale up，状态里出现 100.x.x.x 地址",
            "远程设备访问 http://100.x.x.x:9100；状态显示 direct 才是真直连",
        ],
        "install_url": "https://tailscale.com/download",
        "test_url": "https://controlplane.tailscale.com/",
        "test_label": "控制节点延迟",
        "public_url": False,
    },
    {
        "id": "ipv6",
        "name": "公网 IPv6 + DDNS（真直连）",
        "kind": "direct",
        "tag": "延迟最低",
        "tone": "good",
        "summary": "运营商给到全局 IPv6 时，外部设备可直接访问本机，不经过任何中转。",
        "pros": [
            "不绕路，延迟和带宽最接近真实公网出口",
            "不需要买 VPS，也不需要第三方账号",
            "配合 DDNS 和 HTTPS 可以长期使用",
        ],
        "cons": [
            "当前这台只有 fded: 开头的内网 IPv6，没有全局地址，现在走不了",
            "需要路由器放行 9100，并用 Caddy 等做 HTTPS",
            "很多公司网络和部分手机网络没有 IPv6",
        ],
        "steps": [
            "在路由器 / 运营商开通 IPv6，确认本机拿到 2000:: 开头的全局地址",
            "用 DDNS 把域名 AAAA 指向这个地址，防火墙只放行 HTTPS",
            "远程用 https://你的域名 访问，不要直接裸奔 9100",
        ],
        "install_url": "",
        "test_url": "",
        "test_label": "本机 IPv6 条件",
        "public_url": True,
    },
    {
        "id": "ipv4",
        "name": "公网 IPv4 + 端口映射（真直连）",
        "kind": "direct",
        "tag": "条件直连",
        "tone": "info",
        "summary": "宽带拿到公网 IPv4 时，在路由器把 9100 映射到本机，外部直接访问。",
        "pros": [
            "不经过中转，速度取决于宽带上行",
            "配置一次就能长期用，兼容性最好",
        ],
        "cons": [
            "大多数家用宽带是 CGNAT，WAN IP 不等于公网出口时用不了",
            "直接暴露端口会被扫描，必须加 HTTPS、强密码和来源限制",
            "当前 UPnP 探测无响应，需要手动进路由器设置",
        ],
        "steps": [
            "登录路由器 192.168.5.1，确认 WAN IP 和公网出口 IP 一致",
            "手动把 9100 映射到 192.168.5.38:9100，再配 DDNS",
            "只开放 HTTPS，别把管理控制台裸奔在公网",
        ],
        "install_url": "",
        "test_url": "https://api.ipify.org?format=json",
        "test_label": "公网出口探测",
        "public_url": True,
    },
    {
        "id": "frp",
        "name": "自有 VPS + frp / rathole",
        "kind": "relay",
        "tag": "自建中转",
        "tone": "info",
        "summary": "买一台离你近的 VPS 做中转，带宽和线路自己控制，适合长期稳定使用。",
        "pros": [
            "VPS 选国内或香港节点时，通常比 Cloudflare 绕美国快",
            "可以绑自己的域名、证书和访问控制",
            "frp 生态成熟，rathole 更轻量",
        ],
        "cons": [
            "要买 VPS、配域名和 HTTPS，有月费和维护成本",
            "仍然是中转，速度受 VPS 带宽和两端上行限制",
            "VPS 被攻击或欠费会直接断",
        ],
        "steps": [
            "准备一台离你近的 VPS，装 frps 或 rathole 服务端",
            "本机装 frpc，把 9100 映射到 VPS 的域名端口",
            "在 VPS 上配 HTTPS 和访问限制，再发给需要的人",
        ],
        "install_url": "https://github.com/fatedier/frp",
        "test_url": "",
        "test_label": "需要 VPS 地址",
        "public_url": True,
    },
    {
        "id": "zerotier",
        "name": "ZeroTier（二层虚拟网）",
        "kind": "p2p",
        "tag": "多设备备选",
        "tone": "info",
        "summary": "二层虚拟局域网，多台设备互访方便；打洞失败也会走根节点中继。",
        "pros": [
            "多设备组网直观，像在同一个交换机下",
            "跨平台，适合家里几台电脑 / NAS 互访",
        ],
        "cons": [
            "免费版有设备数限制",
            "国内默认根节点可能绕路，需要自建 moon 改善",
            "打洞失败时速度明显下降",
        ],
        "steps": [
            "在 zerotier.com 建网络，记下 Network ID",
            "各设备安装 ZeroTier 并 join 这个网络",
            "用分配的 10.x / 172.x 地址访问 9100",
        ],
        "install_url": "https://www.zerotier.com/download/",
        "test_url": "https://my.zerotier.com/",
        "test_label": "控制面延迟",
        "public_url": False,
    },
    {
        "id": "netbird",
        "name": "NetBird / Headscale（可自建）",
        "kind": "p2p",
        "tag": "可自建",
        "tone": "info",
        "summary": "开源 WireGuard 组网，能自建控制面，适合不想依赖第三方账号的人。",
        "pros": [
            "可以完全自建，数据和控制面都在自己手里",
            "P2P 直连成功时速度接近 Tailscale",
        ],
        "cons": [
            "自建控制面要维护服务器、证书和升级",
            "客户端和排障门槛比 Tailscale 高",
        ],
        "steps": [
            "准备一台 VPS，按官方文档部署 NetBird 或 Headscale",
            "各设备安装客户端并登录自建控制面",
            "用分配的 100.x 地址访问 9100",
        ],
        "install_url": "https://netbird.io/download",
        "test_url": "https://api.netbird.io/",
        "test_label": "控制面延迟",
        "public_url": False,
    },
    {
        "id": "frp_cn",
        "name": "国内 frp 服务商",
        "kind": "relay",
        "tag": "开箱即用",
        "tone": "info",
        "summary": "直接买现成的 frp 映射服务，不用自己维护 VPS，适合不想折腾的人。",
        "pros": [
            "开箱即用，通常有国内节点，延迟比绕美国低",
            "按带宽 / 流量付费，省去服务器运维",
        ],
        "cons": [
            "要信任服务商，流量经过对方中转",
            "带宽和端口通常按套餐限制，长期成本不一定低",
            "服务商跑路或封端口会影响可用性",
        ],
        "steps": [
            "选一家有国内节点的 frp 服务商，买最小套餐测试",
            "按服务商给的 frpc 配置映射 9100",
            "先测晚高峰延迟和上行，再决定是否长期用",
        ],
        "install_url": "",
        "test_url": "",
        "test_label": "按服务商套餐",
        "public_url": True,
    },
    {
        "id": "cloudflare",
        "name": "Cloudflare Tunnel（当前内置）",
        "kind": "relay",
        "tag": "最省事",
        "tone": "info",
        "summary": "一条命令生成公网 HTTPS 地址，不用公网 IP，也不用改路由器；流量经 Cloudflare 边缘中转。",
        "pros": [
            "内置一键下载 / 启动，最适合临时把页面发给别人",
            "不需要公网 IP，也不用设置端口映射",
            "自带 HTTPS 和临时域名",
        ],
        "cons": [
            "中转绕路，国内常落到洛杉矶等远端边缘",
            "本机实测上下行约 3–5 Mbps，延迟约 0.9–1.6 秒",
            "临时域名会变，固定域名要 Cloudflare 账号和 Token",
        ],
        "steps": [
            "点下方“下载穿透组件”，装好 cloudflared",
            "选访问目标，点“一键开启免费穿透”",
            "把生成的 https 地址发给对方；不用时停止",
        ],
        "install_url": "https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/",
        "test_url": "https://www.cloudflare.com/cdn-cgi/trace",
        "test_label": "边缘延迟 + 下行",
        "public_url": True,
    },
]

_PROVIDER_IDS = {p["id"] for p in _PROVIDERS}
_LAST_TESTS: dict[str, dict[str, Any]] = {}
_LAST_TEST_AT = 0.0


def provider_ids() -> set[str]:
    return set(_PROVIDER_IDS)


def _cmd_path(*names: str) -> str:
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return ""


def _platform_dir(name: str) -> Path:
    cfg = load_config()
    root = Path(cfg.get("platforms_dir") or (BASE_DIR / "platforms"))
    return root / name


def _tailscale_state() -> dict[str, Any]:
    exe = _cmd_path("tailscale", "tailscale.exe")
    if not exe and IS_WINDOWS:
        for cand in (r"C:\Program Files\Tailscale\tailscale.exe",
                     r"C:\Program Files (x86)\Tailscale\tailscale.exe"):
            if Path(cand).is_file():
                exe = cand
                break
    state = {"installed": bool(exe), "running": False, "address": "", "direct": False,
             "detail": "未安装" if not exe else "已安装，未登录或未启动"}
    if not exe:
        return state
    try:
        out = subprocess.run([exe, "status", "--json"], capture_output=True, text=True,
                             timeout=6, creationflags=CREATE_NO_WINDOW)
        data = json.loads(out.stdout or "{}")
    except Exception as e:
        state["detail"] = f"已安装，读取状态失败：{str(e)[:80]}"
        return state
    self_info = data.get("Self") or {}
    ips = [str(x) for x in (self_info.get("TailscaleIPs") or []) if str(x).startswith("100.")]
    peers = data.get("Peer") or {}
    direct = any((not p.get("Relay")) and p.get("Online") for p in peers.values())
    backend = data.get("BackendState")
    detail_by_state = {
        "NeedsLogin": "已安装，等待账号登录授权",
        "Stopped": "服务已停止",
        "NoState": "等待启动",
    }
    detail = detail_by_state.get(backend, "已安装，未连接")
    if backend == "Running":
        detail = "已连接，检测到直连节点" if direct else "已连接，当前节点走中继"
    state.update({
        "running": backend == "Running",
        "address": ips[0] if ips else "",
        "direct": bool(direct),
        "detail": detail,
    })
    return state


def _zerotier_state() -> dict[str, Any]:
    exe = _cmd_path("zerotier-cli", "zerotier-cli.bat")
    if not exe and IS_WINDOWS:
        for cand in (Path(r"C:\Program Files (x86)\ZeroTier\One\zerotier-cli.bat"),
                     Path(r"C:\Program Files\ZeroTier\One\zerotier-cli.bat")):
            if cand.is_file():
                exe = str(cand)
                break
    if not exe:
        return {"installed": False, "running": False, "detail": "未安装"}
    try:
        info = subprocess.run([exe, "info"], capture_output=True, text=True, timeout=6,
                             creationflags=CREATE_NO_WINDOW)
        online = "200 info" in (info.stdout or "")
        networks = subprocess.run([exe, "listnetworks"], capture_output=True, text=True,
                                  timeout=6, creationflags=CREATE_NO_WINDOW)
        joined: list[tuple[str, str]] = []
        for line in (networks.stdout or "").splitlines()[1:]:
            tokens = line.split()
            if len(tokens) >= 7 and tokens[3] in ("OK", "ACTIVE"):
                network_id, ips = tokens[1], tokens[6]
                if ips and ips != "-":
                    joined.append((network_id, ips))
        address = joined[0][1] if joined else ""
        detail = "已加入网络" if joined else "已安装，控制面在线但未加入网络"
        if not online:
            detail = "已安装，ZeroTier 服务未运行或离线"
        return {"installed": True, "running": bool(joined), "address": address,
                "detail": detail}
    except Exception as e:
        return {"installed": True, "running": False, "detail": f"读取状态失败：{str(e)[:80]}"}


def _netbird_state() -> dict[str, Any]:
    exe = _cmd_path("netbird", "netbird.exe")
    if not exe and IS_WINDOWS:
        for cand in (Path(r"C:\Program Files\Netbird\netbird.exe"),
                     Path(r"C:\Program Files (x86)\Netbird\netbird.exe")):
            if cand.is_file():
                exe = str(cand)
                break
    if not exe:
        return {"installed": False, "running": False, "detail": "未安装"}
    try:
        out = subprocess.run([exe, "status", "--json"], capture_output=True, text=True,
                             timeout=6, creationflags=CREATE_NO_WINDOW)
        data = json.loads(out.stdout or "{}")
        mgmt = data.get("management") or {}
        connected = bool(mgmt.get("connected"))
        status_text = str(data.get("daemonStatus") or "")
        error = str(mgmt.get("error") or "")
        if connected:
            detail = "已连接"
        elif status_text == "NeedsLogin":
            detail = "已安装，等待账号登录"
        elif error:
            detail = f"已安装，连接异常：{error[:60]}"
        else:
            detail = "已安装，未连接"
        return {"installed": True, "running": connected,
                "address": str(data.get("netbirdIp") or ""), "detail": detail}
    except Exception as e:
        return {"installed": True, "running": False, "detail": f"读取状态失败：{str(e)[:80]}"}


def _frp_installed() -> bool:
    if _cmd_path("frpc", "frpc.exe", "rathole", "rathole.exe"):
        return True
    ext = ".exe" if IS_WINDOWS else ""
    return any((_platform_dir(folder) / f"{name}{ext}").is_file()
               for folder, name in (("frp", "frpc"), ("rathole", "rathole")))


def _public_ipv6() -> str:
    try:
        import psutil

        for _name, addrs in psutil.net_if_addrs().items():
            for a in addrs:
                if a.family != socket.AF_INET6 or not a.address:
                    continue
                raw = str(a.address).split("%")[0]
                try:
                    ip = ipaddress.ip_address(raw)
                except ValueError:
                    continue
                if ip.is_global and not ip.is_link_local:
                    return raw
    except Exception:
        pass
    return ""


def _state_for(pid: str) -> dict[str, Any]:
    if pid == "cloudflare":
        exe = tunnel.find_cloudflared()
        return {"installed": bool(exe), "running": tunnel.tunnel.running(),
                "detail": "已安装" if exe else "未安装"}
    if pid == "tailscale":
        return _tailscale_state()
    if pid == "zerotier":
        return _zerotier_state()
    if pid == "netbird":
        return _netbird_state()
    if pid == "frp":
        return {"installed": _frp_installed(), "running": False,
                "detail": "frpc / rathole 客户端已安装，还需 VPS 地址和配置" if _frp_installed() else "未安装 frpc / rathole"}
    if pid == "ipv6":
        addr = _public_ipv6()
        return {"installed": bool(addr), "running": bool(addr),
                "detail": f"已有全局地址 {addr}" if addr else "没有全局 IPv6，当前不可用",
                "address": addr}
    if pid == "ipv4":
        return {"installed": False, "running": False, "detail": "需要确认路由器 WAN IP 是否公网"}
    return {"installed": False, "running": False, "detail": "按服务商套餐开通"}


def _recommended(states: dict[str, dict[str, Any]]) -> str:
    if states.get("ipv6", {}).get("running"):
        return "ipv6"
    if states.get("tailscale", {}).get("running"):
        return "tailscale"
    if states.get("cloudflare", {}).get("installed"):
        return "cloudflare"
    return "tailscale"


def _recommend_reason(pid: str, states: dict[str, dict[str, Any]]) -> str:
    if pid == "ipv6":
        return "本机已有全局 IPv6，直连不绕路，优先用它。"
    if pid == "tailscale" and states.get("tailscale", {}).get("running"):
        return "Tailscale 已连接，P2P 直连时速度最接近本机上行。"
    if pid == "cloudflare":
        return "Cloudflare 已安装且能一键启动，最省事。"
    if pid == "tailscale":
        tail = states.get("tailscale", {})
        if tail.get("installed"):
            return "Tailscale 客户端已安装，但还未登录授权；登录并用 100.x 地址访问后优先用于直连。"
        return "Tailscale 理论最快，但本机还没安装；装好后用 100.x 地址访问。"
    return "按当前条件推荐；也可以手动选其他方案。"


def catalog() -> dict[str, Any]:
    cfg = load_config()
    states = {p["id"]: _state_for(p["id"]) for p in _PROVIDERS}
    recommended = _recommended(states)
    selected = str(cfg.get("tunnel_provider") or "auto")
    if selected not in _PROVIDER_IDS and selected != "auto":
        selected = "auto"
    options = [{
        "id": "auto",
        "name": "自动推荐（优先最快）",
        "kind": "auto",
        "tag": "默认",
        "tone": "good",
        "summary": "优先选真正直连的方案：有公网 IPv6 用 IPv6，装了 Tailscale 用 Tailscale；都没有时推荐装 Tailscale，想马上用就切 Cloudflare。",
        "pros": ["不用理解每个方案，跟着推荐走"],
        "cons": ["没安装客户端时，自动推荐只会给出建议，不会替你安装"],
        "steps": ["先看下面的推荐结果", "要一键公开分享就切到 Cloudflare", "自己远程用就按推荐装客户端"],
        "install_url": "",
        "test_url": "",
        "test_label": "",
        "public_url": False,
        "installed": True,
        "running": True,
        "detail": f"当前推荐：{next((p['name'] for p in _PROVIDERS if p['id'] == recommended), recommended)}",
    }]
    for p in _PROVIDERS:
        item = dict(p)
        item.update(states.get(p["id"], {}))
        options.append(item)
    return {
        "selected": selected,
        "recommended": recommended,
        "recommend_reason": _recommend_reason(recommended, states),
        "options": options,
        "tests": _LAST_TESTS,
        "tested_at": _LAST_TEST_AT,
        "lan_ip": netinfo.lan_ip(),
        "public_ipv6": _public_ipv6(),
    }


def set_provider(pid: str) -> dict[str, Any]:
    if pid not in _PROVIDER_IDS and pid != "auto":
        raise ValueError("未知穿透方案")
    cfg = load_config()
    cfg["tunnel_provider"] = pid
    save_config(cfg)
    return catalog()


async def _probe(url: str, *, download: bool = False, timeout: float = 8.0) -> dict[str, Any]:
    started = time.perf_counter()
    first = 0.0
    total = 0
    status = 0
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as c:
            async with c.stream("GET", url, headers={"User-Agent": "workbench-tunnel-test/1.0"}) as r:
                status = r.status_code
                async for chunk in r.aiter_bytes(64 * 1024):
                    if not chunk:
                        continue
                    if not first:
                        first = time.perf_counter()
                    total += len(chunk)
                    if not download or total >= 1024 * 1024:
                        break
        end = time.perf_counter()
        latency = int((((first or end) - started)) * 1000)
        mbps = None
        if download and total and end > (first or started):
            mbps = round(total * 8 / (end - (first or started)) / 1_000_000, 2)
        reachable = 200 <= status < 300 if download else 200 <= status < 500
        detail = "控制面已响应" if not download and status in (401, 403, 404) else ""
        return {"ok": reachable, "status": status, "latency_ms": latency,
                "mbps": mbps, "bytes": total, "detail": detail}
    except Exception as e:
        detail = ("连接超时" if isinstance(e, httpx.TimeoutException) else
                  ("连接失败" if isinstance(e, httpx.ConnectError) else
                   (str(e)[:120] or e.__class__.__name__)))
        return {"ok": False, "status": status, "latency_ms": int((time.perf_counter() - started) * 1000),
                "mbps": None, "bytes": total, "detail": detail}


async def run_tests(provider: str = "all") -> dict[str, Any]:
    global _LAST_TEST_AT
    ids = [provider] if provider in _PROVIDER_IDS else [p["id"] for p in _PROVIDERS]
    targets = {p["id"]: p for p in _PROVIDERS}
    jobs = []
    for pid in ids:
        p = targets[pid]
        if pid == "cloudflare":
            jobs.append((pid, _probe(p["test_url"], download=False)))
        elif p.get("test_url"):
            jobs.append((pid, _probe(p["test_url"])))
    if jobs:
        results = await asyncio.gather(*(job for _pid, job in jobs), return_exceptions=True)
        for (pid, _job), res in zip(jobs, results):
            if isinstance(res, Exception):
                res = {"ok": False, "latency_ms": 0, "mbps": None, "detail": str(res)[:120]}
            if pid == "cloudflare":
                dl = await _probe("https://speed.cloudflare.com/__down?bytes=1048576",
                                  download=True, timeout=12)
                if dl.get("ok"):
                    res["mbps"] = dl.get("mbps")
                    res["download_bytes"] = dl.get("bytes")
            _LAST_TESTS[pid] = res
    for pid in ids:
        if pid not in _LAST_TESTS:
            detail = {
                "ipv6": "本机没有全局 IPv6；开通后可直接测",
                "ipv4": "需要确认路由器 WAN IP 是否公网",
                "frp": "需要你自己的 VPS 地址，工作台无法代替测速",
                "frp_cn": "需要服务商套餐和节点地址",
            }.get(pid, "这个方案需要额外客户端或服务，工作台无法代替测速")
            _LAST_TESTS[pid] = {
                "ok": False, "latency_ms": 0, "mbps": None,
                "detail": detail,
            }
    _LAST_TEST_AT = int(time.time())
    data = catalog()
    data["tests"] = _LAST_TESTS
    data["tested_at"] = _LAST_TEST_AT
    return data
