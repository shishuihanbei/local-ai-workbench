"""T12 任务 C：SSE 进程级 kill 注入（真实 uvicorn 进程 + 假上游 + 重启恢复）。

覆盖：
1. 已有内容但终态未发送时服务进程被强杀；
2. SSE 连接刚建立、还没有正文时被强杀；
3. 客户端断开与服务进程终止同时发生；
4. 重启后：残留 running 消息被收敛成 error（不会误报成功），新对话能正常流完。

上游用本地假 OpenAI 兼容服务（真 HTTP、真分块），workbench 进程是真的 uvicorn + 真 SQLite，
所以覆盖的是 chat_run → httpx → SSE 的完整链路，不是 TestClient 内部桩。
"""
from __future__ import annotations

import http.client
import json
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import psutil
import pytest

ROOT = Path(__file__).resolve().parents[1]
CHILD = ROOT / "tests" / "t12_sse_server.py"
PY = sys.executable


# ------------------------------------------------------------------ 假上游
class _UpstreamHandler(BaseHTTPRequestHandler):
    chunks = 40
    delay = 0.15

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("content-length") or 0)
        if length:
            self.rfile.read(length)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        try:
            for i in range(self.chunks):
                payload = {"choices": [{"delta": {"content": f"token{i} "},
                                        "finish_reason": None}]}
                self.wfile.write(("data: " + json.dumps(payload) + "\n\n").encode())
                self.wfile.flush()
                time.sleep(self.delay)
            final = {"choices": [{"delta": {}, "finish_reason": "stop"}]}
            self.wfile.write(("data: " + json.dumps(final) + "\n\n").encode())
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except Exception:
            pass

    def log_message(self, *args):  # 安静
        pass


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _health(port: int, timeout: float = 40.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
            conn.request("GET", "/api/health")
            resp = conn.getresponse()
            body = resp.read()
            conn.close()
            if resp.status == 200 and b"ok" in body:
                return True
        except Exception:
            pass
        time.sleep(0.2)
    return False


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except Exception:
        return False


class _Stack:
    """一套隔离的 workbench 服务：假上游 + 数据目录 + 可反复启动/强杀的服务进程。"""

    def __init__(self, tmp_path: Path):
        self.data = tmp_path / "data"
        self.data.mkdir(parents=True, exist_ok=True)
        self.port = _free_port()
        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), _UpstreamHandler)
        self.upstream_port = int(self.upstream.server_address[1])
        threading.Thread(target=self.upstream.serve_forever, daemon=True).start()
        (self.data / "config.json").write_text(json.dumps({
            "local_enabled": False,
            "model": "fake-8b",
            "port": self.port,
            "host": "127.0.0.1",
        }), encoding="utf-8")
        self.env = os.environ.copy()
        self.env.update({
            "WORKBENCH_DATA": str(self.data),
            "WORKBENCH_SECRET": "t12-sse-secret",
            "WORKBENCH_PLATFORMS": str(self.data / "platforms"),
            "WORKBENCH_MODELS": str(self.data / "models"),
            "PYTHONPATH": str(ROOT) + os.pathsep + self.env.get("PYTHONPATH", ""),
        })
        self.env.pop("WORKBENCH_E2E", None)
        self.proc: subprocess.Popen | None = None
        self.token = ""
        self._init()

    # -- 初始化：建库 + 管理员 + 假供应商
    def _init(self) -> None:
        out = subprocess.run([PY, str(CHILD), "init", str(self.data)], capture_output=True,
                             text=True, timeout=180, env=self.env, cwd=str(ROOT))
        assert out.returncode == 0, out.stderr[-3000:]
        token = ""
        for line in out.stdout.strip().splitlines():
            if line.startswith("{"):
                token = json.loads(line)["token"]
        assert token, out.stdout
        self.token = token
        con = sqlite3.connect(str(self.data / "workbench.db"))
        try:
            con.execute(
                "INSERT INTO providers(name,kind,base_url,api_key,models,enabled,created_at)"
                " VALUES('fake','openai',?,'','fake-8b',1,?)",
                (f"http://127.0.0.1:{self.upstream_port}/v1", time.time()))
            con.execute("INSERT INTO conversations(user_id,title,created_at,updated_at)"
                        " VALUES(1,'t12-sse',?,?)", (time.time(), time.time()))
            con.commit()
        finally:
            con.close()

    # -- 服务进程
    def start(self) -> None:
        log = open(self.data / "server.out", "ab")
        self.proc = subprocess.Popen([PY, str(CHILD), "serve", str(self.data), str(self.port)],
                                     env=self.env, cwd=str(ROOT), stdout=log,
                                     stderr=subprocess.STDOUT)
        assert _health(self.port), "服务没有起来：" + (self.data / "server.out").read_text(
            encoding="utf-8", errors="replace")[-2000:]

    def kill(self) -> None:
        assert self.proc is not None
        proc = psutil.Process(self.proc.pid)
        children = proc.children(recursive=True)
        proc.kill()
        self.proc.wait(timeout=20)
        time.sleep(0.3)
        for child in children:
            if child.is_running():
                child.kill()
        assert not _port_open(self.port), "被杀进程的端口仍在监听"

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.wait(timeout=20)

    def close(self) -> None:
        self.stop()
        self.upstream.shutdown()

    # -- 工具
    def conversation_id(self) -> int:
        con = sqlite3.connect(str(self.data / "workbench.db"))
        try:
            return int(con.execute("SELECT MAX(id) FROM conversations").fetchone()[0])
        finally:
            con.close()

    def assistant_meta(self, cid: int) -> list[dict]:
        con = sqlite3.connect(str(self.data / "workbench.db"))
        try:
            rows = con.execute(
                "SELECT id,meta,content FROM messages WHERE conversation_id=? AND role='assistant'"
                " ORDER BY id", (cid,)).fetchall()
        finally:
            con.close()
        out = []
        for mid, meta, content in rows:
            try:
                parsed = json.loads(meta or "{}")
            except Exception:
                parsed = {}
            out.append({"id": mid, "meta": parsed, "content": content or ""})
        return out

    def open_stream(self, cid: int):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        body = json.dumps({"message": "hello", "conversation_id": cid})
        conn.request("POST", "/api/chat/stream", body=body, headers={
            "Authorization": "Bearer " + self.token,
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        })
        return conn, conn.getresponse()


def _read_until(resp, predicate, limit: float = 15.0) -> str:
    """边读边判断；连接断开时返回已读内容（不把断流当失败）。"""
    buf = ""
    deadline = time.time() + limit
    while time.time() < deadline:
        try:
            chunk = resp.read(256)
        except Exception:
            break
        if not chunk:
            break
        buf += chunk.decode("utf-8", "replace")
        if predicate(buf):
            break
    return buf


def _has_done(text: str) -> bool:
    return "[DONE]" in text or '"type": "done"' in text or '"type":"done"' in text


@pytest.fixture()
def stack(tmp_path: Path):
    st = _Stack(tmp_path)
    try:
        yield st
    finally:
        st.close()


def test_kill_after_partial_stream_never_reports_success_and_recovers(stack: _Stack):
    stack.start()
    cid = stack.conversation_id()
    conn, resp = stack.open_stream(cid)
    assert resp.status == 200, resp.read()
    text = _read_until(resp, lambda b: '"type": "delta"' in b and "token1" in b, limit=20)
    assert '"type": "delta"' in text, f"没有收到正文增量：{text[:800]}"

    stack.kill()
    try:
        tail = resp.read()
        text += tail.decode("utf-8", "replace")
    except Exception:
        pass
    conn.close()
    assert not _has_done(text), f"被强杀后不应出现终态：{text[-500:]}"

    metas = stack.assistant_meta(cid)
    assert metas, "流式开始时应该已经落了 running 占位消息"
    assert metas[-1]["meta"].get("status") == "running", metas[-1]
    assert metas[-1]["meta"].get("status") != "ok"

    # 重启：启动时把 running 收敛为 error，并允许继续对话
    stack.start()
    metas = stack.assistant_meta(cid)
    last = metas[-1]["meta"]
    assert last.get("status") == "error", last
    assert last.get("reconciled_stale_running") is True, last
    assert last.get("error"), "要能说明为什么中止"

    cid2_conn, resp2 = stack.open_stream(cid)
    text2 = _read_until(resp2, _has_done, limit=25)
    assert _has_done(text2), f"重启后新对话应能正常流完：{text2[-800:]}"
    cid2_conn.close()
    metas = stack.assistant_meta(cid)
    assert metas[-1]["meta"].get("status") == "ok", metas[-1]
    assert "token0" in metas[-1]["content"]


def test_kill_right_after_stream_opens(stack: _Stack):
    stack.start()
    cid = stack.conversation_id()
    conn, resp = stack.open_stream(cid)
    assert resp.status == 200
    stack.kill()          # 还没读到正文就杀
    conn.close()

    stack.start()
    metas = stack.assistant_meta(cid)
    assert all(m["meta"].get("status") != "ok" for m in metas), metas
    for m in metas:
        if m["meta"].get("status") == "running":
            raise AssertionError(f"重启后仍有 running 残留：{m}")
    conn2, resp2 = stack.open_stream(cid)
    text = _read_until(resp2, _has_done, limit=25)
    conn2.close()
    assert _has_done(text), text[-500:]


def test_client_disconnect_then_kill(stack: _Stack):
    stack.start()
    cid = stack.conversation_id()
    conn, resp = stack.open_stream(cid)
    assert resp.status == 200
    _read_until(resp, lambda b: '"type": "delta"' in b and "token0" in b, limit=20)
    conn.close()          # 客户端先断开
    time.sleep(0.2)
    stack.kill()          # 紧接着服务进程也被杀

    stack.start()
    metas = stack.assistant_meta(cid)
    assert all(m["meta"].get("status") != "ok" for m in metas), metas
    assert all(m["meta"].get("status") != "running" for m in metas), metas
    conn2, resp2 = stack.open_stream(cid)
    text = _read_until(resp2, _has_done, limit=25)
    conn2.close()
    assert _has_done(text), text[-500:]
