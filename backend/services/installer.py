"""本机部署检测、llama.cpp 安装与 GitHub 多线路回退（Windows / Linux）。"""
from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import os
import platform
import shutil
import time
import zipfile
from pathlib import Path
from typing import Callable

import httpx

from ..config import CREATE_NO_WINDOW, DATA_DIR, IS_WINDOWS, llama_executable, load_config, save_config
from . import hardware, platform_store

GITHUB_API = "https://api.github.com/repos/ggml-org/llama.cpp/releases/latest"
GITHUB_PROXIES = (
    ("gh-proxy", "https://gh-proxy.com/"),
    ("ghfast", "https://ghfast.top/"),
    ("ghproxy", "https://ghproxy.net/"),
)
BEST_PROXY = ""
STATE: dict = {"running": False, "ok": None, "pct": 0, "step": "", "msg": "尚未安装",
               "error": "", "started_at": 0, "finished_at": 0, "sha256": "", "bytes": 0}
INSTALLER_DIR = DATA_DIR / "installers"


def local_archive() -> Path | None:
    """GitHub 完全打不开时的离线安装包：放进 data/installers 即自动使用。"""
    if not INSTALLER_DIR.exists():
        try:
            INSTALLER_DIR.mkdir(parents=True, exist_ok=True)
        except Exception:
            return None
    found = [p for p in INSTALLER_DIR.iterdir()
             if p.is_file() and "llama" in p.name.lower() and
             (p.name.lower().endswith(".zip") or p.name.lower().endswith(".tar.gz"))]
    return max(found, key=lambda p: p.stat().st_mtime) if found else None



def _set(**kw):
    STATE.update(kw)


def mirror_prefixes() -> list[str]:
    """`auto` 时按顺序尝试国内常用 GitHub 加速；也可以填自定义前缀。"""
    raw = str(load_config().get("github_proxy") or "auto").strip()
    if raw.lower() in ("off", "direct", "none", "0", "false"):
        return []
    if raw.lower() in ("", "auto"):
        prefixes = [prefix for _, prefix in GITHUB_PROXIES]
        if BEST_PROXY and BEST_PROXY in prefixes:
            prefixes.remove(BEST_PROXY)
            prefixes.insert(0, BEST_PROXY)
        return prefixes
    if not raw.startswith(("http://", "https://")):
        raw = "https://" + raw
    if not raw.endswith("/"):
        raw += "/"
    return [raw]


def url_candidates(url: str) -> list[str]:
    """GitHub 链接先直连，再逐个加速；非 GitHub 链接不套代理。"""
    if not url.startswith(("https://github.com/", "https://api.github.com/")):
        return [url]
    prefixes = mirror_prefixes()
    return [url] + [prefix + url for prefix in prefixes]


_SPEED_CACHE: dict[str, tuple[float, list[str]]] = {}
_SPEED_TTL = 3600


async def _probe_speed(candidate: str, sample: int = 512 * 1024) -> tuple[float, int]:
    """拉一小段测真实下载速度，返回 (MB/s, 实际字节)。失败返回 0。"""
    got = 0
    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(follow_redirects=True,
                                     timeout=httpx.Timeout(10, connect=6, read=10)) as c:
            async with c.stream("GET", candidate,
                                headers={"User-Agent": "workbench-installer",
                                         "Range": f"bytes=0-{sample - 1}"}) as r:
                if r.status_code not in (200, 206):
                    return 0.0, 0
                async for chunk in r.aiter_bytes(64 * 1024):
                    got += len(chunk)
                    if got >= sample:
                        break
    except Exception:
        pass
    elapsed = max(time.perf_counter() - started, 0.001)
    return got / 2**20 / elapsed, got


async def choose_fastest(candidates: list[str], label: str = "") -> list[str]:
    """并发测速后按速度排序，避免一直卡在几十 KB/s 的直连上。

    只对多线路（GitHub 直连 + 加速镜像）生效；无网络或全失败时保留原顺序。
    结果缓存 1 小时，取消后重试也不用再测一遍。
    """
    if len(candidates) < 2:
        return candidates
    key = "|".join(candidates)
    cached = _SPEED_CACHE.get(key)
    if cached and time.time() - cached[0] < _SPEED_TTL:
        return cached[1]
    results = await asyncio.gather(*[_probe_speed(c) for c in candidates])
    scored = [(results[idx][0], idx, c) for idx, c in enumerate(candidates) if results[idx][1] > 0]
    if not scored:
        return candidates
    scored.sort(key=lambda x: (-x[0], x[1]))
    ordered = [c for _, _, c in scored] + [c for c in candidates if c not in {x[2] for x in scored}]
    _SPEED_CACHE[key] = (time.time(), ordered)
    if label:
        best = scored[0][0]
        print(f"[installer] {label}测速：最快 {best:.2f} MB/s，线路 {len(ordered)} 条", flush=True)
    return ordered



async def fetch_json(url: str) -> dict | list:
    """GitHub API 取 JSON；直连失败自动换加速，避免部分用户打不开 GitHub。"""
    headers = {"User-Agent": "workbench-installer", "Accept": "application/vnd.github+json"}
    errors: list[str] = []
    timeout = httpx.Timeout(15, connect=8)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as c:
        for idx, candidate in enumerate(url_candidates(url)):
            try:
                resp = await c.get(candidate, headers=headers)
                resp.raise_for_status()
                return resp.json()
            except Exception as exc:
                label = "直连" if idx == 0 else "加速"
                detail = f"HTTP {exc.response.status_code}" if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__
                errors.append(f"{label}失败：{detail}")
                continue
    raise RuntimeError("GitHub 连接失败（直连和加速都没通）。请点“网络诊断”检查，或在部署页填写可用的加速地址；" +
                       "；".join(errors[-3:]))


BUILD_FLAVORS = ("cuda", "vulkan", "sycl", "rocm", "hip", "openvino", "arm", "cpu")


def asset_flavor(name: str) -> str:
    """从资产名里读构建后端。读不到就是 CPU 版（官方命名里 CPU 包不带后端词）。"""
    low = (name or "").lower()
    for flavor in BUILD_FLAVORS:
        if flavor == "cpu":
            continue
        if flavor in low:
            return flavor
    return "cpu"


def resolve_build(explicit: str = "") -> dict:
    """决定装哪一版 llama.cpp。

    显式配置优先；auto 时按设备能力挑跨厂商通用的 Vulkan，Intel 核显优先 SYCL，
    没可用后端就 CPU。不绑死具体显卡型号：读得到厂商按厂商栈，读不到厂商也按
    Vulkan 候选处理，真正能否跑起来由启动日志与 smoke test 确认。
    绝不因为"有 NVIDIA 卡"去挑 cuda 包——那会拖 CUDA runtime，装机体积翻倍。
    """
    explicit = (explicit or "").strip().lower()
    if explicit and explicit != "auto":
        return {"build": explicit, "reason": "配置指定"}
    try:
        from . import hardware, inference_devices
        devices = list((inference_devices.scan(hardware.profile()) or {}).get("devices") or [])
    except Exception as exc:
        return {"build": "cpu", "reason": f"设备探测失败，装 CPU 版：{str(exc)[:60]}"}
    if not devices:
        return {"build": "cpu", "reason": "没有可用 GPU，装 CPU 版"}
    # SYCL 是 Intel 专用栈，先挑；其余厂商（含读不到厂商的新品牌/老卡）走 Vulkan。
    for dev in devices:
        backends = dev.get("backends") or {}
        if dev.get("vendor") == "intel" and backends.get("sycl"):
            return {"build": "sycl", "reason": f"{dev.get('name')} 是 Intel 核显，用 SYCL 构建"}
    for dev in devices:
        backends = dev.get("backends") or {}
        if backends.get("vulkan"):
            return {"build": "vulkan", "reason": f"{dev.get('name')} 支持 Vulkan"}
    return {"build": "cpu", "reason": "设备没有可用的 GPU 后端，装 CPU 版"}


# 已安装构建里能识别到的后端运行库文件关键词（Windows DLL / Linux so）
_INSTALLED_BACKEND_MARKERS = (
    ("cuda", ("cuda", "cudart")),
    ("vulkan", ("vulkan",)),
    ("sycl", ("sycl", "oneapi", "pi_level_zero")),
    ("metal", ("metal", "mps")),
    ("hip", ("hip", "rocm")),
)


def installed_backends(llama_dir: str | Path) -> list[str]:
    """扫描已安装 llama.cpp 目录，识别实际带了哪些 GPU 后端运行库。

    只看文件名关键词，不加载 DLL；目录不存在或只有 CPU 后端时返回空列表。
    用于诊断"检测到 GPU 但装的是 CPU 构建"这种错配，而不是猜。
    """
    base = Path(llama_dir or "")
    if not base.exists():
        return []
    found: set[str] = set()
    suffixes = (".dll", ".so", ".dylib")
    for f in base.iterdir():
        if not f.is_file() or f.suffix.lower() not in suffixes:
            continue
        low = f.name.lower()
        for backend, markers in _INSTALLED_BACKEND_MARKERS:
            if any(m in low for m in markers):
                found.add(backend)
    return sorted(found)


def _pick_asset(assets: list[dict], system: str, build: str = "auto") -> dict | None:
    zips = [a for a in assets if a["name"].endswith((".zip", ".tar.gz"))]
    platform_keys = ("win" if system == "windows" else "ubuntu",)
    wanted = resolve_build(build)["build"] if build == "auto" else build

    def rank(a):
        n = a["name"].lower()
        if not any(k in n for k in platform_keys):
            return -99
        score = 10
        if "x64" in n or "x86_64" in n:
            score += 3
        if any(k in n for k in ("arm", "s390", "cudart", "openvino", "hip", "rocm")):
            score -= 8                       # 体积大、本批不验证的组合
        flavor = asset_flavor(n)
        if flavor == wanted:
            score += 6
        elif flavor == "cpu":
            score += 1                       # 想要 GPU 版时，CPU 版只作兜底
        else:
            score -= 4
        if wanted == "vulkan" and "cuda" in n:
            score -= 4
        return score

    cands = sorted(zips, key=rank, reverse=True)
    return cands[0] if cands and rank(cands[0]) > 0 else None


RELEASES_API = "https://api.github.com/repos/ggml-org/llama.cpp/releases?per_page=30"


async def _find_release(system: str, build: str = "auto") -> tuple[dict, dict]:
    """官方 latest 往往只有源码，需要往前翻带预编译包的 release。"""
    rls = await fetch_json(RELEASES_API)
    if not isinstance(rls, list):
        rls = []
    for rel in rls:
        asset = _pick_asset(rel.get("assets", []) or [], system, build)
        if asset:
            return rel, asset
    r = await fetch_json(GITHUB_API)
    if isinstance(r, dict):
        asset = _pick_asset(r.get("assets", []) or [], system, build)
        if asset:
            return r, asset
    raise RuntimeError("最近的 release 里没有适合本机的预编译包，请手动安装")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


ZIP_MAGIC = (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08")


def file_head(path: Path, limit: int = 8) -> bytes:
    """读文件开头几个字节，用来判断它到底是不是压缩包。"""
    try:
        with open(path, "rb") as f:
            return f.read(limit) or b""
    except Exception:
        return b""


def head_hint(path: Path) -> str:
    """把开头几十个字节变成能看懂的一句话，报错时告诉用户下回来的是什么。"""
    try:
        raw = file_head(path, 160)
        if not raw:
            return "空文件（0 字节）"
        if raw[:4] in ZIP_MAGIC:
            return "zip 头"
        if raw[:4] == b"Rar!":
            return "rar 压缩包"
        if raw[:2] == b"\x1f\x8b":
            return "gzip/tgz 压缩包"
        text = "".join(chr(b) if 32 <= b < 127 else " " for b in raw)
        text = " ".join(text.split())[:120]
        return f"不是压缩包（开头是网页/文本：{text or '不可识别字节'}）" if text else "不可识别字节"
    except Exception:
        return "无法读取"


def looks_like_zip(path: Path) -> bool:
    return file_head(path, 4) in ZIP_MAGIC


def looks_like_archive(path: Path) -> bool:
    """zip 或 tgz 都算正经安装包（Linux 的 Ollama 是 .tgz，不能只认 zip magic）。"""
    return file_head(path, 4) in ZIP_MAGIC or file_head(path, 2) == b"\x1f\x8b"


def _is_network_error(exc: BaseException) -> bool:
    import httpx
    return isinstance(exc, (httpx.TimeoutException, httpx.TransportError, httpx.RemoteProtocolError))


class DownloadCancelled(Exception):
    """用户点了“取消”：保留已下部分，不再重试。"""


async def _download(url: str, dest: Path, on_progress: Callable[[int, int, str], None] | None = None,
                    should_cancel: Callable[[], bool] | None = None) -> str:
    """下载安装包：先写 .part，断了就续传，成功才改名为正式文件。

    - 大包（Ollama 1.7 GB）在网络抖动时不会再从头开始，也不用担心下回来半截；
    - 失败重试 4 次，每次紧接上次的字节位置（HTTP Range）；
    - 直连失败自动走加速镜像（只对 GitHub 链接）。
    """
    import asyncio

    errors: list[str] = []
    part = dest.with_name(dest.name + ".part")
    part.parent.mkdir(parents=True, exist_ok=True)
    attempts = 4
    candidates = url_candidates(url)
    if len(candidates) > 1:
        candidates = await choose_fastest(candidates, label="安装包")

    async def probe_total(url: str) -> int:
        """只看响应头拿完整大小；用来识别“忽略 Range 但回了剩余字节”的 CDN。"""
        try:
            async with httpx.AsyncClient(follow_redirects=True,
                                         timeout=httpx.Timeout(30, connect=10, read=30)) as c:
                async with c.stream("GET", url, headers={"User-Agent": "workbench-installer"}) as r:
                    if r.status_code == 200:
                        return int(r.headers.get("content-length") or 0)
        except Exception:
            return 0
        return 0

    full_size = 0
    if part.exists() and part.stat().st_size:
        full_size = await probe_total(candidates[0])

    def stopped() -> bool:
        return bool(STATE.get("cancel")) or bool(should_cancel and should_cancel())

    for candidate in candidates:
        label = "直连" if candidate == url else "加速镜像"
        for attempt in range(1, attempts + 1):
            if stopped():
                raise DownloadCancelled("部署已取消，已下载的部分已保留，再点一键部署会接着下")
            have = part.stat().st_size if part.exists() else 0
            headers = {"User-Agent": "workbench-installer"}
            if have:
                headers["Range"] = f"bytes={have}-"
            try:
                async with httpx.AsyncClient(follow_redirects=True,
                                             timeout=httpx.Timeout(60, connect=10, read=120)) as c:
                    async with c.stream("GET", candidate, headers=headers) as r:
                        if have and r.status_code == 206:
                            mode = "ab"
                            total = have + int(r.headers.get("content-length") or 0)
                        elif have and r.status_code == 200:
                            # 有些 CDN（LM Studio 的 Cloudflare 源）忽略 Range，却仍回 200：
                            # 带 Content-Length 剩余字节。若长度正好等于“总大小 - 已下”，
                            # 说明这确实是剩余段，可以接上；否则必须丢掉旧半截重下。
                            clen = int(r.headers.get("content-length") or 0)
                            if full_size and clen == full_size - have:
                                mode = "ab"
                                total = full_size
                            elif full_size and clen == full_size:
                                mode = "wb"
                                have = 0
                                total = full_size
                            else:
                                part.unlink(missing_ok=True)
                                have = 0
                                raise RuntimeError("服务器不支持断点续传，已从头重新下载")
                        else:
                            if r.status_code == 416:      # 服务器说范围不合法，重下
                                part.unlink(missing_ok=True)
                                have = 0
                                raise RuntimeError("续传位置失效，已重新下载")
                            r.raise_for_status()
                            mode = "wb"
                            have = 0
                            total = int(r.headers.get("content-length") or 0)
                        done = have
                        with open(part, mode) as f:
                            async for chunk in r.aiter_bytes(1024 * 512):
                                if stopped():
                                    raise DownloadCancelled("部署已取消，已下载的部分已保留，再点一键部署会接着下")
                                f.write(chunk)
                                done += len(chunk)
                                if on_progress:
                                    on_progress(done, total, label)
                                elif total:
                                    _set(pct=round(min(done / total, 0.99) * 60, 1),
                                         msg=f"{label}下载中 {done/2**20:.0f}/{total/2**20:.0f} MB")
                got = part.stat().st_size
                if total and got != total:
                    raise RuntimeError(f"下载不完整：{got}/{total} bytes")
                digest = _sha256(part)
                os.replace(part, dest)
                _set(sha256=digest, bytes=got)
                return digest
            except Exception as exc:
                if isinstance(exc, DownloadCancelled):
                    raise
                size = part.stat().st_size if part.exists() else 0
                errors.append(f"{label}第 {attempt} 次失败：{type(exc).__name__}")
                if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None \
                        and exc.response.status_code in (403, 404, 410):
                    part.unlink(missing_ok=True)
                    break                     # 这种错误换镜像或重试都没意义
                if size and on_progress:
                    on_progress(size, 0, f"{label}已存 {size/2**20:.0f} MB，准备续传")
                await asyncio.sleep(min(2 * attempt, 8))
    kept = part.stat().st_size if part.exists() else 0
    tip = f"已保留 {kept/2**20:.0f} MB 的续传文件，再点一次“一键部署”会接着下。" if kept else ""
    raise RuntimeError("下载失败（直连和加速都没通）。请点“网络诊断”检查网络；"
                       + (tip + " " if tip else "")
                       + "；".join(errors[-3:]))


def _check_archive(path: Path) -> None:
    """解压前检查包结构和压缩完整性。"""
    if not path.exists():
        raise RuntimeError(f"安装包不存在：{path}")
    if str(path).endswith(".tar.gz"):
        import tarfile
        try:
            with tarfile.open(path) as tf:
                for member in tf.getmembers():
                    p = Path(member.name)
                    if p.is_absolute() or ".." in p.parts:
                        raise RuntimeError("安装包包含不安全路径")
        except RuntimeError:
            raise
        except Exception as exc:
            raise RuntimeError(
                f"安装包解不开：{head_hint(path)}，文件 {path.stat().st_size/2**20:.1f} MB，"
                f"请删掉 {path} 后重新部署") from exc
        return
    if not looks_like_zip(path):
        raise RuntimeError(
            f"下载回来的不是 zip：{head_hint(path)}，文件 {path.stat().st_size/2**20:.1f} MB。"
            f"多半是网络被劫持或加速镜像返回了网页，已自动删掉缓存，请重试")
    try:
        with zipfile.ZipFile(path) as z:
            bad = z.testzip()
            if bad:
                raise RuntimeError(f"安装包压缩校验失败：{bad}")
            for name in z.namelist():
                p = Path(name)
                if p.is_absolute() or ".." in p.parts:
                    raise RuntimeError("安装包包含不安全路径")
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError(
            f"安装包解不开（可能不完整或被改写）：{head_hint(path)}，"
            f"文件 {path.stat().st_size/2**20:.1f} MB，请删掉后重新部署") from exc

def _extract(zip_path: Path, target: Path) -> Path:
    _set(pct=62, step="解压", msg="正在解压安装包")
    _check_archive(zip_path)
    # 解压目录也放在 platforms\.tmp 下，不往系统 %TEMP% 写
    tmp = platform_store.workbench_tmp(load_config(), "llama-extract")
    if str(zip_path).endswith(".tar.gz"):
        import tarfile
        with tarfile.open(zip_path) as tf:
            tf.extractall(tmp, filter="data")
    else:
        with zipfile.ZipFile(zip_path) as z:
            z.extractall(tmp)
    exe_name = "llama-server.exe" if IS_WINDOWS else "llama-server"
    found = list(tmp.rglob(exe_name))
    if not found:
        raise RuntimeError("安装包里没有找到 llama-server")
    src_dir = found[0].parent
    target.mkdir(parents=True, exist_ok=True)
    _set(pct=80, step="安装", msg=f"写入 {target}")
    for item in src_dir.iterdir():
        dst = target / item.name
        if item.is_dir():
            shutil.copytree(item, dst, dirs_exist_ok=True)
        else:
            shutil.copy2(item, dst)
    try:
        if IS_WINDOWS:
            import subprocess
            subprocess.run(["icacls", str(target / exe_name), "/grant", "*S-1-1-0:(RX)"],
                           capture_output=True, creationflags=CREATE_NO_WINDOW)
        else:
            (target / exe_name).chmod(0o755)
    except Exception:
        pass
    shutil.rmtree(tmp, ignore_errors=True)
    return target / exe_name


def _install_archive(archive: Path) -> dict:
    cfg = load_config()
    exe = _extract(archive, Path(cfg["llama_dir"]))
    cfg["llama_bin"] = str(exe)
    save_config({**cfg, "llama_bin": str(exe)})
    return {"ok": True, "path": str(exe), "tag": "本地安装包", "sha256": "", "asset": archive.name}


def request_cancel() -> bool:
    """取消正在进行的 llama.cpp 安装：下载会在下一个分片停下，已下部分保留。"""
    if not STATE.get("running"):
        return False
    STATE["cancel"] = True
    _set(step="取消中", msg="正在停止安装，已下载的部分会保留")
    return True


async def install_llama() -> dict:
    if STATE.get("running"):
        return {"ok": False, "msg": "安装已在进行中"}
    system = platform.system().lower()
    if system not in ("windows", "linux"):
        return {"ok": False, "msg": f"当前系统 {system} 暂不支持一键安装，请手动安装 llama.cpp"}
    _set(running=True, ok=None, pct=1, step="检测", msg="获取最新版本信息",
         error="", started_at=time.time(), finished_at=0, sha256="", bytes=0, cancel=False)
    local_error = ""
    archive = local_archive()
    if archive:
        _set(pct=3, step="本地包", msg=f"使用本地安装包 {archive.name}")
        try:
            result = await asyncio.to_thread(_install_archive, archive)
            _set(running=False, ok=True, pct=100, step="完成",
                 msg=f"安装完成：{result['path']}", finished_at=time.time())
            return result
        except Exception as exc:
            local_error = f"本地包安装失败：{exc}"
            _set(step="回退", msg=local_error)
    try:
        cfg = load_config()
        choice = resolve_build(str(cfg.get("llama_build") or "auto"))
        rel, asset = await _find_release(system, choice["build"])
        _set(pct=3, step="下载", msg=f"{rel.get('tag_name','')} {asset['name']}（{choice['build']}：{choice['reason']}）")
        cfg = load_config()
        # 安装包统一落在 platforms\.downloads\llama.cpp，下次可直接复用
        archive = platform_store.download_dir(cfg, "llama.cpp") / asset["name"]
        digest = await _download(asset["browser_download_url"], archive)
        exe = _extract(archive, Path(cfg["llama_dir"]))
        cfg["llama_bin"] = str(exe)
        save_config({**cfg, "llama_bin": str(exe)})
        _set(running=False, ok=True, pct=100, step="完成",
             msg=f"安装完成：{exe}", finished_at=time.time())
        return {"ok": True, "path": str(exe), "tag": rel.get("tag_name", ""),
                "sha256": digest, "asset": asset["name"], "build": choice["build"]}
    except Exception as e:
        if isinstance(e, DownloadCancelled):
            _set(running=False, ok=False, step="已取消", msg=str(e), error=str(e),
                 finished_at=time.time(), cancel=False)
            return {"ok": False, "cancelled": True, "msg": str(e)}
        detail = f"{local_error}；联网安装也失败：{e}" if local_error else str(e)
        _set(running=False, ok=False, step="失败", msg=f"安装失败：{detail}", error=detail,
             finished_at=time.time())
        return {"ok": False, "msg": detail}


def status() -> dict:
    cfg = load_config()
    exe = llama_executable(cfg)
    pkgs = {name: bool(importlib.util.find_spec(name)) for name in ("edge_tts", "mutagen", "httpx")}
    system = platform.system().lower()
    return {
        "platform": system,
        "supported": system in ("windows", "linux"),
        "llama": hardware.llama_info(),
        "models_dir": cfg["models_dir"],
        "models_dir_exists": Path(cfg["models_dir"]).exists(),
        "platforms_dir": cfg.get("platforms_dir", ""),
        "llama_dir": cfg["llama_dir"],
        "python_packages": pkgs,
        "deps_ok": all(pkgs.values()),
        "install": STATE,
        "github_proxy": cfg.get("github_proxy") or "auto",
        "llama_build": resolve_build(str(cfg.get("llama_build") or "auto")),
        "installed_backends": installed_backends(cfg["llama_dir"]),
        "installer_dir": str(INSTALLER_DIR),
        "offline_archive": str(local_archive() or ""),
    }


async def network_check() -> dict:
    """并行检查 GitHub 直连/加速与常用下载站，给一键部署选可用线路。"""
    targets: list[tuple[str, str, str]] = [("GitHub 直连", GITHUB_API, "")]
    prefixes = mirror_prefixes()
    if prefixes:
        for name, prefix in GITHUB_PROXIES:
            if prefix in prefixes:
                targets.append((name + " 加速", prefix + GITHUB_API, prefix))
        for prefix in prefixes:
            if all(prefix != p for _, p in GITHUB_PROXIES):
                targets.append(("自定义加速", prefix + GITHUB_API, prefix))
    else:
        targets.append(("GitHub 加速", "", ""))
    targets += [
        ("PyPI 清华镜像", "https://pypi.tuna.tsinghua.edu.cn/simple/", ""),
        ("Ollama 官网", "https://ollama.com/", ""),
        ("LM Studio 官网", "https://lmstudio.ai/", ""),
    ]

    async def probe(name: str, url: str, prefix: str) -> dict:
        if not url:
            return {"name": name, "ok": False, "ms": None,
                    "detail": "已关闭自动加速，可在输入框填写加速前缀"}
        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(9, connect=5), follow_redirects=True) as c:
                resp = await c.get(url, headers={"User-Agent": "workbench-installer"})
            ok = 200 <= resp.status_code < 400
            detail = f"HTTP {resp.status_code}"
        except Exception as exc:
            ok = False
            detail = type(exc).__name__
        return {"name": name, "ok": ok, "prefix": prefix,
                "ms": round((time.perf_counter() - started) * 1000), "detail": detail}

    results = await asyncio.gather(*(probe(*t) for t in targets))
    global BEST_PROXY
    usable = [r for r in results if r["ok"] and (r["name"].startswith("GitHub") or r.get("prefix"))]
    pypi = next((r for r in results if r["name"] == "PyPI 清华镜像"), None)
    mirrors = [r for r in usable if r.get("prefix")]
    BEST_PROXY = (min(mirrors, key=lambda r: r["ms"] or 999999).get("prefix") or "") if mirrors else ""
    if usable:
        best = min(usable, key=lambda r: r["ms"] or 999999)
        msg = f"可用线路：{best['name']}（{best['ms']}ms）"
    else:
        msg = "GitHub 直连和加速都不可用，请在部署页填写自己的加速地址，或稍后再试"
    if pypi and not pypi["ok"]:
        msg += "；PyPI 镜像也不可用，vLLM 安装会失败"
    return {"ok": bool(usable), "msg": msg, "results": results,
            "github_proxy": load_config().get("github_proxy") or "auto"}

