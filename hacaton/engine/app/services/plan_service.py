"""Тарифные планы Trial/Free/Pro/Enterprise, квоты и сводка использования."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import Chat, ChatDailyStat, Organization, Webhook
from app.services.llm_budget import get_spend, utc_day
from app.services.llm_usage import get_daily_usage

DEFAULT_PLANS: dict[str, dict[str, int]] = {
    "trial": {
        "max_chats": 20,
        "max_messages_per_day": 10000,
        "llm_daily_token_limit": 200000,
        "llm_daily_usd_limit_micros": 1_000_000,
        "max_webhooks": 5,
        "max_events_per_minute": 600,
        "duration_days": 14,
    },
    "free": {
        "max_chats": 2,
        "max_messages_per_day": 1000,
        "llm_daily_token_limit": 50000,
        "llm_daily_usd_limit_micros": 250_000,
        "max_webhooks": 1,
        "max_events_per_minute": 120,
        "duration_days": 0,
    },
    "pro": {
        "max_chats": 100,
        "max_messages_per_day": 100000,
        "llm_daily_token_limit": 5_000_000,
        "llm_daily_usd_limit_micros": 20_000_000,
        "max_webhooks": 25,
        "max_events_per_minute": 1500,
        "duration_days": 0,
    },
    "enterprise": {
        "max_chats": 500,
        "max_messages_per_day": 0,
        "llm_daily_token_limit": 0,
        "llm_daily_usd_limit_micros": 0,
        "max_webhooks": 100,
        "max_events_per_minute": 6000,
        "duration_days": 0,
    },
}
PLAN_ALIASES = {"free": "free", "trial": "trial", "pro": "pro", "enterprise": "enterprise"}
LIMIT_FIELDS = (
    "max_chats",
    "max_messages_per_day",
    "llm_daily_token_limit",
    "llm_daily_usd_limit_micros",
    "max_webhooks",
    "max_events_per_minute",
)


def normalize_plan(plan: str | None) -> str:
    key = (plan or "trial").strip().lower()
    if key not in PLAN_ALIASES:
        raise ValueError("plan: trial, free, pro или enterprise")
    return PLAN_ALIASES[key]


async def get_plans_config(session: AsyncSession) -> dict[str, dict[str, int]]:
    from app.services.settings import get_setting

    plans = deepcopy(DEFAULT_PLANS)
    overrides = await get_setting(session, "plans", {})
    if isinstance(overrides, dict):
        for name, values in overrides.items():
            key = str(name).strip().lower()
            if key in plans and isinstance(values, dict):
                for field in (*LIMIT_FIELDS, "duration_days"):
                    if field in values:
                        try:
                            plans[key][field] = max(0, int(values[field]))
                        except (TypeError, ValueError):
                            continue
    return plans


def apply_plan_fields(org: Organization, plan: str, limits: dict[str, int]) -> None:
    for field in LIMIT_FIELDS:
        value = int(limits.get(field, 0))
        setattr(org, field, value)


async def set_org_plan(
    session: AsyncSession,
    org: Organization,
    plan: str,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    key = normalize_plan(plan)
    plans = await get_plans_config(session)
    limits = plans[key]
    moment = now or datetime.now(UTC)
    apply_plan_fields(org, key, limits)
    org.plan = key
    duration = int(limits.get("duration_days", 0) or 0)
    org.trial_ends_at = (
        moment + timedelta(days=duration) if key == "trial" and duration > 0 else None
    )
    await session.flush()
    return {"plan": key, "limits": {field: int(limits.get(field, 0)) for field in LIMIT_FIELDS}}


async def org_usage_summary(session: AsyncSession, org: Organization) -> dict[str, Any]:
    day = utc_day()
    chats_count = int(
        (
            await session.execute(
                select(func.count()).select_from(Chat).where(Chat.org_id == org.id)
            )
        ).scalar_one()
    )
    webhooks_count = int(
        (
            await session.execute(
                select(func.count()).select_from(Webhook).where(Webhook.org_id == org.id)
            )
        ).scalar_one()
    )
    messages_today = int(
        (
            await session.execute(
                select(func.coalesce(func.sum(ChatDailyStat.messages_total), 0)).where(
                    ChatDailyStat.org_id == org.id,
                    ChatDailyStat.day == day,
                )
            )
        ).scalar_one()
    )
    usage = await get_daily_usage(session, org.id, day=day)
    spend = await get_spend(session, scope_type="org", scope_id=org.id)
    llm_tokens = int(usage.llm_prompt_tokens + usage.llm_completion_tokens)
    llm_cost_micros = int(spend.total_cost_micros) if spend is not None else usage.llm_cost_micros
    plans = await get_plans_config(session)
    plan_key = org.plan if org.plan in plans else "trial"
    plan_limits = plans[plan_key]
    quotas = {
        field: int(getattr(org, field, 0) or plan_limits.get(field, 0)) for field in LIMIT_FIELDS
    }
    usage_map = {
        "chats": chats_count,
        "messages_today": messages_today,
        "llm_tokens_today": llm_tokens,
        "llm_cost_micros_today": llm_cost_micros,
        "webhooks": webhooks_count,
    }
    limit_map = {
        "chats": quotas["max_chats"],
        "messages_today": quotas["max_messages_per_day"],
        "llm_tokens_today": quotas["llm_daily_token_limit"],
        "llm_cost_micros_today": quotas["llm_daily_usd_limit_micros"],
        "webhooks": quotas["max_webhooks"],
    }
    exceeded = {
        key: bool(limit_map[key] > 0 and usage_map[key] >= limit_map[key]) for key in usage_map
    }
    return {
        "day": day,
        "plan": plan_key,
        "trial_ends_at": org.trial_ends_at.isoformat() if org.trial_ends_at else None,
        "quotas": quotas,
        "usage": usage_map,
        "limits": limit_map,
        "exceeded": exceeded,
        "plans_available": sorted(plans.keys()),
    }
