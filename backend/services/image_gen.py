"""生图接口归一：不管后端是 OpenAI Images 兼容、ComfyUI、SD WebUI 还是自定义工具，
对外都只走 `generate()` 一个入口，返回站内可长期访问的图片地址。

和 `video_gen` 同一套做法：provider 差异沉在这里，上层（控制台、对话工具）只认
"选一个服务、填 Key、写描述"，不用关心每家请求体长什么样。
"""
from __future__ import annotations

import json
import time
from typing import Any

import httpx

from ..config import load_config, save_config
from . import custom_tools, upstream

PROVIDERS = ("openai", "comfyui", "sdwebui", "custom")
PROVIDER_LABEL = {
    "openai": "OpenAI Images 兼容",
    "comfyui": "ComfyUI 本地出图",
    "sdwebui": "Stable Diffusion WebUI",
    "custom": "自定义工具",
}

PRESETS: list[dict[str, Any]] = [
    {
        "id": "openai",
        "label": "OpenAI Images 兼容",
        "tagline": "任何提供 /v1/images/generations 的服务都能接：官方、聚合网关、中转站、自建都行。",
        "cost": "按张付费",
        "need": ["base_url"],
        "optional": ["api_key", "model"],
        "base_url": "",
        "key_url": "https://platform.openai.com/api-keys",
        "steps": [
            "填服务地址（写到域名或 /v1 为止即可，程序会自己补 /v1/images/generations）",
            "填服务商给的 API Key；模型名不确定就留空，用服务默认的",
            "点「测试连接」看通不通，再点「试跑」出一张真图",
        ],
    },
    {
        "id": "comfyui",
        "label": "ComfyUI 本地出图",
        "tagline": "装在你自己电脑上的出图引擎，不花钱，但要先有 ComfyUI。",
        "cost": "免费（吃显卡）",
        "need": ["base_url"],
        "optional": ["workflow", "ckpt"],
        "base_url": "http://127.0.0.1:8188",
        "steps": [
            "打开 ComfyUI（默认 8188 端口），确认浏览器里能正常出图",
            "工作流可留空（用内置的文生图模板），也可以粘「Save (API Format)」导出的 JSON",
            "填地址，点「测试连接」，再「试跑」一张",
        ],
    },
    {
        "id": "sdwebui",
        "label": "Stable Diffusion WebUI",
        "tagline": "Automatic1111 / Forge 都算，本机开 --api 就能被这里调用。",
        "cost": "免费（吃显卡）",
        "need": ["base_url"],
        "optional": ["ckpt"],
        "base_url": "http://127.0.0.1:7860",
        "steps": [
            "WebUI 启动时加 --api 参数（否则连不上）",
            "填地址（默认 7860 端口）",
            "点「测试连接」，再「试跑」一张",
        ],
    },
    {
        "id": "custom",
        "label": "自定义工具",
        "tagline": "你自己在「自定义工具」里登记过的 HTTP 工具，出图逻辑完全自己定。",
        "cost": "自己掌控",
        "need": ["tool"],
        "steps": [
            "先去「自定义工具」页登记一个能返回图片地址的工具（产出类型选图片）",
            "把工具名填到下面的「高级设置」里，保存即可",
            "点「试跑」验证一次",
        ],
    },
]

MANUAL_BASE_HINT = "本机服务就填 http://127.0.0.1:端口；远程服务填服务商给的地址"
WORKFLOW_HINT = (
    "留空就用内置的文生图工作流。也可以粘「Save (API Format)」导出的 JSON，"
    "可用占位符：{{prompt}} {{negative}} {{width}} {{height}} {{steps}} {{ckpt}}。"
)

DEFAULTS: dict[str, Any] = {
    "provider": "openai",
    "base_url": "",
    "model": "",
    "api_key": "",
    "size": "1024x1024",
    "steps": 20,
    "negative": "",
    "ckpt": "sd_xl_base_1.0.safetensors",
    "timeout": 90,
    "workflow": "",
    "tool": "",
}


def current(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """读配置。整份 cfg、或 save() 返回的扁平配置，都认。"""
    cfg = cfg if isinstance(cfg, dict) else load_config()
    flat = bool(cfg.get("provider")) and "image_gen" not in cfg
    saved = cfg if flat else (cfg.get("image_gen") if isinstance(cfg.get("image_gen"), dict) else {})
    out = {**DEFAULTS, **{k: saved[k] for k in DEFAULTS if k in saved}}
    out["provider"] = out["provider"] if out["provider"] in PROVIDERS else "openai"
    try:
        out["steps"] = max(1, min(150, int(out.get("steps") or 20)))
    except Exception:
        out["steps"] = 20
    try:
        out["timeout"] = max(10, min(300, int(out.get("timeout") or 90)))
    except Exception:
        out["timeout"] = 90
    return out


def _tail(key: str) -> str:
    key = str(key or "")
    return key[-4:] if len(key) >= 8 else ""


def public(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """给控制台的视图：Key 只回「有没有 + 尾四位」，其余字段全给，附服务预设。"""
    out = current(cfg)
    key = str(out.pop("api_key", "") or "")
    out["api_key_set"] = bool(key)
    out["api_key_tail"] = _tail(key)
    out["presets"] = PRESETS
    out["labels"] = dict(PROVIDER_LABEL)
    out["workflow_hint"] = WORKFLOW_HINT
    return out


def preset_of(provider: str) -> dict[str, Any]:
    for item in PRESETS:
        if item["id"] == provider:
            return item
    return PRESETS[0]


def save(patch: dict[str, Any]) -> dict[str, Any]:
    """保存配置。Key 不传＝保持不变，api_key_clear 才是清除。"""
    cfg = load_config()
    cur = current(cfg)
    next_cfg = {**cur}
    for k in DEFAULTS:
        if k in patch and patch[k] is not None:
            next_cfg[k] = patch[k]
    if patch.get("api_key_clear"):
        next_cfg["api_key"] = ""
    elif str(patch.get("api_key") or "").strip():
        next_cfg["api_key"] = str(patch["api_key"]).strip()
    if next_cfg["provider"] not in PROVIDERS:
        raise ValueError("生图服务只能是 " + " / ".join(PROVIDERS))
    try:
        next_cfg["steps"] = max(1, min(150, int(next_cfg.get("steps") or 20)))
        next_cfg["timeout"] = max(10, min(300, int(next_cfg.get("timeout") or 90)))
    except Exception as exc:
        raise ValueError("步数或超时不是整数") from exc
    next_cfg["base_url"] = str(next_cfg.get("base_url") or "").strip().rstrip("/")
    next_cfg["workflow"] = str(next_cfg.get("workflow") or "").strip()
    if next_cfg["provider"] != "custom":
        if not next_cfg["base_url"].startswith(("http://", "https://")):
            raise ValueError("接口地址要以 http:// 或 https:// 开头")
    if next_cfg["provider"] == "custom" and not str(next_cfg.get("tool") or "").strip():
        raise ValueError("选自定义工具时要把工具名填上")
    if next_cfg["workflow"]:
        try:
            json.loads(custom_tools._fill(next_cfg["workflow"], {
                "prompt": "x", "negative": "", "width": "512", "height": "512",
                "steps": "20", "ckpt": next_cfg.get("ckpt") or "",
            }))
        except Exception as exc:
            raise ValueError("ComfyUI 工作流不是合法 JSON") from exc
    cfg["image_gen"] = {k: next_cfg[k] for k in DEFAULTS}
    save_config(cfg)
    return next_cfg


def _size_pair(size: str) -> tuple[int, int]:
    try:
        w, h = [int(x) for x in str(size or "").lower().split("x", 1)]
        if 64 <= w <= 4096 and 64 <= h <= 4096:
            return w, h
    except Exception:
        pass
    return 1024, 1024


def _openai_url(base: str) -> str:
    base = base.rstrip("/")
    if base.endswith("/images/generations"):
        return base
    if base.endswith("/v1"):
        return base + "/images/generations"
    return base + "/v1/images/generations"


def _models_url(base: str) -> str:
    base = base.rstrip("/")
    if base.endswith("/v1"):
        return base + "/models"
    return base + "/v1/models"


def _comfy_workflow(prompt: str, negative: str, width: int, height: int,
                    steps: int, ckpt: str) -> dict[str, Any]:
    return {
        "prompt": {
            "3": {"class_type": "KSampler", "inputs": {
                "seed": 0, "steps": int(steps), "cfg": 7, "sampler_name": "euler",
                "scheduler": "normal", "denoise": 1,
                "model": ["4", 0], "positive": ["6", 0], "negative": ["7", 0],
                "latent_image": ["5", 0]}},
            "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ckpt}},
            "5": {"class_type": "EmptyLatentImage",
                  "inputs": {"width": width, "height": height, "batch_size": 1}},
            "6": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["4", 1]}},
            "7": {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": ["4", 1]}},
            "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
            "9": {"class_type": "SaveImage",
                  "inputs": {"filename_prefix": "wb", "images": ["8", 0]}},
        }
    }


def render_workflow(template: str, *, prompt: str, negative: str, width: int, height: int,
                    steps: int, ckpt: str) -> dict[str, Any] | None:
    """占位符替换后解析成 dict；模板不合法返回 None，由调用方回落到内置工作流。"""
    text = custom_tools._fill(template or "", {
        "prompt": prompt, "negative": negative, "width": width, "height": height,
        "steps": steps, "ckpt": ckpt,
    })
    try:
        data = json.loads(text)
    except Exception:
        return None
    return data if isinstance(data, dict) else None


async def generate(prompt: str, *, negative: str = "", size: str = "",
                   provider: str = "", base_url: str = "", model: str = "",
                   steps: int = 0, ckpt: str = "", timeout: int = 0,
                   api_key: str = "", workflow: str = "", tool: str = "",
                   cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """按引擎分流并统一返回：ok / images / provider / dur_ms / error / text。"""
    base_cfg = current(cfg)
    prov = (provider or base_cfg["provider"]).lower()
    if prov not in PROVIDERS:
        return {"ok": False, "provider": prov, "images": [], "dur_ms": 0,
                "error": "未知生图服务", "text": "未知生图服务"}
    base = (base_url or base_cfg["base_url"]).strip().rstrip("/")
    model = model or str(base_cfg.get("model") or "")
    size = size or str(base_cfg.get("size") or "1024x1024")
    steps = int(steps or base_cfg.get("steps") or 20)
    ckpt = ckpt or str(base_cfg.get("ckpt") or "")
    timeout = int(timeout or base_cfg.get("timeout") or 90)
    key = str(api_key or base_cfg.get("api_key") or "").strip()
    workflow = str(workflow or base_cfg.get("workflow") or "").strip()
    tool = str(tool or base_cfg.get("tool") or "").strip()
    prompt = (prompt or "").strip()
    if not prompt:
        return {"ok": False, "provider": prov, "images": [], "dur_ms": 0,
                "error": "画面描述不能为空", "text": "画面描述不能为空"}
    width, height = _size_pair(size)
    started = time.monotonic()
    images: list[str] = []
    note = ""
    tmo = httpx.Timeout(connect=8, read=timeout, write=15, pool=10)
    try:
        async with httpx.AsyncClient(timeout=tmo, follow_redirects=True) as client:
            if prov == "openai":
                if not base:
                    raise RuntimeError("还没填接口地址")
                url = _openai_url(base)
                body: dict[str, Any] = {"prompt": prompt, "size": size, "n": 1,
                                        "response_format": "url"}
                if model:
                    body["model"] = model
                resp = await client.post(url, json=body, headers=upstream.json_headers(key))
                if resp.status_code >= 300:
                    raise RuntimeError(f"HTTP {resp.status_code}: {(resp.text or '')[:200]}")
                try:
                    payload = resp.json()
                except Exception:
                    payload = {}
                for item in (payload.get("data") or [])[:4]:
                    if not isinstance(item, dict):
                        continue
                    src = item.get("url") or ""
                    if not src and item.get("b64_json"):
                        src = "data:image/png;base64," + str(item["b64_json"])
                    if src:
                        images.append(src)
                note = f"{PROVIDER_LABEL[prov]} · {url}"
            elif prov == "comfyui":
                if not base:
                    raise RuntimeError("还没填 ComfyUI 地址")
                submit = base + "/prompt"
                payload = render_workflow(workflow, prompt=prompt, negative=negative,
                                          width=width, height=height, steps=steps,
                                          ckpt=ckpt) if workflow else None
                payload = payload or _comfy_workflow(prompt, negative, width, height, steps, ckpt)
                resp = await client.post(submit, json=payload, headers=upstream.json_headers(key))
                if resp.status_code >= 300:
                    raise RuntimeError(f"HTTP {resp.status_code}: {(resp.text or '')[:200]}")
                data = resp.json()
                found = await custom_tools._comfy_images(
                    client, submit, data, timeout, {"polls": 0})
                images = found
                note = f"ComfyUI · {submit}（提交后轮询 /history 取图）"
            elif prov == "sdwebui":
                if not base:
                    raise RuntimeError("还没填 WebUI 地址")
                url = base + "/sdapi/v1/txt2img"
                resp = await client.post(url, json={
                    "prompt": prompt, "negative_prompt": negative,
                    "width": width, "height": height, "steps": steps, "batch_size": 1,
                }, headers=upstream.json_headers(key))
                if resp.status_code >= 300:
                    raise RuntimeError(f"HTTP {resp.status_code}: {(resp.text or '')[:200]}")
                for b64 in (resp.json().get("images") or [])[:4]:
                    if b64:
                        images.append("data:image/png;base64," + str(b64))
                note = f"SD WebUI · {url}"
            else:  # custom
                row = await custom_tools.by_name(tool) if tool else None
                if not row:
                    raise RuntimeError(f"自定义工具 {tool or '（未配置）'} 不存在")
                if not int(row.get("enabled") or 0):
                    raise RuntimeError(f"自定义工具 {row.get('name')} 已停用")
                args = {"prompt": prompt, "negative": negative, "size": size,
                        "width": width, "height": height, "steps": steps, "model": model}
                result = await custom_tools.call(row, args)
                if not result.get("ok"):
                    raise RuntimeError(str(result.get("error") or "自定义工具调用失败")[:200])
                for entry in (result.get("media") or [])[:4]:
                    if not isinstance(entry, dict) or entry.get("type") != "image":
                        continue
                    got = await _store_image(client, entry.get("url") or "", timeout)
                    if got:
                        images.append(got)
                note = f"{PROVIDER_LABEL[prov]} · {row.get('name')}"
                if not images:
                    raise RuntimeError("自定义工具没有返回可用的图片地址")
            if prov != "custom":
                cached = [c for c in [await custom_tools.cache_image(client, u) for u in images[:4]] if c]
                images = cached or images
        dur = int((time.monotonic() - started) * 1000)
        if not images:
            return {"ok": False, "provider": prov, "images": [], "dur_ms": dur,
                    "error": "接口返回成功但没有图片", "text": f"{note} · 没有取到图片"}
        return {"ok": True, "provider": prov, "label": PROVIDER_LABEL[prov],
                "images": images, "dur_ms": dur, "size": f"{width}x{height}",
                "text": f"{note} · {len(images)} 张 · {dur} ms", "error": ""}
    except Exception as exc:
        dur = int((time.monotonic() - started) * 1000)
        return {"ok": False, "provider": prov, "images": [], "dur_ms": dur,
                "error": str(exc)[:240],
                "text": f"{PROVIDER_LABEL.get(prov, prov)} 调用失败：{str(exc)[:240]}"}


async def _store_image(client: httpx.AsyncClient, src: str, timeout: int) -> str:
    """自定义工具回来的图片统一存到本机，转成站内长期地址。"""
    if not src:
        return ""
    try:
        return await custom_tools.cache_image(client, src) or ""
    except Exception:
        return ""


async def probe(provider: str, *, base_url: str = "", api_key: str = "", tool: str = "",
                timeout: int = 20) -> dict[str, Any]:
    """「测试连接」：只探活、不出图，不烧额度。返回 {ok, status, message, hint}。"""
    prov = str(provider or "").strip().lower()
    if prov not in PROVIDERS:
        return {"ok": False, "status": 0, "message": "未知生图服务",
                "hint": "先在服务卡片里选一个"}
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
                "hint": "点「试跑」出一张真图最稳"}
    if not base:
        return {"ok": False, "status": 0, "message": "还没填服务地址", "hint": MANUAL_BASE_HINT}
    if prov == "comfyui":
        url = base + "/system_stats"
    elif prov == "sdwebui":
        url = base + "/sdapi/v1/options"
    else:
        url = _models_url(base)
    headers = upstream.auth_header(api_key)
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(max(10, timeout), connect=8),
                                     follow_redirects=True) as client:
            resp = await client.get(url, headers=headers)
        code = resp.status_code
        if code < 300:
            return {"ok": True, "status": code, "message": "连接正常，服务在线",
                    "hint": "点「试跑」出一张真图最稳"}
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
