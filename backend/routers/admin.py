"""管理面 API：概览、调用记录、供应商、路由。"""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, Depends, File, Query, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ..errors import (
    AUDIT_RECORD_NOT_FOUND, TRACE_ID_REQUIRED, TRACE_NOT_FOUND, PROVIDER_DISABLED, PROVIDER_NAME_TAKEN, PROVIDER_NOT_FOUND, PROVIDER_NO_MODELS, PROVIDER_CONFIG_INVALID, SKILL_NAME_REQUIRED, SKILL_BUILTIN_DUP, SKILL_ICON_INVALID, SKILL_NAME_TAKEN, SKILL_NOT_FOUND, CONTACT_EMAIL_INVALID, BRANDING_LOGO_INVALID, SENSITIVE_WORD_REQUIRED, SENSITIVE_WORD_TOO_LONG, SENSITIVE_ACTION_INVALID, SENSITIVE_WORD_DUP, SENSITIVE_WORD_NOT_FOUND, PROMPT_REQUIRED, ASSISTANT_NOT_FOUND, TOOL_CONFIG_INVALID, TOOL_NOT_FOUND, MCP_CONFIG_INVALID, MCP_SERVER_NOT_FOUND, MCP_CONNECT_FAILED, IMAGE_CONFIG_INVALID, error,
)
from ..db import MIGRATIONS, audit, execute, fetch_all, fetch_one
from ..config import load_config, save_config
from ..repo import observability
from ..security import admin_user
from ..services import (assist, branding, custom_tools, diagnose_bundle as diagnose_bundle_service,
                        image_gen, mcp_client, mcp_store, mcp_tools, moderation, presets,
                        secrets_store, skills, smart_routing, upstream)
from .danger import reject_legacy_danger, require_confirmed_session

router = APIRouter(prefix="/api/admin", tags=["admin"])


class OrgBody(BaseModel):
    org_name: str = Field(min_length=1, max_length=60)
    org_short_name: str = Field(default="", max_length=30)
    org_domain: str = Field(default="", max_length=120)
    org_industry: str = Field(default="", max_length=40)
    org_size: str = Field(default="", max_length=40)
    org_contact_name: str = Field(default="", max_length=40)
    org_contact_email: str = Field(default="", max_length=120)
    brand_tagline: str = Field(default="", max_length=60)
    brand_login_title: str = Field(default="", max_length=120)
    brand_login_lead: str = Field(default="", max_length=320)
    brand_login_foot: str = Field(default="", max_length=120)
    brand_auth_subtitle: str = Field(default="", max_length=120)
    brand_primary: str = Field(default="", max_length=20)
    brand_icp: str = Field(default="", max_length=80)
    brand_icp_url: str = Field(default="", max_length=500)
    brand_police: str = Field(default="", max_length=100)
    brand_police_url: str = Field(default="", max_length=500)
    brand_copyright: str = Field(default="", max_length=120)
    watermark_enabled: bool = False
    watermark_text: str = Field(default="{user} · {org} · 内部资料", max_length=100)


def _mask(key: str) -> str:
    if not key:
        return ""
    return "****" + key[-4:] if len(key) > 4 else "****"


def _num(v, default=0.0):
    try:
        return float(v or default)
    except Exception:
        return default


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    values = sorted(values)
    k = max(0, min(len(values) - 1, int(round((p / 100) * (len(values) - 1)))))
    return round(values[k], 1)


# ------------------------------------------------------------------ 概览
def _req_status(value: Any) -> str:
    """请求状态归一：ok / stopped / error。

    stopped 是用户自己点了停止，不是失败；其它取不到的值一律按失败算，
    免得脏数据被悄悄当成成功。
    """
    raw = str(value or "").strip().lower()
    if raw == "ok":
        return "ok"
    if raw == "stopped":
        return "stopped"
    return "error"


def _tool_status(attrs: dict | None) -> str:
    """工具 span 状态归一：ok / skip / error。

    skip 是工具按设计跳过（本轮没有附件、知识库没命中、没开联网、资料库未启用），
    这本来就是正常结果，算成失败会把工具成功率压到个位数。
    """
    raw = str((attrs or {}).get("status") or "ok").strip().lower()
    if raw == "ok":
        return "ok"
    if raw in ("skip", "skipped"):
        return "skip"
    return "error"


def _rate(part: int, whole: int) -> float:
    """百分比，除数为 0 时给 0（不是 100，没数据就别显示满分）。"""
    return round(part * 100 / whole, 2) if whole else 0.0


@router.get("/overview")
async def overview(days: int = Query(1, ge=1, le=30), user: dict = Depends(admin_user)):
    since = time.time() - days * 86400
    total = await fetch_one(
        "SELECT COUNT(*) c, SUM(total_tokens) tk, SUM(cost) cost, "
        "SUM(CASE WHEN status='ok' THEN 1 ELSE 0 END) ok, "
        "SUM(CASE WHEN status='stopped' THEN 1 ELSE 0 END) stopped, "
        "SUM(cache_hit) cache_c FROM requests WHERE created_at>=?", (since,)) or {}
    count = int(total.get("c") or 0)
    ok_n = int(total.get("ok") or 0)
    stop_n = int(total.get("stopped") or 0)
    err_n = max(0, count - ok_n - stop_n)
    # 直接命中本地平台（Ollama / llama.cpp / LM Studio）的 provider 是平台名，
    # 不叫 local；按决策策略统计本地调用，别把它们算成云端。
    local_rows = await fetch_all(
        "SELECT provider,decision_json FROM requests WHERE created_at>=?", (since,))
    local_c = 0
    for row in local_rows:
        if row.get("provider") == "local":
            local_c += 1
            continue
        try:
            decision = json.loads(row.get("decision_json") or "{}")
        except (TypeError, ValueError):
            decision = {}
        if decision.get("strategy") in ("local", "platform"):
            local_c += 1
    rows = await fetch_all(
        "SELECT ttft_ms,total_ms FROM requests WHERE created_at>=? AND status='ok' "
        "ORDER BY id DESC LIMIT 2000", (since,))
    ttfts = [_num(r["ttft_ms"]) for r in rows if r["ttft_ms"]]
    totals = [_num(r["total_ms"]) for r in rows if r["total_ms"]]
    series = await fetch_all(
        "SELECT CAST((created_at-?)/3600 AS INTEGER) h, COUNT(*) c, SUM(total_tokens) tk, SUM(cost) cost "
        "FROM requests WHERE created_at>=? GROUP BY h ORDER BY h", (since, since))
    models = await fetch_all(
        "SELECT model, COUNT(*) c, SUM(total_tokens) tk, SUM(cost) cost, AVG(ttft_ms) ttft "
        "FROM requests WHERE created_at>=? GROUP BY model ORDER BY c DESC LIMIT 8", (since,))
    return {
        "days": days,
        "count": count,
        "tokens": int(total.get("tk") or 0),
        "cost": round(_num(total.get("cost")), 6),
        "ok": ok_n,
        "stopped": stop_n,
        "errors": err_n,
        "error_rate": _rate(err_n, ok_n + err_n),
        "local_calls": local_c,
        "cloud_calls": count - local_c,
        "cache_hits": int(total.get("cache_c") or 0),
        "p50_ttft": _pct(ttfts, 50), "p95_ttft": _pct(ttfts, 95),
        "p50_total": _pct(totals, 50), "p95_total": _pct(totals, 95),
        "series": [{**s, "t": int(since + ((s.get("h") or 0) + 1) * 3600 - 1)} for s in series],
        "models": models,
    }


# ------------------------------------------------------------------ 运行看板
@router.get("/dashboard")
async def dashboard(days: int = Query(7, ge=1, le=30), user: dict = Depends(admin_user)):
    """一屏看清「今天在用吗、哪里在出错」。

    统计口径：用户主动点停止（stopped）和工具按设计跳过（skip）都不算失败，
    失败率只按真正的 error 算，跳过量单独列出来。
    """
    days = max(1, min(30, int(days or 7)))
    since = time.time() - days * 86400
    today0 = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    reqs = await fetch_all(
        "SELECT created_at,user_id,status,provider,total_tokens,cost FROM requests "
        "WHERE created_at>=?", (since,)) or []
    today_reqs = [r for r in reqs if float(r.get("created_at") or 0) >= today0]
    today_users = {int(r.get("user_id") or 0) for r in today_reqs if r.get("user_id")}
    seen_users = {int(r.get("user_id") or 0) for r in reqs if r.get("user_id")}
    counts = {"ok": 0, "stopped": 0, "error": 0}
    for r in reqs:
        counts[_req_status(r.get("status"))] += 1
    ok_n, stop_n, err_n = counts["ok"], counts["stopped"], counts["error"]
    by_day: dict[str, dict[str, Any]] = {}
    for i in range(days - 1, -1, -1):
        key = datetime.fromtimestamp(today0 - i * 86400).strftime("%Y-%m-%d")
        by_day[key] = {"date": key, "requests": 0, "ok": 0, "stopped": 0, "errors": 0,
                       "tokens": 0, "users": set(), "tools": 0, "tool_ok": 0,
                       "tool_skip": 0, "tool_fail": 0, "files": 0}
    for r in reqs:
        key = datetime.fromtimestamp(float(r.get("created_at") or 0)).strftime("%Y-%m-%d")
        bucket = by_day.get(key)
        if not bucket:
            continue
        bucket["requests"] += 1
        bucket["tokens"] += int(r.get("total_tokens") or 0)
        status = _req_status(r.get("status"))
        bucket["ok" if status == "ok" else ("stopped" if status == "stopped" else "errors")] += 1
        if r.get("user_id"):
            bucket["users"].add(int(r["user_id"]))
    tool_rows = await fetch_all(
        "SELECT name,attrs_json,created_at FROM spans WHERE kind='tool' AND created_at>=?",
        (since,)) or []
    tool_counts = {"ok": 0, "skip": 0, "error": 0}
    tool_fail_rows: list[dict[str, Any]] = []
    tool_skip_names: dict[str, int] = {}
    for row in tool_rows:
        try:
            attrs = json.loads(row.get("attrs_json") or "{}")
        except (TypeError, ValueError):
            attrs = {}
        status = _tool_status(attrs)
        tool_counts[status] += 1
        key = datetime.fromtimestamp(float(row.get("created_at") or 0)).strftime("%Y-%m-%d")
        bucket = by_day.get(key)
        if bucket:
            bucket["tools"] += 1
            bucket["tool_ok" if status == "ok" else ("tool_skip" if status == "skip" else "tool_fail")] += 1
        name = str(row.get("name") or "")
        if status == "error":
            tool_fail_rows.append({"name": name, "created_at": float(row.get("created_at") or 0),
                                   "error": str((attrs or {}).get("error") or "")[:120]})
        elif status == "skip":
            tool_skip_names[name] = tool_skip_names.get(name, 0) + 1
    kb = await fetch_one("SELECT COUNT(*) c, SUM(chars) ch FROM kb_docs") or {}
    kb_global = await fetch_one("SELECT COUNT(*) c FROM kb_docs WHERE scope='global'") or {}
    files_window = await fetch_all(
        "SELECT created_at FROM generated_files WHERE created_at>=?", (since,)) or []
    for f in files_window:
        key = datetime.fromtimestamp(float(f.get("created_at") or 0)).strftime("%Y-%m-%d")
        if key in by_day:
            by_day[key]["files"] += 1
    runs = await fetch_all(
        "SELECT status FROM task_runs WHERE started_at>=?", (since,)) or []
    run_ok = sum(1 for r in runs if str(r.get("status") or "") == "ok")
    run_bad = len(runs) - run_ok
    tasks_on = await fetch_one("SELECT COUNT(*) c FROM scheduled_tasks WHERE enabled=1") or {}
    providers: dict[str, list[int]] = {}
    for r in reqs:
        prov = str(r.get("provider") or "unknown")
        stat = providers.setdefault(prov, [0, 0])
        stat[0] += 1
        if _req_status(r.get("status")) == "error":
            stat[1] += 1
    attention: list[dict[str, Any]] = []
    if not today_reqs:
        attention.append({"level": "info", "text": "今天还没有对话记录"})
    rate = _rate(err_n, ok_n + err_n)
    if err_n and rate >= 5:
        attention.append({"level": "warn",
                          "text": f"近 {days} 天失败 {err_n} 次（失败率 {rate:.1f}%），看调用记录里标红的行"})
    if stop_n:
        attention.append({"level": "info",
                          "text": f"另有 {stop_n} 次是你自己点了停止，没算进失败率"})
    for prov, (cnt, bad) in providers.items():
        if cnt >= 3 and bad == cnt:
            attention.append({"level": "warn", "text": f"供应商 {prov} 近 {days} 天 {cnt} 次调用全部失败"})
    if tool_fail_rows:
        counter: dict[str, int] = {}
        for row in tool_fail_rows:
            counter[row["name"]] = counter.get(row["name"], 0) + 1
        top = sorted(counter.items(), key=lambda x: -x[1])[:3]
        attention.append({"level": "warn", "text": "失败工具：" + "、".join(f"{n} {c} 次" for n, c in top)})
    if tool_counts["skip"]:
        top_skip = sorted(tool_skip_names.items(), key=lambda x: -x[1])[:3]
        names = "、".join(f"{n} {c} 次" for n, c in top_skip)
        attention.append({"level": "info",
                          "text": f"工具按设计跳过 {tool_counts['skip']} 次（{names}），不计入失败"})
    if run_bad:
        attention.append({"level": "warn", "text": f"定时任务近 {days} 天有 {run_bad} 次未成功"})
    series = []
    for key, bucket in by_day.items():
        series.append({**{k: v for k, v in bucket.items() if k != "users"},
                       "users": len(bucket["users"])})
    return {
        "days": days,
        "today": {"conversations": len(today_reqs), "users": len(today_users),
                  "tokens": sum(int(r.get("total_tokens") or 0) for r in today_reqs)},
        "window": {"requests": len(reqs), "users": len(seen_users),
                   "ok": ok_n, "stopped": stop_n, "errors": err_n,
                   "error_rate": rate,
                   "tool_calls": len(tool_rows), "tool_ok": tool_counts["ok"],
                   "tool_skip": tool_counts["skip"], "tool_fail": tool_counts["error"],
                   "tool_rate": _rate(tool_counts["ok"], tool_counts["ok"] + tool_counts["error"]),
                   "tool_cover_rate": _rate(tool_counts["ok"] + tool_counts["skip"], len(tool_rows)),
                   "files": len(files_window)},
        "kb": {"docs": int(kb.get("c") or 0), "chars": int(kb.get("ch") or 0),
               "global_docs": int(kb_global.get("c") or 0)},
        "tasks": {"enabled": int(tasks_on.get("c") or 0), "runs": len(runs),
                  "ok": run_ok, "failed": run_bad},
        "series": series,
        "attention": attention,
        "generated_at": time.time(),
    }


# ------------------------------------------------------------------ 调用记录
@router.get("/requests")
async def list_requests(page: int = 1, size: int = 20, status: str = "", model: str = "",
                        provider: str = "", q: str = "", user: dict = Depends(admin_user)):
    size = max(1, min(size, 200))
    rows, total = await observability.requests_page(page, size, status, model, provider, q)
    return {"items": rows, "total": total, "page": page, "size": size}


@router.get("/feedback")
async def list_feedback(limit: int = Query(20, ge=1, le=200),
                        user: dict = Depends(admin_user)):
    """消息反馈汇总：供后台检索 👍/👎 与备注。"""
    return {"items": await observability.feedback_page(limit)}


@router.get("/diagnose")
async def diagnose(user: dict = Depends(admin_user)):
    """一键诊断：数据库、磁盘、端口、模型链路、配置与版本，全部当场实测。"""
    import os
    import shutil
    import socket

    from ..config import BASE_DIR, DATA_DIR, DB_PATH, load_config
    from ..version import VERSION, ASSET_VERSION

    cfg = load_config()
    items: list[dict[str, Any]] = []
    started = time.time()

    def add(group: str, label: str, status: str, detail: str, hint: str = "") -> None:
        items.append({"group": group, "label": label, "status": status,
                      "detail": detail, "hint": hint})

    # 1. 数据库
    try:
        row = await fetch_one("SELECT COUNT(*) AS c FROM schema_migrations")
        applied = await fetch_all("SELECT version FROM schema_migrations ORDER BY version")
        got = {int(r["version"]) for r in applied}
        expect = {int(m[0]) for m in MIGRATIONS}
        missing = sorted(expect - got)
        if missing:
            add("数据库", "迁移完整", "fail", f"缺迁移 {missing}", "重启服务会自动补跑")
        else:
            add("数据库", "迁移完整", "ok", f"已应用 {len(got)} 个迁移，最新 v{max(got)}")
    except Exception as exc:
        add("数据库", "迁移完整", "fail", f"读取失败：{exc}", "检查 data/workbench.db 是否损坏或被占用")
    try:
        await fetch_one("SELECT 1 AS ok")
        add("数据库", "查询可用", "ok", "SELECT 1 正常")
    except Exception as exc:
        add("数据库", "查询可用", "fail", str(exc)[:120])
    try:
        db_size = DB_PATH.stat().st_size if DB_PATH.exists() else 0
        wal = DB_PATH.with_suffix(".db-wal")
        wal_size = wal.stat().st_size if wal.exists() else 0
        add("数据库", "库文件", "ok" if db_size else "warn",
            f"主库 {db_size / 1048576:.1f} MB，WAL {wal_size / 1048576:.2f} MB",
            "WAL 长期超过 100 MB 说明长连接未 checkpoint" if wal_size > 100 * 1048576 else "")
    except Exception as exc:
        add("数据库", "库文件", "warn", str(exc)[:120])

    # 2. 磁盘
    try:
        usage = shutil.disk_usage(str(DATA_DIR))
        free_gb = usage.free / 1073741824
        status = "ok" if free_gb > 10 else ("warn" if free_gb > 2 else "fail")
        add("磁盘", "数据盘剩余", status, f"{free_gb:.1f} GB 可用（共 {usage.total / 1073741824:.0f} GB）",
            "清理 data/uploads、data/tool_images 或旧模型" if status != "ok" else "")
        probe = DATA_DIR / ".diag_write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        add("磁盘", "目录可写", "ok", f"{DATA_DIR} 读写正常")
    except Exception as exc:
        add("磁盘", "目录可写", "fail", str(exc)[:120], "检查目录权限或杀毒软件拦截")

    # 3. 端口与进程
    port = int(cfg.get("port") or 9100)
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2.0):
            add("服务", "端口监听", "ok", f"127.0.0.1:{port} 可连接")
    except Exception as exc:
        add("服务", "端口监听", "fail", f"连不上 {port}：{exc}", "服务没起来或端口被占用")
    try:
        add("服务", "版本", "ok", f"后端 {VERSION} · 前端资源 {ASSET_VERSION}",
            "" if VERSION == ASSET_VERSION else "版本号不一致，静态资源可能没同步")
        if VERSION != ASSET_VERSION:
            items[-1]["status"] = "warn"
    except Exception as exc:
        add("服务", "版本", "warn", str(exc)[:120])
    try:
        from .. import main as _main  # noqa: F401
        started_at = getattr(_main, "STARTED_AT", None)
        if started_at:
            mins = int((time.time() - float(started_at)) / 60)
            add("服务", "运行时长", "ok", f"已运行 {mins} 分钟")
    except Exception:
        pass

    # 4. 模型链路：逐个探测已启用的供应商与本地平台
    try:
        rows = await fetch_all("SELECT name,kind,base_url,enabled,timeout FROM providers ORDER BY id")
    except Exception as exc:
        rows = []
        add("模型", "供应商清单", "fail", str(exc)[:120])
    enabled = [r for r in rows if int(r.get("enabled") or 0)]
    if not rows:
        add("模型", "供应商清单", "warn", "还没有配置任何供应商", "到「供应商」页添加一个本地 Ollama 或云端 API")
    for r in enabled:
        base = str(r.get("base_url") or "").rstrip("/")
        timeout = min(float(r.get("timeout") or 10) / 2, 6.0)
        kind = str(r.get("kind") or "")
        try:
            url = f"{base}/api/tags" if kind == "ollama" else base
            async with httpx.AsyncClient(timeout=timeout) as cli:
                resp = await cli.get(url)
            if resp.status_code < 500:
                add("模型", f"{r['name']}（{kind}）", "ok", f"{base} 可达，HTTP {resp.status_code}")
            else:
                add("模型", f"{r['name']}（{kind}）", "warn",
                    f"{base} 返回 HTTP {resp.status_code}", "服务在但可能没加载模型")
        except Exception as exc:
            add("模型", f"{r['name']}（{kind}）", "fail", f"{base} 不可达：{str(exc)[:90]}",
                "确认平台已启动、地址与端口正确、防火墙放行")
        if kind == "ollama":
            try:
                async with httpx.AsyncClient(timeout=timeout) as cli:
                    tags = await cli.get(f"{base}/api/tags")
                names = [m.get("name") for m in (tags.json().get("models") or [])]
                add("模型", f"{r['name']} 已装模型", "ok" if names else "warn",
                    f"{len(names)} 个：{', '.join(names[:6]) or '无'}",
                    "" if names else "到「模型」页拉取一个模型")
            except Exception:
                pass
    model = str(cfg.get("model") or "")
    add("模型", "默认模型", "ok" if model else "warn", model or "未设置",
        "" if model else "到「路由」页设置默认模型")

    # 4.5 GPU 设备、账本与运行时后端
    try:
        from ..services import gpu_memory, hardware, inference_devices, llama
        prof = await asyncio.to_thread(hardware.profile)
        scan = inference_devices.scan(prof) or {}
        devices = scan.get("devices") or []
        ram_free_mb = int(float(prof.get("ram_free_gb") or 0) * 1024)
        ledgers = gpu_memory.ledger(devices, ram_free_mb=ram_free_mb)
        resv_all = gpu_memory.usage()
        if not devices:
            add("GPU", "设备识别", "warn", "未检测到可用 GPU，llama.cpp 将走纯 CPU",
                "核显/独显都没被识别时，检查驱动与 DXGI 权限")
        for d in devices:
            mem = d.get("memory") or {}
            entry = next((e for e in ledgers if e.get("id") == d.get("id")), {})
            mine = gpu_memory.usage(str(d.get("id") or ""))
            kind = {"integrated": "核显", "discrete": "独显"}.get(d.get("kind"), d.get("kind") or "未知")
            backends = [k for k, v in (d.get("backends") or {}).items() if v]
            detail = f"{kind} · 专用 {mem.get('dedicated_mb', 0)}MB · 可用预算 {entry.get('usable_mb', 0)}MB"
            if mine["mb"]:
                detail += f" · 已预留 {mine['mb']}MB"
            if backends:
                detail += " · 后端 " + "/".join(backends)
            add("GPU", d.get("name") or d.get("id"), "ok", detail, entry.get("note") or "")
        # 预留明细：谁占了哪块卡多少，占该卡预算几成
        for row in resv_all["items"]:
            dev_id = str(row.get("device_id") or "")
            entry = next((e for e in ledgers if e.get("id") == dev_id), {})
            usable = int(entry.get("usable_mb") or 0)
            share = f"，占该卡预算 {min(round(int(row.get('mb') or 0) * 100 / usable), 999)}%" if usable else ""
            note = f"（{row['note']}）" if row.get("note") else ""
            add("GPU", f"预留 · {row.get('owner') or '未命名'}", "ok",
                f"{dev_id or '未指定设备'} 已占 {int(row.get('mb') or 0)}MB{share}{note}",
                "引擎停止或换模型后这里会自动消失")
        if not resv_all["items"]:
            add("GPU", "显存预留", "ok", "当前没有引擎登记预留",
                "llama.cpp 装载模型后会在这里列出占用方与金额")
        if len(devices) > 1:
            place = None
            try:
                from ..config import model_row_path
                from ..services import platform_deploy
                row = await platform_deploy._pick_local_model(cfg)
                if row:
                    mpath = model_row_path(cfg, row)
                    place = gpu_memory.placement(
                        devices, mpath, int(cfg.get("ctx") or 8192),
                        preferred=str(cfg.get("gpu_device") or ""),
                        ram_free_mb=ram_free_mb)
            except Exception:
                place = None
            if place and place.get("ranking"):
                by_id = {str(c.get("device_id") or ""): c for c in place.get("candidates") or []}
                seq = " → ".join(
                    f"{i}（闲 {by_id.get(i, {}).get('usable_mb', 0)}MB · "
                    f"{by_id.get(i, {}).get('ngl', 0)}/{by_id.get(i, {}).get('layers', 0)} 层）"
                    for i in place["ranking"])
                hint = "按当前模型能放几层与已被占的预算排，装载时取第一块"
                if place.get("pinned"):
                    hint = "已指定 gpu_device，装载时钉在这块卡上，不改派"
            else:
                pairs = list(zip(devices, ledgers))
                pairs.sort(key=lambda p: (
                    gpu_memory.reserved_mb(str(p[0].get("id") or "")) / max(int(p[1].get("usable_mb") or 0), 1),
                    -int(p[1].get("usable_mb") or 0)))
                seq = " → ".join(f"{d.get('id')}（闲 {e.get('usable_mb', 0)}MB）" for d, e in pairs)
                hint = "当前没有可估算的本地 GGUF，按剩余预算排序；装载时以引擎实际计划为准"
            add("GPU", "装载优先", "ok", seq, hint)
        srv = await llama.server.status()
        if srv.get("running") or srv.get("healthy"):
            be = str(srv.get("backend") or "unknown")
            note = str(srv.get("backend_note") or "")
            add("GPU", "运行时后端", "warn" if be == "cpu" else "ok",
                f"实际：{be}" + (f" · {note}" if note else ""),
                "计划后端与运行时不一致时以运行时日志为准")
            found = srv.get("devices") or []
            if found:
                seq = " · ".join(
                    f"{d.get('backend')}#{d.get('index')} {d.get('name')}"
                    + ("（统一内存）" if d.get("uma") else "")
                    for d in found)
                add("GPU", "运行时设备", "ok", seq,
                    "取自 llama.cpp 启动日志里的设备枚举，不是按型号猜的")
            else:
                add("GPU", "运行时设备", "warn", "运行日志里没有设备枚举",
                    "运行时应未拿到 GPU 设备；换可用驱动或换构建后再看这一行")
        else:
            add("GPU", "运行时后端", "ok", "本地 llama.cpp 未运行，暂无运行时后端")
            add("GPU", "运行时设备", "warn", "本地 llama.cpp 未运行，暂无运行时设备",
                "只有引擎真正启动过，日志里才有设备枚举")
    except Exception as exc:
        add("GPU", "设备识别", "warn", f"读取失败：{str(exc)[:120]}")

    # 5. 配置与关键项
    checks = [
        ("上下文窗口 ctx", int(cfg.get("ctx") or 0) >= 1024, f"ctx={cfg.get('ctx')}",
         "小于 1024 会被夹到 1024"),
        ("Agent 模式", bool(cfg.get("agent_mode_enabled", True)), "已开启" if cfg.get("agent_mode_enabled", True) else "已关闭", ""),
        ("知识库检索", bool(cfg.get("kb_enabled", True)), "", ""),
        ("运行目录", True, str(BASE_DIR), ""),
    ]
    for label, ok, detail, hint in checks:
        add("配置", label, "ok" if ok else "warn", detail, hint if not ok else "")
    secret = DATA_DIR / "secret.key"
    add("配置", "密钥文件", "ok" if secret.exists() else "fail",
        str(secret), "" if secret.exists() else "缺少密钥会导致 API Key 无法解密，重启服务会自动重建并让已存密钥失效")
    cfg_path = DATA_DIR / "config.json"
    if cfg_path.exists():
        try:
            json.loads(cfg_path.read_text(encoding="utf-8"))
            add("配置", "config.json", "ok", f"{cfg_path.stat().st_size} 字节，JSON 合法")
        except Exception as exc:
            add("配置", "config.json", "fail", f"JSON 解析失败：{exc}", "备份后删除该文件，重启会生成默认配置")
    else:
        add("配置", "config.json", "warn", "不存在，使用默认配置")

    # 6. 插件扩展
    try:
        from ..services import plugins as plugin_host
        pst = plugin_host.state()
        items_p = pst.get("items") or []
        broken = [i["id"] for i in items_p if i.get("error")]
        loaded = [i["id"] for i in items_p if i.get("loaded")]
        if broken:
            add("插件", "插件清单", "fail", "有问题的插件：" + "、".join(broken[:6]),
                "看插件页的错误说明，修好清单或入口文件后点「重新扫描」")
        elif not pst.get("enabled"):
            add("插件", "插件总开关", "ok",
                f"关闭，扫描到 {len(items_p)} 个插件",
                "需要时到「插件」页打开总开关")
        else:
            add("插件", "插件加载", "ok", f"已加载 {len(loaded)}/{len(items_p)} 个插件")
    except Exception as exc:
        add("插件", "插件加载", "warn", f"读取失败：{str(exc)[:120]}")

    # 7. 日志目录
    try:
        logs = sorted((DATA_DIR / "logs").glob("*.log"), key=lambda p: p.stat().st_mtime)[-1:]
        if logs:
            st = logs[-1].stat()
            add("日志", "最近日志", "ok",
                f"{logs[-1].name}，{st.st_size / 1024:.0f} KB，改于 "
                f"{datetime.fromtimestamp(st.st_mtime).strftime('%m-%d %H:%M')}")
        else:
            add("日志", "最近日志", "warn", "还没有日志文件")
    except Exception as exc:
        add("日志", "最近日志", "warn", str(exc)[:120])

    order = {"fail": 0, "warn": 1, "ok": 2}
    summary = {
        "ok": sum(1 for i in items if i["status"] == "ok"),
        "warn": sum(1 for i in items if i["status"] == "warn"),
        "fail": sum(1 for i in items if i["status"] == "fail"),
        "total": len(items),
        "elapsed_ms": int((time.time() - started) * 1000),
        "worst": sorted((i["status"] for i in items), key=lambda s: order[s])[0] if items else "ok",
    }
    return {"items": items, "summary": summary, "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")}


@router.post("/diagnose/bundle")
async def diagnose_bundle_create(user: dict = Depends(admin_user)):
    """把这次体检 + 配置 + 日志尾部打成一个脱敏 zip，给人转发用。

    体检结果当场重跑一遍（不读缓存），包里只放脱敏后的文本，不含数据库与聊天正文。
    """
    snapshot = await diagnose(user)
    try:
        res = diagnose_bundle_service.build(snapshot)
    except ValueError as exc:
        raise error(400, str(exc), "diagnose_bundle_too_large")
    except OSError as exc:
        raise error(500, f"写诊断包失败：{exc}", "diagnose_bundle_write_failed")
    await audit(user, "diagnose.bundle", res["name"],
                f"{res['size_bytes']}B redactions={res['redactions']}")
    return res


@router.get("/diagnose/bundle/{name}")
async def diagnose_bundle_file(name: str, user: dict = Depends(admin_user)):
    """下载已生成的诊断包；文件名做全量校验，拒绝路径穿越。"""
    path = diagnose_bundle_service.resolve(name)
    if not path:
        raise error(404, "诊断包不存在或已被清理，请重新生成", "diagnose_bundle_not_found")
    return FileResponse(path, media_type="application/zip", filename=name)



@router.get("/requests/{rid}")
async def request_detail(rid: int, user: dict = Depends(admin_user)):
    detail = await observability.request_detail(rid)
    if not detail:
        raise error(404, "记录不存在", AUDIT_RECORD_NOT_FOUND)
    return detail


@router.get("/trace/{trace_id}")
async def trace_timeline(trace_id: str, user: dict = Depends(admin_user)):
    """把一条 trace 的请求、span、审计串成时间线（轻量编排视图）。"""
    tid = (trace_id or "").strip()[:64]
    if not tid:
        raise error(400, "缺少 trace_id", TRACE_ID_REQUIRED)
    req, spans, audits = await observability.trace_records(tid)
    if not req and not spans and not audits:
        raise error(404, "这条 trace 没有记录，可能已被清理或还没有落到本机", TRACE_NOT_FOUND)
    t0 = float((req or {}).get("created_at") or (audits[0]["ts"] if audits else 0) or 0)
    events: list[dict[str, Any]] = []
    if req:
        events.append({
            "at": round(float(req.get("created_at") or 0), 3),
            "offset_ms": 0, "kind": "request",
            "title": f"{req.get('provider') or '-'} · {req.get('model') or '-'}",
            "detail": f"状态 {req.get('status')} · 首字 {req.get('ttft_ms') or 0}ms · "
                      f"总耗时 {req.get('total_ms') or 0}ms · "
                      f"{req.get('prompt_tokens') or 0}+{req.get('completion_tokens') or 0} tokens",
            "status": str(req.get("status") or "ok"),
        })
    for s in spans:
        events.append({
            "at": round(t0 + (s.get("start_ms") or 0) / 1000.0, 3),
            "offset_ms": int(s.get("start_ms") or 0),
            "kind": str(s.get("kind") or "span"),
            "title": str(s.get("name") or s.get("kind") or "span"),
            "detail": _span_digest(s),
            "status": _span_status(s),
            "dur_ms": int(s.get("dur_ms") or 0),
        })
    for a in audits:
        events.append({
            "at": round(float(a.get("ts") or 0), 3),
            "offset_ms": int(max(0, (float(a.get("ts") or 0) - t0) * 1000)) if t0 else 0,
            "kind": "audit",
            "title": str(a.get("action") or ""),
            "detail": " · ".join(x for x in [str(a.get("target") or ""), str(a.get("detail") or "")] if x),
            "status": str(a.get("status") or "ok"),
            "actor": str(a.get("username") or ""),
        })
    events.sort(key=lambda e: (e["at"], e["kind"] != "request"))
    return {
        "trace_id": tid,
        "request": req,
        "conversation": {"id": (req or {}).get("conversation_id"),
                         "title": (req or {}).get("conversation_title")},
        "counts": {"spans": len(spans), "tools": sum(1 for s in spans if s.get("kind") == "tool"),
                   "audits": len(audits)},
        "events": events,
    }


def _span_status(span: dict[str, Any]) -> str:
    try:
        attrs = json.loads(span.get("attrs_json") or "{}")
    except Exception:
        attrs = {}
    return str(attrs.get("status") or ("ok" if span.get("kind") != "tool" else "ok"))


def _span_digest(span: dict[str, Any]) -> str:
    """span 的一行摘要：工具看参数与结果，其余看耗时。"""
    try:
        attrs = json.loads(span.get("attrs_json") or "{}")
    except Exception:
        attrs = {}
    if span.get("kind") == "tool":
        parts = [f"耗时 {int(span.get('dur_ms') or 0)}ms"]
        if attrs.get("count"):
            parts.append(f"{attrs['count']} 条结果")
        if attrs.get("error"):
            parts.append(f"错误 {str(attrs['error'])[:80]}")
        if attrs.get("summary"):
            parts.append(str(attrs["summary"])[:120])
        return " · ".join(parts)
    if span.get("kind") == "llm":
        bits = [f"耗时 {int(span.get('dur_ms') or 0)}ms"]
        for key in ("ttft_ms", "tokens_in", "tokens_out"):
            if attrs.get(key):
                bits.append(f"{key} {attrs[key]}")
        return " · ".join(bits)
    return f"耗时 {int(span.get('dur_ms') or 0)}ms"


@router.delete("/requests")
async def clear_requests(before_days: int = Query(7, ge=0, le=365), user: dict = Depends(admin_user)):
    reject_legacy_danger("admin.requests.clear")
    cutoff = time.time() - before_days * 86400
    await observability.clear_requests(cutoff)
    return {"ok": True, "cutoff": cutoff}


# ------------------------------------------------------------------ 供应商
class ProviderBody(BaseModel):
    name: str
    kind: str = "openai"
    base_url: str
    api_key: str = ""
    models: str = ""
    price_in: float = 0
    price_out: float = 0
    timeout: float = 120
    enabled: bool = True
    note: str = ""


class ProviderPatch(BaseModel):
    name: str | None = None
    kind: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    models: str | None = None
    price_in: float | None = None
    price_out: float | None = None
    timeout: float | None = None
    enabled: bool | None = None
    note: str | None = None


MAX_PROVIDER_MODELS = 64


def split_model_list(text: str) -> list[str]:
    """模型清单的统一切分：英文逗号、中文逗号、顿号、换行都认，去掉空白与重复。"""
    out: list[str] = []
    raw = str(text or "").replace("，", ",").replace("、", ",").replace("\n", ",")
    for part in raw.split(","):
        name = part.strip()
        if name and name not in out:
            out.append(name)
    return out


def clean_model_list(text: str) -> str:
    """规范化但不改模型名：只处理分隔符、空白、重复与超长。"""
    return ",".join(split_model_list(text)[:MAX_PROVIDER_MODELS])


@router.get("/providers")
async def list_providers(user: dict = Depends(admin_user)):
    rows = await fetch_all("SELECT * FROM providers ORDER BY id")
    for r in rows:
        cipher = r.pop("api_key", "")
        r["models"] = clean_model_list(r.get("models"))
        r["models_list"] = split_model_list(r.get("models"))
        try:
            r["api_key_masked"] = _mask(secrets_store.decrypt(cipher))
        except Exception:
            r["api_key_masked"] = "****（无法解密）"
    return {"items": rows}


@router.post("/providers")
async def create_provider(body: ProviderBody, user: dict = Depends(admin_user)):
    exists = await fetch_one("SELECT id FROM providers WHERE name=?", (body.name,))
    if exists:
        raise error(400, "同名供应商已存在", PROVIDER_NAME_TAKEN)
    await execute(
        "INSERT INTO providers(name,kind,base_url,api_key,models,price_in,price_out,timeout,enabled,note,created_at) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (body.name, body.kind, body.base_url.rstrip("/"), secrets_store.encrypt(body.api_key),
         clean_model_list(body.models),
         body.price_in, body.price_out, body.timeout, 1 if body.enabled else 0,
         body.note, time.time()))
    return {"ok": True}


@router.patch("/providers/{pid}")
async def update_provider(pid: int, body: ProviderPatch, request: Request,
                          user: dict = Depends(admin_user)):
    if "enabled" in body.model_dump(exclude_none=True) and not body.enabled:
        require_confirmed_session(request, "admin.provider.disable")
    row = await fetch_one("SELECT * FROM providers WHERE id=?", (pid,))
    if not row:
        raise error(404, "供应商不存在", PROVIDER_NOT_FOUND)
    data = body.model_dump(exclude_none=True)
    if "models" in data:
        data["models"] = clean_model_list(data["models"])
    if "api_key" in data and data["api_key"].startswith("****"):
        data.pop("api_key")
    if "api_key" in data:
        data["api_key"] = secrets_store.encrypt(data["api_key"])
    if "enabled" in data:
        data["enabled"] = 1 if data["enabled"] else 0
    if not data:
        return {"ok": True}
    sets = ", ".join(f"{k}=?" for k in data)
    await execute(f"UPDATE providers SET {sets} WHERE id=?", list(data.values()) + [pid])
    return {"ok": True, "models": data.get("models")}


@router.delete("/providers/{pid}")
async def delete_provider(pid: int, request: Request, user: dict = Depends(admin_user)):
    require_confirmed_session(request, "admin.provider.delete")
    await execute("DELETE FROM providers WHERE id=?", (pid,))
    return {"ok": True}


async def _probe_provider(row: dict) -> dict:
    """探测单个供应商：拿到 /models 就算通，顺便数出可用模型个数。"""
    base = str(row["base_url"] or "").rstrip("/")
    key_plain = secrets_store.decrypt(row["api_key"])
    headers = upstream.auth_header(key_plain)
    t0 = time.monotonic()
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            r = await c.get(f"{base}/models", headers=headers)
        ms = int((time.monotonic() - t0) * 1000)
        data = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        names = [str(m.get("id")) for m in (data.get("data") or []) if isinstance(m, dict) and m.get("id")]
        models = sorted({n for n in names if n})
        return {"ok": r.status_code < 400, "status": r.status_code, "ms": ms,
                "models": models[:200], "models_total": len(models),
                "detail": "" if r.status_code < 400 else r.text[:200]}
    except Exception as e:
        return {"ok": False, "status": 0, "ms": int((time.monotonic() - t0) * 1000),
                "models": [], "models_total": 0, "detail": str(e)[:200]}


@router.get("/providers/health")
async def providers_health(user: dict = Depends(admin_user)):
    """供应商健康面板：并发探测全部启用的供应商，给出汇总。"""
    rows = await fetch_all("SELECT id,name,base_url,models,enabled,api_key FROM providers ORDER BY id")
    active = [r for r in rows if int(r.get("enabled") or 0)]
    probes = await asyncio.gather(*[ _probe_provider(r) for r in active ]) if active else []
    probe_map = {int(r["id"]): p for r, p in zip(active, probes)}
    items = []
    for row in rows:
        declared_list = split_model_list(row.get("models"))
        declared = len(declared_list)
        if int(row.get("enabled") or 0) == 0:
            items.append({"id": row["id"], "name": row["name"], "ok": None,
                          "state": "disabled", "ms": 0, "models": 0, "declared": declared,
                          "declared_models": declared_list, "model_list": [], "stale_models": [],
                          "detail": "已停用，不参与路由"})
            continue
        probe = probe_map.get(int(row["id"])) or {"ok": False, "ms": 0, "status": 0,
                                                  "models": [], "detail": "未探测"}
        live_models = [str(m) for m in (probe.get("models") or [])]
        live_set = set(live_models)
        stale = [m for m in declared_list if m not in live_set] if probe["ok"] else []
        items.append({
            "id": row["id"], "name": row["name"],
            "ok": bool(probe["ok"]),
            "state": "ok" if probe["ok"] else "fail",
            "ms": probe["ms"], "status": probe["status"],
            "models": len(live_models), "declared": declared,
            "declared_models": declared_list, "model_list": live_models[:60],
            "stale_models": stale,
            "detail": probe["detail"][:120],
        })
    live = [x for x in items if x["state"] != "disabled"]
    ok_count = len([x for x in live if x["ok"]])
    stale_count = len([x for x in live if x["stale_models"]])
    avg = int(sum(x["ms"] for x in live) / len(live)) if live else 0
    return {
        "items": items,
        "summary": {"total": len(items), "enabled": len(live), "ok": ok_count,
                    "fail": len(live) - ok_count, "avg_ms": avg, "stale": stale_count},
    }


@router.post("/providers/{pid}/test")
async def test_provider(pid: int, user: dict = Depends(admin_user)):
    row = await fetch_one("SELECT * FROM providers WHERE id=?", (pid,))
    if not row:
        raise error(404, "供应商不存在", PROVIDER_NOT_FOUND)
    return await _probe_provider(row)


# ------------------------------------------------------------------ 云端补强
class AssistBody(BaseModel):
    enabled: bool = True
    provider_id: int = 0
    model: str = Field(default="", max_length=120)
    auto_threshold: int = Field(default=4, ge=0, le=10)
    daily_tokens: int = Field(default=150000, ge=0, le=1_000_000_000)
    allow_attachments: bool = False
    open_to_all: bool = True
    sensitive_words: str = Field(default="", max_length=500)


@router.get("/assist")
async def get_assist(user: dict = Depends(admin_user)):
    cfg = load_config()
    providers = await fetch_all("SELECT * FROM providers ORDER BY id")
    since = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    usage = await fetch_one(
        "SELECT COUNT(*) n, COALESCE(SUM(tokens_in+tokens_out),0) t FROM assist_logs "
        "WHERE created_at>=?", (since,)) or {}
    logs = await fetch_all(
        "SELECT provider,model,reason,tokens_in,tokens_out,latency_ms,status,error,created_at "
        "FROM assist_logs ORDER BY id DESC LIMIT 12")
    target = await assist.target(cfg)
    return {
        "enabled": bool(cfg.get("assist_enabled", True)),
        "provider_id": int(cfg.get("assist_provider_id") or 0),
        "model": str(cfg.get("assist_model") or ""),
        "auto_threshold": int(cfg.get("assist_auto_threshold") or 0),
        "daily_tokens": int(cfg.get("assist_daily_tokens") or 0),
        "allow_attachments": bool(cfg.get("assist_allow_attachments")),
        "open_to_all": bool(cfg.get("assist_open_to_all", True)),
        "sensitive_words": str(cfg.get("assist_sensitive_words") or ""),
        "active": bool(target),
        "active_provider": (target or {}).get("provider") or "",
        "active_model": (target or {}).get("model") or "",
        "providers": [{"id": int(p["id"]), "name": p["name"],
                       "base_url": p["base_url"], "models": p["models"],
                       "enabled": bool(p["enabled"])} for p in providers
                      if not assist._is_local(p["base_url"] or "")],
        "usage": {"requests": int(usage.get("n") or 0), "tokens": int(usage.get("t") or 0)},
        "logs": logs,
    }


@router.put("/assist")
async def put_assist(body: AssistBody, user: dict = Depends(admin_user)):
    if body.provider_id:
        row = await fetch_one("SELECT * FROM providers WHERE id=?", (body.provider_id,))
        if not row:
            raise error(404, "供应商不存在", PROVIDER_NOT_FOUND)
        if not row["enabled"]:
            raise error(400, "供应商已停用，请先启用", PROVIDER_DISABLED)
        models = [m.strip() for m in str(row["models"] or "").split(",") if m.strip()]
        if not body.model and not models:
            raise error(400, "这个供应商还没有模型，请先到供应商页补齐", PROVIDER_NO_MODELS)
    cfg = load_config()
    cfg.update({
        "assist_enabled": bool(body.enabled),
        "assist_provider_id": int(body.provider_id),
        "assist_model": body.model.strip(),
        "assist_auto_threshold": int(body.auto_threshold),
        "assist_daily_tokens": int(body.daily_tokens),
        "assist_allow_attachments": bool(body.allow_attachments),
        "assist_open_to_all": bool(body.open_to_all),
        "assist_sensitive_words": body.sensitive_words.strip(),
    })
    save_config(cfg)
    await audit(user, "assist.update", "cloud_assist",
                f"provider={body.provider_id} model={body.model} daily={body.daily_tokens}")
    target = await assist.target(load_config())
    return {"ok": True, "active": bool(target),
            "active_provider": (target or {}).get("provider") or "",
            "active_model": (target or {}).get("model") or ""}


# ------------------------------------------------------------------ 路由
class RouteBody(BaseModel):
    name: str
    strategy: str = "local_first"
    provider_id: int | None = None
    model_map: str = "{}"
    fallback: str = "[]"
    enabled: bool = True
    note: str = ""


@router.get("/routes")
async def list_routes(user: dict = Depends(admin_user)):
    rows = await fetch_all("SELECT * FROM routes ORDER BY id")
    return {"items": rows}


@router.post("/routes")
async def create_route(body: RouteBody, user: dict = Depends(admin_user)):
    try:
        json.loads(body.model_map); json.loads(body.fallback)
    except Exception:
        raise error(400, "model_map / fallback 必须是合法 JSON", PROVIDER_CONFIG_INVALID)
    await execute(
        "INSERT INTO routes(name,strategy,provider_id,model_map,fallback,enabled,note,created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (body.name, body.strategy, body.provider_id, body.model_map, body.fallback,
         1 if body.enabled else 0, body.note, time.time()))
    return {"ok": True}


@router.delete("/routes/{rid}")
async def delete_route(rid: int, request: Request, user: dict = Depends(admin_user)):
    require_confirmed_session(request, "admin.route.delete")
    await execute("DELETE FROM routes WHERE id=?", (rid,))
    return {"ok": True}


# ------------------------------------------------------------------ 轻量智能路由
class SmartRoutingBody(BaseModel):
    enabled: bool = False


class SmartPreviewBody(BaseModel):
    message: str = Field(min_length=1, max_length=12000)
    vision: bool = False
    output_format: str = Field(default="", max_length=20)


def _smart_log_row(row: dict) -> dict:
    try:
        decision = json.loads(row.get("decision_json") or "{}")
    except Exception:
        decision = {}
    smart = decision.get("smart") or {}
    return {
        "time": float(row.get("created_at") or 0),
        "model": row.get("model") or decision.get("model") or "",
        "provider": row.get("provider") or decision.get("provider") or "",
        "status": row.get("status") or "ok",
        "prompt": (row.get("prompt_rendered") or "").replace("\n", " ")[:80],
        "intent": smart.get("intent_label") or smart.get("intent") or "智能选择",
        "reason": decision.get("reason") or "",
        "signals": smart.get("signals") or [],
        "tags": smart.get("tag_labels") or [],
        "switched": bool(smart.get("switched")),
        "fallback_from": smart.get("fallback_from") or "",
    }


@router.get("/smart-routing")
async def get_smart_routing(user: dict = Depends(admin_user)):
    cfg = load_config()
    items = await smart_routing.candidates(cfg)
    public = smart_routing.public_state(items)
    since = time.time() - 7 * 86400
    rows = await fetch_all(
        "SELECT created_at,model,provider,status,prompt_rendered,decision_json FROM requests "
        "WHERE created_at>=? AND (decision_json LIKE ? OR decision_json LIKE ?) "
        "ORDER BY id DESC LIMIT 12",
        (since, '%"strategy": "smart"%', '%"strategy":"smart"%'))
    return {
        "enabled": bool(cfg.get("smart_routing_enabled", False)),
        "candidates": public,
        "stats": {
            "total": len(public),
            "local": sum(1 for c in public if c.get("tags", {}).get("local")),
            "cloud": sum(1 for c in public if not c.get("tags", {}).get("local")),
            "vision": sum(1 for c in public if c.get("tags", {}).get("vision")),
            "code": sum(1 for c in public if c.get("tags", {}).get("code")),
        },
        "recent": [_smart_log_row(r) for r in rows],
    }


@router.put("/smart-routing")
async def put_smart_routing(body: SmartRoutingBody, user: dict = Depends(admin_user)):
    cfg = load_config()
    cfg["smart_routing_enabled"] = bool(body.enabled)
    save_config(cfg)
    await audit(user, "smart_routing.update", "smart_routing",
                f"enabled={bool(body.enabled)}")
    return {"ok": True, "enabled": bool(body.enabled)}


@router.post("/smart-routing/preview")
async def preview_smart_routing(body: SmartPreviewBody, user: dict = Depends(admin_user)):
    return await smart_routing.preview(
        body.message, has_image=bool(body.vision),
        output_format=body.output_format.strip(), user=user)


# ------------------------------------------------------------------ 缓存 / 实验（占位，M4 用）
@router.get("/cache/stats")
async def cache_stats(user: dict = Depends(admin_user)):
    row = await fetch_one("SELECT COUNT(*) c, SUM(hits) h FROM cache_entries") or {}
    return {"entries": row.get("c", 0), "hits": row.get("h", 0)}


# ------------------------------------------------------------------ 审计日志
@router.get("/audit")
async def audit_logs(
    q: str = "",
    action: str = "",
    status: str = "",
    days: int = Query(0, ge=0, le=365),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    user: dict = Depends(admin_user),
):
    """管理员操作日志：谁在什么时候改了什么，失败也留痕。"""
    rows, total = await observability.audit_page(q, action, status, days, limit, offset)
    return {"items": rows, "total": total, "limit": limit, "offset": offset}


# ------------------------------------------------------------------ 自定义技能
SKILL_ICONS = {"spark", "list", "translate", "edit", "code", "file", "plan"}


class SkillBody(BaseModel):
    name: str = Field(min_length=1, max_length=20)
    hint: str = Field(default="", max_length=40)
    icon: str = "spark"
    prompt: str = Field(min_length=1, max_length=3000)
    enabled: bool = True
    sort: int = 0


class SkillPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=20)
    hint: str | None = Field(default=None, max_length=40)
    icon: str | None = None
    prompt: str | None = Field(default=None, min_length=1, max_length=3000)
    enabled: bool | None = None
    sort: int | None = None


def _check_skill_name(name: str) -> str:
    value = " ".join(name.split())
    if not value:
        raise error(400, "技能名称不能为空", SKILL_NAME_REQUIRED)
    if value in {s["name"] for s in skills.SKILLS}:
        raise error(400, "技能名称和内置技能重复", SKILL_BUILTIN_DUP)
    return value


def _check_icon(icon: str) -> str:
    if icon not in SKILL_ICONS:
        raise error(400, "图标不在可选范围内", SKILL_ICON_INVALID)
    return icon


@router.get("/skills")
async def list_skills(user: dict = Depends(admin_user)):
    return {"items": skills.admin_list(), "icons": sorted(SKILL_ICONS)}


@router.post("/skills")
async def create_skill(body: SkillBody, user: dict = Depends(admin_user)):
    name = _check_skill_name(body.name)
    if await fetch_one("SELECT id FROM custom_skills WHERE name=?", (name,)):
        raise error(400, "同名技能已存在", SKILL_NAME_TAKEN)
    now = time.time()
    sid = await execute(
        "INSERT INTO custom_skills(name,hint,icon,prompt,enabled,sort,created_at,updated_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (name, body.hint.strip(), _check_icon(body.icon), body.prompt.strip(),
         1 if body.enabled else 0, body.sort, now, now))
    skills.reload_custom()
    await audit(user, "skill.create", name, f"id={sid}")
    return {"ok": True, "id": sid}


@router.patch("/skills/{sid}")
async def patch_skill(sid: int, body: SkillPatch, user: dict = Depends(admin_user)):
    row = await fetch_one("SELECT * FROM custom_skills WHERE id=?", (sid,))
    if not row:
        raise error(404, "自定义技能不存在", SKILL_NOT_FOUND)
    data: dict[str, Any] = {}
    if body.name is not None:
        name = _check_skill_name(body.name)
        if await fetch_one("SELECT id FROM custom_skills WHERE name=? AND id<>?", (name, sid)):
            raise error(400, "同名技能已存在", SKILL_NAME_TAKEN)
        data["name"] = name
    if body.hint is not None:
        data["hint"] = body.hint.strip()
    if body.icon is not None:
        data["icon"] = _check_icon(body.icon)
    if body.prompt is not None:
        data["prompt"] = body.prompt.strip()
    if body.enabled is not None:
        data["enabled"] = 1 if body.enabled else 0
    if body.sort is not None:
        data["sort"] = body.sort
    if not data:
        return {"ok": True}
    data["updated_at"] = time.time()
    sets = ", ".join(f"{k}=?" for k in data)
    await execute(f"UPDATE custom_skills SET {sets} WHERE id=?", list(data.values()) + [sid])
    skills.reload_custom()
    await audit(user, "skill.update", row["name"], str(data)[:200])
    return {"ok": True}


@router.delete("/skills/{sid}")
async def delete_skill(sid: int, request: Request, user: dict = Depends(admin_user)):
    reject_legacy_danger("admin.skill.delete")
    row = await fetch_one("SELECT name FROM custom_skills WHERE id=?", (sid,))
    if not row:
        raise error(404, "自定义技能不存在", SKILL_NOT_FOUND)
    await execute("DELETE FROM custom_skills WHERE id=?", (sid,))
    skills.reload_custom()
    await audit(user, "skill.delete", row["name"], f"id={sid}")
    return {"ok": True}


@router.get("/org")
async def get_org(user: dict = Depends(admin_user)):
    cfg = load_config()
    data = branding.public()
    for key in ("org_domain", "org_industry", "org_size",
                "org_contact_name", "org_contact_email"):
        data[key] = cfg.get(key) or ""
    data["brand_logo_name"] = Path(str(cfg.get("brand_logo") or "")).name
    data["brand_copyright"] = cfg.get("brand_copyright") or ""
    return data


@router.put("/org")
async def put_org(body: OrgBody, user: dict = Depends(admin_user)):
    fields = body.model_dump(exclude_unset=True)
    if fields.get("org_contact_email") and "@" not in str(fields["org_contact_email"]):
        raise error(400, "联系人邮箱格式不正确", CONTACT_EMAIL_INVALID)
    cfg = load_config()
    for k, v in fields.items():
        if isinstance(v, str):
            v = v.strip()
        cfg[k] = v
    cfg["org_name"] = str(cfg["org_name"]).strip() or "本地 AI 工作台"
    cfg["org_short_name"] = str(cfg["org_short_name"]).strip() or cfg["org_name"]
    cfg["watermark_text"] = str(cfg["watermark_text"]).strip() or "{user} · {org} · 内部资料"
    cfg["brand_primary"] = branding.normalize_color(cfg.get("brand_primary"))
    cfg["brand_icp_url"] = branding.safe_link(
        cfg.get("brand_icp_url"), "https://beian.miit.gov.cn/")
    cfg["brand_police_url"] = branding.safe_link(
        cfg.get("brand_police_url"), "https://beian.mps.gov.cn/#/query/webSearch")
    save_config(cfg)
    await audit(user, "org.update", cfg["org_name"],
                f"icp={bool(cfg.get('brand_icp'))} watermark={bool(cfg['watermark_enabled'])}")
    return {"ok": True, "branding": branding.public()}


@router.post("/org/logo")
async def upload_org_logo(file: UploadFile = File(...), user: dict = Depends(admin_user)):
    raw = await file.read()
    try:
        result = branding.save_logo(raw)
    except ValueError as e:
        raise error(400, str(e), BRANDING_LOGO_INVALID)
    await audit(user, "org.logo", file.filename or "logo", f"size={len(raw)}")
    return {"ok": True, **result}


@router.delete("/org/logo")
async def delete_org_logo(user: dict = Depends(admin_user)):
    reject_legacy_danger("admin.org_logo.delete")
    branding.remove_logo()
    await audit(user, "org.logo.delete", "Logo", "恢复默认图标")
    return {"ok": True}


# ------------------------------------------------------------------ 内容安全
class ModerationBody(BaseModel):
    enabled: bool = False
    input_action: str = "block"
    output_action: str = "replace"
    replace_with: str = Field(default="***", max_length=20)
    min_chars: int = Field(default=1, ge=1, le=20)


class WordBody(BaseModel):
    word: str = Field(min_length=1, max_length=80)
    category: str = Field(default="", max_length=40)
    note: str = Field(default="", max_length=200)
    enabled: bool = True


class WordPatch(BaseModel):
    word: str | None = Field(default=None, min_length=1, max_length=80)
    category: str | None = Field(default=None, max_length=40)
    note: str | None = Field(default=None, max_length=200)
    enabled: bool | None = None


class WordBulkBody(BaseModel):
    text: str = Field(min_length=1, max_length=60000)
    category: str = Field(default="", max_length=40)
    enabled: bool = True


def _word(value: str) -> str:
    word = " ".join((value or "").split())
    if not word:
        raise error(400, "敏感词不能为空", SENSITIVE_WORD_REQUIRED)
    if len(word) > 80:
        raise error(400, "单个敏感词不能超过 80 字", SENSITIVE_WORD_TOO_LONG)
    return word


@router.get("/moderation")
async def get_moderation(
    word_q: str = "",
    direction: str = "",
    hit_limit: int = Query(100, ge=1, le=500),
    user: dict = Depends(admin_user),
):
    cfg = moderation.settings()
    stats = await fetch_one(
        "SELECT COUNT(*) total, SUM(enabled) enabled FROM sensitive_words") or {}
    today = await fetch_one(
        "SELECT COUNT(*) c FROM moderation_hits WHERE created_at>=?",
        (time.time() - 86400,)) or {}
    where = ""
    args: list[Any] = []
    if word_q:
        where = " WHERE word LIKE ? OR category LIKE ? OR note LIKE ?"
        like = f"%{word_q}%"
        args = [like, like, like]
    words = await fetch_all(
        f"SELECT id,word,category,enabled,note,created_at FROM sensitive_words{where} "
        "ORDER BY enabled DESC, category, LENGTH(word), id LIMIT 2000", tuple(args))
    hit_where = " WHERE direction=?" if direction in ("input", "output") else ""
    hit_args: list[Any] = [direction] if hit_where else []
    hits = await fetch_all(
        f"SELECT id,user_id,username,direction,action,words,snippet,model,conversation_id,"
        f"created_at FROM moderation_hits{hit_where} ORDER BY id DESC LIMIT ?",
        tuple(hit_args) + (hit_limit,))
    for h in hits:
        try:
            h["words"] = json.loads(h.get("words") or "[]")
        except Exception:
            h["words"] = []
    return {
        "settings": cfg,
        "stats": {"words": int(stats.get("total") or 0),
                  "enabled_words": int(stats.get("enabled") or 0),
                  "hits_24h": int(today.get("c") or 0)},
        "words": words,
        "hits": hits,
    }


@router.put("/moderation")
async def put_moderation(body: ModerationBody, user: dict = Depends(admin_user)):
    input_action = moderation.normalize_action(body.input_action, "")
    output_action = moderation.normalize_action(body.output_action, "")
    if not input_action or not output_action:
        raise error(400, "动作只能是 block、replace 或 warn", SENSITIVE_ACTION_INVALID)
    cfg = load_config()
    cfg.update({
        "moderation_enabled": bool(body.enabled),
        "moderation_input_action": input_action,
        "moderation_output_action": output_action,
        "moderation_replace": body.replace_with.strip() or "***",
        "moderation_min_chars": max(1, min(int(body.min_chars), 20)),
    })
    save_config(cfg)
    moderation.invalidate()
    await audit(user, "moderation.update", "",
                f"enabled={cfg['moderation_enabled']} in={input_action} out={output_action}")
    return {"ok": True, "settings": moderation.settings()}


@router.post("/moderation/words")
async def add_moderation_word(body: WordBody, user: dict = Depends(admin_user)):
    word = _word(body.word)
    exists = await fetch_one("SELECT id FROM sensitive_words WHERE LOWER(word)=LOWER(?)", (word,))
    if exists:
        raise error(400, "这个敏感词已经在词库里", SENSITIVE_WORD_DUP)
    await execute(
        "INSERT INTO sensitive_words(word,category,enabled,note,created_at) VALUES(?,?,?,?,?)",
        (word, body.category.strip(), 1 if body.enabled else 0, body.note.strip(), time.time()))
    moderation.invalidate()
    await audit(user, "moderation.word.add", word, body.category)
    return {"ok": True}


@router.post("/moderation/words/bulk")
async def bulk_moderation_words(body: WordBulkBody, user: dict = Depends(admin_user)):
    raw = body.text.replace("；", "\n").replace(";", "\n").replace("，", "\n").replace(",", "\n")
    candidates = [_word(x) for x in raw.splitlines() if x.strip()]
    created, skipped, errors = 0, 0, []
    for word in dict.fromkeys(candidates):
        try:
            if await fetch_one("SELECT id FROM sensitive_words WHERE LOWER(word)=LOWER(?)", (word,)):
                skipped += 1
                continue
            await execute(
                "INSERT INTO sensitive_words(word,category,enabled,note,created_at) VALUES(?,?,?,?,?)",
                (word, body.category.strip(), 1 if body.enabled else 0, "", time.time()))
            created += 1
        except Exception as exc:
            errors.append({"word": word, "error": str(exc)[:120]})
    moderation.invalidate()
    await audit(user, "moderation.word.bulk", body.category,
                f"created={created} skipped={skipped} errors={len(errors)}")
    return {"created": created, "skipped": skipped, "errors": errors}


@router.patch("/moderation/words/{wid}")
async def patch_moderation_word(wid: int, body: WordPatch, user: dict = Depends(admin_user)):
    row = await fetch_one("SELECT * FROM sensitive_words WHERE id=?", (wid,))
    if not row:
        raise error(404, "敏感词不存在", SENSITIVE_WORD_NOT_FOUND)
    values: dict[str, Any] = {}
    if body.word is not None:
        word = _word(body.word)
        dup = await fetch_one(
            "SELECT id FROM sensitive_words WHERE LOWER(word)=LOWER(?) AND id<>?", (word, wid))
        if dup:
            raise error(400, "这个敏感词已经在词库里", SENSITIVE_WORD_DUP)
        values["word"] = word
    if body.category is not None:
        values["category"] = body.category.strip()
    if body.note is not None:
        values["note"] = body.note.strip()
    if body.enabled is not None:
        values["enabled"] = 1 if body.enabled else 0
    if values:
        sets = ",".join(f"{k}=?" for k in values)
        await execute(f"UPDATE sensitive_words SET {sets} WHERE id=?", tuple(values.values()) + (wid,))
    moderation.invalidate()
    await audit(user, "moderation.word.update", values.get("word", row["word"]))
    return {"ok": True}


@router.delete("/moderation/words/{wid}")
async def delete_moderation_word(wid: int, request: Request, user: dict = Depends(admin_user)):
    reject_legacy_danger("admin.moderation.word.delete")
    row = await fetch_one("SELECT word FROM sensitive_words WHERE id=?", (wid,))
    if not row:
        raise error(404, "敏感词不存在", SENSITIVE_WORD_NOT_FOUND)
    await execute("DELETE FROM sensitive_words WHERE id=?", (wid,))
    moderation.invalidate()
    await audit(user, "moderation.word.delete", row["word"])
    return {"ok": True}


@router.delete("/moderation/hits")
async def clear_moderation_hits(request: Request, user: dict = Depends(admin_user)):
    reject_legacy_danger("admin.moderation.hits.clear")
    row = await fetch_one("SELECT COUNT(*) c FROM moderation_hits") or {}
    await execute("DELETE FROM moderation_hits")
    await audit(user, "moderation.hits.clear", "", f"deleted={row.get('c', 0)}")
    return {"ok": True, "deleted": int(row.get("c") or 0)}


# ------------------------------------------------------------------ 预设助手
class PresetPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=20)
    note: str | None = Field(default=None, max_length=60)
    prompt: str | None = Field(default=None, max_length=2000)
    use_kb: bool | None = None
    min_b: float | None = Field(default=None, ge=0, le=100)
    enabled: bool | None = None
    sort: int | None = Field(default=None, ge=0, le=999)


@router.get("/presets")
async def list_presets_admin(user: dict = Depends(admin_user)):
    return {"items": await presets.list_admin()}


@router.patch("/presets/{slug}")
async def patch_preset(slug: str, body: PresetPatch, user: dict = Depends(admin_user)):
    patch: dict[str, Any] = {}
    if body.name is not None:
        patch["name"] = body.name.strip()
    if body.note is not None:
        patch["note"] = body.note.strip()
    if body.prompt is not None:
        prompt = body.prompt.strip()
        if not prompt:
            raise error(400, "提示词不能留空", PROMPT_REQUIRED)
        patch["prompt"] = prompt
    if body.use_kb is not None:
        patch["use_kb"] = 1 if body.use_kb else 0
    if body.min_b is not None:
        patch["min_b"] = float(body.min_b)
    if body.enabled is not None:
        patch["enabled"] = 1 if body.enabled else 0
    if body.sort is not None:
        patch["sort"] = int(body.sort)
    row = await presets.update(slug, patch)
    if not row:
        raise error(404, "助手不存在", ASSISTANT_NOT_FOUND)
    await audit(user, "preset.update", slug, "fields=" + ",".join(patch) if patch else "")
    return {"ok": True, "item": row}


# ------------------------------------------------------------------ 自定义 HTTP 工具
class ToolBody(BaseModel):
    name: str = Field(min_length=1, max_length=32)
    title: str = Field(default="", max_length=40)
    description: str = Field(default="", max_length=400)
    method: str = Field(default="POST", max_length=8)
    url: str = Field(min_length=1, max_length=600)
    headers: str = Field(default="{}", max_length=2000)
    params_schema: str = Field(default='{"type":"object","properties":{}}', max_length=4000)
    body_template: str = Field(default="", max_length=6000)
    timeout: float = Field(default=20, ge=1, le=120)
    allow_hosts: str = Field(default="", max_length=400)
    roles: str = Field(default="", max_length=40)
    enabled: bool = True
    sort: int = Field(default=0, ge=0, le=999)


class ToolPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=32)
    title: str | None = Field(default=None, max_length=40)
    description: str | None = Field(default=None, max_length=400)
    method: str | None = Field(default=None, max_length=8)
    url: str | None = Field(default=None, max_length=600)
    headers: str | None = Field(default=None, max_length=2000)
    params_schema: str | None = Field(default=None, max_length=4000)
    body_template: str | None = Field(default=None, max_length=6000)
    timeout: float | None = Field(default=None, ge=1, le=120)
    allow_hosts: str | None = Field(default=None, max_length=400)
    roles: str | None = Field(default=None, max_length=40)
    enabled: bool | None = None
    sort: int | None = Field(default=None, ge=0, le=999)


class ToolTest(BaseModel):
    spec: dict[str, Any]
    args: dict[str, Any] = Field(default_factory=dict)


@router.get("/tools")
async def list_tools_admin(user: dict = Depends(admin_user)):
    return {"items": await custom_tools.list_rows()}


@router.get("/tools/templates")
async def tool_templates(user: dict = Depends(admin_user)):
    """内置模板：控制台「从模板填入」用，不改库里的任何工具。"""
    return {"items": custom_tools.builtin_rows()}


@router.get("/tools/calls")
async def tool_calls(limit: int = 30, user: dict = Depends(admin_user)):
    """最近的工具调用：来自对话请求的 tool span，带上账号、模型与成败。"""
    limit = max(1, min(200, int(limit or 30)))
    rows = await fetch_all(
        "SELECT s.id, s.name, s.dur_ms, s.attrs_json, s.created_at, r.model, r.user_id, "
        "(SELECT username FROM users u WHERE u.id=r.user_id) username, "
        "(SELECT title FROM conversations c WHERE c.id=r.conversation_id) conversation "
        "FROM spans s JOIN requests r ON r.id=s.request_id "
        "WHERE s.kind='tool' ORDER BY s.id DESC LIMIT ?", (limit,))
    items: list[dict[str, Any]] = []
    for row in rows or []:
        try:
            attrs = json.loads(row.get("attrs_json") or "{}")
        except Exception:
            attrs = {}
        if not isinstance(attrs, dict):
            attrs = {}
        items.append({
            "id": row["id"],
            "name": row["name"] or "",
            "status": str(attrs.get("status") or "ok"),
            "summary": str(attrs.get("summary") or "")[:220],
            "error": str(attrs.get("error") or "")[:200],
            "arguments": attrs.get("arguments") or {},
            "dur_ms": int(row["dur_ms"] or 0),
            "model": row["model"] or "",
            "username": row["username"] or "",
            "conversation": row["conversation"] or "",
            "created_at": float(row["created_at"] or 0),
        })
    return {"items": items}


@router.post("/tools")
async def create_tool(body: ToolBody, user: dict = Depends(admin_user)):
    try:
        row = await custom_tools.save_new(body.model_dump())
    except ValueError as exc:
        raise error(400, str(exc), TOOL_CONFIG_INVALID)
    await audit(user, "tool.create", body.name, f"url={body.url}")
    return {"ok": True, "item": row}


@router.patch("/tools/{tid}")
async def patch_tool(tid: int, body: ToolPatch, user: dict = Depends(admin_user)):
    patch = {k: v for k, v in body.model_dump().items() if v is not None}
    if "enabled" in patch:
        patch["enabled"] = 1 if patch["enabled"] else 0
    try:
        row = await custom_tools.update(tid, patch)
    except ValueError as exc:
        raise error(400, str(exc), TOOL_CONFIG_INVALID)
    if not row:
        raise error(404, "工具不存在", TOOL_NOT_FOUND)
    await audit(user, "tool.update", row["name"], "fields=" + ",".join(patch))
    return {"ok": True, "item": row}


@router.delete("/tools/{tid}")
async def delete_tool(tid: int, request: Request, user: dict = Depends(admin_user)):
    reject_legacy_danger("admin.tool.delete")
    row = await custom_tools.get_row(tid)
    if not row:
        raise error(404, "工具不存在", TOOL_NOT_FOUND)
    await custom_tools.remove(tid)
    await audit(user, "tool.delete", row["name"])
    return {"ok": True}


@router.post("/tools/test")
async def test_tool(body: ToolTest, user: dict = Depends(admin_user)):
    """试跑：用页面上的配置真发一次请求，不落库。"""
    return await custom_tools.test_run(body.spec, body.args)


# ------------------------------------------------------------------ MCP
class McpBody(BaseModel):
    name: str = Field(default="", max_length=40)
    transport: str = Field(default="stdio", max_length=10)
    command: str = Field(default="", max_length=300)
    args: str = Field(default="[]", max_length=2000)
    url: str = Field(default="", max_length=600)
    headers: str = Field(default="{}", max_length=2000)
    timeout: int = Field(default=30, ge=5, le=120)
    roles: str = Field(default="", max_length=40)
    enabled: bool = False


class McpPatch(BaseModel):
    name: str | None = Field(default=None, max_length=40)
    transport: str | None = Field(default=None, max_length=10)
    command: str | None = Field(default=None, max_length=300)
    args: str | None = Field(default=None, max_length=2000)
    url: str | None = Field(default=None, max_length=600)
    headers: str | None = Field(default=None, max_length=2000)
    timeout: int | None = Field(default=None, ge=5, le=120)
    roles: str | None = Field(default=None, max_length=40)
    enabled: bool | None = None


class McpCall(BaseModel):
    tool: str = Field(min_length=1, max_length=80)
    arguments: dict[str, Any] = Field(default_factory=dict)


@router.get("/mcp")
async def list_mcp(user: dict = Depends(admin_user)):
    return {"items": await mcp_store.list_rows()}


@router.post("/mcp")
async def create_mcp(body: McpBody, user: dict = Depends(admin_user)):
    try:
        row = await mcp_store.save_new(body.model_dump())
    except ValueError as exc:
        raise error(400, str(exc), MCP_CONFIG_INVALID)
    await audit(user, "mcp.create", row["name"], f"{row['transport']} enabled={row['enabled']}")
    return {"ok": True, "item": row}


@router.patch("/mcp/{sid}")
async def patch_mcp(sid: int, body: McpPatch, user: dict = Depends(admin_user)):
    patch = {k: v for k, v in body.model_dump().items() if v is not None}
    try:
        row = await mcp_store.update(sid, patch)
    except ValueError as exc:
        raise error(400, str(exc), MCP_CONFIG_INVALID)
    if not row:
        raise error(404, "MCP 服务器不存在", MCP_SERVER_NOT_FOUND)
    await audit(user, "mcp.update", row["name"], "fields=" + ",".join(patch))
    return {"ok": True, "item": row}


@router.delete("/mcp/{sid}")
async def delete_mcp(sid: int, request: Request, user: dict = Depends(admin_user)):
    reject_legacy_danger("admin.mcp.delete")
    row = await mcp_store.get_row(sid)
    if not row:
        raise error(404, "MCP 服务器不存在", MCP_SERVER_NOT_FOUND)
    await mcp_store.remove(sid)
    await audit(user, "mcp.delete", row["name"])
    return {"ok": True}


@router.post("/mcp/{sid}/probe")
async def probe_mcp(sid: int, user: dict = Depends(admin_user)):
    row = await mcp_store.get_row(sid)
    if not row:
        raise error(404, "MCP 服务器不存在", MCP_SERVER_NOT_FOUND)
    started = time.monotonic()
    try:
        tools = await mcp_client.probe(row)
    except Exception as exc:
        await audit(user, "mcp.probe", row["name"], f"error={str(exc)[:120]}")
        raise error(400, f"连接失败：{str(exc)[:240]}", MCP_CONNECT_FAILED)
    dur = int((time.monotonic() - started) * 1000)
    await audit(user, "mcp.probe", row["name"], f"tools={len(tools)} dur={dur}ms")
    return {"ok": True, "tools": tools, "dur_ms": dur}


class McpGate(BaseModel):
    enabled: bool


class McpToolReview(BaseModel):
    status: str = Field(default="approved", max_length=10)
    note: str = Field(default="", max_length=200)


@router.get("/mcp/{sid}/tools")
async def list_mcp_tools(sid: int, refresh: bool = False,
                         user: dict = Depends(admin_user)):
    """工具清单：refresh=true 时先连一次服务器把新工具登记进来。"""
    row = await mcp_store.get_row(sid)
    if not row:
        raise error(404, "MCP 服务器不存在", MCP_SERVER_NOT_FOUND)
    synced = 0
    err = ""
    if refresh:
        try:
            tools = await mcp_client.probe(row)
            synced = await mcp_tools.sync(int(sid), tools)
        except Exception as exc:  # noqa: BLE001
            err = str(exc)[:240]
    return {"gate": bool(row.get("tool_gate")), "tools": await mcp_tools.list_for(int(sid)),
            "synced": synced, "error": err,
            "statuses": list(mcp_tools.STATUSES)}


@router.post("/mcp/{sid}/gate")
async def set_mcp_gate(sid: int, body: McpGate, user: dict = Depends(admin_user)):
    """开逐工具审批：把当前已知工具一次性确认当基线，之后新工具必须单独批。"""
    row = await mcp_store.get_row(sid)
    if not row:
        raise error(404, "MCP 服务器不存在", MCP_SERVER_NOT_FOUND)
    if body.enabled:
        try:
            tools = await mcp_client.probe(row)
            await mcp_tools.sync(int(sid), tools, baseline=True)
        except Exception:  # 连不上也允许先开，已有登记照样当基线
            pass
        approved = await mcp_tools.gate_on(int(sid))
    else:
        await mcp_tools.gate_off(int(sid))
        approved = 0
    await audit(user, "mcp.gate", row["name"], f"enabled={body.enabled} approved={approved}")
    fresh = await mcp_store.get_row(sid)
    return {"ok": True, "gate": bool((fresh or {}).get("tool_gate")), "approved": approved}


@router.post("/mcp/{sid}/tools/approve-all")
async def approve_all_mcp_tools(sid: int, user: dict = Depends(admin_user)):
    row = await mcp_store.get_row(sid)
    if not row:
        raise error(404, "MCP 服务器不存在", MCP_SERVER_NOT_FOUND)
    done = await mcp_tools.approve_all(int(sid))
    await audit(user, "mcp.tool.approve_all", row["name"], f"approved={done}")
    return {"ok": True, "approved": done}


@router.post("/mcp/{sid}/tools/{tool}/review")
async def review_mcp_tool(sid: int, tool: str, body: McpToolReview,
                          user: dict = Depends(admin_user)):
    row = await mcp_store.get_row(sid)
    if not row:
        raise error(404, "MCP 服务器不存在", MCP_SERVER_NOT_FOUND)
    try:
        await mcp_tools.set_status(int(sid), tool, body.status, body.note)
    except KeyError as exc:
        raise error(404, "这个工具还没登记，先刷新工具清单", MCP_SERVER_NOT_FOUND) from exc
    except ValueError as exc:
        raise error(400, str(exc), MCP_CONFIG_INVALID) from exc
    await audit(user, f"mcp.tool.{body.status}", f"{row['name']}/{tool}", body.note)
    return {"ok": True, "tool": tool, "status": body.status}


@router.post("/mcp/{sid}/call")
async def call_mcp(sid: int, body: McpCall, user: dict = Depends(admin_user)):
    row = await mcp_store.get_row(sid)
    if not row:
        raise error(404, "MCP 服务器不存在", MCP_SERVER_NOT_FOUND)
    result = await mcp_client.call_tool(row, body.tool, body.arguments)
    await audit(user, "mcp.call", f"{row['name']}/{body.tool}",
                f"ok={result.get('ok')} dur={result.get('dur_ms')}ms")
    return result


# ------------------------------------------------------------------ 生图接口
class ImageConfig(BaseModel):
    provider: str | None = Field(default=None, max_length=20)
    base_url: str | None = Field(default=None, max_length=600)
    model: str | None = Field(default=None, max_length=120)
    api_key: str | None = Field(default=None, max_length=200)
    api_key_clear: bool | None = None
    size: str | None = Field(default=None, max_length=20)
    steps: int | None = Field(default=None, ge=1, le=150)
    negative: str | None = Field(default=None, max_length=800)
    ckpt: str | None = Field(default=None, max_length=200)
    workflow: str | None = Field(default=None, max_length=20000)
    tool: str | None = Field(default=None, max_length=32)
    timeout: int | None = Field(default=None, ge=10, le=300)
    services: list[dict[str, Any]] | None = None
    mode: str | None = Field(default=None, max_length=10)
    fixed_id: str | None = Field(default=None, max_length=32)


class ImageRun(BaseModel):
    prompt: str = Field(min_length=1, max_length=1200)
    negative: str = Field(default="", max_length=800)
    size: str = Field(default="", max_length=20)
    provider: str = Field(default="", max_length=20)
    base_url: str = Field(default="", max_length=600)
    model: str = Field(default="", max_length=120)
    api_key: str = Field(default="", max_length=200)
    steps: int = Field(default=0, ge=0, le=150)
    ckpt: str = Field(default="", max_length=200)
    workflow: str = Field(default="", max_length=20000)
    tool: str = Field(default="", max_length=32)
    service_id: str = Field(default="", max_length=32)
    timeout: int = Field(default=0, ge=0, le=300)


class ImageProbe(BaseModel):
    provider: str = Field(default="", max_length=20)
    base_url: str = Field(default="", max_length=600)
    api_key: str = Field(default="", max_length=200)
    tool: str = Field(default="", max_length=32)
    service_id: str = Field(default="", max_length=32)
    timeout: int = Field(default=0, ge=0, le=60)


@router.get("/image/config")
async def get_image_config(user: dict = Depends(admin_user)):
    """控制台生图面板：Key 只回尾四位，附四张服务卡片。"""
    return {"config": image_gen.public(load_config()),
            "providers": [{"id": p, "label": image_gen.PROVIDER_LABEL[p]} for p in image_gen.PROVIDERS]}


@router.post("/image/config")
async def set_image_config(body: ImageConfig, request: Request, user: dict = Depends(admin_user)):
    patch = {k: v for k, v in body.model_dump().items() if v is not None}
    if isinstance(patch.get("services"), list):
        existing = {str(s.get("id")) for s in image_gen.services()}
        sent = {str(s.get("id") or "") for s in patch["services"] if isinstance(s, dict)}
        if existing - sent:
            reject_legacy_danger("admin.tool_service.delete")
    try:
        cfg = image_gen.save(patch)
    except ValueError as exc:
        raise error(400, str(exc), IMAGE_CONFIG_INVALID)
    await audit(user, "image.config", cfg["provider"],
                f"{cfg['base_url']} model={cfg['model']} size={cfg['size']}")
    return {"ok": True, "config": image_gen.public(cfg)}


@router.post("/image/probe")
async def probe_image(body: ImageProbe, user: dict = Depends(admin_user)):
    """只探活、不出图，不烧额度。"""
    key = body.api_key
    if not key and body.service_id:
        row = next((s for s in image_gen.services() if s["id"] == body.service_id), None)
        key = (row or {}).get("api_key") or ""
    result = await image_gen.probe(body.provider, base_url=body.base_url,
                                   api_key=key, tool=body.tool,
                                   timeout=body.timeout or 20)
    await audit(user, "image.probe", body.provider or "",
                f"ok={result.get('ok')} status={result.get('status')}")
    return result


@router.post("/image/generate")
async def run_image(body: ImageRun, user: dict = Depends(admin_user)):
    """控制台试跑：把当前配置真发一次生图请求，图片落本机后再返回地址。"""
    result = await image_gen.generate(
        body.prompt, negative=body.negative, size=body.size, provider=body.provider,
        base_url=body.base_url, model=body.model, steps=body.steps, ckpt=body.ckpt,
        api_key=body.api_key, workflow=body.workflow, tool=body.tool,
        service_id=body.service_id, timeout=body.timeout)
    await audit(user, "image.generate", result.get("provider") or "",
                f"ok={result.get('ok')} images={len(result.get('images') or [])} "
                f"dur={result.get('dur_ms')}ms")
    return result
