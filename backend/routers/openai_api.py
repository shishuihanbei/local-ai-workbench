"""OpenAI 兼容 API：/v1/models、/v1/chat/completions。

只接受用户自己生成的 API Key（Authorization: Bearer 或 x-api-key），
不复用管理控制台的登录会话，避免 Key 权限过大。
"""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from types import SimpleNamespace
from typing import Any, AsyncIterator

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

from .. import logbus, pipeline
from ..config import load_config
from ..services import access, apikeys, cluster, moderation, netinfo, quota, routing, upstream

router = APIRouter(tags=["openai"])


def _raw_key(request: Request) -> str:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth.split(" ", 1)[1].strip()
    return request.headers.get("x-api-key", "").strip()


async def _api_user(request: Request) -> dict[str, Any] | None:
    raw = _raw_key(request)
    if not raw:
        return None
    net = netinfo.detect(request)
    user = await apikeys.authenticate(raw, net.get("client_ip", ""), net.get("label", ""))
    if user:
        user["_net_scope"] = net.get("label", "")
        user["_net_ip"] = net.get("client_ip", "")
    return user


def _normalize_max_tokens(value: Any, default: int = 2048, ceiling: int = 8192) -> int:
    """客户端常按模型元数据发送很大的 max_tokens，直接拒绝会让整轮失败。

    OpenAI 兼容层应把超出本地能力的值收敛到上限，而不是返回 400；0/空值
    按默认输出长度处理。
    """
    try:
        n = int(value) if value not in (None, "") else default
    except (TypeError, ValueError):
        n = default
    if n < 1:
        n = default
    return min(n, ceiling)


def _error(message: str, status: int = 400, type_: str = "invalid_request_error",
           code: str | None = None) -> JSONResponse:
    return JSONResponse(
        {"error": {"message": message, "type": type_, "code": code or "bad_request"}},
        status_code=status)


async def _select_model(user: dict, requested: str | None) -> tuple[str | None, JSONResponse | None]:
    requested = (requested or "").strip()
    if requested:
        if not await access.can_use(user, requested):
            return None, _error("该模型未对当前用户开放", 403, "permission_error",
                                "model_not_allowed")
        api_ids = {m["id"] for m in await apikeys.models_for(user)}
        if requested not in api_ids and await apikeys.local_unready(requested):
            return None, _error(
                "这个本地模型还没下载，API Key 不会自动拉取；先到控制台「模型」页下载或拉取后再调用",
                400, "invalid_request_error", "model_not_downloaded")
        return requested, None
    first = await access.first_model(user)
    if first == "":
        return None, _error("管理员尚未给该用户分配可用模型", 403, "permission_error")
    if first:
        if await apikeys.local_unready(first):
            return None, _error(
                "默认模型还没下载，API Key 不会自动拉取；先到控制台「模型」页下载或拉取后再调用",
                400, "invalid_request_error", "model_not_downloaded")
        return first, None
    cfg = load_config()
    if cfg.get("local_enabled", True) is False:
        from ..db import fetch_all
        for p in await fetch_all("SELECT models FROM providers WHERE enabled=1 ORDER BY id"):
            names = [x.strip() for x in (p["models"] or "").split(",") if x.strip()]
            if names:
                return names[0], None
        return None, _error("本地部署已关闭，且没有可用的第三方模型", 503, "server_error",
                            "local_disabled")
    default = str(cfg.get("model") or "")
    if default and await apikeys.local_unready(default):
        return None, _error(
            "默认模型还没下载，API Key 不会自动拉取；先到控制台「模型」页下载或拉取后再调用",
            400, "invalid_request_error", "model_not_downloaded")
    return default, None


def _messages_text(messages: list[dict]) -> str:
    parts: list[str] = []
    for m in messages:
        content = m.get("content", "")
        if isinstance(content, str):
            parts.append(f"{m.get('role', 'user')}: {content}")
        else:
            parts.append(f"{m.get('role', 'user')}: {json.dumps(content, ensure_ascii=False)}")
    return "\n".join(parts)


_CLIENT_META_PREFIXES = (
    "Time sampled while preparing turn",
    "Browser time zone for this request",
    "Elapsed since the preceding model-visible message",
)


def _is_client_context(text: str) -> bool:
    """识别客户端塞进 user 消息里的会话提醒/元数据，而不是真正的用户问题。"""
    text = text.lstrip()
    if text.startswith("<system-reminder>") and "current session" in text:
        return True
    return any(text.startswith(prefix) for prefix in _CLIENT_META_PREFIXES)


def _normalize_client_messages(messages: list[dict]) -> list[dict]:
    """把 WorkBuddy 等客户端注入的会话上下文从 user 消息提升到 system。

    这类客户端会在真实提问之后追加一条很长的 `<system-reminder>` 和
    时间元数据，仍标成 user。小模型会把最后这条提醒当成用户问题，出现
    “你要委派什么任务”之类的答非所问。提升到 system 后，真实提问保持在
    最后，工具定义和权限说明都不丢。
    """
    notes: list[str] = []
    cleaned: list[dict] = []
    for item in messages:
        if not isinstance(item, dict):
            cleaned.append(item)
            continue
        text = item.get("content")
        if item.get("role") == "user" and isinstance(text, str):
            stripped = text.strip()
            if stripped.startswith("[model changed:"):
                # 模型切换通知是客户端控制信息，不该让模型当成用户提问。
                continue
            if _is_client_context(stripped):
                notes.append(stripped)
                continue
        cleaned.append(item)
    if not notes:
        return cleaned
    note_block = "[客户端注入的会话上下文，不是用户问题]\n" + "\n\n".join(notes)
    if cleaned and cleaned[0].get("role") == "system":
        head = dict(cleaned[0])
        base = head.get("content")
        head["content"] = ((base if isinstance(base, str) else "") + "\n\n" + note_block).strip()
        cleaned[0] = head
    else:
        cleaned.insert(0, {"role": "system", "content": note_block})
    return cleaned


def _replace_json(value: Any, words: list[str], replacement: str) -> Any:
    if isinstance(value, str):
        return moderation.replace_words(value, words, replacement)
    if isinstance(value, list):
        return [_replace_json(x, words, replacement) for x in value]
    if isinstance(value, dict):
        return {k: _replace_json(v, words, replacement) for k, v in value.items()}
    return value


def _stream_chunk(base: dict, model: str, text: str) -> dict:
    return {
        "id": base.get("id") or "chatcmpl-workbench",
        "object": "chat.completion.chunk",
        "created": base.get("created") or int(time.time()),
        "model": model,
        "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}],
    }


async def _guard_api_messages(messages: list[dict], user: dict, model: str) -> tuple[list[dict], JSONResponse | None]:
    last = next((m for m in reversed(messages) if m.get("role") == "user"), None)
    if not last:
        return messages, None
    content = last.get("content")
    scan = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)
    guard = await moderation.guard_input(scan, user=user, model=model)
    if guard["blocked"]:
        return messages, _error(
            "输入内容包含敏感词：" + "、".join(guard["matches"][:6]),
            400, "invalid_request_error", "content_blocked")
    if guard["matches"] and guard["action"] == "replace":
        cfg = moderation.settings()
        last["content"] = _replace_json(content, guard["matches"], cfg["replace_with"])
    return messages, None


async def _guard_api_output(data: dict, user: dict, model: str) -> tuple[str, bool]:
    """就地把非流式响应正文替换/拦截，返回（最终正文，是否拦截）。"""
    msg = ((data.get("choices") or [{}])[0] or {}).get("message") or {}
    full = msg.get("content") if isinstance(msg.get("content"), str) else ""
    if not full:
        return "", False
    guard = await moderation.guard_output(full, user=user, model=model)
    if guard["matches"]:
        msg["content"] = guard["text"]
    return guard["text"], guard["blocked"]


async def _log_call(*, user: dict, trace_id: str, started_wall: float, started: float,
                    body: dict, prompt_text: str, decision: dict, model_name: str,
                    status: str, err: str, usage: dict, full: str, ttft_ms: int,
                    stream: bool) -> None:
    total_ms = int((time.monotonic() - started) * 1000)
    ptok = int(usage.get("prompt_tokens") or 0)
    ctok = int(usage.get("completion_tokens") or 0)
    estimated = False
    if not ptok:
        ptok = pipeline.estimate_tokens(prompt_text)
        estimated = True
    if not ctok:
        ctok = pipeline.estimate_tokens(full)
        estimated = True
    price_in = float(decision.get("price_in") or 0)
    price_out = float(decision.get("price_out") or 0)
    cost = round((ptok * price_in + ctok * price_out) / 1_000_000, 6)
    params = {k: body.get(k) for k in ("temperature", "top_p", "max_tokens",
                                       "max_completion_tokens", "stream")}
    event = {
        "request": {
            "trace_id": trace_id, "user_id": user["id"], "conversation_id": None,
            "route_id": decision.get("route_id"), "provider": decision.get("provider"),
            "provider_id": decision.get("provider_id"), "model": model_name, "stream": stream,
            "status": status, "error": err or None,
            "prompt_hash": pipeline.prompt_hash(model_name, prompt_text, params, "api"),
            "prompt_rendered": prompt_text[:12000],
            "params_json": json.dumps(params, ensure_ascii=False),
            "decision_json": json.dumps(
                {k: v for k, v in decision.items() if k != "key"}, ensure_ascii=False),
            "prompt_tokens": ptok, "completion_tokens": ctok,
            "total_tokens": ptok + ctok, "tokens_estimated": estimated,
            "cost": cost, "price_in": price_in, "price_out": price_out,
            "ttft_ms": ttft_ms, "total_ms": total_ms, "queue_ms": 0,
            "retries": 0, "cache_hit": False, "cache_id": None,
            "experiment_id": None, "bucket": 0, "shadow_of": None,
            "created_at": started_wall,
        },
        "spans": [
            {"kind": "llm", "name": model_name, "start_ms": 0, "dur_ms": total_ms,
             "attrs": {"provider": decision.get("provider"), "ttft_ms": ttft_ms,
                       "tokens": ptok + ctok, "status": status, "via": "openai_api",
                       "api_key": user.get("key_name", "")}},
        ],
    }
    await logbus.put(event)


def _pool_attempts(pool: dict, candidates: list[dict]) -> list[dict]:
    retries = max(0, min(int(pool.get("retries") or 0), 5))
    return candidates[:max(1, min(len(candidates), retries + 1))]


def _node_headers(candidate: dict) -> dict[str, str]:
    return upstream.json_headers(candidate.get("key"))


def _pool_decision(pool: dict, candidate: dict | None = None) -> dict:
    data = {
        "provider": f"算力池 · {pool['name']}",
        "pool": pool["name"],
        "pool_id": pool["id"],
        "strategy": pool.get("strategy"),
        "model": pool["name"],
        "price_in": 0,
        "price_out": 0,
    }
    if candidate:
        data.update({"node": candidate["node_name"], "node_id": candidate["node_id"],
                     "remote_model": candidate["model"]})
    return data


async def _pool_nonstream(*, user: dict, request: Request, pool: dict, candidates: list[dict],
                          payload: dict, trace_id: str, started_wall: float, started: float,
                          body: dict, prompt_text: str, model: str) -> JSONResponse:
    errors: list[str] = []
    last_decision = _pool_decision(pool)
    for candidate in _pool_attempts(pool, candidates):
        cluster.begin(candidate["node_id"])
        attempt_started = time.monotonic()
        try:
            node_payload = {**payload, "model": candidate["model"]}
            timeout = httpx.Timeout(connect=10, read=max(30, float(pool.get("timeout") or 30)),
                                    write=10, pool=10)
            async with httpx.AsyncClient(timeout=timeout) as client:
                r = await client.post(f"{candidate['base']}/chat/completions",
                                      json=node_payload, headers=_node_headers(candidate))
            latency = int((time.monotonic() - attempt_started) * 1000)
            last_decision = _pool_decision(pool, candidate)
            if r.status_code == 200:
                data = r.json()
                if isinstance(data, dict):
                    data["model"] = model
                await cluster.record_success(candidate["node_id"], latency)
                usage = data.get("usage") or {}
                choices = data.get("choices") or [{}]
                msg = (choices[0] or {}).get("message") or {}
                full = msg.get("content") if isinstance(msg.get("content"), str) else ""
                out, blocked = await _guard_api_output(data, user, model)
                await _log_call(user=user, trace_id=trace_id, started_wall=started_wall,
                                started=attempt_started, body=body, prompt_text=prompt_text,
                                decision=last_decision, model_name=model,
                                status="moderation_blocked" if blocked else "ok",
                                err="输出触发内容安全策略" if blocked else "",
                                usage=usage, full=out or full or "", ttft_ms=latency, stream=False)
                return JSONResponse(data)
            detail = r.text[:500]
            errors.append(f"{candidate['node_name']} HTTP {r.status_code}")
            if r.status_code >= 500:
                await cluster.record_failure(candidate["node_id"], detail)
            if r.status_code == 429 or r.status_code >= 500:
                continue
            err = f"上游 {candidate['node_name']} 返回 {r.status_code}: {detail[:200]}"
            await _log_call(user=user, trace_id=trace_id, started_wall=started_wall,
                            started=attempt_started, body=body, prompt_text=prompt_text,
                            decision=last_decision, model_name=model, status="error", err=err,
                            usage={}, full="", ttft_ms=0, stream=False)
            return _error(err, 502, "upstream_error", "upstream_error")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            err = f"{candidate['node_name']} 连接失败：{str(exc)[:160]}"
            errors.append(err)
            await cluster.record_failure(candidate["node_id"], str(exc))
        finally:
            cluster.end(candidate["node_id"])
    err = "所有节点都失败" + ("：" + "；".join(errors[-3:]) if errors else "")
    await _log_call(user=user, trace_id=trace_id, started_wall=started_wall,
                    started=started, body=body, prompt_text=prompt_text,
                    decision=last_decision, model_name=model, status="error", err=err,
                    usage={}, full="", ttft_ms=0, stream=False)
    return _error(err, 503, "server_error", "pool_unavailable")


async def _pool_event_stream(*, request: Request, user: dict, pool: dict, candidates: list[dict],
                             payload: dict, trace_id: str, started_wall: float, started: float,
                             body: dict, prompt_text: str, model: str) -> AsyncIterator[bytes]:
    content: list[str] = []
    usage: dict = {}
    status, err = "ok", ""
    ttft_ms = 0
    selected: dict | None = None
    errors: list[str] = []
    success = False
    emitted_error = False
    last_obj: dict = {}
    mod_cfg = moderation.settings()
    mod_words = await moderation.active_words() if mod_cfg["enabled"] else []
    stream_filter = moderation.StreamFilter(
        action=mod_cfg["output_action"] if mod_cfg["enabled"] else "warn",
        words=mod_words, replacement=mod_cfg["replace_with"], min_chars=mod_cfg["min_chars"])
    for candidate in _pool_attempts(pool, candidates):
        if await request.is_disconnected():
            status = "stopped"
            break
        cluster.begin(candidate["node_id"])
        attempt_started = time.monotonic()
        committed = False
        try:
            node_payload = {**payload, "model": candidate["model"]}
            timeout = httpx.Timeout(connect=10, read=None, write=10, pool=10)
            async with httpx.AsyncClient(timeout=timeout) as client:
                async with client.stream("POST", f"{candidate['base']}/chat/completions",
                                         json=node_payload, headers=_node_headers(candidate)) as r:
                    if r.status_code != 200:
                        detail = (await r.aread()).decode("utf-8", "replace")[:300]
                        errors.append(f"{candidate['node_name']} HTTP {r.status_code}")
                        if r.status_code >= 500:
                            await cluster.record_failure(candidate["node_id"], detail)
                        if r.status_code == 429 or r.status_code >= 500:
                            continue
                        err = f"上游 {candidate['node_name']} 返回 {r.status_code}: {detail[:200]}"
                        status = "error"
                        yield f"data: {json.dumps({'error': {'message': err}}, ensure_ascii=False)}\n\n".encode()
                        emitted_error = True
                        break
                    selected = candidate
                    first = True
                    async for line in r.aiter_lines():
                        if await request.is_disconnected():
                            status = "stopped"
                            break
                        if not line:
                            continue
                        if not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if raw == "[DONE]":
                            tail = stream_filter.flush()
                            if tail:
                                content.append(tail)
                                yield (f"data: {json.dumps(_stream_chunk(last_obj, model, tail), ensure_ascii=False)}\n\n").encode()
                            yield b"data: [DONE]\n\n"
                            break
                        try:
                            obj = json.loads(raw)
                        except Exception:
                            yield (line + "\n\n").encode()
                            continue
                        last_obj = obj
                        # 角色包 / 空 delta / usage 都不算「已输出」；只有正文、思考或
                        # 工具调用出现后才提交，之后断流不再换节点，避免写两遍。
                        if upstream.sse_has_visible_output(line):
                            committed = True
                        obj["model"] = model
                        if obj.get("usage"):
                            usage = obj["usage"]
                        for ch in obj.get("choices") or []:
                            delta = ch.get("delta") or {}
                            piece = delta.get("content")
                            if isinstance(piece, str) and piece:
                                if first:
                                    ttft_ms = int((time.monotonic() - started) * 1000)
                                    first = False
                                    committed = True
                                safe = stream_filter.feed(piece)
                                if stream_filter.blocked:
                                    status = "moderation_blocked"
                                    err = "输出触发内容安全策略"
                                    delta["content"] = ""
                                    yield f"data: {json.dumps({'error': {'message': err, 'code': 'content_blocked'}}, ensure_ascii=False)}\n\n".encode()
                                    emitted_error = True
                                    yield b"data: [DONE]\n\n"
                                    break
                                delta["content"] = safe
                                if safe:
                                    content.append(safe)
                        if status == "moderation_blocked":
                            break
                        yield f"data: {json.dumps(obj, ensure_ascii=False)}\n\n".encode()
                    if status == "stopped" or status == "moderation_blocked":
                        break
                    latency = int((time.monotonic() - attempt_started) * 1000)
                    await cluster.record_success(candidate["node_id"], latency)
                    success = True
                    break
        except asyncio.CancelledError:
            status = "stopped"
            raise
        except Exception as exc:
            errors.append(f"{candidate['node_name']} 连接失败：{str(exc)[:160]}")
            await cluster.record_failure(candidate["node_id"], str(exc))
            if committed:
                err = f"上游 {candidate['node_name']} 中断：{str(exc)[:160]}"
                status = "error"
                yield f"data: {json.dumps({'error': {'message': err}}, ensure_ascii=False)}\n\n".encode()
                emitted_error = True
                break
            continue
        finally:
            cluster.end(candidate["node_id"])
    if not success and status not in ("stopped", "moderation_blocked"):
        status = "error"
        err = "所有节点都失败" + ("：" + "；".join(errors[-3:]) if errors else "")
        if not content and not emitted_error:
            yield f"data: {json.dumps({'error': {'message': err}}, ensure_ascii=False)}\n\n".encode()
    decision = _pool_decision(pool, selected)
    if stream_filter.matched:
        await moderation.record_hit(
            user=user, direction="output",
            action=mod_cfg["output_action"] if mod_cfg["enabled"] else "warn",
            words=list(dict.fromkeys(stream_filter.matched)),
            text="".join(content), model=model, conversation_id=None)
    await _log_call(user=user, trace_id=trace_id, started_wall=started_wall,
                    started=started, body=body, prompt_text=prompt_text, decision=decision,
                    model_name=model, status=status, err=err, usage=usage,
                    full="".join(content), ttft_ms=ttft_ms, stream=True)


async def _model_list(request: Request):
    user = await _api_user(request)
    if not user:
        return _error("API Key 无效或已撤销", 401, "authentication_error", "invalid_api_key")
    items = await apikeys.models_for(user)
    return {
        "object": "list",
        "data": [{"id": m["id"], "object": "model", "created": 0,
                  "owned_by": m["owned_by"]} for m in items],
    }


@router.get("/v1/models")
async def models(request: Request):
    return await _model_list(request)


@router.post("/v1/models", include_in_schema=False)
async def models_post(request: Request):
    """兼容把“读取模型列表”误发成 POST 的客户端。

    OpenAI 规范是 GET，但部分手机端、桌面端和自建脚本在“测试连接”时直接
    POST /v1/models。这里按同一鉴权返回列表，避免它们拿到 405 后整轮失败。
    """
    return await _model_list(request)


@router.post("/v1/chat/completions")
async def chat_completions(request: Request):
    user = await _api_user(request)
    if not user:
        return _error("API Key 无效或已撤销", 401, "authentication_error", "invalid_api_key")
    ok, reason = await quota.check(user)
    if not ok:
        return _error(reason, 429, "insufficient_quota", "quota_exceeded")
    try:
        body = await request.json()
    except Exception:
        return _error("请求体必须是 JSON")
    if not isinstance(body, dict):
        return _error("请求体必须是 JSON 对象")
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        return _error("messages 不能为空")
    if not all(isinstance(m, dict) and m.get("role") for m in messages):
        return _error("messages 格式不正确")
    messages = _normalize_client_messages(messages)

    requested = body.get("model")
    model, bad = await _select_model(user, requested if isinstance(requested, str) else None)
    if bad:
        return bad
    messages, guard_error = await _guard_api_messages(messages, user, model)
    if guard_error:
        return guard_error
    cfg = load_config()
    pool = await cluster.pool_by_name(model)
    if pool:
        _, candidates = await cluster.candidates(model)
        if not candidates:
            return _error("模型池还没有可用节点，请先在控制台加入节点和成员",
                          503, "server_error", "pool_empty")
        decision = _pool_decision(pool)
    else:
        decision = await routing.resolve(SimpleNamespace(model=model), cfg,
                                         user=user, messages=messages)
        if decision.get("disabled"):
            return _error(decision.get("reason") or "本地部署已关闭", 503, "server_error",
                          decision.get("code") or "local_disabled")
        if not decision.get("base"):
            return _error("未配置上游模型服务地址", 503, "server_error", "upstream_not_configured")

    stream = bool(body.get("stream", False))
    max_tokens = _normalize_max_tokens(
        body.get("max_tokens") or body.get("max_completion_tokens"))
    payload: dict[str, Any] = {
        "model": decision["model"],
        "messages": messages,
        "stream": stream,
        "temperature": body.get("temperature", 0.7),
        "max_tokens": max_tokens,
    }
    for key in ("top_p", "stop", "presence_penalty", "frequency_penalty", "seed",
                "response_format", "tools", "tool_choice"):
        if key in body:
            payload[key] = body[key]

    trace_id = uuid.uuid4().hex[:16]
    started_wall = time.time()
    started = time.monotonic()
    prompt_text = _messages_text(messages)
    if pool:
        if not stream:
            return await _pool_nonstream(
                user=user, request=request, pool=pool, candidates=candidates,
                payload=payload, trace_id=trace_id, started_wall=started_wall,
                started=started, body=body, prompt_text=prompt_text, model=model)
        return StreamingResponse(
            _pool_event_stream(request=request, user=user, pool=pool, candidates=candidates,
                               payload=payload, trace_id=trace_id, started_wall=started_wall,
                               started=started, body=body, prompt_text=prompt_text, model=model),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    base = str(decision["base"]).rstrip("/")
    headers = upstream.json_headers(decision.get("key"))
    timeout = httpx.Timeout(connect=10, read=None if stream else 300, write=10, pool=10)

    if not stream:
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                r = await client.post(f"{base}/chat/completions", json=payload, headers=headers)
            if r.status_code != 200:
                err = r.text[:500]
                await _log_call(user=user, trace_id=trace_id, started_wall=started_wall,
                                started=started, body=body, prompt_text=prompt_text,
                                decision=decision, model_name=decision["model"],
                                status="error", err=err, usage={}, full="", ttft_ms=0,
                                stream=False)
                return _error(f"上游返回 {r.status_code}: {err[:200]}", 502,
                              "upstream_error", "upstream_error")
            data = r.json()
        except Exception as e:
            err = str(e)[:500]
            await _log_call(user=user, trace_id=trace_id, started_wall=started_wall,
                            started=started, body=body, prompt_text=prompt_text,
                            decision=decision, model_name=decision["model"],
                            status="error", err=err, usage={}, full="", ttft_ms=0,
                            stream=False)
            return _error(f"上游连接失败：{err[:200]}", 502, "upstream_error")
        usage = data.get("usage") or {}
        choices = data.get("choices") or [{}]
        msg = (choices[0] or {}).get("message") or {}
        full = msg.get("content") if isinstance(msg.get("content"), str) else ""
        out, blocked = await _guard_api_output(data, user, model)
        await _log_call(user=user, trace_id=trace_id, started_wall=started_wall,
                        started=started, body=body, prompt_text=prompt_text,
                        decision=decision, model_name=decision["model"],
                        status="moderation_blocked" if blocked else "ok",
                        err="输出触发内容安全策略" if blocked else "",
                        usage=usage, full=out or full or "",
                        ttft_ms=int((time.monotonic() - started) * 1000), stream=False)
        return JSONResponse(data)

    mod_cfg = moderation.settings()
    mod_words = await moderation.active_words() if mod_cfg["enabled"] else []
    stream_filter = moderation.StreamFilter(
        action=mod_cfg["output_action"] if mod_cfg["enabled"] else "warn",
        words=mod_words, replacement=mod_cfg["replace_with"], min_chars=mod_cfg["min_chars"])

    async def event_stream() -> AsyncIterator[bytes]:
        content: list[str] = []
        usage: dict = {}
        status, err = "ok", ""
        ttft_ms = 0
        first = True
        last_obj: dict = {}
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                async with client.stream("POST", f"{base}/chat/completions",
                                         json=payload, headers=headers) as r:
                    if r.status_code != 200:
                        detail = (await r.aread()).decode("utf-8", "replace")[:300]
                        err = f"上游返回 {r.status_code}: {detail}"
                        status = "error"
                        yield f"data: {json.dumps({'error': {'message': err}}, ensure_ascii=False)}\n\n".encode()
                        return
                    async for line in r.aiter_lines():
                        if await request.is_disconnected():
                            status = "stopped"
                            break
                        if not line:
                            continue
                        if not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if raw == "[DONE]":
                            tail = stream_filter.flush()
                            if tail:
                                content.append(tail)
                                yield (f"data: {json.dumps(_stream_chunk(last_obj, model, tail), ensure_ascii=False)}\n\n").encode()
                            yield b"data: [DONE]\n\n"
                            break
                        try:
                            obj = json.loads(raw)
                        except Exception:
                            yield (line + "\n\n").encode()
                            continue
                        last_obj = obj
                        if obj.get("usage"):
                            usage = obj["usage"]
                        for ch in obj.get("choices") or []:
                            delta = ch.get("delta") or {}
                            piece = delta.get("content")
                            if isinstance(piece, str) and piece:
                                if first:
                                    ttft_ms = int((time.monotonic() - started) * 1000)
                                    first = False
                                safe = stream_filter.feed(piece)
                                if stream_filter.blocked:
                                    status = "moderation_blocked"
                                    err = "输出触发内容安全策略"
                                    delta["content"] = ""
                                    yield f"data: {json.dumps({'error': {'message': err, 'code': 'content_blocked'}}, ensure_ascii=False)}\n\n".encode()
                                    yield b"data: [DONE]\n\n"
                                    break
                                delta["content"] = safe
                                if safe:
                                    content.append(safe)
                        if status == "moderation_blocked":
                            break
                        yield (f"data: {json.dumps(obj, ensure_ascii=False)}\n\n").encode()
        except asyncio.CancelledError:
            status = "stopped"
            raise
        except Exception as e:
            err = str(e)[:500]
            status = "error"
            yield f"data: {json.dumps({'error': {'message': err}}, ensure_ascii=False)}\n\n".encode()
        finally:
            if stream_filter.matched:
                await moderation.record_hit(
                    user=user, direction="output",
                    action=mod_cfg["output_action"] if mod_cfg["enabled"] else "warn",
                    words=list(dict.fromkeys(stream_filter.matched)),
                    text="".join(content), model=model, conversation_id=None)
            await _log_call(user=user, trace_id=trace_id, started_wall=started_wall,
                            started=started, body=body, prompt_text=prompt_text,
                            decision=decision, model_name=decision["model"],
                            status=status, err=err, usage=usage, full="".join(content),
                            ttft_ms=ttft_ms, stream=True)

    return StreamingResponse(event_stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------------------------------------------------------------- Responses API
# Cherry Studio 等客户端可把协议选成「OpenAI Responses」。它们调用
# POST /v1/responses，而不是 /v1/chat/completions；这里把请求翻成聊天补全，
# 再把结果包装回 Responses 对象/事件，避免客户端看到 404/405。

def _resp_text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        parts = []
        for part in value:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                text = part.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return "".join(parts)
    return ""


def _responses_messages(body: dict) -> list[dict]:
    messages: list[dict] = []
    instructions = body.get("instructions")
    if isinstance(instructions, str) and instructions.strip():
        messages.append({"role": "system", "content": instructions.strip()})
    raw = body.get("input")
    if isinstance(raw, str):
        if raw.strip():
            messages.append({"role": "user", "content": raw})
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, str):
                messages.append({"role": "user", "content": item})
                continue
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "user")
            if item.get("type") in ("function_call_output",):
                output = item.get("output")
                text = output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)
                messages.append({"role": "tool", "content": text})
                continue
            content = item.get("content")
            if isinstance(content, list):
                text_parts = []
                extra = []
                for part in content:
                    if not isinstance(part, dict):
                        continue
                    if part.get("type") in ("input_text", "output_text", "text"):
                        text_parts.append(str(part.get("text") or ""))
                    elif part.get("type") == "input_image" and part.get("image_url"):
                        url = part.get("image_url")
                        extra.append({"type": "image_url",
                                      "image_url": {"url": url if isinstance(url, str) else url.get("url", "")}})
                if extra:
                    merged = ([{"type": "text", "text": "".join(text_parts)}] if text_parts else []) + extra
                    messages.append({"role": role, "content": merged})
                elif text_parts:
                    messages.append({"role": role, "content": "".join(text_parts)})
            elif isinstance(content, str) and content:
                messages.append({"role": role, "content": content})
    if not messages and isinstance(body.get("messages"), list):
        messages = body["messages"]
    return messages


def _resp_usage(usage: dict) -> dict:
    prompt = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    completion = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    return {
        "input_tokens": prompt,
        "input_tokens_details": {"cached_tokens": 0},
        "output_tokens": completion,
        "output_tokens_details": {"reasoning_tokens": 0},
        "total_tokens": int(usage.get("total_tokens") or prompt + completion),
    }


def _resp_object(model: str, text: str, usage: dict, response_id: str,
                 item_id: str, created_at: int, status: str = "completed") -> dict:
    output = []
    if status == "completed":
        output.append({
            "id": item_id,
            "type": "message",
            "status": "completed",
            "role": "assistant",
            "content": [{"type": "output_text", "text": text, "annotations": []}],
        })
    return {
        "id": response_id,
        "object": "response",
        "created_at": created_at,
        "status": status,
        "error": None,
        "incomplete_details": None,
        "instructions": None,
        "max_output_tokens": None,
        "model": model,
        "output": output,
        "parallel_tool_calls": True,
        "tool_choice": "auto",
        "tools": [],
        "usage": _resp_usage(usage),
        "metadata": {},
    }


def _sse_event(name: str, data: dict) -> bytes:
    return (f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n").encode("utf-8")


async def _responses_chat_request(request: Request, body: dict, messages: list[dict]) -> Request:
    stream = bool(body.get("stream", False))
    try:
        max_tokens = int(body.get("max_output_tokens") or body.get("max_tokens") or 2048)
    except (TypeError, ValueError):
        max_tokens = 2048
    chat_body = {
        "model": body.get("model"),
        "messages": messages,
        "stream": stream,
        "temperature": body.get("temperature", 0.7),
        "max_tokens": max(1, min(max_tokens, 8192)),
    }
    for key in ("top_p", "stop", "presence_penalty", "frequency_penalty", "seed"):
        if key in body:
            chat_body[key] = body[key]
    raw = json.dumps(chat_body, ensure_ascii=False).encode("utf-8")

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    return Request(scope=request.scope, receive=receive)


@router.post("/v1/responses")
async def responses(request: Request):
    try:
        body = await request.json()
    except Exception:
        return _error("请求体必须是 JSON")
    if not isinstance(body, dict):
        return _error("请求体必须是 JSON 对象")
    messages = _responses_messages(body)
    if not messages:
        return _error("input 不能为空")
    result = await chat_completions(await _responses_chat_request(request, body, messages))
    model = str(body.get("model") or "local")
    response_id = "resp_" + uuid.uuid4().hex[:20]
    item_id = "msg_" + uuid.uuid4().hex[:20]
    created_at = int(time.time())

    if not isinstance(result, StreamingResponse):
        if result.status_code != 200:
            return JSONResponse(json.loads(result.body), status_code=result.status_code)
        data = json.loads(result.body)
        choice = (data.get("choices") or [{}])[0] or {}
        msg = choice.get("message") or {}
        text = msg.get("content") if isinstance(msg.get("content"), str) else ""
        return JSONResponse(_resp_object(model, text or "", data.get("usage") or {},
                                         response_id, item_id, created_at))

    async def events():
        seq = 0
        content: list[str] = []
        usage: dict = {}

        def event(name: str, data: dict):
            nonlocal seq
            data.setdefault("sequence_number", seq)
            seq += 1
            return _sse_event(name, data)

        in_progress = _resp_object(model, "", {}, response_id, item_id, created_at,
                                   status="in_progress")
        yield event("response.created", {"type": "response.created", "response": in_progress})
        yield event("response.in_progress", {"type": "response.in_progress", "response": in_progress})
        yield event("response.output_item.added", {
            "type": "response.output_item.added", "output_index": 0,
            "item": {"id": item_id, "type": "message", "status": "in_progress",
                     "role": "assistant", "content": []},
        })
        yield event("response.content_part.added", {
            "type": "response.content_part.added", "item_id": item_id,
            "output_index": 0, "content_index": 0,
            "part": {"type": "output_text", "text": "", "annotations": []},
        })
        async for raw_chunk in result.body_iterator:
            text_chunk = raw_chunk.decode("utf-8", "replace") if isinstance(raw_chunk, bytes) else str(raw_chunk)
            for line in text_chunk.splitlines():
                if not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if not raw or raw == "[DONE]":
                    continue
                try:
                    obj = json.loads(raw)
                except Exception:
                    continue
                if obj.get("error"):
                    err = obj["error"]
                    yield event("error", {"type": "error", "error": err})
                    continue
                if obj.get("usage"):
                    usage = obj["usage"]
                for choice in obj.get("choices") or []:
                    piece = (choice.get("delta") or {}).get("content")
                    if isinstance(piece, str) and piece:
                        content.append(piece)
                        yield event("response.output_text.delta", {
                            "type": "response.output_text.delta", "item_id": item_id,
                            "output_index": 0, "content_index": 0, "delta": piece,
                        })
        full = "".join(content)
        yield event("response.output_text.done", {
            "type": "response.output_text.done", "item_id": item_id,
            "output_index": 0, "content_index": 0, "text": full,
        })
        yield event("response.content_part.done", {
            "type": "response.content_part.done", "item_id": item_id,
            "output_index": 0, "content_index": 0,
            "part": {"type": "output_text", "text": full, "annotations": []},
        })
        final = _resp_object(model, full, usage, response_id, item_id, created_at)
        yield event("response.output_item.done", {
            "type": "response.output_item.done", "output_index": 0,
            "item": final["output"][0],
        })
        yield event("response.completed", {"type": "response.completed", "response": final})

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

