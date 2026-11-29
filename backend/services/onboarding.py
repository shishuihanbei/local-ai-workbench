"""首次登录部署向导：硬件体检 + 平台 / 模型推荐 + 一键部署安装。

只回答三件事：
1. 这台机器是什么配置、大概能跑到什么级别；
2. 默认该装哪个平台、备选平台各自好在哪差在哪；
3. 对话主线用哪个模型，点一下就把平台装好、模型也拉下来。

提示只弹一次：判断依据存在 config.json 的 ``onboarding_done_users``（按用户 id），
同一台机器换人登录，各自看一次自己的账号；管理员在控制台里也能重置。

部署复用既有的 ``platform_deploy`` 管线（安装、启动、Ollama 拉模型），
这里不另造一套下载器，只把两步串起来并记录一个面向用户的进度。
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

from ..config import load_config, save_config
from .. import ollama_tags
from . import deploy_advice, hardware, platform_deploy, platforms

# 平台优缺点：写成普通用户看得懂的话，不用再看官方 README。
PLATFORM_BLURB: dict[str, dict[str, list[str]]] = {
    "ollama": {
        "pros": [
            "一条命令装好，模型按 tag 拉取，不用自己找 GGUF 文件",
            "OpenAI 兼容接口，换模型不用重启服务",
            "对话、写作、视觉、向量模型都能拉，知识库也能用",
        ],
        "cons": [
            "串行推理，几个人同时提问会排队",
            "并发和长上下文不如 vLLM，多人办公时偏慢",
            "工具调用偏保守，复杂 Agent 链路不如云端模型稳",
        ],
    },
    "llama.cpp": {
        "pros": [
            "纯 CPU 也能跑，没有独显的机器最轻",
            "完全离线，单个 GGUF 文件，控制力最强",
        ],
        "cons": [
            "一次只能加载一个模型，换模型要重启",
            "没有模型仓库，GGUF 要自己下载",
            "视觉模型需要 mmproj，当前未接入",
        ],
    },
    "vllm": {
        "pros": [
            "并发吞吐最高，适合多人同时用",
            "长上下文和批量推理更强",
        ],
        "cons": [
            "基本只支持 Linux + NVIDIA，Windows 要走 WSL2 / Docker",
            "依赖多、占空间大，装一次比较久",
            "单人日常使用收益不明显",
        ],
    },
    "lmstudio": {
        "pros": [
            "有图形界面，自己点模型最直观",
            "Windows / macOS 桌面体验好，适合试模型",
        ],
        "cons": [
            "后台常驻和无人值守不如 Ollama",
            "要求 CPU 支持 AVX2，老机器会直接启动失败",
            "接口和批量能力弱一些",
        ],
    },
}

WIZARD_PLATFORMS = ["ollama", "llama.cpp", "vllm", "lmstudio"]

_JOB: dict[str, Any] = {
    "running": False, "platform": "", "tag": "", "stage": "", "pct": 0,
    "msg": "", "ok": None, "error": "", "started_at": 0.0, "finished_at": 0.0,
}


def _done_users(cfg: dict | None = None) -> list[str]:
    raw = (cfg or load_config()).get("onboarding_done_users")
    return [str(x) for x in raw] if isinstance(raw, list) else []


def is_done(user: dict[str, Any]) -> bool:
    return str(user.get("id")) in _done_users()


def mark_done(user: dict[str, Any]) -> None:
    cfg = load_config()
    rows = _done_users(cfg)
    uid = str(user.get("id"))
    if uid and uid not in rows:
        cfg["onboarding_done_users"] = rows + [uid]
        save_config(cfg)


def reset() -> None:
    """控制台里“下次登录再弹一次”用。"""
    cfg = load_config()
    cfg["onboarding_done_users"] = []
    save_config(cfg)


def _hardware_block(prof: dict) -> dict[str, Any]:
    gpus = [g for g in (prof.get("gpus") or []) if not g.get("integrated")]
    disks = prof.get("disks") or []
    free = max((float(d.get("free_gb") or 0) for d in disks), default=0.0)
    return {
        "cpu": str(prof.get("cpu") or "未知"),
        "cores": int(prof.get("cores") or 0),
        "ram_total_gb": float(prof.get("ram_total_gb") or 0),
        "ram_free_gb": float(prof.get("ram_free_gb") or 0),
        "gpu": str(gpus[0].get("name") if gpus else ""),
        "gpu_more": len(gpus) > 1,
        "vram_gb": round(max((float(g.get("vram_mb") or 0) for g in gpus), default=0) / 1024, 1),
        "disk_free_gb": round(free, 1),
        "os": str(prof.get("os") or ""),
        "avx2": bool(prof.get("avx2")),
        "integrated_only": bool(prof.get("gpus")) and not gpus,
    }


def _model_card(opt: dict[str, Any], vr: float, ram: float) -> dict[str, Any]:
    size = float(opt.get("size_gb") or 0)
    need_vram = float(opt.get("min_vram") or 0)
    need_ram = float(opt.get("min_ram") or 0)
    cpu = str(opt.get("cpu") or "ok")
    fit = "good"
    if vr > 0:
        fit = "good" if vr >= need_vram * 1.35 else ("ok" if vr >= need_vram else "bad")
    elif cpu == "no":
        fit = "bad"
    elif cpu == "slow" or ram < need_ram:
        fit = "warn"
    pros = [f"体积约 {size:.1f}GB，{opt.get('note') or '按官方默认量化'}"]
    if vr > 0:
        pros.append(f"本机 {vr:.0f}GB 显存，够它吃下" if vr >= need_vram else f"需要 {need_vram:.0f}GB 显存")
    else:
        pros.append(f"纯 CPU 也能跑，内存需要 {need_ram:.0f}GB" if cpu == "ok" else "没有独显时只能勉强跑")
    cons = []
    if cpu == "no":
        cons.append("没有独立显卡不要选，CPU 跑不动")
    elif cpu == "slow":
        cons.append("纯 CPU 跑会明显变慢，只适合零星使用")
    if need_vram > vr > 0:
        cons.append(f"显存差 {need_vram - vr:.0f}GB，会退到内存跑，速度掉一个档")
    if size >= 10:
        cons.append(f"模型盘要留 {size + 2:.0f}GB 空间，下载也比较久")
    if not cons:
        cons.append("能力上限就这么大，超长文和复杂工具链不如更大的型号")
    return {
        "tag": str(opt.get("tag") or ""),
        "label": str(opt.get("label") or ""),
        "size_gb": size,
        "min_vram": need_vram,
        "min_ram": need_ram,
        "fit": fit,
        "pros": pros,
        "cons": cons,
    }


def overview(user: dict[str, Any]) -> dict[str, Any]:
    prof = hardware.profile()
    adv = deploy_advice.advice(prof)
    hw = _hardware_block(prof)
    scene = adv["models"]["scene"]
    # 显存不到 2GB 时按 CPU 模式算，和 deploy_advice 里的取法保持一致
    vr_raw = float(scene.get("vram_gb") or 0)
    vr = vr_raw if vr_raw >= 2 else 0.0
    ram = float(scene.get("ram_gb") or 0)

    primary_key = str((adv["platform"]["primary"] or {}).get("key") or "ollama")
    rows = []
    for key in WIZARD_PLATFORMS:
        meta = platforms.PLATFORMS[key]
        info = platform_deploy.detect(key)
        alt = next((a for a in adv["platform"]["alternatives"] if a.get("key") == key), {})
        blurb = PLATFORM_BLURB.get(key) or {"pros": [], "cons": []}
        rows.append({
            "key": key,
            "name": str(meta["name"]),
            "recommended": key == primary_key,
            "installed": bool(info.get("installed")),
            "healthy": bool(info.get("healthy")),
            "note": str(meta.get("note") or ""),
            "version": str(info.get("version") or ""),
            "path": str(info.get("path") or ""),
            "model_types": list(meta.get("model_types") or []),
            "when": str(alt.get("when") or ""),
            "reason": str(alt.get("reason") or ""),
            "pros": list(blurb["pros"]),
            "cons": list(blurb["cons"]),
        })

    # 本地已有的 tag：用来判断“平台已部署”时模型是不是也下好了
    try:
        local = ollama_tags.local_tags(platform_deploy.ollama_models_dir(load_config()))
    except Exception:
        local = []

    # 只取两条主线：通用助手 / 工具调用、对话写作；其余功能等装机后在控制台补拉。
    fn_map = {fn["id"]: fn for fn in deploy_advice.FUNCTIONS}
    wanted = ("agent", "text")
    groups = []
    for fn in adv["models"]["functions"]:
        if fn["id"] not in wanted:
            continue
        opts = []
        for o in fn_map.get(fn["id"], {}).get("options", []):
            card = _model_card(o, vr, ram)
            if card["tag"]:
                card["installed"] = bool(ollama_tags.tag_in(card["tag"], local))
                opts.append(card)
        default_tag = next((o["tag"] for o in opts if o["tag"] == fn["target"]),
                           opts[0]["tag"] if opts else "")
        groups.append({
            "id": fn["id"], "label": fn["label"], "why": fn["why"],
            "recommended_tag": default_tag,
            "reason": fn.get("reason") or "",
            "options": opts,
        })

    default_model = str((adv["platform"]["primary"] or {}).get("model") or "")
    if not any(o["tag"] == default_model for g in groups for o in g["options"]):
        default_model = (groups[0]["recommended_tag"] if groups else "")

    return {
        "show": bool(user.get("role") == "admin") and not is_done(user),
        "done": is_done(user),
        "hardware": hw,
        "grade": adv["grade"],
        "warnings": list((adv["platform"] or {}).get("warnings") or []),
        "platform": {
            "recommended": primary_key,
            "primary_reason": str((adv["platform"]["primary"] or {}).get("reason") or ""),
            "context": (adv["platform"]["primary"] or {}).get("context"),
            "quant": (adv["platform"]["primary"] or {}).get("quant"),
            "options": rows,
        },
        "models": {"groups": groups, "default_tag": default_model},
        "job": job_snapshot(),
    }


def job_snapshot() -> dict[str, Any]:
    item = dict(_JOB)
    key = item.get("platform") or ""
    if key:
        item["deploy_state"] = platform_deploy.get_state(key)
    tag = item.get("tag") or ""
    if tag:
        item["pull_state"] = platform_deploy.pull_state(tag)
    return item


async def _wait_pull(tag: str, timeout: float = 6 * 3600, stall: float = 600) -> dict[str, Any]:
    """等模型拉完；长时间没有任何进展就当作卡住，让用户点重试（分片会续传）。"""
    deadline = time.time() + timeout
    last_sig: tuple[int, int, str] | None = None
    last_move = time.time()
    while time.time() < deadline:
        st = platform_deploy.pull_state(tag)
        if not st.get("running"):
            return st
        sig = (int(st.get("bytes") or 0), int(st.get("pct") or 0), str(st.get("step") or ""))
        if sig != last_sig:
            last_sig, last_move = sig, time.time()
        elif time.time() - last_move > stall:
            return {**st, "running": False, "ok": False,
                    "error": (f"下载 {int(stall // 60)} 分钟没有任何进展，看起来卡住了；"
                              "已经下载的分片保留着，点“重试部署”会接着下")}
        await asyncio.sleep(2)
    return platform_deploy.pull_state(tag)


async def _run(platform_key: str, tag: str) -> None:
    name = platforms.PLATFORMS.get(platform_key, {}).get("name", platform_key)
    try:
        _JOB.update(running=True, ok=None, platform=platform_key, tag=tag, stage="deploy",
                    pct=6, msg=f"正在准备 {name}", error="",
                    started_at=time.time(), finished_at=0.0)
        info = platform_deploy.detect(platform_key)
        if platform_key == "llama.cpp":
            # llama.cpp 装完需要 GGUF，向导里只把程序装好，模型留给「模型」页。
            res = await platform_deploy.deploy(platform_key)
        elif info.get("installed") and not info.get("healthy"):
            res = await platform_deploy.start(platform_key)
            if not res.get("ok"):
                res = await platform_deploy.deploy(platform_key)
        elif info.get("installed"):
            res = {"ok": True, "msg": f"{name} 已安装"}
        else:
            res = await platform_deploy.deploy(platform_key)
        if not res.get("ok"):
            raise RuntimeError(str(res.get("msg") or "部署失败"))

        if tag and platform_key == "ollama":
            _JOB.update(stage="pull", pct=45, msg=f"正在拉取模型 {tag}")
            r = await platform_deploy.ollama_pull(tag)
            if not r.get("ok"):
                raise RuntimeError(str(r.get("msg") or "模型拉取失败"))
            _JOB.update(pct=60, msg=f"正在下载模型 {tag}，完成后会自动出现在模型下拉")
            st = await _wait_pull(tag)
            if st.get("ok") is False or st.get("error"):
                raise RuntimeError(str(st.get("error") or "模型下载失败"))
        _JOB.update(running=False, ok=True, stage="done", pct=100,
                    msg=f"{name} 已就绪" + (f"，模型 {tag} 已下载" if tag else ""),
                    finished_at=time.time())
    except Exception as exc:  # 失败原因要说人话，前端直接展示
        _JOB.update(running=False, ok=False, stage="failed", error=str(exc),
                    msg=f"部署没完成：{exc}", finished_at=time.time())


def deploy(platform_key: str, tag: str = "") -> dict[str, Any]:
    if _JOB.get("running"):
        return {"ok": False, "msg": "上一次部署还在进行，等它跑完再试"}
    if platform_key not in WIZARD_PLATFORMS:
        return {"ok": False, "msg": "这个平台不在向导里，可到控制台部署页处理"}
    tag = str(tag or "").strip()[:80]
    asyncio.create_task(_run(platform_key, tag))
    return {"ok": True, "msg": f"已开始部署 {platforms.PLATFORMS[platform_key]['name']}" +
                                (f"，随后拉取 {tag}" if tag else "")}
