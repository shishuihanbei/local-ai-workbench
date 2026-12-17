"""浏览器交互冒烟（Playwright）：真起一个服务、真开一个浏览器，点一遍关键路径。

默认不跑 —— 它要装浏览器内核、起进程，放进 pytest 全量回归太慢。
单独运行：`WORKBENCH_E2E=1 pytest -q tests/test_e2e_smoke.py`；
CI 的 e2e job 会装好浏览器并设这个环境变量。

覆盖 5 条路径：
  1. 用户端登录
  2. 发一条消息、收到流式回复
  3. 打开设置抽屉、切分区
  4. 控制台登录、改品牌副标题并保存
  5. 分享页只读渲染
每条都顺手收集 console error，任何一条红字都算失败。
"""
from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

if os.getenv("WORKBENCH_E2E") != "1":
    pytest.skip("浏览器交互冒烟默认跳过；设 WORKBENCH_E2E=1 才跑", allow_module_level=True)

pytestmark = pytest.mark.e2e

ROOT = Path(__file__).resolve().parent.parent
ADMIN = "e2e-admin"
PASSWORD = "E2e-pass-2026"
# 拆成多段下发，模拟真实的 SSE 分块，顺便验证前端是逐段渲染而不是等整包
REPLY_CHUNKS = ["这是一段", "冒烟测试", "回复。"]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _StubUpstream(BaseHTTPRequestHandler):
    """假的 OpenAI 兼容服务：/v1/models 让平台探测认出模型，/v1/chat/completions 按 SSE 吐固定回复。"""

    protocol_version = "HTTP/1.1"
    request_lock = threading.Lock()
    request_log: list[str] = []

    def do_GET(self):  # noqa: N802
        body = json.dumps({"object": "list", "data": [{"id": "e2e-model", "object": "model"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):  # noqa: N802 - http.server 的约定命名
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        try:
            req = json.loads(raw or b"{}")
        except Exception:
            req = {}
        if not req.get("stream"):
            # Agent / 云端补强这类非流式调用要返回标准 JSON，不能一律按 SSE 回。
            body = json.dumps({
                "id": "chatcmpl-e2e",
                "object": "chat.completion",
                "model": "e2e-model",
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant",
                                         "content": "".join(REPLY_CHUNKS)}}],
                "usage": {"prompt_tokens": 8, "completion_tokens": 6, "total_tokens": 14},
            }, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        all_messages = json.dumps(req.get("messages") or [], ensure_ascii=False)
        with _StubUpstream.request_lock:
            _StubUpstream.request_log.append(all_messages)
        if "上游失败测试" in all_messages:
            body = json.dumps({"error": {"message": "E2E 假上游故障"}},
                              ensure_ascii=False).encode()
            self.send_response(500)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if "无DONE测试" in all_messages:
            # 有完整 HTTP body 但没有 SSE [DONE]：模拟上游提前正常结束流。
            body = (b'data: ' + json.dumps(
                {"choices": [{"delta": {"content": "没有结束标记的正文"}}]},
                ensure_ascii=False).encode() + b"\n\n")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)
            self.wfile.flush()
            self.close_connection = True
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        if "空正文测试" in all_messages:
            self.wfile.write(
                b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n')
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            self.close_connection = True
            return
        if "截断测试" in all_messages:
            self.wfile.write(
                b'data: ' + json.dumps({"choices": [{"delta": {"content": "半句"}}]},
                                       ensure_ascii=False).encode() + b"\n\n")
            self.wfile.write(
                b'data: {"choices":[{"delta":{},"finish_reason":"length"}]}\n\n')
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
            self.close_connection = True
            return
        slow = "慢速" in all_messages or "并发单飞" in all_messages
        chunks = (REPLY_CHUNKS * 12) if slow else REPLY_CHUNKS
        for text in chunks:
            payload = {"choices": [{"index": 0, "delta": {"content": text}}]}
            self.wfile.write(b"data: " + json.dumps(payload, ensure_ascii=False).encode() + b"\n\n")
            self.wfile.flush()
            time.sleep(0.18 if slow else 0.03)
        self.wfile.write(b"data: [DONE]\n\n")
        self.wfile.flush()
        self.close_connection = True

    def log_message(self, *args):  # 静音
        pass


@pytest.fixture(scope="session")
def e2e_server():
    data_dir = Path(tempfile.mkdtemp(prefix="workbench-e2e-"))
    stub_port, app_port = _free_port(), _free_port()

    stub = ThreadingHTTPServer(("127.0.0.1", stub_port), _StubUpstream)
    stub_thread = threading.Thread(target=stub.serve_forever, daemon=True)
    stub_thread.start()

    # 配置走 data/config.json；桌面快捷方式关掉，免得往真桌面丢图标
    (data_dir / "config.json").write_text(json.dumps({
        "host": "127.0.0.1",
        "port": app_port,
        "serve_frontend": True,
        "upstream_base": f"http://127.0.0.1:{stub_port}/v1",
        "upstream_key": "sk-e2e",
        "upstream_port": stub_port,
        "model": "e2e-model",
        "local_enabled": True,
        "desktop_shortcuts": False,
        "kb_enabled": True,
        "library_enabled": True,
        "allow_register": False,
        "websearch_enabled": False,
        # 把假上游当成「自定义 OpenAI 兼容平台」，模型才会进前端下拉；
        # 不这样前端会拦一句「当前账号没有可用模型」，压根发不出消息
        "deploy_platforms": ["custom"],
        "platform_endpoints": {"custom": f"http://127.0.0.1:{stub_port}"},
    }, ensure_ascii=False), encoding="utf-8")

    env = dict(os.environ)
    env["WORKBENCH_DATA"] = str(data_dir)
    env["WORKBENCH_SECRET"] = "e2e-secret-key-do-not-use-in-production"
    # 模型目录也指到临时目录，避免读到本机真实模型，本地与 CI 行为才一致
    env["WORKBENCH_MODELS"] = str(data_dir / "models")
    env.pop("WORKBENCH_SERVE_FRONTEND", None)
    log_file = data_dir / "server.log"
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.main:app",
         "--host", "127.0.0.1", "--port", str(app_port), "--log-level", "warning"],
        cwd=str(ROOT), env=env,
        stdout=log_file.open("w", encoding="utf-8"), stderr=subprocess.STDOUT)

    base = f"http://127.0.0.1:{app_port}"
    try:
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
            time.sleep(0.5)

        r = httpx.post(base + "/api/auth/setup",
                       json={"username": ADMIN, "password": PASSWORD}, timeout=10)
        assert r.status_code == 200, f"初始化管理员失败：{r.status_code} {r.text}"
        token = r.json()["access_token"]
        yield {"base": base, "token": token, "api": {"Authorization": "Bearer " + token},
               "data_dir": data_dir}
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
        stub.shutdown()


@pytest.fixture(scope="session")
def browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        handle = None
        last_error: Exception | None = None
        for kwargs in ({"channel": "chromium"}, {}, {"channel": "msedge"}, {"channel": "chrome"}):
            try:
                handle = p.chromium.launch(args=["--no-sandbox"], **kwargs)
                break
            except Exception as exc:  # 浏览器没装 / 起不来
                last_error = exc
        if handle is None:
            pytest.skip(f"没有可用的 Chromium 内核：{last_error}")
        yield handle
        handle.close()


def _new_page(browser):
    """新开一个干净上下文，返回 (page, errors)。console.error 与未捕获异常都记进 errors。"""
    ctx = browser.new_context(viewport={"width": 1280, "height": 900}, locale="zh-CN")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    return ctx, page, errors


def _login_user(page, base: str, tries: int = 3):
    """走登录界面登录。

    前端的 boot() 是异步的：它要 await 拉品牌与登录方式，之后才把登录表单露出来；
    偶发情况下表单露出来了但这一轮 fill 的内容被随后的渲染清掉，点提交就变成空表单。
    所以这里「填 → 点 → 等 appView」失败就重来一次，并把页面上的报错带出来。
    """
    last = ""
    for attempt in range(tries):
        page.goto(base + "/", wait_until="domcontentloaded")
        page.wait_for_selector("#authUser", state="visible", timeout=20000)
        page.fill("#authUser", ADMIN)
        page.fill("#authPass", PASSWORD)
        page.click("#authSubmit")
        try:
            page.wait_for_selector("#appView", state="visible", timeout=15000)
            return
        except Exception:
            note = ""
            try:
                note = page.inner_text("#authError") if page.is_visible("#authError") else ""
            except Exception:
                pass
            last = f"第 {attempt + 1} 次登录没进主界面；表单报错={note!r}，url={page.url}"
    raise AssertionError(last)


def _api_login(base: str) -> tuple[str, str]:
    r = httpx.post(base + "/api/auth/login",
                   json={"username": ADMIN, "password": PASSWORD}, timeout=15)
    assert r.status_code == 200, f"接口登录失败：{r.status_code} {r.text}"
    return r.cookies.get("wb_session"), r.cookies.get("wb_csrf")


def _open_app(browser, server):
    """不走登录界面，直接带会话 cookie 进主界面。

    登录界面本身由 test_user_login_renders_app 覆盖；其余用例没必要反复点它，
    少一次 UI 时序依赖，CI 才不容易抖。
    """
    ctx, page, errors = _new_page(browser)
    sess, csrf = _api_login(server["base"])
    ctx.add_cookies([
        {"name": "wb_session", "value": sess, "url": server["base"] + "/"},
        {"name": "wb_csrf", "value": csrf or "", "url": server["base"] + "/"},
    ])
    page.goto(server["base"] + "/", wait_until="domcontentloaded")
    page.wait_for_selector("#appView", state="visible", timeout=25000)
    return ctx, page, errors



def _wait_text(page, selector: str, want: str, timeout: float = 30):
    """等到 selector 的文字里出现 want。

    不用 page.wait_for_function 传字符串：页面带 CSP（script-src 'self'），
    字符串会被当成 eval 执行，直接报 EvalError。这里自己轮询 innerText。
    """
    deadline = time.time() + timeout
    got = ""
    while time.time() < deadline:
        try:
            got = page.inner_text(selector) or ""
        except Exception:
            got = ""
        if want in got:
            return got
        page.wait_for_timeout(200)
    raise AssertionError(f"{selector} 在 {timeout}s 内没等到 {want!r}，实际：{got[:200]!r}")



def _disable_agent(page):
    """关掉默认「通用助手」，让消息走普通 SSE 流，而不是智能体一次性回复。

    通用助手是 UI-02 的默认能力，打开时后端走智能体路径，不适合验证
    “流式增量 / 停止按钮只在生成中出现”这两件事。
    """
    chip = page.locator("#capChips .cap-chip").first
    if chip.count():
        chip.click()
        page.wait_for_timeout(300)


def _dismiss_onboarding(page, timeout: float = 10):
    """控制台首次登录会延迟弹出配置向导；它不是本用例目标，先关掉再操作。"""
    deadline = time.time() + timeout
    clicked = False
    while time.time() < deadline:
        if page.locator("#obWizardModal.open").count():
            page.locator("#obWizardClose").click(force=True)
            page.wait_for_timeout(600)
            clicked = True
        elif clicked:
            return
        else:
            page.wait_for_timeout(300)


def test_user_login_renders_app(browser, e2e_server):
    ctx, page, errors = _new_page(browser)
    try:
        _login_user(page, e2e_server["base"])
        assert page.is_visible("#convList")
        assert ADMIN in page.inner_text("#userChip")
        assert errors == [], f"登录过程有 console 报错：{errors}"
    finally:
        ctx.close()


def test_send_message_streams_reply(browser, e2e_server):
    ctx, page, errors = _open_app(browser, e2e_server)
    try:
        # 模型下拉是登录后才拉的（要探测平台），等它真的选上模型再发；
        # 否则前端会先弹「当前账号没有可用模型」，请求根本没发出去
        page.wait_for_selector("#modelSelect option", state="attached", timeout=25000)
        deadline = time.time() + 25
        while time.time() < deadline and not page.input_value("#modelSelect"):
            page.wait_for_timeout(200)
        assert page.input_value("#modelSelect"), "模型下拉一直没选中任何模型"
        page.fill("#messageInput", "你好，做个自检")
        page.press("#messageInput", "Enter")
        text = _wait_text(page, "#messages", "".join(REPLY_CHUNKS), timeout=30)
        assert "你好，做个自检" in text, f"用户消息没上屏：{text[:200]}"
        assert errors == [], f"发消息过程有 console 报错：{errors}"
    finally:
        ctx.close()


def test_attachment_queue_uploads_parses_and_sends(browser, e2e_server):
    """真实浏览器：文件进队列、上传、后端解析，禁用到已解析，再随消息发送。"""
    ctx, page, errors = _open_app(browser, e2e_server)
    try:
        page.wait_for_selector("#modelSelect option", state="attached", timeout=25000)
        deadline = time.time() + 20
        while time.time() < deadline and not page.input_value("#modelSelect"):
            page.wait_for_timeout(150)
        assert page.input_value("#modelSelect"), "模型下拉一直没选中任何模型"

        text = f"E2E 附件队列 {int(time.time())}"
        page.set_input_files("#fileInput", {
            "name": "e2e-附件.txt", "mimeType": "text/plain",
            "buffer": (text + "\n第二行").encode("utf-8"),
        })
        page.wait_for_selector("#attachList .attach-card", state="visible", timeout=15000)
        _wait_text(page, "#attachList", "已解析", timeout=30)
        card = page.locator("#attachList .attach-card").first
        assert "e2e-附件.txt" in card.inner_text()
        assert "已解析" in card.inner_text()

        _disable_agent(page)
        page.fill("#messageInput", "请看附件")
        page.press("#messageInput", "Enter")
        body = _wait_text(page, "#messages", "".join(REPLY_CHUNKS), timeout=30)
        assert "请看附件" in body
        assert page.locator("#attachList .attach-card").count() == 0
        assert errors == [], f"附件链路有 console 报错：{errors}"
    finally:
        ctx.close()


def test_stop_generation_and_send_again(browser, e2e_server):
    """真实浏览器：停止按钮只在生成中显示，停止后回到可发送，旧流不锁死。"""
    ctx, page, errors = _open_app(browser, e2e_server)
    try:
        page.wait_for_selector("#modelSelect option", state="attached", timeout=25000)
        deadline = time.time() + 20
        while time.time() < deadline and not page.input_value("#modelSelect"):
            page.wait_for_timeout(150)
        assert page.input_value("#modelSelect")

        _disable_agent(page)
        page.fill("#messageInput", "慢速停止测试")
        page.press("#messageInput", "Enter")
        page.wait_for_selector("#stopBtn", state="visible", timeout=15000)
        page.click("#stopBtn")
        page.wait_for_selector("#stopBtn", state="hidden", timeout=15000)
        _wait_text(page, "#currentMeta", "已停止", timeout=15)
        page.wait_for_timeout(600)
        assert page.is_visible("#messageInput")

        page.fill("#messageInput", "停止后再发")
        deadline = time.time() + 8
        while time.time() < deadline and not page.is_enabled("#sendBtn"):
            page.wait_for_timeout(150)
        assert page.is_enabled("#sendBtn"), "停止后发送按钮没有恢复"
        page.click("#sendBtn")
        _wait_text(page, "#messages", "停止后再发", timeout=10)
        body = _wait_text(page, "#messages", "".join(REPLY_CHUNKS), timeout=30)
        assert "停止后再发" in body
        _wait_text(page, "#currentMeta", "已完成", timeout=20)
        assert page.locator("#stopBtn").is_hidden()
        assert errors == [], f"停止/重发链路有 console 报错：{errors}"
    finally:
        ctx.close()


def test_double_click_starts_only_one_generation(browser, e2e_server):
    """真实浏览器：两个同步点击只能产生一个 /api/chat/stream 请求。"""
    ctx, page, errors = _open_app(browser, e2e_server)
    try:
        page.wait_for_selector("#modelSelect option", state="attached", timeout=25000)
        deadline = time.time() + 20
        while time.time() < deadline and not page.input_value("#modelSelect"):
            page.wait_for_timeout(150)
        assert page.input_value("#modelSelect")

        _disable_agent(page)
        requests = {"n": 0}

        def on_request(req):
            if req.method == "POST" and req.url.endswith("/api/chat/stream"):
                requests["n"] += 1

        page.on("request", on_request)
        page.fill("#messageInput", "慢速 双击只发一次")
        page.evaluate("document.querySelector('#sendBtn').click();"
                      "document.querySelector('#sendBtn').click();")
        body = _wait_text(page, "#messages", "".join(REPLY_CHUNKS), timeout=30)
        assert "双击只发一次" in body
        _wait_text(page, "#currentMeta", "已完成", timeout=20)
        assert requests["n"] == 1, f"快速双击产生了 {requests['n']} 个流请求"
        assert errors == [], f"双击链路有 console 报错：{errors}"
    finally:
        ctx.close()


def test_duplicate_retry_only_one_request(browser, e2e_server):
    """真实浏览器：错误卡上的两个同步重试点击只能发一次请求。"""
    ctx, page, errors = _open_app(browser, e2e_server)
    try:
        page.wait_for_selector("#modelSelect option", state="attached", timeout=25000)
        deadline = time.time() + 20
        while time.time() < deadline and not page.input_value("#modelSelect"):
            page.wait_for_timeout(150)
        assert page.input_value("#modelSelect")

        _disable_agent(page)
        page.fill("#messageInput", "上游失败测试")
        page.press("#messageInput", "Enter")
        _wait_text(page, "#messages", "E2E 假上游故障", timeout=30)
        _wait_text(page, "#currentMeta", "可重试", timeout=20)

        requests = {"n": 0}

        def on_request(req):
            if req.method == "POST" and req.url.endswith("/api/chat/stream"):
                requests["n"] += 1

        page.on("request", on_request)
        page.evaluate("const b=document.querySelector('[data-retry-last]');"
                      "if(b){b.click();b.click();}")
        _wait_text(page, "#messages", "E2E 假上游故障", timeout=30)
        page.wait_for_timeout(800)
        assert requests["n"] == 1, f"快速重试产生了 {requests['n']} 个流请求"
        assert errors == [], f"重试链路有 console 报错：{errors}"
    finally:
        ctx.close()


def test_terminal_status_truncated_empty_and_missing_done(browser, e2e_server):
    """真实浏览器：截断、空正文、缺 [DONE] 都不能伪装成正常完成。"""
    ctx, page, errors = _open_app(browser, e2e_server)
    try:
        page.wait_for_selector("#modelSelect option", state="attached", timeout=25000)
        deadline = time.time() + 20
        while time.time() < deadline and not page.input_value("#modelSelect"):
            page.wait_for_timeout(150)
        assert page.input_value("#modelSelect")

        _disable_agent(page)

        page.fill("#messageInput", "截断测试")
        page.press("#messageInput", "Enter")
        _wait_text(page, "#currentMeta", "回答已截断", timeout=25)
        assert page.locator("#stopBtn").is_hidden()
        assert "半句" in page.inner_text("#messages")
        assert "回答因长度限制被截断" in page.inner_text("#messages")

        page.fill("#messageInput", "空正文测试")
        page.press("#messageInput", "Enter")
        _wait_text(page, "#messages", "没有返回任何正文", timeout=25)
        body_text = page.inner_text("#messages")
        assert "（生成中断）" in body_text or "（没有返回内容）" in body_text
        assert "已完成" not in page.inner_text("#currentMeta")

        page.fill("#messageInput", "无DONE测试")
        page.press("#messageInput", "Enter")
        # 缺 [DONE] 且没有 finish_reason：要说“上游提前结束、内容可能不完整”，
        # 不能再说成“回答已截断”（那是长度上限），更不能说成“服务端错误”。
        _wait_text(page, "#currentMeta", "上游提前结束", timeout=25)
        assert "没有结束标记的正文" in page.inner_text("#messages")

        if "/chat/" in page.url:
            cid = int(page.url.split("/chat/")[-1].split("?")[0].split("&")[0])
        else:
            cid = int(page.url.split("cid=")[-1].split("&")[0])
        conn = sqlite3.connect(e2e_server["data_dir"] / "workbench.db", timeout=10)
        try:
            rows = conn.execute(
                "SELECT meta FROM messages WHERE conversation_id=? AND role='assistant' "
                "ORDER BY id", (cid,)).fetchall()
        finally:
            conn.close()
        metas = [json.loads(row[0] or "{}") for row in rows]
        assert [m.get("status") for m in metas] == ["ok", "error", "ok"], metas
        assert metas[0].get("finish_reason") == "length" and metas[0].get("truncated") is True
        assert metas[0].get("stream_end") == "complete"
        assert metas[1].get("finish_reason") == "stop"
        # 空正文这条上游是正常收尾（有 finish_reason 也有 [DONE]）：流是完整的，
        # 错在没有正文，所以标签是 complete 而 status 是 error。
        assert metas[1].get("stream_end") == "complete"
        assert "没有返回任何正文" in str(metas[1].get("error") or "")
        assert metas[2].get("truncated") is True and metas[2].get("stream_complete") is False
        # 缺 [DONE] 的协议事实必须落库，而不是只在界面上换一句话。
        assert metas[2].get("stream_end") == "eof_without_done"

        assert errors == [], f"终态展示有 console 报错：{errors}"
    finally:
        ctx.close()


def test_settings_tab_keeps_dirty_input_and_saves(browser, e2e_server):
    """真实浏览器：切换设置分类不丢未保存输入；保存按钮有真实等待和服务端确认。"""
    ctx, page, errors = _open_app(browser, e2e_server)
    try:
        page.wait_for_selector("#modelSelect option", state="attached", timeout=25000)
        deadline = time.time() + 20
        while time.time() < deadline and not page.input_value("#modelSelect"):
            page.wait_for_timeout(150)
        assert page.input_value("#modelSelect")
        page.fill("#messageInput", "设置保存前先建会话")
        page.press("#messageInput", "Enter")
        _wait_text(page, "#messages", "".join(REPLY_CHUNKS), timeout=30)
        if "/chat/" in page.url:
            cid = int(page.url.split("/chat/")[-1].split("?")[0].split("&")[0])
        elif "cid=" in page.url:
            cid = int(page.url.split("cid=")[-1].split("&")[0])
        else:
            cid = 0
        assert cid, f"发消息后 URL 没有会话 id：{page.url}"

        page.click("#userChip")
        page.wait_for_selector("#settingsDrawer", state="visible", timeout=15000)
        page.click("[data-dtab='chat']")
        page.wait_for_selector("#setSystemPrompt", state="visible", timeout=15000)
        page.fill("#setSystemPrompt", "E2E 未保存的系统提示词")
        page.click("[data-dtab='account']")
        page.click("[data-dtab='chat']")
        assert page.input_value("#setSystemPrompt") == "E2E 未保存的系统提示词"
        page.click("#saveChatPrefs")
        _wait_text(page, "#toast", "生成参数已保存", timeout=20)
        conn = sqlite3.connect(e2e_server["data_dir"] / "workbench.db", timeout=10)
        try:
            saved = conn.execute(
                "SELECT system_prompt FROM conversations WHERE id=?", (cid,)).fetchone()
        finally:
            conn.close()
        assert saved and saved[0] == "E2E 未保存的系统提示词", saved
        assert page.input_value("#setSystemPrompt") == "E2E 未保存的系统提示词"
        assert errors == [], f"设置保存有 console 报错：{errors}"
    finally:
        ctx.close()


def test_settings_drawer_opens_and_switches(browser, e2e_server):
    ctx, page, errors = _open_app(browser, e2e_server)
    try:
        page.click("#userChip")
        page.wait_for_selector("#settingsDrawer", state="visible", timeout=15000)
        assert "active" in (page.locator("#dpanel-account").get_attribute("class") or "")
        page.click("[data-dtab='chat']")
        deadline = time.time() + 15
        while time.time() < deadline:
            if "active" in (page.locator("#dpanel-chat").get_attribute("class") or ""):
                break
            page.wait_for_timeout(150)
        else:
            raise AssertionError("切到「对话」分区后 #dpanel-chat 没有变成 active")
        assert page.is_visible("#setTemp"), "对话分区内容没渲染出来"
        page.click("[data-dtab='account']")
        page.click("#settingsDrawer button[data-close-settings]")
        page.wait_for_selector("#settingsDrawer", state="hidden", timeout=15000)
        assert errors == [], f"设置抽屉有 console 报错：{errors}"
    finally:
        ctx.close()


def test_console_login_and_save_branding(browser, e2e_server):
    ctx, page, errors = _new_page(browser)
    base = e2e_server["base"]
    try:
        page.goto(base + "/console/", wait_until="domcontentloaded")
        page.wait_for_selector("#loginForm", state="visible", timeout=20000)
        page.fill("#u", ADMIN)
        page.fill("#p", PASSWORD)
        page.click("#loginBtn")
        page.wait_for_selector("#loginWrap", state="hidden", timeout=20000)
        _dismiss_onboarding(page)
        page.click("[data-tab='org']")
        page.wait_for_selector("#brandTagline", state="visible", timeout=15000)
        deadline = time.time() + 15
        while time.time() < deadline and not page.input_value("#brandTagline"):
            page.wait_for_timeout(150)
        assert page.input_value("#brandTagline"), "外观页没把现有品牌副标题读出来"
        tagline = "E2E 冒烟副标题"
        page.fill("#brandTagline", tagline)
        _dismiss_onboarding(page, timeout=2)
        page.click("#saveOrgBtn")
        _wait_text(page, "#orgSaveHint", "保存", timeout=15)

        org = httpx.get(base + "/api/admin/org", headers=e2e_server["api"], timeout=10).json()
        assert str(org.get("brand_tagline") or "") == tagline, f"品牌副标题没落库：{org}"
        assert errors == [], f"控制台有 console 报错：{errors}"
    finally:
        ctx.close()


def test_console_does_not_request_admin_before_login(browser, e2e_server):
    ctx, page, errors = _new_page(browser)
    base = e2e_server["base"]
    admin_requests: list[str] = []
    page.on("request", lambda req: admin_requests.append(req.url) if "/api/admin/" in req.url else None)
    try:
        page.goto(base + "/console/", wait_until="domcontentloaded")
        page.wait_for_selector("#loginForm", state="visible", timeout=20000)
        assert not any("/api/admin/" in url for url in admin_requests), (
            f"登录前不应请求管理 API，实际：{admin_requests}"
        )

        page.fill("#u", ADMIN)
        page.fill("#p", PASSWORD)
        page.click("#loginBtn")
        page.wait_for_selector("#loginWrap", state="hidden", timeout=20000)
        page.click("[data-tab='tools']")

        deadline = time.time() + 20
        while time.time() < deadline:
            if any("/api/admin/tools/templates" in url for url in admin_requests):
                break
            page.wait_for_timeout(200)
        else:
            raise AssertionError(f"登录后工具页没有加载模板：{admin_requests}")

        deadline = time.time() + 20
        while time.time() < deadline:
            if page.locator("#toolTemplate option").count() > 1:
                break
            page.wait_for_timeout(200)
        else:
            raise AssertionError("登录后工具模板下拉没有可选项")
        assert errors == [], f"控制台有 console 报错：{errors}"
    finally:
        ctx.close()


def test_shared_conversation_page(browser, e2e_server):
    base, headers = e2e_server["base"], e2e_server["api"]
    conv = httpx.post(base + "/api/chat/conversations", headers=headers,
                      json={"title": "冒烟分享"}, timeout=10).json()
    cid = conv["id"]
    with httpx.Client(timeout=60) as client:
        with client.stream("POST", base + "/api/chat/stream", headers=headers,
                           json={"conversation_id": cid, "message": "分享页用这条", "agent_mode": False}) as r:
            assert r.status_code == 200, r.read()
            for _ in r.iter_lines():
                pass
    share = httpx.post(base + f"/api/conversations/{cid}/share", headers=headers,
                       json={"visibility": "public"}, timeout=10).json()
    token = share["token"]

    ctx, page, errors = _new_page(browser)
    try:
        page.goto(f"{base}/share/{token}", wait_until="domcontentloaded")
        body = _wait_text(page, "#messages", "".join(REPLY_CHUNKS), timeout=20)
        assert "冒烟分享" in page.inner_text("#title")
        assert errors == [], f"分享页有 console 报错：{errors}"
    finally:
        ctx.close()


def test_parallel_api_chat_stream_single_flight(e2e_server):
    """真实 uvicorn + 真实 SSE：同会话同 client_request_id 并发只启动一个上游任务。"""
    base, headers = e2e_server["base"], e2e_server["api"]
    conv = httpx.post(base + "/api/chat/conversations", headers=headers,
                      json={"title": "并发单飞"}, timeout=10).json()
    cid = conv["id"]
    payload = {
        "conversation_id": cid,
        "message": "并发单飞测试",
        "agent_mode": False,
        "client_request_id": "e2e-parallel-single-flight",
    }
    barrier = threading.Barrier(2)
    results: list[tuple[int, int, str]] = []
    result_lock = threading.Lock()

    def _send() -> None:
        with httpx.Client(timeout=90) as client:
            barrier.wait(timeout=20)
            with client.stream("POST", base + "/api/chat/stream", headers=headers,
                               json=payload) as r:
                code = r.status_code
                lines = list(r.iter_lines())
                text = "\n".join(lines)
        with result_lock:
            results.append((code, len(lines), text))

    with _StubUpstream.request_lock:
        _StubUpstream.request_log.clear()
    threads = [threading.Thread(target=_send, daemon=True) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=90)
    assert not any(t.is_alive() for t in threads), "并发请求 90 秒内没有结束"
    assert sorted(code for code, _, _ in results) == [200, 409], results
    ok_lines = [count for code, count, _ in results if code == 200][0]
    assert ok_lines > 5, "成功请求没有收到 SSE 数据"
    with _StubUpstream.request_lock:
        hits = sum(1 for item in _StubUpstream.request_log if "并发单飞测试" in item)
    assert hits == 1, f"上游被调用了 {hits} 次，服务端没有单飞"


def test_parallel_api_chat_stream_allows_different_conversations(e2e_server):
    """真实 uvicorn：不同会话的并发请求不能被同一把锁串行化或误拒。"""
    base, headers = e2e_server["base"], e2e_server["api"]
    cids = [
        httpx.post(base + "/api/chat/conversations", headers=headers,
                   json={"title": f"跨会话并发-{i}"}, timeout=10).json()["id"]
        for i in range(2)
    ]
    barrier = threading.Barrier(2)
    results: list[tuple[int, int]] = []
    result_lock = threading.Lock()

    def _send(cid: int) -> None:
        with httpx.Client(timeout=90) as client:
            barrier.wait(timeout=20)
            with client.stream(
                "POST", base + "/api/chat/stream", headers=headers,
                json={"conversation_id": cid, "message": f"跨会话并发-{cid}",
                      "agent_mode": False, "client_request_id": f"conv-{cid}"},
            ) as r:
                code = r.status_code
                lines = list(r.iter_lines())
        with result_lock:
            results.append((code, len(lines)))

    with _StubUpstream.request_lock:
        _StubUpstream.request_log.clear()
    threads = [threading.Thread(target=_send, args=(cid,), daemon=True) for cid in cids]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=90)
    assert not any(t.is_alive() for t in threads), "跨会话并发 90 秒内没有结束"
    assert [code for code, _ in results] == [200, 200], results
    assert all(lines > 5 for _, lines in results), "跨会话并发中有请求没收到 SSE 数据"
    with _StubUpstream.request_lock:
        hits = sum(1 for item in _StubUpstream.request_log if "跨会话并发-" in item)
    assert hits == 2, f"跨会话并发上游调用 {hits} 次，期望 2 次"


def test_confirm_danger_clear_all_real_browser_chain(browser, e2e_server):
    """真实浏览器完整闭环：UI 发起 → 服务端预览 → 风险短语确认 → 幂等执行 → 审计落库 → UI 刷新。"""
    ctx, page, errors = _open_app(browser, e2e_server)
    try:
        page.wait_for_selector("#modelSelect option", state="attached", timeout=25000)
        deadline = time.time() + 25
        while time.time() < deadline and not page.input_value("#modelSelect"):
            page.wait_for_timeout(200)
        assert page.input_value("#modelSelect"), "模型下拉一直没选中任何模型"
        page.fill("#messageInput", "确认危险操作 E2E")
        page.press("#messageInput", "Enter")
        _wait_text(page, "#messages", "".join(REPLY_CHUNKS), timeout=30)

        page.click("#userChip")
        page.wait_for_selector("#settingsDrawer", state="visible", timeout=10000)
        page.click('#drawerTabs button[data-dtab="data"]')
        page.wait_for_selector("#clearAllData", state="visible", timeout=10000)
        page.click("#clearAllData")
        page.wait_for_selector(".dg-overlay #dgTitle", state="visible", timeout=15000)
        assert "清空全部对话" in page.inner_text("#dgTitle")
        assert page.is_visible("#dgPhrase")
        assert page.get_attribute("#dgConfirm", "disabled") is not None
        page.fill("#dgPhrase", "清空全部对话")
        deadline = time.time() + 15
        while time.time() < deadline and page.is_disabled("#dgConfirm"):
            page.wait_for_timeout(150)
        assert not page.is_disabled("#dgConfirm"), "输入确认短语后确认按钮仍不可用"
        page.click("#dgConfirm")
        page.wait_for_selector(".dg-overlay", state="detached", timeout=20000)
        _wait_text(page, "body", "所有对话已清空", timeout=15000)
        assert errors == [], f"危险确认流程有 console 报错：{errors}"

        dbs = sorted(Path(e2e_server["data_dir"]).glob("*.db"))
        assert dbs, "服务数据目录没有数据库文件"
        rows = []
        for db_file in dbs:
            with sqlite3.connect(db_file) as conn:
                try:
                    rows += conn.execute(
                        "SELECT action, detail FROM audit_logs WHERE action LIKE 'danger.%' "
                        "ORDER BY id DESC").fetchall()
                except sqlite3.Error:
                    pass
        actions = {r[0] for r in rows}
        assert "danger.preview" in actions, actions
        assert "danger.execute" in actions, actions
        assert any("chat.conversations.clear_all" in str(r[1]) for r in rows), rows[:3]
    finally:
        ctx.close()
