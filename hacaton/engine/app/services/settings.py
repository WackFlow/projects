"""Сервис настроек платформы/организаций и разрешение LLM-конфигурации."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.security import decrypt_secret, encrypt_secret
from app.models.entities import Organization, PlatformSetting
from app.services.byok import BASE_URLS, saved_key


@dataclass(slots=True)
class LLMConfig:
    provider: str
    base_url: str
    model: str
    api_key: str = field(repr=False)
    max_tokens: int
    timeout_seconds: float
    enabled: bool
    daily_limit: int
    daily_token_limit: int = 0
    input_cost_per_million_micros: int = 0
    output_cost_per_million_micros: int = 0
    prompt_version: str = "judge-v1"
    is_byok: bool = False
    strong_provider: str = ""
    strong_base_url: str = ""
    strong_model: str = ""
    strong_api_key: str = field(default="", repr=False)
    strong_input_cost_per_million_micros: int = 0
    strong_output_cost_per_million_micros: int = 0
    daily_usd_limit_micros: int = 0
    strong_prompt_version: str = ""
    vision_model: str | None = None
    stt_model: str | None = None
    byok_org_id: int | None = None

    def for_tier(self, tier: str) -> LLMConfig:
        if tier != "strong" or not (self.strong_model or self.strong_provider):
            return self
        return LLMConfig(
            provider=self.strong_provider or self.provider,
            base_url=self.strong_base_url or self.base_url,
            model=self.strong_model or self.model,
            api_key=self.strong_api_key
            or (
                self.api_key
                if not self.strong_base_url or self.strong_base_url == self.base_url
                else ""
            ),
            max_tokens=self.max_tokens,
            timeout_seconds=self.timeout_seconds,
            enabled=self.enabled,
            daily_limit=self.daily_limit,
            daily_token_limit=self.daily_token_limit,
            input_cost_per_million_micros=(
                self.strong_input_cost_per_million_micros
                if self.strong_input_cost_per_million_micros > 0
                else self.input_cost_per_million_micros
            ),
            output_cost_per_million_micros=(
                self.strong_output_cost_per_million_micros
                if self.strong_output_cost_per_million_micros > 0
                else self.output_cost_per_million_micros
            ),
            prompt_version=self.prompt_version,
            is_byok=self.is_byok,
            strong_provider=self.strong_provider,
            strong_base_url=self.strong_base_url,
            strong_model=self.strong_model,
            strong_api_key=self.strong_api_key,
            strong_input_cost_per_million_micros=self.strong_input_cost_per_million_micros,
            strong_output_cost_per_million_micros=self.strong_output_cost_per_million_micros,
            daily_usd_limit_micros=self.daily_usd_limit_micros,
        )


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
        "daily_token_limit": 0,
        "input_cost_per_million_micros": round(settings.llm_input_usd_per_mtok * 1_000_000),
        "output_cost_per_million_micros": round(settings.llm_output_usd_per_mtok * 1_000_000),
        "prompt_version": settings.llm_prompt_version,
        "strong_provider": settings.llm_strong_provider,
        "strong_base_url": settings.llm_strong_base_url,
        "strong_model": settings.llm_strong_model,
        "strong_api_key_enc": (
            encrypt_secret(settings.llm_strong_api_key) if settings.llm_strong_api_key else ""
        ),
        "strong_input_cost_per_million_micros": round(
            settings.llm_strong_input_usd_per_mtok * 1_000_000
        ),
        "strong_output_cost_per_million_micros": round(
            settings.llm_strong_output_usd_per_mtok * 1_000_000
        ),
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
    daily_token_limit = int(platform_cfg.get("daily_token_limit", 0) or 0)
    input_cost = int(platform_cfg.get("input_cost_per_million_micros", 0) or 0)
    output_cost = int(platform_cfg.get("output_cost_per_million_micros", 0) or 0)
    prompt_version = str(platform_cfg.get("prompt_version") or settings.llm_prompt_version)
    strong_provider = str(platform_cfg.get("strong_provider", "") or "")
    strong_base_url = str(platform_cfg.get("strong_base_url", "") or "")
    strong_model = str(platform_cfg.get("strong_model", "") or "")
    strong_api_key = decrypt_secret(str(platform_cfg.get("strong_api_key_enc", "")))
    strong_input_cost = int(platform_cfg.get("strong_input_cost_per_million_micros", 0) or 0)
    strong_output_cost = int(platform_cfg.get("strong_output_cost_per_million_micros", 0) or 0)
    is_byok = False
    vision_model = stt_model = None
    byok_org_id = None
    daily_usd_limit_micros = int(platform_cfg.get("daily_usd_limit_micros", 0) or 0)

    if org_id is not None:
        org = await session.get(Organization, org_id)
        if org is not None:
            provider = org.llm_provider or provider
            # Never forward managed credentials to an organization-specified destination.
            if org.llm_base_url and org.llm_base_url != base_url:
                api_key = ""
                if not strong_base_url:
                    strong_api_key = ""
            base_url = org.llm_base_url or base_url
            model = org.llm_model or model
            org_key = decrypt_secret(org.llm_api_key_enc or "")
            if org_key:
                api_key = org_key
                is_byok = True
            if org.llm_prompt_version:
                prompt_version = org.llm_prompt_version
            if org.llm_strong_provider:
                strong_provider = org.llm_strong_provider
            if org.llm_strong_base_url:
                if org.llm_strong_base_url != (strong_base_url or base_url):
                    strong_api_key = ""
                strong_base_url = org.llm_strong_base_url
            if org.llm_strong_model:
                strong_model = org.llm_strong_model
            if org.llm_strong_input_cost_per_million_micros:
                strong_input_cost = int(org.llm_strong_input_cost_per_million_micros)
            if org.llm_strong_output_cost_per_million_micros:
                strong_output_cost = int(org.llm_strong_output_cost_per_million_micros)
            org_strong_key = decrypt_secret(org.llm_strong_api_key_enc or "")
            if org_strong_key:
                strong_api_key = org_strong_key
            if org.llm_daily_limit is not None:
                daily_limit = int(org.llm_daily_limit)
            if org.llm_daily_token_limit is not None:
                daily_token_limit = int(org.llm_daily_token_limit)
            if org.llm_daily_usd_limit_micros:
                daily_usd_limit_micros = int(org.llm_daily_usd_limit_micros)
            if org.llm_max_tokens is not None:
                max_tokens = int(org.llm_max_tokens)
            if org.llm_timeout_seconds is not None:
                timeout_seconds = float(org.llm_timeout_seconds)
            if not org.llm_enabled:
                enabled = False
            if org.is_demo:
                enabled = False
            if org.byok_key_enc is not None or org.byok_provider is not None:
                # Replace the entire route atomically, including the ambiguous/strong tier.
                # A broken credential must not silently bill another provider or tenant.
                enabled = enabled and org.status == "approved" and provider.lower() != "disabled"
                provider = org.byok_provider or ""
                base_url = BASE_URLS.get(provider, "")
                model = org.byok_text_model or ""
                api_key = saved_key(org.byok_key_enc)
                strong_provider = strong_base_url = strong_model = strong_api_key = ""
                vision_model = org.byok_vision_model
                stt_model = org.byok_stt_model
                byok_org_id = org.id
                is_byok = True
                enabled = enabled and bool(base_url and model and api_key)
    if provider.strip().lower() == "disabled":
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
        daily_token_limit=daily_token_limit,
        input_cost_per_million_micros=input_cost,
        output_cost_per_million_micros=output_cost,
        prompt_version=prompt_version,
        is_byok=is_byok,
        vision_model=vision_model,
        stt_model=stt_model,
        byok_org_id=byok_org_id,
        strong_provider=strong_provider,
        strong_base_url=strong_base_url,
        strong_model=strong_model,
        strong_api_key=strong_api_key,
        strong_input_cost_per_million_micros=strong_input_cost,
        strong_output_cost_per_million_micros=strong_output_cost,
        daily_usd_limit_micros=daily_usd_limit_micros,
    )


async def is_approval_required(session: AsyncSession) -> bool:
    # Одобрение организации обязательно для всех, кроме текущего allowlist суперадминов.
    _ = session
    return True


async def get_brand_name(session: AsyncSession) -> str:
    data = await get_setting(session, "platform", {})
    return str(data.get("brand_name") or get_settings().brand_name)


def mask_org_secret(org: Organization) -> bool:
    return bool(org.byok_key_enc or org.llm_api_key_enc)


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
        if row.scope == "platform":
            if row.org_id is None or (org_id is not None and row.org_id == org_id):
                values.add(row.value.lower())
        elif row.scope == "org":
            if org_id is not None and row.org_id == org_id:
                values.add(row.value.lower())
        elif row.scope == "network" and network_id is not None and row.network_id == network_id:
            values.add(row.value.lower())
    return frozenset(values)
