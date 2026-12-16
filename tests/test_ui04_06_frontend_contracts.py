"""UI-04-06 前端契约：语音按钮初始状态、页面隐藏/卸载收尾、以及「不碰媒体流」的代码事实。

这些是纯静态检查，跑在 CI 的 `test` job 里，不需要浏览器；
浏览器层的联合验收在 tests/e2e_mobile_voice/。
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "frontend" / "composer-tools.js"
INDEX = ROOT / "frontend" / "index.html"


def _code(path: Path) -> str:
    text = path.read_text(encoding="utf-8")
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"//[^\n]*", "", text)


def test_mic_button_declares_initial_aria_state():
    code = _code(TOOLS)
    assert "function ctSetMicState(on)" in code
    # 初始化里必须显式写一次空闲态，否则 aria-pressed 缺失，"未录音" 只能靠 class 猜
    init_body = code.split("function initComposerTools()", 1)[1]
    assert "ctSetMicState(false);" in init_body, "初始化没有声明麦克风按钮的空闲态"


def test_mic_button_is_a_toggle_in_markup():
    html = INDEX.read_text(encoding="utf-8")
    assert 'id="micBtn"' in html
    assert 'type="button"' in html.split('id="micBtn"', 1)[1].split(">", 1)[0]


def test_visibility_and_pagehide_stop_voice():
    code = _code(TOOLS)
    assert 'window.addEventListener("pagehide", () => { ctStopVoice(); saveComposerDraft(); });' in code
    assert 'if (document.visibilityState === "hidden") { ctStopVoice(); saveComposerDraft(); }' in code


def test_stop_voice_is_idempotent():
    code = _code(TOOLS)
    body = code.split("function ctStopVoice()", 1)[1].split("function ctToggleVoice", 1)[0]
    assert "if (!CT_ASR) return;" in body, "ctStopVoice 没有幂等保护"
    assert "CT_ASR = null;" in body


def test_voice_paths_keep_web_speech_primary_and_server_path_explicit():
    """代码事实（UI-04-09 更新）：UI-04-06 时语音只有 Web Speech API 一条路径；
    UI-04-09 增加了服务端转写分支：SpeechRecognition 仍为主路径，只有浏览器不支持且
    `/api/meta` 的 `transcribe.enabled` 为真时才用 MediaRecorder 录音上传 `POST /api/transcribe`。
    服务端分支必须显式释放麦克风轨道、支持取消（AbortController）、并拒绝把 simulated 结果写入输入框。"""
    code = _code(TOOLS)
    assert "SpeechRecognition" in code, "Web Speech 主路径不该被移除"
    assert "if (!SR) { ctStartVoiceFallback(); return; }" in code, "只有不支持 SpeechRecognition 才走服务端分支"
    for token in ("getUserMedia", "MediaRecorder", "/api/transcribe", "ctStartVoiceFallback",
                  "ctReleaseStream", "track.stop()", "AbortController", "simulated",
                  "if (!meta || !meta.enabled)"):
        assert token in code, f"服务端转写链路缺少 {token}"
    # 服务端转写只在一个函数里发起上传，避免散落出第二套状态机
    assert code.count('fetch("/api/transcribe"') == 1


def test_error_codes_have_user_facing_text():
    code = _code(TOOLS)
    assert '"需要麦克风权限：请在浏览器地址栏允许使用麦克风"' in code
    assert '"没听到声音，再点一次试试"' in code
    assert '"语音识别失败："' in code


def test_mobile_voice_suite_is_present_and_documented():
    suite = ROOT / "tests" / "e2e_mobile_voice"
    for name in ("conftest.py", "_support.py", "README.md",
                 "test_mobile_device.py", "test_voice_states.py",
                 "test_voice_permissions.py", "test_page_visibility.py",
                 "test_resource_release.py", "test_simulated_microphone.py",
                 "test_combined_scenarios.py"):
        assert (suite / name).exists(), f"缺少 {name}"
    readme = (suite / "README.md").read_text(encoding="utf-8")
    for token in ("SIMULATED_DEVICE", "SIMULATED_MICROPHONE", "REAL_DEVICE", "REAL_MICROPHONE"):
        assert token in readme, f"README 没有说明 {token}"


def test_ci_runs_mobile_voice_job():
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "mobile-voice" in ci
    assert "tests/e2e_mobile_voice" in ci
    assert "upload-artifact" in ci