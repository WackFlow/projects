"""Org-scoped связи платформенных аккаунтов (Telegram/VK/Max) для кросс-платформенных gban."""

from __future__ import annotations

import secrets

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import PlatformIdentity

PLATFORMS = {"telegram", "vk", "max"}


class IdentityError(ValueError):
    pass


def identity_payload(row: PlatformIdentity) -> dict[str, object]:
    return {
        "id": row.id,
        "org_id": row.org_id,
        "identity_key": row.identity_key,
        "platform": row.platform,
        "platform_user_id": row.platform_user_id,
        "username": row.username,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


async def link_identity(
    session: AsyncSession,
    *,
    org_id: int,
    platform: str,
    platform_user_id: str,
    identity_key: str | None = None,
    username: str | None = None,
    created_by_user_id: int | None = None,
) -> PlatformIdentity:
    platform = platform.strip().lower()
    if platform not in PLATFORMS:
        raise IdentityError("platform: telegram, vk или max")
    account = str(platform_user_id).strip()
    if not account:
        raise IdentityError("platform_user_id обязателен")
    key = (identity_key or "").strip() or f"id_{secrets.token_urlsafe(12)}"
    existing = (
        await session.execute(
            select(PlatformIdentity).where(
                PlatformIdentity.org_id == org_id,
                PlatformIdentity.platform == platform,
                PlatformIdentity.platform_user_id == account,
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        existing.identity_key = key
        if username is not None:
            existing.username = username[:120]
        await session.flush()
        return existing
    row = PlatformIdentity(
        org_id=org_id,
        identity_key=key[:80],
        platform=platform,
        platform_user_id=account[:120],
        username=username[:120] if username else None,
        created_by_user_id=created_by_user_id,
    )
    session.add(row)
    await session.flush()
    return row


async def unlink_identity(session: AsyncSession, org_id: int, link_id: int) -> bool:
    row = await session.get(PlatformIdentity, link_id)
    if row is None or row.org_id != org_id:
        return False
    await session.delete(row)
    await session.flush()
    return True


async def resolve_identity_aliases_any(
    session: AsyncSession, org_id: int, platform_user_id: str | int
) -> set[str]:
    account = str(platform_user_id)
    aliases: set[str] = {account}
    rows = list(
        (
            await session.execute(
                select(PlatformIdentity).where(
                    PlatformIdentity.org_id == org_id,
                    PlatformIdentity.platform_user_id == account,
                )
            )
        )
        .scalars()
        .all()
    )
    keys = {row.identity_key for row in rows}
    if not keys:
        return aliases
    linked = list(
        (
            await session.execute(
                select(PlatformIdentity).where(
                    PlatformIdentity.org_id == org_id,
                    PlatformIdentity.identity_key.in_(keys),
                )
            )
        )
        .scalars()
        .all()
    )
    for item in linked:
        aliases.add(item.platform_user_id)
    return aliases


async def resolve_identity_aliases(
    session: AsyncSession,
    org_id: int,
    platform: str,
    platform_user_id: str | int,
) -> set[str]:
    account = str(platform_user_id)
    aliases: set[str] = {account}
    row = (
        await session.execute(
            select(PlatformIdentity).where(
                PlatformIdentity.org_id == org_id,
                PlatformIdentity.platform == platform.strip().lower(),
                PlatformIdentity.platform_user_id == account,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        return aliases
    rows = list(
        (
            await session.execute(
                select(PlatformIdentity).where(
                    PlatformIdentity.org_id == org_id,
                    PlatformIdentity.identity_key == row.identity_key,
                )
            )
        )
        .scalars()
        .all()
    )
    for item in rows:
        aliases.add(item.platform_user_id)
    return aliases
