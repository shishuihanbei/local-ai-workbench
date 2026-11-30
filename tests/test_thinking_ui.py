"""聊天思考区的界面约定：工具步骤不铺陈，思考内容折叠展示。

这些是纯前端行为，后端接口测试覆盖不到，所以直接检查源码约定，
防止后续改动又把「跳过」轨迹或轻量模型横幅放回正文上方。
"""
from pathlib import Path


FRONTEND = Path(__file__).parents[1] / "frontend"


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
