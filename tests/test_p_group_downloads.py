"""P 组：HF revision 固定、镜像交叉校验、ETag→SHA-256。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.services import downloader, hf_models


def test_sha_from_etag_only_accepts_sha256():
    good = "a" * 64
    assert downloader._sha_from_etag(f'"{good}"') == good
    assert downloader._sha_from_etag(f'W/"sha256:{good}"') == good
    assert downloader._sha_from_etag('"' + "b" * 32 + '"') == ""       # MD5
    assert downloader._sha_from_etag("W/weak") == ""


def test_hf_provider_pins_revision_and_quotes_path():
    url = downloader._probe_url({
        "kind": "huggingface", "repo": "org/model", "revision": "abc123",
        "file": "sub dir/权重.gguf", "endpoint": "https://hf-mirror.com/",
    })
    assert url == ("https://hf-mirror.com/org/model/resolve/abc123/"
                   "sub%20dir/%E6%9D%83%E9%87%8D.gguf")


def test_resolve_revision_prefers_pinned_sha(monkeypatch):
    def fake(repo: str, endpoint: str, token: str):
        if endpoint == "https://hf-mirror.com":
            return {"sha": "c" * 40, "total": 123, "error": ""}
        return {"sha": "", "total": 0, "error": "ConnectTimeout"}
    monkeypatch.setattr(hf_models, "_remote_info", fake)
    got = hf_models._resolve_revision("org/model", {"hf_endpoint": "https://hf-mirror.com"}, "")
    assert got["endpoint"] == "https://hf-mirror.com"
    assert got["revision"] == "c" * 40
    assert got["total"] == 123
    assert got["verified"] is False        # 官方没连上就不谎称已交叉校验


def test_resolve_revision_rejects_mirror_drift(monkeypatch):
    def fake(repo: str, endpoint: str, token: str):
        if endpoint == "https://hf-mirror.com":
            return {"sha": "d" * 40, "total": 1, "error": ""}
        return {"sha": "e" * 40, "total": 1, "error": ""}
    monkeypatch.setattr(hf_models, "_remote_info", fake)
    with pytest.raises(ValueError, match="镜像 revision"):
        hf_models._resolve_revision("org/model", {"hf_endpoint": "https://hf-mirror.com"}, "")


def test_resolve_revision_uses_official_sha_when_mirror_has_none(monkeypatch):
    def fake(repo: str, endpoint: str, token: str):
        if endpoint == "https://hf-mirror.com":
            return {"sha": "", "total": 10, "error": ""}
        return {"sha": "f" * 40, "total": 10, "error": ""}
    monkeypatch.setattr(hf_models, "_remote_info", fake)
    got = hf_models._resolve_revision("org/model", {"hf_endpoint": "https://hf-mirror.com"}, "")
    assert got["revision"] == "f" * 40
    assert got["verified"] is True


def test_marker_roundtrip(tmp_path: Path):
    dest = tmp_path / "model"
    dest.mkdir()
    (dest / ".workbench-downloaded").write_text(
        json.dumps({"repo": "org/model", "revision": "a" * 40,
                    "mirror_verified": True, "xet": True}), encoding="utf-8")
    marker = hf_models._read_marker(dest)
    assert marker["revision"] == "a" * 40
    assert marker["mirror_verified"] is True
    assert hf_models._read_marker(tmp_path / "missing") == {}
