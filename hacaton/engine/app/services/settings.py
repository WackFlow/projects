"""Сервис настроек платформы/организаций и разрешение LLM-конфигурации."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.security import decrypt_secret, encrypt_secret
from app.models.entities import Organization, PlatformSetting


@dataclass(slots=True)
class LLMConfig:
    provider: str
    base_url: str
    model: str
    api_key: str
    max_tokens: int
    timeout_seconds: float
    enabled: bool
    daily_limit: int


async def get_setting(
    session: AsyncSession, key: str, default: dict[str, Any] | None = None
) -> dict[str, Any]:
    row = await session.get(PlatformSetting, key)
    if row is None or not isinstance(row.value, dict):
        return dict(default or {})
    return dict(row.value)


async def set_setting(session: AsyncSession, key: str, value: dict[str, Any]) -> None:
    row = await session.get(PlatformSetting, key)
    if row is None:
        session.add(PlatformSetting(key=key, value=value))
    else:
        row.value = value
    await session.flush()


def default_llm_settings() -> dict[str, Any]:
    settings = get_settings()
    return {
        "provider": settings.llm_provider,
        "base_url": settings.llm_base_url,
        "model": settings.llm_model,
        "api_key_enc": encrypt_secret(settings.llm_api_key) if settings.llm_api_key else "",
        "max_tokens": settings.llm_max_tokens,
        "timeout_seconds": settings.llm_timeout_seconds,
        "enabled": True,
        "daily_limit": settings.daily_llm_limit_per_org,
    }


async def get_llm_config(
    session: AsyncSession,
    org_id: int | None = None,
) -> LLMConfig:
    settings = get_settings()
    platform_cfg = {**default_llm_settings(), **await get_setting(session, "llm", {})}
    provider = str(platform_cfg.get("provider", settings.llm_provider))
    base_url = str(platform_cfg.get("base_url", settings.llm_base_url))
    model = str(platform_cfg.get("model", settings.llm_model))
    api_key = decrypt_secret(str(platform_cfg.get("api_key_enc", ""))) or settings.llm_api_key
    max_tokens = int(platform_cfg.get("max_tokens", settings.llm_max_tokens))
    timeout_seconds = float(platform_cfg.get("timeout_seconds", settings.llm_timeout_seconds))
    enabled = bool(platform_cfg.get("enabled", True))
    daily_limit = int(platform_cfg.get("daily_limit", settings.daily_llm_limit_per_org))

    if org_id is not None:
        org = await session.get(Organization, org_id)
        if org is not None:
            provider = org.llm_provider or provider
            base_url = org.llm_base_url or base_url
            model = org.llm_model or model
            org_key = decrypt_secret(org.llm_api_key_enc or "")
            api_key = org_key or api_key
            if org.llm_daily_limit is not None:
                daily_limit = org.llm_daily_limit
            if not org.llm_enabled:
                enabled = False
    return LLMConfig(
        provider=provider,
        base_url=base_url,
        model=model,
        api_key=api_key,
        max_tokens=max_tokens,
        timeout_seconds=timeout_seconds,
        enabled=enabled,
        daily_limit=daily_limit,
    )


async def is_approval_required(session: AsyncSession) -> bool:
    data = await get_setting(session, "platform", {})
    return bool(data.get("approval_required", False))


async def get_brand_name(session: AsyncSession) -> str:
    data = await get_setting(session, "platform", {})
    return str(data.get("brand_name") or get_settings().brand_name)


def mask_org_secret(org: Organization) -> bool:
    return bool(org.llm_api_key_enc)


async def get_blacklist_values(
    session: AsyncSession,
    *,
    org_id: int | None,
    network_id: int | None,
    kinds: tuple[str, ...] = ("domain",),
) -> frozenset[str]:
    from app.models.entities import BlacklistEntry

    stmt = select(BlacklistEntry).where(BlacklistEntry.kind.in_(kinds))
    rows = (await session.execute(stmt)).scalars().all()
    values: set[str] = set()
    for row in rows:
        if (
            row.scope == "platform"
            or (row.scope == "org" and org_id is not None and row.org_id == org_id)
            or (row.scope == "network" and network_id is not None and row.network_id == network_id)
        ):
            values.add(row.value.lower())
    return frozenset(values)
