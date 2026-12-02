"""语音合成（Edge TTS），生成 mp3 供前端播放。"""
from __future__ import annotations

import asyncio
import time
import uuid
from pathlib import Path

from ..config import AUDIO_DIR, load_config

VOICES = [
    # (分组, 值, 名称)
    ("普通话 · 女声", "zh-CN-XiaoxiaoNeural", "晓晓 · 自然亲切"),
    ("普通话 · 女声", "zh-CN-XiaoyiNeural", "晓伊 · 温柔"),
    ("普通话 · 女声", "zh-CN-XiaochenNeural", "晓辰 · 知性"),
    ("普通话 · 女声", "zh-CN-XiaohanNeural", "晓涵 · 沉稳"),
    ("普通话 · 女声", "zh-CN-XiaomengNeural", "晓梦 · 活泼"),
    ("普通话 · 女声", "zh-CN-XiaomoNeural", "晓墨 · 情感丰富"),
    ("普通话 · 女声", "zh-CN-XiaoruiNeural", "晓睿 · 大气"),
    ("普通话 · 女声", "zh-CN-XiaoxuanNeural", "晓萱 · 干练"),
    ("普通话 · 女声", "zh-CN-XiaoyanNeural", "晓颜 · 柔美"),
    ("普通话 · 男声", "zh-CN-YunxiNeural", "云希 · 阳光少年"),
    ("普通话 · 男声", "zh-CN-YunjianNeural", "云健 · 播音解说"),
    ("普通话 · 男声", "zh-CN-YunyangNeural", "云扬 · 新闻播报"),
    ("普通话 · 男声", "zh-CN-YunxiaNeural", "云夏 · 少年音"),
    ("普通话 · 男声", "zh-CN-YunzeNeural", "云泽 · 成熟稳重"),
    ("方言 · 港台", "zh-HK-HiuMaanNeural", "晓曼 · 粤语女声"),
    ("方言 · 港台", "zh-HK-WanLungNeural", "云龙 · 粤语男声"),
    ("方言 · 港台", "zh-TW-HsiaoChenNeural", "晓臻 · 台湾腔女声"),
    ("方言 · 东北", "zh-CN-liaoning-XiaobeiNeural", "晓北 · 东北话女声"),
    ("方言 · 陕西", "zh-CN-shaanxi-XiaoniNeural", "晓妮 · 陕西话女声"),
    ("多语言", "en-US-AvaMultilingualNeural", "Ava · 多语言女声"),
    ("多语言", "en-US-AndrewMultilingualNeural", "Andrew · 多语言男声"),
]

AUDIO_TTL = 3600


async def synthesize(text: str, voice: str | None = None) -> dict:
    import edge_tts
    cfg = load_config()
    voice = voice or cfg.get("tts_voice") or VOICES[0][1]
    text = (text or "").strip()
    if not text:
        raise ValueError("文本为空")
    text = text[:2000]
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}.mp3"
    path = AUDIO_DIR / name
    communicate = edge_tts.Communicate(text, voice=voice)
    await asyncio.wait_for(communicate.save(str(path)), timeout=30)
    size = path.stat().st_size
    if size < 1024:
        path.unlink(missing_ok=True)
        raise RuntimeError("合成结果异常（空文件）")
    duration = 0.0
    try:
        import mutagen.mp3
        duration = float(mutagen.mp3.MP3(str(path)).info.length)
    except Exception:
        duration = round(size / 24000, 1)
    _cleanup()
    return {"file": name, "url": f"/api/tts/audio/{name}", "duration": round(duration, 2),
            "voice": voice, "bytes": size}


def _cleanup() -> None:
    now = time.time()
    for p in AUDIO_DIR.glob("*.mp3"):
        try:
            if now - p.stat().st_mtime > AUDIO_TTL:
                p.unlink()
        except Exception:
            pass


def audio_path(name: str) -> Path | None:
    if not name.endswith(".mp3") or "/" in name or "\\" in name:
        return None
    p = AUDIO_DIR / name
    return p if p.exists() else None


# ---------------------------------------------------------------- 本地兜底（Windows SAPI）
# Edge TTS 走的是微软消费版接口，被限流或网络不通时 403；本地 SAPI 虽然音色少，
# 但离线可用，能保证「语音生成」这条路不断。
SAPI_VOICE_MAP = {
    "zh-CN-XiaoxiaoNeural": "Microsoft Huihui",
    "zh-CN-XiaoyiNeural": "Microsoft Huihui",
    "zh-CN-XiaochenNeural": "Microsoft Huihui",
    "zh-CN-XiaohanNeural": "Microsoft Huihui",
    "zh-CN-XiaomengNeural": "Microsoft Huihui",
    "zh-CN-XiaomoNeural": "Microsoft Huihui",
    "zh-CN-XiaoruiNeural": "Microsoft Yaoyao",
    "zh-CN-XiaoxuanNeural": "Microsoft Yaoyao",
    "zh-CN-XiaoyanNeural": "Microsoft Yaoyao",
    "zh-CN-YunxiNeural": "Microsoft Kangkang",
    "zh-CN-YunjianNeural": "Microsoft Kangkang",
    "zh-CN-YunyangNeural": "Microsoft Kangkang",
    "zh-CN-YunxiaNeural": "Microsoft Kangkang",
    "zh-CN-YunzeNeural": "Microsoft Kangkang",
}
SAPI_FALLBACK = ("Microsoft Huihui", "Microsoft Yaoyao", "Microsoft Kangkang")
SAPI_SCRIPT = """Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {{ $s.SelectVoice('{voice}') }} catch {{ }}
$s.SetOutputToWaveFile('{out}')
$s.Speak([IO.File]::ReadAllText('{src}', [Text.Encoding]::UTF8))
$s.Dispose()
"""


def local_available() -> bool:
    import shutil
    import sys
    return sys.platform == "win32" and bool(shutil.which("powershell"))


def _sapi_voice(voice: str | None) -> str:
    return SAPI_VOICE_MAP.get(str(voice or ""), SAPI_FALLBACK[0])


async def synthesize_local(text: str, voice: str | None = None) -> dict:
    """Windows 本地 SAPI 合成：输出 16k wav，不依赖任何外部服务。"""
    import base64
    import shutil
    import tempfile

    text = (text or "").strip()[:2000]
    if not text:
        raise ValueError("文本为空")
    if not local_available():
        raise RuntimeError("当前系统没有可用的本地语音引擎")
    pwsh = shutil.which("powershell") or "powershell"
    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}.wav"
    out = AUDIO_DIR / name
    tmp_txt = Path(tempfile.gettempdir()) / f"tts-{uuid.uuid4().hex}.txt"
    tmp_txt.write_text(text, encoding="utf-8")
    script = SAPI_SCRIPT.format(
        voice=_sapi_voice(voice),
        out=str(out).replace("\\", "/"),
        src=str(tmp_txt).replace("\\", "/"),
    )
    encoded = base64.b64encode(script.encode("utf-16-le")).decode()
    try:
        proc = await asyncio.create_subprocess_exec(
            pwsh, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        _, err = await asyncio.wait_for(proc.communicate(), timeout=60)
        size = out.stat().st_size if out.exists() else 0
        if size < 1024:
            raise RuntimeError((err or b"").decode("utf-8", "ignore")[:160] or "本地合成没有产出声音")
    finally:
        tmp_txt.unlink(missing_ok=True)
    return {"file": name, "path": str(out), "duration": round(size / 32000, 1),
            "voice": _sapi_voice(voice), "bytes": size, "provider": "sapi"}
