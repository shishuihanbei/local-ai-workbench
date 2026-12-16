"""UI-04-10 前端录音健壮性静态契约（不启动浏览器，普通 CI 必过）。"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "frontend" / "composer-tools.js"
CONV = ROOT / "frontend" / "conversations.js"


def _code(path: Path) -> str:
    return path.read_text("utf-8")


def test_gum_errors_are_classified_by_dom_exception_name():
    code = _code(TOOLS)
    for name in ("NotAllowedError", "SecurityError", "PermissionDeniedError",
                 "NotFoundError", "DevicesNotFoundError",
                 "NotReadableError", "TrackStartError",
                 "NotSupportedError", "AbortError"):
        assert name in code, f"缺少 DOMException 分类：{name}"
    for token in ("mic_permission_denied", "mic_not_found", "mic_unreadable",
                  "mic_unsupported", "mic_aborted", "mic_unknown", "mic_lost",
                  "recorder_error", "empty_audio", "too_long", "transcribe_timeout",
                  "network_error", "simulated_result", "ctSetVoiceError"):
        assert token in code, f"缺少语音错误码/辅助函数：{token}"
    for msg in ("未检测到可用的采集设备", "设备被占用或硬件读取失败",
                "当前浏览器或环境不支持麦克风录音", "录音启动被中断，请重试",
                "麦克风已断开或不可用，请检查设备后重试"):
        assert msg in code, f"缺少错误文案：{msg}"


def test_track_ended_listener_and_release():
    code = _code(TOOLS)
    assert 'track.addEventListener("ended", onTrackEnded)' in code
    assert 'ctSetVoiceError("mic_lost")' in code
    # 资源释放：轨道 stop、录制器 stop、AbortController.abort 都存在
    assert "track.stop()" in code
    assert "session.abort.abort()" in code
    # 不使用对象 URL（录音直接用 Blob 进 FormData），因此不存在 createObjectURL 泄漏
    assert "createObjectURL" not in code


def test_conversation_switch_stops_voice():
    code = _code(CONV)
    for fn, nxt in (("function newChat(syncUrl = true) {", "async function openConversation"),
                    ("async function openConversation(id, syncUrl = true) {", "function deleteConversation")):
        assert fn in code
        body = code.split(fn, 1)[1].split(nxt, 1)[0]
        assert 'if (typeof ctStopVoice === "function") ctStopVoice();' in body, f"{fn} 未在切换前停止录音"


def test_voice_epoch_invalidates_pending_startup_and_web_speech_callbacks():
    """H-1 / M-1 静态契约：停止必须先递增 epoch 再早退；Web Speech 三个回调都要校验任务身份。"""
    code = _code(TOOLS)
    stop = code.split("function ctStopVoice()", 1)[1].split("function ctToggleVoice", 1)[0]
    assert "CT_VOICE_PENDING = false;" in stop
    before_early_return = stop.split("if (!CT_ASR) return;", 1)[0]
    assert "CT_VOICE_EPOCH++;" in before_early_return, "停止时必须在 CT_ASR 为空早退前递增 epoch"
    # pending 启动流程：每个 await 之后都要校验 epoch；finally 只能清理属于自己 epoch 的 pending 标记
    fallback = code.split("async function ctStartVoiceFallback()", 1)[1].split("async function ctStartServerVoice", 1)[0]
    assert "CT_VOICE_PENDING_EPOCH" in fallback
    assert fallback.count("epoch !== CT_VOICE_EPOCH") >= 2, "元数据等待与启动调用前后都要校验 epoch"
    server = code.split("async function ctStartServerVoice", 1)[1].split("function ctServerTap", 1)[0]
    assert "if (epoch !== CT_VOICE_EPOCH) return;" in server, "getUserMedia 失败路径也要丢弃过期任务"
    assert "if (epoch !== CT_VOICE_EPOCH || CT_ASR) { ctReleaseStream(stream); return; }" in server
    # Web Speech 旧回调隔离：onresult / onerror / onend 都必须检查任务身份
    ws = code.split("function ctStartVoice()", 1)[1].split("function ctStopVoice()", 1)[0]
    assert "isCurrentTask" in ws
    assert "CT_ASR === rec && epoch === CT_VOICE_EPOCH && S.cid === cid" in ws
    for handler in ("rec.onresult = (ev) => {", "rec.onerror = (ev) => {", "rec.onend = () => {"):
        body = ws.split(handler, 1)[1][:220]
        assert "if (!isCurrentTask()) return;" in body, f"{handler} 缺少过期回调守卫"