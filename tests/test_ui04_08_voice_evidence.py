"""UI-04-08 任务 D：真实语音证据矩阵的契约测试（不需要 E2E 环境）。

这里不测浏览器，只测「报告口径有没有被偷偷改漂亮」：

- 证据矩阵里只能出现约定的六个状态词；
- 任何 PASS 必须有非空证据；
- REAL_DEVICE / REAL_MICROPHONE 不许出现 PASS（本仓库没有真机、没有真麦）；
- REAL_SERVICE 的结论必须和仓库事实一致：后端没有转写接口时只能是 BLOCKED，
  一旦真的实现了转写路由，这条测试会失败，提醒执行人去更新矩阵而不是留着旧话术；
- 采集脚本在 dry-run / 缺 --confirm-real-hardware 时不许产出任何 PASS。
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
REAL_DIR = ROOT / "tests" / "e2e_mobile_voice" / "real_device"
MATRIX_PATH = REAL_DIR / "evidence-matrix.json"
COLLECTOR = REAL_DIR / "collect_evidence.py"

STATUSES = {"PASS", "FAIL", "SKIPPED", "BLOCKED", "NOT_RUN", "NOT_TESTED"}


@pytest.fixture(scope="module")
def matrix() -> dict:
    assert MATRIX_PATH.exists(), f"缺少证据矩阵 {MATRIX_PATH}"
    return json.loads(MATRIX_PATH.read_text(encoding="utf-8"))


def _backend_has_asr_route() -> bool:
    """仓库里是否已经存在服务端转写路由（有则 REAL_SERVICE 不该再是 BLOCKED）。"""
    pattern = re.compile(r"@\w+\.(post|put|get)\(\s*[\"'][^\"']*(transcribe|asr|whisper)[^\"']*[\"']",
                         re.IGNORECASE)
    backend = ROOT / "backend"
    if not backend.exists():
        return False
    for path in backend.rglob("*.py"):
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        if pattern.search(text):
            return True
    return False


def test_matrix_states_are_from_vocabulary(matrix):
    items = matrix["evidence_matrix"]
    assert items, "证据矩阵为空"
    for item in items:
        assert item["status"] in STATUSES, f"{item['id']}: 非法状态 {item['status']}"
        assert item["device_mode"] in {"SIMULATED_DEVICE", "REAL_DEVICE"}, item["id"]


def test_pass_requires_evidence(matrix):
    for item in matrix["evidence_matrix"]:
        if item["status"] != "PASS":
            continue
        assert item["evidence"], f"{item['id']}: PASS 但没有证据"
        for ref in item["evidence"]:
            if ref.startswith(("tests/", "backend/", "frontend/")):
                assert (ROOT / ref).exists(), f"{item['id']}: 证据路径不存在 {ref}"


def test_real_device_and_mic_are_not_passed(matrix):
    for item in matrix["evidence_matrix"]:
        if item["device_mode"] != "REAL_DEVICE":
            continue
        assert item["status"] != "PASS", (
            f"{item['id']}: 本仓库没有真机/真麦，不允许出现 PASS")
        assert item.get("blocking_precondition"), f"{item['id']}: 缺少阻断原因"


def test_real_service_status_matches_repo_reality(matrix):
    entry = next(i for i in matrix["evidence_matrix"] if i["id"] == "real-service-transcription")
    if _backend_has_asr_route():
        # UI-04-09：转写路由已实现，但本环境没有真实 ASR provider 配置，REAL_SERVICE 仍不能算通过
        assert entry["status"] == "BLOCKED", (
            "没有真实 provider 配置与真机证据时 REAL_SERVICE 只能是 BLOCKED")
        assert entry["status_code"] != "BLOCKED_NO_SERVER_ASR", (
            "后端已经有转写路由，status_code 不能再写 BLOCKED_NO_SERVER_ASR")
        assert "PROVIDER" in entry["status_code"] or "REAL" in entry["status_code"], entry["status_code"]
        assert entry.get("blocking_precondition")
        assert matrix["implementation_facts"]["backend_transcription"]["exists"] is True
        assert "POST /api/transcribe" in matrix["implementation_facts"]["backend_transcription"]["routes"]
    else:
        assert entry["status"] == "BLOCKED", "没有转写接口时 REAL_SERVICE 只能是 BLOCKED"
        assert entry["status_code"] == "BLOCKED_NO_SERVER_ASR"


def test_simulated_server_transcription_entries_are_not_real_modes(matrix):
    for item in matrix["evidence_matrix"]:
        if item["id"].startswith("sim-"):
            assert item["device_mode"] == "SIMULATED_DEVICE", item["id"]
            assert item["microphone_mode"] != "REAL_MICROPHONE", item["id"]
            assert item.get("service_mode") != "REAL_SERVICE", item["id"]
    ids = {i["id"] for i in matrix["evidence_matrix"]}
    assert "sim-server-transcription-contract" in ids
    assert "sim-server-transcription-ui" in ids


def test_real_device_matrix_covers_required_viewports_and_scenarios(matrix):
    rd = matrix["real_device_matrix"]
    assert rd["portrait"] == ["390x844", "360x800", "320x568"]
    assert rd["landscape"] == ["844x390", "852x393", "932x430", "800x360"]
    assert set(rd["browsers"]) == {"iOS Safari", "Android Chrome"}
    scenarios = " ".join(rd["scenarios"])
    for needle in ("真实软键盘", "safe-area", "首次授权", "拒绝", "撤销", "真实录音",
                   "真实转写服务", "用户取消", "页面隐藏", "弱网", "SSE 中断", "SSE 停止",
                   "录音资源释放", "横竖屏切换"):
        assert needle in scenarios, f"真机场景缺少 {needle}"
    for field in ("device_model", "os_version", "browser_version", "viewport", "dpr",
                  "safe_area_observation", "microphone_permission_state", "recording_state",
                  "server_request_id", "provider_result_used", "failure_reason"):
        assert field in rd["required_fields"], f"真机证据字段缺少 {field}"
    assert set(rd["required_fields"]) >= set(RD_REQUIRED_FIELDS)
    assert "不得记录真实音频" in rd.get("privacy_rule", "") or "禁止记录真实音频" in rd.get("privacy_rule", "")


RD_REQUIRED_FIELDS = ("device_model", "os_version", "browser_version", "viewport", "dpr",
                      "safe_area_observation", "microphone_permission_state", "recording_state",
                      "server_request_id", "provider_result_used", "failure_reason")


def test_implementation_facts_match_code(matrix):
    facts = matrix["implementation_facts"]
    composer_tools = ROOT / "frontend" / "composer-tools.js"
    assert composer_tools.exists()
    text = composer_tools.read_text(encoding="utf-8", errors="ignore")
    assert "SpeechRecognition" in text, "前端已不再使用 Web Speech API？请更新矩阵"
    # UI-04-09：服务端转写分支在 SpeechRecognition 不可用且 transcribe.enabled 为真时启用
    assert "getUserMedia" in text, "矩阵声称有服务端转写分支，但代码里没有 getUserMedia"
    assert "MediaRecorder" in text, "矩阵声称有服务端转写分支，但代码里没有 MediaRecorder"
    assert '"/api/transcribe"' in text
    media = facts["frontend_media_capture"]
    assert media["uses_get_user_media"] is True
    assert media["uses_media_recorder"] is True
    assert media["uploads_audio"] is True
    assert "/api/transcribe" in media["upload_endpoint"]
    assert "transcribe.enabled" in media["server_path_gate"]
    assert facts["backend_transcription"]["exists"] is True
    assert _backend_has_asr_route(), "矩阵声称后端已有转写路由，但扫描 backend 没找到"


def test_collector_dry_run_never_reports_pass():
    proc = subprocess.run([sys.executable, str(COLLECTOR), "--dry-run"],
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout.split("\n\n[dry-run]")[0])
    assert payload["items"], "模板里没有待采项"
    for item in payload["items"]:
        assert item["status"] == "NOT_TESTED", f"{item['id']}: dry-run 不该产出 {item['status']}"
        assert item["evidence"] == []


def test_collector_refuses_without_hardware_confirmation(tmp_path):
    proc = subprocess.run(
        [sys.executable, str(COLLECTOR), "--out", str(tmp_path)],
        capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 2, "缺 --confirm-real-hardware 时必须拒绝执行"
    assert not (tmp_path / "real-device-evidence.template.json").exists()


# ---------------------------------------------------------------- UI-04-10 新增契约
def test_ui04_10_acceptance_tiers_are_distinct(matrix):
    """自动化浏览器 / 桌面真实设备 / iOS 真机 / Android 真机必须分属不同档位。"""
    rd = matrix["real_device_matrix"]
    tiers = rd["acceptance_tiers"]
    for key in ("browser_automation", "desktop_real_device", "real_ios_safari", "real_android_chrome"):
        assert key in tiers, f"缺少验收档位 {key}"
    auto = tiers["browser_automation"]
    assert auto["device_mode"] == "SIMULATED_DEVICE"
    assert auto["may_be_called_real_device"] is False
    assert set(rd["desktop_browsers"]) == {"Chrome", "Edge"}
    for key in ("desktop_real_device", "real_ios_safari", "real_android_chrome"):
        assert tiers[key]["device_mode"] == "REAL_DEVICE"
        assert tiers[key]["status"] != "PASS"
        assert tiers[key]["status_code"].startswith("NOT_RUN")
    # 原有两档浏览器口径保持不变
    assert set(rd["browsers"]) == {"iOS Safari", "Android Chrome"}


def test_ui04_10_real_entries_are_not_passed(matrix):
    ids = {i["id"]: i for i in matrix["evidence_matrix"]}
    for rid, code in (
        ("real-device-desktop-chrome-edge", "NOT_RUN_NO_REAL_MICROPHONE"),
        ("real-ios-safari", "NOT_RUN_NO_REAL_DEVICE"),
        ("real-android-chrome", "NOT_RUN_NO_REAL_DEVICE"),
    ):
        entry = ids.get(rid)
        assert entry is not None, f"缺少真实设备条目 {rid}"
        assert entry["device_mode"] == "REAL_DEVICE" and entry["microphone_mode"] == "REAL_MICROPHONE"
        assert entry["status"] == "NOT_RUN", f"{rid}: 没有真机不得写成 {entry['status']}"
        assert entry["status_code"] == code
        assert entry["evidence"] == []
        assert entry["blocking_precondition"] and entry["how_to_unblock"]
    assert "real-microphone" in ids and ids["real-microphone"]["status"] == "NOT_RUN"


def test_ui04_10_provider_probe_scaffold_is_not_real_service(matrix):
    ids = {i["id"]: i for i in matrix["evidence_matrix"]}
    probe = ids["sim-provider-registry-probe"]
    assert probe["device_mode"] == "SIMULATED_DEVICE" and probe["service_mode"] == "STUB_PROVIDER"
    assert (ROOT / "scripts" / "real_asr_probe.py").exists()
    assert (ROOT / "tests" / "test_ui04_10_real_asr.py").exists()
    assert (ROOT / "docs" / "ui04-10-provider-design.md").exists()
    real = ids["real-service-transcription"]
    assert real["service_mode"] == "REAL_SERVICE" and real["status"] == "BLOCKED"
    facts = matrix["implementation_facts"]["backend_transcription"]
    assert facts["provider_registry"]["specs"] == ["openai_compatible", "stub"]
    assert facts["provider_registry"]["real_providers"] == ["openai_compatible"]
    media = matrix["implementation_facts"]["frontend_media_capture"]
    assert media["track_ended_handler"] is True
    assert media["uses_object_url"] is False
    assert "newChat" in media["conversation_switch_release"]
    assert media["gum_error_taxonomy"]["NotFoundError|DevicesNotFoundError"] == "mic_not_found"
    assert "NotSupportedError" in media["gum_error_taxonomy"]


def test_ui04_10_collector_template_lists_tiers():
    proc = subprocess.run([sys.executable, str(COLLECTOR), "--dry-run"],
                          capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout.split("\n\n[dry-run]")[0])
    assert "desktop_real_device" in payload["acceptance_tiers"]
    assert "real_ios_safari" in payload["acceptance_tiers"]
    assert "real_android_chrome" in payload["acceptance_tiers"]
    assert payload["desktop_browsers"] == ["Chrome", "Edge"]
    item_ids = {i["id"] for i in payload["items"]}
    assert {"real-device-desktop-chrome-edge", "real-ios-safari", "real-android-chrome"} <= item_ids