"""0.13.0.5：运行时设备枚举、mac 统一内存、Ollama 设备策略。

没有真机也能把这些口径钉住：构造设备 profile 与启动日志，断言代码不靠型号猜。
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from backend.services import gpu_memory, inference_devices, llama, platform_deploy


def _unified(ram_gb: float = 16) -> dict:
    prof = {
        "ram_total_gb": ram_gb,
        "gpus": [{"name": "Apple M2", "vram_mb": int(ram_gb * 0.6 * 1024),
                  "unified": True, "integrated": False, "vendor": "apple"}],
    }
    return prof


def test_unified_device_is_its_own_kind(monkeypatch):
    slate = inference_devices._from_profile(_unified(16), "system-profiler")
    dev = slate[0]
    assert dev["kind"] == "unified"
    assert dev["unified"] is True
    assert dev["memory"]["dedicated_mb"] == 0          # 没有独立显存，不能写成独显容量
    assert dev["memory"]["local_budget_mb"] == int(16 * 0.6 * 1024)
    caps = inference_devices._capabilities(dev["vendor"], dev["kind"], True)
    assert caps == {"cuda": False, "vulkan": False, "sycl": False, "metal": True,
                    "guess": False}


def test_unified_ledger_does_not_double_subtract(monkeypatch, tmp_path: Path):
    """预算已经是 60% 内存，不能再减一遍 vram_reserve，否则 16G 机器凭空少 1G。"""
    devs = inference_devices._from_profile(_unified(16), "system-profiler")
    for i, d in enumerate(devs):
        d["id"] = f"gpu{i}"
        d["backends"] = inference_devices._capabilities(d["vendor"], d["kind"], True)
    rows = gpu_memory.ledger(devs, ram_free_mb=8000, reserve_mb=1024)
    assert rows[0]["usable_mb"] == int(16 * 0.6 * 1024 * gpu_memory.BUDGET_SAFETY)
    assert "统一内存" in rows[0]["note"]


def test_plan_uses_metal_on_unified(tmp_path: Path):
    gpu_memory.clear_reservations()
    model = tmp_path / "m.gguf"
    model.write_bytes(b"x" * (4 * 2 ** 20))
    devs = inference_devices._from_profile(_unified(16), "system-profiler")
    for i, d in enumerate(devs):
        d["id"] = f"gpu{i}"
        d["backends"] = inference_devices._capabilities(d["vendor"], d["kind"], True)
    plan = gpu_memory.plan(devs, model, 4096, policy="auto", ram_free_mb=8000)
    assert plan["device_id"] == "gpu0"
    assert plan["backend"] in ("metal", "cpu")


def test_runtime_devices_parses_vulkan_and_cuda():
    lines = [
        "=== 2026-12-04 10:00:00 start port=8080 ngl=9 ===",
        "ggml_vulkan: Found 2 Vulkan devices:",
        "ggml_vulkan: 0 = NVIDIA GeForce GTX 650 (NVIDIA) | uma: 0 | fp16: 1 | bf16: 0",
        "ggml_vulkan: 1 = Intel(R) UHD Graphics 630 (Intel) | uma: 1 | fp16: 1",
        "load_tensors: offloaded 9/24 layers to GPU",
    ]
    seen = llama.runtime_devices(lines)
    assert seen["backend"] == "vulkan"
    assert [d["name"] for d in seen["devices"]] == [
        "NVIDIA GeForce GTX 650 (NVIDIA)", "Intel(R) UHD Graphics 630 (Intel)"]
    assert seen["devices"][1]["uma"] is True


def test_runtime_devices_empty_without_evidence():
    seen = llama.runtime_devices([
        "=== start ===",
        "ggml_vulkan: No Vulkan devices found.",
        "no usable GPU found",
    ])
    assert seen["devices"] == []


def test_status_exposes_devices(monkeypatch):
    server = llama.LlamaServer()
    server.model_key = "m1"
    monkeypatch.setattr(server, "running", lambda: True)
    monkeypatch.setattr(server, "proc", type("P", (), {"pid": 1234})())
    monkeypatch.setattr(llama, "llama_log_tail", lambda n=200: [
        "=== start ===",
        "ggml_cuda_init: found 1 CUDA devices:",
        "ggml_cuda: Device 0 = NVIDIA RTX 4090 | uma: 0 | fp16: 1",
    ])
    st = asyncio.run(server.status(probe_external=False))
    assert st["backend"] == "cuda"
    assert st["devices"][0]["name"] == "NVIDIA RTX 4090"


def test_ollama_env_cpu_policy():
    env = platform_deploy.engine_device_env({"gpu_policy": "cpu"})
    assert env == {"OLLAMA_LLM_LIBRARY": "cpu", "CUDA_VISIBLE_DEVICES": "-1"}


def test_ollama_env_pins_nvidia_ordinal(monkeypatch):
    devs = [
        {"id": "gpu0", "vendor": "nvidia", "kind": "discrete"},
        {"id": "gpu1", "vendor": "intel", "kind": "integrated"},
        {"id": "gpu2", "vendor": "nvidia", "kind": "discrete"},
    ]
    monkeypatch.setattr(inference_devices, "scan", lambda prof=None: {"devices": devs})
    monkeypatch.setattr(platform_deploy, "detect", lambda key: {"path": ""}, raising=False)
    # gpu2 是第二块 NVIDIA 卡，CUDA 序号应为 1（不是 2）
    env = platform_deploy.engine_device_env({"gpu_policy": "auto", "gpu_device": "gpu2"})
    assert env == {"CUDA_VISIBLE_DEVICES": "1"}


def test_ollama_env_ignores_non_nvidia(monkeypatch):
    devs = [{"id": "gpu1", "vendor": "intel", "kind": "integrated"}]
    monkeypatch.setattr(inference_devices, "scan", lambda prof=None: {"devices": devs})
    assert platform_deploy.engine_device_env({"gpu_policy": "auto", "gpu_device": "gpu1"}) == {}
