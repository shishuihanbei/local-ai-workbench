"""视频生成统一入口：一个接口，五种接入方式。

对外永远只有一个 `generate()` 和一条 `/api/media/video`；底下是谁在干活，
由「服务预设（preset）」决定。给用户看到的就是「选一个服务 → 填 Key → 选模型」。

五种接入：
- comfyui  本地 ComfyUI 工作流（免费，自己电脑出片）
- ark      火山方舟 · 即梦 Seedance（填一个 Key 就能用）
- openai   OpenAI 兼容接口（各类聚合网关、自建服务）
- custom   复用「自定义工具」里登记的 HTTP 工具
- generic  通用 HTTP 轮询（自填提交/轮询地址与请求体模板，任何厂商都能接）

密钥只存在本机配置里，接口返回时一律打码；试跑可以直接带一份临时 Key，不落库。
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
from . import custom_tools, media, upstream, video_tools

PROVIDERS = ("comfyui", "ark", "openai", "custom", "generic")
PROVIDER_LABEL = {
    "comfyui": "ComfyUI 本地工作流",
    "ark": "火山方舟 · 即梦 Seedance",
    "openai": "OpenAI 兼容视频接口",
    "custom": "自定义工具",
    "generic": "通用 HTTP 轮询",
}

# 给控制台直接渲染的「服务卡片」：每个都是照着填就能跑的最低要求
PRESETS: list[dict[str, Any]] = [
    {
        "id": "ark",
        "label": "火山方舟 · 即梦 Seedance",
        "tagline": "字节官方视频模型，填一个 API Key 就能用，成片质量最好。",
        "cost": "按量付费",
        "need": ["api_key", "model"],
        "base_url": "https://ark.cn-beijing.volces.com",
        "key_url": "https://console.volcengine.com/ark",
        "steps": [
            "打开火山方舟控制台，开通「视频生成」并创建 API Key",
            "在「模型广场」找到 Seedance 视频模型，复制模型 ID",
            "把 Key 和模型 ID 填到下面，点「测试连接」确认能通",
        ],
    },
    {
        "id": "comfyui",
        "label": "ComfyUI 本地出片",
        "tagline": "装在自己电脑上的工作流引擎，不花钱，但要先有 ComfyUI。",
        "cost": "免费（吃显卡）",
        "need": ["base_url", "workflow"],
        "base_url": "http://127.0.0.1:8188",
        "steps": [
            "打开 ComfyUI，载入一个视频工作流（AnimateDiff / SVD 都行）",
            "用「Save (API Format)」导出 JSON，整段粘到下面的工作流框",
            "保留 {{prompt}} 占位符，其余按你的工作流实际情况",
        ],
    },
    {
        "id": "openai",
        "label": "OpenAI 兼容接口",
        "tagline": "任何提供 /v1/videos 的服务都能接：聚合网关、公司内网、自己搭的都行。",
        "cost": "看服务商",
        "need": ["base_url"],
        "optional": ["api_key", "model"],
        "steps": [
            "填服务地址（写到域名或 /v1 为止即可，程序会自己补 /v1/videos）",
            "填服务商给的 API Key 和模型名",
            "点「测试连接」看通不通，再点「试跑」出一段真视频",
        ],
    },
    {
        "id": "custom",
        "label": "自定义工具",
        "tagline": "你自己在「自定义工具」里登记过的 HTTP 工具，出片逻辑完全自己定。",
        "cost": "自己掌控",
        "need": ["tool"],
        "steps": [
            "先去「自定义工具」页登记一个能返回视频地址的工具",
            "把工具名填到下面，保存即可",
        ],
    },
    {
        "id": "generic",
        "label": "通用 HTTP 轮询（高级）",
        "tagline": "任何「提交任务 → 拿 id → 轮询结果」的视频服务，用模板就能接进来。",
        "cost": "看服务商",
        "need": ["base_url", "submit_path", "poll_path"],
        "optional": ["api_key", "body_template"],
        "steps": [
            "按服务商文档填「提交路径」，请求体用 JSON 模板，{{prompt}} 会自动替换",
            "填「轮询路径」，用 {{task_id}} 占位",
            "返回里的视频地址会自动识别（video_url / url / output 都认）",
        ],
    },
]

DEFAULTS: dict[str, Any] = {
    "provider": "ark",
    "base_url": "https://ark.cn-beijing.volces.com",
    "model": "",
    "api_key": "",
    "size": "1280x720",
    "seconds": 5,
    "fps": 24,
    "timeout": 300,
    "workflow": "",
    "tool": "",
    "negative": "",
    "submit_path": "",
    "poll_path": "",
    "body_template": "",
}

POLL_INTERVAL = 4.0
WORKFLOW_HINT = (
    "在 ComfyUI 里搭好工作流后用「Save (API Format)」导出，把 JSON 粘到这里。"
    "可用占位符：{{prompt}} {{negative}} {{width}} {{height}} {{seconds}} {{fps}} {{seed}}。"
)
ARK_SUBMIT = "/api/v3/contents/generations/tasks"
SECRET_FIELDS = ("api_key",)

Progress = Callable[[int, str], None] | None


def preset_of(provider: str) -> dict[str, Any]:
    for row in PRESETS:
        if row["id"] == provider:
            return row
    return PRESETS[0]


def presets() -> list[dict[str, Any]]:
    """控制台用的服务清单：带一句话说明、要填什么、去哪拿 Key。"""
    return [dict(row) for row in PRESETS]


def _mask(value: str) -> str:
    value = str(value or "")
    if not value:
        return ""
    return "•" * 6 + value[-4:] if len(value) > 8 else "•" * len(value)


def public(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """给接口/控制台看的配置：密钥只留尾号，其余原样。"""
    out = current(cfg)
    for key in SECRET_FIELDS:
        raw = out.get(key) or ""
        out[key] = ""
        out[f"{key}_set"] = bool(raw)
        out[f"{key}_tail"] = _mask(raw)[-4:] if raw else ""
    out["provider"] = out["provider"] if out["provider"] in PROVIDERS else "ark"
    out["presets"] = presets()
    out["labels"] = dict(PROVIDER_LABEL)
    out["workflow_hint"] = WORKFLOW_HINT
    return out


def current(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """cfg 可以是顶层配置（含 video_gen），也可以是 save() 返回的扁平配置。"""
    if isinstance(cfg, dict) and isinstance(cfg.get("video_gen"), dict):
        saved = cfg["video_gen"]
    elif isinstance(cfg, dict) and "provider" in cfg:
        saved = {k: cfg[k] for k in DEFAULTS if k in cfg}
    else:
        cfg = cfg if isinstance(cfg, dict) else load_config()
        saved = cfg.get("video_gen") if isinstance(cfg.get("video_gen"), dict) else {}
    out = {**DEFAULTS, **{k: saved[k] for k in DEFAULTS if k in saved}}
    out["provider"] = out["provider"] if out["provider"] in PROVIDERS else "ark"
    if out["provider"] != "openai" and not str(out.get("base_url") or "").strip():
        out["base_url"] = str(preset_of(out["provider"]).get("base_url") or "")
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
    # 密钥：不传就是「保持不变」，传空串+clear 才是「删掉」
    if patch.get("api_key_clear"):
        next_cfg["api_key"] = ""
    elif str(patch.get("api_key") or "").strip():
        next_cfg["api_key"] = str(patch["api_key"]).strip()
    if next_cfg["provider"] not in PROVIDERS:
        raise ValueError("视频服务只能是：" + " / ".join(PROVIDERS))
    try:
        next_cfg["seconds"] = max(1, min(60, int(next_cfg.get("seconds") or 5)))
        next_cfg["fps"] = max(6, min(60, int(next_cfg.get("fps") or 24)))
        next_cfg["timeout"] = max(30, min(1800, int(next_cfg.get("timeout") or 300)))
    except Exception as exc:
        raise ValueError("时长 / 帧率 / 超时必须是整数") from exc
    next_cfg["base_url"] = str(next_cfg.get("base_url") or "").strip().rstrip("/")
    if next_cfg["provider"] in ("openai", "comfyui", "ark", "generic") and not str(
            next_cfg["base_url"]).startswith(("http://", "https://")):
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
    template = str(next_cfg.get("body_template") or "").strip()
    if template:
        try:
            json.loads(custom_tools._fill(template, {"prompt": "x", "seconds": "5", "size": "1280x720",
                                                     "model": "m"}))
        except Exception as exc:
            raise ValueError("请求体模板不是合法 JSON（占位符替换后仍解析失败）") from exc
    next_cfg["body_template"] = template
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


def _join(base: str, path: str) -> str:
    path = str(path or "").strip()
    if path.startswith(("http://", "https://")):
        return path
    return base.rstrip("/") + "/" + path.lstrip("/") if path else base.rstrip("/")


def _hint_of(url: str) -> str:
    """落盘扩展名跟着源地址走：webm 就存 .webm，交给 FFmpeg 收口时再转 mp4。"""
    name = str(url or "").split("?", 1)[0].rsplit("/", 1)[-1]
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return f"video.{ext}" if ext and len(ext) <= 5 and ext.isalnum() else "video.mp4"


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


def _error_of(payload: Any) -> str:
    if isinstance(payload, dict):
        for key in ("error", "message", "detail"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:160]
            if isinstance(value, dict):
                inner = value.get("message") or value.get("code")
                if inner:
                    return str(inner)[:160]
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


def ark_body(prompt: str, model: str) -> dict[str, Any]:
    """火山方舟视频任务请求体：一句话描述 + 模型 ID，参数走服务端默认。"""
    return {"model": model, "content": [{"type": "text", "text": prompt}]}


def generic_body(template: str, *, prompt: str, negative: str, size: str, seconds: int,
                 fps: int, model: str) -> dict[str, Any]:
    """通用模板：没填模板就退化成最朴素的 {prompt}。"""
    if not str(template or "").strip():
        return {"prompt": prompt, "model": model, "size": size, "seconds": seconds}
    filled = custom_tools._fill(template, {
        "prompt": prompt, "negative": negative, "size": size, "seconds": seconds,
        "fps": fps, "model": model, "width": _size_pair(size)[0], "height": _size_pair(size)[1],
    })
    try:
        data = json.loads(filled)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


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


async def _poll(provider: str, client: httpx.AsyncClient, poll_url: str, headers: dict[str, str],
                timeout: int, on_progress: Progress) -> str:
    """通用轮询：拿到视频地址就返回，任务失败就抛。"""
    deadline = time.monotonic() + max(60, timeout)
    polls = 0
    while time.monotonic() < deadline:
        await asyncio.sleep(POLL_INTERVAL)
        polls += 1
        if on_progress:
            on_progress(min(85, 15 + polls * 5), f"生成中（第 {polls} 次查询）")
        try:
            r2 = await client.get(poll_url, headers=headers, timeout=25)
        except Exception:
            continue
        if r2.status_code >= 300:
            continue
        try:
            data2: Any = r2.json()
        except Exception:
            continue
        src = find_video_url(data2)
        if src:
            return src
        status = _status_of(data2)
        if status in _STATUS_BAD:
            raise RuntimeError(f"任务失败：{_error_of(data2) or status}")
    raise RuntimeError(f"{PROVIDER_LABEL.get(provider, provider)} 超时没有出片（{polls} 次查询）")


async def generate(prompt: str, *, negative: str = "", size: str = "", seconds: int = 0,
                   fps: int = 0, provider: str = "", base_url: str = "", model: str = "",
                   timeout: int = 0, workflow: str = "", tool: str = "", api_key: str = "",
                   submit_path: str = "", poll_path: str = "", body_template: str = "",
                   image: str = "", cfg: dict[str, Any] | None = None,
                   on_progress: Progress = None) -> dict[str, Any]:
    """统一入口：返回 {ok, provider, media, dur_ms, text, error}，media 是统一媒体条目。"""
    base_cfg = current(cfg)
    prov = (provider or base_cfg["provider"]).lower()
    if prov not in PROVIDERS:
        return {"ok": False, "provider": prov, "media": [], "dur_ms": 0,
                "error": "未知视频服务", "text": "未知视频服务"}
    preset = preset_of(prov)
    base = str(base_url or base_cfg["base_url"] or preset.get("base_url") or "").strip().rstrip("/")
    model = model or str(base_cfg.get("model") or "")
    api_key = api_key or str(base_cfg.get("api_key") or "")
    size = size or str(base_cfg.get("size") or "1280x720")
    seconds = int(seconds or base_cfg.get("seconds") or 5)
    seconds = max(1, min(60, seconds))
    fps = int(fps or base_cfg.get("fps") or 24)
    timeout = int(timeout or base_cfg.get("timeout") or 300)
    workflow = workflow or str(base_cfg.get("workflow") or "")
    tool = tool or str(base_cfg.get("tool") or "")
    negative = negative or str(base_cfg.get("negative") or "")
    submit_path = submit_path or str(base_cfg.get("submit_path") or "")
    poll_path = poll_path or str(base_cfg.get("poll_path") or "")
    body_template = body_template or str(base_cfg.get("body_template") or "")
    prompt = (prompt or "").strip()
    if not prompt:
        return {"ok": False, "provider": prov, "media": [], "dur_ms": 0,
                "error": "画面描述不能为空", "text": "画面描述不能为空"}
    width, height = _size_pair(size)
    started = time.monotonic()
    limit = httpx.Timeout(connect=10, read=max(60, min(timeout, 900)), write=30, pool=10)
    note = ""
    items: list[dict[str, Any]] = []
    headers = upstream.json_headers(api_key)
    try:
        async with httpx.AsyncClient(timeout=limit, follow_redirects=True) as client:
            if prov == "comfyui":
                if not workflow.strip():
                    raise RuntimeError("还没配置 ComfyUI 视频工作流，请到控制台「视频生成」粘一份工作流 JSON")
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
            elif prov == "ark":
                if not api_key:
                    raise RuntimeError("还没填 API Key。到火山方舟控制台创建一个，粘到「API Key」即可")
                if not model:
                    raise RuntimeError("还没填模型名。在方舟控制台「模型广场」复制 Seedance 模型 ID")
                submit = _join(base or "https://ark.cn-beijing.volces.com", ARK_SUBMIT)
                if on_progress:
                    on_progress(10, "提交方舟视频任务")
                resp = await client.post(submit, json=ark_body(prompt, model), headers=headers)
                if resp.status_code >= 300:
                    raise RuntimeError(f"HTTP {resp.status_code}: {(resp.text or '')[:200]}")
                payload = resp.json()
                src = find_video_url(payload)
                if not src:
                    task = _task_id(payload)
                    if not task:
                        raise RuntimeError("方舟没有返回任务 id：" + (_error_of(payload) or "响应异常"))
                    if on_progress:
                        on_progress(20, f"任务已提交（{task}）")
                    src = await _poll(prov, client, _join(base, f"{ARK_SUBMIT}/{task}"), headers,
                                      timeout, on_progress)
                note = f"火山方舟 · {model}"
                got = await media.save_stream(client, src, kind="video", hint=_hint_of(src), timeout=timeout)
                if not got:
                    raise RuntimeError("视频下载失败（地址可能已过期）")
                got["meta"].update({"prompt": prompt, "model": model, "seconds": seconds,
                                    "resolution": f"{width}x{height}", "fps": fps})
                items = [got]
            elif prov == "openai":
                if on_progress:
                    on_progress(10, "提交生成任务")
                url = _videos_url(base)
                body: dict[str, Any] = {"prompt": prompt, "size": size, "seconds": seconds}
                if model:
                    body["model"] = model
                if negative:
                    body["negative_prompt"] = negative
                resp = await client.post(url, json=body, headers=headers)
                if resp.status_code >= 300:
                    raise RuntimeError(f"HTTP {resp.status_code}: {(resp.text or '')[:200]}")
                try:
                    payload: Any = resp.json()
                except Exception:
                    payload = {}
                src = find_video_url(payload)
                if not src:
                    task = _task_id(payload)
                    if _status_of(payload) in _STATUS_BAD:
                        raise RuntimeError(f"任务失败：{_status_of(payload)}")
                    if not task:
                        raise RuntimeError("接口没有返回视频地址也没有返回任务 id")
                    src = await _poll(prov, client, f"{_videos_url(base)}/{task}", headers, timeout,
                                      on_progress)
                note = f"{PROVIDER_LABEL[prov]} · {url}"
                if on_progress:
                    on_progress(88, "下载成片到本机")
                got = await media.save_stream(client, src, kind="video", hint=_hint_of(src),
                                              timeout=timeout)
                if got:
                    got["meta"].update({"prompt": prompt, "model": model, "seconds": seconds,
                                        "resolution": f"{width}x{height}", "fps": fps})
                    items = [got]
                else:
                    raise RuntimeError("视频下载失败（地址可能已过期）")
            elif prov == "custom":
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
            else:  # generic
                if not submit_path:
                    raise RuntimeError("还没填「提交路径」，通用模式至少要知道往哪提交")
                submit = _join(base, submit_path)
                body = generic_body(body_template, prompt=prompt, negative=negative, size=size,
                                    seconds=seconds, fps=fps, model=model)
                if not body:
                    raise RuntimeError("请求体模板不是合法 JSON")
                if on_progress:
                    on_progress(10, "提交任务")
                resp = await client.post(submit, json=body, headers=headers)
                if resp.status_code >= 300:
                    raise RuntimeError(f"HTTP {resp.status_code}: {(resp.text or '')[:200]}")
                payload = resp.json()
                src = find_video_url(payload)
                if not src:
                    task = _task_id(payload)
                    if not task:
                        raise RuntimeError("没有返回任务 id：" + (_error_of(payload) or "响应异常"))
                    if not poll_path:
                        raise RuntimeError("还没填「轮询路径」，无法查询任务")
                    poll_url = _join(base, poll_path.replace("{{task_id}}", task))
                    src = await _poll(prov, client, poll_url, headers, timeout, on_progress)
                note = f"通用轮询 · {submit}"
                got = await media.save_stream(client, src, kind="video", hint=_hint_of(src), timeout=timeout)
                if not got:
                    raise RuntimeError("视频下载失败（地址可能已过期）")
                got["meta"].update({"prompt": prompt, "model": model, "seconds": seconds})
                items = [got]
        # 收口：多段合并、非 mp4 转码、抽封面。没装 FFmpeg 就原样返回并打标记
        if items:
            try:
                items = await video_tools.finalize(items, width=width, height=height, fps=fps)
            except Exception:
                pass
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


async def probe(provider: str, *, base_url: str = "", api_key: str = "", model: str = "",
                tool: str = "", timeout: int = 20) -> dict[str, Any]:
    """「测试连接」：只探活，不生成，不烧额度。返回 {ok, message, status, hint}。"""
    prov = str(provider or "").strip().lower()
    if prov not in PROVIDERS:
        return {"ok": False, "status": 0, "message": "未知视频服务",
                "hint": "先在服务下拉里选一个"}
    base = str(base_url or "").strip().rstrip("/")
    if prov == "custom":
        row = await custom_tools.by_name(tool) if tool else None
        if not row:
            return {"ok": False, "status": 0, "message": f"自定义工具「{tool or '未填'}」不存在",
                    "hint": "先去「自定义工具」页登记，或检查工具名"}
        if not int(row.get("enabled") or 0):
            return {"ok": False, "status": 0, "message": f"自定义工具「{row.get('name')}」已停用",
                    "hint": "在「自定义工具」页启用它"}
        return {"ok": True, "status": 200, "message": f"工具「{row.get('name')}」可用",
                "hint": "点「试跑」出一段真视频最稳"}
    if prov == "comfyui":
        if not base:
            return {"ok": False, "status": 0, "message": "还没填 ComfyUI 地址", "hint": MANUAL_BASE_HINT}
        url = base + "/system_stats"
    elif prov == "ark":
        if not api_key:
            return {"ok": False, "status": 0, "message": "还没填 API Key",
                    "hint": "去方舟控制台创建后粘进来"}
        url = (base or "https://ark.cn-beijing.volces.com") + "/api/v3/models"
    elif prov == "openai":
        if not base:
            return {"ok": False, "status": 0, "message": "还没填接口地址", "hint": MANUAL_BASE_HINT}
        url = _videos_url(base).rsplit("/videos", 1)[0] + "/models"
    else:
        if not base:
            return {"ok": False, "status": 0, "message": "还没填接口地址", "hint": MANUAL_BASE_HINT}
        url = base
    headers = upstream.auth_header(api_key)
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(connect=8, read=max(10, timeout)),
                                     follow_redirects=True) as client:
            resp = await client.get(url, headers=headers)
        code = resp.status_code
        if code < 300:
            return {"ok": True, "status": code, "message": "连接正常，服务在线",
                    "hint": "点「试跑」出一段真视频最稳"}
        if code in (401, 403):
            return {"ok": False, "status": code, "message": "Key 无效或没有权限",
                    "hint": "检查 API Key 是否复制完整、有没有开通对应服务"}
        if code == 404:
            return {"ok": True, "status": code, "message": "地址能连上（但没有探活接口）",
                    "hint": "服务可能是不同版本，直接点「试跑」验证"}
        if code == 405:
            return {"ok": True, "status": code, "message": "服务在线（接口不接受 GET）",
                    "hint": "直接点「试跑」验证"}
        return {"ok": False, "status": code, "message": f"服务返回 HTTP {code}",
                "hint": "检查地址是否写对，或服务是否在运行"}
    except Exception as exc:
        return {"ok": False, "status": 0, "message": "连不上这个地址",
                "hint": f"{str(exc)[:120]} · 检查地址、网络和防火墙"}


MANUAL_BASE_HINT = "填服务地址，例：http://127.0.0.1:8188"

