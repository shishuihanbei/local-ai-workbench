"""P2-E7 续：管理面（供应商/技能/敏感词/工具/MCP）与协作域错误码。"""
from __future__ import annotations

from pathlib import Path

from backend import errors
from backend.routers import admin as admin_router
from backend.routers import collab as collab_router

ROOT = Path(__file__).resolve().parents[1]


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


def test_no_plain_http_exception_left():
    for mod in (admin_router, collab_router):
        src = Path(mod.__file__).read_text(encoding="utf-8")
        assert "HTTPException(" not in src, mod.__name__
        assert "from ..errors import" in src


def test_new_codes_catalogued():
    codes = list(errors.BUSINESS_CODES)
    assert len(codes) == len(set(codes))
    expected = [
        errors.AUDIT_RECORD_NOT_FOUND, errors.TRACE_ID_REQUIRED, errors.TRACE_NOT_FOUND,
        errors.PROVIDER_NAME_TAKEN, errors.PROVIDER_NOT_FOUND, errors.PROVIDER_NO_MODELS,
        errors.PROVIDER_CONFIG_INVALID, errors.SKILL_NAME_REQUIRED, errors.SKILL_BUILTIN_DUP,
        errors.SKILL_ICON_INVALID, errors.SKILL_NAME_TAKEN, errors.SKILL_NOT_FOUND,
        errors.CONTACT_EMAIL_INVALID, errors.BRANDING_LOGO_INVALID,
        errors.SENSITIVE_WORD_REQUIRED, errors.SENSITIVE_WORD_TOO_LONG,
        errors.SENSITIVE_ACTION_INVALID, errors.SENSITIVE_WORD_DUP,
        errors.SENSITIVE_WORD_NOT_FOUND, errors.PROMPT_REQUIRED, errors.ASSISTANT_NOT_FOUND,
        errors.TOOL_CONFIG_INVALID, errors.TOOL_NOT_FOUND, errors.MCP_CONFIG_INVALID,
        errors.MCP_SERVER_NOT_FOUND, errors.MCP_CONNECT_FAILED, errors.IMAGE_CONFIG_INVALID,
        errors.FIELD_REQUIRED, errors.FIELD_TOO_LONG, errors.VISIBILITY_INVALID,
        errors.NOTICE_LEVEL_INVALID, errors.TICKET_STATUS_INVALID, errors.TICKET_PRIORITY_INVALID,
        errors.AGENT_NAME_TAKEN, errors.AGENT_NOT_FOUND, errors.SQUAD_NAME_TAKEN,
        errors.SQUAD_OWNER_NOT_FOUND, errors.SQUAD_NOT_FOUND, errors.MEMBER_NOT_FOUND,
        errors.MEMBER_ROLE_INVALID, errors.SQUAD_OWNER_PROTECTED, errors.NOTICE_NOT_FOUND,
        errors.TICKET_NOT_FOUND, errors.TICKET_ASSIGNEE_NOT_FOUND, errors.SHARE_NOT_FOUND,
        errors.SQUAD_FORBIDDEN, errors.SHARE_NOT_OWNED, errors.DIALOG_NOT_SHARED,
        errors.SHARE_INVALID, errors.SHARE_NOT_ACCESSIBLE,
    ]
    for code in expected:
        assert code in codes
        assert code in errors.CODE_LABELS


def test_admin_endpoint_codes(client, admin_token):
    r = client.get("/api/admin/requests/987654", headers=auth(admin_token))
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.AUDIT_RECORD_NOT_FOUND

    r = client.get("/api/admin/trace/no-such-trace", headers=auth(admin_token))
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.TRACE_NOT_FOUND

    r = client.patch("/api/admin/tools/987654", headers=auth(admin_token), json={})
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.TOOL_NOT_FOUND

    r = client.patch("/api/admin/mcp/987654", headers=auth(admin_token), json={})
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.MCP_SERVER_NOT_FOUND


def test_collab_endpoint_codes(client, admin_token):
    r = client.get("/api/squads/987654", headers=auth(admin_token))
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.SQUAD_NOT_FOUND

    r = client.get("/api/tickets/987654", headers=auth(admin_token))
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.TICKET_NOT_FOUND

    r = client.get("/api/shares/no-such-token", headers=auth(admin_token))
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.SHARE_NOT_ACCESSIBLE
