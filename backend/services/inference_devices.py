"""设备身份与显存探测。

目标只有一个：让上层拿到一份"哪块卡、什么类型、能分到多少预算"的稳定结果，
不再靠显卡名字里有没有 "RX" / "Arc" 去猜。

三条硬规则：
1. 厂商优先看 vendor_id，名字只作兜底；判断不了就标 unknown，不许猜。
2. 探针不可用时保留已有的名字/显存，confidence 降为 estimate，绝不抛异常。
3. 软件渲染器（Microsoft Basic Render Driver）不算显卡。

Windows 走 dxgi_probe.ps1（WDDM 预算），Linux 走 vulkaninfo，mac 复用
hardware._mac_gpus()，显存账留 unknown。
"""
from __future__ import annotations

import json
import platform
import subprocess
import time
from pathlib import Path
from typing import Any

from ..config import CREATE_NO_WINDOW, IS_WINDOWS
from . import hardware
from .proc_text import decode_console

# PCI vendor id → 厂商。DXGI 的 VendorId 与 PCI 一致。
VENDOR_BY_ID = {
    0x10DE: "nvidia",   # 4318
    0x1002: "amd",      # 4098
    0x8086: "intel",    # 32902
    0x1414: "microsoft",
    0x106B: "apple",
}
VENDOR_ALIAS = {"amd": "amd", "ati": "amd", "advanced micro devices": "amd"}

SOFTWARE_VENDORS = {"microsoft"}

# 名字兜底：只在 vendor_id 缺失时使用
_NAME_HINTS = (
    ("nvidia", ("nvidia", "geforce", "quadro", "rtx", "gtx", "tesla")),
    ("amd", ("amd", "radeon", "ati ")),
    ("intel", ("intel", "iris", "uhd", "hd graphics", "arc")),
    ("apple", ("apple",)),
)

PROBE_NAME = "dxgi_probe.ps1"
PROBE_TIMEOUT = 12.0

_CACHE: tuple[float, dict] = (0.0, {})
_CACHE_TTL = 30.0


# ------------------------------------------------------------------ 归一化
def vendor_from_id(vendor_id: Any) -> str:
    try:
        return VENDOR_BY_ID.get(int(vendor_id), "")
    except (TypeError, ValueError):
        return ""


def vendor_from_name(name: str) -> str:
    low = (name or "").lower()
    for vendor, keys in _NAME_HINTS:
        if any(k in low for k in keys):
            return vendor
    for alias, vendor in VENDOR_ALIAS.items():
        if alias in low:
            return vendor
    return ""


def device_kind(name: str, vendor: str, dedicated_mb: int, shared_mb: int,
                integrated_hint: bool | None = None) -> str:
    """integrated / discrete / unknown。

    优先用证据组合：专用显存为 0 且共享显存明显更大 → 核显；
    专用显存充足 → 独显；证据互相矛盾 → unknown（宁可保守，也不要选错卡）。
    """
    if integrated_hint is True and dedicated_mb <= 0:
        return "integrated"
    if dedicated_mb > 0 and shared_mb > 0:
        # 核显的"专用显存"只是固件 carve-out（通常 ≤2GB），远小于共享内存；
        # 门槛按 8 倍卡住，避免把 2GB 入门独显也当成核显。
        if dedicated_mb < 4096 and dedicated_mb * 8 < shared_mb and vendor in ("intel", "amd"):
            return "integrated"
        if dedicated_mb >= 512:
            return "discrete"
    if dedicated_mb >= 512:
        return "discrete"
    if dedicated_mb <= 0 and shared_mb > 0:
        if vendor in ("intel", "amd", "apple"):
            return "integrated"
        return "unknown"
    if integrated_hint is False:
        return "discrete"
    return "unknown"


def _capabilities(vendor: str, kind: str, unified: bool = False) -> dict[str, Any]:
    """能力标注，不是"已验证可用"；真正验证在层数规划与启动 smoke test 里。"""
    if unified:
        # Apple 统一内存：只有 Metal，没有独立显存可谈
        return {"cuda": False, "vulkan": False, "sycl": False, "metal": True}
    return {
        "cuda": vendor == "nvidia" and kind != "unknown",
        "vulkan": vendor in ("nvidia", "amd", "intel") and kind != "unknown",
        "sycl": vendor == "intel",
        "metal": vendor == "apple" or platform.system().lower() == "darwin",
    }


# ------------------------------------------------------------------ DXGI
def probe_path() -> Path:
    # 跟着本模块走，源码运行和部署目录（workbench/backend/services/）都能找到
    return Path(__file__).resolve().parent / PROBE_NAME


def run_dxgi_probe(timeout: float = PROBE_TIMEOUT) -> dict[str, Any]:
    """调用 PowerShell 探针。任何失败都返回结构化 unavailable，不抛异常。"""
    path = probe_path()
    if not IS_WINDOWS:
        return {"telemetry": "unavailable", "adapters": [], "error": "windows only"}
    if not path.exists():
        return {"telemetry": "unavailable", "adapters": [], "error": "probe missing"}

    cmd = [
        "powershell.exe", "-NoProfile", "-NonInteractive",
        "-ExecutionPolicy", "Bypass", "-File", str(path),
    ]
    try:
        done = subprocess.run(
            cmd, capture_output=True, timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        return {"telemetry": "unavailable", "adapters": [], "error": "probe timeout"}
    except Exception as exc:  # 权限、路径、被策略拦
        return {"telemetry": "unavailable", "adapters": [], "error": str(exc)[:200]}

    # 探针的输出和报错都可能带中文，按字节收再稳妥解码（UTF-8 模式按 text=True 会炸）
    text = decode_console(done.stdout).strip()
    if not text:
        return {"telemetry": "unavailable", "adapters": [],
                "error": (decode_console(done.stderr) or "empty output").strip()[:200]}
    try:
        data = json.loads(text.splitlines()[-1])
    except (ValueError, IndexError):
        return {"telemetry": "unavailable", "adapters": [], "error": "bad json"}
    if not isinstance(data, dict) or "adapters" not in data:
        return {"telemetry": "unavailable", "adapters": [], "error": "bad shape"}
    if data.get("telemetry") == "unavailable":
        return {"telemetry": "unavailable", "adapters": [],
                "error": str(data.get("error") or "")[:200]}
    return {"telemetry": "dxgi", "adapters": list(data.get("adapters") or []), "error": ""}


# ------------------------------------------------------------------ 组装
def _from_dxgi(adapters: list[dict[str, Any]], profile: dict[str, Any]) -> list[dict[str, Any]]:
    hints = {str(g.get("name") or "").strip().lower(): bool(g.get("integrated"))
             for g in (profile.get("gpus") or [])}
    out: list[dict[str, Any]] = []
    for item in adapters:
        if item.get("software"):
            continue
        name = str(item.get("name") or "").strip() or "未知显卡"
        vendor = vendor_from_id(item.get("vendor_id")) or vendor_from_name(name) or "unknown"
        if vendor in SOFTWARE_VENDORS:
            continue
        dedicated = int(item.get("dedicated_video_mb") or 0)
        shared = int(item.get("shared_system_mb") or 0)
        kind = device_kind(name, vendor, dedicated, shared, hints.get(name.lower()))
        out.append({
            "name": name,
            "vendor": vendor,
            "kind": kind,
            "luid": str(item.get("luid") or ""),
            "raw_index": int(item.get("index") or 0),
            "software": False,
            "memory": {
                "dedicated_mb": dedicated,
                "shared_mb": shared,
                "local_budget_mb": int(item.get("local_budget_mb") or 0),
                "local_used_mb": int(item.get("local_used_mb") or 0),
                "non_local_budget_mb": int(item.get("non_local_budget_mb") or 0),
                "non_local_used_mb": int(item.get("non_local_used_mb") or 0),
                "source": "dxgi",
                "confidence": str(item.get("confidence") or "measured"),
            },
        })
    return out


def _from_profile(profile: dict[str, Any], source: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for idx, g in enumerate(profile.get("gpus") or []):
        name = str(g.get("name") or "未知显卡").strip()
        vendor = vendor_from_name(name) or "unknown"
        dedicated = int(g.get("vram_mb") or 0)
        shared = 0
        unified = bool(g.get("unified"))
        if unified:
            # 统一内存：vram_mb 在这里是「可给 GPU 用的那部分内存」，不是独立显存
            shared = int(float(profile.get("ram_total_gb") or 0) * 1024)
            kind = "unified"
        else:
            kind = "integrated" if g.get("integrated") else (
                "discrete" if dedicated >= 512 else "unknown")
        out.append({
            "name": name,
            "vendor": vendor,
            "kind": kind,
            "luid": "",
            "raw_index": idx,
            "software": False,
            "unified": unified,
            "memory": {
                "dedicated_mb": 0 if unified else dedicated,
                "shared_mb": shared,
                "local_budget_mb": dedicated,
                "local_used_mb": int(g.get("used_mb") or 0),
                "non_local_budget_mb": shared if unified else 0,
                "non_local_used_mb": 0,
                "source": source,
                "confidence": "estimate",
            },
        })
    return out


def _linux_vulkan() -> list[dict[str, Any]]:
    """vulkaninfo 能给出设备名和类型；没有工具就返回空，由上层降级。"""
    try:
        done = subprocess.run(["vulkaninfo", "--summary"], capture_output=True,
                              timeout=10)
    except Exception:
        return []
    text = decode_console(done.stdout) + decode_console(done.stderr)
    devices: list[dict[str, Any]] = []
    name, kind = "", "unknown"
    for line in text.splitlines():
        low = line.strip().lower()
        if low.startswith("devicename"):
            name = line.split("=", 1)[-1].strip()
        elif low.startswith("devicetype"):
            kind = "integrated" if "integrated" in low else (
                "discrete" if "discrete" in low else "unknown")
        if name and low.startswith("devicetype"):
            vendor = vendor_from_name(name) or "unknown"
            devices.append({
                "name": name, "vendor": vendor, "kind": kind, "luid": "",
                "raw_index": len(devices), "software": False,
                "memory": {"dedicated_mb": 0, "shared_mb": 0, "local_budget_mb": 0,
                           "local_used_mb": 0, "non_local_budget_mb": 0,
                           "non_local_used_mb": 0, "source": "vulkaninfo",
                           "confidence": "estimate"},
            })
            name, kind = "", "unknown"
    return devices


def scan(profile: dict[str, Any] | None = None, ttl: float = _CACHE_TTL) -> dict[str, Any]:
    """设备清单（带缓存）。不抛异常，最差也返回 telemetry=unavailable。"""
    global _CACHE
    now = time.time()
    if _CACHE[1] and now - _CACHE[0] <= ttl:
        return dict(_CACHE[1])

    prof = profile if profile is not None else hardware.profile()
    telemetry = "unavailable"
    devices: list[dict[str, Any]] = []
    error = ""

    if IS_WINDOWS:
        probe = run_dxgi_probe()
        if probe.get("telemetry") == "dxgi" and probe.get("adapters"):
            devices = _from_dxgi(probe["adapters"], prof)
            telemetry = "dxgi"
        else:
            error = str(probe.get("error") or "")
            devices = _from_profile(prof, "registry")
            if devices:
                telemetry = "registry"
    elif platform.system().lower() == "darwin":
        devices = _from_profile(prof, "system-profiler")
        if not devices and platform.machine().lower() in ("arm64", "aarch64"):
            # 无头/远程登录时 system_profiler 可能不给显卡，Apple Silicon 仍有一块统一内存
            ram = float(prof.get("ram_total_gb") or 0)
            devices = _from_profile({
                "ram_total_gb": ram,
                "gpus": [{"name": "Apple Silicon（统一内存）",
                          "vram_mb": int(ram * 0.6 * 1024), "unified": True,
                          "vendor": "apple", "integrated": False}],
            }, "ram-estimate")
        telemetry = "system-profiler" if devices else "unavailable"
    else:
        devices = _linux_vulkan()
        telemetry = "vulkaninfo" if devices else "unavailable"

    # 稳定 id：独显优先，其次统一内存，再核显，最后未知；再按 LUID/索引排一次，保证多次扫描顺序一致
    order = {"discrete": 0, "unified": 1, "integrated": 2, "unknown": 3}
    devices.sort(key=lambda d: (order.get(d["kind"], 4), d.get("luid") or "",
                                d.get("raw_index", 0)))
    for idx, dev in enumerate(devices):
        dev["id"] = f"gpu{idx}"
        dev["backends"] = _capabilities(dev["vendor"], dev["kind"], bool(dev.get("unified")))
        # 预算缺失时退化到容量，仍标 estimate
        mem = dev["memory"]
        if not mem.get("local_budget_mb") and mem.get("dedicated_mb"):
            mem["local_budget_mb"] = mem["dedicated_mb"]
        if not mem.get("non_local_budget_mb") and mem.get("shared_mb"):
            mem["non_local_budget_mb"] = mem["shared_mb"]

    result = {
        "telemetry": telemetry,
        "devices": devices,
        "error": error,
        "warnings": [] if telemetry in ("dxgi", "vulkaninfo", "system-profiler") else
                    ["显存预算读不到，界面按估算显示"],
        "ts": int(now),
    }
    _CACHE = (now, result)
    return dict(result)


def invalidate() -> None:
    global _CACHE
    _CACHE = (0.0, {})


def pick(devices: list[dict[str, Any]], preferred: str = "") -> dict[str, Any] | None:
    """选设备：指定 id 优先；否则独显 > 统一内存 > 核显 > unknown，同档取预算大的。"""
    if preferred:
        for dev in devices:
            if dev.get("id") == preferred:
                return dev
    if not devices:
        return None
    order = {"discrete": 0, "unified": 1, "integrated": 2, "unknown": 3}
    return sorted(devices, key=lambda d: (
        order.get(d["kind"], 4),
        -int((d.get("memory") or {}).get("local_budget_mb") or 0),
    ))[0]


def public(devices: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """给前端/接口用的精简结构：保留判断依据，不带内部缓存字段。"""
    out = []
    for dev in devices:
        mem = dict(dev.get("memory") or {})
        out.append({
            "id": dev.get("id"), "name": dev.get("name"), "vendor": dev.get("vendor"),
            "kind": dev.get("kind"), "luid": dev.get("luid"),
            "unified": bool(dev.get("unified")),
            "backends": dict(dev.get("backends") or {}),
            "memory": mem,
        })
    return out
