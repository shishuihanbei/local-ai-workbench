"""聊天附件上传与预览、生成文件下载。"""
from __future__ import annotations

from pathlib import Path
import re
import time

from fastapi import APIRouter, Depends, File, Form, UploadFile
from fastapi.responses import FileResponse, HTMLResponse

from ..errors import (
    error, FILE_CLEANED, FILE_EMPTY, FILE_EXPIRED, FILE_INVALID, FILE_NOT_FOUND,
    FILE_PROCESS_FAILED, IMAGE_NOT_FOUND, DANGER_CONFIRMATION_REQUIRED,
)
from ..config import EXPORT_DIR, TOOL_IMAGE_DIR
from ..db import audit, fetch_all, fetch_one
from ..security import current_user
from .danger import reject_legacy_danger
from ..services import attachments, attachment_queue, docgen, library, preview, retention

router = APIRouter(prefix="/api/chat/files", tags=["chat-files"])
exports_router = APIRouter(prefix="/api/files", tags=["files"])
TOOL_IMAGE_NAME_RE = re.compile(r"^[a-f0-9]{40}\.(png|jpg|webp|gif|bmp|avif)$")


@exports_router.get("/tool-images/{name}")
async def tool_image(name: str, user: dict = Depends(current_user)):
    """自定义工具生成/缓存的图片。名字是内容哈希，只能读不能列，也不需要额外权限。"""
    if not TOOL_IMAGE_NAME_RE.match(name):
        raise error(404, "图片不存在", IMAGE_NOT_FOUND)
    path = TOOL_IMAGE_DIR / name
    if not path.is_file():
        raise error(404, "图片不存在", IMAGE_NOT_FOUND)
    return FileResponse(path, headers={
        "Cache-Control": "private, max-age=86400",
        "X-Content-Type-Options": "nosniff",
    })


@router.post("")
async def upload(file: UploadFile = File(...), user: dict = Depends(current_user)):
    raw = await file.read()
    if not raw:
        raise error(400, "文件是空的", FILE_EMPTY)
    try:
        row = await attachments.save(user["id"], file.filename or "未命名", file.content_type or "", raw)
    except ValueError as e:
        raise error(400, str(e), FILE_INVALID)
    except Exception as e:
        raise error(400, f"文件处理失败：{e}", FILE_PROCESS_FAILED)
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


@router.post("/queue")
async def upload_queue(file: UploadFile = File(...), client_token: str = Form(""),
                       user: dict = Depends(current_user)):
    """浏览器端附件队列入口：立即返回 pending，解析由后端队列异步完成。

    /api/chat/files 的同步上传保持原样，兼容已有调用方和测试。
    """
    raw = await file.read()
    if not raw:
        raise error(400, "文件是空的", FILE_EMPTY)
    try:
        row = await attachments.save_queued(
            user["id"], file.filename or "未命名", file.content_type or "", raw, client_token)
    except ValueError as e:
        raise error(400, str(e), FILE_INVALID)
    except Exception as e:
        raise error(400, f"文件处理失败：{e}", FILE_PROCESS_FAILED)
    if row.get("parse_state") in {"pending", "parsing"}:
        attachment_queue.schedule(row["id"])
    row["next_poll_ms"] = 900
    return row


@router.get("/{file_id}/status")
async def upload_status(file_id: int, user: dict = Depends(current_user)):
    row = await attachment_queue.status(user["id"], file_id)
    if not row:
        raise error(404, "文件不存在", FILE_NOT_FOUND)
    row["next_poll_ms"] = 1200 if row.get("parse_state") in {"pending", "parsing"} else 0
    return row


@router.post("/{file_id}/reparse")
async def upload_reparse(file_id: int, user: dict = Depends(current_user)):
    row = await attachment_queue.retry(user["id"], file_id)
    if not row:
        raise error(404, "文件不存在", FILE_NOT_FOUND)
    row["next_poll_ms"] = 900 if row.get("parse_state") in {"pending", "parsing"} else 0
    return row


@router.get("/{file_id}")
async def download(file_id: int, user: dict = Depends(current_user)):
    row = await attachments.get(user["id"], file_id)
    if not row:
        raise error(404, "文件不存在", FILE_NOT_FOUND)
    # T16 F08：与预览/删除/导出共用同一路径守卫，不再自己拼附件目录
    path = attachments.upload_file_path(row)
    if path is None:
        raise error(403, "文件存储路径不合法", FILE_INVALID)
    if not path.exists():
        raise error(404, "文件已清理", FILE_CLEANED)
    return FileResponse(path, filename=row["name"], media_type=row.get("mime") or None)


@router.delete("/{file_id}/pending")
async def remove_pending(file_id: int, user: dict = Depends(current_user)):
    """内部临时清理：只允许清理当前用户尚未被任何对话消息引用的暂存附件。"""
    try:
        result = await attachments.delete_owned(
            user["id"], file_id, require_unreferenced=True)
    except attachments.AttachmentNotFound:
        raise error(404, "文件不存在", FILE_NOT_FOUND)
    except attachments.AttachmentInUse:
        raise error(409, "附件已被对话消息引用，不能作为临时文件清理；如需删除请使用确认流程",
                    DANGER_CONFIRMATION_REQUIRED, extra={"operation": "chat.file.delete"})
    except OSError as exc:
        raise error(500, str(exc) or "附件清理失败", FILE_PROCESS_FAILED)
    await audit(user, "chat.file.pending_cleanup", f"file:{file_id}",
                f"name={result.get('name') or ''} size={result.get('size') or 0} "
                f"file_removed={bool(result.get('file_removed'))}")
    return {"ok": True, **result}


@router.delete("/{file_id}")
async def remove(file_id: int, user: dict = Depends(current_user)):
    # 用户主动删除附件统一走 ConfirmDanger；Cookie 与 Bearer 均不可直调
    reject_legacy_danger("chat.file.delete")
    raise AssertionError("unreachable")


async def _generated(user: dict, file_id: int) -> tuple[dict, Path]:
    row = await fetch_one(
        "SELECT id,user_id,name,kind,stored_name,mime,size,expires_at,deleted_at "
        "FROM generated_files WHERE id=? AND user_id=?", (file_id, user["id"]))
    if not row:
        raise error(404, "文件不存在", FILE_NOT_FOUND)
    status = retention.expiry_fields(row.get("expires_at"), row.get("deleted_at") or 0)
    if status["cleaned"]:
        raise error(410, f"文件 {status['deleted_text'] or '已'} 自动清理，请重新生成", FILE_EXPIRED)
    if status["expired"]:
        raise error(410, f"文件已于 {status['expires_text'] or '到期时间'} 到期，请重新生成", FILE_EXPIRED)
    stored = Path(str(row["stored_name"] or "")).name
    path = EXPORT_DIR / stored
    if not stored or not path.exists():
        raise error(404, "文件已清理，请重新生成", FILE_CLEANED)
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


@exports_router.delete("/generated/{file_id}")
async def remove_generated(file_id: int, user: dict = Depends(current_user)):
    # 删除生成文件统一走 ConfirmDanger（workbench.file.delete），不得绕过预览/短语/版本校验
    reject_legacy_danger("workbench.file.delete")
    raise AssertionError("unreachable")


@exports_router.get("/uploads")
async def list_uploads(user: dict = Depends(current_user), limit: int = 50):
    """工作台文件列表里的“我的上传”：只列当前用户的上传文件，不含正文。"""
    lim = max(1, min(int(limit or 50), 200))
    rows = await fetch_all(
        "SELECT id,name,kind,mime,size,created_at,parse_state,parse_error FROM uploads "
        "WHERE user_id=? ORDER BY id DESC LIMIT ?", (int(user["id"]), lim))
    items = []
    for r in rows:
        name = str(r.get("name") or "未命名")
        suffix = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        items.append({
            "id": int(r["id"]), "name": name, "kind": suffix or str(r.get("kind") or "file"),
            "mime": str(r.get("mime") or ""), "size": int(r.get("size") or 0),
            "created_at": float(r.get("created_at") or 0),
            "parse_state": str(r.get("parse_state") or "done"),
            "parse_error": str(r.get("parse_error") or ""),
            "download_url": f"/api/chat/files/{int(r['id'])}",
            "preview_url": f"/api/files/uploads/{int(r['id'])}/preview",
        })
    return {"items": items, "total": len(items)}


@exports_router.get("/uploads/{file_id}/preview")
async def preview_upload(file_id: int, embed: bool = False, user: dict = Depends(current_user)):
    row = await attachments.get(int(user["id"]), int(file_id))
    if not row:
        raise error(404, "文件不存在", FILE_NOT_FOUND)
    path = attachments.upload_file_path(row)
    if path is None:
        raise error(403, "文件存储路径不合法", FILE_INVALID)
    if not path.exists():
        raise error(404, "文件已清理", FILE_CLEANED)
    name = str(row.get("name") or path.name)
    suffix = name.rsplit(".", 1)[-1].lower() if "." in name else (path.suffix.lstrip(".") or "txt")
    html = preview.html_for(path, suffix, name, f"/api/chat/files/{int(file_id)}", embed=embed)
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

