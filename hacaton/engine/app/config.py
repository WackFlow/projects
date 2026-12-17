"""Конфигурация движка из окружения (.env в корне проекта или hacaton/)."""

from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

ROOT = Path(__file__).resolve().parents[2]


def verification_mode() -> bool:
    """True when verification/tests must not read implicit .env files."""
    return os.getenv("HACATON_VERIFICATION", "").strip().lower() in {"1", "true", "yes"}


def _normalize_origin(raw: str) -> str | None:
    candidate = raw.strip().rstrip("/")
    if not candidate:
        return None
    if candidate == "*":
        return "*"
    parsed = urlsplit(candidate)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    if parsed.username or parsed.password:
        return None
    return f"{parsed.scheme}://{parsed.netloc}"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        # Pydantic builds the dotenv source before settings_customise_sources runs.
        env_file=None if verification_mode() else (ROOT.parent / ".env", ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        if verification_mode():
            return init_settings, env_settings, file_secret_settings
        return init_settings, env_settings, dotenv_settings, file_secret_settings

    brand_name: str = "EasyContur"
    engine_host: str = "127.0.0.1"
    engine_port: int = 8000
    engine_base_url: str = "http://127.0.0.1:8000"
    internal_service_token: str = "dev-internal-token-change-me"
    database_url: str = "postgresql+asyncpg://postgres@localhost:5432/chat_shield"
    test_database_url: str = "postgresql+asyncpg://postgres@localhost:5432/chat_shield_test"
    redis_url: str = ""
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    space_allowed_origins: str = ""
    allowed_webhook_hosts: str = ""
    public_base_url: str = ""
    public_url: str = "http://localhost:5173"
    secret_key: str = "dev-secret-key-change-me-please-32b=="
    jwt_secret: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_use_tls: bool = True
    llm_provider: str = "nanogpt"
    llm_base_url: str = "https://nano-gpt.com/api/v1"
    llm_model: str = "deepseek/deepseek-chat"
    llm_api_key: str = ""
    llm_max_tokens: int = 400
    llm_timeout_seconds: float = 15.0
    superadmin_telegram_ids: str = ""
    telegram_moderator_bot_token: str = ""
    telegram_config_bot_token: str = ""
    telegram_support_bot_token: str = ""
    telegram_moderator_bot_username: str = "EasyConturMod_bot"
    telegram_config_bot_username: str = "EasyContur_app"
    telegram_support_bot_username: str = "EasyConturHelp_bot"
    bots_dry_run: bool = False
    vk_group_token: str = ""
    vk_group_id: str = ""
    enable_rdap: bool = False
    rate_limit_anonymous_per_minute: int = 60
    rate_limit_api_key_per_minute: int = 600
    daily_llm_limit_per_org: int = 2000
    suspension_ttl_seconds: int = 172800
    db_slow_query_ms: int = 200
    db_partition_months_back: int = 1
    db_partition_months_ahead: int = 3
    db_partition_retention_months: int = 12
    db_maintenance_interval_seconds: int = 3600
    audit_retention_days: int = 365
    action_retention_days: int = 30
    default_max_chats: int = 100
    default_max_events_per_minute: int = 600
    default_max_webhooks: int = 20
    secret_key_ring: str = ""
    session_cookie_secure: bool = True
    session_ttl_days: int = 30
    login_max_attempts: int = 10
    login_lockout_seconds: int = 900
    context_cache_ttl_seconds: int = 1800
    context_redis_url: str = ""
    anonymous_check_per_ip_daily_limit: int = 200
    anonymous_check_global_daily_limit: int = 5000
    demo_per_ip_daily_limit: int = 5
    demo_per_ip_minute_limit: int = 6
    llm_allowed_local_endpoints: str = ""
    require_superadmin_totp: bool = False
    encrypt_sensitive_data: bool = False
    api_key_default_expiry_days: int = 0
    ai_budget_usd: float = 5.0
    llm_input_usd_per_mtok: float = 0.0
    llm_output_usd_per_mtok: float = 0.0
    llm_strong_provider: str = ""
    llm_strong_base_url: str = ""
    llm_strong_model: str = ""
    llm_strong_api_key: str = ""
    llm_strong_input_usd_per_mtok: float = 0.0
    llm_strong_output_usd_per_mtok: float = 0.0
    llm_prompt_version: str = "judge-v1"
    check_deadline_seconds: float = 8.0
    llm_min_deadline_seconds: float = 0.5
    simhash_hamming_radius: int = 12
    simhash_window_seconds: int = 3600
    simhash_shingle_size: int = 3
    tfidf_deflect_threshold: float = 0.35
    appeal_sla_hours: int = 24
    verified_email_domains: str = ""
    invitation_ttl_days: int = 7
    digest_interval_seconds: int = 86400
    digest_period_hours: int = 24
    webhook_breaker_failure_threshold: int = 5
    webhook_breaker_recovery_seconds: int = 60
    webhook_jitter_ratio: float = 0.25
    quick_link_seconds: int = 120
    blast_chat_threshold: int = 3
    blast_window_seconds: int = 300
    max_bot_token: str = ""
    malwarebazaar_auth_key: str = ""
    virustotal_api_key: str = ""
    max_api_base_url: str = "https://platform-api2.max.ru"
    max_webhook_secret: str = ""
    max_profile: str = "moderator"
    max_enabled: bool = True
    metrics_token: str = ""
    watchdog_interval_seconds: int = 60
    webhook_stale_seconds: int = 300
    action_stale_seconds: int = 300

    @property
    def verified_email_domain_list(self) -> list[str]:
        return [
            item.strip().lower().lstrip("@")
            for item in self.verified_email_domains.split(",")
            if item.strip()
        ]

    @property
    def secret_key_ring_list(self) -> list[str]:
        raw = [item.strip() for item in self.secret_key_ring.split(",") if item.strip()]
        if raw:
            return raw
        return [self.secret_key] if self.secret_key else []

    @property
    def public_link_base(self) -> str:
        return (self.public_base_url.strip() or self.public_url.strip()).rstrip("/")

    @property
    def cors_origin_list(self) -> list[str]:
        origins: list[str] = []
        raw_values = [*self.cors_origins.split(","), *self.space_allowed_origins.split(",")]
        for raw in raw_values:
            origin = _normalize_origin(raw)
            if origin and "*" not in origin and origin not in origins:
                origins.append(origin)
        for raw in (self.public_link_base, self.public_url):
            origin = _normalize_origin(raw)
            if origin and "*" not in origin and origin not in origins:
                origins.append(origin)
        return origins

    @property
    def cors_origin_regex(self) -> str:
        patterns: list[str] = []
        raw_values = [*self.cors_origins.split(","), *self.space_allowed_origins.split(",")]
        for raw in raw_values:
            origin = _normalize_origin(raw)
            if not origin or origin == "*" or "*" not in origin:
                continue
            if origin == "http://localhost:*":
                # Browsers omit the default port when serializing Origin.
                pattern = r"^http://localhost(?::[0-9]{1,5})?$"
            elif origin.startswith("https://*.") and origin.count("*") == 1:
                suffix = re.escape(origin.removeprefix("https://*."))
                label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
                pattern = rf"^https://(?:{label}\.)+{suffix}$"
            else:
                continue
            if pattern not in patterns:
                patterns.append(pattern)
        return "|".join(patterns)

    @property
    def allowed_webhook_host_set(self) -> frozenset[str]:
        return frozenset(
            item.strip().lower() for item in self.allowed_webhook_hosts.split(",") if item.strip()
        )

    @property
    def superadmin_ids(self) -> set[int]:
        result: set[int] = set()
        for raw in self.superadmin_telegram_ids.split(","):
            raw = raw.strip()
            if raw.isdigit():
                result.add(int(raw))
        return result


@lru_cache
def get_settings() -> Settings:
    return Settings()
