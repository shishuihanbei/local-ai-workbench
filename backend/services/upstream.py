"""上游请求头：只有真的配了 Key 才发 Authorization。

以前各处都是 `f"Bearer {key}"` 直接拼字符串，Key 为空时 httpcore 会在发请求
之前就把请求判死：`LocalProtocolError: Illegal header value b'Bearer '`。
这个报错看起来像上游故障，实际是本地把空字符串当成了令牌，排查时会误导很久。

空 Key 的场景比想象中常见：本机 Ollama / 本机 llama.cpp 本来就不校验 Key、
兼容服务刚创建还没填、供应商配置被清空、定时任务没配内部访问令牌。
这里统一收口：空、纯空白、非字符串，一律不发这个头。
"""
from __future__ import annotations

from typing import Any


def auth_header(key: Any) -> dict[str, str]:
    """Key 有效时返回 Authorization 头，否则返回空字典。"""
    token = str(key or "").strip()
    return {"Authorization": f"Bearer {token}"} if token else {}


def json_headers(key: Any = "", extra: dict[str, str] | None = None) -> dict[str, str]:
    """JSON 请求用的头：Content-Type + 可选鉴权 + 可选附加头（空值不写）。"""
    headers = {"Content-Type": "application/json"}
    headers.update(auth_header(key))
    for name, value in (extra or {}).items():
        if value:
            headers[name] = value
    return headers
