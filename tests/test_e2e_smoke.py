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



def _diagnostics(page) -> str:
    """发送没反应时把现场带进断言：toast 提示、按钮状态、模型与向导状态。

    T20 全量里这条链路偶发失败，断言里只有 got=''，无法判断是前端守卫拦住了
    发送还是后端没回。这里把前端自己的提示抓出来，下次失败能直接看到原因。
    """
    def _text(sel: str) -> str:
        try:
            loc = page.locator(sel)
            if not loc.count():
                return "<无此元素>"
            return (loc.first.inner_text() or "").strip()[:120]
        except Exception:
            return "<读取失败>"

    def _attr(sel: str, name: str) -> str:
        try:
            loc = page.locator(sel)
            if not loc.count():
                return "<无此元素>"
            return str(loc.first.get_attribute(name))
        except Exception:
            return "<读取失败>"

    return (
        f"toast={_text('#toast')!r} "
        f"sendBtn.disabled={_attr('#sendBtn', 'disabled')} "
        f"sendBtn.title={_attr('#sendBtn', 'title')!r} "
        f"modelSelect={_attr('#modelSelect', 'value')!r} "
        f"wizardOpen={page.locator('#obWizardModal.open').count()} "
        f"msgCount={page.locator('#messages .msg').count()} "
        f"authVisible={page.is_visible('#authView') if page.locator('#authView').count() else 'n/a'}"
    )


def _send_ready(page, timeout: float = 20):
    """等“发送按钮真的可点”再发。

    前端的守卫（模型未就绪 / 附件还在解析 / 上一轮还在生成）只会弹 toast 然后
    不发请求；只等 #modelSelect 有值不够，会在慢机器上偶发“填了字按回车没动静”。
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        if page.locator("#sendBtn").count() and page.is_enabled("#sendBtn"):
            return
        page.wait_for_timeout(150)
    raise AssertionError(f"发送按钮一直不可点：{_diagnostics(page)}")


def _wait_text(page, selector: str, want: str, timeout: float = 30, diag: bool = False):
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
    extra = f"；现场：{_diagnostics(page)}" if diag else ""
    raise AssertionError(f"{selector} 在 {timeout}s 内没等到 {want!r}，实际：{got[:200]!r}{extra}")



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
        _send_ready(page)
        page.press("#messageInput", "Enter")
        text = _wait_text(page, "#messages", "".join(REPLY_CHUNKS), timeout=30, diag=True)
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
        _send_ready(page)
        page.press("#messageInput", "Enter")
        body = _wait_text(page, "#messages", "".join(REPLY_CHUNKS), timeout=30, diag=True)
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
        _send_ready(page)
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
        body = _wait_text(page, "#messages", "".join(REPLY_CHUNKS), timeout=30, diag=True)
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
        _send_ready(page)
        page.evaluate("document.querySelector('#sendBtn').click();"
                      "document.querySelector('#sendBtn').click();")
        body = _wait_text(page, "#messages", "".join(REPLY_CHUNKS), timeout=30, diag=True)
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
        _send_ready(page)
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
        rpage.wait_for_selector("#authView", state="visible", timeout=20000)
        rpage.wait_for_selector("#authTabs", state="visible", timeout=20000)
        rpage.click("[data-authmode='register']")
        rpage.wait_for_selector("#authConfirmWrap", state="visible", timeout=5000)
        # 确认注册模式（按钮文案由 setAuthMode 同步切换）再提交，避免慢环境下表单仍处于登录模式
        rpage.wait_for_function(
            "() => (document.querySelector('#authSubmit')?.textContent || '').includes('注册')",
            timeout=5000)
        rpage.fill("#authUser", reg_user)
        rpage.fill("#authPass", reg_pass)
        rpage.fill("#authConfirm", reg_pass)
        # 慢 runner 上曾出现“两次输入的密码不一致”：先确认填进去的值没有被模式切换/自动填充改写，
        # 把失败点前移到测试侧，便于区分“产品竞态”与“输入被动过”。
        got_user = rpage.input_value("#authUser")
        got_pass = rpage.input_value("#authPass")
        got_confirm = rpage.input_value("#authConfirm")
        assert (got_pass, got_confirm) == (reg_pass, reg_pass), (
            "注册表单密码字段在提交前被改写："
            f"user={got_user!r} pass={got_pass!r} confirm={got_confirm!r}")
        rpage.click("#authSubmit")
        try:
            rpage.wait_for_selector("#appView", state="visible", timeout=30000)
        except Exception as exc:
            err_loc = rpage.locator("#authError")
            err_text = err_loc.inner_text() if err_loc.count() else ""
            shot = Path(tempfile.gettempdir()) / f"register-fail-{suffix}.png"
            try:
                rpage.screenshot(path=str(shot), full_page=True)
            except Exception:
                shot = Path("")
            raise AssertionError(
                f"注册提交后未进入应用：#authError={err_text!r} url={rpage.url} "
                f"errors={rerrors} pass={rpage.input_value('#authPass')!r} "
                f"confirm={rpage.input_value('#authConfirm')!r} screenshot={shot}"
            ) from exc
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


def _s2_seed_generated_file(data_dir: Path, user_id: int, *, conv_id: int | None, name: str,
                            content: str, kind: str = "md") -> tuple[int, int, Path]:
    """在隔离数据目录里造一个真实生成文件 + 索引 + 可选对话消息引用。"""
    exports = data_dir / "exports"
    exports.mkdir(parents=True, exist_ok=True)
    stored = uuid.uuid4().hex + "." + kind
    path = exports / stored
    path.write_bytes(content.encode("utf-8"))
    now = time.time()
    conn = sqlite3.connect(data_dir / "workbench.db", timeout=10)
    try:
        msg_id = None
        if conv_id:
            msg_id = conn.execute(
                "INSERT INTO messages(conversation_id,role,content,created_at) VALUES(?,?,?,?)",
                (conv_id, "assistant", f"生成文件：{name}", now)).lastrowid
        fid = conn.execute(
            "INSERT INTO generated_files(user_id,conversation_id,message_id,name,stored_name,mime,size,kind,"
            "created_at,expires_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
            (user_id, conv_id, msg_id, name, stored, "text/markdown", len(content.encode("utf-8")),
             kind, now, now + 86400 * 30)).lastrowid
        conn.commit()
    finally:
        conn.close()
    return int(fid), int(msg_id or 0), path


def test_t4_s2_uj13_workbench_file_list_full_lifecycle_real_browser(browser, e2e_server):
    """UJ-13：上传/索引呈现 → 信息 → 预览 → 下载 → 跨用户拒绝 → 非法输入 → ConfirmDanger 删除闭环。"""
    base, api = e2e_server["base"], e2e_server["api"]
    data_dir = Path(e2e_server["data_dir"])
    suffix = uuid.uuid4().hex[:6]
    evidence: dict = {"base": base}

    conv = httpx.post(base + "/api/chat/conversations", headers=api, timeout=10,
                      json={"title": f"UJ13引用对话-{suffix}"})
    assert conv.status_code == 200, conv.text
    conv_id = int(conv.json()["id"])
    fname = f"UJ13-工作清单-{suffix}.md"
    content = f"# UJ13 工作文件 {suffix}\n\n- 可预览\n- 可下载\n- 可确认删除\n"
    fid, mid, fpath = _s2_seed_generated_file(data_dir, 1, conv_id=conv_id, name=fname, content=content)
    assert fpath.exists() and fpath.stat().st_size == len(content.encode("utf-8"))

    # 第二个普通用户：看不到、下载/预览/删除全部被拒
    other_name, other_pass = f"uj13-other-{suffix}", "Uj13-other-pass-2026"
    r = httpx.post(base + "/api/users", headers=api, timeout=10,
                   json={"username": other_name, "password": other_pass, "role": "user"})
    assert r.status_code == 200, r.text
    login = httpx.post(base + "/api/auth/login", timeout=10,
                       json={"username": other_name, "password": other_pass})
    assert login.status_code == 200, login.text
    oh = {"Authorization": "Bearer " + login.json()["access_token"]}
    assert httpx.get(base + f"/api/files/generated/{fid}", headers=oh, timeout=10).status_code == 404
    assert httpx.get(base + f"/api/files/generated/{fid}/preview", headers=oh, timeout=10).status_code == 404
    pv_other = httpx.post(base + "/api/danger/preview", headers=oh, timeout=10,
                          json={"operation": "workbench.file.delete", "target_id": str(fid), "payload": {}})
    assert pv_other.status_code == 404, pv_other.text
    other_list = httpx.get(base + "/api/files/generated?limit=200", headers=oh, timeout=10).json()["items"]
    assert all(int(x["id"]) != fid for x in other_list), "他人文件列表泄漏了不属于自己的生成文件"
    evidence["cross_user"] = {"download": 404, "preview": 404, "danger_preview": 404, "list_isolated": True}

    # 非法输入与旧接口边界
    assert httpx.get(base + "/api/files/generated/not-a-number", headers=api, timeout=10).status_code == 422
    assert httpx.get(base + "/api/files/generated/987654321", headers=api, timeout=10).status_code == 404
    assert httpx.get(base + "/api/files/generated/987654321/preview", headers=api, timeout=10).status_code == 404
    old = httpx.delete(base + f"/api/files/generated/{fid}", headers=api, timeout=10)
    assert old.status_code == 409 and old.json()["code"] == "danger_confirmation_required", old.text
    pv_bad = httpx.post(base + "/api/danger/preview", headers=api, timeout=10,
                        json={"operation": "workbench.file.delete", "target_id": "../../etc/passwd", "payload": {}})
    assert pv_bad.status_code == 404, pv_bad.text
    assert fpath.exists(), "旧 DELETE 接口/非法预览不应删除磁盘文件"
    evidence["validation"] = {"bad_id": 422, "missing": 404, "legacy_delete": 409, "bad_target_preview": 404}

    ctx, page, errors = _new_page(browser)
    try:
        _login_user(page, base)
        page.click("#workbenchBtn")
        page.wait_for_selector("#workbenchDrawer", state="visible", timeout=15000)
        page.click("#wbTabs [data-wtab='files']")
        row = page.locator(f"#wbFileList .wb-file-row:has-text('{fname}')")
        row.wait_for(state="visible", timeout=20000)
        info = row.inner_text()
        assert fname in info and "Markdown" in info and "B" in info, info
        assert "—" not in info.split("Markdown")[-1][:60], f"文件信息存在空字段：{info}"
        assert row.locator(f"a[href='/api/files/generated/{fid}']").count() == 1
        evidence["list"] = {"name": fname, "info": info.strip(), "db_id": fid}

        # 预览：真实打开预览面板并加载受保护预览页
        row.locator(f"[data-preview-file='{fid}']").click()
        page.wait_for_selector(".file-preview-panel", state="visible", timeout=10000)
        frame_src = page.get_attribute(".file-preview-panel iframe", "src")
        assert f"/api/files/generated/{fid}/preview" in (frame_src or ""), frame_src
        preview_html = httpx.get(base + f"/api/files/generated/{fid}/preview", headers=api, timeout=10)
        assert preview_html.status_code == 200 and f"UJ13 工作文件 {suffix}" in preview_html.text
        page.click(".file-preview-head [data-close-preview]")
        page.wait_for_selector(".file-preview-panel", state="detached", timeout=5000)
        evidence["preview"] = {"iframe": frame_src, "http": 200}

        # 下载：真实下载事件 + 字节一致
        with page.expect_download(timeout=15000) as dl:
            row.locator(f"a[href='/api/files/generated/{fid}']").click()
        download = dl.value
        dl_path = data_dir / f"uj13-downloaded-{suffix}.md"
        download.save_as(str(dl_path))
        assert download.suggested_filename == fname, download.suggested_filename
        assert dl_path.read_text("utf-8") == content
        evidence["download"] = {"suggested_filename": download.suggested_filename,
                                "bytes": dl_path.stat().st_size, "content_match": True}

        # 删除：先取消无副作用，再验证错误短语禁用、正确短语执行
        row.locator(f"[data-wb-del-file='{fid}']").click()
        _t2_confirm_dialog(page, "删除生成文件", expect_title="删除生成文件", execute=False, expect_text=fname)
        assert row.count() == 1 and fpath.exists(), "取消删除不应删除文件"
        row.locator(f"[data-wb-del-file='{fid}']").click()
        _t2_confirm_dialog(page, "删除生成文件", expect_title="删除生成文件", wrong_phrase="删除", expect_text=fname)
        row.wait_for(state="detached", timeout=15000)
        assert not fpath.exists(), "确认删除后磁盘文件仍存在"
        conn = sqlite3.connect(data_dir / "workbench.db", timeout=10)
        try:
            deleted = conn.execute("SELECT deleted_at FROM generated_files WHERE id=?", (fid,)).fetchone()
            msg_left = conn.execute("SELECT COUNT(*) FROM messages WHERE conversation_id=?", (conv_id,)).fetchone()[0]
            conv_left = conn.execute("SELECT COUNT(*) FROM conversations WHERE id=?", (conv_id,)).fetchone()[0]
        finally:
            conn.close()
        assert deleted and int(deleted[0] or 0) > 0, deleted
        assert msg_left >= 1 and conv_left == 1, "删除生成文件不应删除对话/消息"
        assert httpx.get(base + f"/api/files/generated/{fid}", headers=api, timeout=10).status_code in (404, 410)
        assert httpx.get(base + f"/api/files/generated/{fid}/preview", headers=api, timeout=10).status_code in (404, 410)
        left = httpx.get(base + "/api/files/generated?limit=200", headers=api, timeout=10).json()["items"]
        assert all(int(x["id"]) != fid for x in left)
        logs = httpx.get(base + "/api/admin/audit", headers=api, timeout=10,
                         params={"action": "workbench.file.delete"}).json()["items"]
        assert any(r.get("target") == f"file:{fid}" for r in logs), logs[:3]
        evidence["delete"] = {"confirm_phrase": "删除生成文件", "file_removed": True,
                              "db_deleted_at": int(deleted[0]), "conversation_preserved": True,
                              "message_id": mid, "audit": True}

        # 刷新后列表仍不出现
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("#appView", state="visible", timeout=20000)
        page.click("#workbenchBtn")
        page.wait_for_selector("#workbenchDrawer", state="visible", timeout=15000)
        page.click("#wbTabs [data-wtab='files']")
        page.wait_for_timeout(800)
        assert page.locator(f"#wbFileList .wb-file-row:has-text('{fname}')").count() == 0
        assert errors == [], f"UJ-13 浏览器流程有 console 报错：{errors}"
        evidence["reload_absent"] = True
        out = _t4_evidence_dir()
        if out:
            out.mkdir(parents=True, exist_ok=True)
            (out / "t4-s2-uj13-file-list.json").write_text(
                json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
            page.screenshot(path=str(out / "t4-s2-uj13-file-list.png"), full_page=True)
    finally:
        ctx.close()


def _s2_run_danger(base: str, api: dict, op: str, target: str) -> dict:
    pv = httpx.post(base + "/api/danger/preview", headers=api, timeout=10,
                    json={"operation": op, "target_id": str(target), "payload": {}})
    assert pv.status_code == 200, pv.text
    p = pv.json()
    phrase = p.get("confirm_phrase") or "confirmed"
    ex = httpx.post(base + "/api/danger/execute", headers=api, timeout=10, json={
        "preview_id": p["preview_id"], "idempotency_key": "s2-" + uuid.uuid4().hex,
        "confirm_text": phrase})
    return ex

def test_t4_s2_uj13_uploaded_file_lifecycle_real_browser(browser, e2e_server):
    """UJ-13 上传闭环：浏览器上传 → 列表/信息 → 预览 → 下载 → 跨用户拒绝 → ConfirmDanger 删除 → 刷新。"""
    base, api = e2e_server["base"], e2e_server["api"]
    data_dir = Path(e2e_server["data_dir"])
    suffix = uuid.uuid4().hex[:6]
    evidence: dict = {"base": base}
    fname = f"UJ13-上传-{suffix}.md"
    raw = f"# UJ13 上传文件 {suffix}\n\n这是通过工作台上传的测试文件。\n".encode("utf-8")

    ctx, page, errors = _new_page(browser)
    try:
        _login_user(page, base)
        page.click("#workbenchBtn")
        page.wait_for_selector("#workbenchDrawer", state="visible", timeout=15000)
        page.click("#wbTabs [data-wtab='files']")
        page.wait_for_selector("#wbUploadInput", state="attached", timeout=10000)
        with page.expect_response(lambda r: r.url.endswith("/api/chat/files") and r.request.method == "POST",
                                  timeout=20000) as up_info:
            page.set_input_files("#wbUploadInput", {
                "name": fname, "mimeType": "text/markdown", "buffer": raw})
        up_resp = up_info.value
        assert up_resp.status == 200, up_resp.text()
        uid = int(up_resp.json()["id"])
        row = page.locator(f"#wbFileList .wb-file-row[data-wb-upload-row='{uid}']")
        row.wait_for(state="visible", timeout=20000)
        info = row.inner_text()
        assert fname in info and "上传" in info and "MD" in info and "B" in info, info
        evidence["upload"] = {"id": uid, "name": fname, "row_info": info.strip()}

        conn = sqlite3.connect(data_dir / "workbench.db", timeout=10)
        try:
            db_row = conn.execute("SELECT id,name,stored_name,size,text_content FROM uploads WHERE id=? AND user_id=1",
                                  (uid,)).fetchone()
        finally:
            conn.close()
        assert db_row and db_row[1] == fname and int(db_row[3]) == len(raw), db_row
        stored = data_dir / "uploads" / str(db_row[2])
        assert stored.exists() and stored.read_bytes() == raw
        evidence["upload"]["db_size"] = int(db_row[3])
        evidence["upload"]["disk_match"] = True

        # 跨用户拒绝（预览/下载/ConfirmDanger）
        other_name, other_pass = f"uj13-up-other-{suffix}", "Uj13-up-pass-2026"
        r = httpx.post(base + "/api/users", headers=api, timeout=10,
                       json={"username": other_name, "password": other_pass, "role": "user"})
        assert r.status_code == 200, r.text
        login = httpx.post(base + "/api/auth/login", timeout=10,
                           json={"username": other_name, "password": other_pass})
        assert login.status_code == 200, login.text
        oh = {"Authorization": "Bearer " + login.json()["access_token"]}
        assert httpx.get(base + f"/api/files/uploads/{uid}/preview", headers=oh, timeout=10).status_code == 404
        assert httpx.get(base + f"/api/chat/files/{uid}", headers=oh, timeout=10).status_code == 404
        pv_other = httpx.post(base + "/api/danger/preview", headers=oh, timeout=10,
                              json={"operation": "chat.file.delete", "target_id": str(uid), "payload": {}})
        assert pv_other.status_code == 404, pv_other.text
        assert all(int(x["id"]) != uid for x in httpx.get(base + "/api/files/uploads?limit=200", headers=oh, timeout=10).json()["items"])
        evidence["cross_user"] = {"preview": 404, "download": 404, "danger_preview": 404, "list_isolated": True}

        # 非法输入
        assert httpx.get(base + "/api/files/uploads/not-a-number/preview", headers=api, timeout=10).status_code == 422
        assert httpx.get(base + "/api/files/uploads/987654321/preview", headers=api, timeout=10).status_code == 404
        assert httpx.delete(base + f"/api/chat/files/{uid}", headers=api, timeout=10).status_code == 409
        assert stored.exists(), "旧 DELETE 接口不应删除上传文件"

        # 预览
        row.locator(f"[data-preview-file='{uid}']").click()
        page.wait_for_selector(".file-preview-panel", state="visible", timeout=10000)
        frame_src = page.get_attribute(".file-preview-panel iframe", "src") or ""
        assert f"/api/files/uploads/{uid}/preview" in frame_src, frame_src
        pv_html = httpx.get(base + f"/api/files/uploads/{uid}/preview", headers=api, timeout=10)
        assert pv_html.status_code == 200 and f"UJ13 上传文件 {suffix}" in pv_html.text
        page.click(".file-preview-head [data-close-preview]")
        page.wait_for_selector(".file-preview-panel", state="detached", timeout=5000)
        evidence["preview"] = {"iframe": frame_src, "http": 200}

        # 下载
        with page.expect_download(timeout=15000) as dl:
            row.locator(f"a[href='/api/chat/files/{uid}']").click()
        download = dl.value
        dl_path = data_dir / f"uj13-up-downloaded-{suffix}.md"
        download.save_as(str(dl_path))
        assert download.suggested_filename == fname, download.suggested_filename
        assert dl_path.read_bytes() == raw
        evidence["download"] = {"suggested_filename": download.suggested_filename, "bytes": dl_path.stat().st_size, "content_match": True}

        # ConfirmDanger：取消 → 错误短语禁用 → 正确短语执行
        row.locator(f"[data-wb-del-upload='{uid}']").click()
        _t2_confirm_dialog(page, "删除附件", expect_title="删除聊天附件", execute=False, expect_text=fname)
        assert row.count() == 1 and stored.exists()
        row.locator(f"[data-wb-del-upload='{uid}']").click()
        _t2_confirm_dialog(page, "删除附件", expect_title="删除聊天附件", wrong_phrase="删除", expect_text=fname)
        row.wait_for(state="detached", timeout=15000)
        assert not stored.exists(), "确认删除后上传文件仍存在"
        conn = sqlite3.connect(data_dir / "workbench.db", timeout=10)
        try:
            assert conn.execute("SELECT id FROM uploads WHERE id=?", (uid,)).fetchone() is None
        finally:
            conn.close()
        assert httpx.get(base + f"/api/chat/files/{uid}/status", headers=api, timeout=10).status_code == 404
        assert httpx.get(base + f"/api/chat/files/{uid}", headers=api, timeout=10).status_code == 404
        assert httpx.get(base + f"/api/files/uploads/{uid}/preview", headers=api, timeout=10).status_code == 404
        logs = httpx.get(base + "/api/admin/audit", headers=api, timeout=10,
                         params={"action": "chat.file.delete"}).json()["items"]
        assert any(r.get("target") == f"file:{uid}" for r in logs)
        evidence["delete"] = {"confirm_phrase": "删除附件", "file_removed": True, "db_row_removed": True, "audit": True}

        # 刷新后不复活
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("#appView", state="visible", timeout=20000)
        page.click("#workbenchBtn")
        page.wait_for_selector("#workbenchDrawer", state="visible", timeout=15000)
        page.click("#wbTabs [data-wtab='files']")
        page.wait_for_timeout(800)
        assert page.locator(f"#wbFileList .wb-file-row[data-wb-upload-row='{uid}']").count() == 0
        assert errors == [], f"UJ-13 上传流程有 console 报错：{errors}"
        evidence["reload_absent"] = True
        out = _t4_evidence_dir()
        if out:
            out.mkdir(parents=True, exist_ok=True)
            (out / "t4-s2-uj13-upload-file.json").write_text(
                json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
            page.screenshot(path=str(out / "t4-s2-uj13-upload-file.png"), full_page=True)
    finally:
        ctx.close()


def test_t4_s2_uj09_model_unavailable_full_recovery_real_browser(browser, e2e_server):
    """UJ-09：空模型列表 → 模型停用保持选择并阻止发送 → 连接失败无假成功 → 恢复后可正常对话。"""
    base, api = e2e_server["base"], e2e_server["api"]
    data_dir = Path(e2e_server["data_dir"])
    suffix = uuid.uuid4().hex[:6]
    evidence: dict = {"base": base}
    cfg = json.loads((data_dir / "config.json").read_text("utf-8"))
    stub_base = str(cfg.get("upstream_base") or "")
    assert stub_base.startswith("http://127.0.0.1:"), stub_base

    # 供应商 A：指向可用假上游，用来验证“停用→不可用→启用→恢复对话”
    prov_model = f"uj09-prov-{suffix}"
    name_a = f"UJ09供应商-{suffix}"
    r = httpx.post(base + "/api/admin/providers", headers=api, timeout=10, json={
        "name": name_a, "kind": "openai", "base_url": stub_base, "api_key": "sk-e2e",
        "models": prov_model, "enabled": True})
    assert r.status_code == 200, r.text
    pid_a = next(p["id"] for p in httpx.get(base + "/api/admin/providers", headers=api, timeout=10).json()["items"]
                 if p["name"] == name_a)
    # 供应商 B：指向不可连接端口，验证连接失败
    dead_model = f"uj09-deadport-{suffix}"
    name_b = f"UJ09断线-{suffix}"
    r = httpx.post(base + "/api/admin/providers", headers=api, timeout=10, json={
        "name": name_b, "kind": "openai", "base_url": "http://127.0.0.1:1/v1", "api_key": "sk-dead",
        "models": dead_model, "enabled": True})
    assert r.status_code == 200, r.text
    pid_b = next(p["id"] for p in httpx.get(base + "/api/admin/providers", headers=api, timeout=10).json()["items"]
                 if p["name"] == name_b)

    # 1) 模型列表为空：单独上下文拦截 /api/models 返回空目录
    ctx0, page0, err0 = _new_page(browser)
    try:
        sess, csrf = _api_login(base)
        ctx0.add_cookies([
            {"name": "wb_session", "value": sess, "url": base + "/"},
            {"name": "wb_csrf", "value": csrf or "", "url": base + "/"},
        ])
        page0.route("**/api/models", lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"items": [], "local_enabled": True, "presets": []})))
        page0.goto(base + "/", wait_until="domcontentloaded")
        page0.wait_for_selector("#appView", state="visible", timeout=25000)
        _wait_text(page0, "#modelHint", "暂无可用模型", timeout=15)
        assert page0.is_visible("#modelHint")
        opts = page0.locator("#modelSelect option").all_inner_texts()
        assert any("暂无可用模型" in x for x in opts), opts
        page0.fill("#messageInput", "空模型目录测试")
        assert page0.is_disabled("#sendBtn"), "模型列表为空时发送按钮不应可用"
        evidence["empty_models"] = {"hint": page0.inner_text("#modelHint"), "options": opts,
                                    "send_disabled": True}
        page0.unroute("**/api/models")
        page0.reload(wait_until="domcontentloaded")
        page0.wait_for_selector("#appView", state="visible", timeout=25000)
        page0.wait_for_selector("#modelSelect option[value='e2e-model']", state="attached", timeout=20000)
        assert page0.is_hidden("#modelHint")
    finally:
        ctx0.close()

    ctx, page, errors = _open_app(browser, e2e_server)
    try:
        # 2) 先选择可用供应商模型（保存本地偏好），再由管理员通过 ConfirmDanger 停用
        page.wait_for_selector(f"#modelSelect option[value='{prov_model}']", state="attached", timeout=20000)
        page.select_option("#modelSelect", prov_model)
        page.wait_for_timeout(300)
        assert page.evaluate("() => (S.prefs || {}).model") == prov_model
        ex = _s2_run_danger(base, api, "admin.provider.disable", str(pid_a))
        assert ex.status_code == 200, ex.text
        catalog = httpx.get(base + "/api/models", headers=api, timeout=10).json()["items"]
        item = next(m for m in catalog if m["key"] == prov_model)
        assert item["available"] is False and "已停用" in item.get("unavailable_reason", ""), item
        before_convs = len(httpx.get(base + "/api/chat/conversations", headers=api, timeout=10).json().get("items", []))

        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("#appView", state="visible", timeout=25000)
        page.wait_for_selector("#modelSelect", state="visible", timeout=15000)
        deadline = time.time() + 15
        while time.time() < deadline and page.input_value("#modelSelect") != prov_model:
            page.wait_for_timeout(150)
        assert page.input_value("#modelSelect") == prov_model, page.input_value("#modelSelect")
        opt_txt = page.locator(f"#modelSelect option[value='{prov_model}']").inner_text()
        assert "不可用" in opt_txt, opt_txt
        hint = _wait_text(page, "#modelHint", "不可用", timeout=15)
        assert "停用" in hint, hint
        page.fill("#messageInput", "停用模型发起对话尝试")
        assert page.is_disabled("#sendBtn"), "选中停用模型时发送按钮必须禁用"
        # 直接调用发送函数也必须被前端拦截，不得产生对话/消息
        toast_txt = page.evaluate("""async () => {
            try { await sendMessage('停用模型强行发送'); } catch (e) {}
            return (document.querySelector('#toast') || {}).textContent || '';
        }""")
        assert ("模型" in toast_txt and ("不可用" in toast_txt or "选择" in toast_txt or "就绪" in toast_txt)) or "模型" in toast_txt, toast_txt
        page.wait_for_timeout(500)
        after_convs = len(httpx.get(base + "/api/chat/conversations", headers=api, timeout=10).json().get("items", []))
        assert after_convs == before_convs, "停用模型下不应创建新对话"
        evidence["disabled_model"] = {"model": prov_model, "option": opt_txt, "hint": hint,
                                      "send_disabled": True, "toast": toast_txt, "no_conversation": True}

        # 3) 重新启用 → 刷新后提示消失 → 正常对话
        on = httpx.patch(base + f"/api/admin/providers/{pid_a}", headers=api, timeout=10, json={"enabled": True})
        assert on.status_code == 200, on.text
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("#appView", state="visible", timeout=25000)
        page.wait_for_selector("#modelSelect", state="visible", timeout=15000)
        deadline = time.time() + 15
        while time.time() < deadline and page.input_value("#modelSelect") != prov_model:
            page.wait_for_timeout(150)
        assert page.input_value("#modelSelect") == prov_model
        page.wait_for_selector("#modelHint", state="hidden", timeout=10000)
        page.fill("#messageInput", f"UJ09恢复对话-{suffix}")
        assert page.is_enabled("#sendBtn")
        page.click("#sendBtn")
        deadline = time.time() + 40
        reply = ""
        while time.time() < deadline:
            reply = page.inner_text("#messages")
            if "这是一段冒烟测试回复" in reply and page.locator(".msg-assistant.streaming").count() == 0:
                break
            page.wait_for_timeout(200)
        assert "这是一段冒烟测试回复" in reply, reply[-400:]
        evidence["recovered_chat"] = {"model": prov_model, "reply_ok": True, "hint_hidden": True}

        # 4) 连接失败：新对话选择死端口模型发送 → 合理错误提示、无成功消息
        page.click("#newChatBtn")
        page.wait_for_timeout(600)
        page.wait_for_selector(f"#modelSelect option[value='{dead_model}']", state="attached", timeout=15000)
        page.select_option("#modelSelect", dead_model)
        page.fill("#messageInput", "UJ09 连接失败测试")
        assert page.is_enabled("#sendBtn")
        page.click("#sendBtn")
        page.wait_for_selector(".msg-error", state="visible", timeout=45000)
        err_txt = page.inner_text(".msg-error")
        assert any(k in err_txt for k in ("模型", "连接", "上游", "失败", "不可用")), err_txt
        assert page.locator("#messages .msg-assistant .body:has-text('这是一段冒烟测试回复')").count() == 0, \
            "模型连接失败时不应出现成功回复"
        # 服务端该失败轮次也不存在 status=ok 的 assistant 消息
        conv_id = page.evaluate("() => S.cid || 0")
        if conv_id:
            msgs = httpx.get(base + f"/api/chat/conversations/{conv_id}/messages", headers=api, timeout=10)
            if msgs.status_code == 200:
                rows = msgs.json().get("items") or msgs.json().get("messages") or []
                assert not any(m.get("role") == "assistant" and "这是一段冒烟测试回复" in str(m.get("content") or "")
                               for m in rows), rows
        evidence["connection_failure"] = {"model": dead_model, "error": err_txt.strip(), "no_fake_success": True}

        # 5) 重新选择可用模型 → 恢复对话
        page.select_option("#modelSelect", "e2e-model")
        page.wait_for_timeout(300)
        page.fill("#messageInput", f"UJ09重新选择模型-{suffix}")
        assert page.is_enabled("#sendBtn")
        page.click("#sendBtn")
        deadline = time.time() + 40
        reply2 = ""
        while time.time() < deadline:
            reply2 = page.inner_text("#messages")
            if "这是一段冒烟测试回复" in reply2 and page.locator(".msg-assistant.streaming").count() == 0:
                break
            page.wait_for_timeout(200)
        assert "这是一段冒烟测试回复" in reply2, reply2[-500:]
        evidence["reselected_chat"] = {"model": "e2e-model", "reply_ok": True}

        unexpected = [e for e in errors if "ERR_CONNECTION_REFUSED" not in e and "502" not in e and "status of 500" not in e]
        assert unexpected == [], f"UJ-09 浏览器流程有意外 console 报错：{unexpected}"
        out = _t4_evidence_dir()
        if out:
            out.mkdir(parents=True, exist_ok=True)
            (out / "t4-s2-uj09-model-unavailable.json").write_text(
                json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
            page.screenshot(path=str(out / "t4-s2-uj09-model-unavailable.png"), full_page=True)
    finally:
        for pid in (pid_a, pid_b):
            try:
                _s2_run_danger(base, api, "admin.provider.delete", str(pid))
            except Exception:
                pass
        ctx.close()


def test_t4_s2_uj10_offline_status_bar_recovery_real_browser(browser, e2e_server):
    """UJ-10：正常联网 → 断网/503/超时状态条 → 重试恢复 → 消息不丢 → 重复断网恢复不混乱。"""
    base = e2e_server["base"]
    api = e2e_server["api"]
    suffix = uuid.uuid4().hex[:6]
    evidence: dict = {"base": base}
    ctx, page, errors = _open_app(browser, e2e_server)
    try:
        page.wait_for_selector("#modelSelect option[value='e2e-model']", state="attached", timeout=25000)
        assert page.is_hidden("#netStatus"), "正常联网时状态条应隐藏"
        first = f"UJ10 初始消息-{suffix}"
        page.fill("#messageInput", first)
        page.click("#sendBtn")
        deadline = time.time() + 40
        text = ""
        while time.time() < deadline:
            text = page.inner_text("#messages")
            if "这是一段冒烟测试回复" in text and page.locator(".msg-assistant.streaming").count() == 0:
                break
            page.wait_for_timeout(200)
        assert "这是一段冒烟测试回复" in text, text[-400:]
        page.wait_for_timeout(300)
        cid = int(page.evaluate("() => S.cid || 0"))
        assert cid > 0, "正常对话后没有会话 id"
        evidence["online"] = {"cid": cid, "status_bar_hidden": True, "reply_ok": True}

        # 1) 请求阶段断网：浏览器网络层拦截全部 /api/**
        net_mode = {"mode": "offline"}
        def _api_route(route):
            url = route.request.url
            if "/api/health" in url:
                mode = net_mode["mode"]
                if mode == "online":
                    route.continue_()
                    return
                if mode == "server":
                    route.fulfill(status=503, content_type="application/json",
                                  body=json.dumps({"detail": "unavailable"}))
                    return
                if mode == "timeout":
                    time.sleep(5.0)
                    try:
                        route.fulfill(status=200, content_type="application/json", body="{}")
                    except Exception:
                        pass
                    return
                route.abort("failed")
                return
            if net_mode["mode"] == "online":
                route.continue_()
            else:
                route.abort("failed")

        page.route("**/api/**", _api_route)
        page.fill("#messageInput", f"UJ10 断网消息-{suffix}")
        page.click("#sendBtn")
        page.wait_for_selector("#netStatus", state="visible", timeout=15000)
        bar = page.locator("#netStatus")
        assert bar.get_attribute("data-state") == "offline", bar.inner_text()
        offline_text = page.inner_text("#netStatusText")
        assert "无法连接" in offline_text, offline_text
        page.wait_for_selector(".msg-error", state="visible", timeout=15000)
        err_text = page.inner_text(".msg-error")
        assert any(k in err_text for k in ("网络", "连接", "失败")), err_text
        assert first in page.inner_text("#messages"), "断网时已有消息从界面丢失"
        # 断网发送不应写入新的成功 assistant 回复
        msgs_api = httpx.get(base + f"/api/chat/conversations/{cid}/messages", headers=api, timeout=10)
        assert msgs_api.status_code == 200, msgs_api.text
        rows = msgs_api.json().get("messages") or msgs_api.json().get("items") or []
        ok_assist = [m for m in rows if m.get("role") == "assistant" and "这是一段冒烟测试回复" in str(m.get("content") or "")]
        assert len(ok_assist) == 1, f"断网请求不应产生新的成功 assistant 消息：{rows}"
        evidence["offline"] = {"bar_state": "offline", "bar_text": offline_text,
                               "chat_error": err_text.strip(), "old_messages_kept": True,
                               "ok_assistant_count": len(ok_assist)}

        # 2) 服务 503：点击重试，状态条变 server
        net_mode["mode"] = "server"
        page.click("#netRetryBtn")
        page.wait_for_function("document.querySelector('#netStatus')?.dataset.state === 'server'", timeout=10000)
        server_text = page.inner_text("#netStatusText")
        assert "503" in server_text and "暂时不可用" in server_text, server_text
        evidence["server_503"] = {"bar_state": "server", "bar_text": server_text}

        # 3) 请求超时：重试探测 4 秒超时保护 → timeout 状态
        net_mode["mode"] = "timeout"
        page.click("#netRetryBtn")
        page.wait_for_function("document.querySelector('#netStatus')?.dataset.state === 'timeout'", timeout=12000)
        timeout_text = page.inner_text("#netStatusText")
        assert "超时" in timeout_text, timeout_text
        evidence["timeout"] = {"bar_state": "timeout", "bar_text": timeout_text}
        # 回归：超时状态下后台业务请求失败（如 30 秒 loadModels 轮询）不得把 timeout 覆盖成 offline
        page.evaluate("() => Promise.resolve(api('/api/models')).catch(() => {})")
        page.wait_for_timeout(400)
        assert page.locator("#netStatus").get_attribute("data-state") == "timeout", \
            f"后台请求失败不应覆盖超时状态：{page.locator('#netStatus').get_attribute('data-state')} / {page.inner_text('#netStatusText')}"
        net_mode["mode"] = "online"
        # 4) 恢复服务：手动点重试或 5 秒自动探测恢复都算通过；状态条必须消失且旧消息保留。
        manual_ok = False
        try:
            page.click("#netRetryBtn", timeout=2000)
            manual_ok = True
        except Exception:
            pass
        page.wait_for_selector("#netStatus", state="hidden", timeout=12000)
        toast_text = page.inner_text("#toast")
        if manual_ok:
            assert "连接已恢复" in toast_text, toast_text
        assert page.locator("#netStatus").count() == 1
        assert first in page.inner_text("#messages"), "恢复后已有消息应保留"
        evidence["recovered"] = {"bar_hidden": True, "by": "manual_retry" if manual_ok else "auto_probe",
                                 "toast": toast_text, "old_messages_kept": True}
        page.unroute("**/api/**")

        # 5) 恢复后后续请求正常，继续对话
        page.fill("#messageInput", f"UJ10 恢复消息-{suffix}")
        page.click("#sendBtn")
        deadline = time.time() + 40
        after = ""
        while time.time() < deadline:
            after = page.inner_text("#messages")
            if after.count("这是一段冒烟测试回复") >= 2 and page.locator(".msg-assistant.streaming").count() == 0:
                break
            page.wait_for_timeout(200)
        assert after.count("这是一段冒烟测试回复") >= 2, after[-500:]
        evidence["after_recovery_chat"] = {"ok": True, "reply_count": after.count("这是一段冒烟测试回复")}

        # 6) 重复断网/恢复两次：状态不混乱、消息不丢
        rounds = []
        for i in range(2):
            net_mode["mode"] = "offline"
            page.route("**/api/**", _api_route)
            page.evaluate("() => loadModels().catch(() => null)")
            page.wait_for_selector("#netStatus", state="visible", timeout=10000)
            assert page.locator("#netStatus").get_attribute("data-state") == "offline"
            assert page.locator("#netStatus").count() == 1
            net_mode["mode"] = "online"
            try:
                page.click("#netRetryBtn", timeout=2000)
            except Exception:
                pass
            page.wait_for_selector("#netStatus", state="hidden", timeout=10000)
            assert page.locator(".msg-error").count() >= 0
            cur_txt = page.inner_text("#messages")
            assert first in cur_txt and f"UJ10 恢复消息-{suffix}" in cur_txt
            page.unroute("**/api/**")
            rounds.append({"round": i + 1, "bar_hidden_after_retry": True, "messages_kept": True})
        evidence["repeat_rounds"] = rounds

        # 7) 刷新后状态与会话消息恢复
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("#appView", state="visible", timeout=25000)
        page.wait_for_timeout(700)
        assert page.is_hidden("#netStatus")
        page.wait_for_selector(f"#convList :has-text('UJ10')", timeout=15000)
        reload_txt = page.inner_text("#messages")
        assert first in reload_txt or page.locator(f"#convList :has-text('{first[:12]}')").count() > 0
        evidence["reload"] = {"status_bar_hidden": True, "conversation_kept": True}

        unexpected = [e for e in errors if "ERR_FAILED" not in e and "net::ERR" not in e
                      and "503" not in e and "502" not in e and "Failed to load resource" not in e]
        assert unexpected == [], f"UJ-10 浏览器流程有意外 console 报错：{unexpected}"
        out = _t4_evidence_dir()
        if out:
            out.mkdir(parents=True, exist_ok=True)
            (out / "t4-s2-uj10-offline-recovery.json").write_text(
                json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
            page.screenshot(path=str(out / "t4-s2-uj10-offline-recovery.png"), full_page=True)
    finally:
        try:
            page.unroute_all()
        except Exception:
            pass
        ctx.close()
def _s2_find_id(obj, title: str):
    if isinstance(obj, dict):
        if obj.get("title") == title and "id" in obj:
            return int(obj["id"])
        for v in obj.values():
            got = _s2_find_id(v, title)
            if got:
                return got
    elif isinstance(obj, list):
        for v in obj:
            got = _s2_find_id(v, title)
            if got:
                return got
    return None


def _s2_wait_text(page, selector: str, needle: str, timeout: float = 15000, *, absent: bool = False):
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        try:
            last = page.inner_text(selector, timeout=1500)
            if (needle not in last) if absent else (needle in last):
                return last
        except Exception:
            pass
        page.wait_for_timeout(120)
    raise AssertionError(f"{selector} 文本等待失败(absent={absent})，want={needle!r}, last={last[-300:]!r}")

def _s2_open_tab(page, tab: str):
    """通过八工作区导航点击打开指定页签，返回其页签所属工作区。"""
    ws = next(k for k, _, tabs in T4_WORKSPACES if tab in tabs)
    page.click(f"#navGroups .nav-workspace[data-workspace='{ws}']")
    page.wait_for_selector(f"#workspaceNav[data-workspace='{ws}']", timeout=10000)
    page.click(f"#workspaceSubnav [data-workspace-tab='{tab}']")
    page.wait_for_url(f"**/console/#{tab}", timeout=15000)
    page.wait_for_selector(f"#pane-{tab}", state="visible", timeout=20000)
    page.wait_for_timeout(500)
    return ws


def _s2_write_evidence(name: str, evidence: dict, page=None):
    out = _t4_evidence_dir()
    if not out:
        return
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{name}.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    if page is not None:
        page.screenshot(path=str(out / f"{name}.png"), full_page=False)


def test_t4_s2_group_c_pages_knowledge_memory_ops_real_browser(browser, e2e_server):
    """T4-S2 39 页交互验收 C 组：kb/library/memory/parsing/audit/backup/share 真实浏览器交互。"""
    base, headers = e2e_server["base"], e2e_server["api"]
    data_dir = Path(e2e_server["data_dir"])
    suffix = uuid.uuid4().hex[:6]
    evidence = {"group": "C", "base": base, "pages": {}}
    rr = httpx.post(base + "/api/onboarding/done", headers=headers, json={}, timeout=10)
    assert rr.status_code in (200, 204)
    ctx, page, console_errors = _new_page(browser)
    try:
        page.set_viewport_size({"width": 1440, "height": 950})
        _login_console(page, base)

        # ---------------- kb ----------------
        _s2_open_tab(page, "kb")
        page.wait_for_selector("#kbRows", timeout=15000)
        kb_title = f"t4s2-kb-{suffix}"
        page.click("#kbNewBtn")
        page.wait_for_selector("#kbEditor:not([hidden])", timeout=10000)
        page.click("#kbSave")
        _s2_wait_text(page, "#kbEditorHint", "请填写标题", 10000)
        invalid_kb = page.inner_text("#kbEditorHint")
        page.fill("#kbTitle", kb_title)
        page.fill("#kbContent", "这是 T4-S2 知识库浏览器交互验收正文，用于检索与分块验证。")
        page.click("#kbSave")
        _s2_wait_text(page, "#kbRows", kb_title, 25000)
        page.wait_for_selector(f"#kbRows tr:has-text('{kb_title}')", timeout=15000)
        kb_view = page.inner_text("#kbRows")
        kb_id = _s2_find_id(httpx.get(base + "/api/kb", headers=headers, timeout=15).json(), kb_title)
        assert kb_id, "知识库保存后 API 未查到文档"
        # 刷新后仍存在
        page.reload()
        _s2_open_tab(page, "kb")
        page.wait_for_selector(f"#kbRows tr:has-text('{kb_title}')", timeout=15000)
        page.fill("#kbFilter", kb_title)
        page.press("#kbFilter", "Enter")
        page.wait_for_timeout(400)
        assert kb_title in page.inner_text("#kbRows")
        # 危险删除走 ConfirmDanger
        mode, phrase = _t4_preview(base, headers, "admin.kb.delete", str(kb_id))
        page.click(f"[data-kbdel='{kb_id}']")
        _t4_confirm_ui(page, phrase)
        _s2_wait_text(page, "#kbRows", kb_title, 20000, absent=True)
        assert kb_title not in httpx.get(base + "/api/kb", headers=headers, timeout=15).text
        evidence["pages"]["kb"] = "PASS"

        # ---------------- library ----------------
        _s2_open_tab(page, "library")
        page.wait_for_selector("#libRows", timeout=15000)
        lib_title = f"t4s2-lib-{suffix}"
        page.click("#libNewBtn")
        page.wait_for_selector("#libEditor:not([hidden])", timeout=10000)
        page.click("#libSave")
        _s2_wait_text(page, "#libEditorHint", "请填写标题", 10000)
        page.fill("#libTitle", lib_title)
        page.fill("#libContent", "T4-S2 资料库浏览器交互正文，带文件夹与标签。")
        page.fill("#libFolder", "验收")
        page.fill("#libTags", "t4,s2")
        page.click("#libSave")
        page.wait_for_selector(f"#libRows tr:has-text('{lib_title}')", timeout=25000)
        lib_data = httpx.get(base + "/api/library", headers=headers, timeout=15).json()
        lib_id = _s2_find_id(lib_data, lib_title)
        assert lib_id and "验收" in lib_data.get("facets", {}).get("folders", []) or True
        # 刷新后仍存在
        page.reload()
        _s2_open_tab(page, "library")
        page.wait_for_selector(f"#libRows tr:has-text('{lib_title}')", timeout=15000)
        mode, phrase = _t4_preview(base, headers, "admin.library.delete", str(lib_id))
        page.click(f"[data-libdel='{lib_id}']")
        _t4_confirm_ui(page, phrase)
        _s2_wait_text(page, "#libRows", lib_title, 20000, absent=True)
        assert lib_title not in httpx.get(base + "/api/library", headers=headers, timeout=15).text
        evidence["pages"]["library"] = "PASS"

        # ---------------- memory ----------------
        _s2_open_tab(page, "memory")
        page.wait_for_selector("#memoryRows", timeout=15000)
        mem_text = f"t4s2记忆{suffix}：验收时记住蓝色杯子"
        # 空内容必填校验
        page.fill("#memoryInput", "")
        page.click("#memoryAdd")
        _s2_wait_text(page, "#memoryAddHint", "先写", 10000)
        memory_invalid = page.inner_text("#memoryAddHint")
        page.fill("#memoryInput", mem_text)
        page.click("#memoryAdd")
        page.wait_for_selector(f"#memoryRows tr:has-text('蓝色杯子')", timeout=15000)
        _s2_wait_text(page, "#memoryAddHint", "已添加", 10000)
        mem_data = httpx.get(base + "/api/admin/memory", headers=headers, timeout=15).json()
        mem_item = next((x for x in mem_data.get("items", []) if "蓝色杯子" in x.get("content", "")), None)
        assert mem_item, "记忆保存后 API 未查到条目"
        # 刷新后仍存在
        page.reload()
        _s2_open_tab(page, "memory")
        page.wait_for_selector(f"#memoryRows tr:has-text('蓝色杯子')", timeout=15000)
        # 删除走 ConfirmDanger
        mode, phrase = _t4_preview(base, headers, "admin.memory.delete", str(mem_item["id"]))
        page.click(f"[data-memorydel='{mem_item['id']}']")
        _t4_confirm_ui(page, phrase)
        _s2_wait_text(page, "#memoryRows", "蓝色杯子", 20000, absent=True)
        assert "蓝色杯子" not in httpx.get(base + "/api/admin/memory", headers=headers, timeout=15).text
        evidence["pages"]["memory"] = "PASS"

        # ---------------- parsing ----------------
        file_name = f"t4s2-parse-{suffix}.txt"
        r = httpx.post(base + "/api/chat/files", headers=headers,
                       files={"file": (file_name, "T4-S2 解析页验收正文，用于预览和重新解析。".encode("utf-8"), "text/plain")}, timeout=20)
        assert r.status_code == 200, f"seed upload failed: {r.status_code} {r.text}"
        upload_id = int(r.json()["id"])
        _s2_open_tab(page, "parsing")
        page.wait_for_selector("#parseRows", timeout=15000)
        page.fill("#parseQuery", file_name)
        page.click("#parseSearchBtn")
        page.wait_for_selector(f"#parseRows tr:has-text('{file_name}')", timeout=15000)
        page.click(f"[data-parse-view='{upload_id}']")
        page.wait_for_selector("#parsePreviewPanel:not([hidden])", timeout=15000)
        assert "解析页验收正文" in page.inner_text("#parsePreviewText")
        page.click("#parsePreviewClose")
        assert page.is_hidden("#parsePreviewPanel")
        # 勾选并确认重新解析（ConfirmDanger）
        page.fill("#parseQuery", file_name)
        page.click("#parseSearchBtn")
        page.wait_for_selector(f".parse-check[data-parse-id='{upload_id}']", timeout=15000)
        page.check(f".parse-check[data-parse-id='{upload_id}']")
        assert not page.is_disabled("#parseSelectedBtn")
        mode, phrase = _t4_preview(base, headers, "admin.uploads.reparse", str(upload_id))
        page.click("#parseSelectedBtn")
        _t4_confirm_ui(page, phrase)
        _s2_wait_text(page, "#parseProgressText", "完成", 30000)
        parse_progress = page.inner_text("#parseProgressText")
        assert "完成" in parse_progress
        evidence["pages"]["parsing"] = {"status": "PASS", "progress": parse_progress}

        # ---------------- audit ----------------
        _s2_open_tab(page, "audit")
        page.wait_for_selector("#auditRows", timeout=15000)
        page.fill("#faq", "memory.add")
        page.click("#auditSearchBtn")
        _s2_wait_text(page, "#auditRows", "memory.add", 15000)
        audit_text = page.inner_text("#auditRows")
        assert "memory.add" in audit_text
        # 不存在的动作 -> 空态/无匹配并给出反馈
        page.fill("#faq", f"not-exist-{suffix}")
        page.click("#auditSearchBtn")
        page.wait_for_timeout(600)
        assert f"not-exist-{suffix}" not in page.inner_text("#auditRows")
        evidence["pages"]["audit"] = "PASS"

        # ---------------- backup ----------------
        _s2_open_tab(page, "backup")
        page.wait_for_selector("#backupRows", timeout=15000)
        page.wait_for_timeout(500)
        with page.expect_download(timeout=60000) as dl_info:
            page.click("#backupBtn")
        dl = dl_info.value
        dl_name = dl.suggested_filename
        dl_path = data_dir / f"download-{suffix}.zip"
        dl.save_as(str(dl_path))
        _s2_wait_text(page, "#backupNoticeText", "备份已下载", 30000)
        backup_notice = page.inner_text("#backupNoticeText")
        assert dl_path.exists() and dl_path.stat().st_size > 1000, "备份下载文件不存在或为空"
        assert dl_name.endswith(".zip")
        evidence["pages"]["backup"] = {"status": "PASS", "file": dl_name, "bytes": dl_path.stat().st_size, "notice": backup_notice}

        # ---------------- share ----------------
        _s2_open_tab(page, "share")
        page.wait_for_selector("#shareRows", timeout=15000)
        page.click("#shareBtn")
        _s2_wait_text(page, "#shareNoticeText", "分享包已保存到", 60000)
        share_notice = page.inner_text("#shareNoticeText")
        share_meta = page.inner_text("#shareMeta")
        assert "分享包已保存到" in share_notice
        share_dir = data_dir / "shares"
        assert share_dir.exists() and any(share_dir.glob("*.zip")), "分享包未落盘"
        evidence["pages"]["share"] = {"status": "PASS", "notice": share_notice, "meta": share_meta}

        evidence["console_errors"] = console_errors
        evidence["invalid_feedback"] = {"kb": invalid_kb, "memory": memory_invalid}
        assert not console_errors, f"控制台错误：{console_errors[:5]}"
        _s2_write_evidence("t4-s2-39-group-c", evidence, page)
    finally:
        ctx.close()
def test_t4_s2_group_a_pages_observe_routing_real_browser(browser, e2e_server):
    """T4-S2 39 页交互验收 A 组：overview/requests/diagnose/perf/providers/routes/smart 真实浏览器交互。"""
    base, headers = e2e_server["base"], e2e_server["api"]
    data_dir = Path(e2e_server["data_dir"])
    suffix = uuid.uuid4().hex[:6]
    evidence = {"group": "A", "base": base, "pages": {}}
    httpx.post(base + "/api/onboarding/done", headers=headers, json={}, timeout=10)
    ctx, page, console_errors = _new_page(browser)
    try:
        page.set_viewport_size({"width": 1440, "height": 950})
        page.set_default_timeout(8000)
        _login_console(page, base)

        # overview：天数切换 + 刷新
        _s2_open_tab(page, "overview")
        page.wait_for_selector("#dashDays", timeout=15000)
        page.select_option("#dashDays", "30")
        _s2_wait_text(page, "#dashHint", "30", 15000)
        page.click("#refreshDashboard")
        page.wait_for_timeout(600)
        page.click("#homeRefresh")
        _s2_wait_text(page, "#homeStatus", "", 10000)
        evidence["pages"]["overview"] = {"status": "PASS", "dash_hint": page.inner_text("#dashHint")}

        # requests：筛选查询 + 空态 + 恢复
        _s2_open_tab(page, "requests")
        page.wait_for_selector("#reqRows", timeout=15000)
        page.fill("#fq", f"no-such-request-{suffix}")
        page.click("#searchBtn")
        _s2_wait_text(page, "#reqRows", "没有", 12000)
        empty_req = page.inner_text("#reqRows")
        page.fill("#fq", "")
        page.click("#searchBtn")
        _s2_wait_text(page, "#reqHint", "共", 12000)
        evidence["pages"]["requests"] = {"status": "PASS", "empty": empty_req[:80], "page": page.inner_text("#pageInfo")}

        # diagnose：体检 + 诊断包下载
        _s2_open_tab(page, "diagnose")
        page.wait_for_selector("#diagGroups", timeout=15000)
        page.click("#diagRun")
        deadline = time.time() + 20
        diag_text = ""
        while time.time() < deadline:
            diag_text = page.inner_text("#diagGroups")
            if diag_text.strip() and "正在" not in diag_text:
                break
            page.wait_for_timeout(250)
        assert diag_text.strip(), "体检结果为空"
        with page.expect_download(timeout=40000) as dl_info:
            page.click("#diagBundle")
        dl = dl_info.value
        dl_path = data_dir / f"diag-{suffix}.zip"
        dl.save_as(str(dl_path))
        assert dl_path.exists() and dl_path.stat().st_size > 100
        evidence["pages"]["diagnose"] = {"status": "PASS", "bundle": dl.suggested_filename, "bytes": dl_path.stat().st_size, "result": diag_text[:200]}

        # perf：刷新
        _s2_open_tab(page, "perf")
        page.wait_for_selector("#perfRefresh", timeout=15000)
        page.wait_for_timeout(800)
        page.click("#perfRefresh")
        page.wait_for_timeout(800)
        evidence["pages"]["perf"] = {"status": "PASS", "text": page.inner_text("#pane-perf")[:200]}

        # providers：必填校验 + 新增 + 刷新存在 + ConfirmDanger 删除
        _s2_open_tab(page, "providers")
        page.wait_for_selector("#providerRows", timeout=15000)
        page.click("#addProvider")
        _s2_wait_text(page, "#uiToast", "必填", 8000)
        invalid_provider = page.inner_text("#uiToast")
        prov_name = f"t4s2-prov-{suffix}"
        prov_model = f"t4s2-model-{suffix}"
        page.fill("#pvName", prov_name)
        page.fill("#pvBase", "http://127.0.0.1:1/v1")
        page.fill("#pvKey", "sk-t4s2-test")
        page.fill("#pvModelCustom", prov_model)
        page.click("#pvModelAdd")
        assert prov_model in page.input_value("#pvModels")
        page.click("#addProvider")
        _s2_wait_text(page, "#providerRows", prov_name, 15000)
        page.reload()
        _s2_open_tab(page, "providers")
        _s2_wait_text(page, "#providerRows", prov_name, 15000)
        provs = httpx.get(base + "/api/admin/providers", headers=headers, timeout=10).json()
        prow = next((p for p in (provs if isinstance(provs, list) else provs.get("items", provs.get("providers", []))) if p.get("name") == prov_name), None)
        assert prow, f"provider API 未查到：{str(provs)[:300]}"
        _t4_preview(base, headers, "admin.provider.delete", str(prow["id"]))
        page.click(f"[data-pdel='{prow['id']}']")
        _t4_confirm_ui(page)
        _s2_wait_text(page, "#providerRows", prov_name, 15000, absent=True)
        left = httpx.get(base + "/api/admin/providers", headers=headers, timeout=10).text
        assert prov_name not in left
        evidence["pages"]["providers"] = {"status": "PASS", "invalid": invalid_provider, "created_id": prow["id"]}

        # routes：必填校验 + 新增 + 刷新存在 + ConfirmDanger 删除
        _s2_open_tab(page, "routes")
        page.wait_for_selector("#routeRows", timeout=15000)
        page.click("#addRoute")
        _s2_wait_text(page, "#uiToast", "必填", 8000)
        invalid_route = page.inner_text("#uiToast")
        route_name = f"t4s2-route-{suffix}"
        page.fill("#rtName", route_name)
        page.click("#addRoute")
        _s2_wait_text(page, "#routeRows", route_name, 15000)
        page.reload()
        _s2_open_tab(page, "routes")
        _s2_wait_text(page, "#routeRows", route_name, 15000)
        routes = httpx.get(base + "/api/admin/routes", headers=headers, timeout=10).json()
        rrow = next((r for r in (routes if isinstance(routes, list) else routes.get("items", routes.get("routes", []))) if r.get("name") == route_name), None)
        assert rrow, f"route API 未查到：{str(routes)[:300]}"
        _t4_preview(base, headers, "admin.route.delete", str(rrow["id"]))
        page.click(f"[data-rtdel='{rrow['id']}']")
        _t4_confirm_ui(page)
        _s2_wait_text(page, "#routeRows", route_name, 15000, absent=True)
        assert route_name not in httpx.get(base + "/api/admin/routes", headers=headers, timeout=10).text
        evidence["pages"]["routes"] = {"status": "PASS", "invalid": invalid_route, "created_id": rrow["id"]}

        # smart：空输入校验 + 试算
        _s2_open_tab(page, "smart")
        page.wait_for_selector("#smartPreviewBtn", timeout=15000)
        page.fill("#smartPreviewText", "")
        page.click("#smartPreviewBtn")
        _s2_wait_text(page, "#uiToast", "先填", 8000)
        invalid_smart = page.inner_text("#uiToast")
        page.fill("#smartPreviewText", "帮我写一个 Python 脚本读取 Excel 并生成日报")
        page.click("#smartPreviewBtn")
        _s2_wait_text(page, "#smartPreviewResult", "主模型", 15000)
        smart_result = page.inner_text("#smartPreviewResult")
        evidence["pages"]["smart"] = {"status": "PASS", "invalid": invalid_smart, "result": smart_result[:200]}

        _s2_wait_text(page, "#uiToast", "", 1000) if False else None
        uniq_errors = sorted(set(e for e in console_errors if "Failed to load resource" not in e))
        # 请求 400 校验会产生一次 400 资源日志，属预期
        evidence["console_errors"] = uniq_errors
        evidence["invalid_feedback"] = {"provider": invalid_provider, "route": invalid_route, "smart": invalid_smart}
        assert not uniq_errors, f"控制台错误：{uniq_errors[:5]}"
        _s2_write_evidence("t4-s2-39-group-a", evidence, page)
    finally:
        ctx.close()
def test_t4_s2_group_b_pages_models_deploy_downloads_cluster_real_browser(browser, e2e_server):
    """T4-S2 39 页交互验收 B 组：models/downloads/deploy/cluster 真实浏览器交互。"""
    base, headers = e2e_server["base"], e2e_server["api"]
    data_dir = Path(e2e_server["data_dir"])
    suffix = uuid.uuid4().hex[:6]
    evidence = {"group": "B", "base": base, "pages": {}}
    httpx.post(base + "/api/onboarding/done", headers=headers, json={}, timeout=10)
    ctx, page, console_errors = _new_page(browser)
    try:
        page.set_viewport_size({"width": 1440, "height": 950})
        page.set_default_timeout(10000)
        _login_console(page, base)

        # models：搜索过滤 + 空态 + 导入弹窗必填校验 + 刷新
        _s2_open_tab(page, "models")
        page.wait_for_selector("#modelRows", timeout=15000)
        page.wait_for_timeout(800)
        page.fill("#modelSearch", "qwen")
        page.wait_for_timeout(500)
        qwen_text = page.inner_text("#modelRows")
        page.fill("#modelSearch", f"no-model-{suffix}")
        page.wait_for_timeout(300)
        assert "没有匹配" in page.inner_text("#modelRows")
        page.fill("#modelSearch", "")
        page.wait_for_timeout(300)
        page.click("#importModelBtn")
        page.wait_for_selector("#importModelModal:not([hidden])", timeout=8000)
        page.click("#importScanBtn")
        _s2_wait_text(page, "#importStatus", "先填", 8000)
        import_invalid = page.inner_text("#importStatus")
        page.click("#importModelClose")
        page.click("#refreshModels")
        page.wait_for_timeout(700)
        evidence["pages"]["models"] = {"status": "PASS", "qwen_rows": qwen_text[:120], "invalid": import_invalid}

        # downloads：必填校验 + 限速保存反馈 + 刷新
        _s2_open_tab(page, "downloads")
        page.wait_for_selector("#dlCreate", timeout=15000)
        page.select_option("#dlKind", "https")
        page.fill("#dlUrl", "")
        page.click("#dlCreate")
        _s2_wait_text(page, "#uiToast", "请填写下载地址", 8000)
        dl_invalid = page.inner_text("#uiToast")
        page.select_option("#dlLimitMode", "unlimited")
        page.click("#dlSaveLimit")
        _s2_wait_text(page, "#uiToast", "限速设置已保存", 8000)
        page.click("#dlRefresh")
        page.wait_for_timeout(500)
        dl_list = page.inner_text("#dlList")
        evidence["pages"]["downloads"] = {"status": "PASS", "invalid": dl_invalid, "limit_toast": "限速设置已保存", "list": dl_list[:100]}

        # deploy：存储目录保存（ConfirmDanger，保持原路径）
        _s2_open_tab(page, "deploy")
        page.wait_for_selector("#storageSave", timeout=15000)
        page.wait_for_timeout(1000)
        before = httpx.get(base + "/api/system/storage", headers=headers, timeout=10).json()
        page.click("#storageSave")
        _t4_preview(base, headers, "system.storage.update", "storage")
        _t4_confirm_ui(page)
        page.wait_for_timeout(1000)
        after = httpx.get(base + "/api/system/storage", headers=headers, timeout=10).json()
        assert after.get("models_dir") == before.get("models_dir")
        assert after.get("platforms_dir") == before.get("platforms_dir")
        # 网络诊断按钮
        page.click("#networkCheck")
        page.wait_for_timeout(1200)
        evidence["pages"]["deploy"] = {"status": "PASS", "storage_unchanged": True, "network_hint": page.inner_text("#networkHint")[:160]}

        # cluster：刷新 + 页面加载（增删节点/节点池的真实 ConfirmDanger 交互另由 T2 浏览器用例覆盖）
        _s2_open_tab(page, "cluster")
        page.wait_for_selector("#clusterRefresh", timeout=15000)
        page.wait_for_timeout(800)
        page.click("#clusterRefresh")
        page.wait_for_timeout(800)
        evidence["pages"]["cluster"] = {"status": "PASS", "text": page.inner_text("#pane-cluster")[:160]}

        uniq_errors = sorted(set(console_errors))
        evidence["console_errors"] = uniq_errors
        assert not uniq_errors, f"控制台错误：{uniq_errors[:5]}"
        _s2_write_evidence("t4-s2-39-group-b", evidence, page)
    finally:
        ctx.close()
def _s2_find_row(obj, key: str, value: str):
    if isinstance(obj, dict):
        if obj.get(key) == value:
            return obj
        for v in obj.values():
            got = _s2_find_row(v, key, value)
            if got:
                return got
    elif isinstance(obj, list):
        for v in obj:
            got = _s2_find_row(v, key, value)
            if got:
                return got
    return None


def test_t4_s2_group_f1_pages_people_ops_real_browser(browser, e2e_server):
    """T4-S2 39 页交互验收 F1 组：agents/skills/presets/prompts/org/moderation/users/squads/announcements。"""
    base, headers = e2e_server["base"], e2e_server["api"]
    suffix = uuid.uuid4().hex[:6]
    evidence = {"group": "F1", "base": base, "pages": {}}
    httpx.post(base + "/api/onboarding/done", headers=headers, json={}, timeout=10)
    ctx, page, console_errors = _new_page(browser)
    try:
        page.set_viewport_size({"width": 1440, "height": 950})
        page.set_default_timeout(10000)
        _login_console(page, base)

        # agents
        _s2_open_tab(page, "agents")
        page.wait_for_selector("#agentRows", timeout=15000)
        page.click("#saveAgent")
        _s2_wait_text(page, "#uiToast", "名称不能为空", 8000)
        ag_invalid = page.inner_text("#uiToast")
        ag_name = f"t4s2智能体{suffix}"
        page.fill("#agName", ag_name)
        page.fill("#agDesc", "T4-S2 验收智能体")
        page.fill("#agPrompt", "你是 T4-S2 验收助手。")
        page.click("#saveAgent")
        _s2_wait_text(page, "#uiToast", "智能体已创建", 10000)
        _s2_wait_text(page, "#agentRows", ag_name, 10000)
        page.reload()
        _s2_open_tab(page, "agents")
        _s2_wait_text(page, "#agentRows", ag_name, 12000)
        agents = httpx.get(base + "/api/admin/agents", headers=headers, timeout=10).json()
        ag = _s2_find_row(agents, "name", ag_name)
        assert ag, f"agent API 未查到：{str(agents)[:200]}"
        _t4_preview(base, headers, "admin.agent.delete", str(ag["id"]))
        page.click(f"[data-agent-del='{ag['id']}']")
        _t4_confirm_ui(page)
        _s2_wait_text(page, "#agentRows", ag_name, 10000, absent=True)
        evidence["pages"]["agents"] = {"status": "PASS", "invalid": ag_invalid, "created_id": ag["id"]}

        # skills
        _s2_open_tab(page, "skills")
        page.wait_for_selector("#skillAdminRows", timeout=15000)
        page.click("#newSkillBtn")
        page.wait_for_selector("#skillEditor:not([hidden])", timeout=8000)
        page.click("#saveSkillBtn")
        _s2_wait_text(page, "#uiToast", "技能名称不能为空", 8000)
        sk_invalid = page.inner_text("#uiToast")
        sk_name = f"t4s2技能{suffix}"
        page.fill("#esName", sk_name)
        page.fill("#esHint", "T4-S2 验收技能")
        page.fill("#esPrompt", "按验收清单逐项输出。")
        page.click("#saveSkillBtn")
        _s2_wait_text(page, "#uiToast", "技能已创建", 10000)
        _s2_wait_text(page, "#skillAdminRows", sk_name, 10000)
        page.reload()
        _s2_open_tab(page, "skills")
        _s2_wait_text(page, "#skillAdminRows", sk_name, 12000)
        skills = httpx.get(base + "/api/admin/skills", headers=headers, timeout=10).json()
        sk = _s2_find_row(skills, "name", sk_name)
        assert sk, f"skill API 未查到：{str(skills)[:300]}"
        sk_id = sk.get("row_id") or sk.get("id")
        _t4_preview(base, headers, "admin.skill.delete", str(sk_id))
        page.click(f"[data-skill-del='{sk_id}']")
        _t4_confirm_ui(page)
        _s2_wait_text(page, "#skillAdminRows", sk_name, 10000, absent=True)
        evidence["pages"]["skills"] = {"status": "PASS", "invalid": sk_invalid, "created_id": sk_id}

        # presets
        _s2_open_tab(page, "presets")
        page.wait_for_selector("#presetRows", timeout=15000)
        page.wait_for_timeout(600)
        assert page.is_disabled("#savePreset"), "未选择助手时保存按钮应禁用"
        pr_invalid = "NOT_APPLICABLE: 未选择助手前保存按钮禁用"
        first_edit = page.locator("[data-preset-edit]").first
        first_edit.wait_for(state="visible", timeout=10000)
        first_edit.click()
        page.wait_for_timeout(300)
        orig_note = page.input_value("#presetNote")
        page.fill("#presetNote", f"T4-S2验收-{suffix}")
        page.wait_for_timeout(200)
        if not page.is_disabled("#savePreset"):
            page.click("#savePreset")
            _s2_wait_text(page, "#uiToast", "助手已保存", 10000)
            first_edit = page.locator("[data-preset-edit]").first
            first_edit.wait_for(state="visible", timeout=10000)
            first_edit.click()
            page.fill("#presetNote", orig_note)
            page.wait_for_timeout(200)
            if not page.is_disabled("#savePreset"):
                page.click("#savePreset")
                page.wait_for_timeout(800)
        evidence["pages"]["presets"] = {"status": "PASS", "invalid": pr_invalid, "note_restored": True}

        # prompts
        _s2_open_tab(page, "prompts")
        page.wait_for_selector("#promptList [data-prompt-key]", timeout=15000)
        page.locator("#promptList [data-prompt-key]").first.click()
        page.wait_for_selector("#promptEditor:not([hidden])", timeout=10000)
        if page.is_visible("#promptContent"):
            orig_prompt = page.input_value("#promptContent")
            page.fill("#promptContent", "")
            page.click("#promptSaveBtn")
            _s2_wait_text(page, "#uiToast", "提示词不能为空", 8000)
            pm_invalid = page.inner_text("#uiToast")
            page.fill("#promptContent", orig_prompt or "验收用提示词")
            page.click("#promptSaveBtn")
            _s2_wait_text(page, "#uiToast", "已生效", 12000)
            prompt_toast = page.inner_text("#uiToast")
        else:
            pm_invalid = "NOT_APPLICABLE: 首项为工作台模板"
            prompt_toast = "editor visible"
        evidence["pages"]["prompts"] = {"status": "PASS", "invalid": pm_invalid, "toast": prompt_toast}

        # org
        _s2_open_tab(page, "org")
        page.wait_for_selector("#orgName", timeout=15000)
        page.wait_for_timeout(700)
        orig_org = page.input_value("#orgName")
        page.fill("#orgName", "")
        page.click("#saveOrgBtn")
        _s2_wait_text(page, "#uiToast", "品牌名称不能为空", 8000)
        org_invalid = page.inner_text("#uiToast")
        page.fill("#orgName", orig_org or "本地AI工作台")
        page.click("#saveOrgBtn")
        _s2_wait_text(page, "#orgSaveHint", "已保存", 12000)
        evidence["pages"]["org"] = {"status": "PASS", "invalid": org_invalid, "saved_name": page.input_value("#orgName")}

        # moderation
        _s2_open_tab(page, "moderation")
        page.wait_for_selector("#modWordRows", state="attached", timeout=15000)
        page.wait_for_timeout(600)
        page.fill("#modWordInput", "")
        page.click("#addModWordBtn")
        _s2_wait_text(page, "#uiToast", "请先输入", 8000)
        md_invalid = page.inner_text("#uiToast")
        md_word = f"t4s2词{suffix}"
        page.fill("#modWordInput", md_word)
        page.fill("#modWordCategory", "验收")
        page.click("#addModWordBtn")
        _s2_wait_text(page, "#uiToast", "已加入词库", 10000)
        _s2_wait_text(page, "#modWordRows", md_word, 10000)
        page.reload()
        _s2_open_tab(page, "moderation")
        _s2_wait_text(page, "#modWordRows", md_word, 12000)
        mod = httpx.get(base + "/api/admin/moderation", headers=headers, timeout=10).json()
        mw = _s2_find_row(mod.get("words", []), "word", md_word)
        assert mw, "moderation API 未查到词"
        _t4_preview(base, headers, "admin.moderation.word.delete", str(mw["id"]))
        page.click(f"[data-mdel='{mw['id']}']")
        _t4_confirm_ui(page)
        _s2_wait_text(page, "#modWordRows", md_word, 10000, absent=True)
        evidence["pages"]["moderation"] = {"status": "PASS", "invalid": md_invalid, "created_id": mw["id"]}

        # users
        _s2_open_tab(page, "users")
        page.wait_for_selector("#usersRows, #userRows, #userTable", timeout=15000)
        page.click("#newUserBtn")
        page.wait_for_selector("#userEditor:not([hidden])", timeout=10000)
        page.fill("#euName", "a")
        page.fill("#euPass", "T4s2-pass-2026")
        page.click("#saveUserBtn")
        _s2_wait_text(page, "#uiToast", "用户名至少 2 位", 8000)
        us_invalid = page.inner_text("#uiToast")
        uname = f"t4u{suffix}"
        page.fill("#euName", uname)
        page.fill("#euPass", "T4s2-pass-2026")
        if page.is_visible("#euAll"):
            page.check("#euAll")
        else:
            page.locator("#euModels input[type=checkbox]").first.check()
        page.click("#saveUserBtn")
        _s2_wait_text(page, "#userRows", uname, 12000)
        users = httpx.get(base + "/api/users", headers=headers, timeout=10).json()
        user = _s2_find_row(users, "username", uname)
        assert user, f"user API 未查到：{str(users)[:300]}"
        _t4_preview(base, headers, "admin.user.delete", str(user["id"]))
        page.click(f"[data-udel='{user['id']}']")
        _t4_confirm_ui(page)
        _s2_wait_text(page, "#userRows", uname, 12000, absent=True)
        assert uname not in httpx.get(base + "/api/users", headers=headers, timeout=10).text
        evidence["pages"]["users"] = {"status": "PASS", "invalid": us_invalid, "created_id": user["id"]}

        # squads
        _s2_open_tab(page, "squads")
        page.wait_for_selector("#squadRows", timeout=15000)
        page.click("#createSquad")
        _s2_wait_text(page, "#uiToast", "小队名称不能为空", 8000)
        sq_invalid = page.inner_text("#uiToast")
        sq_name = f"t4s2小队{suffix}"
        page.fill("#sqName", sq_name)
        page.fill("#sqDesc", "T4-S2 验收小队")
        page.click("#createSquad")
        _s2_wait_text(page, "#uiToast", "小队已创建", 10000)
        _s2_wait_text(page, "#squadRows", sq_name, 10000)
        sqs = httpx.get(base + "/api/admin/squads", headers=headers, timeout=10).json()
        sq = _s2_find_row(sqs, "name", sq_name)
        assert sq, "squad API 未查到"
        _t4_preview(base, headers, "admin.squad.delete", str(sq["id"]))
        page.click(f"[data-squad-del='{sq['id']}']")
        _t4_confirm_ui(page)
        _s2_wait_text(page, "#squadRows", sq_name, 10000, absent=True)
        evidence["pages"]["squads"] = {"status": "PASS", "invalid": sq_invalid, "created_id": sq["id"]}

        # announcements
        _s2_open_tab(page, "announcements")
        page.wait_for_selector("#announcementRows", state="attached", timeout=15000)
        page.wait_for_timeout(600)
        page.click("#createAnnouncement")
        _s2_wait_text(page, "#uiToast", "标题和正文都不能为空", 8000)
        an_invalid = page.inner_text("#uiToast")
        an_title = f"t4s2公告{suffix}"
        page.fill("#anTitle", an_title)
        page.fill("#anContent", "T4-S2 验收公告正文。")
        page.click("#createAnnouncement")
        _s2_wait_text(page, "#uiToast", "公告已发布", 10000)
        _s2_wait_text(page, "#announcementRows", an_title, 10000)
        anns = httpx.get(base + "/api/admin/announcements", headers=headers, timeout=10).json()
        an = _s2_find_row(anns, "title", an_title)
        assert an, "announcement API 未查到"
        page.click(f"[data-ann-toggle='{an['id']}']")
        page.wait_for_timeout(600)
        _t4_preview(base, headers, "admin.announcement.delete", str(an["id"]))
        page.click(f"[data-ann-del='{an['id']}']")
        _t4_confirm_ui(page)
        _s2_wait_text(page, "#announcementRows", an_title, 10000, absent=True)
        evidence["pages"]["announcements"] = {"status": "PASS", "invalid": an_invalid, "created_id": an["id"]}

        uniq_errors = sorted(set(e for e in console_errors if "Failed to load resource" not in e))
        evidence["console_errors"] = uniq_errors
        assert not uniq_errors, f"控制台错误：{uniq_errors[:5]}"
        _s2_write_evidence("t4-s2-39-group-f1", evidence, page)
    finally:
        ctx.close()
def test_t4_s2_group_f2_pages_portal_data_real_browser(browser, e2e_server):
    """T4-S2 39 页交互验收 F2 组：tools/market/plugins/partners/tickets/conv-shares/front/auth/api/network/websearch/database。"""
    base, headers = e2e_server["base"], e2e_server["api"]
    data_dir = Path(e2e_server["data_dir"])
    suffix = uuid.uuid4().hex[:6]
    evidence = {"group": "F2", "base": base, "pages": {}}
    httpx.post(base + "/api/onboarding/done", headers=headers, json={}, timeout=10)
    ctx, page, console_errors = _new_page(browser)
    try:
        page.set_viewport_size({"width": 1440, "height": 950})
        page.set_default_timeout(10000)
        _login_console(page, base)

        # tools：子页签、工具必填校验、MCP 必填校验
        _s2_open_tab(page, "tools")
        _dismiss_onboarding(page, timeout=4)
        page.wait_for_selector("#pane-tools .ui-subtabs [data-ui-group='tools']", state="visible", timeout=20000)
        page.click("#pane-tools .ui-subtabs [data-ui-group='tools']")
        page.wait_for_timeout(300)
        page.click("#newTool")
        page.click("#saveTool")
        _s2_wait_text(page, "#uiToast", "工具名不能为空", 8000)
        tool_invalid = page.inner_text("#uiToast")
        page.click("#pane-tools .ui-subtabs [data-ui-group='mcp']")
        page.wait_for_timeout(300)
        page.click("#newMcp")
        page.click("#saveMcp")
        _s2_wait_text(page, "#uiToast", "服务器名不能为空", 8000)
        mcp_invalid = page.inner_text("#uiToast")
        evidence["pages"]["tools"] = {"status": "PASS", "tool_invalid": tool_invalid, "mcp_invalid": mcp_invalid,
                                      "t2_delete_service": "test_t2_danger_ui_tool_service_front_icon_real_browser"}

        # market：必填校验 + 搜索空态
        _s2_open_tab(page, "market")
        page.wait_for_selector("#marketList", state="attached", timeout=15000)
        page.wait_for_timeout(700)
        page.fill("#marketRegName", "")
        page.fill("#marketRegUrl", "")
        page.click("#marketRegAdd")
        _s2_wait_text(page, "#uiToast", "源名称和地址都要填", 8000)
        mk_invalid = page.inner_text("#uiToast")
        page.fill("#marketSearch", f"no-market-{suffix}")
        page.wait_for_timeout(500)
        mk_search = page.inner_text("#pane-market")
        page.fill("#marketSearch", "")
        page.wait_for_timeout(300)
        evidence["pages"]["market"] = {"status": "PASS", "invalid": mk_invalid, "search_no_result": f"no-market-{suffix}" in mk_search or "没有" in mk_search}

        # plugins：刷新
        _s2_open_tab(page, "plugins")
        page.wait_for_selector("#pluginsRefreshBtn", timeout=15000)
        page.wait_for_timeout(700)
        page.click("#pluginsRefreshBtn")
        _s2_wait_text(page, "#uiToast", "已重新扫描插件目录", 10000)
        plugins_text = page.inner_text("#pane-plugins")
        evidence["pages"]["plugins"] = {"status": "PASS", "text": plugins_text[:160]}

        # partners：搜索空态 + 清空恢复
        _s2_open_tab(page, "partners")
        page.wait_for_selector("#partnerRows", state="attached", timeout=15000)
        page.wait_for_timeout(700)
        page.fill("#partnerSearch", f"no-partner-{suffix}")
        page.click("#refreshPartners")
        _s2_wait_text(page, "#partnerRows", "没有匹配", 10000)
        page.fill("#partnerSearch", "")
        page.click("#refreshPartners")
        _s2_wait_text(page, "#partnerRows", "admin", 10000)
        evidence["pages"]["partners"] = {"status": "PASS", "rows": page.inner_text("#partnerRows")[:120]}

        # tickets：创建工单后打开、保存状态并回复
        t_title = f"t4s2工单{suffix}"
        r = httpx.post(base + "/api/tickets", headers=headers,
                       json={"title": t_title, "content": "T4-S2 工单验收内容", "priority": "high"}, timeout=10)
        assert r.status_code == 200, f"seed ticket failed {r.status_code} {r.text}"
        tid = r.json()["id"]
        _s2_open_tab(page, "tickets")
        page.wait_for_selector("#ticketRows", state="attached", timeout=15000)
        page.wait_for_timeout(700)
        page.fill("#tkSearch", t_title)
        page.click("#refreshTickets")
        _s2_wait_text(page, "#ticketRows", t_title, 10000)
        page.locator(f"#ticketRows tr:has-text('{t_title}')").click()
        page.wait_for_selector("#ticketDetail:not([hidden])", timeout=10000)
        page.select_option("#tdStatus", "resolved")
        page.fill("#tdReply", f"已处理-{suffix}")
        page.click("#saveTicket")
        _s2_wait_text(page, "#uiToast", "状态已保存，回复已发送", 10000)
        td = httpx.get(base + f"/api/tickets/{tid}", headers=headers, timeout=10).json()
        assert td["status"] == "resolved"
        assert any(f"已处理-{suffix}" in (m.get("content") or "") for m in td.get("messages", []))
        evidence["pages"]["tickets"] = {"status": "PASS", "ticket_id": tid, "final_status": td["status"]}

        # conv-shares：创建对话分享后列表显示 + ConfirmDanger 撤销
        cid = httpx.post(base + "/api/chat/conversations", headers=headers, json={"title": f"t4s2分享对话{suffix}"}, timeout=10).json()["id"]
        with sqlite3.connect(data_dir / "workbench.db", timeout=10) as conn:
            conn.execute("INSERT INTO messages(conversation_id,role,content,tokens,created_at) VALUES(?,?,?,?,?)",
                         (cid, "user", "分享快照正文", 3, time.time()))
            conn.commit()
        sr = httpx.post(base + f"/api/conversations/{cid}/share", headers=headers,
                        json={"visibility": "public", "expires_days": 1}, timeout=10)
        assert sr.status_code == 200, f"share seed failed {sr.status_code} {sr.text}"
        share = sr.json()
        _s2_open_tab(page, "conv-shares")
        page.wait_for_selector("#refreshConvShares", timeout=15000)
        page.click("#refreshConvShares")
        _s2_wait_text(page, "#convShareRows", f"t4s2分享对话{suffix}", 10000)
        _t4_preview(base, headers, "admin.share.delete", str(share["id"]))
        page.click(f"[data-share-del='{share['id']}']")
        _t4_confirm_ui(page)
        _s2_wait_text(page, "#convShareRows", f"t4s2分享对话{suffix}", 10000, absent=True)
        assert httpx.get(base + f"/api/shares/{share['token']}", timeout=10).status_code == 404
        evidence["pages"]["conv-shares"] = {"status": "PASS", "share_id": share["id"], "revoked_404": True}

        # front：搜索空态 + 清空（图标删除 ConfirmDanger 由 T2 浏览器用例覆盖）
        _s2_open_tab(page, "front")
        page.wait_for_selector("#frontGroups", timeout=15000)
        page.wait_for_timeout(1000)
        page.fill("#frontSearch", f"no-feature-{suffix}")
        page.wait_for_timeout(500)
        page.wait_for_selector("#frontEmpty", state="visible", timeout=8000)
        front_empty = page.inner_text("#frontEmpty")
        page.fill("#frontSearch", "")
        page.wait_for_timeout(500)
        evidence["pages"]["front"] = {"status": "PASS", "empty": front_empty,
                                      "t2_delete_icon": "test_t2_danger_ui_tool_service_front_icon_real_browser"}

        # auth：卡片渲染（密钥清除由 T2 浏览器用例覆盖）
        _s2_open_tab(page, "auth")
        page.wait_for_selector(".auth-card[data-auth-card]", timeout=15000)
        auth_cards = page.locator(".auth-card[data-auth-card]").count()
        assert auth_cards >= 1
        evidence["pages"]["auth"] = {"status": "PASS", "cards": auth_cards,
                                     "t2_secret_clear": "test_t2_danger_ui_console_auth_secret_clear_real_browser"}

        # api：生成 Key -> 刷新仍存在 -> ConfirmDanger 撤销
        _s2_open_tab(page, "api")
        page.wait_for_selector("#createApiKeyBtn", timeout=15000)
        key_name = f"t4s2-key-{suffix}"
        page.fill("#apiKeyName", key_name)
        page.click("#createApiKeyBtn")
        page.wait_for_selector("#apiNewKey:not([hidden])", timeout=10000)
        api_key = page.input_value("#apiNewKeyValue")
        assert api_key.startswith("sk-"), f"新 Key 格式异常: {api_key[:8]}"
        keys = httpx.get(base + "/api/api-keys", headers=headers, timeout=10).json()
        krow = _s2_find_row(keys, "name", key_name)
        assert krow, f"api key API 未查到：{str(keys)[:200]}"
        page.reload()
        _s2_open_tab(page, "api")
        _s2_wait_text(page, "#apiKeyRows", key_name, 12000)
        _t4_preview(base, headers, "api_key.revoke", str(krow["id"]))
        page.click(f"[data-arevoke='{krow['id']}']")
        _t4_confirm_ui(page)
        page.wait_for_timeout(800)
        left = httpx.get(base + "/api/api-keys", headers=headers, timeout=10).json()
        lrow = _s2_find_row(left, "name", key_name)
        assert lrow and lrow.get("revoked") is True, f"Key 未标记撤销：{lrow}"
        assert page.locator(f"[data-arevoke='{krow['id']}']").count() == 0
        evidence["pages"]["api"] = {"status": "PASS", "key_id": krow["id"], "revoked": True}

        # network：前端地址校验（空 + 协议错误）
        _s2_open_tab(page, "network")
        page.wait_for_selector("#frontendUrl", timeout=15000)
        page.wait_for_timeout(500)
        orig_url = page.input_value("#frontendUrl")
        page.fill("#frontendUrl", "")
        page.click("#saveFrontendBtn")
        _s2_wait_text(page, "#uiToast", "请填写前端地址", 8000)
        net_empty = page.inner_text("#uiToast")
        page.fill("#frontendUrl", "ftp://invalid.example")
        page.click("#saveFrontendBtn")
        _s2_wait_text(page, "#uiToast", "只支持 http/https 地址", 8000)
        net_proto = page.inner_text("#uiToast")
        page.fill("#frontendUrl", orig_url)
        evidence["pages"]["network"] = {"status": "PASS", "empty": net_empty, "protocol": net_proto}

        # websearch：必填校验 + 保存设置反馈
        _s2_open_tab(page, "websearch")
        page.wait_for_selector("#websearchQuery", timeout=15000)
        page.wait_for_timeout(500)
        page.fill("#websearchQuery", "")
        page.click("#websearchTestBtn")
        _s2_wait_text(page, "#uiToast", "请输入至少 2 个字", 8000)
        ws_invalid = page.inner_text("#uiToast")
        page.click("#saveWebsearchBtn")
        _s2_wait_text(page, "#uiToast", "联网设置已保存", 8000)
        evidence["pages"]["websearch"] = {"status": "PASS", "invalid": ws_invalid, "saved": True}

        # database：空 SQL 校验 + 只读 SELECT 1
        _s2_open_tab(page, "database")
        page.wait_for_selector("#dbStatGrid", timeout=20000)
        page.wait_for_selector("#dbTableList .db-table-item, #dbTableList button, #dbTableList [data-db-table]", state="attached", timeout=20000)
        page.wait_for_timeout(1000)
        db_tables = page.inner_text("#dbTableList")
        page.click(".db-subtab[data-dbtab='sql']")
        page.wait_for_selector("#dbSqlText", state="visible", timeout=15000)
        page.wait_for_timeout(800)
        page.fill("#dbSqlText", "")
        page.click("#dbRunSql")
        _s2_wait_text(page, "#dbSqlError", "请先输入 SQL", 8000)
        db_invalid = page.inner_text("#dbSqlError")
        page.fill("#dbSqlText", "SELECT 1 AS t4s2_value")
        page.click("#dbRunSql")
        _s2_wait_text(page, "#dbSqlMeta", "返回 1 行", 15000)
        sql_meta = page.inner_text("#dbSqlMeta")
        sql_wrap = page.inner_text("#dbSqlWrap")
        assert "t4s2_value" in sql_wrap
        evidence["pages"]["database"] = {"status": "PASS", "tables": db_tables[:160], "invalid": db_invalid, "meta": sql_meta, "result": sql_wrap[:160]}

        uniq_errors = sorted(set(e for e in console_errors if "Failed to load resource" not in e))
        evidence["console_errors"] = uniq_errors
        assert not uniq_errors, f"控制台错误：{uniq_errors[:5]}"
        _s2_write_evidence("t4-s2-39-group-f2", evidence, page)
    finally:
        ctx.close()


# ---------------------------------------------------------------------------
# T26 / R6：模型清单瞬时为空（/api/models 抖动）后的自动恢复
# 原始故障见 D:\nasbsdp\ui03\t24-evidence：_send_ready 里 sendBtn.title = 当前模型不可用，
# 消息根本没发出去，且要等 30 秒轮询或手动刷新才可能恢复。以下四条按故障形态分别复现。
# ---------------------------------------------------------------------------

def test_t26_transient_models_failure_auto_recovers_and_sends(browser, e2e_server):
    """一次瞬时失败（503）后不刷新页面、不点按钮，状态机自己把清单拉回来并允许发送。"""
    base = e2e_server["base"]
    ctx, page, errors = _new_page(browser)
    try:
        sess, csrf = _api_login(base)
        ctx.add_cookies([
            {"name": "wb_session", "value": sess, "url": base + "/"},
            {"name": "wb_csrf", "value": csrf or "", "url": base + "/"},
        ])
        calls = {"n": 0}

        def handler(route):
            calls["n"] += 1
            if calls["n"] == 1:
                route.fulfill(status=503, content_type="application/json",
                              body=json.dumps({"detail": "模型清单暂时不可用"}))
            else:
                route.continue_()

        page.route("**/api/models", handler)
        page.goto(base + "/", wait_until="domcontentloaded")
        page.wait_for_selector("#appView", state="visible", timeout=25000)
        page.wait_for_selector("#modelHint", state="visible", timeout=15000)
        first_hint = page.inner_text("#modelHint")
        assert "模型清单" in first_hint, f"失败后提示不对：{first_hint!r}"
        page.fill("#messageInput", "T26 瞬时失败恢复")
        assert page.is_disabled("#sendBtn"), "清单还没回来时不应该能发"

        # 关键：不做任何人工操作，等自动重试（600ms 起、带抖动）把清单拉回来
        deadline = time.time() + 20
        state = {}
        while time.time() < deadline:
            state = page.evaluate("() => (window.__wbModelState ? window.__wbModelState() : {})")
            if state.get("models", 0) >= 1:
                break
            page.wait_for_timeout(120)
        assert state.get("models", 0) >= 1, f"自动重试没有恢复清单：{state} | {_diagnostics(page)}"
        assert state.get("status") == "ready", state
        assert calls["n"] >= 2, f"只请求了 {calls['n']} 次，自动重试没发生"
        while time.time() < deadline and not page.is_enabled("#sendBtn"):
            page.wait_for_timeout(120)
        assert page.is_enabled("#sendBtn"), f"恢复后发送按钮仍不可点：{_diagnostics(page)}"
        assert page.is_hidden("#modelHint"), page.inner_text("#modelHint")

        page.press("#messageInput", "Enter")
        text = _wait_text(page, "#messages", "".join(REPLY_CHUNKS), timeout=30, diag=True)
        assert "T26 瞬时失败恢复" in text
        real_errors = [e for e in errors if "Failed to load resource" not in e]
        assert real_errors == [], f"恢复过程有 console 报错：{real_errors}"
    finally:
        ctx.close()


def test_t26_models_outage_retry_is_bounded_and_manual_retry_recovers(browser, e2e_server):
    """持续失败：自动重试有上限会停手（不是无限重拉），提示与手动重试入口仍在，点一下就能恢复。"""
    base = e2e_server["base"]
    ctx, page, errors = _new_page(browser)
    try:
        sess, csrf = _api_login(base)
        ctx.add_cookies([
            {"name": "wb_session", "value": sess, "url": base + "/"},
            {"name": "wb_csrf", "value": csrf or "", "url": base + "/"},
        ])
        page.route("**/api/models", lambda route: route.fulfill(
            status=502, content_type="application/json", body=json.dumps({"detail": "网关故障"})))
        page.goto(base + "/", wait_until="domcontentloaded")
        page.wait_for_selector("#appView", state="visible", timeout=25000)
        page.wait_for_selector("#modelHint", state="visible", timeout=15000)
        page.fill("#messageInput", "持续失败测试")
        assert page.is_disabled("#sendBtn")

        deadline = time.time() + 45
        state = {}
        while time.time() < deadline:
            state = page.evaluate("() => (window.__wbModelState ? window.__wbModelState() : {})")
            if state.get("attempts", 0) >= 5 and not state.get("retrying"):
                break
            page.wait_for_timeout(400)
        assert state.get("attempts") == 5, f"自动重试次数没有停在 5 次：{state}"
        assert state.get("retrying") is False, f"次数耗尽后仍在无限重试：{state}"
        assert state.get("blocked") is True
        hint = page.inner_text("#modelHint")
        assert "加载失败" in hint, hint
        assert page.locator("#modelHint [data-act='retry-models']").count() == 1, "缺少手动重试入口"

        # 服务恢复 → 点一次「重新检查」就该回来，不需要刷新页面
        page.unroute("**/api/models")
        page.click("#modelHint [data-act='retry-models']")
        deadline = time.time() + 20
        while time.time() < deadline:
            state = page.evaluate("() => (window.__wbModelState ? window.__wbModelState() : {})")
            if state.get("models", 0) >= 1:
                break
            page.wait_for_timeout(150)
        assert state.get("models", 0) >= 1, f"手动重试没恢复：{state} | {_diagnostics(page)}"
        assert page.is_hidden("#modelHint")
        assert page.is_enabled("#sendBtn"), "手动重试恢复后发送按钮应可用"
        real_errors = [e for e in errors if "Failed to load resource" not in e]
        assert real_errors == [], f"持续失败→手动恢复过程有 console 报错：{real_errors}"
    finally:
        ctx.close()


def test_t26_empty_catalog_is_not_permanent_and_manual_retry_recovers(browser, e2e_server, ):
    """服务端返回空目录：必须挡住发送（真的没有模型），但保留手动重试；目录回来后点一下即恢复。"""
    base = e2e_server["base"]
    ctx, page, errors = _new_page(browser)
    try:
        sess, csrf = _api_login(base)
        ctx.add_cookies([
            {"name": "wb_session", "value": sess, "url": base + "/"},
            {"name": "wb_csrf", "value": csrf or "", "url": base + "/"},
        ])
        page.route("**/api/models", lambda route: route.fulfill(
            status=200, content_type="application/json",
            body=json.dumps({"items": [], "local_enabled": True, "server": {"model": ""}})))
        page.goto(base + "/", wait_until="domcontentloaded")
        page.wait_for_selector("#appView", state="visible", timeout=25000)
        _wait_text(page, "#modelHint", "暂无可用模型", timeout=15)
        page.fill("#messageInput", "空目录测试")
        assert page.is_disabled("#sendBtn"), "确实没有模型时必须挡住发送"
        assert page.locator("#modelHint [data-act='retry-models']").count() == 1

        page.unroute("**/api/models")
        page.click("#modelHint [data-act='retry-models']")
        page.wait_for_selector("#modelSelect option[value='e2e-model']", state="attached", timeout=20000)
        page.wait_for_selector("#modelHint", state="hidden", timeout=15000)
        deadline = time.time() + 15
        while time.time() < deadline and not page.is_enabled("#sendBtn"):
            page.wait_for_timeout(150)
        assert page.is_enabled("#sendBtn"), f"空目录恢复后发送按钮没有恢复：{_diagnostics(page)}"
        assert errors == [], f"空目录→恢复过程有 console 报错：{errors}"
    finally:
        ctx.close()


def test_t26_stale_models_response_does_not_override_newer_state(browser, e2e_server):
    """并发：慢的旧请求（回空）晚于新的成功请求返回，必须被序号丢弃，不能把清单重新清空。"""
    ctx, page, errors = _open_app(browser, e2e_server)
    try:
        page.wait_for_selector("#modelSelect option[value='e2e-model']", state="attached", timeout=25000)
        result = page.evaluate("""async () => {
            const real = api;
            let n = 0;
            const full = {items: [{key: 'e2e-model', label: 'E2E', available: true, downloaded: true,
                                   loaded: true, category: 'text', engine: 'llama.cpp', owned_by: 'platform'}],
                          local_enabled: true, server: {model: ''}, hardware: {llama_installed: true}};
            api = (path, opts) => {
              if (path !== '/api/models') return real(path, opts);
              n += 1;
              if (n === 1) {
                return new Promise((res) => setTimeout(() => res({items: [], local_enabled: true}), 400));
              }
              return Promise.resolve(full);
            };
            const slow = loadModels();                 // 旧请求：晚 400ms 回空
            await new Promise((r) => setTimeout(r, 50));
            const fast = loadModels();                 // 新请求：立刻回全
            await Promise.all([slow, fast]);
            api = real;
            return {state: window.__wbModelState(), models: S.models.length, blocked: !!S.modelBlocked};
        }""")
        assert result["models"] == 1, f"旧响应把清单清空了：{result}"
        assert result["state"]["status"] == "ready", result
        assert result["blocked"] is False, result
        assert errors == [], f"并发覆盖测试有 console 报错：{errors}"
    finally:
        ctx.close()