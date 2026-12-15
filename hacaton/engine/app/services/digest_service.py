"""Периодические/on-demand дайджесты инцидентов."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.entities import (
    ActionExecution,
    DigestRun,
    Incident,
    Organization,
)
from app.services.llm_budget import get_spend, utc_day
from app.services.llm_usage import get_daily_usage
from app.services.maintenance_service import try_advisory_xact_lock

LOCK_DIGEST = "incident_digest"


async def build_org_digest(
    session: AsyncSession,
    org: Organization,
    *,
    now: datetime | None = None,
    period_hours: int | None = None,
) -> DigestRun:
    moment = now or datetime.now(UTC)
    hours = max(1, int(period_hours or get_settings().digest_period_hours))
    start = moment - timedelta(hours=hours)
    incidents = list(
        (
            await session.execute(
                select(Incident).where(
                    Incident.org_id == org.id,
                    Incident.created_at >= start,
                    Incident.created_at <= moment,
                )
            )
        )
        .scalars()
        .all()
    )
    by_verdict: dict[str, int] = {}
    by_category: dict[str, int] = {}
    by_status: dict[str, int] = {}
    by_cluster: dict[str, int] = {}
    for row in incidents:
        by_verdict[row.verdict] = by_verdict.get(row.verdict, 0) + 1
        if row.category:
            by_category[row.category] = by_category.get(row.category, 0) + 1
        by_status[row.status] = by_status.get(row.status, 0) + 1
        if row.cluster_id:
            by_cluster[row.cluster_id] = by_cluster.get(row.cluster_id, 0) + 1
    strikes_count = 0
    dead_actions = int(
        (
            await session.execute(
                select(func.count())
                .select_from(ActionExecution)
                .where(ActionExecution.org_id == org.id, ActionExecution.status == "dead")
            )
        ).scalar_one()
    )
    usage = await get_daily_usage(session, org.id, day=utc_day(moment))
    spend = await get_spend(session, scope_type="org", scope_id=org.id)
    payload = {
        "org_id": org.id,
        "org_name": org.name,
        "period_start": start.isoformat(),
        "period_end": moment.isoformat(),
        "incidents_total": len(incidents),
        "dry_run_incidents": sum(1 for row in incidents if row.dry_run),
        "by_verdict": by_verdict,
        "by_category": by_category,
        "by_status": by_status,
        "campaigns": sorted(
            [{"cluster_id": key, "count": value} for key, value in by_cluster.items()],
            key=lambda item: int(item["count"]),
            reverse=True,
        )[:10],
        "appeals_open": int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(Incident)
                    .where(Incident.org_id == org.id, Incident.status == "appealed")
                )
            ).scalar_one()
        ),
        "dead_actions": dead_actions,
        "strikes_period": strikes_count,
        "llm_calls": usage.used_calls,
        "llm_tokens": usage.llm_prompt_tokens + usage.llm_completion_tokens,
        "llm_cost_micros": int(spend.total_cost_micros)
        if spend is not None
        else usage.llm_cost_micros,
    }
    run = DigestRun(
        org_id=org.id,
        period_start=start,
        period_end=moment,
        payload=payload,
    )
    session.add(run)
    org.digest_last_sent_at = moment
    await session.flush()
    return run


async def run_digest_cycle(
    session: AsyncSession,
    *,
    now: datetime | None = None,
    interval_seconds: int | None = None,
) -> dict[str, Any] | None:
    if not await try_advisory_xact_lock(session, LOCK_DIGEST):
        return None
    settings = get_settings()
    moment = now or datetime.now(UTC)
    interval = max(60, int(interval_seconds or settings.digest_interval_seconds))
    orgs = list(
        (
            await session.execute(
                select(Organization).where(
                    Organization.digest_enabled.is_(True),
                    Organization.is_demo.is_(False),
                    Organization.deleted_at.is_(None),
                    Organization.status == "approved",
                )
            )
        )
        .scalars()
        .all()
    )
    generated: list[int] = []
    for org in orgs:
        if org.digest_last_sent_at is not None:
            elapsed = (moment - org.digest_last_sent_at).total_seconds()
            if elapsed < interval:
                continue
        await build_org_digest(session, org, now=moment)
        generated.append(org.id)
    return {"generated": generated, "count": len(generated)}


async def latest_digest(session: AsyncSession, org_id: int) -> DigestRun | None:
    return (
        await session.execute(
            select(DigestRun)
            .where(DigestRun.org_id == org_id)
            .order_by(DigestRun.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
