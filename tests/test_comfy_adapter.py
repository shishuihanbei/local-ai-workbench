"""ComfyUI 适配层：事件翻译、探活、提交校验、产物读取、取消、进度等待。"""
from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from backend.services import comfy_adapter as A


def client_for(routes: dict[str, object]) -> httpx.AsyncClient:
    """按「方法 + 路径」返回预设结果的小型假 ComfyUI。"""
    calls: list[tuple[str, str, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        key = f"{request.method} {request.url.path}"
        calls.append((request.method, str(request.url), {}))
        value = routes.get(key)
        if callable(value):
            value = value(json.loads(request.content or b"{}"))
        if value is None:
            return httpx.Response(404, json={})
        if isinstance(value, httpx.Response):
            return value
        return httpx.Response(200, json=value)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    client.calls = calls  # type: ignore[attr-defined]
    return client


# ---------- 事件翻译 ----------


def test_parse_event_progress_and_finish():
    start = A.parse_event({"type": "execution_start", "data": {"prompt_id": "p1"}}, "p1")
    assert start and start["progress"] == 8 and not start["done"]

    tick = A.parse_event({"type": "progress", "data": {"prompt_id": "p1", "value": 10, "max": 20}}, "p1")
    assert tick and 10 <= tick["progress"] <= 95 and "10/20" in tick["stage"]

    end = A.parse_event({"type": "executing", "data": {"prompt_id": "p1", "node": None}}, "p1")
    assert end and end["done"] is True

    other = A.parse_event({"type": "progress", "data": {"prompt_id": "p2", "value": 1, "max": 2}}, "p1")
    assert other is None
    assert A.parse_event({"type": "status", "data": {}}, "p1") is None


def test_parse_event_errors():
    err = A.parse_event({"type": "execution_error",
                         "data": {"prompt_id": "p1", "exception_message": "CUDA out of memory",
                                  "node_id": "12"}}, "p1")
    assert err and err["done"] and "CUDA out of memory" in err["error"] and "12" in err["error"]
    stop = A.parse_event({"type": "execution_interrupted", "data": {"prompt_id": "p1"}}, "p1")
    assert stop and stop["done"] and "中断" in stop["error"]


def test_ws_url_scheme():
    assert A.ws_url("http://127.0.0.1:8188", "abc") == "ws://127.0.0.1:8188/ws?clientId=abc"
    assert A.ws_url("https://comfy.example.com/") == "wss://comfy.example.com/ws"


# ---------- HTTP 侧 ----------


@pytest.mark.asyncio
async def test_probe_reads_version_queue_and_devices():
    client = client_for({
        "GET /system_stats": {"system": {"comfyui_version": "0.3.68", "python_version": "3.11.9"},
                              "devices": [{"name": "cuda:0 RTX 3060", "type": "cuda",
                                           "vram_total": 12 * 1024 ** 3,
                                           "vram_free": 6 * 1024 ** 3}]},
        "GET /queue": {"queue_running": [[1, "p1"]], "queue_pending": [[2, "p2"], [3, "p3"]]},
    })
    info = await A.probe(client, "http://127.0.0.1:8188")
    assert info["ok"] and info["version"] == "0.3.68"
    assert info["queue"] == {"running": 1, "pending": 2}
    assert info["devices"][0]["vram_total_mb"] == 12 * 1024
    await client.aclose()


@pytest.mark.asyncio
async def test_probe_reports_unreachable_without_fake_zero():
    def boom(_request):
        raise httpx.ConnectError("connection refused")

    client = httpx.AsyncClient(transport=httpx.MockTransport(boom))
    info = await A.probe(client, "http://127.0.0.1:9", timeout=1)
    assert info["ok"] is False and "连不上" in info["note"]
    assert info["devices"] == [] and info["version"] == ""
    await client.aclose()


@pytest.mark.asyncio
async def test_submit_returns_prompt_id_and_raises_on_node_errors():
    ok = client_for({"{m} /prompt".format(m="POST"): {"prompt_id": "pid-1", "number": 1}})
    assert await A.submit(ok, "http://h:8188", {"1": {}}, client_id="c") == "pid-1"
    await ok.aclose()

    bad = client_for({"{m} /prompt".format(m="POST"): httpx.Response(400, json={
        "error": {"message": "Prompt outputs failed validation"},
        "node_errors": {"9": {"errors": [{"message": "Required input is missing",
                                          "details": "ckpt_name"}]}},
    })})
    with pytest.raises(A.ComfyError) as exc:
        await A.submit(bad, "http://h:8188", {"9": {}})
    assert "节点 9" in str(exc.value) and "ckpt_name" in str(exc.value)
    await bad.aclose()


@pytest.mark.asyncio
async def test_outputs_collects_images_and_gifs():
    client = client_for({"GET /history/p1": {"p1": {
        "status": {"status_str": "success"},
        "outputs": {
            "7": {"images": [{"filename": "a.png", "subfolder": "", "type": "output"}]},
            "8": {"gifs": [{"filename": "b.mp4", "subfolder": "v", "type": "output",
                            "animated": True}]},
        }}}})
    items = await A.outputs(client, "http://h:8188", "p1")
    assert [x["filename"] for x in items] == ["a.png", "b.mp4"]
    assert items[1]["animated"] is True and "subfolder=v" in items[1]["url"]
    await client.aclose()


@pytest.mark.asyncio
async def test_outputs_turns_failed_history_into_error():
    client = client_for({"GET /history/p1": {"p1": {
        "status": {"status_str": "error",
                   "messages": [["execution_error", {"exception_message": "bad model"}]]},
        "outputs": {}}}})
    with pytest.raises(A.ComfyError) as exc:
        await A.outputs(client, "http://h:8188", "p1")
    assert "bad model" in str(exc.value)
    await client.aclose()


@pytest.mark.asyncio
async def test_cancel_deletes_queued_job_and_interrupts_running_one():
    queued = client_for({
        "GET /queue": {"queue_running": [[1, "other"]], "queue_pending": [[2, "p2"]]},
        "POST /queue": {"ok": True},
    })
    out = await A.cancel(queued, "http://h:8188", "p2")
    assert out["deleted"] is True and out["interrupted"] is False
    await queued.aclose()

    running = client_for({
        "GET /queue": {"queue_running": [[1, "p1"]], "queue_pending": []},
        "POST /interrupt": {"ok": True},
    })
    out = await A.cancel(running, "http://h:8188", "p1")
    assert out["interrupted"] is True and out["deleted"] is False
    await running.aclose()


@pytest.mark.asyncio
async def test_wait_polls_history_until_outputs_appear():
    seen: list[tuple[int, str]] = []
    state = {"n": 0}

    def history(_body):
        state["n"] += 1
        if state["n"] < 3:
            return {}
        return {"p1": {"status": {"status_str": "success"},
                       "outputs": {"9": {"images": [{"filename": "done.png"}]}}}}

    client = client_for({"GET /history/p1": history})
    items = await A.wait(client, "http://h:8188", "p1", timeout=10, poll_s=0.01,
                         on_progress=lambda p, s: seen.append((p, s)))
    assert items and items[0]["filename"] == "done.png"
    assert seen[-1] == (100, "完成")
    await client.aclose()


@pytest.mark.asyncio
async def test_wait_times_out_with_readable_message():
    client = client_for({"GET /history/p10": {}})
    with pytest.raises(A.ComfyError) as exc:
        await A.wait(client, "http://h:8188", "p10", timeout=0.05, poll_s=0.01)
    assert "还没出结果" in str(exc.value)
    await client.aclose()


@pytest.mark.asyncio
async def test_wait_stops_when_asked_and_cancels_remote():
    client = client_for({
        "GET /history/p3": {},
        "GET /queue": {"queue_running": [], "queue_pending": [[1, "p3"]]},
        "POST /queue": {"ok": True},
    })
    with pytest.raises(A.ComfyError) as exc:
        await A.wait(client, "http://h:8188", "p3", timeout=5, poll_s=0.01,
                     should_stop=lambda: True)
    assert "取消" in str(exc.value)
    assert any(call[0] == "POST" for call in client.calls)
    await client.aclose()


@pytest.mark.asyncio
async def test_websocket_progress_reaches_callback():
    """真开一个本地 ws 服务器，模拟 ComfyUI 的进度帧。"""
    websockets = pytest.importorskip("websockets")
    port_holder: dict[str, int] = {}
    done = asyncio.Event()

    async def handler(ws):
        await ws.send(json.dumps({"type": "execution_start", "data": {"prompt_id": "p9"}}))
        for i in range(1, 4):
            await ws.send(json.dumps({"type": "progress",
                                      "data": {"prompt_id": "p9", "value": i, "max": 4}}))
        await ws.send(json.dumps({"type": "executing", "data": {"prompt_id": "p9", "node": None}}))
        done.set()
        await asyncio.sleep(0.5)

    server = await websockets.serve(handler, "127.0.0.1", 0)
    port_holder["port"] = server.sockets[0].getsockname()[1]
    base = f"http://127.0.0.1:{port_holder['port']}"

    seen: list[tuple[int, str]] = []
    state = {"n": 0}

    def history(_body):
        state["n"] += 1
        if done.is_set() and state["n"] >= 2:
            return {"p9": {"status": {"status_str": "success"},
                           "outputs": {"1": {"images": [{"filename": "x.png"}]}}}}
        return {}

    client = client_for({"GET /history/p9": history})
    try:
        items = await A.wait(client, base, "p9", client_id="cid", timeout=10, poll_s=0.02,
                             on_progress=lambda p, s: seen.append((p, s)))
    finally:
        client_close = client.aclose()
        server.close()
        await server.wait_closed()
        await client_close
    assert items and items[0]["filename"] == "x.png"
    assert any("采样" in stage for _, stage in seen)
