"""T12 SSE 进程级故障注入用的最小服务进程。

用法：
  python tests/t12_sse_server.py init   <data_dir>
  python tests/t12_sse_server.py serve  <data_dir> <port>

``init`` 用 TestClient 起一次完整应用（建表 + 初始化管理员），把 access_token 打到 stdout；
``serve`` 用 uvicorn 起真实服务，父进程负责建 conversation、发起 SSE、然后在指定时点强杀它。

父进程会在 data/config.json 里写 ``local_enabled=false`` 和 ``model=fake-8b``，
并把 providers 指向父进程里的假上游，所以这里走的是真实的 chat_run + httpx 流式链路。
"""
from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _init(data: Path) -> int:
    from fastapi.testclient import TestClient

    from backend.main import app

    with TestClient(app) as client:
        r = client.post("/api/auth/setup",
                        json={"username": "admin", "password": "T12-pass-2026"})
        if r.status_code == 200:
            token = r.json()["access_token"]
        else:
            r = client.post("/api/auth/login",
                            json={"username": "admin", "password": "T12-pass-2026"})
            r.raise_for_status()
            token = r.json()["access_token"]
    print(json.dumps({"token": token}))
    return 0


def _serve(data: Path, port: int) -> int:
    import uvicorn

    from backend.main import app

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                           log_level="warning", access_log=False))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 60
    while time.time() < deadline:
        if server.started:
            print("READY", flush=True)
            break
        time.sleep(0.1)
    while True:              # 父进程会在指定时点强杀；正常不会被要求退出
        time.sleep(0.2)


def main() -> int:
    mode = sys.argv[1]
    data = Path(sys.argv[2])
    if mode == "init":
        return _init(data)
    return _serve(data, int(sys.argv[3]))


if __name__ == "__main__":
    raise SystemExit(main())
