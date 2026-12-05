"""探测用 HTTP 客户端工厂。

Windows 上每次新建 httpx 客户端都会走 ssl.create_default_context，
把系统证书库重新加载一遍，单次要几百毫秒；后台每 30 秒探一次端口，
就会周期性烧掉一大截 CPU。明文 http 地址本来就不需要 TLS，
这里直接 verify=False，httpx 就不会创建 SSL 上下文。
"""
from __future__ import annotations

import httpx


def client(base: str, timeout: float) -> httpx.AsyncClient:
    if str(base or "").lower().startswith("http://"):
        return httpx.AsyncClient(timeout=timeout, verify=False)
    return httpx.AsyncClient(timeout=timeout)
