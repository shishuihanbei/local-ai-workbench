"""聊天附件上传与预览、生成文件下载。"""
from __future__ import annotations

from pathlib import Path
import re
import time

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse

from ..config import EXPORT_DIR, TOOL_IMAGE_DIR, UPLOAD_DIR
from ..db import audit, fetch_all, fetch_one
from ..security import current_user
from ..services import attachments, docgen, library, preview, retention

router = APIRouter(prefix="/api/chat/files", tags=["chat-files"])
exports_router = APIRouter(prefix="/api/files", tags=["files"])
TOOL_IMAGE_NAME_RE = re.compile(r"^[a-f0-9]{40}\.(png|jpg|webp|gif|bmp|avif)$")


@exports_router.get("/tool-images/{name}")
async def tool_image(name: str, user: dict = Depends(current_user)):
    """自定义工具生成/缓存的图片。名字是内容哈希，只能读不能列，也不需要额外权限。"""
    if not TOOL_IMAGE_NAME_RE.match(name):
        raise HTTPException(404, "图片不存在")
    path = TOOL_IMAGE_DIR / name
    if not path.is_file():
        raise HTTPException(404, "图片不存在")
    return FileResponse(path, headers={
        "Cache-Control": "private, max-age=86400",
        "X-Content-Type-Options": "nosniff",
    })


@router.post("")
async def upload(file: UploadFile = File(...), user: dict = Depends(current_user)):
    raw = await file.read()
    if not raw:
        raise HTTPException(400, "文件是空的")
    try:
        row = await attachments.save(user["id"], file.filename or "未命名", file.content_type or "", raw)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(400, f"文件处理失败：{e}")
    full = await attachments.get(user["id"], row["id"])
    try:
        imported = await library.import_chat_upload(
            user["id"], row.get("name") or "未命名", str((full or {}).get("text_content") or ""))
    except Exception as e:
        imported = {"status": "skip", "reason": f"加入资料库失败：{e}"}
    row["library"] = imported
    if imported.get("status") == "added":
        try:
            await audit(user, "library.chat_import", row.get("name"), f"id={imported['doc_id']}")
        except Exception:
            pass
    return row


@router.get("/{file_id}")
async def download(file_id: int, user: dict = Depends(current_user)):
    row = await attachments.get(user["id"], file_id)
    if not row:
        raise HTTPException(404, "文件不存在")
    path = UPLOAD_DIR / str(row["stored_name"])
    if not path.exists():
        raise HTTPException(404, "文件已清理")
    return FileResponse(path, filename=row["name"], media_type=row.get("mime") or None)


@router.delete("/{file_id}")
async def remove(file_id: int, user: dict = Depends(current_user)):
    if not await attachments.delete(user["id"], file_id):
        raise HTTPException(404, "文件不存在")
    return {"ok": True}


async def _generated(user: dict, file_id: int) -> tuple[dict, Path]:
    row = await fetch_one(
        "SELECT id,user_id,name,kind,stored_name,mime,size,expires_at,deleted_at "
        "FROM generated_files WHERE id=? AND user_id=?", (file_id, user["id"]))
    if not row:
        raise HTTPException(404, "文件不存在")
    status = retention.expiry_fields(row.get("expires_at"), row.get("deleted_at") or 0)
    if status["cleaned"]:
        raise HTTPException(410, f"文件 {status['deleted_text'] or '已'} 自动清理，请重新生成")
    if status["expired"]:
        raise HTTPException(410, f"文件已于 {status['expires_text'] or '到期时间'} 到期，请重新生成")
    stored = Path(str(row["stored_name"] or "")).name
    path = EXPORT_DIR / stored
    if not stored or not path.exists():
        raise HTTPException(404, "文件已清理，请重新生成")
    return row, path


@exports_router.get("/generated/{file_id}")
async def download_generated(file_id: int, inline: bool = False,
                             user: dict = Depends(current_user)):
    row, path = await _generated(user, file_id)
    return FileResponse(path, filename=row["name"], media_type=row.get("mime") or None,
                        content_disposition_type="inline" if inline else "attachment")


@exports_router.get("/generated/{file_id}/preview")
async def preview_generated(file_id: int, embed: bool = False,
                            user: dict = Depends(current_user)):
    row, path = await _generated(user, file_id)
    html = preview.html_for(path, str(row.get("kind") or path.suffix.lstrip(".")),
                            str(row.get("name") or path.name),
                            f"/api/files/generated/{file_id}", embed=embed)
    return HTMLResponse(html, headers={
        "Cache-Control": "no-store",
        "X-Frame-Options": "SAMEORIGIN",
        "Content-Security-Policy": ("default-src 'none'; img-src data:; style-src 'unsafe-inline'; "
                                    "frame-src 'self'; frame-ancestors 'self'"),
    })


@exports_router.get("/generated")
async def list_generated(user: dict = Depends(current_user), limit: int = 50):
    now = time.time()
    rows = await fetch_all(
        "SELECT id,name,kind,size,created_at,expires_at,deleted_at,conversation_id "
        "FROM generated_files WHERE user_id=? AND deleted_at=0 "
        "AND (expires_at=0 OR expires_at>?) ORDER BY id DESC LIMIT ?",
        (user["id"], now, max(1, min(limit, 200))))
    items = [docgen.decorate_row(dict(r), now) for r in (rows or [])]
    days = retention.retention_days()
    return {
        "items": items,
        "days": days,
        "warn_days": retention.WARN_DAYS,
        "expiring_soon": sum(1 for item in items if item.get("expiring_soon")),
    }

