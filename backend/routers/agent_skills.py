"""Agent Skill 管理面：导入、清单、审批、启停、删除。

导入只解析和登记，脚本不执行；审批决定「能不能在聊天里用这个技能」，
权限清单记录作者声明和管理员勾选，供界面展示和审计。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from ..db import audit
from ..errors import (AGENT_SKILL_EXISTS, AGENT_SKILL_IMPORT_FAILED, AGENT_SKILL_INVALID,
                      AGENT_SKILL_NOT_FOUND, AGENT_SKILL_PATH_REQUIRED, AGENT_SKILL_STATUS_INVALID,
                      error)
from ..security import admin_user
from ..services import agent_skills, skills
from .danger import reject_legacy_danger

router = APIRouter(prefix="/api/admin/agent-skills", tags=["agent-skills"])


class ImportBody(BaseModel):
    path: str = Field(default="", max_length=1000)
    overwrite: bool = False


class ApproveBody(BaseModel):
    granted: list[str] = Field(default_factory=list)


class RejectBody(BaseModel):
    note: str = Field(default="", max_length=200)


class ToggleBody(BaseModel):
    enabled: bool


def _fail(exc: Exception) -> Exception:
    """把服务层的异常翻成带错误码的 400/404。"""
    text = str(exc) or exc.__class__.__name__
    if isinstance(exc, FileNotFoundError):
        return error(400, text, AGENT_SKILL_PATH_REQUIRED)
    if isinstance(exc, FileExistsError):
        return error(400, text, AGENT_SKILL_EXISTS)
    if isinstance(exc, KeyError):
        return error(404, "Agent Skill 不存在", AGENT_SKILL_NOT_FOUND)
    if isinstance(exc, ValueError):
        return error(400, text, AGENT_SKILL_INVALID)
    return error(400, f"导入失败：{text}", AGENT_SKILL_IMPORT_FAILED)


@router.get("")
async def list_agent_skills(user: dict = Depends(admin_user)) -> dict[str, Any]:
    items = agent_skills.list_all()
    for item in items:
        item["missing"] = agent_skills.missing_files(item)
    return {
        "items": items,
        "permissions": [{"key": k, "label": v} for k, v in agent_skills.PERMISSIONS.items()],
        "limits": {
            "files": agent_skills.MAX_FILES,
            "total_mb": agent_skills.MAX_TOTAL_BYTES // (1024 * 1024),
            "single_mb": agent_skills.MAX_SINGLE_BYTES // (1024 * 1024),
            "dir": str(agent_skills.skills_dir()),
        },
    }


@router.get("/{slug}")
async def get_agent_skill(slug: str, user: dict = Depends(admin_user)) -> dict[str, Any]:
    item = agent_skills.get(slug)
    if not item:
        raise error(404, "Agent Skill 不存在", AGENT_SKILL_NOT_FOUND)
    item["missing"] = agent_skills.missing_files(item)
    return item


@router.post("/import")
async def import_agent_skill(body: ImportBody, user: dict = Depends(admin_user)) -> dict[str, Any]:
    if body.overwrite:
        from .danger import reject_legacy_danger
        reject_legacy_danger("admin.agent_skill.import")
    path = (body.path or "").strip().strip('"')
    if not path:
        raise error(400, "请填写 Agent Skill 目录或压缩包路径", AGENT_SKILL_PATH_REQUIRED)
    try:
        item = agent_skills.import_path(path, overwrite=body.overwrite)
    except Exception as exc:  # noqa: BLE001 - 统一翻译成带错误码的响应
        raise _fail(exc) from exc
    await audit(user, "agent_skill.import", item["name"], f"slug={item['slug']} from={path[:200]}")
    skills.reload_agent_skills()
    item["missing"] = agent_skills.missing_files(item)
    return item


@router.post("/{slug}/approve")
async def approve_agent_skill(slug: str, body: ApproveBody,
                              user: dict = Depends(admin_user)) -> dict[str, Any]:
    try:
        agent_skills.approve(slug, body.granted)
    except KeyError as exc:
        raise error(404, "Agent Skill 不存在", AGENT_SKILL_NOT_FOUND) from exc
    item = agent_skills.get(slug) or {}
    await audit(user, "agent_skill.approve", item.get("name", slug),
                f"granted={body.granted}")
    skills.reload_agent_skills()
    return item


@router.post("/{slug}/reject")
async def reject_agent_skill(slug: str, body: RejectBody, request: Request,
                             user: dict = Depends(admin_user)) -> dict[str, Any]:
    reject_legacy_danger("admin.agent_skill.reject")
    try:
        agent_skills.reject(slug, body.note)
    except KeyError as exc:
        raise error(404, "Agent Skill 不存在", AGENT_SKILL_NOT_FOUND) from exc
    item = agent_skills.get(slug) or {}
    await audit(user, "agent_skill.reject", item.get("name", slug), body.note[:200])
    skills.reload_agent_skills()
    return item


@router.post("/{slug}/enabled")
async def toggle_agent_skill(slug: str, body: ToggleBody,
                             user: dict = Depends(admin_user)) -> dict[str, Any]:
    try:
        agent_skills.set_enabled(slug, body.enabled)
    except KeyError as exc:
        raise error(404, "Agent Skill 不存在", AGENT_SKILL_NOT_FOUND) from exc
    except ValueError as exc:
        raise error(400, str(exc), AGENT_SKILL_STATUS_INVALID) from exc
    item = agent_skills.get(slug) or {}
    await audit(user, "agent_skill.toggle", item.get("name", slug),
                "enabled" if body.enabled else "disabled")
    skills.reload_agent_skills()
    return item


@router.delete("/{slug}")
async def delete_agent_skill(slug: str, request: Request,
                             user: dict = Depends(admin_user)) -> dict[str, Any]:
    reject_legacy_danger("admin.agent_skill.delete")
    item = agent_skills.get(slug)
    if not item:
        raise error(404, "Agent Skill 不存在", AGENT_SKILL_NOT_FOUND)
    agent_skills.delete(slug)
    await audit(user, "agent_skill.delete", item["name"], f"slug={slug} path={item['path']}")
    skills.reload_agent_skills()
    return {"deleted": slug}
