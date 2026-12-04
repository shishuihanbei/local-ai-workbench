"""llama.cpp 服务进程管理与模型下载。"""
from __future__ import annotations

import asyncio
import os
import re
import signal
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx

from ..config import CREATE_NO_WINDOW, IS_WINDOWS, LOG_DIR, load_config, llama_executable, model_file_path
from ..db import execute, fetch_one
from . import upstream

LLAMA_LOG = LOG_DIR / "llama.log"
_dl_tasks: dict[str, asyncio.Task] = {}
_PORT_FALLBACKS = (8080, 8081, 8082, 8083, 18080, 18081)


def _port_bindable(host: str, port: int) -> bool:
    """真正试绑一次。Windows 上只看“端口没开放”不够：
    Hyper-V/WSL 可能把 8080 整段保留，TCP 探测看起来是关闭的，进程一 bind 就被系统拒绝。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind((host, int(port)))
        return True
    except OSError:
        return False
    finally:
        s.close()


def _choose_port(preferred: int) -> int | None:
    seen: set[int] = set()
    for port in (int(preferred), *_PORT_FALLBACKS):
        if port in seen or not 0 < port < 65536:
            continue
        seen.add(port)
        if _port_bindable("127.0.0.1", port):
            return port
    return None


def _layer_candidates(ngl: int) -> list[int]:
    """层数降档序列：全量 → 一半 → 纯 CPU，去重且单调不增。

    显存是"预算"不是"容量"，实测可能仍 OOM；宁可自动降档，也不要一次失败就放弃。
    """
    ngl = max(int(ngl), 0)
    seq: list[int] = []
    for value in (ngl, ngl // 2, 0):
        if value not in seq:
            seq.append(value)
    return seq


def _reserve_need(plan: dict[str, Any], layers: int) -> int:
    """按「真正装载的层数」算该登记多少显存。

    计划层数与实际层数可能不同（显存不足会降档），按计划值登记会把账本记多；
    真落到 0 层（纯 CPU）时一点都不该占，返回 0。
    """
    layers = max(int(layers or 0), 0)
    if layers <= 0:
        return 0
    per_layer = int(plan.get("per_layer_mb") or 0)
    if not per_layer:
        return int(plan.get("need_gpu_mb") or 0)
    kv = int(plan.get("kv_mb") or 0)
    runtime = int(plan.get("runtime_mb") or 0)
    return layers * per_layer + kv + runtime


# 运行时在日志里明确说 GPU 不可用、层数被忽略：此时实际跑在 CPU 上
_GPU_UNAVAILABLE_RE = re.compile(
    r"no usable GPU found|compiled without GPU support|gpu-layers option will be ignored",
    re.IGNORECASE,
)
# 运行时日志里能确认到的真实后端正向线索；拿不准就留 unknown，不按 DXGI 能力替后端猜
_RUNTIME_BACKEND_PATTERNS: tuple[tuple[str, "re.Pattern[str]"], ...] = (
    ("cuda", re.compile(r"\bCUDA\d?:|ggml_cuda|found \d+ CUDA device", re.IGNORECASE)),
    ("vulkan", re.compile(r"Vulkan0?:|vulkan device|vkEnumeratePhysicalDevices", re.IGNORECASE)),
    ("sycl", re.compile(r"\bSYCL\b", re.IGNORECASE)),
)


def runtime_backend(lines: list[str]) -> dict[str, str]:
    """从本轮启动日志判定运行时实际后端。

    只认运行时自己写进日志的证据：明确报「无可用 GPU / 未编 GPU 支持 / 层数被忽略」
    才判 cpu；出现某后端初始化线索才标对应后端；都没有就 unknown。
    注意：DXGI 探测到支持某后端 ≠ 运行时真能用，不能反过来推。
    """
    tail: list[str] = []
    for line in reversed(lines):
        if line.strip().startswith("==="):
            break
        tail.append(line)
    tail.reverse()
    text = "\n".join(tail)
    if _GPU_UNAVAILABLE_RE.search(text):
        return {"backend": "cpu",
                "note": "运行时未识别到可用 GPU，已退回纯 CPU（层数参数被忽略）"}
    for name, pattern in _RUNTIME_BACKEND_PATTERNS:
        if pattern.search(text):
            return {"backend": name, "note": ""}
    return {"backend": "unknown", "note": ""}


# 运行时设备枚举：llama.cpp 启动时会把「找到几块、分别叫什么」写进日志。
# 这是唯一不靠猜的设备证据；它没说就返回空，界面写「未枚举到」。
_DEVICE_LINE_RE = re.compile(
    r"ggml_(vulkan|cuda|sycl|metal)\s*:\s*(?:Device\s*)?(\d+)\s*[=:]\s*(.+)$",
    re.IGNORECASE)
_DEVICE_FOUND_RE = re.compile(
    r"ggml_(vulkan|cuda|sycl|metal)\s*:\s*found\s+(\d+)\s+\w+\s+devices?",
    re.IGNORECASE)


def runtime_devices(lines: list[str]) -> dict[str, Any]:
    """从启动日志里读出运行时实际枚举到的设备。没有证据就返回空，不按 DXGI 补。"""
    tail: list[str] = []
    for line in reversed(lines):
        if line.strip().startswith("==="):
            break
        tail.append(line)
    tail.reverse()
    backend = ""
    devices: list[dict[str, Any]] = []
    for raw in tail:
        line = raw.strip()
        m = _DEVICE_FOUND_RE.search(line)
        if m:
            backend = backend or m.group(1).lower()
            continue
        m = _DEVICE_LINE_RE.search(line)
        if not m:
            continue
        backend = backend or m.group(1).lower()
        name = m.group(3).strip()
        uma = bool(re.search(r"uma\s*:\s*1", name, re.IGNORECASE))
        # 去掉名字后面的能力字段，只留人类可读部分
        name = re.split(r"\s*\|", name, maxsplit=1)[0].strip(" -")
        devices.append({"backend": m.group(1).lower(), "index": int(m.group(2)),
                        "name": name, "uma": uma})
    return {"backend": backend, "devices": devices}


class LlamaServer:
    def __init__(self) -> None:
        self.proc: subprocess.Popen | None = None
        self.model_key: str = ""
        self.started_at: float = 0.0
        self.error: str = ""
        self._out = None

    # ------------------------------------------------------------ 状态
    def running(self) -> bool:
        return bool(self.proc and self.proc.poll() is None)

    async def status(self, probe_external: bool = True) -> dict[str, Any]:
        cfg = load_config()
        port = int(cfg.get("upstream_port") or 8080)
        healthy = False
        served: list[str] = []
        try:
            from . import platforms
            if probe_external and not await asyncio.to_thread(
                    platforms._port_open, f"http://127.0.0.1:{port}"):
                raise ConnectionError("端口未开放")
            if probe_external:
                async with httpx.AsyncClient(timeout=0.8) as c:
                    r = await c.get(f"http://127.0.0.1:{port}/v1/models",
                                    headers=upstream.auth_header(cfg.get("upstream_key")))
                    healthy = r.status_code == 200
                    if healthy:
                        served = [m.get("id", "") for m in r.json().get("data", [])]
        except Exception:
            healthy = False
        own = self.running()
        # 进程已经不在、却还挂着这条模型的预留：说明进程被外部杀掉了（任务管理器、崩溃）。
        # 账本不能一直记着一笔没人用的显存，这里顺手清掉，界面下次刷新就归零。
        if not own and self.model_key:
            try:
                from . import gpu_memory
                gpu_memory.release(self.model_key)
            except Exception:
                pass
        # 兼容外部（旧面板/手工）启动的 llama-server
        external = bool(healthy and not own)
        model_name = self.model_key
        if external and served:
            model_name = served[0]
        if own:
            tail = llama_log_tail(200)
            runtime = runtime_backend(tail)
            seen = runtime_devices(tail)
        else:
            runtime = {"backend": "external" if external else "unknown", "note": ""}
            seen = {"backend": "", "devices": []}
        resv = None
        if own and self.model_key:
            try:
                from . import gpu_memory
                resv = gpu_memory.reservations().get(self.model_key)
            except Exception:
                resv = None
        return {
            "running": own or healthy,
            "external": external,
            "pid": self.proc.pid if own else None,
            "model": model_name,
            "uptime": round(time.time() - self.started_at, 1) if self.started_at else 0,
            "healthy": healthy,
            "served": served,
            "port": port,
            "error": self.error,
            "backend": runtime["backend"],
            "backend_note": runtime["note"],
            "devices": seen.get("devices") or [],
            "reservation": resv,
        }

    # ------------------------------------------------------------ 启停
    async def stop(self) -> None:
        owner = self.model_key
        if owner:
            try:
                from . import gpu_memory
                gpu_memory.release(owner)
            except Exception:
                pass  # 预留账本清不掉不影响进程停止
        if not self.proc:
            return
        proc = self.proc
        try:
            if IS_WINDOWS:
                subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                               capture_output=True, creationflags=CREATE_NO_WINDOW)
            else:
                proc.send_signal(signal.SIGTERM)
                for _ in range(20):
                    if proc.poll() is not None:
                        break
                    await asyncio.sleep(0.3)
                if proc.poll() is None:
                    proc.kill()
        except Exception:
            pass
        self.proc = None
        self.model_key = ""
        self.started_at = 0.0

    async def start(self, key: str) -> tuple[bool, str]:
        cfg = load_config()
        row = await fetch_one("SELECT * FROM models WHERE key=?", (key,))
        if not row:
            return False, "未知模型"
        if not int(row.get("installable", 1)):
            return False, "这个模型需要 Transformers / vLLM 等独立引擎，不能交给 llama.cpp 加载"
        path = model_file_path(cfg, row["filename"])
        expected = int(row["total_bytes"] or 0)
        if not path.exists():
            return False, "模型文件不存在，请先下载"
        if path.suffix.lower() != ".gguf":
            return False, "llama.cpp 只能加载 .gguf 模型，请在模型页下载 GGUF 版本"
        size = path.stat().st_size
        if expected and size + 1024 < expected:
            return False, f"模型未下载完整（{size/2**30:.2f}/{expected/2**30:.2f} GB）"
        exe = llama_executable(cfg)
        if not exe:
            return False, "本机未安装 llama.cpp：请到控制台「部署」页安装后再加载 GGUF；也可以改用 Ollama 拉取同一模型"

        if not self.running():
            preferred = int(cfg.get("upstream_port") or 8080)
            try:
                async with httpx.AsyncClient(timeout=2) as c:
                    r = await c.get(f"http://127.0.0.1:{preferred}/v1/models",
                                    headers=upstream.auth_header(cfg.get("upstream_key")))
                    if r.status_code == 200:
                        return False, "该端口已被另一个 llama-server 占用（可能是旧面板），请先停止它再加载"
            except Exception:
                pass

        await self.stop()
        preferred = int(cfg.get("upstream_port") or 8080)
        port = await asyncio.to_thread(_choose_port, preferred)
        if not port:
            return False, f"{preferred} 和备用端口都被占用或被系统保留，请换一个 upstream_port 再启动"
        if port != preferred:
            cfg["upstream_port"] = port
        port_note = f"（端口 {preferred} 不可用，已改用 {port}）" if port != preferred else ""
        attempt = self._plan_layers(cfg, path)
        ngl = attempt["ngl"]
        notes: list[str] = []
        if attempt.get("reason"):
            notes.append(attempt["reason"])

        last_error = ""
        for idx, layers in enumerate(_layer_candidates(ngl)):
            ok, msg = await self._launch(str(exe), path, port, int(cfg.get("ctx") or 8192),
                                        int(cfg.get("threads") or 6), layers, str(cfg.get("upstream_key") or ""))
            if ok:
                self.model_key = key
                cfg["model"] = key
                cfg["local_enabled"] = True
                from ..config import save_config
                save_config(cfg)
                plan = attempt.get("plan") or {}
                dev_id = str(plan.get("device_id") or "")
                need = _reserve_need(plan, layers)
                # 进程活着不代表真用上了 GPU：运行时日志自陈 CPU 时，这份显存其实没被占
                if need and (runtime_backend(llama_log_tail(200)) or {}).get("backend") == "cpu":
                    need = 0
                    notes.append("运行时未识别到可用 GPU，未登记显存预留")
                if dev_id and need > 0:
                    try:
                        from . import gpu_memory
                        gpu_memory.reserve(key, dev_id, need,
                                           note=f"{layers} 层 · {plan.get('backend') or ''}")
                    except Exception:
                        pass  # 预留失败不影响已起来的服务
                if layers != ngl:
                    notes.append(f"显存不足，已从 {ngl} 层降到 {layers} 层")
                suffix = f"；{'；'.join(notes)}" if notes else ""
                return True, f"已加载 {row['label']}{port_note}{suffix}"
            last_error = msg
            if layers == 0:
                break
            notes.append(f"{layers} 层启动失败，自动降档重试")

        self.error = last_error
        return False, last_error

    def _plan_layers(self, cfg: dict, path: Path) -> dict[str, Any]:
        """按设备账本算能放几层。算不出来就退回配置里的 gpu_layers（老行为）。"""
        explicit = int(cfg.get("gpu_layers") or 0)
        policy = str(cfg.get("gpu_policy") or "auto")
        if policy == "cpu":
            return {"ngl": 0, "reason": "已指定 CPU 模式" if explicit else ""}
        try:
            from . import gpu_memory, hardware, inference_devices
            prof = hardware.profile()
            devices = list((inference_devices.scan(prof) or {}).get("devices") or [])
            if not devices:
                return {"ngl": explicit, "reason": "未检测到可用 GPU" if not explicit else ""}
            plan = gpu_memory.plan(devices, path, int(cfg.get("ctx") or 8192), policy=policy,
                                   preferred=str(cfg.get("gpu_device") or ""),
                                   ram_free_mb=int(float(prof.get("ram_free_gb") or 0) * 1024))
            ngl = int(plan.get("ngl") or 0)
            if explicit:
                ngl = explicit
            return {"ngl": ngl, "plan": plan,
                    "reason": f"计划 {ngl} 层（{plan.get('backend') or 'cpu'}）：{plan.get('reason') or ''}".strip()}
        except Exception as exc:
            return {"ngl": explicit, "reason": f"层数规划失败，用配置值：{str(exc)[:80]}"}

    async def _launch(self, exe: str, path: Path, port: int, ctx: int, threads: int,
                      ngl: int, api_key: str) -> tuple[bool, str]:
        cmd = [
            exe, "-m", str(path),
            "--host", "127.0.0.1", "--port", str(port),
            "-c", str(ctx),
            "-t", str(threads),
            "-ngl", str(max(int(ngl), 0)),
            "--api-key", api_key,
        ]
        LLAMA_LOG.parent.mkdir(parents=True, exist_ok=True)
        self._out = open(LLAMA_LOG, "ab", buffering=0)
        self._out.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} start port={port} ngl={ngl} ===\n".encode())
        self._out.write((" ".join(cmd) + "\n").encode("utf-8", "ignore"))
        try:
            self.proc = subprocess.Popen(
                cmd, cwd=str(Path(exe).parent), stdout=self._out, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW,
            )
        except Exception as e:
            self.error = str(e)
            return False, f"启动失败：{e}"

        self.started_at = time.time()
        self.error = ""
        try:
            await execute(
                "INSERT INTO audit_logs(ts,username,action,target,detail,status) VALUES(?,?,?,?,?,?)",
                (time.time(), "system", "model.load", path.name, f"pid={self.proc.pid} ngl={ngl}", "ok"))
        except Exception:
            pass  # 审计写失败不能连累模型启动

        # 等待端口就绪（最多 90 秒）
        deadline = time.time() + 90
        while time.time() < deadline:
            if self.proc.poll() is not None:
                code = self.proc.poll()
                try:
                    tail = "；".join(
                        line.strip() for line in llama_log_tail(40)
                        if line.strip() and not line.strip().startswith("===")
                    )[-700:]
                except Exception:
                    tail = ""
                self.error = tail or f"llama-server 退出码 {code}"
                detail = f"：{tail}" if tail else "，日志里没有更多信息"
                return False, f"进程已退出（exit {code}）{detail}"
            try:
                async with httpx.AsyncClient(timeout=2) as c:
                    r = await c.get(f"http://127.0.0.1:{port}/health")
                    if r.status_code == 200:
                        return True, ""
            except Exception:
                pass
            await asyncio.sleep(1.5)
        # 90 秒还没响应：进程还在就算"仍在加载"（慢盘+大模型可能超时），进程死了才算失败
        if self.proc.poll() is not None:
            code = self.proc.poll()
            self.error = f"llama-server 退出码 {code}"
            return False, f"进程已退出（exit {code}），90 秒内没起来，日志里没有更多信息"
        self.error = "启动 90 秒仍未响应，进程还在加载"
        return True, ""

    async def restore(self) -> tuple[bool, str]:
        """启动时恢复上次使用的本地模型（不阻塞服务就绪）。"""
        cfg = load_config()
        key = str(cfg.get("model") or "").strip()
        if not key or not bool(cfg.get("local_enabled", True)):
            return False, ""
        row = await fetch_one("SELECT * FROM models WHERE key=?", (key,))
        if not row or not int(row.get("installable", 1)):
            return False, "上次使用的模型不在可加载清单中"
        path = model_file_path(cfg, row["filename"])
        if not path.exists():
            return False, "上次使用的模型文件不存在"
        expected = int(row["total_bytes"] or 0)
        if expected and path.stat().st_size + 1024 < expected:
            return False, "上次使用的模型未下载完整"
        status = await self.status()
        if status.get("healthy") and status.get("model") in (key, row.get("alias") or ""):
            return True, "模型服务已在运行"
        if status.get("healthy"):
            return False, "端口已被另一个模型服务占用，未自动切换"
        return await self.start(key)

    async def switch_to_model_name(self, name: str) -> tuple[bool, str]:
        """外部请求带来模型名（OpenAI 兼容调用），必要时切换。"""
        if not name:
            return True, ""
        row = await fetch_one("SELECT key FROM models WHERE key=? OR label=? OR filename LIKE ?",
                              (name, name, f"%{name}%"))
        if not row:
            return True, ""
        if self.model_key == row["key"]:
            return True, ""
        return await self.start(row["key"])


server = LlamaServer()


# ---------------------------------------------------------------- 下载
def download_active(key: str) -> bool:
    """该模型是否真的有下载任务在跑（进程内任务表，重启即失效）。"""
    task = _dl_tasks.get(key)
    return bool(task and not task.done())


async def download_model(key: str, url: str | None = None) -> dict[str, Any]:
    cfg = load_config()
    row = await fetch_one("SELECT * FROM models WHERE key=?", (key,))
    if not row:
        return {"ok": False, "msg": "未知模型"}
    from ..db import model_url
    url = url or model_url(row["repo"] or "", row["filename"])
    target = model_file_path(cfg, row["filename"])
    target.parent.mkdir(parents=True, exist_ok=True)
    if download_active(key):
        return {"ok": False, "msg": "该模型正在下载中，请等进度跑完；重复点击不会重新开始"}

    download_id = await execute(
        "INSERT INTO downloads(model_key,url,status,bytes,total,started_at) VALUES(?,?,?,?,?,?)",
        (key, url, "running", 0, row["total_bytes"], time.time()))

    async def _run() -> None:
        part = target.with_suffix(target.suffix + ".part")
        have = part.stat().st_size if part.exists() else 0
        headers = {"Range": f"bytes={have}-"} if have else {}
        try:
            async with httpx.AsyncClient(timeout=None, follow_redirects=True) as c:
                async with c.stream("GET", url, headers=headers) as r:
                    if r.status_code not in (200, 206):
                        raise RuntimeError(f"HTTP {r.status_code}")
                    total = int(r.headers.get("content-length") or 0) + (have if r.status_code == 206 else 0)
                    if r.status_code == 200:
                        have = 0
                    # 206 是续传，追加写；200 是服务器不支持 Range，必须截断重写，
                    # 否则旧 .part 的残留会被拼到新文件开头，得到一个必然损坏的超大文件。
                    mode = "ab" if have else "wb"
                    with open(part, mode) as f:
                        last = 0.0
                        async for chunk in r.aiter_bytes(1024 * 256):
                            f.write(chunk)
                            have += len(chunk)
                            if time.time() - last > 1.2:
                                last = time.time()
                                await execute("UPDATE downloads SET bytes=?, total=? WHERE id=?",
                                              (have, total, download_id))
            part.replace(target)
            await execute("UPDATE downloads SET status='done', bytes=?, total=?, finished_at=? WHERE id=?",
                          (have, have, time.time(), download_id))
        except asyncio.CancelledError:
            # 用户主动取消：保留 .part，下次点“继续下载”会用 Range 续传。
            await execute("UPDATE downloads SET status='interrupted', bytes=?, error=?, finished_at=? WHERE id=?",
                          (have, "用户已取消下载", time.time(), download_id))
            raise
        except Exception as e:
            await execute("UPDATE downloads SET status='error', error=?, finished_at=? WHERE id=?",
                          (str(e)[:300], time.time(), download_id))
        finally:
            _dl_tasks.pop(key, None)

    _dl_tasks[key] = asyncio.create_task(_run())
    return {"ok": True, "msg": "已加入下载队列", "id": download_id}


async def cancel_download(key: str) -> dict[str, Any]:
    """取消正在跑的 GGUF 下载；已下载的分片保留，方便下次续传。"""
    task = _dl_tasks.get(key)
    if not task or task.done():
        return {"ok": False, "msg": "这个模型没有正在进行的下载任务"}
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    _dl_tasks.pop(key, None)
    return {"ok": True, "msg": "已取消下载，已下载的分片保留，可随时继续"}


async def download_progress(key: str) -> dict[str, Any]:
    cfg = load_config()
    row = await fetch_one("SELECT * FROM models WHERE key=?", (key,))
    if not row:
        return {}
    path = model_file_path(cfg, row["filename"])
    part = path.with_suffix(path.suffix + ".part")
    if part.exists():
        size = part.stat().st_size        # 进行中/中断：以 .part 为准
    elif path.exists():
        size = path.stat().st_size
    else:
        size = 0
    expected = int(row["total_bytes"] or 0)
    last = await fetch_one("SELECT * FROM downloads WHERE model_key=? ORDER BY id DESC LIMIT 1", (key,))
    active = download_active(key)
    total = expected or int((last or {}).get("total") or 0)
    if active:
        state = "running"
    elif last and last["status"] == "running":
        state = "interrupted"      # 进程重启/任务退出，记录仍停在 running，可点「继续下载」
    elif last:
        state = last["status"]
    else:
        state = "done" if path.exists() else "none"
    return {
        "bytes": size, "total": total,
        "pct": min(100, round(size * 100 / total, 1)) if total else (100 if path.exists() else 0),
        "status": state,
        "speed": 0, "error": (last or {}).get("error") or "",
        "exists": path.exists() and not part.exists(),
    }


def llama_log_tail(lines: int = 120) -> list[str]:
    if not LLAMA_LOG.exists():
        return []
    data = LLAMA_LOG.read_bytes()
    text = data.decode("utf-8", "replace")
    return text.splitlines()[-lines:]
