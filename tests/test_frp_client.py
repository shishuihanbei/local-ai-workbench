"""frp 客户端托管：配置生成、端口校验与接口行为。"""
from __future__ import annotations

import asyncio
import zipfile

from backend.services import frp_client


def test_save_and_render_toml_includes_server_and_token(tmp_path, monkeypatch):
    monkeypatch.setattr(frp_client, "CONFIG_PATH", tmp_path / "frp.json")
    monkeypatch.setattr(frp_client, "client_dir", lambda cfg=None: tmp_path / "frp")
    data = frp_client.save({"server_addr": "1.2.3.4", "server_port": 7000,
                            "token": "secret-token", "remote_port": 19100})
    assert data["server_addr"] == "1.2.3.4"
    toml = frp_client.render_toml(port=9100)
    assert 'serverAddr = "1.2.3.4"' in toml
    assert "serverPort = 7000" in toml
    assert 'auth.token = "secret-token"' in toml
    assert "localPort = 9100" in toml
    assert "remotePort = 19100" in toml


def test_blank_token_keeps_previous_value(tmp_path, monkeypatch):
    monkeypatch.setattr(frp_client, "CONFIG_PATH", tmp_path / "frp.json")
    frp_client.save({"server_addr": "frp.example.com", "token": "keep-me"})
    frp_client.save({"token": ""})
    assert frp_client.load()["token"] == "keep-me"
    assert frp_client.load()["server_addr"] == "frp.example.com"


def test_invalid_ports_fall_back_to_defaults(tmp_path, monkeypatch):
    monkeypatch.setattr(frp_client, "CONFIG_PATH", tmp_path / "frp.json")
    data = frp_client.save({"server_addr": "x", "server_port": 70000, "remote_port": "abc"})
    assert data["server_port"] == 7000
    assert data["remote_port"] == 19100


def test_write_toml_lands_beside_frpc(tmp_path, monkeypatch):
    monkeypatch.setattr(frp_client, "CONFIG_PATH", tmp_path / "frp.json")
    monkeypatch.setattr(frp_client, "client_dir", lambda cfg=None: tmp_path / "frp")
    frp_client.save({"server_addr": "10.0.0.1"})
    path = frp_client.write_toml(port=9100)
    assert path.name == "frpc.toml"
    assert path.exists()
    assert 'serverAddr = "10.0.0.1"' in path.read_text("utf-8")


def test_start_without_server_addr_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(frp_client, "CONFIG_PATH", tmp_path / "frp.json")
    monkeypatch.setattr(frp_client, "client_bin", lambda cfg=None: tmp_path / "frpc")
    frp_client.save({"server_addr": ""})
    ok, msg = frp_client.client.start()
    assert ok is False
    assert "VPS 地址" in msg


def test_start_without_binary_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setattr(frp_client, "CONFIG_PATH", tmp_path / "frp.json")
    monkeypatch.setattr(frp_client, "client_bin", lambda cfg=None: None)
    frp_client.save({"server_addr": "1.2.3.4"})
    ok, msg = frp_client.client.start()
    assert ok is False
    assert "frpc" in msg


def test_api_status_and_config_roundtrip(client, admin_token, tmp_path, monkeypatch):
    from tests.conftest import auth
    monkeypatch.setattr(frp_client, "CONFIG_PATH", tmp_path / "frp.json")
    monkeypatch.setattr(frp_client, "client_dir", lambda cfg=None: tmp_path / "frp")

    r = client.get("/api/tunnel/frp", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    assert "running" in r.json()

    r = client.post("/api/tunnel/frp/config", headers=auth(admin_token), json={
        "server_addr": "frp.example.com", "server_port": 7000,
        "token": "abc", "remote_port": 19100,
    })
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["status"]["server_addr"] == "frp.example.com"
    assert data["status"]["public_url"] == "http://frp.example.com:19100"
    assert data["config_path"].endswith("frpc.toml")
    assert data["status"]["token_set"] is True


def test_api_start_without_address_returns_400(client, admin_token, tmp_path, monkeypatch):
    from tests.conftest import auth
    monkeypatch.setattr(frp_client, "CONFIG_PATH", tmp_path / "frp.json")
    monkeypatch.setattr(frp_client, "client_dir", lambda cfg=None: tmp_path / "frp")
    monkeypatch.setattr(frp_client, "client_bin", lambda cfg=None: tmp_path / "frpc")
    r = client.post("/api/tunnel/frp/start", headers=auth(admin_token), json={"server_addr": ""})
    assert r.status_code == 400
    assert "VPS 地址" in r.json()["detail"]


def test_install_short_circuits_when_frpc_exists(tmp_path, monkeypatch):
    """已经装过就别再去下载（新装机器以外都不会走网络）。"""
    binp = tmp_path / "frpc"
    binp.write_bytes(b"stub")
    monkeypatch.setattr(frp_client, "client_bin", lambda cfg=None: binp)
    out = asyncio.run(frp_client.install())
    assert out["ok"] is True
    assert out["installed"] is True
    assert "无需下载" in out["msg"]


def test_extract_member_picks_only_frpc(tmp_path, monkeypatch):
    """官方包里带 frps 和一堆文档，只取 frpc 落盘。"""
    monkeypatch.setattr(frp_client, "NAME", "frpc.exe")
    archive = tmp_path / "frp.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("frp_0.72.0_windows_amd64/frps.exe", "server")
        zf.writestr("frp_0.72.0_windows_amd64/frpc.exe", "client-bytes")
        zf.writestr("frp_0.72.0_windows_amd64/README.md", "docs")
    dest = tmp_path / "frpc.exe"
    assert frp_client._extract_member(archive, dest) == "frp_0.72.0_windows_amd64/frpc.exe"
    assert dest.read_bytes() == b"client-bytes"
    assert not (tmp_path / "frps.exe").exists()


def test_api_install_reports_installed(client, admin_token, tmp_path, monkeypatch):
    from tests.conftest import auth
    binp = tmp_path / "frpc"
    binp.write_bytes(b"stub")
    monkeypatch.setattr(frp_client, "client_bin", lambda cfg=None: binp)
    r = client.post("/api/tunnel/frp/install", headers=auth(admin_token))
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
