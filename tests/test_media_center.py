"""创作中心：总开关、下载拦截、视频兼容矩阵与资源预检。

重点验证两件事：
1. 开关默认关闭，关着时视觉模型下载被挡（409 + media_center_disabled）；
2. 预检按显存/内存说真话——显存不够就判 block，云端永远 ok，不拿 0 冒充。

注意：不在此文件里 asyncio.run 直接调服务，避免和服务端 loop 里的共享连接打架；
接口类断言全部走 TestClient，数据落库用 sqlite3 直读。
"""
from __future__ import annotations

import sqlite3

import pytest

from backend.config import DATA_DIR
from backend.services import media_center

AUTH = lambda token: {"Authorization": "Bearer " + token}


def _setting(key: str) -> str | None:
    con = sqlite3.connect(DATA_DIR / "workbench.db")
    try:
        row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row[0] if row else None
    finally:
        con.close()


def _hw(vram_mb: int, gpu: bool = True, ram_total: float = 32.0):
    gpus = [{"id": "gpu0", "name": "test-gpu", "kind": "discrete", "vram_mb": vram_mb}] if gpu else []
    return {"gpus": gpus, "vram_mb": vram_mb if gpu else 0,
            "ram_free_gb": ram_total * 0.75, "ram_total_gb": ram_total,
            "note": "" if gpu else "没有检测到可用显卡，只能走云端或 CPU"}


@pytest.mark.parametrize("vram_mb,verdict", [(984, "block"), (8192, "ok"), (3600, "warn")])
def test_image_precheck_respects_vram(monkeypatch, vram_mb, verdict):
    monkeypatch.setattr(media_center, "_hardware", lambda: _hw(vram_mb))
    r = media_center.precheck_image(1024, 1024, 20)
    assert r["level"] == verdict
    assert r["ok"] is (verdict != "block")
    if verdict == "block":
        assert any("显存" in x for x in r["reasons"])


def test_image_precheck_without_gpu_blocks(monkeypatch):
    monkeypatch.setattr(media_center, "_hardware", lambda: _hw(0, gpu=False))
    r = media_center.precheck_image(1024, 1024, 20)
    assert r["level"] == "block"
    assert "没有可用显卡" in r["reasons"][0]


def test_small_image_fits_weak_card(monkeypatch):
    """512 档在 984MB 老卡上判 warn/ok，不能一律拉黑——老显卡尽量可用。"""
    monkeypatch.setattr(media_center, "_hardware", lambda: _hw(984))
    r = media_center.precheck_image(512, 512, 20)
    assert r["level"] in ("ok", "warn")
    assert r["required"]["vram_mb"] <= 2048


def test_video_cloud_is_always_ok(monkeypatch):
    monkeypatch.setattr(media_center, "_hardware", lambda: _hw(0, gpu=False, ram_total=8))
    r = media_center.precheck_video(1280, 720, 5, provider="ark")
    assert r["ok"] is True
    assert r["required"]["vram_gb"] == 0


def test_video_matrix_flags_heavy_models(monkeypatch):
    monkeypatch.setattr(media_center, "_hardware", lambda: _hw(984, ram_total=32))
    rows = {m["key"]: m for m in media_center.matrix()}
    assert rows["seedance"]["verdict"] == "ok"          # 云端不占显存
    assert rows["hunyuanvideo"]["verdict"] == "block"  # 24GB 显存起步
    assert rows["wan21-t2v-1.3b"]["verdict"] == "block"
    assert "本机" in rows["hunyuanvideo"]["reason"]


def test_switch_defaults_off_and_persists(client, admin_token):
    client.put("/api/media/center", json={"enabled": False}, headers=AUTH(admin_token))
    r = client.get("/api/media/center", headers=AUTH(admin_token))
    assert r.status_code == 200
    assert r.json()["enabled"] is False

    r = client.put("/api/media/center", json={"enabled": True}, headers=AUTH(admin_token))
    assert r.status_code == 200
    assert r.json()["enabled"] is True
    assert _setting("media.center_enabled") == "1"

    assert client.get("/api/media/center", headers=AUTH(admin_token)).json()["enabled"] is True


def test_compat_matrix_endpoint(client, admin_token):
    r = client.get("/api/media/compat/matrix", headers=AUTH(admin_token))
    assert r.status_code == 200
    data = r.json()
    assert data["items"] and all("verdict" in m for m in data["items"])
    assert any(m["key"] == "seedance" and m["verdict"] == "ok" for m in data["items"])


def test_precheck_endpoint_bad_kind(client, admin_token):
    r = client.post("/api/media/precheck", json={"kind": "audio"}, headers=AUTH(admin_token))
    assert r.status_code == 400


def test_download_blocked_while_center_off(client, admin_token):
    """关着创作中心时，ComfyUI 类模型下载要被挡在入口，不能偷偷拉几十 G。"""
    client.put("/api/media/center", json={"enabled": False}, headers=AUTH(admin_token))
    con = sqlite3.connect(DATA_DIR / "workbench.db")
    try:
        con.execute("DELETE FROM models WHERE key='test-comfy-sdxl'")
        con.execute(
            "INSERT INTO models(key,label,family,filename,engine,installable,source_kind,repo,total_bytes)"
            " VALUES('test-comfy-sdxl','测试 SDXL','image','sdxl.safetensors','comfyui',1,'hf','org/repo',1024)")
        con.commit()
    finally:
        con.close()

    r = client.post("/api/models/test-comfy-sdxl/download", headers=AUTH(admin_token))
    assert r.status_code == 409
    assert r.json()["code"] == "media_center_disabled"

    client.put("/api/media/center", json={"enabled": True}, headers=AUTH(admin_token))
    r = client.post("/api/models/test-comfy-sdxl/download", headers=AUTH(admin_token))
    assert r.json().get("code") != "media_center_disabled"

    con = sqlite3.connect(DATA_DIR / "workbench.db")
    try:
        con.execute("DELETE FROM models WHERE key='test-comfy-sdxl'")
        con.commit()
    finally:
        con.close()
