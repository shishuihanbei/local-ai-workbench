"""精选创作工作流（内置、已体检、可一键准备）。

P14 第 5 条要的是「一个精选文生图工作流，模型下载走统一高速下载器」。这里的做法：

- 精选工作流和模型清单**写在代码里**，不走用户导入，所以不需要审批；但仍然用
  media_manifest 的同一套校验跑一遍（节点类型、写死路径、联网行为），体检不过就
  拒绝登记，避免「内置的就能乱来」。
- 模型不预装、不预下载。用户点「准备」时先过硬件预检：本机显存不够就直接拒绝并
  说清原因，不下载 2GB 文件回去让人干等。
- 下载一律交给统一下载器（分段并发、断点续传、限速、校验 sha256），下到 ComfyUI 的
  `models/checkpoints` 目录；路径按 platforms_dir 推算，装完 ComfyUI 就能直接认。
- 模型文件是否存在按**文件大小 + 下载任务里的校验结果**判断，不在每次查询时把 2GB
  文件重算一遍哈希。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from ..config import load_config, MEDIA_DIR
from ..db import audit
from . import downloader, media_center, media_manifest

CKPT_FILE = "v1-5-pruned-emaonly-fp16.safetensors"
CKPT_BYTES = 2132696762
CKPT_SHA256 = "e9476a13728cd75d8279f6ec8bad753a66a1957ca375a1464dc63b37db6e3916"
CKPT_URL = ("https://hf-mirror.com/Comfy-Org/stable-diffusion-v1-5-archive"
            "/resolve/main/" + CKPT_FILE)
LICENSE_URL = "https://huggingface.co/spaces/CompVis/stable-diffusion-license"

SLUG = "sd15-txt2img"
MODEL_SLUG = "sd15-emaonly-fp16"

# 工作流模板：占位符由 render_workflow 替换。节点顺序沿用 ComfyUI 官方 API 导出。
_TEMPLATE: dict[str, Any] = {
    "3": {"class_type": "KSampler", "inputs": {
        "seed": 0, "steps": "{{steps}}", "cfg": 7, "sampler_name": "euler",
        "scheduler": "normal", "denoise": 1,
        "model": ["4", 0], "positive": ["6", 0], "negative": ["7", 0],
        "latent_image": ["5", 0]}},
    "4": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": "{{ckpt}}"}},
    "5": {"class_type": "EmptyLatentImage",
          "inputs": {"width": "{{width}}", "height": "{{height}}", "batch_size": 1}},
    "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "{{prompt}}", "clip": ["4", 1]}},
    "7": {"class_type": "CLIPTextEncode", "inputs": {"text": "{{negative}}", "clip": ["4", 1]}},
    "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
    "9": {"class_type": "SaveImage", "inputs": {"filename_prefix": "wb", "images": ["8", 0]}},
}

MODEL: dict[str, Any] = {
    "schema": media_manifest.MODEL_SCHEMA,
    "slug": MODEL_SLUG,
    "name": "Stable Diffusion 1.5（fp16 剪枝版）",
    "kind": "checkpoint",
    "engine": "comfyui",
    "license": {"name": "CreativeML OpenRAIL-M", "url": LICENSE_URL, "commercial": True},
    "files": [{"name": CKPT_FILE, "sha256": CKPT_SHA256, "bytes": CKPT_BYTES, "url": CKPT_URL}],
    "requires": {"models": [], "nodes": []},
    "resources": {"vram_gb": 4, "ram_gb": 8, "disk_gb": 2.2,
                  "notes": "512×512、20 步在 4GB 显存能跑；显存不够会退到内存，出图慢很多"},
    "notes": "老牌通用底模，写实和插画都能出；许可证允许商用，但有使用限制，商用前请读许可证",
}

WORKFLOW: dict[str, Any] = {
    "schema": media_manifest.WORKFLOW_SCHEMA,
    "slug": SLUG,
    "name": "SD 1.5 文生图（内置精选）",
    "kind": "txt2img",
    "engine": "comfyui",
    "workflow": _TEMPLATE,
    "inputs": [
        {"key": "prompt", "label": "画面描述", "type": "text", "default": ""},
        {"key": "negative", "label": "不想要的东西", "type": "text", "default": ""},
        {"key": "width", "label": "宽", "type": "number", "default": 512},
        {"key": "height", "label": "高", "type": "number", "default": 512},
        {"key": "steps", "label": "步数", "type": "number", "default": 20},
        {"key": "ckpt", "label": "底模文件名", "type": "text", "default": CKPT_FILE},
    ],
    "requires": {"models": [CKPT_FILE], "nodes": [
        "CheckpointLoaderSimple", "CLIPTextEncode", "EmptyLatentImage",
        "KSampler", "VAEDecode", "SaveImage"]},
    "resources": {"vram_gb": 4, "ram_gb": 8,
                  "notes": "512×512、20 步；8GB 显存单张约 5~15 秒，显存少会明显变慢"},
    "notes": "只用 ComfyUI 核心节点，没有 custom node，不联网；提示词、尺寸、步数、底模都能在表单里改",
}


class CuratedError(ValueError):
    """精选工作流准备失败。消息直接给用户看，保持中文。"""

    def __init__(self, message: str, code: str = "") -> None:
        super().__init__(message)
        self.code = code


def checkpoints_dir() -> Path:
    """ComfyUI 的 checkpoints 目录；没装 ComfyUI 就落在 platforms_dir 下预占位。"""
    cfg = load_config()
    root = str(cfg.get("platforms_dir") or "").strip()
    if root:
        return Path(root) / "comfyui" / "models" / "checkpoints"
    return MEDIA_DIR / "checkpoints"


def template_text() -> str:
    """给生图面板用的工作流模板：外面包一层 prompt，ComfyUI 的 /prompt 就认这个形状。

    尺寸和步数在模板里要去掉引号，让渲染出来的是数字而不是 "512"——ComfyUI 的 INT
    输入虽然能容忍字符串，但没必要把不确定性留给引擎。
    """
    text = json.dumps({"prompt": _TEMPLATE}, ensure_ascii=False)
    for key in ("steps", "width", "height"):
        text = text.replace('"{{' + key + '}}"', "{{" + key + "}}")
    return text


def _file_state() -> dict[str, Any]:
    path = checkpoints_dir() / CKPT_FILE
    exists = path.exists()
    size = path.stat().st_size if exists else 0
    return {"path": str(path), "exists": exists, "bytes": size,
            "expected_bytes": CKPT_BYTES,
            "complete": bool(exists and size == CKPT_BYTES)}


def _task_for_dest() -> dict[str, Any] | None:
    dest = str(checkpoints_dir() / CKPT_FILE)
    rows = (downloader.list_tasks().get("tasks") or [])
    for task in rows:
        if str(task.get("dest") or "") == dest:
            return task
    return None


def _task_view(task: dict[str, Any] | None) -> dict[str, Any] | None:
    if not task:
        return None
    return {"id": task.get("id"), "state": task.get("state") or "",
            "done": int(task.get("done") or 0), "total": int(task.get("total") or 0),
            "pct": round((int(task.get("done") or 0) * 100.0
                          / max(1, int(task.get("total") or CKPT_BYTES))), 1),
            "speed": float(task.get("speed") or 0),
            "error": task.get("error") or "",
            "checksum_ok": task.get("checksum_ok")}


def _ready() -> bool:
    """文件完整，或者下载任务已经校验通过。"""
    state = _file_state()
    if state["complete"]:
        return True
    task = _task_for_dest()
    return bool(task and task.get("state") == "done" and task.get("checksum_ok") is True)


def _workflow_ok() -> bool:
    try:
        media_manifest.normalize_workflow(WORKFLOW)
        return True
    except media_manifest.ManifestError:
        return False


def _fit() -> dict[str, Any]:
    """按 512×512、20 步预检；判定 block 就不该去下模型。"""
    return media_center.precheck_image(512, 512, 20)


def state() -> dict[str, Any]:
    file_state = _file_state()
    task = _task_for_dest()
    fit = _fit()
    ready = _ready()
    return {
        "slug": SLUG,
        "name": WORKFLOW["name"],
        "kind": WORKFLOW["kind"],
        "engine": WORKFLOW["engine"],
        "summary": "512×512 起步的通用文生图，只用 ComfyUI 核心节点，不联网、不装 custom node",
        "model": {
            "slug": MODEL_SLUG,
            "name": MODEL["name"],
            "filename": CKPT_FILE,
            "bytes": CKPT_BYTES,
            "sha256": CKPT_SHA256,
            "url": CKPT_URL,
            "license": MODEL["license"],
        },
        "workflow": {
            "slug": SLUG,
            "name": WORKFLOW["name"],
            "nodes": WORKFLOW["requires"]["nodes"],
            "inputs": [item["key"] for item in WORKFLOW["inputs"]],
        },
        "file": file_state,
        "download": _task_view(task),
        "ready": ready,
        "fit": {"level": fit["level"], "reasons": fit["reasons"],
                "required": fit["required"], "hardware": {
                    "vram_mb": fit["hardware"]["vram_mb"],
                    "ram_total_gb": fit["hardware"]["ram_total_gb"]}},
        "workflow_selfcheck": _workflow_ok(),
    }


async def _register() -> None:
    """把模型清单和工作流登记进 media_manifests，状态设为 enabled（内置已体检）。"""
    await media_manifest.save("model", MODEL, status="enabled")
    saved = await media_manifest.save("workflow", WORKFLOW, status="enabled")
    if not (saved.get("inspection") or {}).get("ok"):
        raise CuratedError("内置工作流体检没通过，拒绝启用", "MEDIA_WORKFLOW_UNSAFE")


async def prepare(user: dict[str, Any] | None = None) -> dict[str, Any]:
    """一键准备：预检 → 下载 → 校验 → 登记清单。已就绪就直接返回。"""
    if not await media_center.enabled():
        raise CuratedError("创作中心还没开：先打开总开关，才会去下载模型",
                          "MEDIA_CENTER_DISABLED")
    if not _workflow_ok():
        raise CuratedError("内置工作流体检没通过（节点或路径不合规），拒绝启用",
                          "MEDIA_WORKFLOW_UNSAFE")
    if _ready():
        await _register()
        data = state()
        data["note"] = "模型已就绪，清单已登记"
        if user:
            await audit(user, "media.curated.prepare", detail=f"{SLUG}:ready")
        return data

    fit = _fit()
    if fit["level"] == "block":
        reason = "；".join(fit["reasons"]) or "本机硬件不满足"
        raise CuratedError(
            f"这台机器跑不动这个工作流：{reason}。不下载模型了，先换云端生图或换台机器",
            "MEDIA_MODEL_NOT_FIT")

    target = checkpoints_dir()
    target.mkdir(parents=True, exist_ok=True)
    existing = _task_for_dest()
    if existing and existing.get("state") in ("queued", "probing", "running", "paused"):
        data = state()
        data["note"] = "已经在下载了，看下面的进度"
        return data
    if existing and existing.get("state") == "done" and existing.get("checksum_ok") is False:
        downloader.remove(existing["id"])   # 校验失败的残件清掉重下

    dest = target / CKPT_FILE
    task = downloader.create({"kind": "https", "url": CKPT_URL}, str(dest), CKPT_FILE,
                             CKPT_SHA256)
    await _register()
    if user:
        await audit(user, "media.curated.prepare", detail=f"{SLUG}:download:{task['id']}")
    data = state()
    data["note"] = "已交给统一下载器，支持断点续传和限速"
    return data


async def apply(user: dict[str, Any] | None = None) -> dict[str, Any]:
    """把精选工作流挂到生图面板：服务池里加一条本机 ComfyUI 并设为固定使用。"""
    if not _ready():
        raise CuratedError("模型还没下完，先把模型下完再启用",
                          "MEDIA_MODEL_MISSING")
    from ..config import load_config, save_config
    from . import image_gen

    root = load_config()
    persisted = isinstance(root.get("image_gen"), dict)
    cfg = image_gen.public()
    # 没有落过盘的配置时，public() 会造一条没填地址的占位服务；那是模板不是用户数据，
    # 别把它写进配置文件（写进去以后每次保存都会被自己的校验卡住）。
    rows = [row for row in cfg["services"] if persisted]
    rows = [{k: v for k, v in row.items() if k != "api_key"} for row in rows]
    mine = next((row for row in rows if row["id"] == "svc-comfy-local"), None)
    patch = {"id": "svc-comfy-local", "name": "本机 ComfyUI（精选 SD1.5）",
             "provider": "comfyui", "base_url": "http://127.0.0.1:8188",
             "workflow": template_text(), "ckpt": CKPT_FILE, "size": "512x512",
             "steps": 20, "negative": "", "enabled": True, "api_key": "",
             # 老机器可能只能 CPU 出图，一张 512×512/20 步要十几分钟：给足 20 分钟
             "timeout": 1200}
    if mine:
        rows = [row if row["id"] != "svc-comfy-local" else {**row, **patch} for row in rows]
    else:
        if len(rows) >= image_gen.MAX_SERVICES:
            raise CuratedError(f"生图服务池已经满了（上限 {image_gen.MAX_SERVICES} 条），"
                              "先删一条不用的再加", "MEDIA_CENTER_DISABLED")
        rows.append(patch)
    primary = next(row for row in rows if row["id"] == "svc-comfy-local")
    block = {key: primary.get(key, image_gen.DEFAULTS[key]) for key in image_gen.DEFAULTS}
    block.update({"services": rows, "mode": "fixed", "fixed_id": "svc-comfy-local"})
    root["image_gen"] = block
    save_config(root)
    if user:
        await audit(user, "media.curated.apply", detail=SLUG)
    return {"ok": True, "service_id": "svc-comfy-local",
            "provider": block.get("provider"), "ckpt": block.get("ckpt"),
            "workflow_len": len(template_text()),
            "note": "已加进服务池并固定使用；ComfyUI 起来后直接点「开始生成」"}


HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def self_check() -> dict[str, Any]:
    """启动自检：常量格式对不对，工作流体检过不过。"""
    problems: list[str] = []
    if not HEX_RE.match(CKPT_SHA256):
        problems.append("底模 sha256 格式不对")
    if not 1_000_000_000 < CKPT_BYTES < 5_000_000_000:
        problems.append("底模大小不在合理范围")
    if not CKPT_URL.startswith("https://"):
        problems.append("下载地址必须是 https")
    if not _workflow_ok():
        problems.append("内置工作流体检没过")
    return {"ok": not problems, "problems": problems}
