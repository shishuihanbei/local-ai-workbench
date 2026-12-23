"""半自主检索编排的单测：顺序固定、逐级降级、每步留痕。"""
from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from backend.services import agent_semi


def _body(**kw):
    base = {"use_kb": None, "web": False, "agent_mode": False, "library_docs": []}
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.fixture
def cfg():
    from backend import config as cfgmod
    data = dict(cfgmod.load_config())
    return data


@pytest.mark.asyncio
async def test_all_sources_off_keeps_four_steps(monkeypatch, cfg):
    cfg["kb_enabled"] = False
    cfg["library_enabled"] = False

    async def no_flags(user_id, cfg):
        return False, False

    monkeypatch.setattr(agent_semi, "_kb_flags", no_flags)
    monkeypatch.setattr(agent_semi.library, "user_state", _state_off)
    res = await agent_semi.run("你好", user={"id": 1}, cfg=cfg, body=_body())
    steps = res["steps"]
    assert [s["tool"] for s in steps] == [
        "read_attachments", "search_knowledge_base", "search_library", "search_web"]
    assert all(s["status"] == "skip" for s in steps)
    assert res["prompt"] == ""
    assert res["handles_kb"] is True and res["handles_web"] is True


@pytest.mark.asyncio
async def test_kb_hits_skip_web_when_not_time_sensitive(monkeypatch, cfg):
    cfg["kb_enabled"] = True
    cfg["library_enabled"] = False

    async def flags(user_id, cfg):
        return True, False

    async def fake_search(query, top_k=3, **kw):
        return [{"title": "报销制度", "snippet": "线上提交", "doc_id": 3},
                {"title": "报销时限", "snippet": "7 个工作日", "doc_id": 4}]

    monkeypatch.setattr(agent_semi, "_kb_flags", flags)
    monkeypatch.setattr(agent_semi.kb, "search", fake_search)
    monkeypatch.setattr(agent_semi.library, "user_state", _state_off)
    for name in ("research",):
        monkeypatch.setattr(agent_semi.websearch, name, _boom)

    res = await agent_semi.run("报销怎么提交", user={"id": 1}, cfg=cfg, body=_body(web=True))
    kb_step = next(s for s in res["steps"] if s["tool"] == "search_knowledge_base")
    web_step = next(s for s in res["steps"] if s["tool"] == "search_web")
    assert kb_step["status"] == "ok" and kb_step["count"] == 2
    assert web_step["status"] == "skip"
    assert "跳过联网" in web_step["summary"]
    assert "报销制度" in res["prompt"]


@pytest.mark.asyncio
async def test_time_sensitive_still_searches_web(monkeypatch, cfg):
    cfg["kb_enabled"] = True

    async def flags(user_id, cfg):
        return True, False

    async def fake_search(query, top_k=3, **kw):
        return [{"title": "旧制度", "snippet": "老版本", "doc_id": 1},
                {"title": "旧制度2", "snippet": "老版本", "doc_id": 2}]

    async def fake_research(query, prefer_news=False):
        return {"query": query, "sources": [{"title": "今日新闻", "url": "http://news.local/1"}],
                "error": "", "prompt": "【联网】今日新闻 1 条"}

    monkeypatch.setattr(agent_semi, "_kb_flags", flags)
    monkeypatch.setattr(agent_semi.kb, "search", fake_search)
    monkeypatch.setattr(agent_semi.library, "user_state", _state_off)
    monkeypatch.setattr(agent_semi.websearch, "research", fake_research)

    res = await agent_semi.run("今天的新闻是什么", user={"id": 1}, cfg=cfg,
                               body=_body(web=True))
    web_step = next(s for s in res["steps"] if s["tool"] == "search_web")
    assert web_step["status"] == "ok" and web_step["count"] == 1
    assert res["meta"]["web"]["sources"][0]["url"] == "http://news.local/1"


@pytest.mark.asyncio
async def test_web_failure_leaves_explicit_note(monkeypatch, cfg):
    cfg["kb_enabled"] = False

    async def boom(query, prefer_news=False):
        raise RuntimeError("上游超时")

    monkeypatch.setattr(agent_semi.websearch, "research", boom)
    monkeypatch.setattr(agent_semi.library, "user_state", _state_off)
    res = await agent_semi.run("今天股价多少", user={"id": 1}, cfg=cfg,
                               body=_body(web=True))
    web_step = next(s for s in res["steps"] if s["tool"] == "search_web")
    assert web_step["status"] == "error"
    assert "联网" in res["prompt"] and "不要编造" in res["prompt"]


@pytest.mark.asyncio
async def test_agent_mode_auto_searches_time_sensitive_question(monkeypatch, cfg):
    """通用助手开启时，天气/新闻这类时效问题不要求用户再点“强制联网”。"""
    cfg["kb_enabled"] = False
    cfg["library_enabled"] = False

    async def fake_research(query, prefer_news=False):
        return {"query": query, "sources": [{"title": "六安天气", "url": "http://weather.local/1"}],
                "error": "", "prompt": "【联网】六安天气"}

    monkeypatch.setattr(agent_semi.websearch, "is_enabled", lambda: True)
    monkeypatch.setattr(agent_semi.websearch, "research", fake_research)
    monkeypatch.setattr(agent_semi.library, "user_state", _state_off)
    res = await agent_semi.run("给我看看六安的天气", user={"id": 1}, cfg=cfg,
                               body=_body(agent_mode=True))
    web_step = next(s for s in res["steps"] if s["tool"] == "search_web")
    assert web_step["status"] == "ok" and web_step["count"] == 1
    assert "自动联网" in web_step["summary"]
    assert res["meta"]["web"]["auto"] is True


@pytest.mark.asyncio
async def test_web_off_time_sensitive_returns_visible_reason(monkeypatch, cfg):
    """普通对话关着联网时，时效问题要把“未开启联网”带回前端，而不是静默跳过。"""
    cfg["kb_enabled"] = False
    cfg["library_enabled"] = False

    monkeypatch.setattr(agent_semi.websearch, "is_enabled", lambda: True)
    monkeypatch.setattr(agent_semi.library, "user_state", _state_off)
    res = await agent_semi.run("给我看看六安的天气", user={"id": 1}, cfg=cfg,
                               body=_body(agent_mode=False))
    web_step = next(s for s in res["steps"] if s["tool"] == "search_web")
    assert web_step["status"] == "skip"
    assert res["meta"]["web"]["skipped"] == "本轮未开启联网"


def _state(global_enabled: bool, personal_enabled: bool) -> dict:
    return {"global_enabled": global_enabled, "use_global": global_enabled,
            "personal_enabled": personal_enabled, "use_personal": personal_enabled,
            "max_docs": 10, "max_chars": 12000}


async def _state_off(user_id, cfg):
    return _state(False, False)


def _boom(*a, **kw):
    raise AssertionError("这一级不应该被调用")


@pytest.mark.asyncio
async def test_chat_marks_agent_plan_semi(client, admin_token, monkeypatch):
    """半自主跑通后，meta 与调用记录都要能看出走的是半自主。"""
    from backend.application import chat_run as chat_mod

    async def fake_run(message, **kw):
        return {
            "steps": [{"tool": "search_knowledge_base", "turn": 2, "status": "ok",
                       "arguments": {"query": message}, "count": 1,
                       "summary": "命中 1 条", "sources": [], "error": "", "dur_ms": 30}],
            "trace": [],
            "prompt": "【材料】报销走线上流程。",
            "meta": {"kb": ["报销制度"], "library": None, "web": None},
            "summary": "知识库成功(1 条)",
            "ok_count": 1,
            "handles_kb": True,
            "handles_web": True,
        }

    monkeypatch.setattr(chat_mod.agent_semi, "run", fake_run)
    with client.stream("POST", "/api/chat/stream", headers=_auth(admin_token),
                       json={"message": "报销怎么走", "agent_mode": False}) as r:
        assert r.status_code == 200
        body = "\n".join(r.iter_lines())
    meta = next(json.loads(line[5:]) for line in body.splitlines()
                if line.startswith("data:") and '"type": "meta"' in line)
    assert meta["agent_plan"] == "semi"
    assert meta["agent_tools"][0] == "search_knowledge_base"
    assert meta["kb"] == ["报销制度"]


@pytest.mark.asyncio
async def test_chat_universal_falls_back_to_semi_plan(client, admin_token, monkeypatch):
    """开启通用助手但模型未调工具时，后端记录兜底检索计划。"""
    from backend.application import chat_run as chat_mod

    semi_dict = {
        "steps": [{"tool": "search_knowledge_base", "status": "ok",
                   "arguments": {"query": "报销怎么走"}, "count": 1,
                   "summary": "命中 1 条", "sources": [], "error": "", "dur_ms": 30}],
        "prompt": "【材料】报销走线上流程。",
        "meta": {"kb": ["报销制度"], "library": None, "web": None},
        "handles_kb": True,
        "handles_web": True,
    }

    async def fake_run(message, **kw):
        return semi_dict

    captured: dict[str, Any] = {}

    async def fake_agent(**kw):
        captured["messages"] = kw["messages"]
        return {
            "content": "按兜底材料回答。",
            "reasoning": "",
            "usage": {},
            "trace": semi_dict["steps"],
            "messages": kw["messages"],
            "used_tools": False,
            "plan": "semi",
            "fallback": semi_dict,
        }

    monkeypatch.setattr(chat_mod.agent_semi, "run", fake_run)
    monkeypatch.setattr(chat_mod.agent_runtime, "build_tools",
                        lambda ctx: [{"function": {"name": "search_knowledge_base"}}])
    monkeypatch.setattr(chat_mod.agent_runtime, "run_agent", fake_agent)

    with client.stream("POST", "/api/chat/stream", headers=_auth(admin_token),
                       json={"message": "报销怎么走", "agent_mode": True}) as r:
        assert r.status_code == 200
        body = "\n".join(r.iter_lines())
    meta = next(json.loads(line[5:]) for line in body.splitlines()
                if line.startswith("data:") and '"type": "meta"' in line)
    assert meta["agent_mode"] is True
    assert meta["agent_plan"] == "semi"
    assert meta["agent_tools"][0] == "search_knowledge_base"
    assert meta["kb"] == ["报销制度"]
    system_message = next(m for m in captured["messages"] if m["role"] == "system")
    # semi 兜底材料是**预置**进 system prompt 的：chat_run 把它交给 _build_context，
    # run_agent 再以 fallback_in_context=True 走“首轮即终答”，不再二次插入。
    # 这条断言原先是反的（要求材料不出现），在缺 pytest-asyncio 时从未执行过，
    # T14 补上插件后暴露出来，按真实契约改正。
    assert semi_dict["prompt"] in system_message["content"]
    assert system_message["content"].count(semi_dict["prompt"]) == 1, "兜底材料不能重复注入"


def _auth(token):
    return {"Authorization": "Bearer " + token}

