"""控制台一键更新：检查 GitHub Release / Tag、下载源码包、备份并交给独立进程替换代码。

设计约束：
- 只从固定的 GitHub 仓库取版本，不接受用户传入任意下载地址。
- 版本来源两路：Release（带更新说明）与 Tag（只需打 tag 就能发版），两者取版本更新者。
- 更新包只替换程序代码；data / models / platforms / .venv 永远不动。
- 真正替换代码时当前服务会被停止，所以由独立 runner 进程完成复制和重启；
  更新进度写到 data/updates/status.json，重启后控制台还能读到结果。
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from pathlib import Path

from ..config import BASE_DIR, CREATE_NO_WINDOW, DATA_DIR, IS_WINDOWS, load_config, save_config
from ..version import VERSION
from . import installer

REPO = "shishuihanbei/local-ai-workbench"
RELEASES_API = f"https://api.github.com/repos/{REPO}/releases?per_page=20"
# 没有建 Release 也能更新：Tag 列表同样能拿到源码包地址（archive/refs/tags/<tag>.zip）。
TAGS_API = f"https://api.github.com/repos/{REPO}/tags?per_page=100"
_VERSION_TAG_RE = re.compile(r"^v?\d+(?:\.\d+){1,3}$", re.I)

UPDATES_DIR = DATA_DIR / "updates"
BACKUP_DIR = UPDATES_DIR / "backups"
STATUS_FILE = UPDATES_DIR / "status.json"
LOCK = threading.Lock()

# 更新程序时绝对不覆盖这些目录/文件。
PROTECTED = {
    "data", "models", "platforms", ".venv", "venv", ".git", ".github",
    ".pytest_cache", "__pycache__", "tests", "dist", "build",
}
PROTECTED_SUFFIX = (".log", ".db", ".db-wal", ".db-shm", ".pid", ".port", ".tmp")

_CHECK_CACHE: tuple[float, dict | None] = (0.0, None)
_CHECK_TTL = 600.0
_LATEST: dict | None = None
_APPLYING = False
# 下载/校验/备份阶段可以取消；代码替换一旦开始就不能安全中断。
_CANCEL = threading.Event()
_APPLY_LOCK = threading.Lock()
# 这些阶段还没动旧代码，取消只会清掉下载包和临时解压目录。
CANCELLABLE_STATES = {"downloading", "checking", "backup"}


class UpdateError(RuntimeError):
    pass


class UpdateCancelled(UpdateError):
    pass


def version_key(value: str | None) -> tuple[int, int, int, int]:
    """把 v0.10.1.2 这类版本转成可比较的四段数字。"""
    nums = [int(x) for x in re.findall(r"\d+", str(value or ""))[:4]]
    while len(nums) < 4:
        nums.append(0)
    return tuple(nums)  # type: ignore[return-value]


def _version_label(version: str) -> str:
    return f"v{version}" if not str(version).startswith("v") else str(version)


def _in_container() -> bool:
    if os.environ.get("WORKBENCH_IN_CONTAINER") == "1":
        return True
    try:
        if Path("/.dockerenv").exists():
            return True
        cgroup = Path("/proc/1/cgroup")
        if cgroup.exists():
            text = cgroup.read_text(encoding="utf-8", errors="ignore")
            return "docker" in text or "containerd" in text or "kubepods" in text
    except Exception:
        pass
    return False


def runtime_support() -> dict:
    """更新执行器的运行条件。容器里不能自己换代码再重启，否则执行器会随容器一起退出。"""
    if _in_container():
        return {
            "supported": False,
            "platform": "docker",
            "reason": "当前是容器部署。请在宿主机拉取新镜像并重建容器，工作台内部不会替换容器代码；数据卷里的账号、模型和数据库会保留。",
        }
    if IS_WINDOWS:
        return {"supported": True, "platform": "windows", "reason": ""}
    if sys.platform == "darwin":
        return {"supported": True, "platform": "macos", "reason": ""}
    return {"supported": True, "platform": "linux", "reason": ""}


def _pick_latest(releases: list[dict]) -> dict | None:
    usable = []
    for rel in releases:
        if rel.get("draft") or rel.get("prerelease"):
            continue
        tag = str(rel.get("tag_name") or "")
        if not tag or not _VERSION_TAG_RE.match(tag):
            continue
        usable.append((version_key(tag), rel))
    return max(usable, key=lambda item: item[0])[1] if usable else None


def _release_info(rel: dict | None) -> dict | None:
    if not rel:
        return None
    tag = str(rel.get("tag_name") or "")
    return {
        "tag": tag,
        "version": tag.lstrip("vV"),
        "name": rel.get("name") or tag,
        "body": rel.get("body") or "",
        "published_at": rel.get("published_at") or "",
        "html_url": rel.get("html_url") or "",
        "zip_url": rel.get("zip_url") or rel.get("zipball_url") or f"https://github.com/{REPO}/archive/refs/tags/{tag}.zip",
        "download_url": rel.get("zip_url") or rel.get("zipball_url") or f"https://github.com/{REPO}/archive/refs/tags/{tag}.zip",
        "source": rel.get("source") or "release",
    }


def _tag_as_release(tag: dict) -> dict | None:
    """把 Git Tag 伪装成 Release 结构：不建 Release 也能走同一条更新链路。"""
    name = str(tag.get("name") or "")
    if not _VERSION_TAG_RE.match(name):
        return None
    sha = str((tag.get("commit") or {}).get("sha") or "")
    return {
        "tag_name": name,
        "name": name,
        "draft": False,
        "prerelease": False,
        "zipball_url": tag.get("zipball_url")
        or f"https://github.com/{REPO}/archive/refs/tags/{name}.zip",
        "html_url": f"https://github.com/{REPO}/commit/{sha}"
        if sha else f"https://github.com/{REPO}/releases",
        "body": "",
        "published_at": "",
        "source": "tag",
    }


async def _fetch_tags() -> list[dict]:
    """取全部版本 Tag（最多 300 个，按 100 一页翻）。"""
    items: list[dict] = []
    for page in range(1, 4):
        data = await installer.fetch_json(f"{TAGS_API}&page={page}")
        if not isinstance(data, list) or not data:
            break
        items.extend(data)
        if len(data) < 100:
            break
    return items


async def _fetch_releases(force: bool = False) -> list[dict]:
    """Release 与 Tag 两路合并：有 Release 用它（带更新说明），没有就用 Tag。"""
    global _CHECK_CACHE
    now = time.time()
    if not force and _CHECK_CACHE[1] and now - _CHECK_CACHE[0] < _CHECK_TTL:
        return list((_CHECK_CACHE[1] or {}).get("releases") or [])
    feed_file = str(os.environ.get("WORKBENCH_UPDATE_FEED_FILE") or "").strip()
    if feed_file:
        # 隔离测试/离线演练注入更新源；不设置该环境变量时永远走真实 GitHub API
        try:
            data = json.loads(Path(feed_file).read_text(encoding="utf-8"))
        except Exception as exc:
            raise UpdateError(f"更新测试源不可读：{exc}") from exc
        if not isinstance(data, list) or not data:
            raise UpdateError("更新测试源没有可用 Release")
        _CHECK_CACHE = (now, {"releases": list(data)})
        return list(data)
    merged: dict[str, dict] = {}
    errors: list[str] = []
    try:
        data = await installer.fetch_json(RELEASES_API)
        if not isinstance(data, list):
            raise UpdateError("GitHub 返回的 Release 列表格式不对")
        for rel in data:
            key = str(rel.get("tag_name") or "").lower()
            if key:
                merged[key] = {**rel, "source": "release"}
    except Exception as exc:
        errors.append(f"Release：{exc}")
    try:
        for tag in await _fetch_tags():
            rel = _tag_as_release(tag)
            if not rel:
                continue
            merged.setdefault(rel["tag_name"].lower(), rel)  # 已有 Release 时以 Release 为准
    except Exception as exc:
        errors.append(f"Tag：{exc}")
    if not merged:
        raise UpdateError("GitHub 没有返回 Release 或 Tag：" + "；".join(errors))
    _CHECK_CACHE = (now, {"releases": list(merged.values())})
    return list(merged.values())


async def check_for_update(force: bool = False) -> dict:
    global _LATEST
    releases = await _fetch_releases(force)
    latest = _pick_latest(releases)
    info = _release_info(latest)
    _LATEST = info
    current = VERSION
    newer = bool(info and version_key(info["version"]) > version_key(current))
    skipped_tag = str(load_config().get("update_skipped_tag") or "").strip()
    skipped = bool(newer and skipped_tag and info and
                   version_key(info["version"]) == version_key(skipped_tag))
    has_update = bool(newer and not skipped)
    return {
        "ok": True,
        "current": current,
        "latest": info,
        "has_update": has_update,
        "skipped": skipped,
        "skipped_tag": skipped_tag if skipped else "",
        "checked_at": time.time(),
        "repo": REPO,
        "runtime": runtime_support(),
    }


def skip_update(tag: str) -> dict:
    """记住要跳过的版本；只影响提醒，不会阻止用户手动更新。"""
    global _CHECK_CACHE
    tag = str(tag or "").strip()
    if not tag:
        return {"ok": False, "msg": "缺少要跳过的版本号"}
    cfg = load_config()
    cfg["update_skipped_tag"] = tag
    save_config(cfg)
    _CHECK_CACHE = (0.0, None)
    return {"ok": True, "skipped_tag": tag, "msg": f"已跳过 {tag}，有新版本时仍会提醒；也可以随时取消跳过"}


def clear_skip() -> dict:
    global _CHECK_CACHE
    cfg = load_config()
    old = str(cfg.get("update_skipped_tag") or "")
    cfg["update_skipped_tag"] = ""
    save_config(cfg)
    _CHECK_CACHE = (0.0, None)
    return {"ok": True, "cleared": old, "msg": "已取消跳过，下次检查会正常提示更新"}


def _write_status(**patch) -> dict:
    UPDATES_DIR.mkdir(parents=True, exist_ok=True)
    with LOCK:
        try:
            old = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
        except Exception:
            old = {}
        old.update(patch)
        old["updated_at"] = time.time()
        if "started_at" not in old:
            old["started_at"] = time.time()
        tmp = STATUS_FILE.with_name("status.json.tmp")
        tmp.write_text(json.dumps(old, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, STATUS_FILE)
        return old


def _reset_status(**fields) -> dict:
    """开始新一轮更新/回滚前重置状态文件。

    旧实现全程用字典合并写状态，于是上一轮留下的 `restored=True`、`started_at`
    会被新一轮继承：坏包在「停服之前」就被拒时，CLI 读到旧的 restored 字段，
    会误报「已经自动回滚到上一个版本」，而服务其实一动没动。
    这里一次性写入干净的运行上下文，并给本轮一个 run 令牌，
    让 CLI 只认本轮自己写下的终态。
    """
    UPDATES_DIR.mkdir(parents=True, exist_ok=True)
    run = str(fields.pop("run", "") or uuid.uuid4().hex[:12])
    now = time.time()
    data = {"state": "idle", "message": "", "progress": 0, "error": "",
            "restored": False, "runner_pid": 0, "run": run,
            "started_at": now, "updated_at": now}
    data.update(fields)
    data["run"] = run
    with LOCK:
        tmp = STATUS_FILE.with_name("status.json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, STATUS_FILE)
    return data


def get_status() -> dict:
    try:
        data = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    data.setdefault("state", "idle")
    data.setdefault("message", "尚未检查更新")
    data.setdefault("progress", 0)
    data.setdefault("operation", "upgrade")
    data.setdefault("rollback_state", "")
    data["current"] = VERSION

    # 更新进程被杀、机器断电或服务被手动重启后，status.json 可能停在 applying。
    # 这里根据执行器 PID 判断它是否还活着，避免控制台永远卡在“更新中”且按钮不可用。
    # 注意给 30 秒宽限：Windows 上执行器由 WMI 创建，刚起来那一两秒查 PID 可能查不到
    # （进程已在跑但句柄还没登记），如果立刻判定“已中断”，真实更新还在继续，界面却报失败。
    state = str(data.get("state") or "")
    if state in ("applying", "restarting", "restoring"):
        pid = 0
        try:
            pid = int(data.get("runner_pid") or 0)
        except Exception:
            pid = 0
        age = time.time() - float(data.get("updated_at") or 0)
        alive = False
        if pid:
            try:
                import psutil
                alive = psutil.pid_exists(pid)
            except Exception:
                alive = True
        if (pid and not alive and age > 30) or (not pid and age > 120):
            data["state"] = "error"
            data["progress"] = 0
            if str(data.get("operation") or "") == "rollback":
                # T24-02：执行器是回滚进程时不能说“更新进程已中断/当前版本没有被替换”。
                # 回滚被杀后由启动钩子按事务日志撤销回滚，这里只是还没有恢复现场的兜底口径。
                data["rollback_state"] = "interrupted"
                data["message"] = ("上次回滚进程已中断，回滚没有完成；当前版本仍然有效，"
                                   "可以直接重试回滚")
                data["error"] = "回滚进程已退出，回滚未完成"
                data["error_code"] = "rollback_interrupted"
            else:
                data["message"] = "上次更新进程已中断，当前版本没有被替换，可以直接重试"
                data["error"] = "更新进程已退出，未完成替换"
                data["error_code"] = "upgrade_interrupted"
            data["updated_at"] = time.time()
            try:
                tmp = STATUS_FILE.with_name("status.json.tmp")
                tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp, STATUS_FILE)
            except Exception:
                pass

    # 取消请求发出后进程若被杀（或服务重启），状态会停在 cancelling；
    # 此时没有更新线程会去写 cancelled，界面会永远显示“正在取消”。
    # 超过 60 秒且当前进程已不在更新中，就按“已取消、版本未改动”收口。
    if state == "cancelling" and not _APPLYING:
        age = time.time() - float(data.get("updated_at") or 0)
        if age > 60:
            data["state"] = "cancelled"
            data["progress"] = 0
            data["message"] = "已取消更新，当前版本未改动"
            data["error"] = ""
            data["updated_at"] = time.time()
            try:
                tmp = STATUS_FILE.with_name("status.json.tmp")
                tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp, STATUS_FILE)
            except Exception:
                pass

    # 手工换代码（解压新版本、直接改 VERSION）不会重写 status.json，
    # 里面可能还留着上一次「已更新到 vX」的记录。版本对不上就当没发生，
    # 否则部署页会一直挂着一条过期提示，写的还是旧版本号。
    done_to = str(data.get("to_version") or "")
    if str(data.get("state") or "") == "done" and done_to and version_key(done_to) != version_key(VERSION):
        data["state"] = "idle"
        data["progress"] = 0
        data["message"] = ""
        data["stale"] = True

    if _APPLYING:
        data["busy"] = True
    return data


def _check_cancel() -> None:
    if _CANCEL.is_set():
        raise UpdateCancelled("更新已取消")


def _cleanup_pending(tag: str) -> None:
    """取消后清掉下载包、断点和临时解压目录；备份保留，仍可用于回滚。"""
    ver = str(tag or "").lstrip("vV")
    if not ver:
        return
    for name in (f"workbench-{ver}.zip", f"workbench-{ver}.zip.part"):
        try:
            (UPDATES_DIR / name).unlink(missing_ok=True)
        except Exception:
            pass
    for path in UPDATES_DIR.glob(f"stage-{ver}-*"):
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)


def cancel_update() -> tuple[bool, str]:
    """取消还没开始替换代码的更新；下载、校验、备份阶段都安全。"""
    global _CANCEL
    with _APPLY_LOCK:
        status = get_status()
        state = str(status.get("state") or "")
        if state == "cancelling":
            return True, "正在取消更新，已下载的临时文件会清理"
        if state in ("applying", "restarting", "restoring"):
            return False, "代码替换或重启已经开始，不能安全取消；请等待完成，或看 apply.log 处理"
        if state not in CANCELLABLE_STATES and not _APPLYING:
            return False, "当前没有正在下载或校验的更新"
        if not _APPLYING and state not in CANCELLABLE_STATES:
            return False, "当前没有可取消的更新"
        _CANCEL.set()
        _write_status(state="cancelling", progress=int(status.get("progress") or 0),
                      message="正在取消更新，清理已下载的临时文件…", error="")
        return True, "正在取消更新"


def _backup_code() -> Path:
    """把即将被覆盖的程序代码压成一个 zip，失败时能回滚。

    T23-03 强杀复验（``t23_kill_harness.py backup-kill``）证明旧实现直接写最终文件名：
    备份到一半被 ``taskkill /F /T`` 杀掉，``data/updates/backups`` 里就会留下一个
    截断的 ``workbench-<ver>-<stamp>.zip``，``list_backups()`` 按文件名把它当成可回滚的
    备份列出来，而它其实打不开——「升级失败能回滚」这条最后的安全网因此失效。
    现在先写 ``.zip.part``，写完全部条目再 ``os.replace`` 原子改名；异常或被杀时
    最终文件名不会出现（被杀时 .part 由下一次备份清理）。
    """
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    # 上一次中断留下的 .part 永远不是有效备份，先清掉再开始
    for stale in BACKUP_DIR.glob("workbench-*.zip.part"):
        try:
            stale.unlink()
        except OSError:
            pass
    stamp = time.strftime("%Y%m%d-%H%M%S")
    path = BACKUP_DIR / f"workbench-{VERSION}-{stamp}.zip"
    partial = path.with_name(path.name + ".part")
    try:
        with zipfile.ZipFile(partial, "w", compression=zipfile.ZIP_DEFLATED) as z:
            for entry in sorted(BASE_DIR.iterdir(), key=lambda p: p.name):
                if entry.name in PROTECTED or entry.name.endswith(PROTECTED_SUFFIX):
                    continue
                if not (entry.is_dir() or entry.is_file()):
                    continue
                if entry.is_dir():
                    for sub in entry.rglob("*"):
                        if sub.is_dir() or sub.name.startswith("."):
                            continue
                        z.write(sub, sub.relative_to(BASE_DIR).as_posix())
                else:
                    z.write(entry, entry.name)
        os.replace(partial, path)
    except BaseException:
        try:
            partial.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    return path


def _extract_and_validate(zip_path: Path, tag: str) -> Path:
    installer._check_archive(zip_path)
    stage_root = UPDATES_DIR / f"stage-{tag.lstrip('vV')}-{int(time.time())}"
    if stage_root.exists():
        shutil.rmtree(stage_root, ignore_errors=True)
    stage_root.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(zip_path) as z:
            z.extractall(stage_root)
    except Exception as exc:
        raise UpdateError(f"更新包解压失败：{exc}") from exc
    candidates = [p for p in stage_root.iterdir() if p.is_dir() and (p / "backend" / "version.py").exists()]
    if not candidates:
        raise UpdateError("更新包里没有找到 backend/version.py，可能不是完整源码包")
    src = candidates[0]
    version_text = (src / "backend" / "version.py").read_text(encoding="utf-8")
    m = re.search(r'VERSION\s*=\s*"([^"]+)"', version_text)
    if not m:
        raise UpdateError("更新包里的版本号格式不对")
    if version_key(m.group(1)) != version_key(tag):
        raise UpdateError(f"更新包版本 {m.group(1)} 与 Release {tag} 不一致")
    return src


def _runner_path() -> Path:
    return Path(__file__).with_name("update_runner.py")


def _spawn_windows_detached(args: list[str], cwd: Path, log_path: Path) -> int:
    """用 WMI 创建更新进程，让它脱离当前服务的进程树。

    直接用 Popen 时，更新进程仍是服务的子进程；stop.ps1 清理服务进程树时
    会把它一起结束（Windows 的 venv 启动器还会再套一层）。WMI 创建出来的
    进程挂在 WmiPrvSE 下，停服务不会连带杀掉它。
    """
    import base64

    cmdline = subprocess.list2cmdline([str(a) for a in args])
    script = (
        "$cmd = '" + cmdline.replace("'", "''") + "'\n"
        "$cwd = '" + str(cwd).replace("'", "''") + "'\n"
        "$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create "
        "-Arguments @{CommandLine=$cmd; CurrentDirectory=$cwd}\n"
        "if ($r.ReturnValue -ne 0) { Write-Output ('WMI_ERROR=' + $r.ReturnValue); exit 1 }\n"
        "Write-Output ('PID=' + $r.ProcessId)\n"
    )
    encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=25, creationflags=CREATE_NO_WINDOW,
    )
    output = (proc.stdout or "").strip()
    if proc.returncode != 0 or "PID=" not in output:
        raise RuntimeError(f"WMI 启动更新进程失败：{output or proc.stderr.strip() or proc.returncode}")
    try:
        pid = int(re.search(r"PID=(\d+)", output).group(1))
    except Exception as exc:
        raise RuntimeError(f"WMI 没有返回更新进程 PID：{output}") from exc
    with open(log_path, "a", encoding="utf-8") as log:
        log.write(f"WMI 更新进程：{output}\n")
    return pid


def _spawn_runner(src: Path, tag: str, backup: Path, zip_path: Path) -> int:
    UPDATES_DIR.mkdir(parents=True, exist_ok=True)
    runner = UPDATES_DIR / "apply_update.py"
    shutil.copy2(_runner_path(), runner)
    log_path = UPDATES_DIR / "apply.log"
    # Windows 的 venv python.exe 只是启动器，会再拉起一个基础解释器子进程。
    # 更新执行器必须直接跑基础解释器，否则 stop.ps1 跳过执行器 PID 时仍可能把启动器结束，
    # 导致真正的执行器被连带终止。执行器只用标准库，基础解释器完全够用。
    runner_python = getattr(sys, "_base_executable", None) or sys.executable
    args = [
        runner_python, str(runner),
        "--root", str(BASE_DIR),
        "--stage", str(src),
        "--target", tag,
        "--backup", str(backup),
        "--zip", str(zip_path),
        "--status", str(STATUS_FILE),
        "--log", str(log_path),
    ]
    with open(log_path, "a", encoding="utf-8") as log:
        log.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] 启动更新进程：{tag}\n")
        log.flush()
    if IS_WINDOWS:
        try:
            return _spawn_windows_detached(args, BASE_DIR, log_path)
        except Exception as exc:
            with open(log_path, "a", encoding="utf-8") as log:
                log.write(f"WMI 方式失败，退回普通子进程：{exc}\n")
    with open(log_path, "a", encoding="utf-8") as log:
        proc = subprocess.Popen(
            args,
            cwd=str(BASE_DIR),
            stdout=log,
            stderr=subprocess.STDOUT,
            close_fds=True,
            creationflags=CREATE_NO_WINDOW,
            start_new_session=not IS_WINDOWS,
        )
    return proc.pid


def _download_progress(done: int, total: int, label: str) -> None:
    if total:
        pct = min(59, 10 + int(done * 49 / total))
    else:
        pct = 10
    now = time.time()
    if pct - int(get_status().get("progress") or 0) >= 3 or now - float(get_status().get("progress_at") or 0) > 0.5:
        _write_status(state="downloading", progress=pct,
                      message=f"{label}下载中 {done / 2**20:.1f}/{total / 2**20:.1f} MB" if total
                      else f"{label}下载中 {done / 2**20:.1f} MB",
                      progress_at=now)


async def _download_zip(url: str, dest: Path) -> None:
    """下载源码包；按直连/加速线路逐个尝试，失败自动换线路。"""
    import httpx

    dest.parent.mkdir(parents=True, exist_ok=True)
    candidates = await installer.choose_fastest(installer.url_candidates(url), label="更新包")
    errors: list[str] = []
    for idx, candidate in enumerate(candidates):
        label = "直连" if idx == 0 else "加速"
        part = dest.with_name(dest.name + ".part")
        try:
            _check_cancel()
            part.unlink(missing_ok=True)
            async with httpx.AsyncClient(follow_redirects=True,
                                         timeout=httpx.Timeout(60, connect=12, read=120)) as client:
                async with client.stream("GET", candidate,
                                         headers={"User-Agent": "workbench-updater"}) as r:
                    r.raise_for_status()
                    total = int(r.headers.get("content-length") or 0)
                    done = 0
                    with part.open("wb") as f:
                        async for chunk in r.aiter_bytes(1024 * 512):
                            _check_cancel()
                            f.write(chunk)
                            done += len(chunk)
                            _download_progress(done, total, label)
            _check_cancel()
            if not installer.looks_like_zip(part):
                raise UpdateError("下载回来的不是 zip，可能被网络拦截或镜像返回了网页")
            os.replace(part, dest)
            return
        except UpdateCancelled:
            part.unlink(missing_ok=True)
            raise
        except Exception as exc:
            part.unlink(missing_ok=True)
            errors.append(f"{label}失败：{type(exc).__name__}")
            continue
    raise UpdateError("更新包下载失败（直连和加速都没通）：" + "；".join(errors[-3:]))


def _runner_python() -> str:
    return getattr(sys, "_base_executable", None) or sys.executable


def _spawn_restore(backup: Path, tag: str) -> int:
    """启动独立执行器，用更新前备份回滚代码。"""
    UPDATES_DIR.mkdir(parents=True, exist_ok=True)
    runner = UPDATES_DIR / "apply_update.py"
    shutil.copy2(_runner_path(), runner)
    log_path = UPDATES_DIR / "apply.log"
    args = [
        _runner_python(), str(runner),
        "--root", str(BASE_DIR),
        "--restore", str(backup),
        "--target", tag,
        "--status", str(STATUS_FILE),
        "--log", str(log_path),
    ]
    with open(log_path, "a", encoding="utf-8") as log:
        log.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] 启动回滚进程：{tag} ← {backup.name}\n")
        log.flush()
    if IS_WINDOWS:
        try:
            return _spawn_windows_detached(args, BASE_DIR, log_path)
        except Exception as exc:
            with open(log_path, "a", encoding="utf-8") as log:
                log.write(f"WMI 方式失败，退回普通子进程：{exc}\n")
    with open(log_path, "a", encoding="utf-8") as log:
        proc = subprocess.Popen(
            args, cwd=str(BASE_DIR), stdout=log, stderr=subprocess.STDOUT,
            close_fds=True, creationflags=CREATE_NO_WINDOW, start_new_session=not IS_WINDOWS,
        )
    return proc.pid


def _backup_version(path: Path) -> str:
    m = re.search(r"workbench-(\d+(?:\.\d+)*)-\d{8}-\d{6}\.zip$", path.name)
    return m.group(1) if m else ""


def list_backups() -> list[dict]:
    if not BACKUP_DIR.is_dir():
        return []
    items = []
    for path in sorted(BACKUP_DIR.glob("workbench-*.zip"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            st = path.stat()
        except OSError:
            continue
        version = _backup_version(path)
        items.append({
            "name": path.name, "version": version,
            "bytes": st.st_size, "created_at": st.st_mtime,
            "label": f"{version or '未知版本'} · {time.strftime('%Y-%m-%d %H:%M', time.localtime(st.st_mtime))}",
        })
    return items[:20]


def _resolve_backup(name: str = "") -> Path | None:
    name = str(name or "").strip()
    if name:
        p = Path(name)
        if p.is_absolute() or ".." in p.parts:
            return None
        p = BACKUP_DIR / p.name
    else:
        # 优先用上次更新记录里的备份；没有就看最新的备份文件
        try:
            data = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
            rel = str(data.get("backup") or "")
            if rel:
                candidate = (BASE_DIR / rel).resolve()
                if candidate.is_file() and str(candidate.parent) == str(BACKUP_DIR.resolve()):
                    return candidate
        except Exception:
            pass
        backups = list_backups()
        if not backups:
            return None
        p = BACKUP_DIR / backups[0]["name"]
    try:
        p = p.resolve()
        if p.parent != BACKUP_DIR.resolve() or not p.is_file() or p.suffix.lower() != ".zip":
            return None
    except Exception:
        return None
    return p


def start_rollback(backup_name: str = "", run: str = "") -> tuple[bool, str, dict]:
    """一键回滚到更新前备份；保留 data/models/platforms。"""
    global _APPLYING
    runtime = runtime_support()
    if not runtime["supported"]:
        return False, runtime["reason"], {}
    path = _resolve_backup(backup_name)
    if not path:
        return False, "没有找到可用的更新前备份；只有成功更新过才会生成备份", {}
    tag = _backup_version(path)
    if not tag:
        return False, "备份文件名里没有版本号，无法回滚", {}
    with LOCK:
        if _APPLYING:
            return False, "已有更新/回滚正在进行，请稍候", {}
        state = get_status().get("state")
        if state in ("downloading", "checking", "backup", "applying", "restarting", "restoring", "cancelling"):
            return False, "已有更新/回滚正在进行，请稍候", {}
        _APPLYING = True
    info = {"backup": path.name, "version": tag}
    _reset_status(state="restoring", progress=1, target=f"v{tag}",
                  from_version=VERSION, to_version=tag,
                  backup=str(path.relative_to(BASE_DIR)),
                  message=f"准备回滚到 {tag}…", error="", error_code="", restored=False,
                  operation="rollback", rollback_state="running", run=run)

    def _run() -> None:
        global _APPLYING
        try:
            pid = _spawn_restore(path, f"v{tag}")
            _write_status(state="restoring", progress=5, message="回滚进程已启动，正在停止服务…",
                          runner_pid=pid)
        except Exception as exc:
            _write_status(state="error", progress=0, message=f"回滚启动失败：{exc}", error=str(exc))
        finally:
            _APPLYING = False

    threading.Thread(target=_run, daemon=True).start()
    return True, f"已开始回滚到 {tag}，服务会重启约 10–30 秒", info


def _do_update(tag: str) -> None:
    global _APPLYING
    zip_path = UPDATES_DIR / f"workbench-{tag.lstrip('vV')}.zip"
    try:
        _check_cancel()
        current = VERSION
        info = _LATEST
        if not info or info.get("tag") != tag:
            raise UpdateError("目标版本已变化，请重新检查更新")
        if version_key(info["version"]) <= version_key(current):
            raise UpdateError("当前已经是最新版本")
        UPDATES_DIR.mkdir(parents=True, exist_ok=True)
        _write_status(state="downloading", progress=1, target=tag, from_version=current,
                      to_version=info["version"], message="正在下载更新包…", error="")
        asyncio.run(_download_zip(info["download_url"], zip_path))
        _check_cancel()
        _write_status(state="checking", progress=62, message="正在校验更新包…")
        src = _extract_and_validate(zip_path, tag)
        _check_cancel()
        _write_status(state="backup", progress=68, message="正在备份当前程序代码…")
        backup = _backup_code()
        _check_cancel()
        # 从这里开始真正动旧代码：取消请求必须和“写 applying + 起执行器”互斥，
        # 否则用户点了取消，执行器却已经起来，界面却显示已取消。
        with _APPLY_LOCK:
            _check_cancel()
            _write_status(state="applying", progress=78,
                          message="更新包已准备好，正在重启并替换代码…",
                          backup=str(backup.relative_to(BASE_DIR)))
            runner_pid = _spawn_runner(src, tag, backup, zip_path)
            _write_status(state="applying", progress=80, message="正在停止旧服务…",
                          runner_pid=runner_pid)
    except UpdateCancelled:
        _cleanup_pending(tag)
        _write_status(state="cancelled", progress=0, target=tag,
                      message="已取消更新，当前版本未改动", error="",
                      cancelled_at=time.time())
    except Exception as exc:
        _write_status(state="error", progress=0, message=f"更新失败：{exc}", error=str(exc))
    finally:
        # 执行器已经独立跑起来了；状态由它在 data/updates/status.json 里维护。
        # 这里必须释放内存锁，否则更新失败且服务没重启时，控制台会一直显示“正在更新”，无法重试。
        _APPLYING = False


def start_update(tag: str, run: str = "") -> tuple[bool, str]:
    global _APPLYING
    runtime = runtime_support()
    if not runtime["supported"]:
        return False, runtime["reason"]
    with LOCK:
        if _APPLYING:
            return False, "更新正在进行，请稍候"
        current_status = get_status()
        if current_status.get("state") in ("downloading", "checking", "backup",
                                           "applying", "restarting", "restoring", "cancelling"):
            return False, "更新正在进行，请稍候"
        _APPLYING = True
    _CANCEL.clear()
    _reset_status(state="downloading", progress=0, target=tag,
                  from_version=VERSION, to_version=str(tag).lstrip("vV"),
                  message="准备下载更新包…", error="", error_code="", restored=False,
                  operation="upgrade", rollback_state="", run=run)
    threading.Thread(target=_do_update, args=(tag,), daemon=True).start()
    return True, "已开始更新，下载和安装会自动完成"
