"""UI-04-06 移动端与语音联合验收的支撑代码。

职责只有两件：把环境造出来（服务、浏览器、假音频、假识别引擎），以及把证据记下来。
结论一律由测试用例给出，这里不替任何用例下「通过」。

四类证据在字段上必须分开：
  device_mode      SIMULATED_DEVICE / REAL_DEVICE / NOT_TESTED
  microphone_mode  SIMULATED_MICROPHONE / REAL_MICROPHONE / NOT_TESTED
  engine_mode      STUB_ENGINE / REAL_BROWSER_ENGINE / NONE
  transcription_mode NOT_TESTED / BROWSER_ENGINE_NO_TRANSCRIPT / REAL_SERVICE

注意：本项目的语音输入用的是 Web Speech API（SpeechRecognition），
不是 getUserMedia + MediaRecorder，所以「资源释放」在这条链路上没有
MediaStreamTrack / AudioContext 可释放，验证的是识别实例停止、状态复位、
监听清理，以及「应用从不打开媒体流」这一点（见 test_resource_release.py）。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[2]

ADMIN = "mv-admin"
PASSWORD = "Mv-pass-2026"
REPLY_CHUNKS = ["移动端", "语音验收", "回复。"]

# 屏幕尺寸照任务书给的矩阵来；全部属于 SIMULATED_DEVICE
DEVICE_PROFILES: list[dict[str, Any]] = [
    {"id": "android-small", "label": "小屏 Android 风格", "width": 360, "height": 800,
     "dpr": 3.0, "is_mobile": True, "has_touch": True},
    {"id": "android-common", "label": "常见 Android 风格", "width": 390, "height": 844,
     "dpr": 2.75, "is_mobile": True, "has_touch": True},
    {"id": "iphone", "label": "iPhone 风格", "width": 393, "height": 852,
     "dpr": 3.0, "is_mobile": True, "has_touch": True},
    {"id": "tiny", "label": "小屏设备", "width": 320, "height": 568,
     "dpr": 2.0, "is_mobile": True, "has_touch": True},
    {"id": "landscape", "label": "横屏", "width": 844, "height": 390,
     "dpr": 3.0, "is_mobile": True, "has_touch": True},
]

PROFILE_BY_ID = {p["id"]: p for p in DEVICE_PROFILES}

# 这类限制对每个模拟用例都成立，直接复用，省得每条都漏写
SIM_DEVICE_LIMITS = [
    "Chromium 模拟视口，不是 iOS Safari 真机",
    "不是 Android Chrome 真机",
    "软键盘行为用视口压缩近似，与真实 iOS/Android 键盘不完全等价",
]
SIM_MIC_LIMITS = [
    "虚拟音频输入不是物理麦克风",
    "不证明真实环境噪声下的识别效果",
    "浏览器接受虚拟音频不证明真实硬件权限与驱动正常",
]


# --------------------------------------------------------------------------- 目录与素材
def artifacts_dir() -> Path:
    raw = os.environ.get("MV_ARTIFACTS")
    path = Path(raw) if raw else ROOT / "reports" / "mobile-voice"
    path.mkdir(parents=True, exist_ok=True)
    return path


def screenshots_dir() -> Path:
    path = artifacts_dir() / "screenshots"
    path.mkdir(parents=True, exist_ok=True)
    return path


def build_probe_wav(path: Path, seconds: float = 2.0, rate: int = 16000) -> Path:
    """生成测试音频：16kHz / 单声道 / 16bit / 440Hz 正弦，带 50ms 淡入淡出。

    项目自有素材，不用外部下载文件：内容完全由本函数决定，SHA256 可复现。
    """
    frames = int(rate * seconds)
    fade = max(1, int(rate * 0.05))
    data = bytearray()
    for i in range(frames):
        env = min(1.0, i / fade, (frames - i) / fade)
        data += struct.pack("<h", int(32767 * 0.25 * env * math.sin(2 * math.pi * 440 * i / rate)))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as fh:
        fh.write(b"RIFF")
        fh.write(struct.pack("<I", 36 + len(data)))
        fh.write(b"WAVEfmt ")
        fh.write(struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16))
        fh.write(b"data")
        fh.write(struct.pack("<I", len(data)))
        fh.write(bytes(data))
    return path


def ensure_probe_wav() -> Path:
    wav = artifacts_dir() / "fixtures" / "voice-probe-440hz-16k-mono.wav"
    if not wav.exists():
        build_probe_wav(wav)
    return wav


def wav_facts(path: Path) -> dict[str, Any]:
    raw = path.read_bytes()
    rate = struct.unpack("<I", raw[24:28])[0]
    channels = struct.unpack("<H", raw[22:24])[0]
    bits = struct.unpack("<H", raw[34:36])[0]
    data_bytes = struct.unpack("<I", raw[40:44])[0]
    return {
        "path": str(path),
        "source": "项目内生成（tests/e2e_mobile_voice/_support.py::build_probe_wav），非外部下载",
        "sample_rate": rate,
        "channels": channels,
        "bits_per_sample": bits,
        "duration_sec": round(data_bytes / (rate * channels * bits / 8), 3),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "bytes": len(raw),
    }


# --------------------------------------------------------------------------- 假上游 + 应用服务
class _StubUpstream(BaseHTTPRequestHandler):
    """假的 OpenAI 兼容上游：够前端选中模型、能发消息、能出流式回复即可。"""

    protocol_version = "HTTP/1.1"

    def do_GET(self):  # noqa: N802
        body = json.dumps({"object": "list", "data": [{"id": "mv-model", "object": "model"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        try:
            req = json.loads(raw or b"{}")
        except Exception:
            req = {}
        if not req.get("stream"):
            body = json.dumps({
                "id": "chatcmpl-mv", "object": "chat.completion", "model": "mv-model",
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": "".join(REPLY_CHUNKS)}}],
                "usage": {"prompt_tokens": 8, "completion_tokens": 6, "total_tokens": 14},
            }, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        messages = json.dumps(req.get("messages") or [], ensure_ascii=False)
        slow = "慢速" in messages
        chunks = (REPLY_CHUNKS * 10) if slow else REPLY_CHUNKS
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        for text in chunks:
            payload = {"choices": [{"index": 0, "delta": {"content": text}}]}
            self.wfile.write(b"data: " + json.dumps(payload, ensure_ascii=False).encode() + b"\n\n")
            self.wfile.flush()
            time.sleep(0.15 if slow else 0.02)
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()
        self.close_connection = True

    def log_message(self, *args):  # 静音
        pass


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def start_app_server() -> dict[str, Any]:
    """起一套隔离实例：临时数据目录 + 假上游 + 独立端口。不碰任何既有数据。"""
    data_dir = Path(tempfile.mkdtemp(prefix="mv-e2e-"))
    stub_port, app_port = _free_port(), _free_port()

    stub = ThreadingHTTPServer(("127.0.0.1", stub_port), _StubUpstream)
    threading.Thread(target=stub.serve_forever, daemon=True).start()

    (data_dir / "config.json").write_text(json.dumps({
        "host": "127.0.0.1",
        "port": app_port,
        "serve_frontend": True,
        "upstream_base": f"http://127.0.0.1:{stub_port}/v1",
        "upstream_key": "sk-mv",
        "upstream_port": stub_port,
        "model": "mv-model",
        "local_enabled": True,
        "desktop_shortcuts": False,
        "kb_enabled": True,
        "allow_register": False,
        "websearch_enabled": False,
        "deploy_platforms": ["custom"],
        "platform_endpoints": {"custom": f"http://127.0.0.1:{stub_port}"},
    }, ensure_ascii=False), encoding="utf-8")

    env = dict(os.environ)
    env["WORKBENCH_DATA"] = str(data_dir)
    env["WORKBENCH_SECRET"] = "mv-e2e-local-secret"
    env["WORKBENCH_MODELS"] = str(data_dir / "models")
    env.pop("WORKBENCH_SERVE_FRONTEND", None)
    log_file = artifacts_dir() / "app-server.log"
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app",
         "--host", "127.0.0.1", "--port", str(app_port), "--log-level", "warning"],
        cwd=str(ROOT), env=env,
        stdout=log_file.open("w", encoding="utf-8"), stderr=subprocess.STDOUT)

    base = f"http://127.0.0.1:{app_port}"
    deadline = time.time() + 90
    while True:
        if proc.poll() is not None:
            raise RuntimeError("服务启动失败：\n" + log_file.read_text("utf-8")[-3000:])
        try:
            if httpx.get(base + "/api/health", timeout=2).status_code == 200:
                break
        except Exception:
            pass
        if time.time() > deadline:
            raise RuntimeError("服务 90 秒内没起来：\n" + log_file.read_text("utf-8")[-3000:])
        time.sleep(0.4)

    r = httpx.post(base + "/api/auth/setup",
                   json={"username": ADMIN, "password": PASSWORD}, timeout=15)
    assert r.status_code == 200, f"初始化管理员失败：{r.status_code} {r.text}"
    return {"base": base, "token": r.json()["access_token"], "data_dir": data_dir,
            "proc": proc, "stub": stub, "log": log_file,
            "api": {"Authorization": "Bearer " + r.json()["access_token"]}}


def stop_app_server(server: dict[str, Any]) -> None:
    proc = server["proc"]
    proc.terminate()
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        proc.kill()
    try:
        server["stub"].shutdown()
    except Exception:
        pass


# --------------------------------------------------------------------------- 浏览器
def chrome_exe() -> str:
    """本机只有 chromium-<rev> 整套包，没有 headless_shell；不显式指定就起不来。"""
    explicit = os.environ.get("MV_CHROME")
    if explicit and Path(explicit).exists():
        return explicit
    local = os.environ.get("LOCALAPPDATA")
    if local:
        for cand in sorted((Path(local) / "ms-playwright").glob("chromium-*/chrome-win/chrome.exe"),
                           reverse=True):
            return str(cand)
    return ""


def launch_browser(pw, *, fake_audio: bool = False, deny_prompt: bool = False):
    args = ["--no-sandbox", "--disable-dev-shm-usage"]
    if fake_audio:
        wav = ensure_probe_wav()
        args += ["--use-fake-device-for-media-stream",
                 f"--use-file-for-fake-audio-capture={wav}"]
        args.append("--deny-permission-prompts" if deny_prompt else "--use-fake-ui-for-media-stream")
    kwargs: dict[str, Any] = {"args": args}
    exe = chrome_exe()
    if exe:
        kwargs["executable_path"] = exe
    return pw.chromium.launch(**kwargs)


def mobile_context(browser, profile: dict[str, Any], *, trace: bool | None = None):
    ctx = browser.new_context(
        viewport={"width": profile["width"], "height": profile["height"]},
        device_scale_factor=profile["dpr"],
        is_mobile=profile["is_mobile"],
        has_touch=profile["has_touch"],
        locale="zh-CN",
        timezone_id="Asia/Shanghai",
    )
    tracing = os.environ.get("MV_TRACE") == "1" if trace is None else trace
    if tracing:
        ctx.tracing.start(screenshots=True, snapshots=True, sources=False)
    return ctx


def _api_login(base: str) -> tuple[str, str]:
    r = httpx.post(base + "/api/auth/login",
                   json={"username": ADMIN, "password": PASSWORD}, timeout=15)
    assert r.status_code == 200, f"接口登录失败：{r.status_code} {r.text}"
    return r.cookies.get("wb_session"), r.cookies.get("wb_csrf") or ""


def open_app(context, base: str, *, timeout: int = 30000):
    """带会话 cookie 直接进主界面，并把 console 错误收集起来。"""
    sess, csrf = _api_login(base)
    context.add_cookies([
        {"name": "wb_session", "value": sess, "url": base + "/"},
        {"name": "wb_csrf", "value": csrf, "url": base + "/"},
    ])
    page = context.new_page()
    page.set_default_timeout(timeout)
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(base + "/", wait_until="domcontentloaded")
    page.wait_for_selector("#appView", state="visible", timeout=30000)
    wait_model_ready(page)
    page.errors = errors  # type: ignore[attr-defined]
    return page


def wait_model_ready(page, timeout: float = 30) -> None:
    page.wait_for_selector("#modelSelect option", state="attached", timeout=int(timeout * 1000))
    deadline = time.time() + timeout
    while time.time() < deadline:
        if page.input_value("#modelSelect"):
            return
        page.wait_for_timeout(200)
    raise AssertionError("模型下拉一直没选中任何模型")


def disable_agent(page) -> None:
    chip = page.locator("#capChips .cap-chip").first
    if chip.count():
        chip.click()
        page.wait_for_timeout(200)


@contextmanager
def page_guard(page, name: str):
    """用例失败时把截图、页面 HTML、console 尾部一并落盘，便于事后审计。"""
    try:
        yield page
    except Exception:
        try:
            page.screenshot(path=str(screenshots_dir() / f"FAIL-{name}.png"), full_page=True)
            (artifacts_dir() / f"FAIL-{name}.html").write_text(page.content(), encoding="utf-8")
            errs = getattr(page, "errors", [])
            (artifacts_dir() / f"FAIL-{name}.console.log").write_text(
                "\n".join(errs), encoding="utf-8")
        except Exception:
            pass
        raise


def shot(page, name: str) -> str:
    path = screenshots_dir() / f"{name}.png"
    page.screenshot(path=str(path), full_page=False)
    return str(path)


# --------------------------------------------------------------------------- 假识别引擎
FAKE_REC_JS = r"""
(() => {
  const state = {
    made: 0, start: 0, stop: 0, abort: 0, gum: 0,
    startThrows: false, autoError: null, instances: [],
  };
  window.__voice = state;

  // 记录应用有没有碰过真正的媒体流 API（本项目语音用 SpeechRecognition，应该一次都不碰）
  const md = navigator.mediaDevices;
  if (md && md.getUserMedia) {
    const orig = md.getUserMedia.bind(md);
    md.getUserMedia = (...a) => { state.gum += 1; return orig(...a); };
  }

  class FakeRec {
    constructor() {
      this.lang = ""; this.interimResults = false; this.continuous = false;
      this.maxAlternatives = 1; this.listening = false; this.ended = false;
      this.calls = { start: 0, stop: 0, abort: 0 };
      state.made += 1;
      state.instances.push(this);
    }
    start() {
      state.start += 1; this.calls.start += 1;
      if (state.startThrows) { throw new Error("fake start boom"); }
      this.listening = true;
      if (this.onstart) setTimeout(() => { try { this.onstart(); } catch (e) {} }, 0);
      if (state.autoError) setTimeout(() => this.fireError(state.autoError), 10);
    }
    stop() {
      state.stop += 1; this.calls.stop += 1; this.listening = false;
      setTimeout(() => { this.ended = true; if (this.onend) this.onend(); }, 0);
    }
    abort() {
      state.abort += 1; this.calls.abort += 1; this.listening = false;
      if (this.onend) this.onend();
    }
    fireError(code) {
      this.calls.error = code;
      if (this.onerror) this.onerror({ error: code, message: code });
      if (!this.ended) { this.ended = true; this.listening = false; if (this.onend) this.onend(); }
    }
    fireResult(text, isFinal) {
      const alt = { transcript: text, confidence: 1 };
      const res = [alt]; res.isFinal = !!isFinal; res.length = 1;
      const results = [res]; results.length = 1;
      if (this.onresult) this.onresult({ resultIndex: 0, results });
    }
    fireEnd() {
      if (this.ended) return;
      this.ended = true; this.listening = false;
      if (this.onend) this.onend();
    }
  }

  window.SpeechRecognition = FakeRec;
  window.webkitSpeechRecognition = FakeRec;
  window.__voiceLast = () => state.instances[state.instances.length - 1] || null;
})();
"""

NO_SR_JS = r"""
(() => {
  try { delete window.SpeechRecognition; } catch (e) {}
  try { delete window.webkitSpeechRecognition; } catch (e) {}
  window.SpeechRecognition = undefined;
  window.webkitSpeechRecognition = undefined;
})();
"""

VOICE_STATE_JS = r"""
() => {
  const btn = document.querySelector("#micBtn");
  const input = document.querySelector("#messageInput");
  const toast = document.querySelector("#toast");
  const v = window.__voice || null;
  return {
    pressed: btn ? btn.getAttribute("aria-pressed") : null,
    listening_class: !!(btn && btn.classList.contains("listening")),
    title: btn ? btn.title : null,
    input: input ? input.value : null,
    toast_visible: !!(toast && !toast.hidden && toast.textContent.trim()),
    toast_text: toast ? toast.textContent.trim() : "",
    made: v ? v.made : null,
    start_calls: v ? v.start : null,
    stop_calls: v ? v.stop : null,
    abort_calls: v ? v.abort : null,
    gum_calls: v ? v.gum : null,
    live_instances: v ? v.instances.filter(i => i.listening).length : null,
    all_ended: v ? v.instances.every(i => i.ended || !i.listening) : null,
    drafts: (() => { try { return Object.keys(localStorage).filter(k => k.startsWith("wb.draft.")); }
                     catch (e) { return []; } })(),
  };
}
"""

LAYOUT_JS = r"""
() => {
  const r = (sel) => { const el = document.querySelector(sel); if (!el) return null;
    const b = el.getBoundingClientRect();
    return { x: +b.x.toFixed(1), y: +b.y.toFixed(1), width: +b.width.toFixed(1),
             height: +b.height.toFixed(1), top: +b.top.toFixed(1), bottom: +b.bottom.toFixed(1),
             left: +b.left.toFixed(1), right: +b.right.toFixed(1) }; };
  const msgs = document.querySelector("#messages");
  const input = document.querySelector("#messageInput");
  const cs = getComputedStyle(document.querySelector(".composer-wrap") || document.body);
  return {
    viewport: { width: window.innerWidth, height: window.innerHeight, dpr: window.devicePixelRatio },
    scroll: { doc_width: document.documentElement.scrollWidth,
              doc_height: document.documentElement.scrollHeight,
              body_width: document.body.scrollWidth,
              body_height: document.body.scrollHeight,
              scroll_x: window.scrollX, scroll_y: window.scrollY },
    composer: r("#composer"),
    composer_wrap_padding_bottom: cs.paddingBottom,
    messages: msgs ? { rect: r("#messages"), client_height: msgs.clientHeight,
                       scroll_height: msgs.scrollHeight, scroll_top: msgs.scrollTop } : null,
    chat_scroll: (() => { const el = document.querySelector("#chatScroll");
                     if (!el) return null;
                     return { rect: r("#chatScroll"), client_height: el.clientHeight,
                              scroll_height: el.scrollHeight, scroll_top: el.scrollTop }; })(),
    input: input ? { rect: r("#messageInput"), value_len: input.value.length,
                     scroll_height: input.scrollHeight, client_height: input.clientHeight,
                     focused: document.activeElement === input } : null,
    mic: r("#micBtn"), send: r("#sendBtn"), stop: r("#stopBtn"),
    stop_visible: !!(document.querySelector("#stopBtn") && !document.querySelector("#stopBtn").hidden),
    meta: (document.querySelector("#currentMeta") || {}).textContent || "",
  };
}
"""


def layout(page) -> dict[str, Any]:
    return page.evaluate(LAYOUT_JS)


MIC_WATCH_JS = """(() => {
  window.__micTrace = [];
  const btn = document.querySelector('#micBtn');
  if (!btn) return false;
  const push = () => window.__micTrace.push({t: Date.now(), v: btn.getAttribute('aria-pressed')});
  push();
  new MutationObserver(push).observe(btn, {attributes: true, attributeFilter: ['aria-pressed']});
  return true;
})()"""


def watch_mic(page) -> None:
    """记录按钮 aria-pressed 的每一次变化。

    真实引擎报错可能在 100ms 内完成，轮询会漏掉「确实进过录音态」这一步；
    MutationObserver 不会。
    """
    assert page.evaluate(MIC_WATCH_JS) is True, "找不到麦克风按钮，无法监听状态"


def mic_trace(page) -> list[dict[str, Any]]:
    return page.evaluate("window.__micTrace || []")


def voice_state(page) -> dict[str, Any]:
    return page.evaluate(VOICE_STATE_JS)


def wait_true(page, expr: str, *, timeout: float = 8, desc: str = "", interval: float = 0.1):
    """轮询 page.evaluate 直到为真；不用 page.wait_for_function（页面 CSP 会拦字符串）。"""
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            last = page.evaluate(expr)
        except Exception as exc:  # 页面正在导航之类
            last = f"<evaluate error: {exc}>"
        if last:
            return last
        page.wait_for_timeout(int(interval * 1000))
    raise AssertionError(f"条件在 {timeout}s 内没成立：{desc or expr}（最后取值 {last!r}）")


def wait_toast(page, needle: str, *, timeout: float = 8) -> str:
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        st = voice_state(page)
        last = st.get("toast_text") or ""
        if st.get("toast_visible") and needle in last:
            return last
        page.wait_for_timeout(100)
    raise AssertionError(f"toast 在 {timeout}s 内没出现 {needle!r}，最后文本 {last!r}")


def clear_toast(page) -> None:
    page.evaluate("document.querySelector('#toast') && "
                  "(document.querySelector('#toast').hidden = true, "
                  "document.querySelector('#toast').textContent = '')")


def wait_engine_feedback(page, *, timeout: float = 15) -> dict[str, Any] | None:
    """等真实 SpeechRecognition 给出可观测反馈：出现提示，或按钮复位。

    返回 None 表示「这一轮什么都没发生」——不同平台的 Chromium 差别很大：
    Windows 上拒绝授权会立刻 `error:not-allowed`，Linux 无头环境里同一个引擎可能
    一个回调都不发。返回 None 的用例必须记为 SKIPPED/环境阻断，不能算通过。
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        st = voice_state(page)
        if st["toast_visible"] or st["pressed"] == "false":
            return st
        page.wait_for_timeout(100)
    return None


def close_page(page) -> None:
    try:
        page.close()
    except Exception:
        pass


def close_context(context, name: str | None = None) -> None:
    if name and os.environ.get("MV_TRACE") == "1":
        try:
            context.tracing.stop(path=str(artifacts_dir() / f"trace-{name}.zip"))
        except Exception:
            pass
    try:
        context.close()
    except Exception:
        pass


# --------------------------------------------------------------------------- 证据
class Evidence:
    """每条结果一行；写盘即时刷新，CI 里哪怕中途崩了也留得下已完成的证据。"""

    def __init__(self, path: Path | None = None):
        self.path = path or (artifacts_dir() / "evidence.json")
        self.rows: list[dict[str, Any]] = []

    def add(self, **row: Any) -> dict[str, Any]:
        record = {
            "test_id": row.pop("test_id"),
            "device_mode": row.pop("device_mode"),
            "microphone_mode": row.pop("microphone_mode"),
            "engine_mode": row.pop("engine_mode", "NONE"),
            "browser": row.pop("browser", "Chromium"),
            "scenario": row.pop("scenario"),
            "status": row.pop("status"),
            "transcription_mode": row.pop("transcription_mode", "NOT_TESTED"),
            "resource_release_verified": row.pop("resource_release_verified", False),
            "evidence": row.pop("evidence", []),
            "limitations": row.pop("limitations", []),
            "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
        record.update(row)
        self.rows.append(record)
        self.flush()
        return record

    def flush(self) -> None:
        self.path.write_text(json.dumps({
            "suite": "UI-04-06 mobile + voice acceptance",
            "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "count": len(self.rows),
            "records": self.rows,
        }, ensure_ascii=False, indent=2), encoding="utf-8")