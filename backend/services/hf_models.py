"""Hugging Face 整仓库模型下载。

需独立引擎的模型通常不是一个 GGUF 文件，而是一整个仓库（config、tokenizer、
多个权重分片）。这里用官方 huggingface_hub / hf_xet 拉到
<模型目录>/<模型 key> 下，并在完成后写一个带 revision 的标记文件，避免把半成品
或换了版本的目录当成已下载。

镜像策略：
* 默认仍走用户配置的 `hf_endpoint`（默认 hf-mirror），但先把仓库 revision
  固定到某个 commit，下载过程中内容不会漂移。
* 能连上官方时，用官方 revision 交叉校验镜像；revision 不一致就拒绝下载。
* 官方不可达时继续用镜像，但标记 `mirror_verified=false`，不谎称已交叉校验。
* hf_xet 可用就自动走 Xet；只有用户明确打开极限模式才设置
  HF_XET_HIGH_PERFORMANCE=1，不对所有机器默认拉满 CPU/网络。
"""
from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import os
import shutil
import threading
import time
from pathlib import Path
from typing import Any

import httpx

from ..config import load_config

_MARKER = ".workbench-downloaded"
_STATE: dict[str, dict[str, Any]] = {}
_LOCK = threading.Lock()
OFFICIAL = "https://huggingface.co"


def _blank(key: str) -> dict[str, Any]:
    return {
        "key": key, "running": False, "ok": False, "error": "", "msg": "",
        "bytes": 0, "total_bytes": 0, "pct": 0,
        "started_at": 0.0, "finished_at": 0.0,
        "endpoint": "", "revision": "", "mirror_verified": False, "xet": False,
    }


def _dir_bytes(path: Path) -> int:
    total = 0
    if not path.exists():
        return 0
    for root, dirs, files in os.walk(path):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in files:
            if name.startswith(".") or name.endswith(".part"):
                continue
            try:
                total += (Path(root) / name).stat().st_size
            except OSError:
                continue
    return total


def _set(key: str, **kw: Any) -> None:
    with _LOCK:
        st = _STATE.setdefault(key, _blank(key))
        st.update(kw)


def xet_info() -> dict[str, Any]:
    """hf_xet 是否真的装上了；界面和日志都按这个结果说话。"""
    found = importlib.util.find_spec("hf_xet") is not None or importlib.util.find_spec("xet") is not None
    version = ""
    for name in ("hf_xet", "hf-xet", "xet"):
        try:
            version = importlib.metadata.version(name)
            break
        except importlib.metadata.PackageNotFoundError:
            continue
        except Exception:
            continue
    return {"available": found, "version": version}


def _high_performance(cfg: dict[str, Any]) -> bool:
    return bool(cfg.get("download_xet_high_performance"))


def _apply_env(cfg: dict[str, Any], endpoint: str, xet: bool) -> None:
    os.environ["HF_ENDPOINT"] = endpoint
    os.environ.pop("HF_HUB_ENABLE_HF_TRANSFER", None)   # 已弃用，不允许再当新默认
    if xet:
        os.environ.pop("HF_HUB_DISABLE_XET", None)
        if _high_performance(cfg):
            os.environ["HF_XET_HIGH_PERFORMANCE"] = "1"
        else:
            os.environ.pop("HF_XET_HIGH_PERFORMANCE", None)
    else:
        # 镜像不会转发 Xet CAS 地址，开了只会卡在 CAS 连接上；明确关掉，走普通 HTTP。
        os.environ["HF_HUB_DISABLE_XET"] = "1"
        os.environ.pop("HF_XET_HIGH_PERFORMANCE", None)


def _read_marker(dest: Path) -> dict[str, Any]:
    path = dest / _MARKER
    if not path.exists():
        return {}
    try:
        text = path.read_text(encoding="utf-8").strip()
        data = json.loads(text) if text.startswith("{") else {"repo": text}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def status(key: str) -> dict[str, Any]:
    cfg = load_config()
    dest = Path(cfg["models_dir"]) / key
    st = dict(_STATE.get(key) or _blank(key))
    st["dir"] = str(dest)
    marker = _read_marker(dest)
    st["marker"] = bool(marker)
    st["revision"] = marker.get("revision") or st.get("revision") or ""
    st["mirror_verified"] = bool(marker.get("mirror_verified", st.get("mirror_verified", False)))
    st["xet"] = bool(marker.get("xet", st.get("xet", False)))
    size = _dir_bytes(dest)
    st["bytes"] = max(size, int(st.get("bytes") or 0)) if st.get("running") else size
    total = int(st.get("total_bytes") or 0)
    if total > 0:
        st["pct"] = min(100, round(st["bytes"] * 100 / total, 1))
    elif marker:
        st["pct"] = 100
    if marker and not st.get("running"):
        st["ok"] = True
        st["msg"] = st.get("msg") or "已下载"
    return st


def downloaded(cfg: dict[str, Any], key: str) -> bool:
    return bool(_read_marker(Path(cfg["models_dir"]) / key))


def partial(cfg: dict[str, Any], key: str) -> bool:
    dest = Path(cfg["models_dir"]) / key
    return dest.exists() and not _read_marker(dest)


def _remote_info(repo: str, endpoint: str, token: str) -> dict[str, Any]:
    """官方 API 的 sha 和文件总大小；失败返回空，不阻断下载。

    先绕开系统代理直连（镜像通常可直连，系统代理反而会拦）；直连失败再按
    环境代理试一次，兼容确实需要代理才能访问官方源的机器。
    """
    headers = {"Authorization": "Bearer " + token} if token else {}
    last = ""
    for trust_env in (False, True):
        try:
            with httpx.Client(timeout=6, follow_redirects=True, headers=headers,
                              trust_env=trust_env) as client:
                resp = client.get(f"{endpoint.rstrip('/')}/api/models/{repo}?blobs=true")
                resp.raise_for_status()
                body = resp.json()
            sha = str(body.get("sha") or "")
            total = 0
            for s in body.get("siblings") or []:
                total += int(s.get("size") or 0)
            if sha or body.get("siblings") is not None:
                return {"sha": sha, "total": total, "error": ""}
            last = "接口没有返回 revision"
        except Exception as exc:  # 官方被墙 / 镜像没这个接口都正常
            last = f"{type(exc).__name__}: {exc}"[:200]
    return {"sha": "", "total": 0, "error": last}


def _resolve_revision(repo: str, cfg: dict[str, Any], token: str) -> dict[str, Any]:
    primary = str(cfg.get("hf_endpoint") or "https://hf-mirror.com").strip().rstrip("/") or "https://hf-mirror.com"
    endpoints = [primary]
    if primary != OFFICIAL:
        endpoints.append(OFFICIAL)
    infos = {ep: _remote_info(repo, ep, token) for ep in endpoints}
    primary_info = infos.get(primary) or {}
    official_info = infos.get(OFFICIAL) or {}
    p_sha, o_sha = primary_info.get("sha") or "", official_info.get("sha") or ""
    if p_sha and o_sha and p_sha != o_sha:
        raise ValueError(
            f"镜像 revision 与官方不一致（镜像 {p_sha[:12]} / 官方 {o_sha[:12]}），"
            "已拒绝下载；请换回官方源或更新镜像后再试")
    if p_sha or primary_info.get("total") or o_sha:
        endpoint = primary
        revision = p_sha or o_sha or "main"
        # 镜像自己没返回 sha 时，只要拿到官方 sha 并把它钉进下载，也算有官方基准；
        # 两边都返回且不一致才是真正的镜像不一致，上面已经拒绝。
        verified = bool(o_sha) or bool(p_sha and p_sha == o_sha)
    elif official_info.get("sha") or official_info.get("total"):
        endpoint = OFFICIAL if primary != OFFICIAL else primary
        revision = o_sha or "main"
        verified = True
    else:
        endpoint = primary
        revision = "main"
        verified = False
    total = int(primary_info.get("total") or official_info.get("total") or 0)
    return {"endpoint": endpoint, "revision": revision, "verified": verified,
            "total": total, "primary_error": primary_info.get("error", ""),
            "official_error": official_info.get("error", "")}


def _total_bytes(repo: str, endpoint: str, revision: str) -> int:
    try:
        from huggingface_hub import HfApi
        info = HfApi(endpoint=endpoint).model_info(repo, revision=revision, files_metadata=True)
        return sum(int(getattr(s, "size", 0) or 0) for s in (info.siblings or []))
    except Exception:
        return 0


def _run(key: str, repo: str, dest: Path, endpoint: str, revision: str,
         token: str, verified: bool, xet: bool) -> None:
    cfg = load_config()
    try:
        _apply_env(cfg, endpoint, xet)
        from huggingface_hub import snapshot_download
        mode = "hf_xet" if xet else "huggingface_hub"
        extra = "（极限模式）" if xet and _high_performance(cfg) else ""
        _set(key, msg=f"正在下载模型文件… · {mode}{extra}", pct=1)
        snapshot_download(
            repo_id=repo,
            revision=revision,
            local_dir=str(dest),
            max_workers=8 if _high_performance(cfg) else 4,
            token=token or None,
            endpoint=endpoint,
        )
        dest.mkdir(parents=True, exist_ok=True)
        files = sum(
            1 for p in dest.rglob("*")
            if p.is_file() and not any(part.startswith(".") for part in p.relative_to(dest).parts))
        size = _dir_bytes(dest)
        marker = {
            "repo": repo, "revision": revision, "endpoint": endpoint,
            "mirror_verified": bool(verified), "xet": bool(xet),
            "files": files, "bytes": size, "verified_at": time.time(),
        }
        (dest / _MARKER).write_text(json.dumps(marker, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        note = "镜像已与官方 revision 对齐" if verified else "使用镜像 revision（官方未交叉校验）"
        _set(key, running=False, ok=True, error="", pct=100, bytes=size,
             finished_at=time.time(), revision=revision, endpoint=endpoint,
             mirror_verified=verified, xet=xet,
             msg=f"下载完成（{repo} · {mode} · {note}）")
    except Exception as exc:  # noqa: BLE001 - 原样回传给界面
        _set(key, running=False, ok=False, error=str(exc)[:500],
             finished_at=time.time(), msg=f"下载失败：{str(exc)[:200]}")


def start(key: str, repo: str) -> dict[str, Any]:
    st = _STATE.get(key) or {}
    if st.get("running"):
        return {"ok": True, "msg": "已在下载中", "state": status(key)}
    cfg = load_config()
    dest = Path(cfg["models_dir"]) / key
    token = str(cfg.get("hf_token") or "").strip()
    try:
        resolved = _resolve_revision(repo, cfg, token)
    except Exception as exc:  # 镜像 revision 不一致等，直接拒绝
        return {"ok": False, "msg": str(exc)}
    endpoint = str(resolved["endpoint"])
    revision = str(resolved["revision"])
    total = int(resolved.get("total") or 0) or _total_bytes(repo, endpoint, revision)
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        free = shutil.disk_usage(dest.parent).free
    except Exception:
        free = 0
    need = max(512 * 1024 ** 2, int(total * 0.98) if total else 0)
    if free and free < need + 256 * 1024 ** 2:
        return {
            "ok": False, "disk": True,
            "msg": (f"磁盘空间不够：这个仓库约需 {total / 2**30:.1f} GB，"
                    f"当前只剩 {free / 2**30:.1f} GB。先清理旧模型或换模型目录"),
        }
    dest.mkdir(parents=True, exist_ok=True)
    # 重新下载/续传期间先摘掉完成标记：下载失败的目录不能继续被当成“已下载完整”。
    (dest / _MARKER).unlink(missing_ok=True)
    _STATE[key] = _blank(key)
    mode = str(cfg.get("hf_xet_mode") or "auto").lower()
    xet = bool(xet_info()["available"]) and (
        mode == "on" or (mode != "off" and endpoint == OFFICIAL))
    _set(key, running=True, total_bytes=total,
         started_at=time.time(), msg="准备下载…", endpoint=endpoint,
         revision=revision, mirror_verified=bool(resolved["verified"]), xet=xet)
    threading.Thread(
        target=_run,
        args=(key, repo, dest, endpoint, revision, token, bool(resolved["verified"]), xet),
        daemon=True, name=f"hf-download-{key}").start()
    return {"ok": True, "msg": "已开始下载", "state": status(key)}


def verify(key: str, repo: str) -> dict[str, Any]:
    """手动核对：本地标记的 revision 是否还等于当前源站 revision。"""
    cfg = load_config()
    dest = Path(cfg["models_dir"]) / key
    marker = _read_marker(dest)
    if not marker:
        return {"ok": False, "msg": "本地没有下载完成标记，先下载完整"}
    endpoint = str(marker.get("endpoint") or cfg.get("hf_endpoint") or OFFICIAL)
    local_rev = str(marker.get("revision") or "")
    info = _remote_info(repo, endpoint, str(cfg.get("hf_token") or "").strip())
    remote_rev = str(info.get("sha") or "")
    if not remote_rev:
        return {"ok": False, "msg": f"连不上源站，无法核对：{info.get('error') or '未知错误'}"}
    same = bool(local_rev and local_rev == remote_rev)
    return {"ok": same, "local_revision": local_rev, "remote_revision": remote_rev,
            "mirror_verified": bool(marker.get("mirror_verified")),
            "files": int(marker.get("files") or 0), "bytes": int(marker.get("bytes") or 0),
            "msg": "文件与源站同一 revision" if same else "源站已更新，本地是旧 revision，建议重新下载"}


def partial_bytes(cfg: dict[str, Any], key: str) -> int:
    """半截仓库已经占用的磁盘空间。"""
    dest = Path(cfg["models_dir"]) / key
    if not dest.exists() or _read_marker(dest):
        return 0
    return _dir_bytes(dest)


def remove(key: str) -> dict[str, Any]:
    """删除整仓库本地目录（含半截目录和完成标记）。"""
    cfg = load_config()
    dest = Path(cfg["models_dir"]) / key
    if not dest.exists():
        _STATE.pop(key, None)
        return {"ok": True, "bytes": 0, "msg": "本地没有这个仓库目录"}
    st = _STATE.get(key) or {}
    if st.get("running"):
        return {"ok": False, "msg": "这个仓库正在下载，先取消或等下载结束再删除"}
    bytes_before = _dir_bytes(dest)
    try:
        shutil.rmtree(dest)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "msg": f"删除目录失败：{exc}"}
    _STATE.pop(key, None)
    return {"ok": True, "bytes": bytes_before, "msg": f"已删除本地副本，释放 {bytes_before / 2**30:.2f} GB"}
