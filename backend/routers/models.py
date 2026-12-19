"""模型管理：清单、下载、加载、上传、删除。"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Response, UploadFile
from pydantic import BaseModel

from .. import model_guides, ollama_tags
from ..config import load_config, model_file_path, model_row_path, save_config
from ..db import (MODEL_CATALOG_EXTRAS, MODEL_SEED, OLLAMA_MODEL_CATALOG, audit, execute, executemany,
                  fetch_all, fetch_one, model_repo, model_url)
from ..security import admin_user, current_user
from .danger import reject_legacy_danger
from ..errors import (
    MODEL_BUSY, MODEL_CANCEL_NOT_SUPPORTED, MODEL_COPY_PRESENT,
    MODEL_DOWNLOAD_ACTIVE, MODEL_DOWNLOAD_FAILED, MODEL_DOWNLOAD_INCOMPLETE,
    MODEL_FILE_TOO_LARGE, MODEL_NO_DOWNLOAD_SOURCE, MODEL_NOT_ALLOWED,
    MODEL_NOT_DOWNLOADED, MODEL_NOT_FOUND, MODEL_REMOVE_FAILED, MODEL_START_FAILED,
    MODEL_STANDALONE_ENGINE, MODEL_TYPE_UNSUPPORTED, DISK_INSUFFICIENT,
    ENGINE_NOT_READY, LOCAL_DEPLOY_DISABLED, MEDIA_CENTER_DISABLED, error,
)
from ..services import (access, engine_install, engines, executor, hardware, hf_models, llama,
                        media_center, model_fit, model_import, model_usage, online_models,
                        platform_deploy, platform_models, platforms)

router = APIRouter(prefix="/api/models", tags=["models"])

MAX_MODEL_BYTES = int(os.getenv("WORKBENCH_MAX_MODEL_UPLOAD_GB") or 8) * 1024 ** 3
MIN_DISK_FREE = 512 * 1024 ** 2


def _invalidate_deploy_cache() -> None:
    """装载/卸载后让部署页状态缓存立刻失效，界面上的预留占用不会滞后 45 秒。"""
    try:
        from .system import _invalidate_local_deploy_cache
        _invalidate_local_deploy_cache()
    except Exception:
        pass  # 缓存失效失败不影响已经起停的引擎


def _human_bytes(n: int) -> str:
    n = max(0, int(n or 0))
    if n >= 2 ** 30:
        return f"{n / 2 ** 30:.2f} GB"
    if n >= 2 ** 20:
        return f"{n / 2 ** 20:.0f} MB"
    if n >= 2 ** 10:
        return f"{n / 2 ** 10:.0f} KB"
    return f"{n} B"


_DIR_BYTES_CACHE: dict[str, tuple[float, float, int]] = {}
_DIR_BYTES_TTL = 30.0


def _dir_bytes(path: Path) -> int:
    """目录大小按 (路径, 目录 mtime) 缓存 30 秒：模型页每 10 秒刷新一次，
    不必每次都把整个模型目录 walk 一遍。目录有增删 mtime 会变，立刻重算。"""
    key = str(path)
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = 0.0
    hit = _DIR_BYTES_CACHE.get(key)
    if hit and hit[1] == mtime and time.time() - hit[0] <= _DIR_BYTES_TTL:
        return hit[2]
    total = 0
    try:
        if path.is_file():
            return path.stat().st_size
        if not path.is_dir():
            return 0
        for root, dirs, files in os.walk(path):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for name in files:
                try:
                    total += (Path(root) / name).stat().st_size
                except OSError:
                    continue
    except OSError:
        return 0
    _DIR_BYTES_CACHE[key] = (time.time(), mtime, total)
    return total


def _disk_guard(target_dir: Path, need: int, what: str) -> None:
    """下载/上传前按实际体积检查剩余空间，避免下到一半把盘写满。"""
    try:
        free = shutil.disk_usage(target_dir).free
    except Exception:
        return
    if free < int(need or 0) + MIN_DISK_FREE:
        raise error(507, f"磁盘空间不够：{what}还需要约 {_human_bytes(need)}，"
                   f"当前只剩 {_human_bytes(free)}。先删除旧模型或到「存储」页换模型目录", DISK_INSUFFICIENT)

CATEGORY_LABELS = {
    "text": "文字 / 对话",
    "code": "代码 / 编程",
    "vision": "多模态 / 视觉",
    "ocr": "OCR / 文档",
    "image": "绘画 / 图像",
    "video": "视频生成",
    "audio": "语音 / 音频",
    "embedding": "向量 / 检索",
    "rerank": "重排序",
}

# 模型页的“按平台筛选”：同一个模型可能同时支持多个平台。
MODEL_PLATFORM_LABELS = {
    "ollama": "Ollama",
    "llama.cpp": "llama.cpp",
    "lmstudio": "LM Studio",
    "vllm": "vLLM",
    "provider": "第三方 API",
    "transformers": "Transformers",
    "comfyui": "ComfyUI",
    "other": "其他独立引擎",
}
MODEL_PLATFORM_ORDER = ["ollama", "llama.cpp", "lmstudio", "vllm", "provider",
                        "transformers", "comfyui", "other"]


_QUANT_RE = re.compile(r"(?i)(?:^|[^a-z0-9])((?:i?q\d(?:[_\-.][a-z0-9]{1,6})*)|(?:bf16|fp16|fp32|f16|f32))(?:[^a-z0-9]|$)")


def _model_spec(m: dict[str, Any], ctx: int) -> dict[str, Any]:
    """模型卡片的元信息：参数量、量化、上下文、体积、模态、运行方式，前端直接渲染成规格条。"""
    filename = str(m.get("filename") or "")
    stem = re.sub(r"(?i)\.(gguf|bin|safetensors|pt|onnx)$", "", filename)
    label = str(m.get("label") or m.get("key") or "")
    engine = str(m.get("engine") or "")
    method = str(m.get("download_method") or "")
    params = m.get("params_b")
    quant = ""
    hit = _QUANT_RE.search(stem) or _QUANT_RE.search(label) or _QUANT_RE.search(str(m.get("key") or ""))
    if hit:
        quant = hit.group(1).upper().replace("-", "_")
    total = int(m.get("total_bytes") or m.get("bytes") or 0)
    cloud = method == "api" or engine == "provider"
    pool = engine == "cluster"
    chips: list[str] = []
    if cloud:
        chips.append("云端 API")
        chips.append("上下文由供应商决定")
        chips.append("不占本机显存")
    elif pool:
        chips.append("多机算力池")
        chips.append("按并发自动分配")
    else:
        if params:
            chips.append(f"{params:g}B 参数")
        if quant:
            chips.append(quant)
        chips.append(f"{max(1, ctx // 1024)}K 上下文")
        if total:
            chips.append(_human_bytes(total) if params else f"约 {_human_bytes(total)}")
        if engine:
            chips.append(engine)
    if m.get("vision") or m.get("category") == "vision":
        chips.append("支持图片输入")
    elif not cloud:
        chips.append("纯文本")
    if m.get("light"):
        chips.append("轻量测试模型")
    return {"params_b": params or 0, "quant": quant, "ctx": 0 if cloud else max(1, ctx // 1024),
            "bytes": total, "cloud": cloud, "chips": chips}


def _provider_category(name: str) -> str:
    """第三方模型按命名粗分用途，至少让视觉模型能进“多模态”筛选。"""
    low = str(name or "").lower()
    if re.search(r"(?:^|[0-9])v(?:[-_]|$)|(?:^|[-_])vl|vision", low):
        return "vision"
    if "embed" in low:
        return "embedding"
    if any(k in low for k in ("cogview", "image", "wanx", "seedream")):
        return "image"
    if any(k in low for k in ("cogvideo", "video", "seedance")):
        return "video"
    if any(k in low for k in ("tts", "asr", "audio", "voice")):
        return "audio"
    return "text"


def _model_platform_keys(item: dict) -> list[str]:
    """从模型记录推断它能用哪些平台，供模型页下拉筛选。

    注意是“平台能接这个模型”，不是“这个模型当前已经下载”：
    Ollama 看 registry tag，llama.cpp / LM Studio 看 GGUF，vLLM / Transformers 看独立引擎。
    """
    keys: set[str] = set()
    src = str(item.get("platform_key") or "").strip()
    if src in MODEL_PLATFORM_LABELS:
        keys.add(src)
    elif src:
        keys.add("other")

    text = " ".join(str(item.get(k) or "") for k in
                    ("engine", "engine_recommend", "engine_recommend_key", "engine_package")).lower()
    if item.get("ollama_tag") or "ollama" in text:
        keys.add("ollama")
    if bool(item.get("installable")):
        keys.update(("llama.cpp", "lmstudio"))
    if "llama.cpp" in text:
        keys.add("llama.cpp")
    if "lmstudio" in text or "lm studio" in text:
        keys.add("lmstudio")
    if "vllm" in text:
        keys.add("vllm")
    if "transformers" in text:
        keys.add("transformers")
    if "comfyui" in text:
        keys.add("comfyui")
    return [k for k in MODEL_PLATFORM_ORDER if k in keys] or ["other"]


def _size_gb(item: dict) -> float:
    total = int(item.get("total_bytes") or item.get("bytes") or 0)
    return total / 2 ** 30


def _storage_stats(cfg: dict, items: list[dict]) -> dict:
    """统计模型盘：已下载、半截文件、可清理空间和磁盘余量。"""
    models_dir = Path(cfg["models_dir"])
    total = used = free = 0
    try:
        usage = shutil.disk_usage(models_dir if models_dir.exists() else models_dir.parent)
        total, used, free = usage.total, usage.used, usage.free
    except Exception:
        pass
    downloaded_bytes = downloaded_count = 0
    partial_bytes = partial_count = 0
    ollama_count = 0
    for m in items:
        if m.get("engine") == "cluster":
            continue
        if str(m.get("engine") or "").lower() == "ollama" or m.get("ollama_tag"):
            if m.get("ollama_pulled") or m.get("downloaded"):
                ollama_count += 1
            continue
        if m.get("owned_by") not in (None, "local"):
            continue
        if (m.get("download_method") == "gguf" or m.get("installable")) and m.get("filename"):
            path = model_row_path(cfg, m)
            part = path.with_name(path.name + ".part")
            part_size = part.stat().st_size if part.exists() else 0
            if m.get("downloaded") and path.exists():
                downloaded_bytes += path.stat().st_size
                downloaded_count += 1
            elif not m.get("downloaded") and (path.exists() or part_size):
                partial_bytes += path.stat().st_size if path.exists() else part_size
                partial_count += 1
        elif m.get("engine") == "Ollama":
            if m.get("ollama_pulled"):
                ollama_count += 1
        elif m.get("download_method") == "repo":
            repo_path = models_dir / str(m.get("key") or "")
            size = _dir_bytes(repo_path)
            if m.get("downloaded"):
                downloaded_bytes += size
                downloaded_count += 1
            elif size:
                partial_bytes += size
                partial_count += 1
    return {
        "models_dir": str(models_dir),
        "disk_total": total, "disk_used": used, "disk_free": free,
        "download_bytes": downloaded_bytes, "download_text": _human_bytes(downloaded_bytes),
        "download_count": downloaded_count,
        "partial_bytes": partial_bytes, "partial_text": _human_bytes(partial_bytes),
        "partial_count": partial_count,
        "ollama_count": ollama_count,
        "min_free": MIN_DISK_FREE,
    }


def _pick(items: list[dict], low: float, high: float, target: float, role: str) -> dict | None:
    """在本机建议里挑一个最合适的；优先已下载/已拉取的。"""
    cands = []
    for m in items:
        if (m.get("category") or "text") not in ("text", "code", "vision"):
            continue
        gb = _size_gb(m)
        level = (m.get("advice") or {}).get("level")
        if level not in ("good", "ok"):
            continue
        if not (low <= gb <= high):
            continue
        cands.append(m)
    cands.sort(key=lambda m: (
        0 if m.get("downloaded") else 1,
        0 if m.get("engine_ready") else 1,
        abs(_size_gb(m) - target),
        int(m.get("sort") or 0),
    ))
    if not cands:
        return None
    m = cands[0]
    return {
        "key": m.get("key"), "label": m.get("label"), "role": role,
        "level": (m.get("advice") or {}).get("level"),
        "reason": (m.get("advice") or {}).get("text") or "",
        "engine": m.get("engine") or "",
        "downloaded": bool(m.get("downloaded")),
    }


def _recommendation(items: list[dict], prof: dict) -> dict:
    picks = [p for p in (
        _pick(items, 4.0, 8.0, 6.0, "日常首选"),
        _pick(items, 0.6, 4.0, 2.5, "轻快备用"),
        _pick(items, 9.0, 16.0, 13.0, "高质量备选"),
    ) if p]
    gpus = prof.get("gpus") or []
    vram = max([int(g.get("vram_mb") or 0) for g in gpus], default=0) / 1024
    if vram < 8:
        note = ("本机显存不足 8GB，实际是纯 CPU 推理：4B–8B 日常最顺，14B 可当高质量备选；"
                "27B / 30B / 32B 能装进 32GB 内存，但每秒约 1 字，不建议拿来日常对话。")
    else:
        note = "按显存和内存共同评估；优先选本机建议为「本机推荐」的模型。"
    return {"machine": model_guides.recommendation_summary(prof), "picks": picks, "note": note}


class LoadBody(BaseModel):
    key: str
    force: bool = False


class SelectBody(BaseModel):
    key: str
    force: bool = False


class DefaultBody(BaseModel):
    key: str


@router.post("/cleanup-partials")
async def cleanup_partials(user: dict = Depends(admin_user)):
    """清理没下完的本地文件：GGUF 的 .part、半截仓库目录和 Ollama 孤儿分片。"""
    reject_legacy_danger("models.cleanup.partials")
    cfg = load_config()
    freed = 0
    removed: list[str] = []
    skipped: list[str] = []
    rows = await fetch_all("SELECT * FROM models")
    for row in rows:
        key = row["key"]
        if llama.download_active(key):
            skipped.append(key)
            continue
        if (row.get("engine") or "") == "Ollama" or row.get("ollama_tag"):
            # Ollama 的分片在 platforms 目录，由 cleanup_orphan_partials 统一处理
            continue
        if int(row.get("installable", 1)):
            path = model_row_path(cfg, row)
            part = path.with_name(path.name + ".part")
            if len(part.name) > 5 and part.name.endswith(".part") and part.is_file():
                try:
                    freed += part.stat().st_size
                    part.unlink()
                    removed.append(path.name)
                except OSError:
                    continue
        else:
            st = hf_models.status(key)
            if st.get("running"):
                skipped.append(key)
                continue
            dest = Path(cfg["models_dir"]) / key
            if dest.is_dir() and not (dest / ".workbench-downloaded").exists():
                size = _dir_bytes(dest)
                if hf_models.remove(key).get("ok"):
                    freed += size
                    removed.append(key)
    ollama = platform_deploy.cleanup_orphan_partials()
    freed += int(ollama.get("bytes") or 0)
    await audit(user, "model.cleanup.partials", detail=f"{len(removed)} 个，{freed} bytes")
    msg = (f"已清理 {len(removed) + int(ollama.get('count') or 0)} 个半截文件，"
           f"释放 {_human_bytes(freed)}") if freed or removed else "没有需要清理的半截文件"
    if skipped:
        msg += f"；{len(skipped)} 个正在下载，先取消再清理"
    return {"ok": True, "bytes": freed, "count": len(removed) + int(ollama.get("count") or 0),
            "removed": removed, "skipped": skipped, "msg": msg}


@router.post("/default")
async def set_default(body: DefaultBody, user: dict = Depends(admin_user)):
    """把已就绪模型设为默认：用户端新会话/API Key 会优先用它。"""
    cfg = load_config()
    row = await fetch_one("SELECT * FROM models WHERE key=?", (body.key,))
    platform_item = None
    if not row:
        platform_item = next((m for m in await platform_models.reachable(cfg)
                              if m["key"] == body.key), None)
    if row:
        ready = False
        if int(row.get("installable", 1)):
            path = model_row_path(cfg, row)
            expected = int(row.get("total_bytes") or 0)
            ready = path.exists() and (not expected or path.stat().st_size + 1024 >= expected)
        elif (row.get("engine") or "") == "Ollama" or row.get("ollama_tag"):
            tag = str(row.get("ollama_tag") or "")
            ready = bool(tag) and ollama_tags.tag_in(
                tag, ollama_tags.local_tags(platform_deploy.ollama_models_dir(cfg)))
        else:
            ready = hf_models.downloaded(cfg, body.key)
        if not ready:
            raise error(400, "这个模型还没下载完整，先下载后再设为默认", MODEL_DOWNLOAD_INCOMPLETE)
    elif not platform_item:
        raise error(404, "模型清单里没有这个模型", MODEL_NOT_FOUND)
    cfg["model"] = body.key
    save_config(cfg)
    await audit(user, "model.default", body.key)
    return {"ok": True, "default_model": body.key, "msg": f"已把 {body.key} 设为默认模型"}


class AddBody(BaseModel):
    key: str
    label: str
    family: str = "自定义"
    note: str = ""
    filename: str
    repo: str = ""
    total_bytes: int = 0
    fit: str = "unknown"


_CATALOG_CTX: dict = {"ts": 0.0, "data": {}}
_CATALOG_CTX_TTL = 25.0


async def _catalog_context(cfg: dict, local_enabled: bool, ollama_ep: str) -> dict:
    """模型页每 10 秒刷一次，平台探测 / 硬件画像 / 引擎包扫描不用每次都重来。

    只缓存探测结果；下载进度和库里的字段仍然每次实时查，进度不会滞后。
    """
    now = time.time()
    cached = _CATALOG_CTX["data"]
    if cached and now - float(_CATALOG_CTX["ts"]) <= _CATALOG_CTX_TTL:
        return cached
    status, prof, reach, ollama_probe, ollama_info = await asyncio.gather(
        llama.server.status(probe_external=local_enabled),
        executor.run_blocking(hardware.profile),
        platform_models.reachable(cfg, llama_status={"running": False, "healthy": False}),
        platforms._probe_external(ollama_ep, "/api/tags", timeout=2.5),
        executor.run_blocking(platform_deploy.detect, "ollama"),
    )
    # 复用同一份硬件画像，别再采一次 0.5 秒 CPU。
    engine_state = await executor.run_blocking(engines.status, prof)
    # Ollama 是另一套模型体系（registry tag + blobs），这里只把“同名模型在 Ollama 里叫什么”
    # 和“Ollama 现在能不能用”带给前端，真正的下载仍然走各自的引擎。
    disk_tags = ollama_tags.local_tags(platform_deploy.ollama_models_dir(cfg))
    data = {"status": status, "prof": prof, "reach": reach, "ollama_probe": ollama_probe,
            "ollama_info": ollama_info, "engine_state": engine_state, "disk_tags": disk_tags}
    _CATALOG_CTX.update(ts=now, data=data)
    return data


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")


class OnlineDownloadBody(BaseModel):
    source: str
    repo: str
    filename: str
    size_bytes: int = 0
    category: str = "text"
    label: str = ""
    note: str = ""
    homepage: str = ""


@router.get("/online-search")
async def online_search(q: str = "", source: str = "", limit: int = 12,
                        user: dict = Depends(current_user)):
    cfg = load_config()
    ollama_ep = platforms.endpoints(cfg).get("ollama", "")
    ctx = await _catalog_context(cfg, bool(cfg.get("local_enabled", True)), ollama_ep)
    sources = [s.strip() for s in source.split(",") if s.strip()] or ["modelscope", "huggingface"]
    res = await online_models.search(
        q, sources, min(max(int(limit), 1), 20), ctx["prof"], int(cfg.get("ctx", 8192)),
        True, str(cfg.get("hf_endpoint") or "https://hf-mirror.com"))
    return res


@router.post("/online-download")
async def online_download(body: OnlineDownloadBody, user: dict = Depends(admin_user)):
    if body.source not in ("modelscope", "huggingface"):
        raise error(400, "不认识的模型来源", MODEL_NO_DOWNLOAD_SOURCE)
    if not body.repo.strip() or not body.filename.strip():
        raise error(400, "缺少仓库或文件名", MODEL_NO_DOWNLOAD_SOURCE)
    cfg = load_config()
    key = f"online-{_slug(body.repo)}-{_slug(Path(body.filename).stem)}"[:120]
    row = await fetch_one("SELECT * FROM models WHERE key=?", (key,))
    if not row:
        dup = await fetch_one("SELECT * FROM models WHERE repo=? AND filename=?",
                              (body.repo.strip(), body.filename.strip()))
        if dup:
            key = dup["key"]
        else:
            owner = body.repo.split("/")[0] if "/" in body.repo else body.repo
            await execute(
                "INSERT INTO models(key,label,family,note,filename,total_bytes,repo,fit,sort,"
                "category,engine,homepage,installable,source_kind) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (key, body.label or body.repo, owner, body.note, body.filename,
                 int(body.size_bytes or 0), body.repo.strip(), "", 900,
                 body.category or "text", "llama.cpp", body.homepage, 1, body.source))
    path = model_file_path(cfg, body.filename)
    _disk_guard(path.parent, int(body.size_bytes or 0), f"{body.label or body.repo} 下载")
    res = await llama.download_model(key)
    if not res.get("ok"):
        raise error(400, res.get("msg", "下载失败"), MODEL_DOWNLOAD_FAILED)
    await audit(user, "model.online_download", key, body.repo)
    return res


class ImportScanBody(BaseModel):
    path: str = ""
    recursive: bool = True


class ImportEntry(BaseModel):
    path: str
    label: str = ""
    note: str = ""
    category: str = ""


class ImportBody(BaseModel):
    items: list[ImportEntry]


@router.post("/import-scan")
async def import_scan(body: ImportScanBody, user: dict = Depends(admin_user)):
    """扫描一个文件夹或单个 GGUF，列出可导入的文件。只读，不动任何文件。"""
    if not body.path.strip():
        raise error(400, "先填要扫描的路径", MODEL_NOT_FOUND)
    known_rows = await fetch_all("SELECT file_path FROM models WHERE file_path IS NOT NULL AND file_path<>''")
    known = {str(r["file_path"]) for r in known_rows}
    # 已经在模型目录里的同一文件也标成“已在清单”，免得导出一份重复行
    cfg = load_config()
    res = await asyncio.to_thread(model_import.scan, body.path, bool(body.recursive),
                                  model_import.MAX_SCAN_RESULTS, known)
    if not res.get("ok"):
        raise error(400, res.get("msg") or "扫描失败", MODEL_NOT_FOUND)
    for item in res.get("items") or []:
        item["in_models_dir"] = Path(item["path"]).parent == Path(
            cfg.get("models_dir") or "").resolve()
    return res


def _unique_key(base: str, taken: set[str]) -> str:
    key = base
    n = 2
    while key in taken:
        key = f"{base}-{n}"[:60]
        n += 1
    return key


@router.post("/import")
async def import_models(body: ImportBody, user: dict = Depends(admin_user)):
    """把外部 GGUF 登记进清单：不复制、不移动，只记绝对路径。"""
    if not body.items:
        raise error(400, "先选要导入的模型", MODEL_NOT_FOUND)
    cfg = load_config()
    rows = await fetch_all("SELECT key,file_path FROM models")
    taken = {str(r["key"]) for r in rows}
    imported: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for entry in body.items:
        try:
            path = model_import.normalize_path(entry.path)
        except ValueError as exc:
            skipped.append({"path": entry.path, "reason": str(exc)})
            continue
        if not path.is_file():
            skipped.append({"path": entry.path, "reason": "文件不存在"})
            continue
        info = await asyncio.to_thread(model_import.inspect_file, path)
        if not info["valid"]:
            skipped.append({"path": entry.path, "reason": info["reason"] or "不是可用的 GGUF"})
            continue
        abs_path = str(path)
        dup = await fetch_one("SELECT key FROM models WHERE file_path=?", (abs_path,))
        if dup:
            skipped.append({"path": entry.path, "reason": f"已经在清单里（{dup['key']}）"})
            continue
        label = (entry.label or info.get("label") or path.stem).strip()
        category = (entry.category or info.get("category") or "text").strip()
        if category not in ("text", "code", "vision"):
            category = "text"
        key = _unique_key(model_import.make_key(label, path), taken)
        taken.add(key)
        await execute(
            "INSERT INTO models(key,label,family,note,filename,total_bytes,repo,fit,sort,"
            "category,engine,homepage,installable,source_kind,file_path) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (key, label, "本地导入", entry.note or info.get("note") or "",
             path.name, int(info["size_bytes"]), "", "unknown", 95,
             category, "llama.cpp", "", 1, "import", abs_path))
        imported.append({"key": key, "label": label, "path": abs_path,
                         "bytes": int(info["size_bytes"]), "category": category,
                         "quant": info.get("quant") or ""})
    await audit(user, "model.import", f"{len(imported)} 个",
                "; ".join(x["path"] for x in imported)[:600])
    msg = f"已导入 {len(imported)} 个模型，文件仍留在原位置"
    if skipped:
        msg += f"；{len(skipped)} 个跳过"
    return {"ok": True, "imported": imported, "skipped": skipped, "msg": msg}


@router.get("")
async def catalog(user: dict = Depends(current_user)):
    cfg = load_config()
    local_enabled = bool(cfg.get("local_enabled", True))
    rows = await fetch_all("SELECT * FROM models ORDER BY sort, key")
    dl_rows = await fetch_all(
        "SELECT d.model_key, d.status, d.bytes, d.total, d.error, d.started_at "
        "FROM downloads d JOIN (SELECT model_key, MAX(id) AS mid FROM downloads GROUP BY model_key) x "
        "ON d.id = x.mid")
    dl_map = {r["model_key"]: r for r in dl_rows}
    # 这些探测彼此独立，全部并行；本机端口没起时也不会串行等超时
    ollama_ep = platforms.endpoints(cfg).get("ollama", "")
    ctx = await _catalog_context(cfg, local_enabled, ollama_ep)
    status, prof, reach, ollama_probe, ollama_info, engine_state, disk_tags = (
        ctx["status"], ctx["prof"], ctx["reach"], ctx["ollama_probe"],
        ctx["ollama_info"], ctx["engine_state"], ctx["disk_tags"])
    ollama_ids = sorted({
        *[str(m.get("key") or "") for m in reach if m.get("platform_key") == "ollama"],
        *[str(tag) for tag in (ollama_probe[1] or [])],
        *disk_tags,
    })
    ollama_ids = [tag for tag in ollama_ids if tag]
    ollama_healthy = bool(ollama_probe[0])
    items = []
    for r in rows:
        installable = bool(r.get("installable", 1))
        category = r.get("category") or "text"
        engine = r.get("engine") or "llama.cpp"
        is_ollama = str(engine).strip().lower() == "ollama"
        repo = model_repo(r["key"], r.get("repo") or "")
        o_tag = r.get("ollama_tag") or ollama_tags.tag_for(r["key"], r.get("alias") or "")
        o_pulled = bool(o_tag and ollama_tags.tag_in(o_tag, ollama_ids))
        o_state = platform_deploy.pull_state(o_tag) if o_tag else dict(platform_deploy.PULL_FIELDS)
        engine_info = None
        external_missing = False
        if installable:
            path = model_row_path(cfg, r)
            part = path.with_suffix(path.suffix + ".part")
            expected = int(r["total_bytes"] or 0)
            exists = path.exists()
            part_exists = part.exists()
            # 有 .part 就说明有一轮下载在跑（或刚中断）：进度必须以 .part 为准。
            # 旧的不完整 .gguf 只是历史残留，若拿它算进度，界面会永远停在旧百分比。
            if part_exists:
                size = part.stat().st_size
                complete, partial = False, True
            elif exists:
                size = path.stat().st_size
                complete = bool(not expected or size + 1024 >= expected)
                partial = not complete
            else:
                size, complete, partial = 0, False, False
            advice = hardware.advise(expected or size, prof, int(cfg.get("ctx", 8192)))
            dl = dl_map.get(r["key"]) or {}
            if llama.download_active(r["key"]):
                dl_state = "running"
            elif dl.get("status") == "running":
                dl_state = "interrupted"      # 记录停在 running 但进程里没任务：中断过，可继续
            elif dl.get("status") == "error" and not complete:
                dl_state = "error"
            elif complete:
                dl_state = "done"
            elif partial:
                dl_state = "interrupted"
            else:
                dl_state = "none"
            dl_total = expected or int(dl.get("total") or 0)
            dl_error = str(dl.get("error") or "")
            dl_started = float(dl.get("started_at") or 0)
            pct_val = min(100, round(size * 100 / expected, 1)) if expected else (100 if complete else 0)
            external_missing = bool((r.get("file_path") or "").strip()) and not exists
        else:
            engine_info = engines.describe(engine, engine_state)
            expected = 0
            if repo:
                hf = hf_models.status(r["key"])
                size = int(hf.get("bytes") or 0)
                complete = bool(hf.get("marker"))
                partial = bool(hf_models.partial(cfg, r["key"]))
                if hf.get("running"):
                    dl_state = "running"
                elif complete:
                    dl_state = "done"
                elif hf.get("error"):
                    dl_state = "error"
                elif partial:
                    dl_state = "interrupted"
                else:
                    dl_state = "none"
                dl_total = int(hf.get("total_bytes") or 0)
                dl_error = str(hf.get("error") or "")
                dl_started = float(hf.get("started_at") or 0)
                pct_val = min(100, round(float(hf.get("pct") or 0), 1))
            else:
                size, complete, partial = 0, False, False
                dl_state, dl_total, dl_error, dl_started, pct_val = "none", 0, "", 0.0, 0
            label = f"推荐 {engine_info['recommend']}" if engine_info["ready"] else "需先装引擎"
            advice = {"level": "good" if engine_info["ready"] else "warn",
                      "label": label, "text": engine_info["text"]}
        if is_ollama:
            # Ollama 条目以 registry tag 为准：拉没拉过看 /api/tags，不看 GGUF 文件
            ready = bool(ollama_healthy)
            engine_info = {"ready": ready, "recommend": "Ollama", "recommend_key": "ollama",
                           "package": "", "gpu": False,
                           "text": ("Ollama 正在运行，可以直接拉取" if ready
                                    else ("Ollama 已安装，先去「部署」页启动服务"
                                          if ollama_info.get("installed") else "先在「部署」页一键安装 Ollama"))}
            size, expected, pct_val = 0, 0, (100 if o_pulled else 0)
            complete, partial = o_pulled, False
            dl_state, dl_total, dl_error, dl_started = ("done" if o_pulled else "none"), 0, "", 0.0
            # 优先给出“本机能不能跑得动”的建议，再补一句 Ollama 的可用状态
            advice = hardware.advise(int(r["total_bytes"] or 0), prof, int(cfg.get("ctx", 8192)))
            advice["text"] = f"{advice['text']}；{engine_info['text']}"
            if not ready:
                advice["level"], advice["label"] = "warn", "Ollama 未就绪"
        guide = model_guides.guide_for(
            r["key"], category, r.get("note") or "", engine,
            expected or int(r["total_bytes"] or 0) or size,
            (engine_info or {}).get("recommend", "") if engine_info else "",
        )
        items.append({
            **r,
            "ollama_tag": o_tag,
            "ollama_ready": bool(ollama_healthy),
            "ollama_installed": bool(ollama_info.get("installed")),
            "ollama_pulled": o_pulled,
            "ollama_state": o_state,
            "ollama_partial": int(o_state.get("partial_bytes") or 0),
            # 本地 GGUF 已经下载，就不再引导拉一份 Ollama 副本
            "ollama_satisfied": bool(o_tag and (o_pulled or (complete and not is_ollama))),
            "installable": installable,
            "category": category,
            "category_label": CATEGORY_LABELS.get(category, category),
            "vision": category == "vision",
            "modalities": ["text", "image"] if category == "vision" else ["text"],
            "engine": engine,
            "engine_repo": repo,
            "engine_ready": bool(engine_info and engine_info["ready"]),
            "engine_recommend": engine_info["recommend"] if engine_info else "",
            "engine_recommend_key": engine_info.get("recommend_key", "") if engine_info else "",
            "engine_package": engine_info.get("package", "") if engine_info else "",
            "engine_gpu": bool(engine_info and engine_info["gpu"]),
            "engine_text": engine_info["text"] if engine_info else "",
            "homepage": r.get("homepage") or "",
            "downloaded": complete,
            "partial": partial,
            "bytes": size,
            "pct": pct_val,
            # 导入的外部模型：文件在用户原来的盘上，移出清单也不会删它
            "imported": (r.get("source_kind") or "") == "import",
            "file_path": r.get("file_path") or "",
            "file_missing": external_missing,
            "download": {"state": dl_state, "pct": pct_val, "bytes": size,
                         "total": dl_total, "error": dl_error,
                         "started_at": dl_started, "cancelable": bool(installable)},
            "download_method": "gguf" if installable else ("ollama" if is_ollama else "repo"),
            "available": local_enabled,
            "loaded": bool(installable and local_enabled and str(status["model"] or "")
                           and str(status["model"]) in (r["key"], r.get("alias") or "")),
            "owned_by": "local",
            "download_url": model_url(repo, r["filename"]) if installable else "",
            "advice": advice,
            "pros": guide["pros"],
            "cons": guide["cons"],
        })
    for pool in await fetch_all(
            "SELECT name,note,enabled FROM cluster_pools ORDER BY enabled DESC, id"):
        pool_name = str(pool.get("name") or "").strip()
        pool_on = bool(int(pool.get("enabled") or 0))
        if not pool_name or any(m["key"] == pool_name for m in items):
            continue
        items.append({
            "key": pool_name,
            "alias": "", "label": f"算力池 · {pool_name}", "family": "多机算力池",
            "note": pool.get("note") or "多台机器上的同一个模型，按当前并发自动分配",
            "filename": "", "total_bytes": 0, "repo": "", "fit": "unknown", "sort": 900,
            "category": "text", "category_label": CATEGORY_LABELS["text"],
            "engine": "cluster", "installable": False, "homepage": "",
            "downloaded": True, "partial": False, "bytes": 0, "pct": 100,
            "available": pool_on, "enabled": pool_on, "loaded": True, "owned_by": "cluster", "download_url": "",
            # 停用的池照样列出来，但明确说是停用，别让它看起来能选
            "unavailable_reason": "" if pool_on else f"算力池「{pool_name}」已停用",
            "advice": ({"level": "good", "label": "算力池",
                        "text": "由控制台「算力」页统一调度；单次请求仍在一台机器上运行"}
                       if pool_on else
                       {"level": "warn", "label": "已停用",
                        "text": f"算力池「{pool_name}」已停用，到控制台「算力」页启用后才能用"}),
        })
    # 第三方供应商的模型也要进前台目录，否则用户在控制台加了供应商，
    # 聊天页模型下拉里却永远选不到，只能去 API 层手写模型名。
    # 已停用的供应商也列，但标成 available=false：用户能看见“它为什么不能用”，
    # 而不是模型凭空消失、下一条消息悄悄跑到本机模型上。
    for p in await fetch_all("SELECT * FROM providers ORDER BY enabled DESC, id"):
        provider_on = bool(int(p.get("enabled") or 0))
        for name in [x.strip() for x in (p["models"] or "").split(",") if x.strip()]:
            if any(m["key"] == name for m in items):
                continue
            category = _provider_category(name)
            is_vision = category == "vision"
            items.append({
                "key": name, "alias": "", "label": name, "family": p["name"],
                "note": p.get("note") or f"{p['name']} 第三方 API，按供应商计费",
                "filename": "", "total_bytes": 0, "repo": "", "fit": "api", "sort": 700 + int(p["id"]),
                "category": category, "category_label": CATEGORY_LABELS.get(category, category),
                "engine": "provider", "installable": False, "homepage": "",
                "engine_recommend": "第三方 API", "engine_recommend_key": "provider",
                "engine_ready": provider_on, "engine_package": "", "engine_gpu": False,
                "engine_text": ("云端接口已启用，不占本机显存" if provider_on
                                else f"供应商「{p['name']}」已停用"),
                "downloaded": True, "partial": False, "bytes": 0, "pct": 100,
                "available": provider_on, "enabled": provider_on, "loaded": True,
                "owned_by": "api",
                "download_method": "api",
                "vision": is_vision,
                "modalities": ["text", "image"] if is_vision else ["text"],
                "platform_key": "provider", "source_platform": p["name"],
                "download_url": "",
                "unavailable_reason": "" if provider_on else f"供应商「{p['name']}」已停用",
                "advice": ({"level": "good", "label": "第三方 API",
                            "text": f"走 {p['name']} 的云端接口，不占本机显存，按供应商价格计费"}
                           if provider_on else
                           {"level": "warn", "label": "供应商已停用",
                            "text": f"供应商「{p['name']}」已停用，到控制台「模型」页启用后才能用"}),
            })
    if local_enabled:
        for platform_model in await platform_models.reachable(cfg):
            if any(m["key"] == platform_model["key"] for m in items):
                continue
            items.append(platform_model)
    for m in items:
        m["platform_keys"] = _model_platform_keys(m)
        m["params_b"] = model_fit.params_b(m.get("key") or "", m.get("label") or "",
                                           m.get("filename") or "")
        m["spec"] = _model_spec(m, int(cfg.get("ctx") or 8192))
        m["light"] = bool(m["params_b"] and m["params_b"] <= model_fit.LIGHT_MAX_B)
        if m["light"]:
            m["light_warning"] = "轻量测试模型：只适合短问答，写报告/做 PPT 等任务会自动切到更强的默认模型"
        if not m.get("pros") or not m.get("cons"):
            g = model_guides.guide_for(
                m.get("key") or "", m.get("category") or "text", m.get("note") or "",
                m.get("engine") or "", int(m.get("total_bytes") or m.get("bytes") or 0),
                m.get("engine_recommend") or "",
            )
            m["pros"], m["cons"] = g["pros"], g["cons"]
    visible = await access.filter_catalog(items, user)
    platform_counts: dict[str, int] = {}
    for m in visible:
        if m.get("available") is False:
            continue        # 停用的供应商/算力池不进“按平台筛选”的计数，免得看起来能用
        for k in (m.get("platform_keys") or ["other"]):
            platform_counts[k] = platform_counts.get(k, 0) + 1
    platform_filters = [{"key": "all", "label": "全部平台", "count": len(visible)}]
    for key in MODEL_PLATFORM_ORDER:
        if platform_counts.get(key):
            platform_filters.append({
                "key": key, "label": MODEL_PLATFORM_LABELS[key],
                "count": platform_counts[key],
            })
    recommended_platform = platforms.DEFAULT_SELECTED[0]
    tasks = []
    for m in visible:
        dl = m.get("download") or {}
        if dl.get("state") in ("running", "interrupted") and not m.get("downloaded"):
            tasks.append({
                "key": m["key"], "label": m.get("label") or m["key"],
                "kind": "gguf" if m.get("download_method") == "gguf" else "repo",
                "cancelable": bool(dl.get("cancelable")),
                "state": dl.get("state"), "pct": dl.get("pct") or 0,
                "bytes": dl.get("bytes") or 0, "total": dl.get("total") or 0,
                "error": dl.get("error") or "",
            })
        ost = m.get("ollama_state") or {}
        if ost.get("running"):
            tasks.append({
                "key": m["key"], "label": m.get("label") or m["key"],
                "kind": "ollama", "tag": m.get("ollama_tag") or "",
                "cancelable": True, "state": "running", "pct": ost.get("pct") or 0,
                "bytes": ost.get("bytes") or 0, "total": ost.get("total") or 0,
                "error": "",
            })
    payload = {
        "items": visible, "server": status,
        "models_dir": cfg["models_dir"], "local_enabled": local_enabled,
        "default_model": str(cfg.get("model") or ""),
        "storage": _storage_stats(cfg, visible),
        "tasks": tasks,
        "platform_filters": platform_filters,
        "recommended_platform": recommended_platform,
        # Ollama 是否可用跟着模型列表一起返回，模型页不用先切到「部署」页才有数据
        "ollama": {
            "installed": bool(ollama_info.get("installed")),
            "managed": bool(ollama_info.get("managed")),
            "path": ollama_info.get("path") or "",
            "models_path": ollama_info.get("models_path") or "",
            "running": bool(ollama_healthy),
            "pulled": ollama_ids,
            "pull": platform_deploy.pull_state(),
            "partial": platform_deploy.partial_state(),
            "orphan": platform_deploy.cleanup_orphan_partials(dry_run=True),
        },
        "hardware": {
            "cpu": prof["cpu"], "cores": prof["cores"],
            "ram_total_gb": prof["ram_total_gb"], "ram_free_gb": prof["ram_free_gb"],
            "gpus": prof["gpus"], "llama_installed": prof["llama"]["installed"],
        },
        "engines": {
            "installed": engine_state["installed"],
            "gpu": engine_state["gpu"], "gpu_names": engine_state["gpu_names"],
        },
        "engine_catalog": [
            {**item, "progress": engine_install.status(item["key"])}
            for item in engines.catalog(engine_state)
        ],
        "recommendation": _recommendation(visible, prof),
    }
    # 70 多个模型的嵌套结构交给 FastAPI 的 jsonable_encoder 太重（实测占这个接口一半 CPU），
    # 直接用 C 实现的 json.dumps 序列化。
    return Response(content=json.dumps(payload, ensure_ascii=False, default=str),
                    media_type="application/json")


@router.post("/refresh")
async def refresh_catalog(user: dict = Depends(admin_user)):
    """补回内置清单缺失项，并发现模型目录里尚未登记的新 GGUF；已有模型不覆盖。"""
    rows = await fetch_all("SELECT key,filename FROM models")
    existing = {r["key"] for r in rows}
    existing_files = {Path(r["filename"]).name.lower() for r in rows if r.get("filename")}
    missing = []
    for m in [*MODEL_SEED, *MODEL_CATALOG_EXTRAS, *OLLAMA_MODEL_CATALOG]:
        if m["key"] in existing:
            continue
        existing.add(m["key"])
        missing.append((
            m["key"], m.get("alias", ""), m["label"], m["family"], m["note"],
            m.get("filename", ""), int(m.get("total_bytes", 0)), m.get("repo", ""),
            m.get("fit", "unknown"), int(m.get("sort", 0)),
            m.get("category", "text"), m.get("engine", "llama.cpp"),
            m.get("homepage", ""), int(m.get("installable", 1)),
        ))

    discovered = 0
    cfg = load_config()
    models_dir = Path(cfg["models_dir"])
    if models_dir.is_dir():
        for path in sorted(models_dir.glob("*.gguf")):
            name = path.name
            if name.lower() in existing_files:
                continue
            key = path.stem.lower()[:40]
            if key in existing:
                continue
            existing.add(key)
            existing_files.add(name.lower())
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
            missing.append((key, "", path.stem, "本地文件", "从模型目录自动发现", name,
                            size, "", "unknown", 99, "text", "llama.cpp", "", 1))
            discovered += 1

    if missing:
        await executemany(
            "INSERT OR IGNORE INTO models(key,alias,label,family,note,filename,total_bytes,repo,fit,sort,"
            "category,engine,homepage,installable) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            missing,
        )
    total = (await fetch_one("SELECT COUNT(*) c FROM models"))["c"]
    detail = f"补充 {len(missing)} 个，目录发现 {discovered} 个"
    await audit(user, "model.catalog.refresh", detail=detail)
    msg = f"已补充 {len(missing)} 个缺失模型" if missing else "模型清单已是最新"
    if discovered:
        msg += f"，其中 {discovered} 个来自模型目录"
    return {"ok": True, "added": len(missing), "discovered": discovered,
            "total": total, "msg": msg}


@router.post("/{key}/download")
async def download(key: str, user: dict = Depends(admin_user)):
    row = await fetch_one("SELECT * FROM models WHERE key=?", (key,))
    if not row:
        raise error(404, "模型不存在", MODEL_NOT_FOUND)
    if (row.get("source_kind") or "") == "import":
        raise error(400, "这是导入的外部模型，不需要再下载；文件就在原来的盘上", MODEL_NO_DOWNLOAD_SOURCE)
    eng = str(row.get("engine") or "").lower()
    if not await media_center.enabled() and ("comfyui" in eng or "diffusers" in eng):
        raise error(409, "创作中心还没开：先把「工具」页顶部的创作中心打开，再下载视觉模型；"
                         "关着时不下载、不启动本地出图引擎", MEDIA_CENTER_DISABLED)
    cfg = load_config()
    if not int(row.get("installable", 1)):
        repo = model_repo(row["key"], row.get("repo") or "")
        if not repo:
            raise error(400, "这个模型还没有配置一键下载源，请点「查看项目」到项目页手动下载", MODEL_NO_DOWNLOAD_SOURCE)
        engine = row.get("engine") or ""
        state = engines.status()
        if not engines.ready_for(engine, state):
            rec = engines.recommend(engine, state)
            raise error(400, f"本机还没安装 {rec['name']}，下载按钮暂不可用。{rec['text']}", ENGINE_NOT_READY)
        res = hf_models.start(key, repo)
        if not res.get("ok"):
            if res.get("disk"):
                raise error(507, res.get("msg", "磁盘空间不够"), DISK_INSUFFICIENT)
            raise error(400, res.get("msg", "下载失败"), MODEL_DOWNLOAD_FAILED)
        await audit(user, "model.download.hf", key, repo)
        return res
    path = model_file_path(cfg, row.get("filename") or "")
    part = path.with_name(path.name + ".part")
    have = part.stat().st_size if part.exists() else 0
    expected = int(row.get("total_bytes") or 0)
    need = max(0, expected - have) if expected else 0
    _disk_guard(path.parent, need, f"{row.get('label') or key} 下载")
    res = await llama.download_model(key)
    if not res.get("ok"):
        raise error(400, res.get("msg", "下载失败"), MODEL_DOWNLOAD_FAILED)
    await audit(user, "model.download", key)
    return res


@router.post("/{key}/cancel")
async def cancel_download(key: str, user: dict = Depends(admin_user)):
    row = await fetch_one("SELECT * FROM models WHERE key=?", (key,))
    if not row:
        raise error(404, "模型不存在", MODEL_NOT_FOUND)
    if not int(row.get("installable", 1)):
        if (row.get("engine") or "") == "Ollama" or row.get("ollama_tag"):
            tag = row.get("ollama_tag") or ""
            res = await platform_deploy.cancel_pull(tag)
        else:
            raise error(400, "整仓库下载暂时不能中途取消，等它下完可一键清理", MODEL_CANCEL_NOT_SUPPORTED)
    else:
        res = await llama.cancel_download(key)
    await audit(user, "model.download.cancel", key, detail=str(res.get("msg", ""))[:300])
    return res


@router.post("/{key}/verify")
async def verify_model(key: str, user: dict = Depends(admin_user)):
    """核对已下载仓库与源站 revision 是否一致（镜像换版后的手动检查）。"""
    row = await fetch_one("SELECT * FROM models WHERE key=?", (key,))
    if not row:
        raise error(404, "模型不存在", MODEL_NOT_FOUND)
    repo = model_repo(row["key"], row.get("repo") or "")
    if not repo:
        raise error(400, "这个模型不是整仓库下载，没有 revision 可核对", MODEL_NO_DOWNLOAD_SOURCE)
    res = hf_models.verify(key, repo)
    await audit(user, "model.verify", key, detail=str(res.get("msg", ""))[:300])
    if not res.get("ok"):
        raise error(409, res.get("msg", "核对不通过"), MODEL_DOWNLOAD_INCOMPLETE)
    return res


@router.get("/{key}/progress")
async def progress(key: str, user: dict = Depends(current_user)):
    row = await fetch_one("SELECT installable FROM models WHERE key=?", (key,))
    if row and not int(row.get("installable", 1)):
        return hf_models.status(key)
    return await llama.download_progress(key)


def _refuse_if_busy(key: str, user: dict, force: bool, status: dict) -> None:
    """别人正在用本地模型回答时拒绝切换，返回 409 让前端选等待或强制。"""
    if force:
        return
    holders = model_usage.busy(str(user.get("username") or ""))
    if not holders:
        return
    raise HTTPException(409, detail={
        "code": "model_busy",
        "message": "有会话正在用本地模型回答，切换会中断它",
        "target": key,
        "running": str(status.get("model") or ""),
        "items": holders,
    })


@router.get("/in-use")
async def in_use(user: dict = Depends(current_user)):
    """当前本地模型被谁、被几个会话占用；前端切换前用它判断要不要等待。"""
    status = await llama.server.status()
    return {
        "running": str(status.get("model") or ""),
        "healthy": bool(status.get("healthy")),
        "busy": model_usage.busy(str(user.get("username") or "")),
    }


@router.post("/select")
async def select(body: SelectBody, user: dict = Depends(current_user)):
    """用户选择模型时按需切换到该模型；只允许本人可用且已下载完整的模型。"""
    if not await access.can_use(user, body.key):
        raise error(403, "该模型未对当前用户开放", MODEL_NOT_ALLOWED)
    cfg = load_config()
    if not bool(cfg.get("local_enabled", True)):
        raise error(400, "本地部署已关闭", LOCAL_DEPLOY_DISABLED)
    platform_model = next((m for m in await platform_models.reachable(cfg)
                           if m["key"] == body.key), None)
    if platform_model:
        return {"ok": True, "msg": f"已切换到 {platform_model['source_platform']} 模型",
                "status": {"model": body.key, "healthy": True, "running": True}}
    row = await fetch_one("SELECT * FROM models WHERE key=?", (body.key,))
    if not row:
        raise error(404, "模型不存在", MODEL_NOT_FOUND)
    if not int(row.get("installable", 1)):
        raise error(400, "该模型需要独立引擎，不能在当前工作台切换", MODEL_STANDALONE_ENGINE)
    path = model_row_path(cfg, row)
    expected = int(row["total_bytes"] or 0)
    if not path.exists():
        if (row.get("source_kind") or "") == "import":
            raise error(400, f"导入的文件找不到了：{path}。移动硬盘没插或盘符变了？请重新导入。",
                        MODEL_NOT_DOWNLOADED)
        raise error(400, "模型尚未下载", MODEL_NOT_DOWNLOADED)
    if expected and path.stat().st_size + 1024 < expected:
        raise error(400, "模型尚未下载完整", MODEL_DOWNLOAD_INCOMPLETE)
    status = await llama.server.status()
    if status.get("healthy") and status.get("model") in (body.key, row.get("alias") or ""):
        return {"ok": True, "msg": "模型已加载", "status": status}
    _refuse_if_busy(body.key, user, body.force, status)
    ok, msg = await llama.server.start(body.key)
    await audit(user, "model.select" if ok else "model.select.fail", body.key, msg,
                "ok" if ok else "fail")
    if ok:
        _invalidate_deploy_cache()
    if not ok:
        raise error(400, msg, MODEL_START_FAILED)
    return {"ok": True, "msg": msg, "status": await llama.server.status()}


@router.post("/load")
async def load(body: LoadBody, user: dict = Depends(admin_user)):
    row = await fetch_one("SELECT * FROM models WHERE key=?", (body.key,))
    if not row:
        raise error(404, "模型不存在", MODEL_NOT_FOUND)
    if not int(row.get("installable", 1)):
        raise error(400, f"该模型需要独立引擎（{row.get('engine') or '未接入'}），当前不能由 llama.cpp 加载", MODEL_STANDALONE_ENGINE)
    status = await llama.server.status()
    if status.get("healthy") and status.get("model") in (body.key, row.get("alias") or ""):
        return {"ok": True, "msg": "模型已加载", "status": status}
    _refuse_if_busy(body.key, user, body.force, status)
    ok, msg = await llama.server.start(body.key)
    await audit(user, "model.load" if ok else "model.load.fail", body.key, msg, "ok" if ok else "fail")
    if ok:
        _invalidate_deploy_cache()
    if not ok:
        raise error(400, msg, MODEL_START_FAILED)
    return {"ok": True, "msg": msg, "status": await llama.server.status()}


@router.post("/unload")
async def unload(force: bool = False, user: dict = Depends(admin_user)):
    holders = model_usage.busy("")
    if holders and not force:
        raise HTTPException(409, detail={
            "code": "model_busy",
            "message": "有会话正在用本地模型回答，卸载会中断它",
            "running": holders[0]["model"],
            "items": holders,
        })
    await llama.server.stop()
    _invalidate_deploy_cache()
    cfg = load_config()
    cfg["local_enabled"] = False
    save_config(cfg)
    await audit(user, "model.unload", detail="关闭本地部署并停止模型服务")
    return {"ok": True}


@router.post("/upload")
async def upload(file: UploadFile = File(...), user: dict = Depends(admin_user)):
    name = Path(file.filename or "").name
    if not name.lower().endswith(".gguf"):
        raise error(400, "只支持 .gguf 文件", MODEL_TYPE_UNSUPPORTED)
    if file.size and file.size > MAX_MODEL_BYTES:
        raise error(413, f"模型文件超过上限 {MAX_MODEL_BYTES // 1024 ** 3}GB", MODEL_FILE_TOO_LARGE)
    cfg = load_config()
    dest = model_file_path(cfg, name)
    dest.parent.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(dest.parent).free
    if free < MIN_DISK_FREE:
        raise error(507, "磁盘剩余空间不足 512MB，无法上传", DISK_INSUFFICIENT)
    if file.size and free < int(file.size) + MIN_DISK_FREE:
        raise error(507, f"磁盘空间不够：这个文件 {_human_bytes(file.size)}，" f"当前只剩 {_human_bytes(free)}", DISK_INSUFFICIENT)
    tmp = dest.with_name(dest.name + ".part")
    size = 0
    try:
        with open(tmp, "wb") as out:
            while chunk := await file.read(1024 * 512):
                size += len(chunk)
                if size > MAX_MODEL_BYTES:
                    raise error(413, f"模型文件超过上限 {MAX_MODEL_BYTES // 1024 ** 3}GB", MODEL_FILE_TOO_LARGE)
                out.write(chunk)
        if shutil.disk_usage(dest.parent).free < MIN_DISK_FREE:
            raise error(507, "磁盘剩余空间不足 512MB", DISK_INSUFFICIENT)
        tmp.replace(dest)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    key = Path(name).stem.lower()[:40]
    exists = await fetch_one("SELECT key FROM models WHERE key=?", (key,))
    if not exists:
        await execute(
            "INSERT INTO models(key,label,family,note,filename,total_bytes,repo,fit,sort) VALUES(?,?,?,?,?,?,?,?,?)",
            (key, Path(name).stem, "上传", "本地上传的模型", name,
             size, "", "unknown", 99))
    await audit(user, "model.upload", name, f"{size} bytes")
    return {"ok": True, "key": key, "bytes": size}


async def _check_model_idle(key: str, row: dict, cfg: dict) -> None:
    """正在使用/正在下载时不允许删文件或移出清单。"""
    status = await llama.server.status()
    if status.get("healthy") and status.get("model") in (key, row.get("alias") or ""):
        raise error(409, "这个模型正在被本地引擎使用，先加载别的模型或卸载后再删除", MODEL_BUSY)
    if llama.download_active(key):
        raise error(409, "模型正在下载，先取消下载或等下载结束再删除", MODEL_DOWNLOAD_ACTIVE)
    if not int(row.get("installable", 1)):
        st = hf_models.status(key) if not ((row.get("engine") or "") == "Ollama" or row.get("ollama_tag")) else {}
        if st.get("running"):
            raise error(409, "模型正在下载，先取消下载或等下载结束再删除", MODEL_DOWNLOAD_ACTIVE)
        tag = str(row.get("ollama_tag") or "")
        if tag:
            pull = platform_deploy.pull_state(tag)
            if pull.get("running"):
                raise error(409, f"{tag} 正在拉取，先取消拉取再删除", MODEL_DOWNLOAD_ACTIVE)


async def _discard_copy(key: str, row: dict, cfg: dict) -> dict:
    """删除本地副本，但保留清单行；返回释放字节。

    导入的模型文件属于用户自己的目录，这里一律不动，只提示移出清单。
    """
    if (row.get("source_kind") or "") == "import":
        return {"ok": False, "bytes": 0,
                "msg": "这是导入的外部模型，程序不会删你原盘上的文件；不需要时点「移出清单」即可"}
    if int(row.get("installable", 1)):
        path = model_row_path(cfg, row)
        if not row.get("filename"):
            return {"ok": False, "msg": "这个模型没有登记本地文件名"}
        part = path.with_name(path.name + ".part")
        freed = 0
        if path.is_file():
            freed += path.stat().st_size
        if part.exists():
            freed += part.stat().st_size
        if not path.exists() and not part.exists():
            return {"ok": True, "bytes": 0, "msg": "本地已经没有这个模型文件"}
        try:
            path.unlink(missing_ok=True)
            part.unlink(missing_ok=True)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "msg": f"删除模型文件失败：{exc}"}
        return {"ok": True, "bytes": freed, "msg": f"已删除本地模型文件，释放 {_human_bytes(freed)}"}
    if (row.get("engine") or "") == "Ollama" or row.get("ollama_tag"):
        tag = str(row.get("ollama_tag") or "")
        if not tag:
            return {"ok": False, "msg": "这个 Ollama 模型没有登记 tag"}
        return await platform_deploy.ollama_delete(tag)
    return hf_models.remove(key)


@router.post("/{key}/discard")
async def discard_model(key: str, user: dict = Depends(admin_user)):
    """只删本地副本（GGUF / 仓库目录 / Ollama tag），模型清单行保留，可重新下载。"""
    reject_legacy_danger("admin.model.discard")
    row = await fetch_one("SELECT * FROM models WHERE key=?", (key,))
    if not row:
        raise error(404, "模型不存在", MODEL_NOT_FOUND)
    cfg = load_config()
    await _check_model_idle(key, row, cfg)
    res = await _discard_copy(key, row, cfg)
    if not res.get("ok"):
        raise error(409, res.get("msg") or "删除失败", MODEL_REMOVE_FAILED)
    await audit(user, "model.discard", key, detail=str(res.get("msg") or "")[:300])
    return res


@router.delete("/{key}")
async def delete_model(key: str, remove_file: bool = False, user: dict = Depends(admin_user)):
    """移出模型清单。本地副本还在时拒绝，避免用户以为文件被删了。

    导入的外部模型例外：移出清单永远不碰原文件，所以不需要先删副本。
    """
    reject_legacy_danger("admin.model.delete")
    row = await fetch_one("SELECT * FROM models WHERE key=?", (key,))
    if not row:
        raise error(404, "模型不存在", MODEL_NOT_FOUND)
    cfg = load_config()
    await _check_model_idle(key, row, cfg)
    if remove_file:
        res = await _discard_copy(key, row, cfg)
        if not res.get("ok"):
            raise error(409, res.get("msg") or "删除本地副本失败", MODEL_REMOVE_FAILED)
    imported = (row.get("source_kind") or "") == "import"
    present = False
    if imported:
        present = False  # 外部文件不属于本程序管理，移出清单不算“还有副本”
    elif int(row.get("installable", 1)):
        path = model_row_path(cfg, row)
        part = path.with_name(path.name + ".part")
        present = bool(row.get("filename")) and (path.exists() or part.exists())
    elif (row.get("engine") or "") == "Ollama" or row.get("ollama_tag"):
        tag = str(row.get("ollama_tag") or "")
        present = bool(tag) and ollama_tags.tag_in(
            tag, ollama_tags.local_tags(platform_deploy.ollama_models_dir(cfg)))
    else:
        present = hf_models.downloaded(cfg, key)
    if present and not remove_file:
        raise error(409, "本地副本还在，先点「删除副本」再移出清单，或删除时勾选同时删本地文件", MODEL_COPY_PRESENT)
    await execute("DELETE FROM models WHERE key=?", (key,))
    await audit(user, "model.delete", key, f"remove_file={remove_file}")
    return {"ok": True}


@router.patch("/{key}")
async def edit_model(key: str, body: AddBody, user: dict = Depends(admin_user)):
    row = await fetch_one("SELECT key FROM models WHERE key=?", (key,))
    if not row:
        raise error(404, "模型不存在", MODEL_NOT_FOUND)
    await execute(
        "UPDATE models SET label=?,family=?,note=?,filename=?,repo=?,total_bytes=?,fit=? WHERE key=?",
        (body.label, body.family, body.note, body.filename, body.repo, body.total_bytes, body.fit, key))
    return {"ok": True}


