"""Agent 模板（Workbench Agent Template Manifest）管理面。

导入只做 schema 校验与登记；批准后按清单生成（或更新）一条智能体，
用户端「智能体」下拉立刻可用。删除模板会连带删掉它生成的那条智能体。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from .danger import reject_legacy_danger
from ..db import audit
from ..errors import (AGENT_TEMPLATE_CONFLICT, AGENT_TEMPLATE_EXISTS, AGENT_TEMPLATE_INVALID,
                      AGENT_TEMPLATE_NOT_FOUND, AGENT_TEMPLATE_PATH_REQUIRED, error)
from ..security import admin_user
from ..services import agent_templates, mcp_store
from ..services.executor import run_blocking

router = APIRouter(prefix="/api/admin/agent-templates", tags=["agent-templates"])

# T27：模板服务的同步 sqlite3 写（approve/reject/import/delete，锁冲突时每次等 15 秒）
# 不能跑在事件循环上——否则同一循环里未 commit 的写事务会被一起卡住，写锁永远不释放。
# 统一搬进专用阻塞线程池，事务语义与超时不变。


class ImportBody(BaseModel):
    source: str = Field(default="", max_length=65536)
    overwrite: bool = False


class RejectBody(BaseModel):
    note: str = Field(default="", max_length=200)


def _fail(exc: Exception) -> Exception:
    text = str(exc) or exc.__class__.__name__
    if isinstance(exc, FileNotFoundError):
        return error(400, text, AGENT_TEMPLATE_PATH_REQUIRED)
    if isinstance(exc, FileExistsError):
        return error(400, text, AGENT_TEMPLATE_EXISTS)
    if isinstance(exc, KeyError):
        return error(404, "Agent 模板不存在", AGENT_TEMPLATE_NOT_FOUND)
    if isinstance(exc, ValueError):
        code = AGENT_TEMPLATE_CONFLICT if "同名智能体" in text or "占用" in text else AGENT_TEMPLATE_INVALID
        return error(400, text, code)
    return error(400, f"模板导入失败：{text}", AGENT_TEMPLATE_INVALID)


@router.get("")
async def list_templates(user: dict = Depends(admin_user)) -> dict[str, Any]:
    return {
        "items": await run_blocking(agent_templates.list_all),
        "schema": agent_templates.SCHEMA,
        "fields": sorted(agent_templates.TOP_KEYS),
        "limits": {
            "prompt": agent_templates.MAX_PROMPT,
            "description": agent_templates.MAX_DESCRIPTION,
            "skills": agent_templates.MAX_SKILLS,
            "suggestions": agent_templates.MAX_SUGGESTIONS,
            "manifest_kb": agent_templates.MAX_MANIFEST_BYTES // 1024,
            "dir": str(agent_templates.templates_dir()),
        },
        "sample": {
            "schema": agent_templates.SCHEMA,
            "slug": "research-analyst",
            "name": "投研助手",
            "description": "按行业拆解财报，先给结论再给证据",
            "avatar": "📈",
            "model": "",
            "system_prompt": "你是严谨的投研分析师。先给结论，再列证据和反例，数字必须标出处。",
            "skills": ["summary"],
            "tools": {"web": True, "kb": True, "docgen": "docx"},
            "greeting": "把公司或行业发我，我先拆成关键问题。",
            "suggestions": ["拆解这份年报", "对比两家同行"],
            "permissions": [],
            "version": "1.0.0",
            "author": "",
            "license": "MIT",
            "requires": {"min_context": 8192},
        },
    }


@router.get("/{slug}")
async def get_template(slug: str, user: dict = Depends(admin_user)) -> dict[str, Any]:
    item = await run_blocking(agent_templates.get, slug)
    if not item:
        raise error(404, "Agent 模板不存在", AGENT_TEMPLATE_NOT_FOUND)
    return item


@router.post("/import")
async def import_template(body: ImportBody, request: Request, user: dict = Depends(admin_user)) -> dict[str, Any]:
    if body.overwrite:
        reject_legacy_danger("admin.agent_template.import")
    source = (body.source or "").strip()
    if not source:
        raise error(400, "请填写模板 JSON 路径或直接粘贴清单", AGENT_TEMPLATE_PATH_REQUIRED)
    try:
        try:
            mcp_names = {row.get("name") for row in await mcp_store.list_rows()}
        except Exception:
            mcp_names = None
        item = await run_blocking(agent_templates.import_source, source,
                                  body.overwrite, mcp_names)
    except Exception as exc:  # noqa: BLE001
        raise _fail(exc) from exc
    await audit(user, "agent_template.import", item.get("name", ""),
                f"slug={item.get('slug')} warnings={len(item.get('warnings') or [])}")
    return item


@router.post("/{slug}/approve")
async def approve_template(slug: str, user: dict = Depends(admin_user)) -> dict[str, Any]:
    try:
        item = await run_blocking(agent_templates.approve, slug)
    except KeyError as exc:
        raise error(404, "Agent 模板不存在", AGENT_TEMPLATE_NOT_FOUND) from exc
    except ValueError as exc:
        raise _fail(exc) from exc
    await audit(user, "agent_template.approve", item.get("name", slug),
                f"agent_id={item.get('agent_id')}")
    return item


@router.post("/{slug}/reject")
async def reject_template(slug: str, body: RejectBody,
                          user: dict = Depends(admin_user)) -> dict[str, Any]:
    try:
        item = await run_blocking(agent_templates.reject, slug, body.note)
    except KeyError as exc:
        raise error(404, "Agent 模板不存在", AGENT_TEMPLATE_NOT_FOUND) from exc
    await audit(user, "agent_template.reject", item.get("name", slug), body.note[:200])
    return item


@router.delete("/{slug}")
async def delete_template(slug: str, request: Request, user: dict = Depends(admin_user)) -> dict[str, Any]:
    reject_legacy_danger("admin.agent_template.delete")
    item = await run_blocking(agent_templates.get, slug)
    if not item:
        raise error(404, "Agent 模板不存在", AGENT_TEMPLATE_NOT_FOUND)
    await run_blocking(agent_templates.delete, slug)
    await audit(user, "agent_template.delete", item["name"],
                f"slug={slug} agent_id={item.get('agent_id')}")
    return {"deleted": slug}
