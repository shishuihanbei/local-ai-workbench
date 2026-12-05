"""国际化骨架接口：读可用语言与目录，管理员可切换界面语言。"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from ..errors import (
    LANGUAGE_UNSUPPORTED, error,
)
from ..config import load_config, save_config
from ..db import audit
from ..security import admin_user
from ..services import i18n

router = APIRouter(prefix="/api/i18n", tags=["i18n"])


@router.get("/locales")
async def locales():
    """公开只读：当前语言、可选语言清单与合并后的消息目录。"""
    cfg = load_config()
    current = i18n.current_locale(cfg)
    return {
        "current": current,
        "locales": i18n.available(),
        "catalog": i18n.get_catalog(current),
        # 整页翻译表（中文原文 → 译文）。默认语言下为空表，前端不做任何替换。
        "dict": i18n.load_dict(current),
        # 拼接文案模板表（中文模式 → 译文），给「已选 3 个」这类运行时文案用。
        "tpl": i18n.load_templates(current),
        # 片段词表：界面里被拼进英文旁边的中文小标签（独显 / 运行中 / 未安装…）。
        "parts": i18n.load_parts(current),
    }


class LocaleBody(BaseModel):
    locale: str


@router.patch("/admin/locale")
async def set_locale(body: LocaleBody, user: dict = Depends(admin_user)):
    code = i18n.resolve(body.locale)
    if code is None:
        raise error(400, "不支持的界面语言", LANGUAGE_UNSUPPORTED)
    if not i18n.ready(code):
        raise error(400, "这个语言的界面文案还没翻完，切过去会半中半英，暂时只提供简体中文",
                    LANGUAGE_UNSUPPORTED)
    cfg = load_config()
    cfg["app_locale"] = code
    save_config(cfg)
    await audit(user, "i18n.locale", detail=f"locale={code}")
    return {"ok": True, "current": code, "locales": i18n.available()}
