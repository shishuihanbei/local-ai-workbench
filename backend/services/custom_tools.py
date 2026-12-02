"""自定义 HTTP 工具：后台登记 → 通用助手按 Function Calling 直接调。

定位：不引入插件市场，只让管理员把「一个能返回结果的 HTTP 接口」登记成工具，
比如 ComfyUI 的 /prompt 包一层、OpenAI Images 兼容接口、自家脚本的 /generate。
工具只在用户开启「通用助手」且模型支持工具调用时才生效。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import time
import urllib.parse
from typing import Any

import httpx

from ..config import TOOL_IMAGE_DIR
from ..db import execute, fetch_all, fetch_one

NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,31}$")
METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
IMAGE_EXT_RE = re.compile(r"(?i)\.(png|jpe?g|webp|gif|bmp|avif)(?:[?#]|$)")
VIDEO_EXT_RE = re.compile(r"(?i)\.(mp4|webm|mov|mkv|m4v)(?:[?#]|$)")
AUDIO_EXT_RE = re.compile(r"(?i)\.(mp3|wav|m4a|ogg|flac|aac)(?:[?#]|$)")
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MIME_EXT = {
    "image/png": "png", "image/jpeg": "jpg", "image/jpg": "jpg",
    "image/webp": "webp", "image/gif": "gif", "image/bmp": "bmp",
    "image/avif": "avif",
}
# ComfyUI 是一次提交、稍后出图：/prompt 只回 prompt_id，图片要去 /history 里翻。
COMFY_POLL_LIMIT = 120
COMFY_POLL_INTERVAL = 1.5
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
        "output_media": "image",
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
        "output_media": "image",
        "enabled": 0,
        "builtin": 1,
        "sort": 20,
    },
    {
        "name": "text_to_video",
        "title": "文生视频（OpenAI 兼容接口）",
        "description": ("根据一段画面描述生成短视频并返回视频地址；需要出片、做演示、生成动态素材时使用。"
                        "只适合同步返回视频地址的接口，任务型接口请用内置的 generate_video。"),
        "method": "POST",
        "url": "http://127.0.0.1:3080/v1/videos",
        "headers": '{"Content-Type":"application/json"}',
        "params_schema": json.dumps({
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "画面描述，含镜头、动作、风格"},
                "size": {"type": "string", "description": "分辨率，如 1280x720", "default": "1280x720"},
                "seconds": {"type": "integer", "description": "时长（秒），默认 5", "default": 5},
            },
            "required": ["prompt"],
        }, ensure_ascii=False),
        "body_template": '{"model":"{{model}}","prompt":"{{prompt}}","size":"{{size}}","seconds":{{seconds}}}',
        "timeout": 120,
        "allow_hosts": "127.0.0.1,192.168.5.7",
        "output_media": "video",
        "enabled": 0,
        "builtin": 1,
        "sort": 30,
    },
]

FIELDS = ("name", "title", "description", "method", "url", "headers",
          "params_schema", "body_template", "timeout", "allow_hosts", "roles",
          "output_media", "enabled", "sort")
ROLE_VALUES = ("admin", "user")
MEDIA_VALUES = ("text", "image", "video", "audio", "file", "any")


def normalize_media(raw: Any) -> str:
    """工具产出类型：决定前端用哪个卡片渲染，也提示模型该怎么用这个工具。"""
    text = str(raw or "").strip().lower()
    return text if text in MEDIA_VALUES else "text"


def normalize_roles(raw: Any) -> str:
    """把角色白名单收敛成逗号串；空串表示所有账号可见。"""
    text = str(raw or "").strip()
    if not text or text == "all":
        return ""
    parts = [p.strip().lower() for p in text.split(",") if p.strip()]
    unknown = [p for p in parts if p not in ROLE_VALUES]
    if unknown:
        raise ValueError("角色只能填 admin / user，或留空表示所有账号")
    return ",".join(sorted(set(parts)))


def role_allowed(row: dict[str, Any], role: str) -> bool:
    rules = [x.strip() for x in str(row.get("roles") or "").split(",") if x.strip()]
    if not rules:
        return True
    return str(role or "user") in rules


def _row_out(row: dict[str, Any]) -> dict[str, Any]:
    item = {k: row[k] for k in ("id", "name", "title", "description", "method", "url",
                                "headers", "params_schema", "body_template", "timeout",
                                "allow_hosts", "roles", "enabled", "builtin", "sort")}
    item["output_media"] = normalize_media(row.get("output_media"))
    item["enabled"] = bool(item["enabled"])
    item["builtin"] = bool(item["builtin"])
    item["timeout"] = float(item["timeout"])
    item["sort"] = int(item["sort"])
    item["roles"] = str(item.get("roles") or "")
    return item


def builtin_rows() -> list[dict[str, Any]]:
    return [dict(x) for x in BUILTIN]


async def list_rows(only_enabled: bool = False, role: str = "") -> list[dict[str, Any]]:
    sql = "SELECT * FROM custom_tools"
    if only_enabled:
        sql += " WHERE enabled=1"
    sql += " ORDER BY sort,id"
    rows = await fetch_all(sql)
    items = [_row_out(r) for r in rows or []]
    if role:
        items = [it for it in items if role_allowed(it, role)]
    return items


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
    try:
        normalize_roles(data.get("roles"))
    except ValueError as exc:
        return str(exc)
    raw_media = str(data.get("output_media") or "text").strip().lower()
    if raw_media not in MEDIA_VALUES:
        return "产出类型只能是 text / image / video / audio / file / any"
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
        "body_template,timeout,allow_hosts,roles,output_media,enabled,builtin,sort,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,0,?,?,?)",
        (data["name"].strip(), str(data.get("title") or data["name"]).strip(),
         str(data.get("description") or "").strip(), str(data.get("method") or "POST").upper(),
         str(data["url"]).strip(), str(data.get("headers") or "{}"),
         str(data.get("params_schema") or '{"type":"object","properties":{}}'),
         str(data.get("body_template") or ""), float(data.get("timeout") or 20),
         str(data.get("allow_hosts") or ""), normalize_roles(data.get("roles")),
         normalize_media(data.get("output_media")),
         1 if data.get("enabled") else 0,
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
        "params_schema=?,body_template=?,timeout=?,allow_hosts=?,roles=?,output_media=?,enabled=?,sort=?,"
        "updated_at=? WHERE id=?",
        (merged["name"], merged["title"], merged["description"], merged["method"], merged["url"],
         merged["headers"], merged["params_schema"], merged["body_template"],
         float(merged["timeout"]), merged["allow_hosts"], normalize_roles(merged.get("roles")),
         normalize_media(merged.get("output_media")),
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


def kind_of_url(text: str) -> str:
    """按扩展名判断链接指向哪种媒体；认不出当普通文件。"""
    head = str(text or "").split("?", 1)[0].split("#", 1)[0]
    if head.startswith("data:image/"):
        return "image"
    if head.startswith("data:video/"):
        return "video"
    if head.startswith("data:audio/"):
        return "audio"
    if IMAGE_EXT_RE.search(head):
        return "image"
    if VIDEO_EXT_RE.search(head):
        return "video"
    if AUDIO_EXT_RE.search(head):
        return "audio"
    return "file"


def collect_media(payload: Any, max_n: int = 8) -> list[dict[str, Any]]:
    """捞出所有可播放/可下载的地址，按类型标注。

    跟 collect_images 的区别：视频、音频也认。自定义工具跑视频/语音模型时，
    只有这个函数能把产物取出来；否则结果里只有一段没人看的 JSON。
    """
    found: list[dict[str, Any]] = []
    seen: set[str] = set()

    def push(url: str) -> None:
        url = url.strip()
        if not url or url in seen or len(found) >= max_n:
            return
        seen.add(url)
        kind = kind_of_url(url)
        name = url.rsplit("/", 1)[-1].split("?", 1)[0][:120] or kind
        found.append({"type": kind, "url": url, "name": name})

    def visit(node: Any, depth: int = 0) -> None:
        if len(found) >= max_n or depth > 8:
            return
        if isinstance(node, str):
            text = node.strip()
            if text.startswith(("data:image/", "data:video/", "data:audio/")):
                push(text)
            elif re.match(r"^https?://", text) and (
                    IMAGE_EXT_RE.search(text) or VIDEO_EXT_RE.search(text) or AUDIO_EXT_RE.search(text)):
                push(text)
            return
        if isinstance(node, dict):
            for key in ("b64_json", "image_base64", "video_base64", "audio_base64"):
                b64 = node.get(key)
                if isinstance(b64, str) and len(b64) > 32:
                    head = "image/png" if "image" in key else ("video/mp4" if "video" in key else "audio/mpeg")
                    push(f"data:{head};base64," + b64)
                    return
            for value in node.values():
                visit(value, depth + 1)
            return
        if isinstance(node, list):
            for value in node:
                visit(value, depth + 1)

    visit(payload)
    return found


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


def _ext_for(mime: str, url: str) -> str:
    base = (mime or "").split(";", 1)[0].strip().lower()
    if base in MIME_EXT:
        return MIME_EXT[base]
    found = re.search(r"(?i)\.(png|jpe?g|webp|gif|bmp|avif)", url.split("?", 1)[0])
    if found:
        ext = found.group(1).lower()
        return "jpg" if ext == "jpeg" else ext
    return "png"


def _save_image(raw: bytes, mime: str, url: str) -> str:
    """图片落到本机，返回可长期访问的站内地址；外链过期就只剩个红叉，不能直接给。"""
    digest = hashlib.sha1(raw + str(time.time()).encode()).hexdigest()
    name = f"{digest}.{_ext_for(mime, url)}"
    TOOL_IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    path = TOOL_IMAGE_DIR / name
    path.write_bytes(raw)
    return f"/api/files/tool-images/{name}"


async def cache_image(client: httpx.AsyncClient, src: str) -> str | None:
    """把 http(s) 或 data:image 的图片保存到本机；失败返回 None，调用方回退原地址。"""
    try:
        if src.startswith("data:image/"):
            header, _, data = src.partition(",")
            if not header.startswith("data:image/") or "base64" not in header:
                return None
            mime = header[5:].split(";", 1)[0]
            raw = base64.b64decode(data + "=" * (-len(data) % 4))
            if len(raw) > MAX_IMAGE_BYTES or not raw:
                return None
            return _save_image(raw, mime, src)
        if not re.match(r"^https?://", src):
            return None
        resp = await client.get(src, timeout=20, headers={"Accept": "image/*,*/*;q=0.8"})
        if resp.status_code != 200:
            return None
        mime = str(resp.headers.get("content-type") or "")
        if "image/" not in mime.lower():
            return None
        raw = resp.content or b""
        if not raw or len(raw) > MAX_IMAGE_BYTES:
            return None
        return _save_image(raw, mime, src)
    except Exception:
        return None


def _comfy_base(url: str) -> str:
    """ComfyUI 的提交地址一般是 <base>/prompt，取回 <base> 用来查 /history。"""
    try:
        parts = urllib.parse.urlsplit(url)
    except Exception:
        return ""
    path = parts.path.rstrip("/")
    if not path.endswith("/prompt"):
        return ""
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path[: -len("/prompt")], "", ""))


async def _comfy_images(client: httpx.AsyncClient, url: str, payload: Any,
                        timeout: float, stats: dict[str, Any] | None = None) -> list[str]:
    """轮询 /history/{prompt_id}，把 SaveImage 节点里生成的文件拼成 /view 地址。"""
    if not isinstance(payload, dict):
        return []
    prompt_id = str(payload.get("prompt_id") or "").strip()
    base = _comfy_base(url)
    if not prompt_id or not base:
        return []
    deadline = time.monotonic() + max(30, min(COMFY_POLL_LIMIT, float(timeout) + 60))
    while time.monotonic() < deadline:
        if stats is not None:
            stats["polls"] = int(stats.get("polls") or 0) + 1
        await asyncio.sleep(COMFY_POLL_INTERVAL)
        try:
            resp = await client.get(f"{base}/history/{prompt_id}", timeout=10)
            data = resp.json() if resp.status_code == 200 else {}
        except Exception:
            continue
        entry = (data or {}).get(prompt_id) or {}
        found: list[str] = []
        for node in (entry.get("outputs") or {}).values():
            for img in node.get("images") or []:
                if not isinstance(img, dict) or not img.get("filename"):
                    continue
                query = urllib.parse.urlencode({
                    "filename": img.get("filename", ""),
                    "subfolder": img.get("subfolder", ""),
                    "type": img.get("type", "output"),
                })
                found.append(f"{base}/view?{query}")
        if found:
            return found[:8]
    return []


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
    base_timeout = float(row.get("timeout") or 20)
    timeout = httpx.Timeout(connect=8, read=base_timeout, write=10, pool=10)
    started = time.monotonic()
    stats: dict[str, Any] = {"polls": 0}
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            if method in ("GET", "DELETE"):
                resp = await client.request(method, url, headers=headers,
                                            params={k: v for k, v in args.items()},
                                            content=body_text.encode() if body_text.strip() else None)
            else:
                resp = await client.request(method, url, headers=headers,
                                            content=body_text.encode() if body_text.strip() else None)
            raw_text = resp.text or ""
            payload: Any = None
            try:
                payload = json.loads(raw_text)
            except Exception:
                payload = None
            media_items = collect_media(payload if payload is not None else raw_text)
            images = [x["url"] for x in media_items if x["type"] == "image"]
            others = [x for x in media_items if x["type"] != "image"]
            polled = False
            if not images:
                images = await _comfy_images(client, url, payload, base_timeout, stats)
                polled = bool(images)
            # 不管图片来自哪，先落本机再给前端：ComfyUI 的 /view 和临时外链都会失效。
            cached = [c for c in [await cache_image(client, u) for u in images[:8]] if c]
        dur_ms = int((time.monotonic() - started) * 1000)
        text = raw_text
        ok = 200 <= resp.status_code < 300
        if payload is not None:
            body = json.dumps(_brief(payload), ensure_ascii=False, indent=2)[:2000]
        else:
            body = _brief(text)[:2000]
        note = f"HTTP {resp.status_code}，耗时 {dur_ms} 毫秒"
        if cached:
            note += f"，返回 {len(cached)} 张图片（已缓存到本机）"
            if polled:
                note += "，来自任务结果轮询"
        elif images:
            note += f"，返回 {len(images)} 张图片（原地址直接回填，可能过期）"
        if others:
            labels = {"video": "视频", "audio": "音频", "file": "文件"}
            kinds = sorted({x["type"] for x in others})
            note += f"，另有 {'/'.join(labels.get(k, k) for k in kinds)} {len(others)} 个"
        out_media = []
        for u in (cached or images):
            out_media.append({"type": "image", "url": u,
                              "name": str(u).rsplit("/", 1)[-1].split("?", 1)[0][:120] or "image"})
        out_media.extend(others)
        return {"ok": ok, "status": resp.status_code, "dur_ms": dur_ms,
                "images": cached or images, "media": out_media[:8],
                "text": f"{note}\n{body}", "polls": int(stats.get("polls") or 0),
                "error": "" if ok else f"HTTP {resp.status_code}: {text[:200]}"}
    except Exception as exc:
        dur_ms = int((time.monotonic() - started) * 1000)
        return {"ok": False, "status": 0, "dur_ms": dur_ms, "images": [], "media": [],
                "error": str(exc)[:200], "text": f"请求失败：{str(exc)[:200]}", "polls": int(stats.get("polls") or 0)}


SECRET_HEAD = ("authorization", "api-key", "x-api-key", "token", "cookie", "secret")


def mask_headers(headers: dict[str, Any]) -> dict[str, str]:
    """试跑展示用：把密钥类请求头打码，避免把 API Key 露在页面上。"""
    out: dict[str, str] = {}
    for k, v in (headers or {}).items():
        text = str(v)
        if any(s in str(k).lower() for s in SECRET_HEAD):
            out[str(k)] = "****" + text[-4:] if len(text) > 8 else "****"
        else:
            out[str(k)] = text[:120]
    return out


async def test_run(spec: dict[str, Any], args: dict[str, Any]) -> dict[str, Any]:
    """试跑：不落库，直接用页面上的配置发一次请求。"""
    err = validate(spec)
    if err:
        return {"ok": False, "error": err, "text": err, "polls": 0}
    result = await call(spec, args)
    try:
        heads = json.loads(spec.get("headers") or "{}")
        heads = heads if isinstance(heads, dict) else {}
    except Exception:
        heads = {}
    result["request"] = {
        "method": str(spec.get("method") or "POST").upper(),
        "url": str(spec.get("url") or ""),
        "body": _fill(str(spec.get("body_template") or ""), args)[:1200],
        "headers": mask_headers(heads),
        "args": {k: str(v)[:120] for k, v in (args or {}).items()},
    }
    return result
