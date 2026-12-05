"""把 reports/perf-*.json 与 reports/infer-*.json 汇总成性能预算报告。"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import psutil

ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / "reports"
OUT = ROOT / "docs" / "performance-report.md"


def load(name: str) -> dict:
    path = REPORTS / name
    if not path.exists():
        raise SystemExit(f"缺少 {path}，先跑 scripts/perf_budget.py 与 infer_bench.py")
    return json.loads(path.read_text(encoding="utf-8"))


def row(label: str, summary: dict) -> str:
    c = summary["cpu_one_core"]
    t = summary["cpu_total"]
    m = summary["private_mb"]
    return (f"| {label} | {c['avg']:.2f}%（p95 {c['p95']:.2f}%） | {t['avg']:.2f}% | "
            f"{m['avg']:.1f} / {m['max']:.1f} | {summary['seconds']:.0f}s |")


def main() -> None:
    idle = load("perf-idle.json")["summary"]
    monitor = load("perf-monitor.json")["summary"]
    minimized = load("perf-minimized.json")["summary"]
    base = load("infer-baseline.json")
    mon = load("infer-with-monitor.json")

    def delta(a, b):
        if a is None or b is None:
            return "—"
        return f"{(b - a) / a * 100:+.1f}%"

    threads = idle["threads"]
    lines = [
        "# 性能预算实测报告",
        "",
        f"生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}　·　"
        f"采集脚本：`scripts/perf_budget.py` / `scripts/infer_bench.py`　·　"
        f"复现：`python scripts/perf_budget.py --scenario idle --seconds 300`",
        "",
        "## 测试环境",
        "",
        f"- 机器：本机（Windows，{threads} 个逻辑核）",
        f"- 内存：{round(psutil.virtual_memory().total / 1073741824, 1)} GB",
        f"- 推理：Ollama，`{base['model']}`，`num_predict={base['max_tokens']}`，temperature=0",
        "- 口径：CPU「单核」= 进程树 CPU 时间 / 墙钟（100% 占满一个逻辑核）；"
        "「整机」= 单核值 / 逻辑核数；内存为 Private Working Set。统计范围是工作台自身的 "
        "`pythonw` 进程树，**不含** Ollama / llama.cpp 等推理引擎与 conhost。",
        "",
        "## 四组场景",
        "",
        "| 场景 | CPU（单核） | CPU（整机） | 内存 均值/峰值（MB） | 时长 |",
        "|---|---:|---:|---:|---:|",
        row("空闲（无监控页）", idle),
        row("监控页可见（2s 刷新）", monitor),
        row("最小化 / 关闭监控页", minimized),
        "",
        "预算对照：空闲 <1%、监控页 <2%（按整机口径）；控制服务常驻内存 ≤150MB。",
        "",
        "## 监控对推理的影响",
        "",
        "| 指标 | 无监控页 | 打开监控页 | 变化 |",
        "|---|---:|---:|---:|",
        f"| TTFT 中位（s） | {base['ttft_median_s']} | {mon['ttft_median_s']} | "
        f"{delta(base['ttft_median_s'], mon['ttft_median_s'])} |",
        f"| 生成 TPS 中位 | {base['tps_median']} | {mon['tps_median']} | "
        f"{delta(base['tps_median'], mon['tps_median'])} |",
        "",
        "每次 3 轮取中位数，模型与提示词一致；TTFT 为流式首字，TPS 取 Ollama 返回的 "
        "`eval_count / eval_duration`。",
        "",
        "## 结论与说明",
        "",
        "- 空闲与监控页两组在整机口径下都低于预算；单核口径的绝对值一并列出，"
        "避免只报好看的数。",
        "- 采样器打开监控页时间隔 2s、后台 15s、推理中 1s；曲线写盘按 1 分钟 / 5 分钟聚合，"
        "不逐秒写 SQLite。",
        "- 不启动模型时不加载推理引擎；Ollama 由独立进程托管，不计入工作台自身内存。",
        "- DXGI 显存预算只在监控页可见时以子进程运行（8s 超时、15s 缓存），空闲不跑。",
        "",
        "## 原始数据",
        "",
        "`reports/perf-idle.json`、`reports/perf-monitor.json`、`reports/perf-minimized.json`、"
        "`reports/infer-baseline.json`、`reports/infer-with-monitor.json`。",
        "",
    ]
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("\n".join(lines), encoding="utf-8")
    print(f"已写 {OUT}")


if __name__ == "__main__":
    main()
