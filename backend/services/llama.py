"""llama.cpp 服务进程管理与模型下载。"""
from __future__ import annotations

import asyncio
import ctypes
import os
import re
import signal
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx

from ..config import CREATE_NO_WINDOW, IS_WINDOWS, LOG_DIR, load_config, llama_executable, model_file_path, model_row_path
from ..db import execute, fetch_one
from . import downloader, upstream

LLAMA_LOG = LOG_DIR / "llama.log"
_ACTIVE_STATES = {"queued", "probing", "running", "verifying"}
_dl_synced: dict[str, float] = {}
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


# ---------------------------------------------------------------- 进程归属
# T17 F04：llama-server 是 `Popen` 起的独立进程，父进程（uvicorn）被强杀、OOM、
# 升级中被 kill 时它不会跟着走，会继续占着显存与端口；重启后状态里被当成
# `external`（pid=None），“停止模型”按不动它，再加载还会在备用端口起第二份权重。
# 处理办法（不改任何 API）：
#   Windows：把子进程放进 KILL_ON_JOB_CLOSE 的 Job Object，父进程句柄消失时
#            系统连带杀掉 Job 内进程；
#   POSIX  ：子进程独立会话（start_new_session），Linux 上再设
#            PR_SET_PDEATHSIG=SIGKILL，父进程死掉内核直接发信号。
_JOB_HANDLES: dict[int, Any] = {}
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_PR_SET_PDEATHSIG = 1


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_ulonglong),
        ("WriteOperationCount", ctypes.c_ulonglong),
        ("OtherOperationCount", ctypes.c_ulonglong),
        ("ReadTransferCount", ctypes.c_ulonglong),
        ("WriteTransferCount", ctypes.c_ulonglong),
        ("OtherTransferCount", ctypes.c_ulonglong),
    ]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _windows_attach_kill_on_close(proc: subprocess.Popen) -> Any | None:
    """把子进程放进“最后一个句柄关闭就杀进程”的 Job Object。

    返回 Job 句柄（调用方必须持有，句柄关闭即触发清理）；失败返回 None，
    此时行为退化为旧实现，但会在 llama.log 里留一行可诊断信息。
    """
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        kernel32.SetInformationJobObject.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(
                ctypes.c_void_p(job), _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(info), ctypes.sizeof(info)):
            kernel32.CloseHandle(ctypes.c_void_p(job))
            return None
        handle = ctypes.c_void_p(int(getattr(proc, "_handle", 0) or 0))
        if not handle.value or not kernel32.AssignProcessToJobObject(
                ctypes.c_void_p(job), handle):
            kernel32.CloseHandle(ctypes.c_void_p(job))
            return None
        return job
    except Exception:
        return None


def _linux_pdeathsig() -> None:
    """子进程里设置 PR_SET_PDEATHSIG：父进程一死，内核给本进程发 SIGKILL。"""
    try:
        import ctypes as _ct

        libc = _ct.CDLL("libc.so.6", use_errno=True)
        libc.prctl(_PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0)
    except Exception:
        pass


def _spawn_llama(cmd: list[str], cwd: str, out: Any) -> subprocess.Popen:
    """启动 llama-server，并保证父进程被强杀时它不会变成孤儿进程。"""
    kwargs: dict[str, Any] = {
        "cwd": cwd, "stdout": out, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL,
    }
    if IS_WINDOWS:
        proc = subprocess.Popen(cmd, creationflags=CREATE_NO_WINDOW, **kwargs)
        job = _windows_attach_kill_on_close(proc)
        if job:
            _JOB_HANDLES[proc.pid] = job
        else:
            try:
                out.write(f"[t17] 警告：pid={proc.pid} 未能加入 Job Object，"
                          f"父进程被强杀时该进程可能残留\n".encode())
            except Exception:
                pass
        return proc
    proc = subprocess.Popen(cmd, start_new_session=True, preexec_fn=_linux_pdeathsig, **kwargs)
    return proc


def _release_job(pid: int | None) -> None:
    """关掉持有的 Job 句柄；KILL_ON_JOB_CLOSE 语义下这会顺手清掉残留子进程。"""
    if not pid:
        return
    handle = _JOB_HANDLES.pop(int(pid), None)
    if not handle:
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle(ctypes.c_void_p(handle))
    except Exception:
        pass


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
        # T17 F04：先按进程树杀掉，再关掉 Job 句柄（句柄关闭会兜底清理残留子进程）
        _release_job(proc.pid)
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
        path = model_row_path(cfg, row)
        expected = int(row["total_bytes"] or 0)
        if not path.exists():
            if (row.get("source_kind") or "") == "import":
                return False, f"导入的文件找不到了：{path}（原盘没挂上或路径变了）"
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
        attempt = await self._plan_layers_for_start(cfg, path)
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

    async def _plan_layers_for_start(self, cfg: dict, path: Path) -> dict[str, Any]:
        """按设备账本算能放几层，再按显卡调度策略决定要不要降档。"""
        base = self._plan_layers(cfg, path)
        try:
            from . import gpu_policy

            mode = await gpu_policy.current_mode()
            # 降档只发生在「创作真的在占卡」时；否则原始规划已经按账本算过了
            if mode == "chat" or not gpu_policy.creation_busy():
                return base
            plan = base.get("plan") or {}
            need = int(plan.get("need_gpu_mb") or plan.get("kv_mb") or 0)
            free = int(gpu_policy.free_vram_mb(str(cfg.get("gpu_device") or "")).get("mb") or 0)
            hint = await gpu_policy.chat_layer_hint(int(base.get("ngl") or 0),
                                                   need_mb=need, free_mb=free)
        except Exception:
            return base
        if hint.get("verdict") == "grant":
            return base
        lowered = int(hint.get("ngl") or 0)
        if lowered >= int(base.get("ngl") or 0):
            return base
        merged = dict(base)
        merged["ngl"] = lowered
        merged["reason"] = "；".join(x for x in (base.get("reason"), hint.get("reason")) if x)
        return merged

    def _plan_layers(self, cfg: dict, path: Path) -> dict[str, Any]:
        """原始层数规划：只看显存账本，不看调度策略。"""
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
            self.proc = _spawn_llama(cmd, str(Path(exe).parent), self._out)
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
        path = model_row_path(cfg, row)
        if not path.exists():
            if (row.get("source_kind") or "") == "import":
                return False, f"导入的文件找不到了：{path}（原盘没挂上或路径变了）"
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
def _find_dl_task(key: str) -> dict[str, Any] | None:
    """下载器里最新一条属于这个模型的任务。"""
    for task in downloader.list_tasks().get("tasks") or []:
        if (task.get("source") or {}).get("model_key") == key:
            return task
    return None


def _task_state(task: dict[str, Any]) -> str:
    state = str(task.get("state") or "queued")
    return "running" if state in ("queued", "probing", "running", "verifying") else state


def download_active(key: str) -> bool:
    """该模型是否真的有下载任务在跑（下载器任务表）。"""
    task = _find_dl_task(key)
    return bool(task and _task_state(task) == "running")


async def download_model(key: str, url: str | None = None) -> dict[str, Any]:
    cfg = load_config()
    row = await fetch_one("SELECT * FROM models WHERE key=?", (key,))
    if not row:
        return {"ok": False, "msg": "未知模型"}
    from ..db import model_url
    url = url or model_url(row["repo"] or "", row["filename"])
    target = model_file_path(cfg, row["filename"])
    target.parent.mkdir(parents=True, exist_ok=True)
    task = _find_dl_task(key)
    if task:
        state = _task_state(task)
        if state == "running":
            return {"ok": False, "msg": "该模型正在下载中，请等进度跑完；重复点击不会重新开始"}
        if state == "paused":
            downloader.resume(task["id"])
            return {"ok": True, "msg": "已继续上次的下载", "id": task["id"], "task_id": task["id"]}

    # 老版本单流下载留下的 .part 不再继续用；新下载器按 Range 分段重下，
    # 两者格式不同，留着只会白占磁盘。
    legacy = target.with_suffix(target.suffix + ".part")
    legacy.unlink(missing_ok=True)

    source: dict[str, Any] = {"model_key": key}
    if row["repo"]:
        kind = str(row.get("source_kind") or "modelscope").lower()
        if kind == "huggingface":
            source.update(kind="huggingface", repo=row["repo"], file=row["filename"], revision="main")
        else:
            source.update(kind="modelscope", repo=row["repo"], file=row["filename"], revision="master")
    else:
        source.update(kind="https", url=url)

    download_id = await execute(
        "INSERT INTO downloads(model_key,url,status,bytes,total,started_at) VALUES(?,?,?,?,?,?)",
        (key, url, "running", 0, row["total_bytes"], time.time()))
    try:
        task = downloader.create(source, str(target), name=row["label"] or key)
    except Exception as exc:  # noqa: BLE001
        await execute("UPDATE downloads SET status='error', error=?, finished_at=? WHERE id=?",
                      (f"无法创建下载任务：{exc}"[:300], time.time(), download_id))
        return {"ok": False, "msg": f"无法创建下载任务：{exc}"}
    st = downloader.get(task["id"]) or task
    await execute("UPDATE downloads SET total=? WHERE id=? AND total=0",
                  (int(st.get("total") or 0), download_id))
    return {"ok": True, "msg": "已加入下载队列", "id": download_id, "task_id": task["id"]}


async def cancel_download(key: str) -> dict[str, Any]:
    """取消 GGUF 下载；已下载分段会被下载器清掉，下次重新下。"""
    task = _find_dl_task(key)
    if not task or _task_state(task) not in ("running", "paused"):
        return {"ok": False, "msg": "这个模型没有正在进行的下载任务"}
    downloader.cancel(task["id"])
    await execute(
        "UPDATE downloads SET status='interrupted', error=?, finished_at=? "
        "WHERE id=(SELECT id FROM downloads WHERE model_key=? ORDER BY id DESC LIMIT 1)",
        ("用户已取消下载", time.time(), key))
    return {"ok": True, "msg": "已取消下载"}


def _sync_download_row(key: str, task: dict[str, Any]) -> None:
    """把下载器状态低频写回 downloads 表，供列表页/重启后仍能看到最近状态。"""
    now = time.time()
    last = _dl_synced.get(key) or 0
    if now - last < 1.5:
        return
    _dl_synced[key] = now
    state = _task_state(task)
    db_state = {"running": "running", "paused": "interrupted", "done": "done",
                "error": "error", "canceled": "interrupted"}.get(state, state)
    try:
        asyncio.create_task(execute(
            "UPDATE downloads SET status=?, bytes=?, total=?, error=?, finished_at=? "
            "WHERE id=(SELECT id FROM downloads WHERE model_key=? ORDER BY id DESC LIMIT 1)",
            (db_state, int(task.get("done") or 0), int(task.get("total") or 0),
             str(task.get("error") or ""), now if state in ("done", "error", "canceled") else None, key)))
    except RuntimeError:
        pass


async def download_progress(key: str) -> dict[str, Any]:
    cfg = load_config()
    row = await fetch_one("SELECT * FROM models WHERE key=?", (key,))
    if not row:
        return {}
    path = model_row_path(cfg, row)
    task = _find_dl_task(key)
    if task:
        _sync_download_row(key, task)
        total = int(task.get("total") or 0) or int(row["total_bytes"] or 0)
        done = int(task.get("done") or 0)
        state = _task_state(task)
        return {
            "bytes": done, "total": total,
            "pct": min(100, round(done * 100 / total, 1)) if total else (100 if state == "done" else 0),
            "status": state,
            "speed": float(task.get("speed") or 0),
            "eta": task.get("eta"),
            "connections": int(task.get("connections") or 0),
            "error": str(task.get("error") or ""),
            "exists": state == "done" and path.exists(),
            "task_id": task.get("id"),
        }
    part = path.with_suffix(path.suffix + ".part")
    if part.exists():
        size = part.stat().st_size        # 老版本留下的 .part：允许继续显示
    elif path.exists():
        size = path.stat().st_size
    else:
        size = 0
    expected = int(row["total_bytes"] or 0)
    last = await fetch_one("SELECT * FROM downloads WHERE model_key=? ORDER BY id DESC LIMIT 1", (key,))
    total = expected or int((last or {}).get("total") or 0)
    if last and last["status"] == "running":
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
