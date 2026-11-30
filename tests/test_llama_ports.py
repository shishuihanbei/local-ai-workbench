import asyncio
import socket

from backend.services import llama, platform_deploy


def _listening_socket() -> tuple[socket.socket, int]:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    return s, int(s.getsockname()[1])


def test_port_bindable_rejects_port_in_use():
    s, port = _listening_socket()
    try:
        assert llama._port_bindable("127.0.0.1", port) is False
    finally:
        s.close()


def test_choose_port_skips_occupied_preferred():
    s, port = _listening_socket()
    try:
        chosen = llama._choose_port(port)
    finally:
        s.close()
    assert chosen is not None
    assert chosen != port


def test_pick_local_model_ignores_empty_filename(tmp_path, monkeypatch):
    """空 filename 的多模态模型会让 model_file_path 指到 models 目录，
    llama.cpp 会把目录当 GGUF 打开；必须跳过。"""
    rows = [
        {"key": "vl", "filename": "", "installable": 0, "sort": 1},
        {"key": "hf", "filename": "model.safetensors", "installable": 0, "sort": 2},
    ]

    async def fake_fetch_all(*_a, **_kw):
        return rows

    monkeypatch.setattr(platform_deploy, "fetch_all", fake_fetch_all)
    cfg = {"models_dir": str(tmp_path)}
    (tmp_path / "not-a-model.txt").write_text("x", encoding="utf-8")
    assert asyncio.run(platform_deploy._pick_local_model(cfg)) is None


def test_pick_local_model_prefers_real_gguf(tmp_path, monkeypatch):
    rows = [
        {"key": "vl", "filename": "", "installable": 0},
        {"key": "gguf", "filename": "good.gguf", "installable": 1, "total_bytes": 1},
    ]

    async def fake_fetch_all(*_a, **_kw):
        return rows

    monkeypatch.setattr(platform_deploy, "fetch_all", fake_fetch_all)
    (tmp_path / "good.gguf").write_bytes(b"G")
    cfg = {"models_dir": str(tmp_path)}
    assert asyncio.run(platform_deploy._pick_local_model(cfg))["key"] == "gguf"

