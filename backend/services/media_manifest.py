"""图片/视频创作的模型清单（MediaModelManifest）与工作流清单（WorkflowManifest）。

为什么要这一层：
- 用户不该直接面对 ComfyUI 节点图，但也不能让任意节点图静默跑起来。清单把
  「这个模型/工作流是什么、从哪来、哈希对不对、要哪些节点、吃多少显存」写成
  结构化数据，导入时统一校验；
- 工作流导入必须体检：节点类型、写死的文件路径、联网行为。未知 custom node
  默认**不执行**，只登记为待审批，管理员看得到风险再决定。

口径与 MCP/技能一致：导入即 pending，启用要人点；没有 enabled 的工作流不算可跑。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any

from ..db import execute, fetch_all, fetch_one

MODEL_SCHEMA = "workbench.media-model/v1"
WORKFLOW_SCHEMA = "workbench.workflow/v1"
KINDS = ("model", "workflow")
MODEL_KINDS = ("checkpoint", "lora", "vae", "upscaler", "controlnet", "video_checkpoint")
WORKFLOW_KINDS = ("txt2img", "img2img", "txt2video", "img2video")
ENGINES = ("comfyui",)
STATUSES = ("pending", "enabled", "disabled")

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")

MAX_WORKFLOW_BYTES = 400_000
MAX_NODES = 200
MAX_FILES = 20

# ComfyUI 自带的核心节点。不在这里的一律当 custom node，默认不执行。
CORE_NODES = frozenset({
    "CheckpointLoaderSimple", "CheckpointLoader", "UNETLoader", "CLIPLoader",
    "DualCLIPLoader", "VAELoader", "LoraLoader", "LoraLoaderModelOnly",
    "ControlNetLoader", "UpscaleModelLoader", "CLIPVisionLoader", "StyleModelLoader",
    "CLIPSetLastLayer", "CLIPTextEncode", "CLIPVisionEncode", "StyleModelApply",
    "EmptyLatentImage", "EmptySD3LatentImage", "RepeatLatentBatch",
    "KSampler", "KSamplerAdvanced", "SamplerCustom", "BasicScheduler",
    "KSamplerSelect", "CFGGuider", "RandomNoise",
    "VAEDecode", "VAEDecodeTiled", "VAEEncode", "VAEEncodeForInpaint",
    "SaveImage", "PreviewImage", "LoadImage", "LoadImageMask",
    "ImageScale", "ImageScaleBy", "ImageScaleToTotalPixels", "ImageBlend",
    "ImageCompositeMasked", "ImageInvert", "ImageCrop", "ImageBatch", "ImagePadForOutpaint",
    "LatentUpscale", "LatentUpscaleBy", "LatentFromBatch",
    "ConditioningCombine", "ConditioningConcat", "ConditioningSetArea",
    "ConditioningSetTimestepRange", "ConditioningAverage",
    "ModelSamplingDiscrete", "ModelSamplingSD3", "ModelMergeSimple",
    "SetLatentNoiseMask", "GrowMask", "InvertMask", "SolidMask", "MaskComposite",
    "PrimitiveNode", "Note",
})

# 只读模型文件名，不该出现绝对路径
MODEL_INPUT_KEYS = frozenset({
    "ckpt_name", "lora_name", "vae_name", "unet_name", "clip_name", "clip_name1",
    "clip_name2", "clip_vision_name", "control_net_name", "upscale_model_name",
    "style_model_name", "model_name",
})

NETWORK_KEY_RE = re.compile(r"(^|_)(url|uri|endpoint|webhook|host|proxy|http)($|_)", re.I)
NETWORK_NODE_RE = re.compile(r"(url|http|download|fetch|request|webhook)", re.I)
ABS_PATH_RE = re.compile(r"^([A-Za-z]:[\\/]|\\\\|/)")


class ManifestError(ValueError):
    """清单不合规。消息直接给用户看，保持中文。"""


def _now() -> float:
    return time.time()


def _text(value: Any, limit: int, field: str, required: bool = False) -> str:
    if value is None and not required:
        return ""
    if not isinstance(value, str):
        raise ManifestError(f"{field} 必须是文本")
    text = value.strip()
    if required and not text:
        raise ManifestError(f"{field} 不能为空")
    if len(text) > limit:
        raise ManifestError(f"{field} 最多 {limit} 个字符")
    return text


def _num(value: Any, field: str, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ManifestError(f"{field} 必须是数字")
    num = float(value)
    if num < 0 or num > 4096:
        raise ManifestError(f"{field} 超出合理范围（0–4096）")
    return num


def _bytes(value: Any, field: str) -> int:
    """文件大小：允许到 1 TB，别拿 GB 级的上限去卡模型文件。"""
    if value is None or value == "":
        return 0
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ManifestError(f"{field} 必须是数字")
    num = int(value)
    if num < 0 or num > 1_099_511_627_776:
        raise ManifestError(f"{field} 超出合理范围")
    return num


def _dict(value: Any, field: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ManifestError(f"{field} 必须是对象")
    return value


def _list(value: Any, field: str, limit: int) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ManifestError(f"{field} 必须是数组")
    if len(value) > limit:
        raise ManifestError(f"{field} 最多 {limit} 项")
    return value


def _slug(value: Any) -> str:
    slug = _text(value, 64, "slug", required=True)
    if not SLUG_RE.match(slug):
        raise ManifestError("slug 只能用 a-z、0-9、点、下划线、短横线，且以字母或数字开头（最长 64）")
    return slug


def _engine(value: Any) -> str:
    engine = _text(value, 20, "engine") or "comfyui"
    if engine not in ENGINES:
        raise ManifestError(f"engine 只支持 {'/'.join(ENGINES)}")
    return engine


def _normalize_files(raw: Any) -> list[dict[str, Any]]:
    files: list[dict[str, Any]] = []
    for idx, item in enumerate(_list(raw, "files", MAX_FILES)):
        row = _dict(item, f"files[{idx}]")
        name = _text(row.get("name"), 200, f"files[{idx}].name", required=True)
        sha = _text(row.get("sha256"), 64, f"files[{idx}].sha256", required=True).lower()
        if not SHA_RE.match(sha):
            raise ManifestError(f"files[{idx}].sha256 必须是 64 位十六进制")
        url = _text(row.get("url"), 500, f"files[{idx}].url")
        if url and not url.startswith(("http://", "https://")):
            raise ManifestError(f"files[{idx}].url 只支持 http/https")
        files.append({"name": name, "sha256": sha,
                      "bytes": _bytes(row.get("bytes"), f"files[{idx}].bytes"),
                      "url": url})
    if not files:
        raise ManifestError("files 至少要有一个文件（含 sha256）")
    return files


def normalize_model(raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ManifestError("清单必须是 JSON 对象")
    schema = _text(raw.get("schema"), 40, "schema") or MODEL_SCHEMA
    if schema != MODEL_SCHEMA:
        raise ManifestError(f"schema 必须是 {MODEL_SCHEMA}")
    kind = _text(raw.get("kind"), 20, "kind", required=True)
    if kind not in MODEL_KINDS:
        raise ManifestError(f"kind 只能是 {'/'.join(MODEL_KINDS)}")
    license_raw = _dict(raw.get("license"), "license")
    requires = _dict(raw.get("requires"), "requires")
    resources = _dict(raw.get("resources"), "resources")
    return {
        "schema": schema,
        "slug": _slug(raw.get("slug")),
        "name": _text(raw.get("name"), 80, "name", required=True),
        "kind": kind,
        "engine": _engine(raw.get("engine")),
        "license": {
            "name": _text(license_raw.get("name"), 80, "license.name"),
            "url": _text(license_raw.get("url"), 300, "license.url"),
            "commercial": bool(license_raw.get("commercial")),
        },
        "files": _normalize_files(raw.get("files")),
        "requires": {
            "models": [_text(v, 120, "requires.models") for v in
                       _list(requires.get("models"), "requires.models", 20)],
            "nodes": [_text(v, 80, "requires.nodes") for v in
                      _list(requires.get("nodes"), "requires.nodes", 40)],
        },
        "resources": {
            "vram_gb": _num(resources.get("vram_gb"), "resources.vram_gb"),
            "ram_gb": _num(resources.get("ram_gb"), "resources.ram_gb"),
            "disk_gb": _num(resources.get("disk_gb"), "resources.disk_gb"),
            "notes": _text(resources.get("notes"), 300, "resources.notes"),
        },
        "notes": _text(raw.get("notes"), 500, "notes"),
    }


def _api_nodes(workflow: Any) -> list[tuple[str, dict[str, Any]]]:
    """ComfyUI 的两种导出格式差别很大，这里只认 API 格式。"""
    if not isinstance(workflow, dict) or not workflow:
        raise ManifestError("workflow 必须是非空的 JSON 对象（ComfyUI 的 API 格式）")
    if isinstance(workflow.get("nodes"), list):
        raise ManifestError(
            "这是 ComfyUI 的界面格式。请在 ComfyUI 里用「保存（API 格式）」导出后再导入")
    nodes: list[tuple[str, dict[str, Any]]] = []
    for nid, node in workflow.items():
        if not isinstance(node, dict) or "class_type" not in node:
            raise ManifestError(f"节点 {nid} 缺少 class_type，看起来不是 API 格式")
        nodes.append((str(nid), node))
    if len(nodes) > MAX_NODES:
        raise ManifestError(f"节点太多了（{len(nodes)} 个），最多 {MAX_NODES} 个")
    return nodes


def _walk_inputs(value: Any) -> list[Any]:
    """把 inputs 里的字符串摊平：值可能是字符串，也可能是 [节点id, 输出序号]。"""
    out: list[Any] = []
    if isinstance(value, str):
        out.append(value)
    elif isinstance(value, list):
        for item in value:
            out.extend(_walk_inputs(item))
    elif isinstance(value, dict):
        for item in value.values():
            out.extend(_walk_inputs(item))
    return out


def inspect_workflow(workflow: Any) -> dict[str, Any]:
    """体检：节点类型、写死路径、联网行为。任何一项可疑都记 warning，不改工作流。"""
    nodes = _api_nodes(workflow)
    by_type: dict[str, int] = {}
    unknown: set[str] = set()
    models: set[str] = set()
    paths: set[str] = set()
    network: list[str] = []
    warnings: list[str] = []
    for nid, node in nodes:
        ctype = str(node.get("class_type") or "").strip()
        by_type[ctype] = by_type.get(ctype, 0) + 1
        if ctype not in CORE_NODES:
            unknown.add(ctype)
        inputs = node.get("inputs") or {}
        if not isinstance(inputs, dict):
            continue
        for key, value in inputs.items():
            if key in MODEL_INPUT_KEYS and isinstance(value, str):
                models.add(value)
            if NETWORK_KEY_RE.search(str(key)):
                network.append(f"{ctype}.{key}")
            for text in _walk_inputs(value):
                if not isinstance(text, str):
                    continue
                if len(text) > 500:
                    continue
                if ABS_PATH_RE.match(text):
                    paths.add(text[:200])
                elif ".." in text:  # 相对路径里的穿越写法
                    paths.add(text[:200])
    if unknown:
        warnings.append("含未知 custom node：" + "、".join(sorted(unknown)[:8])
                        + ("…" if len(unknown) > 8 else "") + "，默认不执行")
    if paths:
        warnings.append("工作流里写死了本机路径：" + "、".join(sorted(paths)[:5])
                        + ("…" if len(paths) > 5 else ""))
    if network:
        warnings.append("有联网行为的输入：" + "、".join(sorted(set(network))[:5]))
    for name in sorted(by_type):
        if NETWORK_NODE_RE.search(name) and name in CORE_NODES:
            warnings.append(f"节点 {name} 可能联网，请确认来源")
            break
    return {
        "ok": not unknown and not network,
        "node_count": len(nodes),
        "nodes": sorted(by_type),
        "unknown_nodes": sorted(unknown),
        "models": sorted(models),
        "paths": sorted(paths),
        "network": sorted(set(network)),
        "warnings": warnings,
    }


def normalize_workflow(raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ManifestError("清单必须是 JSON 对象")
    schema = _text(raw.get("schema"), 40, "schema") or WORKFLOW_SCHEMA
    if schema != WORKFLOW_SCHEMA:
        raise ManifestError(f"schema 必须是 {WORKFLOW_SCHEMA}")
    kind = _text(raw.get("kind"), 20, "kind", required=True)
    if kind not in WORKFLOW_KINDS:
        raise ManifestError(f"kind 只能是 {'/'.join(WORKFLOW_KINDS)}")
    workflow = raw.get("workflow")
    size = len(json.dumps(workflow, ensure_ascii=False).encode("utf-8")) if workflow else 0
    if size > MAX_WORKFLOW_BYTES:
        raise ManifestError(f"工作流太大（{size // 1024} KB），上限 {MAX_WORKFLOW_BYTES // 1024} KB")
    inspection = inspect_workflow(workflow)
    requires = _dict(raw.get("requires"), "requires")
    resources = _dict(raw.get("resources"), "resources")
    inputs: list[dict[str, Any]] = []
    for idx, item in enumerate(_list(raw.get("inputs"), "inputs", 20)):
        row = _dict(item, f"inputs[{idx}]")
        inputs.append({
            "key": _text(row.get("key"), 40, f"inputs[{idx}].key", required=True),
            "label": _text(row.get("label"), 40, f"inputs[{idx}].label"),
            "type": _text(row.get("type"), 20, f"inputs[{idx}].type") or "text",
            "default": row.get("default") if isinstance(
                row.get("default"), (str, int, float, bool)) else "",
        })
    return {
        "schema": schema,
        "slug": _slug(raw.get("slug")),
        "name": _text(raw.get("name"), 80, "name", required=True),
        "kind": kind,
        "engine": _engine(raw.get("engine")),
        "workflow": workflow,
        "inputs": inputs,
        "requires": {
            "models": [_text(v, 120, "requires.models") for v in
                       _list(requires.get("models"), "requires.models", 20)],
            "nodes": [_text(v, 80, "requires.nodes") for v in
                      _list(requires.get("nodes"), "requires.nodes", 40)],
        },
        "resources": {
            "vram_gb": _num(resources.get("vram_gb"), "resources.vram_gb"),
            "ram_gb": _num(resources.get("ram_gb"), "resources.ram_gb"),
            "notes": _text(resources.get("notes"), 300, "resources.notes"),
        },
        "notes": _text(raw.get("notes"), 500, "notes"),
        "inspection": inspection,
    }


def normalize(kind: str, raw: dict[str, Any]) -> dict[str, Any]:
    if kind == "model":
        return normalize_model(raw)
    if kind == "workflow":
        return normalize_workflow(raw)
    raise ManifestError("kind 只能是 model 或 workflow")


def fingerprint(manifest: dict[str, Any]) -> str:
    """清单内容的稳定指纹，换内容就能看出是另一份。"""
    body = json.dumps(manifest, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(body).hexdigest()


def _row_out(row: dict[str, Any]) -> dict[str, Any]:
    try:
        manifest = json.loads(row.get("manifest_json") or "{}")
    except Exception:
        manifest = {}
    try:
        extra = json.loads(row.get("inspection_json") or "{}")
    except Exception:
        extra = {}
    return {
        "id": int(row.get("id") or 0),
        "kind": row.get("kind") or "",
        "slug": row.get("slug") or "",
        "name": row.get("name") or "",
        "status": row.get("status") or "pending",
        "note": row.get("note") or "",
        "fingerprint": row.get("fingerprint") or "",
        "created_at": float(row.get("created_at") or 0),
        "updated_at": float(row.get("updated_at") or 0),
        "manifest": manifest,
        "inspection": extra,
    }


async def save(kind: str, raw: dict[str, Any], status: str = "pending") -> dict[str, Any]:
    manifest = normalize(kind, raw)
    if status not in STATUSES:
        raise ManifestError(f"status 只能是 {'/'.join(STATUSES)}")
    slug = manifest["slug"]
    insp = manifest.get("inspection") or {}
    now = _now()
    body = json.dumps(manifest, ensure_ascii=False)
    if len(body.encode("utf-8")) > 600_000:
        raise ManifestError("清单序列化后过大")
    exist = await fetch_one("SELECT * FROM media_manifests WHERE kind=? AND slug=?",
                            (kind, slug))
    fp = fingerprint(manifest)
    if exist:
        # 内容变了就退回待审批：别让改过的节点图沿用旧的「已启用」
        status = status if fp == exist.get("fingerprint") else "pending"
        await execute(
            "UPDATE media_manifests SET name=?,manifest_json=?,inspection_json=?,status=?,"
            "fingerprint=?,updated_at=? WHERE id=?",
            (manifest["name"], body, json.dumps(insp, ensure_ascii=False), status, fp, now,
             int(exist["id"])))
        row = await fetch_one("SELECT * FROM media_manifests WHERE id=?", (int(exist["id"]),))
    else:
        await execute(
            "INSERT INTO media_manifests(kind,slug,name,manifest_json,inspection_json,"
            "status,note,fingerprint,created_at,updated_at) VALUES(?,?,?,?,?,?,'',?,?,?)",
            (kind, slug, manifest["name"], body, json.dumps(insp, ensure_ascii=False),
             status, fp, now, now))
        row = await fetch_one("SELECT * FROM media_manifests WHERE kind=? AND slug=?",
                              (kind, slug))
    return _row_out(row or {})


async def list_rows(kind: str = "") -> list[dict[str, Any]]:
    if kind:
        rows = await fetch_all(
            "SELECT * FROM media_manifests WHERE kind=? ORDER BY updated_at DESC", (kind,))
    else:
        rows = await fetch_all("SELECT * FROM media_manifests ORDER BY updated_at DESC")
    return [_row_out(r) for r in rows or []]


async def get(manifest_id: int) -> dict[str, Any] | None:
    row = await fetch_one("SELECT * FROM media_manifests WHERE id=?", (int(manifest_id),))
    return _row_out(row) if row else None


async def get_by_slug(kind: str, slug: str) -> dict[str, Any] | None:
    row = await fetch_one("SELECT * FROM media_manifests WHERE kind=? AND slug=?",
                          (kind, slug))
    return _row_out(row) if row else None


async def set_status(manifest_id: int, status: str, note: str = "") -> dict[str, Any]:
    if status not in STATUSES:
        raise ManifestError(f"status 只能是 {'/'.join(STATUSES)}")
    row = await get(manifest_id)
    if not row:
        raise KeyError(manifest_id)
    if status == "enabled":
        insp = row.get("inspection") or {}
        if insp.get("unknown_nodes"):
            raise ManifestError("含未知 custom node 的工作流不能启用，先补清单或换节点")
        if insp.get("network"):
            raise ManifestError("工作流里有联网输入，先把网络节点去掉再启用")
    await execute("UPDATE media_manifests SET status=?,note=?,updated_at=? WHERE id=?",
                  (status, note[:200], _now(), int(manifest_id)))
    return await get(manifest_id) or {}


async def delete(manifest_id: int) -> None:
    await execute("DELETE FROM media_manifests WHERE id=?", (int(manifest_id),))


async def runnable(kind: str) -> list[dict[str, Any]]:
    rows = await fetch_all(
        "SELECT * FROM media_manifests WHERE kind=? AND status='enabled' ORDER BY name",
        (kind,))
    return [_row_out(r) for r in rows or []]
