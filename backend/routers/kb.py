"""知识库接口：管理员公共库 + 用户个人库。"""
from __future__ import annotations

import json
import time

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel

from .danger import reject_legacy_danger, require_confirmed_session
from ..errors import (
    error, CONFIRM_REQUIRED, EMBEDDING_UNAVAILABLE, FILE_TOO_LARGE, FILE_TYPE_UNSUPPORTED,
    KB_BACKUP_INVALID, KB_CONTENT_REQUIRED, KB_DOC_NOT_FOUND, KB_EXTRACT_FAILED,
    KB_IMPORT_FAILED, KB_QUOTA_EXCEEDED, KB_SEGMENT_NOT_FOUND, KB_TITLE_REQUIRED,
)
from ..config import load_config, save_config
from ..db import audit, execute, fetch_all, fetch_one
from ..security import admin_user, current_user
from ..services import attachments, executor, kb, kb_embed, kb_ingest, vector_store

router = APIRouter(prefix="/api/kb", tags=["kb"])
my_router = APIRouter(prefix="/api/my/kb", tags=["my-kb"])

TEXT_SUFFIX = ("txt", "md", "markdown", "csv", "json", "log", "py", "html", "htm")
DOC_SUFFIX = ("pdf", "docx", "xlsx", "xlsm", "xls", "pptx")
IMAGE_SUFFIX = tuple(sorted(attachments.IMAGE_EXTS))
ALLOWED_SUFFIX = TEXT_SUFFIX + DOC_SUFFIX + IMAGE_SUFFIX
MAX_PERSONAL_DOCS = 200


class MyKbSettings(BaseModel):
    personal_enabled: bool | None = None
    use_public: bool | None = None
    use_personal: bool | None = None


def _kb_backup_payload() -> dict:
    return {
        "format": "workbench-kb-backup",
        "format_version": 1,
        "exported_at": time.time(),
        "count": 0,
        "docs": [],
    }


async def _read_upload(file: UploadFile) -> tuple[str, str]:
    name = file.filename or "未命名"
    suffix = name.rsplit(".", 1)[-1].lower() if "." in name else "txt"
    if suffix not in ALLOWED_SUFFIX:
        raise error(400, f"暂不支持 .{suffix}，请转成 docx/pdf/xlsx/图片等常见格式后再传", FILE_TYPE_UNSUPPORTED)
    raw = await file.read()
    if len(raw) > attachments.MAX_BYTES:
        raise error(400, "文件过大（上限 20MB）", FILE_TOO_LARGE)
    if suffix in DOC_SUFFIX or suffix in IMAGE_SUFFIX:
        text = await executor.run_blocking(attachments.extract_text, name, suffix, raw)
    else:
        text = None
        for enc in ("utf-8", "gb18030", "utf-16"):
            try:
                text = raw.decode(enc)
                break
            except Exception:
                continue
        if text is None:
            raise error(400, "无法识别文件编码", KB_EXTRACT_FAILED)
    if not (text or "").strip():
        raise error(400, "未能提取正文：图片需有清晰文字；扫描版 PDF 请确认文字层或改用图片上传", KB_EXTRACT_FAILED)
    return name, text


async def _ensure_personal_room(user_id: int) -> None:
    total = await fetch_one(
        "SELECT COUNT(*) c FROM kb_docs WHERE module='kb' AND scope='personal' AND user_id=?", (user_id,))
    if int((total or {}).get("c", 0)) >= MAX_PERSONAL_DOCS:
        raise error(400, f"个人知识库最多 {MAX_PERSONAL_DOCS} 篇，请先删掉不用的", KB_QUOTA_EXCEEDED)


# ------------------------------------------------------------------ 公共库（仅管理员）
@router.get("")
async def overview(scope: str = "all", user_id: int | None = None, q: str = "",
                   user: dict = Depends(admin_user)):
    cfg = load_config()
    data = await kb.stats(scope, user_id, q)
    totals = await kb.totals()
    return {**data, **totals, "enabled": bool(cfg.get("kb_enabled")),
            "top_k": cfg.get("kb_top_k", 3),
            **kb_embed.current(cfg)}


@router.post("/text")
async def add_text(title: str = Form(...), content: str = Form(...),
                   user: dict = Depends(admin_user)):
    try:
        res = await kb.add_document(user["id"], title, "manual", content, scope="global")
    except ValueError as e:
        raise error(400, str(e), KB_CONTENT_REQUIRED)
    await audit(user, "kb.add", title, f"{res['chunks']} 段")
    return res


@router.post("/upload")
async def upload(file: UploadFile = File(...), user: dict = Depends(admin_user)):
    name, text = await _read_upload(file)
    res = await kb.add_document(user["id"], name, name, text, scope="global")
    await audit(user, "kb.upload", name, f"{res['chunks']} 段")
    return res


class UrlBody(BaseModel):
    url: str = ""
    title: str = ""


async def _import_url(url: str, title: str, owner_id: int, scope: str) -> dict:
    try:
        got = await kb_ingest.fetch_url_text(url)
    except ValueError as exc:
        raise error(400, str(exc), KB_IMPORT_FAILED)
    name = (title or "").strip()[:200] or got["title"]
    res = await kb.add_document(owner_id, name, got["final_url"], got["text"], scope=scope)
    return {**res, "url": got["final_url"]}


async def _import_zip(raw: bytes, owner_id: int, scope: str,
                      room_left: int | None = None) -> dict:
    try:
        items = kb_ingest.extract_zip(raw)
    except ValueError as exc:
        raise error(400, str(exc), KB_IMPORT_FAILED)
    added = skipped = failed = 0
    docs: list[dict] = []
    errors: list[str] = []
    for item in items:
        if room_left is not None and added >= room_left:
            errors.append("已达到个人知识库上限，后面的文件没有导入")
            break
        dup = await fetch_one(
            "SELECT id FROM kb_docs WHERE module='kb' AND scope=? AND title=? "
            + ("AND user_id=?" if scope == "personal" else ""),
            ((scope, item["title"], owner_id) if scope == "personal" else (scope, item["title"])))
        if dup:
            skipped += 1
            continue
        try:
            res = await kb.add_document(owner_id, item["title"], item["title"],
                                        item["text"], scope=scope)
            added += 1
            docs.append({"title": res.get("title") or item["title"], "chunks": res.get("chunks", 0)})
        except Exception as exc:
            failed += 1
            if len(errors) < 5:
                errors.append(f"{item['title']}：{str(exc)[:80]}")
    return {"ok": True, "added": added, "skipped": skipped, "failed": failed,
            "docs": docs, "errors": errors}


@router.post("/import/url")
async def import_url(body: UrlBody, user: dict = Depends(admin_user)):
    """从网址导入：抓网页正文，按网页标题入库。"""
    res = await _import_url(body.url, body.title, user["id"], "global")
    await audit(user, "kb.import.url", res.get("title", ""),
                f"url={res.get('url', '')[:200]}, {res.get('chunks', 0)} 段")
    return res


@router.post("/import/zip")
async def import_zip(file: UploadFile = File(...), user: dict = Depends(admin_user)):
    """从 ZIP 导入：把压缩包里的文本文件逐篇入库，同名跳过。"""
    raw = await file.read()
    if len(raw) > kb_ingest.MAX_ZIP_BYTES:
        raise error(400, "压缩包过大（上限 40MB）", FILE_TOO_LARGE)
    res = await _import_zip(raw, user["id"], "global")
    await audit(user, "kb.import.zip", file.filename or "zip",
                f"新增 {res['added']} / 跳过 {res['skipped']} / 失败 {res['failed']}")
    return res


@router.get("/doc/{doc_id}")
async def document_detail(doc_id: int, user: dict = Depends(admin_user)):
    doc = await kb.get_document(doc_id)
    if not doc:
        raise error(404, "文档不存在", KB_DOC_NOT_FOUND)
    return doc


@router.delete("/{doc_id}")
async def delete(doc_id: int, request: Request, user: dict = Depends(admin_user)):
    row = await fetch_one("SELECT title,scope,user_id FROM kb_docs WHERE id=?", (doc_id,))
    if not row:
        raise error(404, "文档不存在", KB_DOC_NOT_FOUND)
    require_confirmed_session(request, "admin.kb.delete")
    await kb.delete_document(doc_id)
    await audit(user, "kb.delete", row["title"],
                f"scope={row['scope']} user={row['user_id']}")
    return {"ok": True}


@router.get("/export")
async def export_backup(user: dict = Depends(admin_user)):
    docs = await kb.export_documents("all")
    payload = _kb_backup_payload()
    payload["count"] = len(docs)
    payload["docs"] = docs
    payload["scope"] = "all"
    filename = time.strftime("workbench-kb-%Y%m%d-%H%M%S.json")
    await audit(user, "kb.backup", detail=f"{len(docs)} 篇（公共+个人）")
    body = json.dumps(payload, ensure_ascii=False, indent=2)
    return Response(
        content=body,
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/restore")
async def restore_backup(file: UploadFile = File(...), user: dict = Depends(admin_user)):
    name = file.filename or "kb-backup.json"
    if not name.lower().endswith(".json"):
        raise error(400, "只支持知识库 JSON 备份文件", KB_BACKUP_INVALID)
    raw = await file.read()
    if len(raw) > 16 * 1024 * 1024:
        raise error(400, "备份文件过大（上限 16MB）", KB_BACKUP_INVALID)
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except Exception:
        raise error(400, "备份文件不是合法的 UTF-8 JSON", KB_BACKUP_INVALID)
    if not isinstance(payload, dict) or payload.get("format") != "workbench-kb-backup":
        raise error(400, "不是本工作台导出的知识库备份", KB_BACKUP_INVALID)
    docs = payload.get("docs")
    if not isinstance(docs, list) or not docs:
        raise error(400, "备份里没有文档", KB_BACKUP_INVALID)
    if len(docs) > 500:
        raise error(400, "单次最多恢复 500 篇文档", KB_BACKUP_INVALID)

    added = skipped = failed = 0
    errors: list[str] = []
    for item in docs:
        if not isinstance(item, dict):
            failed += 1
            continue
        title = str(item.get("title") or "").strip()[:200]
        content = str(item.get("content") or "").strip()
        source = str(item.get("source") or "restore")[:400]
        scope = item.get("scope") if item.get("scope") in ("global", "personal") else "global"
        if not title or not content:
            failed += 1
            continue
        owner_id = user["id"]
        if scope == "personal":
            raw_uid = item.get("user_id")
            username = str(item.get("username") or "").strip()
            target = None
            if raw_uid is not None:
                target = await fetch_one("SELECT id FROM users WHERE id=?", (int(raw_uid),))
            if not target and username:
                target = await fetch_one("SELECT id FROM users WHERE username=?", (username,))
            if not target:
                failed += 1
                if len(errors) < 5:
                    errors.append(f"{title}: 原账号不存在，未恢复个人文档")
                continue
            owner_id = int(target["id"])
        dup_sql = "SELECT id FROM kb_docs WHERE module='kb' AND title=? AND scope=?"
        dup_params: tuple = (title, scope)
        if scope == "personal":
            dup_sql += " AND user_id=?"
            dup_params += (owner_id,)
        if await fetch_one(dup_sql, dup_params):
            skipped += 1
            continue
        try:
            await kb.add_document(owner_id, title, source, content, scope=scope)
            added += 1
        except Exception as e:
            failed += 1
            if len(errors) < 5:
                errors.append(f"{title}: {e}")
    await audit(user, "kb.restore", name, f"新增 {added} / 跳过 {skipped} / 失败 {failed}")
    return {"ok": True, "added": added, "skipped": skipped, "failed": failed, "errors": errors}


@router.get("/tuning")
async def kb_tuning(user: dict = Depends(admin_user)):
    """切块与检索的可视参数：控制台用来说明「现在到底怎么切、怎么排」。"""
    cfg = load_config()
    embed = kb_embed.current(cfg)
    return {
        "chunk_size": kb.chunk_size(cfg),
        "chunk_min": kb.CHUNK_MIN,
        "chunk_max": kb.CHUNK_MAX,
        "top_k": max(1, min(int(cfg.get("kb_top_k") or 3), 10)),
        "enabled": bool(cfg.get("kb_enabled")),
        "vector": bool(cfg.get("kb_vector_rerank")) and bool(embed.get("platform")),
        "parent_context": bool(cfg.get("kb_parent_context", True)),
        "embedding": embed,
        "pipeline": [
            "按空行切成段落块，超长段落按字数硬切",
            "FTS5 全文索引 + LIKE 兜底召回，两路用 RRF 融合",
            "同一篇文档只保留最像的一块，避免结果重复",
            "开启向量重排时：候选块余弦相似度 0.65 + 关键词覆盖 0.35",
            "父子块开启时：命中一块后带上同文档相邻块，最多 900 字",
        ],
        "store": vector_store.list_stores(cfg),
    }


@router.get("/stores")
async def kb_stores(user: dict = Depends(admin_user)):
    """检索存储适配器清单：当前用哪个、哪些可用、哪些只是预留。"""
    return vector_store.list_stores(load_config())


class TuningBody(BaseModel):
    chunk_size: int | None = None
    top_k: int | None = None
    parent_context: bool | None = None


@router.post("/tuning")
async def kb_tuning_save(body: TuningBody, user: dict = Depends(admin_user)):
    cfg = load_config()
    if body.chunk_size is not None:
        cfg["kb_chunk_size"] = max(kb.CHUNK_MIN, min(kb.CHUNK_MAX, int(body.chunk_size)))
    if body.top_k is not None:
        cfg["kb_top_k"] = max(1, min(10, int(body.top_k)))
    if body.parent_context is not None:
        cfg["kb_parent_context"] = bool(body.parent_context)
    save_config(cfg)
    await audit(user, "kb.tuning",
                detail=(f"chunk_size={kb.chunk_size(cfg)}, top_k={int(cfg.get('kb_top_k') or 3)}, "
                        f"parent={bool(cfg.get('kb_parent_context', True))}"))
    return {"ok": True, "chunk_size": kb.chunk_size(cfg), "top_k": int(cfg.get("kb_top_k") or 3),
            "parent_context": bool(cfg.get("kb_parent_context", True))}


class ChunkPreviewBody(BaseModel):
    text: str = ""
    size: int = 0


@router.post("/chunk-preview")
async def chunk_preview(body: ChunkPreviewBody, user: dict = Depends(admin_user)):
    """不落库的切块预览：贴一段正文，看会切成几块、每块多长。"""
    size = body.size or kb.chunk_size()
    size = max(kb.CHUNK_MIN, min(kb.CHUNK_MAX, int(size)))
    text = (body.text or "").strip()
    if not text:
        raise error(400, "请先粘贴一段正文", KB_CONTENT_REQUIRED)
    chunks = kb.split_text(text[:200000], size)
    items = [{"index": i + 1, "chars": len(c), "text": c[:600]} for i, c in enumerate(chunks)]
    return {"size": size, "total": len(chunks), "chars": len(text[:200000]), "items": items}


class SearchPreviewBody(BaseModel):
    query: str = ""
    top_k: int = 0


@router.post("/search-preview")
async def search_preview(body: SearchPreviewBody, user: dict = Depends(admin_user)):
    """检索试验：返回命中块、命中方式、分数与整体耗时，方便调 top_k 和向量开关。"""
    query = (body.query or "").strip()
    if not query:
        raise error(400, "请先输入要检索的问题", KB_CONTENT_REQUIRED)
    cfg = load_config()
    top_k = body.top_k or int(cfg.get("kb_top_k") or 3)
    top_k = max(1, min(10, int(top_k)))
    started = time.monotonic()
    items = await kb.search(query, top_k, include_global=True, include_personal=True)
    elapsed = int((time.monotonic() - started) * 1000)
    return {
        "items": items,
        "elapsed_ms": elapsed,
        "top_k": top_k,
        "vector": bool(cfg.get("kb_vector_rerank")),
        "chunk_size": kb.chunk_size(cfg),
    }


class RechunkBody(BaseModel):
    confirm: bool = False


@router.post("/rechunk")
async def rechunk(body: RechunkBody, request: Request, user: dict = Depends(admin_user)):
    """按新的切块字数重建全部文档的块：把现有块按顺序拼回原文再重切。"""
    reject_legacy_danger("admin.kb.rechunk")
    if not body.confirm:
        raise error(400, "需要确认后才会重建：这会替换所有知识库文档的分块", CONFIRM_REQUIRED)
    cfg = load_config()
    size = kb.chunk_size(cfg)
    docs = await fetch_all("SELECT id,title FROM kb_docs ORDER BY id")
    rebuilt = 0
    chunks_total = 0
    for doc in docs:
        rows = await fetch_all(
            "SELECT content FROM kb_fts WHERE doc_id=? ORDER BY rowid", (doc["id"],))
        text = "\n\n".join(str(r["content"] or "") for r in rows).strip()
        if not text:
            continue
        pieces = kb.split_text(text, size)
        if not pieces:
            continue
        await execute("DELETE FROM kb_fts WHERE doc_id=?", (doc["id"],))
        await kb.insert_chunks(doc["id"], doc["title"], pieces)
        rebuilt += 1
        chunks_total += len(pieces)
    await audit(user, "kb.rechunk", f"{rebuilt} 篇", f"chunk_size={size}, chunks={chunks_total}")
    return {"ok": True, "docs": rebuilt, "chunks": chunks_total, "size": size}


@router.get("/search")
async def search(q: str, user: dict = Depends(admin_user)):
    top_k = int(load_config().get("kb_top_k") or 3)
    return {"items": await kb.search(q, top_k, include_global=True, include_personal=True)}


@router.get("/chunk/{chunk_id}")
async def chunk_detail(chunk_id: int, user: dict = Depends(admin_user)):
    """回答里的引用点进来：管理员可看全部库的原文段落。"""
    data = await kb.chunk_view(chunk_id, user_id=user["id"], allow_all=True)
    if not data:
        raise error(404, "原文段落不存在", KB_SEGMENT_NOT_FOUND)
    return data


@router.get("/embeddings")
async def embedding_options(user: dict = Depends(admin_user)):
    """知识库可选的向量模型；只返回当前平台健康、能调用的 embedding 模型。"""
    cfg = load_config()
    options = await kb_embed.available(cfg)
    return {**kb_embed.current(cfg), "options": options}


@router.post("/settings")
async def settings(enabled: bool, top_k: int = 3, vector_enabled: bool = False,
                   embedding_platform: str = "", embedding_model: str = "",
                   user: dict = Depends(admin_user)):
    cfg = load_config()
    platform = str(embedding_platform or "").strip()[:40]
    model = str(embedding_model or "").strip()[:200]
    if vector_enabled:
        options = await kb_embed.available(cfg)
        hit = next((x for x in options
                    if x["platform"] == platform and x["model"] == model), None)
        if not hit:
            raise error(400, "所选向量模型当前不可用：请先启动对应平台并加载 embedding 模型，再刷新重试", EMBEDDING_UNAVAILABLE)
        cfg["kb_embedding_platform"] = platform
        cfg["kb_embedding_model"] = model
    cfg["kb_vector_rerank"] = bool(vector_enabled)
    cfg["kb_enabled"] = enabled
    cfg["kb_top_k"] = max(1, min(top_k, 10))
    save_config(cfg)
    await audit(user, "kb.settings",
                detail=f"enabled={enabled}, top_k={top_k}, vector={vector_enabled}, "
                       f"model={platform + '::' + model if platform and model else ''}")
    return {"ok": True, **kb_embed.current(cfg)}


# ------------------------------------------------------------------ 个人库
def _my_kb_state(row: dict, cfg: dict) -> dict:
    return {
        "public_enabled": bool(cfg.get("kb_enabled")),
        "personal_enabled": bool(int(row.get("kb_personal_enabled") or 0)),
        "use_public": bool(int(row.get("kb_use_public") or 0)),
        "use_personal": bool(int(row.get("kb_use_personal") or 0)),
    }


async def _read_my_kb_state(user_id: int, cfg: dict) -> dict:
    row = await fetch_one(
        "SELECT kb_personal_enabled,kb_use_public,kb_use_personal "
        "FROM users WHERE id=?", (user_id,)) or {}
    return _my_kb_state(row, cfg)


@my_router.get("")
async def my_overview(user: dict = Depends(current_user)):
    cfg = load_config()
    data = await kb.stats("personal", user["id"])
    return {**data, **await _read_my_kb_state(user["id"], cfg),
            "enabled": bool(cfg.get("kb_enabled")),
            "max_docs": MAX_PERSONAL_DOCS,
            "top_k": int(cfg.get("kb_top_k") or 3),
            **kb_embed.current(cfg)}


@my_router.get("/mention")
async def my_mention(q: str = "", user: dict = Depends(current_user)):
    """@ 提及候选：个人库文档 + 公共库文档（只回标题，不返回正文）。"""
    cfg = load_config()
    q = (q or "").strip()[:60]
    items: list[dict] = []
    personal = await kb.stats("personal", user["id"], q=q)
    for d in (personal.get("docs") or [])[:10]:
        items.append({"id": d["id"], "title": d["title"], "scope": "personal",
                      "chars": int(d.get("chars") or 0), "module": "kb"})
    if cfg.get("kb_enabled"):
        public = await kb.stats("global", None, q=q)
        for d in (public.get("docs") or [])[:10]:
            items.append({"id": d["id"], "title": d["title"], "scope": "global",
                          "chars": int(d.get("chars") or 0), "module": "kb"})
    return {"items": items[:12], "q": q}


@my_router.post("/settings")
async def my_settings(body: MyKbSettings, user: dict = Depends(current_user)):
    sets: list[str] = []
    params: list[int] = []
    current = await _read_my_kb_state(user["id"], load_config())
    personal_enabled = body.personal_enabled
    if personal_enabled is not None:
        sets.append("kb_personal_enabled=?")
        params.append(1 if personal_enabled else 0)
    use_public = body.use_public
    if use_public is not None:
        sets.append("kb_use_public=?")
        params.append(1 if use_public else 0)
    use_personal = body.use_personal
    if use_personal is None and personal_enabled is True and not current["use_personal"]:
        use_personal = True
    if use_personal is not None:
        sets.append("kb_use_personal=?")
        params.append(1 if use_personal else 0)
    if sets:
        params.append(user["id"])
        await execute("UPDATE users SET " + ",".join(sets) + " WHERE id=?", tuple(params))
    state = await _read_my_kb_state(user["id"], load_config())
    await audit(user, "kb.my.settings",
                detail=f"personal={int(state['personal_enabled'])},"
                       f"public={int(state['use_public'])},"
                       f"mine={int(state['use_personal'])}")
    return {"ok": True, **state}


@my_router.post("/text")
async def my_add_text(title: str = Form(...), content: str = Form(...),
                      user: dict = Depends(current_user)):
    await _ensure_personal_room(user["id"])
    try:
        res = await kb.add_document(user["id"], title, "manual", content, scope="personal")
    except ValueError as e:
        raise error(400, str(e), KB_CONTENT_REQUIRED)
    await audit(user, "kb.my.add", title, f"{res['chunks']} 段")
    return res


@my_router.post("/upload")
async def my_upload(file: UploadFile = File(...), user: dict = Depends(current_user)):
    await _ensure_personal_room(user["id"])
    name, text = await _read_upload(file)
    res = await kb.add_document(user["id"], name, name, text, scope="personal")
    await audit(user, "kb.my.upload", name, f"{res['chunks']} 段")
    return res


@my_router.post("/import/url")
async def my_import_url(body: UrlBody, user: dict = Depends(current_user)):
    """个人库从网址导入，只进当前账号的个人库。"""
    await _ensure_personal_room(user["id"])
    res = await _import_url(body.url, body.title, user["id"], "personal")
    await audit(user, "kb.my.import.url", res.get("title", ""),
                f"url={res.get('url', '')[:200]}, {res.get('chunks', 0)} 段")
    return res


@my_router.post("/import/zip")
async def my_import_zip(file: UploadFile = File(...), user: dict = Depends(current_user)):
    raw = await file.read()
    if len(raw) > kb_ingest.MAX_ZIP_BYTES:
        raise error(400, "压缩包过大（上限 40MB）", FILE_TOO_LARGE)
    total = await fetch_one(
        "SELECT COUNT(*) c FROM kb_docs WHERE module='kb' AND scope='personal' AND user_id=?",
        (user["id"],))
    room = max(0, MAX_PERSONAL_DOCS - int((total or {}).get("c", 0)))
    res = await _import_zip(raw, user["id"], "personal", room)
    await audit(user, "kb.my.import.zip", file.filename or "zip",
                f"新增 {res['added']} / 跳过 {res['skipped']} / 失败 {res['failed']}")
    return res


@my_router.get("/search")
async def my_search(q: str, user: dict = Depends(current_user)):
    top_k = int(load_config().get("kb_top_k") or 3)
    return {"items": await kb.search(q, top_k, user_id=user["id"],
                                     include_global=False, include_personal=True)}


@my_router.get("/chunk/{chunk_id}")
async def my_chunk_detail(chunk_id: int, user: dict = Depends(current_user)):
    """个人库引用原文。公共库段落也允许看，别家个人库一律 404。"""
    data = await kb.chunk_view(chunk_id, user_id=user["id"], allow_all=False)
    if not data:
        raise error(404, "原文段落不存在", KB_SEGMENT_NOT_FOUND)
    return data


@my_router.patch("/{doc_id}")
async def my_rename(doc_id: int, title: str = Form(...),
                    user: dict = Depends(current_user)):
    row = await fetch_one(
        "SELECT id,title FROM kb_docs WHERE id=? AND scope='personal' AND user_id=?",
        (doc_id, user["id"]))
    if not row:
        raise error(404, "个人文档不存在", KB_DOC_NOT_FOUND)
    clean = title.strip()[:200]
    if not clean:
        raise error(400, "标题不能为空", KB_TITLE_REQUIRED)
    await kb.rename_document(doc_id, clean)
    await audit(user, "kb.my.rename", row["title"], clean)
    return {"ok": True, "id": doc_id, "title": clean}


@my_router.delete("/{doc_id}")
async def my_delete(doc_id: int, request: Request, user: dict = Depends(current_user)):
    row = await fetch_one(
        "SELECT title FROM kb_docs WHERE id=? AND scope='personal' AND user_id=?",
        (doc_id, user["id"]))
    if not row:
        raise error(404, "个人文档不存在", KB_DOC_NOT_FOUND)
    require_confirmed_session(request, "my.kb.delete")
    await kb.delete_document(doc_id)
    await audit(user, "kb.my.delete", row["title"])
    return {"ok": True}


@my_router.get("/export")
async def my_export(user: dict = Depends(current_user)):
    docs = await kb.export_documents("personal", user["id"])
    payload = _kb_backup_payload()
    payload["count"] = len(docs)
    payload["docs"] = docs
    payload["scope"] = "personal"
    filename = time.strftime("my-kb-%Y%m%d-%H%M%S.json")
    await audit(user, "kb.my.backup", detail=f"{len(docs)} 篇")
    body = json.dumps(payload, ensure_ascii=False, indent=2)
    return Response(
        content=body,
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
