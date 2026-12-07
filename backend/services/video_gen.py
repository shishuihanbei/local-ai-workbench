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

# 免费/付费分层：自动调度时「简单描述走免费、复杂描述走付费」
FREE_TIER = ("comfyui", "sdwebui", "custom")
for _row in PRESETS:
    _row.setdefault("tier", "free" if _row["id"] in FREE_TIER else "paid")

# 复杂度词表：出现这些词就当成「值得上更贵的模型」
COMPLEX_WORDS = ("分镜", "多镜头", "电影", "运镜", "转场", "特写", "细节", "写实", "慢动作",
                 "叙事", "剧情", "特效", "4k", "8k", "超清", "史诗", "镜头推")
MAX_SERVICES = 12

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


def _raw(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """统一的「读原始配置」入口：整份 cfg、扁平 cfg、缺省取磁盘，都收敛到 video_gen 这一块。"""
    if isinstance(cfg, dict) and isinstance(cfg.get("video_gen"), dict):
        return dict(cfg["video_gen"])
    if isinstance(cfg, dict) and "provider" in cfg:
        flat = {k: cfg[k] for k in DEFAULTS if k in cfg}
        for extra in ("services", "mode", "fixed_id"):
            if extra in cfg:
                flat[extra] = cfg[extra]
        return flat
    cfg = cfg if isinstance(cfg, dict) else load_config()
    block = cfg.get("video_gen") if isinstance(cfg.get("video_gen"), dict) else {}
    return dict(block)


def public(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """给接口/控制台看的配置：密钥只留尾号，其余原样；服务池逐条打码。"""
    out = current(cfg)
    raw = _raw(cfg)
    for key in SECRET_FIELDS:
        raw_key = out.get(key) or ""
        out[key] = ""
        out[f"{key}_set"] = bool(raw_key)
        out[f"{key}_tail"] = _mask(raw_key)[-4:] if raw_key else ""
    out["provider"] = out["provider"] if out["provider"] in PROVIDERS else "ark"
    out["presets"] = presets()
    out["labels"] = dict(PROVIDER_LABEL)
    out["workflow_hint"] = WORKFLOW_HINT
    out["mode"] = "fixed" if str(raw.get("mode") or "") == "fixed" else "auto"
    out["fixed_id"] = str(raw.get("fixed_id") or "")
    out["services"] = []
    for row in services(cfg):
        masked = {k: v for k, v in row.items() if k != "api_key"}
        masked["api_key_set"] = bool(row.get("api_key"))
        masked["api_key_tail"] = _mask(row.get("api_key") or "")[-4:] if row.get("api_key") else ""
        out["services"].append(masked)
    return out


def services(cfg: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """服务池：旧配置（只有顶层一堆字段）自动折成一条，不需要手动迁移。"""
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
    return out or []


def _norm_service(item: dict[str, Any], idx: int) -> dict[str, Any]:
    prov = str(item.get("provider") or "ark").lower()
    if prov not in PROVIDERS:
        prov = "ark"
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
        row["seconds"] = max(1, min(60, int(row.get("seconds") or 5)))
        row["fps"] = max(6, min(60, int(row.get("fps") or 24)))
        row["timeout"] = max(30, min(1800, int(row.get("timeout") or 300)))
    except Exception:
        row.update({"seconds": 5, "fps": 24, "timeout": 300})
    row["api_key"] = str(row.get("api_key") or "")
    row["base_url"] = str(row.get("base_url") or "").strip().rstrip("/")
    return row


def complexity(prompt: str, *, seconds: int = 0, size: str = "") -> str:
    """描述复杂度的透明规则：够长 / 出现运镜叙事类词 / 长时长 / 高分辨率，综合打分。"""
    score = 0
    text = str(prompt or "").lower()
    if len(text) >= 60:
        score += 1
    hits = sum(1 for w in COMPLEX_WORDS if w in text)
    if hits >= 2:
        score += 2
    elif hits == 1:
        score += 1
    if int(seconds or 0) >= 10:
        score += 1
    width, height = _size_pair(size)
    if max(width, height) >= 1920:
        score += 1
    return "complex" if score >= 2 else "simple"


def route(prompt: str, *, seconds: int = 0, size: str = "", cfg: dict[str, Any] | None = None,
          service_id: str = "") -> dict[str, Any]:
    """排好这次该依次试哪些服务：自动模式按复杂度选层，同类里按优先级。"""
    raw = _raw(cfg)
    rows = services(cfg)
    live = [s for s in rows if s.get("enabled")]
    if not live:
        return {"level": "simple", "mode": "auto", "order": [],
                "reason": "服务池里没有启用的服务，先去控制台加一条并打开开关"}
    level = complexity(prompt, seconds=seconds, size=size)
    fixed = str(service_id or raw.get("fixed_id") or "")
    if str(raw.get("mode") or "") == "fixed" and fixed:
        head = [s for s in live if s["id"] == fixed]
        if head:
            rest = [s for s in live if s["id"] != fixed]
            return {"level": "fixed", "mode": "fixed", "order": head + rest,
                    "reason": f"固定使用「{head[0]['name']}」，失败会自动换下一条"}
    want = "free" if level == "simple" else "paid"
    ordered = sorted(live, key=lambda s: (0 if s.get("tier") == want else 1, int(s.get("priority") or 99)))
    if level == "simple":
        reason = "描述较简单，先用免费/本地服务，失败再换云端"
    else:
        reason = "描述较复杂（长描述 / 运镜叙事 / 长时长 / 高分辨率），优先用云端高质量服务"
    return {"level": level, "mode": "auto", "order": ordered, "reason": reason}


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


def _validate(row: dict[str, Any]) -> dict[str, Any]:
    """单条服务保存前的硬校验：地址、工作流、模板都在这里挡住，别等出片时才报错。"""
    prov = row["provider"]
    if prov not in PROVIDERS:
        raise ValueError("视频服务只能是：" + " / ".join(PROVIDERS))
    base = str(row.get("base_url") or "").strip().rstrip("/")
    if prov != "custom" and not base.startswith(("http://", "https://")):
        raise ValueError(f"「{row.get('name') or prov}」的接口地址要以 http:// 或 https:// 开头")
    workflow = str(row.get("workflow") or "").strip()
    if workflow:
        try:
            json.loads(custom_tools._fill(workflow, {"prompt": "x", "negative": "", "width": "512",
                                                     "height": "512", "seconds": "5", "fps": "24",
                                                     "seed": "0"}))
        except Exception as exc:
            raise ValueError(f"「{row.get('name') or prov}」的工作流不是合法 JSON") from exc
    row["workflow"] = workflow
    template = str(row.get("body_template") or "").strip()
    if template:
        try:
            json.loads(custom_tools._fill(template, {"prompt": "x", "seconds": "5",
                                                     "size": "1280x720", "model": "m"}))
        except Exception as exc:
            raise ValueError(f"「{row.get('name') or prov}」的请求体模板不是合法 JSON") from exc
    row["body_template"] = template
    return row


def save(patch: dict[str, Any]) -> dict[str, Any]:
    """保存配置。支持两种写法：
    1) 旧写法：顶层一堆字段（作用于服务池第一条）；
    2) 新写法：`services` 列表 + `mode` / `fixed_id`。
    每条服务的 Key：不传＝保持不变，传新值＝覆盖，`api_key_clear`＝清除。
    """
    cfg = load_config()
    raw = _raw(cfg)
    rows = services(cfg)
    bad = "视频服务只能是 " + " / ".join(PROVIDERS)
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

    # 旧写法（顶层单条字段）改的是「当前主用」那条：固定模式＝指定那条，自动模式＝第一条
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
    cfg["video_gen"] = block
    save_config(cfg)
    return {**block}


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
                   on_progress: Progress = None, service_id: str = "") -> dict[str, Any]:
    """对外唯一入口：显式指定 provider 就单条跑；没指定就按服务池自动调度。

    自动调度的语义：按 `route()` 给出的顺序依次尝试，第一个成功就返回；
    全失败才把每一条的错误拼起来给用户看，不做静默降级。
    """
    prompt = (prompt or "").strip()
    if not prompt:
        return {"ok": False, "provider": "", "media": [], "dur_ms": 0,
                "error": "画面描述不能为空", "text": "画面描述不能为空"}
    if provider:
        return await _generate_one(
            prompt, negative=negative, size=size, seconds=seconds, fps=fps,
            provider=provider, base_url=base_url, model=model, timeout=timeout,
            workflow=workflow, tool=tool, api_key=api_key, submit_path=submit_path,
            poll_path=poll_path, body_template=body_template, image=image,
            cfg=cfg, on_progress=on_progress)
    plan = route(prompt, seconds=seconds, size=size, cfg=cfg, service_id=service_id)
    if not plan["order"]:
        msg = plan["reason"]
        return {"ok": False, "provider": "", "media": [], "dur_ms": 0, "error": msg,
                "text": msg, "route": plan, "attempts": []}
    attempts: list[str] = []
    started = time.monotonic()
    for item in plan["order"]:
        if on_progress:
            on_progress(6, f"尝试「{item['name']}」")
        result = await _generate_one(
            prompt, negative=negative or str(item.get("negative") or ""),
            size=size or str(item.get("size") or ""), seconds=seconds or int(item.get("seconds") or 0),
            fps=fps or int(item.get("fps") or 0), provider=item["provider"],
            base_url=str(item.get("base_url") or ""), model=str(item.get("model") or ""),
            timeout=timeout or int(item.get("timeout") or 0),
            workflow=str(item.get("workflow") or ""), tool=str(item.get("tool") or ""),
            api_key=str(item.get("api_key") or ""),
            submit_path=str(item.get("submit_path") or ""),
            poll_path=str(item.get("poll_path") or ""),
            body_template=str(item.get("body_template") or ""),
            image=image, cfg=cfg, on_progress=on_progress)
        if result.get("ok"):
            result["service"] = {"id": item["id"], "name": item["name"],
                                 "provider": item["provider"], "tier": item["tier"]}
            result["route"] = {"level": plan["level"], "reason": plan["reason"]}
            for media_item in result.get("media") or []:
                media_item.setdefault("meta", {})["service"] = item["name"]
            return result
        attempts.append(f"{item['name']}：{result.get('error') or '失败'}")
    msg = "所有视频服务都没成功 —— " + "；".join(attempts)[:400]
    return {"ok": False, "provider": "", "media": [], "dur_ms": int((time.monotonic() - started) * 1000),
            "error": msg, "text": msg, "route": plan, "attempts": attempts}


async def _generate_one(prompt: str, *, negative: str = "", size: str = "", seconds: int = 0,
                        fps: int = 0, provider: str = "", base_url: str = "", model: str = "",
                        timeout: int = 0, workflow: str = "", tool: str = "", api_key: str = "",
                        submit_path: str = "", poll_path: str = "", body_template: str = "",
                        image: str = "", cfg: dict[str, Any] | None = None,
                        on_progress: Progress = None) -> dict[str, Any]:
    """单条服务的执行体：返回 {ok, provider, media, dur_ms, text, error}，media 是统一媒体条目。"""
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
                from . import gpu_policy
                need_mb = int((cfg or {}).get("vram_mb") or 8192)
                session = (gpu_policy.creation_session(need_mb)
                           if gpu_policy.is_local_url(base) else gpu_policy.noop_session())
                try:
                    async with session:
                        from . import comfy_adapter

                        payload = render_workflow(workflow, prompt=prompt, negative=negative,
                                                  width=width, height=height, seconds=seconds,
                                                  fps=fps, seed=0)
                        if not payload:
                            raise RuntimeError("视频工作流模板解析失败，请检查 JSON 与占位符")
                        if on_progress:
                            on_progress(12, "提交 ComfyUI 工作流")
                        client_id = comfy_adapter.new_client_id()
                        prompt_id = await comfy_adapter.submit(client, base, payload,
                                                               client_id=client_id, timeout=60)
                        found = await comfy_adapter.wait(
                            client, base, prompt_id, client_id=client_id,
                            timeout=max(60, timeout), on_progress=on_progress)
                        items = []
                        for entry in found:
                            if entry.get("type") == "temp":
                                continue
                            got = await media.save_stream(client, entry["url"], kind="video",
                                                          hint=entry.get("filename") or "",
                                                          timeout=timeout)
                            if got:
                                got["meta"].update({"prompt": prompt, "model": model,
                                                    "seconds": seconds,
                                                    "resolution": f"{width}x{height}", "fps": fps})
                                items.append(got)
                        note = f"ComfyUI · {base}（WebSocket 进度 + /history 取片）"
                        if not items:
                            raise RuntimeError(
                                "ComfyUI 跑完了但没有输出视频，检查工作流是否含视频合成节点")
                except gpu_policy.GpuBusy as exc:
                    raise RuntimeError(str(exc)) from exc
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
        async with httpx.AsyncClient(timeout=httpx.Timeout(max(10, timeout), connect=8),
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

