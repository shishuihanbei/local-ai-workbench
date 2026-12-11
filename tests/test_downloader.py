"""分段并发下载器：Range 探测、分段并发、校验、暂停继续、429 退避、单流兜底。"""
from __future__ import annotations

import asyncio
import hashlib
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from backend.config import load_config, save_config
from backend.services import downloader


@pytest.fixture(autouse=True)
def _tmp_path_as_models_dir(tmp_path: Path):
    """下载器现在只允许写入 models/platforms/data；让本文件的临时目录成为 models_dir。"""
    cfg = load_config()
    old = cfg.get("models_dir")
    cfg["models_dir"] = str(tmp_path)
    save_config(cfg)
    try:
        yield
    finally:
        cfg = load_config()
        if old is None:
            cfg.pop("models_dir", None)
        else:
            cfg["models_dir"] = old
        save_config(cfg)


class _Server:
    """可控的 Range 服务器：能慢、能坏、能忽略 Range。"""

    def __init__(self, payload: bytes) -> None:
        self.payload = payload
        self.ranges = True
        self.delay = 0.0
        self.fail_first = 0
        self.fail_status = 429
        self.hits = 0
        self.etag = ""
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):  # 静音
                pass

            def _send(self, code: int, body: bytes, headers: dict | None = None) -> None:
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Accept-Ranges", "bytes" if outer.ranges else "none")
                if outer.etag:
                    self.send_header("ETag", outer.etag)
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def do_HEAD(self):  # noqa: N802
                outer.hits += 1
                self._send(200, b"")

            def do_GET(self):  # noqa: N802
                outer.hits += 1
                if outer.fail_first > 0:
                    outer.fail_first -= 1
                    self._send(outer.fail_status, b"busy", {"Retry-After": "0"})
                    return
                data = outer.payload
                rng = self.headers.get("Range") or ""
                if outer.ranges and rng.startswith("bytes="):
                    spec = rng.split("=", 1)[1]
                    start_s, _, end_s = spec.partition("-")
                    start = int(start_s or 0)
                    end = int(end_s) if end_s else len(data) - 1
                    end = min(end, len(data) - 1)
                    chunk = data[start:end + 1]
                    self.send_response(206)
                    self.send_header("Content-Length", str(len(chunk)))
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
                    self.send_header("Accept-Ranges", "bytes")
                    if outer.etag:
                        self.send_header("ETag", outer.etag)
                    self.end_headers()
                    self._stream(chunk)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self._stream(data[start:] if outer.ranges and rng else data)

            def _stream(self, chunk: bytes) -> None:
                step = 32 * 1024
                for offset in range(0, len(chunk), step):
                    self.wfile.write(chunk[offset:offset + step])
                    self.wfile.flush()
                    if outer.delay:
                        time.sleep(outer.delay)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}/file.bin"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture(autouse=True)
def _fast_segments(monkeypatch):
    monkeypatch.setattr(downloader, "SEG_MIN", 64 * 1024)
    downloader._state["settings"] = {"limit_mode": "unlimited", "limit_value": 0,
                                     "concurrency": 4, "segments": 4}
    downloader._state["tasks"].clear()
    downloader._state["runners"].clear()
    yield
    for runner in list(downloader._state["runners"].values()):
        runner.cancel()
    downloader._state["runners"].clear()


async def _wait(task_id: str, timeout: float = 40.0, until=("done", "error", "canceled", "paused")):
    started = time.monotonic()
    while time.monotonic() - started < timeout:
        task = downloader.get(task_id)
        if task and task["state"] in until:
            return task
        await asyncio.sleep(0.05)
    raise AssertionError(f"任务没有进入 {until}：{downloader.get(task_id)}")


def test_segmented_download_is_byte_exact(tmp_path: Path):
    payload = bytes((i * 37) % 251 for i in range(512 * 1024))
    with _Server(payload) as server:
        async def run():
            task = downloader.create({"kind": "https", "url": server.url},
                                     str(tmp_path / "out.bin"), "out.bin",
                                     hashlib.sha256(payload).hexdigest())
            done = await _wait(task["id"])
            return done, task
        done, created = asyncio.run(run())
    assert done["state"] == "done", done
    assert done["ranges"] is True
    assert len(done["segments"]) >= 2
    assert done["checksum_ok"] is True
    assert (tmp_path / "out.bin").read_bytes() == payload
    assert done["probe"]["ttfb_ms"] is not None
    assert done["provider"] == "https"


def test_checksum_mismatch_removes_file(tmp_path: Path):
    payload = b"x" * (256 * 1024)
    with _Server(payload) as server:
        async def run():
            task = downloader.create({"kind": "https", "url": server.url},
                                     str(tmp_path / "bad.bin"), "bad.bin", "0" * 64)
            return await _wait(task["id"])
        done = asyncio.run(run())
    assert done["state"] == "error"
    assert done["error_code"] == "checksum_mismatch"
    assert not (tmp_path / "bad.bin").exists()


def test_server_without_range_falls_back_to_single_stream(tmp_path: Path):
    payload = b"y" * (300 * 1024)
    with _Server(payload) as server:
        server.ranges = False
        async def run():
            task = downloader.create({"kind": "https", "url": server.url},
                                     str(tmp_path / "single.bin"), "single.bin")
            return await _wait(task["id"])
        done = asyncio.run(run())
    assert done["state"] == "done", done
    assert done["ranges"] is False
    assert len(done["segments"]) == 1
    assert (tmp_path / "single.bin").read_bytes() == payload


def test_retries_on_429_and_finishes(tmp_path: Path):
    payload = b"z" * (200 * 1024)
    with _Server(payload) as server:
        server.fail_first = 2
        async def run():
            task = downloader.create({"kind": "https", "url": server.url},
                                     str(tmp_path / "retry.bin"), "retry.bin")
            return await _wait(task["id"])
        done = asyncio.run(run())
    assert done["state"] == "done", done
    assert done["retries"] >= 1


def test_pause_keeps_partial_and_resume_completes(tmp_path: Path):
    payload = b"p" * (2 * 1024 * 1024)
    with _Server(payload) as server:
        server.delay = 0.2
        async def run():
            task = downloader.create({"kind": "https", "url": server.url},
                                     str(tmp_path / "pause.bin"), "pause.bin")
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline and not (downloader.get(task["id"]) or {}).get("done"):
                await asyncio.sleep(0.15)
            paused = downloader.pause(task["id"])
            assert paused["state"] == "paused"
            await asyncio.sleep(0.4)
            partial = downloader.get(task["id"])["done"]
            downloader.resume(task["id"])
            done = await _wait(task["id"], timeout=60)
            return done, partial
        done, partial = asyncio.run(run())
    assert partial > 0
    assert done["state"] == "done", done
    assert (tmp_path / "pause.bin").read_bytes() == payload


def test_cancel_removes_segment_files(tmp_path: Path):
    payload = b"c" * (2 * 1024 * 1024)
    with _Server(payload) as server:
        server.delay = 0.2
        async def run():
            task = downloader.create({"kind": "https", "url": server.url},
                                     str(tmp_path / "cancel.bin"), "cancel.bin")
            await asyncio.sleep(0.8)
            cancelled = downloader.cancel(task["id"])
            await asyncio.sleep(1.2)
            return cancelled
        done = asyncio.run(run())
    assert done["state"] == "canceled"
    parts = list((downloader.root() / "parts").glob(f"{done['id']}.*.part"))
    assert not parts


def test_settings_persist(tmp_path, monkeypatch):
    cfg = {"data_dir": str(tmp_path)}
    monkeypatch.setattr(downloader, "load_config", lambda: dict(cfg))

    def fake_save(data):
        cfg.clear()
        cfg.update(data)

    monkeypatch.setattr(downloader, "save_config", fake_save)
    data = downloader.save_settings("mbps", 12.5)
    assert data["limit_mode"] == "mbps"
    assert data["limit_value"] == 12.5
    assert cfg["downloads"]["limit_mode"] == "mbps"
    downloader._state["settings"] = {}
    again = downloader._settings()
    assert again["limit_mode"] == "mbps"


def test_opaque_etag_does_not_abort_and_checksum_is_authoritative(tmp_path: Path):
    """HF 的 Xet CDN 会把 ETag 填成自己的对象 ID：长得像 SHA-256 但不是文件哈希。

    这种源不能被「ETag 与期望哈希不一致」直接拦死，要靠整文件 SHA-256 说话。
    """
    payload = bytes((i * 11) % 241 for i in range(384 * 1024))
    with _Server(payload) as server:
        server.etag = "ab" * 32  # 64 位十六进制，但不是这份内容的哈希

        async def run():
            task = downloader.create({"kind": "https", "url": server.url},
                                     str(tmp_path / "opaque.bin"), "opaque.bin",
                                     hashlib.sha256(payload).hexdigest())
            return await _wait(task["id"])

        done = asyncio.run(run())
    assert done["state"] == "done", done
    assert done["etag_is_content_hash"] is False
    assert done["checksum_ok"] is True
    assert done["sha256_expect"] == hashlib.sha256(payload).hexdigest()
    assert "ETag" in done["note"]
    assert (tmp_path / "opaque.bin").read_bytes() == payload


def test_opaque_etag_without_expected_hash_completes_unverified(tmp_path: Path):
    payload = b"q" * (320 * 1024)
    with _Server(payload) as server:
        server.etag = "cd" * 32

        async def run():
            task = downloader.create({"kind": "https", "url": server.url},
                                     str(tmp_path / "noexpect.bin"), "noexpect.bin")
            return await _wait(task["id"])

        done = asyncio.run(run())
    assert done["state"] == "done", done
    # 用户没给期望哈希时，ETag 不能被冒充成校验值，否则会平白报校验失败
    assert done["checksum_ok"] is None
    assert (tmp_path / "noexpect.bin").read_bytes() == payload


def test_etag_matching_expected_hash_is_trusted(tmp_path: Path):
    payload = b"m" * (256 * 1024)
    digest = hashlib.sha256(payload).hexdigest()
    with _Server(payload) as server:
        server.etag = digest

        async def run():
            task = downloader.create({"kind": "https", "url": server.url},
                                     str(tmp_path / "match.bin"), "match.bin", digest)
            return await _wait(task["id"])

        done = asyncio.run(run())
    assert done["state"] == "done", done
    assert done["etag_is_content_hash"] is True
    assert done["checksum_ok"] is True
    assert done.get("sha256_from_etag") is not True


def test_provider_urls():
    assert downloader._probe_url({"kind": "modelscope", "repo": "a/b", "file": "c.gguf"}).startswith(
        "https://modelscope.cn/api/v1/models/a/b/repo")
    assert downloader._probe_url({"kind": "huggingface", "repo": "a/b", "file": "x.gguf",
                                  "endpoint": "https://huggingface.co"}) == \
        "https://huggingface.co/a/b/resolve/main/x.gguf"
    assert downloader._probe_url({"kind": "huggingface", "repo": "a/b", "file": "x.gguf"}) == \
        "https://hf-mirror.com/a/b/resolve/main/x.gguf"
    with pytest.raises(ValueError):
        downloader._probe_url({"kind": "huggingface", "repo": "a/b"})
