"""Конфигурация движка из окружения (.env в корне проекта или hacaton/)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(ROOT.parent / ".env", ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    brand_name: str = "EasyContur"
    engine_host: str = "127.0.0.1"
    engine_port: int = 8000
    engine_base_url: str = "http://127.0.0.1:8000"
    internal_service_token: str = "dev-internal-token-change-me"
    database_url: str = "postgresql+asyncpg://postgres@localhost:5432/chat_shield"
    test_database_url: str = "postgresql+asyncpg://postgres@localhost:5432/chat_shield_test"
    redis_url: str = ""
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    public_base_url: str = ""
    public_url: str = "http://localhost:5173"
    secret_key: str = "dev-secret-key-change-me-please-32b=="
    jwt_secret: str = ""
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
    max_bot_token: str = ""
    enable_rdap: bool = False
    rate_limit_anonymous_per_minute: int = 60
    rate_limit_api_key_per_minute: int = 600
    daily_llm_limit_per_org: int = 2000
    suspension_ttl_seconds: int = 172800

    @property
    def public_link_base(self) -> str:
        return (self.public_base_url.strip() or self.public_url.strip()).rstrip("/")

    @property
    def cors_origin_list(self) -> list[str]:
        origins = [item.strip() for item in self.cors_origins.split(",") if item.strip()]
        for raw in (self.public_link_base, self.public_url):
            candidate = raw.strip().rstrip("/")
            if not candidate:
                continue
            parsed = urlsplit(candidate)
            if parsed.scheme in {"http", "https"} and parsed.netloc:
                origin = f"{parsed.scheme}://{parsed.netloc}"
                if origin not in origins:
                    origins.append(origin)
        return origins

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
