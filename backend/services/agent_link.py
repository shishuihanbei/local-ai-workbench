"""节点代理：短时配对码加入、心跳遥测与维护态。

设计取向
--------
- **代理只往外连**：节点上的 `agent/workbench_agent.py` 主动向控制端注册、领令牌、
  定时上报遥测。控制端不需要能连进节点的任何端口，防火墙不用开口子，
  也就没有「远程执行」的面。
- **配对码短时有效**：6 位数字，10 分钟过期，一次性使用；注册接口按来源 IP 限流，
  防止拿 6 位数爆破。
- **令牌只存哈希**：批准时生成一次明文令牌写给代理，库里只留 sha256；
  代理没来领之前用 `token_sealed`（可逆加密）暂存，领走后立即清掉。
- **状态以心跳为准**：代理节点不再用 `/v1/models` 探测判活，而是看最近心跳；
  90 秒没心跳记离线。维护态优先级最高，调度直接跳过。
"""
from __future__ import annotations

import hashlib
import json
import secrets
import time
from typing import Any

from ..db import execute, fetch_all, fetch_one
from . import agent_tls, secrets_store

PAIR_TTL = 600.0          # 配对码有效期：10 分钟
SEEN_GRACE = 90.0         # 超过这么久没心跳就记离线
MAINT_NOTE = "维护中，暂不接活"
_REG_WINDOW = 60.0        # 注册限流窗口
_REG_LIMIT = 12           # 每个 IP 每个窗口最多试几次

_CODES: dict[str, dict[str, Any]] = {}
_REG_ATTEMPTS: dict[str, list[float]] = {}


def _hash(value: str) -> str:
    return hashlib.sha256((value or "").encode("utf-8")).hexdigest()


def _clean(value: Any, limit: int = 120) -> str:
    return str(value or "").strip()[:limit]


def _num(value: Any, limit: float = 100000.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if number != number or number in (float("inf"), float("-inf")):
        return 0.0
    return max(0.0, min(number, limit))


def _json_obj(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
        return value if isinstance(value, dict) else {}
    except Exception:
        return {}


# ---------------------------------------------------------------- 配对码

def new_code(user_id: int = 0, now: float | None = None) -> dict[str, Any]:
    """生成一个 6 位配对码。同一个管理员重复点会拿到新的码，旧的作废。"""
    now = time.time() if now is None else now
    for code in list(_CODES):
        if _CODES[code]["expires"] <= now:
            _CODES.pop(code, None)
    code = ""
    for _ in range(20):
        candidate = f"{secrets.randbelow(1000000):06d}"
        if candidate not in _CODES:
            code = candidate
            break
    if not code:  # 极端情况下 20 次都撞上，退化成 8 位
        code = f"{secrets.randbelow(100000000):08d}"
    expires = now + PAIR_TTL
    _CODES[code] = {"expires": expires, "created_at": now, "by": int(user_id or 0)}
    return {"code": code, "expires_at": expires, "ttl": int(PAIR_TTL)}


def code_alive(code: str, now: float | None = None) -> bool:
    item = _CODES.get(_clean(code, 12))
    if not item:
        return False
    return float(item["expires"]) > (time.time() if now is None else now)


def consume_code(code: str) -> bool:
    """校验并立刻作废：一个码只能加一台机器。"""
    key = _clean(code, 12)
    if not code_alive(key):
        _CODES.pop(key, None)
        return False
    _CODES.pop(key, None)
    return True


def _rate_ok(ip: str, now: float | None = None) -> bool:
    now = time.time() if now is None else now
    ip = ip or "unknown"
    hits = [t for t in _REG_ATTEMPTS.get(ip, []) if now - t < _REG_WINDOW]
    hits.append(now)
    _REG_ATTEMPTS[ip] = hits
    if len(_REG_ATTEMPTS) > 512:  # 别让字典无限长
        for stale in [k for k, v in _REG_ATTEMPTS.items() if not v or now - v[-1] > _REG_WINDOW]:
            _REG_ATTEMPTS.pop(stale, None)
    return len(hits) <= _REG_LIMIT


# ---------------------------------------------------------------- 注册与批准

def _default_base(ip: str) -> str:
    host = (ip or "").strip()
    if host.startswith("::ffff:"):
        host = host[7:]
    if not host or host in ("::1", "127.0.0.1"):
        host = "127.0.0.1"
    return f"http://{host}:11434/v1"


async def register(payload: dict, client_ip: str = "", now: float | None = None,
                   tls: bool = False) -> dict[str, Any]:
    """节点代理带配对码注册，落一条 pending 节点，等管理员批准。

    `tls=True` 表示注册是经 mTLS 入口来的；批准时会同时签一张该节点专属的
    客户端证书，凭证明文只在 claim 响应里出现一次。
    """
    now = time.time() if now is None else now
    if not _rate_ok(client_ip, now):
        raise ValueError("注册太频繁，请等一分钟再试")
    code = _clean(payload.get("code"), 12)
    if not consume_code(code):
        # 过期/用过的码直接拒绝；这里不区分「不存在」和「过期」，避免试码
        _CODES.pop(code, None)
        raise ValueError("配对码不对或已过期，请在控制台重新生成")
    name = _clean(payload.get("name"), 60) or _clean(payload.get("host"), 60)
    if not name:
        raise ValueError("节点名称不能为空")
    if await fetch_one("SELECT id FROM cluster_nodes WHERE name=?", (name,)):
        raise ValueError("同名节点已存在，请给这台机器换个名字")
    base = _clean(payload.get("inference"), 300) or _default_base(client_ip)
    if not base.startswith(("http://", "https://")):
        base = "http://" + base
    if not base.rstrip("/").endswith("/v1"):
        base = base.rstrip("/") + "/v1"
    claim = secrets.token_urlsafe(24)
    models = payload.get("models")
    model_list = [str(m)[:120] for m in models][:40] if isinstance(models, list) else []
    node_id = await execute(
        "INSERT INTO cluster_nodes(name,base_url,api_key,weight,max_concurrency,enabled,"
        "status,models,note,created_at,pair_state,claim_hash,agent_version,last_error,pair_tls) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (name, base, "", 1, 4, 1, "unknown", json.dumps(model_list, ensure_ascii=False),
         "由节点代理注册，等管理员批准", now, "pending", _hash(claim),
         _clean(payload.get("version"), 40), "", 1 if tls else 0),
    )
    return {"ok": True, "node_id": node_id, "claim": claim,
            "poll_after": 3, "message": "已提交，等控制台批准"}


async def approve(node_id: int) -> dict[str, Any]:
    """管理员批准：生成一次性令牌；mTLS 配对同时签节点证书。"""
    row = await fetch_one("SELECT * FROM cluster_nodes WHERE id=?", (node_id,))
    if not row:
        raise ValueError("节点不存在")
    if row.get("pair_state") == "active":
        raise ValueError("这个节点已经批准过了")
    cert: dict[str, Any] | None = None
    if int(row.get("pair_tls") or 0):
        cert = await agent_tls.issue_certificate(node_id, keep_key=True)
    token = secrets.token_urlsafe(32)
    await execute(
        "UPDATE cluster_nodes SET pair_state='active',token_hash=?,token_sealed=?,"
        "status='unknown',last_error='',note='' WHERE id=?",
        (_hash(token), secrets_store.encrypt(token), node_id))
    return {"ok": True, "node_id": node_id, "approved": True,
            "certificate": bool(cert),
            "fingerprint": (cert or {}).get("fingerprint", "")}


async def claim(claim_value: str) -> dict[str, Any]:
    """代理轮询：批准后把令牌（以及 mTLS 证书与私钥）交出去，并清掉暂存。"""
    hashed = _hash(_clean(claim_value, 80))
    row = await fetch_one(
        "SELECT id,pair_state,token_sealed,cert_pem,cert_key_sealed,cert_fingerprint,"
        "cert_expires_at,last_error FROM cluster_nodes WHERE claim_hash=?",
        (hashed,))
    if not row:
        return {"status": "unknown", "message": "没有这个待批节点，可能已被拒绝或删除"}
    if row.get("pair_state") == "pending":
        return {"status": "pending", "message": "等管理员在控制台点批准"}
    sealed = row.get("token_sealed") or ""
    if not sealed:
        return {"status": "claimed", "message": "令牌已经领过了，请用本地保存的令牌启动"}
    try:
        token = secrets_store.decrypt(sealed)
    except Exception:
        return {"status": "error", "message": "令牌暂存读不出来，请让管理员重新批准"}
    payload: dict[str, Any] = {"status": "approved", "node_id": row["id"], "token": token}
    sealed_key = str(row.get("cert_key_sealed") or "")
    if row.get("cert_pem") and sealed_key:
        try:
            key_pem = secrets_store.decrypt(sealed_key)
            payload.update({
                "ca_pem": agent_tls.CA_CERT.read_text("ascii"),
                "cert_pem": row["cert_pem"],
                "key_pem": key_pem,
                "cert_fingerprint": row["cert_fingerprint"],
                "cert_expires_at": row["cert_expires_at"],
                "mtls": True,
            })
        except Exception:
            payload["mtls"] = False
    await execute(
        "UPDATE cluster_nodes SET token_sealed='',cert_key_sealed='',claim_hash='',"
        "last_error='' WHERE id=?",
        (row["id"],))
    return payload


async def reject(node_id: int, note: str = "") -> None:
    """拒绝配对：直接把还没接活的节点删掉，代理那边轮询会收到 unknown。"""
    del note
    await execute("DELETE FROM cluster_nodes WHERE id=? AND pair_state IN ('pending','active')",
                  (node_id,))


# ---------------------------------------------------------------- 心跳

def _sanitize_telemetry(payload: dict) -> dict[str, Any]:
    gpu_in = payload.get("gpu") or []
    gpus: list[dict[str, Any]] = []
    if isinstance(gpu_in, list):
        for item in gpu_in[:8]:
            if not isinstance(item, dict):
                continue
            gpus.append({
                "name": _clean(item.get("name"), 60),
                "util": _num(item.get("util"), 100),
                "util_known": bool(item.get("util_known", True)),
                "util_source": _clean(item.get("util_source"), 12) or "smi",
                "mem_used": _num(item.get("mem_used"), 1024 * 1024),
                "mem_total": _num(item.get("mem_total"), 1024 * 1024),
                "temp": _num(item.get("temp"), 200),
            })
    ram_total = _num(payload.get("ram_total"), 1024 * 1024)
    ram_used = _num(payload.get("ram_used"), 1024 * 1024)
    return {
        "cpu": round(_num(payload.get("cpu"), 100), 1),
        "ram_used": round(ram_used, 1),
        "ram_total": round(ram_total, 1),
        "gpu": gpus,
        "disk_free": round(_num(payload.get("disk_free"), 1024 * 1024), 1),
        "disk_total": round(_num(payload.get("disk_total"), 1024 * 1024), 1),
        "uptime": round(_num(payload.get("uptime"), 10 ** 9), 0),
        "os": _clean(payload.get("os"), 80),
        "host": _clean(payload.get("host"), 80),
        "at": time.time(),
    }


async def heartbeat(token: str, payload: dict, *, cert_fingerprint: str = "",
                    via_mtls: bool = True, enforce: bool = False) -> dict[str, Any]:
    """代理定时上报。令牌不对直接拒绝，不泄露任何节点信息。

    节点一旦有证书，令牌只在证书入口有效：主端口即使拿到令牌也不能绕过 mTLS。
    开启强制模式后，没有证书的节点同样拒绝，直到重新配对或下载证书。
    """
    if not token:
        raise PermissionError("缺少令牌")
    row = await fetch_one(
        "SELECT id,maintenance,status,cert_fingerprint,cert_revoked_at "
        "FROM cluster_nodes WHERE token_hash=? LIMIT 1",
        (_hash(token),))
    if not row:
        raise PermissionError("令牌无效，请重新配对")
    bound = str(row.get("cert_fingerprint") or "").strip()
    if bound:
        if not via_mtls or not cert_fingerprint:
            raise PermissionError("这个节点已绑定客户端证书，请用 https mTLS 入口上报")
        if cert_fingerprint.lower() != bound.lower():
            raise PermissionError("客户端证书与节点不匹配")
        if float(row.get("cert_revoked_at") or 0):
            raise PermissionError("节点证书已吊销，请让管理员重新签发")
    elif enforce:
        raise PermissionError("控制台已强制 mTLS，请重新配对或先下载节点证书")
    now = time.time()
    telemetry = _sanitize_telemetry(payload or {})
    models = payload.get("models") if isinstance(payload, dict) else None
    model_list = [str(m)[:120] for m in models][:40] if isinstance(models, list) else []
    sets = ["last_seen_at=?", "telemetry=?", "agent_version=?", "last_error=''"]
    values: list[Any] = [now, json.dumps(telemetry, ensure_ascii=False),
                         _clean((payload or {}).get("version"), 40)]
    if not int(row.get("maintenance") or 0):
        sets.append("status='online'")
    if model_list:
        sets.append("models=?")
        values.append(json.dumps(model_list, ensure_ascii=False))
    values.append(row["id"])
    await execute(f"UPDATE cluster_nodes SET {', '.join(sets)} WHERE id=?", values)
    return {"ok": True, "server_time": now, "node_id": row["id"],
            "maintenance": bool(int(row.get("maintenance") or 0))}


# ---------------------------------------------------------------- 维护态与状态扫描

async def set_maintenance(node_id: int, on: bool) -> dict[str, Any]:
    row = await fetch_one("SELECT * FROM cluster_nodes WHERE id=?", (node_id,))
    if not row:
        raise ValueError("节点不存在")
    if on:
        await execute("UPDATE cluster_nodes SET maintenance=1,status='maintenance',"
                      "note=CASE WHEN note='' THEN ? ELSE note END WHERE id=?",
                      (MAINT_NOTE, node_id))
        return {"ok": True, "maintenance": True, "status": "maintenance"}
    seen = float(row.get("last_seen_at") or 0)
    status = "online" if time.time() - seen <= SEEN_GRACE and seen else (
        row.get("status") if row.get("status") in ("online", "offline") else "unknown")
    await execute("UPDATE cluster_nodes SET maintenance=0,status=?,"
                  "note=CASE WHEN note=? THEN '' ELSE note END WHERE id=?",
                  (status if status != "maintenance" else "unknown", MAINT_NOTE, node_id))
    return {"ok": True, "maintenance": False, "status": status}


async def sweep(now: float | None = None) -> int:
    """把超时没心跳的代理节点记离线；返回本次改了几台。"""
    now = time.time() if now is None else now
    rows = await fetch_all(
        "SELECT id,last_seen_at FROM cluster_nodes "
        "WHERE pair_state='active' AND maintenance=0 AND status<>'offline'")
    changed = 0
    for row in rows:
        if now - float(row.get("last_seen_at") or 0) > SEEN_GRACE:
            await execute(
                "UPDATE cluster_nodes SET status='offline',last_error=? WHERE id=?",
                ("代理超过 90 秒没有心跳", row["id"]))
            changed += 1
    return changed


async def pending_nodes() -> list[dict[str, Any]]:
    rows = await fetch_all(
        "SELECT id,name,base_url,agent_version,created_at,last_error FROM cluster_nodes "
        "WHERE pair_state='pending' ORDER BY id")
    return [dict(r) for r in rows]


async def token_node_id(token: str) -> int:
    row = await fetch_one("SELECT id FROM cluster_nodes WHERE token_hash=?", (_hash(token),))
    return int(row["id"]) if row else 0


def _tokens_for_test() -> dict[str, dict[str, Any]]:
    return _CODES
