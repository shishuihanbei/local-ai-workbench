"""0.12.0：设备身份、显存账本与装载估算。

这里全部用构造数据，不依赖本机插了什么卡：
- 独显 / 核显 / 未知的判定口径
- 同名多卡必须靠 LUID 区分
- 探针失败一律降级，不许抛异常
- 专用 / 共享 / 系统内存分账，不相加
"""
from __future__ import annotations

import struct
from pathlib import Path

import pytest

from backend.services import gpu_memory, inference_devices as dev_mod


# ------------------------------------------------------------------ 构造
def _adapter(name: str, vendor_id: int, dedicated: int, shared: int,
             luid: str, index: int = 0, software: bool = False,
             local_budget: int | None = None, non_local: int | None = None) -> dict:
    return {
        "index": index, "name": name, "vendor_id": vendor_id, "device_id": 0,
        "software": software, "luid": luid,
        "dedicated_video_mb": dedicated, "shared_system_mb": shared,
        "local_budget_mb": dedicated if local_budget is None else local_budget,
        "local_used_mb": 0,
        "non_local_budget_mb": shared if non_local is None else non_local,
        "non_local_used_mb": 0,
        "confidence": "measured",
    }


def _profile(gpus: list[dict] | None = None) -> dict:
    return {"gpus": gpus or [], "ram_free_gb": 8.0, "ram_total_gb": 16.0}


@pytest.fixture
def windows_dxgi(monkeypatch):
    """让依赖 DXGI 的测试在 Linux CI 上也走 Windows 组装分支。

    生产代码只在 Windows 上调用 DXGI 探针；这些测试验证的是探针返回后的
    设备组装、去重和注册表补齐，不应依赖 runner 的操作系统。fixture 只把
    `IS_WINDOWS` 临时置真，不改动生产判断逻辑，也不影响未请求它的测试。
    """
    monkeypatch.setattr(dev_mod, "IS_WINDOWS", True)
    dev_mod.invalidate()
    yield
    dev_mod.invalidate()


def _device(kind: str, local: int, non_local: int = 0, used: int = 0,
            vendor: str = "nvidia", did: str = "gpu0",
            confidence: str = "measured") -> dict:
    return {
        "id": did, "name": "Test GPU", "vendor": vendor, "kind": kind, "luid": "L" + did,
        "backends": {"cuda": vendor == "nvidia", "vulkan": vendor != "apple"},
        "memory": {
            "dedicated_mb": local, "shared_mb": non_local,
            "local_budget_mb": local, "local_used_mb": used,
            "non_local_budget_mb": non_local, "non_local_used_mb": 0,
            "source": "dxgi", "confidence": confidence,
        },
    }


def _write_gguf(path: Path, arch: str = "qwen2", layers: int = 28,
                embed: int = 3584, heads: int = 28, kv_heads: int = 4,
                pad_mb: int = 32) -> Path:
    """写一个只含元数据的最小 GGUF，用来验证头部解析（不是真模型）。"""
    def s(text: str) -> bytes:
        raw = text.encode("utf-8")
        return struct.pack("<Q", len(raw)) + raw

    kvs = [
        ("general.architecture", 8, s(arch)),
        (f"{arch}.block_count", 4, struct.pack("<I", layers)),
        (f"{arch}.embedding_length", 4, struct.pack("<I", embed)),
        (f"{arch}.attention.head_count", 4, struct.pack("<I", heads)),
        (f"{arch}.attention.head_count_kv", 4, struct.pack("<I", kv_heads)),
    ]
    body = b"".join(s(k) + struct.pack("<I", t) + v for k, t, v in kvs)
    head = b"GGUF" + struct.pack("<I", 3) + struct.pack("<Q", 0) + struct.pack("<Q", len(kvs))
    path.write_bytes(head + body + b"\0" * (pad_mb * 1024 * 1024))
    return path


# ------------------------------------------------------------------ 身份
def test_vendor_prefers_pci_id_over_name():
    assert dev_mod.vendor_from_id(4318) == "nvidia"
    assert dev_mod.vendor_from_id(0x1002) == "amd"
    assert dev_mod.vendor_from_id(32902) == "intel"
    assert dev_mod.vendor_from_id("4318") == "nvidia"
    assert dev_mod.vendor_from_id(None) == ""
    assert dev_mod.vendor_from_id("abc") == ""


def test_vendor_name_fallback():
    assert dev_mod.vendor_from_name("NVIDIA GeForce GTX 650") == "nvidia"
    assert dev_mod.vendor_from_name("Intel(R) UHD Graphics 630") == "intel"
    assert dev_mod.vendor_from_name("AMD Radeon(TM) Graphics") == "amd"
    assert dev_mod.vendor_from_name("某国产显卡") == ""


@pytest.mark.parametrize("vendor,dedicated,shared,expected", [
    ("intel", 128, 8000, "integrated"),    # 核显：一点点专用 + 大块共享
    ("amd", 512, 8000, "integrated"),      # APU carve-out
    ("amd", 2048, 16364, "discrete"),      # 入门独显不能被当成核显
    ("nvidia", 984, 16364, "discrete"),
    ("nvidia", 0, 16364, "unknown"),       # 只有共享，不敢断言
    ("intel", 4096, 0, "discrete"),
])
def test_device_kind_uses_evidence(vendor, dedicated, shared, expected):
    assert dev_mod.device_kind("x", vendor, dedicated, shared) == expected


def test_identical_cards_are_two_devices_by_luid(monkeypatch, windows_dxgi):
    adapters = [
        _adapter("NVIDIA GeForce GTX 650", 4318, 984, 16364, "00000000:0000A872", 0, local_budget=836, non_local=15596),
        _adapter("NVIDIA GeForce GTX 650", 4318, 984, 16364, "00000000:00014154", 1, local_budget=836, non_local=15596),
    ]
    monkeypatch.setattr(dev_mod, "run_dxgi_probe",
                        lambda *a, **k: {"telemetry": "dxgi", "adapters": adapters, "error": ""})
    dev_mod.invalidate()
    out = dev_mod.scan(_profile(), ttl=0)
    dev_mod.invalidate()

    assert out["telemetry"] == "dxgi"
    ids = [d["id"] for d in out["devices"]]
    luids = {d["luid"] for d in out["devices"]}
    assert ids == ["gpu0", "gpu1"]
    assert len(luids) == 2
    # 预算是预算、容量是容量，两个数都要留着
    first = out["devices"][0]["memory"]
    assert first["dedicated_mb"] == 984
    assert first["local_budget_mb"] == 836
    assert first["non_local_budget_mb"] == 15596


def test_software_renderer_is_filtered(monkeypatch, windows_dxgi):
    adapters = [
        _adapter("Microsoft Basic Render Driver", 5140, 0, 8158, "00000000:00000001", 0, software=True),
        _adapter("NVIDIA GeForce RTX 4060", 4318, 8188, 16364, "00000000:00000002", 1),
    ]
    monkeypatch.setattr(dev_mod, "run_dxgi_probe",
                        lambda *a, **k: {"telemetry": "dxgi", "adapters": adapters, "error": ""})
    dev_mod.invalidate()
    out = dev_mod.scan(_profile(), ttl=0)
    dev_mod.invalidate()

    names = [d["name"] for d in out["devices"]]
    assert names == ["NVIDIA GeForce RTX 4060"]


def test_probe_failure_falls_back_to_estimate(monkeypatch, windows_dxgi):
    monkeypatch.setattr(dev_mod, "run_dxgi_probe",
                        lambda *a, **k: {"telemetry": "unavailable", "adapters": [], "error": "probe missing"})
    dev_mod.invalidate()
    prof = _profile([{"name": "Intel(R) UHD Graphics 630", "vram_mb": 0,
                      "integrated": True, "used_mb": 0}])
    out = dev_mod.scan(prof, ttl=0)
    dev_mod.invalidate()

    assert out["telemetry"] == "registry"
    assert out["devices"][0]["kind"] == "integrated"
    assert out["devices"][0]["memory"]["confidence"] == "estimate"
    assert out["warnings"]


def test_no_gpu_at_all_is_not_an_error(monkeypatch):
    monkeypatch.setattr(dev_mod, "run_dxgi_probe",
                        lambda *a, **k: {"telemetry": "unavailable", "adapters": [], "error": "none"})
    dev_mod.invalidate()
    out = dev_mod.scan(_profile([]), ttl=0)
    dev_mod.invalidate()

    assert out["devices"] == []
    assert out["telemetry"] == "unavailable"
    assert dev_mod.pick(out["devices"]) is None


def test_probe_script_ships_with_package():
    path = dev_mod.probe_path()
    assert path.exists(), path
    assert path.parent.name == "services"
    raw = path.read_bytes()
    assert raw.startswith(b"param") or b"-IncludeSoftware" in raw
    # 纯 ASCII：PowerShell 5.1 按 ANSI 读脚本，中文注释会整段解析失败
    assert all(b < 128 for b in raw)


def test_pick_prefers_discrete_then_budget():
    devices = [
        _device("integrated", 6144, 16000, vendor="intel", did="gpu1"),
        _device("discrete", 8188, 0, vendor="nvidia", did="gpu0"),
    ]
    assert dev_mod.pick(devices)["id"] == "gpu0"
    assert dev_mod.pick(devices, preferred="gpu1")["id"] == "gpu1"


# ------------------------------------------------------------------ 账本
def test_discrete_ledger_never_adds_shared_to_dedicated():
    entry = gpu_memory.ledger([_device("discrete", 836, 15596)], ram_free_mb=8000)[0]
    assert entry["usable_mb"] == int(836 * gpu_memory.BUDGET_SAFETY)
    assert entry["usable_mb"] < 15596


def test_integrated_ledger_shares_system_memory():
    entry = gpu_memory.ledger([_device("integrated", 128, 16000, vendor="intel")],
                              ram_free_mb=8000, reserve_mb=1024)[0]
    assert entry["usable_mb"] == int((8000 - 1024) * gpu_memory.BUDGET_SAFETY)


def test_integrated_without_ram_reading_is_estimate():
    entry = gpu_memory.ledger([_device("integrated", 128, 16000, vendor="intel")], ram_free_mb=0)[0]
    assert entry["confidence"] == "estimate"
    assert entry["usable_mb"] == int(16000 * gpu_memory.BUDGET_SAFETY)


def test_used_memory_is_subtracted_and_floor_is_zero():
    entry = gpu_memory.ledger([_device("discrete", 1000, 0, used=2000)])[0]
    assert entry["usable_mb"] == 0


def test_missing_budget_falls_back_to_capacity_as_estimate():
    dev = _device("discrete", 4096, 0, confidence="estimate")
    dev["memory"]["local_budget_mb"] = 0
    entry = gpu_memory.ledger([dev])[0]
    assert entry["usable_mb"] == int(4096 * gpu_memory.BUDGET_SAFETY)
    assert entry["confidence"] == "estimate"


def test_reservations_are_per_device_and_idempotent():
    gpu_memory.clear_reservations()
    gpu_memory.reserve("llama", "gpu0", 512)
    gpu_memory.reserve("llama", "gpu0", 300)          # 同一 owner 覆盖，不叠加
    gpu_memory.reserve("comfyui", "gpu0", 200)
    gpu_memory.reserve("other", "gpu1", 900)

    assert gpu_memory.reserved_mb("gpu0") == 500
    assert gpu_memory.reserved_mb("gpu1") == 900
    assert gpu_memory.release("llama") is True
    assert gpu_memory.reserved_mb("gpu0") == 200
    assert gpu_memory.release("llama") is False
    gpu_memory.clear_reservations()
    assert gpu_memory.reservations() == {}


# ------------------------------------------------------------------ GGUF / 估算
def test_gguf_metadata_is_parsed(tmp_path):
    path = _write_gguf(tmp_path / "m.gguf")
    meta = gpu_memory.gguf_meta(path)
    shape = gpu_memory.model_shape(path, path.stat().st_size)

    assert meta["general.architecture"] == "qwen2"
    assert shape["layers"] == 28
    assert shape["kv_heads"] == 4
    assert shape["head_dim"] == 128
    assert shape["confidence"] == "measured"


def test_non_gguf_file_degrades_to_estimate(tmp_path):
    path = tmp_path / "bad.gguf"
    path.write_bytes(b"NOPE" + b"\0" * 64)
    shape = gpu_memory.model_shape(path, path.stat().st_size)
    assert shape["confidence"] == "estimate"
    assert shape["layers"] in (32, 40)


def test_kv_cache_grows_with_context(tmp_path):
    path = _write_gguf(tmp_path / "m.gguf")
    entries = gpu_memory.ledger([_device("discrete", 24000)])
    small = gpu_memory.estimate(path, 2048, entries, "gpu0")
    large = gpu_memory.estimate(path, 32768, entries, "gpu0")
    assert large["kv_mb"] > small["kv_mb"] * 8
    assert small["kv_mb"] > 0


def test_partial_and_full_levels(tmp_path):
    path = _write_gguf(tmp_path / "m.gguf", pad_mb=512)
    small_card = gpu_memory.estimate(path, 4096, gpu_memory.ledger([_device("discrete", 836)]), "gpu0")
    big_card = gpu_memory.estimate(path, 4096, gpu_memory.ledger([_device("discrete", 48000)]), "gpu0")

    assert small_card["level"] == "cpu"
    assert small_card["ngl"] == 0
    assert big_card["level"] == "full"
    assert big_card["ngl"] == big_card["layers"]


def test_missing_model_file_does_not_raise(tmp_path):
    out = gpu_memory.estimate(tmp_path / "nope.gguf", 4096, [], "")
    assert out["ok"] is False and out["confidence"] == "unknown"


def test_reservation_reduces_available_budget(tmp_path):
    path = _write_gguf(tmp_path / "m.gguf", pad_mb=256)
    devices = [_device("discrete", 4096)]
    entries = gpu_memory.ledger(devices)
    free = gpu_memory.estimate(path, 2048, entries, "gpu0")
    gpu_memory.clear_reservations()
    gpu_memory.reserve("comfyui", "gpu0", 3000)
    busy = gpu_memory.estimate(path, 2048, entries, "gpu0")
    gpu_memory.clear_reservations()
    assert busy["usable_mb"] < free["usable_mb"]


# ------------------------------------------------------------------ 计划
def test_plan_without_gpu_is_cpu(tmp_path):
    path = _write_gguf(tmp_path / "m.gguf")
    plan = gpu_memory.plan([], path, 8192)
    assert plan["backend"] == "cpu" and plan["ngl"] == 0


def test_plan_cpu_policy_forces_zero_layers(tmp_path):
    path = _write_gguf(tmp_path / "m.gguf")
    plan = gpu_memory.plan([_device("discrete", 48000)], path, 4096, policy="cpu")
    assert plan["ngl"] == 0 and plan["level"] == "cpu"


def test_plan_respects_preferred_device(tmp_path):
    path = _write_gguf(tmp_path / "m.gguf")
    devices = [_device("discrete", 48000, did="gpu0"),
               _device("discrete", 48000, did="gpu1")]
    plan = gpu_memory.plan(devices, path, 4096, preferred="gpu1")
    assert plan["device_id"] == "gpu1"


def test_plan_uses_vulkan_on_nvidia_for_now(tmp_path):
    path = _write_gguf(tmp_path / "m.gguf")
    plan = gpu_memory.plan([_device("discrete", 48000)], path, 4096)
    assert plan["backend"] == "vulkan"


def test_plan_prefers_sycl_for_intel_igpu(tmp_path):
    path = _write_gguf(tmp_path / "m.gguf")
    dev = _device("integrated", 12000, 16000, vendor="intel", did="gpu0")
    dev["backends"] = {"cuda": False, "vulkan": True, "sycl": True, "metal": False}
    plan = gpu_memory.plan([dev], path, 4096)
    assert plan["backend"] == "sycl"


def test_plan_unknown_vendor_falls_back_to_vulkan(tmp_path):
    path = _write_gguf(tmp_path / "m.gguf")
    dev = _device("discrete", 24000, vendor="", did="gpu0")
    dev["backends"] = {"cuda": False, "vulkan": True, "sycl": False, "metal": False}
    plan = gpu_memory.plan([dev], path, 4096)
    assert plan["backend"] == "vulkan"


def test_plan_apple_unified_uses_metal(tmp_path):
    path = _write_gguf(tmp_path / "m.gguf")
    dev = _device("unified", 24000, vendor="apple", did="gpu0")
    dev["backends"] = {"cuda": False, "vulkan": False, "sycl": False, "metal": True}
    plan = gpu_memory.plan([dev], path, 4096)
    assert plan["backend"] == "metal"


def test_public_shape_is_frontend_safe():
    out = dev_mod.public([_device("discrete", 1024)])
    assert out[0]["id"] == "gpu0"
    assert set(out[0]) == {"id", "name", "vendor", "kind", "luid", "unified",
                           "backends", "memory"}


# ------------------------------------------------------------------ 通用探测
def test_unknown_vendor_offers_vulkan_as_guess():
    cap = dev_mod._capabilities("", "discrete")
    assert cap["vulkan"] is True and cap["guess"] is True
    assert cap["cuda"] is False and cap["sycl"] is False and cap["metal"] is False


def test_unknown_vendor_integrated_by_shared_memory():
    # 读不到厂商但没有专用显存、全靠共享内存：按核显归类，不绑死品牌
    assert dev_mod.device_kind("Mystery APU", "", 0, 8000) == "integrated"


def test_registry_fills_devices_missing_from_dxgi(monkeypatch, windows_dxgi):
    adapters = [_adapter("NVIDIA GeForce GTX 650", 4318, 984, 16364, "00000000:0000A872", 0)]
    prof = _profile([{"name": "Intel(R) UHD Graphics 730", "vram_mb": 0,
                      "integrated": True, "used_mb": 0}])
    monkeypatch.setattr(dev_mod, "run_dxgi_probe",
                        lambda *a, **k: {"telemetry": "dxgi", "adapters": adapters, "error": ""})
    dev_mod.invalidate()
    out = dev_mod.scan(prof, ttl=0)
    dev_mod.invalidate()

    names = [d["name"] for d in out["devices"]]
    assert "Intel(R) UHD Graphics 730" in names
    reg = next(d for d in out["devices"] if d["name"] == "Intel(R) UHD Graphics 730")
    assert reg["memory"]["source"] == "registry"
    assert reg["memory"]["confidence"] == "estimate"
    assert any("注册表" in w for w in out["warnings"])


def test_duplicate_adapter_same_device_id_deduped(monkeypatch, windows_dxgi):
    first = _adapter("NVIDIA GeForce GTX 650", 4318, 984, 16364, "00000000:0000A872", 0)
    first["device_id"] = 1234
    second = dict(first)
    second["local_budget_mb"] = 700  # 同一物理卡被重复枚举，预算更小的副本应被丢掉
    monkeypatch.setattr(dev_mod, "run_dxgi_probe",
                        lambda *a, **k: {"telemetry": "dxgi", "adapters": [first, second], "error": ""})
    dev_mod.invalidate()
    out = dev_mod.scan(_profile(), ttl=0)
    dev_mod.invalidate()

    assert len(out["devices"]) == 1
    assert out["devices"][0]["memory"]["local_budget_mb"] == 984


def test_registry_short_name_dedupes_against_dxgi(monkeypatch, windows_dxgi):
    adapters = [_adapter("NVIDIA GeForce GTX 650", 4318, 984, 16364, "00000000:0000A872", 0)]
    prof = _profile([{"name": "GeForce GTX 650", "vram_mb": 1024,
                      "integrated": False, "used_mb": 0}])
    monkeypatch.setattr(dev_mod, "run_dxgi_probe",
                        lambda *args, **kwargs: {"telemetry": "dxgi", "adapters": adapters, "error": ""})
    dev_mod.invalidate()
    out = dev_mod.scan(prof, ttl=0)
    dev_mod.invalidate()

    assert len(out["devices"]) == 1
    assert out["devices"][0]["memory"]["source"] == "dxgi"


def test_two_cards_different_device_id_kept(monkeypatch, windows_dxgi):
    a = _adapter("NVIDIA GeForce GTX 650", 4318, 984, 16364, "00000000:0000A872", 0)
    a["device_id"] = 111
    b = _adapter("NVIDIA GeForce GTX 650", 4318, 984, 16364, "00000000:00014154", 1)
    b["device_id"] = 222
    monkeypatch.setattr(dev_mod, "run_dxgi_probe",
                        lambda *args, **kwargs: {"telemetry": "dxgi", "adapters": [a, b], "error": ""})
    dev_mod.invalidate()
    out = dev_mod.scan(_profile(), ttl=0)
    dev_mod.invalidate()

    assert len(out["devices"]) == 2


# ------------------------------------------------------------------ 接口
def test_hardware_endpoint_keeps_old_fields_and_adds_devices(client, admin_token):
    from conftest import auth

    r = client.get("/api/system/hardware", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    data = r.json()
    # 老字段一个不能少（部署页、向导都在用）
    for key in ("cpu", "cores", "ram_total_gb", "ram_free_gb", "disks", "gpus",
                "deploy_advice", "install", "models_dir"):
        assert key in data, key
    # 新字段即使探测失败也要有结构，前端不用做存在性判断
    assert isinstance(data["devices"], list)
    assert isinstance(data["gpu_ledger"], list)
    assert data["memory_telemetry"] in ("dxgi", "registry", "vulkaninfo",
                                        "system-profiler", "unavailable")
    if data["devices"]:
        dev = data["devices"][0]
        assert dev["id"].startswith("gpu")
        assert set(dev["memory"]) >= {"dedicated_mb", "local_budget_mb",
                                      "non_local_budget_mb", "confidence"}
