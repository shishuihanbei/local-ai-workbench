#!/usr/bin/env python3
"""Local AI Workbench 节点代理（单文件，只往外连）。

它做的事只有三件：
1. 带控制台生成的 6 位配对码去注册，等管理员批准后领一个令牌；
2. 每 15 秒把本机 CPU / 内存 / 显卡 / 模型列表上报给控制台；
3. 令牌存本地，下次启动直接复用，不用再配对。

它**不监听任何端口**、不执行任何远程命令、不读写控制台的数据目录。
控制台那边看不到这台机器的文件，只能看到上面这些数字。

用法（在要接入的那台机器上）：

    python workbench_agent.py --controller http://192.168.5.38:9100 \
        --code 123456 --name nas --inference http://127.0.0.1:11434

开了 mTLS 后（端口 9101，证书从控制台节点上下载）：

    python workbench_agent.py --controller https://192.168.5.38:9101 \
        --code 123456 --name nas --ca ca.pem

依赖：只用标准库；装了 psutil 才能看 CPU 占用和内存，装了 nvidia-smi 才能看显卡。
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

VERSION = "0.21.12.0"
DEFAULT_INTERVAL = 15.0
CLAIM_TIMEOUT = 15 * 60

try:  # psutil 是可选依赖：没有也能跑，只是 CPU/内存报 0
    import psutil  # type: ignore
except Exception:  # pragma: no cover - 取决于运行机器
    psutil = None  # type: ignore


class AgentError(RuntimeError):
    pass


def _http(method: str, url: str, payload: dict | None = None, token: str = "",
          timeout: float = 8.0, context: ssl.SSLContext | None = None) -> dict:
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=context) as resp:
            raw = resp.read(65536)
        return json.loads(raw or b"{}")
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read(4096).decode("utf-8", "replace")
        except Exception:
            pass
        detail = body
        try:
            parsed = json.loads(body)
            detail = parsed.get("detail") or parsed.get("message") or body
        except Exception:
            pass
        raise AgentError(f"HTTP {exc.code}: {str(detail)[:200]}") from exc
    except urllib.error.URLError as exc:
        raise AgentError(f"连不上控制台：{exc.reason}") from exc


# ---------------------------------------------------------------- 采集

def _tls_context(ca_file: Path | str, cert_file: Path | str = "",
                 key_file: Path | str = "") -> ssl.SSLContext | None:
    """有 CA 才建 TLS 上下文；http 控制器不需要。"""
    if not ca_file or not Path(ca_file).exists():
        return None
    ctx = ssl.create_default_context(cafile=str(ca_file))
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    if cert_file and key_file and Path(cert_file).exists() and Path(key_file).exists():
        ctx.load_cert_chain(str(cert_file), str(key_file))
    return ctx


def _write_tls(tls_dir: Path, ca_pem: str, cert_pem: str, key_pem: str) -> dict:
    tls_dir.mkdir(parents=True, exist_ok=True)
    ca, cert, key = tls_dir / "ca.pem", tls_dir / "client.pem", tls_dir / "client.key"
    ca.write_text(ca_pem, "ascii")
    cert.write_text(cert_pem, "ascii")
    key.write_text(key_pem, "ascii")
    try:
        key.chmod(0o600)
    except Exception:
        pass
    return {"ca": str(ca), "cert": str(cert), "key": str(key)}

def _cpu_percent() -> float:
    if psutil is None:
        return 0.0
    try:
        return float(psutil.cpu_percent(interval=None))
    except Exception:
        return 0.0


def _ram() -> tuple[float, float]:
    """返回 (已用 MB, 总量 MB)。没有 psutil 时返回 0。"""
    if psutil is None:
        return 0.0, 0.0
    try:
        mem = psutil.virtual_memory()
        return mem.used / 1048576.0, mem.total / 1048576.0
    except Exception:
        return 0.0, 0.0


def _disk() -> tuple[float, float]:
    if psutil is None:
        return 0.0, 0.0
    try:
        usage = psutil.disk_usage(os.path.abspath(os.sep))
        return usage.free / 1048576.0, usage.total / 1048576.0
    except Exception:
        return 0.0, 0.0


def _float_or_none(text: str):
    try:
        return float(str(text).strip())
    except (TypeError, ValueError):
        return None


def _gpu_util_pdh() -> float | None:
    """Windows 系统 GPU 计数器（任务管理器同一来源）。

    老驱动（如 GTX 650 + 456）的 nvidia-smi 不支持 utilization，会返回 [N/A]，
    但 Windows 自己的「GPU 引擎」计数器还能用。纯 ctypes 调 PDH，不装第三方包；
    PdhAddEnglishCounterW 在中文系统上也认英文计数器名。取各个引擎（3D / 解码 /
    拷贝…）里最忙的一个，和任务管理器的整卡利用率口径一致。
    """
    if os.name != "nt":
        return None
    try:
        import ctypes
        import ctypes.wintypes as wt
        import time as _time

        pdh = ctypes.WinDLL("pdh.dll")
        PDH_FMT_DOUBLE = 0x00000200

        class _Val(ctypes.Structure):
            _fields_ = [("CStatus", wt.DWORD), ("doubleValue", ctypes.c_double)]

        class _Item(ctypes.Structure):
            _fields_ = [("szName", wt.LPWSTR), ("FmtValue", _Val)]

        query = wt.HANDLE()
        if pdh.PdhOpenQueryW(None, 0, ctypes.byref(query)) != 0:
            return None
        counter = wt.HANDLE()
        path = r"\GPU Engine(*)\Utilization Percentage"
        if pdh.PdhAddEnglishCounterW(query, path, 0, ctypes.byref(counter)) != 0:
            pdh.PdhCloseQuery(query)
            return None
        try:
            if pdh.PdhCollectQueryData(query) != 0:
                return None
            _time.sleep(0.45)  # 计数器要两次采样才有值，0.45 秒对 15 秒心跳可忽略
            if pdh.PdhCollectQueryData(query) != 0:
                return None
            size = wt.DWORD(0)
            count = wt.DWORD(0)
            pdh.PdhGetFormattedCounterArrayW(counter, PDH_FMT_DOUBLE,
                                             ctypes.byref(size), ctypes.byref(count), None)
            if not size.value:
                return None
            buf = ctypes.create_string_buffer(size.value)
            if pdh.PdhGetFormattedCounterArrayW(counter, PDH_FMT_DOUBLE, ctypes.byref(size),
                                                ctypes.byref(count), buf) != 0:
                return None
            items = ctypes.cast(buf, ctypes.POINTER(_Item))
            engines: dict[str, float] = {}
            for i in range(count.value):
                item = items[i]
                name = item.szName or ""
                if "engtype_" not in name:
                    continue
                engine = name.rsplit("engtype_", 1)[-1]
                value = float(item.FmtValue.doubleValue or 0.0)
                engines[engine] = engines.get(engine, 0.0) + value
            if not engines:
                return None
            return max(0.0, min(100.0, max(engines.values())))
        finally:
            pdh.PdhCloseQuery(query)
    except Exception:
        return None


def _gpus() -> list[dict]:
    """读 nvidia-smi；没有显卡或没有驱动就返回空列表，不报错。

    老卡（例如 GTX 650 + 456 驱动）的 utilization 会返回 `[N/A]`：
    先试 Windows 系统 GPU 计数器，拿到就标成估算来源；拿不到才标「读不到」，
    绝不把「读不到」写成 0%。
    """
    query = "name,utilization.gpu,memory.used,memory.total,temperature.gpu"
    try:
        out = subprocess.run(
            ["nvidia-smi", f"--query-gpu={query}", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
    except Exception:
        return []
    if out.returncode != 0:
        return []
    gpus = []
    for line in (out.stdout or "").splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 5:
            continue
        util = _float_or_none(parts[1])
        gpus.append({
            "name": parts[0][:60],
            "util": util if util is not None else 0.0,
            "util_known": util is not None,
            "util_source": "smi" if util is not None else "none",
            "mem_used": _float_or_none(parts[2]) or 0.0,
            "mem_total": _float_or_none(parts[3]) or 0.0,
            "temp": _float_or_none(parts[4]) or 0.0,
        })
    # 单卡机器（老驱动最常见的形态）用系统计数器补利用率；多卡时分不清是哪个 LUID，
    # 就不硬猜，免得把 A 卡的占用写到 B 卡头上。
    if len(gpus) == 1 and not gpus[0]["util_known"]:
        fallback = _gpu_util_pdh()
        if fallback is not None:
            gpus[0]["util"] = round(fallback, 1)
            gpus[0]["util_known"] = True
            gpus[0]["util_source"] = "pdh"
    return gpus[:8]


def _models(inference: str) -> list[str]:
    if not inference:
        return []
    base = inference.rstrip("/")
    if not base.endswith("/v1"):
        base += "/v1"
    try:
        data = _http("GET", base + "/models", timeout=5)
    except AgentError:
        return []
    rows = data.get("data") if isinstance(data, dict) else None
    names = []
    for row in rows or []:
        name = row.get("id") if isinstance(row, dict) else row
        if name:
            names.append(str(name)[:120])
    return names[:40]


def collect(inference: str, extra_models: list[str]) -> dict:
    ram_used, ram_total = _ram()
    disk_free, disk_total = _disk()
    models = _models(inference) or extra_models
    return {
        "version": VERSION,
        "cpu": _cpu_percent(),
        "ram_used": round(ram_used, 1),
        "ram_total": round(ram_total, 1),
        "disk_free": round(disk_free, 1),
        "disk_total": round(disk_total, 1),
        "gpu": _gpus(),
        "uptime": time.time() - _boot_time(),
        "os": f"{platform.system()} {platform.release()}".strip(),
        "host": socket.gethostname()[:80],
        "models": models,
    }


def _boot_time() -> float:
    if psutil is not None:
        try:
            return float(psutil.boot_time())
        except Exception:
            pass
    return time.time()


# ---------------------------------------------------------------- 令牌

def load_token(path: Path) -> dict:
    try:
        data = json.loads(path.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_token(path: Path, controller: str, node_id: int, token: str,
               ca: str = "", cert: str = "", key: str = "") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "controller": controller, "node_id": node_id, "token": token,
        "saved_at": time.time(),
    }
    if ca:
        data.update({"ca": ca, "cert": cert, "key": key})
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    if os.name != "nt":
        try:
            path.chmod(0o600)
        except Exception:
            pass


# ---------------------------------------------------------------- 配对

def pair(controller: str, code: str, name: str, inference: str,
         extra_models: list[str], timeout: float = CLAIM_TIMEOUT,
         context: ssl.SSLContext | None = None) -> dict:
    payload = {
        "code": code, "name": name, "inference": inference,
        "version": VERSION, "models": extra_models,
        "host": socket.gethostname(), "os": platform.platform(),
    }
    print(f"[agent] 向 {controller} 注册，机器名 {name} …")
    result = _http("POST", controller + "/api/cluster/agent/register", payload, timeout=10,
                   context=context)
    claim = result.get("claim") or ""
    node_id = int(result.get("node_id") or 0)
    if not claim:
        raise AgentError("控制台没有返回领令牌用的 claim")
    print(f"[agent] 已提交（节点 #{node_id}），等管理员在控制台点批准 …")
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(3)
        data = _http("GET", f"{controller}/api/cluster/agent/claim/{claim}", timeout=10,
                     context=context)
        status = data.get("status")
        if status == "approved":
            print("[agent] 已批准，拿到令牌")
            return {"node_id": int(data.get("node_id") or node_id),
                    "token": str(data.get("token") or ""),
                    "ca_pem": str(data.get("ca_pem") or ""),
                    "cert_pem": str(data.get("cert_pem") or ""),
                    "key_pem": str(data.get("key_pem") or "")}
        if status in ("unknown", "error", "claimed"):
            raise AgentError(str(data.get("message") or "配对失败"))
        print("[agent] 还没批准，3 秒后再问 …")
    raise AgentError("等批准超时（15 分钟），请在控制台重新生成配对码")


# ---------------------------------------------------------------- 主循环

def run(args: argparse.Namespace) -> int:
    controller = args.controller.rstrip("/")
    token_file = Path(args.token_file).expanduser() if args.token_file else (
        Path(__file__).resolve().parent / "agent-token.json")
    tls_dir = Path(args.tls_dir).expanduser() if args.tls_dir else token_file.parent / "agent-tls"
    saved = load_token(token_file)
    node_id = int(saved.get("node_id") or 0)
    token = str(saved.get("token") or "")
    ca_file = Path(args.ca).expanduser() if args.ca else Path(saved.get("ca") or tls_dir / "ca.pem")
    cert_file = Path(saved.get("cert") or tls_dir / "client.pem")
    key_file = Path(saved.get("key") or tls_dir / "client.key")

    if token and saved.get("controller") and saved["controller"].rstrip("/") != controller:
        print("[agent] 令牌文件是别的控制台签发的，忽略")
        token = ""

    context = _tls_context(ca_file, cert_file, key_file) if controller.startswith("https://") else None
    if controller.startswith("https://") and context is None:
        print(f"[agent] https 控制台需要先拿到 CA：把 ca.pem 放到 {ca_file}，或用 --ca 指定")
        return 2

    if not token:
        if not args.code:
            print("[agent] 第一次运行需要 --code（控制台「算力」页生成配对码）")
            return 2
        got = pair(controller, args.code, args.name, args.inference, args.models,
                   context=context)
        token, node_id = got["token"], got["node_id"]
        if not token:
            print("[agent] 配对成功但没拿到令牌，请重试")
            return 2
        tls_files = {}
        if got.get("ca_pem") and got.get("cert_pem") and got.get("key_pem"):
            tls_files = _write_tls(tls_dir, got["ca_pem"], got["cert_pem"], got["key_pem"])
            cert_file = Path(tls_files["cert"])
            key_file = Path(tls_files["key"])
            context = _tls_context(ca_file, cert_file, key_file)
            print(f"[agent] 已保存节点证书到 {tls_dir}")
        save_token(token_file, controller, node_id, token,
                   ca=str(tls_files.get("ca") or ""),
                   cert=str(tls_files.get("cert") or ""),
                   key=str(tls_files.get("key") or ""))
        print(f"[agent] 令牌已保存到 {token_file}")

    extra = [m.strip() for m in (args.models or []) if m.strip()]
    interval = max(5.0, float(args.interval or DEFAULT_INTERVAL))
    if psutil is not None:
        _cpu_percent()  # 第一次调用只是打点，否则首帧恒为 0

    print(f"[agent] 节点 #{node_id} 开始上报，间隔 {interval:g} 秒；Ctrl+C 退出")
    failures = 0
    while True:
        payload = collect(args.inference, extra)
        try:
            result = _http("POST", controller + "/api/cluster/agent/heartbeat",
                           payload, token=token, timeout=10, context=context)
            failures = 0
            if result.get("maintenance"):
                print("[agent] 控制台把本机标成了维护中，暂不接活（仍在心跳）")
        except AgentError as exc:
            failures += 1
            print(f"[agent] 上报失败（第 {failures} 次）：{exc}")
            text = str(exc)
            if "证书" in text:
                print(f"[agent] 证书被拒：去控制台节点上重新下载证书，解压到 {tls_dir} 后重启")
                if failures >= 20:
                    return 5
            elif "401" in text or "令牌无效" in text:
                print("[agent] 令牌失效，删掉令牌文件后重新配对")
                try:
                    token_file.unlink()
                except Exception:
                    pass
                return 3
            elif failures >= 20:
                print("[agent] 连续失败 20 次，先退出；检查控制台地址和网络")
                return 4
        if args.once:
            return 0
        time.sleep(interval)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Local AI Workbench 节点代理")
    parser.add_argument("--controller", required=True, help="控制台地址，例如 http://192.168.5.38:9100")
    parser.add_argument("--code", default="", help="控制台生成的一次性配对码（第一次需要）")
    parser.add_argument("--name", default=socket.gethostname(), help="节点显示名")
    parser.add_argument("--inference", default="http://127.0.0.1:11434",
                        help="本机推理服务地址，用来读模型列表")
    parser.add_argument("--models", nargs="*", default=[],
                        help="推理服务连不上时手工指定模型名")
    parser.add_argument("--interval", type=float, default=DEFAULT_INTERVAL)
    parser.add_argument("--token-file", default="", help="令牌保存路径，默认脚本同目录")
    parser.add_argument("--tls-dir", default="",
                        help="mTLS 证书目录，默认令牌文件旁的 agent-tls")
    parser.add_argument("--ca", default="",
                        help="控制台 CA 证书路径；https 控制器第一次配对时需要")
    parser.add_argument("--once", action="store_true", help="只上报一次就退出（自检用）")
    parser.add_argument("--version", action="version", version=VERSION)
    args = parser.parse_args(argv)
    try:
        return run(args)
    except KeyboardInterrupt:
        print("\n[agent] 已退出")
        return 0
    except AgentError as exc:
        print(f"[agent] {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())



