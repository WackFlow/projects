"""UTC-дневной USD-бюджет LLM, раздельный учёт platform/BYOK и ledger запросов."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.entities import LlmRequestLedger, LlmSpendDaily


def utc_day(now: datetime | None = None) -> str:
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).strftime("%Y-%m-%d")


def usd_to_micros(value: float) -> int:
    return max(0, round(float(value) * 1_000_000))


@dataclass(slots=True)
class BudgetState:
    day: str
    org_spend_micros: int
    global_spend_micros: int
    org_limit_micros: int
    global_limit_micros: int
    exceeded: bool
    reason: str | None = None

    @property
    def org_usd(self) -> float:
        return self.org_spend_micros / 1_000_000

    @property
    def global_usd(self) -> float:
        return self.global_spend_micros / 1_000_000


async def get_spend(
    session: AsyncSession,
    *,
    scope_type: str,
    scope_id: int,
    now: datetime | None = None,
) -> LlmSpendDaily | None:
    stmt = select(LlmSpendDaily).where(
        LlmSpendDaily.scope_type == scope_type,
        LlmSpendDaily.scope_id == scope_id,
        LlmSpendDaily.day == utc_day(now),
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_budget_state(
    session: AsyncSession,
    org_id: int | None,
    *,
    org_limit_micros: int = 0,
    now: datetime | None = None,
) -> BudgetState:
    settings = get_settings()
    day = utc_day(now)
    global_limit = usd_to_micros(settings.ai_budget_usd)
    global_row = await get_spend(session, scope_type="global", scope_id=0, now=now)
    global_spent = int(global_row.total_cost_micros or 0) if global_row is not None else 0
    org_spent = 0
    if org_id is not None:
        org_row = await get_spend(session, scope_type="org", scope_id=org_id, now=now)
        org_spent = int(org_row.total_cost_micros or 0) if org_row is not None else 0
    reason: str | None = None
    if global_limit > 0 and global_spent >= global_limit:
        reason = "global_budget_exceeded"
    elif org_limit_micros > 0 and org_spent >= org_limit_micros:
        reason = "org_budget_exceeded"
    return BudgetState(
        day=day,
        org_spend_micros=org_spent,
        global_spend_micros=global_spent,
        org_limit_micros=org_limit_micros,
        global_limit_micros=global_limit,
        exceeded=reason is not None,
        reason=reason,
    )


async def _add_spend_row(
    session: AsyncSession,
    *,
    scope_type: str,
    scope_id: int,
    day: str,
    cost_micros: int,
    is_byok: bool,
    prompt_tokens: int,
    completion_tokens: int,
    requests: int,
) -> None:
    stmt = (
        select(LlmSpendDaily)
        .where(
            LlmSpendDaily.scope_type == scope_type,
            LlmSpendDaily.scope_id == scope_id,
            LlmSpendDaily.day == day,
        )
        .with_for_update()
    )
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        try:
            async with session.begin_nested():
                row = LlmSpendDaily(
                    scope_type=scope_type,
                    scope_id=scope_id,
                    day=day,
                    platform_cost_micros=0,
                    byok_cost_micros=0,
                    total_cost_micros=0,
                    prompt_tokens=0,
                    completion_tokens=0,
                    requests=0,
                )
                session.add(row)
                await session.flush()
        except IntegrityError:
            row = (await session.execute(stmt)).scalar_one()
    if is_byok:
        row.byok_cost_micros = int(row.byok_cost_micros or 0) + int(cost_micros)
    else:
        row.platform_cost_micros = int(row.platform_cost_micros or 0) + int(cost_micros)
    row.total_cost_micros = int(row.total_cost_micros or 0) + int(cost_micros)
    row.prompt_tokens = int(row.prompt_tokens or 0) + int(prompt_tokens)
    row.completion_tokens = int(row.completion_tokens or 0) + int(completion_tokens)
    row.requests = int(row.requests or 0) + int(requests)
    await session.flush()


async def record_llm_spend(
    session: AsyncSession,
    org_id: int | None,
    *,
    cost_micros: int,
    is_byok: bool,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    now: datetime | None = None,
) -> None:
    day = utc_day(now)
    await _add_spend_row(
        session,
        scope_type="global",
        scope_id=0,
        day=day,
        cost_micros=cost_micros,
        is_byok=is_byok,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        requests=1,
    )
    if org_id is not None:
        await _add_spend_row(
            session,
            scope_type="org",
            scope_id=org_id,
            day=day,
            cost_micros=cost_micros,
            is_byok=is_byok,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            requests=1,
        )


def ledger_key(org_id: int | None, dedup_id: str) -> str:
    return f"org:{org_id if org_id is not None else 'platform'}:{dedup_id.strip()[:180]}"


async def get_ledger_entry(session: AsyncSession, idempotency_key: str) -> LlmRequestLedger | None:
    return (
        await session.execute(
            select(LlmRequestLedger).where(LlmRequestLedger.idempotency_key == idempotency_key)
        )
    ).scalar_one_or_none()


async def record_ledger_entry(
    session: AsyncSession,
    *,
    idempotency_key: str | None,
    org_id: int | None,
    chat_id: int | None,
    provider: str,
    model: str,
    tier: str,
    prompt_version: str,
    status: str,
    prompt_tokens: int,
    completion_tokens: int,
    cost_micros: int,
    is_byok: bool,
    decision: dict[str, Any] | None = None,
) -> LlmRequestLedger | None:
    if not idempotency_key:
        return None
    existing = await get_ledger_entry(session, idempotency_key)
    if existing is not None:
        return existing
    try:
        async with session.begin_nested():
            row = LlmRequestLedger(
                idempotency_key=idempotency_key,
                org_id=org_id,
                chat_id=chat_id,
                provider=provider,
                model=model,
                tier=tier,
                prompt_version=prompt_version,
                status=status,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cost_micros=cost_micros,
                is_byok=is_byok,
                decision=decision,
            )
            session.add(row)
            await session.flush()
        return row
    except IntegrityError:
        return await get_ledger_entry(session, idempotency_key)


def default_ledger_window(now: datetime | None = None) -> datetime:
    moment = now or datetime.now(UTC)
    return moment - timedelta(days=30)
