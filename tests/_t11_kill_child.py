"""T11 故障注入子进程：在指定时点对自己发 SIGKILL，父进程负责检查重启后的状态。

用法：python tests/_t11_kill_child.py <mode> <data_dir> [参数]

设计原则：
- 只操作父进程给的独立数据目录（``WORKBENCH_DATA``），不碰真实 data/；
- 每个模式都走产品真实代码路径，只在“边界函数”外面包一层，先做一半再自杀；
- 不捕获 SIGKILL（它不可捕获），用来模拟断电/被任务管理器结束。
"""
from __future__ import annotations

import json
import os
import signal
import sqlite3
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _die() -> None:
    """立即终止自己，不给任何 finally / 清理代码执行的机会（模拟断电 / 任务管理器结束）。"""
    if hasattr(signal, "SIGKILL"):
        os.kill(os.getpid(), signal.SIGKILL)
        return
    # Windows 没有 SIGKILL；os._exit 会跳过 finally / atexit / 缓冲刷新，等价于被强杀。
    os._exit(9)


def _init(data: Path) -> dict:
    from fastapi.testclient import TestClient

    from backend.main import app

    with TestClient(app) as client:
        r = client.post("/api/auth/setup", json={"username": "admin", "password": "T11-pass-2026"})
        if r.status_code == 200:
            token = r.json()["access_token"]
        else:
            r = client.post("/api/auth/login", json={"username": "admin", "password": "T11-pass-2026"})
            r.raise_for_status()
            token = r.json()["access_token"]
        headers = {"Authorization": "Bearer " + token}
        conv = client.post("/api/chat/conversations", headers=headers, json={"title": "T11 故障注入"}).json()
        from backend.config import DB_PATH

        con = sqlite3.connect(str(DB_PATH), timeout=10)
        try:
            con.execute("INSERT INTO messages(conversation_id,role,content,tokens,created_at) "
                        "VALUES(?,?,?,?,?)", (conv["id"], "user", "hello", 1, 1.0))
            con.commit()
        finally:
            con.close()
        return {"cid": conv["id"]}


def _make_backup(data: Path) -> str:
    from backend.services import backup

    return str(backup.create_backup())


def _kill_backup_pack(data: Path) -> None:
    from backend.services import backup

    def dying_pack(folder: Path, zip_path: Path) -> None:
        part = zip_path.with_name(zip_path.name + ".part")
        with zipfile.ZipFile(part, "w") as z:
            first = next(p for p in sorted(folder.rglob("*")) if p.is_file())
            z.write(first, first.relative_to(folder).as_posix())
        _die()

    backup._pack = dying_pack
    backup.create_backup()


def _kill_backup_snapshot(data: Path) -> None:
    from backend.services import backup

    def dying_snapshot(dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"SQLite format 3\x00" + b"\x00" * 512)
        _die()

    backup._db_snapshot = dying_snapshot
    backup.create_backup()


def _kill_restore_extract(data: Path, zip_path: str) -> None:
    from backend.services import backup

    def dying_extract(src: Path, manifest: dict, tmp: Path) -> None:
        with zipfile.ZipFile(src) as z:
            first = z.namelist()[0]
            z.extract(first, tmp)
        _die()

    backup._extract_verified = dying_extract
    backup.restore_backup(Path(zip_path))


def _kill_restore_after_db(data: Path, zip_path: str) -> None:
    from backend.services import backup

    original = backup._replace_db

    def replace_then_die(src: Path) -> None:
        original(src)
        _die()

    backup._replace_db = replace_then_die
    backup.restore_backup(Path(zip_path))


def _kill_db_write(data: Path) -> None:
    from backend.config import DB_PATH

    con = sqlite3.connect(str(DB_PATH), timeout=10)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("BEGIN")
    con.execute("INSERT INTO conversations(user_id,title,model,created_at,updated_at) "
                "VALUES(1,'kill-mid-write','m',1.0,1.0)")
    con.execute("INSERT INTO messages(conversation_id,role,content,tokens,created_at) "
                "VALUES(1,'user','half-written',1,1.0)")
    _die()


def _add_conversation(data: Path) -> dict:
    from backend.config import DB_PATH

    con = sqlite3.connect(str(DB_PATH), timeout=10)
    try:
        uid = con.execute("SELECT id FROM users ORDER BY id LIMIT 1").fetchone()[0]
        con.execute("INSERT INTO conversations(user_id,title,model,created_at,updated_at) "
                    "VALUES(?,?,?,?,?)", (uid, "kill-mid-write", "m", 1.0, 1.0))
        con.commit()
    finally:
        con.close()
    return {"ok": True}


def _kill_update_copy(data: Path) -> None:
    """升级替换文件途中被杀：状态必须是 applying，不能出现“已更新成功”。"""
    import json as _json
    import shutil

    from backend.services import update_runner

    root = data / "_update_root"
    stage = data / "_update_stage"
    (root / "app").mkdir(parents=True, exist_ok=True)
    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "app" / "a.py").write_text("OLD", encoding="utf-8")
    (root / "app" / "b.py").write_text("OLD-B", encoding="utf-8")
    (root / "start.ps1").write_text("# fake", encoding="utf-8")
    (root / "stop.ps1").write_text("# fake", encoding="utf-8")
    (root / "data" / "config.json").write_text(_json.dumps({"port": 9999}), encoding="utf-8")
    (stage / "app").mkdir(parents=True, exist_ok=True)
    (stage / "app" / "a.py").write_text("NEW", encoding="utf-8")
    (stage / "app" / "b.py").write_text("NEW-B", encoding="utf-8")

    backup_zip = data / "update-backup.zip"
    with zipfile.ZipFile(backup_zip, "w") as z:
        for p in (root / "app").rglob("*"):
            if p.is_file():
                z.write(p, p.relative_to(root).as_posix())
    pkg_zip = data / "update-package.zip"
    with zipfile.ZipFile(pkg_zip, "w") as z:
        for p in stage.rglob("*"):
            if p.is_file():
                z.write(p, p.relative_to(stage).as_posix())

    status = data / "update-status.json"
    log_path = data / "update.log"

    update_runner.run_script = lambda *a, **k: None
    update_runner.wait_port_closed = lambda *a, **k: True
    update_runner.read_port = lambda *a, **k: 9999
    update_runner.wait_health = lambda *a, **k: "9.9.9"

    # T12 起替换走事务化 rename：第 2 次 replace 是“把新版本换到位”，
    # 在第 1 次（旧目录已挪进 swap-old）之后、第 2 次之前强杀，
    # 能复现“旧版本已挪走、新版本还没到位”的中间态。
    real_replace = update_runner._replace
    calls = {"n": 0}

    def dying_replace(src: Path, dst: Path) -> None:
        calls["n"] += 1
        if calls["n"] == 2:
            _die()
        real_replace(src, dst)

    update_runner._replace = dying_replace
    sys.argv = ["update_runner", "--root", str(root), "--stage", str(stage),
                "--target", "9.9.9", "--backup", str(backup_zip), "--zip", str(pkg_zip),
                "--status", str(status), "--log", str(log_path)]
    update_runner.main()


def _verify(data: Path) -> dict:
    from backend.config import DB_PATH
    from backend.services import backup

    con = sqlite3.connect(str(DB_PATH))
    try:
        ok = con.execute("PRAGMA quick_check").fetchone()[0]
        convs = con.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
        msgs = con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        titles = [r[0] for r in con.execute("SELECT title FROM conversations").fetchall()]
    finally:
        con.close()
    items = backup.list_backups()
    return {"quick_check": ok, "conversations": convs, "messages": msgs,
            "titles": titles, "backups": [it["name"] for it in items]}


def main() -> None:
    mode = sys.argv[1]
    data = Path(sys.argv[2])
    os.environ["WORKBENCH_DATA"] = str(data)
    extra = sys.argv[3] if len(sys.argv) > 3 else ""

    if mode == "init":
        out = _init(data)
    elif mode == "make_backup":
        out = {"path": _make_backup(data)}
    elif mode == "kill_backup_pack":
        _kill_backup_pack(data)
        out = {}
    elif mode == "kill_backup_snapshot":
        _kill_backup_snapshot(data)
        out = {}
    elif mode == "kill_restore_extract":
        _kill_restore_extract(data, extra)
        out = {}
    elif mode == "kill_restore_after_db":
        _kill_restore_after_db(data, extra)
        out = {}
    elif mode == "kill_db_write":
        _kill_db_write(data)
        out = {}
    elif mode == "verify":
        out = _verify(data)
    elif mode == "add_conversation":
        out = _add_conversation(data)
    elif mode == "kill_update_copy":
        _kill_update_copy(data)
        out = {}
    else:
        raise SystemExit(f"unknown mode: {mode}")
    print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
