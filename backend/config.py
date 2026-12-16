"""全局配置：路径、运行时设置、跨平台常量。

优先级：环境变量 > data/config.json > 默认值
"""
from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path
from typing import Any, Mapping

BASE_DIR = Path(__file__).resolve().parent.parent          # workbench/
DATA_DIR = Path(os.getenv("WORKBENCH_DATA") or BASE_DIR / "data")
LOG_DIR = DATA_DIR / "logs"
UPLOAD_DIR = DATA_DIR / "uploads"
AUDIO_DIR = DATA_DIR / "audio"
TOOL_IMAGE_DIR = DATA_DIR / "tool_images"
MEDIA_DIR = DATA_DIR / "media"
EXPORT_DIR = DATA_DIR / "exports"
FRONTEND_DIR = BASE_DIR / "frontend"
DB_PATH = DATA_DIR / "workbench.db"
CONFIG_PATH = DATA_DIR / "config.json"


def default_models_dir() -> Path:
    """模型目录：始终在程序根目录下，不写死某台机器的绝对路径。"""
    return BASE_DIR / "models"


def default_platforms_dir() -> Path:
    """下载的部署平台（llama.cpp 等）统一放在根目录 platforms 下。"""
    return BASE_DIR / "platforms"


def default_llama_dir() -> Path:
    return default_platforms_dir() / "llama.cpp"

for _d in (DATA_DIR, LOG_DIR, UPLOAD_DIR, AUDIO_DIR, TOOL_IMAGE_DIR, MEDIA_DIR, EXPORT_DIR):
    _d.mkdir(parents=True, exist_ok=True)

IS_WINDOWS = os.name == "nt"
CREATE_NO_WINDOW = 0x08000000 if IS_WINDOWS else 0

DEFAULTS: dict[str, Any] = {
    "host": "0.0.0.0",
    "port": 9100,
    "agent_tls_enabled": False,          # 节点 mTLS 独立入口；默认关闭，不影响浏览器访问
    "agent_tls_port": 9101,              # mTLS 入口端口，只接受 /api/cluster/agent/*
    "agent_tls_enforce": False,          # 开启后所有代理节点都必须带客户端证书
    "models_dir": str(Path(os.getenv("WORKBENCH_MODELS") or default_models_dir())),
    "platforms_dir": str(Path(os.getenv("WORKBENCH_PLATFORMS") or default_platforms_dir())),
    "llama_dir": str(Path(os.getenv("WORKBENCH_LLAMA") or default_llama_dir())),
    "llama_bin": "",                 # 空 = 自动探测 <llama_dir>/llama-server(.exe)
    "hf_endpoint": os.getenv("WORKBENCH_HF_ENDPOINT") or "https://hf-mirror.com",
    "hf_token": os.getenv("HF_TOKEN") or "",   # 下载 gated 模型时可选
    "download_xet_high_performance": False,    # 只有用户明确开极限模式才拉满 hf_xet
    "hf_xet_mode": "auto",                     # auto=仅官方源用 Xet；on=强制；off=关闭
    "stream_idle_guard": True,                 # 上游 200 秒无返回自动中断；关掉后慢模型可以一直等
    "stream_idle_seconds": 200,                # 前端空闲上限；后端读超时自动减 20 秒先报错
    "upstream_base": "http://127.0.0.1:8080/v1",
    "upstream_key": "sk-deepseek-local",
    "upstream_port": 8080,
    "ctx": 8192,
    "threads": 6,
    "gpu_layers": 0,
    "gpu_policy": "auto",            # auto=按设备与显存自动规划；gpu=尽量上卡；cpu=强制纯 CPU
    "gpu_device": "",                # 指定设备 id（gpu0/gpu1…），空=自动选
    "vram_reserve_gb": 1.0,          # 留给系统与其它应用的显存/内存余量
    "llama_build": "auto",           # auto / cpu / vulkan / sycl：llama.cpp 构建选择
    "model": "",                     # 当前加载的模型 key
    "local_enabled": True,           # 管理员是否启用本地模型部署
    "smart_routing_enabled": False,  # 轻量智能路由总开关；默认关闭，不影响原选择
    "model_fit_enabled": False,      # 小模型自动换强模型；默认关闭，用户选谁就用谁
    "deploy_platforms": ["ollama"],  # 默认推荐 Ollama；llama.cpp 保留高级/离线入口
    "platform_endpoints": {          # 外部平台地址（不带 /v1）
        "ollama": "http://127.0.0.1:11434",
        "vllm": "http://127.0.0.1:8000",
        "lmstudio": "http://127.0.0.1:1234",
        "custom": "http://127.0.0.1:8001",
    },
    "github_proxy": "auto",           # auto=自动换加速镜像；off=只用直连；也可填加速地址前缀
    "update_skipped_tag": "",          # 用户点过“跳过此版本”的 Release tag
    "system_prompt": (
        "你是运行在用户本机内网上的助手，回答要准确、简洁，默认使用简体中文。"
    ),
    "kb_enabled": False,
    "kb_top_k": 3,
    "kb_chunk_size": 420,               # 切块目标字数：小一点命中更准，大一点上下文更完整
    "kb_vector_rerank": False,          # 知识库向量语义重排；默认关闭，退回关键词
    "kb_parent_context": True,          # 父子块检索：命中子块时补同文档相邻段，默认开
    "kb_embedding_platform": "",        # 向量模型来源平台：ollama / lmstudio ...
    "kb_embedding_model": "",           # 平台上的 embedding 模型 id
    "kb_vector_store": "sqlite",        # 检索存储：sqlite（默认）；qdrant / chroma 为预留适配器
    "plugins_enabled": False,           # 插件总开关；关闭时任何插件代码都不加载
    "plugins_enabled_ids": [],          # 单独启用的插件 id 列表（总开关关闭时无效）
    "library_enabled": False,          # 总资料库默认关闭
    "library_max_chars": 12000,        # 一次对话最多带入的资料库正文字数
    "library_max_docs": 10,            # 一次对话最多选择 10 篇资料
    "memory_enabled": False,          # 长期记忆默认关闭：只用会话内上下文
    "memory_max_items": 40,           # 每个账号最多保留的记忆条数
    "memory_context_chars": 1200,     # 注入提示词的长期记忆字数上限
    "generated_file_retention_days": 30,  # 聊天生成的文档保留天数；到期自动删除
    "tts_voice": "zh-CN-XiaoxiaoNeural",
    "tunnel_target": "panel",        # panel | api | frontend
    "tunnel_provider": "cloudflare",  # auto | cloudflare | tailscale | ...
    "tunnel_token": "",
    "tunnel_domain": "",
    "frontend_url": "",                # 本地前端页面完整地址；空时按当前请求地址推导
    "log_level": "INFO",
    "session_hours": 72,
    "token_hours": 24,                     # Bearer 令牌有效期
    "cors_origins": "",                   # 前后端分离：允许的前端来源，逗号分隔；空=仅同源
    "serve_frontend": False,               # True 时后端兼做静态站点（单进程模式）
    "desktop_shortcuts": True,             # 首次启动在桌面放一个工作台图标
    "shortcut_mode": "lan",                # 图标打开的地址：local / lan / custom（默认局域网）
    "shortcut_lan_ip": "",                 # 选了 lan 时用哪个网卡地址
    "shortcut_custom_url": "",             # 选了 custom 时的 https/穿透地址
    "allow_register": False,
    "onboarding_done_users": [],       # 已看过首次部署向导的账号 id（重启后仍记得）
    "org_name": "本地 AI 工作台",
    "org_short_name": "AI 工作台",
    "org_domain": "",
    "org_industry": "",
    "org_size": "",
    "org_contact_name": "",
    "org_contact_email": "",
    "brand_logo": "",                                        # data/branding 下的 Logo 文件名
    "brand_tagline": "Local AI Workbench",
    "brand_login_title": "你的模型，\n只为你的账号工作。",
    "brand_login_lead": "本地模型、云端接口、知识库与调用记录统一在一处。登录后即可对话、生成自己的 API Key，并随时管理账号安全。",
    "brand_login_foot": "数据保存在你自己的机器上 · 不上传云端",
    "brand_auth_subtitle": "使用工作台账号继续对话",
    "brand_primary": "#4f6ef7",
    "brand_icp": "",
    "brand_icp_url": "https://beian.miit.gov.cn/",
    "brand_police": "",
    "brand_police_url": "https://beian.mps.gov.cn/#/query/webSearch",
    "brand_copyright": "",
    "watermark_enabled": False,
    "watermark_text": "{user} · {org} · 内部资料",
    "moderation_enabled": False,          # 内容安全总开关，默认关闭
    "moderation_input_action": "block",    # block | replace | warn
    "moderation_output_action": "replace",  # block | replace | warn
    "moderation_replace": "***",
    "moderation_min_chars": 1,            # 单词长度下限，避免单字误伤
    "websearch_enabled": True,           # 管理员总开关：关闭后网页检索和定时任务都不联网
    "websearch_max_sources": 5,          # 一次联网最多取多少条搜索结果
    "agent_mode_enabled": True,          # 通用助手总开关：工具闭环 + 不支持工具时的固定顺序兜底
    "agent_max_turns": 4,                # 一次回答最多允许模型调用几轮只读工具
    "agent_tool_kb": True,               # 通用助手里是否暴露知识库检索
    "agent_tool_library": True,          # 通用助手里是否暴露资料库检索
    "agent_tool_web": True,              # 通用助手里是否暴露联网检索（仍需用户本轮开启联网）
    "agent_tool_attachments": True,      # 通用助手里是否暴露读取本轮附件
    "agent_custom_tools": True,          # 通用助手里是否加载后台登记的自定义 HTTP 工具
    "agent_semi_enabled": True,           # 兜底编排：不依赖模型发工具调用，按固定顺序检索并逐级降级
    "code_sandbox_enabled": False,       # 代码沙箱总开关，默认关闭；打开后模型才拿到 run_code 工具
    "code_sandbox_timeout": 8,           # 单次执行超时秒数（1–30）
    "code_sandbox_memory_mb": 256,       # POSIX 下的虚拟内存上限（Windows 无效），0 表示不限
    "code_sandbox_admin_only": True,     # 只有管理员账号能用 run_code
    "chat_max_active": 4,                # 同时进行的对话生成数，超出排队/拒绝
    "chat_rpm": 30,                      # 每账号每分钟最多发送消息条数
    "websearch_max_pages": 2,            # 最多抓取前几篇网页正文
    "task_daily_limit": 40,              # 每账号每天自动运行任务的次数上限，0 表示不限
    "task_max_concurrent": 2,            # 同时运行的任务数，满了排队等槽位
    "task_auto_disable_failures": 3,     # 连续失败几次自动暂停任务，0 表示不自动暂停
    "task_heavy_night_only": False,      # 重任务（带输出格式或长提示）只在夜间窗口跑；默认关，避免白天任务被推迟
    "task_night_window": "00:00-07:00",  # 夜间窗口，支持跨零点如 23:00-06:00
    "assist_enabled": True,              # 云端补强总开关：本地为主，只在复杂/失败时用云端
    "assist_provider_id": 0,             # 指定云端供应商 ID；0 表示自动：默认豆包/火山方舟，也可选其他
    "assist_model": "",                  # 补强使用的模型；留空取供应商模型列表第一个
    "assist_auto_threshold": 4,          # 复杂任务预升级阈值（0 表示不预升级）
    "assist_daily_tokens": 150000,       # 每账号每天云端补强 Token 上限，0 表示不限
    "assist_allow_attachments": False,   # 带附件的请求是否允许上云（默认不允许）
    "assist_open_to_all": True,           # 补强模型对所有账号开放，不受单用户模型白名单限制
    "assist_sensitive_words": "",        # 额外敏感词，逗号分隔；命中只走本地
    # 媒体生成引擎的配置快照由各自服务维护（这里只做「允许落盘」的白名单占位）
    "image_gen": {},
    "video_gen": {},
    "media_tools": {},
    # ---- 服务端语音转写（UI-04-09）：只读服务端配置，客户端不能指定供应商或地址 ----
    "transcribe_enabled": False,             # 总开关；关闭时 /api/transcribe 一律 403 forbidden
    "transcribe_admin_only": False,          # 仅管理员可调用
    "transcribe_provider": "openai_compatible",  # openai_compatible | stub（仅测试）
    "transcribe_base_url": "",               # 供应商地址（到 /v1 为止）；仅服务端配置
    "transcribe_api_key": "",                # 供应商密钥；enc: 前缀表示 secrets_store 密文
    "transcribe_model": "whisper-1",
    "transcribe_language": "zh",             # 未显式传 language 时的默认语言
    "transcribe_max_bytes": 10 * 1024 * 1024,   # 单文件上限 10 MiB
    "transcribe_max_seconds": 120.0,         # 单次音频时长上限（秒）
    "transcribe_max_chars": 20000,           # 上游返回文本长度上限，超出视为无效响应
    "transcribe_max_concurrent_user": 1,     # 每用户并发转写数
    "transcribe_max_concurrent_global": 4,   # 全局并发转写数
    "transcribe_rpm": 10,                    # 每用户每分钟请求数
    "transcribe_daily_seconds": 600.0,       # 每用户每日音频秒数配额（0=不限）
    "transcribe_daily_requests": 200,        # 每用户每日请求次数上限（0=不限）
    "transcribe_connect_timeout": 5.0,       # 上游连接超时（秒）
    "transcribe_read_timeout": 45.0,         # 上游读取超时（秒）
    "transcribe_write_timeout": 15.0,        # 上游发送超时（秒）
    "transcribe_pool_timeout": 5.0,          # 连接池等待超时（秒）
    "transcribe_request_timeout": 60.0,      # 请求级总超时（秒）
}

_SECRET_FILE = DATA_DIR / "secret.key"


_CONFIG_CACHE: tuple[float, dict[str, Any]] = (0.0, {})
_CONFIG_CACHE_TTL = 1.0


def _config_file_data() -> dict[str, Any]:
    """config.json 的解析结果缓存 1 秒：模型页、部署页每次刷新会调十几次 load_config，
    每次都读盘 + json 解析纯属浪费；保存配置走 save_config，1 秒内也足够新。"""
    global _CONFIG_CACHE
    now = time.monotonic()
    if _CONFIG_CACHE[1] and now - _CONFIG_CACHE[0] <= _CONFIG_CACHE_TTL:
        return _CONFIG_CACHE[1]
    data: dict[str, Any] = {}
    try:
        if CONFIG_PATH.exists():
            raw = json.loads(CONFIG_PATH.read_text("utf-8"))
            if isinstance(raw, dict):
                data = raw
    except Exception:
        data = {}
    _CONFIG_CACHE = (now, data)
    return data


def load_config() -> dict[str, Any]:
    cfg = dict(DEFAULTS)
    cfg.update(_config_file_data())
    for key in list(DEFAULTS):
        env = os.getenv("WORKBENCH_" + key.upper())
        if env is not None and env != "":
            default = DEFAULTS[key]
            if isinstance(default, bool):
                cfg[key] = env.lower() in ("1", "true", "yes", "on")
            elif isinstance(default, int):
                try:
                    cfg[key] = int(env)
                except ValueError:
                    pass
            else:
                cfg[key] = env
    return cfg


def runtime_port(cfg: dict[str, Any] | None = None, default: int = 9100) -> int:
    """当前进程真正监听的端口：run.py 写入 WORKBENCH_PORT，优先于配置文件。"""
    raw = os.getenv("WORKBENCH_PORT") or (cfg or load_config()).get("port") or default
    try:
        return int(raw)
    except (TypeError, ValueError):
        return default


def save_config(cfg: dict[str, Any]) -> None:
    global _CONFIG_CACHE
    data = {k: v for k, v in cfg.items() if k in DEFAULTS}
    CONFIG_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    # 立刻失效，保存后读到的必须是刚写进去的值
    _CONFIG_CACHE = (0.0, {})


def secret_key() -> str:
    """会话签名密钥，首次启动自动生成并落盘。"""
    if os.getenv("WORKBENCH_SECRET"):
        return os.environ["WORKBENCH_SECRET"]
    if _SECRET_FILE.exists():
        return _SECRET_FILE.read_text("utf-8").strip()
    key = secrets.token_urlsafe(48)
    _SECRET_FILE.write_text(key, "utf-8")
    try:
        _SECRET_FILE.chmod(0o600)
    except Exception:
        pass
    return key


def llama_executable(cfg: dict[str, Any] | None = None) -> Path | None:
    cfg = cfg or load_config()
    if cfg.get("llama_bin"):
        p = Path(cfg["llama_bin"])
        return p if p.exists() else None
    d = Path(cfg["llama_dir"])
    for name in ("llama-server.exe", "llama-server"):
        p = d / name
        if p.exists():
            return p
    return None


def model_file_path(cfg: dict[str, Any], filename: str) -> Path:
    """cfg 可能是只带局部字段的副本（测试、临时配置），缺 models_dir 时回落默认目录。"""
    return Path(cfg.get("models_dir") or default_models_dir()) / filename


def model_row_path(cfg: dict[str, Any], row: Mapping[str, Any] | None) -> Path:
    """清单行对应的模型文件真实位置。

    导入的外部模型把绝对路径写在 file_path 里，文件仍留在用户原来的盘上；
    file_path 为空的历史行继续按 models_dir/filename 解析，行为不变。
    """
    row = row or {}
    external = str(row.get("file_path") or "").strip()
    if external:
        return Path(external)
    return model_file_path(cfg, str(row.get("filename") or ""))
