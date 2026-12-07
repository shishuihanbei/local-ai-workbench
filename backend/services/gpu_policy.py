"""聊天与创作共用一块显卡时的调度策略。

三种档位：
- `chat`（聊天优先）：对话随时可以上卡；创作只有在「装得下」的时候才放行，
  装不下就明确告诉用户等对话这轮结束，不偷偷把对话挤下去。
- `creation`（创作优先）：创作放行；对话拿不到足够显存时**降档**（少放几层／回 CPU），
  并在回复里说明为什么变慢了。
- `auto`（自动）：谁在用就让谁先跑完；另一类要用卡时，对话降档、创作排队。

边界（有意为之，不夸大）：
- 这里只决定「谁先上、谁降档」，**不做抢占**。已经在跑的进程既不会被杀，也不会
  被压缩显存；要真正抢占得等引擎支持热卸载，那是另一件事。
- 显存数字来自 `gpu_memory` 的预留账本与设备预算。拿不到预算时不补 0，直接说
  「数据不全」，由调用方决定是继续还是退回保守档。
"""
from __future__ import annotations

import time
from contextlib import asynccontextmanager
from typing import Any

from ..db import get_setting, set_setting

MODES = ("chat", "creation", "auto")
MODE_LABELS = {
    "chat": "聊天优先",
    "creation": "创作优先",
    "auto": "自动",
}
MODE_HELP = {
    "chat": "对话永远先上卡；创作装不下就排队，会把原因告诉用户。",
    "creation": "创作先上卡；对话拿不到显存时自动降档（少放层 / 回 CPU），并说明原因。",
    "auto": "谁在用谁先跑完；另一类要用卡时，对话降档、创作排队。",
}
SETTING_KEY = "gpu.priority_mode"
DEFAULT_MODE = "auto"
ACTIVE_WINDOW_S = 90.0

_ACTIVITY: dict[str, float] = {"chat": 0.0, "creation": 0.0}


def note_activity(kind: str, ts: float | None = None) -> None:
    """记一下某类刚用过卡；自动档靠这个判断「谁在用」。"""
    if kind in _ACTIVITY:
        _ACTIVITY[kind] = float(ts if ts is not None else time.time())


def idle_seconds(kind: str) -> float:
    last = float(_ACTIVITY.get(kind) or 0)
    if not last:
        return 1e9
    return max(0.0, time.time() - last)


def creation_busy(window_s: float = ACTIVE_WINDOW_S) -> bool:
    """创作是不是正在占卡：有预留，或刚刚用过卡。对话降档只看这个。"""
    from . import gpu_memory

    if idle_seconds("creation") < window_s:
        return True
    return any(str(k).startswith(("image", "video", "creation"))
               for k in gpu_memory.reservations())


def reset_activity() -> None:
    _ACTIVITY["chat"] = 0.0
    _ACTIVITY["creation"] = 0.0


async def current_mode() -> str:
    mode = str(await get_setting(SETTING_KEY, DEFAULT_MODE) or DEFAULT_MODE)
    return mode if mode in MODES else DEFAULT_MODE


async def set_mode(mode: str) -> str:
    if mode not in MODES:
        raise ValueError(f"策略只能是 {'/'.join(MODES)}")
    await set_setting(SETTING_KEY, mode)
    return mode


def decide(kind: str, need_mb: int, free_mb: int, mode: str,
           chat_idle_s: float | None = None,
           creation_idle_s: float | None = None) -> dict[str, Any]:
    """纯函数：给定策略和显存余量，回答「放行 / 排队 / 降档」。

    free_mb 为负或 0 时按「没有余量」处理；need_mb 为 0 表示这次不占卡（走云端或 CPU）。
    """
    if kind not in ("chat", "creation"):
        raise ValueError("kind 只能是 chat 或 creation")
    if mode not in MODES:
        mode = DEFAULT_MODE
    need = max(0, int(need_mb or 0))
    free = int(free_mb or 0)
    fits = need <= free
    chat_idle = idle_seconds("chat") if chat_idle_s is None else float(chat_idle_s)
    create_idle = idle_seconds("creation") if creation_idle_s is None else float(creation_idle_s)
    other_busy = (create_idle < ACTIVE_WINDOW_S) if kind == "chat" else (chat_idle < ACTIVE_WINDOW_S)

    def out(verdict: str, reason: str, **extra: Any) -> dict[str, Any]:
        return {"kind": kind, "mode": mode, "verdict": verdict, "need_mb": need,
                "free_mb": free, "fits": fits, "reason": reason, **extra}

    if need == 0:
        return out("grant", "这次不占显卡（云端或 CPU），不用排队")

    if mode == "chat":
        if kind == "chat":
            return out("grant", "聊天优先：对话直接上卡")
        if fits:
            return out("grant", "聊天优先，但显存还装得下这次创作")
        return out("defer", "聊天优先：显存被对话占着，创作先排队，等这轮对话结束再试",
                   retry_after_s=30)

    if mode == "creation":
        if kind == "creation":
            if fits:
                return out("grant", "创作优先：直接上卡")
            return out("defer", "创作优先，但这台机器现在也腾不出这么多显存，稍后再试",
                       retry_after_s=30)
        if fits:
            return out("grant", "创作优先，显存还够，对话照常上卡")
        return out("downgrade",
                   "创作优先：显存给创作占着，这次对话降档（少放几层或回 CPU），所以会慢一些",
                   layers_ratio=0.5)

    # auto
    if fits:
        return out("grant", "自动：显存够，直接上卡")
    if kind == "chat":
        reason = ("自动：创作正在用显卡，先把这次对话降档（少放几层或回 CPU）"
                  if other_busy else "自动：显存不够整段放上去，这次对话降档")
        return out("downgrade", reason, layers_ratio=0.5)
    reason = ("自动：对话正在用显卡，创作先排队，等这轮对话结束再试"
              if other_busy else "自动：显存不够，创作先排队")
    return out("defer", reason, retry_after_s=30)


async def gate(kind: str, need_mb: int, free_mb: int) -> dict[str, Any]:
    """按当前策略做一次判定；顺手把活动时间记上（放行才算用过卡）。"""
    mode = await current_mode()
    verdict = decide(kind, need_mb, free_mb, mode)
    if verdict["verdict"] == "grant":
        note_activity(kind)
    return verdict


async def chat_layer_hint(ngl: int, need_mb: int = 0, free_mb: int = 1 << 20) -> dict[str, Any]:
    """对话侧只要一个结论：原本能放 ngl 层，现在该放几层、为什么。"""
    if ngl <= 0:
        return {"ngl": 0, "verdict": "grant", "reason": ""}
    verdict = await gate("chat", need_mb or 1, free_mb)
    if verdict["verdict"] == "grant":
        return {"ngl": ngl, "verdict": "grant", "reason": ""}
    ratio = float(verdict.get("layers_ratio") or 0.5)
    lowered = max(0, min(ngl, int(round(ngl * ratio))))
    return {"ngl": lowered, "verdict": verdict["verdict"], "reason": verdict["reason"]}


def is_local_url(url: str) -> bool:
    """只有本机 ComfyUI 才值得走显存调度；远端服务用的是别人的卡。"""
    text = (url or "").strip().lower()
    if not text:
        return False
    for host in ("127.0.0.1", "localhost", "[::1]", "0.0.0.0"):
        if host in text:
            return True
    return False


def free_vram_mb(preferred: str = "") -> dict[str, Any]:
    """当前还能给新任务用的显存（已扣预留）。拿不到就说拿不到，不补 0 冒充。"""
    try:
        from . import gpu_memory, hardware, inference_devices

        prof = hardware.profile()
        devices = list((inference_devices.scan(prof) or {}).get("devices") or [])
        if not devices:
            return {"mb": 0, "device_id": "", "note": "没有检测到可用 GPU"}
        entries = gpu_memory.ledger(
            devices, ram_free_mb=int(float(prof.get("ram_free_gb") or 0) * 1024))
        dev = inference_devices.pick(devices, preferred) or {}
        dev_id = str(dev.get("id") or "")
        row = next((e for e in entries if str(e.get("id")) == dev_id), None) \
            or (entries[0] if entries else {})
        usable = int(row.get("usable_mb") or 0)
        free = max(0, usable - gpu_memory.reserved_mb(str(row.get("id") or dev_id)))
        return {"mb": free, "device_id": str(row.get("id") or dev_id),
                "confidence": row.get("confidence") or "estimate",
                "note": row.get("note") or ""}
    except Exception as exc:
        return {"mb": 0, "device_id": "", "note": f"显存数据取不到：{str(exc)[:80]}"}


@asynccontextmanager
async def noop_session():
    """远端引擎不占本机显存，用它顶住 with 语法。"""
    yield None


class GpuBusy(RuntimeError):
    """当前策略下这次任务不该上卡。消息直接给用户看。"""


@asynccontextmanager
async def creation_session(need_mb: int, owner: str = "", preferred: str = ""):
    """创作侧的显存租期：按策略放行 → 登记预留 → 用完释放。

    只有本机引擎才该用它；远端服务调 `is_local_url()` 判断。
    """
    from uuid import uuid4

    from . import gpu_memory

    free = free_vram_mb(preferred)
    verdict = await gate("creation", need_mb, int(free.get("mb") or 0))
    if verdict["verdict"] == "defer":
        raise GpuBusy(verdict["reason"])
    token = owner or f"creation:{uuid4().hex[:8]}"
    mode_label = MODE_LABELS.get(await current_mode(), "")
    gpu_memory.reserve(token, str(free.get("device_id") or ""), need_mb,
                       note="创作占用 · " + mode_label)
    try:
        yield verdict
    finally:
        gpu_memory.release(token)


async def status(reservations: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    from . import gpu_memory

    mode = await current_mode()
    resv = reservations if reservations is not None else gpu_memory.reservations()
    rows = [{"owner": k, **v} for k, v in resv.items()]
    chat_mb = sum(int(r.get("mb") or 0) for r in rows if str(r["owner"]).startswith("chat"))
    create_mb = sum(int(r.get("mb") or 0) for r in rows
                    if str(r["owner"]).startswith(("image", "video", "creation")))
    return {
        "mode": mode,
        "label": MODE_LABELS[mode],
        "help": MODE_HELP[mode],
        "modes": [{"value": m, "label": MODE_LABELS[m], "help": MODE_HELP[m]} for m in MODES],
        "reserved": {"chat_mb": chat_mb, "creation_mb": create_mb, "total_mb": chat_mb + create_mb,
                     "count": len(rows), "items": rows},
        "activity": {"chat_idle_s": round(idle_seconds("chat"), 1),
                     "creation_idle_s": round(idle_seconds("creation"), 1)},
        "note": "策略只决定谁先上卡、谁降档，不会强行打断已经在跑的进程。",
    }
