"""节点代理的公开端点：注册、领令牌、心跳。

这三个端点故意不带管理员会话：跑在别的机器上的代理没有 Cookie，只能凭
配对码 / 代理令牌访问。安全边界靠三点撑着——配对码 10 分钟过期且一次性、
注册按来源 IP 限流、令牌只存哈希；除此之外不接受任何命令下发。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Header, Request

from ..config import load_config
from ..errors import CLUSTER_NODE_INVALID, error
from ..services import agent_link, agent_tls

router = APIRouter(prefix="/api/cluster/agent", tags=["cluster-agent"])


def _client_ip(request: Request) -> str:
    forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    if forwarded:
        return forwarded[:64]
    return (request.client.host if request.client else "")[:64]


@router.post("/register")
async def register(request: Request, body: dict[str, Any]):
    via_mtls, _fp, _node = agent_tls.trusted_transport(request.headers)
    try:
        return await agent_link.register(body or {}, _client_ip(request), tls=via_mtls)
    except ValueError as exc:
        raise error(400, str(exc), CLUSTER_NODE_INVALID)


@router.get("/claim/{claim}")
async def claim(claim: str):
    return await agent_link.claim(claim)


@router.post("/heartbeat")
async def heartbeat(request: Request, body: dict[str, Any],
                    authorization: str = Header(default="")):
    token = authorization[7:].strip() if authorization.lower().startswith("bearer ") else ""
    via_mtls, fingerprint, _node = agent_tls.trusted_transport(request.headers)
    try:
        return await agent_link.heartbeat(
            token, body or {}, cert_fingerprint=fingerprint, via_mtls=via_mtls,
            enforce=bool(load_config().get("agent_tls_enforce")))
    except PermissionError as exc:
        raise error(401, str(exc), "agent_token_invalid")
