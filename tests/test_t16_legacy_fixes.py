"""T16 遗留 F-08 / F-09 的回归：下载路径守卫、附件落盘 fsync。

- F-08（T13 记录）：``GET /api/chat/files/{id}`` 以前自己拼 ``UPLOAD_DIR / stored_name``，
  库里被改成 ``../x`` 或符号链接时会读出上传目录外的文件；现在与预览/删除共用
  ``attachments.upload_file_path()``，非法存储名一律 403。
- F-09（T13 记录）：附件先写 ``.part`` 再改名，但改名之前没有 fsync，
  断电后可能出现“库里有记录、正式文件是 0 字节”。现在 fsync 后才 replace。
"""
from __future__ import annotations

import os
import sqlite3
import uuid
from pathlib import Path

import pytest

from backend.config import DB_PATH, UPLOAD_DIR
from backend.services import attachments


def H(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _db() -> sqlite3.Connection:
    return sqlite3.connect(str(DB_PATH))


def _upload(client, token: str, name: str = "t16.txt", body: bytes = b"hello attachment"):
    r = client.post("/api/chat/files", headers=H(token), files={"file": (name, body, "text/plain")})
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------- F-08


def test_download_rejects_traversal_stored_name(client, admin_token):
    outside = UPLOAD_DIR.parent / f"outside-{uuid.uuid4().hex}.txt"
    outside.write_text("secret-outside-uploads", encoding="utf-8")
    row = _upload(client, admin_token, "bad-download.txt", b"x")
    with _db() as db:
        db.execute("UPDATE uploads SET stored_name=? WHERE id=?",
                   ("../" + outside.name, row["id"]))
    ok = _upload(client, admin_token, "good-download.txt", b"normal content")
    try:
        bad = client.get(f"/api/chat/files/{row['id']}", headers=H(admin_token))
        assert bad.status_code == 403, bad.text
        assert bad.json().get("code") == "file_invalid", bad.text
        assert "secret-outside-uploads" not in bad.text

        good = client.get(f"/api/chat/files/{ok['id']}", headers=H(admin_token))
        assert good.status_code == 200
        assert good.content == b"normal content"
    finally:
        outside.unlink(missing_ok=True)
        with _db() as db:
            db.execute("DELETE FROM uploads WHERE id IN (?,?)", (row["id"], ok["id"]))


def test_upload_file_path_rejects_illegal_names():
    assert attachments.upload_file_path({"stored_name": "../x.txt"}) is None
    assert attachments.upload_file_path({"stored_name": "sub/x.txt"}) is None
    assert attachments.upload_file_path({"stored_name": ".."}) is None
    assert attachments.upload_file_path({"stored_name": ""}) is None
    good = attachments.upload_file_path({"stored_name": "1-ok.txt"})
    assert good is not None and good.parent == UPLOAD_DIR


# ---------------------------------------------------------------- F-09


def test_atomic_write_fsyncs_before_rename(tmp_path: Path, monkeypatch):
    target = tmp_path / "a.txt"
    seen: list[int] = []
    real_fsync = os.fsync

    def spy(fd):
        seen.append(fd)
        real_fsync(fd)

    monkeypatch.setattr(attachments.os, "fsync", spy)
    attachments._atomic_write(target, b"hello-attachment")
    assert seen, "改名之前必须 fsync"
    assert target.read_bytes() == b"hello-attachment"
    assert not list(tmp_path.glob("*.part")), "临时文件必须被改名掉"


def test_atomic_write_failure_leaves_no_half_file(tmp_path: Path, monkeypatch):
    target = tmp_path / "b.txt"
    target.write_bytes(b"OLD-CONTENT")

    def boom(fd):
        raise OSError(28, "磁盘已满")

    monkeypatch.setattr(attachments.os, "fsync", boom)
    with pytest.raises(OSError):
        attachments._atomic_write(target, b"NEW-CONTENT-LONGER")
    assert not target.exists(), "写入失败不能留下“正式文件名 + 半截内容”"
    assert not list(tmp_path.glob("*.part"))


def test_upload_endpoint_writes_exact_bytes(client, admin_token):
    body = ("中文附件内容-二进制边界" * 120).encode("utf-8")
    row = _upload(client, admin_token, "exact.txt", body)
    try:
        with _db() as db:
            stored = db.execute("SELECT stored_name FROM uploads WHERE id=?",
                                (row["id"],)).fetchone()[0]
        assert (UPLOAD_DIR / stored).read_bytes() == body
    finally:
        with _db() as db:
            db.execute("DELETE FROM uploads WHERE id=?", (row["id"],))
