"""Аудит, статистика, вебхуки и запись инцидентов."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import and_, delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import sign_webhook
from app.models.entities import (
    AuditLog,
    Chat,
    ChatDailyStat,
    Incident,
    Organization,
    Webhook,
)
from app.pipeline.links import UnsafeUrlError, assert_safe_outbound_url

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
    llm_cached_calls: int = 0,
    llm_skipped_calls: int = 0,
    llm_limit_skips: int = 0,
    llm_failed_calls: int = 0,
    llm_prompt_tokens: int = 0,
    llm_completion_tokens: int = 0,
    llm_cost_micros: int = 0,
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
            llm_cached_calls=0,
            llm_skipped_calls=0,
            llm_limit_skips=0,
            llm_failed_calls=0,
            llm_prompt_tokens=0,
            llm_completion_tokens=0,
            llm_cost_micros=0,
            categories={},
        )
        session.add(stat)
        await session.flush()
    stat.messages_total += messages
    stat.incidents_total += incidents
    stat.llm_calls += llm_calls
    stat.tokens_saved += tokens_saved
    stat.llm_cached_calls += llm_cached_calls
    stat.llm_skipped_calls += llm_skipped_calls
    stat.llm_limit_skips += llm_limit_skips
    stat.llm_failed_calls += llm_failed_calls
    stat.llm_prompt_tokens += llm_prompt_tokens
    stat.llm_completion_tokens += llm_completion_tokens
    stat.llm_cost_micros += llm_cost_micros
    if category:
        cats = dict(stat.categories or {})
        cats[category] = int(cats.get(category, 0)) + 1
        stat.categories = cats
    return stat


async def create_incident(session: AsyncSession, **kwargs: Any) -> Incident:
    if kwargs.get("expires_at") is None:
        retention_days = 30
        org_id = kwargs.get("org_id")
        if org_id is not None:
            org = await session.get(Organization, org_id)
            if org is not None and org.incident_retention_days:
                retention_days = int(org.incident_retention_days)
        kwargs["expires_at"] = datetime.now(UTC) + timedelta(days=retention_days)
    incident = Incident(**kwargs)
    session.add(incident)
    await session.flush()
    return incident


async def purge_expired_incidents(
    session: AsyncSession,
    now: datetime | None = None,
) -> int:
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    cutoff = moment - timedelta(days=30)
    stmt = delete(Incident).where(
        or_(
            and_(Incident.expires_at.is_not(None), Incident.expires_at <= moment),
            and_(Incident.expires_at.is_(None), Incident.created_at <= cutoff),
        )
    )
    result = await session.execute(stmt)
    await session.flush()
    rowcount = getattr(result, "rowcount", 0)
    return int(rowcount) if isinstance(rowcount, int) and rowcount > 0 else 0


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
        except httpx.HTTPError:
            logger.info("Вебхук не доставлен")

    for hook in hooks:
        if not hook.enabled or not hook.url:
            continue
        if hook.events and event not in hook.events and "all" not in hook.events:
            continue
        try:
            assert_safe_outbound_url(hook.url, resolve_dns=False)
        except UnsafeUrlError:
            logger.info("Вебхук пропущен: небезопасный URL")
            continue
        task = asyncio.create_task(send(hook.url, hook.secret))
        _background_tasks.add(task)
        task.add_done_callback(_background_tasks.discard)
