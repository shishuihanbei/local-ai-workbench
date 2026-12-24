"""Agent 模板（Workbench Agent Template Manifest）：导入、schema 校验、落成智能体。

一个模板就是一份 JSON 清单，声明这个角色用什么模型、带哪些技能、开哪些工具、
系统提示词写什么。导入只做校验和登记，**批准后才生成（或更新）一条智能体**，
用户端「智能体」下拉里立刻可选——聊天本来就会应用智能体的模型和系统提示词，
所以这一层不需要改聊天链路。

schema 固定 `workbench.agent/v1`，字段是白名单：多写一个不认识的键就拒绝，
避免以后同名不同义地悄悄漂移。模型没装、技能不存在、MCP 服务不存在都只记警告，
不拦导入——清单可以先进来，等环境补齐再批准。
"""
from __future__ import annotations

import json
import re
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

from ..config import DATA_DIR, DB_PATH
from . import agent_skills, skills

SCHEMA = "workbench.agent/v1"
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
VERSION_RE = re.compile(r"^\d{1,4}\.\d{1,4}\.\d{1,4}$")

MAX_MANIFEST_BYTES = 256 * 1024
MAX_PROMPT = 4000
MAX_DESCRIPTION = 200
MAX_GREETING = 500
MAX_SUGGESTIONS = 8
MAX_SUGGESTION = 120
MAX_SKILLS = 12
MAX_MCP = 8

TOP_KEYS = {
    "schema", "slug", "name", "description", "avatar", "model", "system_prompt",
    "skills", "tools", "greeting", "suggestions", "permissions", "version",
    "author", "license", "requires",
}
REQUIRED_KEYS = {"schema", "slug", "name", "system_prompt"}
TOOL_KEYS = {"web", "kb", "docgen", "mcp", "agent_mode"}
DOCGEN_FORMATS = {"", "docx", "xlsx", "pptx", "pdf"}
TEMPLATE_PERMISSIONS = set(agent_skills.PERMISSIONS)
STATUSES = {"pending", "approved", "rejected"}


def templates_dir() -> Path:
    p = DATA_DIR / "agent_templates"
    p.mkdir(parents=True, exist_ok=True)
    return p


# ------------------------------------------------------------------ schema

def _err(field: str, msg: str) -> ValueError:
    return ValueError(f"template.{field}：{msg}")


def _str(manifest: dict[str, Any], key: str, limit: int, *, required: bool = False) -> str:
    value = manifest.get(key, "")
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise _err(key, "必须是字符串")
    value = value.strip()
    if required and not value:
        raise _err(key, "不能为空")
    if len(value) > limit:
        raise _err(key, f"超过 {limit} 字")
    return value


def _str_list(manifest: dict[str, Any], key: str, *, limit: int, item_limit: int) -> list[str]:
    value = manifest.get(key, [])
    if value is None:
        return []
    if not isinstance(value, list):
        raise _err(key, "必须是字符串数组")
    if len(value) > limit:
        raise _err(key, f"最多 {limit} 项")
    out: list[str] = []
    for i, item in enumerate(value):
        if not isinstance(item, str):
            raise _err(f"{key}[{i}]", "必须是字符串")
        text = item.strip()
        if not text:
            continue
        if len(text) > item_limit:
            raise _err(f"{key}[{i}]", f"超过 {item_limit} 字")
        if text not in out:
            out.append(text)
    return out


def _tools(manifest: dict[str, Any]) -> dict[str, Any]:
    raw = manifest.get("tools", {})
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise _err("tools", "必须是对象")
    extra = set(raw) - TOOL_KEYS
    if extra:
        raise _err("tools", f"不认识的键：{', '.join(sorted(extra))}")
    out: dict[str, Any] = {}
    for key in ("web", "kb", "agent_mode"):
        if key in raw:
            if not isinstance(raw[key], bool):
                raise _err(f"tools.{key}", "必须是 true / false")
            out[key] = raw[key]
    if "docgen" in raw:
        fmt = raw["docgen"]
        if not isinstance(fmt, str) or fmt not in DOCGEN_FORMATS:
            raise _err("tools.docgen", "只能是 docx、xlsx、pptx、pdf 或空")
        out["docgen"] = fmt
    if "mcp" in raw:
        servers = raw["mcp"]
        if not isinstance(servers, list) or len(servers) > MAX_MCP:
            raise _err("tools.mcp", f"必须是数组，最多 {MAX_MCP} 项")
        names: list[str] = []
        for i, name in enumerate(servers):
            if not isinstance(name, str) or not name.strip():
                raise _err(f"tools.mcp[{i}]", "必须是非空字符串")
            if name.strip() not in names:
                names.append(name.strip())
        out["mcp"] = names
    return out


def _requires(manifest: dict[str, Any]) -> dict[str, Any]:
    raw = manifest.get("requires", {})
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise _err("requires", "必须是对象")
    extra = set(raw) - {"min_context", "gpu_memory_gb"}
    if extra:
        raise _err("requires", f"不认识的键：{', '.join(sorted(extra))}")
    out: dict[str, Any] = {}
    if "min_context" in raw:
        value = raw["min_context"]
        if not isinstance(value, int) or not 512 <= value <= 1_000_000:
            raise _err("requires.min_context", "必须是 512–1000000 的整数")
        out["min_context"] = value
    if "gpu_memory_gb" in raw:
        value = raw["gpu_memory_gb"]
        if not isinstance(value, (int, float)) or not 0 <= value <= 1024:
            raise _err("requires.gpu_memory_gb", "必须是 0–1024 的数字")
        out["gpu_memory_gb"] = float(value)
    return out


def parse_manifest(raw: str | dict[str, Any]) -> dict[str, Any]:
    """把 JSON 文本或字典校验成规范清单。只做结构校验，不碰数据库。"""
    if isinstance(raw, str):
        if len(raw.encode("utf-8")) > MAX_MANIFEST_BYTES:
            raise ValueError(f"清单文件超过 {MAX_MANIFEST_BYTES // 1024}KB")
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSON 解析失败：第 {exc.lineno} 行 {exc.msg}") from exc
    elif isinstance(raw, dict):
        data = raw
    else:
        raise ValueError("清单必须是 JSON 对象")
    if not isinstance(data, dict):
        raise ValueError("清单必须是 JSON 对象")

    extra = set(data) - TOP_KEYS
    if extra:
        raise ValueError(f"template：不认识的字段 {', '.join(sorted(extra))}（v1 只认白名单）")
    missing = REQUIRED_KEYS - set(data)
    if missing:
        raise ValueError(f"template：缺少必填字段 {', '.join(sorted(missing))}")

    if data.get("schema") != SCHEMA:
        raise ValueError(f"template.schema：必须是 {SCHEMA}")

    slug = _str(data, "slug", 64, required=True).lower()
    if not SLUG_RE.match(slug):
        raise _err("slug", "只允许小写字母、数字、- 和 _，最长 64")

    name = _str(data, "name", 60, required=True)
    description = _str(data, "description", MAX_DESCRIPTION)
    avatar = _str(data, "avatar", 8) or "🤖"
    model = _str(data, "model", 120)
    prompt = _str(data, "system_prompt", MAX_PROMPT, required=True)
    greeting = _str(data, "greeting", MAX_GREETING)

    skills_list = _str_list(data, "skills", limit=MAX_SKILLS, item_limit=64)
    for sid in skills_list:
        if not re.match(r"^[a-z0-9][a-z0-9_\-]{0,63}$", sid):
            raise _err("skills", f"技能 id 不合规：{sid}")

    permissions = _str_list(data, "permissions", limit=8, item_limit=32)
    unknown_perms = [p for p in permissions if p not in TEMPLATE_PERMISSIONS]
    if unknown_perms:
        raise _err("permissions", f"不认识的权限：{', '.join(unknown_perms)}")

    version = _str(data, "version", 20)
    if version and not VERSION_RE.match(version):
        raise _err("version", "请写成 x.y.z")

    suggestions = _str_list(data, "suggestions", limit=MAX_SUGGESTIONS,
                            item_limit=MAX_SUGGESTION)

    return {
        "schema": SCHEMA,
        "slug": slug,
        "name": name,
        "description": description,
        "avatar": avatar,
        "model": model,
        "system_prompt": prompt,
        "skills": skills_list,
        "tools": _tools(data),
        "greeting": greeting,
        "suggestions": suggestions,
        "permissions": permissions,
        "version": version,
        "author": _str(data, "author", 80),
        "license": _str(data, "license", 80),
        "requires": _requires(data),
    }


def check_environment(manifest: dict[str, Any],
                      mcp_names: set[str] | None = None) -> list[str]:
    """环境层面的提醒：模型没装、技能/ MCP 不存在。只记警告，不拦导入。"""
    warnings: list[str] = []
    model = manifest.get("model") or ""
    if model:
        try:
            conn = sqlite3.connect(str(DB_PATH))
            try:
                row = conn.execute(
                    "SELECT 1 FROM models WHERE key=? OR label=? OR alias=? "
                    "OR file_path LIKE ? OR filename LIKE ? LIMIT 1",
                    (model, model, model, f"%{model}%", f"%{model}%")).fetchone()
            finally:
                conn.close()
            if not row:
                warnings.append(f"模型「{model}」当前没装，批准后聊天会沿用用户已有模型")
        except Exception:
            pass
    known = {s["id"] for s in skills.list_public()} | {s["id"] for s in skills._all()}
    for sid in manifest.get("skills") or []:
        if sid not in known:
            warnings.append(f"技能「{sid}」不存在或未启用，这一条在模板里保留但不生效")
    servers = (manifest.get("tools") or {}).get("mcp") or []
    if servers and mcp_names is not None:
        for srv in servers:
            if srv not in mcp_names:
                warnings.append(f"MCP 服务「{srv}」没注册，工具调用会跳过")
    return warnings


# ------------------------------------------------------------------ 存储

def _connect() -> sqlite3.Connection:
    # T22：批准/拒绝/导入模板是同步写，默认 5 秒锁超时在写竞争下会 500
    # database is locked（实测 7 秒写竞争可复现）。统一到 15 秒，超时仍抛错。
    conn = sqlite3.connect(str(DB_PATH), timeout=15)
    conn.execute("PRAGMA busy_timeout=15000")
    conn.row_factory = sqlite3.Row
    return conn


def _row_to_item(row: sqlite3.Row) -> dict[str, Any]:
    def _load(text: Any, fallback: Any) -> Any:
        try:
            return json.loads(text or "")
        except Exception:
            return fallback

    return {
        "slug": row["slug"],
        "name": row["name"],
        "description": row["description"],
        "avatar": row["avatar"],
        "model": row["model"],
        "version": row["version"],
        "license": row["license"],
        "author": row["author"],
        "status": row["status"],
        "agent_id": row["agent_id"],
        "manifest": _load(row["manifest_json"], {}),
        "warnings": _load(row["warnings_json"], []),
        "source_path": row["source_path"],
        "path": row["path"],
        "note": row["note"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def list_all() -> list[dict[str, Any]]:
    try:
        conn = _connect()
        try:
            rows = conn.execute("SELECT * FROM agent_templates ORDER BY updated_at DESC").fetchall()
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


def import_source(source: str, overwrite: bool = False,
                  mcp_names: set[str] | None = None) -> dict[str, Any]:
    """source 可以是 .json 文件路径、目录（找 template.json），或直接给 JSON 文本。"""
    raw = (source or "").strip()
    if not raw:
        raise ValueError("请填写模板 JSON 的路径，或直接粘贴清单")
    source_path = ""
    text = raw
    if raw.startswith("{"):
        pass
    else:
        path = Path(raw.strip('"')).expanduser()
        if path.is_dir():
            path = path / "template.json"
        if not path.is_file():
            raise FileNotFoundError(f"找不到模板文件：{raw}")
        if path.stat().st_size > MAX_MANIFEST_BYTES:
            raise ValueError(f"清单文件超过 {MAX_MANIFEST_BYTES // 1024}KB")
        text = path.read_text(encoding="utf-8", errors="replace")
        source_path = str(path)

    manifest = parse_manifest(text)
    warnings = check_environment(manifest, mcp_names)
    slug = manifest["slug"]
    target_dir = templates_dir() / slug
    if target_dir.exists() and not overwrite:
        raise FileExistsError(f"同名模板已存在：{slug}（要覆盖请勾选「覆盖同名模板」）")
    target_dir.mkdir(parents=True, exist_ok=True)
    (target_dir / "template.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    now = time.time()
    conn = _connect()
    try:
        existing = conn.execute("SELECT id FROM agent_templates WHERE slug=?", (slug,)).fetchone()
        if existing:
            conn.execute(
                "UPDATE agent_templates SET name=?,description=?,avatar=?,model=?,version=?,"
                "license=?,author=?,manifest_json=?,warnings_json=?,source_path=?,path=?,"
                "status='pending',note='',updated_at=? WHERE slug=?",
                (manifest["name"], manifest["description"], manifest["avatar"], manifest["model"],
                 manifest["version"], manifest["license"], manifest["author"],
                 json.dumps(manifest, ensure_ascii=False), json.dumps(warnings, ensure_ascii=False),
                 source_path, str(target_dir), now, slug),
            )
        else:
            conn.execute(
                "INSERT INTO agent_templates(slug,name,description,avatar,model,version,license,"
                "author,manifest_json,warnings_json,source_path,path,status,agent_id,note,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'pending',NULL,'',?,?)",
                (slug, manifest["name"], manifest["description"], manifest["avatar"],
                 manifest["model"], manifest["version"], manifest["license"], manifest["author"],
                 json.dumps(manifest, ensure_ascii=False), json.dumps(warnings, ensure_ascii=False),
                 source_path, str(target_dir), now, now),
            )
        conn.commit()
    finally:
        conn.close()
    return get(slug) or {}


def _compose_prompt(manifest: dict[str, Any]) -> str:
    """系统提示词 = 作者原文 + 绑定的技能/工具说明，让模型知道自己能用什么。"""
    parts = [manifest["system_prompt"]]
    skill_lines: list[str] = []
    for sid in manifest.get("skills") or []:
        item = skills.get(sid)
        if item:
            skill_lines.append(f"- {item['name']}：{item.get('hint') or ''}".rstrip("："))
    if skill_lines:
        parts.append("可用技能（用户选中时会把该技能的做法拼进提示词）：\n" + "\n".join(skill_lines))
    tools = manifest.get("tools") or {}
    on = []
    if tools.get("web"):
        on.append("联网检索")
    if tools.get("kb"):
        on.append("个人知识库")
    if tools.get("docgen"):
        on.append({"docx": "Word", "xlsx": "Excel", "pptx": "PPT", "pdf": "PDF"}[tools["docgen"]])
    if tools.get("agent_mode"):
        on.append("通用助手工具闭环")
    if tools.get("mcp"):
        on.append("MCP 工具：" + "、".join(tools["mcp"]))
    if on:
        parts.append("默认能力：" + "；".join(on))
    return "\n\n".join(parts)[:MAX_PROMPT]


def approve(slug: str) -> dict[str, Any]:
    """批准 = 按清单生成或更新一条智能体，用户端立刻可选。"""
    item = get(slug)
    if not item:
        raise KeyError(slug)
    manifest = item["manifest"]
    name = manifest["name"]
    prompt = _compose_prompt(manifest)
    now = time.time()
    conn = _connect()
    try:
        row = conn.execute("SELECT * FROM agents WHERE LOWER(name)=LOWER(?)", (name,)).fetchone()
        if row and row["template_slug"] and row["template_slug"] != slug:
            raise ValueError(f"智能体名称「{name}」被另一个模板占用：{row['template_slug']}")
        if row and not row["template_slug"]:
            raise ValueError(f"已经有同名智能体「{name}」，是手工建的，请先在智能体列表改名或删除")
        tools_json = json.dumps(manifest.get("tools") or {}, ensure_ascii=False)
        if row:
            agent_id = row["id"]
            conn.execute(
                "UPDATE agents SET description=?,avatar=?,system_prompt=?,model=?,enabled=1,"
                "template_slug=?,tools_json=?,updated_at=? WHERE id=?",
                (manifest["description"], manifest["avatar"], prompt, manifest["model"],
                 slug, tools_json, now, agent_id),
            )
        else:
            cur = conn.execute(
                "INSERT INTO agents(name,description,avatar,system_prompt,model,visibility,owner_id,"
                "enabled,sort,created_at,updated_at,template_slug,tools_json) "
                "VALUES(?,?,?,?,?,'public',NULL,1,0,?,?,?,?)",
                (name, manifest["description"], manifest["avatar"], prompt, manifest["model"],
                 now, now, slug, tools_json),
            )
            agent_id = cur.lastrowid
        conn.execute(
            "UPDATE agent_templates SET status='approved',agent_id=?,updated_at=? WHERE slug=?",
            (agent_id, now, slug),
        )
        conn.commit()
    finally:
        conn.close()
    return get(slug) or {}


def reject(slug: str, note: str = "") -> dict[str, Any]:
    conn = _connect()
    try:
        cur = conn.execute(
            "UPDATE agent_templates SET status='rejected',note=?,updated_at=? WHERE slug=?",
            (note[:200], time.time(), slug),
        )
        conn.commit()
        if cur.rowcount == 0:
            raise KeyError(slug)
    finally:
        conn.close()
    return get(slug) or {}


def delete(slug: str) -> None:
    item = get(slug)
    if not item:
        raise KeyError(slug)
    conn = _connect()
    try:
        agent_id = item.get("agent_id")
        if agent_id:
            conn.execute("DELETE FROM agents WHERE id=? AND template_slug=?", (agent_id, slug))
        conn.execute("DELETE FROM agent_templates WHERE slug=?", (slug,))
        conn.commit()
    finally:
        conn.close()
    target = templates_dir() / slug
    root = templates_dir().resolve()
    try:
        resolved = target.resolve()
        if root in resolved.parents:
            shutil.rmtree(resolved, ignore_errors=True)
    except OSError:
        pass


def template_of_agent(agent_id: int) -> str:
    conn = _connect()
    try:
        row = conn.execute("SELECT template_slug FROM agents WHERE id=?", (agent_id,)).fetchone()
        return (row["template_slug"] if row else "") or ""
    finally:
        conn.close()
