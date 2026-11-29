"""frp 客户端托管：把 VPS 地址、端口、Token 存进 data/frp.json。

工作台负责三件事：
1. 按表单生成 platforms/frp/frpc.toml（不用手写配置）；
2. 用 frpc 启动本机隧道，日志落到 data/logs/frp.log；
3. 回报运行状态和 VPS 连通性。

服务端（frps）仍然要使用者自己在 VPS 上装，工作台不碰远端。
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

from ..config import CREATE_NO_WINDOW, DATA_DIR, IS_WINDOWS, load_config, runtime_port
from . import platform_store

CONFIG_PATH = DATA_DIR / "frp.json"
LOG = DATA_DIR / "logs" / "frp.log"
NAME = "frpc.exe" if IS_WINDOWS else "frpc"
LOCAL_NAME = "frpc.toml"

DEFAULTS: dict[str, Any] = {
    "server_addr": "",
    "server_port": 7000,
    "token": "",
    "remote_port": 19100,
    "protocol": "tcp",
    "proxy_name": "workbench",
    "local_port": 0,          # 0 表示按「穿透目标」自动取当前服务端口
}


def client_dir(cfg: dict[str, Any] | None = None) -> Path:
    return platform_store.target(cfg or load_config(), "frp")


def client_bin(cfg: dict[str, Any] | None = None) -> Path | None:
    d = client_dir(cfg)
    p = d / NAME
    if p.is_file():
        return p
    exe = shutil.which("frpc")
    return Path(exe) if exe else None


def toml_path(cfg: dict[str, Any] | None = None) -> Path:
    return client_dir(cfg) / LOCAL_NAME


def load() -> dict[str, Any]:
    data = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        try:
            data.update(json.loads(CONFIG_PATH.read_text("utf-8")))
        except Exception:
            pass
    return data


def _clean_port(value: Any, default: int) -> int:
    try:
        port = int(value)
    except (TypeError, ValueError):
        return default
    return port if 1 <= port <= 65535 else default


def save(patch: dict[str, Any]) -> dict[str, Any]:
    """只接受表单里那几个字段；非法端口回落到默认值，绝不写坏文件。"""
    data = load()
    if "server_addr" in patch:
        data["server_addr"] = str(patch.get("server_addr") or "").strip()
    if "server_port" in patch:
        data["server_port"] = _clean_port(patch.get("server_port"), 7000)
    if "token" in patch:
        token = str(patch.get("token") or "").strip()
        if token:                      # 留空表示沿用已保存的 Token
            data["token"] = token
    if "remote_port" in patch:
        data["remote_port"] = _clean_port(patch.get("remote_port"), 19100)
    if "local_port" in patch:
        try:
            data["local_port"] = int(patch.get("local_port") or 0)
        except (TypeError, ValueError):
            data["local_port"] = 0
    if "protocol" in patch:
        proto = str(patch.get("protocol") or "tcp").strip().lower()
        data["protocol"] = proto if proto in ("tcp", "http", "https") else "tcp"
    if "proxy_name" in patch:
        name = str(patch.get("proxy_name") or "").strip() or "workbench"
        data["proxy_name"] = "".join(ch for ch in name if ch.isalnum() or ch in "-_")[:40] or "workbench"
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    return data


def local_port(cfg: dict[str, Any] | None = None) -> int:
    """本机要暴露的端口：表单填了就用它，否则跟随「穿透目标」。"""
    cfg = cfg or load_config()
    saved = int(load().get("local_port") or 0)
    if saved:
        return saved
    target = str(cfg.get("tunnel_target") or "panel")
    if target == "api":
        return int(cfg.get("upstream_port") or 8080)
    return runtime_port(cfg)


def render_toml(cfg: dict[str, Any] | None = None, port: int | None = None) -> str:
    data = load()
    port = port or local_port(cfg)
    lines = [
        f'serverAddr = "{data["server_addr"]}"',
        f"serverPort = {data['server_port']}",
        'transport.protocol = "tcp"',
    ]
    if data.get("token"):
        lines.append(f'auth.token = "{data["token"]}"')
    lines += [
        "",
        "[[proxies]]",
        f'name = "{data["proxy_name"]}"',
        f'type = "{data["protocol"]}"',
        'localIP = "127.0.0.1"',
        f"localPort = {port}",
    ]
    lines.append(f"remotePort = {data['remote_port']}")
    return "\n".join(lines) + "\n"


def write_toml(cfg: dict[str, Any] | None = None, port: int | None = None) -> Path:
    path = toml_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_toml(cfg, port), "utf-8")
    return path


class FrpClient:
    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.started_at: float = 0.0
        self.error: str = ""
        self.log_pos: int = 0

    def running(self) -> bool:
        return bool(self.proc and self.proc.poll() is None)

    def start(self) -> tuple[bool, str]:
        if self.running():
            return True, "frp 客户端已在运行"
        exe = client_bin()
        if not exe:
            return False, "未找到 frpc，请先把 frpc 放到 platforms/frp 目录"
        data = load()
        if not data.get("server_addr"):
            return False, "请先填写 VPS 地址并保存配置"
        port = local_port()
        toml = write_toml(port=port)
        LOG.parent.mkdir(parents=True, exist_ok=True)
        self.log_pos = LOG.stat().st_size if LOG.exists() else 0
        out = open(LOG, "ab", buffering=0)
        out.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} start frpc ===\n".encode())
        try:
            self.proc = subprocess.Popen(
                [str(exe), "-c", str(toml)],
                cwd=str(toml.parent), stdout=out, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
        except Exception as e:
            self.error = str(e)
            return False, f"启动失败：{e}"
        self.started_at = time.time()
        self.error = ""
        for _ in range(10):
            time.sleep(0.3)
            if not self.running():
                self.error = self._hint() or "frpc 启动后立即退出，请查看运行日志"
                return False, self.error
        return True, "frp 客户端已启动，正在连接 VPS"

    def _segment(self) -> str:
        if not LOG.exists():
            return ""
        try:
            return LOG.read_text("utf-8", "replace")[self.log_pos:]
        except Exception:
            return ""

    def _hint(self) -> str:
        seg = self._segment()
        low = seg.lower()
        if "connect to server error" in low or "connection refused" in low:
            return "连不上 VPS：检查地址、服务端端口和云主机安全组是否放行"
        if "auth" in low and ("fail" in low or "token" in low):
            return "Token 不匹配：本机与 VPS 的 frps 配置必须一致"
        if "port already used" in low or "already in use" in low:
            return "对外端口被占用：换一个 remotePort 再试"
        for line in reversed([x.strip() for x in seg.splitlines() if x.strip()][-8:]):
            if "error" in line.lower() or "failed" in line.lower():
                return line[-300:]
        return ""

    def stop(self) -> None:
        if not self.proc:
            self.error = ""
            return
        try:
            if IS_WINDOWS:
                killer = shutil.which("taskkill") or str(
                    Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "taskkill.exe")
                subprocess.run([killer, "/PID", str(self.proc.pid), "/T", "/F"],
                               capture_output=True, creationflags=CREATE_NO_WINDOW)
            else:
                self.proc.terminate()
                try:
                    self.proc.wait(10)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
        except Exception:
            pass
        self.proc = None
        self.started_at = 0.0
        self.error = ""

    def ready(self) -> bool:
        return "start proxy success" in self._segment().lower()

    def status(self) -> dict[str, Any]:
        data = load()
        exe = client_bin()
        running = self.running()
        if not running and self.started_at and not self.error:
            self.error = self._hint()
        public = ""
        if data.get("server_addr") and data.get("protocol") == "tcp":
            public = f"http://{data['server_addr']}:{data['remote_port']}"
        return {
            "running": running,
            "ready": running and self.ready(),
            "installed": bool(exe),
            "binary": str(exe or ""),
            "config_path": str(toml_path()),
            "server_addr": data.get("server_addr") or "",
            "server_port": data.get("server_port"),
            "remote_port": data.get("remote_port"),
            "protocol": data.get("protocol") or "tcp",
            "token_set": bool(data.get("token")),
            "proxy_name": data.get("proxy_name") or "workbench",
            "local_port": local_port(),
            "public_url": public,
            "uptime": round(time.time() - self.started_at, 1) if self.started_at else 0,
            "error": self.error,
        }


client = FrpClient()


def test_server(addr: str = "", port: int = 0) -> dict[str, Any]:
    """测 VPS 的 frps 端口能不能连上，比看日志猜原因更直接。"""
    data = load()
    addr = (addr or data.get("server_addr") or "").strip()
    port = _clean_port(port or data.get("server_port"), 7000)
    if not addr:
        return {"ok": False, "msg": "还没填 VPS 地址"}
    started = time.time()
    try:
        with socket.create_connection((addr, port), timeout=4):
            return {"ok": True, "latency_ms": int((time.time() - started) * 1000),
                    "msg": f"{addr}:{port} 可连通"}
    except Exception as e:
        return {"ok": False, "latency_ms": int((time.time() - started) * 1000),
                "msg": f"连不上 {addr}:{port}（{type(e).__name__}）。检查地址、安全组和 frps 是否在跑"}


def log_tail(limit: int = 60) -> list[str]:
    if not LOG.exists():
        return []
    try:
        lines = LOG.read_text("utf-8", "replace").splitlines()
    except Exception:
        return []
    return lines[-limit:]
