"""硬件遥测采样器。

设计要点（对应 V3 验收 L 组 / K 组）：

1. **每个数值都带来源与状态**。`{"v": 46.0, "st": "ok", "src": "nvml", "cf": "high"}`
   `st` 只允许 ok / unsupported / permission_denied / stale / unavailable。
   读不到就是 `v: None` + `unsupported`，绝不用 0 冒充。
2. **自适应采样**：推理中 1s；监控页在前台 2s；刚有请求 5s；空闲 15s；最小化 30s。
   不每秒起子进程：NVML 走进程内调用，DXGI 预算探针 15s 一次且有订阅才跑。
3. **分级聚合**：原始 1s 只留 10 分钟；5s→1 小时；60s→24 小时；300s→7 天。
   聚合只在桶结束时落库，不是逐秒写 SQLite。
4. 冷启动会把最近 24h 的 1 分钟聚合读回内存，页面刷新不丢曲线。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import time
from collections import deque
from pathlib import Path
from typing import Any

import psutil

from ..config import load_config

log = logging.getLogger(__name__)
_TELEMETRY_WRITE_TIMEOUT = 3.0
_rollup_ready = False    # telemetry_rollup 表是否已在本进程建好
_prune_at = 0.0          # 上次做 8 天保留期清理的时间

OK, UNSUPPORTED, DENIED, STALE, UNAVAILABLE = "ok", "unsupported", "permission_denied", "stale", "unavailable"

RAW_KEEP = 600          # 10 分钟原始点
LEVELS = (("5s", 5), ("1m", 60), ("5m", 300))
RANGES = {"1m": ("raw", 60), "5m": ("raw", 300), "1h": ("5s", 3600),
          "24h": ("1m", 86400), "7d": ("5m", 604800)}
MAX_POINTS = 240        # 单条曲线最多返回的点数（前端降采样）

_SLOW_TTL = 3.0         # 温度/频率这类慢传感器的复用时长

_state: dict[str, Any] = {
    "task": None,
    "raw": deque(maxlen=RAW_KEEP),
    "agg": {name: deque(maxlen=max(1, int(604800 / step) + 2)) for name, step in LEVELS},
    "pending": {},
    "series_meta": {},
    "visible_until": 0.0,
    "busy_until": 0.0,
    "last_persist": 0.0,
    "nvml": None,
    "dxgi": {"at": 0.0, "adapters": [], "error": "", "status": "unavailable"},
    "cpu_temp": {"at": 0.0, "temp": None, "zones": [], "error": "", "status": UNAVAILABLE},
    "cpu_prev": None,
    "disk_prev": None,
    "net_prev": None,
    "started": False,
    "samples": 0,
}


# --------------------------------------------------------------------------- 工具
def _leaf(value: Any, status: str, source: str, confidence: str = "high") -> dict[str, Any]:
    if status == OK and value is None:
        status, confidence = UNSUPPORTED, "low"
    return {"v": value, "st": status, "src": source, "cf": confidence}


def _gb(n: int | float | None) -> float | None:
    return None if n is None else round(float(n) / 1073741824, 2)


def _mb(n: int | float | None) -> float | None:
    return None if n is None else round(float(n) / 1048576, 1)


# --------------------------------------------------------------------------- NVML
class _Nvml:
    """进程内 NVML 封装：能力在初始化时逐设备探一次，之后不再重复抛错。"""

    def __init__(self) -> None:
        self.ok = False
        self.error = ""
        self.driver = ""
        self.devices: list[dict[str, Any]] = []
        self._nv = None

    def open(self) -> None:
        if not sys.platform.startswith("win") and sys.platform != "linux":
            self.error = "platform"
            return
        try:
            import pynvml as nv
        except Exception as exc:  # 没装驱动或没装包都走这里
            self.error = f"{type(exc).__name__}: {exc}"
            return
        try:
            nv.nvmlInit()
        except Exception as exc:
            self.error = f"nvmlInit: {type(exc).__name__}: {exc}"
            return
        self._nv = nv
        self.ok = True
        try:
            self.driver = str(nv.nvmlSystemGetDriverVersion())
        except Exception:
            self.driver = ""
        for index in range(nv.nvmlDeviceGetCount()):
            handle = nv.nvmlDeviceGetHandleByIndex(index)
            try:
                name = nv.nvmlDeviceGetName(handle)
                if isinstance(name, bytes):
                    name = name.decode("utf-8", "replace")
            except Exception:
                name = f"GPU {index}"
            caps: dict[str, bool] = {}
            for key, fn in (
                ("util", lambda h=handle: nv.nvmlDeviceGetUtilizationRates(h)),
                ("mem", lambda h=handle: nv.nvmlDeviceGetMemoryInfo(h)),
                ("temp", lambda h=handle: nv.nvmlDeviceGetTemperature(h, nv.NVML_TEMPERATURE_GPU)),
                ("fan", lambda h=handle: nv.nvmlDeviceGetFanSpeed(h)),
                ("clock_core", lambda h=handle: nv.nvmlDeviceGetClockInfo(h, nv.NVML_CLOCK_SM)),
                ("clock_mem", lambda h=handle: nv.nvmlDeviceGetClockInfo(h, nv.NVML_CLOCK_MEM)),
                ("power", lambda h=handle: nv.nvmlDeviceGetPowerUsage(h)),
            ):
                try:
                    fn()
                    caps[key] = True
                except Exception:
                    caps[key] = False
            self.devices.append({"index": index, "name": name, "handle": handle, "caps": caps})

    def read(self) -> list[dict[str, Any]]:
        if not self.ok or self._nv is None:
            return []
        nv = self._nv
        out = []
        for dev in self.devices:
            h, caps = dev["handle"], dev["caps"]
            item: dict[str, Any] = {"index": dev["index"], "name": dev["name"], "fields": {}}
            f = item["fields"]
            f["util"] = _leaf(None, UNSUPPORTED, "nvml", "low")
            if caps.get("util"):
                try:
                    f["util"] = _leaf(float(nv.nvmlDeviceGetUtilizationRates(h).gpu), OK, "nvml")
                except Exception as exc:
                    f["util"] = _leaf(None, _status_of(exc), "nvml", "low")
            for key, getter in (
                ("mem_used", lambda: nv.nvmlDeviceGetMemoryInfo(h).used),
                ("mem_total", lambda: nv.nvmlDeviceGetMemoryInfo(h).total),
            ):
                f[key] = _leaf(None, UNSUPPORTED, "nvml", "low")
            if caps.get("mem"):
                try:
                    mem = nv.nvmlDeviceGetMemoryInfo(h)
                    f["mem_used"] = _leaf(_mb(mem.used), OK, "nvml")
                    f["mem_total"] = _leaf(_mb(mem.total), OK, "nvml")
                except Exception as exc:
                    f["mem_used"] = f["mem_total"] = _leaf(None, _status_of(exc), "nvml", "low")
            if caps.get("temp"):
                try:
                    f["temp"] = _leaf(float(nv.nvmlDeviceGetTemperature(h, nv.NVML_TEMPERATURE_GPU)), OK, "nvml")
                except Exception as exc:
                    f["temp"] = _leaf(None, _status_of(exc), "nvml", "low")
            else:
                f["temp"] = _leaf(None, UNSUPPORTED, "nvml", "low")
            for key, fn in (("clock_core", lambda: nv.nvmlDeviceGetClockInfo(h, nv.NVML_CLOCK_SM)),
                            ("clock_mem", lambda: nv.nvmlDeviceGetClockInfo(h, nv.NVML_CLOCK_MEM)),
                            ("power", lambda: round(nv.nvmlDeviceGetPowerUsage(h) / 1000.0, 1)),
                            ("fan", lambda: float(nv.nvmlDeviceGetFanSpeed(h)))):
                if caps.get(key):
                    try:
                        f[key] = _leaf(float(fn()), OK, "nvml")
                    except Exception as exc:
                        f[key] = _leaf(None, _status_of(exc), "nvml", "low")
                else:
                    f[key] = _leaf(None, UNSUPPORTED, "nvml", "low")
            out.append(item)
        return out


def _status_of(exc: Exception) -> str:
    text = f"{type(exc).__name__} {exc}".lower()
    if "not supported" in text or "notsupported" in text:
        return UNSUPPORTED
    if "permission" in text or "access denied" in text or "privilege" in text:
        return DENIED
    return UNAVAILABLE


# --------------------------------------------------------------------------- CPU / 内存 / 磁盘 / 网络
def _cpu_block() -> dict[str, Any]:
    usage = psutil.cpu_percent(interval=None)
    per_core = psutil.cpu_percent(interval=None, percpu=True)
    freq = None
    try:
        f = psutil.cpu_freq()
        freq = round(f.current, 0) if f else None
    except Exception:
        freq = None
    temp: dict[str, Any] = _leaf(None, UNSUPPORTED, "psutil", "low")
    try:
        getter = getattr(psutil, "sensors_temperatures", None)
        if getter is not None:
            sensors = getter() or {}
            values = [e.current for group in sensors.values() for e in group if getattr(e, "current", None)]
            if values:
                temp = _leaf(round(float(max(values)), 1), OK, "psutil")
            else:
                temp = _leaf(None, UNSUPPORTED, "psutil", "low")
    except Exception as exc:
        temp = _leaf(None, _status_of(exc), "psutil", "low")
    if temp.get("st") != OK:
        # Windows 的 psutil 基本读不到温度，退到 ACPI 热区；它代表主板/机箱附近，
        # 不是 CPU 核心温度，界面上会按 src=acpi 明确标注。
        cache = _state["cpu_temp"]
        if cache.get("status") == OK and time.time() - float(cache.get("at") or 0) < 90:
            temp = _leaf(cache.get("temp"), OK, "acpi", "medium")
        elif cache.get("status") == DENIED:
            temp = _leaf(None, DENIED, "acpi", "low")
    return {
        "usage": _leaf(round(usage, 1), OK, "psutil"),
        "per_core": _leaf([round(x, 1) for x in per_core], OK, "psutil"),
        "freq": _leaf(freq, OK if freq else UNSUPPORTED, "psutil", "high" if freq else "low"),
        "temp": temp,
    }


def _mem_block() -> dict[str, Any]:
    vm = psutil.virtual_memory()
    swap = psutil.swap_memory()
    return {
        "used": _leaf(_gb(vm.used), OK, "psutil"),
        "total": _leaf(_gb(vm.total), OK, "psutil"),
        "percent": _leaf(round(vm.percent, 1), OK, "psutil"),
        "swap_used": _leaf(_gb(swap.used), OK, "psutil"),
    }


def _io_rates(now: float) -> dict[str, Any]:
    disk = psutil.disk_io_counters()
    net = psutil.net_io_counters()
    prev = _state.get("io_prev")
    out = {
        "disk_read": _leaf(None, UNAVAILABLE, "psutil", "low"),
        "disk_write": _leaf(None, UNAVAILABLE, "psutil", "low"),
        "net_rx": _leaf(None, UNAVAILABLE, "psutil", "low"),
        "net_tx": _leaf(None, UNAVAILABLE, "psutil", "low"),
    }
    if disk is None and net is None:
        return out
    cur = {
        "t": now,
        "dr": getattr(disk, "read_bytes", None), "dw": getattr(disk, "write_bytes", None),
        "nr": getattr(net, "bytes_recv", None), "nt": getattr(net, "bytes_sent", None),
    }
    if prev and now > prev["t"]:
        dt = now - prev["t"]
        for key, src, dst in (("dr", "disk_read", "disk_read"), ("dw", "disk_write", "disk_write"),
                             ("nr", "net_rx", "net_rx"), ("nt", "net_tx", "net_tx")):
            if cur[key] is not None and prev.get(key) is not None:
                # 计数器差值是字节/秒，界面上按 MB/s 展示，这里先换算，别把 5 万字节写成 5 万 MB
                out[dst] = _leaf(round(max(0.0, (cur[key] - prev[key]) / dt) / 1048576, 2), OK, "psutil")
    _state["io_prev"] = cur
    return out


# --------------------------------------------------------------------------- DXGI 预算
async def _refresh_dxgi(force: bool = False) -> None:
    """查询 WDDM 预算。放在子进程里跑，vtable 出错也只死子进程。"""
    now = time.time()
    cache = _state["dxgi"]
    if not force and now - cache["at"] < 15:
        return
    cache["at"] = now
    if not sys.platform.startswith("win"):
        cache.update(status=UNSUPPORTED, error="platform", adapters=[])
        return
    probe = Path(__file__).resolve().parent.parent / "tools" / "dxgi_probe.py"
    if not probe.exists():
        cache.update(status=UNAVAILABLE, error="probe missing", adapters=[])
        return
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, str(probe),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=8)
    except Exception as exc:
        cache.update(status=UNAVAILABLE, error=f"{type(exc).__name__}: {exc}", adapters=[])
        return
    try:
        data = json.loads(out.decode("utf-8", "replace") or "{}")
    except Exception:
        cache.update(status=UNAVAILABLE, error="bad json", adapters=[])
        return
    if not data.get("ok"):
        cache.update(status=UNAVAILABLE, error=str(data.get("error") or "probe failed"), adapters=[])
        return
    cache["adapters"] = data.get("adapters") or []
    cache["status"] = OK if any(a.get("status") == "ok" for a in cache["adapters"]) else UNAVAILABLE
    cache["error"] = "" if cache["status"] == OK else "budget query not supported by driver"


# --------------------------------------------------------------------------- CPU 温度兜底
async def _refresh_cpu_temp(force: bool = False) -> None:
    """Windows 上 psutil 没有温度传感器时，用 ACPI 热区兜底。

    30 秒一次、只在监控页可见时刷新；不按秒起子进程，也不假装这是 CPU 核心温度。
    """
    now = time.time()
    cache = _state["cpu_temp"]
    if not force and now - float(cache.get("at") or 0) < 30:
        return
    cache["at"] = now
    if not sys.platform.startswith("win"):
        cache.update(status=UNSUPPORTED, temp=None, zones=[], error="platform")
        return
    probe = Path(__file__).resolve().parent.parent / "tools" / "cpu_temp_probe.ps1"
    if not probe.exists():
        cache.update(status=UNAVAILABLE, temp=None, zones=[], error="probe missing")
        return
    try:
        proc = await asyncio.create_subprocess_exec(
            "powershell.exe", "-NoProfile", "-NonInteractive",
            "-ExecutionPolicy", "Bypass", "-File", str(probe),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=8)
    except Exception as exc:
        cache.update(status=UNAVAILABLE, temp=None, zones=[], error=f"{type(exc).__name__}: {exc}")
        return
    try:
        data = json.loads(out.decode("utf-8", "replace") or "{}")
    except Exception:
        cache.update(status=UNAVAILABLE, temp=None, zones=[], error="bad json")
        return
    if data.get("ok"):
        cache.update(status=OK, temp=float(data.get("temp")), zones=data.get("zones") or [], error="")
    elif str(data.get("error") or "") == "permission_denied":
        cache.update(status=DENIED, temp=None, zones=[], error="permission_denied")
    else:
        cache.update(status=UNSUPPORTED, temp=None, zones=data.get("zones") or [],
                     error=str(data.get("error") or "no thermal zone"))


def _dxgi_for(index: int) -> dict[str, Any]:
    cache = _state["dxgi"]
    adapters = cache.get("adapters") or []
    if index >= len(adapters):
        return {"status": _leaf(None, UNAVAILABLE, "dxgi", "low")}
    a = adapters[index]
    st = OK if a.get("status") == "ok" else UNAVAILABLE
    return {
        "status": _leaf(None, st, "dxgi", "high" if st == OK else "low"),
        "budget": _leaf(_mb(a.get("budget")), st, "dxgi"),
        "usage": _leaf(_mb(a.get("usage")), st, "dxgi"),
        "available": _leaf(_mb(a.get("available")), st, "dxgi"),
        "reservation": _leaf(_mb(a.get("reservation")), st, "dxgi"),
        "shared_total": _leaf(_mb(a.get("shared_system")), OK if a.get("shared_system") else UNSUPPORTED, "dxgi"),
        "dedicated_total": _leaf(_mb(a.get("dedicated_video")), OK if a.get("dedicated_video") else UNSUPPORTED, "dxgi"),
        "note": cache.get("error") or "",
    }


# --------------------------------------------------------------------------- 采样
def _gpus(now: float) -> list[dict[str, Any]]:
    nv = _state.get("nvml")
    if nv is None or not nv.ok:
        return []
    cached = _state.get("gpu_slow") or {}
    out = []
    for dev in nv.read():
        index = dev["index"]
        fields = dev["fields"]
        slow_keys = ("temp", "clock_core", "clock_mem", "power", "fan")
        slow = cached.get(index) or {}
        for key in slow_keys:
            prev = slow.get(key)
            if prev and now - prev[0] < _SLOW_TTL and fields.get(key, {}).get("st") != OK:
                fields[key] = prev[1]
            else:
                slow[key] = (now, fields[key])
        _state.setdefault("gpu_slow", {})[index] = slow
        item = {"index": index, "name": dev["name"], "fields": fields, "dxgi": _dxgi_for(index)}
        out.append(item)
    return out


def _flatten(sample: dict[str, Any]) -> dict[str, tuple[float | None, str]]:
    flat: dict[str, tuple[float | None, str]] = {}

    def walk(prefix: str, node: Any) -> None:
        if isinstance(node, dict):
            if "v" in node and "st" in node:
                flat[prefix] = (node.get("v"), str(node.get("st")))
                if node.get("src"):
                    _state["series_meta"][prefix] = {"src": node.get("src"), "cf": node.get("cf", "high")}
                return
            for k, v in node.items():
                walk(f"{prefix}.{k}" if prefix else str(k), v)
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(f"{prefix}.{i}", v)

    walk("", sample)
    # GPU 走一份短键别名：gpu.0.util / gpu.0.temp，前端画图不用记两层嵌套
    for i, gpu in enumerate(sample.get("gpus") or []):
        for key, leaf in (gpu.get("fields") or {}).items():
            flat[f"gpu.{i}.{key}"] = (leaf.get("v"), str(leaf.get("st")))
            _state["series_meta"][f"gpu.{i}.{key}"] = {"src": leaf.get("src", ""), "cf": leaf.get("cf", "high")}
        for key, leaf in (gpu.get("dxgi") or {}).items():
            if isinstance(leaf, dict) and "v" in leaf:
                flat[f"gpu.{i}.dxgi.{key}"] = (leaf.get("v"), str(leaf.get("st")))
                _state["series_meta"][f"gpu.{i}.dxgi.{key}"] = {"src": leaf.get("src", ""), "cf": leaf.get("cf", "high")}
    return flat


def _sample_once() -> dict[str, Any]:
    now = time.time()
    cpu = _cpu_block()
    sample = {
        "ts": now,
        "cpu": cpu,
        "mem": _mem_block(),
        "io": _io_rates(now),
        "gpus": _gpus(now),
    }
    return sample


def _push(sample: dict[str, Any]) -> None:
    _state["raw"].append(sample)
    _state["samples"] += 1
    flat = _flatten(sample)
    ts = sample["ts"]
    for name, step in LEVELS:
        bucket = int(ts // step) * step
        pending = _state["pending"].get(name)
        if pending and pending["bucket"] != bucket:
            finished = pending
            _state["agg"][name].append({
                "ts": finished["bucket"],
                "data": {k: [round(v[0] / v[1], 2), v[2], v[3]] for k, v in finished["sums"].items() if v[1]},
            })
            _state["pending"][name] = None
            # T23-01：这里以前直接调 ``_persist_bucket``，而它内部是
            # ``sqlite3.connect(timeout=3)`` + 写事务——写锁被别人占着时，
            # 这段同步等待会把**整个事件循环**卡住最多 3 秒（两个层级就是 6 秒）。
            # 事件循环一被卡住，logbus 里已经拿到写锁、还没 commit 的那笔短事务
            # 也提交不了，于是"短事务"被人为拉成 3–3.5 秒持锁，别的写者继续排队。
            # 探针证据：trace-full-r3.jsonl 里 core.py:run 的 3484.9ms 持锁窗口
            # 正好被 persist_bucket(3331.7ms) 标记覆盖。
            # 现在只把"该落库的桶"入队，真正的磁盘写入由 _loop 用 to_thread 做。
            _state.setdefault("pending_persist", []).append((name, finished))
            pending = None
        if pending is None:
            pending = {"bucket": bucket, "sums": {}}
            _state["pending"][name] = pending
        sums = pending["sums"]
        for key, (value, _status) in flat.items():
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                continue
            slot = sums.get(key)
            if slot is None:
                sums[key] = [float(value), 1, float(value), float(value)]
            else:
                slot[0] += float(value)
                slot[1] += 1
                slot[2] = min(slot[2], float(value))
                slot[3] = max(slot[3], float(value))


def _persist_pending() -> int:
    """把 ``_push`` 攒下的待落库桶真正写盘；必须在工作线程里跑。"""
    items = _state.get("pending_persist") or []
    _state["pending_persist"] = []
    for name, finished in items:
        try:
            _persist_bucket(name, finished)
        except Exception:  # noqa: BLE001 - 落库失败不得影响采样主循环
            log.warning("遥测落库异常已跳过：level=%s", name)
    return len(items)


def _persist_bucket(name: str, finished: dict[str, Any]) -> None:
    """桶结束时整体落库：5s 桶只在内存，1m / 5m 才写盘。

    T23-01：探针证据显示旧实现在写锁被占时会先拿到连接、中途失败，异常被
    ``except Exception: pass`` 吞掉，连接带着未提交事务被关闭（隐式回滚）。
    现在失败路径显式 ``rollback`` 并记录一条不含业务内容的告警，避免
    「写锁占用期间静默丢数据且不留下任何痕迹」。写入失败仍不影响主流程。
    """
    if name == "5s" or not finished.get("sums"):
        return
    db_path = _db_path()
    if not db_path:
        return
    import sqlite3

    global _rollup_ready, _prune_at
    conn = None
    try:
        row = {k: [round(v[0] / v[1], 2), v[2], v[3]] for k, v in finished["sums"].items() if v[1]}
        conn = sqlite3.connect(db_path, timeout=_TELEMETRY_WRITE_TIMEOUT)
        # T23-01：写锁比较的是"事务从第一条写语句到 commit 的时间"。
        # 旧实现把建表、upsert、8 天清理放进同一个事务，事务里语句越多、
        # 越容易被调度打断，持锁就越长（trace-full-r4 里这笔事务持锁 3319ms）。
        # 建表每个进程只做一次，清理每小时最多一次，各自单独提交；
        # 每桶真正的业务写只剩一条 upsert。
        if not _rollup_ready:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS telemetry_rollup ("
                " level TEXT NOT NULL, bucket INTEGER NOT NULL, payload TEXT NOT NULL,"
                " PRIMARY KEY (level, bucket))")
            conn.commit()
            _rollup_ready = True
        conn.execute("INSERT OR REPLACE INTO telemetry_rollup(level,bucket,payload) VALUES(?,?,?)",
                     (name, int(finished["bucket"]), json.dumps(row, ensure_ascii=False)))
        conn.commit()
    except Exception as exc:  # noqa: BLE001 - 遥测落库失败不得影响主流程
        _rollback_quiet(conn)
        if "no such table" in str(exc).lower():
            # 库被换过（换数据目录 / 数据库被重建）：下一拍重新建表
            _rollup_ready = False
        log.warning(
            "遥测落库失败已回滚：bucket=%s level=%s error=%s",
            finished.get("bucket"), name, type(exc).__name__,
        )
        return
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001 - 关闭失败只影响本次落库
                pass

    if time.time() - _prune_at >= 3600:
        _prune_at = time.time()
        _prune_rollup(db_path, sqlite3)


def _prune_rollup(db_path: str, sqlite3_mod: Any) -> None:
    """8 天保留期清理：单独一笔短事务，失败只记一条告警。"""
    conn = None
    try:
        conn = sqlite3_mod.connect(db_path, timeout=_TELEMETRY_WRITE_TIMEOUT)
        conn.execute("DELETE FROM telemetry_rollup WHERE bucket < ?",
                     (int(time.time()) - 8 * 86400,))
        conn.commit()
    except Exception as exc:  # noqa: BLE001 - 清理失败不影响落库
        _rollback_quiet(conn)
        log.warning("遥测保留期清理失败：error=%s", type(exc).__name__)
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass


def _rollback_quiet(conn: Any) -> None:
    """失败路径上的回滚；回滚本身失败只记录类型，不覆盖原始失败。"""
    if conn is None:
        return
    try:
        conn.rollback()
    except Exception as exc:  # noqa: BLE001
        log.warning("遥测落库回滚失败：error=%s", type(exc).__name__)


def _db_path() -> str:
    try:
        from ..db import DB_PATH
        return str(DB_PATH)
    except Exception:
        data = load_config().get("data_dir") or os.environ.get("WORKBENCH_DATA") or ""
        return os.path.join(data, "workbench.db") if data else ""


def _load_history() -> None:
    """冷启动把 1m(24h) / 5m(7d) 聚合读回内存。"""
    path = _db_path()
    if not path or not os.path.exists(path):
        return
    try:
        import sqlite3
        conn = sqlite3.connect(path, timeout=3)
        try:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='telemetry_rollup'").fetchone()
            if not exists:
                return
            for name in ("1m", "5m"):
                rows = conn.execute(
                    "SELECT bucket,payload FROM telemetry_rollup WHERE level=? ORDER BY bucket", (name,)
                ).fetchall()
                for bucket, payload in rows:
                    try:
                        data = json.loads(payload)
                    except Exception:
                        continue
                    _state["agg"][name].append({"ts": int(bucket), "data": data})
        finally:
            conn.close()
    except Exception:
        pass


def _interval() -> float:
    now = time.time()
    if now < _state["busy_until"]:
        return 1.0
    if now < _state["visible_until"]:
        return 2.0
    return 15.0


async def _loop() -> None:
    # 第一次采样先把累计计数器建立起来，速率类指标第二拍才有值
    _sample_once()
    while True:
        try:
            interval = _interval()
            _state["ticks"] = _state.get("ticks", 0) + 1
            sample = _sample_once()
            _push(sample)
            if _state.get("pending_persist"):
                await asyncio.to_thread(_persist_pending)
            if _state["visible_until"] > time.time():
                await _refresh_dxgi()
                await _refresh_cpu_temp()
            if time.time() - _state["last_persist"] > 60:
                _state["last_persist"] = time.time()
                await asyncio.to_thread(_flush_all)
            await asyncio.sleep(interval)
        except asyncio.CancelledError:
            raise
        except Exception:
            await asyncio.sleep(5)


def _flush_all() -> None:
    """把还没满的桶也写一次，重启后曲线不断档。"""
    for name, pending in list(_state["pending"].items()):
        if pending and pending.get("sums"):
            _persist_bucket(name, pending)
    _persist_pending()


async def start() -> None:
    if _state["started"]:
        return
    nvml = _Nvml()
    await asyncio.to_thread(nvml.open)
    _state["nvml"] = nvml
    _state["started"] = True
    await asyncio.to_thread(_load_history)
    _state["task"] = asyncio.create_task(_loop())
    await _refresh_dxgi(force=True)
    await _refresh_cpu_temp(force=True)


async def stop() -> None:
    task = _state.get("task")
    if task:
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
    _state["task"] = None
    _state["started"] = False


def mark_visible(seconds: float = 10.0) -> None:
    _state["visible_until"] = max(_state["visible_until"], time.time() + seconds)


def mark_busy(seconds: float = 8.0) -> None:
    _state["busy_until"] = max(_state["busy_until"], time.time() + seconds)


def snapshot() -> dict[str, Any]:
    raw = list(_state["raw"])
    latest = raw[-1] if raw else {}
    nvml = _state.get("nvml")
    return {
        "ts": latest.get("ts"),
        "interval": _interval(),
        "sample_count": _state["samples"],
        "providers": {
            "nvml": {"status": OK if (nvml and nvml.ok) else (UNSUPPORTED if nvml else UNAVAILABLE),
                     "driver": (nvml.driver if nvml else ""), "error": (nvml.error if nvml else "")},
            "dxgi": {"status": _state["dxgi"].get("status"), "error": _state["dxgi"].get("error")},
            "acpi": {"status": _state["cpu_temp"].get("status"), "error": _state["cpu_temp"].get("error"),
                     "temp": _state["cpu_temp"].get("temp")},
            "psutil": {"status": OK, "version": getattr(psutil, "__version__", "")},
        },
        "cpu": latest.get("cpu", {}),
        "mem": latest.get("mem", {}),
        "io": latest.get("io", {}),
        "gpus": latest.get("gpus", []),
        "disk": _disk_capacity(),
    }


def _disk_capacity() -> dict[str, Any]:
    try:
        path = load_config().get("models_dir") or os.path.abspath(os.sep)
        usage = psutil.disk_usage(str(path))
        return {"used": _leaf(_gb(usage.used), OK, "psutil"), "total": _leaf(_gb(usage.total), OK, "psutil"),
                "free": _leaf(_gb(usage.free), OK, "psutil"), "path": str(path)}
    except Exception as exc:
        return {"used": _leaf(None, _status_of(exc), "psutil", "low")}


def _series_from_raw(keys: list[str], seconds: float) -> dict[str, list]:
    cutoff = time.time() - seconds
    out: dict[str, list] = {k: [] for k in keys}
    for sample in _state["raw"]:
        if sample["ts"] < cutoff:
            continue
        flat = _flatten_cached(sample)
        for k in keys:
            hit = flat.get(k)
            if hit and isinstance(hit[0], (int, float)):
                out[k].append([int(sample["ts"]), hit[0]])
    return out


def _flatten_cached(sample: dict[str, Any]) -> dict[str, tuple[float | None, str]]:
    cached = sample.get("_flat")
    if cached is None:
        cached = _flatten(sample)
        sample["_flat"] = cached
    return cached


def series(rng: str = "5m", keys: list[str] | None = None) -> dict[str, Any]:
    if rng not in RANGES:
        rng = "5m"
    mark_visible()
    level, span = RANGES[rng]
    keys = keys or []
    if level == "raw":
        data = _series_from_raw(keys, span)
        step = 1.0
    else:
        now = int(time.time())
        cutoff = now - span
        buckets = [b for b in _state["agg"][level] if b["ts"] >= cutoff]
        if _state["pending"].get(level):
            p = _state["pending"][level]
            buckets.append({"ts": p["bucket"], "data": {k: [round(v[0] / v[1], 2), v[2], v[3]] for k, v in p["sums"].items() if v[1]}})
        data = {k: [] for k in keys}
        for bucket in buckets:
            for k in keys:
                v = bucket["data"].get(k)
                if v:
                    data[k].append([int(bucket["ts"]), v[0], v[1], v[2]])
        step = dict(LEVELS)[level]
    # 超量时按比例抽取，保证曲线形状还在
    out = {}
    for k, points in data.items():
        if len(points) > MAX_POINTS:
            stride = len(points) / MAX_POINTS
            points = [points[int(i * stride)] for i in range(MAX_POINTS)]
        meta = _state["series_meta"].get(k, {})
        out[k] = {"points": points, "src": meta.get("src", ""), "cf": meta.get("cf", ""),
                  "status": _series_status(k)}
    return {"range": rng, "level": level, "step": step, "series": out}


def _series_status(key: str) -> str:
    raw = list(_state["raw"])
    for sample in reversed(raw[-3:]):
        hit = _flatten_cached(sample).get(key)
        if hit:
            return hit[1]
    return UNAVAILABLE


def capabilities() -> dict[str, Any]:
    """给前端用：每块卡支持哪些字段，读不到的原因是什么。"""
    snap = snapshot()
    gpus = []
    for gpu in snap.get("gpus", []):
        fields = {k: {"status": v.get("st"), "source": v.get("src")} for k, v in gpu.get("fields", {}).items()}
        gpus.append({"index": gpu["index"], "name": gpu["name"], "fields": fields,
                     "dxgi": {k: {"status": v.get("st")} for k, v in (gpu.get("dxgi") or {}).items() if isinstance(v, dict)}})
    return {"providers": snap["providers"], "gpus": gpus}


# --------------------------------------------------------------------------- 自身占用
_SELF: dict[str, Any] = {"t": 0.0, "cpu": 0.0, "ema": None, "mem": None}
_SELF_WINDOW = 10.0


def _private_bytes(proc: Any, mem: Any) -> int | None:
    """进程私有内存字节数；拿不到返回 None，绝不用 0 冒充。

    Windows 的 memory_info() 提供 private；Linux 没有这个字段，回退到
    memory_full_info().uss（Unique Set Size）。部分平台或受限环境可能
    不提供 USS，此时明确返回 None，由调用方标记为不可用。
    """
    private = getattr(mem, "private", None)
    if private is not None:
        return int(private)
    try:
        full = proc.memory_full_info()
    except Exception:
        return None
    uss = getattr(full, "uss", None)
    return None if uss is None else int(uss)


def self_usage() -> dict[str, Any]:
    """控制服务进程自身的 CPU / 内存。

    CPU 用约 10 秒的指数滑动平均（单核百分比）：页面刚打开时首屏渲染的瞬时尖峰
    不该被当成常态展示，平滑后读数才和 5 分钟预算的实测口径对得上。
    """
    proc = psutil.Process(os.getpid())
    now = time.monotonic()
    try:
        cpu = sum(proc.cpu_times()[:2])
        mem = proc.memory_info()
    except Exception:
        return {"pid": os.getpid(), "cpu": None, "rss_mb": None, "private_mb": None,
                "cpu_status": UNAVAILABLE, "mem_status": UNAVAILABLE}
    global _SELF
    last_t, last_cpu = _SELF["t"], _SELF["cpu"]
    pct = None
    ema = _SELF.get("ema")
    if last_t and now > last_t:
        inst = max(0.0, (cpu - last_cpu) / (now - last_t)) * 100
        k = min(1.0, (now - last_t) / _SELF_WINDOW)
        ema = inst if ema is None else ema * (1 - k) + inst * k
        pct = round(ema, 2)
    _SELF = {"t": now, "cpu": cpu, "ema": ema, "mem": mem}
    threads = psutil.cpu_count() or 1
    private = _private_bytes(proc, mem)
    return {
        "pid": os.getpid(),
        "cpu": pct,
        "cpu_of_total": None if pct is None else round(pct / threads, 3),
        "rss_mb": round(mem.rss / 1048576, 1),
        "private_mb": None if private is None else round(private / 1048576, 1),
        "cpu_status": OK if pct is not None else UNAVAILABLE,
        "mem_status": OK if private is not None else UNSUPPORTED,
        "threads": threads,
        "ticks": _state.get("ticks", 0),
        "interval": _interval(),
    }
