"""T11：上传落盘的原子性（进程被杀 / 写盘失败时不产生“半个正式附件”）。"""
from __future__ import annotations

import time
from pathlib import Path

from backend.config import UPLOAD_DIR
from backend.services import attachments


def _upload(client, token: str, name: str, data: bytes):
    return client.post(
        "/api/chat/files",
        headers={"Authorization": "Bearer " + token},
        files={"file": (name, data, "text/plain")},
    )


def test_upload_writes_complete_file_without_part_residue(client, admin_token):
    before = {p.name for p in UPLOAD_DIR.glob("*")}
    r = _upload(client, admin_token, "t11-上传.txt", b"hello-t11")
    assert r.status_code == 200, r.text
    after = {p.name for p in UPLOAD_DIR.glob("*")}
    new = after - before
    assert len(new) == 1, f"一次上传应只落一个文件：{new}"
    path = UPLOAD_DIR / next(iter(new))
    assert path.read_bytes() == b"hello-t11"
    assert not path.with_name(path.name + ".part").exists()
    assert not list(UPLOAD_DIR.glob("*.part"))


def test_upload_rename_failure_leaves_no_formal_file(client, admin_token, monkeypatch):
    before = {p.name for p in UPLOAD_DIR.glob("*")}

    def boom(src, dst):
        raise OSError("模拟改名失败")

    monkeypatch.setattr(attachments.os, "replace", boom)
    r = _upload(client, admin_token, "t11-fail.txt", b"x" * 100)
    assert r.status_code >= 400

    after = {p.name for p in UPLOAD_DIR.glob("*")}
    new = after - before
    assert new == set(), f"失败的上传不应留下正式文件：{new}"


def test_cleanup_partial_uploads_only_removes_stale_parts():
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    stale = UPLOAD_DIR / "1-deadbeefdeadbeef.txt.part"
    fresh = UPLOAD_DIR / "1-feedfacefeedface.txt.part"
    stale.write_bytes(b"half")
    fresh.write_bytes(b"half")
    old = time.time() - 8 * 3600
    import os

    os.utime(stale, (old, old))
    try:
        removed = attachments.cleanup_partial_uploads()
        assert removed >= 1
        assert not stale.exists()
        assert fresh.exists(), "刚写入的半成品可能还在写入中，不能删"
    finally:
        fresh.unlink(missing_ok=True)
