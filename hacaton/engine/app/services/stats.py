"""Аудит, статистика, вебхуки и запись инцидентов."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import sign_webhook
from app.models.entities import AuditLog, Chat, ChatDailyStat, Incident, Webhook

logger = logging.getLogger(__name__)
_background_tasks: set[asyncio.Task[Any]] = set()


def today_str() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


async def audit(
    session: AsyncSession,
    *,
    org_id: int | None,
    actor_user_id: int | None,
    action: str,
    details: dict[str, Any] | None = None,
    actor_type: str = "user",
) -> None:
    session.add(
        AuditLog(
            org_id=org_id,
            actor_user_id=actor_user_id,
            actor_type=actor_type,
            action=action,
            details=details or {},
        )
    )


async def bump_daily_stat(
    session: AsyncSession,
    *,
    chat: Chat,
    messages: int = 0,
    incidents: int = 0,
    llm_calls: int = 0,
    tokens_saved: int = 0,
    category: str | None = None,
) -> ChatDailyStat:
    day = today_str()
    stmt = select(ChatDailyStat).where(
        ChatDailyStat.chat_id == chat.id,
        ChatDailyStat.day == day,
    )
    stat = (await session.execute(stmt)).scalar_one_or_none()
    if stat is None:
        stat = ChatDailyStat(
            chat_id=chat.id,
            org_id=chat.org_id,
            day=day,
            messages_total=0,
            incidents_total=0,
            llm_calls=0,
            tokens_saved=0,
            categories={},
        )
        session.add(stat)
        await session.flush()
    stat.messages_total += messages
    stat.incidents_total += incidents
    stat.llm_calls += llm_calls
    stat.tokens_saved += tokens_saved
    if category:
        cats = dict(stat.categories or {})
        cats[category] = int(cats.get(category, 0)) + 1
        stat.categories = cats
    return stat


async def create_incident(session: AsyncSession, **kwargs: Any) -> Incident:
    incident = Incident(**kwargs)
    session.add(incident)
    await session.flush()
    return incident


async def list_incidents(
    session: AsyncSession,
    *,
    org_id: int,
    chat_id: int | None = None,
    status: str | None = None,
    category: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[Incident]:
    stmt = select(Incident).where(Incident.org_id == org_id)
    if chat_id is not None:
        stmt = stmt.where(Incident.chat_id == chat_id)
    if status:
        stmt = stmt.where(Incident.status == status)
    if category:
        stmt = stmt.where(Incident.category == category)
    stmt = stmt.order_by(Incident.id.desc()).limit(min(limit, 200)).offset(offset)
    return list((await session.execute(stmt)).scalars().all())


async def dispatch_webhooks(
    session: AsyncSession,
    *,
    org_id: int,
    event: str,
    payload: dict[str, Any],
) -> None:
    stmt = select(Webhook).where(Webhook.org_id == org_id, Webhook.enabled.is_(True))
    hooks = list((await session.execute(stmt)).scalars().all())
    if not hooks:
        return
    body = json.dumps({"event": event, "data": payload}, ensure_ascii=False).encode("utf-8")

    async def send(url: str, secret: str) -> None:
        signature = sign_webhook(secret, body)
        try:
            async with httpx.AsyncClient(timeout=3.0) as client:
                await client.post(
                    url,
                    content=body,
                    headers={
                        "Content-Type": "application/json",
                        "X-ChatShield-Event": event,
                        "X-Signature": f"sha256={signature}",
                    },
                )
        except httpx.HTTPError as exc:
            logger.info("Вебхук %s не доставлен: %s", url, exc)

    for hook in hooks:
        if not hook.enabled or not hook.url:
            continue
        if hook.events and event not in hook.events and "all" not in hook.events:
            continue
        task = asyncio.create_task(send(hook.url, hook.secret))
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)
