#!/usr/bin/env python
"""真实设备语音验收：证据采集骨架（默认什么都不做，只产出待填模板）。

为什么要有这个文件：
    UI-04-06/07/08 的语音结论全部建立在 Playwright 的 SIMULATED_DEVICE +
    SIMULATED_MICROPHONE 上。真机、真麦、服务端真实转写都没跑过，报告里必须
    保持 BLOCKED / NOT_RUN。这个脚本把「真机该采哪些证据、填哪个字段」固定下来，
    避免以后把模拟结论顺手写成真机结论。

用法：
    python tests/e2e_mobile_voice/real_device/collect_evidence.py --dry-run
        只打印待采清单和空模板（不需要设备，永远安全）。

    python tests/e2e_mobile_voice/real_device/collect_evidence.py \
        --device-model "iPhone 14" --os "iOS 18.2" --out reports/real-device
        只有真机接入并人工确认后才用这一条；脚本不会自动把任何项标成 PASS，
        采集到的全部是 NOT_TESTED，必须由执行人逐项填证据后再改状态。

硬规则：
    - 没有 --confirm-real-hardware 时，脚本拒绝写入除“模板”以外的任何状态；
    - 任何 status 只能取 PASS / FAIL / SKIPPED / BLOCKED / NOT_RUN / NOT_TESTED；
    - BLOCKED / NOT_RUN / NOT_TESTED / SKIPPED 一律不得计入 PASS。
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
MATRIX = HERE / "evidence-matrix.json"

STATUSES = {"PASS", "FAIL", "SKIPPED", "BLOCKED", "NOT_RUN", "NOT_TESTED"}


def build_template(device_model: str | None, os_version: str | None) -> dict:
    matrix = json.loads(MATRIX.read_text(encoding="utf-8"))
    real_items = [e for e in matrix["evidence_matrix"] if e["device_mode"] == "REAL_DEVICE"]
    device_matrix = matrix.get("real_device_matrix", {})
    return {
        "source_matrix": str(MATRIX.name),
        "device": {
            "model": device_model or "",
            "os": os_version or "",
            "browser_version": "",
            "viewport": "",
            "dpr": "",
            "environment_tier": "",
        },
        "modes": matrix.get("evidence_mode_vocabulary", []),
        "acceptance_tiers": device_matrix.get("acceptance_tiers", {}),
        "desktop_browsers": device_matrix.get("desktop_browsers", []),
        "device_matrix": {
            "portrait": device_matrix.get("portrait", []),
            "landscape": device_matrix.get("landscape", []),
            "browsers": device_matrix.get("browsers", []),
            "scenarios": device_matrix.get("scenarios", []),
            "required_fields": device_matrix.get("required_fields", []),
        },
        "collected_at": "",
        "operator": "",
        "rule": matrix["rule"],
        "items": [
            {
                "id": item["id"],
                "label": item["label"],
                "device_mode": item["device_mode"],
                "microphone_mode": item["microphone_mode"],
                "service_mode": item.get("service_mode", ""),
                "status": "NOT_TESTED",
                "evidence": [],
                "server_request_id": "",
                "provider_result_used": None,
                "simulated": None,
                "safe_area_observation": "",
                "microphone_permission_state": "",
                "recording_state": "",
                "failure_reason": "",
                "notes": "",
                "blocking_precondition": item.get("blocking_precondition", ""),
            }
            for item in real_items
        ],
        "checklist": matrix["pending_real_device_checklist"],
        "fill_instructions": {
            "status": "只允许 PASS / FAIL / SKIPPED / BLOCKED / NOT_RUN / NOT_TESTED",
            "PASS": "必须附真实截图/录屏路径 + 导出日志路径，且执行人签名",
            "BLOCKED": "写明外部前置条件（缺设备、缺服务、缺权限），不得折算为 PASS",
            "privacy": device_matrix.get(
                "privacy_rule",
                "不得记录真实音频或完整转写正文；只记录脱敏元数据与 request_id。",
            ),
            "provider_result_used": "仅当 /api/transcribe 响应 simulated=false 且来自服务端配置的 provider 时才可为 true；stub 必须写 false",
        },
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="真实设备语音验收证据采集骨架")
    ap.add_argument("--dry-run", action="store_true", help="只打印模板，不写文件")
    ap.add_argument("--device-model", default="", help="真机型号，例如 iPhone 14")
    ap.add_argument("--os", default="", help="系统版本，例如 iOS 18.2")
    ap.add_argument("--out", default="", help="输出目录（真机执行时填）")
    ap.add_argument("--confirm-real-hardware", action="store_true",
                    help="确认本机已接入真机；缺省时脚本只生成模板，不生成任何 PASS")
    args = ap.parse_args(argv)

    template = build_template(args.device_model, args.os)
    if args.dry_run or not args.out:
        print(json.dumps(template, ensure_ascii=False, indent=2))
        print("\n[dry-run] 未写入任何文件，也未产生任何 PASS 结论。", file=sys.stderr)
        return 0

    if not args.confirm_real_hardware:
        print("拒绝执行：未加 --confirm-real-hardware。真机验收必须有真实设备在场，"
              "本脚本不会替任何人假定硬件存在。", file=sys.stderr)
        return 2

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    path = out / "real-device-evidence.template.json"
    path.write_text(json.dumps(template, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已写入模板：{path}")
    print("下一步：按 checklist 在真机上逐项采集，填 status/evidence 后再由人工复核。")
    return 0


if __name__ == "__main__":
    sys.exit(main())