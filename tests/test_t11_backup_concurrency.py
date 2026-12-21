"""T11 D-05：备份/恢复并发边界。

只验证产品真实服务函数（``backend.services.backup``），不做“接口返回 200 就算成功”的判定：
每个包都要真能 ``_inspect``（校验 manifest 与逐个文件 sha256），库要 ``PRAGMA quick_check`` 通过，
恢复后行数要与快照一致，重复恢复不能产生重复数据。
"""
from __future__ import annotations

import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from backend.services import backup


def _q(path: Path, sql: str):
    con = sqlite3.connect(str(path), timeout=30)
    try:
        return con.execute(sql).fetchone()[0]
    finally:
        con.close()


def _counts(db: Path) -> tuple[int, int]:
    return (_q(db, "SELECT COUNT(*) FROM conversations"), _q(db, "SELECT COUNT(*) FROM messages"))


def _extract_db(zip_path: Path, tmp_path: Path) -> Path:
    import zipfile

    out = tmp_path / f"extract-{zip_path.stem}"
    out.mkdir()
    with zipfile.ZipFile(zip_path) as z:
        z.extract("workbench.db", out)
    return out / "workbench.db"


def test_parallel_backups_produce_independent_valid_packages(admin_token, tmp_path: Path):
    with ThreadPoolExecutor(max_workers=4) as pool:
        paths = list(pool.map(lambda _: backup.create_backup(), range(4)))

    assert len(set(paths)) == 4
    for p in paths:
        assert p.exists() and p.stat().st_size > 0
        manifest = backup._inspect(p)  # 逐个文件校验 sha256，不合格会抛错
        assert manifest["format"] == backup.BACKUP_FORMAT
        db = _extract_db(p, tmp_path)
        assert _q(db, "PRAGMA quick_check") == "ok"

    leftovers = [p for p in backup.BACKUP_DIR.glob("workbench-backup-*") if p.is_dir()]
    assert leftovers == [], f"并发备份不应残留临时目录：{leftovers}"
    assert not list(backup.BACKUP_DIR.glob("*.part"))


def test_parallel_backups_with_cleanup_pressure(tmp_path: Path):
    """备份目录已满员时并发备份：清理与新建同时进行，不能因为“文件已被另一个线程删掉”而失败。"""
    import zipfile

    for i in range(backup.KEEP_BACKUPS + 4):
        old = backup.BACKUP_DIR / f"workbench-backup-20200101-0000{i:02d}-seed{i}.zip"
        with zipfile.ZipFile(old, "w") as z:
            z.writestr("manifest.json", "{}")

    with ThreadPoolExecutor(max_workers=4) as pool:
        paths = list(pool.map(lambda _: backup.create_backup(), range(4)))

    for p in paths:
        assert p.exists(), f"并发清理把刚建好的备份删掉了：{p}"
        backup._inspect(p)


def test_backup_while_database_is_being_written_stays_consistent(admin_token):
    stop = threading.Event()

    def writer() -> None:
        from backend.config import DB_PATH

        con = sqlite3.connect(str(DB_PATH), timeout=30)
        try:
            con.execute("PRAGMA journal_mode=WAL")
            i = 0
            while not stop.is_set():
                i += 1
                con.execute(
                    "INSERT INTO conversations(user_id,title,model,created_at,updated_at) "
                    "VALUES((SELECT MIN(id) FROM users),?, 'm', ?, ?)",
                    (f"并发写入-{i}", time.time(), time.time()),
                )
                con.commit()
                time.sleep(0.01)
        finally:
            con.close()

    t = threading.Thread(target=writer, daemon=True)
    t.start()
    made: list[Path] = []
    try:
        for _ in range(3):
            made.append(backup.create_backup())
            time.sleep(0.05)
    finally:
        stop.set()
        t.join(timeout=10)

    for p in made:
        backup._inspect(p)
        db = _tmpdir(p) / "workbench.db"
        assert _q(db, "PRAGMA quick_check") == "ok", "写入过程中打出的快照也必须是完整一致的库"


_EXTRACT_ROOT: Path | None = None


def _tmpdir(p: Path) -> Path:
    global _EXTRACT_ROOT
    if _EXTRACT_ROOT is None:
        import tempfile

        _EXTRACT_ROOT = Path(tempfile.mkdtemp(prefix="t11-d05-extract-"))
    out = _EXTRACT_ROOT / p.stem
    out.mkdir(exist_ok=True)
    import zipfile

    with zipfile.ZipFile(p) as z:
        z.extract("workbench.db", out)
    return out


def test_restore_competing_with_backup_keeps_single_consistent_state(client):
    from backend.config import DB_PATH

    snapshot = backup.create_backup()
    before = _counts(DB_PATH)

    errors: list[BaseException] = []

    def do_restore() -> None:
        try:
            backup.restore_backup(snapshot)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def do_backup() -> None:
        try:
            made.append(backup.create_backup())
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    made: list[Path] = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(do_restore)
        f2 = pool.submit(do_backup)
        f1.result(timeout=180)
        f2.result(timeout=180)

    assert errors == [], f"备份与恢复竞争不应把彼此弄坏：{errors}"
    assert _q(DB_PATH, "PRAGMA quick_check") == "ok"
    assert _counts(DB_PATH) == before, "恢复回同一份快照后行数应与快照一致"
    for p in made:
        backup._inspect(p)
    leftovers = [p for p in backup.DATA_DIR.glob("workbench-restore-*") if p.is_dir()]
    assert leftovers == [], f"恢复完成后不应残留解包目录：{leftovers}"


def test_repeated_restore_is_idempotent(client):
    from backend.config import DB_PATH

    snapshot = backup.create_backup()
    before = _counts(DB_PATH)

    backup.restore_backup(snapshot)
    backup.restore_backup(snapshot)

    assert _counts(DB_PATH) == before, "重复恢复同一包不能产生重复数据"
    assert _q(DB_PATH, "PRAGMA quick_check") == "ok"


def test_failed_restore_cleans_temp_and_keeps_database(client, tmp_path: Path):
    from backend.config import DB_PATH

    before = _counts(DB_PATH)
    bad = tmp_path / "broken.zip"
    bad.write_bytes(b"PK\x03\x04not-a-real-zip")

    with pytest.raises(Exception):
        backup.restore_backup(bad)

    assert _counts(DB_PATH) == before
    assert _q(DB_PATH, "PRAGMA quick_check") == "ok"
    leftovers = [p for p in backup.DATA_DIR.glob("workbench-restore-*") if p.is_dir()]
    assert leftovers == []


