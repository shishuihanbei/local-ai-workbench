"""脱敏诊断包：把「版本 + 体检结果 + 配置 + 最近日志」打成一个 zip，供用户发给支持人员。

原则：
1. 只读，不改动任何运行状态；不打包数据库、上传文件、模型权重。
2. 出门前统一过一遍打码规则：API Key、Bearer 令牌、token/cookie/password 字段、
   邮箱、`C:\\Users\\<用户名>` 都打掉；密钥类字段由结构层再兜一遍。
3. 体积有上限（单个日志 512KB、整包 20MB），只保留最近 5 份，避免把磁盘写满。
4. 打码了多少处要如实报出来，用户能核对「确实脱敏过」。
"""
from __future__ import annotations

import io
import json
import os
import platform
import re
import sys
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any

MAX_LOG_BYTES = 512 * 1024
MAX_LOG_LINES = 600
MAX_LOG_FILES = 2
MAX_BUNDLE_BYTES = 20 * 1024 * 1024
KEEP_ARCHIVES = 5

# 结构层：这些键名一律整体打码，不看值长什么样
_SECRET_KEY = re.compile(
    r"(?i)(api[_-]?key|apikey|token|secret|password|passwd|authorization|cookie|session|"
    r"access[_-]?key|private[_-]?key|credential)"
)

# 文本层：日志、URL、命令行里出现的密钥形态
_TEXT_RULES: list[tuple[re.Pattern[str], str]] = [
    # OpenAI/豆包/多数国产服务的 sk- 形态
    (re.compile(r"sk-[A-Za-z0-9_\-]{8,}"), "sk-***"),
    # Authorization: Bearer xxx
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._\-]{8,}"), r"\1***"),
    # key=value / "key": "value" 里的敏感字段
    (
        re.compile(
            r"(?i)((?:api[_-]?key|apikey|access[_-]?key|secret|token|password|passwd|"
            r"authorization|cookie|session|credential)[\"']?\s*[:=]\s*[\"']?)([^\s\"',;&}]{4,})"
        ),
        r"\1***",
    ),
    # 邮箱
    (re.compile(r"(?i)\b[A-Za-z0-9._%+\-]+@([A-Za-z0-9.\-]+\.[A-Za-z]{2,})\b"), r"***@\1"),
    # Windows 用户目录
    (re.compile(r"(?i)([A-Za-z]:\\Users\\)([^\\\s\"']+)"), r"\1<用户>"),
    # /home/<name>
    (re.compile(r"/home/([^/\s\"']+)/"), r"/home/<用户>/"),
]


def redact_text(text: str) -> tuple[str, int]:
    """返回 (打码后文本, 打码次数)。"""
    if not text:
        return text, 0
    count = 0
    for pattern, repl in _TEXT_RULES:
        text, n = pattern.subn(repl, text)
        count += n
    return text, count


def redact_obj(obj: Any) -> tuple[Any, int]:
    """按结构打码：键名命中密钥词就整个值替换，字符串值再过一遍文本规则。"""
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        count = 0
        for k, v in obj.items():
            if _SECRET_KEY.search(str(k)) and v not in (None, "", [], {}):
                out[k] = "***"
                count += 1
                continue
            out[k], n = redact_obj(v)
            count += n
        return out, count
    if isinstance(obj, list):
        out_list = []
        count = 0
        for v in obj:
            item, n = redact_obj(v)
            out_list.append(item)
            count += n
        return out_list, count
    if isinstance(obj, str):
        return redact_text(obj)
    return obj, 0


def _tail(path: Path, max_bytes: int = MAX_LOG_BYTES, max_lines: int = MAX_LOG_LINES) -> str:
    """读文件尾部；只保留最后 max_lines 行。"""
    try:
        size = path.stat().st_size
    except OSError:
        return ""
    try:
        with path.open("rb") as f:
            if size > max_bytes:
                f.seek(size - max_bytes)
            chunk = f.read()
    except OSError:
        return ""
    text = chunk.decode("utf-8", errors="replace")
    if size > max_bytes:
        # 从第一个换行之后开始，避免半行
        text = text.split("\n", 1)[-1]
    lines = text.splitlines()[-max_lines:]
    return "\n".join(lines)


def _log_files(log_dir: Path, limit: int = MAX_LOG_FILES) -> list[Path]:
    if not log_dir.exists():
        return []
    logs = [p for p in log_dir.glob("*.log") if p.is_file()]
    logs.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return logs[:limit]


def _meta() -> dict[str, Any]:
    from ..version import ASSET_VERSION, VERSION

    started = None
    try:
        from .. import main as _main

        started = getattr(_main, "STARTED_AT", None)
    except Exception:
        started = None
    uptime = int(time.time() - float(started)) if started else None
    return {
        "version": VERSION,
        "asset_version": ASSET_VERSION,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count(),
        "uptime_seconds": uptime,
    }


def _readme(entries: list[str], redactions: int, skipped: list[str]) -> str:
    lines = [
        "Local AI Workbench 诊断包",
        "",
        "这份包是给人看的，不是给程序读的；发出去之前请自己再扫一眼。",
        "",
        "包含：",
        *[f"- {name}" for name in entries],
        "",
        f"打码次数：{redactions}",
        "",
        "已打码的内容：",
        "- API Key、Bearer 令牌、token / secret / password / cookie / session 字段",
        "- 邮箱（保留域名，用户名部分替换为 ***）",
        "- Windows / Linux 用户目录里的用户名",
        "",
        "不包含：数据库文件、上传的文件、模型权重、聊天正文、任何密钥明文。",
        "- 日志只取最近一份（或多份）的尾部，最多 600 行 / 512KB。",
        "- 配置里的密钥类字段整体替换为 ***，其余设置原样保留（端口、目录、开关）。",
        "",
    ]
    if skipped:
        lines += ["未收集（不存在或无权限）：", *[f"- {x}" for x in skipped], ""]
    lines += ["如果仍担心泄露，删掉 config.json 与 logs/ 后再发。", ""]
    return "\n".join(lines)


def collect(diagnose: dict[str, Any]) -> tuple[dict[str, bytes], int, list[str]]:
    """收集所有条目（内存里），返回 (entries, 打码次数, 跳过的文件)。"""
    from ..config import LOG_DIR, load_config

    skip_cfg = {k for k in (load_config() or {}) if _SECRET_KEY.search(str(k))}
    cfg_raw = {k: v for k, v in (load_config() or {}).items() if k not in skip_cfg}
    cfg, n_cfg = redact_obj(cfg_raw)
    n_cfg += len(skip_cfg)

    diag, n_diag = redact_obj(diagnose)
    meta = _meta()

    env = {
        k: v for k, v in os.environ.items()
        if k.startswith("WORKBENCH_") and not _SECRET_KEY.search(k)
    }
    env, n_env = redact_obj(env)

    entries: dict[str, bytes] = {}
    entries["meta.json"] = json.dumps(meta, ensure_ascii=False, indent=2).encode("utf-8")
    entries["diagnose.json"] = json.dumps(diag, ensure_ascii=False, indent=2).encode("utf-8")
    entries["config.json"] = json.dumps(
        {"redacted_keys": sorted(skip_cfg), "config": cfg},
        ensure_ascii=False, indent=2,
    ).encode("utf-8")
    if env:
        entries["env.json"] = json.dumps(env, ensure_ascii=False, indent=2).encode("utf-8")

    skipped: list[str] = []
    total_redactions = n_cfg + n_diag + n_env
    for path in _log_files(LOG_DIR):
        text = _tail(path)
        if not text:
            skipped.append(f"logs/{path.name}")
            continue
        safe, n = redact_text(text)
        total_redactions += n
        entries[f"logs/{path.name}.tail.txt"] = safe.encode("utf-8")

    # 数据目录本身不可写之类的线索也值得带上
    entries["README.txt"] = _readme(sorted(entries) + ["README.txt"], total_redactions, skipped).encode("utf-8")
    return entries, total_redactions, skipped


def build(diagnose: dict[str, Any]) -> dict[str, Any]:
    """生成 zip 落到 data/exports/diag，返回文件信息。"""
    from ..config import DATA_DIR

    out_dir = Path(DATA_DIR) / "exports" / "diag"
    out_dir.mkdir(parents=True, exist_ok=True)
    entries, redactions, skipped = collect(diagnose)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    raw = buf.getvalue()
    if len(raw) > MAX_BUNDLE_BYTES:
        raise ValueError(f"诊断包超过 {MAX_BUNDLE_BYTES // 1048576}MB，已拒绝写入")

    name = f"diagnose-{datetime.now().strftime('%Y%m%d-%H%M%S')}.zip"
    path = out_dir / name
    path.write_bytes(raw)
    _prune(out_dir)

    return {
        "ok": True,
        "name": name,
        "size_bytes": len(raw),
        "entries": sorted(entries),
        "redactions": redactions,
        "skipped": skipped,
        "note": "文件名可直接下载；包内已打码，不含数据库与聊天正文。",
    }


def _prune(out_dir: Path, keep: int = KEEP_ARCHIVES) -> None:
    """只保留最近几份，避免反复点击把磁盘写满。"""
    try:
        files = sorted(out_dir.glob("diagnose-*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return
    for p in files[keep:]:
        try:
            p.unlink()
        except OSError:
            pass


def resolve(name: str) -> Path | None:
    """把文件名安全地解析成 exports/diag 下的路径（拒绝路径穿越）。"""
    from ..config import DATA_DIR

    if not re.fullmatch(r"diagnose-\d{8}-\d{6}\.zip", name or ""):
        return None
    path = Path(DATA_DIR) / "exports" / "diag" / name
    return path if path.is_file() else None
