"""Telegram group bindings share the event admission lock, including across tenants."""

import re

from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import Chat, Organization
from app.services.ingress import lock_binding
from app.services.stats import audit


def telegram_group(platform: str, external_id: str) -> bool:
    return platform == "telegram" and re.fullmatch(r"-[1-9][0-9]{0,18}", external_id) is not None


async def migrate_group(session: AsyncSession, old_id: str, new_id: str) -> bool:
    if old_id == new_id:
        return False
    # Serialize with link, unlink and ingress even when the destination is absent.
    for external_id in sorted((old_id, new_id)):
        await lock_binding(session, "telegram", external_id)
    chat = await session.scalar(
        select(Chat)
        .join(Organization, Organization.id == Chat.org_id)
        .where(
            Chat.platform == "telegram",
            Chat.external_id == old_id,
            Organization.status == "approved",
            Organization.is_demo.is_(False),
            Organization.deleted_at.is_(None),
        )
        .with_for_update(of=Chat)
    )
    if chat is None:  # Unbound group or replay after a successful migration.
        return False
    occupied = await session.scalar(
        select(Chat.id).where(Chat.platform == "telegram", Chat.external_id == new_id)
    )
    if occupied is not None:
        raise HTTPException(409, "Супергруппа уже подключена")
    chat.external_id = new_id
    await session.execute(
        update(Chat)
        .where(Chat.platform == "telegram", Chat.org_id == chat.org_id, Chat.log_chat_id == old_id)
        .values(log_chat_id=new_id)
    )
    return True


async def unlink_group(
    session: AsyncSession,
    external_id: str,
    *,
    expected_chat_id: int | None = None,
    actor_user_id: int | None = None,
    actor_telegram_id: int | None = None,
) -> None:
    await lock_binding(session, "telegram", external_id)
    stmt = select(Chat).where(Chat.platform == "telegram", Chat.external_id == external_id)
    if expected_chat_id is not None:
        stmt = stmt.where(Chat.id == expected_chat_id)
    chat = await session.scalar(stmt.with_for_update())
    if chat is None:
        raise HTTPException(404, "Чат не подключён")
    await audit(
        session,
        org_id=chat.org_id,
        actor_user_id=actor_user_id,
        actor_type="user" if actor_user_id else "telegram",
        action="panel.chat_unlink" if actor_user_id else "telegram.chat_unlink",
        details={"chat_id": chat.id, "actor_telegram_id": actor_telegram_id},
    )
    await session.execute(
        update(Chat)
        .where(
            Chat.platform == "telegram", Chat.log_chat_id == external_id, Chat.org_id == chat.org_id
        )
        .values(log_chat_id=None)
    )
    # Never move the old row to the new tenant. FK cascades remove settings, staff,
    # receipts and pending actions; incidents and tickets remain with their original org.
    await session.execute(delete(Chat).where(Chat.id == chat.id))
