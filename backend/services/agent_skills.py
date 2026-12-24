"""Agent Skills（agentskills.io 规范）：导入、校验、权限清单与审批。

和 `services/skills.py` 的「对话技能」不是一回事：
- 对话技能 = 管理员手写的一段提示词，选中即追加到系统提示词；
- Agent Skill = 一个目录或压缩包，至少含一个 `SKILL.md`（YAML frontmatter + 正文），
  可能带 `references/`、`assets/`、`scripts/`。

安全口径（照任务书 P15）：
- 导入不等于执行。这一版只把 `SKILL.md` 正文当提示词注入，**任何脚本都不运行**，
  所以导入本身不产生代码执行风险；
- 导入内容一律先当不可信：文件名、目录名、frontmatter 全部校验，越界直接拒绝；
- 权限清单只记录作者"声称要什么"，默认一条都不授予，审批只决定「能不能在聊天里用」；
- ZIP 先查路径穿越、符号链接、加密条目、压缩炸弹、超大解压，再落盘。
"""
from __future__ import annotations

import json
import logging
import random
import re
import shutil
import sqlite3
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Iterable

from ..config import DATA_DIR, DB_PATH

log = logging.getLogger("workbench.agent_skills")

# 目录名：小写字母数字开头，允许 - 和 _，最长 64
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")

MAX_FILES = 2000
MAX_TOTAL_BYTES = 50 * 1024 * 1024
MAX_SINGLE_BYTES = 20 * 1024 * 1024
MAX_SKILL_MD = 200_000
MAX_BODY_STORE = 20_000
MAX_BODY_CHAT = 8_000
MAX_DESCRIPTION = 500
MAX_RATIO = 200          # 解压后 / 压缩包 超过这个倍数当压缩炸弹
MAX_DEPTH = 2

# 权限词表：只认这几个名字，别的一律记成 unknown
PERMISSIONS: dict[str, str] = {
    "filesystem.read": "读文件",
    "filesystem.write": "写文件",
    "network": "访问网络",
    "shell": "执行命令",
    "system": "系统管理",
}

# 常见工具名 → 权限（Claude / agentskills 风格 allowed-tools）
TOOL_PERMISSIONS: dict[str, str] = {
    "Read": "filesystem.read", "Glob": "filesystem.read", "Grep": "filesystem.read",
    "Write": "filesystem.write", "Edit": "filesystem.write", "NotebookEdit": "filesystem.write",
    "WebFetch": "network", "WebSearch": "network",
    "Bash": "shell", "BashOutput": "shell", "KillShell": "shell",
}

_CACHE: list[dict[str, Any]] = []
_CACHE_LOADED = False


def skills_dir() -> Path:
    p = DATA_DIR / "agent_skills"
    p.mkdir(parents=True, exist_ok=True)
    return p


# ------------------------------------------------------------------ frontmatter

def _strip_comment(line: str) -> str:
    """去掉行尾注释；引号里的 # 不算注释。"""
    quote = ""
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i]
    return line


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """解析 `---` 包住的 YAML 子集，返回 (字典, 正文)。

    只支持两层结构：`key: value`、`key:` + 缩进两格的 `- item` 或 `sub: value`。
    多行块（`|` / `>`）、制表符缩进、更深层级一律报错——宁可拒绝，也别猜作者的意思。
    """
    raw = text.lstrip("\ufeff")
    lines = raw.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("SKILL.md 缺少 YAML frontmatter（第一行必须是 ---）")
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() in ("---", "..."):
            end = i
            break
    if end is None:
        raise ValueError("SKILL.md 的 frontmatter 没有闭合（缺少第二个 ---）")

    data: dict[str, Any] = {}
    current: str | None = None
    nested_kind: str | None = None      # list | map
    nested_key: str | None = None       # 嵌套 map 里正在写的子键
    for lineno, line in enumerate(lines[1:end], start=2):
        if not line.strip() or line.strip().startswith("#"):
            continue
        if "\t" in line[: len(line) - len(line.lstrip())]:
            raise ValueError(f"frontmatter 第 {lineno} 行用了制表符缩进，请改成空格")
        stripped = _strip_comment(line).rstrip()
        if not stripped.strip():
            continue
        indent = len(stripped) - len(stripped.lstrip(" "))
        body = stripped.strip()
        if indent == 0:
            if ":" not in body:
                raise ValueError(f"frontmatter 第 {lineno} 行不是 key: value 形式")
            key, _, value = body.partition(":")
            key = key.strip()
            value = value.strip()
            if not key:
                raise ValueError(f"frontmatter 第 {lineno} 行缺少键名")
            if value in ("|", ">", "|-", ">-", "|+", ">+"):
                raise ValueError(f"frontmatter 的 {key} 用了多行块，请写成一行")
            if value:
                data[key] = _unquote(value)
                current, nested_kind, nested_key = key, None, None
            else:
                data[key] = {}
                current, nested_kind, nested_key = key, None, None
        elif indent == 2:
            if current is None:
                raise ValueError(f"frontmatter 第 {lineno} 行的缩进没有归属的键")
            if body.startswith("- "):
                if nested_kind == "map":
                    raise ValueError(f"frontmatter 的 {current} 不能同时是列表和字典")
                if not isinstance(data.get(current), list):
                    data[current] = []
                data[current].append(_unquote(body[2:].strip()))
                nested_kind = "list"
            elif ":" in body:
                if nested_kind == "list":
                    raise ValueError(f"frontmatter 的 {current} 不能同时是列表和字典")
                if not isinstance(data.get(current), dict):
                    data[current] = {}
                sub, _, value = body.partition(":")
                sub = sub.strip()
                if value.strip():
                    data[current][sub] = _unquote(value.strip())
                    nested_key = None
                else:
                    data[current][sub] = []
                    nested_key = sub
                nested_kind = "map"
            else:
                raise ValueError(f"frontmatter 第 {lineno} 行无法解析：{body[:40]}")
        elif indent == 4 and nested_kind == "map" and nested_key:
            if not body.startswith("- "):
                raise ValueError(f"frontmatter 第 {lineno} 行只支持在子键下继续写列表")
            bucket = data[current].get(nested_key)
            if not isinstance(bucket, list):
                raise ValueError(f"frontmatter 的 {current}.{nested_key} 不是列表")
            bucket.append(_unquote(body[2:].strip()))
        else:
            raise ValueError(f"frontmatter 第 {lineno} 行缩进过深或格式不支持")

    text_body = "\n".join(lines[end + 1:]).strip()
    return data, text_body


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    if isinstance(value, dict):
        return []
    return [p.strip() for p in str(value).replace(",", " ").split() if p.strip()]


def permissions_from_meta(meta: dict[str, Any]) -> dict[str, Any]:
    """把 frontmatter 的 permissions / allowed-tools 归一成权限清单。

    返回 `{"declared": [...], "unknown": [...], "tools": [...]}`；
    declared 只含词表里的名字，unknown 原样留着给管理员看——不认识的权限不能假装授予。
    """
    declared: list[str] = []
    unknown: list[str] = []
    for item in _as_list(meta.get("permissions")):
        key = item.strip().lower()
        if key in PERMISSIONS:
            if key not in declared:
                declared.append(key)
        elif key not in unknown:
            unknown.append(key)
    tools: list[str] = []
    for tool in _as_list(meta.get("allowed-tools")) + _as_list(meta.get("allowed_tools")):
        if tool not in tools:
            tools.append(tool)
        perm = TOOL_PERMISSIONS.get(tool)
        if perm and perm not in declared:
            declared.append(perm)
        elif not perm and tool not in unknown:
            unknown.append(tool)
    return {"declared": declared, "unknown": unknown, "tools": tools}


# ------------------------------------------------------------------ 目录扫描

def _entry_kind(rel: str) -> str:
    first = rel.split("/", 1)[0]
    return {
        "references": "reference", "assets": "asset", "scripts": "script",
    }.get(first, "skill" if rel.lower() == "skill.md" else "other")


def _normalize_zip_name(name: str) -> str:
    raw = name.replace("\\", "/")
    if raw.startswith("/") or re.match(r"^[a-zA-Z]:", raw):
        raise ValueError(f"压缩包里有绝对路径：{name}")
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ValueError(f"压缩包里有向上越界的路径：{name}")
    return "/".join(parts)


def _scan_tree(root: Path) -> list[dict[str, Any]]:
    """列文件并做体积/数量校验；符号链接直接拒绝（跟过去可能读到盘外）。"""
    files: list[dict[str, Any]] = []
    total = 0
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"技能目录里不允许符号链接：{path.relative_to(root).as_posix()}")
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        size = path.stat().st_size
        if size > MAX_SINGLE_BYTES:
            raise ValueError(f"单个文件超过 20MB：{rel}")
        total += size
        if total > MAX_TOTAL_BYTES:
            raise ValueError("技能目录总大小超过 50MB")
        files.append({"path": rel, "size": size, "kind": _entry_kind(rel)})
        if len(files) > MAX_FILES:
            raise ValueError("技能目录文件数超过 2000 个")
    if not files:
        raise ValueError("技能目录是空的")
    return files


def _find_skill_md(root: Path) -> tuple[Path, Path]:
    """定位 SKILL.md，返回 (技能根目录, SKILL.md 路径)。

    支持两种布局：根目录直接放 SKILL.md，或只有一个顶层目录、里面放 SKILL.md。
    """
    if (root / "SKILL.md").is_file():
        return root, root / "SKILL.md"
    subdirs = [p for p in root.iterdir() if p.is_dir() and not p.name.startswith("__")]
    if len(subdirs) == 1 and (subdirs[0] / "SKILL.md").is_file():
        return subdirs[0], subdirs[0] / "SKILL.md"
    raise ValueError("没找到 SKILL.md（应放在压缩包根目录，或唯一的顶层目录里）")


def _manifest_from(root: Path, source_kind: str, source_path: str,
                   fallback_slug: str) -> dict[str, Any]:
    files = _scan_tree(root)
    skill_root, md_path = _find_skill_md(root)
    if skill_root != root:
        prefix = skill_root.relative_to(root).as_posix() + "/"
        stray = [f["path"] for f in files if not f["path"].startswith(prefix)]
        if stray:
            raise ValueError(f"技能包根目录下有多余文件（{stray[0]}），请只放一个技能目录")
        files = [{**f, "path": f["path"][len(prefix):]} for f in files]
        slug = skill_root.name
    else:
        # SKILL.md 直接放在包的根目录：用导入源的名字当 slug，暂存目录名不作数
        slug = fallback_slug
    if not SLUG_RE.match(slug):
        raise ValueError(f"技能目录名不合规：{slug}（只允许小写字母、数字、- 和 _，最长 64）")
    if md_path.stat().st_size > MAX_SKILL_MD:
        raise ValueError("SKILL.md 超过 200KB")
    meta, body = parse_frontmatter(md_path.read_text(encoding="utf-8", errors="replace"))
    name = str(meta.get("name") or "").strip() or slug
    description = str(meta.get("description") or "").strip()
    if not description:
        raise ValueError("frontmatter 缺少 description（用户端要靠它说明这个技能干什么）")
    if len(name) > 80:
        raise ValueError("name 超过 80 字")
    if len(description) > MAX_DESCRIPTION:
        description = description[:MAX_DESCRIPTION] + "…"
    if len(body) > MAX_BODY_STORE:
        body = body[:MAX_BODY_STORE]
    scripts = [f["path"] for f in files if f["kind"] == "script"]
    return {
        "slug": slug,
        "name": name,
        "description": description,
        "version": str(meta.get("version") or "").strip()[:40],
        "license": str(meta.get("license") or "").strip()[:80],
        "source_kind": source_kind,
        "source_path": source_path[:400],
        "body": body,
        "frontmatter": meta,
        "permissions": permissions_from_meta(meta),
        "files": files,
        "scripts": scripts,
        "skill_root": skill_root,
    }


# ------------------------------------------------------------------ 导入

def _stage_dir() -> Path:
    path = skills_dir() / f".staging-{uuid.uuid4().hex[:12]}"
    path.mkdir(parents=True, exist_ok=False)
    return path


def import_path(target: str, overwrite: bool = False) -> dict[str, Any]:
    """从本机路径导入：目录或 .zip。

    校验全部通过才落盘；中途任何异常都清掉暂存目录，不留下半个技能。
    """
    raw = (target or "").strip().strip('"')
    if not raw:
        raise ValueError("请填写技能目录或 .zip 的路径")
    src = Path(raw).expanduser()
    if not src.exists():
        raise FileNotFoundError(f"路径不存在：{raw}")

    staging = _stage_dir()
    try:
        if src.is_dir():
            _copy_dir_safely(src, staging)
            manifest = _manifest_from(staging, "dir", str(src), src.name.lower())
        elif src.is_file() and src.suffix.lower() == ".zip":
            extract_zip_safely(src, staging)
            manifest = _manifest_from(staging, "zip", str(src), src.stem.lower())
        else:
            raise ValueError("只支持目录或 .zip 文件")

        slug = manifest["slug"]
        final = skills_dir() / slug
        if final.exists() and not overwrite:
            raise FileExistsError(f"同名技能已存在：{slug}（要覆盖请勾选“覆盖同名技能”）")
        if final.exists():
            shutil.rmtree(final, ignore_errors=True)
        skill_root = manifest.pop("skill_root")
        shutil.move(str(skill_root), str(final))
        shutil.rmtree(staging, ignore_errors=True)
        manifest["path"] = str(final)
        _save_row(manifest, overwrite=overwrite)
        reload_cache()
        return get(slug) or manifest
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _copy_dir_safely(src: Path, dst: Path) -> None:
    total = 0
    count = 0
    for path in sorted(src.rglob("*")):
        rel = path.relative_to(src)
        if path.is_symlink():
            raise ValueError(f"技能目录里不允许符号链接：{rel.as_posix()}")
        if path.is_dir():
            continue
        if path.name.startswith("__pycache__") or path.suffix in (".pyc", ".pyo"):
            continue
        size = path.stat().st_size
        count += 1
        total += size
        if count > MAX_FILES:
            raise ValueError("技能目录文件数超过 2000 个")
        if size > MAX_SINGLE_BYTES:
            raise ValueError(f"单个文件超过 20MB：{rel.as_posix()}")
        if total > MAX_TOTAL_BYTES:
            raise ValueError("技能目录总大小超过 50MB")
        out = dst / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, out)


def extract_zip_safely(src: Path, dst: Path) -> None:
    try:
        zf = zipfile.ZipFile(src)
    except zipfile.BadZipFile as exc:
        raise ValueError("不是有效的 zip 文件") from exc
    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_FILES:
            raise ValueError("压缩包条目超过 2000 个")
        total = 0
        for info in infos:
            name = _normalize_zip_name(info.filename)
            if not name:
                continue
            if info.flag_bits & 0x1:
                raise ValueError(f"压缩包里有加密条目：{name}")
            mode = (info.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise ValueError(f"压缩包里有符号链接：{name}")
            if info.is_dir():
                continue
            if info.file_size > MAX_SINGLE_BYTES:
                raise ValueError(f"单个文件超过 20MB：{name}")
            total += info.file_size
            if total > MAX_TOTAL_BYTES:
                raise ValueError("解压后总大小超过 50MB")
            out = (dst / name).resolve()
            if dst.resolve() not in out.parents:
                raise ValueError(f"压缩包条目越界：{name}")
            out.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as reader, open(out, "wb") as writer:
                shutil.copyfileobj(reader, writer)
        try:
            ratio = (total / max(src.stat().st_size, 1))
        except OSError:
            ratio = 0
        if ratio > MAX_RATIO and total > 10 * 1024 * 1024:
            shutil.rmtree(dst, ignore_errors=True)
            raise ValueError(f"压缩比异常（约 {int(ratio)}:1），疑似压缩炸弹，已拒绝")


# ------------------------------------------------------------------ 存储

def _connect() -> sqlite3.Connection:
    """同步连接只给审批这类短写用。

    sqlite3 默认只等 5 秒锁，备份/大事务一占就抛 ``database is locked``（T20
    全量里复现过，T21 用真实持锁复现）。这里和 ``db.run_write_transaction_sync``、
    ``backup`` 保持同一口径：15 秒，等不到再失败。
    """
    conn = sqlite3.connect(str(DB_PATH), timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


# 单次 15 秒等待仍不够稳：T22 全量里量到同一个库存在最长 20.7 秒的连续写锁占用
# （备份/危险操作/其它写者叠加），一次等待跨过 15 秒就直接 500。这里在明确是锁冲突时
# 分次重试（每次仍是 15 秒等待），总共三次；真的是长期不可用仍会抛错，不吞异常。
LOCK_ATTEMPTS = 3
LOCK_RETRY_SLEEP = 0.5


def _write_with_retry(sql: str, params: tuple, *, what: str) -> int:
    """执行一条短写，遇 ``database is locked`` 分次重试；返回受影响行数。"""
    for attempt in range(1, LOCK_ATTEMPTS + 1):
        try:
            conn = _connect()
            try:
                cur = conn.execute(sql, params)
                conn.commit()
                return int(cur.rowcount or 0)
            finally:
                conn.close()
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower() or attempt == LOCK_ATTEMPTS:
                raise
            log.warning("%s：写锁被占用，第 %s/%s 次重试", what, attempt, LOCK_ATTEMPTS)
            # T23-02：全量并发下多线程/多连接的重试间隔完全相同会继续抢同一把锁，
            # 加一点随机抖动打散，避免同步重试把等待窗口越叠越长。
            time.sleep(LOCK_RETRY_SLEEP * attempt + random.uniform(0.05, 0.35))
    return 0  # pragma: no cover - 循环内必然 return 或 raise


def _save_row(manifest: dict[str, Any], overwrite: bool) -> None:
    now = time.time()
    perms = manifest["permissions"]
    conn = _connect()
    try:
        existing = conn.execute(
            "SELECT id FROM agent_skills WHERE slug=?", (manifest["slug"],)
        ).fetchone()
        values = (
            manifest["name"], manifest["description"], manifest["version"], manifest["license"],
            manifest["source_kind"], manifest["source_path"], manifest["body"],
            json.dumps(manifest["frontmatter"], ensure_ascii=False),
            json.dumps(perms, ensure_ascii=False),
            json.dumps(manifest["files"], ensure_ascii=False),
            json.dumps(manifest["scripts"], ensure_ascii=False),
            manifest["path"],
        )
        if existing and overwrite:
            conn.execute(
                "UPDATE agent_skills SET name=?,description=?,version=?,license=?,source_kind=?,"
                "source_path=?,body=?,frontmatter_json=?,permissions_json=?,granted_json='[]',"
                "files_json=?,scripts_json=?,path=?,status='pending',enabled=0,note='',"
                "updated_at=?,checked_at=0 WHERE slug=?",
                (*values, now, manifest["slug"]),
            )
        else:
            conn.execute(
                "INSERT INTO agent_skills(slug,name,description,version,license,source_kind,"
                "source_path,body,frontmatter_json,permissions_json,granted_json,files_json,"
                "scripts_json,path,status,enabled,note,created_at,updated_at,checked_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,'[]',?,?,?,'pending',0,'',?,?,0)",
                (manifest["slug"], *values, now, now),
            )
        conn.commit()
    finally:
        conn.close()


def _row_to_item(row: sqlite3.Row) -> dict[str, Any]:
    def _load(text: Any, fallback: Any) -> Any:
        try:
            return json.loads(text or "")
        except Exception:
            return fallback

    perms = _load(row["permissions_json"], {"declared": [], "unknown": [], "tools": []})
    scripts = _load(row["scripts_json"], [])
    return {
        "slug": row["slug"],
        "name": row["name"],
        "description": row["description"],
        "version": row["version"],
        "license": row["license"],
        "source_kind": row["source_kind"],
        "source_path": row["source_path"],
        "path": row["path"],
        "status": row["status"],
        "enabled": bool(row["enabled"]),
        "permissions": perms.get("declared", []),
        "unknown_permissions": perms.get("unknown", []),
        "tools": perms.get("tools", []),
        "granted": _load(row["granted_json"], []),
        "files": _load(row["files_json"], []),
        "scripts": scripts,
        "has_scripts": bool(scripts),
        "note": row["note"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "checked_at": row["checked_at"],
        "body_chars": len(row["body"] or ""),
    }


def list_all() -> list[dict[str, Any]]:
    try:
        conn = _connect()
        try:
            rows = conn.execute("SELECT * FROM agent_skills ORDER BY updated_at DESC").fetchall()
        finally:
            conn.close()
    except Exception:
        return []
    return [_row_to_item(r) for r in rows]


def get(slug: str) -> dict[str, Any] | None:
    for item in list_all():
        if item["slug"] == slug:
            return item
    return None


def _body_of(slug: str) -> str:
    conn = _connect()
    try:
        row = conn.execute("SELECT body FROM agent_skills WHERE slug=?", (slug,)).fetchone()
        return (row["body"] if row else "") or ""
    finally:
        conn.close()


def approve(slug: str, granted: Iterable[str] | None = None) -> None:
    """批准技能可用。granted 只记录管理员勾选项，默认一条不授予（权限清单此刻只是声明）。"""
    item = get(slug)
    if not item:
        raise KeyError(slug)
    allowed = set(item["permissions"])
    picks = [p for p in (granted or []) if p in allowed]
    _write_with_retry(
        "UPDATE agent_skills SET status='approved',enabled=1,granted_json=?,"
        "checked_at=?,updated_at=? WHERE slug=?",
        (json.dumps(picks, ensure_ascii=False), time.time(), time.time(), slug),
        what=f"批准技能 {slug}",
    )
    reload_cache()


def reject(slug: str, note: str = "") -> None:
    _set(slug, status="rejected", enabled=0, note=note[:200])


def set_enabled(slug: str, enabled: bool) -> None:
    item = get(slug)
    if not item:
        raise KeyError(slug)
    if enabled and item["status"] != "approved":
        raise ValueError("还没批准，不能启用")
    _set(slug, enabled=1 if enabled else 0)


def _set(slug: str, **fields: Any) -> None:
    if not fields:
        return
    sets = ",".join(f"{k}=?" for k in fields)
    affected = _write_with_retry(
        f"UPDATE agent_skills SET {sets},updated_at=? WHERE slug=?",
        (*fields.values(), time.time(), slug),
        what=f"更新技能 {slug}",
    )
    if affected == 0:
        raise KeyError(slug)
    reload_cache()


def delete(slug: str) -> None:
    item = get(slug)
    if not item:
        raise KeyError(slug)
    target = Path(item["path"])
    root = skills_dir().resolve()
    try:
        resolved = target.resolve()
        if root == resolved or root in resolved.parents:
            shutil.rmtree(resolved, ignore_errors=True)
    except OSError:
        pass
    conn = _connect()
    try:
        conn.execute("DELETE FROM agent_skills WHERE slug=?", (slug,))
        conn.commit()
    finally:
        conn.close()
    reload_cache()


def missing_files(item: dict[str, Any]) -> list[str]:
    """登记的相对路径在磁盘上还能不能对上，给界面标「文件缺失」。"""
    base = Path(item.get("path") or "")
    if not base.is_dir():
        return ["整个技能目录不见了"]
    return [f["path"] for f in item.get("files", []) if not (base / f["path"]).is_file()]


# ------------------------------------------------------------------ 聊天接入

def chat_prompt(item: dict[str, Any]) -> str:
    """注入聊天用的提示词：自我介绍 + 正文，明确「只是做法参考」。"""
    head = f"当前启用 Agent Skill「{item['name']}」。"
    if item.get("description"):
        head += item["description"]
    body = _body_of(item["slug"])[:MAX_BODY_CHAT]
    tail = "以上是该技能自带的说明，只作为做法参考；它不能执行脚本、不能读写文件、不能联网。"
    return "\n\n".join([head, body, tail]) if body else "\n\n".join([head, tail])


def chat_skills() -> list[dict[str, Any]]:
    """批准且启用的技能，转成对话技能清单里的条目。"""
    out: list[dict[str, Any]] = []
    for item in list_all():
        if item["status"] != "approved" or not item["enabled"]:
            continue
        out.append({
            "id": f"agent_{item['slug']}",
            "slug": item["slug"],
            "name": item["name"],
            "hint": item["description"][:40],
            "icon": "spark",
            "prompt": chat_prompt(item),
            "enabled": True,
            "custom": True,
            "agent_skill": True,
        })
    return out


def reload_cache() -> None:
    global _CACHE, _CACHE_LOADED
    _CACHE = chat_skills()
    _CACHE_LOADED = True


def cached_chat_skills() -> list[dict[str, Any]]:
    if not _CACHE_LOADED:
        reload_cache()
    return _CACHE
