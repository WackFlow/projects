"""Проверка квот организаций: чаты, события в минуту, вебхуки, лимит LLM."""

from __future__ import annotations

from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache.base import get_cache
from app.config import get_settings
from app.models.entities import Chat, Organization, Webhook


def _effective_limit(value: int | None, default: int) -> int:
    if value is None:
        return max(0, int(default))
    return max(0, int(value))


async def enforce_chat_quota(session: AsyncSession, org: Organization) -> None:
    limit = _effective_limit(org.max_chats, get_settings().default_max_chats)
    if limit <= 0:
        return
    count = int(
        (
            await session.execute(
                select(func.count()).select_from(Chat).where(Chat.org_id == org.id)
            )
        ).scalar_one()
    )
    if count >= limit:
        raise HTTPException(
            status_code=403,
            detail=f"Квота чатов организации исчерпана ({limit})",
        )


async def enforce_webhook_quota(session: AsyncSession, org: Organization) -> None:
    limit = _effective_limit(org.max_webhooks, get_settings().default_max_webhooks)
    if limit <= 0:
        return
    count = int(
        (
            await session.execute(
                select(func.count()).select_from(Webhook).where(Webhook.org_id == org.id)
            )
        ).scalar_one()
    )
    if count >= limit:
        raise HTTPException(
            status_code=403,
            detail=f"Квота вебхуков организации исчерпана ({limit})",
        )


async def enforce_message_quota(
    session: AsyncSession,
    org: Organization,
    *,
    now: datetime | None = None,
) -> None:
    limit = max(0, int(org.max_messages_per_day or 0))
    if limit <= 0:
        return
    moment = now or datetime.now(UTC)
    day = moment.astimezone(UTC).strftime("%Y-%m-%d")
    cache = get_cache()
    count = await cache.incr(f"quota:messages:{org.id}:{day}", 90000)
    if count > limit:
        raise HTTPException(
            status_code=429,
            detail=f"Превышена дневная квота сообщений организации ({limit})",
            headers={"Retry-After": "3600"},
        )


async def enforce_event_rate_quota(
    session: AsyncSession,
    org: Organization,
    *,
    now: datetime | None = None,
) -> None:
    limit = _effective_limit(
        org.max_events_per_minute, get_settings().default_max_events_per_minute
    )
    if limit <= 0:
        return
    moment = now or datetime.now(UTC)
    cache = get_cache()
    bucket = moment.astimezone(UTC).strftime("%Y%m%d%H%M")
    key = f"quota:events:{org.id}:{bucket}"
    count = await cache.incr(key, 120)
    if count > limit:
        raise HTTPException(
            status_code=429,
            detail=f"Превышена квота событий организации ({limit}/мин)",
            headers={"Retry-After": "60"},
        )
