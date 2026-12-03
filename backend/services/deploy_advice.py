"""按本机硬件给出部署平台与模型推荐。

这里不替代管理员的选择，只回答三个问题：
1. 这台机器大概能跑到什么级别；
2. 默认该装哪个平台；
3. 现有功能（对话、工具调用、代码、视觉、OCR、向量、重排、绘图、视频、语音）分别推荐哪个模型。
"""
from __future__ import annotations

from typing import Any

# 每个功能一条推荐链。options 按能力从低到高排列，min_vram / min_ram 是“能比较舒服跑起来”的线。
# cpu 表示纯 CPU 是否可行：ok=能日常用，slow=能跑但很慢，no=不要用 CPU。
FUNCTIONS: list[dict[str, Any]] = [
    {
        "id": "agent",
        "label": "通用助手 / 工具调用",
        "why": "通用助手要模型能发起工具调用，并保留推理过程。Qwen3 系列对中文、工具调用和推理链支持最均衡。",
        "engine": "Ollama",
        "action": "ollama_pull",
        "options": [
            {"tag": "qwen3:1.7b", "label": "Qwen3-1.7B", "size_gb": 1.4, "min_vram": 2, "min_ram": 4,
             "cpu": "ok", "role": "entry", "note": "最低配兜底，只适合短问答和简单工具调用"},
            {"tag": "qwen3:4b", "label": "Qwen3-4B", "size_gb": 2.6, "min_vram": 4, "min_ram": 8,
             "cpu": "ok", "role": "entry", "note": "低配首选，日常对话和轻量 Agent 够用"},
            {"tag": "qwen3:8b", "label": "Qwen3-8B", "size_gb": 5.2, "min_vram": 6, "min_ram": 12,
             "cpu": "ok", "role": "daily", "note": "工具调用、中文对话和长任务最均衡，建议默认"},
            {"tag": "qwen3:14b", "label": "Qwen3-14B", "size_gb": 9.0, "min_vram": 10, "min_ram": 16,
             "cpu": "slow", "role": "quality", "note": "写报告、复杂工具链更稳，速度比 8B 慢"},
            {"tag": "qwen3:30b-a3b", "label": "Qwen3-30B-A3B", "size_gb": 19.0, "min_vram": 18, "min_ram": 32,
             "cpu": "no", "role": "quality", "note": "30B MoE / 3B 激活，显存够时速度快、质量高"},
            {"tag": "qwen3:32b", "label": "Qwen3-32B", "size_gb": 20.0, "min_vram": 20, "min_ram": 32,
             "cpu": "no", "role": "max", "note": "高质量上限，24GB 显存可跑但速度一般"},
        ],
    },
    {
        "id": "text",
        "label": "对话 / 办公写作",
        "why": "写方案、总结、教案、PPT/Word 大纲都走这条线。8B 是日常甜点，14B 以上适合长文和正式材料。",
        "engine": "Ollama",
        "action": "ollama_pull",
        "options": [
            {"tag": "qwen3:4b", "label": "Qwen3-4B", "size_gb": 2.6, "min_vram": 4, "min_ram": 8,
             "cpu": "ok", "role": "entry", "note": "低配可用，短文本和简单整理"},
            {"tag": "qwen3:8b", "label": "Qwen3-8B", "size_gb": 5.2, "min_vram": 6, "min_ram": 12,
             "cpu": "ok", "role": "daily", "note": "中文写作、总结和日常问答的默认选择"},
            {"tag": "qwen3:14b", "label": "Qwen3-14B", "size_gb": 9.0, "min_vram": 10, "min_ram": 16,
             "cpu": "slow", "role": "quality", "note": "长文、报告、课件大纲更稳，显存 10GB 起"},
            {"tag": "qwen3:32b", "label": "Qwen3-32B", "size_gb": 20.0, "min_vram": 20, "min_ram": 32,
             "cpu": "no", "role": "max", "note": "桌面级高质量写作，24GB 显存优先"},
        ],
    },
    {
        "id": "code",
        "label": "代码 / 脚本",
        "why": "代码补全、解释和重构用专用 Coder 模型，比通用对话模型更稳，且不会挤占通用助手的上下文。",
        "engine": "Ollama",
        "action": "ollama_pull",
        "options": [
            {"tag": "qwen2.5-coder:1.5b", "label": "Qwen2.5-Coder-1.5B", "size_gb": 1.0, "min_vram": 2, "min_ram": 4,
             "cpu": "ok", "role": "entry", "note": "低配补全，复杂重构不要指望"},
            {"tag": "qwen2.5-coder:7b", "label": "Qwen2.5-Coder-7B", "size_gb": 4.7, "min_vram": 6, "min_ram": 12,
             "cpu": "ok", "role": "daily", "note": "日常写脚本、读代码、改 bug 的默认选择"},
            {"tag": "qwen2.5-coder:14b", "label": "Qwen2.5-Coder-14B", "size_gb": 9.0, "min_vram": 10, "min_ram": 16,
             "cpu": "slow", "role": "quality", "note": "多文件重构和复杂逻辑更稳"},
            {"tag": "qwen3-coder:30b", "label": "Qwen3-Coder-30B-A3B", "size_gb": 19.0, "min_vram": 20, "min_ram": 32,
             "cpu": "no", "role": "max", "note": "30B MoE，长上下文和多文件工程"},
        ],
    },
    {
        "id": "vision",
        "label": "看图 / 图片问答",
        "why": "用户端粘贴截图、读图表走视觉模型。Ollama 的 qwen2.5vl 系列可以直接拉取，不需要另装 Transformers。",
        "engine": "Ollama",
        "action": "ollama_pull",
        "options": [
            {"tag": "qwen2.5vl:3b", "label": "Qwen2.5-VL-3B", "size_gb": 3.2, "min_vram": 4, "min_ram": 8,
             "cpu": "slow", "role": "entry", "note": "低配看图、OCR 和简单图表"},
            {"tag": "qwen2.5vl:7b", "label": "Qwen2.5-VL-7B", "size_gb": 6.0, "min_vram": 8, "min_ram": 16,
             "cpu": "no", "role": "daily", "note": "截图、表格和复杂图表理解，视觉默认"},
            {"tag": "llama3.2-vision:11b", "label": "Llama-3.2-Vision-11B", "size_gb": 7.8, "min_vram": 10, "min_ram": 16,
             "cpu": "no", "role": "quality", "note": "英文图片描述和文档理解更稳"},
        ],
    },
    {
        "id": "ocr",
        "label": "OCR / PDF 解析",
        "why": "扫描件、发票、教材 PDF 的版面、表格和公式，专用 OCR 比通用视觉模型更准；PaddleOCR 在 CPU 上也能跑。",
        "engine": "PaddleOCR / MinerU",
        "action": "models_page",
        "options": [
            {"model": "paddleocr", "label": "PaddleOCR", "size_gb": 0.4, "min_vram": 0, "min_ram": 4,
             "cpu": "ok", "role": "entry", "note": "中文 OCR、表格和版面分析，CPU 可跑"},
            {"model": "got-ocr2", "label": "GOT-OCR2.0", "size_gb": 1.5, "min_vram": 6, "min_ram": 12,
             "cpu": "no", "role": "daily", "note": "公式、表格和手写识别更全"},
            {"model": "mineru", "label": "MinerU", "size_gb": 6.0, "min_vram": 8, "min_ram": 16,
             "cpu": "slow", "role": "quality", "note": "PDF 版面还原、公式表格提取，长文档首选"},
        ],
    },
    {
        "id": "embedding",
        "label": "知识库向量检索",
        "why": "知识库/资料库的语义检索。中文和多语言优先 bge-m3，英文长文本可用 nomic-embed-text。",
        "engine": "Ollama / SentenceTransformers",
        "action": "ollama_pull",
        "options": [
            {"tag": "nomic-embed-text", "label": "Nomic Embed Text v1.5", "size_gb": 0.3, "min_vram": 1, "min_ram": 4,
             "cpu": "ok", "role": "entry", "note": "英文和长文本，体积最小"},
            {"tag": "bge-m3", "label": "BGE-M3", "size_gb": 1.2, "min_vram": 2, "min_ram": 8,
             "cpu": "ok", "role": "daily", "note": "中文、多语言、稀疏+稠密检索，默认推荐"},
        ],
    },
    {
        "id": "rerank",
        "label": "检索结果重排",
        "why": "知识库召回后做重排，能明显减少答非所问。这个能力 Ollama 不直接提供，走 SentenceTransformers。",
        "engine": "SentenceTransformers",
        "action": "models_page",
        "options": [
            {"model": "bge-reranker-large", "label": "BGE Reranker Large", "size_gb": 1.3, "min_vram": 2, "min_ram": 8,
             "cpu": "ok", "role": "daily", "note": "中文重排经典模型，CPU 可跑"},
            {"model": "bge-reranker-v2-m3", "label": "BGE Reranker v2-m3", "size_gb": 2.3, "min_vram": 4, "min_ram": 12,
             "cpu": "slow", "role": "quality", "note": "多语言重排，和 BGE-M3 配套"},
        ],
    },
    {
        "id": "image",
        "label": "文生图 / 绘图",
        "why": "海报、插画和封面。8GB 显存从 SDXL 起，12GB 以上再考虑 FLUX / Kolors。",
        "engine": "ComfyUI / Diffusers",
        "action": "models_page",
        "options": [
            {"model": "sd15", "label": "Stable Diffusion 1.5", "size_gb": 3.5, "min_vram": 4, "min_ram": 8,
             "cpu": "no", "role": "entry", "note": "低显存可跑，生态和 LoRA 最全"},
            {"model": "sdxl-base", "label": "SDXL Base 1.0", "size_gb": 7.0, "min_vram": 8, "min_ram": 16,
             "cpu": "no", "role": "daily", "note": "1024 分辨率通用底座，8GB 显存起"},
            {"model": "kolors", "label": "Kolors", "size_gb": 12.0, "min_vram": 12, "min_ram": 24,
             "cpu": "no", "role": "quality", "note": "中文提示词理解好，12GB 显存起"},
            {"model": "flux1-dev", "label": "FLUX.1-dev", "size_gb": 22.0, "min_vram": 16, "min_ram": 32,
             "cpu": "no", "role": "max", "note": "高质量文生图，16GB 显存建议开 offload"},
        ],
    },
    {
        "id": "video",
        "label": "视频生成",
        "why": "短视频和动态素材。视频生成吃显存，低于 8GB 不建议在本机跑。",
        "engine": "ComfyUI / Diffusers",
        "action": "models_page",
        "options": [
            {"model": "ltx-video", "label": "LTX-Video", "size_gb": 8.0, "min_vram": 8, "min_ram": 16,
             "cpu": "no", "role": "entry", "note": "生成速度快，适合短视频和草稿"},
            {"model": "cogvideox-5b", "label": "CogVideoX-5B", "size_gb": 12.0, "min_vram": 12, "min_ram": 24,
             "cpu": "no", "role": "daily", "note": "质量和速度平衡，12GB 显存起"},
            {"model": "wan21-t2v-14b", "label": "Wan2.1-T2V-14B", "size_gb": 28.0, "min_vram": 24, "min_ram": 32,
             "cpu": "no", "role": "quality", "note": "阿里万相 14B，24GB 显存起"},
        ],
    },
    {
        "id": "asr",
        "label": "语音识别 ASR",
        "why": "会议录音、口播转写。中文短音频用 SenseVoice，多语言和长音频用 Whisper large-v3。",
        "engine": "FunASR / faster-whisper",
        "action": "models_page",
        "options": [
            {"model": "sensevoice-small", "label": "SenseVoice Small", "size_gb": 0.5, "min_vram": 0, "min_ram": 4,
             "cpu": "ok", "role": "daily", "note": "中文识别快，CPU 可跑，支持语种和情绪"},
            {"model": "whisper-large-v3", "label": "Whisper Large v3", "size_gb": 3.0, "min_vram": 8, "min_ram": 16,
             "cpu": "slow", "role": "quality", "note": "多语言和长音频，准确率更高"},
        ],
    },
    {
        "id": "tts",
        "label": "语音合成 TTS",
        "why": "把文稿转成口播。中文音色优先 CosyVoice2，英文轻量场景用 Kokoro。",
        "engine": "FunASR / Kokoro",
        "action": "models_page",
        "options": [
            {"model": "kokoro-82m", "label": "Kokoro-82M", "size_gb": 0.3, "min_vram": 0, "min_ram": 4,
             "cpu": "ok", "role": "entry", "note": "超轻量英文 TTS，CPU 可跑"},
            {"model": "cosyvoice2", "label": "CosyVoice2-0.5B", "size_gb": 2.0, "min_vram": 8, "min_ram": 16,
             "cpu": "slow", "role": "daily", "note": "中文音色自然，支持音色克隆"},
        ],
    },
]


def _vram_gb(prof: dict) -> tuple[float, str]:
    gpus = [g for g in (prof.get("gpus") or []) if not g.get("integrated")]
    if not gpus:
        return 0.0, ""
    best = max(gpus, key=lambda g: float(g.get("vram_mb") or 0))
    return round(float(best.get("vram_mb") or 0) / 1024, 1), str(best.get("name") or "")


def _ledger_devices(prof: dict) -> tuple[float, str, float, bool]:
    """优先用 0.12.0 的设备账本；没有再退回旧的注册表口径。

    返回 (独显可用 GB, 独显名, 核显可用共享 GB, 是否只有核显)。
    核显的共享内存和系统 RAM 是同一笔钱，不拿来冒充独立显存档位。
    """
    entries = prof.get("gpu_ledger") or []
    if not entries:
        vram, gpu = _vram_gb(prof)
        return vram, gpu, 0.0, False
    discrete = [e for e in entries if e.get("kind") == "discrete"]
    integrated = [e for e in entries if e.get("kind") == "integrated"]
    if discrete:
        best = max(discrete, key=lambda e: int(e.get("usable_mb") or 0))
        shared = 0.0
        if integrated:
            shared = round(max(int(e.get("usable_mb") or 0) for e in integrated) / 1024, 1)
        return round(int(best.get("usable_mb") or 0) / 1024, 1), str(best.get("name") or ""), shared, False
    if integrated:
        best = max(integrated, key=lambda e: int(e.get("usable_mb") or 0))
        name = str(best.get("name") or "")
        return 0.0, f"{name}（核显）" if name else "核显", round(int(best.get("usable_mb") or 0) / 1024, 1), True
    return 0.0, "", 0.0, False


def _scene(prof: dict) -> dict[str, Any]:
    vram, gpu, shared_vram, gpu_shared = _ledger_devices(prof)
    ram = float(prof.get("ram_total_gb") or 0)
    free_ram = float(prof.get("ram_free_gb") or 0)
    disk = max((float(d.get("free_gb") or 0) for d in (prof.get("disks") or [])), default=0)
    return {"vram": vram, "gpu_vram": vram if vram >= 2 else 0, "gpu": gpu,
            "shared_vram": shared_vram, "gpu_shared": gpu_shared,
            "ram": ram, "free_ram": free_ram, "disk": disk,
            "cores": int(prof.get("cores") or 0), "avx2": bool(prof.get("avx2")),
            "os": str(prof.get("os") or "")}


def grade(prof: dict) -> dict[str, Any]:
    s = _scene(prof)
    vram, ram = s["vram"], s["ram"]
    if vram >= 24:
        level, label, score = "S", "很强", 96
        text = f"{s['gpu']} {vram:.0f}GB 显存 + {ram:.0f}GB 内存：可跑 14B/32B、FLUX、Wan 14B，多模态也能上。"
    elif vram >= 16:
        level, label, score = "A", "强", 88
        text = f"{s['gpu']} {vram:.0f}GB 显存：14B 日常、30B MoE 可跑，绘图到 FLUX/RTX 级。"
    elif vram >= 10:
        level, label, score = "B+", "够用", 78
        text = f"{vram:.0f}GB 显存：8B 常驻、14B 可跑，绘图到 SDXL/Kolors。"
    elif vram >= 8:
        level, label, score = "B", "够用", 70
        text = f"{vram:.0f}GB 显存：8B / 7B 最合适，SDXL、LTX-Video 可以试。"
    elif vram >= 6:
        level, label, score = "C+", "入门", 60
        text = f"{vram:.0f}GB 显存：建议 4B-7B，视觉用 3B，绘图只建议 SD1.5。"
    elif vram >= 4:
        level, label, score = "C", "入门", 52
        text = f"{vram:.0f}GB 显存：4B 模型和 SD1.5 可跑，视频和多模态偏吃力。"
    elif ram >= 16:
        level, label, score = "D+", "CPU 可用", 40
        if s["gpu_shared"]:
            detail = f"核显 {s['gpu']} 与系统内存共用一笔预算；"
        elif s["gpu"] and vram:
            detail = f"{s['gpu']} 只有 {vram:.0f}GB 显存，按 CPU 使用；"
        else:
            detail = "无独显；"
        text = f"{detail}{ram:.0f}GB 内存：CPU 跑 4B-8B，速度慢但能完成短任务；不建议视频生成。"
    else:
        level, label, score = "D", "吃紧", 28
        if s["gpu_shared"]:
            detail = f"核显 {s['gpu']} 共享内存，"
        elif s["gpu"] and vram:
            detail = f"{s['gpu']} 只有 {vram:.0f}GB 显存，"
        else:
            detail = ""
        text = f"{detail}内存 {ram:.0f}GB：只建议 1.7B-4B 小模型，长任务容易卡。"
    if s["disk"] and s["disk"] < 10:
        text += f" 模型盘只剩 {s['disk']:.0f}GB，先清空间再拉模型。"
    return {"level": level, "label": label, "score": score, "text": text}


def _pick(options: list[dict], s: dict) -> tuple[dict, str, str]:
    """按硬件选首选。

    GPU 机器按显存选；纯 CPU 机器只选标注 cpu=ok 的模型，避免把“能加载”误当成“能用”。
    role=max 只作为上限备选，不直接当每日推荐。
    """
    usable = []
    for o in options:
        ram_ok = s["ram"] >= float(o.get("min_ram") or 0)
        if s["gpu_vram"] > 0:
            if s["gpu_vram"] >= float(o.get("min_vram") or 0) and ram_ok:
                usable.append((float(o.get("min_vram") or 0), o, "gpu"))
        elif o.get("cpu") == "ok" and ram_ok:
            usable.append((float(o.get("min_ram") or 0), o, "cpu"))
    if not usable and s["gpu_vram"] == 0:
        # CPU 机器没有 ok 档时，退到 slow 档，并明确标成“勉强”
        for o in options:
            if o.get("cpu") == "slow" and s["ram"] >= float(o.get("min_ram") or 0):
                usable.append((float(o.get("min_ram") or 0), o, "cpu"))
    daily = [x for x in usable if x[1].get("role") != "max"] or usable
    if not daily:
        return options[0], "bad", "cpu"
    chosen = max(daily, key=lambda x: (x[0], x[1].get("role") == "quality"))
    o, mode = chosen[1], chosen[2]
    if mode == "gpu":
        ratio = s["gpu_vram"] / max(float(o.get("min_vram") or 1), 1)
        fit = "good" if ratio >= 1.35 else ("ok" if ratio >= 1.1 else "warn")
    else:
        fit = "warn" if o.get("cpu") == "slow" else "ok"
    return o, fit, mode


def recommend(prof: dict) -> dict[str, Any]:
    s = _scene(prof)
    out = []
    for fn in FUNCTIONS:
        o, fit, mode = _pick(fn["options"], s)
        alt = [x for x in fn["options"] if x is not o][-2:]
        if o.get("tag"):
            target = o["tag"]
            engine = "Ollama"
            action = fn.get("action") or "ollama_pull"
        else:
            target = o.get("model") or ""
            engine = fn.get("engine") or o.get("engine") or "独立引擎"
            action = "models_page" if o.get("min_vram", 0) >= 4 else "install_engine"
        if fit == "bad":
            reason = f"本机 {s['vram']:.0f}GB 显存 / {s['ram']:.0f}GB 内存低于这个功能的最低线，建议先升级硬件或用云端。"
        elif fit == "warn":
            reason = f"{o.get('note', '')}；本机只能算勉强可用，建议先用低一档的模型，或只在需要时启动。"
        else:
            reason = o.get("note", "")
        out.append({
            "id": fn["id"], "label": fn["label"], "why": fn["why"],
            "engine": engine, "target": target,
            "label_model": o.get("label") or target,
            "size_gb": o.get("size_gb") or 0,
            "min_vram": o.get("min_vram") or 0,
            "min_ram": o.get("min_ram") or 0,
            "fit": fit,
            "reason": reason,
            "action": action,
            "alternates": [{"target": x.get("tag") or x.get("model") or "", "label": x.get("label") or "",
                            "fit": "ok" if s["gpu_vram"] >= float(x.get("min_vram") or 0) or
                                   (s["gpu_vram"] == 0 and x.get("cpu") in ("ok", "slow") and s["ram"] >= float(x.get("min_ram") or 0))
                            else "bad"} for x in alt],
        })
    return {"functions": out, "scene": {
        "vram_gb": s["gpu_vram"] or s["vram"], "gpu": s["gpu"], "gpu_shared": s["gpu_shared"],
        "shared_vram_gb": s["shared_vram"], "ram_gb": s["ram"], "free_ram_gb": s["free_ram"],
        "disk_free_gb": s["disk"], "cores": s["cores"], "avx2": s["avx2"],
    }}


def platform_advice(prof: dict) -> dict[str, Any]:
    s = _scene(prof)
    vram = s["gpu_vram"]
    gpu = s["gpu"] or "无独显"
    if vram >= 18:
        model = "qwen3:30b-a3b"
    elif vram >= 10:
        model = "qwen3:14b"
    elif s["ram"] >= 12:
        model = "qwen3:8b"
    elif s["ram"] >= 8:
        model = "qwen3:4b"
    else:
        model = "qwen3:1.7b"
    return {
        "primary": {
            "key": "ollama", "name": "Ollama",
            "reason": "一条命令装好、模型按 tag 拉取、OpenAI 兼容；模型切换不需要重启进程，普通部署首选。",
            "model": model,
            "quant": "Q4_K_M（Ollama 默认标签）",
            "context": 32768 if vram >= 18 else (16384 if vram >= 10 else 8192),
            "concurrency": "1-2 路（Ollama 串行，够个人和小团队）",
        },
        "alternatives": [
            {"key": "llama.cpp", "name": "llama.cpp", "when": "无独显、已有 GGUF、纯离线单模型",
             "reason": f"{gpu} 的机器用 llama.cpp 更轻，但一次只能加载一个模型，切换要重启。"},
            {"key": "vllm", "name": "vLLM", "when": "Linux + NVIDIA 16GB 以上、多人并发",
             "reason": "需要 8 路以上并发时再用；Windows 和 AMD 显卡不要选。"},
            {"key": "lmstudio", "name": "LM Studio", "when": "想用桌面图形界面自己点模型",
             "reason": "适合桌面用户试模型；后台常驻和无人值守不如 Ollama。"},
        ],
        "warnings": [
            w for w in [
                "模型盘剩余不足 20GB，建议先清理旧模型" if s["disk"] and s["disk"] < 20 else "",
                "CPU 不支持 AVX2，LM Studio 可能无法启动"
                if not s["avx2"] and "arm" not in s["os"].lower() else "",
                "内存低于 8GB，建议只拉 1.7B/4B 模型" if s["ram"] < 8 else "",
                "显存低于 4GB，优先 CPU 推理，别强行上视觉/视频" if 0 < s["vram"] < 4 else "",
                "核显与系统内存共用一笔预算，大模型会挤占可用内存" if s["gpu_shared"] else "",
            ] if w
        ],
    }


def advice(prof: dict) -> dict[str, Any]:
    return {"grade": grade(prof), "platform": platform_advice(prof), "models": recommend(prof)}
