"""本地媒体工具链：FFmpeg 探测、探测元数据、抽封面、转码、多段拼接、一键安装。

设计原则是「有就用，没有就明说」：
- 没装 FFmpeg 时所有函数安全降级，不抛异常、不阻塞生成；
- 装了之后，多段视频自动合并成一条 mp4，并自动抽一帧当封面；
- 安装走一个后台任务，进度可以在控制台看到，失败给出可执行的手动方案。
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any

from ..config import MEDIA_DIR, default_platforms_dir, load_config
from . import media

INSTALL_SOURCES = (
    ("https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip", "gyan.dev 官方构建"),
    ("https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
     "ffmpeg-master-latest-win64-gpl.zip", "GitHub · BtbN 构建"),
)
# 国内直连 gyan.dev / GitHub 容易卡住，先走 PyPI 镜像里的自带二进制（最快最稳）
PYPI_INDEXES = (
    ("https://pypi.tuna.tsinghua.edu.cn/simple", "清华 PyPI 镜像"),
    ("https://mirrors.aliyun.com/pypi/simple", "阿里云 PyPI 镜像"),
    ("https://pypi.org/simple", "PyPI 官方"),
)

STATE: dict[str, Any] = {"running": False, "progress": 0, "stage": "", "error": "",
                         "started": 0.0, "finished": 0.0, "source": ""}

MANUAL_HINT = ("自动下载失败时：把 ffmpeg.exe 放到 platforms/ffmpeg/ 目录，"
               "或在控制台「媒体工具」里填 ffmpeg 的完整路径。")

# ffmpeg -i 的输出是给人看的，这里只抓「时长」和「分辨率」两件事
_RE_DURATION = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_RE_SIZE = re.compile(r"(\d{2,5})x(\d{2,5})")


def install_dir(cfg: dict[str, Any] | None = None) -> Path:
    cfg = cfg if isinstance(cfg, dict) else load_config()
    base = Path(cfg.get("platforms_dir") or default_platforms_dir())
    return base / "ffmpeg"


def _usable(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 1024
    except Exception:
        return False


def ffmpeg_path(cfg: dict[str, Any] | None = None) -> Path | None:
    """按「配置指定 → 内置目录 → PATH」的顺序找 ffmpeg。"""
    cfg = cfg if isinstance(cfg, dict) else load_config()
    tools = cfg.get("media_tools")
    custom = str(tools.get("ffmpeg_path") or "").strip() if isinstance(tools, dict) else ""
    if custom:
        p = Path(custom)
        if _usable(p):
            return p
        if p.is_dir():
            exe = p / ("ffmpeg.exe" if sys.platform == "win32" else "ffmpeg")
            if _usable(exe):
                return exe
    for name in (("ffmpeg.exe", "ffmpeg") if sys.platform == "win32" else ("ffmpeg",)):
        exe = install_dir(cfg) / name
        if _usable(exe):
            return exe
    found = shutil.which("ffmpeg")
    return Path(found) if found else None


def _run_version(exe: Path) -> str:
    try:
        out = subprocess.run([str(exe), "-version"], capture_output=True, text=True, timeout=10,
                             encoding="utf-8", errors="ignore")
        first = (out.stdout or out.stderr or "").splitlines()
        return first[0].strip()[:120] if first else ""
    except Exception:
        return ""


def info(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """给控制台看的状态：有没有、在哪、什么版本、要不要装。"""
    cfg = cfg if isinstance(cfg, dict) else load_config()
    exe = ffmpeg_path(cfg)
    return {
        "available": bool(exe),
        "path": str(exe) if exe else "",
        "version": _run_version(exe) if exe else "",
        "install_dir": str(install_dir(cfg)),
        "platform": sys.platform,
        "state": {k: STATE[k] for k in ("running", "progress", "stage", "error", "source")},
        "hint": "" if exe else MANUAL_HINT,
        "sources": [label for _, label in INSTALL_SOURCES],
    }


async def _exec(args: list[str], timeout: float = 180) -> tuple[int, str]:
    """跑一次 ffmpeg，返回 (退出码, stderr 摘要)。"""
    try:
        proc = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        _, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return proc.returncode or 0, (err or b"").decode("utf-8", "ignore")[-800:]
    except Exception as exc:
        return 1, str(exc)[:300]


def _local(item: dict[str, Any]) -> Path | None:
    stored = str(((item or {}).get("meta") or {}).get("stored") or "")
    if not stored:
        return None
    p = media.file_path(stored)
    return p if p and p.exists() else None


def parse_probe(stderr: str) -> dict[str, Any]:
    """从 `ffmpeg -i` 的 stderr 里解析时长与分辨率。"""
    out: dict[str, Any] = {"duration": 0.0, "width": 0, "height": 0}
    m = _RE_DURATION.search(stderr or "")
    if m:
        out["duration"] = round(int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)), 2)
    m2 = _RE_SIZE.search(stderr or "")
    if m2:
        out["width"], out["height"] = int(m2.group(1)), int(m2.group(2))
    return out


async def probe(path: Path, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    exe = ffmpeg_path(cfg)
    if not exe or not Path(path).exists():
        return {"duration": 0.0, "width": 0, "height": 0}
    code, err = await _exec([str(exe), "-hide_banner", "-i", str(path)], timeout=30)
    return parse_probe(err)


async def normalize(src: Path, cfg: dict[str, Any] | None = None, *,
                    width: int = 0, height: int = 0, fps: int = 0) -> Path | None:
    """统一成 H.264 mp4；给了宽高就顺手缩放补边，方便后续拼接。"""
    exe = ffmpeg_path(cfg)
    if not exe or not Path(src).exists():
        return None
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    out = MEDIA_DIR / f".norm-{uuid.uuid4().hex}.mp4"
    filters = []
    if width and height:
        filters.append(f"scale={width}:{height}:force_original_aspect_ratio=decrease")
        filters.append(f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2")
    if fps:
        filters.append(f"fps={fps}")
    args = [str(exe), "-y", "-hide_banner", "-loglevel", "error", "-i", str(src)]
    if filters:
        args += ["-vf", ",".join(filters)]
    args += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p",
             "-movflags", "+faststart", "-an", str(out)]
    code, err = await _exec(args, timeout=600)
    if code != 0 or not out.exists() or out.stat().st_size < 1024:
        out.unlink(missing_ok=True)
        return None
    return out


async def thumbnail(src: Path, cfg: dict[str, Any] | None = None, at: float = 1.0) -> Path | None:
    """抽一帧当封面（视频卡片的 poster），失败就返回 None。"""
    exe = ffmpeg_path(cfg)
    if not exe or not Path(src).exists():
        return None
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    out = MEDIA_DIR / f".poster-{uuid.uuid4().hex}.jpg"
    args = [str(exe), "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{max(0.1, at):.2f}",
            "-i", str(src), "-frames:v", "1", "-vf", "scale=960:-2", "-q:v", "4", str(out)]
    code, _ = await _exec(args, timeout=120)
    if code != 0 or not out.exists() or out.stat().st_size < 512:
        out.unlink(missing_ok=True)
        return None
    return out


async def concat(paths: list[Path], cfg: dict[str, Any] | None = None, *,
                 width: int = 1280, height: int = 720, fps: int = 24) -> Path | None:
    """多段合并：先各自规整成同规格，再用 concat demuxer 无损拼接。"""
    exe = ffmpeg_path(cfg)
    if not exe or len(paths) < 2:
        return None
    tmpdir = Path(tempfile.mkdtemp(prefix="wb-concat-"))
    try:
        parts: list[Path] = []
        for i, src in enumerate(paths):
            got = await normalize(src, cfg, width=width, height=height, fps=fps)
            if not got:
                return None
            final = tmpdir / f"{i:03d}.mp4"
            got.replace(final)
            parts.append(final)
        listing = tmpdir / "list.txt"
        listing.write_text("".join(f"file '{p.as_posix()}'\n" for p in parts), encoding="utf-8")
        MEDIA_DIR.mkdir(parents=True, exist_ok=True)
        out = MEDIA_DIR / f".join-{uuid.uuid4().hex}.mp4"
        code, _ = await _exec([str(exe), "-y", "-hide_banner", "-loglevel", "error",
                               "-f", "concat", "-safe", "0", "-i", str(listing),
                               "-c", "copy", "-movflags", "+faststart", str(out)], timeout=600)
        if code != 0 or not out.exists() or out.stat().st_size < 1024:
            out.unlink(missing_ok=True)
            return None
        return out
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


async def finalize(items: list[dict[str, Any]], cfg: dict[str, Any] | None = None, *,
                   width: int = 1280, height: int = 720, fps: int = 24) -> list[dict[str, Any]]:
    """产出收口：多段合一、非 mp4 转 mp4、抽封面。没装 FFmpeg 就原样返回并打标记。"""
    clean = [x for x in (items or []) if isinstance(x, dict) and x.get("url")]
    if not clean:
        return clean
    cfg = cfg if isinstance(cfg, dict) else load_config()
    if not ffmpeg_path(cfg):
        for it in clean:
            it.setdefault("meta", {})["needs_ffmpeg"] = len(clean) > 1 or not str(
                it.get("url") or "").split("?", 1)[0].lower().endswith(".mp4")
        return clean

    def inherit(base: dict[str, Any], got: dict[str, Any]) -> dict[str, Any]:
        got["meta"] = {**(base.get("meta") or {}), **(got.get("meta") or {})}
        got["duration"] = got.get("duration") or base.get("duration") or 0
        got["name"] = base.get("name") or got.get("name") or "video.mp4"
        return got

    if len(clean) > 1:
        locals_ = [_local(it) for it in clean]
        if all(locals_):
            joined = await concat([p for p in locals_ if p], cfg, width=width, height=height, fps=fps)
            if joined:
                entry = media.save_bytes(joined.read_bytes(), hint="video.mp4", kind="video")
                info = await probe(joined, cfg)
                joined.unlink(missing_ok=True)
                entry = inherit(clean[0], entry)
                entry["mime"] = "video/mp4"
                if info["duration"]:
                    entry["duration"] = info["duration"]
                entry["meta"].update({"segments": len(clean), "concat": True})
                clean = [entry]

    out_items: list[dict[str, Any]] = []
    for it in clean:
        src = _local(it)
        mime = str(it.get("mime") or "")
        is_mp4 = str(it.get("url") or "").split("?", 1)[0].lower().endswith(".mp4")
        if src and (not is_mp4 or (mime and mime != "video/mp4")):
            got = await normalize(src, cfg)
            if got:
                entry = media.save_bytes(got.read_bytes(), hint="video.mp4", kind="video")
                info = await probe(got, cfg)
                got.unlink(missing_ok=True)
                it = inherit(it, entry)
                it["mime"] = "video/mp4"
                stem = str(it.get("name") or "video").rsplit(".", 1)[0] or "video"
                it["name"] = f"{stem}.mp4"
                if info["duration"]:
                    it["duration"] = info["duration"]
                it["meta"]["converted"] = True
                src = _local(it)
        elif src and not it.get("duration"):
            info = await probe(src, cfg)
            if info["duration"]:
                it["duration"] = info["duration"]
        if src and not it.get("preview"):
            pic = await thumbnail(src if src.exists() else _local(it), cfg)
            if pic:
                saved = media.save_bytes(pic.read_bytes(), hint="poster.jpg", kind="image")
                pic.unlink(missing_ok=True)
                saved.setdefault("meta", {})["role"] = "poster"
                it["preview"] = saved["url"]
        out_items.append(it)
    return out_items


# ---------------------------------------------------------------- 一键安装

def _exe_name() -> str:
    return "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"


def _install_from_pypi(target: Path, tmp: Path) -> bool:
    """从 PyPI 镜像取 imageio-ffmpeg 自带的二进制：国内 1 MB/s 级别，比直连官网稳。"""
    for index, label in PYPI_INDEXES:
        STATE.update({"stage": f"从{label}取 FFmpeg", "progress": 8, "source": label})
        out_dir = tmp / "pypi"
        out_dir.mkdir(exist_ok=True)
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "pip", "download", "imageio-ffmpeg", "--no-deps",
                 "--only-binary=:all:", "-d", str(out_dir), "-i", index],
                capture_output=True, text=True, timeout=420)
        except Exception:
            continue
        STATE["progress"] = 45
        wheels = sorted(out_dir.glob("imageio_ffmpeg-*.whl"))
        if not wheels:
            continue
        try:
            with zipfile.ZipFile(wheels[0]) as zf:
                names = [n for n in zf.namelist()
                         if "binaries" in n and n.lower().endswith((".exe", "ffmpeg"))]
                if not names:
                    continue
                with zf.open(names[0]) as src, open(target / _exe_name(), "wb") as dst:
                    shutil.copyfileobj(src, dst)
        except Exception:
            continue
        if _usable(target / _exe_name()):
            return True
    return False


def _download_and_extract(cfg: dict[str, Any] | None) -> None:
    import httpx

    target = install_dir(cfg)
    target.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="wb-ffmpeg-"))
    try:
        STATE.update({"stage": "准备安装", "progress": 2, "error": ""})
        if _install_from_pypi(target, tmp):
            STATE.update({"stage": "完成", "progress": 100, "error": ""})
            return
        for url, label in INSTALL_SOURCES:
            STATE.update({"stage": f"下载 {label}", "progress": 50, "error": "", "source": label})
            zip_path = tmp / "ffmpeg.zip"
            try:
                with httpx.Client(follow_redirects=True,
                                  timeout=httpx.Timeout(15, read=30, write=30)) as c:
                    with c.stream("GET", url) as resp:
                        if resp.status_code != 200:
                            STATE["error"] = f"HTTP {resp.status_code}"
                            continue
                        total = int(resp.headers.get("content-length") or 0)
                        done = 0
                        with open(zip_path, "wb") as fh:
                            for chunk in resp.iter_bytes(1 << 20):
                                fh.write(chunk)
                                done += len(chunk)
                                mb = done / 1048576
                                STATE["progress"] = min(85, int(done * 35 / total) + 50) if total \
                                    else min(80, 50 + int(mb))
                                STATE["stage"] = f"下载 {label}（{mb:.0f} MB）"
                if not zip_path.exists() or zip_path.stat().st_size < 1 << 20:
                    STATE["error"] = "下载文件不完整"
                    continue
                STATE.update({"stage": "解压", "progress": 90})
                with zipfile.ZipFile(zip_path) as zf:
                    names = [n for n in zf.namelist() if Path(n).name.lower() in
                             ("ffmpeg.exe", "ffprobe.exe", "ffmpeg")]
                    for name in names:
                        zf.extract(name, tmp / "unz")
                for name in names:
                    src = tmp / "unz" / name
                    if src.exists():
                        shutil.copy2(src, target / Path(name).name)
                if not _usable(target / _exe_name()):
                    STATE["error"] = "压缩包里没有找到 ffmpeg"
                    continue
                STATE.update({"stage": "完成", "progress": 100, "error": ""})
                return
            except Exception as exc:
                STATE["error"] = str(exc)[:200]
                zip_path.unlink(missing_ok=True)
        if not STATE["error"]:
            STATE["error"] = MANUAL_HINT
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


async def install(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """后台下载安装 FFmpeg；已经在装就直接返回当前状态。"""
    if STATE["running"]:
        return info(cfg)
    STATE.update({"running": True, "progress": 0, "stage": "准备下载", "error": "",
                  "started": time.time(), "finished": 0.0})

    async def run():
        try:
            await asyncio.to_thread(_download_and_extract, cfg)
        finally:
            STATE["running"] = False
            STATE["finished"] = time.time()

    asyncio.create_task(run())
    return info(cfg)


def save_config_path(path: str) -> dict[str, Any]:
    """手动指定 ffmpeg 路径（文件或目录都行）。"""
    cfg = load_config()
    tools = cfg.get("media_tools") if isinstance(cfg.get("media_tools"), dict) else {}
    tools["ffmpeg_path"] = str(path or "").strip()
    cfg["media_tools"] = tools
    from ..config import save_config
    save_config(cfg)
    return info(cfg)
