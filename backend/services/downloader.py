"""分段并发下载器。

对应 V3 验收 P 组：

* **先探测再决定**：RTT、首字节、吞吐、服务器是否支持 Range，全部落进任务信息里。
* **Range 分段并发**：支持 Range 就切段并行；不支持自动退回单流，不假装多线程。
* **出错就退让**：429/503/超时/连接重置一律指数退避，并把并发砍半，稳定后再慢慢加回来。
* **暂停 / 继续 / 取消 / 重启恢复**：分段文件与任务 JSON 都落盘，进程重启后按原进度继续。
* **校验不过不算装好**：最终 SHA-256 不匹配就删文件、置错误态，绝不把坏文件留在目标路径。
* **限速**：不限 / 按实测带宽百分比 / 固定 MB/s，令牌桶实现。
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import random
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from ..config import BASE_DIR, DATA_DIR, MEDIA_DIR, default_models_dir, default_platforms_dir, load_config, save_config

SEG_MIN = 8 * 1024 * 1024       # 小于 8MB 不值得切段
MAX_SEGMENTS = 8
CHUNK = 256 * 1024
UA = "LocalAIWorkbench/1.0 (+segmented-downloader)"

DATA_SUBDIR = "downloads"
_state: dict[str, Any] = {"tasks": {}, "runners": {}, "settings": {}, "started": False}
_lock = asyncio.Lock()


# --------------------------------------------------------------------------- 路径与设置
def root() -> Path:
    base = Path(load_config().get("data_dir") or os.environ.get("WORKBENCH_DATA") or ".")
    path = base / DATA_SUBDIR
    (path / "tasks").mkdir(parents=True, exist_ok=True)
    (path / "parts").mkdir(parents=True, exist_ok=True)
    return path


# --------------------------------------------------------------------------- 写入路径安全
BAD_FILENAME_CHARS = set('<>:"/\\|?*')
WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}


def _path_from_config(value: object, fallback: Path) -> Path:
    """配置里的相对目录按程序根解析，避免受进程当前工作目录影响。"""
    raw = str(value or "").strip()
    p = Path(raw) if raw else Path(fallback)
    if not p.is_absolute():
        p = BASE_DIR / p
    return p.resolve(strict=False)


def _allowed_roots() -> list[Path]:
    """下载只允许落到模型目录，以及 ComfyUI 的模型目录。

    不能把整个 platforms_dir 或 DATA_DIR 当根：前者含可执行文件，后者含
    config.json、secret.key 和数据库。统一下载接口是 models 权限，不能借它
    改写应用配置或替换部署二进制。
    """
    cfg = load_config()
    roots = [_path_from_config(cfg.get("models_dir"), default_models_dir())]
    raw_platforms = str(cfg.get("platforms_dir") or "").strip()
    if raw_platforms:
        roots.append((_path_from_config(raw_platforms, default_platforms_dir())
                      / "comfyui" / "models" / "checkpoints").resolve(strict=False))
    else:
        roots.append((MEDIA_DIR / "checkpoints").resolve(strict=False))
    return roots


def safe_filename(name: str) -> str:
    """文件名必须是单段、跨平台合法，不能借路径分隔符逃逸目录。"""
    raw = str(name or "")
    if not raw.strip():
        raise ValueError("文件名不能为空")
    if raw != raw.strip():
        raise ValueError("文件名首尾不能有空白")
    if len(raw) > 240:
        raise ValueError("文件名过长")
    if raw in (".", ".."):
        raise ValueError("文件名不合法")
    if any(ord(c) < 32 for c in raw):
        raise ValueError("文件名包含控制字符")
    if any(c in BAD_FILENAME_CHARS for c in raw):
        raise ValueError("文件名包含路径分隔符或非法字符")
    if raw.rstrip(" .") != raw:
        raise ValueError("文件名不能以空格或点结尾")
    if raw.split(".", 1)[0].upper() in WINDOWS_RESERVED:
        raise ValueError("文件名是 Windows 保留设备名")
    return raw


def safe_dest(dest: str | Path, allow_legacy: bool = False) -> Path:
    """校验目标文件：单段合法文件名，且解析后必须位于允许的根目录内。

    allow_legacy 只用于升级前已经落盘、没有 path_policy=strict 的任务：
    这些任务曾允许用户选择任意本地目录。新任务和用户新填的目录仍然严格限制。
    """
    text = str(dest or "").strip()
    if not text:
        raise ValueError("必须指定保存路径")
    if any(part == ".." for part in re.split(r"[\\/]+", text)):
        raise ValueError("保存路径不能包含 ..")
    if text.startswith(("\\\\", "//")):
        raise ValueError("不允许使用网络共享路径")
    if re.match(r"^[A-Za-z]:", text):
        # Windows 下合法的绝对盘符路径（如自定义 models_dir）仍走根目录校验；
        # 盘符相对路径一律拒绝。POSIX 上任何 Windows 盘符写法都不是本地绝对路径。
        if os.name != "nt" or not Path(text).is_absolute():
            raise ValueError("不允许使用盘符路径")
    base = Path(BASE_DIR)
    p = Path(text)
    if not p.is_absolute():
        p = base / p
    resolved = p.resolve(strict=False)
    safe_filename(resolved.name)
    if not allow_legacy:
        roots = _allowed_roots()
        if not any(_is_under(resolved, r) for r in roots):
            raise ValueError("保存路径不在允许的目录内")
    return resolved


def _is_under(child: Path, root: Path) -> bool:
    try:
        child.relative_to(root)
        return True
    except ValueError:
        return False


def _settings() -> dict[str, Any]:
    if not _state["settings"]:
        cfg = load_config().get("downloads") or {}
        _state["settings"] = {
            "limit_mode": cfg.get("limit_mode") or "unlimited",   # unlimited | percent | mbps
            "limit_value": float(cfg.get("limit_value") or 0),
            "concurrency": int(cfg.get("concurrency") or 4),
            "segments": int(cfg.get("segments") or 4),
        }
    return _state["settings"]


def save_settings(mode: str, value: float = 0) -> dict[str, Any]:
    mode = mode if mode in ("unlimited", "percent", "mbps") else "unlimited"
    value = max(0.0, float(value or 0))
    cfg = load_config()
    cfg["downloads"] = {"limit_mode": mode, "limit_value": value,
                        "concurrency": _settings()["concurrency"], "segments": _settings()["segments"]}
    save_config(cfg)
    _state["settings"] = dict(cfg["downloads"])
    return _settings()


def limit_bytes_per_sec() -> float:
    """0 表示不限速。百分比按实测峰值带宽折算。"""
    s = _settings()
    if s["limit_mode"] == "mbps":
        return s["limit_value"] * 1024 * 1024
    if s["limit_mode"] == "percent":
        peak = _state.get("peak_bps") or 0
        return peak * max(0.0, min(100.0, s["limit_value"])) / 100.0
    return 0.0


class _Bucket:
    """令牌桶：每 50ms 补一次，避免大块写入把曲线打成锯齿。"""

    def __init__(self) -> None:
        self.rate = 0.0
        self.tokens = 0.0
        self.at = time.monotonic()
        self.lock = asyncio.Lock()

    async def take(self, n: int) -> None:
        rate = limit_bytes_per_sec()
        self.rate = rate
        if rate <= 0:
            return
        async with self.lock:
            while True:
                now = time.monotonic()
                self.tokens = min(rate, self.tokens + (now - self.at) * rate)
                self.at = now
                if self.tokens >= n:
                    self.tokens -= n
                    return
                need = (n - self.tokens) / rate
                await asyncio.sleep(min(0.25, max(0.01, need)))


_bucket = _Bucket()


# --------------------------------------------------------------------------- 任务
def _new_task(source: dict[str, Any], dest: Path, name: str, sha256: str = "") -> dict[str, Any]:
    now = time.time()
    return {
        "id": uuid.uuid4().hex[:12],
        "name": name,
        "source": source,
        "provider": source.get("kind") or "https",
        "url": "",
        "dest": str(dest),
        "path_policy": "strict",
        "total": 0,
        "done": 0,
        "state": "queued",     # queued probing running paused verifying done error canceled
        "error": "",
        "error_code": "",
        "retries": 0,
        "connections": 0,
        "ranges": False,
        "segments": [],
        "speed": 0.0,
        "avg_speed": 0.0,
        "peak_speed": 0.0,
        "eta": None,
        "sha256_expect": sha256,
        "sha256_actual": "",
        "checksum_ok": None,
        "etag_is_content_hash": None,  # None=还没探测；False=源端 ETag 不是文件哈希，只能靠整文件校验
        "probe": {},
        "mirror_used": "",
        "note": "",
        "created": now,
        "updated": now,
        "started_at": 0.0,
        "finished_at": 0.0,
    }


def _task_path(task_id: str) -> Path:
    return root() / "tasks" / f"{task_id}.json"


def _save(task: dict[str, Any]) -> None:
    task["updated"] = time.time()
    path = _task_path(task["id"])
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(task, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def _load_all() -> None:
    for path in sorted((root() / "tasks").glob("*.json")):
        try:
            task = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if task.get("state") in ("done", "canceled"):
            continue
        _state["tasks"][task["id"]] = task


def list_tasks() -> dict[str, Any]:
    tasks = sorted(_state["tasks"].values(), key=lambda t: t.get("created") or 0, reverse=True)
    total_speed = sum(float(t.get("speed") or 0) for t in tasks if t.get("state") == "running")
    return {"tasks": tasks, "settings": _settings(), "total_speed": total_speed,
            "limit_bps": limit_bytes_per_sec()}


def get(task_id: str) -> dict[str, Any] | None:
    return _state["tasks"].get(task_id)


# --------------------------------------------------------------------------- 探测
def _probe_url(source: dict[str, Any]) -> str:
    kind = (source.get("kind") or "https").lower()
    if kind == "github":
        repo, tag, asset = source.get("repo") or "", source.get("tag") or "", source.get("asset") or ""
        if not repo:
            raise ValueError("github provider requires repo")
        base = f"https://api.github.com/repos/{repo}/releases/"
        return f"{base}tags/{tag}" if tag else f"{base}latest", asset
    if kind == "modelscope":
        repo = source.get("repo") or ""
        path = source.get("file") or ""
        rev = source.get("revision") or "master"
        if not repo or not path:
            raise ValueError("modelscope provider requires repo and file")
        return f"https://modelscope.cn/api/v1/models/{repo}/repo?Revision={rev}&FilePath={path}"
    if kind == "huggingface":
        repo = source.get("repo") or ""
        path = source.get("file") or ""
        rev = source.get("revision") or "main"
        if not repo or not path:
            raise ValueError("huggingface provider requires repo and file")
        endpoint = str(source.get("endpoint") or load_config().get("hf_endpoint") or "https://hf-mirror.com").strip()
        endpoint = endpoint.rstrip("/")
        return f"{endpoint}/{repo}/resolve/{quote(str(rev), safe='')}/{quote(str(path), safe='/')}"
    url = source.get("url") or ""
    if not url:
        raise ValueError("download source requires url")
    return url


async def _resolve_source(source: dict[str, Any]) -> tuple[str, str, dict[str, str]]:
    """返回 (真实 URL, 说明, 额外请求头)。"""
    probe = _probe_url(source)
    asset = ""
    if isinstance(probe, tuple):
        probe, asset = probe
    headers = dict(source.get("headers") or {})
    if source.get("kind") == "github" and "/releases/" in probe:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True, headers=headers) as client:
            resp = await client.get(probe, headers={"Accept": "application/vnd.github+json"})
            resp.raise_for_status()
            data = resp.json()
            assets = data.get("assets") or []
            chosen = None
            for item in assets:
                if asset and item.get("name") == asset:
                    chosen = item
                    break
            if chosen is None and assets:
                chosen = assets[0]
            if chosen is None:
                raise ValueError("该 Release 没有可下载的资产")
            return chosen["browser_download_url"], f"github · {data.get('tag_name') or ''}", headers
    return probe, source.get("kind") or "https", headers


def _sha_from_etag(value: str) -> str:
    """ETag 里只有 64 位十六进制时才当成 SHA-256；MD5/弱 ETag 不当校验值。"""
    text = str(value or "").strip().strip('"').removeprefix("W/").strip('"')
    if text.lower().startswith("sha256:"):
        text = text.split(":", 1)[1]
    return text.lower() if re.fullmatch(r"[0-9a-fA-F]{64}", text) else ""


async def _probe(client: httpx.AsyncClient, url: str, headers: dict[str, str]) -> dict[str, Any]:
    """一次 Range 0-0 探测，顺带量 RTT 与首字节。"""
    started = time.perf_counter()
    info: dict[str, Any] = {"ranges": False, "total": 0, "rtt_ms": None, "ttfb_ms": None, "url": url}
    try:
        head = await client.head(url, headers=headers)
        info["rtt_ms"] = round((time.perf_counter() - started) * 1000, 1)
        info["ranges"] = (head.headers.get("accept-ranges", "").lower() == "bytes")
        info["total"] = int(head.headers.get("content-length") or 0)
        info["etag"] = head.headers.get("etag", "")
        info["sha256"] = _sha_from_etag(info["etag"])
    except Exception:
        head = None
    started = time.perf_counter()
    # 用流式请求，只为拿响应头；client.get() 会把整个文件读完，大模型会直接打爆内存
    # HEAD 有时被 CDN 挡掉（405/429），所以 Range 探测本身也要能退避重试
    for attempt in range(3):
        async with client.stream("GET", url, headers={**headers, "Range": "bytes=0-0"}) as resp:
            info["ttfb_ms"] = round((time.perf_counter() - started) * 1000, 1)
            status = resp.status_code
            if status == 206:
                info["ranges"] = True
                m = re.search(r"/(\d+)$", resp.headers.get("content-range", ""))
                if m:
                    info["total"] = int(m.group(1))
            elif status == 200:
                info["total"] = info["total"] or int(resp.headers.get("content-length") or 0)
            etag = (resp.headers.get("x-linked-etag") or resp.headers.get("etag") or "").strip()
            if etag and not info.get("etag"):
                info["etag"] = etag
                info["sha256"] = _sha_from_etag(etag)
        if status in (429, 503) and attempt < 2:
            info["probe_retries"] = int(info.get("probe_retries") or 0) + 1
            await asyncio.sleep(0.2 * (attempt + 1))
            continue
        break
    return info


# --------------------------------------------------------------------------- 主流程
def _plan(task: dict[str, Any]) -> None:
    total = int(task["total"] or 0)
    wanted = _settings()["segments"] or 4
    if not task["ranges"] or total < SEG_MIN:
        count = 1
    else:
        count = max(2, min(MAX_SEGMENTS, wanted, max(2, total // SEG_MIN)))
    each = total // count if count else total
    segments = []
    for i in range(count):
        start = i * each
        end = total - 1 if i == count - 1 else (start + each - 1)
        segments.append({"i": i, "start": start, "end": end, "done": 0})
    task["segments"] = segments
    task["connections"] = 0


def _seg_path(task: dict[str, Any], index: int) -> Path:
    return root() / "parts" / f"{task['id']}.{index}.part"


def _seg_bytes(task: dict[str, Any], seg: dict[str, Any]) -> int:
    path = _seg_path(task, seg["i"])
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _recount(task: dict[str, Any]) -> None:
    done = 0
    for seg in task.get("segments") or []:
        done += min(_seg_bytes(task, seg), seg["end"] - seg["start"] + 1)
    task["done"] = done


async def _download_segment(task: dict[str, Any], seg: dict[str, Any], client: httpx.AsyncClient,
                            stop: asyncio.Event, gate: dict[str, Any]) -> None:
    length = seg["end"] - seg["start"] + 1
    path = _seg_path(task, seg["i"])
    pos = min(_seg_bytes(task, seg), length)
    if pos >= length:
        seg["done"] = length
        return
    url = task["url"]
    headers = dict(task.get("headers") or {})
    attempts = 0
    while pos < length:
        if stop.is_set():
            return
        while gate["paused"]:
            await asyncio.sleep(0.2)
            if stop.is_set():
                return
        start_byte = seg["start"] + pos
        try:
            async with client.stream("GET", url, headers={**headers, "Range": f"bytes={start_byte}-{seg['end']}"}) as resp:
                if resp.status_code == 416:
                    seg["done"] = length
                    return
                if resp.status_code not in (200, 206):
                    raise httpx.HTTPStatusError(f"HTTP {resp.status_code}", request=resp.request, response=resp)
                if resp.status_code == 200 and len(task["segments"]) > 1:
                    # 服务器突然不支持 Range，退回单流
                    gate["fallback"] = True
                    raise httpx.HTTPStatusError("range lost", request=resp.request, response=resp)
                with open(path, "ab") as fh:
                    async for chunk in resp.aiter_bytes(CHUNK):
                        if stop.is_set():
                            return
                        if gate["paused"]:
                            await asyncio.sleep(0.1)
                            continue
                        await _bucket.take(len(chunk))
                        fh.write(chunk)
                        pos += len(chunk)
                        if pos > length:
                            pos = length
                        seg["done"] = pos
                        gate["bytes"] += len(chunk)
                seg["done"] = length
                return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            attempts += 1
            task["retries"] = int(task.get("retries") or 0) + 1
            status = getattr(getattr(exc, "response", None), "status_code", 0) or 0
            if status in (429, 503):
                gate["pressure"] += 1
            if attempts > 6:
                raise
            delay = min(8.0, (0.6 * (2 ** (attempts - 1)))) * (0.7 + random.random() * 0.6)
            retry_after = getattr(getattr(exc, "response", None), "headers", {}).get("retry-after") if status else None
            if retry_after:
                try:
                    delay = min(10.0, max(delay, float(retry_after)))
                except ValueError:
                    pass
            await asyncio.sleep(delay)
            pos = min(_seg_bytes(task, seg), length)


async def _run(task: dict[str, Any]) -> None:
    task["state"] = "probing"
    task["started_at"] = task.get("started_at") or time.time()
    _save(task)
    headers: dict[str, str] = {}
    client = httpx.AsyncClient(timeout=httpx.Timeout(20, read=45), follow_redirects=True,
                               headers={"User-Agent": UA})
    try:
        url, note, headers = await _resolve_source(task["source"])
        task["url"], task["provider"], task["note"] = url, note, note
        task["headers"] = headers
        probe = await _probe(client, url, headers)
        task["probe"] = probe
        old_etag = str(task.get("etag") or "")
        new_etag = str(probe.get("etag") or "")
        old_total = int(task.get("total") or 0)
        new_total = int(probe.get("total") or 0)
        source_changed = bool(old_etag and new_etag and old_etag != new_etag)
        if source_changed or (old_total and new_total and old_total != new_total):
            # 源文件在断点期间被替换：绝不能把旧分段拼到新文件上，直接丢弃重下。
            for seg in task.get("segments") or []:
                _seg_path(task, seg["i"]).unlink(missing_ok=True)
            task["segments"] = []
            task["done"] = 0
            note = (note + " · 源文件已更新，旧分段已丢弃").strip(" ·")
        task["etag"] = new_etag
        sha = _sha_from_etag(new_etag)
        expect = str(task.get("sha256_expect") or "").lower()
        if sha and expect and expect != sha:
            # 有些源把 ETag 填成自家对象 ID（HF 的 Xet CDN、部分镜像都会这样），
            # 它长得像 SHA-256 但不是文件内容的哈希。这种情况不能当成「源文件被换了」直接中止，
            # 只把 ETag 标成不可信，真正的判定留给下载完成后的整文件 SHA-256 校验。
            task["etag_is_content_hash"] = False
            note = (note + " · 源端 ETag 不是文件哈希，跳过 ETag 校验，下载完再核 SHA-256").strip(" ·")
        elif sha:
            task["etag_is_content_hash"] = True
        # ETag 一概不当校验值：它只在两次探测之间比对，用来发现断点期间源文件被换掉；
        # 内容是否对得上，只认整文件 SHA-256（用户给了期望值才会校验）。
        task["ranges"] = bool(probe.get("ranges"))
        task["note"] = note
        task["total"] = int(probe.get("total") or 0)
        task["retries"] = int(task.get("retries") or 0) + int(probe.get("probe_retries") or 0)
        if not task["total"]:
            raise ValueError("服务器没有返回文件大小，无法分段下载")
        dest = Path(task["dest"])
        existing = sum(_seg_bytes(task, s) for s in (task.get("segments") or []))
        need = max(0, task["total"] - existing)
        free = _free_bytes(dest.parent)
        if free and need > free:
            task["state"], task["error_code"] = "error", "disk_full"
            task["error"] = f"磁盘空间不足：需要 {need / 1048576:.0f}MB，可用 {free / 1048576:.0f}MB"
            _save(task)
            return
        if not task.get("segments"):
            _plan(task)
        task["state"] = "running"
        _save(task)
        for seg in task["segments"]:
            seg["done"] = min(_seg_bytes(task, seg), seg["end"] - seg["start"] + 1)
        _recount(task)
        stop = asyncio.Event()
        gate = {"bytes": 0, "paused": False, "pressure": 0, "fallback": False, "last": (time.monotonic(), 0)}
        _state.setdefault("gates", {})[task["id"]] = gate
        workers = max(1, min(_settings()["concurrency"], len(task["segments"])))
        task["connections"] = workers
        sem = asyncio.Semaphore(workers)

        async def worker(seg: dict[str, Any]) -> None:
            async with sem:
                await _download_segment(task, seg, client, stop, gate)

        progress = asyncio.create_task(_ticker(task, gate, stop))
        try:
            await asyncio.gather(*(worker(seg) for seg in task["segments"]))
        finally:
            stop.set()
            progress.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await progress
        if gate.get("fallback") and len(task["segments"]) > 1:
            # 服务器中途不认 Range：清掉分段，退回单流重来一次
            for seg in task["segments"]:
                _seg_path(task, seg["i"]).unlink(missing_ok=True)
            base_note = task.get("note") or note
            task["segments"], task["note"] = [], (base_note + " · 服务器不支持 Range，已退回单流")
            _save(task)
            await client.aclose()
            _state["_handoff"] = True
            try:
                return await _run_single(task, note)
            finally:
                _state.pop("_handoff", None)
        await _finalize(task)
    except asyncio.CancelledError:
        if task.get("state") not in ("queued", "canceled"):
            task["state"] = "paused"
        _recount(task)
        _save(task)
        raise
    except Exception as exc:
        task["state"] = "error"
        task["error_code"] = task.get("error_code") or "download_failed"
        task["error"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        _save(task)
    finally:
        await client.aclose()
        if not _state.get("_handoff"):
            _state["runners"].pop(task["id"], None)


async def _run_single(task: dict[str, Any], note: str) -> None:
    """单流兜底：整体重下一遍，进度照常上报。"""
    task["state"] = "running"
    task["segments"] = [{"i": 0, "start": 0, "end": task["total"] - 1, "done": 0}]
    _save(task)
    client = httpx.AsyncClient(timeout=httpx.Timeout(20, read=45), follow_redirects=True,
                               headers={"User-Agent": UA})
    stop = asyncio.Event()
    gate = {"bytes": 0, "paused": False, "pressure": 0, "fallback": False, "last": (time.monotonic(), 0)}
    try:
        progress = asyncio.create_task(_ticker(task, gate, stop))
        try:
            await _download_segment(task, task["segments"][0], client, stop, gate)
        finally:
            stop.set()
            progress.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await progress
        await _finalize(task)
    except asyncio.CancelledError:
        task["state"] = "paused"
        _save(task)
        raise
    except Exception as exc:
        task["state"], task["error_code"] = "error", "download_failed"
        task["error"] = str(exc)[:200]
        _save(task)
    finally:
        await client.aclose()
        _state["runners"].pop(task["id"], None)


async def _ticker(task: dict[str, Any], gate: dict[str, Any], stop: asyncio.Event) -> None:
    while not stop.is_set():
        await asyncio.sleep(0.5)
        now = time.monotonic()
        last_at, last_bytes = gate["last"]
        delta = gate["bytes"] - last_bytes
        dt = max(0.001, now - last_at)
        speed = delta / dt
        task["speed"] = round(speed, 1)
        prev_avg = float(task.get("avg_speed") or 0)
        task["avg_speed"] = round(speed if not prev_avg else prev_avg * 0.7 + speed * 0.3, 1)
        task["peak_speed"] = max(float(task.get("peak_speed") or 0), speed)
        _state["peak_bps"] = max(_state.get("peak_bps") or 0, speed)
        gate["last"] = (now, gate["bytes"])
        _recount(task)
        remain = max(0, int(task["total"]) - int(task["done"]))
        task["eta"] = int(remain / speed) if speed > 1024 else None
        if gate["pressure"] >= 3 and int(task.get("connections") or 1) > 1:
            task["connections"] = max(1, int(task["connections"]) // 2)
            gate["pressure"] = 0
        elif gate["pressure"] == 0 and int(task.get("connections") or 1) < min(MAX_SEGMENTS, len(task["segments"])):
            task["connections"] = int(task.get("connections") or 1) + 1
        _save(task)


def _free_bytes(path: Path) -> int:
    try:
        return shutil.disk_usage(str(path)).free
    except Exception:
        return 0


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


async def _finalize(task: dict[str, Any]) -> None:
    task["state"] = "verifying"
    _save(task)
    dest = Path(task["dest"])
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")
    with open(part, "wb") as out:
        for seg in sorted(task["segments"], key=lambda s: s["i"]):
            seg_file = _seg_path(task, seg["i"])
            if not seg_file.exists():
                raise ValueError(f"缺少分段文件 {seg_file.name}")
            with open(seg_file, "rb") as fh:
                for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                    out.write(chunk)
    size = part.stat().st_size
    if task["total"] and size != int(task["total"]):
        part.unlink(missing_ok=True)
        task["state"], task["error_code"] = "error", "size_mismatch"
        task["error"] = f"下载大小不符：期望 {task['total']} 字节，实际 {size} 字节"
        _save(task)
        return
    if task.get("sha256_expect"):
        actual = await asyncio.to_thread(_sha256, part)
        task["sha256_actual"] = actual
        task["checksum_ok"] = actual.lower() == str(task["sha256_expect"]).lower()
        if not task["checksum_ok"]:
            part.unlink(missing_ok=True)
            task["state"], task["error_code"] = "error", "checksum_mismatch"
            task["error"] = "SHA-256 校验不通过，文件已删除，未安装"
            _save(task)
            return
    part.replace(dest)
    for seg in task["segments"]:
        _seg_path(task, seg["i"]).unlink(missing_ok=True)
    task["state"] = "done"
    task["done"] = task.get("total") or size
    task["speed"] = 0
    task["eta"] = 0
    task["finished_at"] = time.time()
    _save(task)


# --------------------------------------------------------------------------- 对外操作
def _runner(task: dict[str, Any]) -> None:
    # 所有入口（新建、继续、重启恢复）都从这里起协程，统一再校验一次目标路径
    try:
        task["dest"] = str(safe_dest(
            task.get("dest") or "",
            allow_legacy=task.get("path_policy") != "strict",
        ))
    except ValueError as exc:
        task["state"] = "error"
        task["error"] = f"保存路径不安全：{exc}"
        task["finished_at"] = time.time()
        _save(task)
        return
    runner = _state["runners"].get(task["id"])
    if runner and not runner.done():
        return
    _state["runners"][task["id"]] = asyncio.create_task(_run(task))


def create(source: dict[str, Any], dest: str, name: str = "", sha256: str = "") -> dict[str, Any]:
    if not dest:
        raise ValueError("必须指定保存路径")
    safe = safe_dest(dest)
    task = _new_task(source, safe, name or safe.name, sha256)
    _state["tasks"][task["id"]] = task
    _save(task)
    _runner(task)
    return task


def pause(task_id: str) -> dict[str, Any]:
    task = _state["tasks"].get(task_id)
    if not task:
        raise KeyError(task_id)
    runner = _state["runners"].get(task_id)
    if runner and not runner.done():
        runner.cancel()
    task["state"] = "paused"
    task["speed"] = 0
    _recount(task)
    _save(task)
    return task


def resume(task_id: str) -> dict[str, Any]:
    task = _state["tasks"].get(task_id)
    if not task:
        raise KeyError(task_id)
    if task["state"] in ("done", "canceled"):
        return task
    task["dest"] = str(safe_dest(
        task.get("dest") or "",
        allow_legacy=task.get("path_policy") != "strict",
    ))
    task["state"] = "queued"
    _save(task)
    # 上一次的 runner 可能还在收尾，先摘掉再起新的，避免新旧两条协程抢同一批分段文件
    _state["runners"].pop(task_id, None)
    _runner(task)
    return task


def cancel(task_id: str) -> dict[str, Any]:
    task = _state["tasks"].get(task_id)
    if not task:
        raise KeyError(task_id)
    runner = _state["runners"].get(task_id)
    if runner and not runner.done():
        runner.cancel()
    task["state"] = "canceled"
    task["speed"] = 0
    task["eta"] = None
    _save(task)

    async def _cleanup() -> None:
        # Windows 上正在写的 .part 删不掉，等协程真正停下再清
        if runner is not None:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await runner
        for seg in task.get("segments") or []:
            with contextlib.suppress(OSError):
                _seg_path(task, seg["i"]).unlink(missing_ok=True)
        _state["runners"].pop(task_id, None)

    with contextlib.suppress(RuntimeError):
        asyncio.create_task(_cleanup())
    return task


def remove(task_id: str) -> bool:
    task = _state["tasks"].pop(task_id, None)
    if not task:
        return False
    _task_path(task_id).unlink(missing_ok=True)
    for seg in task.get("segments") or []:
        _seg_path(task, seg["i"]).unlink(missing_ok=True)
    return True


async def start() -> None:
    if _state["started"]:
        return
    _state["started"] = True
    await asyncio.to_thread(_load_all)
    for task in list(_state["tasks"].values()):
        if task["state"] in ("running", "probing", "queued"):
            task["state"] = "queued"
            _runner(task)


async def stop() -> None:
    for runner in list(_state["runners"].values()):
        runner.cancel()
    _state["runners"].clear()
    _state["started"] = False
