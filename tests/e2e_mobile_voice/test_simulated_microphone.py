"""模拟麦克风（SIMULATED_MICROPHONE）：Chromium 虚拟音频采集。

这一组测的是「浏览器能不能拿到虚拟音频、能不能真的录到数据、拒绝授权时会不会拒绝」，
不是应用行为，也不是真实麦克风。项目语音走 SpeechRecognition，不经过这些 API，
所以这些结论不能反过来当作「语音转写通过」。
"""
from __future__ import annotations

from e2e_mobile_voice._support import (
    DEVICE_PROFILES, SIM_DEVICE_LIMITS, SIM_MIC_LIMITS, close_context, mobile_context,
    open_app, page_guard, shot,
)

PROFILE = DEVICE_PROFILES[1]
BROWSER = "Chromium（--use-fake-device-for-media-stream + 自备 WAV）"

GUM_PROBE = """
async () => {
  const race = (p, ms) => Promise.race([p, new Promise((_, rej) =>
    setTimeout(() => rej(new Error("PROBE_TIMEOUT")), ms))]);
  try {
    const stream = await race(navigator.mediaDevices.getUserMedia({audio: true}), 8000);
    const tracks = stream.getAudioTracks();
    const before = tracks.map(t => ({readyState: t.readyState, label: t.label,
      sampleRate: (t.getSettings ? t.getSettings().sampleRate : null),
      deviceId: (t.getSettings ? t.getSettings().deviceId : null)}));
    const rec = new MediaRecorder(stream);
    const sizes = [];
    rec.ondataavailable = (e) => { if (e.data && e.data.size) sizes.push(e.data.size); };
    const stopped = new Promise((r) => { rec.onstop = r; });
    rec.start(100);
    await new Promise(r => setTimeout(r, 1200));
    rec.stop();
    await stopped;
    tracks.forEach(t => t.stop());
    await new Promise(r => setTimeout(r, 80));
    return {result: "GRANTED", before,
            recorded_bytes: sizes.reduce((a, b) => a + b, 0),
            chunks: sizes.length,
            after_stop: tracks.map(t => t.readyState)};
  } catch (e) {
    return {result: "REJECTED", name: e && e.name, message: String(e && e.message).slice(0, 160)};
  }
}
"""


def test_fake_device_capture_and_release(mv_audio_browser, mv_server, mv_evidence, mv_audio_facts):
    """虚拟音频能出真实数据，且 stop 后轨道变 ended —— 这是「模拟麦克风可用」的边界。"""
    ctx = mobile_context(mv_audio_browser, PROFILE)
    try:
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "sim-mic-capture"):
            out = page.evaluate(GUM_PROBE)
            assert out["result"] == "GRANTED", f"虚拟音频采集失败：{out}"
            track = out["before"][0]
            assert track["readyState"] == "live", f"轨道不是 live：{track}"
            assert "fake" in (track["label"] or "").lower(), f"拿到的不是假设备：{track['label']}"
            assert out["recorded_bytes"] > 4000, f"只录到 {out['recorded_bytes']} 字节，虚拟音频没喂进来"
            assert out["chunks"] >= 5, f"数据块太少：{out['chunks']}"
            assert out["after_stop"] == ["ended"], f"stop 后轨道状态不对：{out['after_stop']}"
            img = shot(page, "sim-mic-capture")
        mv_evidence.add(
            test_id="mic-sim-001", device_mode="SIMULATED_DEVICE",
            microphone_mode="SIMULATED_MICROPHONE", engine_mode="NONE",
            scenario="fake_device_capture_and_track_release", status="PASS",
            transcription_mode="NOT_TESTED", resource_release_verified=True,
            evidence=[img, out, mv_audio_facts],
            limitations=SIM_MIC_LIMITS + ["权限由 --use-fake-ui-for-media-stream 自动放行，不是用户授权",
                                          "这段走的是测试脚本的 getUserMedia/MediaRecorder，不是产品语音链路"],
            browser=BROWSER,
        )
    finally:
        close_context(ctx, "sim-mic-capture")


def test_permission_denied_by_browser(mv_audio_denied_browser, mv_server, mv_evidence):
    """浏览器层面真实拒绝（--deny-permission-prompts）：必须抛 NotAllowedError，不能给流。"""
    ctx = mobile_context(mv_audio_denied_browser, PROFILE)
    try:
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "sim-mic-denied"):
            out = page.evaluate(GUM_PROBE)
            assert out["result"] == "REJECTED", f"拒绝授权后仍拿到了流：{out}"
            # Windows 上是 NotAllowedError，Linux CI 上同样的拒绝表现为 NotSupportedError；
            # 两者都表示「没有拿到流」，这里只断言拒绝事实，并把实际错误名记进证据。
            assert out["name"] in ("NotAllowedError", "NotSupportedError"), f"错误类型不对：{out}"
        mv_evidence.add(
            test_id="mic-sim-002", device_mode="SIMULATED_DEVICE",
            microphone_mode="SIMULATED_MICROPHONE", engine_mode="NONE",
            scenario="permission_denied_by_browser", status="PASS",
            transcription_mode="NOT_TESTED",
            evidence=[out],
            limitations=SIM_MIC_LIMITS + ["拒绝由浏览器参数触发，不是用户点击「拒绝」"],
            browser="Chromium（--deny-permission-prompts）",
        )
    finally:
        close_context(ctx, "sim-mic-denied")


def test_fake_device_absent_in_plain_browser(mv_browser, mv_server, mv_evidence):
    """对照：不带假音频参数的浏览器不应凭空有可用音频设备（确认证据来自参数，不是环境）。"""
    ctx = mobile_context(mv_browser, PROFILE)
    try:
        page = open_app(ctx, mv_server["base"])
        with page_guard(page, "sim-mic-absent"):
            has_gum = page.evaluate("!!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia)")
            assert has_gum is True, "安全上下文里 getUserMedia 应该存在"
            labels = page.evaluate("""async () => {
                const race = (p, ms) => Promise.race([p, new Promise((_, rej) =>
                  setTimeout(() => rej(new Error("TIMEOUT")), ms))]);
                try {
                  const s = await race(navigator.mediaDevices.getUserMedia({audio: true}), 5000);
                  const out = s.getAudioTracks().map(t => t.label);
                  s.getAudioTracks().forEach(t => t.stop());
                  return {granted: true, labels: out};
                } catch (e) { return {granted: false, name: e && e.name}; }
            }""")
            assert labels["granted"] is False or all("fake" not in (l or "").lower()
                                                    for l in labels["labels"]), (
                f"未带假音频参数却出现了假设备：{labels}")
        mv_evidence.add(
            test_id="mic-sim-003", device_mode="SIMULATED_DEVICE",
            microphone_mode="SIMULATED_MICROPHONE", engine_mode="NONE",
            scenario="no_fake_device_without_flags", status="PASS",
            transcription_mode="NOT_TESTED",
            evidence=[{"has_get_user_media": has_gum, "probe": labels}],
            limitations=SIM_MIC_LIMITS + ["本机无物理麦克风，此用例区分的是「假设备来自启动参数」"],
        )
    finally:
        close_context(ctx, "sim-mic-absent")