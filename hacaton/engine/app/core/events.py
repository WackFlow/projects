"""Общие модели событий и действий между адаптерами площадок и движком."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class ChatInfo(BaseModel):
    platform: str = "telegram"
    external_id: str
    title: str | None = None


class UserInfo(BaseModel):
    id: str
    username: str | None = None
    name: str | None = None
    is_admin: bool = False
    is_bot: bool = False
    is_premium: bool = False


class MessageInfo(BaseModel):
    id: str | None = None
    text: str = ""
    urls: list[str] = Field(default_factory=list)
    reply_to_id: str | None = None
    is_forwarded: bool = False
    forwarded_from: str | None = None
    author_id: str | None = None
    author_username: str | None = None
    author_name: str | None = None
    is_channel_post: bool = False
    sticker_pack: str | None = None
    is_automatic_forward: bool = False
    has_link: bool = False
    caption: str = ""
    attachments: list[dict[str, Any]] = Field(default_factory=list)
    sender_chat: str | None = None
    topic_id: str | None = None
    topic_name: str | None = None
    forward_origin: str | None = None
    inline_bot: bool = False
    custom_emoji: bool = False
    game: bool = False


class CallbackInfo(BaseModel):
    id: str
    data: str


class Event(BaseModel):
    update_id: str | int | None = None
    bot_id: str | int | None = None
    type: Literal[
        "message",
        "edit",
        "delete",
        "join",
        "leave",
        "chat_member",
        "bot_added",
        "chat_join_request",
        "callback",
        "command",
    ]
    platform: str = "telegram"
    chat: ChatInfo
    user: UserInfo | None = None
    message: MessageInfo | None = None
    callback: CallbackInfo | None = None
    invite_link: str | None = None
    via_chat_folder_invite_link: bool = False
    member_status: str | None = None
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))


class Action(BaseModel):
    type: str
    message_id: str | None = None
    user_id: str | None = None
    duration_minutes: int | None = None
    text: str | None = None
    permissions: dict[str, Any] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)
    until_date_minutes: int | None = None
    delete_last_minutes: int | None = None


class EventResponse(BaseModel):
    actions: list[Action] = Field(default_factory=list)
    verdict: str = "allow"
    action: str = "allow"
    incident_id: int | None = None
    score: int = 0
    category: str | None = None
    categories: list[str] = Field(default_factory=list)
    layer: str = "L0"
    explanation: str = ""
    trace: dict[str, Any] = Field(default_factory=dict)
    latency_ms: int = 0
    llm_used: bool = False
    tokens_saved: int = 0
    requires_manual_review: bool = False
    llm_called: bool = False
    llm_cached: bool = False
    llm_skipped: bool = False
    llm_failed: bool = False
    llm_failure_reason: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_micros: int = 0
    reason_code: str | None = None
    llm_tier: str | None = None
    llm_provider: str | None = None
    llm_model: str | None = None
    llm_prompt_version: str | None = None
    llm_deflected: bool = False
    cluster_id: str | None = None
    simhash: str | None = None
    dry_run: bool = False


class CheckRequest(BaseModel):
    text: str = Field(min_length=0, max_length=8000)
    urls: list[str] = Field(default_factory=list, max_length=20)
    chat_id: str | None = None
    platform: str = "telegram"
    rules_text: str = Field(default="", max_length=4000)
    stop_words: list[str] = Field(default_factory=list, max_length=100)
    review_threshold: int = Field(default=40, ge=0, le=100)
    block_threshold: int = Field(default=70, ge=0, le=100)
    use_llm: bool = True
    org_id: int | None = None
    dedup_id: str | None = Field(default=None, max_length=180)
    deadline_ms: int | None = Field(default=None, ge=1, le=120000)


class CheckResponse(BaseModel):
    verdict: str
    action: str
    score: int
    category: str | None = None
    categories: list[str] = Field(default_factory=list)
    explanation: str = ""
    findings: list[dict[str, Any]] = Field(default_factory=list)
    trace: dict[str, Any] = Field(default_factory=dict)
    layers: list[str] = Field(default_factory=list)
    llm_used: bool = False
    tokens_saved: int = 0
    latency_ms: int = 0
    requires_manual_review: bool = False
    llm_called: bool = False
    llm_cached: bool = False
    llm_skipped: bool = False
    llm_failed: bool = False
    llm_failure_reason: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_micros: int = 0
    reason_code: str | None = None
    llm_tier: str | None = None
    llm_provider: str | None = None
    llm_model: str | None = None
    llm_prompt_version: str | None = None
    llm_deflected: bool = False
    cluster_id: str | None = None
    simhash: str | None = None
    dry_run: bool = False


class CommandTarget(BaseModel):
    user_id: str | None = None
    username: str | None = None
    message_id: str | None = None


class CommandRequest(BaseModel):
    platform: str = "telegram"
    chat: ChatInfo
    actor: UserInfo
    command: str
    args: list[str] = Field(default_factory=list)
    target: CommandTarget = Field(default_factory=CommandTarget)
    reason: str | None = None
    quiet: bool = False
    raw_text: str = ""
    meta: dict[str, Any] = Field(default_factory=dict)


class CommandResult(BaseModel):
    text: str | None = None
    actions: list[Action] = Field(default_factory=list)
    silent: bool = False
    dry_run: bool = False
    error: str | None = None
    ok: bool = True
    requires_confirmation: bool = False
    confirmation_token: str | None = None
