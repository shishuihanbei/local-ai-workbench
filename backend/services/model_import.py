"""外部模型导入：把用户自己在别的盘下好的 GGUF 登记进清单，不复制、不移动文件。

设计口径：
- 只认 GGUF（llama.cpp 能直接跑的单文件），校验文件头 4 字节魔数，避免把
  同名无关文件或没下完的半截文件登记成“可用模型”。
- 导入只是在 models 表写一行，真实路径落在 file_path，文件仍留在用户原来
  的目录；原有通过后台下载的模型不受影响（file_path 为空的行仍走原目录）。
- 扫描是只读的：不创建、不修改、不删除任何文件。
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Iterable

GGUF_MAGIC = b"GGUF"
MAX_SCAN_RESULTS = 300
SKIP_DIRS = {
    "$recycle.bin", "system volume information", "windows", "program files",
    "program files (x86)", "programdata", "node_modules", ".git", "__pycache__",
    ".venv", "venv", "appdata", "recovery", "perflogs",
}

# 量化写法：Q4_K_M / Q5_K_S / Q6_K / Q8_0 / Q3_K_L / IQ2_XXS / IQ3_M / F16 / BF16
_QUANT_RE = re.compile(
    r"(IQ\d+_[A-Z0-9]+|Q\d+_K_[SML]|Q\d+_K|Q\d+_\d|BF16|F16|F32)", re.IGNORECASE)

# 判断用途只看文件名，减少误判；视觉模型单独提示要 mmproj
_CODE_HINTS = ("coder", "code", "starcoder", "codestral", "deepseek-coder")
_VISION_HINTS = ("vl", "vision", "llava", "minicpm-v", "internvl", "qwen2.5-vl")


def normalize_path(raw: str) -> Path:
    text = str(raw or "").strip().strip('"').strip("'")
    if not text:
        raise ValueError("没有填路径")
    return Path(os.path.abspath(os.path.expanduser(text)))


def read_magic(path: Path, size: int = 4) -> bytes:
    try:
        with open(path, "rb") as fh:
            return fh.read(size)
    except OSError:
        return b""


def detect_quant(name: str) -> str:
    hit = _QUANT_RE.search(str(name or ""))
    return hit.group(1).upper() if hit else ""


def guess_category(name: str) -> str:
    low = str(name or "").lower()
    if any(h in low for h in _VISION_HINTS):
        return "vision"
    if any(h in low for h in _CODE_HINTS):
        return "code"
    return "text"


def suggest_label(path: Path) -> str:
    stem = path.stem
    # 去掉尾部量化后缀，标签更像一个模型名而不是文件名
    stem = _QUANT_RE.sub("", stem).strip(" .-_")
    return stem or path.stem


def suggest_note(path: Path, category: str) -> str:
    parts = ["从其他目录导入", "文件留在原位置，没有被复制"]
    if category == "vision":
        parts.append("视觉模型还要配 mmproj 才能在 llama.cpp 里看图")
    return " · ".join(parts)


def inspect_file(path: Path) -> dict[str, Any]:
    """看一个候选文件值不值得导入；不读正文，只看头部与大小。"""
    info: dict[str, Any] = {
        "path": str(path),
        "name": path.name,
        "size_bytes": 0,
        "quant": detect_quant(path.name),
        "valid": False,
        "reason": "",
    }
    try:
        stat = path.stat()
    except OSError as exc:
        info["reason"] = f"读不到文件：{exc}"
        return info
    info["size_bytes"] = int(stat.st_size)
    if stat.st_size <= 0:
        info["reason"] = "空文件"
        return info
    if read_magic(path) != GGUF_MAGIC:
        info["reason"] = "不是 GGUF 文件（文件头不对）"
        return info
    info["valid"] = True
    info["label"] = suggest_label(path)
    info["category"] = guess_category(path.name)
    info["note"] = suggest_note(path, info["category"])
    return info


def _iter_gguf(root: Path, recursive: bool) -> Iterable[Path]:
    if root.is_file():
        yield root
        return
    if recursive:
        for base, dirs, files in os.walk(root, onerror=lambda _e: None):
            dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS and not d.startswith(".")]
            for name in files:
                if name.lower().endswith(".gguf"):
                    yield Path(base) / name
    else:
        for item in root.iterdir():
            if item.is_file() and item.name.lower().endswith(".gguf"):
                yield item


def scan(raw: str, recursive: bool = True, limit: int = MAX_SCAN_RESULTS,
         known: set[str] | None = None) -> dict[str, Any]:
    """扫描一个文件或目录，返回候选清单。known 是已经登记过的绝对路径。"""
    try:
        root = normalize_path(raw)
    except ValueError as exc:
        return {"ok": False, "msg": str(exc), "items": [], "root": ""}
    if not root.exists():
        return {"ok": False, "msg": f"这个路径不存在：{root}", "items": [], "root": str(root)}
    known = {k.lower() for k in (known or set())}
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    truncated = False
    try:
        for path in _iter_gguf(root, recursive):
            key = str(path).lower()
            if key in seen:
                continue
            seen.add(key)
            if len(items) >= limit:
                truncated = True
                break
            info = inspect_file(path)
            info["already"] = key in known
            items.append(info)
    except PermissionError as exc:
        return {"ok": False, "msg": f"没有权限读这个目录：{exc}", "items": [], "root": str(root)}
    items.sort(key=lambda x: (not x["valid"], str(x["path"]).lower()))
    return {"ok": True, "root": str(root), "items": items,
            "truncated": truncated, "limit": limit}


def make_key(label: str, path: Path) -> str:
    base = re.sub(r"[^a-z0-9._-]+", "-", str(label or path.stem).lower()).strip("-._")
    if not base:
        base = "imported"
    return f"import-{base}"[:60]
