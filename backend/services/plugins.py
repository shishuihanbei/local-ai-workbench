"""插件化扩展骨架（P3-4）。

能做什么
--------
- 从两个目录扫描插件：程序自带 `plugins/`（示例与随版本分发）与数据目录 `plugins/`
  （用户自己放的），每个插件一个子目录 + `plugin.json` + 入口 py 文件。
- 插件通过 `register(api)` 把自己的函数挂到现有三钩子上：
  `before_render`（提示词组装前）、`before_call`（调用模型前，可改 prompt / 模型）、
  `after_call`（调用结束后，只适合观测）。
- 只有「全局开关打开 + 该插件被单独启用」才会加载；两者任一不满足就不 import 插件代码。

刻意不做
--------
- 不做插件市场、不做在线安装、不做沙箱隔离外的权限模型：插件是管理员自己放的本机代码，
  信任边界等同管理员本人。
- 不引入新依赖、不联网、不在导入期执行任何插件代码。
- 插件异常/超时只记到 `ctx["hook_errors"]` 与该插件的 `last_error`，不打断对话主链路。
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import re
import sys
from pathlib import Path
from typing import Any, Callable

from .. import pipeline
from ..config import BASE_DIR, DATA_DIR, load_config, save_config

MAX_PLUGINS = 50
PLUGIN_TIMEOUT = 2.0
MANIFEST = "plugin.json"
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")

PLUGIN_ROOTS: list[Path] = [BASE_DIR / "plugins", DATA_DIR / "plugins"]

_LOADED: dict[str, dict[str, Any]] = {}
_MODULE_SEQ = 0


def roots() -> list[str]:
    return [str(p) for p in PLUGIN_ROOTS if p.is_dir()]


def _manifest_path(path: Path) -> Path:
    return path / MANIFEST


def scan() -> list[dict[str, Any]]:
    """扫目录，返回清单（不 import 任何插件代码）。"""
    found: dict[str, dict[str, Any]] = {}
    for root in PLUGIN_ROOTS:
        if not root.is_dir():
            continue
        for entry in sorted(root.iterdir(), key=lambda p: p.name):
            if len(found) >= MAX_PLUGINS:
                break
            if not entry.is_dir() or not _manifest_path(entry).is_file():
                continue
            item = _read_manifest(entry)
            if not item or item["id"] in found:
                continue
            found[item["id"]] = item
    return sorted(found.values(), key=lambda x: x["id"])


def _read_manifest(path: Path) -> dict[str, Any] | None:
    pid = path.name
    problem = ""
    data: dict[str, Any] = {}
    try:
        data = json.loads(_manifest_path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("plugin.json 必须是对象")
    except Exception as exc:
        return {"id": pid, "name": pid, "version": "", "description": "", "author": "",
                "hooks": [], "entry": "", "path": str(path), "error": f"清单读取失败：{exc}"}
    pid = str(data.get("id") or path.name).strip()
    if not _ID_RE.match(pid):
        problem = "id 只能用小写字母、数字、下划线和短横线（1–40 字符）"
    entry = str(data.get("entry") or "plugin.py").strip()
    entry_path = (path / entry)
    if ".." in entry or not entry_path.is_file():
        problem = "入口文件不存在"
    declared = data.get("hooks") or []
    if not isinstance(declared, list):
        problem = "hooks 必须是数组"
    unknown = [h for h in declared if h not in pipeline.HOOKS]
    if unknown:
        problem = "未知钩子阶段：" + "、".join(str(h) for h in unknown[:3])
    return {
        "id": pid,
        "name": str(data.get("name") or pid)[:60],
        "version": str(data.get("version") or "")[:32],
        "description": str(data.get("description") or "")[:300],
        "author": str(data.get("author") or "")[:60],
        "hooks": [h for h in declared if h in pipeline.HOOKS],
        "entry": entry,
        "path": str(path),
        "error": problem,
    }


class PluginApi:
    """交给插件的唯一入口：只能挂钩子、读自己的元信息、写日志。"""

    def __init__(self, plugin_id: str, meta: dict[str, Any]):
        self.plugin_id = plugin_id
        self.meta = meta
        self.registered: list[tuple[str, Callable]] = []
        self.logs: list[str] = []

    def on(self, stage: str, fn: Callable) -> None:
        if stage not in pipeline.HOOKS:
            raise ValueError(f"未知钩子阶段 {stage}")
        if not callable(fn):
            raise TypeError("钩子必须是可调用对象")
        self.registered.append((stage, fn))

    def log(self, message: str) -> None:
        self.logs.append(str(message)[:200])
        self.logs = self.logs[-20:]


def _wrap(plugin_id: str, fn: Callable) -> Callable:
    """给插件钩子套上超时与错误记账；异常继续抛给 pipeline 统一兜底。"""

    async def wrapper(ctx: dict[str, Any]) -> Any:
        state = _LOADED.get(plugin_id)
        try:
            return await asyncio.wait_for(fn(ctx), timeout=PLUGIN_TIMEOUT)
        except Exception as exc:
            if state is not None:
                state["last_error"] = f"{type(exc).__name__}: {exc}"[:200]
            raise

    wrapper.__name__ = f"plugin_{plugin_id}"
    return wrapper


def _unload(pid: str) -> None:
    state = _LOADED.pop(pid, None)
    if not state:
        return
    for stage, fn in state.get("wrappers", []):
        bucket = pipeline.HOOKS.get(stage) or []
        if fn in bucket:
            bucket.remove(fn)


def _load(meta: dict[str, Any]) -> dict[str, Any]:
    global _MODULE_SEQ
    pid = meta["id"]
    if meta.get("error"):
        return {"loaded": False, "error": meta["error"]}
    state: dict[str, Any] = {"loaded": False, "error": "", "last_error": "",
                             "wrappers": [], "logs": []}
    path = Path(meta["path"]) / meta["entry"]
    _MODULE_SEQ += 1
    name = f"wb_plugin_{pid}_{_MODULE_SEQ}"
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        if not spec or not spec.loader:
            raise ImportError("无法加载入口文件")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
        register = getattr(module, "register", None)
        if not callable(register):
            raise AttributeError("入口文件缺少 register(api) 函数")
        api = PluginApi(pid, meta)
        register(api)
        for stage, fn in api.registered:
            wrapped = _wrap(pid, fn)
            pipeline.register(stage, wrapped)
            state["wrappers"].append((stage, wrapped))
        state["loaded"] = True
        state["logs"] = list(api.logs)
        _LOADED[pid] = state
    except Exception as exc:
        for stage, fn in state["wrappers"]:
            bucket = pipeline.HOOKS.get(stage) or []
            if fn in bucket:
                bucket.remove(fn)
        state["wrappers"] = []
        state["loaded"] = False
        state["error"] = f"{type(exc).__name__}: {exc}"[:200]
    return state


def _enabled_ids(cfg: dict[str, Any]) -> list[str]:
    raw = cfg.get("plugins_enabled_ids") or []
    if not isinstance(raw, list):
        return []
    return [str(x) for x in raw if _ID_RE.match(str(x))]


def refresh(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """重扫清单并按开关重新加载；调用方可以是启动时，也可以是管理员点刷新。"""
    cfg = cfg if cfg is not None else load_config()
    for pid in list(_LOADED):
        _unload(pid)
    items = scan()
    global_on = bool(cfg.get("plugins_enabled"))
    wanted = set(_enabled_ids(cfg)) if global_on else set()
    for meta in items:
        meta["enabled"] = meta["id"] in wanted
        meta["loaded"] = False
        meta["last_error"] = ""
        if meta["enabled"] and not meta.get("error"):
            res = _load(meta)
            meta["loaded"] = bool(res.get("loaded"))
            meta["error"] = meta.get("error") or res.get("error") or ""
            meta["last_error"] = res.get("last_error") or ""
    return {"enabled": global_on, "dirs": roots(), "items": items}


def state() -> dict[str, Any]:
    """只读现状：不重新扫描、不加载，供接口与诊断使用。"""
    cfg = load_config()
    items = scan()
    for meta in items:
        loaded = _LOADED.get(meta["id"])
        meta["enabled"] = bool(cfg.get("plugins_enabled")) and meta["id"] in _enabled_ids(cfg)
        meta["loaded"] = bool(loaded and loaded.get("loaded"))
        meta["last_error"] = (loaded or {}).get("last_error", "")
    return {"enabled": bool(cfg.get("plugins_enabled")), "dirs": roots(),
            "stages": list(pipeline.HOOKS), "items": items}


def set_global(on: bool) -> dict[str, Any]:
    cfg = load_config()
    cfg["plugins_enabled"] = bool(on)
    save_config(cfg)
    return refresh(cfg)


def set_enabled(pid: str, on: bool) -> dict[str, Any]:
    cfg = load_config()
    ids = _enabled_ids(cfg)
    exists = any(x["id"] == pid for x in scan())
    if not exists:
        raise KeyError(pid)
    if on and pid not in ids:
        ids.append(pid)
    if not on and pid in ids:
        ids.remove(pid)
    cfg["plugins_enabled_ids"] = ids
    save_config(cfg)
    return refresh(cfg)


def hooks_summary() -> list[dict[str, Any]]:
    out = []
    for stage, fns in pipeline.HOOKS.items():
        plugins = sorted({getattr(f, "__name__", "").replace("plugin_", "") for f in fns
                          if getattr(f, "__name__", "").startswith("plugin_")})
        out.append({"stage": stage, "count": len(fns), "plugins": plugins})
    return out


def boot() -> None:
    """启动时按配置恢复：默认关闭时什么都不加载。"""
    try:
        refresh()
    except Exception:
        pass
