"""遥测采样器：状态口径、别名、聚合落库、自适应间隔。"""
from __future__ import annotations

import json
import sqlite3
import time
from types import SimpleNamespace

import pytest

from backend.services import telemetry as T


def _sample(ts: float, util=None, util_st: str = "unsupported", temp: float | None = 46.0) -> dict:
    return {
        "ts": ts,
        "cpu": {
            "usage": {"v": 20.0, "st": "ok", "src": "psutil", "cf": "high"},
            "temp": {"v": None, "st": "unsupported", "src": "psutil", "cf": "low"},
        },
        "mem": {
            "used": {"v": 8.0, "st": "ok", "src": "psutil", "cf": "high"},
            "percent": {"v": 25.0, "st": "ok", "src": "psutil", "cf": "high"},
        },
        "io": {
            "net_rx": {"v": 1024.0, "st": "ok", "src": "psutil", "cf": "high"},
            "net_tx": {"v": 512.0, "st": "ok", "src": "psutil", "cf": "high"},
        },
        "gpus": [{
            "index": 0,
            "name": "GTX 650",
            "fields": {
                "util": {"v": util, "st": util_st, "src": "nvml", "cf": "low"},
                "temp": {"v": temp, "st": "ok" if temp is not None else "unsupported",
                         "src": "nvml", "cf": "high"},
            },
            "dxgi": {
                "budget": {"v": None, "st": "unavailable", "src": "dxgi", "cf": "low"},
                "shared_total": {"v": 16364.4, "st": "ok", "src": "dxgi", "cf": "high"},
            },
        }],
    }


@pytest.fixture(autouse=True)
def _clean_state():
    T._state["raw"].clear()
    for name in T._state["agg"]:
        T._state["agg"][name].clear()
    T._state["pending"].clear()
    T._state["series_meta"].clear()
    T._state["visible_until"] = 0.0
    T._state["busy_until"] = 0.0
    yield
    T._state["raw"].clear()
    T._state["pending"].clear()


def test_unknown_value_is_never_zero():
    leaf = T._leaf(None, "ok", "nvml")
    assert leaf["v"] is None
    assert leaf["st"] == "unsupported"


def test_snapshot_keeps_unsupported_explicit():
    T._state["raw"].append(_sample(time.time()))
    snap = T.snapshot()
    gpu = snap["gpus"][0]
    assert gpu["fields"]["util"]["v"] is None
    assert gpu["fields"]["util"]["st"] == "unsupported"
    assert gpu["fields"]["temp"]["v"] == 46.0
    assert gpu["dxgi"]["budget"]["st"] == "unavailable"
    assert gpu["dxgi"]["shared_total"]["v"] == 16364.4


def test_gpu_series_alias_and_downsample():
    now = time.time()
    for i in range(30):
        T._push(_sample(now - 30 + i, util=float(i), util_st="ok"))
    data = T.series("1m", ["gpu.0.util", "cpu.usage", "gpu.0.temp"])
    assert data["step"] == 1.0
    assert len(data["series"]["gpu.0.util"]["points"]) >= 20
    assert data["series"]["gpu.0.util"]["status"] == "ok"
    assert len(data["series"]["cpu.usage"]["points"]) >= 20
    assert data["series"]["gpu.0.temp"]["src"] == "nvml"


def test_series_ranges_have_expected_levels():
    for rng, level in (("5m", "raw"), ("1h", "5s"), ("24h", "1m"), ("7d", "5m")):
        data = T.series(rng, ["cpu.usage"])
        assert data["range"] == rng
        assert data["level"] == level


def test_interval_adapts_to_activity():
    assert T._interval() == 15.0
    T.mark_visible(30)
    assert T._interval() == 2.0
    T.mark_busy(30)
    assert T._interval() == 1.0


def test_rollup_persists_and_reloads(tmp_path, monkeypatch):
    db = tmp_path / "wb.db"
    monkeypatch.setattr(T, "_db_path", lambda: str(db))
    monkeypatch.setattr(T, "_rollup_ready", False)
    monkeypatch.setattr(T, "_prune_at", 0.0)
    base = int(time.time()) // 60 * 60
    T._push(_sample(base + 1))
    T._push(_sample(base + 2))
    T._push(_sample(base + 70))      # 跨过 1 分钟桶，触发落库
    # T23-01：落库从事件循环线程搬到工作线程，_push 只入队（见
    # test_t23_telemetry_loop_offload.py），这里显式跑一次真正的写盘。
    T._persist_pending()
    conn = sqlite3.connect(db)
    rows = conn.execute("SELECT level,payload FROM telemetry_rollup").fetchall()
    conn.close()
    assert rows, "跨桶后应该有聚合记录"
    payload = json.loads(rows[0][1])
    assert "cpu.usage" in payload
    T._state["agg"]["1m"].clear()
    T._load_history()
    assert T._state["agg"]["1m"], "冷启动应该把历史聚合读回内存"


def test_cpu_temp_falls_back_to_acpi(monkeypatch):
    import psutil
    monkeypatch.setattr(psutil, "sensors_temperatures", lambda: {}, raising=False)
    T._state["cpu_temp"].update(status="ok", temp=42.5, at=time.time(), error="")
    temp = T._cpu_block()["temp"]
    assert temp["v"] == 42.5
    assert temp["src"] == "acpi"
    assert temp["cf"] == "medium"


def test_cpu_temp_permission_denied_is_not_zero(monkeypatch):
    import psutil
    monkeypatch.setattr(psutil, "sensors_temperatures", lambda: {}, raising=False)
    T._state["cpu_temp"].update(status="permission_denied", temp=None, at=time.time())
    temp = T._cpu_block()["temp"]
    assert temp["v"] is None
    assert temp["st"] == "permission_denied"


def test_capabilities_reports_status_per_field():
    T._state["raw"].append(_sample(time.time()))
    caps = T.capabilities()
    gpu = caps["gpus"][0]
    assert gpu["fields"]["util"]["status"] == "unsupported"
    assert gpu["fields"]["temp"]["status"] == "ok"


_MB = 1024 * 1024


class _FakeProc:
    def __init__(self, mem, full=None, full_error: bool = False):
        self._mem = mem
        self._full = full
        self._full_error = full_error

    def cpu_times(self):
        return (0.0, 0.0)

    def memory_info(self):
        return self._mem

    def memory_full_info(self):
        if self._full_error:
            raise OSError("memory_full_info unavailable")
        return self._full


def _run_self_usage(monkeypatch, proc):
    monkeypatch.setattr(T.psutil, "Process", lambda pid: proc)
    monkeypatch.setattr(T.psutil, "cpu_count", lambda: 1)
    T._SELF.update(t=0.0, cpu=0.0, ema=None, mem=None)
    return T.self_usage()


def test_self_usage_prefers_private_memory(monkeypatch):
    # private 存在时直接采用；即使 memory_full_info 不可用也不应影响结果
    proc = _FakeProc(SimpleNamespace(rss=20 * _MB, private=12 * _MB), full_error=True)
    out = _run_self_usage(monkeypatch, proc)
    assert out["private_mb"] == 12.0
    assert out["mem_status"] == T.OK


def test_self_usage_falls_back_to_uss(monkeypatch):
    # Linux 的 memory_info() 没有 private，回退到 memory_full_info().uss
    mem = SimpleNamespace(rss=20 * _MB)
    proc = _FakeProc(mem, full=SimpleNamespace(uss=8 * _MB))
    out = _run_self_usage(monkeypatch, proc)
    assert out["private_mb"] == 8.0
    assert out["mem_status"] == T.OK


def test_self_usage_unknown_private_is_not_zero(monkeypatch):
    # private 与 USS 都拿不到时返回 None，不能用 0 伪装成真实读数
    mem = SimpleNamespace(rss=20 * _MB)
    proc = _FakeProc(mem, full_error=True)
    out = _run_self_usage(monkeypatch, proc)
    assert out["private_mb"] is None
    assert out["mem_status"] == T.UNSUPPORTED


def test_self_usage_shape():
    first = T.self_usage()
    assert first["pid"] > 0
    assert first["private_mb"] and first["private_mb"] > 0
    assert first["mem_status"] == "ok"
    time.sleep(0.2)
    second = T.self_usage()
    assert second["cpu"] is not None and second["cpu"] >= 0
    assert second["cpu_status"] == "ok"
    assert second["threads"] >= 1
