"""独立更新执行器：停止旧服务 → 替换代码 → 启动新版本。

这个脚本只使用标准库，并且会被复制到 data/updates 后再启动，
所以替换 backend/ 时不会把自己的运行代码删掉。

用法（由 backend/services/updater.py 自动调用）：
  python apply_update.py --root ... --stage ... --target v0.10.1.2 --backup ... --zip ...
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

PROTECTED = {
    "data", "models", "platforms", ".venv", "venv", ".git", ".github",
    ".pytest_cache", "__pycache__", "tests", "dist", "build",
}
PROTECTED_SUFFIX = (".log", ".db", ".db-wal", ".db-shm", ".pid", ".port", ".tmp")
STATUS_DEFAULT = {
    "state": "idle", "message": "", "progress": 0,
    "target": "", "from_version": "", "to_version": "",
}


def log(path: Path, message: str) -> None:
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(f"[{stamp}] {message}\n")
    except Exception:
        pass


def write_status(path: Path, state: str, message: str, progress: int, extra: dict | None = None) -> bool:
    try:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            data = dict(STATUS_DEFAULT)
        data.update({"state": state, "message": message, "progress": int(progress),
                     "updated_at": time.time()})
        if extra:
            data.update(extra)
        tmp = path.with_name("status.json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def safe_status(status: Path, log_path: Path, state: str, message: str, progress: int,
                extra: dict | None = None) -> bool:
    """写状态并把写入结果写进日志。

    T16 F03：状态文件写不进去时以前是静默吞掉，用户只看到旧状态；
    现在失败会在 apply.log 里留痕，不再“假装写成功”。
    """
    ok = write_status(status, state, message, progress, extra)
    if not ok:
        log(log_path, f"状态文件写入失败（{state}）：{message}")
    return ok


def read_port(root: Path) -> int:
    """运行端口以 data/workbench.port 为准，config.json 的 port 只是默认值。"""
    try:
        raw = (root / "data" / "workbench.port").read_text(encoding="utf-8").strip()
        if raw:
            return int(raw)
    except Exception:
        pass
    try:
        cfg = json.loads((root / "data" / "config.json").read_text(encoding="utf-8"))
        return int(cfg.get("port") or 9100)
    except Exception:
        return 9100


def start_script_args(port: int) -> list[str]:
    """Windows 启动脚本显式带上原端口；POSIX 由 start_script_env 传 PORT。"""
    if os.name == "nt":
        return ["-NoBrowser", "-Port", str(int(port))]
    return []


def start_script_env(port: int) -> dict[str, str] | None:
    if os.name == "nt":
        return None
    return {"PORT": str(int(port))}


def port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1.5):
            return True
    except Exception:
        return False


def run_script(root: Path, name: str, args: list[str], log_path: Path,
               env_extra: dict[str, str] | None = None) -> None:
    script = root / name
    if not script.exists():
        raise RuntimeError(f"找不到启动脚本：{name}")
    if os.name == "nt":
        cmd = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), *args]
    else:
        cmd = ["bash", str(script), *args]
    log(log_path, "执行：" + " ".join(cmd))
    # 不能把子进程 stdout 接到管道：start.ps1 拉起的后台服务可能继承这个管道，
    # 导致 start.ps1 明明已经退出，subprocess 还在等管道 EOF，更新状态卡在 restarting。
    # 改成写临时文件，父进程退出即可返回。
    out_path = log_path.with_name(log_path.name + f".{name}.out")
    err_path = log_path.with_name(log_path.name + f".{name}.err")
    env = None
    if env_extra:
        env = dict(os.environ)
        env.update(env_extra)
        log(log_path, "环境：" + " ".join(f"{k}={v}" for k, v in env_extra.items()))
    with open(out_path, "wb") as out, open(err_path, "wb") as err:
        proc = subprocess.run(cmd, cwd=str(root), stdout=out, stderr=err, timeout=300, env=env)
    for path, label in ((out_path, ""), (err_path, "错误输出：")):
        try:
            text = read_script_output(path).strip()
        except Exception:
            text = ""
        if text:
            log(log_path, label + text[-8000:])
        try:
            path.unlink(missing_ok=True)
        except Exception:
            pass
    if proc.returncode != 0:
        raise RuntimeError(f"{name} 退出码 {proc.returncode}")


def read_script_output(path: Path) -> str:
    """读取启动脚本输出，兼容 Windows PowerShell 的 GBK 与 Linux/macOS 的 UTF-8。

    Windows PowerShell 5.1 把输出写进文件时按系统 ANSI 编码写，直接当 UTF-8
    读会整段乱码，更新失败时用户看不懂日志。
    """
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gbk"):
        try:
            text = raw.decode(enc)
        except Exception:
            continue
        if "\ufffd" not in text:
            return text
    return raw.decode("utf-8", errors="replace")


def wait_port_closed(port: int, seconds: int = 25) -> bool:
    for _ in range(seconds * 2):
        if not port_open(port):
            return True
        time.sleep(0.5)
    return False


def wait_health(port: int, target: str, seconds: int = 90) -> str:
    """等新服务起来；返回健康检查里的版本号。"""
    last = ""
    for _ in range(seconds * 2):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as r:
                body = json.loads(r.read().decode("utf-8"))
                last = str(body.get("version") or "")
                if last:
                    if not target:
                        return last
                    if target.lstrip("vV") == last.lstrip("vV"):
                        return last
        except Exception:
            pass
        time.sleep(0.5)
    return last


def should_copy(name: str) -> bool:
    return name not in PROTECTED and not name.endswith(PROTECTED_SUFFIX)


def entry_digest(path: Path) -> str:
    """单个顶层条目的稳定摘要：文件取 SHA-256，目录取“相对路径 + 大小 + 内容哈希”树摘要。

    T28：升级时把“由更新包新增的顶层条目”的摘要写进事务日志（``upgrade_digests``），
    回滚时才能在不靠文件名、不靠时间戳的前提下判断它是否仍是更新包原样文件；
    用户改过的文件摘要会变，回滚必须保留而不是删除。
    """
    p = Path(path)
    h = hashlib.sha256()
    if p.is_symlink():
        h.update(b"symlink\0" + os.readlink(p).encode("utf-8", "replace"))
        return h.hexdigest()
    if p.is_dir():
        h.update(b"dir\0")
        for item in sorted(p.rglob("*"), key=lambda q: q.as_posix()):
            rel = item.relative_to(p).as_posix()
            h.update(rel.encode("utf-8", "replace") + b"\0")
            if item.is_symlink():
                h.update(b"symlink\0" + os.readlink(item).encode("utf-8", "replace"))
                continue
            if item.is_dir():
                h.update(b"dir\0")
                continue
            file_hash = hashlib.sha256()
            with item.open("rb") as f:
                for chunk in iter(lambda: f.read(1024 * 1024), b""):
                    file_hash.update(chunk)
            h.update(int(item.stat().st_size).to_bytes(8, "big") + file_hash.digest())
        return h.hexdigest()
    h.update(b"file\0")
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def journal_module(root: Path):
    """拿到根目录下的 update_journal（只依赖标准库）。

    执行器被复制到 data/updates 后运行，sys.path[0] 是 data/updates，
    这里显式把 root 加进来；拿不到就返回 None，由调用方退回旧的非事务替换。
    """
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    try:
        import update_journal  # noqa: PLC0415

        return update_journal
    except Exception:
        return None


def _replace(src: Path, dst: Path) -> None:
    """把 src 换到 dst。同盘 rename 是原子的；测试在这一层注入中断。"""
    os.replace(src, dst)


def copy_tree(src: Path, root: Path, status: Path, progress_start: int, progress_end: int,
              log_path: Path) -> None:
    items = [p for p in sorted(src.iterdir(), key=lambda p: p.name) if should_copy(p.name)]
    if not items:
        raise RuntimeError("更新包为空")
    total = max(1, len(items))
    for idx, item in enumerate(items, 1):
        dest = root / item.name
        log(log_path, f"替换 {item.name}")
        if dest.is_dir():
            shutil.rmtree(dest)
        elif dest.exists():
            dest.unlink()
        if item.is_dir():
            shutil.copytree(item, dest)
        else:
            shutil.copy2(item, dest)
        pct = progress_start + int((progress_end - progress_start) * idx / total)
        write_status(status, "applying", f"正在替换程序文件（{idx}/{total}）…", pct)


def _prune_upgrade_created(journal, root: Path, stash_root: Path, prev: dict,
                           restore_names: list[str], swapped: list[str],
                           log_path: Path) -> tuple[list[str], list[dict]]:
    """回滚收尾：把“上次升级新增、且升级后未被改动”的顶层条目移出程序目录。

    T28 R1：升级时日志记录 ``upgrade_created`` + ``upgrade_digests``（更新包原样文件摘要）。
    回滚只处理同时满足以下三条的条目：
      1. 上次升级记录为“更新包新增”（升级前该路径不存在，不可能是用户文件被覆盖）；
      2. 不在这次回滚的备份清单里（旧版本没有它）；
      3. 当前仍存在，且摘要与升级时记录一致（用户没有改过）。
    被用户改过的、没有摘要证据（T28 之前的老日志）、或已被删除的，一律保留/跳过，
    并写进 ``pruned_kept`` 供诊断，绝不按文件名或时间戳猜归属。

    移动方式与主交换一致：先写 ``current=name`` 再 rename 到 swap-old，最后把这些名字
    追加进 ``swapped``；回滚被强杀时 ``update_journal.undo()`` 会把它们原样挪回，
    不会出现“回滚撤销了但新版本文件已经没了”的半截状态。
    """
    if not journal:
        return [], []
    provenance = [str(n) for n in (prev.get("upgrade_created") or [])]
    if not provenance:
        # 兼容 T28 之前的日志：只有 created、没有摘要。仍然不做删除（没有“未被改动”的证据），
        # 但要如实报告“这些条目归属待确认”，否则用户无法知道回滚后为什么还留着它们。
        legacy = (str(prev.get("operation") or "upgrade") != "rollback"
                  and str(prev.get("phase") or "") in ("done", "committed"))
        if legacy:
            provenance = [str(n) for n in (prev.get("created") or [])]
    digests = prev.get("upgrade_digests") or {}
    digests = digests if isinstance(digests, dict) else {}
    restored = {str(n) for n in restore_names}
    pruned: list[str] = []
    kept: list[dict] = []
    for name in provenance:
        if not name or name in restored:
            continue
        dest = root / name
        if not dest.exists():
            continue
        want = str(digests.get(name) or "")
        if not want:
            kept.append({"name": name, "reason": "unknown_provenance"})
            log(log_path, f"回滚保留 {name}：升级日志没有它的摘要，无法证明未被改动")
            continue
        try:
            got = entry_digest(dest)
        except Exception as exc:
            kept.append({"name": name, "reason": "digest_failed"})
            log(log_path, f"回滚保留 {name}：计算摘要失败（{exc}）")
            continue
        if got != want:
            kept.append({"name": name, "reason": "modified"})
            log(log_path, f"回滚保留 {name}：内容与升级时不一致（可能是用户修改）")
            continue
        keep = stash_root / name
        if keep.exists() or keep.is_symlink():
            _remove(keep)
        journal.write(root, phase="swapping", current=name)
        _replace(dest, keep)
        swapped.append(name)
        pruned.append(name)
        journal.write(root, swapped=swapped, current="", pruned=pruned, pruned_kept=kept)
        log(log_path, f"回滚移除本次升级新增的程序条目：{name}")
    if kept:
        journal.write(root, pruned_kept=kept)
    return pruned, kept


def apply_tree_transactional(src: Path, root: Path, status: Path, progress_start: int,
                             progress_end: int, log_path: Path, *, target: str = "",
                             backup: Path | None = None,
                             from_version: str = "",
                             operation: str = "upgrade",
                             rollback_reason: str = "") -> list[str]:
    """事务化替换程序文件：先完整预拷贝，再逐个 rename 换位。

    与旧的“删一个、拷一个”相比，被杀时不会出现“旧文件已删、新文件只写了一半”：
    - 预拷贝阶段完全不动 root；
    - 交换阶段每一步都是 rename（原子），旧版本先进 swap-old，失败/被杀可原样挪回。
    事务日志写在 data/updates/update-transaction.json，由启动时的
    update_journal.recover_incomplete 负责收尾。

    T24-02：``operation`` 记录这次文件事务是升级还是回滚。两者共用同一套替换机制，
    但被强杀后的正确语义相反（升级回退旧版本 / 回滚撤销回滚），
    启动恢复必须靠这个字段说对话。

    T28：升级完成交换后把“更新包新增条目”的摘要写进 ``upgrade_digests``；
    回滚在恢复完旧文件后按证据清理这些新增条目（见 :func:`_prune_upgrade_created`）。
    """
    journal = journal_module(root)
    if journal is None:
        # T16 F01：缺 update_journal.py 时旧实现会静默退化成“无日志替换”，
        # 被强杀后既没有事务现场也没有启动恢复。宁可直接拒绝升级。
        raise RuntimeError(
            "程序目录缺少 update_journal.py（升级事务日志模块），无法安全替换文件；"
            "请用完整安装包 / 迁移包重新部署后再升级")
    items = [p for p in sorted(src.iterdir(), key=lambda p: p.name) if should_copy(p.name)]
    if not items:
        raise RuntimeError("更新包为空")
    names = [p.name for p in items]
    updates = root / "data" / "updates"
    prepare = updates / f"prepare-{int(time.time())}"
    stash_root = updates / "swap-old"
    # T28：回滚开始前先读上次升级留下的“新增条目 + 摘要”证据；写 preparing 之前读，
    # 因为 write() 会用这次回滚的 created 覆盖 created 字段。
    prev_journal = journal.read(root) if journal else {}
    # 升级前不存在的顶层条目 = 这次由更新包新增的条目，必须在交换前采集
    created_before = [n for n in names if not (root / n).exists()]

    if journal:
        journal.cleanup_stale(root)
        journal.write(root, phase="preparing", target=target, from_version=from_version,
                      to_version=target.lstrip("vV"),
                      backup=str(backup or ""), prepare_dir=str(prepare),
                      items=names, swapped=[], current="", started_at=time.time(),
                      pruned=[], pruned_kept=[],
                      operation=str(operation or "upgrade"),
                      rollback_reason=(str(rollback_reason or "") if operation == "rollback" else ""),
                      **journal.owner_identity(),
                      created=created_before,
                      **({"upgrade_created": [], "upgrade_digests": {}}
                         if operation == "upgrade" else {}))

    # 1) 预拷贝：新版本先完整落到旁边的目录，root 不动
    if prepare.exists():
        shutil.rmtree(prepare, ignore_errors=True)
    prepare.mkdir(parents=True, exist_ok=True)
    for item in items:
        dest = prepare / item.name
        if item.is_dir():
            shutil.copytree(item, dest)
        else:
            shutil.copy2(item, dest)
    log(log_path, f"新版本已完整预拷贝到 {prepare.name}，开始替换 {len(items)} 项")
    if journal:
        journal.write(root, phase="prepared")

    # 2) 交换：旧版本先挪到 swap-old，再把新版本 rename 到位
    stash_root.mkdir(parents=True, exist_ok=True)
    swapped: list[str] = []
    total = len(items)
    for idx, item in enumerate(items, 1):
        name = item.name
        if journal:
            journal.write(root, phase="swapping", current=name)
        dest = root / name
        keep = stash_root / name
        if keep.is_dir():
            shutil.rmtree(keep, ignore_errors=True)
        elif keep.exists():
            keep.unlink()
        if dest.exists():
            _replace(dest, keep)
        _replace(prepare / name, dest)
        swapped.append(name)
        if journal:
            journal.write(root, swapped=swapped, current="")
        pct = progress_start + int((progress_end - progress_start) * idx / total)
        write_status(status, "applying", f"正在替换程序文件（{idx}/{total}）…", pct)

    if journal:
        if operation == "upgrade":
            created = created_before
            created_digests: dict[str, str] = {}
            for name in created:
                target_path = root / name
                if not target_path.exists():
                    continue
                try:
                    created_digests[name] = entry_digest(target_path)
                except Exception as exc:  # 摘要算不出来只影响回滚清理，不阻断升级
                    log(log_path, f"记录更新包新增条目 {name} 的摘要失败：{exc}")
            journal.write(root, phase="swapped", upgrade_created=created,
                          upgrade_digests=created_digests, upgrade_created_at=time.time())
        else:
            journal.write(root, phase="swapped")
            # 旧文件都换回来之后，才清理“上次升级新增且未被改动”的程序条目
            _prune_upgrade_created(journal, root, stash_root, prev_journal, names, swapped,
                                   log_path)
    shutil.rmtree(prepare, ignore_errors=True)
    log(log_path, "程序文件替换完成（事务阶段 swapped）")
    return swapped


def restore_backup(backup: Path, root: Path, status: Path, log_path: Path,
                   *, target: str = "", from_version: str = "",
                   operation: str = "rollback", rollback_reason: str = "manual") -> None:
    if not backup.exists():
        raise RuntimeError("没有找到更新前备份，无法自动回滚")
    restore_root = root / "data" / "updates" / f"restore-{int(time.time())}"
    if restore_root.exists():
        shutil.rmtree(restore_root, ignore_errors=True)
    restore_root.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(backup) as z:
        z.extractall(restore_root)
    # 回滚同样走事务替换：回滚途中被杀也能靠启动恢复把文件挪回一致状态
    apply_tree_transactional(restore_root, root, status, 5, 55, log_path,
                             target=target, backup=backup, from_version=from_version,
                             operation=operation, rollback_reason=rollback_reason)
    shutil.rmtree(restore_root, ignore_errors=True)
    log(log_path, "已从备份恢复旧代码")


def rollback_main(root: Path, backup: Path, target: str, status: Path, log_path: Path, port: int) -> int:
    """用更新前备份回滚代码，保留 data / models / platforms。"""
    extra = {"target": target, "to_version": target.lstrip("vV"), "log": str(log_path),
             "backup": str(backup), "restored": False, "operation": "rollback",
             "rollback_state": "running", "rollback_reason": "manual",
             "error_code": ""}
    log(log_path, f"回滚开始：{target} ← {backup}")
    write_status(status, "restoring", "正在停止服务，准备回滚…", 5, extra)
    try:
        if not backup.is_file():
            raise RuntimeError(f"备份不存在：{backup}")
        stop_args = ["-KeepPid", str(os.getpid())] if os.name == "nt" else []
        run_script(root, "stop.ps1" if os.name == "nt" else "stop.sh", stop_args, log_path)
        if not wait_port_closed(port):
            raise RuntimeError(f"端口 {port} 仍在监听，旧服务没有完全停止")
        write_status(status, "restoring", "正在从备份恢复程序文件…", 20, extra)
        restore_backup(backup, root, status, log_path, target=target,
                       operation="rollback", rollback_reason="manual")
        write_status(status, "restarting", "代码已恢复，正在启动备份版本…", 96, extra)
        run_script(root, "start.ps1" if os.name == "nt" else "start.sh",
                   start_script_args(port), log_path, env_extra=start_script_env(port))
        version = wait_health(port, "")
        if version and target and version.lstrip("vV") != target.lstrip("vV"):
            raise RuntimeError(f"回滚后服务没有按要求启动，健康检查版本：{version}")
        # T24-02：回滚也必须先落“提交点”，再写成功状态。
        # 否则在“回滚已成功、journal.finish 还没写”之间被强杀时，下次启动会把
        # 已经完成的回滚当成未完成事务撤销掉（文件回到回滚前），而状态却说已回滚。
        # 提交点落盘后，启动恢复只会收尾、保留回滚结果。
        journal = journal_module(root)
        pruned: list[str] = []
        kept: list[dict] = []
        if journal:
            try:
                after = journal.read(root)
                pruned = [str(n) for n in (after.get("pruned") or [])]
                kept = list(after.get("pruned_kept") or [])
            except Exception as exc:
                log(log_path, f"读取回滚清理结果失败：{exc}")
        if journal:
            journal.commit(root, target=target, to_version=target.lstrip("vV"),
                           version=str(version or ""), operation="rollback",
                           rollback_state="succeeded")
        write_status(status, "done", f"已回滚到 {target}（服务版本 {version or '启动待确认'}），页面即将刷新",
                     100, {**extra, "error": "", "error_code": "", "restored": True,
                           "rollback_state": "succeeded", "current": version,
                           "rollback_pruned": pruned, "rollback_kept": kept})
        if pruned or kept:
            log(log_path, f"回滚清理：移除本次升级新增 {pruned}，保留 {kept}")
        log(log_path, f"回滚完成：{version}")
        if journal:
            # 回滚完成：磁盘上已是旧版本，上一次升级的新增条目证据随之失效
            journal.finish(root, target=target, restored=True,
                           operation="rollback", rollback_state="succeeded",
                           upgrade_created=[], upgrade_digests={})
        return 0
    except Exception as exc:
        log(log_path, f"回滚失败：{exc}")
        journal = journal_module(root)
        undone = {"restored": [], "removed": [], "missing": []}
        if journal:
            undone = journal.undo(root)
            log(log_path, f"回滚途中失败，已把文件挪回替换前状态：{undone}")
        on_disk = ""
        if journal:
            try:
                on_disk = journal.version_on_disk(root)
            except Exception:
                on_disk = ""
        if undone.get("missing"):
            note = ("部分文件无法自动撤销回滚，请用 data/updates/apply_update.py --restore "
                    "<更新前备份> 重新回滚或重装旧版本；data/ 数据未被改动。")
        else:
            note = (f"已撤销这次回滚，程序仍为回滚前的版本"
                    f"{('（' + on_disk + '）') if on_disk else ''}。")
        write_status(status, "error", f"回滚失败：{exc}。{note}", 0,
                     {**extra, "error": str(exc), "error_code": "rollback_failed",
                      "restored": False, "rollback_state": "failed",
                      "current": on_disk})
        try:
            run_script(root, "start.ps1" if os.name == "nt" else "start.sh",
                       start_script_args(port), log_path, env_extra=start_script_env(port))
        except Exception:
            pass
        return 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", required=True)
    ap.add_argument("--stage", default="")
    ap.add_argument("--target", required=True)
    ap.add_argument("--backup", default="")
    ap.add_argument("--zip", default="")
    ap.add_argument("--restore", default="")
    ap.add_argument("--status", required=True)
    ap.add_argument("--log", required=True)
    args = ap.parse_args()

    root = Path(args.root)
    stage = Path(args.stage) if args.stage else None
    backup = Path(args.backup) if args.backup else None
    zip_path = Path(args.zip) if args.zip else None
    status = Path(args.status)
    log_path = Path(args.log)
    port = read_port(root)

    if args.restore:
        return rollback_main(root, Path(args.restore), args.target, status, log_path, port)

    extra = {"target": args.target, "to_version": args.target.lstrip("vV"), "log": str(log_path)}

    log(log_path, f"更新开始：{args.target}，端口 {port}")
    safe_status(status, log_path, "applying", "正在停止旧服务…", 80, extra)
    try:
        if not backup.exists():
            raise RuntimeError(f"备份不存在：{backup}")
        stop_args = ["-KeepPid", str(os.getpid())] if os.name == "nt" else []
        run_script(root, "stop.ps1" if os.name == "nt" else "stop.sh", stop_args, log_path)
        if not wait_port_closed(port):
            raise RuntimeError(f"端口 {port} 仍在监听，旧服务没有完全停止")
        safe_status(status, log_path, "applying", "正在替换程序文件…", 82, extra)
        apply_tree_transactional(stage, root, status, 82, 95, log_path,
                                 target=args.target, backup=backup,
                                 from_version=extra.get("from_version", ""))
        safe_status(status, log_path, "restarting", "代码已替换，正在启动新版本…", 96, extra)
        run_script(root, "start.ps1" if os.name == "nt" else "start.sh",
                   start_script_args(port), log_path, env_extra=start_script_env(port))
        version = wait_health(port, args.target)
        if version.lstrip("vV") != args.target.lstrip("vV"):
            raise RuntimeError(f"新服务没有按要求启动，健康检查版本：{version or '无响应'}")
        # C-1：先落“提交点”，再写成功状态。
        # 提交点一旦落盘，之后被强杀只会收尾，不会回退；写入失败则抛异常走回滚。
        journal = journal_module(root)
        if journal:
            journal.commit(root, target=args.target, to_version=args.target.lstrip("vV"),
                           version=str(version or ""))
        safe_status(status, log_path, "done", f"已更新到 {args.target}，页面即将自动刷新", 100,
                     {**extra, "error": "", "restored": False,
                      "current": args.target.lstrip("vV")})
        log(log_path, f"更新完成：{version}")
        if journal:
            journal.finish(root, target=args.target, restored=False,
                           to_version=args.target.lstrip("vV"))
        shutil.rmtree(stage, ignore_errors=True)
        # T22：--zip 是可选参数，不带时 zip_path 为 None。原实现无条件 unlink，
        # 会在“提交点已落盘、更新其实成功”之后抛 AttributeError，进而误判升级失败并回滚。
        if zip_path is not None:
            zip_path.unlink(missing_ok=True)
        return 0
    except Exception as exc:
        log(log_path, f"更新失败：{exc}")
        journal_failed = type(exc).__name__ == "JournalWriteError"
        if journal_failed:
            log(log_path, "事务日志写入失败：升级中止，不会继续替换程序文件")
        journal = journal_module(root)
        j_state: dict = {}
        if journal:
            try:
                j_state = journal.read(root) or {}
            except Exception as read_exc:  # 日志损坏 / 不可读：按“状态未知”处理
                log(log_path, f"事务日志读取失败，按未知状态处理：{read_exc}")
                j_state = {}
        j_phase = str(j_state.get("phase") or "")
        j_swapped = [str(n) for n in (j_state.get("swapped") or [])]
        j_current = str(j_state.get("current") or "")
        # 事务日志文件是否存在：不存在 = 一次都没写成功（例如磁盘满在 preparing），
        # 而“存在但读不出来”不能当成未动过文件（可能已经换了一半），按未知处理。
        journal_file_exists = True
        if journal:
            try:
                journal_file_exists = journal.journal_path(root).exists()
            except Exception:
                journal_file_exists = True
        # 程序目录是否一个文件都没被换过：
        # - preparing / prepared：只做了预拷贝，root 未动；
        # - swapping 但 swapped 与 current 都为空：第一条 rename 还没发生；
        # - 日志一次都没写成：替换根本没开始。
        files_untouched = (j_phase in ("preparing", "prepared") and not j_swapped and not j_current) or (
            not journal_file_exists and not j_swapped and not j_current)
        safe_status(status, log_path, "error", f"更新失败：{exc}", 0,
                    {**extra, "error": str(exc), "files_untouched": files_untouched,
                     **({"journal_write_failed": True} if journal_failed else {})})
        undone = {"restored": [], "removed": [], "missing": []}
        if journal:
            undone = journal.undo(root)
            if undone["restored"] or undone["missing"]:
                log(log_path, f"替换阶段失败，已把文件挪回旧版本：{undone}")
        untouched = files_untouched and not undone["missing"] and not undone["restored"]

        if untouched:
            # T16 F03：日志写不进去时，“回滚”本身也要写事务日志，只会二次失败。
            # 既然一个文件都没换，正确做法是直接把旧版本重新拉起来，不做无效回滚。
            log(log_path, "程序文件未被替换，跳过回滚，直接启动旧版本")
            try:
                safe_status(status, log_path, "restoring",
                            "更新失败，程序文件未被替换，正在启动旧版本…", 5, extra)
                run_script(root, "start.ps1" if os.name == "nt" else "start.sh",
                           start_script_args(port), log_path, env_extra=start_script_env(port))
                old = wait_health(port, "")
                safe_status(
                    status, log_path, "error",
                    (f"升级在写事务日志时失败，程序文件未被替换（程序目录仍是旧版本"
                     f" {old or '启动待确认'}）：{exc}。"
                     "请检查 data/updates 的磁盘空间与写权限后重试升级。"),
                    0, {**extra, "error": str(exc), "restored": False, "files_untouched": True,
                        "untouched": True,
                        **({"journal_write_failed": True} if journal_failed else {})})
                log(log_path, f"旧版本已重新启动：{old or '启动待确认'}")
            except Exception as start_exc:
                log(log_path, f"重新启动旧版本失败：{start_exc}")
                safe_status(
                    status, log_path, "error",
                    ("升级在写事务日志时失败且旧版本没能重新启动，需要人工处理："
                     "1) 检查 data/updates 的磁盘空间与写权限；2) 手动执行 start 脚本启动旧版本；"
                     f"3) 详细原因见 {log_path}。升级错误：{exc}；启动错误：{start_exc}"),
                    0, {**extra, "error": str(exc), "restore_error": str(start_exc),
                        "files_untouched": True, "needs_manual": True,
                        **({"journal_write_failed": True} if journal_failed else {})})
        else:
            try:
                safe_status(status, log_path, "restoring", "更新失败，正在回滚旧版本…", 5, extra)
                # 新版本可能已经启动（例如健康检查版本不符），必须先停掉它，
                # 否则恢复旧代码后 start.ps1 会报告“已在运行”，实际还跑着新版本。
                stop_args = ["-KeepPid", str(os.getpid())] if os.name == "nt" else []
                run_script(root, "stop.ps1" if os.name == "nt" else "stop.sh", stop_args, log_path)
                if not wait_port_closed(port):
                    raise RuntimeError(f"端口 {port} 仍在监听，新服务没有完全停止")
                restore_backup(backup, root, status, log_path, target=args.target,
                               operation="rollback", rollback_reason="upgrade_failed")
                run_script(root, "start.ps1" if os.name == "nt" else "start.sh",
                           start_script_args(port), log_path, env_extra=start_script_env(port))
                old = wait_health(port, "")
                # 只有健康检查真的回答上旧版本，才敢写“已回滚到旧版本”
                safe_status(
                    status, log_path, "error",
                    (f"更新失败，已回滚到旧版本（{old}）：{exc}" if old else
                     f"更新失败，文件已恢复为旧版本，但旧版本没有确认启动：{exc}"),
                    0, {**extra, "error": str(exc), "restored": bool(old),
                        "files_untouched": False,
                        **({"journal_write_failed": True} if journal_failed else {})})
                if journal:
                    journal.finish(root, target=args.target, restored=True)
            except Exception as restore_exc:
                log(log_path, f"回滚也失败：{restore_exc}")
                restore_journal_failed = type(restore_exc).__name__ == "JournalWriteError"
                if restore_journal_failed:
                    log(log_path, "回滚过程中事务日志仍写不进去：文件可能已恢复，但状态无法落盘")
                manual_note = (
                    "升级失败后自动回滚也没能完成，程序目录可能处于新旧混合状态，需要人工处理："
                    "1) 修复 data/updates 的磁盘空间 / 写权限；"
                    "2) 重新启动程序，启动钩子会按事务日志自动把旧文件挪回原位；"
                    "3) 仍无法启动时执行 data/updates/apply_update.py --restore <更新前备份>，"
                    "或重新安装旧版本；data/ 目录不被升级事务改动。"
                )
                safe_status(status, log_path, "error",
                            f"{manual_note}升级错误：{exc}；回滚错误：{restore_exc}",
                            0, {**extra, "error": str(exc), "restore_error": str(restore_exc),
                                "restored": False, "files_untouched": False,
                                "needs_manual": True,
                                "journal_write_failed": bool(journal_failed or restore_journal_failed),
                                "manual_steps": [
                                    "检查 data/updates 磁盘空间与写权限",
                                    "重启程序，等待启动钩子自动恢复",
                                    "必要时 apply_update.py --restore <更新前备份> 或重装旧版本",
                                ]})
        # 失败路径也必须回收暂存目录与更新包：旧实现只在成功分支清理，
        # 每次失败都会在 data/updates/ 留下 stage-*，久了会占满磁盘并干扰下次升级。
        for path, label in ((stage, "暂存目录"), (zip_path, "更新包")):
            if not path:
                continue
            try:
                if path.is_dir():
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    path.unlink(missing_ok=True)
                log(log_path, f"已清理{label}：{path}")
            except Exception as clean_exc:
                log(log_path, f"清理{label}失败：{clean_exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

