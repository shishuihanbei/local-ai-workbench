"""生图接口归一：不管后端是 OpenAI Images 兼容、ComfyUI 还是 SD WebUI，
对外都只走 `generate()` 一个入口，返回站内可长期访问的图片地址。

控制台「生图接口」面板用它做试跑；以后接新引擎只需要在这里加一个 adapter，
不用再让每个调用方自己拼请求体。
"""
from __future__ import annotations

import time
from typing import Any

import httpx

from ..config import load_config, save_config
from . import custom_tools

PROVIDERS = ("openai", "comfyui", "sdwebui")
PROVIDER_LABEL = {"openai": "OpenAI Images 兼容", "comfyui": "ComfyUI",
                  "sdwebui": "Stable Diffusion WebUI"}
DEFAULTS: dict[str, Any] = {
    "provider": "openai",
    "base_url": "http://127.0.0.1:3080",
    "model": "",
    "size": "1024x1024",
    "steps": 20,
    "negative": "",
    "ckpt": "sd_xl_base_1.0.safetensors",
    "timeout": 90,
}


def current(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = cfg if isinstance(cfg, dict) else load_config()
    saved = cfg.get("image_gen") if isinstance(cfg.get("image_gen"), dict) else {}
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


def save(patch: dict[str, Any]) -> dict[str, Any]:
    cfg = load_config()
    cur = current(cfg)
    next_cfg = {**cur}
    for k in DEFAULTS:
        if k in patch and patch[k] is not None:
            next_cfg[k] = patch[k]
    if next_cfg["provider"] not in PROVIDERS:
        raise ValueError("生图引擎只能是 openai / comfyui / sdwebui")
    try:
        next_cfg["steps"] = max(1, min(150, int(next_cfg.get("steps") or 20)))
        next_cfg["timeout"] = max(10, min(300, int(next_cfg.get("timeout") or 90)))
    except Exception as exc:
        raise ValueError("步数或超时不是整数") from exc
    next_cfg["base_url"] = str(next_cfg.get("base_url") or "").strip().rstrip("/")
    if not next_cfg["base_url"].startswith(("http://", "https://")):
        raise ValueError("接口地址要以 http:// 或 https:// 开头")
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


async def generate(prompt: str, *, negative: str = "", size: str = "",
                   provider: str = "", base_url: str = "", model: str = "",
                   steps: int = 0, ckpt: str = "", timeout: int = 0,
                   cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """按引擎分流并统一返回：ok / images / provider / dur_ms / error / text。"""
    base_cfg = current(cfg)
    prov = (provider or base_cfg["provider"]).lower()
    if prov not in PROVIDERS:
        return {"ok": False, "provider": prov, "images": [], "dur_ms": 0,
                "error": "未知生图引擎", "text": "未知生图引擎"}
    base = (base_url or base_cfg["base_url"]).strip().rstrip("/")
    model = model or str(base_cfg.get("model") or "")
    size = size or str(base_cfg.get("size") or "1024x1024")
    steps = int(steps or base_cfg.get("steps") or 20)
    ckpt = ckpt or str(base_cfg.get("ckpt") or "")
    timeout = int(timeout or base_cfg.get("timeout") or 90)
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
                url = _openai_url(base)
                body: dict[str, Any] = {"prompt": prompt, "size": size, "n": 1,
                                        "response_format": "url"}
                if model:
                    body["model"] = model
                resp = await client.post(url, json=body,
                                         headers={"Content-Type": "application/json"})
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
                submit = base + "/prompt"
                payload = _comfy_workflow(prompt, negative, width, height, steps, ckpt)
                resp = await client.post(submit, json=payload)
                if resp.status_code >= 300:
                    raise RuntimeError(f"HTTP {resp.status_code}: {(resp.text or '')[:200]}")
                data = resp.json()
                found = await custom_tools._comfy_images(
                    client, submit, data, timeout, {"polls": 0})
                images = found
                note = f"ComfyUI · {submit}（提交后轮询 /history 取图）"
            else:
                url = base + "/sdapi/v1/txt2img"
                resp = await client.post(url, json={
                    "prompt": prompt, "negative_prompt": negative,
                    "width": width, "height": height, "steps": steps, "batch_size": 1,
                })
                if resp.status_code >= 300:
                    raise RuntimeError(f"HTTP {resp.status_code}: {(resp.text or '')[:200]}")
                for b64 in (resp.json().get("images") or [])[:4]:
                    if b64:
                        images.append("data:image/png;base64," + str(b64))
                note = f"SD WebUI · {url}"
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
                "error": str(exc)[:240], "text": f"{PROVIDER_LABEL.get(prov, prov)} 调用失败：{str(exc)[:240]}"}
