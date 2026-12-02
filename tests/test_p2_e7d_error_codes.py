"""P2-E7 收口批次（0.10.35.0）：剩余小路由错误码。"""
from __future__ import annotations

from pathlib import Path

from backend import errors
from backend.routers import (
    apikeys, branding, cluster, database, engines, front, i18n, onboarding,
    ops, plugins, prompts, update, upload_admin, workbench,
)

ROOT = Path(__file__).resolve().parents[1]


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


ROUTERS = [
    workbench, prompts, ops, upload_admin, update, database, front, cluster,
    engines, apikeys, plugins, onboarding, i18n, branding,
]


def test_no_plain_http_exception_left():
    for mod in ROUTERS:
        src = Path(mod.__file__).read_text(encoding="utf-8")
        assert "HTTPException(" not in src, mod.__name__
        assert "from ..errors import" in src


def test_new_codes_catalogued():
    codes = list(errors.BUSINESS_CODES)
    assert len(codes) == len(set(codes))
    expected = [
        errors.TASK_RULE_INVALID, errors.TASK_TIME_INVALID, errors.SHORTCUT_INVALID,
        errors.SKILL_UNAVAILABLE, errors.PLUGIN_UNSUPPORTED, errors.WORKBENCH_NOT_FOUND,
        errors.WORKBENCH_SHARE_NOT_FOUND, errors.WORKBENCH_SHARE_EXPIRED,
        errors.SCHEDULED_TASK_NOT_FOUND, errors.TASK_TIME_PASSED, errors.TASK_CONFLICT,
        errors.PROMPT_NOT_FOUND, errors.PROMPT_ASSET_INVALID, errors.AGENT_PROMPT_READONLY,
        errors.PROMPT_NO_DEFAULT, errors.PROMPT_VERSION_UNSUPPORTED,
        errors.PROMPT_VERSION_NOT_FOUND, errors.TUNNEL_CONFIG_INVALID,
        errors.TUNNEL_UNKNOWN_PROVIDER, errors.TUNNEL_MODE_INVALID,
        errors.TUNNEL_TARGET_INVALID, errors.TUNNEL_START_FAILED,
        errors.UPLOAD_TASK_NOT_FOUND, errors.UPLOAD_PENDING_EMPTY, errors.UPLOAD_CONFLICT,
        errors.UPLOAD_PARSE_FAILED, errors.ATTACHMENT_NOT_FOUND, errors.ATTACHMENT_SOURCE_MISSING,
        errors.UPDATE_CHECK_FAILED, errors.UPDATE_NO_SKIPPABLE, errors.UPDATE_CONFLICT,
        errors.UPDATE_NO_RELEASE, errors.DB_MIGRATION_INVALID, errors.DB_EXPORT_ONLY,
        errors.DB_MIGRATION_RUNNING, errors.DB_MIGRATION_PRECHECK_FAILED,
        errors.DB_MIGRATION_TASK_NOT_FOUND, errors.FRONT_ICON_INVALID,
        errors.FRONT_ICON_NOT_FOUND, errors.CLUSTER_NODE_INVALID,
        errors.CLUSTER_NODE_NOT_FOUND, errors.ENGINE_UNKNOWN, errors.ENGINE_CONFIG_INVALID,
        errors.APIKEY_INVALID, errors.APIKEY_NOT_FOUND, errors.PLUGIN_NOT_FOUND,
        errors.ONBOARDING_START_FAILED, errors.LANGUAGE_UNSUPPORTED, errors.LOGO_NOT_UPLOADED,
    ]
    for code in expected:
        assert code in codes, code
        assert code in errors.CODE_LABELS, code


def test_prompt_not_found(client, admin_token):
    r = client.get("/api/admin/prompts/__no_such_asset__", headers=auth(admin_token))
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.PROMPT_NOT_FOUND


def test_cluster_node_not_found(client, admin_token):
    r = client.post("/api/admin/cluster/nodes/987654/test", headers=auth(admin_token))
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.CLUSTER_NODE_NOT_FOUND


def test_apikey_not_found(client, admin_token):
    r = client.delete("/api/api-keys/987654", headers=auth(admin_token))
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.APIKEY_NOT_FOUND


def test_plugin_not_found(client, admin_token):
    r = client.patch("/api/admin/plugins/no-such-plugin", headers=auth(admin_token), json={"enabled": True})
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.PLUGIN_NOT_FOUND


def test_workbench_share_not_found(client):
    r = client.get("/api/workbench/shares/no-such-token")
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.WORKBENCH_SHARE_NOT_FOUND


def test_logo_not_uploaded(client):
    r = client.get("/api/branding/logo")
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.LOGO_NOT_UPLOADED


def test_language_unsupported(client, admin_token):
    r = client.patch("/api/i18n/admin/locale", headers=auth(admin_token), json={"locale": "xx"})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.LANGUAGE_UNSUPPORTED
