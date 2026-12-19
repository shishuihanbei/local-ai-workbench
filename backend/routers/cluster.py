"""多机算力池管理 API。"""
from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, Field

from .danger import reject_legacy_danger
from ..config import load_config, save_config
from ..errors import (
    CLUSTER_NODE_INVALID, CLUSTER_NODE_NOT_FOUND, CLUSTER_BAD_REQUEST, error,
)
from ..db import audit
from ..security import admin_user
from ..services import agent_link, agent_tls, cluster, cluster_preflight, secrets_store

router = APIRouter(prefix="/api/admin/cluster", tags=["cluster"])


class NodeBody(BaseModel):
    name: str
    base_url: str
    api_key: str = ""
    weight: int = 1
    max_concurrency: int = 4
    enabled: bool = True
    note: str = ""


class NodePatch(BaseModel):
    name: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    weight: int | None = None
    max_concurrency: int | None = None
    enabled: bool | None = None
    note: str | None = None


class ProbeBody(BaseModel):
    base_url: str
    api_key: str = ""


class SecurityBody(BaseModel):
    enabled: bool | None = None
    port: int | None = None
    enforce: bool | None = None


class MemberBody(BaseModel):
    node_id: int
    remote_model: str
    weight: int = 1
    enabled: bool = True


class PoolBody(BaseModel):
    name: str
    strategy: str = "weighted_least"
    timeout: float = 30
    retries: int = 1
    enabled: bool = True
    note: str = ""
    members: list[MemberBody] = Field(default_factory=list)


class PoolPatch(BaseModel):
    name: str | None = None
    strategy: str | None = None
    timeout: float | None = None
    retries: int | None = None
    enabled: bool | None = None
    note: str | None = None
    members: list[MemberBody] | None = None


class ShardBody(BaseModel):
    node_ids: list[int] = Field(default_factory=list)
    engine: str = "vllm"
    tp: int = 1
    pp: int = 1
    samples: int = 5


def _public_pool(p: dict) -> dict:
    if not p:
        return {}
    return {
        "id": p["id"], "name": p["name"], "strategy": p.get("strategy"),
        "timeout": p.get("timeout"), "retries": p.get("retries"),
        "enabled": bool(p.get("enabled")), "note": p.get("note") or "",
        "members": p.get("members") or [],
    }


@router.get("")
async def overview(user: dict = Depends(admin_user)):
    nodes = await cluster.list_nodes()
    pools = await cluster.list_pools()
    pending = await agent_link.pending_nodes()
    agents = sum(1 for n in nodes if n["has_agent"])
    stats = {
        "nodes": len(nodes),
        "online": sum(1 for n in nodes if n["status"] == "online"),
        "active": sum(n["active"] for n in nodes),
        "pools": sum(1 for p in pools if p["enabled"]),
        "pool_models": [p["name"] for p in pools if p["enabled"]],
        "agents": agents,
        "pending": len(pending),
        "maintenance": sum(1 for n in nodes if n["maintenance"]),
        "resources": cluster.resource_summary(nodes),
    }
    return {"nodes": nodes, "pools": pools, "stats": stats, "pending": pending,
            "pair_ttl": int(agent_link.PAIR_TTL),
            "seen_grace": int(agent_link.SEEN_GRACE),
            "strategies": [
                {"key": "weighted_least", "label": "加权最少连接"},
                {"key": "round_robin", "label": "轮询"},
            ]}


@router.get("/shard")
async def shard_home(user: dict = Depends(admin_user)):
    """跨节点分片预检的入口数据：引擎兼容矩阵 + 现有节点 + 链路档位。"""
    nodes = await cluster.list_nodes()
    return {
        "engines": cluster_preflight.matrix(),
        "nodes": cluster_preflight.node_options(nodes),
        "links": [{"key": k, "label": v} for k, v in cluster_preflight.LINK_LABEL.items()],
        "limits": {"nodes": 8, "samples": 5, "parallel": 8},
        "note": "本版只做兼容矩阵与网络预检，不会自动启动 vLLM / llama.cpp 分布式实例；"
                "1GbE 只适合远程调用与副本池，不能据此承诺分片更快。",
        "official": "https://docs.vllm.ai/en/latest/serving/parallelism_scaling/",
    }


@router.post("/shard/preflight")
async def shard_preflight(body: ShardBody, user: dict = Depends(admin_user)):
    """测一遍节点连通性 / RTT / 链路，给出「能试 / 谨慎 / 不建议」的预检结论。"""
    ids = [int(x) for x in body.node_ids if int(x or 0) > 0]
    if len(ids) < 2:
        raise error(400, "跨节点预检至少选两台节点；单机不需要分片", CLUSTER_BAD_REQUEST)
    if len(ids) > 8:
        raise error(400, "一次最多选 8 台节点，别把预检变成压测", CLUSTER_BAD_REQUEST)
    if not cluster_preflight.engine(body.engine):
        raise error(400, f"不认识的推理引擎：{body.engine}", CLUSTER_BAD_REQUEST)
    tp, pp = int(body.tp), int(body.pp)
    if not (1 <= tp <= 8 and 1 <= pp <= 8):
        raise error(400, "TP / PP 只能填 1–8", CLUSTER_BAD_REQUEST)
    samples = int(body.samples or 5)
    result = await cluster_preflight.preflight(ids, body.engine, tp=tp, pp=pp, samples=samples)
    await audit(user, "cluster.shard.preflight",
                detail=f"engine={body.engine} tp={tp} pp={pp} nodes={len(ids)} "
                       f"verdict={result.get('verdict')}")
    return result


@router.post("/pairing")
async def new_pairing_code(user: dict = Depends(admin_user)):
    """生成一次性配对码，给另一台机器上的代理用。"""
    data = agent_link.new_code(int(user.get("id") or 0))
    await audit(user, "cluster.pair.code", detail="生成节点配对码")
    return {"ok": True, **data}


@router.post("/nodes/{node_id}/approve")
async def approve_node(node_id: int, user: dict = Depends(admin_user)):
    try:
        result = await agent_link.approve(node_id)
    except ValueError as exc:
        raise error(400, str(exc), CLUSTER_NODE_INVALID)
    await audit(user, "cluster.node.approve", target=str(node_id))
    return result


@router.post("/nodes/{node_id}/reject")
async def reject_node(node_id: int, user: dict = Depends(admin_user)):
    await agent_link.reject(node_id)
    await audit(user, "cluster.node.reject", target=str(node_id))
    return {"ok": True}


@router.post("/nodes/{node_id}/maintenance")
async def toggle_maintenance(node_id: int, body: dict[str, Any], user: dict = Depends(admin_user)):
    raw = body.get("on", body.get("maintenance"))
    if raw is None:
        raise error(400, "缺少 on 参数（true 进维护 / false 恢复）", CLUSTER_BAD_REQUEST)
    try:
        result = await agent_link.set_maintenance(node_id, bool(raw))
    except ValueError as exc:
        raise error(400, str(exc), CLUSTER_NODE_NOT_FOUND)
    await audit(user, "cluster.node.maintenance", target=str(node_id),
                detail="进入维护" if result["maintenance"] else "恢复接活")
    return result


@router.get("/security")
async def security_status(user: dict = Depends(admin_user)):
    from ..db import fetch_all
    rows = await fetch_all(
        "SELECT id,cert_fingerprint,cert_revoked_at,cert_expires_at FROM cluster_nodes")
    return {
        "ok": True,
        **agent_tls.status(),
        "nodes_total": len(rows),
        "nodes_with_cert": sum(1 for r in rows if r.get("cert_fingerprint")),
        "nodes_revoked": sum(1 for r in rows if float(r.get("cert_revoked_at") or 0)),
        "nodes_expired": sum(
            1 for r in rows if r.get("cert_fingerprint")
            and float(r.get("cert_expires_at") or 0) < time.time()
            and not float(r.get("cert_revoked_at") or 0)),
    }


@router.put("/security")
async def update_security(body: SecurityBody, user: dict = Depends(admin_user)):
    cfg = load_config()
    if body.port is not None:
        if not 1 <= int(body.port) <= 65535:
            raise error(400, "端口必须在 1–65535 之间", CLUSTER_BAD_REQUEST)
        cfg["agent_tls_port"] = int(body.port)
    if body.enforce is not None:
        cfg["agent_tls_enforce"] = bool(body.enforce)
    enabled = bool(cfg.get("agent_tls_enabled")) if body.enabled is None else bool(body.enabled)
    if enabled:
        try:
            await agent_tls.start_proxy(
                int(cfg.get("agent_tls_port") or 9101), bool(cfg.get("agent_tls_enforce")))
        except ValueError as exc:
            raise error(400, str(exc), CLUSTER_BAD_REQUEST)
    else:
        await agent_tls.stop_proxy()
    cfg["agent_tls_enabled"] = enabled
    save_config(cfg)
    await audit(user, "cluster.mtls.update",
                detail=f"enabled={enabled} port={cfg.get('agent_tls_port')} "
                       f"enforce={bool(cfg.get('agent_tls_enforce'))}")
    return {"ok": True, **agent_tls.status()}


@router.get("/security/ca.pem")
async def download_ca(user: dict = Depends(admin_user)):
    agent_tls.ensure_ca_files()
    return Response(
        content=agent_tls.CA_CERT.read_bytes(),
        media_type="application/x-pem-file",
        headers={"Content-Disposition": 'attachment; filename="workbench-agent-ca.pem"'},
    )


@router.post("/nodes/{node_id}/certificate")
async def issue_node_certificate(node_id: int, user: dict = Depends(admin_user)):
    reject_legacy_danger("cluster.node.certificate.issue")
    node = await fetch_node(node_id)
    if not node:
        raise error(404, "节点不存在", CLUSTER_NODE_NOT_FOUND)
    if (node.get("pair_state") or "") == "pending":
        raise error(400, "节点还没批准，批准后会自动签发证书", CLUSTER_BAD_REQUEST)
    try:
        cert = await agent_tls.issue_certificate(node_id, keep_key=False)
    except ValueError as exc:
        raise error(400, str(exc), CLUSTER_NODE_INVALID)
    await audit(user, "cluster.node.cert.issue", target=str(node_id),
                detail=cert["fingerprint"][:16])
    data = agent_tls.bundle_zip(str(node.get("name") or node_id), cert)
    return Response(
        content=data, media_type="application/zip",
        headers={"Content-Disposition":
                 f'attachment; filename="workbench-node-{node_id}-cert.zip"'},
    )


@router.delete("/nodes/{node_id}/certificate")
async def revoke_node_certificate(node_id: int, user: dict = Depends(admin_user)):
    reject_legacy_danger("cluster.node.certificate.revoke")
    node = await fetch_node(node_id)
    if not node:
        raise error(404, "节点不存在", CLUSTER_NODE_NOT_FOUND)
    await agent_tls.revoke_certificate(node_id)
    await audit(user, "cluster.node.cert.revoke", target=str(node_id))
    return {"ok": True, "certificate": await _node_certificate(node_id)}


async def _node_certificate(node_id: int) -> dict:
    row = await fetch_node(node_id)
    return agent_tls.certificate_meta(row or {})


@router.post("/probe")
async def probe(body: ProbeBody, user: dict = Depends(admin_user)):
    result = await cluster.probe_node({
        "base_url": body.base_url,
        "api_key": secrets_store.encrypt(body.api_key) if body.api_key else "",
    })
    return result


@router.post("/nodes")
async def add_node(body: NodeBody, user: dict = Depends(admin_user)):
    try:
        node_id = await cluster.create_node(
            name=body.name, base_url=body.base_url, api_key=body.api_key,
            weight=body.weight, max_concurrency=body.max_concurrency,
            note=body.note, enabled=body.enabled)
    except ValueError as exc:
        raise error(400, str(exc), CLUSTER_NODE_INVALID)
    node = await fetch_one_public(node_id)
    await audit(user, "cluster.node.add", detail=body.name)
    return {"ok": True, "node": node}


@router.patch("/nodes/{node_id}")
async def edit_node(node_id: int, body: NodePatch, user: dict = Depends(admin_user)):
    try:
        await cluster.update_node(node_id, body.model_dump(exclude_none=True))
    except ValueError as exc:
        raise error(400, str(exc), CLUSTER_NODE_INVALID)
    await audit(user, "cluster.node.edit", target=str(node_id))
    return {"ok": True, "node": await fetch_one_public(node_id)}


@router.delete("/nodes/{node_id}")
async def remove_node(node_id: int, request: Request, user: dict = Depends(admin_user)):
    reject_legacy_danger("cluster.node.delete")
    await cluster.delete_node(node_id)
    await audit(user, "cluster.node.delete", target=str(node_id))
    return {"ok": True}


@router.post("/nodes/{node_id}/test")
async def test_node(node_id: int, user: dict = Depends(admin_user)):
    node = await fetch_node(node_id)
    if not node:
        raise error(404, "节点不存在", CLUSTER_NODE_NOT_FOUND)
    result = await cluster.refresh_node(node)
    return result


@router.post("/refresh")
async def refresh(user: dict = Depends(admin_user)):
    results = await cluster.refresh_all()
    return {"ok": True, "items": results, "ts": time.time()}


@router.post("/pools")
async def add_pool(body: PoolBody, user: dict = Depends(admin_user)):
    try:
        pool_id = await cluster.create_pool(
            name=body.name, strategy=body.strategy, timeout=body.timeout,
            retries=body.retries, note=body.note,
            members=[m.model_dump() for m in body.members])
    except ValueError as exc:
        raise error(400, str(exc), CLUSTER_NODE_INVALID)
    pools = await cluster.list_pools()
    pool = next((p for p in pools if p["id"] == pool_id), None)
    await audit(user, "cluster.pool.add", detail=body.name)
    return {"ok": True, "pool": _public_pool(pool or {})}


@router.patch("/pools/{pool_id}")
async def edit_pool(pool_id: int, body: PoolPatch, user: dict = Depends(admin_user)):
    data: dict[str, Any] = body.model_dump(exclude_none=True)
    if body.members is not None:
        data["members"] = [m.model_dump() for m in body.members]
    try:
        await cluster.update_pool(pool_id, data)
    except ValueError as exc:
        raise error(400, str(exc), CLUSTER_NODE_INVALID)
    pools = await cluster.list_pools()
    pool = next((p for p in pools if p["id"] == pool_id), None)
    await audit(user, "cluster.pool.edit", target=str(pool_id))
    return {"ok": True, "pool": _public_pool(pool or {})}


@router.delete("/pools/{pool_id}")
async def remove_pool(pool_id: int, request: Request, user: dict = Depends(admin_user)):
    reject_legacy_danger("cluster.pool.delete")
    await cluster.delete_pool(pool_id)
    await audit(user, "cluster.pool.delete", target=str(pool_id))
    return {"ok": True}


# 兼容包内的小工具，避免 router 依赖 admin.py 的私有函数
async def fetch_node(node_id: int) -> dict | None:
    from ..db import fetch_one
    return await fetch_one("SELECT * FROM cluster_nodes WHERE id=?", (node_id,))


async def fetch_one_public(node_id: int) -> dict | None:
    from ..db import fetch_one
    row = await fetch_one("SELECT * FROM cluster_nodes WHERE id=?", (node_id,))
    return cluster._public_node(row) if row else None
