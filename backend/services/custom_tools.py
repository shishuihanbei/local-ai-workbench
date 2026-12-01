"""自定义 HTTP 工具：后台登记 → 通用助手按 Function Calling 直接调。

定位：不引入插件市场，只让管理员把「一个能返回结果的 HTTP 接口」登记成工具，
比如 ComfyUI 的 /prompt 包一层、OpenAI Images 兼容接口、自家脚本的 /generate。
工具只在用户开启「通用助手」且模型支持工具调用时才生效。
"""
from __future__ import annotations

import json
import re
import time
from typing import Any

import httpx

from ..db import execute, fetch_all, fetch_one

NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,31}$")
METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
IMAGE_EXT_RE = re.compile(r"(?i)\.(png|jpe?g|webp|gif|bmp|avif)(?:[?#]|$)")
BUILTIN = [
    {
        "name": "generate_image",
        "title": "文生图（OpenAI Images 兼容）",
        "description": "根据一段画面描述生成图片并返回图片链接；需要画图、配图、生成封面时使用。",
        "method": "POST",
        "url": "http://127.0.0.1:3080/v1/images/generations",
        "headers": '{"Content-Type":"application/json"}',
        "params_schema": json.dumps({
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "画面描述，尽量具体"},
                "size": {"type": "string", "description": "尺寸，如 1024x1024", "default": "1024x1024"},
            },
            "required": ["prompt"],
        }, ensure_ascii=False),
        "body_template": '{"model":"{{model}}","prompt":"{{prompt}}","size":"{{size}}","n":1}',
        "timeout": 60,
        "allow_hosts": "127.0.0.1,192.168.5.7",
        "enabled": 0,
        "builtin": 1,
        "sort": 10,
    },
    {
        "name": "comfyui_text2image",
        "title": "ComfyUI 文生图",
        "description": "把一段描述提交给 ComfyUI 出图；需要在本机/局域网跑着 ComfyUI 并已加载模型。",
        "method": "POST",
        "url": "http://127.0.0.1:8188/prompt",
        "headers": '{"Content-Type":"application/json"}',
        "params_schema": json.dumps({
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "正向提示词"},
                "negative": {"type": "string", "description": "反向提示词", "default": ""},
            },
            "required": ["prompt"],
        }, ensure_ascii=False),
        "body_template": json.dumps({
            "prompt": {
                "3": {"class_type": "KSampler", "inputs": {
                    "seed": 0, "steps": 20, "cfg": 7, "sampler_name": "euler",
                    "scheduler": "normal", "denoise": 1,
                    "model": ["4", 0], "positive": ["6", 0], "negative": ["7", 0],
                    "latent_image": ["5", 0]}},
                "4": {"class_type": "CheckpointLoaderSimple",
                      "inputs": {"ckpt_name": "sd_xl_base_1.0.safetensors"}},
                "5": {"class_type": "EmptyLatentImage",
                      "inputs": {"width": 1024, "height": 1024, "batch_size": 1}},
                "6": {"class_type": "CLIPTextEncode", "inputs": {"text": "{{prompt}}", "clip": ["4", 1]}},
                "7": {"class_type": "CLIPTextEncode", "inputs": {"text": "{{negative}}", "clip": ["4", 1]}},
                "8": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["4", 2]}},
                "9": {"class_type": "SaveImage",
                      "inputs": {"filename_prefix": "wb", "images": ["8", 0]}},
            }
        }, ensure_ascii=False),
        "timeout": 30,
        "allow_hosts": "127.0.0.1,192.168.5.7",
        "enabled": 0,
        "builtin": 1,
        "sort": 20,
    },
]

FIELDS = ("name", "title", "description", "method", "url", "headers",
          "params_schema", "body_template", "timeout", "allow_hosts",
          "enabled", "sort")


def _row_out(row: dict[str, Any]) -> dict[str, Any]:
    item = {k: row[k] for k in ("id", "name", "title", "description", "method", "url",
                                "headers", "params_schema", "body_template", "timeout",
                                "allow_hosts", "enabled", "builtin", "sort")}
    item["enabled"] = bool(item["enabled"])
    item["builtin"] = bool(item["builtin"])
    item["timeout"] = float(item["timeout"])
    item["sort"] = int(item["sort"])
    return item


def builtin_rows() -> list[dict[str, Any]]:
    return [dict(x) for x in BUILTIN]


async def list_rows(only_enabled: bool = False) -> list[dict[str, Any]]:
    sql = "SELECT * FROM custom_tools"
    if only_enabled:
        sql += " WHERE enabled=1"
    sql += " ORDER BY sort,id"
    rows = await fetch_all(sql)
    return [_row_out(r) for r in rows or []]


async def get_row(tid: int) -> dict[str, Any] | None:
    row = await fetch_one("SELECT * FROM custom_tools WHERE id=?", (tid,))
    return _row_out(row) if row else None


async def by_name(name: str) -> dict[str, Any] | None:
    row = await fetch_one("SELECT * FROM custom_tools WHERE name=? AND enabled=1", (name,))
    return _row_out(row) if row else None


def _schema_of(row: dict[str, Any]) -> dict[str, Any]:
    try:
        schema = json.loads(row.get("params_schema") or "{}")
    except Exception:
        schema = {}
    if not isinstance(schema, dict) or schema.get("type") != "object":
        schema = {"type": "object", "properties": {}, "required": []}
    schema.setdefault("properties", {})
    return schema


def tool_def(row: dict[str, Any]) -> dict[str, Any]:
    """转成 OpenAI tools 里的一条 function。"""
    return {
        "type": "function",
        "function": {
            "name": row["name"],
            "description": (row.get("description") or row.get("title") or row["name"])[:400],
            "parameters": _schema_of(row),
        },
    }


def validate(data: dict[str, Any]) -> str:
    """返回空字符串表示通过，否则是中文错误原因。"""
    name = str(data.get("name") or "").strip()
    if not NAME_RE.match(name):
        return "工具名只能用字母/下划线开头，字母数字下划线，最多 32 位"
    url = str(data.get("url") or "").strip()
    if not re.match(r"^https?://\S+$", url):
        return "请求地址必须是 http:// 或 https:// 开头的完整地址"
    method = str(data.get("method") or "POST").upper()
    if method not in METHODS:
        return "请求方法只支持 GET/POST/PUT/PATCH/DELETE"
    try:
        headers = json.loads(str(data.get("headers") or "{}"))
        assert isinstance(headers, dict)
    except Exception:
        return "请求头必须是合法 JSON 对象"
    try:
        schema = json.loads(str(data.get("params_schema") or "{}"))
        assert isinstance(schema, dict) and schema.get("type") == "object"
    except Exception:
        return "参数表必须是 type=object 的 JSON Schema"
    try:
        raw = data.get("timeout")
        timeout = 20.0 if raw is None or raw == "" else float(raw)
        assert 1 <= timeout <= 120
    except Exception:
        return "超时时间要在 1–120 秒之间"
    return ""


async def save_new(data: dict[str, Any]) -> dict[str, Any]:
    now = time.time()
    err = validate(data)
    if err:
        raise ValueError(err)
    if await fetch_one("SELECT id FROM custom_tools WHERE name=?", (data["name"].strip(),)):
        raise ValueError("已有同名工具，换个名字")
    await execute(
        "INSERT INTO custom_tools(name,title,description,method,url,headers,params_schema,"
        "body_template,timeout,allow_hosts,enabled,builtin,sort,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,0,?,?,?)",
        (data["name"].strip(), str(data.get("title") or data["name"]).strip(),
         str(data.get("description") or "").strip(), str(data.get("method") or "POST").upper(),
         str(data["url"]).strip(), str(data.get("headers") or "{}"),
         str(data.get("params_schema") or '{"type":"object","properties":{}}'),
         str(data.get("body_template") or ""), float(data.get("timeout") or 20),
         str(data.get("allow_hosts") or ""), 1 if data.get("enabled") else 0,
         int(data.get("sort") or 0), now, now))
    row = await fetch_one("SELECT id FROM custom_tools WHERE name=?", (data["name"].strip(),))
    return _row_out(await fetch_one("SELECT * FROM custom_tools WHERE id=?", (row["id"],))) if row else {}


async def update(tid: int, data: dict[str, Any]) -> dict[str, Any] | None:
    row = await get_row(tid)
    if not row:
        return None
    merged = {**row, **{k: v for k, v in data.items() if k in FIELDS}}
    err = validate(merged)
    if err:
        raise ValueError(err)
    dup = await fetch_one("SELECT id FROM custom_tools WHERE name=? AND id<>?", (merged["name"], tid))
    if dup:
        raise ValueError("已有同名工具，换个名字")
    await execute(
        "UPDATE custom_tools SET name=?,title=?,description=?,method=?,url=?,headers=?,"
        "params_schema=?,body_template=?,timeout=?,allow_hosts=?,enabled=?,sort=?,updated_at=? "
        "WHERE id=?",
        (merged["name"], merged["title"], merged["description"], merged["method"], merged["url"],
         merged["headers"], merged["params_schema"], merged["body_template"],
         float(merged["timeout"]), merged["allow_hosts"],
         1 if merged["enabled"] else 0, int(merged["sort"]), time.time(), tid))
    return await get_row(tid)


async def remove(tid: int) -> bool:
    row = await get_row(tid)
    if not row:
        return False
    await execute("DELETE FROM custom_tools WHERE id=?", (tid,))
    return True


def _allowed(row: dict[str, Any], url: str) -> bool:
    rules = [x.strip().lower() for x in str(row.get("allow_hosts") or "").split(",") if x.strip()]
    if not rules:
        return True
    host = url.split("//", 1)[-1].split("/", 1)[0].split("?", 1)[0]
    hostname = host.split("@")[-1].split(":")[0].lower()
    return hostname in rules or host.lower() in rules


def _fill(template: str, args: dict[str, Any]) -> str:
    """把 {{参数名}} 换成入参；字符串值做 JSON 转义，避免提示词里的引号把 JSON 弄坏。"""

    def repl(match: re.Match[str]) -> str:
        key = match.group(1)
        value = args.get(key, "")
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False)
        return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")

    return re.sub(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}", repl, template or "")


def collect_images(payload: Any, max_n: int = 8) -> list[str]:
    """从任意 JSON 响应里捞图片地址（url/链接字符串、data:image、b64_json）。"""
    found: list[str] = []

    def visit(node: Any) -> None:
        if len(found) >= max_n:
            return
        if isinstance(node, str):
            text = node.strip()
            if text.startswith("data:image/"):
                found.append(text)
            elif re.match(r"^https?://", text) and IMAGE_EXT_RE.search(text.split("?", 1)[0]):
                found.append(text)
            return
        if isinstance(node, dict):
            b64 = node.get("b64_json") or node.get("image_base64") or node.get("base64")
            if isinstance(b64, str) and len(b64) > 32:
                found.append("data:image/png;base64," + b64)
                return
            for value in node.values():
                visit(value)
            return
        if isinstance(node, list):
            for value in node:
                visit(value)

    visit(payload)
    return found[:max_n]


def _brief(node: Any, depth: int = 0) -> Any:
    """回灌给模型的正文里不要把 base64 整段带进去，长字符串只留个头。"""
    if depth > 6:
        return "…"
    if isinstance(node, str):
        return node if len(node) <= 200 else node[:40] + f"…(已省略 {len(node)} 字符)"
    if isinstance(node, dict):
        return {k: _brief(v, depth + 1) for k, v in node.items()}
    if isinstance(node, list):
        return [_brief(v, depth + 1) for v in node[:20]]
    return node


async def call(row: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    """真正发一次请求，返回可回灌给模型的结果。"""
    url = str(row["url"])
    if not _allowed(row, url):
        return {"ok": False, "error": "目标地址不在允许列表内", "text": "工具被拒绝：目标地址不在允许列表内"}
    method = str(row.get("method") or "POST").upper()
    try:
        headers = json.loads(row.get("headers") or "{}")
        headers = headers if isinstance(headers, dict) else {}
    except Exception:
        headers = {}
    headers.setdefault("Content-Type", "application/json")
    body_text = _fill(row.get("body_template") or "", args)
    timeout = httpx.Timeout(connect=8, read=float(row.get("timeout") or 20),
                            write=10, pool=10)
    started = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            if method in ("GET", "DELETE"):
                resp = await client.request(method, url, headers=headers,
                                            params={k: v for k, v in args.items()},
                                            content=body_text.encode() if body_text.strip() else None)
            else:
                resp = await client.request(method, url, headers=headers,
                                            content=body_text.encode() if body_text.strip() else None)
        dur_ms = int((time.monotonic() - started) * 1000)
        text = resp.text or ""
        payload: Any = None
        try:
            payload = json.loads(text)
        except Exception:
            payload = None
        images = collect_images(payload if payload is not None else text)
        ok = 200 <= resp.status_code < 300
        if payload is not None:
            body = json.dumps(_brief(payload), ensure_ascii=False, indent=2)[:2000]
        else:
            body = _brief(text)[:2000]
        note = f"HTTP {resp.status_code}，耗时 {dur_ms} 毫秒"
        if images:
            note += f"，返回 {len(images)} 张图片"
        return {"ok": ok, "status": resp.status_code, "dur_ms": dur_ms,
                "images": images, "text": f"{note}\n{body}",
                "error": "" if ok else f"HTTP {resp.status_code}: {text[:200]}"}
    except Exception as exc:
        dur_ms = int((time.monotonic() - started) * 1000)
        return {"ok": False, "status": 0, "dur_ms": dur_ms, "images": [],
                "error": str(exc)[:200], "text": f"请求失败：{str(exc)[:200]}"}


async def test_run(spec: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    """试跑：不落库，直接用页面上的配置发一次请求。"""
    err = validate(spec)
    if err:
        return {"ok": False, "error": err, "text": err}
    result = await call(spec, args)
    result["request"] = {
        "method": str(spec.get("method") or "POST").upper(),
        "url": str(spec.get("url") or ""),
        "body": _fill(str(spec.get("body_template") or ""), args)[:1200],
    }
    return result
