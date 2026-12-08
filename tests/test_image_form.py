"""生图新手表单的后端支撑：张数、参考图（图生图）、尺寸推导。

这里测的是「参数真的会传到对应引擎」，不是「界面长什么样」：
- 张数进 OpenAI 的 n、SD WebUI 的 batch_size、ComfyUI 的 batch_size；
- 参考图在 OpenAI 走 /images/edits 的 multipart，在 ComfyUI 走 /upload/image + LoadImage；
- 参考图格式不对、太大、工作流没有 LoadImage，都要给出能看懂的错误，而不是静默当文生图。

`_generate_one` 内部自己开 AsyncClient，所以用 monkeypatch 把模块里的 AsyncClient
换成一个绑了 MockTransport 的实例，请求不出网。
"""
from __future__ import annotations

import base64
import json

import httpx
import pytest

from backend.services import comfy_adapter, image_gen


def png_data_url(size: int = 1024) -> str:
    raw = b"\x89PNG\r\n\x1a\n" + b"0" * max(0, size - 8)
    return "data:image/png;base64," + base64.b64encode(raw).decode()


def stub_client(monkeypatch, handler):
    """让 image_gen 里的 httpx.AsyncClient 变成 MockTransport 版。"""
    real = httpx.AsyncClient

    def factory(*args, **kwargs):
        kwargs.pop("transport", None)
        kwargs.pop("follow_redirects", None)
        return real(transport=httpx.MockTransport(handler), follow_redirects=True)

    monkeypatch.setattr(image_gen.httpx, "AsyncClient", factory)


def test_ref_bytes_decodes_png():
    raw, name = image_gen._ref_bytes(png_data_url())
    assert raw.startswith(b"\x89PNG")
    assert name == "ref.png"


def test_ref_bytes_rejects_plain_url():
    with pytest.raises(RuntimeError) as exc:
        image_gen._ref_bytes("https://example.com/cat.png")
    assert "重新选" in str(exc.value)


def test_ref_bytes_rejects_huge_file():
    with pytest.raises(RuntimeError) as exc:
        image_gen._ref_bytes(png_data_url(13 * 1024 ** 2))
    assert "12MB" in str(exc.value)


def test_edits_url_swaps_endpoint():
    assert image_gen._openai_edits_url("http://a") == "http://a/v1/images/edits"
    assert image_gen._openai_edits_url("http://a/v1") == "http://a/v1/images/edits"
    assert image_gen._openai_edits_url("http://a/v1/images/generations") == \
        "http://a/v1/images/edits"


def test_builtin_workflow_carries_batch_size():
    wf = image_gen._comfy_workflow("cat", "", 512, 512, 10, "m.ckpt", batch_size=3)
    assert wf["prompt"]["5"]["inputs"]["batch_size"] == 3


@pytest.mark.asyncio
async def test_openai_count_goes_into_n(monkeypatch):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.setdefault("paths", []).append(request.url.path)
        if request.url.path.endswith("/images/generations"):
            seen["body"] = json.loads(request.content.decode())
        return httpx.Response(200, json={"data": [{"url": "http://x/1.png"}]})

    stub_client(monkeypatch, handler)
    res = await image_gen._generate_one("一只猫", provider="openai", base_url="http://a",
                                        size="768x768", count=3)
    assert res["ok"] is True, res.get("error")
    assert "/v1/images/generations" in seen["paths"]
    assert seen["body"]["n"] == 3


@pytest.mark.asyncio
async def test_openai_reference_goes_to_edits(monkeypatch):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.setdefault("paths", []).append(request.url.path)
        if request.url.path.endswith("/images/edits"):
            seen["ctype"] = request.headers.get("content-type", "")
        return httpx.Response(200, json={"data": [{"url": "http://x/e.png"}]})

    stub_client(monkeypatch, handler)
    res = await image_gen._generate_one("改成水彩", provider="openai", base_url="http://a",
                                        reference=png_data_url())
    assert res["ok"] is True, res.get("error")
    assert "/v1/images/edits" in seen["paths"]
    assert "multipart/form-data" in seen["ctype"]


@pytest.mark.asyncio
async def test_sdwebui_uses_img2img_with_reference(monkeypatch):
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = json.loads(request.content.decode())
        return httpx.Response(200, json={"images": ["AAAA"]})

    stub_client(monkeypatch, handler)
    res = await image_gen._generate_one("改一下", provider="sdwebui", base_url="http://a",
                                        size="512x512", count=2, reference=png_data_url())
    assert res["ok"] is True, res.get("error")
    assert seen["path"].endswith("/sdapi/v1/img2img")
    assert seen["body"]["batch_size"] == 2
    assert seen["body"]["init_images"]


@pytest.mark.asyncio
async def test_comfy_reference_without_loadimage_is_refused(monkeypatch):
    wf = {"prompt": {"5": {"class_type": "EmptyLatentImage",
                           "inputs": {"width": 512, "height": 512, "batch_size": 1}}}}
    called = {"upload": 0}

    class FakeAdapter:
        async def upload_image(self, client, base, raw, filename):
            called["upload"] += 1
            return "ref.png"

    async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda r: httpx.Response(200, json={"name": "ref.png"}))) as client:
        with pytest.raises(RuntimeError) as exc:
            await image_gen._comfy_with_reference(client, "http://a", wf,
                                                  png_data_url(), FakeAdapter())
    assert "LoadImage" in str(exc.value)
    assert called["upload"] == 1


@pytest.mark.asyncio
async def test_comfy_reference_patches_loadimage():
    wf = {"prompt": {"10": {"class_type": "LoadImage", "inputs": {"image": "old.png"}}}}

    class FakeAdapter:
        async def upload_image(self, client, base, raw, filename):
            return "ref.png"

    async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda r: httpx.Response(200, json={"name": "ref.png"}))) as client:
        payload = await image_gen._comfy_with_reference(
            client, "http://a", wf, png_data_url(), FakeAdapter())
    assert payload["prompt"]["10"]["inputs"]["image"] == "ref.png"


@pytest.mark.asyncio
async def test_comfy_upload_returns_name():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/upload/image")
        return httpx.Response(200, json={"name": "ref.png", "type": "input"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        name = await comfy_adapter.upload_image(client, "http://a", b"\x89PNG....", "ref.png")
    assert name == "ref.png"


@pytest.mark.asyncio
async def test_count_is_clamped_to_four(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/images/generations"):
            body = json.loads(request.content.decode())
            assert body["n"] == 4
        return httpx.Response(200, json={"data": [{"url": "http://x/1.png"}]})

    stub_client(monkeypatch, handler)
    res = await image_gen.generate("猫", provider="openai", base_url="http://a", count=99)
    assert res["ok"] is True, res.get("error")


def test_test_image_rejects_url_reference(client, admin_token):
    r = client.post("/api/media/image/test",
                    json={"prompt": "猫", "reference": "https://example.com/cat.png"},
                    headers={"Authorization": "Bearer " + admin_token})
    assert r.status_code == 400
    assert "本地图片" in r.json()["detail"]
