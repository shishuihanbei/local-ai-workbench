"""T16 F01：迁移包 / 分享包必须带 ``update_journal.py``，且迁移包部署形态能自动恢复。

T15-F01 的原始证据是「迁移包清单 248 项里没有 update_journal.py」：
用整机迁移包部署出来的机器，``run.py`` 启动钩子与 ``data/updates/apply_update.py``
都依赖根目录这个文件，缺了它在线升级被强杀后没有自动恢复能力。

本文件不只断言清单字符串，而是：
1. 生成**真实**迁移包 / 分享包，解包检查同名文件存在且可编译；
2. 把迁移包解到临时目录当作“已部署机器”，用包内自身代码跑一次升级，
   在换第二个文件时 SIGKILL，再用包内 ``update_journal.recover_incomplete``
   和 ``run.py`` 启动钩子把旧版本找回来；
3. 缺该文件时 ``apply_tree_transactional`` 必须 fail-closed，不能静默替换。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHILD = ROOT / "tests" / "t16_upgrade_child.py"
sys.path.insert(0, str(ROOT))

from backend.services import backup  # noqa: E402


def _child(mode: str, target: Path, stage: Path | None = None,
           pre: Path | None = None, timeout: int = 300,
           kill_after: int | None = None) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    if kill_after is not None:
        env["T16_KILL_AFTER"] = str(kill_after)
    args = [sys.executable, str(CHILD), mode, str(target)]
    if stage is not None:
        args.append(str(stage))
    if pre is not None:
        args.append(str(pre))
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                          env=env, cwd=str(target))


def _tail_json(proc: subprocess.CompletedProcess) -> dict:
    for line in reversed(proc.stdout.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            return json.loads(line)
    raise AssertionError(f"没有 JSON 输出：rc={proc.returncode}\n{proc.stdout}\n{proc.stderr}")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else "<missing>"


def _journal(root: Path) -> dict:
    path = root / "data" / "updates" / "update-transaction.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _status(root: Path) -> dict:
    path = root / "data" / "updates" / "status.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _extract(pkg: Path, dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(pkg) as z:
        z.extractall(dest)
    return dest


def _ensure_test_db() -> None:
    """迁移包要打数据库快照；测试环境里没有现成库时先建一个最小库。"""
    import sqlite3

    from backend.config import DB_PATH

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    if DB_PATH.exists():
        return
    con = sqlite3.connect(DB_PATH)
    try:
        con.execute("create table if not exists t16_probe(x integer)")
        con.commit()
    finally:
        con.close()


def _fake_backup(path: Path, files: dict[str, str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        for name, body in files.items():
            z.writestr(name, body)
    return path


# ------------------------------------------------------------ 清单与包内容


def test_runtime_file_list_includes_transaction_journal():
    """运行时文件清单必须同时包含启动入口与事务日志模块。"""
    files = backup._runtime_files()
    assert "run.py" in files
    assert "update_journal.py" in files, "缺 update_journal.py，迁移包部署的机器升级后无法恢复"
    assert "backend/services/update_runner.py" in files
    assert not [f for f in files if f.endswith((".pyc", ".pyo"))], "不该带字节码缓存"


def test_real_migration_package_contains_transaction_journal():
    """真实生成的迁移包：解包后根目录有 update_journal.py，清单也记了它。"""
    _ensure_test_db()
    pkg = backup.create_migration_package()
    try:
        with zipfile.ZipFile(pkg) as z:
            names = set(z.namelist())
            manifest = json.loads(z.read("migration-manifest.json"))
        assert manifest["format"] == "workbench-migration"
        assert "update_journal.py" in names
        assert "update_journal.py" in manifest["files"], "清单漏记该文件"
        assert manifest["files"]["update_journal.py"]["size"] > 0
        assert "run.py" in names
        assert "backend/services/update_runner.py" in names
    finally:
        pkg.unlink(missing_ok=True)


def test_real_share_package_contains_transaction_journal():
    """分享包同样来自 _runtime_files()，必须一起带上。"""
    _ensure_test_db()
    pkg = backup.create_share_package()
    try:
        with zipfile.ZipFile(pkg) as z:
            names = set(z.namelist())
            manifest = json.loads(z.read("share-manifest.json"))
        assert "update_journal.py" in names
        assert "update_journal.py" in manifest["files"]
        assert "data/workbench.db" not in names, "分享包不能带数据库"
    finally:
        pkg.unlink(missing_ok=True)


def test_extracted_journal_module_imports_standalone(tmp_path: Path):
    """解包出来的 update_journal.py 只依赖标准库，能在干净进程里 import。"""
    _ensure_test_db()
    pkg = backup.create_migration_package()
    try:
        root = _extract(pkg, tmp_path / "installed")
    finally:
        pkg.unlink(missing_ok=True)
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    proc = subprocess.run(
        [sys.executable, "-c", "import update_journal as j; print(j.JOURNAL_NAME)"],
        capture_output=True, text=True, timeout=120, env=env, cwd=str(root))
    assert proc.returncode == 0, proc.stderr
    assert "update-transaction.json" in proc.stdout


# ------------------------------------------------------------ 迁移包上真实升级


def test_migration_package_upgrade_kill_then_recover(tmp_path: Path):
    """迁移包解出的机器：升级中途被强杀 → 启动钩子把旧版本找回来，数据不受影响。"""
    _ensure_test_db()
    pkg = backup.create_migration_package()
    try:
        root = _extract(pkg, tmp_path / "installed")
    finally:
        pkg.unlink(missing_ok=True)

    old_run = _read(root / "run.py")
    old_req = _read(root / "requirements.txt")
    old_readme = _read(root / "README.md")
    assert old_run != "<missing>" and old_req != "<missing>" and old_readme != "<missing>"

    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "data" / "marker.txt").write_text("KEEP", encoding="utf-8")

    # 只换两个根目录文件，保证“换完一个、第二个还没换”的窗口可确定命中
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "README.md").write_text("NEW-README\n", encoding="utf-8")
    (stage / "requirements.txt").write_text("NEW-REQ\n", encoding="utf-8")
    pre = _fake_backup(tmp_path / "pre.zip", {"run.py": old_run, "requirements.txt": old_req})

    killed = _child("swap_kill", root, stage, pre, kill_after=3)
    assert killed.returncode != 0, f"子进程应当被强杀：{killed.stdout}\n{killed.stderr}"
    journal = _journal(root)
    assert journal.get("phase") == "swapping", journal
    assert journal.get("swapped") == ["README.md"], journal
    assert _read(root / "README.md") == "NEW-README\n"
    assert _read(root / "requirements.txt") == "<missing>", "第二个文件已挪走、新文件还没落地"
    assert (root / "data" / "marker.txt").read_text(encoding="utf-8") == "KEEP"

    recovered = _child("run_hook", root)
    assert recovered.returncode == 0, recovered.stderr
    payload = _tail_json(recovered)
    j2 = payload["journal"]
    assert j2.get("phase") == "recovered", payload
    assert _read(root / "README.md") == old_readme, "README.md 必须回到旧版本"
    assert _read(root / "requirements.txt") == old_req, "没落地的文件必须从 swap-old 挪回"
    assert _read(root / "run.py") == old_run
    assert (root / "data" / "marker.txt").read_text(encoding="utf-8") == "KEEP"
    assert payload["status"].get("restored") is True, payload["status"]
    assert not list((root / "data" / "updates").glob("prepare-*"))
    assert not (root / "data" / "updates" / "swap-old").exists()

    again = _tail_json(_child("recover", root))
    assert again["result"]["action"] == "none", again
    assert _read(root / "README.md") == old_readme


def test_migration_package_recover_is_idempotent_and_can_upgrade_again(tmp_path: Path):
    """恢复后再跑一次正常升级必须成功（不能留下挡住下次升级的残留）。"""
    _ensure_test_db()
    pkg = backup.create_migration_package()
    try:
        root = _extract(pkg, tmp_path / "installed")
    finally:
        pkg.unlink(missing_ok=True)
    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "data" / "marker.txt").write_text("KEEP", encoding="utf-8")
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "run.py").write_text("NEW-RUN\n", encoding="utf-8")
    pre = _fake_backup(tmp_path / "pre.zip", {"run.py": _read(root / "run.py")})
    assert _child("swap_kill", root, stage, pre, kill_after=1).returncode != 0
    assert _read(root / "run.py") == "<missing>", "旧文件已被挪到 swap-old"
    assert _tail_json(_child("recover", root))["journal"]["phase"] == "recovered"
    assert _read(root / "run.py") != "<missing>", "恢复必须把旧文件挪回原位"

    stage2 = tmp_path / "stage2"
    stage2.mkdir()
    new_body = (root / "run.py").read_text(encoding="utf-8") + "\n# upgraded\n"
    (stage2 / "run.py").write_text(new_body, encoding="utf-8")

    from backend.services import update_runner

    status = root / "data" / "updates" / "status.json"
    log_path = root / "data" / "updates" / "apply.log"
    backup_file = _fake_backup(tmp_path / "pre2.zip", {"run.py": _read(root / "run.py")})
    real_script, real_health = update_runner.run_script, update_runner.wait_health
    update_runner.run_script = lambda *a, **k: None
    update_runner.wait_health = lambda *a, **k: "9.9.9"
    try:
        update_runner.apply_tree_transactional(
            stage2, root, status, 82, 95, log_path,
            target="9.9.9", backup=backup_file, from_version="1.0.0")
    finally:
        update_runner.run_script, update_runner.wait_health = real_script, real_health
    assert _read(root / "run.py") == new_body
    assert _journal(root).get("phase") == "swapped"


# ------------------------------------------------------------ 缺文件 fail-closed


def test_apply_refuses_when_journal_module_missing(tmp_path: Path):
    """程序目录没有 update_journal.py 时拒绝替换文件，而不是静默降级。"""
    root = tmp_path / "bare"
    (root / "data").mkdir(parents=True)
    (root / "app.py").write_text("OLD", encoding="utf-8")
    shutil.copytree(backup.BASE_DIR / "backend", root / "backend",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    assert not (root / "update_journal.py").exists()
    stage = tmp_path / "stage"
    stage.mkdir()
    (stage / "app.py").write_text("NEW", encoding="utf-8")
    pre = _fake_backup(tmp_path / "pre.zip", {"app.py": "OLD"})

    proc = _child("apply_no_journal", root, stage, pre)
    payload = _tail_json(proc)
    assert payload["ok"] is False, payload
    assert payload["error"] == "RuntimeError", payload
    assert "update_journal.py" in payload["message"], payload
    assert _read(root / "app.py") == "OLD", "拒绝升级时不能动任何程序文件"
    assert "重新部署" in payload["message"], payload
