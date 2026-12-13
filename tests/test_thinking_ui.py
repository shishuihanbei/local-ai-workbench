"""聊天思考区的界面约定：工具步骤不铺陈，思考内容折叠展示。

这些是纯前端行为，后端接口测试覆盖不到，所以直接检查源码约定，
防止后续改动又把「跳过」轨迹或轻量模型横幅放回正文上方。
"""
from pathlib import Path


FRONTEND = Path(__file__).parents[1] / "frontend"
BACKEND = Path(__file__).parents[1] / "backend"


def test_reasoning_is_collapsible_and_tool_steps_stay_hidden():
    messages = (FRONTEND / "messages.js").read_text(encoding="utf-8")
    generation = (FRONTEND / "generation.js").read_text(encoding="utf-8")
    styles = (FRONTEND / "app.css").read_text(encoding="utf-8")

    # 正文字段之前不再有工具轨迹容器，也不再渲染轻量模型黄色横幅。
    assert "agent-trace" not in messages
    assert "renderLightWarning" not in messages
    assert "isLightModel" not in messages

    # 豆包式思考条：生成时「正在思考」，结束后「已思考」，只在有内容时展开。
    assert "startAssistantThinking" in messages
    assert "renderAssistantReasoning" in messages
    assert "finishAssistantThinking" in messages
    assert "正在思考" in messages
    assert "已思考" in messages

    # 正文不再重复「正在思考…」，联网进度和搜索结果摘要都收进思考条。
    assert 'setAssistantText(assistant, "正在思考…"' not in generation
    assert 'setAssistantText(assistant, "正在生成回答…"' not in generation
    assert "renderWebNote" in messages
    assert "reasoning-steps" in messages
    assert "reasoning-brief" in messages
    assert "搜索 " in messages
    assert "参考 " in messages

    # 没有附件时不显示「附件已读取」这类空步骤。
    assert "附件已读取" not in messages

    # 首字开始输出时立即收起思考条，正文出现后不再停留在展开的「正在思考」。
    assert "collapseAssistantThinking" in messages
    assert "collapseAssistantThinking(assistant)" in generation

    # 主动作和异常收尾都必须收束思考条，避免一直停在「正在思考」。
    assert "finishAssistantThinking(assistant)" in generation
    assert ".reasoning summary" in styles
    assert 'data-state="thinking"' in styles
    assert ".reasoning-step" in styles
    assert ".reasoning-note" in styles


def test_web_sources_stay_inside_thinking_while_streaming():
    """检索来源在思考阶段留在思考面板里，回答开始后才回到正文下方。"""
    messages = (FRONTEND / "messages.js").read_text(encoding="utf-8")
    styles = (FRONTEND / "app.css").read_text(encoding="utf-8")

    assert 'class="reasoning-sources"' in messages
    assert "placeWebSources" in messages
    assert "_answerStarted" in messages
    assert ".reasoning-sources" in styles


def test_generating_state_allows_typing_but_blocks_send():
    """回答进行中仍可输入，但发送按钮隐藏；停止后恢复发送。"""
    generation = (FRONTEND / "generation.js").read_text(encoding="utf-8")

    assert '#messageInput").disabled = false' in generation
    assert '#sendBtn").hidden = on' in generation
    assert "正在生成，请先停止或等待完成后再发送" in generation
    assert "回答中，可继续输入，停止后可发送…" in generation
    # 中断/停止后的收尾路径仍保留，避免停止时留下空回答块。
    assert "resendAfterStop" in generation
    assert "stopped && !resend" in generation
    assert "assistant.remove()" in generation


def test_web_sources_keep_visible_above_composer():
    """来源胶囊出现时要贴底滚动，避免被输入框盖住。"""
    generation = (FRONTEND / "generation.js").read_text(encoding="utf-8")
    styles = (FRONTEND / "app.css").read_text(encoding="utf-8")

    assert "renderWebTags(assistant, evt.web);\n              scrollBottom(false);" in generation
    assert "renderAgentAction(assistant, evt.action);\n            scrollBottom(false);" in generation
    # 紧凑胶囊只留标题，域名不再挤占宽度。
    assert ".web-host { display: none; }" in styles


def test_stalled_upstream_breaks_the_wait():
    """上游卡住时不能一直「正在思考」：前端有空转兜底，后端有读超时，且都能后台关掉。"""
    generation = (FRONTEND / "generation.js").read_text(encoding="utf-8")
    chat = (BACKEND / "application" / "chat_run.py").read_text(encoding="utf-8")

    assert "IDLE_LIMIT_MS" in generation
    assert "stream_idle_guard" in generation
    assert "idleKilled" in generation
    assert "已自动中断" in generation
    assert "read=_stream_idle_seconds()" in chat
    assert "read=None" not in chat
    assert "STREAM_IDLE_SECONDS" in chat
    assert "stream_idle_guard" in chat
    assert "没有任何返回" in chat


def test_chat_meta_shows_split_tokens_and_speed():
    """回答底部要能看出输入/输出 token 与解码速度，而不是只给一个总数。"""
    messages = (FRONTEND / "messages.js").read_text(encoding="utf-8")
    generation = (FRONTEND / "generation.js").read_text(encoding="utf-8")

    assert "opts.tokens_in" in messages
    assert "opts.tokens_out" in messages
    assert "tok/s" in messages
    assert "首字" in generation
    assert "tokens_in" in generation
    assert "tokens_out" in generation


def test_idle_seconds_follow_the_switch(monkeypatch):
    """开保护时后端提前 20 秒报错；关掉后不设读超时。"""
    from backend.application import chat_run  # noqa: PLC0415

    monkeypatch.setattr(chat_run, "load_config", lambda: {
        "stream_idle_guard": True, "stream_idle_seconds": 200})
    assert chat_run._stream_idle_seconds() == 180
    monkeypatch.setattr(chat_run, "load_config", lambda: {
        "stream_idle_guard": False, "stream_idle_seconds": 200})
    assert chat_run._stream_idle_seconds() is None


def test_stream_idle_guard_switch_round_trips(client, admin_token):
    """后台关掉空闲保护后，/api/meta 要告诉前端别再 200 秒掐断。"""
    from tests.conftest import auth  # noqa: PLC0415
    from backend.config import load_config  # noqa: PLC0415

    before = {k: load_config()[k] for k in ("stream_idle_guard", "stream_idle_seconds")}
    try:
        r = client.put("/api/system/settings", headers=auth(admin_token),
                       json={"stream_idle_guard": False})
        assert r.status_code == 200, r.text
        assert "stream_idle_guard" in r.json()["changed"]
        assert client.get("/api/system/settings", headers=auth(admin_token)).json()[
            "stream_idle_guard"] is False
        meta = client.get("/api/meta").json()
        assert meta["stream_idle_guard"] is False
        assert meta["stream_idle_seconds"] == 200
    finally:
        client.put("/api/system/settings", headers=auth(admin_token), json=before)
        assert client.get("/api/meta").json()["stream_idle_guard"] is True

