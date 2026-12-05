"""性能预算测量：对工作台进程树做 5 分钟 CPU / 内存采样，输出 JSON 与一行摘要。

用法：
    python scripts/perf_budget.py --scenario idle --seconds 300
    python scripts/perf_budget.py --scenario monitor --seconds 300 --out reports/perf-monitor.json

口径：
- CPU（单核）= 进程树 CPU 时间增量 / 墙钟时间，100% 表示占满一个逻辑核；
- CPU（整机）= 单核值 / 逻辑核数，对应任务管理器里看到的百分比；
- 内存 = Private Working Set（Windows）/ RSS（其它平台），同时给 rss 便于对照。
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import psutil  # noqa: E402


def find_server(port: int) -> list[psutil.Process]:
    """按监听端口找控制服务，再把它自己、父进程与子进程一起算进来。"""
    roots = []
    for conn in psutil.net_connections(kind="tcp"):
        if conn.laddr and conn.laddr.port == port and conn.status == psutil.CONN_LISTEN and conn.pid:
            try:
                roots.append(psutil.Process(conn.pid))
            except psutil.Error:
                pass
    if not roots:
        raise SystemExit(f"没有进程在监听 {port}")
    tree: dict[int, psutil.Process] = {}
    for root in roots:
        try:
            tree[root.pid] = root
            parent = root.parent()
            if parent and "python" in parent.name().lower():
                tree[parent.pid] = parent
            for child in root.children(recursive=True):
                tree[child.pid] = child
        except psutil.Error:
            pass
    # 推理引擎、控制台宿主与 conhost 不算「控制服务」：预算是给工作台自己的
    skip = ("ollama", "llama-server", "llama-cli", "conhost", "cmd", "powershell", "pwsh")
    out = []
    for proc in tree.values():
        name = proc.name().lower()
        if any(tag in name for tag in skip):
            continue
        out.append(proc)
    return out


def snapshot(procs: list[psutil.Process]) -> tuple[float, float, float]:
    cpu = 0.0
    rss = 0.0
    private = 0.0
    for p in procs:
        try:
            t = p.cpu_times()
            cpu += t.user + t.system
            m = p.memory_info()
            rss += m.rss
            private += getattr(m, "private", 0) or 0
        except psutil.Error:
            continue
    return cpu, rss, private


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", default="idle")
    ap.add_argument("--seconds", type=int, default=300)
    ap.add_argument("--port", type=int, default=9100)
    ap.add_argument("--interval", type=float, default=1.0)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    procs = find_server(args.port)
    names = ", ".join(f"{p.pid}:{p.name()}" for p in procs)
    threads = psutil.cpu_count() or 1
    print(f"[perf] scenario={args.scenario} 采样 {args.seconds}s，进程 {names}，逻辑核 {threads}")

    t0 = time.monotonic()
    c0, _, _ = snapshot(procs)
    samples = []
    while True:
        time.sleep(args.interval)
        now = time.monotonic()
        cpu, rss, private = snapshot(procs)
        dt = now - t0
        samples.append({
            "t": round(dt, 2),
            "cpu_one_core": round((cpu - c0) / dt * 100, 3),
            "cpu_total": round((cpu - c0) / dt * 100 / threads, 3),
            "rss_mb": round(rss / 1048576, 1),
            "private_mb": round(private / 1048576, 1),
        })
        if dt >= args.seconds:
            break

    one = [s["cpu_one_core"] for s in samples]
    total = [s["cpu_total"] for s in samples]
    rss = [s["rss_mb"] for s in samples]
    private = [s["private_mb"] for s in samples]
    one_sorted = sorted(one)
    p95 = one_sorted[min(len(one_sorted) - 1, int(len(one_sorted) * 0.95))]
    result = {
        "scenario": args.scenario,
        "measured_at": datetime.now().isoformat(timespec="seconds"),
        "seconds": round(time.monotonic() - t0, 1),
        "threads": threads,
        "processes": [{"pid": p.pid, "name": p.name()} for p in procs],
        "cpu_one_core": {"avg": round(statistics.fmean(one), 3), "p95": round(p95, 3), "max": round(max(one), 3)},
        "cpu_total": {"avg": round(statistics.fmean(total), 3), "max": round(max(total), 3)},
        "rss_mb": {"avg": round(statistics.fmean(rss), 1), "max": round(max(rss), 1)},
        "private_mb": {"avg": round(statistics.fmean(private), 1), "max": round(max(private), 1)},
    }
    line = (f"[perf] {args.scenario}: 单核均值 {result['cpu_one_core']['avg']}%"
            f"（p95 {result['cpu_one_core']['p95']}%），整机 {result['cpu_total']['avg']}%，"
            f"内存 {result['private_mb']['avg']}MB（峰 {result['private_mb']['max']}MB）")
    print(line)
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        payload = {"summary": result, "samples": samples}
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[perf] 已写 {out}")


if __name__ == "__main__":
    main()
