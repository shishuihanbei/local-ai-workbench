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
from . import netinfo, tunnel, tunnel_install
from .proc_text import decode_console

_PROVIDERS: list[dict[str, Any]] = [
    {
        "id": "tailscale",
        "name": "Tailscale（P2P 直连）",
        "kind": "p2p",
        "tag": "最快推荐",
        "tone": "good",
        "summary": "备选 P2P 组网方案；需要使用者自行注册账号，在每台设备登录并加入同一网络，工作台不会代替登录。",
        "pros": [
            "直连成功时速度接近本机上行，延迟低",
            "不用公网 IP，也不用在路由器上开端口",
            "跨 Windows / macOS / 手机，登录同一账号即可组网",
        ],
        "cons": [
            "每台访问设备都要安装并登录，不能直接给陌生人一个公开网址",
            "对称 NAT 或运营商 CGNAT 打洞失败时会退回 DERP 中继，速度会下降",
            "账号、ACL 和固定节点需要使用者自己在 Tailscale 后台管理",
        ],
        "steps": [
            "打开官方下载页，在本机和需要访问的手机 / 电脑安装 Tailscale",
            "打开 Tailscale 完成账号登录；多台设备必须登录同一账号",
            "本机状态出现 100.x.x.x 地址后，远程设备访问 http://100.x.x.x:9100",
            "在 Tailscale 状态里确认是 direct 直连还是 relay 中继；需要固定配置再到管理后台调整",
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
        "summary": ("宽带和路由器具备全局 IPv6 时可真直连，不需要 VPS 和第三方账号。"
                    "这是网络条件方案：放行入站、固定地址、域名 DDNS 都要使用者自己做，"
                    "本机拿到全局地址只说明“条件已具备”，不等于外网已经能进来。"),
        "pros": [
            "不绕路，延迟和带宽最接近真实公网出口",
            "不需要买 VPS，也不需要第三方组网账号",
            "配合 DDNS 和 HTTPS 可以长期使用，证书还能自动续",
        ],
        "cons": [
            "只有纯 IPv4 的网络（很多公司网、部分手机流量）访问不了",
            "华为路由器的 IPv6 不支持端口映射和 DMZ，只能整层关防火墙，等于把该前缀下的机器一起暴露，得靠本机防火墙兜住",
            "运营商前缀会变，随机后缀的临时地址也会变，必须固定地址 + DDNS",
            "Windows 防火墙默认拦入站，路由器放行了本机没放行照样不通",
        ],
        "steps": [
            "确认入口层级：只有光猫 / 主路由这一层需要放行入站；二级设备（如挂在 LAN 下的中继路由）不在这条链路里，改它没用",
            "放行入站：华为 TC30 只有一个 IPv6 防火墙总开关，关掉即整层放行；做不到按端口放行时，务必用本机防火墙补上",
            "固定本机地址：优先用网卡上的 DHCP 稳定地址（如 240e:…:75dd:55），别用带随机后缀的临时地址，必要时在系统里关闭临时 IPv6 地址",
            "本机放行端口：Windows 防火墙新建入站规则，只放行你要用的端口（9100 或 443），仅限专用网络",
            "配域名：域名加 AAAA 记录指向这个 IPv6；地址会变就上 DDNS（路由器自带或本机脚本），TTL 调小",
            "加 HTTPS：用 Caddy 反代 127.0.0.1:9100 并自动签证书，访问 https://你的域名，不要裸奔 http://[地址]:9100",
            "外部验证：手机关 Wi-Fi 走蜂窝访问域名；公司网和部分运营商没有 IPv6，不通属于正常现象",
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
        "summary": "宽带具备公网 IPv4 时可做端口映射直连；需要使用者自行登录路由器确认公网 IP 并配置转发。",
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
            "准备域名并配置 DDNS；手动把 HTTPS 端口映射到 192.168.5.38:9100",
            "在路由器只开放必要端口，并用 HTTPS 反向代理保护管理控制台",
            "确认外部网络能访问后，再分享给需要的人",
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
        "summary": "备选自建中转方案；必须由使用者自备公网 VPS、服务端配置和域名，工作台只检测本机客户端。",
        "pros": [
            "VPS 选国内或香港节点时，通常比 Cloudflare 绕美国快",
            "可以绑自己的域名、证书和访问控制",
            "frp 生态成熟，rathole 更轻量",
        ],
        "cons": [
            "要买 VPS、配域名和 HTTPS，有月费和维护成本",
            "仍然是中转，速度受 VPS 带宽和两端上行限制",
            "服务端安装、密钥、防火墙和证书需要使用者自己维护",
        ],
        "steps": [
            "准备一台公网 VPS，安装 frps 或 rathole 服务端，开放监听端口并配置 Token",
            "在本机 frpc / rathole 客户端填入 VPS 地址、端口、Token 和本地 127.0.0.1:9100",
            "在 VPS 上绑定域名、配置 HTTPS 和访问限制",
            "启动本机客户端后，通过 VPS 域名 / 端口访问工作台",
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
        "summary": "备选二层虚拟网；需要使用者在 ZeroTier 后台创建网络、加入 Network ID，并在后台授权本机。",
        "pros": [
            "多设备组网直观，像在同一个交换机下",
            "跨平台，适合家里几台电脑 / NAS 互访",
        ],
        "cons": [
            "免费版有设备数限制",
            "国内默认根节点可能绕路，需要自建 moon 改善",
            "网络成员授权、路由和 IPv4/IPv6 地址需要在 ZeroTier 后台管理",
        ],
        "steps": [
            "打开 my.zerotier.com 注册 / 登录，创建一个网络并复制 Network ID",
            "本机和其他访问设备安装 ZeroTier，执行 join 该 Network ID",
            "回到 ZeroTier 后台勾选授权这台设备，等待拿到 10.x / 172.x 地址",
            "远程设备用该地址访问 9100；打洞失败时会走根节点中继",
        ],
        "install_url": "https://www.zerotier.com/download/",
        "test_url": "https://my.zerotier.com/",
        "test_label": "控制面延迟",
        "public_url": False,
    },
    {
        "id": "netbird",
        "name": "NetBird（可自建控制面）",
        "kind": "p2p",
        "tag": "可自建",
        "tone": "info",
        "summary": "备选 WireGuard 组网；需要使用者注册 NetBird 云账号，或自备 VPS 部署自建控制面，工作台不代登录。",
        "pros": [
            "可以使用官方云服务，也可以把管理控制面建在自己服务器上",
            "P2P 直连成功时速度接近 Tailscale",
        ],
        "cons": [
            "自建控制面要维护服务器、证书、升级和备份",
            "客户端配置、成员授权和排障门槛比 Tailscale 高",
        ],
        "steps": [
            "打开 NetBird 下载页安装客户端；使用官方云服务可直接登录 SSO，自建则准备 VPS 和管理服务端",
            "执行 netbird up 完成登录；自建场景填入管理地址和 setup key",
            "其他设备加入同一管理面，等待拿到 100.x 地址",
            "用分配的 100.x 地址访问 9100，并在 NetBird 客户端查看直连 / 中继状态",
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
        "summary": "备选商业中转服务；需要使用者自行选择服务商、购买套餐，并按服务商模板填入节点和配置。",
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
            "选择支持国内节点的 frp 服务商，先买最小套餐测试",
            "复制服务商提供的服务器地址、端口、Token 和访问域名",
            "按服务商模板配置本机客户端，映射本地 127.0.0.1:9100",
            "晚高峰复测延迟和上行，确认稳定后再长期使用",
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
        "summary": "默认方案；无需公网 IP、VPS 或第三方组网账号即可启动临时 HTTPS 隧道，流量经 Cloudflare 边缘中转。",
        "pros": [
            "内置一键下载 / 启动，最适合临时把页面发给别人",
            "不需要公网 IP，也不用设置端口映射",
            "自带 HTTPS 和临时域名",
        ],
        "cons": [
            "中转绕路，国内常落到洛杉矶等远端边缘",
            "本机实测下行约 3–5 Mbps，接入延迟通常在秒级",
            "临时域名会变；固定域名需要 Cloudflare 账号、Tunnel Token 和域名 DNS",
        ],
        "steps": [
            "首次使用点“下载穿透组件”；本机已装好 cloudflared 时可直接启动",
            "选择要暴露的目标：管理控制台、模型 API 或本地前端",
            "点“一键开启免费穿透”，等待生成 https 临时地址",
            "把地址发给需要访问的人；用完点停止，不要长期把管理控制台裸奔在公网",
            "需要固定域名时，再到 Cloudflare 后台创建 Tunnel 并把 Token 填回工作台",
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


def provider_state(pid: str) -> dict[str, Any]:
    """单个方案的安装 / 运行状态，供安装接口装完后再查一次。"""
    return _state_for(pid)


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
        out = subprocess.run([exe, "status", "--json"], capture_output=True,
                             timeout=6, creationflags=CREATE_NO_WINDOW)
        data = json.loads(decode_console(out.stdout).strip() or "{}")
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
        info = subprocess.run([exe, "info"], capture_output=True, timeout=6,
                              creationflags=CREATE_NO_WINDOW)
        online = "200 info" in decode_console(info.stdout)
        networks = subprocess.run([exe, "listnetworks"], capture_output=True,
                                  timeout=6, creationflags=CREATE_NO_WINDOW)
        joined: list[tuple[str, str]] = []
        for line in decode_console(networks.stdout).splitlines()[1:]:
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
        out = subprocess.run([exe, "status", "--json"], capture_output=True,
                             timeout=6, creationflags=CREATE_NO_WINDOW)
        data = json.loads(decode_console(out.stdout).strip() or "{}")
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
        from . import frp_client
        st = frp_client.client.status()
        if st["running"]:
            detail = "frpc 已连上 VPS" if st["ready"] else "frpc 已启动，正在连接 VPS"
        elif st["installed"]:
            detail = "frpc 已安装，到下方 frp 面板填 VPS 信息并启动"
        else:
            detail = "未安装 frpc / rathole"
        return {"installed": bool(st["installed"]), "running": bool(st["running"]), "detail": detail}
    if pid == "ipv6":
        addr = _public_ipv6()
        detail = (f"已有全局地址 {addr}；还差放行入站端口和域名 DDNS" if addr
                  else "没有全局 IPv6，当前不可用")
        return {"installed": bool(addr), "running": bool(addr),
                "detail": detail, "address": addr}
    if pid == "ipv4":
        return {"installed": False, "running": False, "detail": "需要确认路由器 WAN IP 是否公网"}
    return {"installed": False, "running": False, "detail": "按服务商套餐开通"}


def _recommended(states: dict[str, dict[str, Any]]) -> str:
    # Cloudflare 是默认一键方案；其余 P2P / 自建中转 / 直连方案都需要使用者自行
    # 完成账号授权、组网、VPS 或路由器配置，工作台不会代替这些步骤。
    return "cloudflare"


def _recommend_reason(pid: str, states: dict[str, dict[str, Any]]) -> str:
    if pid == "cloudflare":
        return "Cloudflare 是默认一键方案：无需公网 IP、VPS 或组网账号；备选方案需自行完成账号、网络或 VPS 配置。"
    if pid == "ipv6":
        return "本机有全局 IPv6 只是第一道条件；还需光猫 / 路由放行入站、本机放行端口、域名 AAAA + DDNS。"
    if pid == "tailscale":
        return "Tailscale 为备选 P2P 方案；需自行注册账号并在每台设备登录授权后使用。"
    return "这是备选方案；请按步骤自行准备账号、网络条件或服务端配置。"


def catalog() -> dict[str, Any]:
    cfg = load_config()
    states = {p["id"]: _state_for(p["id"]) for p in _PROVIDERS}
    recommended = _recommended(states)
    selected = str(cfg.get("tunnel_provider") or "auto")
    if selected not in _PROVIDER_IDS and selected != "auto":
        selected = "auto"
    options = [{
        "id": "auto",
        "name": "自动推荐（默认 Cloudflare）",
        "kind": "auto",
        "tag": "默认",
        "tone": "good",
        "summary": "默认使用 Cloudflare 一键临时隧道；Tailscale、ZeroTier、NetBird、frp、IPv6/IPv4 等备选需要使用者自行注册账号、加入网络或准备 VPS。",
        "pros": ["无需理解各方案，默认即可启动临时公开地址"],
        "cons": ["备选方案不会代替登录、组网或 VPS 配置"],
        "steps": ["先按默认 Cloudflare 方案启动临时隧道", "需要自己 / 团队组网时再按备选步骤配置", "需要固定域名时再填写 Cloudflare Tunnel Token"],
        "install_url": "",
        "test_url": "",
        "test_label": "",
        "public_url": False,
        "installed": True,
        "running": True,
        "downloadable": False,
        "downloaded": False,
        "package": "",
        "detail": f"当前推荐：{next((p['name'] for p in _PROVIDERS if p['id'] == recommended), recommended)}",
    }]
    for p in _PROVIDERS:
        item = dict(p)
        item.update(states.get(p["id"], {}))
        pkg = tunnel_install.package_path(p["id"])
        item["downloadable"] = tunnel_install.downloadable(p["id"])
        item["package"] = str(pkg) if pkg and pkg.is_file() else ""
        item["downloaded"] = bool(item["package"])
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
