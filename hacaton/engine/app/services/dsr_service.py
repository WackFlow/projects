"""DSR (Data Subject Requests): экспорт и удаление данных организации/пользователя."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import (
    ActionExecution,
    ApiKey,
    AudienceEvent,
    AuditLog,
    Chat,
    Incident,
    IngressReceipt,
    Membership,
    Organization,
    Strike,
    User,
    UserActivity,
    Webhook,
    WebhookDelivery,
)
from app.services.stats import delete_incident_records, reveal_audit_details, reveal_sensitive_text


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


async def _org_chat_ids(session: AsyncSession, org_id: int) -> list[int]:
    rows = (await session.execute(select(Chat.id).where(Chat.org_id == org_id))).scalars().all()
    return [int(item) for item in rows]


async def export_org_data(session: AsyncSession, org_id: int) -> dict[str, Any]:
    org = await session.get(Organization, org_id)
    if org is None:
        raise LookupError("Организация не найдена")
    chats = list(
        (await session.execute(select(Chat).where(Chat.org_id == org_id).order_by(Chat.id)))
        .scalars()
        .all()
    )
    incidents = list(
        (
            await session.execute(
                select(Incident).where(Incident.org_id == org_id).order_by(Incident.id)
            )
        )
        .scalars()
        .all()
    )
    audit_rows = list(
        (
            await session.execute(
                select(AuditLog).where(AuditLog.org_id == org_id).order_by(AuditLog.id)
            )
        )
        .scalars()
        .all()
    )
    webhooks = list(
        (
            await session.execute(
                select(Webhook).where(Webhook.org_id == org_id).order_by(Webhook.id)
            )
        )
        .scalars()
        .all()
    )
    api_keys = list(
        (await session.execute(select(ApiKey).where(ApiKey.org_id == org_id).order_by(ApiKey.id)))
        .scalars()
        .all()
    )
    memberships = list(
        (
            await session.execute(
                select(Membership, User)
                .join(User, User.id == Membership.user_id)
                .where(Membership.org_id == org_id)
                .order_by(Membership.id)
            )
        ).all()
    )
    audience = list(
        (
            await session.execute(
                select(AudienceEvent)
                .where(AudienceEvent.org_id == org_id)
                .order_by(AudienceEvent.id)
            )
        )
        .scalars()
        .all()
    )
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "organization": {
            "id": org.id,
            "name": org.name,
            "slug": org.slug,
            "status": org.status,
            "is_demo": bool(org.is_demo),
            "created_at": _iso(org.created_at),
        },
        "members": [
            {
                "user_id": user.id,
                "email": user.email,
                "name": user.name,
                "telegram_id": user.telegram_id,
                "role": membership.role,
            }
            for membership, user in memberships
        ],
        "chats": [
            {
                "id": chat.id,
                "platform": chat.platform,
                "external_id": chat.external_id,
                "title": chat.title,
                "status": chat.status,
                "created_at": _iso(chat.created_at),
            }
            for chat in chats
        ],
        "incidents": [
            {
                "id": row.id,
                "chat_id": row.chat_id,
                "platform": row.platform,
                "external_chat_id": row.external_chat_id,
                "message_id": row.message_id,
                "platform_user_id": row.platform_user_id,
                "username": row.username,
                "text": reveal_sensitive_text(row.text),
                "verdict": row.verdict,
                "category": row.category,
                "score": row.score,
                "status": row.status,
                "created_at": _iso(row.created_at),
            }
            for row in incidents
        ],
        "audit": [
            {
                "id": row.id,
                "actor_type": row.actor_type,
                "actor_user_id": row.actor_user_id,
                "action": row.action,
                "details": reveal_audit_details(row.details),
                "created_at": _iso(row.created_at),
            }
            for row in audit_rows
        ],
        "webhooks": [
            {
                "id": row.id,
                "name": row.name,
                "url": row.url,
                "events": row.events,
                "enabled": row.enabled,
                "secret_configured": bool(row.secret_enc),
            }
            for row in webhooks
        ],
        "api_keys": [
            {
                "id": row.id,
                "name": row.name,
                "prefix": row.key_prefix,
                "scopes": row.scopes,
                "revoked": row.revoked_at is not None,
                "expires_at": _iso(row.expires_at),
                "last_used_at": _iso(row.last_used_at),
            }
            for row in api_keys
        ],
        "audience_events": [
            {
                "id": row.id,
                "chat_id": row.chat_id,
                "platform_user_id": row.platform_user_id,
                "username": row.username,
                "event_type": row.event_type,
                "status": row.status,
                "risk_score": row.risk_score,
                "joined_at": _iso(row.joined_at),
            }
            for row in audience
        ],
    }


async def export_platform_user_data(
    session: AsyncSession, org_id: int, platform_user_id: str
) -> dict[str, Any]:
    target = str(platform_user_id)
    incidents = list(
        (
            await session.execute(
                select(Incident)
                .where(
                    Incident.org_id == org_id,
                    Incident.platform_user_id == target,
                )
                .order_by(Incident.id)
            )
        )
        .scalars()
        .all()
    )
    chat_ids = await _org_chat_ids(session, org_id)
    strikes = []
    activities = []
    if chat_ids:
        strikes = list(
            (
                await session.execute(
                    select(Strike)
                    .where(Strike.chat_id.in_(chat_ids), Strike.platform_user_id == target)
                    .order_by(Strike.id)
                )
            )
            .scalars()
            .all()
        )
        activities = list(
            (
                await session.execute(
                    select(UserActivity).where(
                        UserActivity.chat_id.in_(chat_ids),
                        UserActivity.platform_user_id == target,
                    )
                )
            )
            .scalars()
            .all()
        )
    audience = list(
        (
            await session.execute(
                select(AudienceEvent)
                .where(
                    AudienceEvent.org_id == org_id,
                    AudienceEvent.platform_user_id == target,
                )
                .order_by(AudienceEvent.id)
            )
        )
        .scalars()
        .all()
    )
    return {
        "generated_at": datetime.now(UTC).isoformat(),
        "org_id": org_id,
        "platform_user_id": target,
        "incidents": [
            {
                "id": row.id,
                "chat_id": row.chat_id,
                "message_id": row.message_id,
                "username": row.username,
                "text": reveal_sensitive_text(row.text),
                "verdict": row.verdict,
                "category": row.category,
                "score": row.score,
                "created_at": _iso(row.created_at),
            }
            for row in incidents
        ],
        "strikes": [
            {
                "id": row.id,
                "chat_id": row.chat_id,
                "incident_id": row.incident_id,
                "kind": row.kind,
                "reason": row.reason,
                "active": row.active,
                "created_at": _iso(row.created_at),
            }
            for row in strikes
        ],
        "activity": [
            {
                "chat_id": row.chat_id,
                "messages_count": row.messages_count,
                "warnings_count": row.warnings_count,
                "strikes_count": row.strikes_count,
                "first_seen": _iso(row.first_seen),
                "last_seen": _iso(row.last_seen),
            }
            for row in activities
        ],
        "audience_events": [
            {
                "id": row.id,
                "chat_id": row.chat_id,
                "event_type": row.event_type,
                "status": row.status,
                "joined_at": _iso(row.joined_at),
            }
            for row in audience
        ],
    }


async def purge_org_data(session: AsyncSession, org_id: int) -> dict[str, int]:
    chats = await _org_chat_ids(session, org_id)
    incidents_deleted = await delete_incident_records(session, Incident.org_id == org_id)
    strikes_deleted = (
        int((await session.execute(delete(Strike).where(Strike.chat_id.in_(chats)))).rowcount or 0)
        if chats
        else 0
    )
    audience_deleted = int(
        (
            await session.execute(delete(AudienceEvent).where(AudienceEvent.org_id == org_id))
        ).rowcount
        or 0
    )
    actions_deleted = int(
        (
            await session.execute(delete(ActionExecution).where(ActionExecution.org_id == org_id))
        ).rowcount
        or 0
    )
    deliveries_deleted = int(
        (
            await session.execute(delete(WebhookDelivery).where(WebhookDelivery.org_id == org_id))
        ).rowcount
        or 0
    )
    receipts_deleted = (
        int(
            (
                await session.execute(
                    delete(IngressReceipt).where(IngressReceipt.chat_id.in_(chats))
                )
            ).rowcount
            or 0
        )
        if chats
        else 0
    )
    activities_deleted = (
        int(
            (
                await session.execute(delete(UserActivity).where(UserActivity.chat_id.in_(chats)))
            ).rowcount
            or 0
        )
        if chats
        else 0
    )
    audit_deleted = int(
        (await session.execute(delete(AuditLog).where(AuditLog.org_id == org_id))).rowcount or 0
    )
    await session.flush()
    return {
        "incidents_deleted": incidents_deleted,
        "strikes_deleted": strikes_deleted,
        "audience_events_deleted": audience_deleted,
        "action_executions_deleted": actions_deleted,
        "webhook_deliveries_deleted": deliveries_deleted,
        "ingress_receipts_deleted": receipts_deleted,
        "user_activity_deleted": activities_deleted,
        "audit_logs_deleted": audit_deleted,
    }


async def purge_platform_user_data(
    session: AsyncSession, org_id: int, platform_user_id: str
) -> dict[str, int]:
    target = str(platform_user_id)
    chats = await _org_chat_ids(session, org_id)
    incidents_deleted = await delete_incident_records(
        session,
        (Incident.org_id == org_id) & (Incident.platform_user_id == target),
    )
    strikes_deleted = 0
    activities_deleted = 0
    if chats:
        strikes_deleted = int(
            (
                await session.execute(
                    delete(Strike).where(
                        Strike.chat_id.in_(chats), Strike.platform_user_id == target
                    )
                )
            ).rowcount
            or 0
        )
        activities_deleted = int(
            (
                await session.execute(
                    delete(UserActivity).where(
                        UserActivity.chat_id.in_(chats),
                        UserActivity.platform_user_id == target,
                    )
                )
            ).rowcount
            or 0
        )
    audience_deleted = int(
        (
            await session.execute(
                delete(AudienceEvent).where(
                    AudienceEvent.org_id == org_id,
                    AudienceEvent.platform_user_id == target,
                )
            )
        ).rowcount
        or 0
    )
    await session.flush()
    return {
        "incidents_deleted": incidents_deleted,
        "strikes_deleted": strikes_deleted,
        "activities_deleted": activities_deleted,
        "audience_events_deleted": audience_deleted,
    }
