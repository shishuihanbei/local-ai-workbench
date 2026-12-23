"""T17 F04：llama-server 子进程归属（Job Object / PDEATHSIG）软件侧测试。

真实进程级证据在 D:/nasbsdp/ui03/t17-evidence/T17-03-F04-real-gguf-test.md，
这里的用例只保证代码路径本身（附着成功、失败可退化、句柄释放、POSIX 参数）
不会在后续改动里被悄悄改掉。它们不替代真实 GGUF 验证。
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

import pytest

from backend.services import llama as L


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                             capture_output=True, text=True)
        return str(pid) in out.stdout
    try:
        Path(f"/proc/{pid}").stat()
        return True
    except OSError:
        return False


def _sleep_cmd(seconds: int = 30) -> list[str]:
    return [sys.executable, "-c", f"import time; time.sleep({seconds})"]


@pytest.mark.skipif(not L.IS_WINDOWS, reason="Job Object 只存在于 Windows")
def test_spawn_attaches_kill_on_close_job(tmp_path):
    out = open(tmp_path / "spawn.log", "wb", buffering=0)
    try:
        proc = L._spawn_llama(_sleep_cmd(), str(tmp_path), out)
    finally:
        out.close()
    try:
        assert proc.poll() is None
        assert proc.pid in L._JOB_HANDLES, "子进程没有进入 Job Object"
    finally:
        L._release_job(proc.pid)
        proc.kill()
        proc.wait(timeout=10)
    assert proc.pid not in L._JOB_HANDLES


@pytest.mark.skipif(not L.IS_WINDOWS, reason="Job Object 只存在于 Windows")
def test_release_job_kills_survivor(tmp_path):
    """关掉 Job 句柄应当连带清掉 Job 内的进程（KILL_ON_JOB_CLOSE 语义）。"""
    out = open(tmp_path / "spawn.log", "wb", buffering=0)
    try:
        proc = L._spawn_llama(_sleep_cmd(), str(tmp_path), out)
    finally:
        out.close()
    assert proc.pid in L._JOB_HANDLES
    L._release_job(proc.pid)
    deadline = time.time() + 10
    while time.time() < deadline and _alive(proc.pid):
        time.sleep(0.2)
    assert not _alive(proc.pid), "关闭 Job 句柄后子进程仍然存活"


def test_spawn_posix_uses_new_session_and_pdeathsig(monkeypatch, tmp_path):
    captured: dict[str, object] = {}

    class FakeProc:
        pid = 4242

        def poll(self):
            return None

    def fake_popen(cmd, **kwargs):
        captured.update(kwargs)
        captured["cmd"] = cmd
        return FakeProc()

    monkeypatch.setattr(L, "IS_WINDOWS", False)
    monkeypatch.setattr(L.subprocess, "Popen", fake_popen)
    out = open(tmp_path / "spawn.log", "wb", buffering=0)
    try:
        proc = L._spawn_llama(["llama-server"], str(tmp_path), out)
    finally:
        out.close()
    assert proc.pid == 4242
    assert captured.get("start_new_session") is True
    assert captured.get("preexec_fn") is L._linux_pdeathsig
    assert "creationflags" not in captured


def test_linux_pdeathsig_never_raises(monkeypatch):
    """没有 libc / 不是 Linux 时静默退化为无 PDEATHSIG，不能把启动搞崩。"""

    def boom(*_a, **_k):
        raise OSError("no libc")

    monkeypatch.setattr(L.ctypes, "CDLL", boom)
    L._linux_pdeathsig()  # 不抛异常即通过


@pytest.mark.skipif(not L.IS_WINDOWS, reason="依赖 Windows Job Object 附着")
def test_attach_failure_degrades_with_log(monkeypatch, tmp_path):
    monkeypatch.setattr(L, "_windows_attach_kill_on_close", lambda proc: None)
    out_path = tmp_path / "spawn.log"
    out = open(out_path, "wb", buffering=0)
    try:
        proc = L._spawn_llama(_sleep_cmd(10), str(tmp_path), out)
    finally:
        out.close()
    try:
        assert proc.pid not in L._JOB_HANDLES
        text = out_path.read_bytes().decode("utf-8", "replace")
        assert "Job Object" in text and str(proc.pid) in text
    finally:
        proc.kill()
        proc.wait(timeout=10)


@pytest.mark.asyncio
@pytest.mark.skipif(not L.IS_WINDOWS, reason="stop() 的 Windows 分支用 taskkill /T")
async def test_stop_releases_job_handle(tmp_path):
    out = open(tmp_path / "spawn.log", "wb", buffering=0)
    try:
        proc = L._spawn_llama(_sleep_cmd(), str(tmp_path), out)
    finally:
        out.close()
    srv = L.LlamaServer()
    srv.proc = proc
    srv.model_key = "t17-fake"
    pid = proc.pid
    await srv.stop()
    assert srv.proc is None
    assert pid not in L._JOB_HANDLES
    deadline = time.time() + 10
    while time.time() < deadline and _alive(pid):
        time.sleep(0.2)
    assert not _alive(pid)


def test_release_job_unknown_pid_is_noop():
    L._release_job(None)
    L._release_job(999999)
    assert 999999 not in L._JOB_HANDLES
