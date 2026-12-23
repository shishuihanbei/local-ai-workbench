"""一键备份 / 恢复：数据库快照 + 密钥 + 配置文件。"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

from ..config import BASE_DIR, DATA_DIR, DB_PATH, DEFAULTS, load_config, secret_key
from ..version import FORMAT_VERSION, VERSION

BACKUP_FORMAT = "workbench-backup"
MIGRATION_FORMAT = "workbench-migration"
SHARE_FORMAT = "workbench-share"
APP_VERSION = VERSION
BACKUP_DIR = DATA_DIR / "backups"
MIGRATION_DIR = DATA_DIR / "migrations"
SHARE_DIR = DATA_DIR / "shares"
KEEP_BACKUPS = 10
KEEP_MIGRATIONS = 10
KEEP_SHARES = 10
KIND_DIRS: dict[str, Path] = {
    "backup": BACKUP_DIR,
    "migration": MIGRATION_DIR,
    "share": SHARE_DIR,
}
KIND_LABELS: dict[str, str] = {
    "backup": "整库备份",
    "migration": "整机迁移包",
    "share": "网站分享包",
}
KIND_FORMATS: dict[str, str] = {
    "backup": BACKUP_FORMAT,
    "migration": MIGRATION_FORMAT,
    "share": SHARE_FORMAT,
}
KIND_KEEP: dict[str, int] = {
    "backup": KEEP_BACKUPS,
    "migration": KEEP_MIGRATIONS,
    "share": KEEP_SHARES,
}
# 三类包同一套命名：workbench-<kind>-<北京时间戳>.zip
KIND_PREFIX: dict[str, str] = {
    "backup": "workbench-backup",
    "migration": "workbench-migrate",
    "share": "workbench-share",
}
MAX_RESTORE_BYTES = 1024 * 1024 * 1024

PAYLOAD_FILES = ("workbench.db", "secret.key", "config.json", "auth_providers.json")
REQUIRED_FILES = ("workbench.db", "secret.key", "config.json")


class BackupError(RuntimeError):
    pass


def _strip_legacy_config(path: Path) -> None:
    """打包/恢复时去掉已下线功能的配置键，旧备份也不会再带回来。"""
    if not path.exists():
        return
    try:
        cfg = json.loads(path.read_text("utf-8"))
        if not isinstance(cfg, dict):
            return
        cfg = {key: value for key, value in cfg.items() if key in DEFAULTS}
        path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), "utf-8")
    except Exception:
        pass


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def _db_snapshot(dest: Path) -> None:
    """用 SQLite backup API 生成一致性快照，避免直接复制 WAL 库。"""
    if not DB_PATH.exists():
        raise BackupError("数据库文件不存在")
    src = sqlite3.connect(str(DB_PATH), timeout=30)
    dst = sqlite3.connect(str(dest))
    try:
        src.backup(dst)
        dst.commit()
    finally:
        dst.close()
        src.close()


def _cleanup_dir(folder: Path, keep: int) -> None:
    if not folder.exists():
        return
    # 并发备份时多个线程会同时清理：另一个线程可能刚删掉列表里的文件，
    # 所以取 mtime 必须容忍 FileNotFoundError，不能因为“文件已经不在了”让整次备份失败。
    entries: list[tuple[float, Path]] = []
    for path in folder.glob("*.zip"):
        try:
            entries.append((path.stat().st_mtime, path))
        except OSError:
            continue
    entries.sort(key=lambda item: item[0], reverse=True)
    for _, path in entries[keep:]:
        try:
            path.unlink()
        except OSError:
            pass


def _cleanup(keep: int = KEEP_BACKUPS) -> None:
    _cleanup_dir(BACKUP_DIR, keep)
    _cleanup_dir(MIGRATION_DIR, KEEP_MIGRATIONS)
    _cleanup_dir(SHARE_DIR, KEEP_SHARES)


def _collect_data(dest: Path, include_media: bool = False) -> list[str]:
    """三类包共用的数据快照：库、密钥、配置，可选媒体目录。"""
    dest.mkdir(parents=True, exist_ok=True)
    _db_snapshot(dest / "workbench.db")
    copied = ["workbench.db"]
    for name in ("secret.key", "config.json", "auth_providers.json"):
        src = DATA_DIR / name
        if src.exists():
            shutil.copy2(src, dest / name)
        elif name == "secret.key":
            (dest / name).write_text(secret_key(), "utf-8")
        elif name == "config.json":
            (dest / name).write_text(
                json.dumps(load_config(), ensure_ascii=False, indent=2), "utf-8")
        else:
            (dest / name).write_text("{}", "utf-8")
        copied.append(name)
    _strip_legacy_config(dest / "config.json")
    if include_media:
        for sub in ("uploads", "audio", "exports"):
            src = DATA_DIR / sub
            if src.exists():
                shutil.copytree(src, dest / sub, dirs_exist_ok=True)
    return copied


def _schema_version(db_file: Path) -> int:
    try:
        con = sqlite3.connect(str(db_file))
        try:
            row = con.execute("SELECT MAX(version) FROM schema_migrations").fetchone()
            return int(row[0] or 0)
        finally:
            con.close()
    except Exception:
        return 0


def _file_index(folder: Path, skip: str = "") -> dict[str, dict[str, Any]]:
    """目录内所有文件的体积与 sha256，作为清单里的 files 字段。"""
    index: dict[str, dict[str, Any]] = {}
    for path in sorted(folder.rglob("*")):
        if not path.is_file() or path.name == skip:
            continue
        rel = path.relative_to(folder).as_posix()
        index[rel] = {"size": path.stat().st_size, "sha256": _sha256(path)}
    return index


def _pack(folder: Path, zip_path: Path) -> None:
    """把临时目录整体压成 zip，路径保持相对位置。

    先写 ``.part`` 再原子改名：进程在压缩途中被杀时，备份目录里不会出现
    一个“名字像备份、内容只有一半”的包，列表与恢复入口也就不会误认。
    """
    part = zip_path.with_name(zip_path.name + ".part")
    try:
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as z:
            for path in sorted(folder.rglob("*")):
                if path.is_file():
                    z.write(path, path.relative_to(folder).as_posix())
        os.replace(part, zip_path)
    except BaseException:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _cleanup_stale_temp(max_age: int = 6 * 3600) -> None:
    """清理被强杀留下的临时目录与半成品包（备份暂存、恢复解包、回滚解包、.part）。"""
    now = time.time()
    roots = [DATA_DIR, BACKUP_DIR]
    for root in roots:
        try:
            entries = [p for p in root.glob("workbench-*") if p.is_dir()]
        except OSError:
            continue
        for path in entries:
            try:
                if now - path.stat().st_mtime < max_age:
                    continue
                shutil.rmtree(path, ignore_errors=True)
            except OSError:
                continue
    for part in BACKUP_DIR.glob("*.part"):
        try:
            if now - part.stat().st_mtime >= max_age:
                part.unlink(missing_ok=True)
        except OSError:
            continue


def _write_manifest(folder: Path, name: str, payload: dict[str, Any]) -> None:
    (folder / name).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), "utf-8")


def _package_path(kind: str, prefix: str = "") -> Path:
    folder = KIND_DIRS[kind]
    folder.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    suffix = secrets.token_hex(3)
    # 同一秒内连续两次备份（双击、接口重试、并发调用）不能互相覆盖，后缀保证唯一。
    return folder / f"{prefix or KIND_PREFIX[kind]}-{stamp}-{suffix}.zip"


def create_backup(prefix: str = "") -> Path:
    """整库备份：数据库快照 + 密钥 + 配置。"""
    _cleanup_stale_temp()
    zip_path = _package_path("backup", prefix)
    tmp = Path(tempfile.mkdtemp(prefix="workbench-backup-", dir=str(zip_path.parent)))
    try:
        copied = _collect_data(tmp)
        manifest = {
            "format": BACKUP_FORMAT,
            "format_version": FORMAT_VERSION,
            "app_version": APP_VERSION,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "created_ts": time.time(),
            "app_schema": _schema_version(tmp / "workbench.db"),
            "files": {name: {"size": (tmp / name).stat().st_size, "sha256": _sha256(tmp / name)}
                      for name in copied},
        }
        _write_manifest(tmp, "manifest.json", manifest)
        _pack(tmp, zip_path)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    _cleanup()
    return zip_path


APP_ROOT_FILES = (
    # T16 F01：update_journal.py 是升级事务恢复的入口（run.py 启动钩子与
    # data/updates/apply_update.py 都 import 它）。少了它，迁移包部署的机器
    # 在线升级被强杀后没有自动恢复能力，因此必须随迁移包/分享包一起发布。
    "run.py", "update_journal.py", "requirements.txt", "README.md",
    "start.ps1", "start.bat", "start.sh", "stop.ps1", "stop.bat", "stop.sh",
    "restart.ps1", "restart.bat", "restart.sh",
)


def _runtime_files() -> list[str]:
    files: list[str] = []
    for name in APP_ROOT_FILES:
        if (BASE_DIR / name).exists():
            files.append(name)
    for dirname in ("backend", "frontend"):
        root = BASE_DIR / dirname
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(BASE_DIR)
            if "__pycache__" in rel.parts or path.suffix in (".pyc", ".pyo"):
                continue
            files.append(rel.as_posix())
    return files


def _migration_readme() -> str:
    return """本地 AI 工作台 · 整机迁移包

这个压缩包用于把工作台从旧电脑搬到新电脑或服务器。

包含：
- 工作台程序（backend、frontend、启动脚本）
- data/workbench.db 数据库快照
- data/secret.key 加密主密钥
- data/config.json 运行配置
- data/auth_providers.json 登录方式配置
- data/uploads、data/audio、data/exports（如果有）

不包含：
- .venv 虚拟环境（新机启动时自动创建）
- 模型文件（通常很大，需要另行复制或重新下载）
- llama.cpp 二进制（新机可一键安装）
- 日志和历史备份

Windows 新机：
1. 解压到一个普通目录，例如 D:\\AI\\workbench，不要放在 Program Files 或只读目录。
2. 双击“一键迁移-双击我.bat”。
3. 脚本会尽量把模型目录指向包内 models、llama 目录；没有这两个目录时保留原配置。
4. 首次启动会自动安装 Python 依赖，然后打开 http://127.0.0.1:9100/（本机）；局域网或公网访问请使用实际访问地址。

Linux / macOS：
1. 解压到任意目录。
2. chmod +x start.sh migrate.sh
3. ./migrate.sh

迁移后检查：
- 如果是新机器，模型目录可能不同：进入控制台「部署 / 模型」检查 models_dir、llama_dir。
- 换域名、端口或公网地址后，QQ/微信回调地址、短信/邮件配置可能需要更新。
- data/secret.key 不要丢，否则已加密的供应商 Key 和登录方式密钥无法解密。
- 迁移包含密钥和账号数据，请只放在可信位置，不要发到公开网盘。
"""


def _migration_scripts(tmp: Path) -> None:
    (tmp / "migrate.ps1").write_text(r"""$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$cfgPath = Join-Path $root "data\config.json"
if (Test-Path $cfgPath) {
    try {
        $cfg = Get-Content -LiteralPath $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $models = Join-Path $root "models"
        $llama = Join-Path $root "platforms\llama.cpp"
        if (Test-Path $models) { $cfg.models_dir = $models }
        if (Test-Path $llama) { $cfg.llama_dir = $llama }
        $cfg.serve_frontend = $true
        $json = $cfg | ConvertTo-Json -Depth 10
        [System.IO.File]::WriteAllText($cfgPath, $json, (New-Object System.Text.UTF8Encoding($false)))
    } catch {
        Write-Host "配置自动调整失败，请手动检查 data\config.json" -ForegroundColor Yellow
    }
}
Set-Location $root
& (Join-Path $root "start.ps1")
""", "utf-8")
    (tmp / "一键迁移-双击我.bat").write_text(
        "@echo off\r\ncd /d \"%~dp0\"\r\npowershell -NoProfile -ExecutionPolicy Bypass -File \"%~dp0migrate.ps1\"\r\npause\r\n",
        "utf-8")
    (tmp / "migrate.sh").write_text(r"""#!/usr/bin/env bash
set -e
root="$(cd "$(dirname "$0")" && pwd)"
python3 - "$root" <<'PY'
import json, os, sys
root = sys.argv[1]
cfg_path = os.path.join(root, "data", "config.json")
if os.path.exists(cfg_path):
    try:
        cfg = json.load(open(cfg_path, encoding="utf-8"))
        for key, sub in (("models_dir", "models"), ("llama_dir", "platforms/llama.cpp")):
            path = os.path.join(root, sub)
            if os.path.isdir(path):
                cfg[key] = path
        cfg["serve_frontend"] = True
        json.dump(cfg, open(cfg_path, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    except Exception as exc:
        print("配置自动调整失败，请手动检查 data/config.json:", exc)
PY
exec "$root/start.sh"
""", "utf-8")


def create_migration_package() -> Path:
    """生成整机迁移包：程序 + 数据快照，不含模型和虚拟环境。"""
    zip_path = _package_path("migration")
    tmp = Path(tempfile.mkdtemp(prefix="workbench-migrate-", dir=str(zip_path.parent)))
    try:
        _collect_data(tmp / "data", include_media=True)

        for rel in _runtime_files():
            src = BASE_DIR / rel
            dst = tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

        (tmp / "迁移说明.txt").write_text(_migration_readme(), "utf-8")
        _migration_scripts(tmp)

        manifest = {
            "format": MIGRATION_FORMAT,
            "format_version": FORMAT_VERSION,
            "app_version": APP_VERSION,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "created_ts": time.time(),
            "app_schema": _schema_version(tmp / "data" / "workbench.db"),
            "source_platform": platform.platform(),
            "includes_models": False,
            "files": _file_index(tmp, "migration-manifest.json"),
        }
        _write_manifest(tmp, "migration-manifest.json", manifest)
        _pack(tmp, zip_path)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    _cleanup()
    return zip_path


def _share_readme() -> str:
    return """本地 AI 工作台 · 网站分享安装包

这是一个“干净的程序包”，不包含原电脑的任何数据。

不包含：
- workbench.db 数据库（没有账号、对话、调用记录）
- secret.key 加密主密钥
- config.json / auth_providers.json
- data/uploads、data/audio、data/exports
- 模型文件、.venv、llama.cpp 二进制、日志

包含：
- 工作台程序（backend、frontend）
- 启动 / 停止 / 重启脚本
- requirements.txt 依赖清单
- 本说明和“一键开始-双击我.bat”

Windows 使用：
1. 解压到一个普通目录，例如 D:\\AI\\workbench，不要放 Program Files 或只读目录。
2. 双击“一键开始-双击我.bat”。
3. 首次启动会自动创建 data、安装 Python 依赖，并打开 http://127.0.0.1:9100/（本机）；局域网或公网请用实际访问地址。
4. 打开后先初始化管理员，再自己创建用户、模型、供应商、API Key 等数据。

Linux / macOS：
1. 解压到任意目录。
2. chmod +x start.sh
3. ./start.sh

说明：
- 这是新机安装包，安装后是一台全新的工作台，不会带入分享者的账号和数据。
- 模型不随包分发；进入控制台「部署 / 模型」下载或复制模型。
- 需要 Python 3.10+；Windows 安装 Python 时勾选 Add python.exe to PATH。
"""


def _share_scripts(tmp: Path) -> None:
    (tmp / "一键开始-双击我.bat").write_text(
        "@echo off\r\ncd /d \"%~dp0\"\r\npowershell -NoProfile -ExecutionPolicy Bypass -File \"%~dp0start.ps1\"\r\npause\r\n",
        "utf-8")


def create_share_package() -> Path:
    """生成干净分享包：只含程序，不含数据库、密钥、配置和模型。"""
    zip_path = _package_path("share")
    tmp = Path(tempfile.mkdtemp(prefix="workbench-share-", dir=str(zip_path.parent)))
    try:
        for rel in _runtime_files():
            src = BASE_DIR / rel
            dst = tmp / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

        (tmp / "使用说明.txt").write_text(_share_readme(), "utf-8")
        _share_scripts(tmp)

        manifest = {
            "format": SHARE_FORMAT,
            "format_version": FORMAT_VERSION,
            "app_version": APP_VERSION,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "created_ts": time.time(),
            "source_platform": platform.platform(),
            "includes_data": False,
            "includes_models": False,
            "files": _file_index(tmp, "share-manifest.json"),
        }
        _write_manifest(tmp, "share-manifest.json", manifest)
        _pack(tmp, zip_path)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    _cleanup()
    return zip_path


def _kind_from_manifest(raw: dict[str, Any], fallback: str) -> str:
    fmt = raw.get("format")
    for kind, name in KIND_FORMATS.items():
        if fmt == name:
            return kind
    return fallback


def packages(kind: str = "") -> list[dict[str, Any]]:
    """三类包（备份 / 迁移 / 分享）的同一份清单，按时间倒序。"""
    kinds = [kind] if kind in KIND_DIRS else list(KIND_DIRS)
    items: list[dict[str, Any]] = []
    for key in kinds:
        folder = KIND_DIRS[key]
        folder.mkdir(parents=True, exist_ok=True)
        for path in folder.glob("*.zip"):
            item: dict[str, Any] = {
                "name": path.name,
                "size": path.stat().st_size,
                "created_at": path.stat().st_mtime,
                "kind": key,
                "kind_label": KIND_LABELS[key],
                "directory": str(path.parent),
                "path": str(path),
            }
            try:
                with zipfile.ZipFile(path) as z:
                    names = set(z.namelist())
                    raw = None
                    for candidate in ("manifest.json", "migration-manifest.json", "share-manifest.json"):
                        if candidate in names:
                            raw = json.loads(z.read(candidate).decode("utf-8"))
                            break
                    if raw:
                        item["kind"] = _kind_from_manifest(raw, key)
                        item["kind_label"] = KIND_LABELS.get(item["kind"], "")
                        item["format"] = raw.get("format")
                        item["app_version"] = raw.get("app_version") or APP_VERSION
                        item["app_schema"] = raw.get("app_schema")
                        item["created_at"] = raw.get("created_ts") or item["created_at"]
                        item["file_count"] = len(raw.get("files") or {})
                        item["includes_data"] = raw.get("includes_data")
            except Exception:
                pass
            items.append(item)
    return sorted(items, key=lambda it: it["created_at"], reverse=True)


def package_summary() -> dict[str, Any]:
    """按类型汇总数量、体积与保留上限，供备份页顶部展示。"""
    items = packages()
    result: dict[str, Any] = {"total": len(items), "total_size": 0, "kinds": []}
    for key, label in KIND_LABELS.items():
        group = [it for it in items if it["kind"] == key]
        size = sum(it["size"] for it in group)
        result["total_size"] += size
        result["kinds"].append({
            "kind": key,
            "label": label,
            "count": len(group),
            "size": size,
            "keep": KIND_KEEP[key],
            "directory": str(KIND_DIRS[key]),
        })
    return result


def list_backups() -> list[dict[str, Any]]:
    return [it for it in packages() if it["kind"] in ("backup", "migration")]


def list_shares() -> list[dict[str, Any]]:
    return [it for it in packages("share")]


def share_path(name: str) -> Path:
    if not name.endswith(".zip") or Path(name).name != name:
        raise BackupError("分享包文件名不合法")
    path = SHARE_DIR / name
    if not path.exists():
        raise BackupError("分享包不存在")
    return path


def delete_share(name: str) -> None:
    share_path(name).unlink()


def _open_folder(folder: Path) -> str:
    folder.mkdir(parents=True, exist_ok=True)
    system = platform.system()
    try:
        if system == "Windows":
            os.startfile(str(folder))  # type: ignore[attr-defined]
        elif system == "Darwin":
            subprocess.Popen(["open", str(folder)])
        else:
            subprocess.Popen(["xdg-open", str(folder)])
    except FileNotFoundError as exc:
        raise BackupError("当前系统没有可用的文件管理器") from exc
    except OSError as exc:
        raise BackupError(f"无法打开文件夹：{exc}") from exc
    return str(folder)


def open_migration_folder() -> str:
    """在运行工作台的本机打开迁移包默认目录。"""
    return _open_folder(MIGRATION_DIR)


def open_share_folder() -> str:
    """在运行工作台的本机打开分享包默认目录。"""
    return _open_folder(SHARE_DIR)


def backup_path(name: str) -> Path:
    """按名字在三类包目录里找唯一的包文件。"""
    if not name.endswith(".zip") or Path(name).name != name:
        raise BackupError("备份文件名不合法")
    for folder in KIND_DIRS.values():
        path = folder / name
        if path.exists():
            return path
    raise BackupError("备份文件不存在")


def delete_backup(name: str) -> None:
    """删除任意一类包（备份 / 迁移 / 分享）。"""
    backup_path(name).unlink()


def _inspect(zip_path: Path) -> dict[str, Any]:
    if not zip_path.exists() or zip_path.stat().st_size > MAX_RESTORE_BYTES:
        raise BackupError("备份文件不存在或超过 1GB")
    try:
        with zipfile.ZipFile(zip_path) as z:
            infos = z.infolist()
            names = [i.filename for i in infos if not i.is_dir()]
            if len(names) != len(set(names)):
                raise BackupError("备份里有重名文件")
            total = sum(i.file_size for i in infos)
            if total > MAX_RESTORE_BYTES * 2:
                raise BackupError("备份解压后体积过大")
            for name in names:
                p = Path(name)
                if p.is_absolute() or ".." in p.parts or name.startswith(("/", "\\")):
                    raise BackupError("备份包含不安全路径")
            if not set(REQUIRED_FILES).issubset(names) or "manifest.json" not in names:
                raise BackupError("不是完整的工作台备份")
            manifest = json.loads(z.read("manifest.json").decode("utf-8"))
    except BackupError:
        raise
    except Exception as exc:
        raise BackupError(f"备份文件损坏：{exc}") from exc

    if manifest.get("format") != BACKUP_FORMAT:
        raise BackupError("备份格式不认识")
    if int(manifest.get("format_version") or 0) > FORMAT_VERSION:
        raise BackupError("备份由更新版本创建，请先升级工作台")
    files = manifest.get("files") or {}
    if not isinstance(files, dict) or not set(REQUIRED_FILES).issubset(files):
        raise BackupError("备份清单不完整")
    return manifest


def _validate_db(path: Path) -> None:
    try:
        con = sqlite3.connect(str(path))
        ok = con.execute("PRAGMA integrity_check").fetchone()[0]
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        con.close()
    except Exception as exc:
        raise BackupError(f"数据库无法打开：{exc}") from exc
    if ok != "ok":
        raise BackupError(f"数据库完整性检查失败：{ok}")
    if not {"users", "sessions", "models", "settings"}.issubset(tables):
        raise BackupError("备份里的数据库不是工作台数据库")


def _replace_db(src: Path) -> None:
    """把备份库写回当前库，保留当前数据库文件句柄。"""
    source = sqlite3.connect(str(src))
    target = sqlite3.connect(str(DB_PATH), timeout=30)
    try:
        source.backup(target)
        target.commit()
        target.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        target.close()
        source.close()


def _restore_stage_dir() -> Path:
    path = DATA_DIR / "restore-staged"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _stage_meta_path(stage_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", stage_id or ""):
        raise BackupError("恢复暂存编号不合法")
    return _restore_stage_dir() / f"{stage_id}.json"


def stage_restore_upload(src: Path, filename: str = "") -> dict[str, Any]:
    """校验并暂存上传的备份包；真正恢复必须再经过 ConfirmDanger 确认。"""
    name = os.path.basename(filename or "")
    if not name.lower().endswith(".zip"):
        raise BackupError("只支持 .zip 备份包")
    stage_id = secrets.token_hex(16)
    zip_path = _restore_stage_dir() / f"{stage_id}.zip"
    shutil.copy2(src, zip_path)
    try:
        manifest = _inspect(zip_path)
        tmp = Path(tempfile.mkdtemp(prefix="workbench-restore-inspect-", dir=str(DATA_DIR)))
        try:
            _extract_verified(zip_path, manifest, tmp)
            _validate_db(tmp / "workbench.db")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    except Exception:
        zip_path.unlink(missing_ok=True)
        raise
    meta = {
        "stage_id": stage_id,
        "filename": name,
        "size": zip_path.stat().st_size,
        "sha256": _sha256(zip_path),
        "staged_at": time.time(),
        "manifest": manifest,
    }
    _stage_meta_path(stage_id).write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    _cleanup_expired_stages()
    return meta


def _cleanup_expired_stages(max_age: int = 3600) -> None:
    cutoff = time.time() - max_age
    folder = _restore_stage_dir()
    known: set[str] = set()
    for meta_path in folder.glob("*.json"):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            known.add(f"{meta.get('stage_id')}.zip")
            if float(meta.get("staged_at") or 0) < cutoff:
                meta_path.unlink(missing_ok=True)
                folder.joinpath(f"{meta.get('stage_id')}.zip").unlink(missing_ok=True)
        except Exception:
            continue
    # 上传/校验途中被强杀会留下没有 meta 的半个包，永远进不了清理逻辑，这里兜底。
    for zip_path in folder.glob("*.zip"):
        if zip_path.name in known:
            continue
        try:
            if time.time() - zip_path.stat().st_mtime >= max_age:
                zip_path.unlink(missing_ok=True)
        except OSError:
            continue


def get_staged_restore(stage_id: str) -> dict[str, Any] | None:
    try:
        meta_path = _stage_meta_path(stage_id)
    except BackupError:
        return None
    if not meta_path.exists():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    zip_path = _restore_stage_dir() / f"{stage_id}.zip"
    if not zip_path.exists() or _sha256(zip_path) != meta.get("sha256"):
        return None
    meta["zip_path"] = str(zip_path)
    return meta


def discard_staged_restore(stage_id: str) -> bool:
    try:
        meta_path = _stage_meta_path(stage_id)
    except BackupError:
        return False
    zip_path = _restore_stage_dir() / f"{stage_id}.zip"
    existed = meta_path.exists() or zip_path.exists()
    meta_path.unlink(missing_ok=True)
    zip_path.unlink(missing_ok=True)
    return existed


def _extract_verified(zip_path: Path, manifest: dict[str, Any], tmp: Path) -> None:
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(tmp)
    for name, meta in (manifest.get("files") or {}).items():
        path = tmp / name
        if not path.exists() or _sha256(path) != meta.get("sha256"):
            raise BackupError(f"文件校验失败：{name}")


def _apply_restore_dir(tmp: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    _validate_db(tmp / "workbench.db")
    safety = create_backup("pre-restore")
    try:
        _replace_db(tmp / "workbench.db")
        for name in ("secret.key", "config.json", "auth_providers.json"):
            src = tmp / name
            if src.exists():
                shutil.copy2(src, DATA_DIR / name)
        _strip_legacy_config(DATA_DIR / "config.json")
    except Exception as exc:
        rollback_dir = Path(tempfile.mkdtemp(prefix="workbench-rollback-", dir=str(DATA_DIR)))
        try:
            safety_manifest = _inspect(safety)
            _extract_verified(safety, safety_manifest, rollback_dir)
            _validate_db(rollback_dir / "workbench.db")
            _replace_db(rollback_dir / "workbench.db")
            for name in ("secret.key", "config.json", "auth_providers.json"):
                src = rollback_dir / name
                if src.exists():
                    shutil.copy2(src, DATA_DIR / name)
            raise BackupError(f"恢复失败，已回滚到恢复前安全备份：{exc}") from exc
        except BackupError:
            raise
        except Exception as rollback_exc:
            raise BackupError(
                f"恢复失败且自动回滚失败（安全备份 {safety.name}）：{exc}; rollback={rollback_exc}"
            ) from exc
        finally:
            shutil.rmtree(rollback_dir, ignore_errors=True)
    return {
        "ok": True,
        "restored_at": time.time(),
        "safety_backup": safety.name,
        "schema_version": manifest.get("app_schema"),
        "restart_required": True,
    }


def restore_backup(zip_path: Path) -> dict[str, Any]:
    manifest = _inspect(zip_path)
    _cleanup_stale_temp()
    tmp = Path(tempfile.mkdtemp(prefix="workbench-restore-", dir=str(DATA_DIR)))
    try:
        _extract_verified(zip_path, manifest, tmp)
        return _apply_restore_dir(tmp, manifest)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def restore_staged_backup(stage_id: str) -> dict[str, Any]:
    meta = get_staged_restore(stage_id)
    if not meta:
        raise BackupError("恢复暂存包不存在、已过期或内容已变化")
    return restore_backup(Path(meta["zip_path"]))
