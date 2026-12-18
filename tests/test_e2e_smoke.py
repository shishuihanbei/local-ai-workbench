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
import uuid
from datetime import datetime, timedelta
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


def test_t2_danger_ui_platform_uninstall_and_ollama_cleanup_real_browser(browser, e2e_server):
    """真实浏览器：Ollama 孤儿分片清理 + 本地平台卸载（隔离目录）完整确认链路。"""
    base = e2e_server["base"]
    api = e2e_server["api"]
    data_dir = Path(e2e_server["data_dir"])
    blobs = data_dir / "models" / "ollama" / "blobs"
    blobs.mkdir(parents=True, exist_ok=True)
    orphan = blobs / "sha256-orphan-e2e-partial"
    orphan.write_bytes(b"z" * 512)
    ctx, page, errors = _new_page(browser)
    try:
        _login_console(page, base)
        page.goto(base + "/console/#models", wait_until="domcontentloaded")
        page.wait_for_selector("#pane-models", state="visible", timeout=20000)
        page.wait_for_timeout(800)
        _dismiss_onboarding(page, timeout=4)
        page.wait_for_selector("#ollamaCleanupBtn", state="visible", timeout=20000)
        deadline = time.time() + 20
        while time.time() < deadline and page.is_disabled("#ollamaCleanupBtn"):
            page.wait_for_timeout(200)
        assert not page.is_disabled("#ollamaCleanupBtn"), "孤儿分片按钮未启用"
        page.click("#ollamaCleanupBtn")
        _t2_confirm_dialog(page, "清理下载分片", expect_title="清理 Ollama 孤儿下载分片",
                           wrong_phrase="清理")
        deadline = time.time() + 10
        while time.time() < deadline and orphan.exists():
            page.wait_for_timeout(200)
        assert not orphan.exists()
        logs = httpx.get(base + "/api/admin/audit", headers=api,
                         params={"action": "system.platform.ollama.cleanup"}, timeout=10).json()
        assert logs["items"], "缺少孤儿分片清理审计记录"

        page.goto(base + "/console/#deploy", wait_until="domcontentloaded")
        page.wait_for_selector("#pane-deploy", state="visible", timeout=20000)
        page.wait_for_timeout(800)
        _dismiss_onboarding(page, timeout=4)
        sel = '[data-puninstall="ollama"]'
        page.wait_for_selector(sel, state="visible", timeout=20000)
        page.click(sel)
        _t2_confirm_dialog(page, "卸载平台", expect_title="卸载本地平台", wrong_phrase="卸载")
        ollama_dir = data_dir / "platforms" / "ollama"
        deadline = time.time() + 15
        while time.time() < deadline and ollama_dir.exists():
            page.wait_for_timeout(200)
        assert not ollama_dir.exists()
        logs = httpx.get(base + "/api/admin/audit", headers=api,
                         params={"action": "system.platform.uninstall"}, timeout=10).json()
        assert any(r.get("target") == "ollama" for r in logs["items"])
        old = httpx.post(base + "/api/system/local-platforms/ollama/uninstall", headers=api, timeout=10)
        assert old.status_code == 409 and old.json()["code"] == "danger_confirmation_required"
        unexpected = [e for e in errors if "status of 502" not in e]
        assert unexpected == [], f"控制台有 console 报错：{unexpected}"
    finally:
        ctx.close()


def test_t2_danger_ui_update_apply_real_browser(browser, e2e_server):
    """真实浏览器：更新 apply 按钮 -> 取消无副作用 -> 错误短语禁用 -> 正确确认后进入更新流程。"""
    base = e2e_server["base"]
    api = e2e_server["api"]
    data_dir = Path(e2e_server["data_dir"])
    feed = data_dir / "updates" / "feed.json"
    release = [{
        "tag_name": "v999.0.0", "name": "v999.0.0", "draft": False, "prerelease": False,
        "body": "E2E 更新测试", "published_at": "", "html_url": "http://127.0.0.1:1/",
        "zipball_url": "http://127.0.0.1:1/never.zip",
    }]
    feed.write_text(json.dumps(release), encoding="utf-8")
    # 测试期间更新源已改为固定有效 Release，刷新一次检查缓存，确保新版本立即生效
    checked = httpx.get(base + "/api/system/update/check?force=1", headers=api, timeout=10)
    assert checked.status_code == 200 and checked.json().get("has_update") is True, checked.text
    old = httpx.post(base + "/api/system/update/apply", headers=api,
                     json={"tag": "v999.0.0"}, timeout=10)
    assert old.status_code == 409 and old.json()["code"] == "danger_confirmation_required"
    ctx, page, errors = _new_page(browser)
    try:
        _login_console(page, base)
        page.goto(base + "/console/#deploy", wait_until="domcontentloaded")
        page.wait_for_selector("#pane-deploy", state="visible", timeout=20000)
        page.wait_for_timeout(800)
        _dismiss_onboarding(page, timeout=4)
        page.wait_for_selector("#updateApplyBtn", state="visible", timeout=20000)
        # 取消：不应产生更新审计或状态
        page.click("#updateApplyBtn")
        _t2_confirm_dialog(page, "应用更新", expect_title="应用程序更新", execute=False)
        logs = httpx.get(base + "/api/admin/audit", headers=api,
                         params={"action": "system.update.apply"}, timeout=10).json()
        assert not any(r.get("target") == "v999.0.0" for r in logs["items"])
        # 正确确认：下载会因测试源不可达而失败，不会替换代码
        page.click("#updateApplyBtn")
        _t2_confirm_dialog(page, "应用更新", expect_title="应用程序更新", wrong_phrase="更新")
        deadline = time.time() + 60
        status = {}
        while time.time() < deadline:
            status = httpx.get(base + "/api/system/update/status", headers=api, timeout=10).json()
            if status.get("state") in ("error", "cancelled", "failed"):
                break
            page.wait_for_timeout(300)
        assert status.get("state") in ("error", "cancelled", "failed"), status
        logs = httpx.get(base + "/api/admin/audit", headers=api,
                         params={"action": "system.update.apply"}, timeout=10).json()
        assert any(r.get("target") == "v999.0.0" for r in logs["items"])
        assert errors == [], f"控制台有 console 报错：{errors}"
    finally:
        feed.write_text(json.dumps([{
            "tag_name": "v0.0.1", "name": "v0.0.1", "draft": False, "prerelease": False,
            "body": "", "published_at": "", "html_url": "http://127.0.0.1:1/",
            "zipball_url": "http://127.0.0.1:1/never.zip",
        }]), encoding="utf-8")
        try:
            httpx.get(base + "/api/system/update/check?force=1", headers=api, timeout=10)
        except Exception:
            pass
        ctx.close()


def test_t2_danger_ui_my_collab_remove_agent_share_real_browser(browser, e2e_server):
    """真实浏览器：用户端小队移除成员、解绑智能体、撤销分享全链路。"""
    base = e2e_server["base"]
    api = e2e_server["api"]
    mname = "e2e-member-" + uuid.uuid4().hex[:5]
    r = httpx.post(base + "/api/users", headers=api, json={
        "username": mname, "password": "E2e-member-pass-2026", "role": "user"}, timeout=10)
    assert r.status_code == 200, r.text
    uid = r.json()["id"]
    r = httpx.post(base + "/api/squads", headers=api,
                   json={"name": "E2E小队-" + uuid.uuid4().hex[:5], "description": "协作 E2E"}, timeout=10)
    assert r.status_code == 200, r.text
    sid = r.json()["id"]
    r = httpx.post(base + f"/api/squads/{sid}/members", headers=api,
                   json={"username": mname, "role": "member"}, timeout=10)
    assert r.status_code == 200, r.text
    r = httpx.post(base + "/api/admin/agents", headers=api, json={
        "name": "E2E解绑智能体-" + uuid.uuid4().hex[:5], "system_prompt": "x", "visibility": "private"},
        timeout=10)
    assert r.status_code == 200, r.text
    aid = r.json()["id"]
    r = httpx.post(base + f"/api/squads/{sid}/agents", headers=api, json={"agent_id": aid}, timeout=10)
    assert r.status_code == 200, r.text
    ctx, page, errors = _open_app(browser, e2e_server)
    try:
        page.wait_for_selector("#squadsBtn", state="visible", timeout=20000)
        page.click("#squadsBtn")
        page.wait_for_selector("#collabModal", state="visible", timeout=10000)
        page.wait_for_selector(f'[data-squad-convs="{sid}"]', state="visible", timeout=15000)
        page.click(f'[data-squad-convs="{sid}"]')
        member_btn = f'[data-squad-member-remove="{sid}:{uid}"]'
        page.wait_for_selector(member_btn, state="visible", timeout=15000)
        page.click(member_btn)
        _t2_confirm_dialog(page, "移除成员", expect_title="移除小队成员", wrong_phrase="移除")
        detail = httpx.get(base + f"/api/squads/{sid}", headers=api, timeout=10).json()
        assert all(int(m["user_id"]) != uid for m in detail["members"])
        agent_btn = f'[data-squad-agent-remove="{sid}:{aid}"]'
        page.wait_for_selector(agent_btn, state="visible", timeout=15000)
        page.click(agent_btn)
        _t2_confirm_dialog(page, "解绑智能体", expect_title="解绑小队智能体", wrong_phrase="解绑")
        detail = httpx.get(base + f"/api/squads/{sid}", headers=api, timeout=10).json()
        assert all(int(a["id"]) != aid for a in detail["agents"])
        # 非法旧接口仍返回 409
        assert httpx.delete(base + f"/api/squads/{sid}/members/{uid}", headers=api,
                            timeout=10).status_code == 409
        assert httpx.delete(base + f"/api/squads/{sid}/agents/{aid}", headers=api,
                            timeout=10).status_code == 409

        page.click("#collabClose")
        page.wait_for_selector("#collabModal", state="hidden", timeout=10000)
        page.wait_for_selector("#modelSelect option", state="attached", timeout=25000)
        deadline = time.time() + 25
        while time.time() < deadline and not page.input_value("#modelSelect"):
            page.wait_for_timeout(200)
        page.fill("#messageInput", "分享撤销浏览器验收")
        page.press("#messageInput", "Enter")
        page.wait_for_selector("#shareChatBtn", state="visible", timeout=20000)
        page.click("#shareChatBtn")
        page.wait_for_selector("#myShareList", state="visible", timeout=10000)
        page.click("#doShare")
        revoke = page.locator("#myShareList [data-share-revoke]").first
        revoke.wait_for(state="visible", timeout=15000)
        share_id = revoke.get_attribute("data-share-revoke")
        revoke.click()
        _t2_confirm_dialog(page, "撤销分享", expect_title="撤销对话分享", wrong_phrase="撤销")
        page.wait_for_selector(f'[data-share-revoke="{share_id}"]', state="detached", timeout=15000)
        shares = httpx.get(base + "/api/shares", headers=api, timeout=10).json()["items"]
        assert all(str(s["id"]) != str(share_id) for s in shares)
        assert httpx.delete(base + f"/api/shares/{share_id}", headers=api,
                            timeout=10).status_code == 409
        logs = httpx.get(base + "/api/admin/audit", headers=api,
                         params={"action": "share.revoke"}, timeout=10).json()
        assert any(str(r.get("target")) == str(share_id) for r in logs["items"])
        assert errors == [], f"用户端有 console 报错：{errors}"
    finally:
        ctx.close()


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
        "platforms_dir": str(data_dir / "platforms"),
        "models_dir": str(data_dir / "models"),
        "llama_dir": str(data_dir / "platforms" / "llama.cpp"),
        "platform_endpoints": {"custom": f"http://127.0.0.1:{stub_port}"},
    }, ensure_ascii=False), encoding="utf-8")
    # 隔离的“工作台托管便携版 Ollama”：只放占位文件，供卸载/孤儿分片清理的真实浏览器用例使用
    ollama_dir = data_dir / "platforms" / "ollama"
    (ollama_dir / "bin").mkdir(parents=True, exist_ok=True)
    (ollama_dir / "ollama.exe").write_bytes(b"stub-ollama-exe")
    (ollama_dir / "bin" / "payload.bin").write_bytes(b"x" * 64)
    (data_dir / "models").mkdir(parents=True, exist_ok=True)
    (data_dir / "updates").mkdir(parents=True, exist_ok=True)
    (data_dir / "updates" / "feed.json").write_text(json.dumps([{
        "tag_name": "v0.0.1", "name": "v0.0.1", "draft": False, "prerelease": False,
        "body": "", "published_at": "", "html_url": "http://127.0.0.1:1/",
        "zipball_url": "http://127.0.0.1:1/never.zip",
    }]), encoding="utf-8")

    env = dict(os.environ)
    env["WORKBENCH_DATA"] = str(data_dir)
    env["WORKBENCH_SECRET"] = "e2e-secret-key-do-not-use-in-production"
    # 模型目录也指到临时目录，避免读到本机真实模型，本地与 CI 行为才一致
    env["WORKBENCH_MODELS"] = str(data_dir / "models")
    env["WORKBENCH_UPDATE_FEED_FILE"] = str(data_dir / "updates" / "feed.json")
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
        page.click(".nav-workspace[data-workspace='portal']")
        page.click("#workspaceSubnav [data-workspace-tab='org']")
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
        page.click(".nav-workspace[data-workspace='capability']")
        page.click("#workspaceSubnav [data-workspace-tab='tools']")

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


def _login_console(page, base: str, user: str = ADMIN, password: str = PASSWORD):
    page.goto(base + "/console/", wait_until="domcontentloaded")
    page.wait_for_selector("#loginForm", state="visible", timeout=20000)
    page.fill("#u", user)
    page.fill("#p", password)
    page.click("#loginBtn")
    page.wait_for_selector("#loginWrap", state="hidden", timeout=20000)
    page.wait_for_selector("#workspaceNav", state="visible", timeout=20000)
    _dismiss_onboarding(page, timeout=2)


def _ui03_shot(page, name: str):
    out = os.getenv("UI03_EVIDENCE_DIR")
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(out) / name), full_page=True)


def test_ui03_console_eight_workspaces_navigation_history_alias_search(browser, e2e_server):
    """T3：8 工作区侧栏、顶部子导航、前进后退、刷新恢复、旧 hash/别名、搜索、面包屑、收起展开。"""
    ctx, page, errors = _new_page(browser)
    base = e2e_server["base"]
    try:
        _login_console(page, base)
        assert page.locator("#navGroups .nav-workspace").count() == 8, "侧栏应只有 8 个工作区"
        labels = page.locator("#navGroups .nav-workspace .nav-workspace-title").all_inner_texts()
        assert labels == [
            "运行与诊断", "模型中心", "模型接入与路由", "AI 能力中心",
            "知识与内容资产", "用户与协作", "门户、安全与接入", "系统运维",
        ], f"工作区名称/顺序不符：{labels}"
        assert page.locator("#navSource").is_hidden(), "旧 39 页签源应隐藏，不应再平铺在侧栏"
        page.wait_for_selector("#workspaceNav", state="visible", timeout=15000)
        assert page.inner_text("#workspaceNavTitle") == "运行与诊断"
        assert page.locator("#workspaceSubnav .workspace-tab").count() == 4
        assert page.get_attribute("#workspaceSubnav .workspace-tab.active", "data-workspace-tab") == "overview"
        _ui03_shot(page, "ui03-desktop-overview.png")

        # 工作区切换 → 进入该工作区首个/上次页面
        page.click("#navGroups .nav-workspace[data-workspace='models']")
        page.wait_for_url("**/console/#models")
        page.wait_for_selector("#workspaceSubnav [data-workspace-tab='models'].active", timeout=10000)
        assert page.inner_text("#workspaceNavTitle") == "模型中心"
        assert page.locator("#workspaceSubnav .workspace-tab").count() == 4
        page.click("#workspaceSubnav [data-workspace-tab='downloads']")
        page.wait_for_url("**/console/#downloads")
        page.wait_for_selector("#workspaceSubnav [data-workspace-tab='downloads'].active", timeout=10000)
        _ui03_shot(page, "ui03-desktop-models-downloads.png")

        # 刷新恢复
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("#workspaceNav", state="visible", timeout=20000)
        page.wait_for_selector("#workspaceSubnav [data-workspace-tab='downloads'].active", timeout=15000)
        assert page.url.endswith("/console/#downloads")
        assert page.inner_text("#workspaceNavTitle") == "模型中心"

        # 浏览器前进/后退
        page.go_back()
        page.wait_for_url("**/console/#models")
        page.wait_for_selector("#workspaceSubnav [data-workspace-tab='models'].active", timeout=10000)
        page.go_forward()
        page.wait_for_url("**/console/#downloads")
        page.wait_for_selector("#workspaceSubnav [data-workspace-tab='downloads'].active", timeout=10000)

        # 旧中文别名深链 → 归一化到规范 hash
        page.goto(base + "/console/#%E6%A8%A1%E5%9E%8B%E4%BB%93%E5%BA%93", wait_until="domcontentloaded")
        page.wait_for_url("**/console/#models", timeout=20000)
        page.wait_for_selector("#workspaceSubnav [data-workspace-tab='models'].active", timeout=15000)
        assert page.inner_text("#workspaceNavTitle") == "模型中心"

        # 未知 hash → 回退首个有权限页
        page.goto(base + "/console/#no-such-tab-xyz", wait_until="domcontentloaded")
        page.wait_for_url("**/console/#overview", timeout=20000)
        page.wait_for_selector("#workspaceSubnav [data-workspace-tab='overview'].active", timeout=15000)

        # workspace/tab 路径形式 → 归一化到规范 hash
        page.goto(base + "/console/#routing/routes", wait_until="domcontentloaded")
        page.wait_for_url("**/console/#routes", timeout=20000)
        page.wait_for_selector("#workspaceSubnav [data-workspace-tab='routes'].active", timeout=15000)
        assert page.inner_text("#workspaceNavTitle") == "模型接入与路由"

        # 侧栏搜索：只在工作区内展开命中页，点击可直达并清空筛选
        page.fill("#navSearch", "备份")
        page.wait_for_selector("#navGroups.nav-filtering", timeout=5000)
        assert page.locator("#navGroups .workspace-search-hit[data-search-tab='backup']").is_visible()
        assert not page.locator("#navGroups .workspace-search-hit[data-search-tab='overview']").is_visible()
        page.click("#navGroups .workspace-search-hit[data-search-tab='backup']")
        page.wait_for_url("**/console/#backup")
        page.wait_for_selector("#workspaceSubnav [data-workspace-tab='backup'].active", timeout=15000)
        assert page.input_value("#navSearch") == ""
        assert page.inner_text("#workspaceNavTitle") == "系统运维"
        assert page.locator("#workspaceSubnav .workspace-tab").count() == 4

        # 面包屑工作区名返回工作区首页；子导航可收起/展开
        page.click("#workspaceSubnav [data-workspace-tab='audit']")
        page.wait_for_url("**/console/#audit")
        page.wait_for_selector("#workspaceSubnav [data-workspace-tab='audit'].active", timeout=10000)
        page.click("#crumbGroup")
        page.wait_for_url("**/console/#backup")
        page.wait_for_selector("#workspaceSubnav [data-workspace-tab='backup'].active", timeout=10000)
        page.click("#workspaceNavToggle")
        page.wait_for_selector("#workspaceNav.collapsed", timeout=5000)
        assert page.locator("#workspaceSubnav").is_hidden()
        assert page.get_attribute("#workspaceNavToggle", "aria-expanded") == "false"
        page.click("#workspaceNavToggle")
        page.wait_for_selector("#workspaceNav:not(.collapsed)", timeout=5000)
        assert page.locator("#workspaceSubnav").is_visible()
        _ui03_shot(page, "ui03-desktop-ops-backup.png")

        assert errors == [], f"控制台有 console 报错：{errors}"
    finally:
        ctx.close()


def test_ui03_restricted_admin_navigation_and_deeplink_permission(browser, e2e_server):
    """T3：受限管理员只看到有权限的工作区/页面；直接深链显示需要权限且不加载业务数据；API 仍 403。"""
    base, headers = e2e_server["base"], e2e_server["api"]
    suffix = uuid.uuid4().hex[:8]
    username = f"ui03-restricted-{suffix}"
    password = "Ui03-pass-2026"
    r = httpx.post(base + "/api/users/roles", headers=headers,
                   json={"name": f"UI03 仅概览 {suffix}", "permissions": ["overview"]}, timeout=10)
    assert r.status_code == 200, f"创建角色失败：{r.status_code} {r.text}"
    role_id = r.json()["id"]
    r = httpx.post(base + "/api/users", headers=headers,
                   json={"username": username, "password": password, "role": "admin", "admin_role_id": role_id},
                   timeout=10)
    assert r.status_code == 200, f"创建受限管理员失败：{r.status_code} {r.text}"

    ctx, page, errors = _new_page(browser)
    forbidden: list[str] = []
    page.on("response", lambda res: forbidden.append(res.url) if res.status == 403 else None)
    try:
        _login_console(page, base, username, password)
        visible_workspaces = page.locator("#navGroups .nav-workspace:visible .nav-workspace-title").all_inner_texts()
        assert visible_workspaces == ["运行与诊断"], f"受限管理员侧栏应只剩有权限的工作区：{visible_workspaces}"
        sub_tabs = page.locator("#workspaceSubnav .workspace-tab").evaluate_all(
            "els => els.map(el => el.dataset.workspaceTab)")
        assert sub_tabs == ["overview", "diagnose", "perf"], f"子导航只应显示有权限页：{sub_tabs}"

        backup_requests: list[str] = []
        page.on("request", lambda req: backup_requests.append(req.url) if "/api/system/backup" in req.url else None)
        page.goto(base + "/console/#backup", wait_until="domcontentloaded")
        page.wait_for_selector("#pane-no-permission", state="visible", timeout=20000)
        _dismiss_onboarding(page, timeout=2)
        assert "#backup" in page.url
        title = page.inner_text("#noPermTitle")
        desc = page.inner_text("#noPermDesc")
        assert "需要权限" in title and "备份与恢复" in title, f"无权限标题不符：{title!r}"
        assert "backup" in desc and "服务端拒绝" in desc, f"无权限说明应写明权限模块：{desc!r}"
        page.wait_for_timeout(800)
        assert backup_requests == [], f"无权限深链不应加载业务数据：{backup_requests}"
        assert page.locator("#workspaceSubnav .workspace-tab").count() == 0
        _ui03_shot(page, "ui03-restricted-no-permission.png")

        # 返回可用工作区按钮
        page.click("#noPermBack")
        page.wait_for_url("**/console/#overview")
        page.wait_for_selector("#workspaceSubnav [data-workspace-tab='overview'].active", timeout=15000)
        assert page.locator("#pane-no-permission").is_hidden()

        # 后端授权边界不因导航迁移扩大：概览 200，备份 403（Bearer 与 Cookie 入口都走同一权限判定）
        login = httpx.post(base + "/api/auth/login", json={"username": username, "password": password}, timeout=10)
        assert login.status_code == 200, login.text
        rh = {"Authorization": "Bearer " + login.json()["access_token"]}
        assert httpx.get(base + "/api/admin/overview", headers=rh, timeout=10).status_code == 200
        denied = httpx.get(base + "/api/system/backup", headers=rh, timeout=10)
        assert denied.status_code == 403, f"受限管理员访问备份接口应 403：{denied.status_code} {denied.text}"

        assert errors == [], f"控制台有 console 报错：{errors}；403 URLs={forbidden}"
    finally:
        ctx.close()


def test_ui03_mobile_workspace_drawer_and_subnav(browser, e2e_server):
    """T3：移动端抽屉显示 8 工作区，工作区子导航横向可用，无页面横向溢出。"""
    base = e2e_server["base"]
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True, locale="zh-CN")
    page = ctx.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        _login_console(page, base)
        assert page.is_visible("#navToggle"), "移动端应显示打开导航按钮"
        assert not page.is_visible("#tabs"), "移动端侧栏默认应收起"
        page.click("#navToggle")
        page.wait_for_selector("body.nav-open", timeout=5000)
        assert page.is_visible("#tabs")
        assert page.locator("#navGroups .nav-workspace").count() == 8
        box = page.locator("#tabs").bounding_box()
        assert box and box["width"] <= 390, f"抽屉宽度超过视口：{box}"
        _ui03_shot(page, "ui03-mobile-drawer.png")

        page.click("#navGroups .nav-workspace[data-workspace='capability']")
        page.wait_for_url("**/console/#agents")
        page.wait_for_selector("#workspaceSubnav [data-workspace-tab='agents'].active", timeout=15000)
        page.wait_for_selector("body:not(.nav-open)", timeout=5000)
        assert page.inner_text("#workspaceNavTitle") == "AI 能力中心"
        assert page.locator("#workspaceSubnav .workspace-tab").count() == 7
        metrics = page.evaluate(
            "() => { const sub = document.querySelector('#workspaceSubnav');"
            " const r = sub.getBoundingClientRect();"
            " return { scrollW: sub.scrollWidth, clientW: sub.clientWidth,"
            " docW: document.documentElement.scrollWidth, winW: window.innerWidth,"
            " left: r.left, right: r.right }; }"
        )
        assert metrics["docW"] <= metrics["winW"] + 2, f"移动端页面横向溢出：{metrics}"
        assert metrics["left"] >= -1 and metrics["right"] <= metrics["winW"] + 1, f"子导航超出视口：{metrics}"
        assert metrics["scrollW"] > metrics["clientW"], f"移动端子导航应可横向滚动：{metrics}"
        page.click("#workspaceSubnav [data-workspace-tab='market']")
        page.wait_for_url("**/console/#market")
        page.wait_for_selector("#workspaceSubnav [data-workspace-tab='market'].active", timeout=10000)
        page.click("#workspaceNavToggle")
        page.wait_for_selector("#workspaceNav.collapsed", timeout=5000)
        assert page.locator("#workspaceSubnav").is_hidden()
        _ui03_shot(page, "ui03-mobile-capability.png")

        assert errors == [], f"移动端控制台有 console 报错：{errors}"
    finally:
        ctx.close()


def test_ui03_all_39_pages_open_within_eight_workspaces(browser, e2e_server):
    """T3：管理员的 39 个页面都能通过所属工作区子导航打开，归属唯一、路由正确、页面数据区可见。"""
    base = e2e_server["base"]
    expected = [
        ("observe", ["overview", "requests", "diagnose", "perf"]),
        ("models", ["models", "downloads", "deploy", "cluster"]),
        ("routing", ["providers", "routes", "smart"]),
        ("capability", ["agents", "skills", "tools", "presets", "prompts", "market", "plugins"]),
        ("knowledge", ["kb", "library", "memory", "parsing"]),
        ("people", ["users", "partners", "squads", "announcements", "tickets", "conv-shares"]),
        ("portal", ["org", "front", "moderation", "auth", "api", "network", "websearch"]),
        ("ops", ["backup", "audit", "database", "share"]),
    ]
    ctx, page, errors = _new_page(browser)
    try:
        _login_console(page, base)
        opened: list[str] = []
        def dismiss_if_wizard():
            if page.locator("#obWizardModal.open").count():
                _dismiss_onboarding(page, timeout=3)
        for key, tabs in expected:
            dismiss_if_wizard()
            page.click(f"#navGroups .nav-workspace[data-workspace='{key}']")
            page.wait_for_selector(f"#workspaceNav[data-workspace='{key}']", timeout=10000)
            sub = page.locator("#workspaceSubnav .workspace-tab").evaluate_all(
                "els => els.map(el => el.dataset.workspaceTab)")
            assert sub == tabs, f"{key} 子导航页签不符：{sub}"
            for tab in tabs:
                dismiss_if_wizard()
                page.click(f"#workspaceSubnav [data-workspace-tab='{tab}']")
                page.wait_for_url(f"**/console/#{tab}", timeout=15000)
                page.wait_for_selector(f"#pane-{tab}:not([hidden])", state="visible", timeout=20000)
                active = page.locator("#workspaceSubnav .workspace-tab.active")
                assert active.count() == 1
                assert active.get_attribute("data-workspace-tab") == tab
                assert page.locator("#workspaceNav").get_attribute("data-workspace") == key
                assert page.inner_text("#crumbName").strip() == active.inner_text().strip()
                visible_panes = page.locator("main .tab-pane:visible").count()
                assert visible_panes == 1, f"{tab} 可见页面数量异常：{visible_panes}"
                opened.append(tab)
        assert len(opened) == len(set(opened)) == 39
        assert errors == [], f"39 页巡检有 console 报错：{errors}"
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


def _t2_confirm_dialog(page, phrase: str, *, expect_title: str = "", execute: bool = True,
                       wrong_phrase: str = "", expect_text: str = ""):
    page.wait_for_selector(".dg-overlay #dgTitle", state="visible", timeout=15000)
    if expect_title:
        deadline = time.time() + 15
        while time.time() < deadline:
            cur = page.inner_text("#dgTitle")
            if expect_title in cur:
                break
            # 预览失败时弹窗不会进入短语输入，直接报错便于定位服务端原因
            if "失败" in cur or "无法" in cur:
                raise AssertionError(f"危险操作预览失败：{cur} {page.inner_text('.dg-overlay')[:300]}")
            page.wait_for_timeout(150)
        else:
            raise AssertionError(f"危险操作标题未出现「{expect_title}」：{page.inner_text('#dgTitle')}")
    page.wait_for_selector("#dgPhrase", state="visible", timeout=15000)
    if expect_text:
        deadline = time.time() + 10
        body = ""
        while time.time() < deadline:
            body = page.inner_text(".dg-overlay")
            if expect_text in body:
                break
            page.wait_for_timeout(150)
        else:
            raise AssertionError(f"确认弹窗缺少预期预览内容「{expect_text}」：{body[:400]}")
    assert page.is_visible("#dgPhrase")
    assert page.get_attribute("#dgConfirm", "disabled") is not None
    if wrong_phrase:
        page.fill("#dgPhrase", wrong_phrase)
        page.wait_for_timeout(350)
        assert page.is_disabled("#dgConfirm"), "错误确认短语不应启用执行按钮"
    page.fill("#dgPhrase", phrase)
    deadline = time.time() + 15
    while time.time() < deadline and page.is_disabled("#dgConfirm"):
        page.wait_for_timeout(120)
    assert not page.is_disabled("#dgConfirm")
    if execute:
        page.click("#dgConfirm")
        page.wait_for_selector(".dg-overlay", state="detached", timeout=20000)
    else:
        page.click("#dgCancel")
        page.wait_for_selector(".dg-overlay", state="detached", timeout=10000)


def test_t2_danger_ui_cluster_delete_real_browser(browser, e2e_server):
    """真实浏览器：集群节点/模型池删除按钮 -> ConfirmDanger 预览 -> 短语 -> 执行 -> 审计。"""
    base = e2e_server["base"]
    api = e2e_server["api"]
    node = httpx.post(base + "/api/admin/cluster/nodes", headers=api, json={
        "name": "e2e-node-" + uuid.uuid4().hex[:5], "base_url": "http://127.0.0.1:19991/v1",
    }, timeout=10).json()["node"]
    pool = httpx.post(base + "/api/admin/cluster/pools", headers=api, json={
        "name": "e2e-pool-" + uuid.uuid4().hex[:5], "strategy": "round_robin",
        "members": [{"node_id": node["id"], "remote_model": "m", "weight": 1}],
    }, timeout=10).json()["pool"]
    ctx, page, errors = _new_page(browser)
    try:
        _login_console(page, base)
        page.goto(base + "/console/#cluster", wait_until="domcontentloaded")
        page.wait_for_selector("#pane-cluster", state="visible", timeout=20000)
        page.wait_for_timeout(800)
        _dismiss_onboarding(page, timeout=4)
        del_node = f'[data-cluster-node-del="{node["id"]}"]'
        page.wait_for_selector(del_node, state="visible", timeout=20000)
        page.click(del_node)
        _t2_confirm_dialog(page, "删除节点", expect_title="删除集群节点")
        del_pool = f'[data-cluster-pool-del="{pool["id"]}"]'
        page.wait_for_selector(del_pool, state="visible", timeout=20000)
        page.click(del_pool)
        _t2_confirm_dialog(page, "删除模型池", expect_title="删除模型池")
        snap = httpx.get(base + "/api/admin/cluster", headers=api, timeout=10).json()
        assert all(x["id"] != node["id"] for x in snap["nodes"])
        assert all(x["id"] != pool["id"] for x in snap["pools"])
        assert errors == [], f"控制台有 console 报错：{errors}"
    finally:
        ctx.close()


def test_t2_danger_ui_update_storage_retention_real_browser(browser, e2e_server):
    """真实浏览器：更新回滚/存储目录弹出 ConfirmDanger 后取消；过期文件清理完整确认执行。"""
    base = e2e_server["base"]
    data_dir = Path(e2e_server["data_dir"])
    token, _ = _api_login(base)
    ctx, page, errors = _new_page(browser)
    try:
        _login_console(page, base)
        # 造一个真实备份文件，让更新面板显示回滚入口；点开确认弹窗后取消，不真的替换代码
        backups = data_dir / "updates" / "backups"
        backups.mkdir(parents=True, exist_ok=True)
        (backups / "workbench-0.0.1-20260101-000000.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        page.goto(base + "/console/#deploy", wait_until="domcontentloaded")
        page.wait_for_selector("#pane-deploy", state="visible", timeout=20000)
        page.wait_for_timeout(800)
        _dismiss_onboarding(page, timeout=4)
        page.wait_for_selector("#updateRollbackBtn", state="visible", timeout=20000)
        page.click("#updateRollbackBtn")
        _t2_confirm_dialog(page, "回滚版本", expect_title="回滚", execute=False)
        # 存储目录保存 -> 确认弹窗 -> 取消，配置不变
        token_h = {"Authorization": "Bearer " + token}
        before = httpx.get(base + "/api/system/storage", headers=token_h, timeout=10).json()
        page.wait_for_selector("#storageSave", state="visible", timeout=15000)
        page.click("#storageSave")
        _t2_confirm_dialog(page, "修改存储目录", expect_title="修改存储目录", execute=False)
        after = httpx.get(base + "/api/system/storage", headers=token_h, timeout=10).json()
        assert after["models_dir"] == before["models_dir"]

        # 备份页：清理过期生成文件完整确认执行（当前无过期文件，安全）
        page.goto(base + "/console/#backup", wait_until="domcontentloaded")
        page.wait_for_selector("#pane-backup", state="visible", timeout=20000)
        page.wait_for_timeout(800)
        _dismiss_onboarding(page, timeout=4)
        page.wait_for_selector("#runRetentionBtn", state="visible", timeout=20000)
        page.click("#runRetentionBtn")
        _t2_confirm_dialog(page, "清理过期文件", expect_title="清理过期生成文件")
        assert errors == [], f"控制台有 console 报错：{errors}"
    finally:
        ctx.close()


def test_t2_danger_ui_tool_service_front_icon_real_browser(browser, e2e_server):
    """真实浏览器：工具服务删除、自定义前台图标删除走 ConfirmDanger 完整执行。"""
    base = e2e_server["base"]
    api = e2e_server["api"]
    sid = "svc-e2e-" + uuid.uuid4().hex[:5]
    cfg = httpx.get(base + "/api/admin/image/config", headers=api, timeout=10).json()["config"]
    rows = []
    for x in cfg.get("services") or []:
        y = {k: x[k] for k in ("id", "name", "provider", "base_url", "model", "enabled", "priority", "tier")
             if k in x}
        y["base_url"] = y.get("base_url") or "http://127.0.0.1:19999/v1"
        y["provider"] = y.get("provider") or "openai"
        rows.append(y)
    rows.append({"id": sid, "name": "E2E待删服务", "provider": "sdwebui",
                 "base_url": "http://127.0.0.1:19999/v1", "model": "", "enabled": True, "priority": 2})
    r = httpx.post(base + "/api/admin/image/config", headers=api, json={"services": rows}, timeout=10)
    if r.status_code != 200:
        # 默认配置字段不完整时，先通过单个服务写入再取回完整服务池
        httpx.post(base + "/api/admin/image/config", headers=api,
                   json={"provider": "sdwebui", "base_url": "http://127.0.0.1:19996/v1"}, timeout=10)
        cfg = httpx.get(base + "/api/admin/image/config", headers=api, timeout=10).json()["config"]
        rows = []
        for x in cfg.get("services") or []:
            y = {k: x[k] for k in ("id", "name", "provider", "base_url", "model", "enabled", "priority", "tier")
                 if k in x}
            y["base_url"] = y.get("base_url") or "http://127.0.0.1:19999/v1"
            rows.append(y)
        rows.append({"id": sid, "name": "E2E待删服务", "provider": "sdwebui",
                     "base_url": "http://127.0.0.1:19999/v1", "model": "", "enabled": True, "priority": 2})
        r = httpx.post(base + "/api/admin/image/config", headers=api, json={"services": rows}, timeout=10)
    assert r.status_code == 200, r.text
    png = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    icon = httpx.post(base + "/api/admin/front-icons", headers=api,
                      json={"name": "E2E临时图标", "data": png}, timeout=10).json()
    iid = icon["id"]
    ctx, page, errors = _new_page(browser)
    try:
        _login_console(page, base)
        page.goto(base + "/console/#tools", wait_until="domcontentloaded")
        page.wait_for_selector("#pane-tools", state="visible", timeout=20000)
        page.wait_for_timeout(800)
        _dismiss_onboarding(page, timeout=4)
        page.click("#pane-tools .ui-subtabs [data-ui-group='create']")
        sel = f'[data-svc-del="img:{sid}"]'
        page.wait_for_selector(sel, state="visible", timeout=20000)
        page.click(sel)
        _t2_confirm_dialog(page, "删除服务", expect_title="删除生图工具服务")
        left = httpx.get(base + "/api/admin/image/config", headers=api, timeout=10).json()["config"]["services"]
        assert all(x["id"] != sid for x in left)

        page.goto(base + "/console/#front", wait_until="domcontentloaded")
        page.wait_for_selector("#pane-front", state="visible", timeout=20000)
        page.wait_for_timeout(800)
        _dismiss_onboarding(page, timeout=4)
        edit = page.locator("[data-front-icon-edit]").first
        edit.wait_for(state="visible", timeout=20000)
        edit.click()
        page.wait_for_selector("#frontIconModal", state="visible", timeout=10000)
        dsel = f'[data-front-icon-del="{iid}"]'
        page.wait_for_selector(dsel, state="visible", timeout=10000)
        page.click(dsel)
        _t2_confirm_dialog(page, "删除图标", expect_title="删除自定义前台图标")
        icons = httpx.get(base + "/api/admin/front-features", headers=api, timeout=10).json()["icons"]
        assert all(x["id"] != iid for x in icons)
        assert errors == [], f"控制台有 console 报错：{errors}"
    finally:
        ctx.close()


def test_t2_danger_ui_attachment_delete_real_browser(browser, e2e_server):
    """真实浏览器：用户端附件移除 -> ConfirmDanger 预览/错误短语/取消无副作用/正确执行/刷新/审计/旧 API。"""
    base, api = e2e_server["base"], e2e_server["api"]
    ctx, page, errors = _open_app(browser, e2e_server)
    try:
        page.wait_for_selector("#modelSelect option", state="attached", timeout=25000)
        uploaded: list[int] = []

        def _capture(resp):
            try:
                if resp.url.endswith("/api/chat/files/queue") and resp.status == 200:
                    data = resp.json()
                    fid = data.get("id") or (data.get("file") or {}).get("id")
                    if fid:
                        uploaded.append(int(fid))
            except Exception:
                pass

        page.on("response", _capture)
        page.set_input_files("#fileInput", {
            "name": "e2e-待删附件.txt", "mimeType": "text/plain",
            "buffer": b"delete me through confirm danger\nsecond line",
        })
        page.wait_for_selector("#attachList .attach-card", state="visible", timeout=15000)
        _wait_text(page, "#attachList", "已解析", timeout=30)
        deadline = time.time() + 15
        while time.time() < deadline and not uploaded:
            page.wait_for_timeout(150)
        assert uploaded, "没有捕获到附件上传返回的 id"
        fid = uploaded[-1]
        assert httpx.get(base + f"/api/chat/files/{fid}/status", headers=api, timeout=10).status_code == 200

        # 取消：弹窗关闭，附件卡片和后端记录都保留
        page.click("#attachList .attach-remove")
        _t2_confirm_dialog(page, "删除附件", expect_title="删除聊天附件", execute=False)
        assert page.locator("#attachList .attach-card").count() == 1
        assert httpx.get(base + f"/api/chat/files/{fid}/status", headers=api, timeout=10).status_code == 200

        # 错误短语禁用，正确短语执行
        page.click("#attachList .attach-remove")
        _t2_confirm_dialog(page, "删除附件", expect_title="删除聊天附件", wrong_phrase="删除")
        page.wait_for_selector("#attachList .attach-card", state="detached", timeout=15000)
        assert httpx.get(base + f"/api/chat/files/{fid}/status", headers=api, timeout=10).status_code == 404
        old = httpx.delete(base + f"/api/chat/files/{fid}", headers=api, timeout=10)
        assert old.status_code == 409 and old.json()["code"] == "danger_confirmation_required"
        logs = httpx.get(base + "/api/admin/audit", headers=api,
                         params={"action": "chat.file.delete"}, timeout=10).json()
        assert any(r.get("target") == f"file:{fid}" for r in logs["items"])

        # 刷新页面后状态保持（没有复活附件，也不会再出现卡片）
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("#appView", state="visible", timeout=25000)
        page.wait_for_timeout(600)
        assert page.locator("#attachList .attach-card").count() == 0
        assert httpx.get(base + f"/api/chat/files/{fid}/status", headers=api, timeout=10).status_code == 404
        assert errors == [], f"用户端附件删除有 console 报错：{errors}"
    finally:
        ctx.close()


def test_t2_danger_ui_console_requests_clear_real_browser(browser, e2e_server):
    """真实浏览器：控制台调用记录清理入口（原 API-only）走 ConfirmDanger 完整流程。"""
    base, api = e2e_server["base"], e2e_server["api"]
    # 在隔离测试库里造一条调用记录，避免依赖其他用例是否先跑
    dbs = sorted(Path(e2e_server["data_dir"]).glob("*.db"))
    assert dbs, "隔离数据目录没有数据库文件"
    trace = "e2e-clear-" + uuid.uuid4().hex[:8]
    with sqlite3.connect(dbs[0]) as conn:
        conn.execute(
            "INSERT INTO requests(trace_id,user_id,status,provider,model,created_at) VALUES(?,?,?,?,?,?)",
            (trace, 1, "ok", "local", "e2e-model", time.time()))
        conn.commit()
    before = httpx.get(base + "/api/admin/requests", headers=api, timeout=10).json()["total"]
    assert before > 0, "没有可用于清理的调用记录"
    ctx, page, errors = _new_page(browser)
    try:
        _login_console(page, base)
        page.goto(base + "/console/#requests", wait_until="domcontentloaded")
        page.wait_for_selector("#pane-requests", state="visible", timeout=20000)
        page.wait_for_timeout(800)
        _dismiss_onboarding(page, timeout=4)
        page.wait_for_selector("#reqClearBtn", state="visible", timeout=20000)
        page.select_option("#reqClearDays", "0")
        # 取消无副作用
        page.click("#reqClearBtn")
        _t2_confirm_dialog(page, "清理调用记录", expect_title="清理调用记录", execute=False)
        assert httpx.get(base + "/api/admin/requests", headers=api, timeout=10).json()["total"] > 0
        # 错误短语禁用，正确执行（清理全部）
        page.click("#reqClearBtn")
        _t2_confirm_dialog(page, "清理调用记录", expect_title="清理调用记录", wrong_phrase="清理")
        deadline = time.time() + 10
        while time.time() < deadline:
            if httpx.get(base + "/api/admin/requests", headers=api, timeout=10).json()["total"] == 0:
                break
            page.wait_for_timeout(200)
        assert httpx.get(base + "/api/admin/requests", headers=api, timeout=10).json()["total"] == 0
        logs = httpx.get(base + "/api/admin/audit", headers=api,
                         params={"action": "admin.requests.clear"}, timeout=10).json()
        assert any(r.get("target") == "before_days=0" for r in logs["items"])
        # 旧 API 直接绕过失败
        old = httpx.delete(base + "/api/admin/requests", headers=api, params={"before_days": 0}, timeout=10)
        assert old.status_code == 409 and old.json()["code"] == "danger_confirmation_required"
        # 刷新后列表仍为空
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("#pane-requests", state="visible", timeout=20000)
        page.wait_for_timeout(800)
        _dismiss_onboarding(page, timeout=4)
        body = _wait_text(page, "#reqRows", "没有匹配", timeout=15)
        assert "没有匹配" in body, body[:120]
        unexpected = [e for e in errors if "502" not in e]
        assert unexpected == [], f"控制台调用记录清理有 console 报错：{unexpected}"
    finally:
        ctx.close()


def test_t2_danger_ui_console_auth_secret_clear_real_browser(browser, e2e_server):
    """真实浏览器：控制台登录方式密钥清除（原 API-only）走 ConfirmDanger，并要求刷新后仍生效。"""
    base, api = e2e_server["base"], e2e_server["api"]
    cfg_path = Path(e2e_server["data_dir"]) / "auth_providers.json"
    old_raw = cfg_path.read_text("utf-8") if cfg_path.exists() else None
    old_data = json.loads(old_raw) if old_raw else {}
    data = dict(old_data)
    entry = dict(data.get("qq") or {})
    entry.update({"client_id": "e2e-client-id", "client_secret": "e2e-secret-value",
                  "redirect_uri": "http://127.0.0.1/callback", "enabled": False})
    data["qq"] = entry
    cfg_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    ctx, page, errors = _new_page(browser)
    try:
        _login_console(page, base)
        page.goto(base + "/console/#auth", wait_until="domcontentloaded")
        page.wait_for_selector("#pane-auth", state="visible", timeout=20000)
        page.wait_for_timeout(900)
        _dismiss_onboarding(page, timeout=4)
        btn = '[data-auth-secret-clear="qq:client_secret"]'
        page.wait_for_selector(btn, state="visible", timeout=20000)
        # 取消无副作用
        page.click(btn)
        _t2_confirm_dialog(page, "清除登录密钥", expect_title="清除登录方式密钥", execute=False)
        assert page.locator(btn).count() == 1
        raw_now = json.loads(cfg_path.read_text("utf-8"))
        assert raw_now["qq"].get("client_secret")
        # 错误短语禁用，正确执行
        page.click(btn)
        _t2_confirm_dialog(page, "清除登录密钥", expect_title="清除登录方式密钥", wrong_phrase="清除")
        page.wait_for_selector(btn, state="detached", timeout=15000)
        raw_after = json.loads(cfg_path.read_text("utf-8"))
        assert not raw_after["qq"].get("client_secret")
        old = httpx.delete(base + "/api/admin/auth-providers/qq/secret/client_secret", headers=api, timeout=10)
        assert old.status_code == 409 and old.json()["code"] == "danger_confirmation_required"
        logs = httpx.get(base + "/api/admin/audit", headers=api,
                         params={"action": "auth_config.qq.clear_secret"}, timeout=10).json()
        assert any(r.get("target") == "client_secret" for r in logs["items"])
        # 刷新后清除状态保持
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("#pane-auth", state="visible", timeout=20000)
        page.wait_for_selector('.auth-card[data-auth-card="qq"]', state="visible", timeout=20000)
        page.wait_for_timeout(300)
        assert page.locator(btn).count() == 0
        unexpected = [e for e in errors if "502" not in e]
        assert unexpected == [], f"控制台密钥清除有 console 报错：{unexpected}"
    finally:
        if old_raw is None:
            cfg_path.unlink(missing_ok=True)
        else:
            cfg_path.write_text(old_raw, "utf-8")
        ctx.close()




def test_t2_danger_ui_console_backup_delete_real_browser(browser, e2e_server):
    """真实浏览器：备份页删除真实备份包入口走 ConfirmDanger，含唯一备份警示、取消/错短语/执行/审计/旧 API。"""
    base, api = e2e_server["base"], e2e_server["api"]
    data_dir = Path(e2e_server["data_dir"])
    backup_dir = data_dir / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    name = "e2e-backup-" + uuid.uuid4().hex[:6] + ".zip"
    path = backup_dir / name
    path.write_bytes(b"PK\x05\x06" + b"\x00" * 18)
    ctx, page, errors = _new_page(browser)
    try:
        _login_console(page, base)
        page.goto(base + "/console/#backup", wait_until="domcontentloaded")
        page.wait_for_selector("#pane-backup", state="visible", timeout=20000)
        page.wait_for_timeout(800)
        _dismiss_onboarding(page, timeout=4)
        btn = f'[data-bdel="{name}"]'
        page.wait_for_selector(btn, state="visible", timeout=20000)
        page.click(btn)
        _t2_confirm_dialog(page, "删除备份", expect_title="删除备份包", execute=False,
                           expect_text="当前唯一的整库备份")
        assert path.exists()
        page.click(btn)
        _t2_confirm_dialog(page, "删除备份", expect_title="删除备份包", wrong_phrase="删除")
        page.wait_for_selector(btn, state="detached", timeout=15000)
        assert not path.exists()
        old = httpx.delete(base + f"/api/system/backups/{name}", headers=api, timeout=10)
        assert old.status_code == 409 and old.json()["code"] == "danger_confirmation_required"
        logs = httpx.get(base + "/api/admin/audit", headers=api,
                         params={"action": "system.backup.delete"}, timeout=10).json()
        assert any(r.get("target") == name for r in logs["items"])
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("#pane-backup", state="visible", timeout=20000)
        page.wait_for_timeout(700)
        _dismiss_onboarding(page, timeout=4)
        assert page.locator(btn).count() == 0
        unexpected = [e for e in errors if "502" not in e]
        assert unexpected == [], f"备份删除有 console 报错：{unexpected}"
    finally:
        path.unlink(missing_ok=True)
        ctx.close()


def test_t2_danger_ui_console_share_delete_real_browser(browser, e2e_server):
    """真实浏览器：分享包页删除入口走 ConfirmDanger，含取消/错短语/执行/刷新/审计/旧 API。"""
    base, api = e2e_server["base"], e2e_server["api"]
    data_dir = Path(e2e_server["data_dir"])
    share_dir = data_dir / "shares"
    share_dir.mkdir(parents=True, exist_ok=True)
    name = "e2e-share-" + uuid.uuid4().hex[:6] + ".zip"
    path = share_dir / name
    path.write_bytes(b"PK\x05\x06" + b"\x00" * 18)
    ctx, page, errors = _new_page(browser)
    try:
        _login_console(page, base)
        page.goto(base + "/console/#share", wait_until="domcontentloaded")
        page.wait_for_selector("#pane-share", state="visible", timeout=20000)
        page.wait_for_timeout(800)
        _dismiss_onboarding(page, timeout=4)
        btn = f'[data-share-delete="{name}"]'
        page.wait_for_selector(btn, state="visible", timeout=20000)
        page.click(btn)
        _t2_confirm_dialog(page, "删除分享包", expect_title="删除分享包", execute=False)
        assert path.exists()
        page.click(btn)
        _t2_confirm_dialog(page, "删除分享包", expect_title="删除分享包", wrong_phrase="删除")
        page.wait_for_selector(btn, state="detached", timeout=15000)
        assert not path.exists()
        old = httpx.delete(base + f"/api/system/shares/{name}", headers=api, timeout=10)
        assert old.status_code == 409 and old.json()["code"] == "danger_confirmation_required"
        logs = httpx.get(base + "/api/admin/audit", headers=api,
                         params={"action": "system.share.delete"}, timeout=10).json()
        assert any(r.get("target") == name for r in logs["items"])
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("#pane-share", state="visible", timeout=20000)
        page.wait_for_timeout(700)
        _dismiss_onboarding(page, timeout=4)
        assert page.locator(btn).count() == 0
        unexpected = [e for e in errors if "502" not in e]
        assert unexpected == [], f"分享包删除有 console 报错：{unexpected}"
    finally:
        path.unlink(missing_ok=True)
        ctx.close()


def test_t2_batch7_clear_messages_real_browser(browser, e2e_server):
    """真实浏览器：用户端“清空消息”按钮完整闭环（预览/错短语/取消/执行/刷新/审计/旧 API 拒绝）。"""
    base, api = e2e_server["base"], e2e_server["api"]
    ctx, page, errors = _open_app(browser, e2e_server)
    try:
        page.wait_for_selector("#modelSelect option", state="attached", timeout=25000)
        deadline = time.time() + 25
        while time.time() < deadline and not page.input_value("#modelSelect"):
            page.wait_for_timeout(200)
        assert page.input_value("#modelSelect"), "模型下拉一直没选中任何模型"
        _disable_agent(page)
        prompt = "清空消息浏览器验收-" + uuid.uuid4().hex[:5]
        page.fill("#messageInput", prompt)
        page.press("#messageInput", "Enter")
        _wait_text(page, "#messages", "".join(REPLY_CHUNKS), timeout=30)
        page.wait_for_selector("#clearMessagesBtn", state="visible", timeout=15000)
        page.wait_for_url("**/chat/*", timeout=15000)
        cid = int(page.url.rstrip("/").split("/")[-1])
        before = page.locator("#messages .msg").count()
        assert before >= 2, f"发送后消息数异常：{before}"

        # 打开弹窗核对预览内容、错误短语禁用，然后取消
        page.click("#clearMessagesBtn")
        page.wait_for_selector(".dg-overlay #dgTitle", state="visible", timeout=15000)
        _wait_text(page, ".dg-overlay", f"会话 #{cid}", timeout=15)
        page.wait_for_selector("#dgPhrase", state="visible", timeout=15000)
        overlay = page.inner_text(".dg-overlay")
        assert "全部" in overlay and "条消息" in overlay
        assert "无法恢复" in overlay
        assert page.get_attribute("#dgConfirm", "disabled") is not None
        page.fill("#dgPhrase", "清空")
        page.wait_for_timeout(350)
        assert page.is_disabled("#dgConfirm"), "错误短语不应启用确认按钮"
        page.click("#dgCancel")
        page.wait_for_selector(".dg-overlay", state="detached", timeout=10000)
        assert page.locator("#messages .msg").count() == before
        msgs = httpx.get(base + f"/api/chat/conversations/{cid}/messages", headers=api, timeout=10).json()
        assert len(msgs["items"]) == before

        # 正确流程执行
        page.click("#clearMessagesBtn")
        _t2_confirm_dialog(page, "清空会话消息", expect_title="清空会话消息",
                           wrong_phrase="清空", expect_text="无法恢复")
        deadline = time.time() + 15
        while time.time() < deadline and page.locator("#messages .msg").count() != 0:
            page.wait_for_timeout(150)
        assert page.locator("#messages .msg").count() == 0, "执行后消息未从页面清空"
        _wait_text(page, "#currentMeta", "0 条消息", timeout=15)
        msgs = httpx.get(base + f"/api/chat/conversations/{cid}/messages", headers=api, timeout=10).json()
        assert msgs["items"] == []
        convs = httpx.get(base + "/api/chat/conversations", headers=api, timeout=10).json()["items"]
        assert any(int(c["id"]) == cid for c in convs), "清空消息不应删除会话本身"

        # 刷新后状态保持
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("#appView", state="visible", timeout=25000)
        page.wait_for_selector("#clearMessagesBtn", state="visible", timeout=15000)
        _wait_text(page, "#currentMeta", "0 条消息", timeout=15000)
        assert page.locator("#messages .msg").count() == 0
        logs = httpx.get(base + "/api/admin/audit", headers=api,
                         params={"action": "chat.messages.clear"}, timeout=10).json()["items"]
        assert any(r.get("target") == str(cid) for r in logs)
        dlogs = httpx.get(base + "/api/admin/audit", headers=api,
                          params={"action": "danger.execute"}, timeout=10).json()["items"]
        assert any("chat.messages.clear" in str(r.get("detail")) for r in dlogs)

        # 旧 API 直接绕过失败
        old = httpx.post(base + f"/api/chat/conversations/{cid}/clear", headers=api, timeout=10)
        assert old.status_code == 409 and old.json()["code"] == "danger_confirmation_required"
        unexpected = [e for e in errors if "502" not in e]
        assert unexpected == [], f"清空消息浏览器流程有 console 报错：{unexpected}"
    finally:
        ctx.close()


def test_t2_batch7_attachment_pending_and_bearer_boundary_real_browser(browser, e2e_server):
    """真实浏览器：附件内部暂存清理归属校验；Bearer 危险路由拒绝直通且普通 API 正常。"""
    base, api = e2e_server["base"], e2e_server["api"]
    # 管理员上传一个暂存附件（浏览器当前会话身份）
    r = httpx.post(base + "/api/chat/files", headers=api, timeout=15,
                   files={"file": ("b7-admin-own.txt", b"pending cleanup own", "text/plain")})
    assert r.status_code == 200, r.text
    admin_fid = int(r.json()["id"])
    # 第二个用户上传一个暂存附件，用于跨用户拒绝验证
    uname = "b7u-" + uuid.uuid4().hex[:6]
    r = httpx.post(base + "/api/users", headers=api, timeout=10, json={
        "username": uname, "password": "T2batch7-pass-2026", "role": "user"})
    assert r.status_code == 200, r.text
    login = httpx.post(base + "/api/auth/login", timeout=10, json={
        "username": uname, "password": "T2batch7-pass-2026"})
    assert login.status_code == 200, login.text
    utok = login.json()["access_token"]
    uh = {"Authorization": "Bearer " + utok}
    r = httpx.post(base + "/api/chat/files", headers=uh, timeout=15,
                   files={"file": ("b7-user-other.txt", b"pending cleanup other", "text/plain")})
    assert r.status_code == 200, r.text
    user_fid = int(r.json()["id"])
    # 第二个用户创建一个会话，供 Bearer 旧接口验证
    r = httpx.post(base + "/api/chat/conversations", headers=uh, timeout=10, json={"title": "Bearer边界"})
    assert r.status_code == 200, r.text
    user_cid = int(r.json()["id"])

    ctx, page, errors = _open_app(browser, e2e_server)
    try:
        js = """async ({fid}) => {
          try {
            const data = await window.api(`/api/chat/files/${fid}/pending`, {method: 'DELETE'});
            return {ok: true, data};
          } catch (e) {
            return {ok: false, status: e.status || 0, message: e.message || ''};
          }
        }"""
        own = page.evaluate(js, {"fid": admin_fid})
        assert own["ok"] and own["data"].get("ok"), own
        assert httpx.get(base + f"/api/chat/files/{admin_fid}/status", headers=api, timeout=10).status_code == 404
        # 当前登录用户尝试通过内部暂存清理删别人的文件：必须 404 且文件保留
        other = page.evaluate(js, {"fid": user_fid})
        assert other["ok"] is False and other["status"] == 404, other
        assert httpx.get(base + f"/api/chat/files/{user_fid}/status", headers=uh, timeout=10).status_code == 200
        # 审计记录
        logs = httpx.get(base + "/api/admin/audit", headers=api,
                         params={"action": "chat.file.pending_cleanup"}, timeout=10).json()["items"]
        assert any(r.get("target") == f"file:{admin_fid}" for r in logs)

        # 浏览器内用普通 Bearer 调用：危险旧路由必须 409，普通非危险 API 保持 200
        bearer = page.evaluate("""async ({token, fid, cid}) => {
          const j = async (r) => { try { return await r.json(); } catch { return {}; } };
          const r1 = await fetch(`/api/chat/files/${fid}`, {method: 'DELETE',
            headers: {Authorization: 'Bearer ' + token}});
          const r2 = await fetch(`/api/chat/conversations/${cid}/clear`, {method: 'POST',
            headers: {Authorization: 'Bearer ' + token}});
          const r3 = await fetch('/api/chat/conversations',
            {headers: {Authorization: 'Bearer ' + token}});
          const r4 = await fetch('/api/chat/conversations', {method: 'POST',
            headers: {Authorization: 'Bearer ' + token, 'Content-Type': 'application/json'},
            body: JSON.stringify({title: '普通BearerAPI'})});
          return {
            fileLegacy: [r1.status, (await j(r1)).code],
            clearLegacy: [r2.status, (await j(r2)).code],
            list: r3.status, create: r4.status,
          };
        }""", {"token": utok, "fid": user_fid, "cid": user_cid})
        assert bearer["fileLegacy"] == [409, "danger_confirmation_required"], bearer
        assert bearer["clearLegacy"] == [409, "danger_confirmation_required"], bearer
        assert bearer["list"] == 200 and bearer["create"] == 200, bearer
        # 用户附件与旧接口调用后仍未被删除
        assert httpx.get(base + f"/api/chat/files/{user_fid}/status", headers=uh, timeout=10).status_code == 200
        # 预期内的 404/409 边界验证会被 Chromium 记为资源加载错误，不算脚本异常
        unexpected = [e for e in errors
                      if "Failed to load resource: the server responded with a status of 404" not in e
                      and "Failed to load resource: the server responded with a status of 409" not in e]
        assert unexpected == [], f"附件暂存清理/Bearer 边界流程有 console 报错：{unexpected}"
    finally:
        ctx.close()


# ---------------------------------------------------------------------------
# T4：39 页全量验收（真实 Chromium，隔离服务，非静态 HTML 检查）
# ---------------------------------------------------------------------------

T4_WORKSPACES = [
    ("observe", "运行与诊断", ["overview", "requests", "diagnose", "perf"]),
    ("models", "模型中心", ["models", "downloads", "deploy", "cluster"]),
    ("routing", "模型接入与路由", ["providers", "routes", "smart"]),
    ("capability", "AI 能力中心", ["agents", "skills", "tools", "presets", "prompts", "market", "plugins"]),
    ("knowledge", "知识与内容资产", ["kb", "library", "memory", "parsing"]),
    ("people", "用户与协作", ["users", "partners", "squads", "announcements", "tickets", "conv-shares"]),
    ("portal", "门户、安全与接入", ["org", "front", "moderation", "auth", "api", "network", "websearch"]),
    ("ops", "系统运维", ["backup", "audit", "database", "share"]),
]


def _t4_evidence_dir() -> Path | None:
    raw = os.getenv("T4_EVIDENCE_DIR")
    return Path(raw) if raw else None


def _console_api(responses: list[tuple[str, str, int]], after: int) -> list[dict]:
    out = []
    seen = set()
    for i, (method, path, status) in enumerate(responses[after:], start=after):
        if i < after or not path.startswith("/api/"):
            continue
        key = (method, path, status)
        if key in seen:
            continue
        seen.add(key)
        out.append({"method": method, "path": path, "status": status})
    return out


def test_t4_39_pages_desktop_reload_mobile_and_permission(browser, e2e_server):
    """T4 39 页验收：唯一工作区归属、真实加载、API 读取、刷新恢复、移动端布局、受限权限深链。"""
    base, headers = e2e_server["base"], e2e_server["api"]
    expected_tabs = [t for _, _, tabs in T4_WORKSPACES for t in tabs]
    assert len(expected_tabs) == len(set(expected_tabs)) == 39

    ctx, page, errors = _new_page(browser)
    responses: list[tuple[str, str, int]] = []
    page.on("response", lambda res: responses.append((res.request.method, res.url.split(base, 1)[-1], res.status)))
    evidence = {"base": base, "pages": {}, "mobile": {}, "permission": {}}
    # 标记当前管理员已完成首次向导，避免刷新页面时弹窗遮挡后续页面交互
    rr = httpx.post(base + "/api/onboarding/done", headers=headers, json={}, timeout=10)
    assert rr.status_code in (200, 204), f"标记 onboarding done 失败：{rr.status_code} {rr.text}"
    try:
        _login_console(page, base)
        assert page.locator("#navGroups .nav-workspace").count() == 8
        for key, label, tabs in T4_WORKSPACES:
            if page.locator("#obWizardModal.open").count():
                _dismiss_onboarding(page, timeout=2)
            page.click(f"#navGroups .nav-workspace[data-workspace='{key}']")
            page.wait_for_selector(f"#workspaceNav[data-workspace='{key}']", timeout=10000)
            assert page.inner_text("#workspaceNavTitle").strip() == label
            sub = page.locator("#workspaceSubnav .workspace-tab").evaluate_all(
                "els => els.map(el => el.dataset.workspaceTab)")
            assert sub == tabs, f"{key} 子导航页签不符：{sub}"
            for tab in tabs:
                if page.locator("#obWizardModal.open").count():
                    _dismiss_onboarding(page, timeout=2)
                mark = len(responses)
                page.click(f"#workspaceSubnav [data-workspace-tab='{tab}']")
                page.wait_for_url(f"**/console/#{tab}", timeout=15000)
                pane = page.locator(f"#pane-{tab}")
                pane.wait_for(state="visible", timeout=20000)
                page.wait_for_timeout(450)
                active = page.locator("#workspaceSubnav .workspace-tab.active")
                assert active.count() == 1 and active.get_attribute("data-workspace-tab") == tab
                assert page.locator("#workspaceNav").get_attribute("data-workspace") == key
                assert page.locator("main .tab-pane:visible").count() == 1
                crumb = page.inner_text("#crumbName").strip()
                assert crumb == active.inner_text().strip(), f"{tab} 面包屑不符：{crumb!r}"
                api = _console_api(responses, mark)
                bad = [x for x in api if x["status"] >= 500 or x["status"] == 403]
                assert not bad, f"{tab} 页面加载出现异常 API：{bad}; all={api}"
                # 刷新恢复：同一 hash、同一工作区、同一页面仍可见
                page.reload(wait_until="domcontentloaded")
                page.wait_for_selector("#workspaceNav", state="visible", timeout=20000)
                if page.locator("#obWizardModal.open").count():
                    _dismiss_onboarding(page, timeout=2)
                pane.wait_for(state="visible", timeout=20000)
                assert page.url.endswith("#" + tab), f"{tab} 刷新后 hash 丢失：{page.url}"
                assert page.locator("#workspaceNav").get_attribute("data-workspace") == key
                reload_active = page.locator("#workspaceSubnav .workspace-tab.active").get_attribute("data-workspace-tab")
                assert reload_active == tab, f"{tab} 刷新后激活页签错：{reload_active}"
                evidence["pages"][tab] = {
                    "workspace": key,
                    "label": label,
                    "crumb": crumb,
                    "api": api,
                    "reload_ok": True,
                }
        assert errors == [], f"39 页桌面巡检产生 console 报错：{errors}"

        # 移动端：39 页逐一直接深链加载并检查页面与工作区子导航不产生横向溢出
        page.set_viewport_size({"width": 390, "height": 844})
        for key, label, tabs in T4_WORKSPACES:
            for tab in tabs:
                page.goto(base + f"/console/#{tab}", wait_until="domcontentloaded")
                page.wait_for_selector("#workspaceNav", state="visible", timeout=20000)
                if page.locator("#obWizardModal.open").count():
                    _dismiss_onboarding(page, timeout=2)
                page.locator(f"#pane-{tab}").wait_for(state="visible", timeout=20000)
                assert page.locator("#workspaceNav").get_attribute("data-workspace") == key
                metrics = page.evaluate(
                    "() => ({docW: document.documentElement.scrollWidth, winW: window.innerWidth,"
                    " tabs: document.querySelector('#workspaceSubnav .workspace-tab.active')?.dataset.workspaceTab || '',"
                    " offenders: Array.from(document.querySelectorAll('body *')).filter(el => {"
                    " const r = el.getBoundingClientRect();"
                    " if (!(r.width > 0 && r.height > 0 && r.right > window.innerWidth + 1)) return false;"
                    " let p = el.parentElement;"
                    " while (p && p !== document.body && p !== document.documentElement) {"
                    " const ox = getComputedStyle(p).overflowX;"
                    " if (/(auto|scroll|hidden|clip)/.test(ox)) return false;"
                    " p = p.parentElement;"
                    " }"
                    " return true;"
                    " }).slice(0, 8).map(el => el.tagName + '#' + el.id + '.' + String(el.className).slice(0, 40) + ':' + Math.round(el.getBoundingClientRect().right))})"
                )
                assert metrics["tabs"] == tab, f"移动端 {tab} 激活页签错：{metrics}"
                assert metrics["docW"] <= metrics["winW"] + 3, f"移动端 {tab} 横向溢出：{metrics}"
                evidence["mobile"][tab] = {"workspace": key, "overflow": metrics["docW"] - metrics["winW"]}
        page.set_viewport_size({"width": 1280, "height": 900})
        assert errors == [], f"39 页移动端巡检产生 console 报错：{errors}"
        _ui03_shot(page, "t4-desktop-ops.png")

        # 受限管理员：只给 overview 权限，可访问 overview/perf/diagnose，其余 36 页深链必须明确拒绝
        suffix = uuid.uuid4().hex[:8]
        username = f"t4-restricted-{suffix}"
        password = "T4-restrict-2026"
        r = httpx.post(base + "/api/users/roles", headers=headers,
                       json={"name": f"T4 仅概览 {suffix}", "permissions": ["overview"]}, timeout=10)
        assert r.status_code == 200, f"创建受限角色失败：{r.status_code} {r.text}"
        role_id = r.json()["id"]
        r = httpx.post(base + "/api/users", headers=headers,
                       json={"username": username, "password": password, "role": "admin", "admin_role_id": role_id},
                       timeout=10)
        assert r.status_code == 200, f"创建受限管理员失败：{r.status_code} {r.text}"

        rctx, rpage, rerrors = _new_page(browser)
        try:
            _login_console(rpage, base, username, password)
            rlogin = httpx.post(base + "/api/auth/login", json={"username": username, "password": password}, timeout=10)
            assert rlogin.status_code == 200, rlogin.text
            rh0 = {"Authorization": "Bearer " + rlogin.json()["access_token"]}
            assert httpx.post(base + "/api/onboarding/done", headers=rh0, json={}, timeout=10).status_code in (200, 204)
            visible = rpage.locator("#workspaceSubnav .workspace-tab").evaluate_all(
                "els => els.map(el => el.dataset.workspaceTab)")
            assert set(visible) == {"overview", "perf", "diagnose"}, f"受限管理员可见页签异常：{visible}"
            allowed = {"overview", "perf", "diagnose"}
            for tab in expected_tabs:
                if tab in allowed:
                    continue
                rpage.goto(base + f"/console/#{tab}", wait_until="domcontentloaded")
                rpage.wait_for_selector("#pane-no-permission", state="visible", timeout=20000)
                if rpage.locator("#obWizardModal.open").count():
                    _dismiss_onboarding(rpage, timeout=2)
                assert rpage.locator("#pane-no-permission").is_visible(), f"{tab} 未显示无权限页"
                assert rpage.locator(f"#pane-{tab}").is_hidden(), f"{tab} 无权限仍显示业务页"
                title = rpage.inner_text("#noPermTitle")
                assert "需要权限" in title, f"{tab} 无权限标题异常：{title}"
                evidence["permission"][tab] = {"denied": True, "title": title.strip()}
            # 后端不依赖前端：受限管理员访问多个模块接口必须是 403
            login = httpx.post(base + "/api/auth/login", json={"username": username, "password": password}, timeout=10)
            assert login.status_code == 200, login.text
            rh = {"Authorization": "Bearer " + login.json()["access_token"]}
            assert httpx.get(base + "/api/admin/overview", headers=rh, timeout=10).status_code == 200
            for path in ("/api/system/backup", "/api/users", "/api/admin/org", "/api/system/audit",
                         "/api/admin/providers", "/api/admin/audit", "/api/admin/database/overview",
                         "/api/admin/marketplace"):
                res = httpx.get(base + path, headers=rh, timeout=10)
                assert res.status_code == 403, f"受限管理员访问 {path} 应 403：{res.status_code} {res.text}"
                evidence["permission"][f"api:{path}"] = res.status_code
            assert rerrors == [], f"受限管理员巡检产生 console 报错：{rerrors}"
        finally:
            rctx.close()
        out = _t4_evidence_dir()
        if out:
            out.mkdir(parents=True, exist_ok=True)
            (out / "t4-39-pages.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
            page.screenshot(path=str(out / "t4-39-pages-desktop.png"), full_page=True)
    finally:
        ctx.close()


def _t4_cid_from_page(page) -> int:
    if "/chat/" in page.url:
        return int(page.url.split("/chat/")[-1].split("?")[0].split("&")[0])
    if "cid=" in page.url:
        return int(page.url.split("cid=")[-1].split("&")[0])
    raise AssertionError(f"无法从 URL 读取会话 ID：{page.url}")


def _t4_preview(base: str, headers: dict, operation: str, target_id: str) -> tuple[str, str]:
    r = httpx.post(base + "/api/danger/preview", headers=headers, json={
        "operation": operation, "target_id": str(target_id), "payload": {}}, timeout=15)
    assert r.status_code == 200, f"危险操作预览失败 {operation}/{target_id}: {r.status_code} {r.text}"
    p = r.json()
    return p["confirm_mode"], (p.get("confirm_phrase") or "")


def _t4_confirm_ui(page, phrase: str = "", *, cancel: bool = False):
    page.wait_for_selector(".dg-overlay #dgContent", state="visible", timeout=20000)
    if page.is_visible("#dgPhrase"):
        want = phrase or page.get_attribute("#dgPhrase", "placeholder") or ""
        page.fill("#dgPhrase", want)
        deadline = time.time() + 15
        while time.time() < deadline and page.is_disabled("#dgConfirm"):
            page.wait_for_timeout(120)
        assert not page.is_disabled("#dgConfirm"), "ConfirmDanger 确认短语不匹配，按钮仍禁用"
    elif page.is_visible("#dgAck"):
        page.check("#dgAck")
    if cancel:
        page.click("#dgCancel")
    else:
        page.click("#dgConfirm")
    page.wait_for_selector(".dg-overlay", state="detached", timeout=25000)


def test_t4_workflows_auth_chat_capabilities_workbench_real_browser(browser, e2e_server):
    """T4 用户端业务流程实测：注册/登录、空态、多轮、重新生成、编辑重发（截断确认）、
    能力面板（技能/资料库/智能体/通用助手/深度/格式/更多）、工作台任务与设置记忆。"""
    base, headers = e2e_server["base"], e2e_server["api"]
    data_dir = Path(e2e_server["data_dir"])
    suffix = uuid.uuid4().hex[:6]
    evidence = {"base": base, "flows": {}}

    # UJ-01：开启注册后走真实注册界面创建普通用户，再验证登录
    r = httpx.put(base + "/api/system/settings", headers=headers, json={"allow_register": True}, timeout=10)
    assert r.status_code == 200, f"开启注册开关失败：{r.status_code} {r.text}"
    reg_user = f"t4reg{suffix}"
    reg_pass = "T4-reg-pass-2026"
    rctx, rpage, rerrors = _new_page(browser)
    try:
        rpage.goto(base + "/", wait_until="domcontentloaded")
        rpage.wait_for_selector("#authTabs", state="visible", timeout=20000)
        rpage.click("[data-authmode='register']")
        rpage.wait_for_selector("#authConfirmWrap", state="visible", timeout=5000)
        rpage.fill("#authUser", reg_user)
        rpage.fill("#authPass", reg_pass)
        rpage.fill("#authConfirm", reg_pass)
        rpage.click("#authSubmit")
        rpage.wait_for_selector("#appView", state="visible", timeout=20000)
        rpage.wait_for_selector("#welcome", state="visible", timeout=15000)
        assert rpage.locator("#messages .msg").count() == 0, "新用户首次进入不应有历史消息"
        me = httpx.post(base + "/api/auth/login", json={"username": reg_user, "password": reg_pass}, timeout=10)
        assert me.status_code == 200 and me.json()["access_token"], me.text
        evidence["flows"]["UJ-01"] = {"registered": True, "auto_login": True, "user": reg_user}
        assert rerrors == [], f"注册流程有 console 报错：{rerrors}"
    finally:
        rctx.close()

    # 准备能力面板可见的真实数据
    sk = httpx.post(base + "/api/admin/skills", headers=headers, json={
        "name": f"T4技能{suffix}", "hint": "E2E 能力验证", "icon": "list",
        "prompt": "按要点回答", "enabled": True, "sort": 1}, timeout=10)
    assert sk.status_code == 200, sk.text
    skill_id = f"custom_{sk.json()['id']}"
    ag = httpx.post(base + "/api/admin/agents", headers=headers, json={
        "name": f"T4智能体{suffix}", "system_prompt": "你是 E2E 验证助手", "visibility": "private",
        "enabled": True}, timeout=10)
    assert ag.status_code == 200, ag.text
    agent_id = ag.json()["id"]
    lib = httpx.post(base + "/api/my/library/text", headers=headers,
                     data={"title": f"T4资料{suffix}", "content": "T4 资料库选择验证正文"}, timeout=10)
    assert lib.status_code == 200, lib.text
    lib_id = lib.json()["id"]
    rs = httpx.post(base + "/api/my/library/settings", headers=headers,
                    json={"personal_enabled": True, "use_personal": True}, timeout=10)
    assert rs.status_code == 200, rs.text
    rm = httpx.post(base + "/api/admin/memory/toggle", headers=headers, json={"enabled": True}, timeout=10)
    assert rm.status_code == 200, rm.text

    ctx, page, errors = _open_app(browser, e2e_server)
    try:
        page.wait_for_selector("#modelSelect option", state="attached", timeout=25000)
        deadline = time.time() + 25
        while time.time() < deadline and not page.input_value("#modelSelect"):
            page.wait_for_timeout(150)
        assert page.input_value("#modelSelect"), "模型下拉未选中"
        # UJ-02：空会话欢迎页
        assert page.is_visible("#welcome"), "空会话欢迎区未显示"
        assert page.locator("#messages .msg").count() == 0
        evidence["flows"]["UJ-02"] = {"welcome": True, "empty": True}

        # UJ-14~20：能力面板全部入口与选择/清除
        page.click("#capBtn")
        page.wait_for_selector("#capMenu", state="visible", timeout=10000)
        agent_opts = page.locator("#agentSelect option").all_inner_texts()
        assert any(f"T4智能体{suffix}" in x for x in agent_opts), f"智能体下拉未加载新智能体：{agent_opts}"
        # 智能体选择
        page.select_option("#agentSelect", str(agent_id))
        page.wait_for_timeout(250)
        assert f"T4智能体{suffix}" in page.inner_text("#capChips"), page.inner_text("#capChips")
        page.click("#capChips [data-cap-clear='agent_sel']")
        page.wait_for_timeout(200)
        assert "T4智能体" not in page.inner_text("#capChips")
        # 技能选择（点击 chip 会关闭能力面板，需重新打开）
        if page.locator("#capMenu").is_hidden():
            page.click("#capBtn")
            page.wait_for_selector("#capMenu", state="visible", timeout=10000)
        page.click("#skillBtn")
        page.wait_for_selector("#skillMenu", state="visible", timeout=10000)
        page.wait_for_selector(f"#skillList [data-skill-id='{skill_id}']", state="visible", timeout=10000)
        page.click(f"#skillList [data-skill-id='{skill_id}']")
        assert f"T4技能{suffix}" in page.inner_text("#capChips"), page.inner_text("#capChips")
        assert f"T4技能{suffix}" in page.inner_text("#skillBtnLabel")
        page.click("#capChips [data-cap-clear='skill']")
        page.wait_for_timeout(200)
        # 资料库选择
        if page.locator("#capMenu").is_hidden():
            page.click("#capBtn")
            page.wait_for_selector("#capMenu", state="visible", timeout=10000)
        page.click("#libBtn")
        page.wait_for_selector("#libMenu", state="visible", timeout=10000)
        page.wait_for_selector("#libPickerList [data-lib-pick]", state="visible", timeout=10000)
        first_pick = page.locator("#libPickerList [data-lib-pick]").first
        first_pick.check()
        page.wait_for_timeout(250)
        assert "资料 1 篇" in page.inner_text("#capChips"), page.inner_text("#capChips")
        page.click("#libClear")
        page.wait_for_timeout(200)
        assert "资料" not in page.inner_text("#capChips")
        # 通用助手开关（如果当前模型支持工具）
        before_agent_mode = page.get_attribute("#agentBtn", "aria-pressed")
        page.click("#agentBtn")
        page.wait_for_timeout(200)
        after_agent_mode = page.get_attribute("#agentBtn", "aria-pressed")
        assert after_agent_mode in ("true", "false")
        if after_agent_mode == "true":
            assert "通用助手" in page.inner_text("#capChips")
            page.click("#agentBtn")
            page.wait_for_timeout(150)
        # 深度增强开关：开启 -> 再关闭
        page.click("#deepBtn")
        page.wait_for_timeout(150)
        assert page.get_attribute("#deepBtn", "aria-pressed") == "true"
        page.click("#deepBtn")
        page.wait_for_timeout(150)
        assert page.get_attribute("#deepBtn", "aria-pressed") == "false"
        # 输出格式：docx 选择 -> 清空回自动
        page.select_option("#formatSelect", "docx")
        page.wait_for_timeout(150)
        assert "Word" in page.inner_text("#capChips")
        page.select_option("#formatSelect", "")
        page.wait_for_timeout(150)
        # 更多能力 -> 能力发现弹层
        page.click("#capMoreBtn")
        page.wait_for_selector("#featureCenter", state="visible", timeout=10000)
        assert "全部功能" in page.inner_text("#featureCenter")
        page.click("#featureCenter button[data-close-feature-center]")
        page.wait_for_selector("#featureCenter", state="hidden", timeout=5000)
        if page.locator("#capMenu").is_visible():
            page.click("#capClose")
        page.wait_for_selector("#capMenu", state="hidden", timeout=5000)
        evidence["flows"]["UJ-14"] = {"agent_selected": True}
        evidence["flows"]["UJ-15"] = {"skill_selected": True}
        evidence["flows"]["UJ-16"] = {"library_selected": True}
        evidence["flows"]["UJ-17"] = {"toggled": True, "before": before_agent_mode, "after": after_agent_mode}
        evidence["flows"]["UJ-18"] = {"deep_toggle": True}
        evidence["flows"]["UJ-19"] = {"format": "docx->auto"}
        evidence["flows"]["UJ-20"] = {"feature_center": True}

        # UJ-04：多轮消息；UJ-07：重新生成；UJ-08：编辑重发
        _disable_agent(page)
        page.fill("#messageInput", "第一问：多轮上下文")
        page.press("#messageInput", "Enter")
        _wait_text(page, "#messages", "".join(REPLY_CHUNKS), timeout=30)
        _wait_text(page, "#currentMeta", "已完成", timeout=20)
        page.fill("#messageInput", "第二问：继续追问")
        page.press("#messageInput", "Enter")
        deadline = time.time() + 30
        while time.time() < deadline and page.locator("#messages .msg").count() < 4:
            page.wait_for_timeout(200)
        assert page.locator("#messages .msg-user").count() == 2
        assert page.locator("#messages .msg-assistant").count() == 2
        body = page.inner_text("#messages")
        assert "第一问：多轮上下文" in body and "第二问：继续追问" in body
        cid = _t4_cid_from_page(page)
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("#appView", state="visible", timeout=20000)
        deadline = time.time() + 20
        while time.time() < deadline and page.locator("#messages .msg").count() < 4:
            page.wait_for_timeout(200)
        assert page.locator("#messages .msg-user").count() == 2, "刷新后多轮用户消息丢失"
        assert page.locator("#messages .msg-assistant").count() == 2, "刷新后多轮助手消息丢失"
        evidence["flows"]["UJ-04"] = {"cid": cid, "messages": 4, "reload_restored": True}

        # 重新生成：替换最后一条助手消息，不新增用户消息
        page.locator("#messages .msg-assistant [data-regen]").last.click(force=True)
        deadline = time.time() + 30
        while time.time() < deadline:
            if page.locator("#messages .msg-assistant").count() == 2 and "已完成" in page.inner_text("#currentMeta"):
                break
            page.wait_for_timeout(250)
        assert page.locator("#messages .msg-user").count() == 2, "重新生成重复插入了用户消息"
        assert page.locator("#messages .msg-assistant").count() == 2
        conn = sqlite3.connect(data_dir / "workbench.db", timeout=10)
        try:
            rows = conn.execute("SELECT role,content FROM messages WHERE conversation_id=? ORDER BY id", (cid,)).fetchall()
        finally:
            conn.close()
        assert len(rows) == 4, f"重新生成后消息条数异常：{rows}"
        assert [x[0] for x in rows] == ["user", "assistant", "user", "assistant"], rows
        evidence["flows"]["UJ-07"] = {"rows_after": 4, "no_duplicate_user": True}

        # 编辑重发：取消保留；确认后触发 ConfirmDanger chat.message.truncate 并截断后续消息
        first_user = page.locator("#messages .msg-user").first
        mid = int(first_user.get_attribute("data-message-id"))
        first_user.locator("[data-edit-msg]").click(force=True)
        page.wait_for_selector(".msg-edit-input", state="visible", timeout=10000)
        page.fill(".msg-edit-input", "第一问已编辑：截断重发")
        page.click("[data-edit-cancel]")
        page.wait_for_selector(".msg-edit", state="detached", timeout=5000)
        assert page.locator("#messages .msg-user").count() == 2, "取消编辑不应删除消息"
        first_user = page.locator("#messages .msg-user").first
        first_user.locator("[data-edit-msg]").click(force=True)
        page.fill(".msg-edit-input", "第一问已编辑：截断重发")
        mode, phrase = _t4_preview(base, headers, "chat.message.truncate", f"{cid}:{mid}")
        page.click("[data-edit-send]")
        _t4_confirm_ui(page, phrase)
        _wait_text(page, "#messages", "".join(REPLY_CHUNKS), timeout=30)
        _wait_text(page, "#currentMeta", "已完成", timeout=20)
        assert "第一问已编辑：截断重发" in page.inner_text("#messages")
        assert "第二问：继续追问" not in page.inner_text("#messages"), "编辑重发后后续消息未截断"
        conn = sqlite3.connect(data_dir / "workbench.db", timeout=10)
        try:
            rows = conn.execute("SELECT role,content FROM messages WHERE conversation_id=? ORDER BY id", (cid,)).fetchall()
        finally:
            conn.close()
        assert len(rows) == 2 and rows[0][0] == "user" and "第一问已编辑" in rows[0][1], rows
        evidence["flows"]["UJ-08"] = {"message_id": mid, "confirm_mode": mode, "rows_after": 2, "truncated": True}

        # UJ-22/23：工作台四个视图 + 新建任务 + 刷新可见 + 删除（ConfirmDanger）
        page.click("#workbenchBtn")
        page.wait_for_selector("#workbenchDrawer", state="visible", timeout=15000)
        for wt in ("overview", "tasks", "caps", "files"):
            page.click(f"#wbTabs [data-wtab='{wt}']")
            page.wait_for_timeout(250)
            assert page.locator(f"#wpanel-{wt}").is_visible(), f"工作台 {wt} 视图未显示"
        page.click("#wbTabs [data-wtab='tasks']")
        page.click("#wbNewTask")
        page.wait_for_selector("#wbTaskForm", state="visible", timeout=10000)
        task_title = f"T4定时任务{suffix}"
        page.fill("#wbTaskTitle", task_title)
        page.fill("#wbTaskPrompt", "整理一份任务测试清单")
        page.select_option("#wbTaskTrigger", "schedule")
        page.select_option("#wbTaskFreq", "once")
        run_at = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M")
        page.fill("#wbTaskRunAt", run_at)
        page.click("#wbTaskSave")
        page.wait_for_selector(f"#wbTaskList .wb-task:has-text('{task_title}')", state="visible", timeout=20000)
        tasks = httpx.get(base + "/api/workbench/tasks", headers=headers, timeout=10).json()["items"]
        task = next((x for x in tasks if x["title"] == task_title), None)
        assert task and task.get("next_run_at"), tasks
        task_id = task["id"]
        conn = sqlite3.connect(data_dir / "workbench.db", timeout=10)
        try:
            row = conn.execute("SELECT id,title FROM scheduled_tasks WHERE id=?", (task_id,)).fetchone()
        finally:
            conn.close()
        assert row and row[1] == task_title, row
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("#appView", state="visible", timeout=20000)
        page.click("#workbenchBtn")
        page.wait_for_selector("#workbenchDrawer", state="visible", timeout=15000)
        page.click("#wbTabs [data-wtab='tasks']")
        page.wait_for_selector(f"#wbTaskList .wb-task:has-text('{task_title}')", state="visible", timeout=20000)
        mode, phrase = _t4_preview(base, headers, "workbench.task.delete", str(task_id))
        page.click(f"#wbTaskList [data-wb-del-task='{task_id}']")
        _t4_confirm_ui(page, phrase)
        page.wait_for_selector(f"#wbTaskList .wb-task:has-text('{task_title}')", state="detached", timeout=15000)
        assert not any(x["id"] == task_id for x in httpx.get(base + "/api/workbench/tasks", headers=headers, timeout=10).json()["items"])
        evidence["flows"]["UJ-22"] = {"views": ["overview", "tasks", "caps", "files"], "task_created": True}
        evidence["flows"]["UJ-23"] = {"task_id": task_id, "reload_visible": True, "confirm_mode": mode, "deleted": True}
        page.click("#workbenchDrawer header [data-close-workbench]")
        page.wait_for_selector("#workbenchDrawer", state="hidden", timeout=10000)

        # UJ-25：设置抽屉 + 记忆新增与清空（ConfirmDanger）
        page.click("#userChip")
        page.wait_for_selector("#settingsDrawer", state="visible", timeout=15000)
        page.click("[data-dtab='memory']")
        page.wait_for_selector("#myMemInput", state="visible", timeout=10000)
        if not page.is_checked("#myMemToggle"):
            page.click("#myMemToggle")
            page.wait_for_timeout(400)
        mem_text = f"T4记忆{suffix}：偏好简洁回答"
        page.fill("#myMemInput", mem_text)
        page.click("#myMemAdd")
        page.wait_for_timeout(800)
        mem_api = httpx.get(base + "/api/my/memory", headers=headers, timeout=10).json()
        assert any(mem_text in str(x) for x in mem_api.get("items", [])), f"记忆未落库：{mem_api}"
        mode, phrase = _t4_preview(base, headers, "my.memory.clear", "all")
        page.click("#myMemClear")
        _t4_confirm_ui(page, phrase)
        page.wait_for_timeout(600)
        mem_after = httpx.get(base + "/api/my/memory", headers=headers, timeout=10).json()
        assert not any(mem_text in str(x) for x in mem_after.get("items", [])), f"记忆清空失败：{mem_after}"
        page.click("#settingsDrawer .drawer-head [data-close-settings]")
        page.wait_for_selector("#settingsDrawer", state="hidden", timeout=10000)
        evidence["flows"]["UJ-25"] = {"memory_added_and_cleared": True, "confirm_mode": mode}

        assert errors == [], f"T4 用户端流程有 console 报错：{errors}"
        out = _t4_evidence_dir()
        if out:
            out.mkdir(parents=True, exist_ok=True)
            (out / "t4-workflows-chat-workbench.json").write_text(
                json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    finally:
        ctx.close()
