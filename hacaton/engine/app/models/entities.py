"""SQLAlchemy-модели платформы."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy import text as sa_text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def utcnow() -> datetime:
    return datetime.now(UTC)


DEFAULT_CONTENT_FILTERS: dict[str, Any] = {
    "forwards": False,
    "channel_posts": False,
    "stickers": False,
    "links": False,
    "auto_unpin_channel_comments": False,
    "sticker_packs": [],
}

DEFAULT_FACE_CONTROL: dict[str, Any] = {
    "enabled": False,
    "captcha_enabled": False,
    "block_folder_invites": False,
    "captcha_timeout_seconds": 120,
    "medium_threshold": 40,
    "high_threshold": 70,
    "external_check_enabled": False,
    "external_providers": ["cas"],
}

DEFAULT_JOIN_REQUESTS: dict[str, Any] = {
    "mode": "auto",
    "delay_minutes": 5,
}


def default_content_filters() -> dict[str, Any]:
    return {
        **DEFAULT_CONTENT_FILTERS,
        "sticker_packs": [],
    }


def default_face_control() -> dict[str, Any]:
    return {
        **DEFAULT_FACE_CONTROL,
        "external_providers": ["cas"],
    }


def default_join_requests() -> dict[str, Any]:
    return dict(DEFAULT_JOIN_REQUESTS)


class Base(DeclarativeBase):
    pass


class IngressReceipt(Base):
    __tablename__ = "ingress_receipts"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    result: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class AntivirusVerdict(Base):
    __tablename__ = "antivirus_verdicts"

    provider: Mapped[str] = mapped_column(String(20), primary_key=True)
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    malicious: Mapped[bool] = mapped_column(Boolean)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class Organization(Base):
    __tablename__ = "organizations"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'demo')",
            name="ck_organizations_status",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    status: Mapped[str] = mapped_column(
        String(20), default="pending", server_default=text("'pending'")
    )
    owner_user_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "users.id",
            name="fk_organizations_owner_user_id",
            ondelete="SET NULL",
            use_alter=True,
        )
    )
    webhook_url: Mapped[str | None] = mapped_column(String(500))
    webhook_secret: Mapped[str | None] = mapped_column(String(120))
    llm_provider: Mapped[str | None] = mapped_column(String(50))
    llm_base_url: Mapped[str | None] = mapped_column(String(300))
    llm_model: Mapped[str | None] = mapped_column(String(120))
    llm_api_key_enc: Mapped[str | None] = mapped_column(Text)
    byok_key_enc: Mapped[str | None] = mapped_column(Text)
    byok_provider: Mapped[str | None] = mapped_column(String(50))
    byok_text_model: Mapped[str | None] = mapped_column(String(120))
    byok_vision_model: Mapped[str | None] = mapped_column(String(120))
    byok_stt_model: Mapped[str | None] = mapped_column(String(120))
    llm_daily_limit: Mapped[int | None] = mapped_column(Integer)
    llm_max_tokens: Mapped[int | None] = mapped_column(Integer)
    llm_timeout_seconds: Mapped[float | None] = mapped_column(Float)
    llm_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    incident_retention_days: Mapped[int] = mapped_column(
        Integer, default=30, server_default=text("30")
    )
    llm_daily_token_limit: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    llm_daily_usd_limit_micros: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0")
    )
    llm_prompt_version: Mapped[str | None] = mapped_column(String(80), nullable=True)
    llm_strong_provider: Mapped[str | None] = mapped_column(String(50), nullable=True)
    llm_strong_base_url: Mapped[str | None] = mapped_column(String(300), nullable=True)
    llm_strong_model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    llm_strong_api_key_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    llm_strong_input_cost_per_million_micros: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0")
    )
    llm_strong_output_cost_per_million_micros: Mapped[int] = mapped_column(
        Integer, default=0, server_default=text("0")
    )
    max_chats: Mapped[int] = mapped_column(Integer, default=100, server_default=text("100"))
    max_events_per_minute: Mapped[int] = mapped_column(
        Integer, default=600, server_default=text("600")
    )
    max_webhooks: Mapped[int] = mapped_column(Integer, default=20, server_default=text("20"))
    max_messages_per_day: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    plan: Mapped[str] = mapped_column(String(20), default="trial", server_default=text("'trial'"))
    trial_ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    verified_domain: Mapped[str | None] = mapped_column(String(200), nullable=True)
    shadow_mode: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    digest_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    digest_last_sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    vk_group_id: Mapped[str | None] = mapped_column(String(60))
    vk_group_token_enc: Mapped[str | None] = mapped_column(Text)
    vk_callback_secret_enc: Mapped[str] = mapped_column(Text, default="", server_default=text("''"))
    vk_confirmation_code_enc: Mapped[str] = mapped_column(
        Text, default="", server_default=text("''")
    )
    max_bot_token_enc: Mapped[str | None] = mapped_column(Text)
    virustotal_api_key_enc: Mapped[str | None] = mapped_column(Text)
    tgstat_api_key_enc: Mapped[str] = mapped_column(Text, default="", server_default=text("''"))
    analytics_settings: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=dict, server_default=text("'{}'::json")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str | None] = mapped_column(String(255), unique=True)
    password_hash: Mapped[str | None] = mapped_column(String(255))
    name: Mapped[str] = mapped_column(String(200), default="")
    telegram_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    telegram_username: Mapped[str | None] = mapped_column(String(120))
    is_superadmin: Mapped[bool] = mapped_column(Boolean, default=False)
    totp_secret_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    totp_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    totp_last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    email_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    active_org_id: Mapped[int | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuthOtp(Base):
    __tablename__ = "auth_otp"

    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    purpose: Mapped[str] = mapped_column(String(16), primary_key=True)
    digest: Mapped[str | None] = mapped_column(String(128))
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0)


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (UniqueConstraint("org_id", "user_id", name="uq_membership_org_user"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(20), default="owner")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Network(Base):
    __tablename__ = "networks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(String(500), default="", server_default=text("''"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Chat(Base):
    __tablename__ = "chats"
    __table_args__ = (
        UniqueConstraint("platform", "external_id", name="uq_chat_platform_external"),
        Index("ix_chats_org_id_id", "org_id", "id"),
        Index("ix_chats_org_status", "org_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    platform: Mapped[str] = mapped_column(String(30), default="telegram")
    external_id: Mapped[str] = mapped_column(String(120))
    title: Mapped[str | None] = mapped_column(String(300))
    mode: Mapped[str] = mapped_column(String(20), default="review")
    shadow_mode: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    bot_permissions: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="active")
    network_id: Mapped[int | None] = mapped_column(ForeignKey("networks.id", ondelete="SET NULL"))
    log_chat_id: Mapped[str | None] = mapped_column(String(120))
    policy_version: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
    settings: Mapped[ChatSettings | None] = relationship(
        back_populates="chat", uselist=False, cascade="all, delete-orphan"
    )


class ChatRank(Base):
    __tablename__ = "chat_ranks"
    __table_args__ = (
        CheckConstraint(
            "rank IN ('helper', 'moderator', 'senior', 'admin', 'director')",
            name="ck_chat_ranks_rank",
        ),
        Index("ix_chat_ranks_panel", "platform_user_id", "panel_owner_id"),
    )

    chat_id: Mapped[int] = mapped_column(
        ForeignKey("chats.id", ondelete="CASCADE"), primary_key=True
    )
    platform_user_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    rank: Mapped[str] = mapped_column(String(20))
    panel_owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    panel_rank: Mapped[str | None] = mapped_column(String(20))


class ChatSettings(Base):
    __tablename__ = "chat_settings"

    chat_id: Mapped[int] = mapped_column(
        ForeignKey("chats.id", ondelete="CASCADE"), primary_key=True
    )
    review_threshold: Mapped[int] = mapped_column(Integer, default=40)
    block_threshold: Mapped[int] = mapped_column(Integer, default=70)
    enabled_categories: Mapped[list[str]] = mapped_column(
        JSON,
        default=lambda: ["PHISHING", "RECRUITMENT", "SCAM", "SPAM", "TOXICITY", "RULES"],
    )
    custom_rules_text: Mapped[str] = mapped_column(Text, default="")
    welcome_text: Mapped[str] = mapped_column(Text, default="")
    rules_text: Mapped[str] = mapped_column(Text, default="")
    stop_words: Mapped[list[str]] = mapped_column(JSON, default=list)
    punishment_matrix: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON,
        default=lambda: [
            {"strike": 1, "action": "warn"},
            {"strike": 2, "action": "mute", "minutes": 60},
            {"strike": 3, "action": "ban"},
        ],
    )
    link_policy: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        default=lambda: {
            "allow_invites": False,
            "deny_shorteners": True,
            "deny_new_domains": False,
        },
    )
    antiraid: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        default=lambda: {
            "enabled": False,
            "joins_per_minute": 10,
            "duplicate_threshold": 3,
            "action": "restrict",
        },
    )
    admins: Mapped[list[str]] = mapped_column(JSON, default=list)
    whitelist: Mapped[list[str]] = mapped_column(JSON, default=list)
    lockdown: Mapped[bool] = mapped_column(Boolean, default=False)
    night_snapshot: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=dict, server_default=text("'{}'::json")
    )
    advanced: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=dict, server_default=text("'{}'::json")
    )
    content_filters: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=default_content_filters, server_default=text("'{}'::json")
    )
    face_control: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=default_face_control, server_default=text("'{}'::json")
    )
    join_requests: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=default_join_requests, server_default=text("'{}'::json")
    )
    lols_api_key_enc: Mapped[str] = mapped_column(Text, default="", server_default=text("''"))
    ro_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    chat: Mapped[Chat] = relationship(back_populates="settings")


class PolicyVersion(Base):
    __tablename__ = "policy_versions"
    __table_args__ = (UniqueConstraint("chat_id", "version", name="uq_policy_chat_version"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Incident(Base):
    __tablename__ = "incidents"
    __table_args__ = (
        UniqueConstraint(
            "chat_id",
            "platform",
            "message_id",
            "message_revision",
            name="uq_incident_chat_message_revision",
        ),
        Index("ix_incidents_org_created_id", "org_id", "created_at", "id"),
        Index(
            "ix_incidents_org_verdict_partial",
            "org_id",
            "created_at",
            postgresql_where=text("verdict = 'block'"),
        ),
        Index("ix_incidents_created_at_brin", "created_at", postgresql_using="brin"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    chat_id: Mapped[int | None] = mapped_column(ForeignKey("chats.id", ondelete="SET NULL"))
    platform: Mapped[str] = mapped_column(String(30), default="telegram")
    external_chat_id: Mapped[str] = mapped_column(String(120), default="")
    message_id: Mapped[str | None] = mapped_column(String(120))
    message_revision: Mapped[str | None] = mapped_column(String(64), index=True)
    platform_user_id: Mapped[str | None] = mapped_column(String(120))
    username: Mapped[str | None] = mapped_column(String(120))
    text: Mapped[str] = mapped_column(Text, default="")
    verdict: Mapped[str] = mapped_column(String(30), default="allow")
    action_taken: Mapped[str] = mapped_column(String(40), default="")
    category: Mapped[str | None] = mapped_column(String(40))
    categories: Mapped[list[str]] = mapped_column(JSON, default=list)
    score: Mapped[int] = mapped_column(Integer, default=0)
    findings: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    trace: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    actions: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    source: Mapped[str] = mapped_column(String(20), default="new")
    status: Mapped[str] = mapped_column(String(20), default="auto")
    reason_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    dry_run: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa_text("false"))
    simhash: Mapped[str | None] = mapped_column(String(16), nullable=True)
    cluster_id: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    llm_provider: Mapped[str | None] = mapped_column(String(60), nullable=True)
    llm_model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    llm_tier: Mapped[str | None] = mapped_column(String(20), nullable=True)
    llm_prompt_version: Mapped[str | None] = mapped_column(String(80), nullable=True)
    llm_prompt_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default=sa_text("0"))
    llm_completion_tokens: Mapped[int] = mapped_column(
        Integer, default=0, server_default=sa_text("0")
    )
    llm_cost_micros: Mapped[int] = mapped_column(Integer, default=0, server_default=sa_text("0"))
    meta_json: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=dict, server_default=sa_text("'{}'::json")
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )


def new_idempotency_key() -> str:
    return f"act-{uuid.uuid4().hex}"


class ActionExecution(Base):
    __tablename__ = "action_executions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'in_progress', 'completed', 'dead')",
            name="ck_action_executions_status",
        ),
        Index("ix_action_executions_org_created_id", "org_id", "created_at", "id"),
        Index(
            "ix_action_executions_pending_next",
            "platform",
            "next_attempt_at",
            "id",
            postgresql_where=text("status = 'pending'"),
        ),
        Index(
            "ix_action_executions_dead_org",
            "org_id",
            "dead_at",
            postgresql_where=text("status = 'dead'"),
        ),
        Index("ix_action_executions_created_at_brin", "created_at", postgresql_using="brin"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), index=True)
    incident_id: Mapped[int | None] = mapped_column(
        ForeignKey("incidents.id", ondelete="CASCADE"), nullable=True, index=True
    )
    platform: Mapped[str] = mapped_column(String(30), default="telegram")
    external_chat_id: Mapped[str] = mapped_column(String(120), default="")
    message_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    action_type: Mapped[str] = mapped_column(String(40))
    verdict: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    attempt: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    result: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    ok: Mapped[bool] = mapped_column(Boolean, default=False)
    idempotency_key: Mapped[str] = mapped_column(
        String(80), default=new_idempotency_key, unique=True, index=True
    )
    status: Mapped[str] = mapped_column(
        String(20), default="pending", server_default=text("'pending'"), index=True
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    claim_generation: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    max_attempts: Mapped[int] = mapped_column(Integer, default=5, server_default=text("5"))
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    dead_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    diagnostics: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=dict, server_default=text("'{}'::json")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )


class ActionRateBucket(Base):
    __tablename__ = "action_rate_buckets"

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    tokens: Mapped[float] = mapped_column(Float, default=0.0, server_default=text("0"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, server_default=sa_text("now()")
    )


class UserActivity(Base):
    __tablename__ = "user_activity"
    __table_args__ = (
        UniqueConstraint("chat_id", "platform_user_id", name="uq_activity_chat_user"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), index=True)
    platform_user_id: Mapped[str] = mapped_column(String(120))
    username: Mapped[str | None] = mapped_column(String(120))
    messages_count: Mapped[int] = mapped_column(Integer, default=0)
    clean_messages: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    warnings_count: Mapped[int] = mapped_column(Integer, default=0)
    strikes_count: Mapped[int] = mapped_column(Integer, default=0)
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Strike(Base):
    __tablename__ = "strikes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), index=True)
    platform_user_id: Mapped[str] = mapped_column(String(120), index=True)
    incident_id: Mapped[int | None] = mapped_column(ForeignKey("incidents.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(20), default="warn")
    reason: Mapped[str] = mapped_column(Text, default="")
    duration_minutes: Mapped[int | None] = mapped_column(Integer)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ApiKey(Base):
    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(200), default="")
    key_prefix: Mapped[str] = mapped_column(String(20), default="")
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    scopes: Mapped[list[str]] = mapped_column(JSON, default=lambda: ["check", "ingest"])
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    per_minute_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    rotated_from_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_log"
    __table_args__ = (
        Index("ix_audit_log_org_id_id", "org_id", "id"),
        Index("ix_audit_log_created_at_brin", "created_at", postgresql_using="brin"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[int | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    actor_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    actor_type: Mapped[str] = mapped_column(String(20), default="user")
    action: Mapped[str] = mapped_column(String(120))
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )


class PlatformSetting(Base):
    __tablename__ = "platform_settings"

    key: Mapped[str] = mapped_column(String(120), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class BlacklistEntry(Base):
    __tablename__ = "blacklist"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scope: Mapped[str] = mapped_column(String(20), default="platform")
    org_id: Mapped[int | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    network_id: Mapped[int | None] = mapped_column(ForeignKey("networks.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(20), default="domain")
    value: Mapped[str] = mapped_column(String(300), index=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Webhook(Base):
    __tablename__ = "webhooks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    network_id: Mapped[int | None] = mapped_column(
        ForeignKey("networks.id", ondelete="SET NULL"), nullable=True, index=True
    )
    name: Mapped[str] = mapped_column(String(200), default="", server_default=text("''"))
    url: Mapped[str] = mapped_column(String(500))
    secret_enc: Mapped[str] = mapped_column(Text, default="", server_default=text("''"))
    secret_secondary_enc: Mapped[str] = mapped_column(Text, default="", server_default=text("''"))
    schema_version: Mapped[str] = mapped_column(
        String(10), default="1.0", server_default=text("'1.0'")
    )
    preset: Mapped[str] = mapped_column(
        String(20), default="generic", server_default=text("'generic'")
    )
    events: Mapped[list[str]] = mapped_column(JSON, default=lambda: ["incident"])
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class WebhookDelivery(Base):
    __tablename__ = "webhook_deliveries"
    __table_args__ = (
        Index("ix_webhook_deliveries_org_id_id", "org_id", "id"),
        Index(
            "ix_webhook_deliveries_pending_next",
            "next_attempt_at",
            "id",
            postgresql_where=text("status = 'pending'"),
        ),
        Index("ix_webhook_deliveries_created_at_brin", "created_at", postgresql_using="brin"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    webhook_id: Mapped[int] = mapped_column(
        ForeignKey("webhooks.id", ondelete="CASCADE"), index=True
    )
    org_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    event: Mapped[str] = mapped_column(String(40), default="incident")
    target_host: Mapped[str] = mapped_column(String(255), default="")
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, server_default=text("3"))
    http_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str] = mapped_column(String(300), default="", server_default=text("''"))
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=dict, server_default=text("'{}'::json")
    )
    payload_archive: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=dict, server_default=text("'{}'::json")
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    next_attempt_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class Ticket(Base):
    __tablename__ = "tickets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[int | None] = mapped_column(ForeignKey("organizations.id", ondelete="SET NULL"))
    chat_id: Mapped[int | None] = mapped_column(ForeignKey("chats.id", ondelete="SET NULL"))
    incident_id: Mapped[int | None] = mapped_column(ForeignKey("incidents.id", ondelete="SET NULL"))
    platform: Mapped[str] = mapped_column(String(30), default="telegram")
    platform_user_id: Mapped[str | None] = mapped_column(String(120))
    username: Mapped[str | None] = mapped_column(String(120))
    subject: Mapped[str] = mapped_column(String(300), default="")
    text: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="open")
    answer: Mapped[str | None] = mapped_column(Text)
    answer_delivered: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AuthSession(Base):
    __tablename__ = "auth_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(500), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ChatDailyStat(Base):
    __tablename__ = "chat_daily_stats"
    __table_args__ = (UniqueConstraint("chat_id", "day", name="uq_stat_chat_day"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), index=True)
    org_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    day: Mapped[str] = mapped_column(String(10))
    messages_total: Mapped[int] = mapped_column(Integer, default=0)
    incidents_total: Mapped[int] = mapped_column(Integer, default=0)
    llm_calls: Mapped[int] = mapped_column(Integer, default=0)
    tokens_saved: Mapped[int] = mapped_column(Integer, default=0)
    llm_cached_calls: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    llm_skipped_calls: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    llm_limit_skips: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    llm_failed_calls: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    llm_prompt_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    llm_completion_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    llm_cost_micros: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    llm_deflected_calls: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    clusters_total: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    # Keep private hourly counters out of category totals and legacy API responses.
    counters: Mapped[dict[str, Any]] = mapped_column("categories", JSON, default=dict)

    @property
    def categories(self) -> dict[str, int]:
        return {k: v for k, v in (self.counters or {}).items() if not k.startswith("_")}

    @categories.setter
    def categories(self, values: dict[str, int]) -> None:
        private = {k: v for k, v in (self.counters or {}).items() if k.startswith("_")}
        self.counters = {**values, **private}


class LlmUsageDaily(Base):
    __tablename__ = "llm_usage_daily"
    __table_args__ = (UniqueConstraint("org_id", "day", name="uq_llm_usage_org_day"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    day: Mapped[str] = mapped_column(String(10))
    llm_calls: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    llm_cached_calls: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    llm_skipped_calls: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    llm_limit_skips: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    llm_failed_calls: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    llm_prompt_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    llm_completion_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    llm_cost_micros: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    llm_deflected_calls: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    tokens_saved: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class LlmSpendDaily(Base):
    __tablename__ = "llm_spend_daily"
    __table_args__ = (
        UniqueConstraint("scope_type", "scope_id", "day", name="uq_llm_spend_scope_day"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scope_type: Mapped[str] = mapped_column(String(20), default="org")
    scope_id: Mapped[int] = mapped_column(Integer, default=0)
    day: Mapped[str] = mapped_column(String(10), index=True)
    platform_cost_micros: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    byok_cost_micros: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    total_cost_micros: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    requests: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class LlmRequestLedger(Base):
    __tablename__ = "llm_request_ledger"
    __table_args__ = (UniqueConstraint("idempotency_key", name="uq_llm_request_ledger_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(220), nullable=True)
    org_id: Mapped[int | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True, index=True
    )
    chat_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    provider: Mapped[str] = mapped_column(String(60), default="")
    model: Mapped[str] = mapped_column(String(120), default="")
    tier: Mapped[str] = mapped_column(String(20), default="fast")
    prompt_version: Mapped[str] = mapped_column(String(80), default="")
    status: Mapped[str] = mapped_column(String(30), default="ok")
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_micros: Mapped[int] = mapped_column(Integer, default=0)
    is_byok: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    decision: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class IncidentAppeal(Base):
    __tablename__ = "incident_appeals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    incident_id: Mapped[int] = mapped_column(Integer, index=True)
    kind: Mapped[str] = mapped_column(String(20), default="appeal")
    label: Mapped[str | None] = mapped_column(String(30), nullable=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="open")
    sla_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class PlatformIdentity(Base):
    __tablename__ = "platform_identities"
    __table_args__ = (
        UniqueConstraint(
            "org_id", "platform", "platform_user_id", name="uq_platform_identity_account"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    identity_key: Mapped[str] = mapped_column(String(80), index=True)
    platform: Mapped[str] = mapped_column(String(20))
    platform_user_id: Mapped[str] = mapped_column(String(120))
    username: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_by_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Invitation(Base):
    __tablename__ = "invitations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(30), default="member")
    org_id: Mapped[int | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True, index=True
    )
    email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    role: Mapped[str] = mapped_column(String(20), default="viewer")
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    token_prefix: Mapped[str] = mapped_column(String(16), default="")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    accepted_by_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_by_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    note: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class DigestRun(Base):
    __tablename__ = "digest_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AnalyticsMetric(Base):
    __tablename__ = "analytics_metrics"
    __table_args__ = (
        UniqueConstraint("org_id", "source", "day", name="uq_analytics_org_source_day"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    source: Mapped[str] = mapped_column(String(30), default="manual")
    day: Mapped[str] = mapped_column(String(10), index=True)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )


class TelegramNotification(Base):
    __tablename__ = "telegram_notifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    telegram_id: Mapped[int] = mapped_column(BigInteger, index=True)
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    org_id: Mapped[int | None] = mapped_column(
        ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    kind: Mapped[str] = mapped_column(String(40), default="org_pending")
    text: Mapped[str] = mapped_column(Text, default="")
    buttons: Mapped[list[list[dict[str, str]]]] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default=sa_text("0"))
    error: Mapped[str] = mapped_column(String(500), default="", server_default=sa_text("''"))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, index=True
    )


class AuthToken(Base):
    __tablename__ = "auth_tokens"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    kind: Mapped[str] = mapped_column(String(30))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    org_id: Mapped[int | None] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AudienceEvent(Base):
    __tablename__ = "audience_events"
    __table_args__ = (
        Index("ix_audience_events_org_joined_id", "org_id", "joined_at", "id"),
        Index("ix_audience_events_created_at_brin", "created_at", postgresql_using="brin"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), index=True)
    platform: Mapped[str] = mapped_column(String(30), default="telegram")
    external_chat_id: Mapped[str] = mapped_column(String(120), default="")
    platform_user_id: Mapped[str] = mapped_column(String(120), index=True)
    username: Mapped[str | None] = mapped_column(String(120), nullable=True)
    invite_link: Mapped[str | None] = mapped_column(String(500), nullable=True, index=True)
    via_chat_folder_invite_link: Mapped[bool] = mapped_column(Boolean, default=False)
    risk_score: Mapped[int] = mapped_column(Integer, default=0)
    risk_factors: Mapped[list[Any]] = mapped_column(JSON, default=list)
    event_type: Mapped[str] = mapped_column(String(30), default="join")
    status: Mapped[str] = mapped_column(String(20), default="joined")
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    rolled_back_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class JoinRequest(Base):
    __tablename__ = "join_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), index=True)
    platform: Mapped[str] = mapped_column(String(30), default="telegram")
    platform_user_id: Mapped[str] = mapped_column(String(120), index=True)
    username: Mapped[str | None] = mapped_column(String(120), nullable=True)
    invite_link: Mapped[str | None] = mapped_column(String(500), nullable=True)
    risk_score: Mapped[int] = mapped_column(Integer, default=0)
    risk_factors: Mapped[list[Any]] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    mode: Mapped[str] = mapped_column(String(20), default="auto")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    available_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class CaptchaChallenge(Base):
    __tablename__ = "captcha_challenges"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[int] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    chat_id: Mapped[int] = mapped_column(ForeignKey("chats.id", ondelete="CASCADE"), index=True)
    platform: Mapped[str] = mapped_column(String(30), default="telegram")
    platform_user_id: Mapped[str] = mapped_column(String(120), index=True)
    username: Mapped[str | None] = mapped_column(String(120), nullable=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    risk_score: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
