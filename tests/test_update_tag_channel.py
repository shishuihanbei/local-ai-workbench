"""更新通道：不依赖 GitHub Release，Tag 也能被识别成新版本。"""
from __future__ import annotations

import asyncio

import pytest

from backend.services import installer, updater


@pytest.fixture(autouse=True)
def _clear_cache():
    updater._CHECK_CACHE = (0.0, None)
    yield
    updater._CHECK_CACHE = (0.0, None)


def _tag(name: str, sha: str = "a" * 40) -> dict:
    return {"name": name, "commit": {"sha": sha},
            "zipball_url": f"https://example.test/{name}.zip"}


def _fake_github(monkeypatch, releases: list, tags: list):
    calls: list[str] = []

    async def fake(url):
        calls.append(url)
        if "/releases" in url:
            if isinstance(releases, Exception):
                raise releases
            return releases
        if "/tags" in url:
            if isinstance(tags, Exception):
                raise tags
            return tags
        raise AssertionError(f"unexpected url {url}")

    monkeypatch.setattr(installer, "fetch_json", fake)
    return calls


def test_tag_becomes_release_like_entry():
    rel = updater._tag_as_release(_tag("v0.10.27.0"))
    assert rel["tag_name"] == "v0.10.27.0"
    assert rel["source"] == "tag"
    assert rel["draft"] is False and rel["prerelease"] is False
    assert rel["zipball_url"].endswith("v0.10.27.0.zip")


def test_non_version_tag_is_ignored():
    assert updater._tag_as_release(_tag("backup-2026")) is None
    assert updater._tag_as_release(_tag("nightly")) is None


def test_empty_releases_falls_back_to_tags(monkeypatch):
    _fake_github(monkeypatch, [], [_tag("v0.10.1.28"), _tag("v0.10.26.0")])
    items = asyncio.run(updater._fetch_releases(force=True))
    tags = sorted(x["tag_name"] for x in items)
    assert tags == ["v0.10.1.28", "v0.10.26.0"]
    assert all(x["source"] == "tag" for x in items)


def test_release_wins_over_same_tag(monkeypatch):
    release = {"tag_name": "v0.10.26.0", "name": "0.10.26.0 国际化骨架",
               "body": "更新说明正文", "draft": False, "prerelease": False,
               "zipball_url": "https://example.test/rel.zip"}
    _fake_github(monkeypatch, [release], [_tag("v0.10.26.0"), _tag("v0.10.27.0")])
    items = {x["tag_name"]: x for x in asyncio.run(updater._fetch_releases(force=True))}
    assert items["v0.10.26.0"]["source"] == "release"
    assert items["v0.10.26.0"]["body"] == "更新说明正文"
    assert items["v0.10.27.0"]["source"] == "tag"


def test_tag_only_yields_update_on_older_install(monkeypatch):
    _fake_github(monkeypatch, [], [_tag("v0.10.26.0"), _tag("v0.10.27.0")])
    monkeypatch.setattr(updater, "VERSION", "0.10.26.0")
    info = asyncio.run(updater.check_for_update(force=True))
    assert info["latest"]["tag"] == "v0.10.27.0"
    assert info["latest"]["source"] == "tag"
    assert info["has_update"] is True


def test_same_version_has_no_update(monkeypatch):
    _fake_github(monkeypatch, [], [_tag("v0.10.27.0")])
    monkeypatch.setattr(updater, "VERSION", "0.10.27.0")
    info = asyncio.run(updater.check_for_update(force=True))
    assert info["has_update"] is False
    assert info["latest"]["tag"] == "v0.10.27.0"


def test_both_sources_down_reports_error(monkeypatch):
    _fake_github(monkeypatch, RuntimeError("直连失败"), RuntimeError("直连失败"))
    with pytest.raises(updater.UpdateError) as ei:
        asyncio.run(updater._fetch_releases(force=True))
    assert "Release" in str(ei.value) and "Tag" in str(ei.value)


def test_release_api_down_still_uses_tags(monkeypatch):
    _fake_github(monkeypatch, RuntimeError("限流"), [_tag("v0.10.27.0")])
    items = asyncio.run(updater._fetch_releases(force=True))
    assert [x["tag_name"] for x in items] == ["v0.10.27.0"]
