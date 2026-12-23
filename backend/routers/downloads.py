"""下载任务接口：建任务、暂停继续取消、限速设置、任务列表。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from ..config import default_models_dir, load_config
from ..db import audit
from ..security import admin_user
from .danger import reject_legacy_danger
from ..services import downloader

router = APIRouter(prefix="/api/admin/downloads", tags=["downloads"])


class SourceBody(BaseModel):
    kind: str = "https"
    url: str = ""
    repo: str = ""
    tag: str = ""
    asset: str = ""
    file: str = ""
    revision: str = ""


class CreateBody(BaseModel):
    source: SourceBody
    filename: str = ""
    dest_dir: str = ""
    sha256: str = ""


class SettingsBody(BaseModel):
    mode: str = Field("unlimited", pattern="^(unlimited|percent|mbps)$")
    value: float = 0


@router.get("")
async def list_downloads(user: dict = Depends(admin_user)):
    data = downloader.list_tasks()
    data["default_dir"] = str(_default_dir())
    return data


def _default_dir() -> Path:
    cfg = load_config()
    return Path(cfg.get("models_dir") or default_models_dir())


@router.post("")
async def create(body: CreateBody, user: dict = Depends(admin_user)):
    source: dict[str, Any] = {k: v for k, v in body.source.model_dump().items() if v not in ("", None)}
    if not source.get("url") and not source.get("repo"):
        raise HTTPException(status_code=400, detail="要么给 url，要么给 repo")
    filename = body.filename or _name_from(source)
    if not filename:
        raise HTTPException(status_code=400, detail="无法确定文件名，请填写 filename")
    try:
        filename = downloader.safe_filename(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    dest_dir = Path(body.dest_dir) if body.dest_dir else _default_dir()
    dest = dest_dir / filename
    try:
        task = downloader.create(source, str(dest), filename, body.sha256)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await audit(user, "downloads.create", target=task["id"], detail=filename)
    return task


def _name_from(source: dict[str, Any]) -> str:
    if source.get("asset"):
        return str(source["asset"])
    if source.get("file"):
        return str(source["file"]).split("/")[-1]
    url = str(source.get("url") or "").split("?")[0]
    return url.rstrip("/").split("/")[-1] if url else ""


@router.post("/{task_id}/pause")
async def pause(task_id: str, user: dict = Depends(admin_user)):
    return _op(task_id, downloader.pause, user, "pause")


@router.post("/{task_id}/resume")
async def resume(task_id: str, user: dict = Depends(admin_user)):
    return _op(task_id, downloader.resume, user, "resume")


@router.post("/{task_id}/cancel")
async def cancel(task_id: str, user: dict = Depends(admin_user)):
    return _op(task_id, downloader.cancel, user, "cancel")


@router.delete("/{task_id}")
async def remove(task_id: str, request: Request, user: dict = Depends(admin_user)):
    reject_legacy_danger("admin.download.delete")
    if not downloader.remove(task_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    await audit(user, "downloads.remove", target=task_id)
    return {"ok": True}


def _op(task_id: str, fn, user: dict, action: str):
    try:
        task = fn(task_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="任务不存在") from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return task


@router.post("/settings")
async def settings(body: SettingsBody, user: dict = Depends(admin_user)):
    data = downloader.save_settings(body.mode, body.value)
    await audit(user, "downloads.settings", detail=f"{body.mode}:{body.value}")
    return data
