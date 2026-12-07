"""显存账本与模型装载估算。

三件事：
1. 每块卡一本账：专用（LOCAL）、共享（NON_LOCAL）、系统 RAM 分账，不相加。
2. 预留（reservation）：同一笔预算不允许被两个引擎各分一次。
3. 层数估算：读 GGUF 头拿层数，按预算算能放几层，而不是拍一个 -ngl。

所有对外数字都带 source / confidence；读不到就是 unknown，不拿 0 冒充空闲。
"""
from __future__ import annotations

import struct
import threading
import time
from pathlib import Path
from typing import Any

# 系统与其它应用的默认余量（MB）；调用方可按配置覆盖
DEFAULT_RESERVE_MB = 1024
# 预算打折：WDDM 的 Budget 是目标值，不是保证可用
BUDGET_SAFETY = 0.9
# KV cache 按 f16 估算
KV_BYTES_PER_ELEM = 2

_LOCK = threading.Lock()
_RESERVATIONS: dict[str, dict[str, Any]] = {}


# ------------------------------------------------------------------ GGUF
_GGUF_SCALARS = {
    0: ("<B", 1), 1: ("<b", 1), 2: ("<H", 2), 3: ("<h", 2),
    4: ("<I", 4), 5: ("<i", 4), 6: ("<f", 4), 7: ("<?", 1),
    10: ("<Q", 8), 11: ("<q", 8), 12: ("<d", 8),
}


def _read_str(fh) -> str:
    (length,) = struct.unpack("<Q", fh.read(8))
    if length > 1 << 20:
        raise ValueError("string too long")
    return fh.read(length).decode("utf-8", "ignore")


def _read_value(fh, vtype: int):
    if vtype in _GGUF_SCALARS:
        fmt, size = _GGUF_SCALARS[vtype]
        return struct.unpack(fmt, fh.read(size))[0]
    if vtype == 8:
        return _read_str(fh)
    if vtype == 9:
        (etype,) = struct.unpack("<I", fh.read(4))
        (count,) = struct.unpack("<Q", fh.read(8))
        if count > 100000:
            raise ValueError("array too long")
        return [_read_value(fh, etype) for _ in range(count)]
    raise ValueError(f"unknown gguf type {vtype}")


def gguf_meta(path: str | Path, max_pairs: int = 512) -> dict[str, Any]:
    """读 GGUF 元数据里规划需要的键。失败返回空 dict，由调用方走体积估算。"""
    meta: dict[str, Any] = {}
    try:
        with open(path, "rb") as fh:
            magic = fh.read(4)
            if magic != b"GGUF":
                return {}
            (version,) = struct.unpack("<I", fh.read(4))
            if version < 2:
                return {}
            struct.unpack("<Q", fh.read(8))  # tensor_count
            (kv_count,) = struct.unpack("<Q", fh.read(8))
            for _ in range(min(kv_count, max_pairs)):
                key = _read_str(fh)
                (vtype,) = struct.unpack("<I", fh.read(4))
                try:
                    value = _read_value(fh, vtype)
                except Exception:
                    return meta
                if isinstance(value, (int, float, str)) and len(key) < 80:
                    meta[key] = value
    except Exception:
        return meta
    return meta


def model_shape(path: str | Path, file_bytes: int = 0) -> dict[str, Any]:
    """从 GGUF 头推层数/嵌入维度/KV 头数；拿不到就用保守默认。"""
    meta = gguf_meta(path)
    arch = str(meta.get("general.architecture") or "")
    prefix = f"{arch}." if arch else ""
    layers = int(meta.get(f"{prefix}block_count") or 0)
    embed = int(meta.get(f"{prefix}embedding_length") or 0)
    heads = int(meta.get(f"{prefix}attention.head_count") or 0)
    kv_heads = int(meta.get(f"{prefix}attention.head_count_kv") or 0) or heads
    if not layers:
        # 拿不到结构时，按 6GB 以下 32 层、以上 40 层估；只用于给一个保守层数
        layers = 32 if (file_bytes or 0) < 6 * 1024 ** 3 else 40
        confidence = "estimate"
    else:
        confidence = "measured"
    head_dim = int(embed / heads) if embed and heads else 128
    return {
        "arch": arch, "layers": max(layers, 1), "embed": embed,
        "heads": heads, "kv_heads": max(kv_heads, 1),
        "head_dim": head_dim, "confidence": confidence,
    }


# ------------------------------------------------------------------ 账本
def ledger(devices: list[dict[str, Any]], ram_free_mb: int = 0,
           reserve_mb: int = DEFAULT_RESERVE_MB) -> list[dict[str, Any]]:
    """按设备算可用预算。

    - 独显：只用 LOCAL（专用）预算，NON_LOCAL 会走 PCIe 回读，不纳入"能放权重"的口径。
    - 核显：共享内存就是系统 RAM，与 ram_free 共用同一笔钱，取两者较小值。
    - 任何缺数据的情况都标 confidence，不补 0。
    """
    out = []
    for dev in devices:
        mem = dict(dev.get("memory") or {})
        local = int(mem.get("local_budget_mb") or 0)
        non_local = int(mem.get("non_local_budget_mb") or 0)
        used = int(mem.get("local_used_mb") or 0)
        kind = dev.get("kind") or "unknown"
        confidence = str(mem.get("confidence") or "estimate")
        reason = ""

        if kind == "unified":
            # Apple 统一内存：预算已经是「总内存 × 0.6」，再扣 vram_reserve 会重复扣一遍
            usable = max(0, local - used)
            reason = "统一内存：按总内存的 60% 给 GPU，已不再另扣预留"
            confidence = "estimate"
        elif kind == "integrated":
            if ram_free_mb:
                usable = max(0, min(non_local - used, ram_free_mb - reserve_mb))
                reason = "核显共享系统内存，已扣系统余量"
            else:
                usable = max(0, non_local - used)
                reason = "核显共享系统内存，没取到可用内存，按预算估算"
                confidence = "estimate"
        else:
            usable = max(0, local - used)
            if not local:
                usable = max(0, int(mem.get("dedicated_mb") or 0) - used)
                confidence = "estimate"
                reason = "没读到驱动预算，按专用显存估算"
            else:
                reason = "独显只计专用显存预算"
            if non_local and not local:
                usable = max(usable, 0)

        usable = int(usable * BUDGET_SAFETY)
        out.append({
            "id": dev.get("id"), "name": dev.get("name"), "kind": kind,
            "vendor": dev.get("vendor"),
            "local_budget_mb": local, "non_local_budget_mb": non_local,
            "used_mb": used, "usable_mb": usable,
            "source": mem.get("source") or "", "confidence": confidence,
            "note": reason,
        })
    return out


def reserve(owner: str, device_id: str, mb: int, note: str = "") -> dict[str, Any]:
    """登记预留。同一 owner 重复调用按覆盖处理（幂等）。"""
    with _LOCK:
        _RESERVATIONS[owner] = {
            "device_id": device_id, "mb": max(int(mb), 0),
            "note": note, "ts": int(time.time()),
        }
        return dict(_RESERVATIONS[owner])


def release(owner: str) -> bool:
    with _LOCK:
        return _RESERVATIONS.pop(owner, None) is not None


def reservations() -> dict[str, dict[str, Any]]:
    with _LOCK:
        return {k: dict(v) for k, v in _RESERVATIONS.items()}


def reserved_mb(device_id: str) -> int:
    with _LOCK:
        return sum(int(v.get("mb") or 0) for v in _RESERVATIONS.values()
                   if v.get("device_id") == device_id)


def usage(device_id: str = "") -> dict[str, Any]:
    """预留占用汇总：谁占了哪块卡多少 MB。

    device_id 为空时给全部设备的合计。mb 只统计当前还活着的登记，
    不拿设备的物理显存去反推，免得把「没人占」写成「空着」。
    """
    with _LOCK:
        rows = [{"owner": owner, **dict(v)} for owner, v in _RESERVATIONS.items()
                if not device_id or v.get("device_id") == device_id]
    rows.sort(key=lambda r: (-int(r.get("mb") or 0), str(r.get("owner") or "")))
    return {
        "device_id": device_id,
        "mb": sum(int(r.get("mb") or 0) for r in rows),
        "count": len(rows),
        "items": rows,
    }


def clear_reservations() -> None:
    with _LOCK:
        _RESERVATIONS.clear()


# ------------------------------------------------------------------ 估算
def estimate(model_path: str | Path, ctx: int, entries: list[dict[str, Any]],
             device_id: str = "") -> dict[str, Any]:
    """算这份模型在这块卡上能放几层、KV 要多少、整体是否放得下。"""
    path = Path(model_path)
    try:
        size = path.stat().st_size
    except OSError:
        return {"ok": False, "reason": "模型文件读不到", "confidence": "unknown"}

    entry = next((e for e in entries if e.get("id") == device_id), None)
    if entry is None and entries:
        entry = entries[0]
    shape = model_shape(path, size)
    layers = int(shape["layers"])
    per_layer_mb = max(int(size / max(layers, 1) / 2 ** 20), 1)

    kv_mb = int(2 * layers * shape["kv_heads"] * shape["head_dim"] * max(int(ctx), 512)
                * KV_BYTES_PER_ELEM / 2 ** 20)
    runtime_mb = 512  # llama.cpp 运行时、图与临时张量的粗略余量

    usable = int((entry or {}).get("usable_mb") or 0) - reserved_mb(device_id or (entry or {}).get("id", ""))
    weights_budget = max(usable - kv_mb - runtime_mb, 0)
    ngl = min(layers, weights_budget // per_layer_mb) if per_layer_mb else 0
    need_gpu_mb = ngl * per_layer_mb + kv_mb + runtime_mb
    need_ram_mb = int(size / 2 ** 20) + kv_mb + runtime_mb

    if not entry:
        level, reason = "unknown", "没有可用设备信息"
    elif ngl >= layers:
        level = "full"
        reason = f"整模型可放显存（{ngl}/{layers} 层）"
    elif ngl > 0:
        level = "partial"
        reason = f"部分层放显存（{ngl}/{layers} 层，KV {kv_mb}MB）"
    else:
        level = "cpu"
        reason = f"显存不够放权重（可用 {usable}MB，KV 需 {kv_mb}MB），建议 CPU"

    return {
        "ok": True, "level": level, "reason": reason,
        "device_id": (entry or {}).get("id", ""),
        "layers": layers, "ngl": int(ngl), "per_layer_mb": per_layer_mb,
        "kv_mb": kv_mb, "runtime_mb": runtime_mb,
        "need_gpu_mb": int(need_gpu_mb), "need_ram_mb": int(need_ram_mb),
        "usable_mb": int(usable),
        "shape_confidence": shape["confidence"],
        "confidence": "estimate" if shape["confidence"] == "estimate" else
                      str((entry or {}).get("confidence") or "estimate"),
        "arch": shape["arch"],
    }


_LEVEL_RANK = {"full": 3, "partial": 2, "cpu": 1, "unknown": 0}


def placement(devices: list[dict[str, Any]], model_path: str | Path, ctx: int,
              preferred: str = "", ram_free_mb: int = 0) -> dict[str, Any]:
    """多卡挑卡：先看这块卡能放下几层，再看它已经被占了多少，最后按设备固有顺序。

    只做「挑哪块、为什么」的判断，不接管装载——同一时刻仍只有一个 llama-server，
    所以这里不承诺两块卡各跑一个模型，只保证不把模型塞进已经被别人占满的卡。
    指定了 preferred 就尊重它，不再改派。
    """
    entries = ledger(devices, ram_free_mb=ram_free_mb)
    rows: list[dict[str, Any]] = []
    for idx, dev in enumerate(devices):
        dev_id = str(dev.get("id") or "")
        est = estimate(model_path, ctx, entries, dev_id)
        entry = next((e for e in entries if e.get("id") == dev_id), {})
        usable = int(entry.get("usable_mb") or 0)
        reserved = reserved_mb(dev_id)
        rows.append({
            "device_id": dev_id, "name": dev.get("name"), "kind": dev.get("kind"),
            "level": str(est.get("level") or "unknown"), "ngl": int(est.get("ngl") or 0),
            "layers": int(est.get("layers") or 0),
            "usable_mb": usable, "reserved_mb": reserved,
            "load": round(reserved / usable, 3) if usable else 0.0,
            "order": idx, "reason": str(est.get("reason") or ""),
        })

    if not rows:
        return {"device_id": "", "level": "cpu", "ngl": 0, "candidates": [],
                "ranking": [], "reason": "没有可用 GPU"}

    def _rank(r: dict[str, Any]) -> tuple:
        return (-_LEVEL_RANK.get(r["level"], 0), -r["ngl"], r["load"], r["order"])

    if preferred:
        hit = next((r for r in rows if r["device_id"] == preferred), None)
        if hit:
            others = sorted((r for r in rows if r is not hit), key=_rank)
            return {**hit, "candidates": rows, "pinned": True,
                    "ranking": [hit["device_id"]] + [r["device_id"] for r in others],
                    "reason": f"已指定设备 {preferred}，按其预算规划"}

    ranked = sorted(rows, key=_rank)
    best = ranked[0]
    reason = best["reason"]
    # 说明为什么没选其中一张更靠前的卡：被占满或放不下更多层
    skipped = [r for r in rows if r is not best and _LEVEL_RANK.get(r["level"], 0)
               < _LEVEL_RANK.get(best["level"], 0) and r["reserved_mb"]]
    if skipped:
        s = skipped[0]
        reason = (f"选 {best['device_id']}（{best['ngl']}/{best['layers']} 层）；"
                  f"{s['device_id']} 已占 {s['reserved_mb']}MB，放不下更多层")
    return {**best, "candidates": rows, "pinned": False,
            "ranking": [r["device_id"] for r in ranked], "reason": reason}


def plan(devices: list[dict[str, Any]], model_path: str | Path, ctx: int,
         policy: str = "auto", preferred: str = "", ram_free_mb: int = 0) -> dict[str, Any]:
    """对外的一行计划：用哪块、什么后端、几层、为什么。"""
    from . import inference_devices

    if not devices:
        return {"device_id": "", "backend": "cpu", "ngl": 0, "ctx": int(ctx),
                "reason": "没有可用 GPU，走 CPU", "level": "cpu", "confidence": "estimate",
                "need_gpu_mb": 0, "kv_mb": 0, "per_layer_mb": 0, "runtime_mb": 0,
                "layers": 0, "candidates": []}
    place = placement(devices, model_path, ctx, preferred=preferred,
                      ram_free_mb=ram_free_mb)
    dev = next((d for d in devices if d.get("id") == place["device_id"]), None) \
        or inference_devices.pick(devices, preferred)
    if not dev:
        return {"device_id": "", "backend": "cpu", "ngl": 0, "ctx": int(ctx),
                "reason": "没有可用 GPU，走 CPU", "level": "cpu", "confidence": "estimate",
                "need_gpu_mb": 0, "kv_mb": 0, "per_layer_mb": 0, "runtime_mb": 0,
                "layers": 0, "candidates": place.get("candidates") or []}
    if policy == "cpu":
        return {"device_id": dev["id"], "backend": "cpu", "ngl": 0, "ctx": int(ctx),
                "reason": "已指定 CPU 模式", "level": "cpu", "confidence": "estimate",
                "need_gpu_mb": 0, "kv_mb": 0, "per_layer_mb": 0, "runtime_mb": 0,
                "layers": 0, "candidates": place.get("candidates") or []}

    entries = ledger(devices, ram_free_mb=ram_free_mb)
    est = estimate(model_path, ctx, entries, dev["id"])
    backends = dev.get("backends") or {}
    # 后端优先级：Metal(Apple 统一内存) > SYCL(Intel) > Vulkan(跨厂商通用) > CUDA(NVIDIA 兜底)。
    # Vulkan 作为跨厂商通用栈优先于 CUDA，避免在没发 CUDA runtime 的构建上误判；
    # 只取设备能力里标注为真的后端，都不命中再落 CPU。ngl 为 0 时无论哪个后端都按 CPU 记。
    backend = "cpu"
    for candidate in ("metal", "sycl", "vulkan", "cuda"):
        if backends.get(candidate):
            backend = candidate
            break
    if not est.get("ngl"):
        backend = "cpu"
    return {
        "device_id": dev["id"], "backend": backend if est.get("ngl") else "cpu",
        "ngl": int(est.get("ngl") or 0), "ctx": int(ctx),
        "reason": place.get("reason") or est.get("reason") or "",
        "level": est.get("level") or "unknown",
        "confidence": est.get("confidence") or "estimate",
        "need_gpu_mb": int(est.get("need_gpu_mb") or 0),
        "kv_mb": int(est.get("kv_mb") or 0),
        "per_layer_mb": int(est.get("per_layer_mb") or 0),
        "runtime_mb": int(est.get("runtime_mb") or 0),
        "layers": int(est.get("layers") or 0),
        "candidates": place.get("candidates") or [],
        "ranking": place.get("ranking") or [],
    }
