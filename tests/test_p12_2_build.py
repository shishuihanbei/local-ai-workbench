"""0.12.2：llama.cpp 构建选择与自动层数/降档回退。

装机挑哪一版、启动给几层、放不下怎么退——都用纯函数验证，不真的下载和启动。
"""
from __future__ import annotations

import asyncio

import pytest

from backend.services import installer, llama


# ------------------------------------------------------------------ 构建
def _asset(name: str) -> dict:
    return {"name": name, "browser_download_url": "https://example.invalid/" + name}


WIN_ASSETS = [
    _asset("llama-b6000-bin-win-cpu-x64.zip"),
    _asset("llama-b6000-bin-win-vulkan-x64.zip"),
    _asset("llama-b6000-bin-win-cuda-12.4-x64.zip"),
    _asset("llama-b6000-bin-win-cudart-12.4-x64.zip"),
    _asset("llama-b6000-bin-win-sycl-x64.zip"),
    _asset("llama-b6000-bin-win-arm64.zip"),
    _asset("llama-b6000-bin-ubuntu-x64.zip"),
]


def test_asset_flavor_reads_backend_from_name():
    assert installer.asset_flavor("llama-b1-bin-win-vulkan-x64.zip") == "vulkan"
    assert installer.asset_flavor("llama-b1-bin-win-sycl-x64.zip") == "sycl"
    assert installer.asset_flavor("llama-b1-bin-win-cudart-12.4-x64.zip") == "cuda"
    assert installer.asset_flavor("llama-b1-bin-win-cpu-x64.zip") == "cpu"
    assert installer.asset_flavor("llama-b1-bin-win-x64.zip") == "cpu"


def test_pick_asset_windows_vulkan():
    picked = installer._pick_asset(WIN_ASSETS, "windows", "vulkan")
    assert picked and "vulkan" in picked["name"]


def test_pick_asset_windows_cpu():
    picked = installer._pick_asset(WIN_ASSETS, "windows", "cpu")
    assert picked and "cpu" in picked["name"]


def test_pick_asset_never_takes_cuda_or_arm_when_not_asked():
    for build in ("cpu", "vulkan", "sycl"):
        picked = installer._pick_asset(WIN_ASSETS, "windows", build)
        name = picked["name"].lower()
        assert "cudart" not in name and "arm" not in name and "ubuntu" not in name


def test_pick_asset_missing_flavor_falls_back_to_cpu():
    only_cpu = [_asset("llama-b1-bin-win-cpu-x64.zip")]
    picked = installer._pick_asset(only_cpu, "windows", "vulkan")
    assert picked and "cpu" in picked["name"]


def test_pick_asset_rejects_other_platform():
    ubuntu_only = [_asset("llama-b1-bin-ubuntu-x64.zip")]
    assert installer._pick_asset(ubuntu_only, "windows", "cpu") is None


def test_pick_asset_linux_prefers_wanted_flavor():
    assets = [_asset("llama-b1-bin-ubuntu-x64.zip"),
              _asset("llama-b1-bin-ubuntu-vulkan-x64.zip")]
    picked = installer._pick_asset(assets, "linux", "vulkan")
    assert picked and "vulkan" in picked["name"]
    cpu = installer._pick_asset(assets, "linux", "cpu")
    assert cpu and "vulkan" not in cpu["name"]


def test_resolve_build_explicit_wins():
    assert installer.resolve_build("cpu")["build"] == "cpu"
    assert installer.resolve_build("vulkan")["build"] == "vulkan"


def test_resolve_build_auto_follows_devices(monkeypatch):
    def fake_scan(prof=None, ttl=30):
        return {"devices": [{"name": "RTX 4060", "vendor": "nvidia", "kind": "discrete",
                             "backends": {"cuda": True, "vulkan": True, "sycl": False}}]}

    monkeypatch.setattr("backend.services.inference_devices.scan", fake_scan)
    choice = installer.resolve_build("auto")
    assert choice["build"] == "vulkan"
    assert "Vulkan" in choice["reason"] or "vulkan" in choice["reason"]


def test_resolve_build_auto_intel_igpu_uses_sycl(monkeypatch):
    def fake_scan(prof=None, ttl=30):
        return {"devices": [{"name": "Intel UHD 770", "vendor": "intel", "kind": "integrated",
                             "backends": {"cuda": False, "vulkan": True, "sycl": True}}]}

    monkeypatch.setattr("backend.services.inference_devices.scan", fake_scan)
    assert installer.resolve_build("auto")["build"] == "sycl"


def test_resolve_build_auto_without_gpu_is_cpu(monkeypatch):
    monkeypatch.setattr("backend.services.inference_devices.scan",
                        lambda *a, **k: {"devices": []})
    choice = installer.resolve_build("auto")
    assert choice["build"] == "cpu"
    assert "没有可用 GPU" in choice["reason"]


def test_resolve_build_auto_unknown_vendor_uses_vulkan(monkeypatch):
    def fake_scan(prof=None, ttl=30):
        return {"devices": [{"name": "Mystery GPU", "vendor": "", "kind": "discrete",
                             "backends": {"cuda": False, "vulkan": True, "sycl": False}}]}

    monkeypatch.setattr("backend.services.inference_devices.scan", fake_scan)
    choice = installer.resolve_build("auto")
    assert choice["build"] == "vulkan"


def test_installed_backends_scans_runtime_files(tmp_path):
    (tmp_path / "ggml-cuda.dll").write_bytes(b"x")
    (tmp_path / "ggml-vulkan.dll").write_bytes(b"x")
    (tmp_path / "ggml-base.dll").write_bytes(b"x")
    assert set(installer.installed_backends(tmp_path)) == {"cuda", "vulkan"}


def test_installed_backends_empty_for_cpu_only(tmp_path):
    (tmp_path / "ggml-cpu.dll").write_bytes(b"x")
    assert installer.installed_backends(tmp_path) == []


def test_installed_backends_missing_dir():
    assert installer.installed_backends("Z:/nope/nope") == []


# ------------------------------------------------------------------ 层数
@pytest.mark.parametrize("ngl,expected", [
    (0, [0]),
    (1, [1, 0]),
    (28, [28, 14, 0]),
    (33, [33, 16, 0]),
])
def test_layer_candidates_descend_to_cpu(ngl, expected):
    assert llama._layer_candidates(ngl) == expected


def test_layer_candidates_are_monotonic():
    seq = llama._layer_candidates(40)
    assert seq == sorted(seq, reverse=True)
    assert seq[-1] == 0


def test_plan_layers_cpu_policy(monkeypatch):
    server = llama.LlamaServer()
    out = server._plan_layers({"gpu_policy": "cpu", "gpu_layers": 99}, __import__("pathlib").Path("x.gguf"))
    assert out["ngl"] == 0


def test_plan_layers_without_devices_keeps_config(monkeypatch):
    from backend.services import hardware, inference_devices
    monkeypatch.setattr(hardware, "profile", lambda: {"ram_free_gb": 8})
    monkeypatch.setattr(inference_devices, "scan", lambda *a, **k: {"devices": []})
    server = llama.LlamaServer()
    out = server._plan_layers({"gpu_policy": "auto", "gpu_layers": 12}, __import__("pathlib").Path("x.gguf"))
    assert out["ngl"] == 12


def test_plan_layers_uses_plan_budget(monkeypatch, tmp_path):
    from backend.routers import system  # noqa: F401  确保 routers 可导入，避免循环依赖
    from backend.services import gpu_memory, hardware, inference_devices
    monkeypatch.setattr(hardware, "profile", lambda: {"ram_free_gb": 16})
    monkeypatch.setattr(inference_devices, "scan", lambda *a, **k: {"devices": [
        {"id": "gpu0", "name": "RTX 4090", "vendor": "nvidia", "kind": "discrete", "luid": "L",
         "backends": {"cuda": True, "vulkan": True},
         "memory": {"dedicated_mb": 24576, "shared_mb": 0, "local_budget_mb": 24000,
                    "local_used_mb": 0, "non_local_budget_mb": 0, "non_local_used_mb": 0,
                    "source": "dxgi", "confidence": "measured"}}]})
    monkeypatch.setattr(gpu_memory, "plan", lambda *a, **k: {
        "device_id": "gpu0", "backend": "vulkan", "ngl": 20, "ctx": 8192,
        "reason": "20/28 层", "level": "partial", "confidence": "measured"})
    server = llama.LlamaServer()
    out = server._plan_layers({"gpu_policy": "auto", "gpu_layers": 0, "ctx": 8192},
                              tmp_path / "m.gguf")
    assert out["ngl"] == 20
    assert "vulkan" in out["reason"]


def test_explicit_gpu_layers_still_wins(monkeypatch):
    from backend.services import gpu_memory, hardware, inference_devices
    monkeypatch.setattr(hardware, "profile", lambda: {"ram_free_gb": 16})
    monkeypatch.setattr(inference_devices, "scan", lambda *a, **k: {"devices": [
        {"id": "gpu0", "name": "GPU", "vendor": "nvidia", "kind": "discrete", "luid": "L",
         "backends": {"vulkan": True}, "memory": {}}]})
    monkeypatch.setattr(gpu_memory, "plan", lambda *a, **k: {"ngl": 5, "backend": "vulkan", "reason": ""})
    server = llama.LlamaServer()
    out = server._plan_layers({"gpu_policy": "auto", "gpu_layers": 30, "ctx": 4096},
                              __import__("pathlib").Path("x.gguf"))
    assert out["ngl"] == 30


def test_launch_command_contains_layers(tmp_path):
    """命令必须带 -ngl；层数由账本算，不再吃固定 0。"""
    server = llama.LlamaServer()
    captured = {}

    class FakePopen:
        def __init__(self, cmd, **kw):
            captured["cmd"] = cmd
            self.pid = 1

        def poll(self):
            return 1          # 立刻“退出”，避免真等 90 秒

    real_popen = llama.subprocess.Popen
    llama.subprocess.Popen = FakePopen
    try:
        ok, _ = asyncio.run(server._launch("llama-server.exe", tmp_path / "m.gguf", 18080,
                                          8192, 6, 17, "k"))
    finally:
        llama.subprocess.Popen = real_popen
    assert ok is False
    cmd = captured["cmd"]
    assert cmd[cmd.index("-ngl") + 1] == "17"
    assert "-c" in cmd and cmd[cmd.index("-c") + 1] == "8192"


# ------------------------------------------------------- 运行时后端判定
def test_runtime_backend_unavailable_gpu_is_cpu():
    lines = [
        "=== 2026-12-03 10:04:16 start port=8080 ngl=9 ===",
        "llama-server.exe -m m.gguf -ngl 9",
        "warning: no usable GPU found, --gpu-layers option will be ignored",
        "warning: one possible reason is that llama.cpp was compiled without GPU support",
        "0.00.829.832 I srv  server_on_li: listening on http://127.0.0.1:8080",
    ]
    out = llama.runtime_backend(lines)
    assert out["backend"] == "cpu"
    assert out["note"]


def test_runtime_backend_clean_log_is_unknown():
    lines = [
        "=== 2026-12-03 10:00:00 start port=8080 ngl=9 ===",
        "0.00.829.832 I srv  server_on_li: listening on http://127.0.0.1:8080",
    ]
    assert llama.runtime_backend(lines)["backend"] == "unknown"


def test_runtime_backend_empty_is_unknown():
    assert llama.runtime_backend([])["backend"] == "unknown"


def test_runtime_backend_only_reads_last_segment():
    """上一轮报过无 GPU，不影响本轮判定：只取最后一段启动记录。"""
    lines = [
        "=== 2026-12-03 09:00:00 start port=8080 ngl=9 ===",
        "warning: no usable GPU found, --gpu-layers option will be ignored",
        "=== 2026-12-03 10:00:00 start port=8080 ngl=9 ===",
        "0.00.829.832 I srv  listening on http://127.0.0.1:8080",
    ]
    assert llama.runtime_backend(lines)["backend"] == "unknown"


def test_runtime_backend_vulkan_positive():
    lines = [
        "=== 2026-12-03 10:00:00 start port=8080 ngl=9 ===",
        "Vulkan0: NVIDIA GeForce RTX 4090 (Vulkan 1.3)",
    ]
    assert llama.runtime_backend(lines)["backend"] == "vulkan"


def test_runtime_backend_cuda_positive():
    lines = [
        "=== 2026-12-03 10:00:00 start port=8080 ngl=9 ===",
        "ggml_cuda_init: found 1 CUDA devices",
    ]
    assert llama.runtime_backend(lines)["backend"] == "cuda"
