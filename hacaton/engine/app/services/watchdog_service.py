"""Watchdog для зависших действий/доставок, просроченной капчи и дрейфа политик."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.config import get_settings
from app.models.entities import (
    ActionExecution,
    CaptchaChallenge,
    Chat,
    PolicyVersion,
    WebhookDelivery,
)
from app.services.action_outbox import recover_expired_leases
from app.services.maintenance_service import try_advisory_xact_lock
from app.services.policy_service import bump_policy_version

LOCK_WATCHDOG = "ops_watchdog"


def _row_count(result: Any) -> int:
    rowcount = getattr(result, "rowcount", 0)
    return int(rowcount) if isinstance(rowcount, int) and rowcount > 0 else 0


async def run_watchdog_cycle(
    session: AsyncSession, *, now: datetime | None = None
) -> dict[str, Any] | None:
    if not await try_advisory_xact_lock(session, LOCK_WATCHDOG):
        return None
    settings = get_settings()
    moment = now or datetime.now(UTC)
    recovered = await recover_expired_leases(session, platform=None, now=moment)

    stale_action_cutoff = moment - timedelta(seconds=max(30, settings.action_stale_seconds))
    stale_actions = list(
        (
            await session.execute(
                select(ActionExecution)
                .where(
                    ActionExecution.status == "pending",
                    ActionExecution.next_attempt_at < stale_action_cutoff,
                )
                .order_by(ActionExecution.id.asc())
                .with_for_update(skip_locked=True)
            )
        )
        .scalars()
        .all()
    )
    for action in stale_actions:
        action.next_attempt_at = moment

    stale_delivery_cutoff = moment - timedelta(seconds=max(30, settings.webhook_stale_seconds))
    stale_deliveries = list(
        (
            await session.execute(
                select(WebhookDelivery)
                .where(
                    WebhookDelivery.status == "pending",
                    WebhookDelivery.next_attempt_at < stale_delivery_cutoff,
                )
                .order_by(WebhookDelivery.id.asc())
                .with_for_update(skip_locked=True)
            )
        )
        .scalars()
        .all()
    )
    for delivery in stale_deliveries:
        delivery.next_attempt_at = moment

    captcha_deleted = _row_count(
        await session.execute(delete(CaptchaChallenge).where(CaptchaChallenge.expires_at <= moment))
    )
    chats = list(
        (await session.execute(select(Chat).options(selectinload(Chat.settings)))).scalars().all()
    )
    latest_versions = dict(
        (
            await session.execute(
                select(PolicyVersion.chat_id, func.max(PolicyVersion.version)).group_by(
                    PolicyVersion.chat_id
                )
            )
        ).all()
    )
    drift: list[int] = []
    repaired: list[int] = []
    for chat in chats:
        latest = latest_versions.get(chat.id)
        drifted = latest is None or int(latest) != int(chat.policy_version or 0)
        if drifted:
            drift.append(chat.id)
            if chat.settings is not None:
                await bump_policy_version(session, chat, chat.settings, created_by_user_id=None)
                repaired.append(chat.id)
    await session.flush()
    return {
        "now": moment.isoformat(),
        "actions_recovered": recovered,
        "actions_stale_pending": len(stale_actions),
        "actions_stale_ids": [row.id for row in stale_actions],
        "deliveries_stale_requeued": [row.id for row in stale_deliveries],
        "captcha_deleted": captcha_deleted,
        "policy_drift_chats": drift,
        "policy_repaired_chats": repaired,
        "policy_chats_checked": len(chats),
    }
