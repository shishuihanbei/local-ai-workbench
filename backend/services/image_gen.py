"""生图接口归一：不管后端是 OpenAI Images 兼容、ComfyUI、SD WebUI 还是自定义工具，
对外都只走 `generate()` 一个入口，返回站内可长期访问的图片地址。

和 `video_gen` 同一套做法：provider 差异沉在这里，上层（控制台、对话工具）只认
"选一个服务、填 Key、写描述"，不用关心每家请求体长什么样。
"""
from __future__ import annotations

import base64
import json
import time
from typing import Any, Callable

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

FREE_TIER = ("comfyui", "sdwebui", "custom")
for _row in PRESETS:
    _row.setdefault("tier", "free" if _row["id"] in FREE_TIER else "paid")

COMPLEX_WORDS = ("细节", "写实", "电影感", "光影", "构图", "多人", "复杂", "4k", "8k", "超清",
                 "厚涂", "海报", "分镜", "特写", "质感")
MAX_SERVICES = 12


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


def _raw(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """统一的「读原始配置」入口：整份 cfg、扁平 cfg、缺省取磁盘，都收敛到 image_gen 这一块。"""
    if isinstance(cfg, dict) and isinstance(cfg.get("image_gen"), dict):
        return dict(cfg["image_gen"])
    if isinstance(cfg, dict) and "provider" in cfg:
        flat = {k: cfg[k] for k in DEFAULTS if k in cfg}
        for extra in ("services", "mode", "fixed_id"):
            if extra in cfg:
                flat[extra] = cfg[extra]
        return flat
    cfg = cfg if isinstance(cfg, dict) else load_config()
    block = cfg.get("image_gen") if isinstance(cfg.get("image_gen"), dict) else {}
    return dict(block)


def public(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """给控制台的视图：Key 只回「有没有 + 尾四位」，服务池逐条打码。"""
    out = current(cfg)
    raw = _raw(cfg)
    key = str(out.pop("api_key", "") or "")
    out["api_key_set"] = bool(key)
    out["api_key_tail"] = _tail(key)
    out["presets"] = PRESETS
    out["labels"] = dict(PROVIDER_LABEL)
    out["workflow_hint"] = WORKFLOW_HINT
    out["mode"] = "fixed" if str(raw.get("mode") or "") == "fixed" else "auto"
    out["fixed_id"] = str(raw.get("fixed_id") or "")
    out["services"] = []
    for row in services(cfg):
        masked = {k: v for k, v in row.items() if k != "api_key"}
        masked["api_key_set"] = bool(row.get("api_key"))
        masked["api_key_tail"] = _tail(row.get("api_key") or "")
        out["services"].append(masked)
    return out


def services(cfg: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """服务池：旧配置只要顶层字段，自动折成一条，不需要手动迁移。"""
    raw = _raw(cfg)
    rows = raw.get("services")
    if not isinstance(rows, list) or not rows:
        base = {**DEFAULTS, **{k: raw[k] for k in DEFAULTS if k in raw}}
        base["id"] = "svc-main"
        base["name"] = PROVIDER_LABEL.get(base["provider"], base["provider"])
        base["tier"] = preset_of(base["provider"]).get("tier") or "paid"
        base["enabled"] = True
        base["priority"] = 1
        rows = [base]
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(rows[:MAX_SERVICES]):
        if not isinstance(item, dict):
            continue
        out.append(_norm_service(item, idx))
    return out


def _norm_service(item: dict[str, Any], idx: int) -> dict[str, Any]:
    prov = str(item.get("provider") or "openai").lower()
    if prov not in PROVIDERS:
        prov = "openai"
    row: dict[str, Any] = {
        "id": str(item.get("id") or f"svc{idx + 1}")[:32],
        "name": str(item.get("name") or PROVIDER_LABEL[prov])[:40],
        "provider": prov,
        "tier": str(item.get("tier") or preset_of(prov).get("tier") or "paid"),
        "enabled": bool(item.get("enabled", True)),
        "priority": int(item.get("priority") or idx + 1),
    }
    for k in DEFAULTS:
        if k == "provider":
            continue
        row[k] = item[k] if k in item and item[k] is not None else DEFAULTS[k]
    try:
        row["steps"] = max(1, min(150, int(row.get("steps") or 20)))
        row["timeout"] = max(10, min(300, int(row.get("timeout") or 90)))
    except Exception:
        row.update({"steps": 20, "timeout": 90})
    row["api_key"] = str(row.get("api_key") or "")
    row["base_url"] = str(row.get("base_url") or "").strip().rstrip("/")
    return row


def complexity(prompt: str, *, size: str = "") -> str:
    """描述复杂度：够长 / 出现质感构图类词 / 大尺寸，任两条即视为「值得上好模型」。"""
    score = 0
    text = str(prompt or "").lower()
    if len(text) >= 40:
        score += 1
    hits = sum(1 for w in COMPLEX_WORDS if w in text)
    if hits >= 2:
        score += 2
    elif hits == 1:
        score += 1
    width, height = _size_pair(size)
    if max(width, height) >= 2048:
        score += 1
    return "complex" if score >= 2 else "simple"


def route(prompt: str, *, size: str = "", cfg: dict[str, Any] | None = None,
          service_id: str = "") -> dict[str, Any]:
    """排好这次该依次试哪些服务：自动模式按复杂度分层，同类里按优先级。"""
    raw = _raw(cfg)
    rows = services(cfg)
    live = [s for s in rows if s.get("enabled")]
    if not live:
        return {"level": "simple", "mode": "auto", "order": [],
                "reason": "服务池里没有启用的服务，先去控制台加一条并打开开关"}
    level = complexity(prompt, size=size)
    fixed = str(service_id or raw.get("fixed_id") or "")
    if str(raw.get("mode") or "") == "fixed" and fixed:
        head = [s for s in live if s["id"] == fixed]
        if head:
            rest = [s for s in live if s["id"] != fixed]
            return {"level": "fixed", "mode": "fixed", "order": head + rest,
                    "reason": f"固定使用「{head[0]['name']}」，失败会自动换下一条"}
    want = "free" if level == "simple" else "paid"
    ordered = sorted(live, key=lambda s: (0 if s.get("tier") == want else 1, int(s.get("priority") or 99)))
    reason = ("描述较简单，先用免费/本地服务，失败再换云端" if level == "simple"
              else "描述较复杂（长描述 / 光影质感 / 大尺寸），优先用云端高质量服务")
    return {"level": level, "mode": "auto", "order": ordered, "reason": reason}


def preset_of(provider: str) -> dict[str, Any]:
    for item in PRESETS:
        if item["id"] == provider:
            return item
    return PRESETS[0]


def _validate(row: dict[str, Any]) -> dict[str, Any]:
    """单条服务保存前的硬校验。"""
    prov = row["provider"]
    if prov not in PROVIDERS:
        raise ValueError("生图服务只能是 " + " / ".join(PROVIDERS))
    if prov != "custom":
        if not str(row.get("base_url") or "").startswith(("http://", "https://")):
            raise ValueError(f"「{row.get('name') or prov}」的接口地址要以 http:// 或 https:// 开头")
    workflow = str(row.get("workflow") or "").strip()
    if workflow:
        try:
            json.loads(custom_tools._fill(workflow, {
                "prompt": "x", "negative": "", "width": "512", "height": "512",
                "steps": "20", "ckpt": row.get("ckpt") or "",
            }))
        except Exception as exc:
            raise ValueError(f"「{row.get('name') or prov}」的 ComfyUI 工作流不是合法 JSON") from exc
    row["workflow"] = workflow
    if prov == "custom" and not str(row.get("tool") or "").strip():
        raise ValueError(f"「{row.get('name') or '自定义工具'}」要填自定义工具名")
    return row


def save(patch: dict[str, Any]) -> dict[str, Any]:
    """保存配置：既能改顶层字段（作用于服务池第一条），也能整池提交（services + mode/fixed_id）。
    每条服务的 Key：不传＝保持，传新值＝覆盖，api_key_clear＝清除。
    """
    cfg = load_config()
    raw = _raw(cfg)
    rows = services(cfg)
    bad = "生图服务只能是 " + " / ".join(PROVIDERS)
    prov = str(patch.get("provider") or "").strip().lower()
    if prov and prov not in PROVIDERS:
        raise ValueError(bad)

    if isinstance(patch.get("services"), list):
        old = {row["id"]: row for row in rows}
        fresh: list[dict[str, Any]] = []
        for idx, item in enumerate(patch["services"][:MAX_SERVICES]):
            if not isinstance(item, dict):
                continue
            base = dict(old.get(str(item.get("id") or ""), {}))
            merged = {**base, **{k: v for k, v in item.items() if v is not None}}
            if str(merged.get("provider") or "").strip().lower() not in PROVIDERS:
                raise ValueError(bad)
            if item.get("api_key_clear"):
                merged["api_key"] = ""
            elif str(item.get("api_key") or "").strip():
                merged["api_key"] = str(item["api_key"]).strip()
            merged["priority"] = idx + 1
            fresh.append(_norm_service(merged, idx))
        if not fresh:
            raise ValueError("至少要留一条服务")
        rows = fresh

    mode = "fixed" if str(patch.get("mode") or raw.get("mode") or "") == "fixed" else "auto"
    fixed_id = str(patch.get("fixed_id") if patch.get("fixed_id") is not None
                   else raw.get("fixed_id") or "")
    ids = {row["id"] for row in rows}
    if mode == "fixed" and fixed_id not in ids:
        fixed_id = rows[0]["id"]
    if mode != "fixed":
        fixed_id = ""

    # 顶层单条字段改「当前主用」那条：固定模式＝指定那条，自动模式＝第一条
    if any(k in patch for k in DEFAULTS):
        idx = next((i for i, r in enumerate(rows) if r["id"] == fixed_id), 0) if fixed_id else 0
        target = dict(rows[idx])
        for key in DEFAULTS:
            if key in patch and patch[key] is not None:
                target[key] = patch[key]
        if patch.get("api_key_clear"):
            target["api_key"] = ""
        elif str(patch.get("api_key") or "").strip():
            target["api_key"] = str(patch["api_key"]).strip()
        rows[idx] = _norm_service(target, idx)

    for idx, row in enumerate(rows):
        row["priority"] = idx + 1
        _validate(row)

    primary = next((r for r in rows if r["id"] == fixed_id), None) or next(
        (r for r in rows if r.get("enabled")), rows[0])
    block = {key: primary[key] for key in DEFAULTS}
    block.update({"services": rows, "mode": mode, "fixed_id": fixed_id})
    cfg["image_gen"] = block
    save_config(cfg)
    return {**block}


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


def _openai_edits_url(base: str) -> str:
    """同一网关下的图生图（改图）入口：把 generations 换成 edits。"""
    gen = _openai_url(base)
    return gen.replace("/images/generations", "/images/edits")


def _ref_bytes(reference: str) -> tuple[bytes, str]:
    """参考图统一成 (字节, 文件名)。只认 data URL；http 地址由调用方先下好。"""
    ref = (reference or "").strip()
    if not ref.startswith("data:"):
        raise RuntimeError("参考图格式不认识：请重新选一张本地图片")
    head, _, payload = ref.partition(",")
    mime = "image/png"
    if ";" in head:
        mime = head[5:].split(";", 1)[0] or mime
    ext = {"image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif"}.get(mime, "png")
    try:
        raw = base64.b64decode(payload or "")
    except Exception as exc:
        raise RuntimeError(f"参考图解码失败：{str(exc)[:80]}") from exc
    if not raw:
        raise RuntimeError("参考图是空的，重选一张")
    if len(raw) > 12 * 1024 ** 2:
        raise RuntimeError(f"参考图 {len(raw) / 1024 / 1024:.1f}MB 太大，先压到 12MB 以内")
    return raw, f"ref.{ext}"


async def _comfy_runs_on_cpu(client: httpx.AsyncClient, base: str) -> bool:
    """问一下 ComfyUI 现在挂在哪个设备上。

    跑在 CPU 上（`--cpu`、或这张老卡压根没有可用的 CUDA）时，显存闸门毫无意义：
    984MB 的老卡也一样能出图，只是慢。探不到就按「不是 CPU」保守处理，闸门照常生效。
    """
    from . import comfy_adapter

    try:
        snap = await comfy_adapter.probe(client, base, timeout=6)
    except Exception:
        return False
    devices = [d for d in (snap.get("devices") or []) if isinstance(d, dict)]
    if not devices:
        return False
    return all((d.get("type") or "").lower() == "cpu" for d in devices)


async def _comfy_session(client: httpx.AsyncClient, base: str, need_mb: int,
                        on_cpu: bool | None = None):
    """显存闸门只对「真的用显卡」的本机 ComfyUI 生效。"""
    from . import gpu_policy

    if on_cpu is None:
        on_cpu = await _comfy_runs_on_cpu(client, base)
    if not gpu_policy.is_local_url(base) or on_cpu:
        return gpu_policy.noop_session()
    return gpu_policy.creation_session(need_mb)


async def _comfy_with_reference(client: httpx.AsyncClient, base: str, payload: dict[str, Any],
                                reference: str, adapter) -> dict[str, Any]:
    """把参考图塞进工作流的 LoadImage 节点。没有这个节点就别硬装成图生图。"""
    raw, filename = _ref_bytes(reference)
    name = await adapter.upload_image(client, base, raw, filename)
    nodes = payload.get("prompt") or {}
    ids = [k for k, v in nodes.items()
           if isinstance(v, dict) and str(v.get("class_type") or "") == "LoadImage"]
    if not ids:
        raise RuntimeError(
            "这个工作流里没有 LoadImage 节点，不能接收参考图；"
            "可以换一个带参考图节点的工作流，或者去掉参考图改用文生图")
    for nid in ids:
        inputs = nodes[nid].setdefault("inputs", {})
        inputs["image"] = name
    return payload


def _comfy_workflow(prompt: str, negative: str, width: int, height: int,
                    steps: int, ckpt: str, batch_size: int = 1) -> dict[str, Any]:
    return {
        "prompt": {
            "3": {"class_type": "KSampler", "inputs": {
                "seed": 0, "steps": int(steps), "cfg": 7, "sampler_name": "euler",
                "scheduler": "normal", "denoise": 1,
                "model": ["4", 0], "positive": ["6", 0], "negative": ["7", 0],
                "latent_image": ["5", 0]}},
            "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ckpt}},
            "5": {"class_type": "EmptyLatentImage",
                  "inputs": {"width": width, "height": height, "batch_size": max(1, batch_size)}},
            "6": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["4", 1]}},
            "7": {"class_type": "CLIPTextEncode", "inputs": {"text": negative, "clip": ["4", 1]}},
            "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
            "9": {"class_type": "SaveImage",
                  "inputs": {"filename_prefix": "wb", "images": ["8", 0]}},
        }
    }


def _models_url(base: str) -> str:
    base = base.rstrip("/")
    if base.endswith("/v1"):
        return base + "/models"
    return base + "/v1/models"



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
                   cfg: dict[str, Any] | None = None, service_id: str = "",
                   count: int = 1, reference: str = "",
                   on_progress: Callable[[int, str], None] | None = None) -> dict[str, Any]:
    """对外唯一入口：显式指定 provider 就单条跑；没指定就按服务池自动调度。

    count：一次要几张（1~4）；reference：参考图 data URL，给了就走图生图。
    """
    prompt = (prompt or "").strip()
    count = max(1, min(int(count or 1), 4))
    if not prompt:
        return {"ok": False, "provider": "", "images": [], "dur_ms": 0,
                "error": "画面描述不能为空", "text": "画面描述不能为空"}
    if provider:
        return await _generate_one(prompt, negative=negative, size=size, provider=provider,
                                   base_url=base_url, model=model, steps=steps, ckpt=ckpt,
                                   timeout=timeout, api_key=api_key, workflow=workflow,
                                   tool=tool, cfg=cfg, count=count, reference=reference,
                                   on_progress=on_progress)
    plan = route(prompt, size=size, cfg=cfg, service_id=service_id)
    if not plan["order"]:
        msg = plan["reason"]
        return {"ok": False, "provider": "", "images": [], "dur_ms": 0, "error": msg,
                "text": msg, "route": plan, "attempts": []}
    attempts: list[str] = []
    for item in plan["order"]:
        result = await _generate_one(
            prompt, negative=negative or str(item.get("negative") or ""),
            size=size or str(item.get("size") or ""), provider=item["provider"],
            base_url=str(item.get("base_url") or ""), model=str(item.get("model") or ""),
            steps=steps or int(item.get("steps") or 0), ckpt=str(item.get("ckpt") or ""),
            timeout=timeout or int(item.get("timeout") or 0),
            api_key=str(item.get("api_key") or ""), workflow=str(item.get("workflow") or ""),
            tool=str(item.get("tool") or ""), cfg=cfg, count=count, reference=reference,
            on_progress=on_progress)
        if result.get("ok"):
            result["service"] = {"id": item["id"], "name": item["name"],
                                 "provider": item["provider"], "tier": item["tier"]}
            result["route"] = {"level": plan["level"], "reason": plan["reason"]}
            return result
        attempts.append(f"{item['name']}：{result.get('error') or '失败'}")
    msg = "所有生图服务都没成功 —— " + "；".join(attempts)[:400]
    return {"ok": False, "provider": "", "images": [], "dur_ms": 0,
            "error": msg, "text": msg, "route": plan, "attempts": attempts}


async def _generate_one(prompt: str, *, negative: str = "", size: str = "",
                        provider: str = "", base_url: str = "", model: str = "",
                        steps: int = 0, ckpt: str = "", timeout: int = 0,
                        api_key: str = "", workflow: str = "", tool: str = "",
                        cfg: dict[str, Any] | None = None, count: int = 1,
                        reference: str = "",
                        on_progress: Callable[[int, str], None] | None = None) -> dict[str, Any]:
    """单条服务的执行体：按引擎分流并统一返回：ok / images / provider / dur_ms / error / text。"""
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
                body: dict[str, Any] = {"prompt": prompt, "size": size, "n": max(1, count),
                                        "response_format": "url"}
                if model:
                    body["model"] = model
                if reference:
                    # 有参考图就走改图入口（/images/edits，multipart）
                    raw, filename = _ref_bytes(reference)
                    url = _openai_edits_url(base)
                    files = {"image": (filename, raw, "image/png")}
                    data = {k: str(v) for k, v in body.items()}
                    resp = await client.post(url, data=data, files=files,
                                             headers=upstream.auth_header(key),
                                             timeout=max(60, timeout))
                else:
                    url = _openai_url(base)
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
                note = (f"{PROVIDER_LABEL[prov]} · {url}"
                        + ("（图生图）" if reference else ""))
            elif prov == "comfyui":
                if not base:
                    raise RuntimeError("还没填 ComfyUI 地址")
                from . import comfy_adapter
                from . import gpu_policy
                if gpu_policy.is_local_url(base):
                    # 按需启动：装好了但没在跑就别让用户自己去敲命令；创作中心关着就不动它
                    from . import comfy_lifecycle
                    await comfy_lifecycle.ensure_running(reason="image")
                need_mb = int(base_cfg.get("vram_mb") or 4096)
                on_cpu = await _comfy_runs_on_cpu(client, base)
                session = await _comfy_session(client, base, need_mb, on_cpu=on_cpu)
                if on_cpu:
                    # CPU 出图没有「90 秒」这种奢侈：512×512/20 步在老 i7 上约 40 秒/步，
                    # 一张就要十几分钟，宽松给到 20 分钟，别让默认超时把正常任务判死
                    timeout = max(int(timeout or 0), 1200)
                try:
                    async with session:
                        payload = render_workflow(workflow, prompt=prompt, negative=negative,
                                                  width=width, height=height, steps=steps,
                                                  ckpt=ckpt) if workflow else None
                        payload = payload or _comfy_workflow(prompt, negative, width, height,
                                                             steps, ckpt,
                                                             batch_size=max(1, count))
                        if reference:
                            payload = await _comfy_with_reference(
                                client, base, payload, reference, comfy_adapter)
                        client_id = comfy_adapter.new_client_id()
                        prompt_id = await comfy_adapter.submit(client, base, payload,
                                                               client_id=client_id,
                                                               timeout=max(30, min(timeout, 120)))
                        found = await comfy_adapter.wait(
                            client, base, prompt_id, client_id=client_id,
                            timeout=max(60, timeout), on_progress=on_progress)
                        images = [x["url"] for x in found if x.get("type") != "temp"]
                        note = f"ComfyUI · {base}（WebSocket 进度 + /history 取图）"
                    if gpu_policy.is_local_url(base):
                        from . import comfy_lifecycle
                        await comfy_lifecycle.touch()
                except gpu_policy.GpuBusy as exc:
                    raise RuntimeError(str(exc)) from exc
            elif prov == "sdwebui":
                if not base:
                    raise RuntimeError("还没填 WebUI 地址")
                if reference:
                    # 有参考图走图生图：init_images 传 base64，重绘幅度固定 0.65
                    raw, _ = _ref_bytes(reference)
                    url = base + "/sdapi/v1/img2img"
                    resp = await client.post(url, json={
                        "prompt": prompt, "negative_prompt": negative,
                        "init_images": [base64.b64encode(raw).decode()],
                        "denoising_strength": 0.65, "steps": steps,
                        "width": width, "height": height, "batch_size": max(1, count),
                    }, headers=upstream.json_headers(key))
                else:
                    url = base + "/sdapi/v1/txt2img"
                    resp = await client.post(url, json={
                        "prompt": prompt, "negative_prompt": negative,
                        "width": width, "height": height, "steps": steps,
                        "batch_size": max(1, count),
                    }, headers=upstream.json_headers(key))
                if resp.status_code >= 300:
                    raise RuntimeError(f"HTTP {resp.status_code}: {(resp.text or '')[:200]}")
                for b64 in (resp.json().get("images") or [])[:4]:
                    if b64:
                        images.append("data:image/png;base64," + str(b64))
                note = f"SD WebUI · {url}" + ("（图生图）" if reference else "")
            else:  # custom
                row = await custom_tools.by_name(tool) if tool else None
                if not row:
                    raise RuntimeError(f"自定义工具 {tool or '（未配置）'} 不存在")
                if not int(row.get("enabled") or 0):
                    raise RuntimeError(f"自定义工具 {row.get('name')} 已停用")
                args = {"prompt": prompt, "negative": negative, "size": size,
                        "width": width, "height": height, "steps": steps, "model": model,
                        "count": max(1, count)}
                if reference:
                    args["reference_image"] = reference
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
        from . import comfy_adapter

        async with httpx.AsyncClient(timeout=httpx.Timeout(max(10, timeout), connect=8),
                                     follow_redirects=True) as client:
            info = await comfy_adapter.probe(client, base, timeout=max(10, timeout))
        if not info.get("ok"):
            return {"ok": False, "status": 0, "message": "连不上 ComfyUI",
                    "hint": info.get("note") or "检查地址、服务是否启动、防火墙是否放行", "info": info}
        ver = info.get("version") or "未报版本"
        queue = info.get("queue") or {}
        bits = [f"队列 {int(queue.get('running') or 0)} 在跑 / {int(queue.get('pending') or 0)} 排队"]
        for dev in (info.get("devices") or [])[:2]:
            bits.append(f"{dev.get('name') or '显卡'} 空闲 {dev.get('vram_free_mb')}MB")
        if info.get("note"):
            bits.append(str(info["note"]))
        return {"ok": True, "status": 200,
                "message": f"ComfyUI {ver} 在线（版本、队列、显存都读到了）",
                "hint": "；".join(bits), "info": info}
    if prov == "sdwebui":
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
