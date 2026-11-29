"""穿透客户端下载：组件清单、已下载判定与接口行为。"""
from __future__ import annotations

import asyncio

import pytest

from backend.config import IS_WINDOWS
from backend.services import tunnel_install as ti


def test_component_providers_are_downloadable(tmp_path, monkeypatch):
    monkeypatch.setattr(ti, "installer_dir", lambda cfg=None: tmp_path)
    for pid in ("cloudflare", "frp"):
        assert ti.downloadable(pid) is True
    for pid in ("tailscale", "zerotier", "netbird"):
        assert ti.downloadable(pid) is IS_WINDOWS
    # 网络条件类方案没有可下载的组件
    for pid in ("ipv6", "ipv4", "frp_cn"):
        assert ti.downloadable(pid) is False


def test_downloaded_flips_when_package_lands(tmp_path, monkeypatch):
    monkeypatch.setattr(ti, "installer_dir", lambda cfg=None: tmp_path)
    assert ti.downloaded("tailscale") is False
    path = ti.package_path("tailscale")
    assert path is not None and path.parent == tmp_path
    path.write_bytes(b"msi-bytes")
    assert ti.downloaded("tailscale") is True


def test_empty_package_file_is_not_counted(tmp_path, monkeypatch):
    monkeypatch.setattr(ti, "installer_dir", lambda cfg=None: tmp_path)
    ti.package_path("zerotier").write_bytes(b"")
    assert ti.downloaded("zerotier") is False


def test_portable_provider_delegates_to_existing_downloader(monkeypatch):
    async def fake_download():
        return {"ok": True, "msg": "已下载到 platforms/cloudflared"}

    monkeypatch.setattr(ti.tunnel, "download_cloudflared", fake_download)
    out = asyncio.run(ti.run("cloudflare"))
    assert out["ok"] is True
    assert out["stage"] == "installed"
    assert "platforms/cloudflared" in out["msg"]


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows 系统安装包才走下载 / 安装流程")
def test_installer_download_only_marks_downloaded(tmp_path, monkeypatch):
    async def fake_fetch(pid, force=False):
        ti.package_path(pid).write_bytes(b"msi")
        return {"ok": True, "stage": "downloaded", "package": str(ti.package_path(pid)),
                "msg": "已下载"}

    monkeypatch.setattr(ti, "installer_dir", lambda cfg=None: tmp_path)
    monkeypatch.setattr(ti, "_fetch_installer", fake_fetch)
    out = asyncio.run(ti.run("tailscale", action="download"))
    assert out["ok"] is True
    assert out["stage"] == "downloaded"


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows 系统安装包才走下载 / 安装流程")
def test_install_failure_keeps_downloaded_stage(tmp_path, monkeypatch):
    monkeypatch.setattr(ti, "installer_dir", lambda cfg=None: tmp_path)
    ti.package_path("netbird").write_bytes(b"exe")
    monkeypatch.setattr(ti, "_run_installer", lambda pid: (False, "安装包返回 1603：需要管理员权限"))
    out = asyncio.run(ti.run("netbird", action="install"))
    assert out["ok"] is False
    assert out["stage"] == "downloaded"
    assert "管理员权限" in out["msg"]


@pytest.mark.skipif(not IS_WINDOWS, reason="Windows 系统安装包才走下载 / 安装流程")
def test_install_success_marks_installed(tmp_path, monkeypatch):
    monkeypatch.setattr(ti, "installer_dir", lambda cfg=None: tmp_path)
    ti.package_path("tailscale").write_bytes(b"msi")
    monkeypatch.setattr(ti, "_run_installer", lambda pid: (True, "安装完成"))
    out = asyncio.run(ti.run("tailscale", action="install"))
    assert out["ok"] is True
    assert out["stage"] == "installed"


def test_network_condition_provider_reports_no_component():
    out = asyncio.run(ti.run("ipv6"))
    assert out["ok"] is False
    assert out["stage"] == "none"
    assert "自备" in out["msg"]


def test_api_install_rejects_unknown_provider(client, admin_token):
    from tests.conftest import auth
    r = client.post("/api/tunnel/install", headers=auth(admin_token), json={"provider": "nope"})
    assert r.status_code == 400


def test_api_install_on_condition_provider_is_explained(client, admin_token):
    from tests.conftest import auth
    r = client.post("/api/tunnel/install", headers=auth(admin_token), json={"provider": "ipv4"})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is False
    assert "state" in r.json()


def test_catalog_exposes_install_flags(client, admin_token):
    from tests.conftest import auth
    r = client.get("/api/tunnel/options", headers=auth(admin_token))
    assert r.status_code == 200
    items = {p["id"]: p for p in r.json()["options"]}
    assert items["cloudflare"]["downloadable"] is True
    assert items["ipv6"]["downloadable"] is False
    assert "downloaded" in items["tailscale"]
    assert "package" in items["tailscale"]
