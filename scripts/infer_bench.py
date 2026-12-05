"""推理基准：测 TTFT 与生成 TPS，用来量化「监控页打开」对推理的影响。

默认打本机 Ollama 的 /api/chat（流式），固定提示词、固定 max tokens、temperature=0。
用法：
    python scripts/infer_bench.py --model qwen2.5:0.5b --runs 3
    python scripts/infer_bench.py --base http://127.0.0.1:11434 --out reports/infer.json
"""
from __future__ import annotations

import argparse
import json
import statistics
import time
from datetime import datetime
from pathlib import Path

import requests

PROMPT = (
    "你是一名运维工程师。请用不超过 120 字说明：本地部署大模型时，为什么要在空闲时把模型进程释放掉？"
    "只输出结论和两条理由。"
)


def one_run(base: str, model: str, max_tokens: int, timeout: int) -> dict:
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": PROMPT}],
        "stream": True,
        "options": {"temperature": 0, "num_predict": max_tokens, "seed": 42},
    }
    t0 = time.perf_counter()
    first = None
    chunks = 0
    text = []
    stats = {}
    with requests.post(f"{base}/api/chat", json=payload, stream=True, timeout=timeout) as r:
        r.raise_for_status()
        for line in r.iter_lines(decode_unicode=True):
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            msg = obj.get("message") or {}
            piece = msg.get("content") or ""
            if piece:
                if first is None:
                    first = time.perf_counter() - t0
                chunks += 1
                text.append(piece)
            if obj.get("done"):
                stats = obj
                break
    total = time.perf_counter() - t0
    eval_count = stats.get("eval_count") or 0
    eval_ns = stats.get("eval_duration") or 0
    tps = round(eval_count / (eval_ns / 1e9), 2) if eval_ns else None
    return {
        "ttft_s": None if first is None else round(first, 3),
        "total_s": round(total, 3),
        "chunks": chunks,
        "eval_count": eval_count,
        "tokens_per_s": tps,
        "prompt_eval_count": stats.get("prompt_eval_count"),
        "text": "".join(text)[:200],
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:11434")
    ap.add_argument("--model", default="qwen2.5:0.5b")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--max-tokens", type=int, default=128)
    ap.add_argument("--timeout", type=int, default=300)
    ap.add_argument("--label", default="infer")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    runs = []
    for i in range(args.runs):
        r = one_run(args.base, args.model, args.max_tokens, args.timeout)
        runs.append(r)
        print(f"[infer] run{i + 1}: TTFT {r['ttft_s']}s  TPS {r['tokens_per_s']}  tokens {r['eval_count']}")

    ttfts = [r["ttft_s"] for r in runs if r["ttft_s"]]
    tpss = [r["tokens_per_s"] for r in runs if r["tokens_per_s"]]
    summary = {
        "label": args.label,
        "measured_at": datetime.now().isoformat(timespec="seconds"),
        "model": args.model,
        "max_tokens": args.max_tokens,
        "runs": runs,
        "ttft_median_s": round(statistics.median(ttfts), 3) if ttfts else None,
        "tps_median": round(statistics.median(tpss), 2) if tpss else None,
    }
    print(f"[infer] {args.label}: TTFT 中位 {summary['ttft_median_s']}s，TPS 中位 {summary['tps_median']}")
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[infer] 已写 {out}")


if __name__ == "__main__":
    main()
