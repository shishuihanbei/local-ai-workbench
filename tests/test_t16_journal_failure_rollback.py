"""T16 F03：事务日志持续写不进去时，回滚/恢复必须安全且不虚报。

T15-F03 的问题：``journal_write_failed`` 之后仍走自动回滚，而回滚本身也写事务日志。
本文件在“迁移包解出来的部署形态”（根目录有 update_journal.py + backend/）里注入
持久日志故障，验证：

1. 恢复侧（启动钩子）在日志写不进去时仍把旧文件挪回，且再执行一次可继续收敛（幂等）；
2. ``phase=recovered`` 但状态文件缺失时，启动钩子补齐状态，不会永远停在“正在替换”；
3. 提交点写入失败 → 回滚到旧版本，状态写 ``restored=True`` 且带失败原因；
4. 状态文件写不进去时必须在 apply.log 留痕（不再静默吞掉）。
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


def _deploy_root(tmp_path: Path) -> Path:
    """模拟“用完整包/迁移包部署好”的程序目录（根目录带 update_journal.py）。"""
    root = tmp_path / "root"
    (root / "data").mkdir(parents=True)
    shutil.copy2(ROOT / "update_journal.py", root / "update_journal.py")
    shutil.copytree(ROOT / "backend", root / "backend",
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (root / "run.py").write_text("OLD-RUN\n", encoding="utf-8")
    (root / "requirements.txt").write_text("OLD-REQ\n", encoding="utf-8")
    (root / "data" / "marker.txt").write_text("KEEP", encoding="utf-8")
    return root


def _child(mode: str, root: Path, stage: Path | None = None, pre: Path | None = None,
           kill_after: int | None = None, timeout: int = 300) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env.pop("PYTHONPATH", None)
    if kill_after is not None:
        env["T16_KILL_AFTER"] = str(kill_after)
    args = [sys.executable, str(CHILD), mode, str(root)]
    if stage is not None:
        args.append(str(stage))
    if pre is not None:
        args.append(str(pre))
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                          env=env, cwd=str(root))


def _tail_json(proc: subprocess.CompletedProcess) -> dict:
    for line in reversed(proc.stdout.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            return json.loads(line)
    raise AssertionError(f"没有 JSON 输出：rc={proc.returncode}\n{proc.stdout}\n{proc.stderr}")


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else "<missing>"


def _json(root: Path, name: str) -> dict:
    try:
        return json.loads((root / "data" / "updates" / name).read_text(encoding="utf-8"))
    except Exception:
        return {}


def _stage(tmp_path: Path, files: dict[str, str]) -> Path:
    stage = tmp_path / "stage"
    stage.mkdir()
    for name, body in files.items():
        (stage / name).write_text(body, encoding="utf-8")
    return stage


def _pre(tmp_path: Path, files: dict[str, str]) -> Path:
    path = tmp_path / "pre.zip"
    with zipfile.ZipFile(path, "w") as z:
        for name, body in files.items():
            z.writestr(name, body)
    return path


def test_recovery_when_journal_unwritable_still_restores_then_converges(tmp_path: Path):
    """日志持续写不进去：启动恢复仍把旧文件挪回；日志恢复可写后再跑一次收敛。"""
    root = _deploy_root(tmp_path)
    stage = _stage(tmp_path, {"run.py": "NEW-RUN\n"})
    pre = _pre(tmp_path, {"run.py": "OLD-RUN\n"})

    assert _child("swap_kill", root, stage, pre, kill_after=1).returncode != 0
    assert _read(root / "run.py") == "<missing>"
    assert _json(root, "update-transaction.json")["phase"] == "swapping"

    failed = _tail_json(_child("recover_log_fail", root))
    assert failed["result"]["action"] == "recovered", failed
    assert _read(root / "run.py") == "OLD-RUN\n", "日志写不进去也必须把旧文件挪回"
    assert _json(root, "update-transaction.json")["phase"] == "swapping", "日志没写成，阶段保持不变"
    status = failed["status"]
    assert status["state"] == "error" and status["restored"] is True, status
    assert not (root / "data" / "updates" / "swap-old").exists()

    converged = _tail_json(_child("recover", root))
    assert converged["result"]["action"] == "recovered", converged
    assert _json(root, "update-transaction.json")["phase"] == "recovered"
    assert _read(root / "run.py") == "OLD-RUN\n"
    assert (root / "data" / "marker.txt").read_text(encoding="utf-8") == "KEEP"

    assert _tail_json(_child("recover", root))["result"]["action"] == "none"
    assert _read(root / "run.py") == "OLD-RUN\n"


def test_recovered_phase_with_stale_status_is_reconciled(tmp_path: Path):
    """回退已落盘、状态文件没写成：启动时补齐，不留“正在替换”的假象。"""
    root = _deploy_root(tmp_path)
    updates = root / "data" / "updates"
    updates.mkdir(parents=True, exist_ok=True)
    (updates / "update-transaction.json").write_text(json.dumps({
        "phase": "recovered", "target": "9.9.9", "from_version": "1.0.0",
        "restored": True, "updated_at": __import__("time").time(),
    }), encoding="utf-8")
    (updates / "status.json").write_text(json.dumps({
        "state": "applying", "message": "正在替换程序文件…", "progress": 82,
        "updated_at": __import__("time").time(),
    }), encoding="utf-8")

    payload = _tail_json(_child("recover", root))
    assert payload["result"]["action"] == "status_reconciled", payload
    status = payload["status"]
    assert status["state"] == "error" and status["restored"] is True, status
    assert "自动恢复到旧版本" in status["message"], status
    assert _read(root / "run.py") == "OLD-RUN\n"


def test_commit_write_failure_rolls_back_with_true_state(tmp_path: Path):
    """文件已换好、写提交点时日志失败：回滚到旧版本，且状态如实写 restored=True。"""
    root = _deploy_root(tmp_path)
    stage = _stage(tmp_path, {"run.py": "NEW-RUN\n", "requirements.txt": "NEW-REQ\n"})
    pre = _pre(tmp_path, {"run.py": "OLD-RUN\n", "requirements.txt": "OLD-REQ\n"})

    proc = _child("main_commit_fail", root, stage, pre)
    payload = _tail_json(proc)
    assert payload["rc"] == 1, payload

    assert _read(root / "run.py") == "OLD-RUN\n"
    assert _read(root / "requirements.txt") == "OLD-REQ\n"
    assert (root / "data" / "marker.txt").read_text(encoding="utf-8") == "KEEP"
    status = _json(root, "status.json")
    assert status["state"] == "error", status
    assert status["restored"] is True, status
    assert status["journal_write_failed"] is True, status
    assert status["files_untouched"] is False, status
    assert "已回滚到旧版本" in status["message"], status
    journal = _json(root, "update-transaction.json")
    assert journal.get("restored") is True, journal
    assert journal.get("phase") == "done", journal
    log = (root / "data" / "updates" / "apply.log").read_text(encoding="utf-8")
    assert "事务日志写入失败" in log
    assert "已从备份恢复旧代码" in log


def test_safe_status_leaves_trace_when_status_unwritable(tmp_path: Path):
    """状态文件写不进去时必须写进 apply.log，不能静默。"""
    from backend.services import update_runner

    blocked = tmp_path / "blocked"
    blocked.write_text("我是文件，不是目录", encoding="utf-8")
    status = blocked / "status.json"
    log_path = tmp_path / "apply.log"
    assert update_runner.write_status(status, "error", "写不进去", 0) is False
    assert update_runner.safe_status(status, log_path, "error", "写不进去", 0) is False
    text = log_path.read_text(encoding="utf-8")
    assert "状态文件写入失败" in text and "写不进去" in text
