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
5. committed（T14 新增的**提交点**）：新服务健康检查通过，事务不可再回退；
6. done：清理换下来的旧文件。

三处关键语义（T14 修正 C-1/C-2/C-3）：

- **提交点**：``committed`` 一旦落盘，之后再被强杀也只会“收尾”，不会回退到旧版本。
  旧实现把 status 写成 done 之后才写 journal，两步之间被强杀会让恢复逻辑把已经
  成功升级的目录当成未完成事务回退——这是 T13 的 F-01。
- **owner 身份**：日志同时记录 ``owner_pid`` 与 ``owner_instance``（进程启动时间戳，
  跨平台尽力获取）。PID 存活但身份不符（PID 复用）按“原持有者已退出”处理；
  取不到身份信息时保守地保留存活保护，绝不因为读不到就贸然回退正在运行的升级。
- **写入必须成功**：:func:`write` 失败会抛 :class:`JournalWriteError`，调用方必须
  在进入 swapping 前确认状态已落盘，失败就中止升级（T13 的 F-03）。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path

JOURNAL_NAME = "update-transaction.json"
STATUS_NAME = "status.json"
LOG_NAME = "update-recovery.log"
PREPARE_PREFIX = "prepare-"
SWAP_DIR = "swap-old"

# 这些阶段表示“事务还没收尾”，启动时必须处理（committed 只收尾，不回退）
UNFINISHED = {"preparing", "prepared", "swapping", "swapped", "committed"}


class JournalWriteError(RuntimeError):
    """事务日志写不进去。调用方必须把它当成“升级失败”，不能继续替换文件。"""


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


def _load_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def read(root: str | Path) -> dict:
    """读事务日志；正式文件缺失时回退到 ``.tmp`` 快照。

    T23-03 强杀复验复现（``t23_kill_harness.py swap-kill``，5 次里 2 次命中）：
    Windows 上 ``os.replace`` 的目标在切换瞬间会短暂不存在，若进程恰好在这个
    空窗里被 ``taskkill /F /T`` 杀掉，正式日志会消失、只剩最后一次完整落盘的
    ``update-transaction.json.tmp``。旧实现只读正式文件，于是 ``recover_incomplete``
    判定“没有事务”，留下半新半旧的文件和 ``prepare-*`` 残留。
    ``.tmp`` 是 fsync 过的完整快照（写它在 replace 之前），用它恢复是安全的上界。
    """
    path = journal_path(root)
    data = _load_json(path)
    if data is not None:
        return data
    fallback = _load_json(path.with_name(JOURNAL_NAME + ".tmp"))
    if fallback:
        log(root, "正式事务日志缺失，改用 .tmp 快照恢复事务现场")
        return fallback
    return {}


def write(root: str | Path, **fields) -> dict:
    """原子写事务日志：先写 .tmp、fsync 再 replace，失败抛 :class:`JournalWriteError`。

    旧实现把异常吞掉，结果是“日志没落盘但文件替换继续”，崩溃后无从恢复（T13 F-03）。
    现在改为显式失败：调用方必须在进入 swapping 之前确认写入成功。
    """
    path = journal_path(root)
    data = read(root)
    data.update(fields)
    data["updated_at"] = time.time()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(JOURNAL_NAME + ".tmp")
        payload = json.dumps(data, ensure_ascii=False, indent=2)
        with tmp.open("w", encoding="utf-8") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception as exc:
        log(root, f"写事务日志失败（phase={fields.get('phase')}）：{exc}")
        raise JournalWriteError(f"事务日志写入失败：{exc}") from exc
    return data


def clear(root: str | Path) -> None:
    try:
        journal_path(root).unlink(missing_ok=True)
        journal_path(root).with_name(JOURNAL_NAME + ".tmp").unlink(missing_ok=True)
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

    try:
        write(root, phase=("needs_manual" if missing else "undone"), current="")
    except JournalWriteError:
        # 回退本身已经把文件挪回去了；日志写不进去只影响审计，不能让启动崩掉
        log(root, "回退完成，但事务日志未能更新（磁盘/权限问题）")
    log(root, f"事务回退：恢复 {restored}，删除新增 {removed}，缺失 {missing}")
    return {"restored": restored, "removed": removed, "missing": missing}


def commit(root: str | Path, **extra) -> dict:
    """提交点：新版本已通过健康检查，之后无论怎么被强杀都不再回退。

    写入失败会抛 :class:`JournalWriteError` —— 调用方此时应中止升级并回滚，
    绝不能把“提交状态没落盘”当成成功。
    """
    return write(root, phase="committed", committed_at=time.time(), **extra)


def finish(root: str | Path, **extra) -> bool:
    """升级成功收尾：删除换下来的旧文件和空目录，日志写成 done 留作审计。

    收尾失败不影响“新版本已经在跑”的事实：日志停在 committed，下次启动的
    :func:`recover_incomplete` 会把它当作“只差收尾”再收一次，不会回退。
    """
    root = Path(root)
    updates = updates_dir(root)
    _remove(updates / SWAP_DIR)
    for path in updates.glob(PREPARE_PREFIX + "*"):
        _remove(path)
    try:
        write(root, phase="done", current="", **extra)
    except JournalWriteError:
        log(root, "收尾时事务日志未能写成 done，保持 committed，下次启动会重新收尾")
        return False
    return True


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


def process_instance(pid: int) -> str:
    """返回进程的稳定身份标识（启动时间戳），取不到返回 ""。

    PID 会被系统复用，单靠 PID 判断“执行器是否还活着”会把无关新进程当成它（T13 F-02）。
    - Windows：`GetProcessTimes` 的创建时间（FILETIME）；
    - Linux：`/proc/<pid>/stat` 第 22 个字段 `starttime`；
    - 其他平台（macOS 等）：不猜，返回 ""，由 :func:`owner_state` 走保守降级。
    """
    if pid <= 0:
        return ""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(0x1000, False, int(pid))
            if not handle:
                return ""
            try:
                creation = wintypes.FILETIME()
                exit_t = wintypes.FILETIME()
                kernel_t = wintypes.FILETIME()
                user_t = wintypes.FILETIME()
                ok = kernel32.GetProcessTimes(
                    handle, ctypes.byref(creation), ctypes.byref(exit_t),
                    ctypes.byref(kernel_t), ctypes.byref(user_t))
                if not ok:
                    return ""
                value = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
                return f"win:{value}"
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return ""
    if sys.platform.startswith("linux"):
        try:
            raw = Path(f"/proc/{int(pid)}/stat").read_text(encoding="utf-8", errors="replace")
            # comm 字段可能包含空格与括号，取最后一个 ')' 之后的字段再数
            tail = raw[raw.rfind(")") + 2:].split()
            starttime = tail[19]          # 整个 stat 的第 22 个字段
            return f"linux:{starttime}"
        except Exception:
            return ""
    return ""


def owner_identity(pid: int | None = None) -> dict:
    """给事务日志用的持有者身份：PID + 启动时间戳（尽力而为）。"""
    pid = os.getpid() if pid is None else int(pid)
    return {"owner_pid": pid, "owner_instance": process_instance(pid)}


def owner_state(j: dict, *, max_age: float = 6 * 3600) -> dict:
    """判断事务持有者是否仍在执行，返回可审计的状态字典。

    ``active=True`` 表示“原持有者还活着，不要动文件”；任何不确定的情况都偏保守，
    因为回退正在运行的升级比多等一次启动危险得多。
    """
    try:
        pid = int(j.get("owner_pid") or 0)
    except Exception:
        pid = 0
    recorded = str(j.get("owner_instance") or "")
    try:
        updated_at = float(j.get("updated_at") or 0)
    except Exception:
        updated_at = 0.0
    state = {"pid": pid, "recorded": recorded, "current": "", "alive": False,
             "verified": "unavailable", "fresh": False, "active": False}

    if pid <= 0 or pid == os.getpid():
        return state
    if not _pid_alive(pid):
        return state

    state["alive"] = True
    state["fresh"] = (time.time() - updated_at) < max_age
    current = process_instance(pid)
    state["current"] = current
    if recorded and current:
        if recorded != current:
            state["verified"] = "mismatch"     # PID 被复用：原持有者其实已经退出
            return state
        state["verified"] = "match"
    elif recorded and not current:
        state["verified"] = "unknown"          # 拿不到身份：保守保留保护
    else:
        state["verified"] = "unrecorded"       # 老日志没有身份字段：退回 PID 判定
    state["active"] = state["fresh"]
    return state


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

    返回 {"action": "none"} 或 {"action": "recovered"/"completed"/"needs_manual"/"in_progress", ...}。
    永远不会抛异常：恢复失败只记录日志并把状态写成需要人工处理。

    重要：升级执行器替换完文件后要启动新服务，新服务的 run.py 也会走到这里。
    此时事务还在进行中（phase=swapped），绝不能把刚换好的新版本又撤回去；
    因此日志里记了 owner_pid + owner_instance，只要原执行器还活着就跳过，等它自己写 done。
    """
    root = Path(root)
    try:
        j = read(root)
        phase = str(j.get("phase") or "")
        if not j or phase == "needs_manual":
            return {"action": "none"}
        if phase == "recovered":
            # T16 F03：回退已落盘（phase=recovered）、状态文件却没写成时，
            # 界面会永远停在“正在替换程序文件”。这里补齐状态，不动任何文件。
            return _reconcile_recovered_status(root, j)
        if phase == "done":
            return _reconcile_done_status(root, j)
        if phase not in UNFINISHED:
            return {"action": "none"}

        owner = owner_state(j)
        if owner["active"]:
            log(root, f"升级事务仍由进程 {owner['pid']} 执行中（phase={phase}，"
                      f"身份={owner['verified']}），本次不恢复")
            return {"action": "in_progress", "owner_pid": owner["pid"], "phase": phase,
                    "owner_verified": owner["verified"]}
        if owner["alive"] and owner["verified"] == "mismatch":
            log(root, f"PID {owner['pid']} 已被复用（记录 {owner['recorded']} / 现在 "
                      f"{owner['current']}），按原持有者已退出处理")

        # 提交点之后只收尾，绝不回退：新版本已经通过健康检查
        if phase == "committed":
            return _finalize_committed(root, j)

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
            try:
                write(root, phase="needs_manual", error="stash_missing",
                      missing=result["missing"])
            except JournalWriteError:
                log(root, "标记 needs_manual 时日志写入失败")
            _write_status(root, state="error", message=message, error="stash_missing",
                          restored=False, needs_manual=True, target=target,
                          from_version=from_version)
            log(root, "自动恢复不完整，已标记 needs_manual")
            return {"action": "needs_manual", **result}

        try:
            write(root, phase="recovered", current="", error="interrupted",
                  recovered_at=time.time())
        except JournalWriteError:
            log(root, "恢复完成但日志写入失败，文件已回退")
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


def _reconcile_done_status(root: Path, j: dict) -> dict:
    """phase=done 但 status 没写成 done（收尾成功、状态写入失败）：把状态补齐。"""
    try:
        status = json.loads(status_path(root).read_text(encoding="utf-8"))
    except Exception:
        status = {}
    if isinstance(status, dict) and str(status.get("state") or "") == "done":
        return {"action": "none"}
    target = str(j.get("target") or "")
    to_version = str(j.get("to_version") or target.lstrip("vV"))
    _write_status(root, state="done", progress=100, restored=False, target=target,
                  to_version=to_version, current=to_version, error="",
                  completed_by_recovery=True,
                  message=(f"升级到 {target or to_version} 已完成"
                           "（此前状态文件未更新，启动时已补齐）。"))
    log(root, "事务已完成，启动时补齐了 status=done")
    return {"action": "status_reconciled", "target": target}


def _reconcile_recovered_status(root: Path, j: dict) -> dict:
    """phase=recovered 但状态文件没写成 error：补齐状态，文件已回退不再动。

    T16 F03：日志写失败时 :func:`undo` 仍把文件挪回旧版本，随后
    ``write(phase="recovered")`` 成功、``_write_status`` 却失败的情况会出现
    “日志说已恢复、界面还停在正在替换”。启动钩子补齐这条状态即可。
    """
    try:
        status = json.loads(status_path(root).read_text(encoding="utf-8"))
    except Exception:
        status = {}
    state = str(status.get("state") or "") if isinstance(status, dict) else ""
    if state in ("error", "done"):
        return {"action": "none"}
    target = str(j.get("target") or "")
    from_version = str(j.get("from_version") or "")
    _write_status(
        root, state="error", restored=True, target=target, from_version=from_version,
        error="upgrade_interrupted",
        message=("上次升级在替换文件时被中断，已自动恢复到旧版本"
                 f"{('（' + from_version + '）') if from_version else ''}。"
                 "程序文件完整，数据未受影响，可以重新发起升级。"))
    log(root, "回退已完成、状态文件缺失，启动时补齐 status=error(restored)")
    return {"action": "status_reconciled", "restored": True, "target": target}


def _finalize_committed(root: Path, j: dict) -> dict:
    """phase=committed 的收尾：保留新版本、清掉 swap-old/prepare、把状态补成 done。

    走到这里说明升级在“健康检查已通过、收尾没做完”之间被强杀。旧实现会把它当
    未完成事务回退，导致成功升级被撤销（T13 F-01）；现在只收尾、不回退。
    """
    target = str(j.get("target") or "")
    to_version = str(j.get("to_version") or target.lstrip("vV"))
    updated = updates_dir(root)
    _remove(updated / SWAP_DIR)
    for path in updated.glob(PREPARE_PREFIX + "*"):
        _remove(path)
    try:
        write(root, phase="done", current="", error="", completed_at=time.time(),
              completed_by_recovery=True)
    except JournalWriteError:
        log(root, "收尾时事务日志写入失败，保持 committed，下次启动再收尾")
    status = {}
    try:
        status = json.loads(status_path(root).read_text(encoding="utf-8"))
    except Exception:
        status = {}
    already_done = str(status.get("state") or "") == "done"
    if not already_done:
        _write_status(
            root, state="done", progress=100, restored=False, target=target,
            to_version=to_version, current=to_version, error="",
            completed_by_recovery=True,
            message=(f"升级到 {target or to_version} 已完成（收尾阶段被中断，"
                     "启动时已确认新版本并自动收尾，未回退旧版本）。"))
    log(root, f"已收尾未完成事务：保留新版本 {target or to_version}，未回退")
    return {"action": "completed", "target": target, "to_version": to_version,
            "status_already_done": already_done}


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
