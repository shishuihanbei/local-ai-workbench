"""知识库导入：把网页正文和 ZIP 压缩包里的文本文件取出来。

只做「取文本」这一步，入库、切块、审计仍由 routers/kb.py 复用 kb.add_document。
"""
from __future__ import annotations

import html as html_lib
import io
import re
import zipfile

import httpx

TEXT_SUFFIX = ("txt", "md", "markdown", "csv", "json", "log", "py", "html", "htm")
MAX_URL_BYTES = 5 * 1024 * 1024
MAX_CHARS = 200_000
MAX_ZIP_BYTES = 40 * 1024 * 1024
MAX_ZIP_FILES = 100
MAX_ZIP_RAW = 60 * 1024 * 1024

_TAG_RE = re.compile(r"<[^>]+>")
_DROP_BLOCK_RE = re.compile(
    r"(?is)<(script|style|noscript|svg|iframe|template|head)[^>]*>.*?</\1>")
_TITLE_RE = re.compile(r"(?is)<title[^>]*>(.*?)</title>")
_BLOCK_RE = re.compile(
    r"(?i)</?(p|div|section|article|li|ul|ol|tr|td|th|h[1-6]|br|hr|pre|blockquote|table|thead|tbody)[^>]*>")
_SPACE_RE = re.compile(r"[ \t\u00a0\u3000]+")
_LINE_RE = re.compile(r"\n{3,}")
_BAD_NAME = re.compile(r"[\\/:*?\"<>|]+")


def _decode(raw: bytes, charset: str = "") -> str:
    tries = [charset] if charset else []
    tries += ["utf-8", "gb18030", "utf-16", "big5"]
    for enc in tries:
        if not enc:
            continue
        try:
            return raw.decode(enc)
        except Exception:
            continue
    return raw.decode("utf-8", errors="replace")


def html_to_text(markup: str) -> tuple[str, str]:
    """返回（标题，正文）。去掉脚本样式，把块级标签换成换行。"""
    title = ""
    hit = _TITLE_RE.search(markup or "")
    if hit:
        title = html_lib.unescape(_TAG_RE.sub(" ", hit.group(1))).strip()
    text = _DROP_BLOCK_RE.sub(" ", markup or "")
    text = _BLOCK_RE.sub("\n", text)
    text = _TAG_RE.sub(" ", text)
    text = html_lib.unescape(text)
    lines = [_SPACE_RE.sub(" ", line).strip() for line in text.splitlines()]
    body = "\n".join(line for line in lines if line)
    return title[:200], _LINE_RE.sub("\n\n", body).strip()


def _safe_name(name: str) -> str:
    base = (name or "").split("/")[-1].split("\\")[-1]
    base = _BAD_NAME.sub("_", base).strip(" ._")
    return base[:120] or "未命名"


async def fetch_url_text(url: str) -> dict:
    """抓一个网页并抽正文。失败抛 ValueError，由路由转成 400。"""
    clean = (url or "").strip()
    if not re.match(r"^https?://\S+$", clean):
        raise ValueError("地址要以 http:// 或 https:// 开头")
    if len(clean) > 600:
        raise ValueError("地址太长")
    headers = {
        "User-Agent": "Mozilla/5.0 (compatible; LocalAIWorkbench/1.0)",
        "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5",
    }
    timeout = httpx.Timeout(connect=8, read=20, write=8, pool=8)
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True,
                                     headers=headers) as client:
            resp = await client.get(clean)
    except Exception as exc:
        raise ValueError(f"抓取失败：{str(exc)[:120]}")
    if resp.status_code >= 400:
        raise ValueError(f"网页返回 HTTP {resp.status_code}")
    raw = resp.content or b""
    if len(raw) > MAX_URL_BYTES:
        raise ValueError("网页太大（超过 5MB），请改用文件上传")
    ctype = str(resp.headers.get("content-type") or "").lower()
    charset = ""
    hit = re.search(r"charset=([\w\-]+)", ctype)
    if hit:
        charset = hit.group(1)
    text = _decode(raw, charset)
    if any(x in ctype for x in ("html", "xml")) or "<html" in text[:2000].lower():
        title, body = html_to_text(text)
    else:
        title, body = "", text.strip()
    if not body.strip():
        raise ValueError("这个地址没抓到正文：可能是纯图片页、需要登录，或内容由脚本动态渲染")
    if not title:
        title = clean.split("//", 1)[-1].split("?", 1)[0][:120]
    return {"url": clean, "final_url": str(resp.url), "title": title[:120],
            "text": body[:MAX_CHARS], "chars": len(body[:MAX_CHARS])}


def extract_zip(raw: bytes) -> list[dict]:
    """解压出可入库的文本文件：只认纯文本后缀，跳过目录与大文件。"""
    if not raw:
        raise ValueError("压缩包是空的")
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw))
    except Exception:
        raise ValueError("不是合法的 ZIP 压缩包")
    items: list[dict] = []
    total = 0
    for info in zf.infolist():
        if info.is_dir():
            continue
        name = _safe_name(info.filename)
        if not name or "__MACOSX" in info.filename or name.startswith("."):
            continue
        suffix = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if suffix not in TEXT_SUFFIX:
            continue
        size = int(info.file_size or 0)
        if size <= 0 or size > 4 * 1024 * 1024:
            continue
        total += size
        if total > MAX_ZIP_RAW or len(items) >= MAX_ZIP_FILES:
            break
        try:
            data = zf.read(info)
        except Exception:
            continue
        text = _decode(data)
        if suffix in ("html", "htm"):
            _t, text = html_to_text(text)
        text = text.strip()
        if not text:
            continue
        items.append({"title": name, "text": text[:MAX_CHARS], "chars": len(text[:MAX_CHARS])})
    if not items:
        raise ValueError("压缩包里没有可入库的文本文件（支持 txt/md/csv/json/log/py/html）")
    return items
