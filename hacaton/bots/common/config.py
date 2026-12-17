"""Конфигурация ботов из окружения и .env."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MAX_API_BASE = "https://platform-api2.max.ru"


def _verification_mode() -> bool:
    return os.getenv("HACATON_VERIFICATION", "").strip().lower() in {"1", "true", "yes"}


if not _verification_mode():
    load_dotenv(ROOT.parent / ".env")
    load_dotenv(ROOT / ".env")


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def parse_superadmin_ids(raw: str | None) -> tuple[int, ...]:
    """Парсит SUPERADMIN_TELEGRAM_IDS (id через запятую) в кортеж целых."""
    if not raw:
        return ()
    result: list[int] = []
    for chunk in raw.split(","):
        value = chunk.strip()
        if not value:
            continue
        try:
            parsed = int(value)
        except ValueError:
            continue
        if parsed not in result:
            result.append(parsed)
    return tuple(result)


def parse_vk_groups(raw: str | None) -> list[dict[str, object]]:
    """Parse VK_GROUPS: 'group_id:token,group_id2:token2' or 'group_id=token;...'."""
    if not raw:
        return []
    configs: list[dict[str, object]] = []
    seen: set[str] = set()
    for chunk in raw.replace(";", ",").split(","):
        item = chunk.strip()
        if not item:
            continue
        if ":" in item:
            group_id, token = item.split(":", 1)
        elif "=" in item:
            group_id, token = item.split("=", 1)
        else:
            continue
        group_id = group_id.strip()
        token = token.strip()
        if not group_id or not token or group_id in seen:
            continue
        seen.add(group_id)
        configs.append({"org_id": None, "group_id": group_id, "token": token})
    return configs


@dataclass(frozen=True, slots=True)
class BotSettings:
    brand_name: str
    engine_base_url: str
    internal_token: str
    public_url: str
    telegram_moderator_bot_token: str
    telegram_config_bot_token: str
    telegram_support_bot_token: str
    telegram_moderator_bot_username: str
    telegram_config_bot_username: str
    telegram_support_bot_username: str
    bots_dry_run: bool
    vk_group_token: str
    vk_group_id: str
    vk_groups: str
    max_bot_token: str
    superadmin_ids: tuple[int, ...] = ()
    max_api_base_url: str = DEFAULT_MAX_API_BASE
    max_profile: str = "moderator"
    max_enabled: bool = True

    @property
    def internal_headers(self) -> dict[str, str]:
        return {"X-Internal-Token": self.internal_token}


def get_bot_settings() -> BotSettings:
    return BotSettings(
        brand_name=_env("BRAND_NAME", "EasyContur"),
        engine_base_url=_env("ENGINE_BASE_URL", "http://127.0.0.1:8000").rstrip("/"),
        internal_token=_env("INTERNAL_SERVICE_TOKEN", "dev-internal-token-change-me"),
        public_url=(_env("PUBLIC_BASE_URL") or _env("PUBLIC_URL", "http://localhost:5173")).rstrip(
            "/"
        ),
        telegram_moderator_bot_token=_env("TELEGRAM_MODERATOR_BOT_TOKEN"),
        telegram_config_bot_token=_env("TELEGRAM_CONFIG_BOT_TOKEN"),
        telegram_support_bot_token=_env("TELEGRAM_SUPPORT_BOT_TOKEN"),
        telegram_moderator_bot_username=_env(
            "TELEGRAM_MODERATOR_BOT_USERNAME", "EasyConturMod_bot"
        ),
        telegram_config_bot_username=_env("TELEGRAM_CONFIG_BOT_USERNAME", "EasyContur_app"),
        telegram_support_bot_username=_env("TELEGRAM_SUPPORT_BOT_USERNAME", "EasyConturHelp_bot"),
        bots_dry_run=_env("BOTS_DRY_RUN", "false").lower() in {"1", "true", "yes"},
        vk_group_token=_env("VK_GROUP_TOKEN"),
        vk_group_id=_env("VK_GROUP_ID"),
        vk_groups=_env("VK_GROUPS"),
        max_bot_token=_env("MAX_BOT_TOKEN"),
        max_api_base_url=(
            _env("MAX_API_BASE_URL") or _env("MAX_API_BASE") or DEFAULT_MAX_API_BASE
        ).rstrip("/"),
        max_profile=_env("MAX_PROFILE", "moderator").lower(),
        max_enabled=_env("MAX_ENABLED", "true").lower() in {"1", "true", "yes", "on"},
        superadmin_ids=parse_superadmin_ids(_env("SUPERADMIN_TELEGRAM_IDS")),
    )
