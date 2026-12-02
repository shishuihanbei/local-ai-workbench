"""统一媒体结果层：图片 / 视频 / 音频 / 文件走同一套结构。

设计要点：
- 生成结果一律落到本机 `data/media`，返回站内地址 `/api/media/file/<name>`，
  外链过期不会变成红叉；
- 对外只暴露一个结构 `item(...)`，前端按 `type` 决定用哪个播放器；
- 素材库 `media_assets` 独立于 `generated_files`（后者带自动过期，用来放临时产物）。

任何 provider（OpenAI 兼容 / ComfyUI / 自定义 HTTP）只要最后产出 `item(...)`，
前端就能渲染，不需要为每家单独写一套。
"""
from __future__ import annotations

import hashlib
import mimetypes
import re
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

from ..config import MEDIA_DIR

# 媒体类型白名单：多一个类型就要多一个前端播放器，所以宁可先窄。
KINDS = ("image", "video", "audio", "file")

MIME_KIND = {
    "image": ("image/",),
    "video": ("video/",),
    "audio": ("audio/",),
}

EXT_KIND = {
    ".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image",
    ".gif": "image", ".bmp": "image", ".avif": "image",
    ".mp4": "video", ".webm": "video", ".mov": "video", ".mkv": "video", ".m4v": "video",
    ".mp3": "audio", ".wav": "audio", ".m4a": "audio", ".ogg": "audio", ".flac": "audio",
}

DEFAULT_MIME = {
    "image": "image/png",
    "video": "video/mp4",
    "audio": "audio/mpeg",
    "file": "application/octet-stream",
}

DEFAULT_EXT = {"image": ".png", "video": ".mp4", "audio": ".mp3", "file": ".bin"}

# 单个远程媒体下载上限：视频比图片大得多，但仍要有硬闸，避免被灌爆磁盘。
MAX_BYTES = {
    "image": 12 * 1024 * 1024,
    "video": 512 * 1024 * 1024,
    "audio": 64 * 1024 * 1024,
    "file": 256 * 1024 * 1024,
}

URL_PREFIX = "/api/media/file/"


def kind_of(mime: str = "", name: str = "", fallback: str = "file") -> str:
    """按 mime 再按扩展名推断媒体类型；都认不出来就当文件。"""
    base = (mime or "").split(";", 1)[0].strip().lower()
    for kind, prefixes in MIME_KIND.items():
        if any(base.startswith(p) for p in prefixes):
            return kind
    ext = Path(str(name or "").split("?", 1)[0]).suffix.lower()
    return EXT_KIND.get(ext, fallback)


def item(kind: str, url: str, *, name: str = "", mime: str = "", size: int = 0,
         duration: float = 0.0, preview: str = "", asset_id: int = 0,
         meta: dict[str, Any] | None = None) -> dict[str, Any]:
    """统一媒体条目。前端只认这几个字段，缺的补默认值。"""
    kind = kind if kind in KINDS else "file"
    item_name = name or Path(str(url or "").split("?", 1)[0]).name or kind
    return {
        "type": kind,
        "url": url or "",
        "name": item_name,
        "mime": mime or DEFAULT_MIME.get(kind, ""),
        "size": int(size or 0),
        "duration": round(float(duration or 0), 2),
        "preview": preview or "",
        "asset_id": int(asset_id or 0),
        "meta": dict(meta or {}),
    }


def safe_name(raw: str) -> str:
    """文件名只留安全字符，防目录穿越。"""
    text = re.sub(r"[^0-9A-Za-z._\-\u4e00-\u9fff]", "_", str(raw or "")).strip("._")
    return text[:120] or "media"


def stored_name(raw: bytes, hint: str, kind: str) -> str:
    digest = hashlib.sha1(raw + str(time.time()).encode()).hexdigest()[:20]
    ext = Path(str(hint or "").split("?", 1)[0]).suffix.lower()
    if ext not in EXT_KIND:
        ext = DEFAULT_EXT.get(kind, ".bin")
    return f"{digest}{ext}"


def save_bytes(raw: bytes, *, hint: str = "", kind: str = "") -> dict[str, Any]:
    """把二进制落盘并返回可访问条目；大小仍按类型闸。"""
    if not raw:
        raise ValueError("内容为空")
    kind = kind or kind_of("", hint)
    limit = MAX_BYTES.get(kind, MAX_BYTES["file"])
    if len(raw) > limit:
        raise ValueError(f"{kind} 文件超过上限 {limit // (1024 * 1024)}MB")
    name = stored_name(raw, hint or DEFAULT_EXT.get(kind, ""), kind)
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    (MEDIA_DIR / name).write_bytes(raw)
    mime = mimetypes.guess_type(name)[0] or DEFAULT_MIME.get(kind, "")
    return item(kind, URL_PREFIX + name, name=Path(hint).name or name, mime=mime,
                size=len(raw), meta={"stored": name})


async def save_remote(client: httpx.AsyncClient, src: str, *, hint: str = "",
                      kind: str = "") -> dict[str, Any] | None:
    """把 http(s) 或 data: 的远程媒体抓到本机；失败返回 None，由调用方决定是否回退原地址。"""
    try:
        src = str(src or "").strip()
        if src.startswith("data:"):
            header, _, data = src.partition(",")
            if "base64" not in header:
                return None
            import base64
            raw = base64.b64decode(data + "=" * (-len(data) % 4))
            mime = header[5:].split(";", 1)[0]
            return save_bytes(raw, hint=hint or ("x" + (DEFAULT_EXT.get(kind_of(mime), ".bin"))),
                              kind=kind or kind_of(mime))
        if not re.match(r"^https?://", src):
            return None
        probe = kind or kind_of("", hint or src)
        limit = MAX_BYTES.get(probe, MAX_BYTES["file"])
        resp = await client.get(src, timeout=httpx.Timeout(connect=10, read=180, write=60, pool=10),
                                headers={"Accept": "*/*"})
        if resp.status_code != 200:
            return None
        raw = resp.content or b""
        if not raw or len(raw) > limit:
            return None
        mime = str(resp.headers.get("content-type") or "").split(";", 1)[0]
        real_kind = kind_of(mime, hint or src, fallback=probe)
        return save_bytes(raw, hint=hint or src, kind=real_kind)
    except Exception:
        return None


async def save_stream(client: httpx.AsyncClient, src: str, *, hint: str = "",
                      kind: str = "video", max_bytes: int = 0,
                      timeout: float = 300) -> dict[str, Any] | None:
    """流式下载大文件（视频）到本机：边下边写，超限立刻放弃，不把整个文件读进内存。"""
    src = str(src or "").strip()
    if not re.match(r"^https?://", src):
        return None
    kind = kind if kind in KINDS else kind_of("", hint or src, fallback="video")
    limit = int(max_bytes or MAX_BYTES.get(kind, MAX_BYTES["file"]))
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = MEDIA_DIR / f".part-{uuid.uuid4().hex}"
    try:
        async with client.stream("GET", src, timeout=httpx.Timeout(
                connect=10, read=timeout, write=60, pool=10)) as resp:
            if resp.status_code != 200:
                return None
            mime = str(resp.headers.get("content-type") or "").split(";", 1)[0]
            total = 0
            with tmp.open("wb") as fh:
                async for chunk in resp.aiter_bytes(65536):
                    total += len(chunk)
                    if total > limit:
                        return None
                    fh.write(chunk)
        if not total:
            return None
        real_kind = kind_of(mime, hint or src, fallback=kind)
        ext = Path(hint or src).suffix.lower()
        if ext not in EXT_KIND:
            ext = DEFAULT_EXT.get(real_kind, ".bin")
        name = f"{uuid.uuid4().hex[:20]}{ext}"
        final = MEDIA_DIR / name
        tmp.replace(final)
        guessed = mime or mimetypes.guess_type(name)[0] or DEFAULT_MIME.get(real_kind, "")
        return item(real_kind, URL_PREFIX + name, name=Path(hint or src).name or name,
                    mime=guessed, size=total, meta={"stored": name})
    except Exception:
        return None
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except Exception:
                pass


async def stabilize(items: list[dict[str, Any]], *, max_items: int = 4) -> list[dict[str, Any]]:
    """把远程视频/音频/文件抓到本机（图片在自定义工具里已经缓存过，保持原样）。

    自定义工具产出的链接大多活不过一天，不落盘就等于没产出。
    """
    out: list[dict[str, Any]] = []
    remote = [x for x in (items or []) if isinstance(x, dict) and str(x.get("url") or "").startswith("http")]
    if not remote:
        return [x for x in (items or []) if isinstance(x, dict) and x.get("url")][:max_items]
    async with httpx.AsyncClient(timeout=httpx.Timeout(connect=10, read=180, write=60, pool=10),
                                 follow_redirects=True) as client:
        for entry in (items or [])[: max_items * 2]:
            if not isinstance(entry, dict) or not entry.get("url"):
                continue
            kind = str(entry.get("type") or "file")
            url = str(entry["url"])
            if kind in ("video", "audio", "file") and url.startswith("http"):
                got = await save_stream(client, url, kind=kind, hint=str(entry.get("name") or ""))
                out.append(got if got else entry)
            else:
                out.append(entry)
            if len(out) >= max_items:
                break
    return out


def file_path(name: str) -> Path | None:
    """站内媒体文件定位：只接受 data/media 下的扁平文件名。"""
    clean = safe_name(name)
    if not clean or clean != name:
        return None
    path = MEDIA_DIR / clean
    return path if path.is_file() else None


def merge_into_tool_result(result: dict[str, Any], items: list[dict[str, Any]]) -> dict[str, Any]:
    """把媒体条目挂到工具结果上，同时补齐老的 images 字段保持兼容。"""
    clean = [x for x in (items or []) if isinstance(x, dict) and x.get("url")]
    if not clean:
        return result
    result["media"] = clean
    pics = [x["url"] for x in clean if x.get("type") == "image"]
    if pics:
        result["images"] = (result.get("images") or []) + pics
    return result


def _norm_tags(raw: Any) -> str:
    """标签统一成逗号串：去空、去重、最多 8 个，避免前端下拉被撑爆。"""
    if isinstance(raw, (list, tuple)):
        parts = [str(x) for x in raw]
    else:
        parts = str(raw or "").replace("，", ",").split(",")
    out: list[str] = []
    for p in parts:
        tag = p.strip()[:16]
        if tag and tag not in out:
            out.append(tag)
    return ",".join(out[:8])


async def record(assets: list[dict[str, Any]], *, user_id: int, conversation_id: int = 0,
                 session_id: str = "", message_id: int = 0) -> list[dict[str, Any]]:
    """把生成结果写进素材库；失败不影响主流程（生成已经成功了，归档只是加分项）。"""
    from ..db import execute, fetch_one

    saved: list[dict[str, Any]] = []
    for entry in assets or []:
        if not isinstance(entry, dict) or not entry.get("url"):
            continue
        try:
            meta = entry.get("meta") or {}
            stored = str(meta.get("stored") or "")
            if not stored:
                stored = str(entry["url"]).split(URL_PREFIX, 1)[-1].split("?", 1)[0] if URL_PREFIX in str(entry["url"]) else ""
            new_id = await execute(
                "INSERT INTO media_assets(user_id,conversation_id,kind,name,stored_name,url,mime,"
                "size,duration,prompt,model,provider,session_id,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (int(user_id or 0), int(conversation_id or 0), str(entry.get("type") or "file"),
                 str(entry.get("name") or ""), stored, str(entry["url"]),
                 str(entry.get("mime") or ""), int(entry.get("size") or 0),
                 float(entry.get("duration") or 0), str(meta.get("prompt") or "")[:600],
                 str(meta.get("model") or "")[:80], str(meta.get("provider") or "")[:40],
                 str(session_id or "")[:64], time.time()))
            if new_id:
                saved.append({**entry, "asset_id": int(new_id)})
        except Exception:
            continue
    return saved


def _asset_row(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "kind": str(row.get("kind") or "file"),
        "name": str(row.get("name") or ""),
        "url": str(row.get("url") or ""),
        "mime": str(row.get("mime") or ""),
        "size": int(row.get("size") or 0),
        "duration": float(row.get("duration") or 0),
        "prompt": str(row.get("prompt") or ""),
        "model": str(row.get("model") or ""),
        "provider": str(row.get("provider") or ""),
        "tags": str(row.get("tags") or ""),
        "starred": bool(row.get("starred")),
        "conversation_id": int(row.get("conversation_id") or 0),
        "created_at": float(row.get("created_at") or 0),
    }


async def library(*, user_id: int = 0, kind: str = "", query: str = "", starred: bool = False,
                  limit: int = 60, offset: int = 0) -> dict[str, Any]:
    """素材库列表：按类型筛、按关键词搜提示词/文件名、只看收藏。"""
    from ..db import fetch_all

    sql = "SELECT * FROM media_assets WHERE 1=1"
    args: list[Any] = []
    if user_id:
        sql += " AND user_id=?"
        args.append(int(user_id))
    if kind in KINDS:
        sql += " AND kind=?"
        args.append(kind)
    if starred:
        sql += " AND starred=1"
    text = str(query or "").strip()
    if text:
        sql += " AND (prompt LIKE ? OR name LIKE ? OR tags LIKE ?)"
        args.extend([f"%{text}%"] * 3)
    sql += " ORDER BY starred DESC, created_at DESC LIMIT ? OFFSET ?"
    args.extend([max(1, min(int(limit or 60), 200)), max(0, int(offset or 0))])
    rows = await fetch_all(sql, tuple(args))
    items = [_asset_row(r) for r in rows or []]
    counts = {k: 0 for k in KINDS}
    for it in items:
        counts[it["kind"]] = counts.get(it["kind"], 0) + 1
    return {"items": items, "counts": counts, "total": len(items)}


async def update_asset(asset_id: int, *, tags: Any = None, starred: Any = None,
                       user_id: int = 0) -> dict[str, Any] | None:
    from ..db import execute, fetch_one

    row = await fetch_one("SELECT * FROM media_assets WHERE id=?", (int(asset_id),))
    if not row or (user_id and int(row.get("user_id") or 0) != int(user_id)):
        return None
    sets: list[str] = []
    args: list[Any] = []
    if tags is not None:
        sets.append("tags=?")
        args.append(_norm_tags(tags))
    if starred is not None:
        sets.append("starred=?")
        args.append(1 if starred else 0)
    if sets:
        args.append(int(asset_id))
        await execute(f"UPDATE media_assets SET {','.join(sets)} WHERE id=?", tuple(args))
        row = await fetch_one("SELECT * FROM media_assets WHERE id=?", (int(asset_id),))
    return _asset_row(row) if row else None


async def delete_asset(asset_id: int, *, user_id: int = 0) -> bool:
    """删素材记录并顺手清理磁盘文件（只删 data/media 里的，不动用户原始上传）。"""
    from ..db import execute, fetch_one

    row = await fetch_one("SELECT * FROM media_assets WHERE id=?", (int(asset_id),))
    if not row or (user_id and int(row.get("user_id") or 0) != int(user_id)):
        return False
    stored = str(row.get("stored_name") or "")
    if stored:
        path = MEDIA_DIR / safe_name(stored)
        try:
            if path.is_file():
                path.unlink()
        except Exception:
            pass
    await execute("DELETE FROM media_assets WHERE id=?", (int(asset_id),))
    return True


async def asset_ids_of(urls: list[str]) -> dict[str, int]:
    """对话里引用素材用 `[img:12]` 这种短标识，这里做一次反向映射。"""
    from ..db import fetch_all

    clean = [u for u in (urls or []) if isinstance(u, str) and u]
    if not clean:
        return {}
    rows = await fetch_all("SELECT id,url FROM media_assets WHERE url IN (%s)"
                           % ",".join("?" * len(clean)), tuple(clean))
    return {str(r["url"]): int(r["id"]) for r in rows or []}
