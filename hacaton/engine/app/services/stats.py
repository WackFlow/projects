"""Аудит, статистика, вебхуки и запись инцидентов."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.security import decrypt_secret, encrypt_secret
from app.models.entities import (
    ActionExecution,
    AuditLog,
    Chat,
    ChatDailyStat,
    Incident,
    Organization,
    Strike,
    Ticket,
)

logger = logging.getLogger(__name__)


def today_str() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


SENSITIVE_PREFIX = "enc:v1:"


def protect_sensitive_text(value: str | None) -> str:
    text_value = value or ""
    if get_settings().encrypt_sensitive_data and text_value:
        return SENSITIVE_PREFIX + encrypt_secret(text_value)
    return text_value


def reveal_sensitive_text(value: str | None) -> str:
    text_value = value or ""
    if text_value.startswith(SENSITIVE_PREFIX):
        return decrypt_secret(text_value[len(SENSITIVE_PREFIX) :])
    return text_value


def protect_audit_details(details: dict[str, Any] | None) -> dict[str, Any]:
    data = details or {}
    if get_settings().encrypt_sensitive_data and data:
        return {"_encrypted": encrypt_secret(json.dumps(data, ensure_ascii=False, default=str))}
    return data


def reveal_audit_details(details: dict[str, Any] | None) -> dict[str, Any]:
    data = details or {}
    if isinstance(data, dict) and set(data.keys()) == {"_encrypted"}:
        raw = decrypt_secret(str(data.get("_encrypted") or ""))
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    return parsed
            except ValueError:
                return data
    return data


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
            details=protect_audit_details(details),
        )
    )


def record_hour(
    stat: ChatDailyStat,
    hour: int,
    *,
    messages: int,
    incidents: int,
    tokens_saved: int,
    l0: int,
    cache: int,
    l2: int,
    categories: dict[str, int],
) -> None:
    """Sparse UTC counters. Replace nested objects so SQLAlchemy detects every change."""
    hours = dict((stat.counters or {}).get("_hours", {}))
    bucket = dict(hours.get(str(hour), {}))
    for key, value in {
        "messages": messages,
        "violations": incidents,
        "tokens_saved": tokens_saved,
        "l0": l0,
        "l1": max(0, messages - l0 - cache - l2),
        "cache": cache,
        "l2": l2,
        **categories,
    }.items():
        if value:
            bucket[key] = bucket.get(key, 0) + value
    hours[str(hour)] = bucket
    stat.counters = {**(stat.counters or {}), "_hours": hours}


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
    llm_deflected_calls: int = 0,
    clusters: int = 0,
    layer: str = "L0",
) -> ChatDailyStat:
    now = datetime.now(UTC)
    day = now.date().isoformat()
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
            llm_deflected_calls=0,
            clusters_total=0,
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
    stat.llm_deflected_calls += llm_deflected_calls
    stat.clusters_total += clusters
    if category:
        cats = dict(stat.categories or {})
        cats[category] = int(cats.get(category, 0)) + 1
        stat.categories = cats
    record_hour(
        stat,
        now.hour,
        messages=messages,
        incidents=incidents,
        tokens_saved=tokens_saved,
        l0=messages if layer == "L0" and not (llm_calls or llm_cached_calls) else 0,
        cache=llm_cached_calls,
        l2=llm_calls,
        categories={category: 1} if category else {},
    )
    return stat


async def create_incident(session: AsyncSession, **kwargs: Any) -> Incident:
    if "text" in kwargs:
        kwargs["text"] = protect_sensitive_text(str(kwargs.get("text") or ""))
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


async def delete_incident_records(session: AsyncSession, condition: Any) -> int:
    """Удалить инциденты и зависимые записи вручную (работает с partitioned-таблицами)."""
    ids = select(Incident.id).where(condition)
    await session.execute(delete(ActionExecution).where(ActionExecution.incident_id.in_(ids)))
    await session.execute(
        update(Strike).where(Strike.incident_id.in_(ids)).values(incident_id=None)
    )
    await session.execute(
        update(Ticket).where(Ticket.incident_id.in_(ids)).values(incident_id=None)
    )
    result = await session.execute(delete(Incident).where(condition))
    await session.flush()
    rowcount = getattr(result, "rowcount", 0)
    return int(rowcount) if isinstance(rowcount, int) and rowcount > 0 else 0


async def purge_expired_incidents(
    session: AsyncSession,
    now: datetime | None = None,
) -> int:
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    cutoff = moment - timedelta(days=30)
    return await delete_incident_records(
        session,
        or_(
            and_(Incident.expires_at.is_not(None), Incident.expires_at <= moment),
            and_(Incident.expires_at.is_(None), Incident.created_at <= cutoff),
        ),
    )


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
    network_id: int | None = None,
) -> None:
    from app.services.webhook_service import enqueue_webhooks

    try:
        await enqueue_webhooks(
            session,
            org_id=org_id,
            event=event,
            payload=payload,
            network_id=network_id,
        )
    except Exception:
        logger.warning("Не удалось поставить вебхуки в очередь доставки", exc_info=False)
