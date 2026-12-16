"""Tenant moderation dashboard. All bucket boundaries are UTC, including today."""

from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import Chat, ChatDailyStat, Incident, IncidentAppeal
from app.pipeline.base import Category
from app.services.settings import default_llm_settings, get_setting


def _rate(numerator: int, denominator: int) -> float:
    return min(100.0, round(100 * numerator / denominator, 2)) if denominator else 0.0


async def build_dashboard(
    session: AsyncSession, org_id: int, window: str, chat_id: int | None
) -> dict[str, Any] | None:
    now = datetime.now(UTC)
    hourly = window == "24h"
    step = timedelta(hours=1) if hourly else timedelta(days=1)
    count = int(window[:-1])
    end = now.replace(hour=now.hour if hourly else 0, minute=0, second=0, microsecond=0)
    start = end - (count - 1) * step
    series = {start + i * step: {"messages": 0, "violations": 0} for i in range(count)}
    scope = select(Chat.id, Chat.title, Chat.external_id).where(Chat.org_id == org_id)
    if chat_id is not None:
        scope = scope.where(Chat.id == chat_id)
    titles = {cid: title or external for cid, title, external in await session.execute(scope)}
    if chat_id is not None and not titles:
        return None
    ids = scope.with_only_columns(Chat.id)
    health: defaultdict[int, Counter[str]] = defaultdict(Counter)
    categories = dict.fromkeys([*(c.value for c in Category), "SIMHASH", "RAID"], 0)
    cascade: dict[str, int] = dict.fromkeys(("l0", "l1", "cache", "l2", "tokens_saved"), 0)
    stats = select(ChatDailyStat).where(
        ChatDailyStat.org_id == org_id,
        ChatDailyStat.chat_id.in_(ids),
        ChatDailyStat.day.between(start.date().isoformat(), end.date().isoformat()),
    )
    for stat in await session.scalars(stats):
        day = datetime.fromisoformat(stat.day).replace(tzinfo=UTC)
        hours = (stat.counters or {}).get("_hours", {})
        if hourly:
            # Never interpolate pre-instrumentation daily totals into arbitrary hours.
            buckets = {day + timedelta(hours=int(h)): values for h, values in hours.items()}
        else:
            # Legacy rows have no reliable split between L0 and L1.
            buckets = {
                day: {
                    **stat.categories,
                    "messages": stat.messages_total,
                    "violations": stat.incidents_total,
                    "tokens_saved": stat.tokens_saved,
                    "cache": stat.llm_cached_calls,
                    "l2": stat.llm_calls,
                    "l0": sum(v.get("l0", 0) for v in hours.values()),
                    "l1": sum(v.get("l1", 0) for v in hours.values()),
                }
            }
        for at, values in buckets.items():
            if at not in series:
                continue
            for key in series[at]:
                series[at][key] += values.get(key, 0)
                health[stat.chat_id][key] += values.get(key, 0)
            for totals in (categories, cascade):
                for key in totals:
                    totals[key] += values.get(key, 0)

    # Primary moderation decisions, not delivery attempts. Shadow actions are disjoint.
    actions: dict[str, int] = dict.fromkeys(
        ("warn", "delete", "mute", "kick", "ban", "queued_review", "dry_run"), 0
    )
    incident_scope = (Incident.org_id == org_id, Incident.chat_id.in_(ids))
    decisions = (
        select(
            Incident.chat_id,
            Incident.action_taken,
            Incident.dry_run,
            func.count(),
            func.count().filter(Incident.verdict == "block"),
            func.count().filter(Incident.source == "raid"),
            func.count().filter(Incident.trace["L0"]["simhash_matched"].as_string() == "true"),
        )
        .where(*incident_scope, Incident.created_at.between(start, now))
        .group_by(Incident.chat_id, Incident.action_taken, Incident.dry_run)
    )
    for cid, action, shadow, total, blocked, raids, matches in await session.execute(decisions):
        if cid is None:
            continue
        key = "dry_run" if shadow else action
        if key:
            actions[key] = actions.get(key, 0) + total
        health[cid]["blocks"] += blocked
        categories["RAID"] += raids
        categories["SIMHASH"] += matches

    appeals = dict.fromkeys(("open", "overdue", "resolved", "rejected", "within_sla"), 0)
    a = IncidentAppeal
    tickets = (
        select(
            Incident.chat_id,
            a.status,
            func.count(),
            func.count().filter(a.sla_due_at < now),
            func.count().filter(a.resolved_at <= a.sla_due_at),
        )
        .join(Incident, Incident.id == a.incident_id)
        .where(
            *incident_scope,
            a.org_id == org_id,
            a.kind == "appeal",
            a.created_at.between(start, now),
        )
        .group_by(Incident.chat_id, a.status)
    )
    for cid, status, total, late, timely in await session.execute(tickets):
        if cid is None or status not in ("open", "resolved", "rejected"):
            continue
        appeals[status] += total
        appeals["overdue" if status == "open" else "within_sla"] += (
            late if status == "open" else timely
        )
        health[cid]["appeals"] += total

    labels = (
        select(Incident.chat_id, func.count(func.distinct(a.incident_id)))
        .join(Incident, Incident.id == a.incident_id)
        .where(
            *incident_scope,
            a.org_id == org_id,
            a.label == "false_positive",
            a.created_at.between(start, now),
        )
        .group_by(Incident.chat_id)
    )
    for cid, positives in await session.execute(labels):
        if cid is not None:
            health[cid]["fp"] = positives

    ranked = sorted(titles, key=lambda i: (-health[i]["violations"], -health[i]["messages"], i))
    chats = []
    for cid in ranked[:10]:
        counts = health[cid]
        chats.append(
            {
                "id": cid,
                "title": titles[cid],
                "messages": counts["messages"],
                "violations": counts["violations"],
                "block_rate": _rate(counts["blocks"], counts["messages"]),
                "appeal_rate": _rate(counts["appeals"], counts["violations"]),
                "fp_rate": _rate(counts["fp"], counts["violations"]),
            }
        )

    # Estimate at platform input price, or indicative $1/M tokens if unpriced.
    cfg = {**default_llm_settings(), **await get_setting(session, "llm", {})}
    micros = int(cfg.get("input_cost_per_million_micros") or 1_000_000)
    return {
        "series": [{"bucket": at.isoformat(), **values} for at, values in series.items()],
        "categories": categories,
        "cascade": {**cascade, "usd_saved": round(cascade["tokens_saved"] * micros / 1e12, 8)},
        "chats": chats,
        "actions": actions,
        "appeals": appeals,
    }
