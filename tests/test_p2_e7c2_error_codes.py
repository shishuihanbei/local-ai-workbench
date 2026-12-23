"""P2-E7 续：系统设置 / 备份 / 部署平台 / 模型管理错误码。"""
from __future__ import annotations

from pathlib import Path

from backend import errors
from backend.routers import system as system_router
from backend.routers import models as models_router

ROOT = Path(__file__).resolve().parents[1]


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


def test_no_plain_http_exception_left():
    for mod in (system_router, models_router):
        src = Path(mod.__file__).read_text(encoding="utf-8")
        # models.py 保留两处 detail 为 dict 的 model_busy 结构化抛错，不算裸抛字符串
        assert "HTTPException(400" not in src, mod.__name__
        assert "HTTPException(404" not in src, mod.__name__
        assert "HTTPException(413" not in src, mod.__name__
        assert "HTTPException(507" not in src, mod.__name__
        assert "from ..errors import" in src


def test_new_codes_catalogued():
    codes = list(errors.BUSINESS_CODES)
    assert len(codes) == len(set(codes))
    expected = [
        errors.LOG_NOT_FOUND, errors.CONFIG_INVALID, errors.BACKUP_PACKAGE_FAILED,
        errors.BACKUP_NOT_FOUND, errors.BACKUP_FILE_INVALID, errors.BACKUP_TOO_LARGE,
        errors.AUTOSTART_FAILED, errors.SHORTCUT_FAILED, errors.PLATFORM_UNKNOWN,
        errors.WEBSEARCH_PARAM_INVALID, errors.WEBSEARCH_DISABLED, errors.WEBSEARCH_FAILED,
        errors.MODEL_NOT_FOUND, errors.MODEL_NOT_DOWNLOADED, errors.MODEL_DOWNLOAD_INCOMPLETE,
        errors.MODEL_NO_DOWNLOAD_SOURCE, errors.ENGINE_NOT_READY, errors.MODEL_DOWNLOAD_FAILED,
        errors.DISK_INSUFFICIENT, errors.MODEL_CANCEL_NOT_SUPPORTED,
        errors.LOCAL_DEPLOY_DISABLED, errors.MODEL_STANDALONE_ENGINE,
        errors.MODEL_START_FAILED, errors.MODEL_TYPE_UNSUPPORTED,
        errors.MODEL_FILE_TOO_LARGE, errors.MODEL_DOWNLOAD_ACTIVE,
        errors.MODEL_COPY_PRESENT, errors.MODEL_REMOVE_FAILED,
    ]
    for code in expected:
        assert code in codes
        assert code in errors.CODE_LABELS


def test_system_endpoint_codes(client, admin_token):
    r = client.get("/api/system/logs?file=no-such-log", headers=auth(admin_token))
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.LOG_NOT_FOUND

    r = client.get("/api/system/backups/no-such-backup.zip", headers=auth(admin_token))
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.BACKUP_NOT_FOUND

    r = client.put("/api/system/websearch", headers=auth(admin_token),
                   json={"max_sources": 99})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.WEBSEARCH_PARAM_INVALID

    r = client.get("/api/system/local-platforms/no-such-platform/progress",
                   headers=auth(admin_token))
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.PLATFORM_UNKNOWN


def test_model_not_found_code(client, admin_token):
    r = client.post("/api/models/no-such-model/download", headers=auth(admin_token))
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.MODEL_NOT_FOUND

    r = client.delete("/api/models/no-such-model", headers=auth(admin_token))
    assert r.status_code == 409, r.text
    assert r.json()["code"] == "danger_confirmation_required"
    r = client.post("/api/danger/preview", headers=auth(admin_token), json={
        "operation": "admin.model.delete", "target_id": "no-such-model", "payload": {}})
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.MODEL_NOT_FOUND
