"""可选代码执行沙箱（3.2.5）。

默认关闭；管理员在控制台显式打开后，通用助手才能调用 `run_code`。
隔离手段（都不是绝对安全，只防误操作与低级越界）：

- 每次运行都起独立子进程（`python -I -S`，不读用户 site-packages、不注入环境变量）
- 工作目录是本次专用的临时目录，进程结束后整目录删除
- 超时强杀，输出截断
- POSIX 下限制虚拟内存；Windows 没有等价限制，仅靠超时
- 导入黑名单：os / subprocess / socket / ssl / ctypes / multiprocessing 等，默认拒绝
- 文件读写限制在临时目录内
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

DEFAULT_TIMEOUT = 8
MAX_TIMEOUT = 30
DEFAULT_MEMORY_MB = 256
MAX_MEMORY_MB = 1024
MAX_OUTPUT = 6000
MAX_CODE_CHARS = 20000

BLOCKED_MODULES = (
    "os", "subprocess", "socket", "ssl", "ctypes", "multiprocessing", "pty",
    "shutil", "ftplib", "telnetlib", "smtplib", "http", "urllib", "requests",
    "httpx", "asyncio", "threading", "signal", "resource", "importlib",
    "builtins", "sys", "pickle", "marshal", "code", "codeop",
)

RUNNER = '''\
import builtins, io, json, os, os.path, sys

BLOCKED = set(json.loads(sys.argv[1]))
WORKDIR = os.path.abspath(sys.argv[2])
LIMIT_OUTPUT = int(sys.argv[3])
MEMORY_MB = int(sys.argv[4])


class Blocker:
    def find_spec(self, fullname, path=None, target=None):
        root = fullname.split(".")[0]
        if root in BLOCKED:
            raise ImportError(f"沙箱禁止导入模块：{fullname}")
        return None


try:
    import resource

    if MEMORY_MB > 0:
        resource.setrlimit(resource.RLIMIT_AS, (MEMORY_MB * 1024 * 1024, MEMORY_MB * 1024 * 1024))
except Exception:
    pass

sys.meta_path.insert(0, Blocker())

_real_import = builtins.__import__


def _guarded_import(name, globals=None, locals=None, fromlist=(), level=0):
    if str(name).split(".")[0] in BLOCKED:
        raise ImportError(f"沙箱禁止导入模块：{name}")
    return _real_import(name, globals, locals, fromlist, level)


builtins.__import__ = _guarded_import

_real_open = builtins.open


def _sandbox_open(file, mode="r", *args, **kwargs):
    target = os.path.join(WORKDIR, str(file))
    full = os.path.abspath(target)
    if not (full == WORKDIR or full.startswith(WORKDIR + os.sep)):
        raise PermissionError("沙箱只能访问本次临时工作目录")
    return _real_open(full, mode, *args, **kwargs)


builtins.open = _sandbox_open

code = sys.stdin.read()
out, err = io.StringIO(), io.StringIO()
_stdout, _stderr = sys.stdout, sys.stderr
sys.stdout, sys.stderr = out, err
status = 0
try:
    exec(compile(code, "<sandbox>", "exec"), {"__name__": "__main__", "__builtins__": builtins})
except SystemExit as exc:
    status = int(exc.code or 0)
except BaseException as exc:
    status = 1
    err.write(f"{type(exc).__name__}: {exc}\\n")
finally:
    sys.stdout, sys.stderr = _stdout, _stderr

def clip(text):
    if len(text) <= LIMIT_OUTPUT:
        return text, False
    return text[:LIMIT_OUTPUT] + "\\n…（输出已截断）", True


o, o_cut = clip(out.getvalue())
e, e_cut = clip(err.getvalue())
print(json.dumps({"stdout": o, "stderr": e, "exit": status,
                  "truncated": o_cut or e_cut}, ensure_ascii=True))
'''


def enabled(cfg: dict[str, Any]) -> bool:
    return bool(cfg.get("code_sandbox_enabled"))


def run(code: str, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """在受限子进程里执行一段 Python，返回 stdout/stderr/退出码。"""
    cfg = cfg or {}
    if not enabled(cfg):
        return {"ok": False, "error": "代码沙箱未开启", "text": "管理员还没有开启代码沙箱。"}
    code = str(code or "")
    if not code.strip():
        return {"ok": False, "error": "代码为空", "text": "代码为空。"}
    if len(code) > MAX_CODE_CHARS:
        return {"ok": False, "error": "代码过长",
                "text": f"代码超过 {MAX_CODE_CHARS} 字符，请拆成更小的片段。"}
    timeout = min(MAX_TIMEOUT, max(1, int(cfg.get("code_sandbox_timeout") or DEFAULT_TIMEOUT)))
    memory = min(MAX_MEMORY_MB, max(0, int(cfg.get("code_sandbox_memory_mb") or DEFAULT_MEMORY_MB)))
    blocked = cfg.get("code_sandbox_blocked_modules") or list(BLOCKED_MODULES)
    workdir = Path(tempfile.mkdtemp(prefix="wb-sandbox-"))
    started = time.time()
    try:
        runner = workdir / "_runner.py"
        runner.write_text(RUNNER, "utf-8")
        args = [sys.executable, "-I", "-S", str(runner),
                str(__import__("json").dumps(list(blocked))), str(workdir),
                str(MAX_OUTPUT), str(memory)]
        env = {"PATH": "", "PYTHONIOENCODING": "utf-8", "HOME": str(workdir),
               "TMPDIR": str(workdir), "TEMP": str(workdir), "TMP": str(workdir)}
        proc = subprocess.run(args, input=code.encode("utf-8"), cwd=str(workdir),
                              capture_output=True, timeout=timeout, env=env)
        dur_ms = int((time.time() - started) * 1000)
        payload = proc.stdout.decode("utf-8", "replace").strip().splitlines()
        if not payload:
            tail = proc.stderr.decode("utf-8", "replace")[-MAX_OUTPUT:]
            return {"ok": False, "error": tail or "子进程没有输出", "text": tail,
                    "dur_ms": dur_ms}
        import json as _json

        result = _json.loads(payload[-1])
        text = (result.get("stdout") or "") + (result.get("stderr") or "")
        return {
            "ok": int(result.get("exit") or 0) == 0,
            "exit": int(result.get("exit") or 0),
            "stdout": result.get("stdout") or "",
            "stderr": result.get("stderr") or "",
            "truncated": bool(result.get("truncated")),
            "dur_ms": dur_ms,
            "text": text[:MAX_OUTPUT] or "（没有输出）",
        }
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"执行超过 {timeout} 秒已终止",
                "text": f"执行超过 {timeout} 秒已终止，请简化代码或调大超时。",
                "dur_ms": timeout * 1000}
    except Exception as exc:  # 沙箱自身出错不能拖垮对话
        return {"ok": False, "error": str(exc)[:200], "text": f"沙箱执行失败：{str(exc)[:200]}"}
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def status(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """给控制台看的当前配置与边界说明。"""
    cfg = cfg or {}
    return {
        "enabled": enabled(cfg),
        "timeout": min(MAX_TIMEOUT, max(1, int(cfg.get("code_sandbox_timeout") or DEFAULT_TIMEOUT))),
        "memory_mb": min(MAX_MEMORY_MB, max(0, int(cfg.get("code_sandbox_memory_mb") or DEFAULT_MEMORY_MB))),
        "blocked_modules": list(cfg.get("code_sandbox_blocked_modules") or BLOCKED_MODULES),
        "max_output": MAX_OUTPUT,
        "boundary": "独立子进程 + 临时工作目录 + 超时强杀；不是绝对安全沙箱，只在可信本机开启。",
    }
