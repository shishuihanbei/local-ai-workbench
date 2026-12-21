"""升级事务日志：记录一次文件替换的进度，支持被强杀后自动恢复。

为什么单独放一个只依赖标准库的模块：
- 更新执行器（data/updates/apply_update.py）是独立进程，要能直接 import；
- run.py 在导入 backend 之前就要调用它，即使程序文件处于“新旧混合”状态，
  也能先把旧版本恢复完整再启动服务。

事务边界（只覆盖程序文件，永不触碰 data / models / platforms）：
1. preparing：把新版本完整预拷贝到 data/updates/prepare-*，``root`` 一个字节都不动；
2. prepared：预拷贝完成，开始逐个替换；
3. swapping：每个顶层条目先把自己旧版本 rename 到 data/updates/swap-old/<name>，
   再把预拷贝的新版本 rename 到原位（同盘 rename 是原子的，不会出现半个文件）；
4. swapped：全部替换完成，等新服务健康检查；
5. done：升级成功，清理换下来的旧文件。
任何一步被强杀，日志都留在磁盘上，下次启动由 :func:`recover_incomplete` 把旧文件挪回原位，
并在 status.json 里写成“已自动恢复”，绝不留“已更新成功”的假状态。
"""
from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

JOURNAL_NAME = "update-transaction.json"
STATUS_NAME = "status.json"
LOG_NAME = "update-recovery.log"
PREPARE_PREFIX = "prepare-"
SWAP_DIR = "swap-old"

# 这些阶段表示“事务还没收尾”，启动时必须处理
UNFINISHED = {"preparing", "prepared", "swapping", "swapped"}


def updates_dir(root: str | Path) -> Path:
    return Path(root) / "data" / "updates"


def journal_path(root: str | Path) -> Path:
    return updates_dir(root) / JOURNAL_NAME


def status_path(root: str | Path) -> Path:
    return updates_dir(root) / STATUS_NAME


def log(root: str | Path, message: str) -> None:
    try:
        path = updates_dir(root) / LOG_NAME
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with path.open("a", encoding="utf-8") as f:
            f.write(f"[{stamp}] {message}\n")
    except Exception:
        pass


def read(root: str | Path) -> dict:
    try:
        data = json.loads(journal_path(root).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def write(root: str | Path, **fields) -> dict:
    """原子写事务日志：先写 .tmp 再 replace，避免日志本身被写坏。"""
    path = journal_path(root)
    data = read(root)
    data.update(fields)
    data["updated_at"] = time.time()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(JOURNAL_NAME + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except Exception as exc:
        log(root, f"写事务日志失败：{exc}")
    return data


def clear(root: str | Path) -> None:
    try:
        journal_path(root).unlink(missing_ok=True)
    except Exception:
        pass


def _remove(path: Path) -> None:
    try:
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        elif path.exists():
            path.unlink()
    except Exception:
        pass


def undo(root: str | Path) -> dict:
    """把 swap-old 里的旧文件挪回原位；返回 restored / missing 两个清单。

    只做文件操作，不改 status，方便调用方（执行器的失败分支）决定措辞。
    """
    root = Path(root)
    j = read(root)
    updates = updates_dir(root)
    stash_root = updates / SWAP_DIR
    restored: list[str] = []
    removed: list[str] = []
    missing: list[str] = []
    created = {str(n) for n in (j.get("created") or [])}

    order: list[str] = []
    current = str(j.get("current") or "")
    if current:
        order.append(current)
    for name in reversed([str(n) for n in (j.get("swapped") or [])]):
        if name not in order:
            order.append(name)

    for name in order:
        keep = stash_root / name
        dest = root / name
        if not keep.exists():
            # 旧文件没被挪走（被杀在 rename 之前）：原位还是旧版本，不用处理；
            # 新增文件没有旧版本可还原，直接把放进去的新文件删掉。
            if name in created:
                if dest.exists():
                    _remove(dest)
                    removed.append(name)
                continue
            if not dest.exists():
                missing.append(name)
            continue
        try:
            if dest.exists():
                _remove(dest)
            os.replace(keep, dest)
            restored.append(name)
        except Exception as exc:
            log(root, f"恢复 {name} 失败：{exc}")
            missing.append(name)

    # 预拷贝目录一律回收；空掉的 swap-old 也删掉，避免下次误用
    for path in updates.glob(PREPARE_PREFIX + "*"):
        _remove(path)
    try:
        if stash_root.is_dir() and not any(stash_root.iterdir()):
            stash_root.rmdir()
    except Exception:
        pass

    write(root, phase=("needs_manual" if missing else "undone"), current="")
    log(root, f"事务回退：恢复 {restored}，删除新增 {removed}，缺失 {missing}")
    return {"restored": restored, "removed": removed, "missing": missing}


def finish(root: str | Path, **extra) -> None:
    """升级成功收尾：删除换下来的旧文件和空目录，日志写成 done 留作审计。"""
    root = Path(root)
    updates = updates_dir(root)
    _remove(updates / SWAP_DIR)
    for path in updates.glob(PREPARE_PREFIX + "*"):
        _remove(path)
    write(root, phase="done", current="", **extra)


def _write_status(root: str | Path, *, state: str, message: str, error: str, **extra) -> None:
    path = status_path(root)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.update({"state": state, "message": message, "error": error, "progress": 0,
                 "updated_at": time.time(), **extra})
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(STATUS_NAME + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except Exception as exc:
        log(root, f"写更新状态失败：{exc}")


def _pid_alive(pid: int) -> bool:
    """只判断进程是否还活着（不依赖 psutil，执行器只用标准库）。"""
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, int(pid))  # QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(int(pid), 0)
        return True
    except Exception:
        return False


def recover_incomplete(root: str | Path) -> dict:
    """启动时调用：把被强杀留下的未完成升级恢复到旧版本。

    返回 {"action": "none"} 或 {"action": "recovered"/"needs_manual"/"in_progress", ...}。
    永远不会抛异常：恢复失败只记录日志并把状态写成需要人工处理。

    重要：升级执行器替换完文件后要启动新服务，新服务的 run.py 也会走到这里。
    此时事务还在进行中（phase=swapped），绝不能把刚换好的新版本又撤回去；
    因此日志里记了 owner_pid，只要执行器还活着就跳过，等它自己写 done。
    """
    root = Path(root)
    try:
        j = read(root)
        phase = str(j.get("phase") or "")
        if not j or phase in ("done", "recovered", "needs_manual"):
            return {"action": "none"}
        if phase not in UNFINISHED:
            return {"action": "none"}

        owner = int(j.get("owner_pid") or 0)
        updated_at = float(j.get("updated_at") or 0)
        if owner and owner != os.getpid() and _pid_alive(owner):
            fresh = (time.time() - updated_at) < 6 * 3600
            if fresh:
                log(root, f"升级事务仍由进程 {owner} 执行中（phase={phase}），本次不恢复")
                return {"action": "in_progress", "owner_pid": owner, "phase": phase}

        log(root, f"发现未完成升级事务：phase={phase} target={j.get('target')}")
        result = undo(root)
        target = str(j.get("target") or "")
        from_version = str(j.get("from_version") or "")
        if result["missing"]:
            message = (
                "上次升级被中断，且部分旧文件无法自动恢复。"
                "请用 data/updates/apply_update.py --restore <更新前备份> 回滚，"
                "或重新安装旧版本；程序数据（data/）未被改动。"
            )
            write(root, phase="needs_manual", error="stash_missing",
                  missing=result["missing"])
            _write_status(root, state="error", message=message, error="stash_missing",
                          restored=False, needs_manual=True, target=target,
                          from_version=from_version)
            log(root, "自动恢复不完整，已标记 needs_manual")
            return {"action": "needs_manual", **result}

        write(root, phase="recovered", current="", error="interrupted",
              recovered_at=time.time())
        _write_status(
            root, state="error", restored=True, target=target, from_version=from_version,
            message=("上次升级在替换文件时被中断，已自动恢复到旧版本"
                     f"{('（' + from_version + '）') if from_version else ''}。"
                     "程序文件完整，数据未受影响，可以重新发起升级。"),
            error="upgrade_interrupted")
        log(root, f"自动恢复完成：{result['restored']}")
        return {"action": "recovered", **result}
    except Exception as exc:  # 启动路径绝不能因为恢复逻辑起不来
        log(root, f"恢复未完成升级失败：{exc}")
        return {"action": "error", "error": str(exc)}


def cleanup_stale(root: str | Path, max_age: float = 6 * 3600) -> None:
    """清理没有事务日志认领的 prepare-* / swap-old（例如日志写失败留下的）。"""
    updates = updates_dir(root)
    j = read(root)
    if str(j.get("phase") or "") in UNFINISHED:
        return
    cutoff = time.time() - max_age
    for path in updates.glob(PREPARE_PREFIX + "*"):
        try:
            if path.stat().st_mtime < cutoff:
                _remove(path)
        except Exception:
            continue
    stash = updates / SWAP_DIR
    try:
        if stash.is_dir() and stash.stat().st_mtime < cutoff:
            _remove(stash)
    except Exception:
        pass
