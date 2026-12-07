"""创作中心：总开关 + 硬件/视频兼容矩阵 + 生成前资源预检。

三个约束写清楚：

- 总开关默认**关闭**。关着的时候，视觉模型不下载、本地出图引擎不启动；手动填了
  ComfyUI 地址照常能用（那是用户自己的决定），但系统不会替他去找模型。
- 预检只回答「这台机器跑不跑得动」，不承诺一定出得来。读不到显存就说读不到，
  不拿 0 冒充，也不假装能跑。
- 视频兼容矩阵里的数字是「官方最低显存」，按本机显存和内存逐项判定；云端模型不
  占本机显存，单独标注。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..config import load_config, MEDIA_DIR
from ..db import get_setting, set_setting

SETTING_KEY = "media.center_enabled"
DEFAULT_ENABLED = False

# 视频模型兼容矩阵：vram_gb / ram_gb 取官方或社区公认的最低值，宁高不低。
VIDEO_MATRIX: list[dict[str, Any]] = [
    {"key": "seedance", "label": "Seedance（火山方舟，云端）", "kind": "cloud",
     "vram_gb": 0, "ram_gb": 0, "model_keys": [],
     "note": "云端生成，本机不占显卡，按量计费；有网有 Key 就能用"},
    {"key": "wan21-t2v-1.3b", "label": "Wan2.1 文生视频 1.3B", "kind": "t2v",
     "vram_gb": 6, "ram_gb": 16, "model_keys": ["wan21-t2v-1.3b"],
     "note": "1.3B 小模型，480p 最稳；显存不够会退到 CPU，速度很慢"},
    {"key": "ltx-video", "label": "LTX-Video 2B", "kind": "t2v",
     "vram_gb": 8, "ram_gb": 16, "model_keys": ["ltx-video"],
     "note": "2B、出片快，768×512 起步；低于 8GB 显存容易爆"},
    {"key": "svd-xt", "label": "SVD-XT 图生视频", "kind": "i2v",
     "vram_gb": 10, "ram_gb": 16, "model_keys": ["svd-xt"],
     "note": "必须给参考图；14 帧短片段最稳"},
    {"key": "wan21-t2v-14b", "label": "Wan2.1 文生视频 14B", "kind": "t2v",
     "vram_gb": 16, "ram_gb": 32, "model_keys": ["wan21-t2v-14b"],
     "note": "14B 质量好但要 16GB 以上显存，建议 720p 以内"},
    {"key": "hunyuanvideo", "label": "HunyuanVideo 13B", "kind": "t2v",
     "vram_gb": 24, "ram_gb": 48, "model_keys": ["hunyuanvideo"],
     "note": "13B 大模型，24GB 显存算入门；消费级卡基本别想"},
    {"key": "mochi-1", "label": "Mochi 1", "kind": "t2v",
     "vram_gb": 24, "ram_gb": 48, "model_keys": ["mochi-1"],
     "note": "10B 级模型，24GB 显存起步"},
]

IMAGE_TIERS = [
    {"max_pixels": 512 * 512, "label": "512 档", "vram_mb": 1024},
    {"max_pixels": 768 * 768, "label": "768 档", "vram_mb": 2048},
    {"max_pixels": 1024 * 1024, "label": "1024 档", "vram_mb": 4096},
    {"max_pixels": 1536 * 1536, "label": "1536 档", "vram_mb": 8192},
]


async def enabled() -> bool:
    raw = await get_setting(SETTING_KEY, "1" if DEFAULT_ENABLED else "0")
    return str(raw or "0").strip().lower() in ("1", "true", "on", "yes")


async def set_enabled(value: bool) -> bool:
    await set_setting(SETTING_KEY, "1" if value else "0")
    return bool(value)


def _hardware() -> dict[str, Any]:
    """本机可用的显卡与内存；读不到就留空，不猜。"""
    out: dict[str, Any] = {"gpus": [], "vram_mb": 0, "ram_free_gb": 0.0,
                           "ram_total_gb": 0.0, "note": ""}
    try:
        from . import hardware, inference_devices

        prof = hardware.profile()
        out["ram_total_gb"] = round(float(prof.get("ram_total_gb") or 0), 1)
        out["ram_free_gb"] = round(float(prof.get("ram_free_gb") or 0), 1)
        scan = inference_devices.scan(prof) or {}
        for dev in scan.get("devices") or []:
            vram = int(((dev.get("memory") or {}).get("dedicated_mb") or 0))
            out["gpus"].append({"id": dev.get("id"), "name": dev.get("name"),
                                "kind": dev.get("kind"), "vram_mb": vram})
        if out["gpus"]:
            out["vram_mb"] = max(int(g["vram_mb"] or 0) for g in out["gpus"])
        if not out["gpus"]:
            out["note"] = "没有检测到可用显卡，只能走云端或 CPU"
    except Exception as exc:
        out["note"] = f"硬件信息读不到：{str(exc)[:100]}"
    return out


def _comfy_bases() -> list[str]:
    """所有可能的本机 ComfyUI 地址：配置里的 + 默认 8188。"""
    cfg = load_config()
    bases: list[str] = []
    for item in (cfg.get("image") or {}), (cfg.get("video") or {}):
        if isinstance(item, dict) and str(item.get("provider") or "") == "comfyui":
            base = str(item.get("base_url") or "").strip().rstrip("/")
            if base and base not in bases:
                bases.append(base)
    if "http://127.0.0.1:8188" not in bases:
        bases.append("http://127.0.0.1:8188")
    return bases


def _install_hint() -> dict[str, Any]:
    """本地 ComfyUI 目录与模型目录的现状，只读不装。"""
    cfg = load_config()
    root = str(cfg.get("platforms_dir") or "").strip()
    comfy_dir = (Path(root) / "comfyui") if root else None
    return {
        "comfy_dir": str(comfy_dir) if comfy_dir else "",
        "comfy_installed": bool(comfy_dir and comfy_dir.exists()),
        "models_dir": str(MEDIA_DIR),
        "models_dir_exists": MEDIA_DIR.exists(),
    }


async def status(*, probe: bool = True) -> dict[str, Any]:
    """创作中心当前状态：开关、引擎可达性、版本、硬件摘要。"""
    on = await enabled()
    bases = _comfy_bases()
    engine: dict[str, Any] = {"base_url": bases[0], "reachable": False, "version": "",
                              "queue": {"running": 0, "pending": 0}, "note": ""}
    if probe:
        try:
            import httpx

            from . import comfy_adapter

            async with httpx.AsyncClient(timeout=4) as client:
                info = await comfy_adapter.probe(client, bases[0], timeout=4)
            engine.update({"base_url": bases[0], "reachable": bool(info.get("ok")),
                           "version": info.get("version") or "",
                           "queue": info.get("queue") or engine["queue"],
                           "note": info.get("note") or ""})
        except Exception as exc:
            engine["note"] = f"探活失败：{str(exc)[:100]}"
    return {"enabled": on, "engine": engine, "hardware": _hardware(),
            "install": _install_hint(),
            "note": "总开关关着时不会下载视觉模型、不会启动本地出图引擎"}


def _image_need(width: int, height: int, steps: int) -> dict[str, Any]:
    pixels = max(1, int(width or 1024) * int(height or 1024))
    tier = next((t for t in IMAGE_TIERS if pixels <= t["max_pixels"]), IMAGE_TIERS[-1])
    need = int(tier["vram_mb"])
    if steps > 30:
        need += 512
    return {"vram_mb": need, "tier": tier["label"], "pixels": pixels, "steps": int(steps or 0)}


def precheck_image(width: int, height: int, steps: int = 20) -> dict[str, Any]:
    hw = _hardware()
    need = _image_need(width, height, steps)
    reasons: list[str] = []
    level = "ok"
    if not hw["gpus"]:
        level = "block"
        reasons.append("没有可用显卡，本机出图只能走 CPU，速度会非常慢")
    elif hw["vram_mb"] < need["vram_mb"] * 0.8:
        level = "block"
        reasons.append(f"这张图按 {need['tier']} 需要约 {need['vram_mb']}MB 显存，"
                       f"本机最大只有 {hw['vram_mb']}MB")
    elif hw["vram_mb"] < need["vram_mb"]:
        level = "warn"
        reasons.append(f"显存 {hw['vram_mb']}MB 略低于建议的 {need['vram_mb']}MB，"
                       "可能要降分辨率或开 --lowvram")
    if hw["ram_free_gb"] and hw["ram_free_gb"] < 4:
        level = "block" if level == "block" else "warn"
        reasons.append(f"可用内存只剩 {hw['ram_free_gb']}GB，加载模型容易失败")
    return {"ok": level != "block", "level": level, "kind": "image",
            "required": need, "hardware": hw, "reasons": reasons,
            "suggestions": [] if level == "ok" else
            ["换云端生图服务（OpenAI 兼容 / 即梦等）", "把比例或质量档调低一档",
             "关掉聊天占用的本机模型再试"]}


def precheck_video(width: int, height: int, seconds: int, model_key: str = "",
                   provider: str = "") -> dict[str, Any]:
    hw = _hardware()
    row = next((m for m in VIDEO_MATRIX if m["key"] == model_key), None)
    if row is None:
        # 云端服务（方舟 / OpenAI 兼容 / 通用）不占本机显存
        row = next((m for m in VIDEO_MATRIX if m["key"] == "seedance"), None)
    prov = (provider or "").lower()
    reasons: list[str] = []
    if prov in ("ark", "openai", "generic") or (row and row["kind"] == "cloud"):
        return {"ok": True, "level": "ok", "kind": "video", "model": row.get("key") if row else "",
                "required": {"vram_gb": 0, "ram_gb": 0}, "hardware": hw,
                "reasons": ["云端生成，不占本机显存"], "suggestions": []}

    vram_gb = round(hw["vram_mb"] / 1024.0, 1)
    need_v, need_r = int(row["vram_gb"]), int(row["ram_gb"])
    level = "ok"
    if not hw["gpus"]:
        level = "block"
        reasons.append("没有可用显卡，本机跑视频模型几乎不可能")
    elif vram_gb < need_v * 0.8:
        level = "block"
        reasons.append(f"{row['label']} 官方最低 {need_v}GB 显存，本机 {vram_gb}GB")
    elif vram_gb < need_v:
        level = "warn"
        reasons.append(f"显存 {vram_gb}GB 低于建议的 {need_v}GB，可能需要降分辨率或分段")
    if hw["ram_total_gb"] and hw["ram_total_gb"] < need_r:
        level = "block" if level == "block" else "warn"
        reasons.append(f"内存 {hw['ram_total_gb']}GB 低于建议的 {need_r}GB")
    if seconds > 5:
        reasons.append(f"{seconds} 秒片段比 3~5 秒更容易爆显存")
    return {"ok": level != "block", "level": level, "kind": "video", "model": row["key"],
            "required": {"vram_gb": need_v, "ram_gb": need_r}, "hardware": hw,
            "reasons": reasons or [f"{row['label']} 的硬件要求已满足"],
            "suggestions": [] if level == "ok" else
            ["先用云端视频（方舟 Seedance）把流程跑通", "换小模型：Wan2.1 1.3B 或 LTX-Video",
             "把时长压到 3~5 秒、分辨率降到 480p 附近"]}


def matrix() -> list[dict[str, Any]]:
    """视频兼容矩阵 + 本机逐项判定（给界面一次性画完）。"""
    hw = _hardware()
    vram_gb = round(hw["vram_mb"] / 1024.0, 1)
    out = []
    for row in VIDEO_MATRIX:
        item = dict(row)
        if row["kind"] == "cloud":
            item["verdict"] = "ok"
            item["reason"] = "云端，不占本机显卡"
        elif not hw["gpus"]:
            item["verdict"] = "block"
            item["reason"] = "没有可用显卡"
        elif vram_gb < row["vram_gb"] * 0.8:
            item["verdict"] = "block"
            item["reason"] = f"本机 {vram_gb}GB < 最低 {row['vram_gb']}GB"
        elif vram_gb < row["vram_gb"]:
            item["verdict"] = "warn"
            item["reason"] = f"本机 {vram_gb}GB 低于建议 {row['vram_gb']}GB"
        else:
            item["verdict"] = "ok"
            item["reason"] = "满足显存要求"
        out.append(item)
    return out


def precheck(kind: str, *, width: int = 1024, height: int = 1024, steps: int = 20,
             seconds: int = 0, model: str = "", provider: str = "") -> dict[str, Any]:
    if kind == "image":
        return precheck_image(width, height, steps)
    if kind == "video":
        return precheck_video(width, height, seconds, model_key=model, provider=provider)
    raise ValueError("预检只支持 image / video")
