"""多机算力池：节点注册、统一模型池和加权调度。

这一层只负责“把请求分到哪台机器”，不改变单台机器上的推理方式。
每个节点都必须是 OpenAI 兼容服务：`/v1/models` 和 `/v1/chat/completions`。
"""
from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import httpx

from ..db import execute, fetch_all, fetch_one
from . import agent_link, probe_http, secrets_store, upstream

_active: dict[int, int] = {}
_rr: dict[int, int] = {}
_monitor_task: asyncio.Task | None = None
_MONITOR_SECONDS = 30


def normalize_base(value: str) -> str:
    """统一成带 /v1 的根地址；空协议自动补 http://。"""
    text = (value or "").strip()[:300].rstrip("/")
    if not text:
        return ""
    if not text.startswith(("http://", "https://")):
        text = "http://" + text
    if not text.endswith("/v1"):
        text += "/v1"
    return text


def _mask(key: str) -> str:
    if not key:
        return ""
    return "****" + key[-4:] if len(key) > 4 else "****"


def _json_list(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(x) for x in raw if str(x)]
    try:
        value = json.loads(raw or "[]")
        return [str(x) for x in value if str(x)] if isinstance(value, list) else []
    except Exception:
        return []


async def probe_node(node: dict) -> dict[str, Any]:
    """探测节点的 OpenAI 接口，不抛异常，结果直接给页面用。"""
    base = normalize_base(node.get("base_url") or "")
    if not base:
        return {"ok": False, "models": [], "latency_ms": 0, "detail": "没有填写节点地址", "status": 0}
    key = ""
    try:
        key = secrets_store.decrypt(node.get("api_key") or "")
    except Exception:
        key = ""
    headers = upstream.auth_header(key)
    t0 = time.monotonic()
    try:
        async with probe_http.client(base, 8) as client:
            r = await client.get(f"{base}/models", headers=headers)
        ms = int((time.monotonic() - t0) * 1000)
        if r.status_code != 200:
            return {"ok": False, "models": [], "latency_ms": ms,
                    "detail": f"HTTP {r.status_code}: {r.text[:160]}", "status": r.status_code}
        payload = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        rows = payload.get("data") if isinstance(payload, dict) else None
        if rows is None and isinstance(payload, dict):
            rows = payload.get("models")
        names: list[str] = []
        for row in rows or []:
            if isinstance(row, dict):
                name = row.get("id") or row.get("name")
            else:
                name = row
            if name:
                names.append(str(name))
        return {"ok": True, "models": names[:40], "latency_ms": ms,
                "detail": f"已连接 · {len(names)} 个模型", "status": 200}
    except Exception as exc:
        return {"ok": False, "models": [], "latency_ms": int((time.monotonic() - t0) * 1000),
                "detail": f"未连接：{type(exc).__name__}", "status": 0}


async def refresh_node(node: dict | int) -> dict[str, Any]:
    if isinstance(node, int):
        node = await fetch_one("SELECT * FROM cluster_nodes WHERE id=?", (node,)) or {}
    if not node:
        return {"ok": False, "detail": "节点不存在"}
    if int(node.get("maintenance") or 0):
        return {"ok": False, "models": [], "latency_ms": 0, "detail": "维护中，暂不探测",
                "status": "maintenance", "node_id": node["id"]}
    result = await probe_node(node)
    now = time.time()
    status = "online" if result["ok"] else "offline"
    await execute(
        "UPDATE cluster_nodes SET status=?,models=?,latency_ms=?,last_error=?,last_check_at=?,"
        "last_ok_at=CASE WHEN ?='online' THEN ? ELSE last_ok_at END WHERE id=?",
        (status, json.dumps(result.get("models") or [], ensure_ascii=False),
         int(result.get("latency_ms") or 0), "" if result["ok"] else str(result.get("detail") or "")[:300],
         now, status, now, node["id"]),
    )
    if not result["ok"]:
        # /models 都连不上：先冷却 60 秒，别让它继续接活；已有更长的冷却不缩短。
        await execute(
            "UPDATE cluster_nodes SET cooldown_until=CASE WHEN cooldown_until>? THEN cooldown_until ELSE ? END "
            "WHERE id=?", (now, now + 60, node["id"]))
    return {**result, "status": status, "node_id": node["id"]}


def probe_due(node: dict, now: float | None = None) -> bool:
    """这一轮要不要探这个节点。

    在线节点 30 秒一探；离线或在冷却期的节点 5 分钟一探，
    免得每 30 秒往一个连不上的地址打一次超时，白烧后台 CPU。
    """
    now = time.time() if now is None else now
    last = float(node.get("last_check_at") or 0)
    cooling = float(node.get("cooldown_until") or 0) > now
    gap = 300 if (cooling or str(node.get("status") or "") == "offline") else 30
    return now - last >= gap


async def refresh_all() -> list[dict[str, Any]]:
    # 代理节点（pair_state=active）的活/死以心跳为准，不再打 /v1/models：
    # 否则一台关机的机器每 5 分钟还要等一次 8 秒超时。
    nodes = await fetch_all(
        "SELECT * FROM cluster_nodes WHERE enabled=1 AND pair_state<>'active' ORDER BY id")
    if not nodes:
        return []
    due = [n for n in nodes if probe_due(n)]
    if not due:
        return []
    return list(await asyncio.gather(*(refresh_node(n) for n in due)))


def _public_node(row: dict) -> dict[str, Any]:
    key = ""
    try:
        key = secrets_store.decrypt(row.get("api_key") or "")
    except Exception:
        key = ""
    telemetry: dict[str, Any] = {}
    try:
        raw = json.loads(row.get("telemetry") or "{}")
        telemetry = raw if isinstance(raw, dict) else {}
    except Exception:
        telemetry = {}
    last_seen = float(row.get("last_seen_at") or 0)
    return {
        "id": row["id"],
        "name": row["name"],
        "base_url": row["base_url"],
        "api_key_masked": _mask(key),
        "has_key": bool(key),
        "weight": int(row.get("weight") or 1),
        "max_concurrency": int(row.get("max_concurrency") or 4),
        "enabled": bool(row.get("enabled")),
        "status": row.get("status") or "unknown",
        "models": _json_list(row.get("models")),
        "latency_ms": int(row.get("latency_ms") or 0),
        "last_error": row.get("last_error") or "",
        "last_check_at": row.get("last_check_at"),
        "last_ok_at": row.get("last_ok_at"),
        "fail_count": int(row.get("fail_count") or 0),
        "cooldown_until": float(row.get("cooldown_until") or 0),
        "cooling_seconds": cooling_left(row),
        "note": row.get("note") or "",
        "active": active_count(row["id"]),
        "pair_state": row.get("pair_state") or "manual",
        "agent_version": row.get("agent_version") or "",
        "has_agent": bool(row.get("token_hash")),
        "maintenance": bool(int(row.get("maintenance") or 0)),
        "last_seen_at": last_seen or None,
        "seen_seconds": int(time.time() - last_seen) if last_seen else None,
        "telemetry": telemetry,
        "certificate": _certificate_meta(row),
    }


def _certificate_meta(row: dict) -> dict[str, Any]:
    from . import agent_tls
    return agent_tls.certificate_meta(row)


async def list_nodes() -> list[dict[str, Any]]:
    rows = await fetch_all("SELECT * FROM cluster_nodes ORDER BY id")
    return [_public_node(r) for r in rows]


def _as_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def resource_summary(nodes: list[dict[str, Any]]) -> dict[str, Any]:
    """集群资源合计：只统计「在线且真的有遥测」的节点。

    手工填地址的节点没有 CPU / 内存数据，不能按 0 计入，否则会把平均值拉低；
    离线节点的最后一帧遥测也已经过期，不计入。界面必须写明这是「在线上报节点」的
    合计，避免和本机单机资源混在一起。
    """
    live = []
    for n in nodes:
        t = n.get("telemetry")
        if str(n.get("status") or "") != "online" or not isinstance(t, dict):
            continue
        if t.get("cpu") is not None or t.get("ram_total") or t.get("gpu"):
            live.append(n)
    cpu: list[float] = []
    ram_used = ram_total = 0.0
    gpu_count = 0
    vram_used = vram_total = 0.0
    for node in live:
        t = node["telemetry"]
        if t.get("cpu") is not None:
            cpu.append(max(0.0, min(100.0, _as_float(t.get("cpu")))))
        ram_used += max(0.0, _as_float(t.get("ram_used")))
        ram_total += max(0.0, _as_float(t.get("ram_total")))
        for gpu in t.get("gpu") or []:
            if not isinstance(gpu, dict):
                continue
            gpu_count += 1
            vram_used += max(0.0, _as_float(gpu.get("mem_used")))
            vram_total += max(0.0, _as_float(gpu.get("mem_total")))
    return {
        "reporting": len(live),
        "cpu_avg": round(sum(cpu) / len(cpu), 1) if cpu else None,
        "ram_used_mb": round(ram_used, 1),
        "ram_total_mb": round(ram_total, 1),
        "gpu_count": gpu_count,
        "vram_used_mb": round(vram_used, 1),
        "vram_total_mb": round(vram_total, 1),
    }


async def list_pools() -> list[dict[str, Any]]:
    pools = await fetch_all("SELECT * FROM cluster_pools ORDER BY id")
    out: list[dict[str, Any]] = []
    now = time.time()
    for p in pools:
        members = await fetch_all(
            "SELECT m.id,m.node_id,m.remote_model,m.weight,m.enabled,"
            "n.name node_name,n.status node_status,n.max_concurrency,n.base_url,"
            "n.enabled node_enabled,n.maintenance,n.cooldown_until,n.fail_count,"
            "n.agent_version,n.token_hash "
            "FROM cluster_members m JOIN cluster_nodes n ON n.id=m.node_id "
            "WHERE m.pool_id=? ORDER BY m.id", (p["id"],))
        available = 0
        for m in members:
            m["enabled"] = bool(m["enabled"])
            m["active"] = active_count(m["node_id"])
            cooling = max(0, int(float(m.get("cooldown_until") or 0) - now))
            m["cooling_seconds"] = cooling
            m["maintenance"] = bool(int(m.get("maintenance") or 0))
            m["has_agent"] = bool(m.get("token_hash"))
            m["available"] = bool(
                m["enabled"] and int(m.get("node_enabled") or 0)
                and str(m.get("node_status") or "") == "online"
                and not m["maintenance"] and cooling == 0
            )
            if m["available"]:
                available += 1
            for secret in ("token_hash", "cooldown_until", "node_enabled", "fail_count"):
                m.pop(secret, None)
        enabled_members = sum(1 for m in members if m["enabled"])
        out.append({**p, "enabled": bool(p["enabled"]), "members": members,
                    "replicas": enabled_members, "available": available,
                    "degraded": available < enabled_members})
    return out


async def pool_by_name(name: str) -> dict | None:
    name = (name or "").strip()
    if not name:
        return None
    return await fetch_one("SELECT * FROM cluster_pools WHERE name=? AND enabled=1", (name,))


async def create_node(*, name: str, base_url: str, api_key: str = "", weight: int = 1,
                      max_concurrency: int = 4, note: str = "", enabled: bool = True) -> int:
    name = (name or "").strip()[:80]
    base = normalize_base(base_url)
    if not name or not base:
        raise ValueError("节点名称和地址不能为空")
    if await fetch_one("SELECT id FROM cluster_nodes WHERE name=?", (name,)):
        raise ValueError("同名节点已存在")
    return await execute(
        "INSERT INTO cluster_nodes(name,base_url,api_key,weight,max_concurrency,enabled,note,created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (name, base, secrets_store.encrypt(api_key), max(1, min(int(weight or 1), 100)),
         max(1, min(int(max_concurrency or 4), 100)), 1 if enabled else 0, note[:300], time.time()))


async def update_node(node_id: int, data: dict[str, Any]) -> None:
    row = await fetch_one("SELECT * FROM cluster_nodes WHERE id=?", (node_id,))
    if not row:
        raise ValueError("节点不存在")
    allowed = {"name", "base_url", "api_key", "weight", "max_concurrency", "enabled", "note"}
    values: dict[str, Any] = {k: v for k, v in data.items() if k in allowed and v is not None}
    if "name" in values:
        values["name"] = str(values["name"]).strip()[:80]
        if not values["name"]:
            raise ValueError("节点名称不能为空")
        other = await fetch_one("SELECT id FROM cluster_nodes WHERE name=? AND id<>?",
                                (values["name"], node_id))
        if other:
            raise ValueError("同名节点已存在")
    if "base_url" in values:
        values["base_url"] = normalize_base(str(values["base_url"]))
        if not values["base_url"]:
            raise ValueError("节点地址不能为空")
    if "api_key" in values:
        values["api_key"] = secrets_store.encrypt(str(values["api_key"]))
    if "weight" in values:
        values["weight"] = max(1, min(int(values["weight"]), 100))
    if "max_concurrency" in values:
        values["max_concurrency"] = max(1, min(int(values["max_concurrency"]), 100))
    if "enabled" in values:
        values["enabled"] = 1 if values["enabled"] else 0
    if not values:
        return
    sets = ", ".join(f"{k}=?" for k in values)
    await execute(f"UPDATE cluster_nodes SET {sets} WHERE id=?", list(values.values()) + [node_id])


async def delete_node(node_id: int) -> None:
    await execute("DELETE FROM cluster_nodes WHERE id=?", (node_id,))


async def create_pool(*, name: str, strategy: str = "weighted_least", timeout: float = 30,
                      retries: int = 1, note: str = "", members: list[dict] | None = None) -> int:
    name = (name or "").strip()[:80]
    if not name:
        raise ValueError("统一模型名不能为空")
    if await fetch_one("SELECT id FROM cluster_pools WHERE name=?", (name,)):
        raise ValueError("同名模型池已存在")
    if strategy not in ("weighted_least", "round_robin"):
        strategy = "weighted_least"
    pool_id = await execute(
        "INSERT INTO cluster_pools(name,strategy,timeout,retries,note,created_at) VALUES(?,?,?,?,?,?)",
        (name, strategy, max(3, min(float(timeout or 30), 300)), max(0, min(int(retries or 0), 5)),
         note[:300], time.time()))
    await replace_members(pool_id, members or [])
    return pool_id


async def replace_members(pool_id: int, members: list[dict]) -> None:
    await execute("DELETE FROM cluster_members WHERE pool_id=?", (pool_id,))
    for item in members:
        try:
            node_id = int(item.get("node_id"))
            remote_model = str(item.get("remote_model") or "").strip()[:160]
            weight = max(1, min(int(item.get("weight") or 1), 100))
            enabled = 1 if item.get("enabled", True) else 0
        except (TypeError, ValueError):
            continue
        if not remote_model:
            continue
        if not await fetch_one("SELECT id FROM cluster_nodes WHERE id=?", (node_id,)):
            continue
        await execute(
            "INSERT OR IGNORE INTO cluster_members(pool_id,node_id,remote_model,weight,enabled) "
            "VALUES(?,?,?,?,?)", (pool_id, node_id, remote_model, weight, enabled))


async def update_pool(pool_id: int, data: dict[str, Any]) -> None:
    row = await fetch_one("SELECT * FROM cluster_pools WHERE id=?", (pool_id,))
    if not row:
        raise ValueError("模型池不存在")
    allowed = {"name", "strategy", "timeout", "retries", "enabled", "note"}
    values: dict[str, Any] = {k: v for k, v in data.items() if k in allowed and v is not None}
    if "name" in values:
        values["name"] = str(values["name"]).strip()[:80]
        if not values["name"]:
            raise ValueError("统一模型名不能为空")
        other = await fetch_one("SELECT id FROM cluster_pools WHERE name=? AND id<>?",
                                (values["name"], pool_id))
        if other:
            raise ValueError("同名模型池已存在")
    if "strategy" in values and values["strategy"] not in ("weighted_least", "round_robin"):
        values["strategy"] = "weighted_least"
    if "timeout" in values:
        values["timeout"] = max(3, min(float(values["timeout"]), 300))
    if "retries" in values:
        values["retries"] = max(0, min(int(values["retries"]), 5))
    if "enabled" in values:
        values["enabled"] = 1 if values["enabled"] else 0
    if values:
        sets = ", ".join(f"{k}=?" for k in values)
        await execute(f"UPDATE cluster_pools SET {sets} WHERE id=?",
                      list(values.values()) + [pool_id])
    if "members" in data and isinstance(data["members"], list):
        await replace_members(pool_id, data["members"])


async def delete_pool(pool_id: int) -> None:
    await execute("DELETE FROM cluster_pools WHERE id=?", (pool_id,))


def active_count(node_id: int) -> int:
    return int(_active.get(int(node_id), 0))


def begin(node_id: int) -> None:
    _active[int(node_id)] = active_count(node_id) + 1


def end(node_id: int) -> None:
    key = int(node_id)
    _active[key] = max(0, active_count(key) - 1)


async def record_success(node_id: int, latency_ms: int = 0) -> None:
    await execute(
        "UPDATE cluster_nodes SET status='online',last_ok_at=?,last_error='',"
        "fail_count=0,cooldown_until=0,"
        "latency_ms=CASE WHEN ?>0 THEN ? ELSE latency_ms END WHERE id=?",
        (time.time(), max(0, int(latency_ms)), max(0, int(latency_ms)), node_id))


async def record_failure(node_id: int, error: str, *, timeout: bool = False) -> None:
    """失败一次就暂时摘除一段时间。

    timeout 指卡死（连了 180 秒一个字没吐）——这种节点最坑人：一旦再被调度到，
    就是又等三分钟。所以起步就冷却 5 分钟，连续失败按 2 倍翻，封顶半小时。
    普通连接失败起步 60 秒，连续失败同样翻倍。
    """
    row = await fetch_one("SELECT fail_count FROM cluster_nodes WHERE id=?", (node_id,))
    count = int((row or {}).get("fail_count") or 0) + 1
    base = 300 if timeout else 60
    cooldown = min(1800, base * (2 ** min(count - 1, 5)))
    now = time.time()
    await execute(
        "UPDATE cluster_nodes SET status='offline',fail_count=?,cooldown_until=?,"
        "last_error=?,last_check_at=? WHERE id=?",
        (count, now + cooldown, str(error or "连接失败")[:300], now, node_id))


def cooling_left(node: dict, now: float | None = None) -> int:
    """还剩多少秒处于冷却；0 表示可以接活。"""
    until = float(node.get("cooldown_until") or 0)
    if until <= 0:
        return 0
    return max(0, int(until - (now if now is not None else time.time())))


async def candidates(pool_name: str) -> tuple[dict | None, list[dict[str, Any]]]:
    """返回池信息和排好序的候选节点。"""
    pool = await pool_by_name(pool_name)
    if not pool:
        return None, []
    rows = await fetch_all(
        "SELECT m.id member_id,m.node_id,m.remote_model,m.weight member_weight,m.enabled member_enabled,"
        "n.name node_name,n.base_url,n.api_key,n.weight node_weight,n.status,n.max_concurrency,n.latency_ms,"
        "n.cooldown_until,n.fail_count,n.maintenance,n.pair_state "
        "FROM cluster_members m JOIN cluster_nodes n ON n.id=m.node_id "
        "WHERE m.pool_id=? AND m.enabled=1 AND n.enabled=1 AND n.maintenance=0 "
        "AND n.pair_state<>'pending' ORDER BY m.id", (pool["id"],))
    items: list[dict[str, Any]] = []
    now = time.time()
    for row in rows:
        try:
            key = secrets_store.decrypt(row.get("api_key") or "")
        except Exception:
            key = ""
        remote_model = str(row.get("remote_model") or "").strip()
        if not remote_model:
            continue
        active = active_count(row["node_id"])
        cap = max(1, int(row.get("max_concurrency") or 4))
        weight = max(1, int(row.get("member_weight") or 1)) * max(1, int(row.get("node_weight") or 1))
        cooldown_until = float(row.get("cooldown_until") or 0)
        cooling = cooldown_until > now
        if cooling:
            status_rank = 4
        elif row.get("status") == "online":
            status_rank = 0
        elif row.get("status") != "offline":
            status_rank = 1
        else:
            status_rank = 2
        score = (active + 0.25) / weight
        if active >= cap:
            score *= 20
        items.append({
            "node_id": row["node_id"],
            "node_name": row["node_name"],
            "base": str(row["base_url"]).rstrip("/"),
            "key": key,
            "model": remote_model,
            "weight": weight,
            "max_concurrency": cap,
            "active": active,
            "latency_ms": int(row.get("latency_ms") or 0),
            "status": row.get("status") or "unknown",
            "cooling": cooling,
            "cooldown_until": cooldown_until,
            "fail_count": int(row.get("fail_count") or 0),
            "_rank": status_rank,
            "_score": score,
            "_member_id": row["member_id"],
        })
    # 还有能用的节点时，把冷却中的节点直接摘出去：宁可换一台，也不要再卡 180 秒。
    usable = [i for i in items if not i["cooling"] and i["status"] != "offline"]
    if usable and len(usable) < len(items):
        items = usable
    # 副本池语义：有没跑满的副本时，不把新请求排到已满的副本上。
    # 全部跑满才保留它们，让请求按并发上限排队，而不是直接报「没有节点」。
    if usable:
        spare = [i for i in usable if i["active"] < i["max_concurrency"]]
        if spare:
            items = spare
    if pool.get("strategy") == "round_robin" and items:
        start = _rr.get(int(pool["id"]), 0) % len(items)
        items = items[start:] + items[:start]
        _rr[int(pool["id"])] = (start + 1) % len(items)
    else:
        items.sort(key=lambda x: (x["_rank"], x["cooldown_until"], x["_score"], x["node_id"]))
    for item in items:
        item.pop("_rank", None)
        item.pop("_score", None)
        item.pop("_member_id", None)
    return pool, items


async def _monitor_loop() -> None:
    while True:
        try:
            await agent_link.sweep()
            await refresh_all()
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        await asyncio.sleep(_MONITOR_SECONDS)


def start_monitor() -> None:
    global _monitor_task
    if _monitor_task is None or _monitor_task.done():
        _monitor_task = asyncio.create_task(_monitor_loop())


async def stop_monitor() -> None:
    global _monitor_task
    if _monitor_task and not _monitor_task.done():
        _monitor_task.cancel()
        try:
            await _monitor_task
        except asyncio.CancelledError:
            pass
    _monitor_task = None
