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

# 上游限流（429）时的原地重试节奏，单位秒。同一模型先等一会儿再试，
# 不换模型——用户选的模型不能在我们这儿被悄悄改掉。
RATE_LIMIT_WAITS = (1.5, 4.0)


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


def is_rate_limited(status: int, detail: str = "") -> bool:
    """上游限流：HTTP 429，或智谱那种 200 包着 code 1305 的写法。"""
    if int(status or 0) == 429:
        return True
    text = (detail or "").replace(" ", "").lower()
    return '"code":"1305"' in text or "访问量过大" in text or "rate_limit" in text


def rate_limit_message(who: str, retries: int = 0) -> str:
    """429 说人话：这不是我们坏了，是这个免费模型现在挤不进去。"""
    text = f"{who} 被上游限流（429）：这个模型当前访问量过大"
    if retries:
        text += f"，已原地重试 {retries} 次仍未恢复"
    return text + "。稍等 10–30 秒再发一次，或换一个模型 / 用本机模型。"
