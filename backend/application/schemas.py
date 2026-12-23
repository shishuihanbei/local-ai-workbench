"""对话接口的出入参模型：路由与用例层共用。"""
from __future__ import annotations

from pydantic import BaseModel, Field


class ConversationBody(BaseModel):
    title: str | None = None
    system_prompt: str | None = None
    pinned: bool | None = None
    # 会话绑定的模型：创建时写库，PATCH 时可改。留空表示“沿用默认模型”，
    # 与 /chat/stream 隐式建会话时写入的 model 保持同一语义。
    model: str | None = None


class BatchDeleteBody(BaseModel):
    ids: list[int] = Field(default_factory=list)


class TruncateBody(BaseModel):
    message_id: int = Field(ge=1)


class FeedbackBody(BaseModel):
    score: int = Field(ge=-1, le=1)
    comment: str | None = ""


class ChatBody(BaseModel):
    conversation_id: int | None = None
    message: str
    model: str | None = None
    system_prompt: str | None = None
    temperature: float | None = None
    max_tokens: int | None = None
    use_kb: bool | None = None
    kb_doc_ids: list[int] = Field(default_factory=list)  # @ 提及的指定文档，强制带原文
    library_docs: list[int] = Field(default_factory=list)
    regenerate: bool = False
    cont: bool = False              # 续写：不插入新的用户消息，只接着上一条回答往下写
    attachments: list[int] = Field(default_factory=list)
    vision: bool = False          # 当前模型是视觉模型，图片以 image_url 直接送入
    skill: str | None = None
    preset: str | None = Field(default=None, max_length=32)  # 预设助手（只加提示词，不换模型）
    web: bool = False
    agent_id: int | None = None
    agent_mode: bool | None = None
    output_format: str | None = None
    assist: bool | None = None       # 单次请求是否允许云端补强，默认跟随全局配置
    assist_reason: str = Field(default="", max_length=80)  # 内部调用标记，用于审计
    task_id: int | None = None       # 定时任务内部调用，用于把云端成本归到任务运行上
    client_request_id: str = Field(default="", max_length=80)  # 前端每次生成尝试的幂等键


class TTSBody(BaseModel):
    text: str
    voice: str | None = None
