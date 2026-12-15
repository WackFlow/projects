"""Фоновые maintenance-циклы с распределёнными блокировками PostgreSQL."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.entities import (
    ActionExecution,
    AudienceEvent,
    AuditLog,
    AuthSession,
    AuthToken,
    IngressReceipt,
    Membership,
    Organization,
    TelegramNotification,
    Ticket,
    User,
)
from app.services.audience_service import run_maintenance
from app.services.db_partitions import (
    PARTITIONED_TABLES,
    provision_partitions_async,
    prune_partitions_async,
)
from app.services.stats import purge_expired_incidents
from app.services.webhook_service import (
    process_pending_deliveries,
    purge_expired_deliveries,
)

LOCK_WEBHOOK_DISPATCH = "webhook_dispatch"
LOCK_AUDIENCE_MAINTENANCE = "audience_maintenance"
LOCK_RETENTION_PURGE = "retention_purge"
LOCK_DEMO_CLEANUP = "demo_cleanup"
LOCK_DB_MAINTENANCE = "db_maintenance"

DEMO_TTL_HOURS = 24


def _utc(moment: datetime | None = None) -> datetime:
    value = moment or datetime.now(UTC)
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value


def advisory_lock_key(name: str) -> int:
    """Стабильный 64-битный ключ advisory lock для имени задачи."""
    digest = hashlib.sha256(f"easycontur:{name}".encode()).digest()
    value = int.from_bytes(digest[:8], byteorder="big", signed=False)
    if value >= 1 << 63:
        value -= 1 << 64
    return value


def _dialect_name(session: AsyncSession) -> str:
    try:
        bind = session.get_bind()
        dialect = getattr(bind, "dialect", None)
        return str(getattr(dialect, "name", "") or "")
    except Exception:
        return ""


async def try_advisory_xact_lock(session: AsyncSession, name: str) -> bool:
    """Попытаться взять транзакционную PG-блокировку без ожидания.

    Блокировка автоматически снимается при commit/rollback сессии, поэтому
    упавший воркер не оставляет её висеть. Для не-PostgreSQL диалектов
    (например, SQLite в изолированных unit-тестах) блокировка не требуется.
    """
    if _dialect_name(session) != "postgresql":
        return True
    result = await session.execute(
        text("SELECT pg_try_advisory_xact_lock(:key)"),
        {"key": advisory_lock_key(name)},
    )
    return bool(result.scalar())


async def run_maintenance_cycle(
    session: AsyncSession,
    cache: Any,
    *,
    now: datetime | None = None,
) -> dict[str, int] | None:
    """Обслуживание капчи/RO/заявок под распределённой блокировкой."""
    if not await try_advisory_xact_lock(session, LOCK_AUDIENCE_MAINTENANCE):
        return None
    return await run_maintenance(session, cache, now=now)


async def run_webhook_cycle(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    limit: int = 20,
    transport: Any = None,
) -> dict[str, int] | None:
    """Доставка вебхуков под распределённой блокировкой."""
    if not await try_advisory_xact_lock(session, LOCK_WEBHOOK_DISPATCH):
        return None
    return await process_pending_deliveries(
        session,
        now=now,
        limit=limit,
        transport=transport,
    )


async def purge_expired_ingress_receipts(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> int:
    """Физически удалить просроченные ключи ingress-дедупликации."""
    moment = _utc(now)
    result = await session.execute(
        delete(IngressReceipt).where(IngressReceipt.expires_at <= moment)
    )
    await session.flush()
    rowcount = getattr(result, "rowcount", 0)
    return int(rowcount) if isinstance(rowcount, int) and rowcount > 0 else 0


async def purge_expired_sessions(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> dict[str, int]:
    moment = _utc(now)
    sessions_result = await session.execute(
        delete(AuthSession).where(AuthSession.expires_at <= moment)
    )
    tokens_result = await session.execute(delete(AuthToken).where(AuthToken.expires_at <= moment))
    await session.flush()
    sessions_deleted = getattr(sessions_result, "rowcount", 0)
    tokens_deleted = getattr(tokens_result, "rowcount", 0)
    return {
        "sessions_deleted": int(sessions_deleted) if isinstance(sessions_deleted, int) else 0,
        "tokens_deleted": int(tokens_deleted) if isinstance(tokens_deleted, int) else 0,
    }


async def purge_expired_audience_events(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> int:
    moment = _utc(now)
    result = await session.execute(delete(AudienceEvent).where(AudienceEvent.expires_at <= moment))
    await session.flush()
    rowcount = getattr(result, "rowcount", 0)
    return int(rowcount) if isinstance(rowcount, int) and rowcount > 0 else 0


async def purge_expired_audit_logs(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    retention_days: int | None = None,
) -> int:
    moment = _utc(now)
    days = max(1, int(retention_days or get_settings().audit_retention_days))
    cutoff = moment - timedelta(days=days)
    result = await session.execute(delete(AuditLog).where(AuditLog.created_at < cutoff))
    await session.flush()
    rowcount = getattr(result, "rowcount", 0)
    return int(rowcount) if isinstance(rowcount, int) and rowcount > 0 else 0


async def purge_expired_action_executions(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    retention_days: int | None = None,
) -> int:
    moment = _utc(now)
    days = max(1, int(retention_days or get_settings().action_retention_days))
    cutoff = moment - timedelta(days=days)
    result = await session.execute(
        delete(ActionExecution).where(
            ActionExecution.status.in_(("completed", "dead")),
            ActionExecution.created_at < cutoff,
        )
    )
    await session.flush()
    rowcount = getattr(result, "rowcount", 0)
    return int(rowcount) if isinstance(rowcount, int) and rowcount > 0 else 0


async def _run_retention_purges(session: AsyncSession, moment: datetime) -> dict[str, int]:
    incidents_deleted = await purge_expired_incidents(session, now=moment)
    deliveries_deleted = await purge_expired_deliveries(session, now=moment)
    ingress_deleted = await purge_expired_ingress_receipts(session, now=moment)
    session_counts = await purge_expired_sessions(session, now=moment)
    audience_deleted = await purge_expired_audience_events(session, now=moment)
    audit_deleted = await purge_expired_audit_logs(session, now=moment)
    actions_deleted = await purge_expired_action_executions(session, now=moment)
    return {
        "incidents_deleted": incidents_deleted,
        "webhook_deliveries_deleted": deliveries_deleted,
        "ingress_receipts_deleted": ingress_deleted,
        "sessions_deleted": session_counts["sessions_deleted"],
        "tokens_deleted": session_counts["tokens_deleted"],
        "audience_events_deleted": audience_deleted,
        "audit_logs_deleted": audit_deleted,
        "action_executions_deleted": actions_deleted,
    }


async def run_retention_cycle(
    session: AsyncSession,
    *,
    now: datetime | None = None,
) -> dict[str, int] | None:
    """Retention purge инцидентов, доставок вебхуков, ingress-ключей и сессий."""
    if not await try_advisory_xact_lock(session, LOCK_RETENTION_PURGE):
        return None
    return await _run_retention_purges(session, _utc(now))


async def run_db_maintenance_cycle(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    months_back: int | None = None,
    months_ahead: int | None = None,
    retention_months: int | None = None,
) -> dict[str, Any] | None:
    """Provision/prune monthly partitions and purge expired rows under an advisory lock."""
    if not await try_advisory_xact_lock(session, LOCK_DB_MAINTENANCE):
        return None
    settings = get_settings()
    moment = _utc(now)
    back = settings.db_partition_months_back if months_back is None else int(months_back)
    ahead = settings.db_partition_months_ahead if months_ahead is None else int(months_ahead)
    keep_months = (
        settings.db_partition_retention_months
        if retention_months is None
        else int(retention_months)
    )
    rows = await _run_retention_purges(session, moment)
    created: dict[str, list[str]] = {}
    for table in PARTITIONED_TABLES:
        created[table] = await provision_partitions_async(
            session, table, now=moment, months_back=back, months_ahead=ahead
        )
    dropped: dict[str, list[str]] = {}
    for table in PARTITIONED_TABLES:
        dropped[table] = await prune_partitions_async(
            session, table, retention_months=keep_months, now=moment
        )
    return {
        "now": moment.isoformat(),
        "partitions_created": created,
        "partitions_dropped": dropped,
        "rows": rows,
    }


async def purge_expired_demo_organizations(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    ttl_hours: int = DEMO_TTL_HOURS,
) -> int:
    """Удалить изолированные демо-организации старше TTL вместе с демо-пользователями."""
    moment = _utc(now)
    cutoff = moment - timedelta(hours=max(1, int(ttl_hours)))
    rows = list(
        (
            await session.execute(
                select(Organization.id, Organization.owner_user_id).where(
                    Organization.is_demo.is_(True),
                    Organization.created_at <= cutoff,
                )
            )
        ).all()
    )
    org_ids: list[int] = []
    owner_ids_set: set[int] = set()
    for row in rows:
        org_id_raw, owner_raw = row[0], row[1]
        if org_id_raw is not None:
            org_ids.append(int(org_id_raw))
        if owner_raw is not None:
            owner_ids_set.add(int(owner_raw))
    if not org_ids:
        return 0
    owner_ids = sorted(owner_ids_set)
    safe_user_ids: list[int] = []
    if owner_ids:
        candidate_ids = list(
            (
                await session.execute(
                    select(User.id).where(
                        User.id.in_(owner_ids),
                        User.email.is_(None),
                        User.password_hash.is_(None),
                        User.telegram_id.is_(None),
                        or_(User.active_org_id.is_(None), User.active_org_id.in_(org_ids)),
                    )
                )
            )
            .scalars()
            .all()
        )
        if candidate_ids:
            foreign_memberships = set(
                (
                    await session.execute(
                        select(Membership.user_id).where(
                            Membership.user_id.in_(candidate_ids),
                            Membership.org_id.notin_(org_ids),
                        )
                    )
                )
                .scalars()
                .all()
            )
            foreign_ownerships = set(
                (
                    await session.execute(
                        select(Organization.owner_user_id).where(
                            Organization.owner_user_id.in_(candidate_ids),
                            Organization.id.notin_(org_ids),
                        )
                    )
                )
                .scalars()
                .all()
            )
            safe_user_ids = [
                int(user_id)
                for user_id in candidate_ids
                if user_id not in foreign_memberships and user_id not in foreign_ownerships
            ]
    await session.execute(delete(Ticket).where(Ticket.org_id.in_(org_ids)))
    await session.execute(
        delete(TelegramNotification).where(TelegramNotification.org_id.in_(org_ids))
    )
    await session.execute(delete(Organization).where(Organization.id.in_(org_ids)))
    if safe_user_ids:
        await session.execute(delete(User).where(User.id.in_(safe_user_ids)))
    await session.flush()
    return len(org_ids)


async def run_demo_cleanup_cycle(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    ttl_hours: int = DEMO_TTL_HOURS,
) -> int | None:
    """Очистка просроченных демо-организаций под распределённой блокировкой."""
    if not await try_advisory_xact_lock(session, LOCK_DEMO_CLEANUP):
        return None
    return await purge_expired_demo_organizations(session, now=now, ttl_hours=ttl_hours)
