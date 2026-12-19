"""统一媒体生成接口：视频任务、语音合成、素材库、媒体文件服务。

前端只用这三个东西：提交任务、查进度、读素材库。图片仍走原有的生图接口，
这里统一的是「产出之后怎么呈现和归档」。
"""
from __future__ import annotations

import base64
import mimetypes
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse

from .danger import reject_legacy_danger
from ..db import audit
from ..errors import (
    error, MEDIA_ASSET_NOT_FOUND, MEDIA_FILE_NOT_FOUND, MEDIA_GENERATE_FAILED,
    MEDIA_JOB_NOT_FOUND, MEDIA_JOB_NOT_RETRYABLE, TTS_FAILED, VIDEO_CONFIG_INVALID,
)
from ..security import admin_user, current_user
from ..services import gen_jobs, image_gen, media, tts, video_gen, video_tools

router = APIRouter(prefix="/api/media", tags=["media"])


async def _record(entry: dict, user: dict, conversation_id: int = 0) -> dict:
    """归档到素材库；归档失败不能把生成结果一起弄丢。"""
    saved = await media.record([entry], user_id=int(user.get("id") or 0),
                              conversation_id=conversation_id)
    return saved[0] if saved else entry


@router.get("/config")
async def get_config(user: dict = Depends(admin_user)):
    """控制台「生成服务」面板：图片/视频两套引擎配置一次给全，密钥只回尾号。"""
    return {
        "image": image_gen.public(),
        "video": video_gen.public(),
    }


@router.post("/config")
async def save_config(body: dict, request: Request, user: dict = Depends(admin_user)):
    """分开保存：只传 image 就只改图片，只传 video 就只改视频。"""
    out: dict = {}
    if isinstance(body.get("image"), dict):
        try:
            out["image"] = image_gen.save(body["image"])
        except ValueError as exc:
            raise error(400, str(exc), VIDEO_CONFIG_INVALID)
    if isinstance(body.get("video"), dict):
        services = body["video"].get("services")
        if isinstance(services, list):
            existing = {str(s.get("id")) for s in video_gen.services()}
            sent = {str(s.get("id") or "") for s in services if isinstance(s, dict)}
            if existing - sent:
                reject_legacy_danger("admin.tool_service.delete")
        try:
            out["video"] = video_gen.public(video_gen.save(body["video"]))
        except ValueError as exc:
            raise error(400, str(exc), VIDEO_CONFIG_INVALID)
    if not out:
        raise error(400, "没有要保存的配置", VIDEO_CONFIG_INVALID)
    await audit(user, "media.config", "生成服务配置",
                ",".join(f"{k}={v.get('provider')}" for k, v in out.items()))
    return {"ok": True, **out}


def _video_runner(user: dict, conversation_id: int, overrides: dict | None = None):
    """任务执行体：调引擎、失败就抛给状态机、成功就归档。控制台试跑和对话共用一份。"""
    clean = {k: v for k, v in (overrides or {}).items() if v not in (None, "", 0)}

    async def run(job: dict) -> list[dict]:
        result = await video_gen.generate(
            job["prompt"], on_progress=lambda p, s: job.update({"progress": p, "stage": s}),
            **clean)
        if not result.get("ok"):
            raise RuntimeError(result.get("error") or "视频生成失败")
        saved = await media.record(result["media"], user_id=int(user.get("id") or 0),
                                  conversation_id=conversation_id)
        return saved or result["media"]

    return run


@router.post("/video")
async def submit_video(body: dict, user: dict = Depends(current_user)):
    """提交视频任务，立刻返回任务卡；前端按 id 轮询进度。"""
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        raise error(400, "画面描述不能为空", MEDIA_GENERATE_FAILED)
    if len(prompt) > 2000:
        raise error(400, "画面描述太长（上限 2000 字）", MEDIA_GENERATE_FAILED)
    conversation_id = int(body.get("conversation_id") or 0)
    provider = str(body.get("provider") or "")
    model = str(body.get("model") or "")
    size = str(body.get("size") or "")
    seconds = int(body.get("seconds") or 0)
    job = await gen_jobs.submit("video",
                          _video_runner(user, conversation_id, {
                              "provider": provider, "model": model, "size": size,
                              "seconds": seconds, "image": str(body.get("image") or "")}),
                          prompt=prompt, provider=provider, model=model,
                          user_id=int(user.get("id") or 0),
                          params={"conversation_id": conversation_id, "size": size,
                                  "seconds": seconds})
    return job


@router.post("/video/test")
async def test_video(body: dict, user: dict = Depends(admin_user)):
    """控制台试跑：用页面上填的配置跑一次，不写进全局配置，产出照常归档。"""
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        raise error(400, "先写画面描述", MEDIA_GENERATE_FAILED)
    job = await gen_jobs.submit("video",
                          _video_runner(user, 0, {
                              "provider": body.get("provider"),
                              "service_id": body.get("service_id"),
                              "base_url": body.get("base_url"),
                              "model": body.get("model"),
                              "api_key": body.get("api_key"),
                              "size": body.get("size"),
                              "seconds": body.get("seconds"),
                              "fps": body.get("fps"),
                              "timeout": body.get("timeout"),
                              "workflow": body.get("workflow"),
                              "submit_path": body.get("submit_path"),
                              "poll_path": body.get("poll_path"),
                              "body_template": body.get("body_template"),
                              "tool": body.get("tool")}),
                          prompt=prompt, provider=str(body.get("provider") or ""),
                          model=str(body.get("model") or ""),
                          user_id=int(user.get("id") or 0),
                          params={"test": True})
    await audit(user, "media.video_test", "视频试跑", f"job={job['id']}")
    return job


@router.post("/image/test")
async def test_image(body: dict, user: dict = Depends(admin_user)):
    """控制台试跑生图：走任务卡，ComfyUI 的采样进度能实时看到，也能中途取消。

    body 里 count 决定一次几张（1~4），reference 是参考图 data URL —— 有它就图生图。
    """
    prompt = str(body.get("prompt") or "").strip()
    if not prompt:
        raise error(400, "先写画面描述", MEDIA_GENERATE_FAILED)
    fields = {k: body.get(k) for k in ("provider", "base_url", "model", "api_key", "steps",
                                       "ckpt", "timeout", "workflow", "tool", "negative")}
    fields["size"] = body.get("size")
    fields["service_id"] = body.get("service_id")
    try:
        count = max(1, min(int(body.get("count") or 1), 4))
    except (TypeError, ValueError):
        count = 1
    reference = str(body.get("reference") or "").strip()
    if reference and not reference.startswith("data:image/"):
        raise error(400, "参考图只接受本地图片（data URL），别填网址", MEDIA_GENERATE_FAILED)

    async def run(job: dict) -> list[dict]:
        result = await image_gen.generate(
            job["prompt"], on_progress=lambda p, s: job.update({"progress": p, "stage": s}),
            count=count, reference=reference,
            **{k: v for k, v in fields.items() if v not in (None, "", 0)})
        if not result.get("ok"):
            raise RuntimeError(result.get("error") or "生图失败")
        items = []
        async with httpx.AsyncClient(timeout=90, follow_redirects=True) as client:
            for url in result.get("images") or []:
                if url.startswith("/api/"):
                    # 引擎已经落到站内地址（生图服务自己缓存过），不用再下一遍
                    got = media.item("image", url, name=url.rsplit("/", 1)[-1])
                elif url.startswith("data:image/"):
                    _, _, b64 = url.partition(",")
                    got = media.save_bytes(base64.b64decode(b64 or ""), hint="image.png",
                                           kind="image")
                else:
                    got = await media.save_stream(client, url, kind="image", hint=url)
                if got:
                    got["meta"].update({"prompt": prompt,
                                        "provider": result.get("provider") or ""})
                    items.append(got)
        return items

    job = await gen_jobs.submit("image", run, prompt=prompt,
                          provider=str(body.get("provider") or ""),
                          model=str(body.get("model") or ""),
                          user_id=int(user.get("id") or 0), params={"test": True})
    await audit(user, "media.image_test", "生图试跑", f"job={job['id']}")
    return job


@router.post("/audio")
async def submit_audio(body: dict, user: dict = Depends(current_user)):
    """文本转语音：Edge TTS 几百毫秒就回来，直接给一个已完成的任务，前端逻辑统一。"""
    text = str(body.get("text") or "").strip()
    if not text:
        raise error(400, "要念的文本不能为空", TTS_FAILED)
    if len(text) > 2000:
        raise error(400, "文本太长（上限 2000 字）", TTS_FAILED)
    voice = str(body.get("voice") or "")
    provider = "edge-tts"
    try:
        got = await tts.synthesize(text, voice or None)
    except Exception as edge_err:
        # Edge TTS 是微软消费版接口，网络受限或限流时 403；本机 SAPI 兜底保证这条链路可行。
        try:
            got = await tts.synthesize_local(text, voice or None)
            provider = "sapi"
        except Exception as exc:
            raise error(400, (f"语音合成失败：Edge 与本地引擎都没成功"
                              f"（{str(edge_err)[:80]} / {str(exc)[:80]}）"), TTS_FAILED)
    path = Path(str(got.get("path") or "")) if got.get("path") else tts.audio_path(str(got.get("file") or ""))
    if path and not path.exists():
        path = tts.audio_path(str(got.get("file") or ""))
    entry: dict = {}
    if path:
        try:
            entry = media.save_bytes(path.read_bytes(), hint=str(got.get("file") or "speech.mp3"),
                                     kind="audio")
            entry["duration"] = got.get("duration") or 0
            entry["meta"].update({"prompt": text[:200], "provider": provider, "model": voice})
        except Exception as exc:
            raise error(400, f"音频归档失败：{str(exc)[:160]}", TTS_FAILED)
    if not entry:
        raise error(400, "语音合成没有产出文件", TTS_FAILED)
    entry = await _record(entry, user, int(body.get("conversation_id") or 0))
    await audit(user, "media.audio", f"len={len(text)}", f"voice={voice} provider={provider}")
    return await gen_jobs.done("audio", [entry], prompt=text[:200], provider=provider,
                         model=voice, user_id=int(user.get("id") or 0))


async def _mine(job_id: str, user: dict) -> bool:
    """任务只给自己的主人看；管理员不例外，避免顺手翻别人生成的素材。

    注意：`gen_jobs.get()` 返回的是给前端的快照（不含 user_id），归属必须按 id 查任务表。
    """
    return await gen_jobs.owner(job_id) == int(user.get("id") or 0)


@router.get("/jobs")
async def list_jobs(kind: str = "", limit: int = 30, user: dict = Depends(current_user)):
    items = await gen_jobs.listing(int(user.get("id") or 0), kind=kind, limit=limit)
    return {"items": items, "stats": await gen_jobs.stats()}


@router.get("/jobs/{job_id}")
async def job_detail(job_id: str, user: dict = Depends(current_user)):
    job = await gen_jobs.get(job_id)
    if not job or not await _mine(job_id, user):
        raise error(404, "生成任务不存在或已被清理", MEDIA_JOB_NOT_FOUND)
    return job


@router.post("/jobs/{job_id}/retry")
async def retry_job(job_id: str, user: dict = Depends(current_user)):
    job = await gen_jobs.get(job_id)
    if not job or not await _mine(job_id, user):
        raise error(404, "生成任务不存在或已被清理", MEDIA_JOB_NOT_FOUND)
    if job["status"] not in ("failed", "cancelled"):
        raise error(409, "只有失败或已取消的任务可以重试", MEDIA_JOB_NOT_RETRYABLE)
    fresh = await gen_jobs.retry(job_id)
    if not fresh:
        raise error(409, "这个任务已经无法重试（服务可能重启过），请重新提交", MEDIA_JOB_NOT_RETRYABLE)
    return fresh


@router.delete("/jobs/{job_id}")
async def cancel_job(job_id: str, request: Request, user: dict = Depends(current_user)):
    reject_legacy_danger("media.job.cancel")
    job = await gen_jobs.get(job_id)
    if not job or not await _mine(job_id, user):
        raise error(404, "生成任务不存在或已被清理", MEDIA_JOB_NOT_FOUND)
    return await gen_jobs.cancel(job_id) or job


@router.get("/library")
async def library(kind: str = "", q: str = "", starred: bool = False,
                  limit: int = 60, offset: int = 0, user: dict = Depends(current_user)):
    return await media.library(user_id=int(user.get("id") or 0), kind=kind, query=q,
                               starred=starred, limit=limit, offset=offset)


@router.patch("/library/{asset_id}")
async def patch_asset(asset_id: int, body: dict, user: dict = Depends(current_user)):
    row = await media.update_asset(asset_id, tags=body.get("tags"), starred=body.get("starred"),
                                   user_id=int(user.get("id") or 0))
    if not row:
        raise error(404, "素材不存在", MEDIA_ASSET_NOT_FOUND)
    return row


@router.delete("/library/{asset_id}")
async def drop_asset(asset_id: int, request: Request, user: dict = Depends(current_user)):
    reject_legacy_danger("media.asset.delete")
    if not await media.delete_asset(asset_id, user_id=int(user.get("id") or 0)):
        raise error(404, "素材不存在", MEDIA_ASSET_NOT_FOUND)
    return {"ok": True}


@router.get("/file/{name}")
async def media_file(name: str, user: dict = Depends(current_user)):
    """站内媒体文件：名字是内容哈希，带扩展名，直接内联播放或下载。"""
    path = media.file_path(name)
    if not path:
        raise error(404, "媒体文件不存在或已被清理", MEDIA_FILE_NOT_FOUND)
    mime = mimetypes.guess_type(name)[0] or media.DEFAULT_MIME.get(media.kind_of("", name), "")
    return FileResponse(path, media_type=mime or None,
                        headers={"Cache-Control": "private, max-age=86400",
                                 "X-Content-Type-Options": "nosniff"})


@router.get("/providers")
async def providers(user: dict = Depends(current_user)):
    """给前端的参数抽屉用：有哪些引擎可选，不用管理员权限也能看到名单。"""
    return {
        "video": {"providers": list(video_gen.PROVIDERS), "labels": dict(video_gen.PROVIDER_LABEL),
                  "presets": video_gen.presets()},
        "image": {"providers": list(image_gen.PROVIDERS), "labels": dict(image_gen.PROVIDER_LABEL),
                  "presets": image_gen.PRESETS},
        "audio": {"voices": [{"group": g, "value": v, "name": n} for g, v, n in tts.VOICES]},
    }


@router.post("/video/probe")
async def probe_video(body: dict, user: dict = Depends(admin_user)):
    """「测试连接」：只探活不生成，省得用户为了验证配置白烧一次额度。"""
    key = str(body.get("api_key") or "")
    service_id = str(body.get("service_id") or "")
    if not key and service_id:
        row = next((s for s in video_gen.services() if s["id"] == service_id), None)
        key = str((row or {}).get("api_key") or "")
    result = await video_gen.probe(
        str(body.get("provider") or ""),
        base_url=str(body.get("base_url") or ""),
        api_key=key,
        model=str(body.get("model") or ""),
        tool=str(body.get("tool") or ""))
    await audit(user, "media.video_probe", "视频服务探活",
                f"provider={body.get('provider')} ok={result.get('ok')}")
    return result


@router.post("/route/preview")
async def route_preview(body: dict, user: dict = Depends(admin_user)):
    """给控制台看「这次会用哪条服务」：只解释调度，不生成。"""
    kind = str(body.get("kind") or "video").strip().lower()
    prompt = str(body.get("prompt") or "")
    size = str(body.get("size") or "")
    seconds = int(body.get("seconds") or 0)
    service_id = str(body.get("service_id") or "")
    if kind == "image":
        plan = image_gen.route(prompt, size=size, service_id=service_id)
    else:
        plan = video_gen.route(prompt, seconds=seconds, size=size, service_id=service_id)
    return {"kind": kind, "level": plan["level"], "mode": plan["mode"], "reason": plan["reason"],
            "order": [{"id": s["id"], "name": s["name"], "provider": s["provider"],
                       "tier": s["tier"]} for s in plan["order"]]}


@router.get("/ffmpeg")
async def ffmpeg_info(user: dict = Depends(admin_user)):
    """媒体工具面板：FFmpeg 有没有、在哪、装到哪一步了。"""
    return video_tools.info()


@router.post("/ffmpeg/install")
async def ffmpeg_install(user: dict = Depends(admin_user)):
    """一键下载安装 FFmpeg（后台跑，进度用 GET /ffmpeg 轮询）。"""
    out = await video_tools.install()
    await audit(user, "media.ffmpeg_install", "安装 FFmpeg", "后台任务已启动")
    return out


@router.post("/ffmpeg/path")
async def ffmpeg_path(body: dict, user: dict = Depends(admin_user)):
    """手动指定 ffmpeg.exe（文件或目录都行），给不想自动下载的人留条路。"""
    out = video_tools.save_config_path(str(body.get("path") or ""))
    await audit(user, "media.ffmpeg_path", "指定 FFmpeg 路径", str(body.get("path") or "")[:120])
    return out

