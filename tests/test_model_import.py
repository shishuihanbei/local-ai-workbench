"""外部模型导入：只登记路径、不复制文件，坏文件与重复导入要被挡住。"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from backend.config import DB_PATH, load_config
from backend.services import model_import
from tests.conftest import auth, run_danger


def _gguf(path: Path, size: int = 4096):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"GGUF" + b"\x00" * (size - 4))
    return path


def _db():
    return sqlite3.connect(str(DB_PATH))


def test_detect_quant_and_label():
    assert model_import.detect_quant("Qwen2.5-7B-Instruct-Q4_K_M.gguf") == "Q4_K_M"
    assert model_import.detect_quant("llama-3-8b.Q5_K_S.gguf") == "Q5_K_S"
    assert model_import.detect_quant("phi-4-mini-Q8_0.gguf") == "Q8_0"
    assert model_import.detect_quant("plain-name.gguf") == ""
    label = model_import.suggest_label(Path("Qwen2.5-7B-Instruct-Q4_K_M.gguf"))
    assert label == "Qwen2.5-7B-Instruct"


def test_guess_category():
    assert model_import.guess_category("Qwen2.5-Coder-7B-Q4_K_M.gguf") == "code"
    assert model_import.guess_category("Qwen2.5-VL-7B-Q4_K_M.gguf") == "vision"
    assert model_import.guess_category("Qwen2.5-7B-Q4_K_M.gguf") == "text"


def test_inspect_rejects_non_gguf_and_empty(tmp_path):
    fake = tmp_path / "readme.gguf"
    fake.write_text("not a gguf", encoding="utf-8")
    info = model_import.inspect_file(fake)
    assert info["valid"] is False and "GGUF" in info["reason"]

    empty = tmp_path / "empty.gguf"
    empty.write_bytes(b"")
    assert model_import.inspect_file(empty)["valid"] is False

    good = _gguf(tmp_path / "ok-Q4_K_M.gguf")
    assert model_import.inspect_file(good)["valid"] is True


def test_scan_marks_already_and_respects_recursive(tmp_path):
    top = _gguf(tmp_path / "a-Q4_K_M.gguf")
    nested = _gguf(tmp_path / "sub" / "b-Q5_K_M.gguf")
    res = model_import.scan(str(tmp_path), recursive=True, known={str(top)})
    assert res["ok"] is True
    flags = {Path(x["path"]).name: x["already"] for x in res["items"]}
    assert flags == {"a-Q4_K_M.gguf": True, "b-Q5_K_M.gguf": False}

    shallow = model_import.scan(str(tmp_path), recursive=False)
    assert [Path(x["path"]).name for x in shallow["items"]] == ["a-Q4_K_M.gguf"]

    single = model_import.scan(str(nested), recursive=False)
    assert len(single["items"]) == 1 and single["items"][0]["valid"] is True


def test_scan_missing_path(tmp_path):
    res = model_import.scan(str(tmp_path / "nope"))
    assert res["ok"] is False and res["items"] == []


def test_import_endpoint_registers_without_moving_file(client, admin_token, tmp_path):
    src = _gguf(tmp_path / "ext" / "Qwen2.5-7B-Instruct-Q4_K_M.gguf", 2048)
    token = auth(admin_token)
    scan = client.post("/api/models/import-scan",
                       json={"path": str(src.parent), "recursive": True}, headers=token)
    assert scan.status_code == 200, scan.text
    body = scan.json()
    assert body["ok"] is True and len(body["items"]) == 1
    assert body["items"][0]["valid"] is True

    r = client.post("/api/models/import",
                    json={"items": [{"path": str(src)}]}, headers=token)
    assert r.status_code == 200, r.text
    res = r.json()
    assert len(res["imported"]) == 1
    key = res["imported"][0]["key"]
    try:
        assert src.exists(), "导入不能移动或删除原文件"
        with _db() as db:
            row = db.execute("SELECT * FROM models WHERE key=?", (key,)).fetchone()
            cols = [c[1] for c in db.execute("PRAGMA table_info(models)")]
        data = dict(zip(cols, row))
        assert data["file_path"] == str(src)
        assert data["source_kind"] == "import"

        # 目录页要能显示成“已下载”，否则用户导入了却看不到可用模型
        cat = client.get("/api/models", headers=token)
        item = next(m for m in cat.json()["items"] if m["key"] == key)
        assert item["downloaded"] is True and item["imported"] is True
        assert item["file_missing"] is False

        # 重复导入同一路径要被跳过，不产生第二行
        again = client.post("/api/models/import",
                            json={"items": [{"path": str(src)}]}, headers=token)
        assert again.status_code == 200
        assert again.json()["imported"] == [] and again.json()["skipped"]

        # 移出清单：行没了，原文件仍在
        d = client.delete(f"/api/models/{key}", headers=token)
        assert d.status_code == 409 and d.json()["code"] == "danger_confirmation_required"
        d = run_danger(client, token, "admin.model.delete", key)
        assert d.status_code == 200, d.text
        with _db() as db:
            assert db.execute("SELECT key FROM models WHERE key=?", (key,)).fetchone() is None
        assert src.exists()
    finally:
        with _db() as db:
            db.execute("DELETE FROM models WHERE key=?", (key,))


def test_import_rejects_non_gguf(client, admin_token, tmp_path):
    bad = tmp_path / "bad.gguf"
    bad.write_text("nope", encoding="utf-8")
    r = client.post("/api/models/import", json={"items": [{"path": str(bad)}]},
                    headers=auth(admin_token))
    assert r.status_code == 200
    assert r.json()["imported"] == [] and r.json()["skipped"]


def test_import_requires_admin(client, admin_token, tmp_path):
    """未登录时不能扫盘也不能导入；临时清掉共享客户端的会话，结束后恢复。"""
    src = _gguf(tmp_path / "x-Q4_K_M.gguf", 512)
    saved = dict(client.cookies)
    client.cookies.clear()
    try:
        r = client.post("/api/models/import", json={"items": [{"path": str(src)}]})
        s = client.post("/api/models/import-scan", json={"path": str(tmp_path)})
    finally:
        for name, value in saved.items():
            client.cookies.set(name, value)
    assert r.status_code in (401, 403)
    assert s.status_code in (401, 403)


def test_catalog_missing_external_file_flagged(client, admin_token, tmp_path):
    from backend.services import model_import as mi
    src = _gguf(tmp_path / "gone-Q4_K_M.gguf", 1024)
    token = auth(admin_token)
    r = client.post("/api/models/import", json={"items": [{"path": str(src)}]}, headers=token)
    key = r.json()["imported"][0]["key"]
    try:
        src.unlink()
        cat = client.get("/api/models", headers=token)
        item = next(m for m in cat.json()["items"] if m["key"] == key)
        assert item["file_missing"] is True and item["downloaded"] is False
        cfg = load_config()
        assert mi.make_key("X Y", Path("a.gguf")).startswith("import-")
        assert cfg  # 配置可读，导入不改配置
    finally:
        with _db() as db:
            db.execute("DELETE FROM models WHERE key=?", (key,))

def test_legacy_models_table_gets_source_kind(tmp_path):
    """老库 models 表缺 source_kind：迁移 38 必须补上，否则导入/下载插不进去。"""
    import asyncio
    import aiosqlite
    from backend import db as dbmod

    assert any(v == 38 and n == "model_source_kind" for v, n, _f in dbmod.MIGRATIONS)

    async def run():
        path = tmp_path / "legacy.db"
        conn = sqlite3.connect(path)
        conn.execute(
            "CREATE TABLE models (key TEXT PRIMARY KEY, label TEXT NOT NULL, family TEXT,"
            " note TEXT, filename TEXT NOT NULL, total_bytes INTEGER NOT NULL DEFAULT 0,"
            " repo TEXT, fit TEXT, sort INTEGER NOT NULL DEFAULT 0, category TEXT,"
            " engine TEXT, homepage TEXT, installable INTEGER NOT NULL DEFAULT 1, alias TEXT)")
        conn.commit()
        conn.close()
        async with aiosqlite.connect(path) as adb:
            adb.row_factory = aiosqlite.Row
            await dbmod._migration_038_model_source_kind(adb)
            cur = await adb.execute("PRAGMA table_info(models)")
            return {r["name"] for r in await cur.fetchall()}

    cols = asyncio.run(run())
    assert "source_kind" in cols
