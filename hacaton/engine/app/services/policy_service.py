"""Версионирование и снимки политики чата."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import Chat, ChatSettings, PolicyVersion


def policy_snapshot(chat: Chat, settings: ChatSettings) -> dict[str, Any]:
    """Снимок значимых полей политики чата для истории версий и кеша вердиктов."""
    return {
        "mode": chat.mode,
        "review_threshold": settings.review_threshold,
        "block_threshold": settings.block_threshold,
        "enabled_categories": deepcopy(list(settings.enabled_categories or [])),
        "custom_rules_text": settings.custom_rules_text or "",
        "rules_text": settings.rules_text or "",
        "stop_words": deepcopy(list(settings.stop_words or [])),
        "punishment_matrix": deepcopy(list(settings.punishment_matrix or [])),
        "link_policy": deepcopy(dict(settings.link_policy or {})),
        "antiraid": deepcopy(dict(settings.antiraid or {})),
        "admins": deepcopy(list(settings.admins or [])),
        "whitelist": deepcopy(list(settings.whitelist or [])),
        "lockdown": bool(settings.lockdown),
        "welcome_text": settings.welcome_text or "",
        "content_filters": deepcopy(dict(settings.content_filters or {})),
        "face_control": deepcopy(dict(settings.face_control or {})),
        "join_requests": deepcopy(dict(settings.join_requests or {})),
        "lols_api_key_configured": bool(settings.lols_api_key_enc),
        "ro_until": settings.ro_until.isoformat() if settings.ro_until else None,
    }


async def create_initial_policy_version(
    session: AsyncSession,
    chat: Chat,
    settings: ChatSettings,
    created_by_user_id: int | None = None,
) -> PolicyVersion:
    """Создать начальную версию политики (версия 1) идемпотентно."""
    if not chat.policy_version:
        chat.policy_version = 1
    stmt = select(PolicyVersion).where(
        PolicyVersion.chat_id == chat.id,
        PolicyVersion.version == 1,
    )
    existing = (await session.execute(stmt)).scalar_one_or_none()
    if existing is not None:
        return existing
    version = PolicyVersion(
        org_id=chat.org_id,
        chat_id=chat.id,
        version=1,
        config=policy_snapshot(chat, settings),
        created_by_user_id=created_by_user_id,
    )
    session.add(version)
    await session.flush()
    return version


async def bump_policy_version(
    session: AsyncSession,
    chat: Chat,
    settings: ChatSettings,
    created_by_user_id: int | None = None,
) -> PolicyVersion:
    """Увеличить версию политики чата и сохранить новый снимок."""
    stmt = select(func.max(PolicyVersion.version)).where(PolicyVersion.chat_id == chat.id)
    max_existing = (await session.execute(stmt)).scalar_one_or_none() or 0
    next_version = max(int(chat.policy_version or 0), int(max_existing)) + 1
    chat.policy_version = next_version
    version = PolicyVersion(
        org_id=chat.org_id,
        chat_id=chat.id,
        version=next_version,
        config=policy_snapshot(chat, settings),
        created_by_user_id=created_by_user_id,
    )
    session.add(version)
    await session.flush()
    return version


async def list_policy_versions(session: AsyncSession, chat_id: int) -> list[PolicyVersion]:
    """Список версий политики чата (сначала новые)."""
    stmt = (
        select(PolicyVersion)
        .where(PolicyVersion.chat_id == chat_id)
        .order_by(PolicyVersion.version.desc())
    )
    return list((await session.execute(stmt)).scalars().all())
