"""0.13.0：显存预留接入 llama 引擎生命周期。

装载成功后按 owner=模型 key 登记设备预留；停止 / 换模型释放；
同一 owner 重复装载覆盖，不叠加。桩进程与桩启动，不真下载、真启动。
"""
from __future__ import annotations

import asyncio
import struct
from pathlib import Path

from backend.services import gpu_memory, llama


def _write_gguf(path: Path) -> Path:
    def s(t: str) -> bytes:
        raw = t.encode("utf-8")
        return struct.pack("<Q", len(raw)) + raw

    kvs = [
        ("general.architecture", 8, s("qwen2")),
        ("qwen2.block_count", 4, struct.pack("<I", 28)),
        ("qwen2.embedding_length", 4, struct.pack("<I", 3584)),
        ("qwen2.attention.head_count", 4, struct.pack("<I", 28)),
        ("qwen2.attention.head_count_kv", 4, struct.pack("<I", 4)),
    ]
    body = b"".join(s(k) + struct.pack("<I", t) + v for k, t, v in kvs)
    head = b"GGUF" + struct.pack("<I", 3) + struct.pack("<Q", 0) + struct.pack("<Q", len(kvs))
    path.write_bytes(head + body + b"\0" * (32 * 1024 * 1024))
    return path


def _device() -> dict:
    return {
        "id": "gpu0", "name": "Test GPU", "vendor": "nvidia", "kind": "discrete",
        "luid": "L0", "backends": {"vulkan": True},
        "memory": {"dedicated_mb": 8192, "shared_mb": 0, "local_budget_mb": 8192,
                   "local_used_mb": 0, "non_local_budget_mb": 0, "non_local_used_mb": 0,
                   "source": "dxgi", "confidence": "measured"},
    }


def test_plan_passthrough_gpu_budget(tmp_path: Path):
    gpu_memory.clear_reservations()
    path = _write_gguf(tmp_path / "m.gguf")
    plan = gpu_memory.plan([_device()], path, 8192, policy="auto", ram_free_mb=24000)
    assert "need_gpu_mb" in plan and plan["need_gpu_mb"] >= 0
    assert "kv_mb" in plan
    gpu_memory.clear_reservations()


def _patch_start_deps(monkeypatch, model: Path, plan: dict) -> llama.LlamaServer:
    server = llama.LlamaServer()

    async def fake_fetch_one(sql, params):
        return {"installable": 1, "filename": "m.gguf", "total_bytes": 0, "label": "M"}

    monkeypatch.setattr(llama, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(llama, "model_file_path", lambda cfg, fn: model)
    monkeypatch.setattr(llama, "llama_executable", lambda cfg: "llama-server.exe")
    monkeypatch.setattr(llama, "load_config", lambda: {
        "ctx": 8192, "threads": 6, "upstream_port": 8080, "upstream_key": "k",
        "gpu_policy": "auto", "gpu_layers": 0, "gpu_device": ""})
    monkeypatch.setattr("backend.config.save_config", lambda cfg: None)
    monkeypatch.setattr(server, "_plan_layers",
                        lambda cfg, path: {"ngl": plan["ngl"], "plan": plan, "reason": ""})

    async def fake_launch(*a, **k):
        return True, ""

    monkeypatch.setattr(server, "_launch", fake_launch)
    return server


def test_start_reserves_and_stop_releases(monkeypatch, tmp_path: Path):
    gpu_memory.clear_reservations()
    model = _write_gguf(tmp_path / "m.gguf")
    plan = {"device_id": "gpu0", "backend": "vulkan", "ngl": 9,
            "need_gpu_mb": 400, "kv_mb": 96}
    server = _patch_start_deps(monkeypatch, model, plan)

    ok, msg = asyncio.run(server.start("m1"))
    assert ok, msg
    res = gpu_memory.reservations().get("m1")
    assert res and res["device_id"] == "gpu0" and res["mb"] == 400

    asyncio.run(server.stop())
    assert "m1" not in gpu_memory.reservations()
    gpu_memory.clear_reservations()


def test_switch_releases_old_owner(monkeypatch, tmp_path: Path):
    gpu_memory.clear_reservations()
    model = _write_gguf(tmp_path / "m.gguf")
    plan1 = {"device_id": "gpu0", "backend": "vulkan", "ngl": 9,
             "need_gpu_mb": 400, "kv_mb": 96}
    plan2 = {"device_id": "gpu0", "backend": "vulkan", "ngl": 4,
             "need_gpu_mb": 220, "kv_mb": 96}
    server = _patch_start_deps(monkeypatch, model, plan1)

    ok, _ = asyncio.run(server.start("m1"))
    assert ok

    monkeypatch.setattr(server, "_plan_layers",
                        lambda cfg, path: {"ngl": 4, "plan": plan2, "reason": ""})
    ok, _ = asyncio.run(server.start("m2"))
    assert ok

    res = gpu_memory.reservations()
    assert "m1" not in res and res.get("m2", {}).get("mb") == 220
    asyncio.run(server.stop())
    gpu_memory.clear_reservations()


def test_usage_groups_by_device():
    """占用汇总：按设备合计、按金额倒序、能按设备过滤，释放后归零。"""
    gpu_memory.clear_reservations()
    gpu_memory.reserve("m-small", "gpu1", 200, note="4 层")
    gpu_memory.reserve("m-big", "gpu0", 900, note="9 层 · vulkan")
    gpu_memory.reserve("m-mid", "gpu0", 300)

    allv = gpu_memory.usage()
    assert allv["count"] == 3 and allv["mb"] == 1400
    assert [r["owner"] for r in allv["items"]] == ["m-big", "m-mid", "m-small"]

    gpu0 = gpu_memory.usage("gpu0")
    assert gpu0["mb"] == 1200 and gpu0["count"] == 2
    assert gpu_memory.usage("gpu9")["mb"] == 0

    gpu_memory.reserve("m-mid", "gpu0", 350)  # 同 owner 覆盖不叠加
    assert gpu_memory.usage("gpu0")["mb"] == 1250

    gpu_memory.release("m-big")
    gpu_memory.release("m-mid")
    gpu_memory.release("m-small")
    assert gpu_memory.usage()["count"] == 0 and gpu_memory.usage()["mb"] == 0
    gpu_memory.clear_reservations()


def _device_pair() -> list[dict]:
    a = _device()
    b = _device()
    b["id"] = "gpu1"
    b["luid"] = "L1"
    return [a, b]


def test_placement_prefers_free_card(tmp_path: Path):
    """两张同级卡：默认先用第一张；第一张被占满时改投第二张并说明原因。"""
    gpu_memory.clear_reservations()
    model = _write_gguf(tmp_path / "m.gguf")
    devices = _device_pair()

    free = gpu_memory.placement(devices, model, 8192)
    assert free["device_id"] == "gpu0" and free["level"] in ("full", "partial")
    assert len(free["candidates"]) == 2

    gpu_memory.reserve("big-model", "gpu0", 7300, note="占满")
    busy = gpu_memory.placement(devices, model, 8192)
    assert busy["device_id"] == "gpu1", busy
    assert busy["level"] in ("full", "partial")
    assert "gpu0" in busy["reason"] and "已占" in busy["reason"]

    # 指定设备就尊重指定，不改派
    pinned = gpu_memory.placement(devices, model, 8192, preferred="gpu0")
    assert pinned["device_id"] == "gpu0" and pinned["pinned"] is True
    gpu_memory.clear_reservations()


def test_plan_reports_candidates_and_choice(tmp_path: Path):
    """plan 要带出候选与选卡理由，装载方能解释「为什么是这张卡」。"""
    gpu_memory.clear_reservations()
    model = _write_gguf(tmp_path / "m.gguf")
    devices = _device_pair()
    gpu_memory.reserve("other", "gpu0", 7300)
    plan = gpu_memory.plan(devices, model, 8192, policy="auto", ram_free_mb=24000)
    assert plan["device_id"] == "gpu1"
    assert len(plan["candidates"]) == 2
    assert plan["reason"]
    gpu_memory.clear_reservations()


def test_placement_ranking_follows_real_choice(tmp_path: Path):
    """大卡被占一半仍比小卡能放更多层：排序要跟真实选卡一致，不能只按「谁更闲」。"""
    gpu_memory.clear_reservations()
    model = _write_gguf(tmp_path / "m.gguf")
    big = _device()
    small = _device()
    small["id"], small["luid"] = "gpu1", "L1"
    small["memory"] = {**small["memory"], "dedicated_mb": 1024, "local_budget_mb": 1024}
    gpu_memory.reserve("half", "gpu0", 3000)

    place = gpu_memory.placement([big, small], model, 8192, ram_free_mb=24000)
    assert place["device_id"] == "gpu0", place
    assert place["ranking"][0] == "gpu0"
    assert place["ranking"][-1] == "gpu1"
    gpu_memory.clear_reservations()


def _patch_launch(monkeypatch, server: llama.LlamaServer, ok_at: set[int]) -> list[int]:
    calls: list[int] = []

    async def fake_launch(exe, path, port, ctx, threads, layers, api_key):
        calls.append(int(layers))
        return (int(layers) in ok_at), ("boom" if int(layers) not in ok_at else "")

    monkeypatch.setattr(server, "_launch", fake_launch)
    return calls


def test_reserve_uses_actual_layers(monkeypatch, tmp_path: Path):
    """降档成功后，账本按真正装载的层数记，不按计划层数记。"""
    gpu_memory.clear_reservations()
    model = _write_gguf(tmp_path / "m.gguf")
    plan = {"device_id": "gpu0", "backend": "vulkan", "ngl": 9, "need_gpu_mb": 900,
            "kv_mb": 96, "per_layer_mb": 40, "runtime_mb": 512, "layers": 28}
    server = _patch_start_deps(monkeypatch, model, plan)
    calls = _patch_launch(monkeypatch, server, ok_at={4})

    ok, _ = asyncio.run(server.start("m1"))
    assert ok
    assert calls == [9, 4]
    res = gpu_memory.reservations().get("m1")
    assert res and res["mb"] == 4 * 40 + 96 + 512
    assert "4 层" in res["note"]
    asyncio.run(server.stop())
    gpu_memory.clear_reservations()


def test_cpu_fallback_reserves_nothing(monkeypatch, tmp_path: Path):
    """一路降到 0 层（纯 CPU）也起来了：这份模型一分显存都没占，账本不能凭空记一笔。"""
    gpu_memory.clear_reservations()
    model = _write_gguf(tmp_path / "m.gguf")
    plan = {"device_id": "gpu0", "backend": "vulkan", "ngl": 9, "need_gpu_mb": 900,
            "kv_mb": 96, "per_layer_mb": 40, "runtime_mb": 512, "layers": 28}
    server = _patch_start_deps(monkeypatch, model, plan)
    calls = _patch_launch(monkeypatch, server, ok_at={0})

    ok, msg = asyncio.run(server.start("m1"))
    assert ok, msg
    assert calls == [9, 4, 0]
    assert "m1" not in gpu_memory.reservations()
    asyncio.run(server.stop())
    gpu_memory.clear_reservations()


def test_no_reserve_when_runtime_says_cpu(monkeypatch, tmp_path: Path):
    """进程起来了、但运行时自陈没用上 GPU：这份显存没被占，不能登记。"""
    gpu_memory.clear_reservations()
    model = _write_gguf(tmp_path / "m.gguf")
    plan = {"device_id": "gpu0", "backend": "vulkan", "ngl": 9, "need_gpu_mb": 900,
            "kv_mb": 96, "per_layer_mb": 40, "runtime_mb": 512, "layers": 28}
    server = _patch_start_deps(monkeypatch, model, plan)
    _patch_launch(monkeypatch, server, ok_at={9})
    monkeypatch.setattr(llama, "runtime_backend",
                        lambda tail: {"backend": "cpu", "note": "no usable GPU found"})

    ok, msg = asyncio.run(server.start("m1"))
    assert ok, msg
    assert "未登记显存预留" in msg
    assert "m1" not in gpu_memory.reservations()
    asyncio.run(server.stop())
    gpu_memory.clear_reservations()


def test_status_releases_orphan_reservation(monkeypatch):
    """进程被外部杀掉后，status 不能继续挂着那笔预留。"""
    gpu_memory.clear_reservations()
    server = llama.LlamaServer()
    server.model_key = "m-orphan"
    gpu_memory.reserve("m-orphan", "gpu0", 700, note="9 层 · vulkan")

    st = asyncio.run(server.status(probe_external=False))
    assert st["running"] is False
    assert "m-orphan" not in gpu_memory.reservations()
    gpu_memory.clear_reservations()
