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
        assert entry["status_code"] != "BLOCKED_NO_SERVER_ASR", (
            "后端已经出现转写路由，证据矩阵还写着 BLOCKED_NO_SERVER_ASR："
            "请更新 tests/e2e_mobile_voice/real_device/evidence-matrix.json 并补真实服务考核")
    else:
        assert entry["status"] == "BLOCKED", "没有转写接口时 REAL_SERVICE 只能是 BLOCKED"
        assert entry["status_code"] == "BLOCKED_NO_SERVER_ASR"


def test_implementation_facts_match_code(matrix):
    facts = matrix["implementation_facts"]
    composer_tools = ROOT / "frontend" / "composer-tools.js"
    assert composer_tools.exists()
    text = composer_tools.read_text(encoding="utf-8", errors="ignore")
    assert "SpeechRecognition" in text, "前端已不再使用 Web Speech API？请更新矩阵"
    assert "getUserMedia" not in text, "前端开始用 getUserMedia 了？请更新矩阵与 README"
    assert "MediaRecorder" not in text, "前端开始用 MediaRecorder 了？请更新矩阵与 README"
    assert facts["backend_transcription"]["exists"] is False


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