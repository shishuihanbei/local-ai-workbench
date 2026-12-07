"""在线模型搜索：魔搭 ModelScope 与 Hugging Face 镜像。

只做只读检索 + 本机适配评估；真正下载仍走现有分段下载器。
适配口径复用 ``hardware.advise``（内存 / 显存 / 估算出字速度）和
``model_guides.guide_for``（按类别给优缺点兜底），不另起一套判断。

注意：外部站点可能限流或返回残缺数据，任何一个源失败都不影响另一个源；
解析失败的条目被跳过，不抛到接口层。
"""
from __future__ import annotations

import asyncio
import re
from typing import Any, Callable
from urllib.parse import quote

import httpx

from .. import model_guides
from . import hardware

MS_LIST = "https://modelscope.cn/openapi/v1/models"
MS_FILES = "https://modelscope.cn/api/v1/models/{repo}/repo/files"
HF_API_PATH = "/api/models"

# 分片 GGUF（如 xxx-q4_k_m-00001-of-00002.gguf）单文件跑不起来，直接排除。
_SPLIT_RE = re.compile(r"-\d{5}-of-\d+", re.IGNORECASE)

# 单体 GGUF 的量化优先级；靠前的优先选。
_QUANT_PREF = (
    "q4_k_m", "q4_0", "q5_k_m", "q5_0", "q6_k", "q8_0",
    "q3_k_m", "q3_k_l", "q2_k", "iq4", "iq3", "iq2", "fp16",
)

# 只有这些类别能交给本机 llama.cpp 直接跑；其余需要独立引擎，先只展示不提供一键下载。
_LOCAL_CATEGORIES = ("text", "code")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


# --------------------------------------------------------------------------- 纯解析

def _is_split(filename: str) -> bool:
    return bool(_SPLIT_RE.search(filename or ""))


def pick_gguf(files: list[dict[str, Any]]) -> tuple[str, int]:
    """从仓库文件列表里挑一个可单文件运行的 GGUF。

    ``files`` 元素兼容两种字段名：HF 的 ``path/size``，魔搭的 ``Path/Size``。
    返回 (文件名, 字节数)；没有合适单体文件时返回 ("", 0)。
    """
    cands: list[tuple[int, str, int]] = []
    for f in files or []:
        path = str(f.get("path") or f.get("Path") or "")
        if not path.lower().endswith(".gguf") or _is_split(path):
            continue
        size = int(f.get("size") or f.get("Size") or 0)
        low = path.lower()
        score = next((i for i, q in enumerate(_QUANT_PREF) if q in low), len(_QUANT_PREF))
        cands.append((score, path, size))
    if not cands:
        return "", 0
    # 同量化档位内体积大者优先（通常是量化更足的那份）。
    cands.sort(key=lambda x: (x[0], -x[2]))
    _, path, size = cands[0]
    return path, size


def classify_category(tasks: list[str], tags: list[str], name: str) -> str:
    """按任务 / 标签 / 仓库名粗分用途类别；和本地清单的分类口径保持一致。"""
    blob = " ".join([str(name or ""), " ".join(str(t or "") for t in (tags or [])),
                      " ".join(str(t or "") for t in (tasks or []))]).lower()
    if "coder" in blob or "codeqwen" in blob or "code" in [t.lower() for t in (tasks or [])]:
        return "code"
    if any(w in blob for w in ("vl", "vision", "image-text-to-text", "multimodal", "llava",
                               "minicpm", "internvl", "pixtral", "qwen2.5-vl", "moondream",
                               "gemma-3", "gemma3")):
        return "vision"
    if any(w in blob for w in ("whisper", "funasr", "sensevoice", "cosyvoice", "tts",
                               "fish-speech", "kokoro", "f5-tts", "f5tts", "audio",
                               "speech", "voice")):
        return "audio"
    if any(w in blob for w in ("text-to-image", "stable-diffusion", "flux", "kolors",
                               "hunyuandit", "playground", "diffusers", "sdxl", "sd1.5")):
        return "image"
    if any(w in blob for w in ("text-to-video", "image-to-video", "wan", "cogvideox",
                               "ltx", "mochi", "hunyuanvideo", "video")):
        return "video"
    if "rerank" in blob or "reranker" in blob:
        return "rerank"
    if any(w in blob for w in ("embed", "bge", "jina-emb", "e5", "feature-extraction")):
        return "embedding"
    return "text"


def assess(item: dict[str, Any], prof: dict[str, Any], ctx: int,
           engine_ready: bool = True) -> dict[str, Any]:
    """给一条在线候选补本机适配建议、优缺点和可下载结论。"""
    size = int(item.get("size_bytes") or 0)
    category = str(item.get("category") or "text")
    advice = hardware.advise(size, prof, int(ctx or 8192))
    guide = model_guides.guide_for("", category, str(item.get("note") or ""),
                                   "llama.cpp", size, "llama.cpp")

    reasons: list[str] = []
    if not item.get("filename"):
        reasons.append("仓库里没找到可单文件运行的 GGUF")
    if item.get("gated"):
        reasons.append("这是 gated 模型，需要授权和令牌")
    if category not in _LOCAL_CATEGORIES:
        reasons.append("这类模型需要独立引擎，不能用 llama.cpp 直接跑")
    if not engine_ready:
        reasons.append("本机 llama.cpp 运行环境未就绪")

    downloadable = not reasons
    out = dict(item)
    out["advice"] = advice
    out["pros"] = guide["pros"]
    out["cons"] = guide["cons"]
    out["downloadable"] = downloadable
    out["reason_items"] = reasons
    out["reason"] = "；".join(reasons)
    out["engine"] = "llama.cpp" if category in _LOCAL_CATEGORIES else _engine_for(category)
    return out


def _engine_for(category: str) -> str:
    return {
        "vision": "Transformers", "image": "Diffusers", "video": "Diffusers",
        "audio": "FunASR / TTS", "embedding": "SentenceTransformers",
        "rerank": "SentenceTransformers",
    }.get(category, "Transformers")


# --------------------------------------------------------------------------- 外部请求

async def _get_json(client: httpx.AsyncClient, url: str, params: dict[str, Any] | None,
                    timeout: float) -> Any:
    resp = await client.get(url, params=params, timeout=timeout,
                            headers={"User-Agent": UA, "Accept": "application/json"})
    resp.raise_for_status()
    return resp.json()


async def _search_modelscope(client: httpx.AsyncClient, query: str, limit: int) -> list[dict[str, Any]]:
    data = await _get_json(client, MS_LIST, {
        "search": query, "page_number": 1, "page_size": min(limit * 2, 30)}, 20.0)
    rows = ((data or {}).get("data") or {}).get("models") or []
    out: list[dict[str, Any]] = []
    for r in rows:
        repo = str(r.get("id") or "")
        if "/" not in repo:
            continue
        tasks = [str(t) for t in (r.get("tasks") or [])]
        tags = [str(t) for t in (r.get("tags") or [])]
        name = str(r.get("display_name") or repo.split("/")[-1])
        out.append({
            "source": "modelscope",
            "repo": repo,
            "label": name,
            "note": str(r.get("description") or ""),
            "category": classify_category(tasks, tags, name),
            "tasks": tasks,
            "tags": tags,
            "downloads": int(r.get("downloads") or 0),
            "likes": int(r.get("likes") or 0),
            "license": str(r.get("license") or ""),
            "gated": bool(r.get("gated") or r.get("private")),
            "params": int(r.get("params") or 0),
            "homepage": f"https://modelscope.cn/models/{repo}",
            "filename": "",
            "size_bytes": int(r.get("file_size") or 0),
        })
    return out


async def _search_hf(client: httpx.AsyncClient, query: str, limit: int,
                     endpoint: str) -> list[dict[str, Any]]:
    base = endpoint.rstrip("/")
    rows = await _get_json(client, f"{base}{HF_API_PATH}", {
        "search": query, "limit": min(limit * 2, 30), "filter": "gguf"}, 20.0)
    out: list[dict[str, Any]] = []
    for r in rows or []:
        repo = str(r.get("id") or "")
        if "/" not in repo:
            continue
        tags = [str(t) for t in (r.get("tags") or [])]
        name = repo.split("/")[-1]
        lic = r.get("license")
        license_name = lic.get("name") if isinstance(lic, dict) else str(lic or "")
        out.append({
            "source": "huggingface",
            "repo": repo,
            "label": name,
            "note": "",
            "category": classify_category([], tags, name),
            "tasks": [],
            "tags": tags,
            "downloads": int(r.get("downloads") or 0),
            "likes": int(r.get("likes") or 0),
            "license": license_name,
            "gated": bool(r.get("gated")),
            "params": 0,
            "homepage": f"{base}/{repo}",
            "filename": "",
            "size_bytes": 0,
        })
    return out


async def _enrich_files(client: httpx.AsyncClient, item: dict[str, Any],
                       sem: asyncio.Semaphore) -> dict[str, Any]:
    async with sem:
        try:
            if item["source"] == "modelscope":
                data = await _get_json(client, MS_FILES.format(repo=quote(item["repo"], safe="/")),
                                       {"Revision": "master", "Root": ""}, 15.0)
                files = (data or {}).get("Data", {}).get("Files") or []
            else:
                data = await _get_json(client,
                                       f"{item['homepage']}/tree/main", None, 15.0)
                files = data or []
            filename, size = pick_gguf(files)
            item["filename"] = filename
            if size:
                item["size_bytes"] = size
        except Exception:
            # 列文件失败就保留条目，但标成不可下载，别让整个搜索崩掉。
            item["filename"] = ""
        return item


async def search(query: str, sources: list[str], limit: int, prof: dict[str, Any],
                 ctx: int, engine_ready: bool, hf_endpoint: str,
                 client_factory: Callable[[], httpx.AsyncClient] | None = None) -> dict[str, Any]:
    """检索两个源并完成适配评估。

    ``client_factory`` 便于测试注入假客户端；生产用默认的 httpx.AsyncClient。
    """
    q = str(query or "").strip()
    if not q:
        return {"items": [], "query": "", "errors": []}
    sources = [s for s in sources if s in ("modelscope", "huggingface")] or ["modelscope", "huggingface"]
    errors: list[str] = []

    factory = client_factory or (lambda: httpx.AsyncClient(follow_redirects=True))
    async with factory() as client:
        coros = []
        if "modelscope" in sources:
            coros.append(("modelscope", _search_modelscope(client, q, limit)))
        if "huggingface" in sources:
            coros.append(("huggingface", _search_hf(client, q, limit, hf_endpoint)))
        raw: list[dict[str, Any]] = []
        for name, coro in coros:
            try:
                raw.extend(await coro)
            except Exception as exc:  # noqa: BLE001 — 单源失败不拖垮另一个源
                errors.append(f"{name}: {type(exc).__name__}")

        seen: set[str] = set()
        deduped: list[dict[str, Any]] = []
        for item in raw:
            key = item["repo"].lower()
            if key in seen:
                continue
            seen.add(key)
            deduped.append(item)

        sem = asyncio.Semaphore(4)
        enriched = await asyncio.gather(*[_enrich_files(client, it, sem) for it in deduped])

    items = [assess(it, prof, ctx, engine_ready) for it in enriched]
    # 可下载的排前面；同档按下载量排序。
    level_rank = {"good": 0, "ok": 1, "warn": 2, "bad": 3, "unknown": 4}
    items.sort(key=lambda it: (not it["downloadable"],
                               level_rank.get(it["advice"].get("level"), 5),
                               -int(it.get("downloads") or 0)))
    return {"items": items[:limit], "query": q, "errors": errors}
