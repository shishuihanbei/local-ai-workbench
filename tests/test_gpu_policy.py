"""显卡调度策略：三档判定、接口读写、创作租期与对话降档。"""
from __future__ import annotations

import pytest

from backend.services import gpu_memory, gpu_policy


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


@pytest.fixture(autouse=True)
def _clean():
    gpu_policy.reset_activity()
    gpu_memory.clear_reservations()
    yield
    gpu_policy.reset_activity()
    gpu_memory.clear_reservations()


# ---------- 纯判定 ----------


def test_chat_mode_lets_chat_in_and_queues_creation():
    chat = gpu_policy.decide("chat", 8000, 1000, "chat")
    assert chat["verdict"] == "grant"
    create = gpu_policy.decide("creation", 8000, 1000, "chat")
    assert create["verdict"] == "defer"
    assert "聊天优先" in create["reason"]
    # 装得下就放行，不搞一刀切
    assert gpu_policy.decide("creation", 800, 4096, "chat")["verdict"] == "grant"


def test_creation_mode_downgrades_chat_instead_of_blocking():
    verdict = gpu_policy.decide("chat", 8000, 2048, "creation")
    assert verdict["verdict"] == "downgrade"
    assert verdict["layers_ratio"] == 0.5
    assert gpu_policy.decide("creation", 8000, 8192, "creation")["verdict"] == "grant"


def test_auto_mode_follows_who_is_running():
    # 对话刚用过卡 → 创作排队
    busy = gpu_policy.decide("creation", 8000, 1024, "auto", chat_idle_s=0)
    assert busy["verdict"] == "defer"
    assert "对话正在用显卡" in busy["reason"]
    # 创作刚用过卡 → 对话降档
    downgrade = gpu_policy.decide("chat", 8000, 1024, "auto", creation_idle_s=0)
    assert downgrade["verdict"] == "downgrade"
    # 都闲着、显存够 → 直接放行
    assert gpu_policy.decide("creation", 512, 4096, "auto")["verdict"] == "grant"


def test_zero_need_never_queues():
    assert gpu_policy.decide("creation", 0, 0, "chat")["verdict"] == "grant"


def test_unknown_kind_and_local_url():
    with pytest.raises(ValueError):
        gpu_policy.decide("render", 100, 100, "auto")
    assert gpu_policy.is_local_url("http://127.0.0.1:8188")
    assert gpu_policy.is_local_url("http://localhost:8188/")
    assert not gpu_policy.is_local_url("https://comfy.example.com")


# ---------- 接口 ----------


def test_policy_api_round_trip(client, admin_token):
    h = auth(admin_token)
    data = client.get("/api/admin/gpu/policy", headers=h).json()
    assert data["mode"] in gpu_policy.MODES
    assert {m["value"] for m in data["modes"]} == set(gpu_policy.MODES)

    r = client.put("/api/admin/gpu/policy", headers=h, json={"mode": "chat"})
    assert r.status_code == 200, r.text
    assert r.json()["mode"] == "chat"

    r = client.put("/api/admin/gpu/policy", headers=h, json={"mode": "nope"})
    assert r.status_code == 400
    assert r.json()["code"] == "gpu_policy_invalid"

    # 收尾：别把测试里的档位留给其它用例
    client.put("/api/admin/gpu/policy", headers=h, json={"mode": "auto"})


# ---------- 租期与降档 ----------


@pytest.mark.asyncio
async def test_creation_session_blocks_under_chat_mode(monkeypatch):
    monkeypatch.setattr(gpu_policy, "free_vram_mb",
                        lambda preferred="": {"mb": 1024, "device_id": "gpu-0", "note": ""})
    monkeypatch.setattr(gpu_policy, "current_mode", _async("chat"))
    with pytest.raises(gpu_policy.GpuBusy) as exc:
        async with gpu_policy.creation_session(4096):
            pass
    assert "聊天优先" in str(exc.value)
    assert gpu_memory.reservations() == {}


@pytest.mark.asyncio
async def test_creation_session_reserves_and_releases(monkeypatch):
    monkeypatch.setattr(gpu_policy, "free_vram_mb",
                        lambda preferred="": {"mb": 16384, "device_id": "gpu-0", "note": ""})
    monkeypatch.setattr(gpu_policy, "current_mode", _async("auto"))
    async with gpu_policy.creation_session(4096, owner="creation:test"):
        held = gpu_memory.reservations()
        assert held["creation:test"]["mb"] == 4096
        assert held["creation:test"]["device_id"] == "gpu-0"
    assert gpu_memory.reservations() == {}


@pytest.mark.asyncio
async def test_chat_layer_hint_halves_under_creation_priority(monkeypatch):
    monkeypatch.setattr(gpu_policy, "current_mode", _async("creation"))
    hint = await gpu_policy.chat_layer_hint(20, need_mb=8192, free_mb=1024)
    assert hint["verdict"] == "downgrade"
    assert hint["ngl"] == 10
    assert "创作优先" in hint["reason"]

    monkeypatch.setattr(gpu_policy, "current_mode", _async("chat"))
    full = await gpu_policy.chat_layer_hint(20, need_mb=8192, free_mb=1024)
    assert full == {"ngl": 20, "verdict": "grant", "reason": ""}


def _async(value):
    async def _inner(*args, **kwargs):
        return value
    return _inner


def test_creation_busy_tracks_reservation_and_recent_activity():
    """对话降档只看「创作是否真在占卡」，避免没人在跑也降档。"""
    gpu_memory.clear_reservations()
    gpu_policy.reset_activity()
    assert gpu_policy.creation_busy() is False
    gpu_policy.note_activity("creation")
    assert gpu_policy.creation_busy() is True
    gpu_policy.reset_activity()
    gpu_memory.reserve("image:test", "gpu0", 256)
    assert gpu_policy.creation_busy() is True
    gpu_memory.clear_reservations()
    assert gpu_policy.creation_busy() is False
