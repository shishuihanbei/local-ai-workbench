"""跨节点分片预检（P19 / M11，实验）。

这一层只做两件事：把各推理引擎的分布式能力列成兼容矩阵，以及在真正启动
TP / PP 之前，用轻量请求测一遍「节点到控制器的 RTT / 抖动 / 丢包 + 网卡速率」。
它不会替用户启动 vLLM / llama.cpp 的分布式实例，也不会把「网络能通」说成
「分片一定更快」。
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

from ..db import fetch_all
from . import cluster, probe_http, secrets_store, upstream


ENGINE_MATRIX: list[dict[str, Any]] = [
    {
        "key": "vllm",
        "name": "vLLM",
        "modes": ["TP", "PP", "TP+PP"],
        "status": "supported",
        "status_label": "官方支持，先预检",
        "transport": "Ray + NCCL / RoCE / InfiniBand",
        "min_link": "10GbE 起步更稳；2.5GbE 只建议 PP 实验",
        "blocked": False,
        "requirements": [
            "所有节点同版本 vLLM、同模型、同 dtype",
            "节点间可解析主机名，Ray / NCCL 端口互通",
            "每台机器的 GPU 型号与驱动满足 vLLM 要求",
        ],
        "notes": "vLLM 官方支持多节点 TP / PP 与 Ray；普通 1GbE 不要承诺分片更快，先看预检结果。",
        "official": "https://docs.vllm.ai/en/latest/serving/parallelism_scaling/",
    },
    {
        "key": "llama.cpp-rpc",
        "name": "llama.cpp RPC",
        "modes": ["按层切分（RPC）"],
        "status": "experimental",
        "status_label": "实验 / 不安全",
        "transport": "llama.cpp RPC",
        "min_link": "仅限可信局域网，不得暴露公网",
        "blocked": True,
        "requirements": [
            "各节点启动 rpc-server",
            "主节点带 --rpc 指向其余节点",
            "只允许在隔离的实验网络使用",
        ],
        "notes": "官方把 RPC 标为 PoC、脆弱且不安全；本版默认禁止把它当生产集群入口，只保留兼容性说明。",
        "official": "https://github.com/ggml-org/llama.cpp/tree/master/tools/rpc",
    },
]


def matrix() -> list[dict[str, Any]]:
    return [dict(row) for row in ENGINE_MATRIX]


def engine(key: str) -> dict[str, Any] | None:
    for row in ENGINE_MATRIX:
        if row["key"] == (key or "").strip():
            return row
    return None


def link_class(mbps: int | float | None) -> str:
    """按网卡标称速率分档；未知就明确返回 unknown，不猜。"""
    try:
        value = float(mbps or 0)
    except (TypeError, ValueError):
        value = 0
    if value <= 0:
        return "unknown"
    if value >= 40000:
        return "40gbe"
    if value >= 10000:
        return "10gbe"
    if value >= 2500:
        return "2.5gbe"
    if value >= 1000:
        return "1gbe"
    return "sub-1gbe"


LINK_LABEL = {
    "unknown": "未知",
    "sub-1gbe": "低于 1GbE",
    "1gbe": "1GbE",
    "2.5gbe": "2.5GbE",
    "10gbe": "10GbE",
    "40gbe": "40GbE 及以上",
}


def stats(samples: list[float]) -> dict[str, Any]:
    """RTT 样本统计：平均、P95、抖动、丢包。空样本不伪造 0 毫秒。"""
    rows = sorted(float(x) for x in samples if x is not None and float(x) >= 0)
    if not rows:
        return {"count": 0, "avg_ms": None, "p95_ms": None, "jitter_ms": None, "loss_pct": 100.0}
    avg = sum(rows) / len(rows)
    p95 = rows[min(len(rows) - 1, max(0, int(round(len(rows) * 0.95)) - 1))]
    diffs = [abs(rows[i] - rows[i - 1]) for i in range(1, len(rows))]
    jitter = sum(diffs) / len(diffs) if diffs else 0.0
    return {
        "count": len(rows),
        "avg_ms": round(avg, 2),
        "p95_ms": round(p95, 2),
        "jitter_ms": round(jitter, 2),
        "loss_pct": 0.0,
    }


async def measure_node(node: dict[str, Any], samples: int = 5, timeout: float = 5.0) -> dict[str, Any]:
    """从控制器向节点打几次小请求，测 RTT / 抖动 / 丢包。"""
    samples = max(2, min(12, int(samples or 5)))
    base = cluster.normalize_base(str(node.get("base_url") or ""))
    if not base:
        return {"ok": False, "samples": samples, "rtts": [], "errors": ["没有填写节点地址"],
                "avg_ms": None, "p95_ms": None, "jitter_ms": None, "loss_pct": 100.0}
    key = ""
    try:
        key = secrets_store.decrypt(str(node.get("api_key") or ""))
    except Exception:
        key = ""
    headers = upstream.auth_header(key)
    rtts: list[float] = []
    errors: list[str] = []
    try:
        async with probe_http.client(base, timeout) as client:
            for i in range(samples):
                t0 = time.perf_counter()
                try:
                    resp = await client.get(f"{base}/models", headers=headers)
                    ms = (time.perf_counter() - t0) * 1000
                    if resp.status_code == 200:
                        rtts.append(ms)
                    else:
                        errors.append(f"HTTP {resp.status_code}")
                except Exception as exc:
                    errors.append(type(exc).__name__)
                if i + 1 < samples:
                    await asyncio.sleep(0.12)
    except Exception as exc:
        errors.append(type(exc).__name__)
    # 第一次要建连接（可能还有 TLS 握手），它的耗时不是稳态 RTT；样本够就丢掉这一次。
    received = len(rtts)
    if received >= 2:
        rtts = rtts[1:]
    result = stats(rtts)
    result.update({
        "ok": bool(rtts),
        "samples": samples,
        "rtts": [round(x, 2) for x in rtts],
        "errors": errors[-3:],
        "loss_pct": round((samples - received) / samples * 100, 1),
    })
    return result


def _node_link(node: dict[str, Any]) -> dict[str, Any]:
    telemetry = node.get("telemetry") if isinstance(node.get("telemetry"), dict) else {}
    network = telemetry.get("network") if isinstance(telemetry.get("network"), dict) else {}
    links = network.get("links") if isinstance(network.get("links"), list) else []
    speeds: list[int] = []
    clean: list[dict[str, Any]] = []
    for item in links:
        if not isinstance(item, dict):
            continue
        try:
            speed = int(item.get("speed_mbps") or 0)
        except (TypeError, ValueError):
            speed = 0
        up = bool(item.get("up", True))
        if up and speed > 0:
            speeds.append(speed)
        clean.append({"name": str(item.get("name") or "")[:40], "speed_mbps": speed, "up": up})
    fastest = max(speeds) if speeds else None
    return {"max_mbps": fastest, "class": link_class(fastest), "label": LINK_LABEL[link_class(fastest)],
            "links": clean[:8]}


def _check(rows: list[dict[str, Any]], key: str, label: str, status: str, detail: str) -> None:
    rows.append({"key": key, "label": label, "status": status, "detail": detail})


def evaluate(nodes: list[dict[str, Any]], measured: list[dict[str, Any]],
             engine_key: str, tp: int = 1, pp: int = 1) -> dict[str, Any]:
    """纯函数：把节点快照 + 网络实测结果合成预检结论。"""
    row = engine(engine_key)
    plan = {"tp": max(1, int(tp or 1)), "pp": max(1, int(pp or 1))}
    if not row:
        return {"ok": False, "verdict": "blocked", "engine": None, "plan": plan,
                "summary": "不认识的推理引擎，无法给出兼容性结论。", "checks": []}
    if len(nodes) < 2:
        return {"ok": False, "verdict": "blocked", "engine": row, "plan": plan,
                "summary": "跨节点预检至少选两台节点；单机不需要分片。",
                "checks": [{"key": "nodes", "label": "节点数", "status": "bad",
                            "detail": f"当前只选了 {len(nodes)} 台"}]}

    checks: list[dict[str, Any]] = []
    if row["blocked"]:
        _check(checks, "engine", "引擎准入", "bad", f"{row['name']}：{row['notes']}")
    else:
        _check(checks, "engine", "引擎准入", "ok", f"{row['name']} 官方支持多节点；本版只做预检，不自动启动。")
    if plan["tp"] == 1 and plan["pp"] == 1:
        _check(checks, "plan", "并行计划", "warn", "TP=1、PP=1 仍是单卡计划；跨节点分片至少要把 TP 或 PP 调到 2。")
    else:
        _check(checks, "plan", "并行计划", "ok", f"计划 TP={plan['tp']}、PP={plan['pp']}，需由引擎官方命令启动。")

    links = [_node_link(n) for n in nodes]
    for i, node in enumerate(nodes):
        name = str(node.get("name") or f"节点 {node.get('id')}")
        net = measured[i] if i < len(measured) else {}
        if not net.get("ok"):
            _check(checks, f"rtt:{node.get('id')}", f"{name} 连通性", "bad",
                   "连不上 /v1/models：" + "；".join(net.get("errors") or ["无响应"]))
        else:
            avg = net.get("avg_ms")
            jitter = net.get("jitter_ms") or 0
            loss = net.get("loss_pct") or 0
            level = "ok"
            notes = [f"平均 {avg} ms", f"P95 {net.get('p95_ms')} ms", f"抖动 {jitter} ms", f"丢包 {loss}%"]
            if loss > 0:
                level = "bad"
            elif avg is not None and avg > 80:
                level = "bad"
            elif jitter > 20 or (avg is not None and avg > 30):
                level = "warn"
            _check(checks, f"rtt:{node.get('id')}", f"{name} 网络", level, " · ".join(notes))
        link = links[i]
        if link["class"] == "unknown":
            _check(checks, f"link:{node.get('id')}", f"{name} 链路", "warn",
                   "节点没有上报网卡速率；可能是旧版代理或手工节点，无法判断 1GbE / 10GbE。")
        elif link["class"] in ("unknown", "sub-1gbe", "1gbe"):
            _check(checks, f"link:{node.get('id')}", f"{name} 链路", "bad",
                   f"{link['label']}：不建议跨节点 TP；只适合远程 API / 副本池。")
        elif link["class"] == "2.5gbe":
            _check(checks, f"link:{node.get('id')}", f"{name} 链路", "warn",
                   f"{link['label']}：可做 PP 实验；TP 仍建议 10GbE 起步。")
        else:
            _check(checks, f"link:{node.get('id')}", f"{name} 链路", "ok",
                   f"{link['label']}：达到分片实验的链路起点。")
        if not node.get("has_agent"):
            _check(checks, f"agent:{node.get('id')}", f"{name} 代理", "warn",
                   "手工节点没有代理遥测，CPU / 内存 / 网卡数据可能不全。")

    # 节点间没有直测通道，只能用「各自到控制器的 RTT 之和 + 最慢链路」做保守估计。
    pairs = []
    for i in range(len(nodes)):
        for j in range(i + 1, len(nodes)):
            a, b = measured[i], measured[j]
            if not a.get("ok") or not b.get("ok"):
                status = "bad"
                detail = "有节点连不上，无法估算"
            else:
                est = round((a.get("avg_ms") or 0) + (b.get("avg_ms") or 0), 2)
                slow = links[i]["class"] if _rank(links[i]["class"]) <= _rank(links[j]["class"]) else links[j]["class"]
                if slow in ("sub-1gbe", "1gbe"):
                    status = "bad"
                elif slow == "unknown" or est > 30 or slow == "2.5gbe":
                    status = "warn"
                else:
                    status = "ok"
                detail = f"估算 RTT≈{est} ms（经控制器相加，不是节点间直测）；最慢链路 {LINK_LABEL[slow]}"
            pairs.append({"a": nodes[i].get("id"), "b": nodes[j].get("id"),
                          "a_name": nodes[i].get("name"), "b_name": nodes[j].get("name"),
                          "status": status, "detail": detail})
    if any(p["status"] == "bad" for p in pairs):
        _check(checks, "pairs", "节点互联", "bad", "至少一对节点的链路或 RTT 不满足分片起步条件。")
    elif any(p["status"] == "warn" for p in pairs):
        _check(checks, "pairs", "节点互联", "warn", "节点间只有保守估算，建议在目标网络做一次真实 all-reduce 测试。")
    else:
        _check(checks, "pairs", "节点互联", "ok", "按控制器 RTT 与网卡速率估算，达到分片实验起点。")

    order = {"ok": 0, "warn": 1, "bad": 2}
    verdict = "ok"
    for item in checks:
        if order[item["status"]] > order[verdict]:
            verdict = item["status"]
    bad = [c for c in checks if c["status"] == "bad"]
    warn = [c for c in checks if c["status"] == "warn"]
    if verdict == "ok":
        summary = "预检通过：可以按引擎官方步骤做真机分片实验；本版不会自动启动分布式实例。"
    elif verdict == "warn":
        summary = f"可以试，但有 {len(warn)} 项警告；先按提示补链路或降低并行度，再上真机。"
    else:
        summary = f"不建议启动：有 {len(bad)} 项硬性不满足；先解决红色项，别直接上生产。"
    return {
        "ok": verdict != "bad",
        "verdict": verdict,
        "engine": row,
        "plan": plan,
        "nodes": [{"id": n.get("id"), "name": n.get("name"), "link": links[i],
                   "network": measured[i]} for i, n in enumerate(nodes)],
        "pairs": pairs,
        "checks": checks,
        "summary": summary,
        "start_supported": False,
        "start_note": "本版只做兼容矩阵与网络预检，不自动启动 vLLM / llama.cpp 分布式实例；"
                      "真机分片必须按引擎官方命令启动并另做性能报告。",
        "measured_at": time.time(),
    }


def _rank(cls: str) -> int:
    return {"unknown": 0, "sub-1gbe": 1, "1gbe": 2, "2.5gbe": 3, "10gbe": 4, "40gbe": 5}.get(cls, 0)


async def preflight(node_ids: list[int], engine_key: str, tp: int = 1, pp: int = 1,
                    samples: int = 5) -> dict[str, Any]:
    ids = [int(x) for x in node_ids if int(x or 0) > 0][:8]
    if not ids:
        return {"ok": False, "verdict": "blocked", "summary": "没有选节点。", "checks": []}
    marks = ",".join("?" for _ in ids)
    rows = await fetch_all(f"SELECT * FROM cluster_nodes WHERE id IN ({marks})", tuple(ids))
    by_id = {int(r["id"]): r for r in rows}
    nodes = [cluster._public_node(by_id[i]) for i in ids if i in by_id]
    if len(nodes) < len(ids):
        return {"ok": False, "verdict": "blocked", "summary": "有节点不存在或已被删除。", "checks": []}
    measured = await asyncio.gather(*(measure_node(n, samples=samples) for n in nodes))
    return evaluate(nodes, list(measured), engine_key, tp=tp, pp=pp)


def node_options(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for node in nodes:
        link = _node_link(node)
        out.append({
            "id": node.get("id"), "name": node.get("name"),
            "status": node.get("status"), "has_agent": bool(node.get("has_agent")),
            "link": link,
        })
    return out
