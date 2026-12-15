"""UI-04-06 后端契约：Permissions-Policy 必须给自家页面留麦克风，其余仍然全禁。

背景（本阶段实际踩到的坑）：原来写的是 `microphone=()`，等于由应用自己把麦克风封死 ——
`getUserMedia` 与 `SpeechRecognition` 都直接 NotAllowedError，界面上那个语音按钮永远不可能工作。
"""
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]


def _client(tmp_path, monkeypatch) -> TestClient:
    monkeypatch.setenv("WORKBENCH_DATA", str(tmp_path))
    monkeypatch.setenv("WORKBENCH_SECRET", "ui04-06-contract-secret")
    import importlib

    import backend.main as main_module

    importlib.reload(main_module)
    return TestClient(main_module.app)


def test_microphone_allowed_for_self_only(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    resp = client.get("/api/health")
    policy = resp.headers.get("Permissions-Policy", "")
    assert "microphone=(self)" in policy, policy
    assert "microphone=()" not in policy, policy
    assert "*" not in policy, f"不应出现通配放行：{policy}"


def test_geolocation_and_camera_stay_disabled(tmp_path, monkeypatch):
    client = _client(tmp_path, monkeypatch)
    policy = client.get("/api/health").headers.get("Permissions-Policy", "")
    assert "geolocation=()" in policy, policy
    assert "camera=()" in policy, policy