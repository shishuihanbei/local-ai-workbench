"""扩展市场：精选目录 + 自定义 Registry + 固定 ref 下载 + 安装到技能/模板。

边界（照 P16 十步）：
- 市场只负责「找到 → 下载 → 校验 → 交给技能/模板的导入器」，装完一律 pending，
  真正能不能用仍要在技能页或智能体页审批一次，审批口径和 P15 完全一致；
- 来源必须可复现：GitHub 只认 tag（`v1.2.3`）或完整 commit（40/64 位 hex），
  分支这种会漂的 ref 一律拒绝；
- 直链 zip 必须给 sha256，否则不装——避免同一 URL 悄悄换包；
- 解压复用 `agent_skills.extract_zip_safely`：穿越、绝对路径、符号链接、加密条目、炸弹都拦；
- 下载上限 60MB，超了就断，不落半个包。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import shutil
import sqlite3
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

from ..config import DATA_DIR, DB_PATH
from . import agent_skills, agent_templates

SCHEMA = "workbench.market/v1"
FEATURED_PATH = Path(__file__).resolve().parent.parent / "marketplace" / "featured.json"

TAG_RE = re.compile(r"^v?\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.\-]+)?$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$|^[0-9a-f]{64}$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

CACHE_TTL = 600
MAX_DOWNLOAD = 60 * 1024 * 1024
GITHUB_ZIP = "https://codeload.github.com/{repo}/zip/{ref}"


def marketplace_dir() -> Path:
    p = DATA_DIR / "marketplace"
    (p / "cache").mkdir(parents=True, exist_ok=True)
    return p


def _connect() -> sqlite3.Connection:
    # T22：新增/改/删扩展源是同步写，默认 5 秒锁超时遇到备份或大事务就抛
    # database is locked（实测 7 秒写竞争下 400）。与 run_write_transaction_sync
    # 的 15 秒口径对齐，超时仍然抛错，不吞异常。
    conn = sqlite3.connect(str(DB_PATH), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


# ------------------------------------------------------------------ Registry

def _registry_out(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "kind": row["kind"],
        "url": row["url"],
        "enabled": bool(row["enabled"]),
        "sort": row["sort"],
        "last_fetched": row["last_fetched"] or 0,
        "last_error": row["last_error"] or "",
        "created_at": row["created_at"],
    }


def list_registries() -> list[dict[str, Any]]:
    try:
        conn = _connect()
        try:
            rows = conn.execute("SELECT * FROM market_registries ORDER BY sort,id").fetchall()
        finally:
            conn.close()
    except Exception:
        return []
    return [_registry_out(r) for r in rows]


def add_registry(name: str, kind: str, url: str) -> dict[str, Any]:
    name = (name or "").strip()
    url = (url or "").strip()
    if not name:
        raise ValueError("Registry 名称不能为空")
    if kind not in ("json", "file"):
        raise ValueError("Registry 类型只支持 json（网址）或 file（本机文件）")
    if not url:
        raise ValueError("请填写 registry.json 的地址或本机路径")
    if kind == "json" and not url.startswith(("https://", "http://")):
        raise ValueError("网址必须 http:// 或 https:// 开头")
    if kind == "file" and not Path(url).expanduser().is_file():
        raise ValueError(f"本机文件不存在：{url}")
    now = time.time()
    conn = _connect()
    try:
        cur = conn.execute(
            "INSERT INTO market_registries(name,kind,url,enabled,sort,created_at,updated_at) "
            "VALUES(?,?,?,1,0,?,?)", (name[:60], kind, url, now, now))
        rid = cur.lastrowid
        conn.commit()
    finally:
        conn.close()
    return {"id": rid, "name": name, "kind": kind, "url": url}


def update_registry(rid: int, **fields: Any) -> None:
    allowed = {k: v for k, v in fields.items() if k in ("name", "url", "enabled", "sort")}
    if not allowed:
        return
    sets = ",".join(f"{k}=?" for k in allowed)
    conn = _connect()
    try:
        cur = conn.execute(
            f"UPDATE market_registries SET {sets},updated_at=? WHERE id=?",
            (*allowed.values(), time.time(), rid))
        conn.commit()
        if cur.rowcount == 0:
            raise KeyError(rid)
    finally:
        conn.close()


def remove_registry(rid: int) -> None:
    conn = _connect()
    try:
        cur = conn.execute("DELETE FROM market_registries WHERE id=?", (rid,))
        conn.commit()
        if cur.rowcount == 0:
            raise KeyError(rid)
    finally:
        conn.close()
    _cache_file(rid).unlink(missing_ok=True)


def _source_stamp(reg: dict[str, Any]) -> str:
    """本机文件看 mtime，网址看空串（靠 TTL 或手动刷新）。"""
    if reg.get("kind") == "file":
        try:
            return str(Path(reg["url"]).expanduser().stat().st_mtime_ns)
        except Exception:
            return "0"
    return ""


def _cache_file(rid: Any) -> Path:
    return marketplace_dir() / "cache" / f"registry-{rid}.json"


def _read_registry(reg: dict[str, Any], force: bool = False) -> dict[str, Any]:
    """读 registry：先看缓存（10 分钟），过期再取；任何失败都只影响这一个源。"""
    cache = _cache_file(reg["id"])
    stamp = _source_stamp(reg)
    if not force and cache.is_file():
        try:
            data = json.loads(cache.read_text(encoding="utf-8"))
            fresh = time.time() - float(data.get("_fetched_at") or 0) < CACHE_TTL
            if fresh and data.get("_url") == reg["url"] and data.get("_stamp") == stamp:
                return data
        except Exception:
            pass
    try:
        if reg["kind"] == "file":
            text = Path(reg["url"]).expanduser().read_text(encoding="utf-8", errors="replace")
        else:
            text = _fetch_text(reg["url"])
        data = parse_registry(text)
        data["_fetched_at"] = time.time()
        data["_url"] = reg["url"]
        data["_stamp"] = stamp
        cache.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        _set_registry_state(reg["id"], time.time(), "")
        return data
    except Exception as exc:
        _set_registry_state(reg["id"], 0, f"{exc}"[:200])
        raise


def _set_registry_state(rid: int, fetched: float, err: str) -> None:
    try:
        conn = _connect()
        try:
            conn.execute("UPDATE market_registries SET last_fetched=?,last_error=? WHERE id=?",
                         (fetched, err, rid))
            conn.commit()
        finally:
            conn.close()
    except Exception:
        pass


def _fetch_text(url: str) -> str:
    timeout = httpx.Timeout(connect=8, read=20, write=8, pool=8)
    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        r = client.get(url, headers={"User-Agent": "LocalAIWorkbench/market"})
        if r.status_code != 200:
            raise RuntimeError(f"Registry 返回 {r.status_code}")
        if len(r.content) > 4 * 1024 * 1024:
            raise RuntimeError("Registry 超过 4MB，拒绝加载")
        return r.text


def parse_registry(text: str) -> dict[str, Any]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Registry JSON 解析失败：第 {exc.lineno} 行 {exc.msg}") from exc
    if not isinstance(data, dict):
        raise ValueError("Registry 必须是 JSON 对象")
    if data.get("schema") != SCHEMA:
        raise ValueError(f"Registry schema 必须是 {SCHEMA}")
    items = data.get("items")
    if not isinstance(items, list):
        raise ValueError("Registry 缺少 items 数组")
    if len(items) > 500:
        raise ValueError("Registry 条目最多 500 个")
    clean: list[dict[str, Any]] = []
    for i, raw in enumerate(items):
        clean.append(_normalize_item(raw, i))
    return {"schema": SCHEMA, "name": str(data.get("name") or ""), "items": clean}


def _normalize_item(raw: Any, index: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"items[{index}] 必须是对象")
    slug = str(raw.get("slug") or "").strip().lower()
    if not SLUG_RE.match(slug):
        raise ValueError(f"items[{index}].slug 不合规：{slug}")
    kind = str(raw.get("type") or "").strip()
    if kind not in ("skill", "agent"):
        raise ValueError(f"items[{index}].type 只能是 skill 或 agent")
    name = str(raw.get("name") or slug).strip()[:80]
    desc = str(raw.get("description") or "").strip()[:300]
    version = str(raw.get("version") or "").strip()[:20]
    tags = raw.get("tags") or []
    if not isinstance(tags, list):
        raise ValueError(f"items[{index}].tags 必须是数组")
    source = raw.get("source")
    if not isinstance(source, dict):
        raise ValueError(f"items[{index}].source 必须是对象")
    src_kind = str(source.get("kind") or "").strip()
    if src_kind not in ("inline", "github", "url"):
        raise ValueError(f"items[{index}].source.kind 只支持 inline、github 或 url")
    if src_kind == "inline":
        if kind == "skill":
            files = source.get("files")
            if not isinstance(files, dict) or "SKILL.md" not in files:
                raise ValueError(f"items[{index}] 内联技能必须给 files 且含 SKILL.md")
        else:
            if not isinstance(source.get("manifest"), dict):
                raise ValueError(f"items[{index}] 内联智能体必须给 manifest 对象")
    elif src_kind == "github":
        repo = str(source.get("repo") or "").strip()
        if not REPO_RE.match(repo):
            raise ValueError(f"items[{index}] repo 必须写成 owner/name")
        ref = str(source.get("ref") or "").strip()
        if not (TAG_RE.match(ref) or COMMIT_RE.match(ref)):
            raise ValueError(f"items[{index}] ref 必须是固定 tag 或完整 commit，分支会被拒：{ref}")
        path = str(source.get("path") or "").strip().strip("/")
        if path and ".." in path.split("/"):
            raise ValueError(f"items[{index}] path 里有 ..")
    else:
        url = str(source.get("url") or "").strip()
        if not url.startswith(("https://", "http://")):
            raise ValueError(f"items[{index}] 直链必须 http(s)")
        sha = str(source.get("sha256") or "").strip().lower()
        if not re.match(r"^[0-9a-f]{64}$", sha):
            raise ValueError(f"items[{index}] 直链来源必须给 sha256")
    return {
        "slug": slug,
        "type": kind,
        "name": name,
        "description": desc,
        "version": version,
        "tags": [str(t)[:20] for t in tags][:8],
        "author": str(raw.get("author") or "")[:60],
        "license": str(raw.get("license") or "")[:40],
        "homepage": str(raw.get("homepage") or "")[:200],
        "source": source,
        "_registry": "",
    }


def featured() -> dict[str, Any]:
    """内置精选目录随程序发布，离线也能看；条目全部内联，不依赖外部仓库。"""
    try:
        text = FEATURED_PATH.read_text(encoding="utf-8", errors="replace")
        data = parse_registry(text)
    except Exception as exc:
        return {"schema": SCHEMA, "name": "精选", "items": [], "error": str(exc)}
    for item in data["items"]:
        item["_registry"] = "featured"
    data["key"] = "featured"
    return data


# ------------------------------------------------------------------ 目录 / 搜索

def _installed_map() -> dict[str, dict[str, Any]]:
    conn = _connect()
    try:
        rows = conn.execute("SELECT * FROM market_installs").fetchall()
    finally:
        conn.close()
    out: dict[str, dict[str, Any]] = {}
    for row in rows:
        out[f"{row['type']}:{row['slug']}"] = {
            "type": row["type"],
            "slug": row["slug"],
            "version": row["version"],
            "target_slug": row["target_slug"],
            "registry": row["registry"],
            "ref": row["ref"],
            "sha256": row["sha256"],
            "installed_at": row["installed_at"],
        }
    return out


def _live_version(item_type: str, slug: str) -> str:
    if item_type == "skill":
        row = agent_skills.get(slug)
        return (row or {}).get("version", "") if row else ""
    row = agent_templates.get(slug)
    return (row or {}).get("version", "") if row else ""


def _ver_tuple(text: str) -> tuple:
    parts = re.findall(r"\d+", text or "")
    return tuple(int(p) for p in parts[:3]) if parts else ()


def catalog(include_disabled: bool = False) -> list[dict[str, Any]]:
    """精选 + 所有启用的自定义源，拼成一份带安装状态的目录。"""
    items: list[dict[str, Any]] = []
    feat = featured()
    for item in feat.get("items") or []:
        items.append({**item, "_registry_name": "精选"})
    errors: list[dict[str, Any]] = []
    for reg in list_registries():
        if not reg["enabled"] and not include_disabled:
            continue
        try:
            data = _read_registry(reg)
        except Exception as exc:
            errors.append({"id": reg["id"], "name": reg["name"], "error": str(exc)[:200]})
            continue
        for item in data.get("items") or []:
            items.append({**item, "_registry": str(reg["id"]), "_registry_name": reg["name"]})
    installed = _installed_map()
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        key = f"{item['type']}:{item['slug']}"
        if key in seen:
            continue
        seen.add(key)
        inst = installed.get(key)
        live = _live_version(item["type"], inst["target_slug"]) if inst else ""
        update = bool(inst and item["version"] and _ver_tuple(item["version"]) > _ver_tuple(live or inst["version"]))
        out.append({
            **item,
            "installed": bool(inst),
            "installed_version": live or (inst["version"] if inst else ""),
            "target_slug": inst["target_slug"] if inst else "",
            "update_available": update,
        })
    return out


def search(items: list[dict[str, Any]], q: str = "", kind: str = "", tag: str = "") -> list[dict[str, Any]]:
    q = (q or "").strip().lower()
    out = []
    for item in items:
        if kind and item["type"] != kind:
            continue
        if tag and tag not in (item.get("tags") or []):
            continue
        if q:
            hay = " ".join([item["slug"], item["name"], item["description"], " ".join(item.get("tags") or [])]).lower()
            if q not in hay:
                continue
        out.append(item)
    return out


def find_item(slug: str, kind: str = "") -> dict[str, Any] | None:
    for item in catalog(include_disabled=True):
        if item["slug"] == slug and (not kind or item["type"] == kind):
            return item
    return None


# ------------------------------------------------------------------ 安装

def _download(url: str, dest: Path, expect_sha: str = "") -> str:
    """流式下载到 dest，边下边算 sha256，超限就断开。"""
    digest = hashlib.sha256()
    total = 0
    timeout = httpx.Timeout(connect=10, read=60, write=10, pool=10)
    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        with client.stream("GET", url, headers={"User-Agent": "LocalAIWorkbench/market"}) as r:
            if r.status_code != 200:
                raise RuntimeError(f"下载失败：HTTP {r.status_code}")
            with open(dest, "wb") as fh:
                for chunk in r.iter_bytes(65536):
                    total += len(chunk)
                    if total > MAX_DOWNLOAD:
                        raise RuntimeError("包体超过 60MB，已取消")
                    fh.write(chunk)
                    digest.update(chunk)
    sha = digest.hexdigest()
    if expect_sha and sha != expect_sha:
        dest.unlink(missing_ok=True)
        raise RuntimeError(f"sha256 不符：期望 {expect_sha[:12]}…，实际 {sha[:12]}…")
    return sha


def _install_inline(item: dict[str, Any], staging: Path) -> str:
    """内联条目：把文件直接写出来，再走普通导入器。"""
    source = item["source"]
    slug = item["slug"]
    if item["type"] == "skill":
        root = staging / slug
        for rel, content in source["files"].items():
            rel_path = Path(str(rel).replace("\\", "/"))
            if rel_path.is_absolute() or ".." in rel_path.parts:
                raise ValueError(f"内联文件路径越界：{rel}")
            target = root / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(content), encoding="utf-8")
        agent_skills.import_path(str(root), overwrite=True)
        return slug
    root = staging / slug
    root.mkdir(parents=True, exist_ok=True)
    (root / "template.json").write_text(
        json.dumps(source["manifest"], ensure_ascii=False, indent=2), encoding="utf-8")
    got = agent_templates.import_source(str(root / "template.json"), overwrite=True)
    return got["slug"]


def _install_zip_payload(item: dict[str, Any], staging: Path) -> tuple[str, str]:
    """下载 zip → 安全解压 → 交给技能/模板导入器，返回 (target_slug, sha256)。"""
    source = item["source"]
    zip_path = staging / f"{item['slug']}.zip"
    if source["kind"] == "github":
        url = GITHUB_ZIP.format(repo=source["repo"], ref=source["ref"])
        sha = _download(url, zip_path, source.get("sha256") or "")
    else:
        url = source["url"]
        sha = _download(url, zip_path, source["sha256"])
    unpack = staging / "unpack"
    unpack.mkdir(parents=True, exist_ok=True)
    agent_skills.extract_zip_safely(zip_path, unpack)
    zip_path.unlink(missing_ok=True)

    # GitHub 包外面包了一层 <repo>-<ref>/，条目可以用 path 指到里面的子目录
    roots = [p for p in unpack.iterdir() if p.is_dir()]
    inner = unpack
    if len(roots) == 1 and not (unpack / "SKILL.md").is_file() and not (unpack / "template.json").is_file():
        inner = roots[0]
    wanted = (source.get("path") or "").strip("/")
    if wanted:
        inner = inner / wanted
        if not inner.is_dir():
            raise ValueError(f"包内找不到路径：{wanted}")
    if (inner / "SKILL.md").is_file():
        target = staging / item["slug"]
        if inner != target:
            shutil.copytree(inner, target, dirs_exist_ok=True)
        agent_skills.import_path(str(target), overwrite=True)
        return item["slug"], sha
    if (inner / "template.json").is_file():
        got = agent_templates.import_source(str(inner / "template.json"), overwrite=True)
        return got["slug"], sha
    raise ValueError("包里既没有 SKILL.md 也没有 template.json，不是可安装的扩展")


def _record_install(item: dict[str, Any], target_slug: str, sha: str, ref: str) -> dict[str, Any]:
    """落地安装记录（同步 sqlite3 写）。

    T27：这段原来是直接在 install() 协程里跑的同步写，锁冲突时最长阻塞事件循环 15 秒，
    会把同一循环里没 commit 的写事务一起钉住（自锁）。现在只在线程里执行。
    """
    wired = agent_skills.get(target_slug) if item["type"] == "skill" else agent_templates.get(target_slug)
    now = time.time()
    conn = _connect()
    try:
        conn.execute(
            "INSERT INTO market_installs(registry,slug,type,name,version,target_slug,ref,sha256,"
            "source,installed_at,status) VALUES(?,?,?,?,?,?,?,?,?,?,'pending') "
            "ON CONFLICT(slug,type) DO UPDATE SET registry=excluded.registry,"
            "name=excluded.name,version=excluded.version,target_slug=excluded.target_slug,"
            "ref=excluded.ref,sha256=excluded.sha256,source=excluded.source,"
            "installed_at=excluded.installed_at,status='pending'",
            (item.get("_registry") or "featured", item["slug"], item["type"], item["name"],
             item["version"], target_slug, ref, sha,
             json.dumps(item.get("source") or {}, ensure_ascii=False), now),
        )
        conn.commit()
    finally:
        conn.close()
    return {
        "slug": item["slug"],
        "type": item["type"],
        "target_slug": target_slug,
        "sha256": sha,
        "status": (wired or {}).get("status", "pending"),
        "warnings": (wired or {}).get("warnings", []),
    }


async def install(item: dict[str, Any]) -> dict[str, Any]:
    """安装 = 下载/解包/校验 + 交给导入器，结果一律 pending，等审批。"""
    staging = marketplace_dir() / f".staging-{uuid.uuid4().hex[:12]}"
    staging.mkdir(parents=True, exist_ok=True)
    try:
        if item["source"]["kind"] == "inline":
            target_slug = await asyncio.to_thread(_install_inline, item, staging)
            sha = hashlib.sha256(json.dumps(item["source"], sort_keys=True, ensure_ascii=False)
                                 .encode("utf-8")).hexdigest()
            ref = "inline"
        else:
            target_slug, sha = await asyncio.to_thread(_install_zip_payload, item, staging)
            ref = item["source"].get("ref") or ""
        return await asyncio.to_thread(_record_install, item, target_slug, sha, ref)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def uninstall(slug: str, item_type: str) -> None:
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM market_installs WHERE slug=? AND type=?",
                           (slug, item_type)).fetchone()
    finally:
        conn.close()
    if not row:
        raise KeyError(slug)
    if item_type == "skill":
        agent_skills.delete(row["target_slug"])
    else:
        agent_templates.delete(row["target_slug"])
    conn = _connect()
    try:
        conn.execute("DELETE FROM market_installs WHERE slug=? AND type=?", (slug, item_type))
        conn.commit()
    finally:
        conn.close()


def installed_list() -> list[dict[str, Any]]:
    out = []
    for key, inst in _installed_map().items():
        wired = (agent_skills.get(inst["target_slug"]) if inst["type"] == "skill"
                 else agent_templates.get(inst["target_slug"])) or {}
        out.append({**inst, "status": wired.get("status", "missing"),
                    "enabled": wired.get("enabled", False),
                    "live_version": wired.get("version", "")})
    return out
