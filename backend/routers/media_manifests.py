"""媒体清单管理面：模型清单 / 工作流清单的导入、体检、启用与删除。

导入即 `pending`，工作流启用前会用体检结果挡一道：含未知 custom node 或联网
输入的，必须先改节点或换清单，不给人「点一下就跑」的机会。
"""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from .danger import reject_legacy_danger
from ..db import audit
from ..errors import (MEDIA_MANIFEST_INVALID, MEDIA_MANIFEST_NOT_FOUND, MEDIA_WORKFLOW_UNSAFE,
                      error)
from ..security import admin_user
from ..services import media_manifest

router = APIRouter(prefix="/api/admin/media/manifests", tags=["media-manifests"])


class ImportBody(BaseModel):
    kind: str = Field(default="workflow", max_length=10)
    manifest: dict[str, Any]
    status: str = Field(default="pending", max_length=10)


class StatusBody(BaseModel):
    status: str = Field(..., max_length=10)
    note: str = Field(default="", max_length=200)


class InspectBody(BaseModel):
    workflow: dict[str, Any]


def _fail(exc: Exception) -> Exception:
    text = str(exc) or exc.__class__.__name__
    if isinstance(exc, KeyError):
        return error(404, "没有这个清单", MEDIA_MANIFEST_NOT_FOUND)
    if "不能启用" in text or "联网" in text:
        return error(400, text, MEDIA_WORKFLOW_UNSAFE)
    return error(400, text, MEDIA_MANIFEST_INVALID)


@router.get("")
async def list_manifests(kind: str = "", user: dict = Depends(admin_user)) -> dict[str, Any]:
    rows = await media_manifest.list_rows(kind)
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["kind"]] = counts.get(row["kind"], 0) + 1
    return {"items": rows, "counts": counts}


@router.post("/inspect")
async def inspect(body: InspectBody, user: dict = Depends(admin_user)) -> dict[str, Any]:
    """只看体检结果，不落库：给导入页做「先看看它想干什么」。"""
    try:
        return {"ok": True, "inspection": media_manifest.inspect_workflow(body.workflow)}
    except Exception as exc:
        raise _fail(exc) from exc


@router.post("/import")
async def import_manifest(body: ImportBody,
                          user: dict = Depends(admin_user)) -> dict[str, Any]:
    try:
        normalized = media_manifest.normalize(body.kind, body.manifest)
    except Exception as exc:
        raise _fail(exc) from exc
    if await media_manifest.get_by_slug(body.kind, normalized["slug"]):
        reject_legacy_danger("admin.media.manifest.import")
    try:
        item = await media_manifest.save(body.kind, body.manifest, body.status)
    except Exception as exc:
        raise _fail(exc) from exc
    await audit(user, "media.manifest.import", f"{body.kind}:{item['slug']}",
                json.dumps({"status": item["status"],
                            "warnings": (item.get("inspection") or {}).get("warnings")},
                           ensure_ascii=False))
    return {"ok": True, "item": item}


@router.post("/{manifest_id}/status")
async def set_status(manifest_id: int, body: StatusBody,
                     user: dict = Depends(admin_user)) -> dict[str, Any]:
    try:
        item = await media_manifest.set_status(int(manifest_id), body.status, body.note)
    except Exception as exc:
        raise _fail(exc) from exc
    await audit(user, "media.manifest.status", str(int(manifest_id)),
                json.dumps({"status": body.status, "note": body.note}, ensure_ascii=False))
    return {"ok": True, "item": item}


@router.delete("/{manifest_id}")
async def delete_manifest(manifest_id: int, request: Request,
                          user: dict = Depends(admin_user)) -> dict[str, Any]:
    reject_legacy_danger("admin.media.manifest.delete")
    row = await media_manifest.get(int(manifest_id))
    if not row:
        raise error(404, "没有这个清单", MEDIA_MANIFEST_NOT_FOUND)
    await media_manifest.delete(int(manifest_id))
    await audit(user, "media.manifest.delete", f"{row['kind']}:{row['slug']}")
    return {"ok": True}
