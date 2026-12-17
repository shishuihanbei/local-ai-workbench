"""0.11.0.0：统一媒体生成层（图片 / 视频 / 音频 / 文件）。

覆盖四件事：媒体契约、任务状态机、三类 provider 归一的纯函数、自定义工具的产出识别。
外部服务一律不打真网络，只用本地构造数据。
"""
from __future__ import annotations

import asyncio
import json

import pytest

from backend import errors
from backend.services import custom_tools, gen_jobs, media, video_gen


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


# ---------------------------------------------------------------- 媒体契约

def test_media_item_defaults():
    got = media.item("video", "/api/media/file/x.mp4")
    assert got["type"] == "video"
    assert got["mime"] == "video/mp4"
    assert got["url"].startswith("/api/media/file/")
    assert media.item("weird", "/x").get("type") == "file"


def test_kind_of_by_mime_and_ext():
    assert media.kind_of("image/png") == "image"
    assert media.kind_of("", "a.webm") == "video"
    assert media.kind_of("audio/mpeg", "a") == "audio"
    assert media.kind_of("application/pdf", "x.pdf") == "file"


def test_save_bytes_and_path_guard():
    got = media.save_bytes(b"\x00" * 200, hint="clip.mp4", kind="video")
    stored = got["meta"]["stored"]
    assert media.file_path(stored) is not None
    # 目录穿越必须挡住
    assert media.file_path("../secret.mp4") is None
    assert media.file_path("a/b.mp4") is None


def test_save_bytes_size_limit():
    with pytest.raises(ValueError):
        media.save_bytes(b"x" * (media.MAX_BYTES["image"] + 1), kind="image")


def test_stabilize_keeps_local_items():
    local = media.save_bytes(b"abc", hint="a.mp3", kind="audio")
    out = asyncio.run(media.stabilize([local]))
    assert out and out[0]["url"] == local["url"]


# ---------------------------------------------------------------- 任务状态机

def test_gen_jobs_done_and_get():
    entry = media.save_bytes(b"abc", hint="a.mp3", kind="audio")

    async def run():
        job = await gen_jobs.done("audio", [entry], prompt="念一段话")
        assert job["status"] == "succeeded"
        assert job["progress"] == 100
        assert len(job["media"]) == 1
        return await gen_jobs.get(job["id"])

    assert asyncio.run(run())["status"] == "succeeded"


def test_gen_jobs_done_without_media_is_failed():
    job = asyncio.run(gen_jobs.done("audio", [], prompt="p"))
    assert job["status"] == "failed"
    assert job["error"]


def test_gen_jobs_retry_only_when_failed():
    async def run():
        failed = await gen_jobs.done("audio", [], prompt="p")
        assert await gen_jobs.retry(failed["id"]) is None
        ok = await gen_jobs.done("audio", [media.save_bytes(b"z", hint="x.mp3", kind="audio")],
                                prompt="p")
        assert await gen_jobs.retry(ok["id"]) is None

    asyncio.run(run())


def test_gen_jobs_submit_runs_runner():
    async def run():
        async def runner(job):
            job["progress"] = 40
            await asyncio.sleep(0)
            return [media.save_bytes(b"zz", hint="v.mp4", kind="video")]

        job = await gen_jobs.submit("video", runner, prompt="海边日落")
        for _ in range(60):
            await asyncio.sleep(0.05)
            snap = await gen_jobs.get(job["id"])
            if snap["status"] in ("succeeded", "failed"):
                return snap
        return await gen_jobs.get(job["id"])

    snap = asyncio.run(run())
    assert snap["status"] == "succeeded"
    assert snap["media"]


def test_gen_jobs_failure_carries_reason():
    async def run():
        async def runner(job):
            raise RuntimeError("引擎没开")

        job = await gen_jobs.submit("video", runner, prompt="p")
        for _ in range(60):
            await asyncio.sleep(0.05)
            snap = await gen_jobs.get(job["id"])
            if snap["status"] in ("succeeded", "failed"):
                return snap
        return await gen_jobs.get(job["id"])

    snap = asyncio.run(run())
    assert snap["status"] == "failed"
    assert "引擎没开" in snap["error"]


# ---------------------------------------------------------------- 视频 provider 归一

def test_find_video_url_shapes():
    assert video_gen.find_video_url({"data": [{"url": "https://x/a.mp4?s=1"}]}).startswith("https://x/a.mp4")
    assert video_gen.find_video_url({"output": {"video_url": "https://x/b.webm"}}).endswith("b.webm")
    assert video_gen.find_video_url({"id": "task-1"}) == ""
    assert video_gen.find_video_url(None) == ""


def test_render_workflow_substitutes():
    tpl = json.dumps({"n": {"inputs": {"text": "{{prompt}}", "w": "{{width}}", "s": "{{seed}}"}}})
    got = video_gen.render_workflow(tpl, prompt="橘猫", negative="", width=512, height=512,
                                    seconds=5, fps=24, seed=7)
    assert got["n"]["inputs"]["text"] == "橘猫"
    assert got["n"]["inputs"]["w"] == "512"
    assert got["n"]["inputs"]["s"] == "7"
    assert video_gen.render_workflow("{oops", prompt="x", negative="", width=1, height=1,
                                     seconds=1, fps=24, seed=0) is None


def test_video_config_rejects_bad_provider():
    with pytest.raises(ValueError):
        video_gen.save({"provider": "nope"})


def test_video_config_clamps_numbers():
    cfg = video_gen.save({"provider": "custom", "seconds": 999, "fps": 1, "timeout": 5})
    assert cfg["seconds"] == 60 and cfg["fps"] == 6 and cfg["timeout"] == 30


# ---------------------------------------------------------------- 自定义工具产出

def test_collect_media_marks_types():
    got = custom_tools.collect_media({"a": "https://x/v.mp4", "b": "https://x/i.png",
                                      "c": "https://x/s.mp3"})
    kinds = sorted(x["type"] for x in got)
    assert kinds == ["audio", "image", "video"]


def test_collect_media_ignores_plain_url():
    assert custom_tools.collect_media({"a": "https://x/page"}) == []


def test_kind_of_url():
    assert custom_tools.kind_of_url("https://x/a.mov") == "video"
    assert custom_tools.kind_of_url("data:audio/mpeg;base64,xx") == "audio"
    assert custom_tools.kind_of_url("https://x/a.zip") == "file"


def _spec(**patch):
    base = {
        "name": "kling_video",
        "url": "http://127.0.0.1:9000/gen",
        "method": "POST",
        "headers": "{}",
        "params_schema": '{"type":"object","properties":{"prompt":{"type":"string"}}}',
        "timeout": 30,
    }
    base.update(patch)
    return base


def test_output_media_validation():
    assert custom_tools.normalize_media("VIDEO") == "video"
    assert custom_tools.normalize_media("whatever") == "text"
    assert custom_tools.validate(_spec(output_media="video")) == ""
    assert "产出类型" in custom_tools.validate(_spec(output_media="music"))


def test_merge_into_tool_result_keeps_images_compat():
    entry = media.save_bytes(b"p", hint="a.png", kind="image")
    merged = media.merge_into_tool_result({"images": []}, [entry])
    assert merged["media"][0]["type"] == "image"
    assert merged["images"] == [entry["url"]]


# ---------------------------------------------------------------- 接口与错误码

def test_media_file_missing(client, admin_token):
    r = client.get("/api/media/file/nope.mp4", headers=auth(admin_token))
    assert r.status_code == 404
    assert r.json()["code"] == errors.MEDIA_FILE_NOT_FOUND


def test_media_library_lists_empty(client, admin_token):
    r = client.get("/api/media/library", headers=auth(admin_token))
    assert r.status_code == 200
    body = r.json()
    assert body["items"] == []
    assert set(body["counts"]) == set(media.KINDS)


def test_media_audio_needs_text(client, admin_token):
    r = client.post("/api/media/audio", json={"text": "  "}, headers=auth(admin_token))
    assert r.status_code == 400
    assert r.json()["code"] == errors.TTS_FAILED


def test_media_video_needs_prompt(client, admin_token):
    r = client.post("/api/media/video", json={"prompt": ""}, headers=auth(admin_token))
    assert r.status_code == 400
    assert r.json()["code"] == errors.MEDIA_GENERATE_FAILED


def test_media_job_not_found(client, admin_token):
    r = client.get("/api/media/jobs/whatever", headers=auth(admin_token))
    assert r.status_code == 404
    assert r.json()["code"] == errors.MEDIA_JOB_NOT_FOUND


def test_media_job_retry_guard(client, admin_token):
    r = client.post("/api/media/jobs/whatever/retry", headers=auth(admin_token))
    assert r.status_code == 404
    assert r.json()["code"] == errors.MEDIA_JOB_NOT_FOUND


def test_video_job_detail_visible_to_owner(client, admin_token):
    """回归：任务快照不带 user_id，归属校验必须查内部表，否则提交完立刻 404。"""
    r = client.post("/api/media/video", json={"prompt": "任务可见性回归"}, headers=auth(admin_token))
    assert r.status_code == 200
    job_id = r.json()["id"]
    one = client.get(f"/api/media/jobs/{job_id}", headers=auth(admin_token))
    assert one.status_code == 200
    assert one.json()["id"] == job_id
    client.delete(f"/api/media/jobs/{job_id}", headers=auth(admin_token))


def test_media_config_visible_to_admin(client, admin_token):
    r = client.get("/api/media/config", headers=auth(admin_token))
    assert r.status_code == 200
    body = r.json()
    assert set(body["video"]) >= set(video_gen.DEFAULTS)
    assert body["image"]["provider"] in ("openai", "comfyui", "sdwebui")


def test_media_providers_for_user(client, admin_token):
    r = client.get("/api/media/providers", headers=auth(admin_token))
    assert r.status_code == 200
    body = r.json()
    assert body["video"]["providers"] == list(video_gen.PROVIDERS)
    assert body["audio"]["voices"]


def test_new_media_codes_catalogued():
    codes = list(errors.BUSINESS_CODES)
    assert len(codes) == len(set(codes))
    for code in (errors.MEDIA_JOB_NOT_FOUND, errors.MEDIA_JOB_NOT_RETRYABLE,
                 errors.MEDIA_ASSET_NOT_FOUND, errors.MEDIA_FILE_NOT_FOUND,
                 errors.MEDIA_KIND_UNSUPPORTED, errors.VIDEO_CONFIG_INVALID,
                 errors.MEDIA_GENERATE_FAILED):
        assert code in codes
        assert errors.CODE_LABELS.get(code)
    labeled = {row["code"]: row for row in errors.catalog()}
    assert errors.MEDIA_FILE_NOT_FOUND in labeled


def test_media_image_test_requires_prompt(client, admin_token):
    r = client.post("/api/media/image/test", json={"prompt": ""}, headers=auth(admin_token))
    assert r.status_code == 400
    assert r.json()["code"] == errors.MEDIA_GENERATE_FAILED


def test_media_image_test_returns_job_and_cancels(client, admin_token, monkeypatch):
    """生图试跑走任务卡：能拿到 job，取消接口能把它停下来。"""
    import base64

    async def fake_generate(prompt, **kw):
        on_progress = kw.get("on_progress")
        if on_progress:
            on_progress(45, "采样 3/8")
        await asyncio.sleep(0.4)
        png = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 64).decode()
        return {"ok": True, "provider": "comfyui", "images": ["data:image/png;base64," + png],
                "dur_ms": 10, "error": "", "text": "ok"}

    from backend.routers import media as media_router
    monkeypatch.setattr(media_router.image_gen, "generate", fake_generate)
    r = client.post("/api/media/image/test", json={"prompt": "一只猫", "provider": "comfyui"},
                    headers=auth(admin_token))
    assert r.status_code == 200, r.text
    job = r.json()
    assert job["kind"] == "image" and job["status"] in ("pending", "running")

    seen = client.get(f"/api/media/jobs/{job['id']}", headers=auth(admin_token))
    assert seen.status_code == 200
    assert seen.json()["kind"] == "image"

    assert client.delete(f"/api/media/jobs/{job['id']}", headers=auth(admin_token)).status_code == 409
    from tests.conftest import run_danger
    cancel = run_danger(client, auth(admin_token), "media.job.cancel", job["id"])
    assert cancel.status_code in (200, 202), cancel.text
