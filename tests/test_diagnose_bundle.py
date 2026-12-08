"""诊断包：脱敏规则、包内条目、密钥不出门、下载路径校验。"""
from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

from backend.config import DATA_DIR, LOG_DIR
from backend.services import diagnose_bundle

SECRETS = {
    "key": "sk-live-abcdef1234567890",
    "bearer": "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.payload.sig",
    "password": "password=Sup3rS3cret!",
    "email": "someone.private@example.com",
    "winpath": r"C:\Users\Alice\Documents\model.gguf",
}


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


def test_redact_text_covers_keys_bearer_password_email_and_user_paths():
    text = "\n".join(SECRETS.values())
    safe, count = diagnose_bundle.redact_text(text)
    assert count >= 5
    for raw in SECRETS.values():
        assert raw not in safe
    assert "sk-***" in safe
    assert "***@example.com" in safe
    assert "<用户>" in safe
    assert "password=***" in safe


def test_redact_obj_masks_secret_keys_structurally():
    cfg = {"port": 9100, "tunnel_token": "abc123def456", "smtp_password": "hunter2",
           "api_key": "sk-xyz9876543210", "models_dir": r"C:\Users\Bob\models"}
    safe, count = diagnose_bundle.redact_obj(cfg)
    assert safe["port"] == 9100
    assert safe["tunnel_token"] == "***"
    assert safe["smtp_password"] == "***"
    assert safe["api_key"] == "***"
    assert "Bob" not in safe["models_dir"]
    assert count >= 4


def test_bundle_endpoint_builds_zip_without_secrets(client, admin_token):
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log = LOG_DIR / "app.log"
    log.write_text(
        "启动 9100\n"
        f"provider key={SECRETS['key']}\n"
        f"Authorization: {SECRETS['bearer']}\n"
        f"{SECRETS['password']}\n"
        f"contact {SECRETS['email']}\n"
        f"load {SECRETS['winpath']}\n",
        encoding="utf-8",
    )

    r = client.post("/api/admin/diagnose/bundle", headers=auth(admin_token), json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["name"].startswith("diagnose-") and body["name"].endswith(".zip")
    assert body["redactions"] >= 4
    assert "diagnose.json" in body["entries"]
    assert "README.txt" in body["entries"]
    assert "config.json" in body["entries"]
    assert any(e.startswith("logs/app.log") for e in body["entries"])

    # 下载并解包：包里不能出现任何密钥原文
    got = client.get(f"/api/admin/diagnose/bundle/{body['name']}", headers=auth(admin_token))
    assert got.status_code == 200
    assert got.headers["content-type"].startswith("application/zip")
    zf = zipfile.ZipFile(io.BytesIO(got.content))
    joined = "\n".join(zf.read(n).decode("utf-8", "replace") for n in zf.namelist())
    for raw in SECRETS.values():
        assert raw not in joined
    assert "sk-***" in joined
    assert "已打码" in zf.read("README.txt").decode("utf-8")

    # 打包文件落在 data/exports/diag 下，且不会把数据库塞进去
    saved = Path(DATA_DIR) / "exports" / "diag" / body["name"]
    assert saved.is_file()
    assert not any(n.endswith(".db") or "workbench.db" in n for n in zf.namelist())


def test_bundle_download_rejects_path_traversal_and_missing(client, admin_token):
    headers = auth(admin_token)
    assert client.get("/api/admin/diagnose/bundle/../config.json", headers=headers).status_code == 404
    assert client.get("/api/admin/diagnose/bundle/diagnose-20200101-000000.zip",
                      headers=headers).status_code == 404


def test_bundle_route_requires_audit_permission():
    """诊断包里有日志与配置，权限映射必须落在 audit，而不是默认的 overview。"""
    from backend.security import permission_for_path

    assert permission_for_path("/api/admin/diagnose/bundle") == "audit"
    assert permission_for_path("/api/admin/diagnose/bundle/diagnose-20200101-000000.zip") == "audit"


def test_console_exposes_bundle_button_with_redaction_note():
    root = Path(__file__).resolve().parents[1]
    html = (root / "backend" / "console" / "index.html").read_text(encoding="utf-8")
    js = (root / "backend" / "console" / "panels" / "diagnose.js").read_text(encoding="utf-8")
    assert 'id="diagBundle"' in html
    assert "下载诊断包" in html
    assert "API Key、令牌、密码、邮箱、用户名会打码" in html
    assert "不含数据库、聊天正文和模型文件" in html
    assert "downloadDiagnoseBundle" in js
    assert "/api/admin/diagnose/bundle" in js
    assert "apiBlob" in js and "已下载" in js


def test_prune_keeps_only_latest_archives(tmp_path):
    out = tmp_path / "diag"
    out.mkdir()
    for i in range(7):
        p = out / f"diagnose-2020010{i}-000000.zip"
        p.write_bytes(b"x")
    diagnose_bundle._prune(out, keep=5)
    left = sorted(p.name for p in out.glob("diagnose-*.zip"))
    assert len(left) == 5
    assert left[-1] == "diagnose-20200106-000000.zip"
