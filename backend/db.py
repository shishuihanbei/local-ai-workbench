"""SQLite 访问层：建表、迁移、常用查询封装。"""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Awaitable, Iterable, TypeVar

import aiosqlite
import anyio

from .config import DB_PATH
from .errors import APIError, WRITE_CONFLICT

log = logging.getLogger(__name__)
T = TypeVar("T")

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user',           -- admin | user
    disabled INTEGER NOT NULL DEFAULT 0,
    allowed_models TEXT NOT NULL DEFAULT '*',   -- '*' 全部；或 JSON 数组 ["7b","deepseek-chat"]
    memory_enabled INTEGER NOT NULL DEFAULT 0,  -- 用户自己开的长期记忆开关
    created_at REAL NOT NULL,
    last_login_at REAL,
    last_login_ip TEXT
);

CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    ip TEXT,
    ua TEXT,
    revoked INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS auth_identities (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    provider TEXT NOT NULL,                     -- username | phone | email | qq | wechat
    provider_uid TEXT NOT NULL,                 -- 用户名 / 手机号 / 邮箱 / openid
    display_name TEXT,
    meta TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    last_login_at REAL,
    UNIQUE(provider, provider_uid)
);
CREATE INDEX IF NOT EXISTS idx_auth_identities_user ON auth_identities(user_id);

CREATE TABLE IF NOT EXISTS api_keys (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL DEFAULT '默认密钥',
    prefix TEXT NOT NULL,
    key_hash TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL,
    last_used_at REAL,
    last_ip TEXT,
    last_scope TEXT,
    revoked INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_api_keys_user ON api_keys(user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title TEXT NOT NULL DEFAULT '新对话',
    model TEXT,
    system_prompt TEXT,
    pinned INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_conv_user ON conversations(user_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role TEXT NOT NULL,                          -- user | assistant | system
    content TEXT NOT NULL DEFAULT '',
    reasoning TEXT,
    tokens INTEGER NOT NULL DEFAULT 0,
    meta TEXT,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_msg_conv ON messages(conversation_id, id);

CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL DEFAULT 'fact',            -- fact | preference | explicit
    content TEXT NOT NULL,
    content_norm TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'auto',          -- auto | manual
    conversation_id INTEGER,
    weight REAL NOT NULL DEFAULT 1.0,
    active INTEGER NOT NULL DEFAULT 1,
    hits INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    last_used_at REAL,
    UNIQUE(user_id, content_norm)
);
CREATE INDEX IF NOT EXISTS idx_memories_user ON memories(user_id, active, updated_at DESC);

CREATE TABLE IF NOT EXISTS uploads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    stored_name TEXT NOT NULL,
    mime TEXT NOT NULL DEFAULT '',
    size INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL DEFAULT 'file',            -- image | text | document | file
    text_content TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_uploads_user ON uploads(user_id, id DESC);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts REAL NOT NULL,
    user_id INTEGER,
    username TEXT,
    action TEXT NOT NULL,
    target TEXT,
    detail TEXT,
    status TEXT NOT NULL DEFAULT 'ok',
    ip TEXT
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_logs(ts DESC);

CREATE TABLE IF NOT EXISTS models (
    key TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    family TEXT,
    note TEXT,
    filename TEXT NOT NULL,
    total_bytes INTEGER NOT NULL DEFAULT 0,
    repo TEXT,
    fit TEXT,
    sort INTEGER NOT NULL DEFAULT 0,
    category TEXT DEFAULT 'text',
    engine TEXT DEFAULT 'llama.cpp',
    homepage TEXT DEFAULT '',
    installable INTEGER NOT NULL DEFAULT 1,
    source_kind TEXT DEFAULT 'modelscope',
    file_path TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS providers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL DEFAULT 'openai',        -- openai | local | azure
    base_url TEXT NOT NULL,
    api_key TEXT NOT NULL DEFAULT '',
    models TEXT NOT NULL DEFAULT '',            -- 逗号分隔的模型名
    price_in REAL NOT NULL DEFAULT 0,           -- 每百万输入 token 单价
    price_out REAL NOT NULL DEFAULT 0,
    timeout REAL NOT NULL DEFAULT 120,
    enabled INTEGER NOT NULL DEFAULT 1,
    note TEXT,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS routes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    strategy TEXT NOT NULL DEFAULT 'local_first',  -- local_first | cloud_first | manual
    provider_id INTEGER,
    model_map TEXT NOT NULL DEFAULT '{}',          -- JSON: 逻辑模型 -> 供应商模型
    fallback TEXT NOT NULL DEFAULT '[]',           -- JSON: provider_id 列表
    enabled INTEGER NOT NULL DEFAULT 1,
    note TEXT,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS cluster_nodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    base_url TEXT NOT NULL,
    api_key TEXT NOT NULL DEFAULT '',
    weight INTEGER NOT NULL DEFAULT 1,
    max_concurrency INTEGER NOT NULL DEFAULT 4,
    enabled INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'unknown',       -- unknown | online | offline
    models TEXT NOT NULL DEFAULT '[]',            -- JSON: /v1/models 返回的模型名
    latency_ms INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    last_check_at REAL,
    last_ok_at REAL,
    note TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cluster_nodes_enabled ON cluster_nodes(enabled, status);

CREATE TABLE IF NOT EXISTS cluster_pools (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,                    -- 对外统一模型名
    strategy TEXT NOT NULL DEFAULT 'weighted_least', -- weighted_least | round_robin
    timeout REAL NOT NULL DEFAULT 30,
    retries INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1,
    note TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS cluster_members (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pool_id INTEGER NOT NULL REFERENCES cluster_pools(id) ON DELETE CASCADE,
    node_id INTEGER NOT NULL REFERENCES cluster_nodes(id) ON DELETE CASCADE,
    remote_model TEXT NOT NULL,
    weight INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1,
    UNIQUE(pool_id, node_id)
);
CREATE INDEX IF NOT EXISTS idx_cluster_members_pool ON cluster_members(pool_id, enabled);

CREATE TABLE IF NOT EXISTS prompt_templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT NOT NULL UNIQUE,
    scene TEXT NOT NULL DEFAULT 'chat',
    content TEXT NOT NULL DEFAULT '',
    variables TEXT NOT NULL DEFAULT '[]',
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS prompt_versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    template_id INTEGER NOT NULL,
    version INTEGER NOT NULL,
    content TEXT NOT NULL,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS prompt_releases (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    template_id INTEGER NOT NULL,
    version_id INTEGER NOT NULL,
    traffic_pct INTEGER NOT NULL DEFAULT 100,
    status TEXT NOT NULL DEFAULT 'active',
    released_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id TEXT NOT NULL,
    user_id INTEGER,
    conversation_id INTEGER,
    route_id INTEGER,
    provider TEXT,
    provider_id INTEGER,
    model TEXT,
    stream INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'ok',            -- ok | error | stopped
    error TEXT,
    prompt_version TEXT,
    prompt_hash TEXT,
    prompt_rendered TEXT,
    params_json TEXT,
    decision_json TEXT,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    tokens_estimated INTEGER NOT NULL DEFAULT 0,
    cost REAL NOT NULL DEFAULT 0,
    price_in REAL NOT NULL DEFAULT 0,
    price_out REAL NOT NULL DEFAULT 0,
    ttft_ms INTEGER NOT NULL DEFAULT 0,
    total_ms INTEGER NOT NULL DEFAULT 0,
    queue_ms INTEGER NOT NULL DEFAULT 0,
    retries INTEGER NOT NULL DEFAULT 0,
    cache_hit INTEGER NOT NULL DEFAULT 0,
    cache_id TEXT,
    experiment_id TEXT,
    bucket INTEGER NOT NULL DEFAULT 0,
    shadow_of TEXT,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_req_ts ON requests(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_req_model ON requests(model, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_req_status ON requests(status, created_at DESC);

CREATE TABLE IF NOT EXISTS spans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id INTEGER NOT NULL,
    trace_id TEXT NOT NULL,
    kind TEXT NOT NULL,                           -- llm | retrieval | tool
    name TEXT,
    start_ms INTEGER NOT NULL DEFAULT 0,
    dur_ms INTEGER NOT NULL DEFAULT 0,
    attrs_json TEXT,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_span_req ON spans(request_id);

CREATE TABLE IF NOT EXISTS cache_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL DEFAULT 'default',
    kind TEXT NOT NULL DEFAULT 'exact',
    prompt_hash TEXT NOT NULL,
    answer TEXT NOT NULL,
    model_key TEXT,
    hits INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_cache_key ON cache_entries(scope, kind, prompt_hash, model_key);

CREATE TABLE IF NOT EXISTS experiments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    traffic_pct INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'draft',
    config_json TEXT,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS downloads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    model_key TEXT NOT NULL,
    url TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'running',     -- running | done | error | cancelled
    bytes INTEGER NOT NULL DEFAULT 0,
    total INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    started_at REAL NOT NULL,
    finished_at REAL
);

CREATE TABLE IF NOT EXISTS kb_docs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER,
    scope TEXT NOT NULL DEFAULT 'global',        -- global 公共库 | personal 个人库
    title TEXT NOT NULL,
    source TEXT,
    chars INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at REAL NOT NULL
);

-- 生成任务（图片/视频/语音）：只留最近若干条，任务一结束就从内存落库，重启不丢
CREATE TABLE IF NOT EXISTS gen_jobs (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    progress INTEGER NOT NULL DEFAULT 0,
    prompt TEXT,
    provider TEXT,
    model TEXT,
    params TEXT,
    user_id INTEGER NOT NULL DEFAULT 0,
    media TEXT,
    error TEXT,
    stage TEXT,
    created_at REAL NOT NULL,
    started_at REAL,
    finished_at REAL,
    attempt INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS idx_gen_jobs_created ON gen_jobs(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_gen_jobs_user ON gen_jobs(user_id, created_at DESC);
"""

KB_SCHEMA = """
CREATE VIRTUAL TABLE IF NOT EXISTS kb_fts USING fts5(
    doc_id UNINDEXED, title, content, tokenize='unicode61'
);
"""

# 预置模型清单（来自既有 D:\\AI\\models 目录，可在「模型管理」中改/加）
MODEL_SEED: list[dict[str, Any]] = [
    dict(key="1.5b", alias="deepseek-r1-1.5b", label="R1-Distill-Qwen-1.5B", family="Qwen 蒸馏",
         note="最快 · 约 15 tok/s · 适合低配", fit="good", sort=1,
         filename="DeepSeek-R1-Distill-Qwen-1.5B-Q4_K_M.gguf",
         total_bytes=1117320512, repo="DeepSeek-R1-Distill-Qwen-1.5B-GGUF"),
    dict(key="7b", alias="deepseek-r1-7b", label="R1-Distill-Qwen-7B", family="Qwen 蒸馏",
         note="均衡 · 约 6-8 tok/s · 日常首选", fit="good", sort=2,
         filename="DeepSeek-R1-Distill-Qwen-7B-Q4_K_M.gguf",
         total_bytes=4683073216, repo="DeepSeek-R1-Distill-Qwen-7B-GGUF"),
    dict(key="14b", alias="deepseek-r1-14b", label="R1-Distill-Qwen-14B", family="Qwen 蒸馏",
         note="高质量 · 约 3-5 tok/s · 需 16GB 内存", fit="good", sort=3,
         filename="DeepSeek-R1-Distill-Qwen-14B-Q4_K_M.gguf",
         total_bytes=8988109952, repo="DeepSeek-R1-Distill-Qwen-14B-GGUF"),
    dict(key="32b", alias="deepseek-r1-32b", label="R1-Distill-Qwen-32B", family="Qwen 蒸馏",
         note="18.5GB · 需 32GB 内存 · 很慢", fit="tight", sort=4,
         filename="DeepSeek-R1-Distill-Qwen-32B-Q4_K_M.gguf",
         total_bytes=19851335552, repo="DeepSeek-R1-Distill-Qwen-32B-GGUF"),
    dict(key="qwen3-8b", alias="deepseek-r1-0528-8b", label="R1-0528-Qwen3-8B", family="0528 新版",
         note="新版 R1 蒸馏 · 推理更稳", fit="good", sort=5,
         filename="DeepSeek-R1-0528-Qwen3-8B-Q4_K_M.gguf",
         total_bytes=5027782720, repo="DeepSeek-R1-0528-Qwen3-8B-GGUF"),
    dict(key="llama-8b", alias="deepseek-r1-llama-8b", label="R1-Distill-Llama-8B", family="Llama 蒸馏",
         note="Llama 3.1 底座", fit="good", sort=6,
         filename="DeepSeek-R1-Distill-Llama-8B-Q4_K_M.gguf",
         total_bytes=4920736320, repo="DeepSeek-R1-Distill-Llama-8B-GGUF"),
    dict(key="llama-70b", alias="deepseek-r1-llama-70b", label="R1-Distill-Llama-70B", family="Llama 蒸馏",
         note="39.6GB · 需 64GB 内存", fit="no", sort=7,
         filename="DeepSeek-R1-Distill-Llama-70B-Q4_K_M.gguf",
         total_bytes=42520395616, repo="DeepSeek-R1-Distill-Llama-70B-GGUF"),
    dict(key="v4-flash", alias="deepseek-v4-flash", label="DeepSeek-V4-Flash (IQ2_S)", family="V4 MoE",
         note="284B 总参 / 13B 激活 · 88GB · 需大内存或多卡", fit="no", sort=8,
         filename="DeepSeek-V4-Flash.IQ2_S.gguf",
         total_bytes=88019539296, repo="bullerwins/DeepSeek-V4-Flash-GGUF"),
]

# 扩展模型目录：文字/代码模型可直接下载；绘画、视频、语音、向量等需要独立引擎，
# 先作为“清单收录”，不提供 llama.cpp 下载入口，避免下载后无法运行。
MODEL_CATALOG_EXTRAS: list[dict[str, Any]] = [
    # ---- 文字 / 对话（GGUF，可直接下载）
    dict(key="qwen25-7b", alias="qwen2.5-7b", label="Qwen2.5-7B-Instruct", family="Qwen2.5",
         note="通用对话 · 中文表现好 · Q4_K_M", fit="good", sort=9, category="text",
         filename="Qwen2.5-7B-Instruct-Q4_K_M.gguf", total_bytes=4683073952,
         repo="lmstudio-community/Qwen2.5-7B-Instruct-GGUF",
         homepage="https://modelscope.cn/models/lmstudio-community/Qwen2.5-7B-Instruct-GGUF"),
    dict(key="llama31-8b", alias="llama-3.1-8b", label="Llama-3.1-8B-Instruct", family="Llama 3.1",
         note="英文与指令跟随强 · Q4_K_M", fit="good", sort=10, category="text",
         filename="Meta-Llama-3.1-8B-Instruct-Q4_K_M.gguf", total_bytes=4920739168,
         repo="lmstudio-community/Meta-Llama-3.1-8B-Instruct-GGUF",
         homepage="https://modelscope.cn/models/lmstudio-community/Meta-Llama-3.1-8B-Instruct-GGUF"),
    dict(key="mistral-7b", alias="mistral-7b", label="Mistral-7B-Instruct-v0.3", family="Mistral",
         note="轻量通用 · 英文写作 · Q4_K_M", fit="good", sort=11, category="text",
         filename="Mistral-7B-Instruct-v0.3-Q4_K_M.gguf", total_bytes=4372812000,
         repo="lmstudio-community/Mistral-7B-Instruct-v0.3-GGUF",
         homepage="https://modelscope.cn/models/lmstudio-community/Mistral-7B-Instruct-v0.3-GGUF"),
    dict(key="gemma2-9b", alias="gemma-2-9b", label="Gemma-2-9B-it", family="Gemma 2",
         note="Google 开源 · 多语言 · Q4_K_M", fit="good", sort=12, category="text",
         filename="gemma-2-9b-it-Q4_K_M.gguf", total_bytes=5761057728,
         repo="lmstudio-community/gemma-2-9b-it-GGUF",
         homepage="https://modelscope.cn/models/lmstudio-community/gemma-2-9b-it-GGUF"),
    dict(key="gemma2-2b", alias="gemma-2-2b", label="Gemma-2-2B-it", family="Gemma 2",
         note="超轻量 · 低配机器可用 · Q4_K_M", fit="good", sort=13, category="text",
         filename="gemma-2-2b-it-Q4_K_M.gguf", total_bytes=1708582752,
         repo="lmstudio-community/gemma-2-2b-it-GGUF",
         homepage="https://modelscope.cn/models/lmstudio-community/gemma-2-2b-it-GGUF"),
    dict(key="yi15-9b", alias="yi-1.5-9b", label="Yi-1.5-9B-Chat", family="Yi",
         note="中文对话 · 9B 均衡 · Q4_K_M", fit="good", sort=14, category="text",
         filename="Yi-1.5-9B-Chat-Q4_K_M.gguf", total_bytes=5328957952,
         repo="lmstudio-community/Yi-1.5-9B-Chat-GGUF",
         homepage="https://modelscope.cn/models/lmstudio-community/Yi-1.5-9B-Chat-GGUF"),

    # ---- 代码 / 编程（GGUF，可直接下载）
    dict(key="qwen25-coder-7b", alias="qwen2.5-coder-7b", label="Qwen2.5-Coder-7B-Instruct", family="Qwen Coder",
         note="代码补全 / 解释 / 重构 · Q4_K_M", fit="good", sort=15, category="code",
         filename="Qwen2.5-Coder-7B-Instruct-Q4_K_M.gguf", total_bytes=4683074048,
         repo="lmstudio-community/Qwen2.5-Coder-7B-Instruct-GGUF",
         homepage="https://modelscope.cn/models/lmstudio-community/Qwen2.5-Coder-7B-Instruct-GGUF"),

    # ---- 多模态 / 视觉理解（需独立推理引擎）
    dict(key="qwen25-vl-7b", label="Qwen2.5-VL-7B-Instruct", family="Qwen VL",
         note="看图问答、OCR、图表理解；需视觉投影文件", sort=101, category="vision",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="Transformers / vLLM",
         homepage="https://huggingface.co/Qwen/Qwen2.5-VL-7B-Instruct"),
    dict(key="llava-v16-7b", label="LLaVA-v1.6-Mistral-7B", family="LLaVA",
         note="图像问答；需要视觉投影和 Mistral 底座", sort=102, category="vision",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="Transformers",
         homepage="https://huggingface.co/liuhaotian/llava-v1.6-mistral-7b"),
    dict(key="minicpm-v-26", label="MiniCPM-V 2.6", family="MiniCPM-V",
         note="端侧多模态，支持图片与多轮问答", sort=103, category="vision",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="Transformers",
         homepage="https://huggingface.co/openbmb/MiniCPM-V-2_6"),
    dict(key="internvl2-8b", label="InternVL2-8B", family="InternVL",
         note="通用视觉理解，适合图文问答", sort=104, category="vision",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="Transformers / vLLM",
         homepage="https://huggingface.co/OpenGVLab/InternVL2-8B"),
    dict(key="pixtral-12b", label="Pixtral-12B", family="Pixtral",
         note="Mistral 多模态，图文理解", sort=105, category="vision",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="vLLM",
         homepage="https://huggingface.co/mistralai/Pixtral-12B-2409"),

    # ---- OCR / 文档识别
    dict(key="paddleocr", label="PaddleOCR", family="PaddleOCR",
         note="中文 OCR、表格和版面分析", sort=111, category="ocr",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="PaddleOCR",
         homepage="https://github.com/PaddlePaddle/PaddleOCR"),
    dict(key="got-ocr2", label="GOT-OCR2.0", family="GOT-OCR",
         note="通用 OCR，支持公式、表格和手写", sort=112, category="ocr",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="Transformers",
         homepage="https://huggingface.co/stepfun-ai/GOT-OCR2_0"),
    dict(key="surya", label="Surya OCR", family="Surya",
         note="多语言 OCR、文本检测和阅读顺序", sort=113, category="ocr",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="PyTorch",
         homepage="https://github.com/VikParuchuri/surya"),
    dict(key="mineru", label="MinerU", family="MinerU",
         note="PDF 解析、版面还原、公式表格提取", sort=114, category="ocr",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="PyTorch",
         homepage="https://github.com/opendatalab/MinerU"),

    # ---- 绘画 / 图像生成（ComfyUI / Diffusers）
    dict(key="flux1-dev", label="FLUX.1-dev", family="FLUX",
         note="高质量文生图，显存要求较高", sort=121, category="image",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="ComfyUI / Diffusers",
         homepage="https://huggingface.co/black-forest-labs/FLUX.1-dev"),
    dict(key="sdxl-base", label="SDXL Base 1.0", family="Stable Diffusion XL",
         note="1024 分辨率通用绘画底座", sort=122, category="image",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="ComfyUI / Diffusers",
         homepage="https://huggingface.co/stabilityai/stable-diffusion-xl-base-1.0"),
    dict(key="sd15", label="Stable Diffusion 1.5", family="Stable Diffusion",
         note="生态最全、低显存可跑", sort=123, category="image",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="ComfyUI / Diffusers",
         homepage="https://huggingface.co/runwayml/stable-diffusion-v1-5"),
    dict(key="sd35-large", label="Stable Diffusion 3.5 Large", family="Stable Diffusion 3.5",
         note="新一代 SD，画质和提示词跟随更好", sort=124, category="image",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="ComfyUI / Diffusers",
         homepage="https://huggingface.co/stabilityai/stable-diffusion-3.5-large"),
    dict(key="kolors", label="Kolors", family="Kolors",
         note="中文文生图，快手开源", sort=125, category="image",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="ComfyUI / Diffusers",
         homepage="https://huggingface.co/Kwai-Kolors/Kolors"),
    dict(key="hunyuan-dit", label="HunyuanDiT", family="HunyuanDiT",
         note="中文绘画，腾讯混元文生图", sort=126, category="image",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="ComfyUI / Diffusers",
         homepage="https://huggingface.co/Tencent-Hunyuan/HunyuanDiT"),
    dict(key="playground-v25", label="Playground v2.5", family="Playground",
         note="1024 美学向文生图", sort=127, category="image",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="ComfyUI / Diffusers",
         homepage="https://huggingface.co/playgroundai/playground-v2.5-1024px-aesthetic"),

    # ---- 视频生成
    dict(key="wan21-t2v-14b", label="Wan2.1-T2V-14B", family="Wan",
         note="文生视频，阿里万相 14B", sort=131, category="video",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="Diffusers",
         homepage="https://huggingface.co/Wan-AI/Wan2.1-T2V-14B"),
    dict(key="wan21-i2v-14b", label="Wan2.1-I2V-14B", family="Wan",
         note="图生视频，阿里万相 14B", sort=132, category="video",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="Diffusers",
         homepage="https://huggingface.co/Wan-AI/Wan2.1-I2V-14B-480P"),
    dict(key="hunyuanvideo", label="HunyuanVideo", family="HunyuanVideo",
         note="腾讯混元视频生成，质量高、显存要求高", sort=133, category="video",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="Diffusers",
         homepage="https://huggingface.co/tencent/HunyuanVideo"),
    dict(key="ltx-video", label="LTX-Video", family="LTX",
         note="快速视频生成，适合短视频", sort=134, category="video",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="Diffusers",
         homepage="https://huggingface.co/Lightricks/LTX-Video"),
    dict(key="cogvideox-5b", label="CogVideoX-5B", family="CogVideoX",
         note="智谱开源视频生成", sort=135, category="video",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="Diffusers",
         homepage="https://huggingface.co/THUDM/CogVideoX-5b"),
    dict(key="mochi-1", label="Mochi-1 Preview", family="Mochi",
         note="Genmo 开源视频生成", sort=136, category="video",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="Diffusers",
         homepage="https://huggingface.co/genmoai/mochi-1-preview"),
    dict(key="svd-xt", label="Stable Video Diffusion XT", family="SVD",
         note="图生视频，Stability 开源", sort=137, category="video",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="Diffusers",
         homepage="https://huggingface.co/stabilityai/stable-video-diffusion-img2vid-xt"),

    # ---- 语音 / 音频
    dict(key="whisper-large-v3", label="Whisper Large v3", family="Whisper",
         note="多语言语音识别，准确率高", sort=141, category="audio",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="Whisper",
         homepage="https://huggingface.co/openai/whisper-large-v3"),
    dict(key="sensevoice-small", label="SenseVoice Small", family="SenseVoice",
         note="中文语音识别、语种和情绪识别", sort=142, category="audio",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="FunASR",
         homepage="https://modelscope.cn/models/iic/SenseVoiceSmall"),
    dict(key="cosyvoice2", label="CosyVoice2-0.5B", family="CosyVoice",
         note="中文语音合成，支持音色克隆", sort=143, category="audio",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="FunASR / TTS",
         homepage="https://modelscope.cn/models/iic/CosyVoice2-0.5B"),
    dict(key="fish-speech-15", label="Fish Speech 1.5", family="Fish Speech",
         note="多语言 TTS，音色克隆", sort=144, category="audio",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="PyTorch / TTS",
         homepage="https://huggingface.co/fishaudio/fish-speech-1.5"),
    dict(key="kokoro-82m", label="Kokoro-82M", family="Kokoro",
         note="超轻量英文 TTS", sort=145, category="audio",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="ONNX / TTS",
         homepage="https://huggingface.co/hexgrad/Kokoro-82M"),
    dict(key="f5-tts", label="F5-TTS", family="F5-TTS",
         note="高质量零样本语音合成", sort=146, category="audio",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="PyTorch / TTS",
         homepage="https://huggingface.co/SWivid/F5-TTS"),

    # ---- 向量 / 检索
    dict(key="bge-m3", label="BGE-M3", family="BGE",
         note="多语言向量 + 稀疏 + 多向量检索", sort=151, category="embedding",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="SentenceTransformers",
         homepage="https://huggingface.co/BAAI/bge-m3"),
    dict(key="bge-large-zh", label="BGE-Large-ZH-v1.5", family="BGE",
         note="中文语义检索常用", sort=152, category="embedding",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="SentenceTransformers",
         homepage="https://huggingface.co/BAAI/bge-large-zh-v1.5"),
    dict(key="nomic-embed", label="Nomic Embed Text v1.5", family="Nomic",
         note="长文本英文向量检索", sort=153, category="embedding",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="Ollama / Transformers",
         homepage="https://huggingface.co/nomic-ai/nomic-embed-text-v1.5"),
    dict(key="jina-embeddings-v3", label="Jina Embeddings v3", family="Jina",
         note="多语言长文本向量", sort=154, category="embedding",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="Transformers",
         homepage="https://huggingface.co/jinaai/jina-embeddings-v3"),
    dict(key="multilingual-e5-large", label="Multilingual E5 Large", family="E5",
         note="多语言语义检索", sort=155, category="embedding",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="SentenceTransformers",
         homepage="https://huggingface.co/intfloat/multilingual-e5-large"),

    # ---- 重排序
    dict(key="bge-reranker-v2-m3", label="BGE Reranker v2-m3", family="BGE",
         note="多语言重排序，配合 BGE-M3 使用", sort=161, category="rerank",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="SentenceTransformers",
         homepage="https://huggingface.co/BAAI/bge-reranker-v2-m3"),
    dict(key="bge-reranker-large", label="BGE Reranker Large", family="BGE",
         note="中文重排序经典模型", sort=162, category="rerank",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="SentenceTransformers",
         homepage="https://huggingface.co/BAAI/bge-reranker-large"),
    dict(key="jina-reranker-v2", label="Jina Reranker v2", family="Jina",
         note="多语言重排序", sort=163, category="rerank",
         filename="", total_bytes=0, repo="", fit="unknown", installable=0, engine="Transformers",
         homepage="https://huggingface.co/jinaai/jina-reranker-v2-base-multilingual"),
]

# Ollama 官方 registry 里常用的模型：单独一批补进内置清单，让使用者先在清单里
# 看到有哪些可选（而不是只知道一个输入框）。这些条目不走 GGUF 下载，安装方式是
# `ollama pull <tag>`，前端按 engine=Ollama 给“用 Ollama 拉取”按钮。
# 只补一次，用户删掉的条目不会每次启动又回来。
OLLAMA_MODEL_CATALOG: list[dict[str, Any]] = [
    # 2026 年主流：Qwen3.6 原生视觉 + 长上下文；先收录最常被问到的 27B 与 35B-A3B
    dict(key="ollama-qwen36-27b", alias="qwen3.6-27b", label="Qwen3.6-27B", family="Qwen3.6",
         note="Ollama tag · 27B Dense · 18GB · 256K 上下文 · 原生看图/视频", fit="tight", sort=45,
         category="text", filename="", total_bytes=19327352832, repo="", installable=0, engine="Ollama",
         homepage="https://ollama.com/library/qwen3.6"),
    dict(key="ollama-qwen36-35b", alias="qwen3.6-35b-a3b", label="Qwen3.6-35B-A3B", family="Qwen3.6",
         note="Ollama tag · 35B MoE / 3B 激活 · 23GB · 256K · 原生看图", fit="no", sort=46,
         category="text", filename="", total_bytes=24696061952, repo="", installable=0, engine="Ollama",
         homepage="https://ollama.com/library/qwen3.6"),
    dict(key="ollama-qwen3-14b", alias="qwen3-14b", label="Qwen3-14B", family="Qwen3",
         note="Ollama tag · 14B · 9GB · 40K 上下文 · 通用均衡", fit="good", sort=47,
         category="text", filename="", total_bytes=9663676416, repo="", installable=0, engine="Ollama",
         homepage="https://ollama.com/library/qwen3"),
    dict(key="ollama-qwen3-30b", alias="qwen3-30b-a3b", label="Qwen3-30B-A3B", family="Qwen3",
         note="Ollama tag · 30B MoE / 3B 激活 · 19GB · 40K · 多专家推理", fit="tight", sort=48,
         category="text", filename="", total_bytes=20399123712, repo="", installable=0, engine="Ollama",
         homepage="https://ollama.com/library/qwen3"),
    dict(key="ollama-qwen3-32b", alias="qwen3-32b", label="Qwen3-32B", family="Qwen3",
         note="Ollama tag · 32B Dense · 20GB · 40K · 高质量推理", fit="no", sort=49,
         category="text", filename="", total_bytes=21474836480, repo="", installable=0, engine="Ollama",
         homepage="https://ollama.com/library/qwen3"),
    dict(key="ollama-qwen3-coder-30b", alias="qwen3-coder-30b", label="Qwen3-Coder-30B-A3B", family="Qwen Coder",
         note="Ollama tag · 30B MoE / 3B 激活 · 19GB · 256K · 代码与 Agent", fit="tight", sort=62,
         category="code", filename="", total_bytes=20399123712, repo="", installable=0, engine="Ollama",
         homepage="https://ollama.com/library/qwen3-coder"),
    dict(key="ollama-qwen3-8b", alias="qwen3-8b", label="Qwen3-8B", family="Qwen3",
         note="Ollama 官方 tag · 中文对话与推理 · 约 5.2GB", fit="good", sort=55, category="text",
         filename="", total_bytes=5583457485, repo="", installable=0, engine="Ollama",
         homepage="https://ollama.com/library/qwen3"),
    dict(key="ollama-qwen3-4b", alias="qwen3-4b", label="Qwen3-4B", family="Qwen3",
         note="Ollama 官方 tag · 轻量通用 · 约 2.6GB", fit="good", sort=56, category="text",
         filename="", total_bytes=2791728742, repo="", installable=0, engine="Ollama",
         homepage="https://ollama.com/library/qwen3"),
    dict(key="ollama-llama32-3b", alias="llama3.2-3b", label="Llama-3.2-3B-Instruct", family="Llama 3.2",
         note="Ollama 官方 tag · 英文与轻量对话 · 约 2.0GB", fit="good", sort=57, category="text",
         filename="", total_bytes=2147483648, repo="", installable=0, engine="Ollama",
         homepage="https://ollama.com/library/llama3.2"),
    dict(key="ollama-llama32-1b", alias="llama3.2-1b", label="Llama-3.2-1B-Instruct", family="Llama 3.2",
         note="Ollama 官方 tag · 超轻量，低配可用 · 约 1.3GB", fit="good", sort=58, category="text",
         filename="", total_bytes=1395864371, repo="", installable=0, engine="Ollama",
         homepage="https://ollama.com/library/llama3.2"),
    dict(key="ollama-gemma3-4b", alias="gemma3-4b", label="Gemma-3-4B-it", family="Gemma 3",
         note="Ollama 官方 tag · 多语言对话 · 约 3.3GB", fit="good", sort=59, category="text",
         filename="", total_bytes=3543348019, repo="", installable=0, engine="Ollama",
         homepage="https://ollama.com/library/gemma3"),
    dict(key="ollama-phi4-mini", alias="phi4-mini", label="Phi-4-mini-instruct", family="Phi",
         note="Ollama 官方 tag · 小体积英文推理 · 约 2.5GB", fit="good", sort=60, category="text",
         filename="", total_bytes=2684354560, repo="", installable=0, engine="Ollama",
         homepage="https://ollama.com/library/phi4-mini"),
    dict(key="ollama-qwen25-coder-14b", alias="qwen2.5-coder-14b", label="Qwen2.5-Coder-14B-Instruct", family="Qwen Coder",
         note="Ollama 官方 tag · 更强代码补全 · 约 9GB", fit="tight", sort=61, category="code",
         filename="", total_bytes=9663676416, repo="", installable=0, engine="Ollama",
         homepage="https://ollama.com/library/qwen2.5-coder"),
]

# 非 llama.cpp 模型必须写清后期要安装的独立引擎，方便按引擎分批接入
ENGINE_REQUIREMENTS = {
    "llava-v16-7b": "vLLM / Transformers",
    "minicpm-v-26": "Transformers",
    "got-ocr2": "Transformers",
    "surya": "Surya",
    "mineru": "MinerU",
    "kolors": "ComfyUI",
    "hunyuan-dit": "Diffusers",
    "wan21-t2v-14b": "ComfyUI / Diffusers",
    "wan21-i2v-14b": "ComfyUI / Diffusers",
    "hunyuanvideo": "ComfyUI / Diffusers",
    "ltx-video": "ComfyUI / Diffusers",
    "cogvideox-5b": "Diffusers",
    "mochi-1": "ComfyUI / Diffusers",
    "svd-xt": "ComfyUI / Diffusers",
    "whisper-large-v3": "faster-whisper",
    "cosyvoice2": "FunASR",
    "fish-speech-15": "Fish Speech",
    "kokoro-82m": "Kokoro ONNX",
    "f5-tts": "F5-TTS",
    "nomic-embed": "Ollama / SentenceTransformers",
    "jina-reranker-v2": "SentenceTransformers",
}

# 需独立引擎、且权重托管在 Hugging Face 的模型：整仓库下载用。
# 代码仓库型项目（PaddleOCR、Surya、MinerU、ComfyUI）不在这里，避免下错东西。
HF_MODEL_REPOS = {
    "qwen25-vl-7b": "Qwen/Qwen2.5-VL-7B-Instruct",
    "llava-v16-7b": "liuhaotian/llava-v1.6-mistral-7b",
    "minicpm-v-26": "openbmb/MiniCPM-V-2_6",
    "internvl2-8b": "OpenGVLab/InternVL2-8B",
    "pixtral-12b": "mistralai/Pixtral-12B-2409",
    "got-ocr2": "stepfun-ai/GOT-OCR2_0",
    "flux1-dev": "black-forest-labs/FLUX.1-dev",
    "sdxl-base": "stabilityai/stable-diffusion-xl-base-1.0",
    "sd15": "stable-diffusion-v1-5/stable-diffusion-v1-5",
    "sd35-large": "stabilityai/stable-diffusion-3.5-large",
    "kolors": "Kwai-Kolors/Kolors",
    "hunyuan-dit": "Tencent-Hunyuan/HunyuanDiT-v1.1-Diffusers",
    "playground-v25": "playgroundai/playground-v2.5-1024px-aesthetic",
    "wan21-t2v-14b": "Wan-AI/Wan2.1-T2V-14B",
    "wan21-i2v-14b": "Wan-AI/Wan2.1-I2V-14B-720P",
    "hunyuanvideo": "tencent/HunyuanVideo",
    "ltx-video": "Lightricks/LTX-Video",
    "cogvideox-5b": "THUDM/CogVideoX-5b",
    "mochi-1": "genmo/mochi-1-preview",
    "svd-xt": "stabilityai/stable-video-diffusion-img2vid-xt",
    "whisper-large-v3": "openai/whisper-large-v3",
    "sensevoice-small": "FunAudioLLM/SenseVoiceSmall",
    "cosyvoice2": "FunAudioLLM/CosyVoice2-0.5B",
    "fish-speech-15": "fishaudio/fish-speech-1.5",
    "kokoro-82m": "hexgrad/Kokoro-82M",
    "f5-tts": "SWivid/F5-TTS",
    "bge-m3": "BAAI/bge-m3",
    "bge-large-zh": "BAAI/bge-large-zh-v1.5",
    "nomic-embed": "nomic-ai/nomic-embed-text-v1.5",
    "jina-embeddings-v3": "jinaai/jina-embeddings-v3",
    "multilingual-e5-large": "intfloat/multilingual-e5-large",
    "bge-reranker-v2-m3": "BAAI/bge-reranker-v2-m3",
    "bge-reranker-large": "BAAI/bge-reranker-large",
    "jina-reranker-v2": "jinaai/jina-reranker-v2-base-multilingual",
}


def model_repo(key: str, repo: str = "") -> str:
    """数据库老版本 repo 为空时，用内置映射补上。"""
    return repo or HF_MODEL_REPOS.get(key, "")


MS_BASE = "https://modelscope.cn/api/v1/models/%s/repo?Revision=master&FilePath=%s"


def model_url(repo: str, filename: str) -> str:
    if "/" not in repo:
        repo = "lmstudio-community/" + repo
    return MS_BASE % (repo, filename)


async def connect() -> aiosqlite.Connection:
    db = await aiosqlite.connect(DB_PATH)
    db.row_factory = aiosqlite.Row
    await db.execute("PRAGMA journal_mode=WAL")
    await db.execute("PRAGMA synchronous=NORMAL")
    await db.execute("PRAGMA busy_timeout=5000")
    await db.execute("PRAGMA foreign_keys=ON")
    return db


def _locked_error(exc: BaseException) -> bool:
    return isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc).lower()


async def _await_cancellation_safe(awaitable: Awaitable[T]) -> T:
    """等待一个数据库收尾操作完成，即使外层请求已经被取消。

    ``asyncio.shield`` 只能保证内层任务不被取消；外层仍会立刻收到
    CancelledError。这里在内层任务结束后才把取消继续抛给调用方，避免
    ``execute`` 已完成、``commit`` 尚未执行时把共享连接留在写事务里。
    """
    task = asyncio.ensure_future(awaitable)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        try:
            await task
        except BaseException:
            log.exception("数据库收尾操作在请求取消后失败")
        raise


async def _rollback_quiet(db: aiosqlite.Connection) -> None:
    """取消路径上的回滚；失败只记录，不覆盖原始取消/异常。"""
    try:
        await _await_cancellation_safe(db.rollback())
    except BaseException:
        log.exception("数据库回滚失败")


@asynccontextmanager
async def write_transaction():
    """独立连接的写事务：BEGIN IMMEDIATE，异常回滚，锁冲突返回 409。

    管理员/角色写操作必须走这里，不能再用多次 execute() 拼一个非原子流程。
    整个事务放在 anyio 的 shield 取消域里：Starlette 在客户端断开时会取消
    请求 cancel scope 内的所有任务（含 asyncio.shield 创建的内层任务），
    只有 shield 域能保证 execute/commit 不被中途打断。
    """
    with anyio.CancelScope(shield=True):
        db = await connect()
        try:
            try:
                await db.execute("BEGIN IMMEDIATE")
            except Exception as exc:
                if _locked_error(exc):
                    raise APIError(409, "数据库繁忙，请稍后重试", WRITE_CONFLICT)
                raise
            try:
                yield db
                await _await_cancellation_safe(db.commit())
            except BaseException as exc:
                await _rollback_quiet(db)
                if _locked_error(exc):
                    raise APIError(409, "数据库繁忙，请稍后重试", WRITE_CONFLICT)
                raise
        finally:
            try:
                await _await_cancellation_safe(db.close())
            except BaseException:
                log.exception("关闭独立写连接失败")


# 常驻共享连接：多协程访问时复用同一条 aiosqlite 连接，由异步锁串行化，
# 避免每个请求都新建连接和后台线程（100 人并发下这部分开销最明显）。
_shared: aiosqlite.Connection | None = None
_shared_lock: asyncio.Lock | None = None
_shared_lock_loop = None


def _shared_guard() -> asyncio.Lock:
    """按当前事件循环取锁。

    模块级的 ``asyncio.Lock`` 会绑定第一次 await 时的循环，测试/脚本里多次
    ``asyncio.run`` 再复用它就会报 "bound to a different event loop"，所以这里
    换循环时新建一把锁；共享连接本身不属于任何循环（aiosqlite 在工作线程里跑，
    回调走调用方 future 的循环），继续复用同一个连接，避免留下关不掉的线程。
    """
    global _shared_lock, _shared_lock_loop
    loop = asyncio.get_running_loop()
    if _shared_lock is None or _shared_lock_loop is not loop:
        _shared_lock = asyncio.Lock()
        _shared_lock_loop = loop
    return _shared_lock


async def _shared_connection() -> aiosqlite.Connection:
    global _shared
    if _shared is None:
        _shared = await aiosqlite.connect(DB_PATH)
        _shared.row_factory = aiosqlite.Row
        await _shared.execute("PRAGMA journal_mode=WAL")
        await _shared.execute("PRAGMA synchronous=NORMAL")
        # T23-01/T23-02：探针与并发回归证明 500 来自共享连接这条路径——
        # 审批/市场等接口在业务写之后还要 ``audit()``，一次 ``execute`` 只等 5 秒；
        # 写锁被多笔短事务首尾相接占住时 5 秒必然到期，接口直接 500。
        # 这里和其它写路径（run_write_transaction_sync / backup / agent_skills /
        # agent_templates / marketplace）统一成 15 秒，不是新加更长超时。
        await _shared.execute("PRAGMA busy_timeout=15000")
        await _shared.execute("PRAGMA foreign_keys=ON")
    return _shared


async def close_shared() -> None:
    """进程退出时关闭共享连接；初始化/迁移仍走独立的 connect()。"""
    global _shared
    async with _shared_guard():
        if _shared is not None:
            try:
                await _shared.close()
            except Exception:
                pass
            _shared = None


async def _column_exists(db: aiosqlite.Connection, table: str, column: str) -> bool:
    cur = await db.execute(f"PRAGMA table_info({table})")
    rows = await cur.fetchall()
    return any(r["name"] == column for r in rows)


async def _add_column(db: aiosqlite.Connection, table: str, column: str, ddl: str) -> None:
    if not await _column_exists(db, table, column):
        await db.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


async def _migration_001_model_columns(db: aiosqlite.Connection) -> None:
    """旧库补齐模型分类字段和用户模型权限字段。"""
    await _add_column(db, "models", "alias", "alias TEXT DEFAULT ''")
    await _add_column(db, "models", "category", "category TEXT DEFAULT 'text'")
    await _add_column(db, "models", "engine", "engine TEXT DEFAULT 'llama.cpp'")
    await _add_column(db, "models", "homepage", "homepage TEXT DEFAULT ''")
    await _add_column(db, "models", "installable", "installable INTEGER NOT NULL DEFAULT 1")
    await _add_column(db, "models", "source_kind", "source_kind TEXT DEFAULT 'modelscope'")
    await _add_column(db, "models", "file_path", "file_path TEXT DEFAULT ''")
    await _add_column(db, "users", "allowed_models", "allowed_models TEXT DEFAULT '*'")


async def _migration_002_chat_uploads(db: aiosqlite.Connection) -> None:
    """聊天文件上传：正文提取结果与原始文件分开保存。"""
    await db.execute(
        "CREATE TABLE IF NOT EXISTS uploads ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,"
        "name TEXT NOT NULL,stored_name TEXT NOT NULL,mime TEXT NOT NULL DEFAULT '',"
        "size INTEGER NOT NULL DEFAULT 0,kind TEXT NOT NULL DEFAULT 'file',"
        "text_content TEXT NOT NULL DEFAULT '',created_at REAL NOT NULL)")
    await db.execute("CREATE INDEX IF NOT EXISTS idx_uploads_user ON uploads(user_id, id DESC)")


async def _migration_003_memories(db: aiosqlite.Connection) -> None:
    """长期记忆：按用户保存可开关的跨对话事实与偏好。"""
    await db.execute(
        "CREATE TABLE IF NOT EXISTS memories ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,"
        "kind TEXT NOT NULL DEFAULT 'fact',content TEXT NOT NULL,content_norm TEXT NOT NULL,"
        "source TEXT NOT NULL DEFAULT 'auto',conversation_id INTEGER,"
        "weight REAL NOT NULL DEFAULT 1.0,active INTEGER NOT NULL DEFAULT 1,"
        "hits INTEGER NOT NULL DEFAULT 0,created_at REAL NOT NULL,updated_at REAL NOT NULL,"
        "last_used_at REAL,UNIQUE(user_id, content_norm))")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_memories_user "
        "ON memories(user_id, active, updated_at DESC)")


async def _migration_004_personal_scope(db: aiosqlite.Connection) -> None:
    """个人知识库与用户级长期记忆开关。

    kb_docs 旧数据统一归入 global，避免升级后公共库突然消失；
    users.memory_enabled 默认 0，长期记忆仍然默认关闭。
    """
    await _add_column(db, "kb_docs", "scope", "scope TEXT NOT NULL DEFAULT 'global'")
    await _add_column(db, "users", "memory_enabled",
                      "memory_enabled INTEGER NOT NULL DEFAULT 0")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_kb_docs_scope ON kb_docs(scope,user_id,id DESC)")


async def _migration_005_kb_preferences(db: aiosqlite.Connection) -> None:
    """知识库开关默认关闭，并把公共/个人来源拆成用户可多选的两项。"""
    await _add_column(db, "users", "kb_personal_enabled",
                      "kb_personal_enabled INTEGER NOT NULL DEFAULT 0")
    await _add_column(db, "users", "kb_use_public",
                      "kb_use_public INTEGER NOT NULL DEFAULT 0")
    await _add_column(db, "users", "kb_use_personal",
                      "kb_use_personal INTEGER NOT NULL DEFAULT 1")


async def _migration_006_library(db: aiosqlite.Connection) -> None:
    """独立资料库：复用文档存储，用 module 区分知识库/资料库。"""
    await _add_column(db, "kb_docs", "module", "module TEXT NOT NULL DEFAULT 'kb'")
    await _add_column(db, "kb_docs", "uses", "uses INTEGER NOT NULL DEFAULT 0")
    await _add_column(db, "kb_docs", "last_used_at", "last_used_at REAL")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_kb_docs_module ON kb_docs(module,scope,id DESC)")
    await _add_column(db, "users", "library_personal_enabled",
                      "library_personal_enabled INTEGER NOT NULL DEFAULT 0")
    await _add_column(db, "users", "library_use_global",
                      "library_use_global INTEGER NOT NULL DEFAULT 0")
    await _add_column(db, "users", "library_use_personal",
                      "library_use_personal INTEGER NOT NULL DEFAULT 1")


async def _migration_007_library_folders_tags(db: aiosqlite.Connection) -> None:
    """资料库分类：文件夹和标签，知识库文档保持空值。"""
    await _add_column(db, "kb_docs", "folder", "folder TEXT NOT NULL DEFAULT ''")
    await _add_column(db, "kb_docs", "tags", "tags TEXT NOT NULL DEFAULT ''")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_kb_docs_folder "
        "ON kb_docs(module,scope,folder,id DESC)")


async def _migration_008_cluster(db: aiosqlite.Connection) -> None:
    """多机算力池：节点、统一模型池和成员关系。"""
    await db.execute(
        "CREATE TABLE IF NOT EXISTS cluster_nodes ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT NOT NULL UNIQUE,"
        "base_url TEXT NOT NULL,api_key TEXT NOT NULL DEFAULT '',"
        "weight INTEGER NOT NULL DEFAULT 1,max_concurrency INTEGER NOT NULL DEFAULT 4,"
        "enabled INTEGER NOT NULL DEFAULT 1,status TEXT NOT NULL DEFAULT 'unknown',"
        "models TEXT NOT NULL DEFAULT '[]',latency_ms INTEGER NOT NULL DEFAULT 0,"
        "last_error TEXT NOT NULL DEFAULT '',last_check_at REAL,last_ok_at REAL,"
        "note TEXT NOT NULL DEFAULT '',created_at REAL NOT NULL)")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_cluster_nodes_enabled ON cluster_nodes(enabled, status)")
    await db.execute(
        "CREATE TABLE IF NOT EXISTS cluster_pools ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT NOT NULL UNIQUE,"
        "strategy TEXT NOT NULL DEFAULT 'weighted_least',timeout REAL NOT NULL DEFAULT 30,"
        "retries INTEGER NOT NULL DEFAULT 1,enabled INTEGER NOT NULL DEFAULT 1,"
        "note TEXT NOT NULL DEFAULT '',created_at REAL NOT NULL)")
    await db.execute(
        "CREATE TABLE IF NOT EXISTS cluster_members ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "pool_id INTEGER NOT NULL REFERENCES cluster_pools(id) ON DELETE CASCADE,"
        "node_id INTEGER NOT NULL REFERENCES cluster_nodes(id) ON DELETE CASCADE,"
        "remote_model TEXT NOT NULL,weight INTEGER NOT NULL DEFAULT 1,"
        "enabled INTEGER NOT NULL DEFAULT 1,UNIQUE(pool_id, node_id))")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_cluster_members_pool "
        "ON cluster_members(pool_id, enabled)")


async def _migration_009_custom_skills(db: aiosqlite.Connection) -> None:
    """管理员自定义对话技能：名称、说明、提示词和启停。"""
    await db.execute(
        "CREATE TABLE IF NOT EXISTS custom_skills ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "name TEXT NOT NULL UNIQUE,"
        "hint TEXT NOT NULL DEFAULT '',"
        "icon TEXT NOT NULL DEFAULT 'spark',"
        "prompt TEXT NOT NULL,"
        "enabled INTEGER NOT NULL DEFAULT 1,"
        "sort INTEGER NOT NULL DEFAULT 0,"
        "created_at REAL NOT NULL,"
        "updated_at REAL NOT NULL)")


async def _migration_010_org_quota(db: aiosqlite.Connection) -> None:
    """用户组、管理员角色与每用户 Token 配额。"""
    await db.execute(
        "CREATE TABLE IF NOT EXISTS user_groups ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT NOT NULL UNIQUE,"
        "description TEXT NOT NULL DEFAULT '',created_at REAL NOT NULL)")
    await db.execute(
        "CREATE TABLE IF NOT EXISTS admin_roles ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,name TEXT NOT NULL UNIQUE,"
        "permissions TEXT NOT NULL DEFAULT '[]',is_super INTEGER NOT NULL DEFAULT 0,"
        "created_at REAL NOT NULL)")
    await _add_column(db, "users", "group_id", "group_id INTEGER")
    await _add_column(db, "users", "admin_role_id", "admin_role_id INTEGER")
    await _add_column(db, "users", "daily_token_limit", "daily_token_limit INTEGER NOT NULL DEFAULT 0")
    await _add_column(db, "users", "monthly_token_limit", "monthly_token_limit INTEGER NOT NULL DEFAULT 0")


async def _migration_011_group_tree(db: aiosqlite.Connection) -> None:
    """用户组升级为部门树：上级部门、负责人和排序。"""
    await _add_column(db, "user_groups", "parent_id", "parent_id INTEGER")
    await _add_column(db, "user_groups", "leader_id", "leader_id INTEGER")
    await _add_column(db, "user_groups", "sort", "sort INTEGER NOT NULL DEFAULT 0")


async def _migration_012_content_safety(db: aiosqlite.Connection) -> None:
    """内容安全：敏感词库与命中记录。"""
    await db.execute(
        "CREATE TABLE IF NOT EXISTS sensitive_words ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "word TEXT NOT NULL UNIQUE,"
        "category TEXT NOT NULL DEFAULT '',"
        "enabled INTEGER NOT NULL DEFAULT 1,"
        "note TEXT NOT NULL DEFAULT '',"
        "created_at REAL NOT NULL)")
    await db.execute(
        "CREATE TABLE IF NOT EXISTS moderation_hits ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "user_id INTEGER,"
        "username TEXT NOT NULL DEFAULT '',"
        "direction TEXT NOT NULL DEFAULT 'input',"
        "action TEXT NOT NULL DEFAULT 'warn',"
        "words TEXT NOT NULL DEFAULT '[]',"
        "snippet TEXT NOT NULL DEFAULT '',"
        "model TEXT NOT NULL DEFAULT '',"
        "conversation_id INTEGER,"
        "created_at REAL NOT NULL)")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_moderation_hits_time ON moderation_hits(created_at DESC)")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_moderation_hits_user ON moderation_hits(user_id, created_at DESC)")


async def _migration_013_collaboration(db: aiosqlite.Connection) -> None:
    """协作套件：智能体、小队、公告、服务台和对话分享。"""
    await db.execute(
        "CREATE TABLE IF NOT EXISTS agents ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "name TEXT NOT NULL UNIQUE,"
        "description TEXT NOT NULL DEFAULT '',"
        "avatar TEXT NOT NULL DEFAULT '🤖',"
        "system_prompt TEXT NOT NULL DEFAULT '',"
        "model TEXT NOT NULL DEFAULT '',"
        "visibility TEXT NOT NULL DEFAULT 'public',"
        "owner_id INTEGER,"
        "enabled INTEGER NOT NULL DEFAULT 1,"
        "sort INTEGER NOT NULL DEFAULT 0,"
        "created_at REAL NOT NULL,"
        "updated_at REAL NOT NULL)")
    await _add_column(db, "conversations", "agent_id", "agent_id INTEGER")
    await db.execute(
        "CREATE TABLE IF NOT EXISTS squads ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "name TEXT NOT NULL UNIQUE,"
        "description TEXT NOT NULL DEFAULT '',"
        "owner_id INTEGER NOT NULL,"
        "created_at REAL NOT NULL,"
        "updated_at REAL NOT NULL)")
    await db.execute(
        "CREATE TABLE IF NOT EXISTS squad_members ("
        "squad_id INTEGER NOT NULL REFERENCES squads(id) ON DELETE CASCADE,"
        "user_id INTEGER NOT NULL,"
        "role TEXT NOT NULL DEFAULT 'member',"
        "joined_at REAL NOT NULL,"
        "PRIMARY KEY(squad_id,user_id))")
    await db.execute(
        "CREATE TABLE IF NOT EXISTS squad_agents ("
        "squad_id INTEGER NOT NULL REFERENCES squads(id) ON DELETE CASCADE,"
        "agent_id INTEGER NOT NULL REFERENCES agents(id) ON DELETE CASCADE,"
        "added_at REAL NOT NULL,"
        "PRIMARY KEY(squad_id,agent_id))")
    await db.execute(
        "CREATE TABLE IF NOT EXISTS squad_conversations ("
        "squad_id INTEGER NOT NULL REFERENCES squads(id) ON DELETE CASCADE,"
        "conversation_id INTEGER NOT NULL,"
        "shared_by INTEGER NOT NULL,"
        "created_at REAL NOT NULL,"
        "PRIMARY KEY(squad_id,conversation_id))")
    await db.execute(
        "CREATE TABLE IF NOT EXISTS announcements ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "title TEXT NOT NULL,"
        "content TEXT NOT NULL,"
        "level TEXT NOT NULL DEFAULT 'info',"
        "pinned INTEGER NOT NULL DEFAULT 0,"
        "enabled INTEGER NOT NULL DEFAULT 1,"
        "created_by INTEGER,"
        "created_at REAL NOT NULL,"
        "updated_at REAL NOT NULL)")
    await db.execute(
        "CREATE TABLE IF NOT EXISTS tickets ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "user_id INTEGER NOT NULL,"
        "username TEXT NOT NULL DEFAULT '',"
        "title TEXT NOT NULL,"
        "content TEXT NOT NULL,"
        "category TEXT NOT NULL DEFAULT 'other',"
        "priority TEXT NOT NULL DEFAULT 'normal',"
        "status TEXT NOT NULL DEFAULT 'open',"
        "assignee_id INTEGER,"
        "assignee_name TEXT NOT NULL DEFAULT '',"
        "created_at REAL NOT NULL,"
        "updated_at REAL NOT NULL,"
        "last_reply_at REAL)")
    await db.execute(
        "CREATE TABLE IF NOT EXISTS ticket_messages ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "ticket_id INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,"
        "user_id INTEGER,"
        "username TEXT NOT NULL DEFAULT '',"
        "role TEXT NOT NULL DEFAULT 'user',"
        "content TEXT NOT NULL,"
        "created_at REAL NOT NULL)")
    await db.execute(
        "CREATE TABLE IF NOT EXISTS conversation_shares ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "conversation_id INTEGER NOT NULL,"
        "owner_id INTEGER NOT NULL,"
        "owner_name TEXT NOT NULL DEFAULT '',"
        "title TEXT NOT NULL DEFAULT '',"
        "token TEXT NOT NULL UNIQUE,"
        "visibility TEXT NOT NULL DEFAULT 'public',"
        "squad_id INTEGER,"
        "snapshot TEXT NOT NULL DEFAULT '[]',"
        "expires_at REAL,"
        "view_count INTEGER NOT NULL DEFAULT 0,"
        "enabled INTEGER NOT NULL DEFAULT 1,"
        "created_at REAL NOT NULL)")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_agents_enabled ON agents(enabled, sort)")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_squad_members_user ON squad_members(user_id)")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_tickets_status ON tickets(status, updated_at DESC)")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_ticket_messages_ticket ON ticket_messages(ticket_id, id)")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_shares_owner ON conversation_shares(owner_id, created_at DESC)")


async def _migration_014_generated_files(db: aiosqlite.Connection) -> None:
    await db.execute(
        "CREATE TABLE IF NOT EXISTS generated_files("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "user_id INTEGER NOT NULL,"
        "conversation_id INTEGER,"
        "message_id INTEGER,"
        "name TEXT NOT NULL,"
        "stored_name TEXT NOT NULL,"
        "mime TEXT NOT NULL DEFAULT '',"
        "size INTEGER NOT NULL DEFAULT 0,"
        "kind TEXT NOT NULL DEFAULT '',"
        "created_at REAL NOT NULL)")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_generated_files_user "
        "ON generated_files(user_id, created_at DESC)")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_generated_files_conv "
        "ON generated_files(conversation_id, created_at DESC)")


async def _migration_015_workbench_tasks(db: aiosqlite.Connection) -> None:
    await db.execute(
        "CREATE TABLE IF NOT EXISTS scheduled_tasks("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "user_id INTEGER NOT NULL,"
        "title TEXT NOT NULL,"
        "prompt TEXT NOT NULL,"
        "frequency TEXT NOT NULL DEFAULT 'once',"   # once | daily | weekly | monthly
        "run_at REAL,"
        "time_of_day TEXT NOT NULL DEFAULT '09:00',"
        "weekdays TEXT NOT NULL DEFAULT '',"        # 1=周一 ... 7=周日，逗号分隔
        "day_of_month INTEGER NOT NULL DEFAULT 1,"
        "model TEXT,"
        "agent_id INTEGER,"
        "output_format TEXT,"
        "enabled INTEGER NOT NULL DEFAULT 1,"
        "next_run_at REAL,"
        "last_run_at REAL,"
        "last_status TEXT,"
        "last_result TEXT,"
        "last_conversation_id INTEGER,"
        "created_at REAL NOT NULL,"
        "updated_at REAL NOT NULL)")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_scheduled_tasks_user "
        "ON scheduled_tasks(user_id, created_at DESC)")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_scheduled_tasks_due "
        "ON scheduled_tasks(enabled, next_run_at)")
    await db.execute(
        "CREATE TABLE IF NOT EXISTS task_runs("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "task_id INTEGER NOT NULL,"
        "user_id INTEGER NOT NULL,"
        "trigger TEXT NOT NULL DEFAULT 'schedule',"
        "status TEXT NOT NULL DEFAULT 'running',"
        "started_at REAL NOT NULL,"
        "finished_at REAL,"
        "conversation_id INTEGER,"
        "summary TEXT,"
        "error TEXT)")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_task_runs_task ON task_runs(task_id, id DESC)")


async def _migration_016_task_web(db: aiosqlite.Connection) -> None:
    """定时任务可选联网检索。"""
    await db.execute("ALTER TABLE scheduled_tasks ADD COLUMN web_enabled INTEGER NOT NULL DEFAULT 0")


async def _migration_017_workbench_templates(db: aiosqlite.Connection) -> None:
    """自定义工作台与工作台分享快照。"""
    await db.execute(
        "CREATE TABLE IF NOT EXISTS workbench_templates("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "user_id INTEGER NOT NULL,"
        "name TEXT NOT NULL,"
        "icon TEXT NOT NULL DEFAULT '🧩',"
        "description TEXT NOT NULL DEFAULT '',"
        "quick_json TEXT NOT NULL DEFAULT '[]',"
        "created_at REAL NOT NULL,"
        "updated_at REAL NOT NULL)")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_workbench_templates_user "
        "ON workbench_templates(user_id, updated_at DESC)")
    await db.execute(
        "CREATE TABLE IF NOT EXISTS workbench_shares("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "owner_id INTEGER NOT NULL,"
        "owner_name TEXT NOT NULL DEFAULT '',"
        "title TEXT NOT NULL,"
        "icon TEXT NOT NULL DEFAULT '🧩',"
        "description TEXT NOT NULL DEFAULT '',"
        "quick_json TEXT NOT NULL DEFAULT '[]',"
        "token TEXT NOT NULL UNIQUE,"
        "expires_at REAL,"
        "view_count INTEGER NOT NULL DEFAULT 0,"
        "enabled INTEGER NOT NULL DEFAULT 1,"
        "created_at REAL NOT NULL)")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_workbench_shares_owner "
        "ON workbench_shares(owner_id, created_at DESC)")


async def _migration_018_workbench_capabilities(db: aiosqlite.Connection) -> None:
    """工作台可携带默认技能与插件；分享快照同步保存。"""
    await db.execute(
        "ALTER TABLE workbench_templates ADD COLUMN skill_id TEXT NOT NULL DEFAULT ''")
    await db.execute(
        "ALTER TABLE workbench_templates ADD COLUMN plugins_json TEXT NOT NULL DEFAULT '[]'")
    await db.execute(
        "ALTER TABLE workbench_shares ADD COLUMN skill_id TEXT NOT NULL DEFAULT ''")
    await db.execute(
        "ALTER TABLE workbench_shares ADD COLUMN plugins_json TEXT NOT NULL DEFAULT '[]'")


async def _migration_019_workbench_multi_skills(db: aiosqlite.Connection) -> None:
    """工作台可携带多个技能；当前使用的工作台按用户独立保存。"""
    await db.execute(
        "ALTER TABLE workbench_templates ADD COLUMN skills_json TEXT NOT NULL DEFAULT '[]'")
    await db.execute(
        "ALTER TABLE workbench_shares ADD COLUMN skills_json TEXT NOT NULL DEFAULT '[]'")
    await db.execute(
        "CREATE TABLE IF NOT EXISTS workbench_active("
        "user_id INTEGER PRIMARY KEY,"
        "template_key TEXT NOT NULL DEFAULT '',"
        "updated_at REAL NOT NULL)")


async def _migration_021_generated_file_expiry(db: aiosqlite.Connection) -> None:
    """生成文档保留策略：记录到期时间与物理文件清理时间，供自动删除和提醒。"""
    await db.execute(
        "ALTER TABLE generated_files ADD COLUMN expires_at REAL NOT NULL DEFAULT 0")
    await db.execute(
        "ALTER TABLE generated_files ADD COLUMN deleted_at REAL NOT NULL DEFAULT 0")
    # 旧文件没有到期时间，按默认 30 天回填；为避免升级时立刻删除历史文件，
    # 至少给旧文件从升级时刻起 30 天的过渡期。
    now = time.time()
    grace = now + 30 * 86400
    await db.execute(
        "UPDATE generated_files SET expires_at="
        "CASE WHEN created_at+? > ? THEN created_at+? ELSE ? END "
        "WHERE expires_at=0",
        (30 * 86400, grace, 30 * 86400, grace))
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_generated_files_expiry "
        "ON generated_files(deleted_at, expires_at)")


async def _migration_020_upload_parse_state(db: aiosqlite.Connection) -> None:
    """附件解析状态：记录解析时间、耗时和失败原因，供控制台重新解析。"""
    await db.execute(
        "ALTER TABLE uploads ADD COLUMN parsed_at REAL NOT NULL DEFAULT 0")
    await db.execute(
        "ALTER TABLE uploads ADD COLUMN parse_ms INTEGER NOT NULL DEFAULT 0")
    await db.execute(
        "ALTER TABLE uploads ADD COLUMN parse_error TEXT NOT NULL DEFAULT ''")


async def _migration_022_prompt_center(db: aiosqlite.Connection) -> None:
    """提示词中心：给已有模板表补管理元数据，并记录默认内容和修订信息。"""
    for column, ddl in (
        ("name", "name TEXT NOT NULL DEFAULT ''"),
        ("description", "description TEXT NOT NULL DEFAULT ''"),
        ("kind", "kind TEXT NOT NULL DEFAULT 'core'"),
        ("source", "source TEXT NOT NULL DEFAULT 'builtin'"),
        ("enabled", "enabled INTEGER NOT NULL DEFAULT 1"),
        ("sort", "sort INTEGER NOT NULL DEFAULT 0"),
        ("default_content", "default_content TEXT NOT NULL DEFAULT ''"),
        ("meta_json", "meta_json TEXT NOT NULL DEFAULT '{}'"),
        ("updated_at", "updated_at REAL NOT NULL DEFAULT 0"),
        ("updated_by", "updated_by TEXT NOT NULL DEFAULT ''"),
    ):
        await _add_column(db, "prompt_templates", column, ddl)
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_prompt_templates_kind "
        "ON prompt_templates(kind, sort, id)")


async def _migration_023_front_features(db: aiosqlite.Connection) -> None:
    """前台功能开关与自定义图标库。"""
    await db.execute(
        "CREATE TABLE IF NOT EXISTS front_features("
        "key TEXT PRIMARY KEY,"
        "enabled INTEGER NOT NULL DEFAULT 1,"
        "icon_key TEXT NOT NULL DEFAULT '',"
        "icon_tone TEXT NOT NULL DEFAULT 'blue',"
        "icon_id INTEGER NOT NULL DEFAULT 0,"
        "updated_at REAL NOT NULL DEFAULT 0,"
        "updated_by TEXT NOT NULL DEFAULT '')")
    await db.execute(
        "CREATE TABLE IF NOT EXISTS front_icons("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "name TEXT NOT NULL,"
        "mime TEXT NOT NULL,"
        "data TEXT NOT NULL,"
        "created_at REAL NOT NULL,"
        "created_by TEXT NOT NULL DEFAULT '')")


async def _migration_024_task_agent(db: aiosqlite.Connection) -> None:
    """任务 Agent：任务档案、执行轨迹、自检结论与重试次数。"""
    await _add_column(db, "scheduled_tasks", "memory", "memory TEXT NOT NULL DEFAULT ''")
    await _add_column(db, "scheduled_tasks", "goal", "goal TEXT NOT NULL DEFAULT ''")
    await _add_column(db, "scheduled_tasks", "last_verdict",
                      "last_verdict TEXT NOT NULL DEFAULT ''")
    await _add_column(db, "task_runs", "steps", "steps TEXT NOT NULL DEFAULT ''")
    await _add_column(db, "task_runs", "verdict", "verdict TEXT NOT NULL DEFAULT ''")
    await _add_column(db, "task_runs", "attempts", "attempts INTEGER NOT NULL DEFAULT 0")


async def _migration_025_task_p2(db: aiosqlite.Connection) -> None:
    """任务 Agent P2：触发方式（定时/事件/条件）、条件判断与结果投递。"""
    for column, ddl in (
        ("trigger_mode", "trigger_mode TEXT NOT NULL DEFAULT 'schedule'"),
        ("event_key", "event_key TEXT NOT NULL DEFAULT ''"),
        ("event_filter", "event_filter TEXT NOT NULL DEFAULT ''"),
        ("condition", "condition TEXT NOT NULL DEFAULT ''"),
        ("notify_channel", "notify_channel TEXT NOT NULL DEFAULT ''"),
        ("notify_url", "notify_url TEXT NOT NULL DEFAULT ''"),
        ("notify_format", "notify_format TEXT NOT NULL DEFAULT 'json'"),
        ("notify_on", "notify_on TEXT NOT NULL DEFAULT 'ok'"),
    ):
        await _add_column(db, "scheduled_tasks", column, ddl)
    await _add_column(db, "task_runs", "event", "event TEXT NOT NULL DEFAULT ''")
    await _add_column(db, "task_runs", "notified", "notified INTEGER NOT NULL DEFAULT 0")


async def _migration_026_hybrid_assist(db: aiosqlite.Connection) -> None:
    """云端补强：任务路由记录与云端调用审计。"""
    await _add_column(db, "task_runs", "route", "route TEXT NOT NULL DEFAULT ''")
    await _add_column(db, "task_runs", "route_reason", "route_reason TEXT NOT NULL DEFAULT ''")
    await db.execute(
        "CREATE TABLE IF NOT EXISTS assist_logs("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "user_id INTEGER NOT NULL DEFAULT 0,"
        "conversation_id INTEGER,"
        "task_id INTEGER,"
        "provider TEXT NOT NULL DEFAULT '',"
        "model TEXT NOT NULL DEFAULT '',"
        "reason TEXT NOT NULL DEFAULT '',"
        "prompt_chars INTEGER NOT NULL DEFAULT 0,"
        "tokens_in INTEGER NOT NULL DEFAULT 0,"
        "tokens_out INTEGER NOT NULL DEFAULT 0,"
        "latency_ms INTEGER NOT NULL DEFAULT 0,"
        "status TEXT NOT NULL DEFAULT 'ok',"
        "error TEXT NOT NULL DEFAULT '',"
        "created_at REAL NOT NULL DEFAULT 0)"
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_assist_user_date ON assist_logs(user_id, created_at DESC)")
    await db.commit()


async def _migration_027_model_presets(db: aiosqlite.Connection) -> None:
    """预设助手：控制台可编辑，只加提示词/知识库，不换模型。"""
    from .services import presets as preset_defs  # 延迟导入，避免建表时循环依赖
    await db.execute(
        "CREATE TABLE IF NOT EXISTS model_presets("
        "slug TEXT PRIMARY KEY,"
        "name TEXT NOT NULL,"
        "note TEXT NOT NULL DEFAULT '',"
        "prompt TEXT NOT NULL DEFAULT '',"
        "use_kb INTEGER NOT NULL DEFAULT 0,"
        "min_b REAL NOT NULL DEFAULT 0,"
        "sort INTEGER NOT NULL DEFAULT 0,"
        "enabled INTEGER NOT NULL DEFAULT 1,"
        "builtin INTEGER NOT NULL DEFAULT 1,"
        "updated_at REAL NOT NULL DEFAULT 0)"
    )
    for row in preset_defs.builtin_rows():
        await db.execute(
            "INSERT OR IGNORE INTO model_presets(slug,name,note,prompt,use_kb,min_b,sort,enabled,builtin,updated_at) "
            "VALUES(?,?,?,?,?,?,?,1,1,?)",
            (row["slug"], row["name"], row["note"], row["prompt"],
             int(row.get("use_kb") or 0), float(row.get("min_b") or 0),
             int(row.get("sort") or 0), time.time()),
        )
    await db.commit()


async def _migration_028_custom_tools(db: aiosqlite.Connection) -> None:
    """自定义 HTTP 工具：后台登记接口，通用助手按需调用。"""
    from .services import custom_tools as tool_defs  # 延迟导入，避免建表时循环依赖
    await db.execute(
        "CREATE TABLE IF NOT EXISTS custom_tools("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "name TEXT NOT NULL UNIQUE,"
        "title TEXT NOT NULL DEFAULT '',"
        "description TEXT NOT NULL DEFAULT '',"
        "method TEXT NOT NULL DEFAULT 'POST',"
        "url TEXT NOT NULL,"
        "headers TEXT NOT NULL DEFAULT '{}',"
        "params_schema TEXT NOT NULL DEFAULT '{\"type\":\"object\",\"properties\":{}}',"
        "body_template TEXT NOT NULL DEFAULT '',"
        "timeout REAL NOT NULL DEFAULT 20,"
        "allow_hosts TEXT NOT NULL DEFAULT '',"
        "enabled INTEGER NOT NULL DEFAULT 0,"
        "builtin INTEGER NOT NULL DEFAULT 0,"
        "sort INTEGER NOT NULL DEFAULT 0,"
        "created_at REAL NOT NULL DEFAULT 0,"
        "updated_at REAL NOT NULL DEFAULT 0)"
    )
    for row in tool_defs.builtin_rows():
        await db.execute(
            "INSERT OR IGNORE INTO custom_tools(name,title,description,method,url,headers,"
            "params_schema,body_template,timeout,allow_hosts,enabled,builtin,sort,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,0,1,?,?,?)",
            (row["name"], row["title"], row["description"], row["method"], row["url"],
             row["headers"], row["params_schema"], row["body_template"], float(row["timeout"]),
             row["allow_hosts"], int(row["sort"]), time.time(), time.time()),
        )
    await db.commit()


async def _migration_029_message_feedback(db: aiosqlite.Connection) -> None:
    """消息反馈：👍/👎 落库，供后续评测与提示词迭代。"""
    await db.execute(
        "CREATE TABLE IF NOT EXISTS message_feedback("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "message_id INTEGER NOT NULL,"
        "user_id INTEGER NOT NULL,"
        "score INTEGER NOT NULL DEFAULT 0,"
        "comment TEXT NOT NULL DEFAULT '',"
        "created_at REAL NOT NULL DEFAULT 0,"
        "updated_at REAL NOT NULL DEFAULT 0,"
        "UNIQUE(message_id,user_id))"
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_feedback_message ON message_feedback(message_id)")
    await db.commit()


async def _migration_030_tool_roles(db: aiosqlite.Connection) -> None:
    """自定义工具按角色可见：roles 为空=所有账号，否则逗号分隔 admin / user。"""
    cur = await db.execute("PRAGMA table_info(custom_tools)")
    cols = {str(r["name"]) for r in await cur.fetchall()}
    if "roles" not in cols:
        await db.execute("ALTER TABLE custom_tools ADD COLUMN roles TEXT NOT NULL DEFAULT ''")
    await db.commit()


async def _migration_031_mcp_servers(db: aiosqlite.Connection) -> None:
    """MCP 服务器：stdio 起子进程，http 走 JSON-RPC/SSE；roles 与工具同一套规则。"""
    await db.execute("""
        CREATE TABLE IF NOT EXISTS mcp_servers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            transport TEXT NOT NULL DEFAULT 'stdio',
            command TEXT NOT NULL DEFAULT '',
            args TEXT NOT NULL DEFAULT '[]',
            url TEXT NOT NULL DEFAULT '',
            headers TEXT NOT NULL DEFAULT '{}',
            timeout INTEGER NOT NULL DEFAULT 30,
            roles TEXT NOT NULL DEFAULT '',
            enabled INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
    """)
    await db.commit()


async def _migration_032_audit_trace(db: aiosqlite.Connection) -> None:
    """审计日志挂 trace_id，和 requests/spans 串成一条链路。"""
    await _add_column(db, "audit_logs", "trace_id", "trace_id TEXT NOT NULL DEFAULT ''")
    await db.commit()


async def _migration_033_cluster_cooldown(db: aiosqlite.Connection) -> None:
    """算力池节点冷却：连续失败/卡死后暂时摘除，别让下一次请求又卡满 180 秒。"""
    await _add_column(db, "cluster_nodes", "fail_count", "fail_count INTEGER NOT NULL DEFAULT 0")
    await _add_column(db, "cluster_nodes", "cooldown_until",
                      "cooldown_until REAL NOT NULL DEFAULT 0")
    await db.commit()


async def _migration_034_media_layer(db: aiosqlite.Connection) -> None:
    """统一媒体生成层：工具产出类型 + 素材库。

    output_media 决定前端用哪个卡片渲染（image/video/audio/file/any），
    media_assets 存生成过的媒体，供「素材库」按类型筛选、打标签、复用为参考图。
    """
    cur = await db.execute("PRAGMA table_info(custom_tools)")
    cols = {str(r["name"]) for r in await cur.fetchall()}
    if "output_media" not in cols:
        await db.execute("ALTER TABLE custom_tools ADD COLUMN output_media TEXT NOT NULL DEFAULT 'text'")
    await db.execute(
        "CREATE TABLE IF NOT EXISTS media_assets("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "user_id INTEGER NOT NULL,"
        "conversation_id INTEGER NOT NULL DEFAULT 0,"
        "kind TEXT NOT NULL DEFAULT 'image',"
        "name TEXT NOT NULL DEFAULT '',"
        "stored_name TEXT NOT NULL DEFAULT '',"
        "url TEXT NOT NULL DEFAULT '',"
        "mime TEXT NOT NULL DEFAULT '',"
        "size INTEGER NOT NULL DEFAULT 0,"
        "duration REAL NOT NULL DEFAULT 0,"
        "prompt TEXT NOT NULL DEFAULT '',"
        "model TEXT NOT NULL DEFAULT '',"
        "provider TEXT NOT NULL DEFAULT '',"
        "session_id TEXT NOT NULL DEFAULT '',"
        "tags TEXT NOT NULL DEFAULT '',"
        "starred INTEGER NOT NULL DEFAULT 0,"
        "created_at REAL NOT NULL DEFAULT 0)"
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_media_assets_user ON media_assets(user_id, created_at DESC)")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_media_assets_kind ON media_assets(kind, created_at DESC)")
    await db.commit()


async def _migration_035_cluster_agent(db: aiosqlite.Connection) -> None:
    """节点代理：短时配对码加入、心跳上报遥测、维护态。

    - pair_state: manual（手工填地址）/ pending（等批准）/ active（代理已接管）
    - token_hash: 代理心跳用的令牌，只存 sha256，明文只在批准时返回一次
    - telemetry: 最近一次心跳里的 CPU/内存/GPU 快照（JSON）
    - maintenance: 1 时调度直接跳过，界面显示「维护中」
    """
    await _add_column(db, "cluster_nodes", "pair_state",
                      "pair_state TEXT NOT NULL DEFAULT 'manual'")
    await _add_column(db, "cluster_nodes", "token_hash",
                      "token_hash TEXT NOT NULL DEFAULT ''")
    await _add_column(db, "cluster_nodes", "token_sealed",
                      "token_sealed TEXT NOT NULL DEFAULT ''")
    await _add_column(db, "cluster_nodes", "claim_hash",
                      "claim_hash TEXT NOT NULL DEFAULT ''")
    await _add_column(db, "cluster_nodes", "agent_version",
                      "agent_version TEXT NOT NULL DEFAULT ''")
    await _add_column(db, "cluster_nodes", "telemetry",
                      "telemetry TEXT NOT NULL DEFAULT '{}'")
    await _add_column(db, "cluster_nodes", "last_seen_at",
                      "last_seen_at REAL NOT NULL DEFAULT 0")
    await _add_column(db, "cluster_nodes", "maintenance",
                      "maintenance INTEGER NOT NULL DEFAULT 0")
    await db.commit()


async def _migration_036_cluster_mtls(db: aiosqlite.Connection) -> None:
    """节点 mTLS：每节点独立客户端证书、吊销与轮换状态。"""
    for column, ddl in (
        ("pair_tls", "pair_tls INTEGER NOT NULL DEFAULT 0"),
        ("cert_cn", "cert_cn TEXT NOT NULL DEFAULT ''"),
        ("cert_serial", "cert_serial TEXT NOT NULL DEFAULT ''"),
        ("cert_fingerprint", "cert_fingerprint TEXT NOT NULL DEFAULT ''"),
        ("cert_issued_at", "cert_issued_at REAL NOT NULL DEFAULT 0"),
        ("cert_expires_at", "cert_expires_at REAL NOT NULL DEFAULT 0"),
        ("cert_revoked_at", "cert_revoked_at REAL NOT NULL DEFAULT 0"),
        ("cert_pem", "cert_pem TEXT NOT NULL DEFAULT ''"),
        ("cert_key_sealed", "cert_key_sealed TEXT NOT NULL DEFAULT ''"),
    ):
        await _add_column(db, "cluster_nodes", column, ddl)
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_cluster_nodes_cert_fp ON cluster_nodes(cert_fingerprint)")
    await db.commit()


async def _migration_037_model_file_path(db: aiosqlite.Connection) -> None:
    """导入的模型存在原盘上：记绝对路径，不往模型目录搬文件。"""
    await _add_column(db, "models", "file_path", "file_path TEXT DEFAULT ''")
    await db.commit()


async def _migration_038_model_source_kind(db: aiosqlite.Connection) -> None:
    """旧库补 source_kind：0.20.5.0 起在线下载与导入都按来源区分，缺列会插不进去。"""
    await _add_column(db, "models", "source_kind", "source_kind TEXT DEFAULT 'modelscope'")
    await db.commit()


async def _migration_039_agent_skills(db: aiosqlite.Connection) -> None:
    """P15：Agent Skill 导入表。权限清单只做声明+审批记录，脚本一律不执行。"""
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_skills (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            slug TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            description TEXT DEFAULT '',
            version TEXT DEFAULT '',
            license TEXT DEFAULT '',
            source_kind TEXT DEFAULT 'dir',
            source_path TEXT DEFAULT '',
            body TEXT DEFAULT '',
            frontmatter_json TEXT DEFAULT '{}',
            permissions_json TEXT DEFAULT '{}',
            granted_json TEXT DEFAULT '[]',
            files_json TEXT DEFAULT '[]',
            scripts_json TEXT DEFAULT '[]',
            path TEXT DEFAULT '',
            status TEXT DEFAULT 'pending',
            enabled INTEGER DEFAULT 0,
            note TEXT DEFAULT '',
            created_at REAL DEFAULT 0,
            updated_at REAL DEFAULT 0,
            checked_at REAL DEFAULT 0
        )
        """
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_agent_skills_status ON agent_skills(status)")
    await db.commit()


async def _migration_040_agent_templates(db: aiosqlite.Connection) -> None:
    """Agent 模板：清单入库，批准后落成一条 agents 记录（绑定模型/技能/工具）。"""
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_templates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            slug TEXT UNIQUE NOT NULL,
            name TEXT NOT NULL,
            description TEXT DEFAULT '',
            avatar TEXT DEFAULT '',
            model TEXT DEFAULT '',
            version TEXT DEFAULT '',
            license TEXT DEFAULT '',
            author TEXT DEFAULT '',
            manifest_json TEXT DEFAULT '{}',
            warnings_json TEXT DEFAULT '[]',
            source_path TEXT DEFAULT '',
            path TEXT DEFAULT '',
            status TEXT DEFAULT 'pending',
            agent_id INTEGER,
            note TEXT DEFAULT '',
            created_at REAL DEFAULT 0,
            updated_at REAL DEFAULT 0
        )
        """
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_agent_templates_status ON agent_templates(status)")
    await _add_column(db, "agents", "template_slug", "template_slug TEXT DEFAULT ''")
    await _add_column(db, "agents", "tools_json", "tools_json TEXT DEFAULT '{}'")
    await db.commit()


async def _migration_041_marketplace(db: aiosqlite.Connection) -> None:
    """扩展市场：自定义 Registry 列表 + 安装记录（记来源 ref/sha256，便于复现与更新检测）。"""
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS market_registries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'json',
            url TEXT NOT NULL,
            enabled INTEGER DEFAULT 1,
            sort INTEGER DEFAULT 0,
            last_fetched REAL DEFAULT 0,
            last_error TEXT DEFAULT '',
            created_at REAL DEFAULT 0,
            updated_at REAL DEFAULT 0
        )
        """
    )
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS market_installs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            registry TEXT DEFAULT '',
            slug TEXT NOT NULL,
            type TEXT NOT NULL,
            name TEXT DEFAULT '',
            version TEXT DEFAULT '',
            target_slug TEXT DEFAULT '',
            ref TEXT DEFAULT '',
            sha256 TEXT DEFAULT '',
            source TEXT DEFAULT '{}',
            installed_at REAL DEFAULT 0,
            status TEXT DEFAULT 'pending',
            UNIQUE(slug, type)
        )
        """
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_market_installs_type ON market_installs(type)")
    await db.commit()


async def _migration_042_mcp_tools(db: aiosqlite.Connection) -> None:
    """MCP 工具级审批：工具清单入库，服务器上开 tool_gate 后只放行已批准的工具。"""
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS mcp_tools (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            server_id INTEGER NOT NULL,
            tool TEXT NOT NULL,
            description TEXT DEFAULT '',
            schema_json TEXT DEFAULT '{}',
            status TEXT DEFAULT 'pending',
            note TEXT DEFAULT '',
            first_seen REAL DEFAULT 0,
            seen_at REAL DEFAULT 0,
            reviewed_at REAL DEFAULT 0,
            UNIQUE(server_id, tool)
        )
        """
    )
    await db.execute("CREATE INDEX IF NOT EXISTS idx_mcp_tools_status ON mcp_tools(server_id,status)")
    await _add_column(db, "mcp_servers", "tool_gate", "tool_gate INTEGER DEFAULT 0")
    await db.commit()


async def _migration_045_attachment_parse_queue(db: aiosqlite.Connection) -> None:
    """附件异步解析队列：状态、状态时间和一次性的资料库导入结果。

    旧库里的附件都是同步解析完才入库的，因此统一回填成 done；
    没有正文的标记为 done 但保留 parse_error，前端显示“已保存、未提取到正文”，
    不能把它误报成解析成功，也不能把历史附件当成失败。
    """
    await _add_column(db, "uploads", "parse_state", "parse_state TEXT NOT NULL DEFAULT ''")
    await _add_column(db, "uploads", "parse_state_at", "parse_state_at REAL NOT NULL DEFAULT 0")
    await _add_column(db, "uploads", "library_json", "library_json TEXT NOT NULL DEFAULT ''")
    await _add_column(db, "uploads", "client_token", "client_token TEXT NOT NULL DEFAULT ''")
    await db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_uploads_client_token "
        "ON uploads(user_id, client_token) WHERE client_token<>''")
    await db.execute(
        "UPDATE uploads SET parse_state='done' "
        "WHERE parse_state='' OR parse_state IS NULL")
    await db.execute(
        "UPDATE uploads SET parse_state_at=COALESCE(NULLIF(parsed_at,0),created_at) "
        "WHERE parse_state_at=0")


async def _migration_043_media_manifests(db: aiosqlite.Connection) -> None:
    """图片/视频创作的模型清单与工作流清单：导入即待审批，未知节点默认不跑。"""
    await db.execute(
        """
        CREATE TABLE IF NOT EXISTS media_manifests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL,
            slug TEXT NOT NULL,
            name TEXT DEFAULT '',
            manifest_json TEXT DEFAULT '{}',
            inspection_json TEXT DEFAULT '{}',
            status TEXT DEFAULT 'pending',
            note TEXT DEFAULT '',
            fingerprint TEXT DEFAULT '',
            created_at REAL DEFAULT 0,
            updated_at REAL DEFAULT 0,
            UNIQUE(kind, slug)
        )
        """
    )
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_media_manifests_status ON media_manifests(kind,status)")
    await db.commit()


def _backup_database_for_migration_044() -> Path:
    """迁移 44 前用 SQLite backup API 做一致性备份；失败即中止。"""
    if not Path(DB_PATH).exists():
        raise RuntimeError("数据库文件不存在，拒绝执行管理员角色迁移")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = Path(DB_PATH).with_name(f"{Path(DB_PATH).name}.bak-admin-role-{stamp}")
    n = 1
    while target.exists():
        target = Path(DB_PATH).with_name(f"{Path(DB_PATH).name}.bak-admin-role-{stamp}-{n}")
        n += 1
    src = sqlite3.connect(DB_PATH, timeout=10)
    dst = sqlite3.connect(target)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    check = sqlite3.connect(target)
    try:
        rows = check.execute("PRAGMA quick_check").fetchall()
        if not rows or any(str(r[0]).lower() != "ok" for r in rows):
            raise RuntimeError(f"管理员角色迁移备份校验失败：{target}")
    finally:
        check.close()
    return target


async def ensure_system_super_role(db: aiosqlite.Connection) -> int:
    """创建或复用 is_super=1 的系统超级角色，返回 canonical 角色 ID。

    已存在一个或多个系统角色时全部保留，不自动降级；名称冲突时追加后缀，
    绝不覆盖普通角色。函数不自行提交事务，由调用方控制原子性。
    """
    cur = await db.execute("SELECT id FROM admin_roles WHERE is_super=1 ORDER BY id")
    existing = await cur.fetchall()
    if existing:
        return int(existing[0]["id"])
    base = "系统超级管理员"
    name = base
    n = 2
    while True:
        row = await (await db.execute(
            "SELECT id FROM admin_roles WHERE name=?", (name,))).fetchone()
        if not row:
            break
        name = f"{base}-{n}"
        n += 1
    cur = await db.execute(
        "INSERT INTO admin_roles(name,permissions,is_super,created_at) VALUES(?,?,1,?)",
        (name, "[]", time.time()))
    return int(cur.lastrowid)


async def _migration_044_admin_role_hardening(db: aiosqlite.Connection) -> None:
    """系统超级角色、历史空角色绑定和审计备份（强事务、幂等）。"""
    backup_path = await asyncio.to_thread(_backup_database_for_migration_044)
    batch_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns() % 1000000000}"
    await db.execute("BEGIN IMMEDIATE")
    try:
        await db.execute(
            "CREATE TABLE IF NOT EXISTS admin_role_migrations("
            "event_key TEXT PRIMARY KEY,"
            "batch_id TEXT NOT NULL,"
            "user_id INTEGER NOT NULL,"
            "username TEXT NOT NULL,"
            "old_admin_role_id INTEGER,"
            "new_admin_role_id INTEGER,"
            "action TEXT NOT NULL,"
            "note TEXT NOT NULL DEFAULT '',"
            "migrated_at REAL NOT NULL)")
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_admin_role_migrations_batch "
            "ON admin_role_migrations(batch_id,user_id)")
        await db.execute(
            "CREATE INDEX IF NOT EXISTS idx_admin_role_migrations_user "
            "ON admin_role_migrations(user_id,migrated_at)")

        super_id = await ensure_system_super_role(db)

        admin_cur = await db.execute(
            "SELECT id,username,admin_role_id,disabled FROM users "
            "WHERE role='admin' AND (admin_role_id IS NULL OR admin_role_id=0) ORDER BY id")
        legacy_rows = await admin_cur.fetchall()
        migrated = 0
        for row in legacy_rows:
            old_id = row["admin_role_id"]
            await db.execute("UPDATE users SET admin_role_id=? WHERE id=?", (super_id, row["id"]))
            await db.execute(
                "INSERT OR IGNORE INTO admin_role_migrations("
                "event_key,batch_id,user_id,username,old_admin_role_id,new_admin_role_id,"
                "action,note,migrated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (f"legacy_bind:{row['id']}:{old_id}:{super_id}", batch_id, int(row["id"]),
                 row["username"], old_id, super_id, "legacy_bind",
                 "历史空角色管理员绑定系统超级角色；已禁用状态保持不变", time.time()))
            migrated += 1

        invalid_cur = await db.execute(
            "SELECT u.id,u.username,u.admin_role_id FROM users u "
            "LEFT JOIN admin_roles r ON r.id=u.admin_role_id "
            "WHERE u.role='admin' AND u.admin_role_id IS NOT NULL "
            "AND u.admin_role_id<>0 AND r.id IS NULL ORDER BY u.id")
        invalid_rows = await invalid_cur.fetchall()
        for row in invalid_rows:
            await db.execute(
                "INSERT OR IGNORE INTO admin_role_migrations("
                "event_key,batch_id,user_id,username,old_admin_role_id,new_admin_role_id,"
                "action,note,migrated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (f"invalid_role:{row['id']}:{row['admin_role_id']}", batch_id, int(row["id"]),
                 row["username"], row["admin_role_id"], None, "invalid_role",
                 "角色 ID 指向不存在的角色；保持拒绝语义，需人工修复", time.time()))

        enabled_super = await (await db.execute(
            "SELECT COUNT(*) c FROM users u JOIN admin_roles r ON r.id=u.admin_role_id "
            "WHERE u.role='admin' AND u.disabled=0 AND r.is_super=1")).fetchone()
        enabled_super_count = int(enabled_super["c"] if enabled_super else 0)
        audit_detail = json.dumps({
            "batch_id": batch_id,
            "backup": str(backup_path),
            "system_role_id": super_id,
            "migrated": migrated,
            "invalid_roles": [int(r["id"]) for r in invalid_rows],
            "enabled_super": enabled_super_count,
        }, ensure_ascii=False)
        await db.execute(
            "INSERT INTO audit_logs(ts,user_id,username,action,target,detail,status,ip,trace_id) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (time.time(), None, "system", "admin_role.migrate", batch_id, audit_detail,
             "warning" if invalid_rows or not enabled_super_count else "ok", "", ""))

        await db.execute(
            "INSERT OR IGNORE INTO schema_migrations(version,name,applied_at) VALUES(?,?,?)",
            (44, "admin_role_hardening", time.time()))
        await db.commit()
    except Exception:
        await db.rollback()
        raise


async def _migration_046_transcribe_usage(db: aiosqlite.Connection) -> None:
    """服务端语音转写用量账本（UI-04-09）。

    只记用量与终态，不存任何音频或转写正文；每次请求一行，
    ``charged_seconds`` 仅在成功时大于 0，用来做每日配额与重复扣减校验。
    """
    await db.execute(
        "CREATE TABLE IF NOT EXISTS transcribe_usage ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT,"
        "request_id TEXT NOT NULL UNIQUE,"
        "user_id INTEGER NOT NULL,"
        "group_id INTEGER,"
        "day TEXT NOT NULL,"
        "status TEXT NOT NULL DEFAULT 'running',"
        "provider TEXT NOT NULL DEFAULT '',"
        "audio_bytes INTEGER NOT NULL DEFAULT 0,"
        "audio_seconds REAL NOT NULL DEFAULT 0,"
        "charged_seconds REAL NOT NULL DEFAULT 0,"
        "result_code TEXT NOT NULL DEFAULT '',"
        "retryable INTEGER NOT NULL DEFAULT 0,"
        "cancellation_reason TEXT NOT NULL DEFAULT '',"
        "client_request_id TEXT NOT NULL DEFAULT '',"
        "elapsed_ms INTEGER NOT NULL DEFAULT 0,"
        "created_at REAL NOT NULL,"
        "finished_at REAL)")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_transcribe_usage_user_day "
        "ON transcribe_usage(user_id, day)")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_transcribe_usage_created "
        "ON transcribe_usage(created_at)")
    # 上次进程异常退出时停在 running 的行：标成 interrupted（不扣费），避免永远占着账
    await db.execute(
        "UPDATE transcribe_usage SET status='interrupted', result_code='interrupted', "
        "charged_seconds=0, finished_at=? WHERE status='running'", (time.time(),))


async def _migration_047_danger_operations(db: aiosqlite.Connection) -> None:
    """危险操作确认闭环（T2 / UI-CONFIRM-DANGER）。

    所有危险操作必须先预览、再凭短期凭证确认执行；执行状态、幂等键和
    结果都落这张表，保证重复提交不会产生第二次业务副作用，审计则额外
    写入既有 audit_logs。表里不保存密码、Token 或业务正文，只保存操作
    标识、目标 ID、版本摘要和执行结果摘要。
    """
    await db.execute(
        "CREATE TABLE IF NOT EXISTS danger_operations ("
        "preview_id TEXT PRIMARY KEY,"
        "user_id INTEGER NOT NULL,"
        "op_key TEXT NOT NULL,"
        "target_id TEXT NOT NULL,"
        "payload_json TEXT NOT NULL DEFAULT '{}',"
        "target_version TEXT NOT NULL DEFAULT '',"
        "context_hash TEXT NOT NULL DEFAULT '',"
        "risk TEXT NOT NULL DEFAULT 'medium',"
        "title TEXT NOT NULL DEFAULT '',"
        "object_name TEXT NOT NULL DEFAULT '',"
        "confirm_mode TEXT NOT NULL DEFAULT 'ack',"
        "confirm_phrase TEXT NOT NULL DEFAULT '',"
        "status TEXT NOT NULL DEFAULT 'previewed',"
        "idempotency_key TEXT NOT NULL DEFAULT '',"
        "result_json TEXT NOT NULL DEFAULT '',"
        "error_code TEXT NOT NULL DEFAULT '',"
        "error_message TEXT NOT NULL DEFAULT '',"
        "request_id TEXT NOT NULL DEFAULT '',"
        "created_at REAL NOT NULL,"
        "expires_at REAL NOT NULL,"
        "executed_at REAL)")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_danger_ops_user_created "
        "ON danger_operations(user_id, created_at DESC)")
    await db.execute(
        "CREATE INDEX IF NOT EXISTS idx_danger_ops_status "
        "ON danger_operations(status, expires_at)")
    # 只对生效中的执行做幂等唯一约束；失败/取消/过期记录不占用成功状态，
    # 允许失败后重新预览并重试。
    await db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_danger_ops_idempotency "
        "ON danger_operations(user_id, op_key, target_id, idempotency_key) "
        "WHERE idempotency_key <> '' AND status IN ('executing', 'succeeded')")
    # 进程异常退出后停留在 executing 的记录在启动时归为 failed，允许安全重试
    await db.execute(
        "UPDATE danger_operations SET status='failed', error_code='interrupted', "
        "error_message='服务重启中断了危险操作执行', executed_at=? "
        "WHERE status='executing'", (time.time(),))


MIGRATIONS: list[tuple[int, str, Any]] = [
    (1, "model_columns_and_permissions", _migration_001_model_columns),
    (2, "chat_uploads", _migration_002_chat_uploads),
    (3, "long_term_memories", _migration_003_memories),
    (4, "personal_scope", _migration_004_personal_scope),
    (5, "kb_preferences", _migration_005_kb_preferences),
    (6, "library", _migration_006_library),
    (7, "library_folders_tags", _migration_007_library_folders_tags),
    (8, "cluster_pool", _migration_008_cluster),
    (9, "custom_skills", _migration_009_custom_skills),
    (10, "org_roles_quota", _migration_010_org_quota),
    (11, "group_tree", _migration_011_group_tree),
    (12, "content_safety", _migration_012_content_safety),
    (13, "collaboration", _migration_013_collaboration),
    (14, "generated_files", _migration_014_generated_files),
    (15, "workbench_tasks", _migration_015_workbench_tasks),
    (16, "task_web", _migration_016_task_web),
    (17, "workbench_templates", _migration_017_workbench_templates),
    (18, "workbench_capabilities", _migration_018_workbench_capabilities),
    (19, "workbench_multi_skills", _migration_019_workbench_multi_skills),
    (20, "upload_parse_state", _migration_020_upload_parse_state),
    (21, "generated_file_expiry", _migration_021_generated_file_expiry),
    (22, "prompt_center", _migration_022_prompt_center),
    (23, "front_features", _migration_023_front_features),
    (24, "task_agent_fields", _migration_024_task_agent),
    (25, "task_p2_triggers", _migration_025_task_p2),
    (26, "hybrid_assist", _migration_026_hybrid_assist),
    (27, "model_presets", _migration_027_model_presets),
    (28, "custom_tools", _migration_028_custom_tools),
    (29, "message_feedback", _migration_029_message_feedback),
    (30, "tool_roles", _migration_030_tool_roles),
    (31, "mcp_servers", _migration_031_mcp_servers),
    (32, "audit_trace", _migration_032_audit_trace),
    (33, "cluster_cooldown", _migration_033_cluster_cooldown),
    (34, "media_layer", _migration_034_media_layer),
    (35, "cluster_agent", _migration_035_cluster_agent),
    (36, "cluster_mtls", _migration_036_cluster_mtls),
    (37, "model_file_path", _migration_037_model_file_path),
    (38, "model_source_kind", _migration_038_model_source_kind),
    (39, "agent_skills", _migration_039_agent_skills),
    (40, "agent_templates", _migration_040_agent_templates),
    (41, "marketplace", _migration_041_marketplace),
    (42, "mcp_tools", _migration_042_mcp_tools),
    (43, "media_manifests", _migration_043_media_manifests),
    (44, "admin_role_hardening", _migration_044_admin_role_hardening),
    (45, "attachment_parse_queue", _migration_045_attachment_parse_queue),
    (46, "transcribe_usage", _migration_046_transcribe_usage),
    (47, "danger_operations", _migration_047_danger_operations),
]


async def apply_migrations(db: aiosqlite.Connection) -> list[int]:
    """按版本顺序执行迁移；已执行的版本不会重复跑。"""
    await db.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations("
        "version INTEGER PRIMARY KEY,name TEXT NOT NULL,applied_at REAL NOT NULL)")
    await db.commit()
    cur = await db.execute("SELECT version FROM schema_migrations")
    applied = {int(r["version"]) for r in await cur.fetchall()}
    done: list[int] = []
    for version, name, fn in MIGRATIONS:
        if version in applied:
            continue
        await fn(db)
        await db.execute(
            "INSERT OR IGNORE INTO schema_migrations(version,name,applied_at) VALUES(?,?,?)",
            (version, name, time.time()),
        )
        await db.commit()
        done.append(version)
    return done


async def init_db() -> None:
    db = await connect()
    try:
        await db.executescript(SCHEMA)
        try:
            await db.executescript(KB_SCHEMA)
        except Exception:
            pass  # 部分环境无 fts5，退化为 LIKE 检索
        await db.commit()
        await apply_migrations(db)
        # 补齐模型清单
        exists = await (await db.execute("SELECT COUNT(*) c FROM models")).fetchone()
        if not exists["c"]:
            for m in MODEL_SEED:
                await db.execute(
                    "INSERT OR IGNORE INTO models(key,alias,label,family,note,filename,total_bytes,repo,fit,sort) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (m["key"], m.get("alias", ""), m["label"], m["family"], m["note"], m["filename"],
                     m["total_bytes"], m["repo"], m["fit"], m["sort"]),
                )
            await db.commit()
        # 扩展分类模型只补一次；用户删掉的条目不会在每次启动时重新出现
        flag = await (await db.execute(
            "SELECT value FROM settings WHERE key='model_catalog_extras'")).fetchone()
        if not flag:
            for m in MODEL_CATALOG_EXTRAS:
                await db.execute(
                    "INSERT OR IGNORE INTO models(key,alias,label,family,note,filename,total_bytes,repo,fit,sort,"
                    "category,engine,homepage,installable) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (m["key"], m.get("alias", ""), m["label"], m["family"], m["note"], m["filename"],
                     m["total_bytes"], m["repo"], m.get("fit", "unknown"), m.get("sort", 0),
                     m.get("category", "text"), m.get("engine", "llama.cpp"),
                     m.get("homepage", ""), int(m.get("installable", 1))),
                )
            await db.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('model_catalog_extras','v2')")
            await db.commit()
        # Ollama 常用模型也补进内置清单；独立标记，老库升级时只补这一次
        flag_ollama = await (await db.execute(
            "SELECT value FROM settings WHERE key='model_catalog_ollama'")).fetchone()
        if not flag_ollama or str(flag_ollama["value"]) != "v2":
            for m in OLLAMA_MODEL_CATALOG:
                await db.execute(
                    "INSERT OR IGNORE INTO models(key,alias,label,family,note,filename,total_bytes,repo,fit,sort,"
                    "category,engine,homepage,installable) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (m["key"], m.get("alias", ""), m["label"], m["family"], m["note"], m["filename"],
                     m["total_bytes"], m["repo"], m.get("fit", "unknown"), m.get("sort", 0),
                     m.get("category", "text"), m.get("engine", "Ollama"),
                     m.get("homepage", ""), int(m.get("installable", 0))),
                )
            await db.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('model_catalog_ollama','v2')")
            await db.commit()
        # 修正独立引擎名称；每次启动都校正，兼容已升级的旧库
        for key, engine in ENGINE_REQUIREMENTS.items():
            await db.execute(
                "UPDATE models SET engine=? WHERE key=? AND installable=0",
                (engine, key),
            )
        await db.commit()
        await db.execute(
            "INSERT OR IGNORE INTO auth_identities(user_id,provider,provider_uid,display_name,created_at) "
            "SELECT id,'username',lower(username),username,created_at FROM users"
        )
        await db.commit()
        for key, alias in {'1.5b': 'deepseek-r1-1.5b', '7b': 'deepseek-r1-7b', '14b': 'deepseek-r1-14b', '32b': 'deepseek-r1-32b', 'qwen3-8b': 'deepseek-r1-0528-8b', 'llama-8b': 'deepseek-r1-llama-8b', 'llama-70b': 'deepseek-r1-llama-70b', 'v4-flash': 'deepseek-v4-flash'}.items():
            await db.execute("UPDATE models SET alias=? WHERE key=? AND (alias IS NULL OR alias='')", (alias, key))
        await db.commit()
    finally:
        await db.close()


async def fetch_all(sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
    async with _shared_guard():
        db = await _shared_connection()
        cur = await db.execute(sql, tuple(params))
        rows = await cur.fetchall()
        return [dict(r) for r in rows]


async def fetch_one(sql: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
    rows = await fetch_all(sql, params)
    return rows[0] if rows else None


def run_write_transaction_sync(callback):
    """在独立线程里跑一个 SQLite 写事务。

    取消安全收尾不能用协程事务：ASGI 客户端断开时 anyio 会取消请求
    cancel scope 里的任务，连 asyncio.shield 的内层任务也会被取消。线程
    不参与协程取消，回调里的 execute/commit 一定会跑完。调用方用
    ``asyncio.to_thread`` 等待结果，即使等待被取消，线程仍会提交。
    """
    conn = sqlite3.connect(str(DB_PATH), timeout=15)
    try:
        conn.execute("PRAGMA busy_timeout=15000")
        conn.execute("BEGIN IMMEDIATE")
        value = callback(conn)
        conn.commit()
        return value
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


async def execute(sql: str, params: Iterable[Any] = ()) -> int:
    with anyio.CancelScope(shield=True):
        async with _shared_guard():
            db = await _shared_connection()
            try:
                cur = await db.execute(sql, tuple(params))
                lastrowid = cur.lastrowid or 0
                await _await_cancellation_safe(db.commit())
                return lastrowid
            except BaseException:
                await _rollback_quiet(db)
                raise


async def executemany(sql: str, seq: list[tuple]) -> None:
    with anyio.CancelScope(shield=True):
        async with _shared_guard():
            db = await _shared_connection()
            try:
                await db.executemany(sql, list(seq))
                await _await_cancellation_safe(db.commit())
            except BaseException:
                await _rollback_quiet(db)
                raise


async def get_setting(key: str, default: str | None = None) -> str | None:
    row = await fetch_one("SELECT value FROM settings WHERE key=?", (key,))
    return row["value"] if row else default


async def set_setting(key: str, value: str) -> None:
    await execute(
        "INSERT INTO settings(key,value) VALUES(?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


async def audit(user: dict | None, action: str, target: str = "", detail: str = "",
                status: str = "ok", ip: str = "", trace_id: str = "") -> None:
    await execute(
        "INSERT INTO audit_logs(ts,user_id,username,action,target,detail,status,ip,trace_id) "
        "VALUES(?,?,?,?,?,?,?,?,?)",
        (time.time(), (user or {}).get("id"), (user or {}).get("username", "anonymous"),
         action, target, detail[:2000], status, ip, (trace_id or "")[:64]),
    )


def parse_meta(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except Exception:
        return {}
