"""P2-E7 续：资料库与长期记忆改用业务错误码，前端按 code 回列表。"""
from __future__ import annotations

import io
from pathlib import Path

from backend import errors
from backend.routers import library as library_router
from backend.routers import memory as memory_router
from backend.routers import my_memory as my_memory_router

ROOT = Path(__file__).resolve().parents[1]


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


def test_no_plain_http_exception_left():
    for mod in (library_router, memory_router, my_memory_router):
        src = Path(mod.__file__).read_text(encoding="utf-8")
        assert "HTTPException(" not in src, mod.__name__
        assert "from ..errors import" in src, mod.__name__


def test_new_codes_are_catalogued():
    ids = list(errors.BUSINESS_CODES)
    assert len(ids) == len(set(ids)), "业务码重复"
    for code in (errors.LIBRARY_DOC_NOT_FOUND, errors.LIBRARY_QUOTA_EXCEEDED,
                 errors.LIBRARY_CONTENT_REQUIRED, errors.LIBRARY_BACKUP_INVALID,
                 errors.MEMORY_NOT_FOUND, errors.MEMORY_CONTENT_REQUIRED,
                 errors.USER_NOT_FOUND):
        assert code in ids
        assert code in errors.CODE_LABELS
    rows = {x["code"]: x for x in errors.catalog()}
    assert rows[errors.LIBRARY_BACKUP_INVALID]["label"] == "资料库备份文件不合法"
    assert rows[errors.USER_NOT_FOUND]["label"] == "用户不存在"


def test_library_doc_not_found(client, admin_token):
    r = client.get("/api/library/doc/987654", headers=auth(admin_token))
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.LIBRARY_DOC_NOT_FOUND

    r = client.patch("/api/library/987654", headers=auth(admin_token), json={"title": "x"})
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.LIBRARY_DOC_NOT_FOUND

    r = client.delete("/api/library/987654", headers=auth(admin_token))
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.LIBRARY_DOC_NOT_FOUND


def test_library_backup_invalid(client, admin_token):
    r = client.post("/api/library/restore", headers=auth(admin_token),
                    files={"file": ("lib.txt", io.BytesIO(b"{}"), "text/plain")})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.LIBRARY_BACKUP_INVALID

    r = client.post("/api/library/restore", headers=auth(admin_token),
                    files={"file": ("lib.json", io.BytesIO(b"{bad"), "application/json")})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.LIBRARY_BACKUP_INVALID


def test_library_content_and_quota(client, admin_token, monkeypatch):
    r = client.post("/api/library/text", headers=auth(admin_token),
                    data={"title": "标题", "content": "  "})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.LIBRARY_CONTENT_REQUIRED

    monkeypatch.setattr(library_router, "MAX_PERSONAL_DOCS", 0)
    r = client.post("/api/my/library/text", headers=auth(admin_token),
                    data={"title": "个人资料", "content": "正常正文"})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.LIBRARY_QUOTA_EXCEEDED


def test_my_library_doc_not_found(client, admin_token):
    r = client.get("/api/my/library/doc/987654", headers=auth(admin_token))
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.LIBRARY_DOC_NOT_FOUND

    r = client.delete("/api/my/library/987654", headers=auth(admin_token))
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.LIBRARY_DOC_NOT_FOUND


def test_memory_user_and_content_codes(client, admin_token):
    r = client.post("/api/admin/memory/items", headers=auth(admin_token),
                    json={"content": "我喜欢喝美式咖啡", "user_id": 987654})
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.USER_NOT_FOUND

    r = client.post("/api/admin/memory/items", headers=auth(admin_token),
                    json={"content": "  "})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.MEMORY_CONTENT_REQUIRED


def test_memory_not_found_codes(client, admin_token):
    r = client.delete("/api/admin/memory/items/987654", headers=auth(admin_token))
    assert r.status_code == 409 and r.json()["code"] == "danger_confirmation_required"
    r = client.post("/api/danger/preview", headers=auth(admin_token), json={
        "operation": "admin.memory.delete", "target_id": "987654", "payload": {}})
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.MEMORY_NOT_FOUND

    r = client.delete("/api/my/memory/items/987654", headers=auth(admin_token))
    assert r.status_code in (404, 409)
    r = client.post("/api/danger/preview", headers=auth(admin_token), json={
        "operation": "my.memory.delete", "target_id": "987654", "payload": {}})
    assert r.status_code == 404, r.text
    assert r.json()["code"] == errors.MEMORY_NOT_FOUND


def test_my_memory_content_code(client, admin_token):
    r = client.post("/api/my/memory/items", headers=auth(admin_token), json={"content": ""})
    assert r.status_code == 400, r.text
    assert r.json()["code"] == errors.MEMORY_CONTENT_REQUIRED


def test_frontend_branches_on_new_codes():
    src = (ROOT / "backend" / "console" / "panels" / "content.js").read_text(encoding="utf-8")
    for code in ("library_doc_not_found", "memory_content_required", "memory_not_found"):
        assert f'"{code}"' in src
    assert "已刷新" in src
