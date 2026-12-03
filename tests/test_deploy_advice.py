"""默认 Ollama、硬件分级和按功能选型的回归测试。"""
from __future__ import annotations

from backend.services import deploy_advice, hardware


def test_reg_binary_memory_size_is_bytes():
    assert hardware._reg_int(b"\x00\x00\x00\x84") == 0x84000000
    assert hardware._reg_int(1073741824) == 1073741824
    assert hardware._reg_int("1024") == 1024


def _prof(vram_gb: float = 0, ram: float = 32, disk: float = 200) -> dict:
    return {
        "cpu": "test", "cores": 8, "ram_total_gb": ram, "ram_free_gb": ram * 0.7,
        "disks": [{"free_gb": disk}], "os": "Windows", "avx2": True,
        "gpus": ([{"name": "Test GPU", "vram_mb": int(vram_gb * 1024), "vendor": "NVIDIA"}]
                 if vram_gb else []),
    }


def test_platform_default_is_ollama():
    a = deploy_advice.advice(_prof(8))
    assert a["platform"]["primary"]["key"] == "ollama"
    assert a["platform"]["primary"]["model"] == "qwen3:8b"
    assert [x["key"] for x in a["platform"]["alternatives"]] == ["llama.cpp", "vllm", "lmstudio"]


def test_all_functions_are_recommended():
    a = deploy_advice.advice(_prof(8))
    ids = [x["id"] for x in a["models"]["functions"]]
    assert ids == ["agent", "text", "code", "vision", "ocr", "embedding",
                   "rerank", "image", "video", "asr", "tts"]
    assert all(x["target"] for x in a["models"]["functions"])


def test_small_gpu_is_treated_as_cpu():
    a = deploy_advice.advice(_prof(1, ram=32))
    assert a["grade"]["level"] == "D+"
    assert "按 CPU" in a["grade"]["text"]
    agent = next(x for x in a["models"]["functions"] if x["id"] == "agent")
    assert agent["target"] == "qwen3:8b"
    assert agent["fit"] == "ok"


def test_24gb_gets_quality_models():
    a = deploy_advice.advice(_prof(24, ram=64))
    assert a["grade"]["level"] == "S"
    agent = next(x for x in a["models"]["functions"] if x["id"] == "agent")
    image = next(x for x in a["models"]["functions"] if x["id"] == "image")
    assert agent["target"] == "qwen3:30b-a3b"
    assert image["target"] == "kolors"
    assert a["platform"]["primary"]["context"] == 32768


def test_low_ram_downgrades_default_model():
    a = deploy_advice.advice(_prof(0, ram=8))
    assert a["platform"]["primary"]["model"] == "qwen3:4b"


def test_image_and_video_are_bad_without_gpu():
    a = deploy_advice.advice(_prof(0, ram=32))
    for key in ("image", "video"):
        item = next(x for x in a["models"]["functions"] if x["id"] == key)
        assert item["fit"] == "bad"
        assert "云端" in item["reason"]


def _ledger_entry(kind: str, usable_mb: int, name: str, local: int = 0,
                   non_local: int = 0) -> dict:
    return {"id": "gpu0", "name": name, "kind": kind, "vendor": "intel",
            "local_budget_mb": local, "non_local_budget_mb": non_local,
            "used_mb": 0, "usable_mb": usable_mb, "source": "dxgi",
            "confidence": "measured", "note": ""}


def test_integrated_ledger_is_named_and_not_filtered():
    prof = _prof(0, ram=16)
    prof["gpu_ledger"] = [_ledger_entry("integrated", 6144, "Intel(R) UHD Graphics 770",
                                        local=128, non_local=8192)]
    a = deploy_advice.advice(prof)
    scene = a["models"]["scene"]
    assert scene["gpu_shared"] is True
    assert "核显" in scene["gpu"]
    assert scene["shared_vram_gb"] >= 5
    assert a["grade"]["level"] == "D+"
    assert "核显" in a["grade"]["text"]
    assert any("核显" in w for w in a["platform"]["warnings"])


def test_discrete_ledger_budget_drives_tier():
    prof = _prof(0, ram=32)
    prof["gpu_ledger"] = [_ledger_entry("discrete", 8192, "RTX 4060", local=8192)]
    a = deploy_advice.advice(prof)
    scene = a["models"]["scene"]
    assert scene["gpu_shared"] is False
    assert scene["vram_gb"] == 8.0
    assert a["grade"]["level"] == "B"


def test_advice_falls_back_to_registry_when_no_ledger():
    a = deploy_advice.advice(_prof(8))
    scene = a["models"]["scene"]
    assert scene["gpu_shared"] is False
    assert scene["vram_gb"] == 8.0
