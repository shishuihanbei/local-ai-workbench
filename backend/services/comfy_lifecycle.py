"""ComfyUI 按需启停（P14 第 4 条）。

P14 第 4 条的原话是「未打开创作中心或用户未启用时，不下载/启动 ComfyUI 与视觉模型」。
反过来说：**启用之后也不要一直挂着**——老机器上 ComfyUI 常驻要吃内存、占显卡，用户
不画图的时候没必要留着。

这里把引擎当成一个受管进程：

- 没装就不启动、不下载；创作中心关着一律拒绝（不是「悄悄启动」，是把原因说清楚）。
- 用户点生成/准备时**按需启动**：装好了但没在跑，自动拉起来，省得用户自己去敲命令。
- 空闲自动收工：只停「我们自己拉起来的」进程，用户手动起的 ComfyUI 不动；空闲阈值
  可配置（`media.comfy_auto_stop_minutes`，默认 30 分钟，0 表示不自动停）。
- 关掉创作中心就立刻停掉我们起的引擎，符合「关着不占资源」。
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

from ..config import DATA_DIR, load_config
from ..db import get_setting, set_setting
from . import comfy_adapter, media_center

PORT = 8188
BASE = f"http://127.0.0.1:{PORT}"
AUTO_STOP_KEY = "media.comfy_auto_stop_minutes"
AUTO_STOP_DEFAULT = 30
START_TIMEOUT_S = 45
_IDLE_KEY = "media.comfy_last_used"


class LifecycleError(RuntimeError):
    pass


def comfy_dir() -> Path:
    cfg = load_config()
    root = str(cfg.get("platforms_dir") or "").strip()
    if not root:
        return DATA_DIR / "platforms" / "comfyui"
    return Path(root) / "comfyui"


def installed() -> bool:
    return (comfy_dir() / "main.py").exists()


def _state_path() -> Path:
    return DATA_DIR / "comfy" / "state.json"


def _read_state() -> dict[str, Any]:
    try:
        return json.loads(_state_path().read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_state(data: dict[str, Any]) -> None:
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def _clear_state() -> None:
    _state_path().unlink(missing_ok=True)


PYTHON_KEY = "media.comfy_python"
_PY_CACHE: dict[str, str] = {}


def _python_candidates() -> list[str]:
    """候选解释器：ComfyUI 目录里的 venv → 工作台自己的解释器。

    有些机器上 ComfyUI 的依赖装在另一个虚拟环境里（比如 `D:\\AI\\comfyui-env`），
    这时用 `media.comfy_python` 显式指过去，比猜路径靠谱。
    """
    root = comfy_dir()
    out: list[str] = []
    for rel in ("venv/Scripts/python.exe", ".venv/Scripts/python.exe", "venv/bin/python"):
        exe = root / rel
        if exe.exists():
            out.append(str(exe))
    out.append(sys.executable)
    return out


def _can_import_comfy(python: str) -> bool:
    """能 import 到 ComfyUI 的依赖才算对的解释器，不然起来就报 ModuleNotFoundError。"""
    try:
        out = subprocess.run([python, "-c", "import comfy_aimdo"], capture_output=True,
                             text=True, timeout=20,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return out.returncode == 0
    except Exception:
        return False


async def python_exe() -> str:
    cached = _PY_CACHE.get("exe")
    if cached and Path(cached).exists():
        return cached
    explicit = (await get_setting(PYTHON_KEY, "") or "").strip()
    if explicit and Path(explicit).exists():
        _PY_CACHE["exe"] = explicit
        return explicit
    for cand in _python_candidates():
        if _can_import_comfy(cand):
            _PY_CACHE["exe"] = cand
            return cand
    fallback = _python_candidates()[-1]
    _PY_CACHE["exe"] = fallback
    return fallback


async def set_python(path: str) -> str:
    """显式指定解释器：清掉缓存后按新路径重算。"""
    value = (path or "").strip()
    if value and not Path(value).exists():
        raise LifecycleError(f"这个路径上没有 Python 解释器：{value}")
    await set_setting(PYTHON_KEY, value)
    _PY_CACHE.clear()
    return await python_exe()


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        if os.name == "nt":
            out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                                 capture_output=True, text=True, timeout=8,
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return str(pid) in (out.stdout or "")
        os.kill(pid, 0)
        return True
    except Exception:
        return False


async def _probe() -> dict[str, Any]:
    # 先花半秒看一眼端口通不通：引擎没起时别让 6 秒的 HTTP 超时拖慢控制台状态刷新
    try:
        ok = await asyncio.to_thread(_port_open, PORT)
    except Exception:
        ok = False
    if not ok:
        return {}
    try:
        async with httpx.AsyncClient(timeout=6, trust_env=False) as client:
            return await comfy_adapter.probe(client, BASE, timeout=5)
    except Exception:
        return {}


def _port_open(port: int) -> bool:
    import socket
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except Exception:
        return False


def _running_pids() -> list[int]:
    """ComfyUI 可能是我们自己起的，也可能是用户手动开的；两路都要能认出来。"""
    pids: list[int] = []
    state = _read_state()
    if state.get("pid") and _pid_alive(int(state["pid"])):
        pids.append(int(state["pid"]))
    return pids


async def auto_stop_minutes() -> int:
    raw = await get_setting(AUTO_STOP_KEY, str(AUTO_STOP_DEFAULT))
    try:
        return max(0, min(1440, int(raw)))
    except (TypeError, ValueError):
        return AUTO_STOP_DEFAULT


async def set_auto_stop_minutes(minutes: int) -> int:
    value = max(0, min(1440, int(minutes)))
    await set_setting(AUTO_STOP_KEY, str(value))
    state = _read_state()
    if state:
        state["auto_stop_minutes"] = value
        _write_state(state)
    return value


async def status() -> dict[str, Any]:
    snap = await _probe()
    devices = [d for d in (snap.get("devices") or []) if isinstance(d, dict)]
    running = bool(snap.get("ok"))
    state = _read_state()
    ours = bool(state.get("pid")) and _pid_alive(int(state.get("pid") or 0))
    idle = None
    if running and ours:
        idle = round(time.time() - float(state.get("checked") or time.time()), 1)
    return {
        "installed": installed(),
        "dir": str(comfy_dir()),
        "running": running,
        "version": snap.get("version") or "",
        "device": (devices[0].get("type") if devices else ""),
        "device_name": (devices[0].get("name") if devices else ""),
        "pid": int(state["pid"]) if ours else 0,
        "started_by_us": ours,
        "launched_at": float(state.get("launched_at") or 0),
        "auto_stop_minutes": await auto_stop_minutes(),
        "idle_seconds": idle,
        "python": _PY_CACHE.get("exe") or (await get_setting(PYTHON_KEY, "") or ""),
        "log": str(state.get("log") or ""),
    }


def _log_path() -> Path:
    path = DATA_DIR / "comfy" / "comfyui.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


async def _cpu_only(python: str) -> bool:
    """要不要加 `--cpu` 得听 torch 自己的，不能只看有没有 NVIDIA 显卡。

    真机上的坑：GTX 650 是 Kepler（sm_30），驱动在、`nvidia-smi` 也认，
    但装的 torch 是 CPU 版（`Torch not compiled with CUDA enabled`），
    按「有显卡就上卡」直接起不来。所以先问这个解释器里的 torch 能不能用 CUDA，
    torch 探不出来再退回 `nvidia-smi` 的老办法。
    """
    try:
        out = await asyncio.to_thread(
            subprocess.run,
            [python, "-c", "import torch;print(1 if torch.cuda.is_available() else 0)"],
            capture_output=True, text=True, timeout=90,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if out.returncode == 0:
            return (out.stdout or "").strip() != "1"
    except Exception:
        pass
    try:
        out = await asyncio.to_thread(
            subprocess.run, ["nvidia-smi", "-L"], capture_output=True, text=True,
            timeout=8, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return out.returncode != 0 or "GPU" not in (out.stdout or "")
    except Exception:
        return True


async def start(*, reason: str = "") -> dict[str, Any]:
    if not await media_center.enabled():
        raise LifecycleError("创作中心关着，不启动 ComfyUI；先在创作中心打开总开关")
    if not installed():
        raise LifecycleError("还没装 ComfyUI：先把 ComfyUI 放到 platforms/comfyui 下，"
                            "或用扩展市场里的 ComfyUI 安装入口")
    current = await status()
    if current["running"]:
        await touch()
        return current
    cmd = [await python_exe(), str(comfy_dir() / "main.py"), "--listen", "127.0.0.1",
           "--port", str(PORT), "--preview-method", "none"]
    if await _cpu_only(cmd[0]):
        cmd.append("--cpu")
    log = _log_path()
    handle = open(log, "ab")
    try:
        proc = subprocess.Popen(cmd, cwd=str(comfy_dir()), stdout=handle, stderr=handle,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    finally:
        handle.close()
    _write_state({"pid": proc.pid, "launched_at": time.time(), "checked": time.time(),
                  "auto_stop_minutes": await auto_stop_minutes(), "reason": reason,
                  "log": str(log), "cmd": cmd})
    deadline = time.time() + START_TIMEOUT_S
    while time.time() < deadline:
        await touch()
        snap = await _probe()
        if snap.get("ok"):
            await touch()
            return await status()
        if proc.poll() is not None:
            break
        # 必须让出事件循环：这里是 async 函数，time.sleep 会把整个工作台卡死 45 秒
        await asyncio.sleep(1.5)
    # 拉不起来就把状态清掉，别留个死 pid 骗人
    _clear_state()
    tail = ""
    try:
        tail = "\n".join(log.read_text(encoding="utf-8", errors="replace").splitlines()[-6:])
    except Exception:
        pass
    hint = ""
    if "ModuleNotFoundError" in tail:
        hint = ("；这个解释器缺 ComfyUI 的依赖：在上面「引擎解释器」里填一个装好依赖的 "
                "python.exe 路径（例如专门的 ComfyUI 虚拟环境）")
    raise LifecycleError("ComfyUI 没能启动（45 秒内没响应）"
                         + (f"；日志末尾：{tail}" if tail else "") + hint)


async def stop(*, force: bool = False) -> dict[str, Any]:
    state = _read_state()
    pid = int(state.get("pid") or 0)
    if not pid:
        if force:
            # 用户手动起的 ComfyUI 不归我们管；force 时只做「请它自己退」的礼貌请求
            try:
                async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
                    await client.post(f"{BASE}/interrupt")
            except Exception:
                pass
        return await status()
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                           timeout=15, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            os.kill(pid, 15)
    except Exception:
        pass
    _clear_state()
    return await status()


async def touch() -> None:
    state = _read_state()
    if not state:
        return
    state["checked"] = time.time()
    _write_state(state)
    try:
        await set_setting(_IDLE_KEY, str(int(time.time())))
    except Exception:
        pass


async def ensure_running(*, reason: str = "") -> bool:
    """生成/准备前调用：装好了但没跑就拉起来；拉不起来返回 False，让调用方按真实原因报错。"""
    if not installed() or not await media_center.enabled():
        return False
    current = await status()
    if current["running"]:
        await touch()
        return True
    try:
        await start(reason=reason)
        return True
    except LifecycleError:
        return False


async def maybe_auto_stop() -> bool:
    """空闲太久就收工。只有「我们起的」才停，用户手动开的不动。"""
    minutes = await auto_stop_minutes()
    if minutes <= 0:
        return False
    state = _read_state()
    if not state.get("pid") or not _pid_alive(int(state.get("pid") or 0)):
        return False
    last = float(state.get("checked") or state.get("launched_at") or 0)
    if time.time() - last < minutes * 60:
        return False
    await stop()
    return True


async def on_center_disabled() -> None:
    """关掉创作中心：我们自己拉起来的引擎立刻停掉。"""
    state = _read_state()
    if state.get("pid"):
        await stop()
