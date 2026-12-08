"""ComfyUI 适配层：版本探测、队列状态、WebSocket 真进度、取消、产物读取。

为什么要单独一层：ComfyUI 只有提交和 `/history` 两个 HTTP 接口时，前端只能看到一个
「转圈」，采样到第几步、卡在哪个节点全看不见。这里的做法是：

- 提交时带一个 `client_id`，同时连上 `/ws?clientId=...`，把 `execution_start`、
  `executing`、`progress`、`execution_error` 翻译成「进度 + 一句人话」；
- WebSocket 连不上（老版本、被反代挡住）就自动退回轮询 `/history`，功能不减，只是
  进度颗粒度变粗；
- 任务被取消时先看 `/queue`：还在排队就删队列，已经在跑才 `/interrupt`，避免误伤
  同机器上别人的任务。
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from typing import Any, Callable
from urllib.parse import urlencode

import httpx

WS_OPEN_TIMEOUT = 6.0
DEFAULT_POLL_S = 1.5


class ComfyError(RuntimeError):
    """ComfyUI 侧失败，消息可以直接给用户看。"""


def base_of(url: str) -> str:
    return str(url or "").strip().rstrip("/")


def ws_url(base: str, client_id: str = "") -> str:
    text = base_of(base)
    if text.startswith("https://"):
        text = "wss://" + text[len("https://"):]
    elif text.startswith("http://"):
        text = "ws://" + text[len("http://"):]
    sep = "&" if "?" in text else "?"
    return f"{text}/ws{sep}clientId={client_id}" if client_id else f"{text}/ws"


def new_client_id() -> str:
    return uuid.uuid4().hex


def parse_event(data: dict[str, Any], prompt_id: str = "") -> dict[str, Any] | None:
    """把一条 WebSocket 消息翻译成统一事件；跟本次任务无关的消息返回 None。

    返回结构：`{"progress": 0-100, "stage": "人话", "done": bool, "error": str}`。
    `done` 只在「executing 的 node 变成 null」「执行失败 / 被中断」时为真。
    """
    if not isinstance(data, dict):
        return None
    kind = str(data.get("type") or "")
    payload = data.get("data") or {}
    if prompt_id and payload.get("prompt_id") and str(payload["prompt_id"]) != prompt_id:
        return None

    if kind == "execution_start":
        return {"progress": 8, "stage": "已开始执行", "done": False}
    if kind == "execution_cached":
        nodes = payload.get("nodes") or []
        return {"progress": 12, "stage": f"复用缓存节点（{len(nodes)} 个）", "done": False}
    if kind == "executing":
        node = payload.get("node")
        if node in (None, ""):
            return {"progress": 96, "stage": "采样结束，正在取产物", "done": True}
        return {"progress": 20, "stage": f"执行节点 {node}", "done": False}
    if kind == "progress":
        total = int(payload.get("max") or 0)
        value = int(payload.get("value") or 0)
        if total > 0:
            pct = 10 + int(round(85.0 * max(0, min(value, total)) / total))
            return {"progress": max(10, min(95, pct)),
                    "stage": f"采样 {value}/{total}", "done": False}
        return {"progress": 20, "stage": "采样中", "done": False}
    if kind == "execution_error":
        detail = payload.get("exception_message") or payload.get("exception_type") or "执行出错"
        node = payload.get("node_id") or payload.get("node") or ""
        msg = f"ComfyUI 执行失败：{str(detail).strip()[:180]}"
        if node:
            msg += f"（节点 {node}）"
        return {"progress": 0, "stage": "执行失败", "done": True, "error": msg}
    if kind == "execution_interrupted":
        return {"progress": 0, "stage": "已中断", "done": True, "error": "任务已在 ComfyUI 端中断"}
    return None


async def probe(client: httpx.AsyncClient, base: str, timeout: float = 8.0) -> dict[str, Any]:
    """探活 + 版本 + 显卡 + 队列。读不到就写读不到，不用 0 冒充。"""
    b = base_of(base)
    out: dict[str, Any] = {"ok": False, "base": b, "version": "", "python": "",
                           "devices": [], "queue": {"running": 0, "pending": 0},
                           "note": ""}
    if not b:
        out["note"] = "还没填 ComfyUI 地址"
        return out
    try:
        resp = await client.get(f"{b}/system_stats", timeout=timeout)
        data = resp.json() if resp.status_code == 200 else {}
        system = data.get("system") or {}
        out["version"] = str(system.get("comfyui_version") or "")
        out["python"] = str(system.get("python_version") or "")
        for dev in data.get("devices") or []:
            if not isinstance(dev, dict):
                continue
            out["devices"].append({
                "name": str(dev.get("name") or ""),
                "type": str(dev.get("type") or ""),
                "vram_total_mb": int((dev.get("vram_total") or 0) // (1024 * 1024)),
                "vram_free_mb": int((dev.get("vram_free") or 0) // (1024 * 1024)),
            })
        out["ok"] = True
    except Exception as exc:
        out["note"] = f"连不上 ComfyUI：{str(exc)[:120]}"
        return out
    try:
        out["queue"] = await queue_state(client, b, timeout=timeout)
    except Exception as exc:
        out["note"] = f"队列读不到：{str(exc)[:80]}"
    if not out["version"]:
        out["note"] = (out["note"] + "；" if out["note"] else "") + "这版 ComfyUI 不报版本号"
    return out


async def _raw_queue(client: httpx.AsyncClient, base: str, timeout: float = 5.0) -> dict[str, Any]:
    resp = await client.get(f"{base_of(base)}/queue", timeout=timeout)
    if resp.status_code != 200:
        raise ComfyError(f"队列接口返回 HTTP {resp.status_code}")
    data = resp.json()
    return data if isinstance(data, dict) else {}


async def queue_state(client: httpx.AsyncClient, base: str, timeout: float = 5.0) -> dict[str, int]:
    data = await _raw_queue(client, base, timeout=timeout)
    return {"running": len(data.get("queue_running") or []),
            "pending": len(data.get("queue_pending") or [])}


def _node_errors(data: dict[str, Any]) -> str:
    """把 /prompt 的校验错误收成一句话，别把整坨 JSON 甩给用户。"""
    errs = data.get("node_errors") or {}
    parts: list[str] = []
    for node_id, row in list(errs.items())[:3]:
        if not isinstance(row, dict):
            continue
        for item in (row.get("errors") or [])[:1]:
            msg = str((item or {}).get("message") or "")[:120]
            detail = str((item or {}).get("details") or "")[:120]
            parts.append(f"节点 {node_id}：{msg}{(' - ' + detail) if detail else ''}")
    if parts:
        return "；".join(parts)
    err = data.get("error") or {}
    if isinstance(err, dict) and err.get("message"):
        return str(err.get("message"))[:180]
    return ""


async def upload_image(client: httpx.AsyncClient, base: str, raw: bytes,
                       filename: str = "ref.png", timeout: float = 30.0) -> str:
    """把参考图放进 ComfyUI 的 input 目录，返回它给的图片名（给 LoadImage 用）。"""
    b = base_of(base)
    try:
        resp = await client.post(f"{b}/upload/image",
                                 files={"image": (filename, raw, "image/png")},
                                 data={"overwrite": "true"}, timeout=timeout)
    except Exception as exc:
        raise ComfyError(f"参考图上传失败：{str(exc)[:120]}") from exc
    if resp.status_code >= 300:
        raise ComfyError(f"参考图被 ComfyUI 拒收（HTTP {resp.status_code}）："
                         f"{(resp.text or '')[:160]}")
    try:
        data = resp.json()
    except Exception:
        data = {}
    name = str((data or {}).get("name") or "")
    if not name:
        raise ComfyError("ComfyUI 上传成功但没返回文件名")
    return name


async def submit(client: httpx.AsyncClient, base: str, payload: dict[str, Any], *,
                 client_id: str = "", timeout: float = 30.0) -> str:
    """提交工作流，返回 prompt_id。校验失败直接抛可读错误。"""
    b = base_of(base)
    body = dict(payload or {})
    if client_id:
        body["client_id"] = client_id
    try:
        resp = await client.post(f"{b}/prompt", json=body, timeout=timeout)
    except Exception as exc:
        raise ComfyError(f"提交到 ComfyUI 失败：{str(exc)[:120]}") from exc
    try:
        data = resp.json()
    except Exception:
        data = {}
    if resp.status_code >= 300 or not isinstance(data, dict):
        detail = _node_errors(data if isinstance(data, dict) else {})
        raise ComfyError(f"ComfyUI 拒收工作流（HTTP {resp.status_code}）"
                         + (f"：{detail}" if detail else ""))
    prompt_id = str(data.get("prompt_id") or "")
    if not prompt_id:
        detail = _node_errors(data)
        raise ComfyError("ComfyUI 没返回任务号" + (f"：{detail}" if detail else ""))
    return prompt_id


async def _listen_ws(base: str, client_id: str, prompt_id: str,
                     emit: Callable[[int, str], None]) -> None:
    """后台听 WebSocket；连不上就静默退出，由轮询兜底。"""
    try:
        import websockets

        async with websockets.connect(ws_url(base, client_id),
                                      open_timeout=WS_OPEN_TIMEOUT,
                                      close_timeout=2) as ws:
            async for raw in ws:
                try:
                    data = json.loads(raw)
                except Exception:
                    continue
                event = parse_event(data, prompt_id)
                if not event:
                    continue
                emit(int(event.get("progress") or 0), str(event.get("stage") or ""))
                if event.get("done"):
                    return
    except asyncio.CancelledError:
        raise
    except Exception:
        return


async def outputs(client: httpx.AsyncClient, base: str, prompt_id: str,
                  timeout: float = 10.0) -> list[dict[str, Any]]:
    """从 /history 读产物；顺手把节点级错误翻译成异常。"""
    b = base_of(base)
    resp = await client.get(f"{b}/history/{prompt_id}", timeout=timeout)
    if resp.status_code != 200:
        return []
    try:
        data = resp.json()
    except Exception:
        return []
    entry = (data or {}).get(prompt_id) or {}
    if not isinstance(entry, dict) or not entry:
        return []
    status = entry.get("status") or {}
    if str(status.get("status_str") or "") == "error":
        detail = ""
        for item in (status.get("messages") or []):
            if isinstance(item, list) and len(item) > 1 and item[0] == "execution_error":
                info = item[1] or {}
                detail = str(info.get("exception_message") or "")[:180]
                break
        raise ComfyError("ComfyUI 执行失败" + (f"：{detail}" if detail else ""))
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    for node_id, node in (entry.get("outputs") or {}).items():
        if not isinstance(node, dict):
            continue
        for key in ("images", "gifs", "videos"):
            for item in node.get(key) or []:
                if not isinstance(item, dict) or not item.get("filename"):
                    continue
                query = urlencode({"filename": item.get("filename", ""),
                                   "subfolder": item.get("subfolder", ""),
                                   "type": item.get("type", "output")})
                url = f"{b}/view?{query}"
                if url in seen:
                    continue
                seen.add(url)
                found.append({
                    "url": url,
                    "filename": str(item.get("filename") or ""),
                    "subfolder": str(item.get("subfolder") or ""),
                    "type": str(item.get("type") or "output"),
                    "animated": bool(item.get("animated")) or key != "images",
                    "node": str(node_id),
                })
    return found


async def cancel(client: httpx.AsyncClient, base: str, prompt_id: str,
                 timeout: float = 8.0) -> dict[str, Any]:
    """取消：排队中就删队列项，已经在跑才发 interrupt（不误伤别人的任务）。"""
    b = base_of(base)
    out = {"prompt_id": prompt_id, "interrupted": False, "deleted": False, "note": ""}
    if not prompt_id:
        out["note"] = "没有任务号，跳过取消"
        return out
    running_ids: list[str] = []
    try:
        data = await _raw_queue(client, b, timeout=timeout)
        for row in data.get("queue_running") or []:
            if isinstance(row, list) and len(row) > 1:
                running_ids.append(str(row[1]))
    except Exception as exc:
        out["note"] = f"队列读不到：{str(exc)[:80]}"
    try:
        if prompt_id in running_ids:
            resp = await client.post(f"{b}/interrupt", json={}, timeout=timeout)
            out["interrupted"] = resp.status_code < 300
            if not out["interrupted"]:
                out["note"] = f"interrupt 返回 HTTP {resp.status_code}"
        else:
            resp = await client.post(f"{b}/queue", json={"delete": [prompt_id]}, timeout=timeout)
            out["deleted"] = resp.status_code < 300
            if not out["deleted"]:
                out["note"] = f"删队列返回 HTTP {resp.status_code}"
    except Exception as exc:
        out["note"] = f"取消请求失败：{str(exc)[:100]}"
    return out


async def wait(client: httpx.AsyncClient, base: str, prompt_id: str, *,
               client_id: str = "", timeout: float = 600.0,
               on_progress: Callable[[int, str], None] | None = None,
               should_stop: Callable[[], bool] | None = None,
               poll_s: float = DEFAULT_POLL_S) -> list[dict[str, Any]]:
    """等任务结束并返回产物。

    - WebSocket 有进度就用；没有就只靠 `/history` 轮询；
    - `should_stop()` 为真或协程被取消时，会顺手把 ComfyUI 那边也停掉再抛错；
    - 超时抛 `ComfyError`，消息里带已等待秒数。
    """
    b = base_of(base)
    started = time.monotonic()
    last: tuple[int, str] = (-1, "")

    def emit(pct: int, stage: str) -> None:
        nonlocal last
        pct = max(0, min(100, int(pct or 0)))
        if (pct, stage) == last:
            return
        last = (pct, stage)
        if on_progress:
            try:
                on_progress(pct, stage)
            except Exception:
                pass

    listener: asyncio.Task | None = None
    if client_id:
        listener = asyncio.create_task(_listen_ws(b, client_id, prompt_id, emit))
    try:
        while True:
            if time.monotonic() - started > timeout:
                # 别把自己判死就把队列留给下一个任务：CPU 出图一张十几分钟，
                # 半途放弃的活必须真停掉，否则后面所有生成都排在它后面
                await asyncio.shield(cancel(client, b, prompt_id))
                raise ComfyError(f"等了 {int(timeout)} 秒还没出结果，"
                                 "工作流可能太重或被别的任务堵着（已帮你停掉这个任务）")
            if should_stop and should_stop():
                await cancel(client, b, prompt_id)
                raise ComfyError("任务已取消")
            try:
                items = await outputs(client, b, prompt_id)
            except ComfyError:
                raise
            if items:
                emit(100, "完成")
                return items
            await asyncio.sleep(max(0.2, float(poll_s)))
    except asyncio.CancelledError:
        await asyncio.shield(cancel(client, b, prompt_id))
        raise
    finally:
        if listener and not listener.done():
            listener.cancel()
