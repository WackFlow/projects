"""Дневной учёт использования LLM по организациям."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import LlmUsageDaily


def _today_str() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d")


@dataclass(slots=True)
class DailyUsage:
    day: str
    llm_calls: int = 0
    llm_cached_calls: int = 0
    llm_skipped_calls: int = 0
    llm_limit_skips: int = 0
    llm_failed_calls: int = 0
    llm_prompt_tokens: int = 0
    llm_completion_tokens: int = 0
    llm_cost_micros: int = 0
    llm_deflected_calls: int = 0
    tokens_saved: int = 0

    @property
    def used_calls(self) -> int:
        return self.llm_calls

    @property
    def used_tokens(self) -> int:
        return self.llm_prompt_tokens + self.llm_completion_tokens


async def get_daily_usage(
    session: AsyncSession,
    org_id: int | None,
    day: str | None = None,
) -> DailyUsage:
    day_value = day or _today_str()
    if org_id is None:
        return DailyUsage(day=day_value)
    stmt = select(LlmUsageDaily).where(
        LlmUsageDaily.org_id == org_id,
        LlmUsageDaily.day == day_value,
    )
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        return DailyUsage(day=day_value)
    return DailyUsage(
        day=day_value,
        llm_calls=int(row.llm_calls or 0),
        llm_cached_calls=int(row.llm_cached_calls or 0),
        llm_skipped_calls=int(row.llm_skipped_calls or 0),
        llm_limit_skips=int(row.llm_limit_skips or 0),
        llm_failed_calls=int(row.llm_failed_calls or 0),
        llm_prompt_tokens=int(row.llm_prompt_tokens or 0),
        llm_completion_tokens=int(row.llm_completion_tokens or 0),
        llm_cost_micros=int(row.llm_cost_micros or 0),
        llm_deflected_calls=int(row.llm_deflected_calls or 0),
        tokens_saved=int(row.tokens_saved or 0),
    )


async def record_llm_usage(
    session: AsyncSession,
    org_id: int | None,
    *,
    chat_id: int | None = None,
    llm_calls: int = 0,
    llm_cached_calls: int = 0,
    llm_skipped_calls: int = 0,
    llm_limit_skips: int = 0,
    llm_failed_calls: int = 0,
    llm_prompt_tokens: int = 0,
    llm_completion_tokens: int = 0,
    llm_cost_micros: int = 0,
    llm_deflected_calls: int = 0,
    tokens_saved: int = 0,
) -> LlmUsageDaily | None:
    _ = chat_id
    if org_id is None:
        return None
    day_value = _today_str()
    stmt = (
        select(LlmUsageDaily)
        .where(LlmUsageDaily.org_id == org_id, LlmUsageDaily.day == day_value)
        .with_for_update()
    )
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        try:
            async with session.begin_nested():
                row = LlmUsageDaily(
                    org_id=org_id,
                    day=day_value,
                    llm_calls=0,
                    llm_cached_calls=0,
                    llm_skipped_calls=0,
                    llm_limit_skips=0,
                    llm_failed_calls=0,
                    llm_prompt_tokens=0,
                    llm_completion_tokens=0,
                    llm_cost_micros=0,
                    llm_deflected_calls=0,
                    tokens_saved=0,
                )
                session.add(row)
                await session.flush()
        except IntegrityError:
            row = (await session.execute(stmt)).scalar_one()
    row.llm_calls += int(llm_calls)
    row.llm_cached_calls += int(llm_cached_calls)
    row.llm_skipped_calls += int(llm_skipped_calls)
    row.llm_limit_skips += int(llm_limit_skips)
    row.llm_failed_calls += int(llm_failed_calls)
    row.llm_prompt_tokens += int(llm_prompt_tokens)
    row.llm_completion_tokens += int(llm_completion_tokens)
    row.llm_cost_micros += int(llm_cost_micros)
    row.llm_deflected_calls += int(llm_deflected_calls)
    row.tokens_saved += int(tokens_saved)
    await session.flush()
    return row
