"""媒体清单：模型/工作流 manifest 校验、工作流体检、未知节点默认不启用。"""
from __future__ import annotations

import pytest

from backend.services import media_manifest
from tests.conftest import run_danger


def auth(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


def txt2img_workflow(**over) -> dict:
    """一个只用核心节点的最小文生图工作流（ComfyUI API 格式）。"""
    flow = {
        "3": {"class_type": "KSampler", "inputs": {
            "seed": 42, "steps": 20, "cfg": 7.0, "sampler_name": "euler",
            "scheduler": "normal", "denoise": 1.0,
            "model": ["4", 0], "positive": ["6", 0], "negative": ["7", 0],
            "latent_image": ["5", 0]}},
        "4": {"class_type": "CheckpointLoaderSimple",
              "inputs": {"ckpt_name": "sd_xl_base_1.0.safetensors"}},
        "5": {"class_type": "EmptyLatentImage",
              "inputs": {"width": 512, "height": 512, "batch_size": 1}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "a cat", "clip": ["4", 1]}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {"text": "blurry", "clip": ["4", 1]}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
        "9": {"class_type": "SaveImage", "inputs": {"filename_prefix": "wb", "images": ["8", 0]}},
    }
    for node_id, patch in over.items():
        flow[node_id] = patch
    return flow


def workflow_manifest(**over) -> dict:
    base = {
        "schema": media_manifest.WORKFLOW_SCHEMA,
        "slug": "sdxl-txt2img",
        "name": "SDXL 文生图",
        "kind": "txt2img",
        "workflow": txt2img_workflow(),
        "inputs": [{"key": "seed", "label": "随机种子", "type": "int", "default": 0}],
        "requires": {"models": ["sd_xl_base_1.0.safetensors"], "nodes": []},
        "resources": {"vram_gb": 8, "ram_gb": 16},
    }
    base.update(over)
    return base


def model_manifest(**over) -> dict:
    base = {
        "schema": media_manifest.MODEL_SCHEMA,
        "slug": "sdxl-base",
        "name": "SDXL Base 1.0",
        "kind": "checkpoint",
        "license": {"name": "CreativeML Open RAIL++-M", "commercial": True,
                    "url": "https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0"},
        "files": [{"name": "sd_xl_base_1.0.safetensors",
                   "sha256": "31e35c80fc4829d14f90153f4c74cd59c90b779f6afe05a74cd6120b893f7e5b",
                   "bytes": 6938040896,
                   "url": "https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0"}],
        "resources": {"vram_gb": 8, "ram_gb": 16, "disk_gb": 7},
    }
    base.update(over)
    return base


# ---------- 纯校验 ----------


def test_workflow_manifest_passes_clean_inspection():
    manifest = media_manifest.normalize_workflow(workflow_manifest())
    insp = manifest["inspection"]
    assert insp["ok"] is True
    assert insp["unknown_nodes"] == []
    assert insp["models"] == ["sd_xl_base_1.0.safetensors"]
    assert insp["node_count"] == 7


def test_unknown_custom_node_is_flagged():
    flow = txt2img_workflow(**{"10": {"class_type": "ImageDownloadFromURL",
                                      "inputs": {"url": "http://example.com/x.png"}}})
    insp = media_manifest.inspect_workflow(flow)
    assert insp["ok"] is False
    assert insp["unknown_nodes"] == ["ImageDownloadFromURL"]
    assert any("custom node" in w for w in insp["warnings"])


def test_hardcoded_paths_are_warned():
    flow = txt2img_workflow(**{"11": {"class_type": "LoadImage",
                                      "inputs": {"image": "D:\\pics\\ref.png"}}})
    insp = media_manifest.inspect_workflow(flow)
    assert "D:\\pics\\ref.png" in insp["paths"]
    assert any("写死" in w for w in insp["warnings"])


def test_ui_format_is_rejected_with_hint():
    with pytest.raises(media_manifest.ManifestError) as exc:
        media_manifest.normalize_workflow(workflow_manifest(
            workflow={"nodes": [{"id": 1, "type": "KSampler"}], "links": []}))
    assert "API 格式" in str(exc.value)


def test_manifest_rejects_bad_slug_and_sha():
    with pytest.raises(media_manifest.ManifestError):
        media_manifest.normalize_model(model_manifest(slug="Bad Slug"))
    bad_file = dict(model_manifest()["files"][0])
    bad_file["sha256"] = "not-a-hash"
    with pytest.raises(media_manifest.ManifestError):
        media_manifest.normalize_model(model_manifest(files=[bad_file]))
    with pytest.raises(media_manifest.ManifestError):
        media_manifest.normalize_model(model_manifest(files=[]))


# ---------- 接口 + 落库 ----------


def test_import_model_and_workflow_then_enable(client, admin_token):
    h = auth(admin_token)
    data = client.get("/api/admin/media/manifests", headers=h).json()
    for row in data["items"]:
        assert client.delete(f"/api/admin/media/manifests/{row['id']}", headers=h).status_code == 409
        assert run_danger(client, h, "admin.media.manifest.delete", str(row["id"])).status_code == 200

    r = client.post("/api/admin/media/manifests/import", headers=h,
                    json={"kind": "model", "manifest": model_manifest()})
    assert r.status_code == 200, r.text
    model = r.json()["item"]
    assert model["status"] == "pending" and model["fingerprint"]

    r = client.post("/api/admin/media/manifests/import", headers=h,
                    json={"kind": "workflow", "manifest": workflow_manifest()})
    assert r.status_code == 200, r.text
    flow = r.json()["item"]
    assert flow["inspection"]["ok"] is True

    r = client.post(f"/api/admin/media/manifests/{flow['id']}/status", headers=h,
                    json={"status": "enabled"})
    assert r.status_code == 200, r.text
    assert r.json()["item"]["status"] == "enabled"
    rows = client.get("/api/admin/media/manifests", headers=h, params={"kind": "workflow"}).json()
    assert [x["slug"] for x in rows["items"]] == ["sdxl-txt2img"]


def test_enable_blocked_for_unknown_nodes(client, admin_token):
    h = auth(admin_token)
    flow = txt2img_workflow(**{"10": {"class_type": "MysteryNode", "inputs": {}}})
    r = client.post("/api/admin/media/manifests/import", headers=h,
                    json={"kind": "workflow", "manifest": workflow_manifest(
                        slug="mystery-flow", workflow=flow)})
    assert r.status_code == 200, r.text
    item = r.json()["item"]
    assert item["inspection"]["ok"] is False
    r = client.post(f"/api/admin/media/manifests/{item['id']}/status", headers=h,
                    json={"status": "enabled"})
    assert r.status_code == 400
    assert "custom node" in r.json()["detail"]
    assert r.json()["code"] == "media_workflow_unsafe"


def test_reimport_with_changed_workflow_resets_to_pending(client, admin_token):
    h = auth(admin_token)
    first = client.post("/api/admin/media/manifests/import", headers=h,
                        json={"kind": "workflow", "manifest": workflow_manifest(slug="drift-flow")})
    item = first.json()["item"]
    client.post(f"/api/admin/media/manifests/{item['id']}/status", headers=h,
                json={"status": "enabled"})
    changed = workflow_manifest(slug="drift-flow")
    changed["workflow"]["3"]["inputs"]["steps"] = 28
    legacy = client.post("/api/admin/media/manifests/import", headers=h,
                         json={"kind": "workflow", "manifest": changed})
    assert legacy.status_code == 409
    again = run_danger(client, h, "admin.media.manifest.import", "workflow",
                       {"kind": "workflow", "manifest": changed})
    # 内容变了，旧的「已启用」不能顺延
    assert again.status_code == 200, again.text
    got = again.json()["item"]
    assert got["status"] == "pending"
    assert got["id"] == item["id"]


def test_inspect_endpoint_does_not_persist(client, admin_token):
    h = auth(admin_token)
    before = client.get("/api/admin/media/manifests", headers=h).json()["counts"]
    r = client.post("/api/admin/media/manifests/inspect", headers=h,
                    json={"workflow": txt2img_workflow()})
    assert r.status_code == 200, r.text
    assert r.json()["inspection"]["ok"] is True
    after = client.get("/api/admin/media/manifests", headers=h).json()["counts"]
    assert before == after


def test_import_rejects_invalid_and_delete_missing_404(client, admin_token):
    h = auth(admin_token)
    r = client.post("/api/admin/media/manifests/import", headers=h,
                    json={"kind": "workflow", "manifest": {"schema": "wrong"}})
    assert r.status_code == 400
    assert r.json()["code"] == "media_manifest_invalid"
    r = client.delete("/api/admin/media/manifests/999999", headers=h)
    assert r.status_code == 409
    r = client.post("/api/danger/preview", headers=h,
                    json={"operation": "admin.media.manifest.delete", "target_id": "999999"})
    assert r.status_code == 404
    assert r.json()["code"] == "danger_target_missing"
