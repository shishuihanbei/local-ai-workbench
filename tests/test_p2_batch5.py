"""0.10.21.0：观测口径（stopped / skip 不算失败）、上游请求头收口、失败原因兜底。"""
from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path

from tests.conftest import auth

ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------- 请求头收口
def test_auth_header_skips_blank_keys():
    from backend.services.upstream import auth_header, json_headers

    for blank in ("", None, "   ", "\t\n"):
        assert auth_header(blank) == {}, blank
    assert auth_header("sk-test") == {"Authorization": "Bearer sk-test"}
    # 前后空格要吃掉：带空格的 Key 拼进去同样是非法头
    assert auth_header("  sk-test  ") == {"Authorization": "Bearer sk-test"}


def test_json_headers_merges_and_drops_empty():
    from backend.services.upstream import json_headers

    assert json_headers("") == {"Content-Type": "application/json"}
    assert json_headers("k", {"Accept": "text/event-stream"}) == {
        "Content-Type": "application/json", "Authorization": "Bearer k",
        "Accept": "text/event-stream"}
    # 附加头为空值时不要写进去，避免又造一个空头
    assert json_headers("k", {"X-Note": ""}) == {
        "Content-Type": "application/json", "Authorization": "Bearer k"}


def test_no_module_builds_bearer_by_hand():
    """除 upstream.py 外，后端不允许再手拼 Authorization。"""
    offenders = []
    for path in (ROOT / "backend").rglob("*.py"):
        if path.name == "upstream.py":
            continue
        for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(r'f"Bearer \{', line):
                offenders.append(f"{path.relative_to(ROOT)}:{no}")
    assert not offenders, offenders


def test_upstream_wired_into_call_sites():
    """已知会打上游的模块必须走 upstream，不能再留 if key 兜底写法。"""
    files = {
        "backend/application/chat_run.py": ("upstream.json_headers",),
        "backend/routers/openai_api.py": ("upstream.json_headers",),
        "backend/services/agent.py": ("upstream.json_headers",),
        "backend/services/assist.py": ("upstream.json_headers",),
        "backend/services/cluster.py": ("upstream.auth_header",),
        "backend/services/llama.py": ("upstream.auth_header",),
        "backend/services/scheduler.py": ("upstream.json_headers",),
        "backend/routers/admin.py": ("upstream.auth_header",),
    }
    for rel, tokens in files.items():
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "import" in text and "upstream" in text, rel
        for token in tokens:
            assert token in text, (rel, token)


# ---------------------------------------------------------------- 失败原因兜底
def test_blank_error_gets_readable_fallback():
    from backend.logbus import FALLBACK_ERROR, _request_row

    def row(status, error=None):
        return _request_row({"request": {"trace_id": "t", "status": status, "error": error}})

    assert row("error", None)[9] == FALLBACK_ERROR
    assert row("error", "  ")[9] == FALLBACK_ERROR
    assert row("error", "上游 429")[9] == "上游 429"
    # 成功与主动停止不该被塞假原因
    assert row("ok")[9] is None
    assert row("stopped")[9] is None


# ---------------------------------------------------------------- 口径归一
def test_status_normalisation():
    from backend.routers.admin import _rate, _req_status, _tool_status

    assert _req_status("ok") == "ok"
    assert _req_status("STOPPED") == "stopped"
    assert _req_status("error") == "error"
    assert _req_status(None) == "error"
    assert _req_status("timeout") == "error"

    assert _tool_status({"status": "ok"}) == "ok"
    assert _tool_status({"status": "skip"}) == "skip"
    assert _tool_status({"status": "SKIPPED"}) == "skip"
    assert _tool_status({"status": "error"}) == "error"
    assert _tool_status(None) == "ok"

    assert _rate(0, 0) == 0.0
    assert _rate(1, 4) == 25.0


def _dashboard(client, admin_token, days=7):
    return client.get(f"/api/admin/dashboard?days={days}", headers=auth(admin_token)).json()


def test_dashboard_counts_stopped_and_skip_separately(client, admin_token):
    """用户主动停止、工具按设计跳过，都不能再算成失败。"""
    from backend.db import execute

    before = _dashboard(client, admin_token)["window"]

    async def seed():
        now = time.time() - 60
        rid = await execute(
            "INSERT INTO requests(trace_id,provider,model,status,error,created_at) VALUES(?,?,?,?,?,?)",
            ("trace-1021-err", "ollama", "phi4-mini", "error", "", now))
        for status, attrs in (("ok", {"count": 2}), ("skip", {"reason": "本轮没有附件"}),
                              ("error", {"error": "boom"})):
            await execute(
                "INSERT INTO spans(request_id,trace_id,kind,name,start_ms,dur_ms,attrs_json,created_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (rid, "trace-1021-err", "tool", "read_attachments", 1, 2,
                 json.dumps({"status": status, **attrs}), now))
        for trace, status in (("trace-1021-ok", "ok"), ("trace-1021-stop", "stopped")):
            await execute(
                "INSERT INTO requests(trace_id,provider,model,status,created_at) VALUES(?,?,?,?,?)",
                (trace, "ollama", "phi4-mini", status, now))
        return rid

    asyncio.run(seed())
    after = _dashboard(client, admin_token)
    win = after["window"]

    assert win["ok"] == before["ok"] + 1
    assert win["stopped"] == before["stopped"] + 1
    assert win["errors"] == before["errors"] + 1
    # 失败率只看真正失败：分母里不含 stopped
    assert win["error_rate"] == round(win["errors"] * 100 / (win["ok"] + win["errors"]), 2)
    assert win["tool_ok"] == before["tool_ok"] + 1
    assert win["tool_skip"] == before["tool_skip"] + 1
    assert win["tool_fail"] == before["tool_fail"] + 1
    assert win["tool_rate"] == round(win["tool_ok"] * 100 / (win["tool_ok"] + win["tool_fail"]), 2)

    texts = [a["text"] for a in after["attention"]]
    assert any("点了停止" in t for t in texts), texts
    assert any("按设计跳过" in t for t in texts), texts

    day = next(r for r in after["series"] if r["date"] == _today())
    for key in ("ok", "stopped", "errors", "tool_ok", "tool_skip", "tool_fail"):
        assert key in day, key


def _today() -> str:
    from datetime import datetime

    return datetime.now().strftime("%Y-%m-%d")


def test_overview_uses_same_rule(client, admin_token):
    from backend.db import execute

    before = client.get("/api/admin/overview?days=7", headers=auth(admin_token)).json()

    async def seed():
        now = time.time() - 30
        for trace, status in (("trace-1021-ov-stop", "stopped"), ("trace-1021-ov-err", "error")):
            await execute(
                "INSERT INTO requests(trace_id,provider,model,status,created_at) VALUES(?,?,?,?,?)",
                (trace, "ollama", "phi4-mini", status, now))

    asyncio.run(seed())
    after = client.get("/api/admin/overview?days=7", headers=auth(admin_token)).json()

    assert after["stopped"] == before["stopped"] + 1
    assert after["errors"] == before["errors"] + 1
    assert after["ok"] == before["ok"]
    if after["ok"] + after["errors"]:
        assert after["error_rate"] == round(
            after["errors"] * 100 / (after["ok"] + after["errors"]), 2)


# ---------------------------------------------------------------- 前端适配
def test_console_shows_stopped_and_skip():
    obs = (ROOT / "backend" / "console" / "panels" / "observe.js").read_text(encoding="utf-8")
    html = (ROOT / "backend" / "console" / "index.html").read_text(encoding="utf-8")
    assert 'reqStatusText(r.status)' in obs
    assert "已停止" in obs
    assert "tool_skip" in obs and "主动停止" in obs
    assert "<th class=\"right\">跳过</th>" in html
    assert '<option value="stopped">stopped</option>' in html
    assert ".status-stopped" in (ROOT / "backend" / "console" / "console.css").read_text(encoding="utf-8")
