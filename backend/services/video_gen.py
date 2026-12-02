"""视频生成归一：OpenAI 兼容接口、ComfyUI 工作流、自定义 HTTP 工具。

跟 `image_gen.py` 是同一套思路——调用方只面对 `generate()`，不关心底层是谁。
区别只有两点：视频是分钟级任务（所以有进度回调），产出必须落盘（外链活不过半天）。

三种 provider：
- openai：`POST {base}/v1/videos`，同步返回地址就直接用；只返回任务 id 就轮询到结束；
- comfyui：把控制台里配的工作流模板（ComfyUI「Save (API Format)」导出的 JSON）填好占位符
  提交到 /prompt，再轮询 /history 取产物；
- custom：复用「自定义工具」里登记的工具名，由那套 HTTP 模板产出视频地址。
"""
from __future__ import annotations

import asyncio
import json
import re
import time
import urllib.parse
from typing import Any, Callable

import httpx

from ..config import load_config, save_config
from . import custom_tools, media

PROVIDERS = ("openai", "comfyui", "custom")
PROVIDER_LABEL = {"openai": "OpenAI 兼容视频接口", "comfyui": "ComfyUI 视频工作流",
                  "custom": "自定义工具"}
DEFAULTS: dict[str, Any] = {
    "provider": "openai",
    "base_url": "http://127.0.0.1:8188",
    "model": "",
    "size": "1280x720",
    "seconds": 5,
    "fps": 24,
    "timeout": 300,
    "workflow": "",
    "tool": "",
    "negative": "",
}

POLL_INTERVAL = 4.0
WORKFLOW_HINT = (
    "在 ComfyUI 里搭好工作流后用「Save (API Format)」导出，把 JSON 粘到这里。"
    "可用占位符：{{prompt}} {{negative}} {{width}} {{height}} {{seconds}} {{fps}} {{seed}}。"
)

Progress = Callable[[int, str], None] | None


def current(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = cfg if isinstance(cfg, dict) else load_config()
    saved = cfg.get("video_gen") if isinstance(cfg.get("video_gen"), dict) else {}
    out = {**DEFAULTS, **{k: saved[k] for k in DEFAULTS if k in saved}}
    out["provider"] = out["provider"] if out["provider"] in PROVIDERS else "openai"
    try:
        out["seconds"] = max(1, min(60, int(out.get("seconds") or 5)))
        out["fps"] = max(6, min(60, int(out.get("fps") or 24)))
        out["timeout"] = max(30, min(1800, int(out.get("timeout") or 300)))
    except Exception:
        out.update({"seconds": 5, "fps": 24, "timeout": 300})
    return out


def save(patch: dict[str, Any]) -> dict[str, Any]:
    cfg = load_config()
    cur = current(cfg)
    next_cfg = {**cur}
    for k in DEFAULTS:
        if k in patch and patch[k] is not None:
            next_cfg[k] = patch[k]
    if next_cfg["provider"] not in PROVIDERS:
        raise ValueError("视频引擎只能是 openai / comfyui / custom")
    try:
        next_cfg["seconds"] = max(1, min(60, int(next_cfg.get("seconds") or 5)))
        next_cfg["fps"] = max(6, min(60, int(next_cfg.get("fps") or 24)))
        next_cfg["timeout"] = max(30, min(1800, int(next_cfg.get("timeout") or 300)))
    except Exception as exc:
        raise ValueError("时长 / 帧率 / 超时必须是整数") from exc
    next_cfg["base_url"] = str(next_cfg.get("base_url") or "").strip().rstrip("/")
    if next_cfg["provider"] in ("openai", "comfyui") and not next_cfg["base_url"].startswith(
            ("http://", "https://")):
        raise ValueError("接口地址要以 http:// 或 https:// 开头")
    workflow = str(next_cfg.get("workflow") or "").strip()
    if workflow:
        try:
            json.loads(custom_tools._fill(workflow, {"prompt": "x", "negative": "", "width": "512",
                                                     "height": "512", "seconds": "5", "fps": "24",
                                                     "seed": "0"}))
        except Exception as exc:
            raise ValueError("工作流模板不是合法 JSON（占位符替换后仍解析失败）") from exc
    next_cfg["workflow"] = workflow
    cfg["video_gen"] = {k: next_cfg[k] for k in DEFAULTS}
    save_config(cfg)
    return next_cfg


def _videos_url(base: str) -> str:
    base = base.rstrip("/")
    if base.endswith("/videos"):
        return base
    if base.endswith("/v1"):
        return base + "/videos"
    return base + "/v1/videos"


def _size_pair(size: str) -> tuple[int, int]:
    try:
        w, h = [int(x) for x in str(size or "").lower().split("x", 1)]
        if 64 <= w <= 4096 and 64 <= h <= 4096:
            return w, h
    except Exception:
        pass
    return 1280, 720


VIDEO_EXT = (".mp4", ".webm", ".mov", ".mkv", ".m4v")
_STATUS_OK = ("completed", "succeeded", "success", "finished", "done", "ready")
_STATUS_BAD = ("failed", "error", "cancelled", "canceled")


def find_video_url(payload: Any, depth: int = 0) -> str:
    """从任意响应里捞出视频地址：先认扩展名，再认 video_url 这类字段。"""
    if depth > 8 or payload is None:
        return ""
    if isinstance(payload, str):
        text = payload.strip()
        if text.startswith("data:video/"):
            return text
        if re.match(r"^https?://", text) and text.split("?", 1)[0].lower().endswith(VIDEO_EXT):
            return text
        return ""
    if isinstance(payload, dict):
        for key in ("video_url", "videoUrl", "url", "output", "result", "file_url"):
            value = payload.get(key)
            found = find_video_url(value, depth + 1)
            if found:
                return found
        for value in payload.values():
            found = find_video_url(value, depth + 1)
            if found:
                return found
        return ""
    if isinstance(payload, list):
        for value in payload:
            found = find_video_url(value, depth + 1)
            if found:
                return found
    return ""


def _status_of(payload: Any) -> str:
    if isinstance(payload, dict):
        for key in ("status", "state", "task_status"):
            if isinstance(payload.get(key), str):
                return str(payload[key]).strip().lower()
        for value in payload.values():
            found = _status_of(value)
            if found:
                return found
    return ""


def _task_id(payload: Any) -> str:
    if isinstance(payload, dict):
        for key in ("id", "task_id", "taskId", "request_id"):
            if isinstance(payload.get(key), (str, int)) and str(payload[key]).strip():
                return str(payload[key]).strip()
        for value in payload.values():
            found = _task_id(value)
            if found:
                return found
    return ""


def render_workflow(template: str, *, prompt: str, negative: str, width: int, height: int,
                    seconds: int, fps: int, seed: int) -> dict[str, Any] | None:
    """占位符替换后解析成 dict；模板里的 {{seed}} 固定成同一个数，避免每次不一样。"""
    text = custom_tools._fill(template or "", {
        "prompt": prompt, "negative": negative, "width": width, "height": height,
        "seconds": seconds, "fps": fps, "seed": seed,
    })
    try:
        data = json.loads(text)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


async def _comfy_video(client: httpx.AsyncClient, base: str, payload: Any, timeout: float,
                       on_progress: Progress) -> list[dict[str, Any]]:
    """轮询 /history/{prompt_id}，把 VHS_VideoCombine / SaveVideo 之类的产物拼成 /view 地址。"""
    prompt_id = str((payload or {}).get("prompt_id") or "").strip() if isinstance(payload, dict) else ""
    if not prompt_id:
        return []
    root = custom_tools._comfy_base(base.rstrip("/") + "/prompt") or base
    deadline = time.monotonic() + max(30, timeout)
    polls = 0
    while time.monotonic() < deadline:
        await asyncio.sleep(POLL_INTERVAL)
        polls += 1
        if on_progress:
            on_progress(min(85, 20 + polls * 3), f"等待 ComfyUI 出片（第 {polls} 次查询）")
        try:
            resp = await client.get(f"{root}/history/{prompt_id}", timeout=15)
            data = resp.json() if resp.status_code == 200 else {}
        except Exception:
            continue
        entry = (data or {}).get(prompt_id) or {}
        sources: list[str] = []
        for node in (entry.get("outputs") or {}).values():
            if not isinstance(node, dict):
                continue
            for key in ("gifs", "videos", "files", "images"):
                for f in node.get(key) or []:
                    if not isinstance(f, dict) or not f.get("filename"):
                        continue
                    query = urllib.parse.urlencode({
                        "filename": f.get("filename", ""),
                        "subfolder": f.get("subfolder", ""),
                        "type": f.get("type", "output"),
                    })
                    sources.append(f"{root}/view?{query}")
        if sources:
            out: list[dict[str, Any]] = []
            for src in sources[:3]:
                got = await media.save_stream(client, src, kind="video",
                                              hint=src.split("filename=")[-1].split("&")[0], timeout=180)
                if got:
                    out.append(got)
            return out
    return []


async def generate(prompt: str, *, negative: str = "", size: str = "", seconds: int = 0,
                   fps: int = 0, provider: str = "", base_url: str = "", model: str = "",
                   timeout: int = 0, workflow: str = "", tool: str = "",
                   image: str = "", cfg: dict[str, Any] | None = None,
                   on_progress: Progress = None) -> dict[str, Any]:
    """返回 {ok, provider, media, dur_ms, text, error}；media 是统一媒体条目列表。"""
    base_cfg = current(cfg)
    prov = (provider or base_cfg["provider"]).lower()
    if prov not in PROVIDERS:
        return {"ok": False, "provider": prov, "media": [], "dur_ms": 0,
                "error": "未知视频引擎", "text": "未知视频引擎"}
    base = str(base_url or base_cfg["base_url"] or "").strip().rstrip("/")
    model = model or str(base_cfg.get("model") or "")
    size = size or str(base_cfg.get("size") or "1280x720")
    seconds = int(seconds or base_cfg.get("seconds") or 5)
    seconds = max(1, min(60, seconds))
    fps = int(fps or base_cfg.get("fps") or 24)
    timeout = int(timeout or base_cfg.get("timeout") or 300)
    workflow = workflow or str(base_cfg.get("workflow") or "")
    tool = tool or str(base_cfg.get("tool") or "")
    negative = negative or str(base_cfg.get("negative") or "")
    prompt = (prompt or "").strip()
    if not prompt:
        return {"ok": False, "provider": prov, "media": [], "dur_ms": 0,
                "error": "画面描述不能为空", "text": "画面描述不能为空"}
    width, height = _size_pair(size)
    started = time.monotonic()
    limit = httpx.Timeout(connect=10, read=max(60, min(timeout, 900)), write=30, pool=10)
    note = ""
    items: list[dict[str, Any]] = []
    try:
        async with httpx.AsyncClient(timeout=limit, follow_redirects=True) as client:
            if prov == "openai":
                if on_progress:
                    on_progress(10, "提交生成任务")
                url = _videos_url(base)
                body: dict[str, Any] = {"prompt": prompt, "size": size, "seconds": seconds}
                if model:
                    body["model"] = model
                if negative:
                    body["negative_prompt"] = negative
                resp = await client.post(url, json=body, headers={"Content-Type": "application/json"})
                if resp.status_code >= 300:
                    raise RuntimeError(f"HTTP {resp.status_code}: {(resp.text or '')[:200]}")
                try:
                    payload: Any = resp.json()
                except Exception:
                    payload = {}
                src = find_video_url(payload)
                if not src:
                    task = _task_id(payload)
                    status = _status_of(payload)
                    if status in _STATUS_BAD:
                        raise RuntimeError(f"任务失败：{status}")
                    if not task:
                        raise RuntimeError("接口没有返回视频地址也没有返回任务 id")
                    deadline = time.monotonic() + timeout
                    polls = 0
                    while time.monotonic() < deadline:
                        await asyncio.sleep(POLL_INTERVAL)
                        polls += 1
                        if on_progress:
                            on_progress(min(85, 15 + polls * 5), f"生成中（第 {polls} 次查询）")
                        r2 = await client.get(f"{_videos_url(base)}/{task}", timeout=20)
                        if r2.status_code >= 300:
                            continue
                        try:
                            data2: Any = r2.json()
                        except Exception:
                            continue
                        src = find_video_url(data2)
                        if src:
                            break
                        if _status_of(data2) in _STATUS_BAD:
                            raise RuntimeError(f"任务失败：{_status_of(data2)}")
                note = f"{PROVIDER_LABEL[prov]} · {url}"
                if src:
                    if on_progress:
                        on_progress(88, "下载成片到本机")
                    got = await media.save_stream(client, src, kind="video",
                                                  hint="video.mp4", timeout=timeout)
                    if got:
                        got["meta"].update({"prompt": prompt, "model": model, "seconds": seconds,
                                            "resolution": f"{width}x{height}", "fps": fps})
                        items = [got]
                    else:
                        raise RuntimeError("视频下载失败（地址可能已过期）")
            elif prov == "comfyui":
                if not workflow.strip():
                    raise RuntimeError("还没配置 ComfyUI 视频工作流，请到控制台「生成服务」粘贴工作流 JSON")
                submit = base.rstrip("/") + "/prompt"
                payload = render_workflow(workflow, prompt=prompt, negative=negative, width=width,
                                          height=height, seconds=seconds, fps=fps, seed=0)
                if not payload:
                    raise RuntimeError("视频工作流模板解析失败，请检查 JSON 与占位符")
                if on_progress:
                    on_progress(12, "提交 ComfyUI 工作流")
                resp = await client.post(submit, json=payload, timeout=60)
                if resp.status_code >= 300:
                    raise RuntimeError(f"HTTP {resp.status_code}: {(resp.text or '')[:200]}")
                data = resp.json()
                items = await _comfy_video(client, base, data, max(60, timeout), on_progress)
                for got in items:
                    got["meta"].update({"prompt": prompt, "model": model, "seconds": seconds,
                                        "resolution": f"{width}x{height}", "fps": fps})
                note = f"ComfyUI · {submit}（提交后轮询 /history 取片）"
                if not items:
                    raise RuntimeError("ComfyUI 跑完了但没有输出视频，检查工作流是否含视频合成节点")
            else:
                row = await custom_tools.by_name(tool) if tool else None
                if not row:
                    raise RuntimeError(f"自定义工具 {tool or '（未配置）'} 不存在")
                if not int(row.get("enabled") or 0):
                    raise RuntimeError(f"自定义工具 {row.get('name')} 已停用")
                if on_progress:
                    on_progress(20, f"调用自定义工具 {row.get('name')}")
                args = {"prompt": prompt, "negative": negative, "seconds": seconds,
                        "duration": seconds, "size": size, "width": width, "height": height,
                        "fps": fps, "model": model, "image": image}
                result = await custom_tools.call(row, args)
                if not result.get("ok"):
                    raise RuntimeError(str(result.get("error") or "自定义工具调用失败")[:200])
                found = result.get("media") or []
                for entry in found[:4]:
                    if not isinstance(entry, dict) or entry.get("type") != "video" or not entry.get("url"):
                        continue
                    got = await media.save_stream(client, entry["url"], kind="video",
                                                  hint=entry.get("name") or "video.mp4", timeout=timeout)
                    if got:
                        got["meta"].update({"prompt": prompt, "model": model, "seconds": seconds})
                        items.append(got)
                note = f"{PROVIDER_LABEL[prov]} · {row.get('name')}"
                if not items:
                    raise RuntimeError("自定义工具没有返回可用的视频地址")
        dur = int((time.monotonic() - started) * 1000)
        if on_progress:
            on_progress(100, "完成")
        if not items:
            return {"ok": False, "provider": prov, "media": [], "dur_ms": dur,
                    "error": "生成完成但没有拿到视频", "text": f"{note} · 没有取到视频"}
        return {"ok": True, "provider": prov, "label": PROVIDER_LABEL[prov], "media": items,
                "dur_ms": dur, "size": f"{width}x{height}",
                "text": f"{note} · {len(items)} 段 · {dur} ms", "error": ""}
    except Exception as exc:
        dur = int((time.monotonic() - started) * 1000)
        msg = str(exc)[:240]
        return {"ok": False, "provider": prov, "media": [], "dur_ms": dur,
                "error": msg, "text": f"{PROVIDER_LABEL.get(prov, prov)} 调用失败：{msg}"}
