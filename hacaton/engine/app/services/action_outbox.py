"""Персистентный outbox действий: упорядоченная выдача, bucket-лимиты, retry/DLQ."""

from __future__ import annotations

import random
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import exists, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models.entities import ActionExecution, ActionRateBucket, Strike, UserActivity


async def confirm_incident_strike(session: AsyncSession, execution: ActionExecution) -> None:
    if execution.platform != "telegram" or execution.incident_id is None:
        return
    payload = execution.attempt.get("payload") or {}
    if not isinstance(payload, dict) or not isinstance(payload.get("params"), dict):
        return
    strike_id = payload["params"].get("pending_strike_id")
    if type(strike_id) is not int or execution.action_type not in {"mute", "ban", "kick"}:
        return
    strike = await session.scalar(
        select(Strike)
        .where(
            Strike.id == strike_id,
            Strike.chat_id == execution.chat_id,
            Strike.incident_id == execution.incident_id,
            Strike.kind == execution.action_type,
            Strike.platform_user_id == str(payload.get("user_id")),
            Strike.active.is_(False),
        )
        .with_for_update()
    )
    if strike is None:
        return
    # Consume the pending reference once, including across duplicate delivery reports.
    prior = await session.scalar(
        select(ActionExecution.id)
        .where(
            ActionExecution.incident_id == execution.incident_id,
            ActionExecution.action_type == execution.action_type,
            ActionExecution.ok.is_(True),
            ActionExecution.attempt["payload"]["params"]["pending_strike_id"].as_integer()
            == strike_id,
        )
        .limit(1)
    )
    if prior is not None:
        return
    strike.active = True
    if strike.duration_minutes:
        strike.expires_at = datetime.now(UTC) + timedelta(minutes=strike.duration_minutes)
    activity = await session.scalar(
        select(UserActivity)
        .where(
            UserActivity.chat_id == strike.chat_id,
            UserActivity.platform_user_id == strike.platform_user_id,
        )
        .with_for_update()
    )
    if activity is not None:
        activity.strikes_count += 1


OUTBOX_STATUSES: tuple[str, ...] = ("pending", "in_progress", "completed", "dead")
MAX_ATTEMPTS = 5
MAX_BACKOFF_SECONDS = 300.0
BASE_BACKOFF_SECONDS = 2.0
CLAIM_LEASE_SECONDS = 120.0
GLOBAL_BUCKET_KEY = "global"
GLOBAL_BUCKET_CAPACITY = 30.0
GLOBAL_BUCKET_REFILL_PER_SECOND = 30.0
CHAT_BUCKET_CAPACITY = 20.0
CHAT_BUCKET_REFILL_PER_SECOND = 20.0 / 60.0
PENDING_RESULT: dict[str, Any] = {
    "ok": False,
    "pending": True,
    "detail": "ожидает исполнения адаптером площадки",
}
_RETRY_AFTER_RE = re.compile(r"retry\s+after\s+(\d+(?:\.\d+)?)", re.IGNORECASE)
_NON_RETRYABLE_ERROR_TYPES = frozenset(
    {
        "TelegramBadRequest",
        "TelegramForbiddenError",
        "unsupported",
        "not_configured",
        "invalid_target",
        "vk_api_error",
    }
)
_NON_RETRYABLE_MARKERS = (
    "not enough rights",
    "недостаточно прав",
    "unsupported",
    "не поддерживает",
    "chat not found",
    "чат не найден",
    "user not found",
    "пользователь не найден",
)


class OutboxError(Exception):
    def __init__(self, message: str, *, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


class OutboxNotFoundError(OutboxError):
    def __init__(self, message: str = "Действие не найдено") -> None:
        super().__init__(message, status_code=404)


class OutboxConflictError(OutboxError):
    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=409)


@dataclass(frozen=True, slots=True)
class BucketSpec:
    capacity: float
    refill_per_second: float


GLOBAL_BUCKET = BucketSpec(GLOBAL_BUCKET_CAPACITY, GLOBAL_BUCKET_REFILL_PER_SECOND)
CHAT_BUCKET = BucketSpec(CHAT_BUCKET_CAPACITY, CHAT_BUCKET_REFILL_PER_SECOND)


def _ensure_utc(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _iso(value: datetime | None) -> str | None:
    return _ensure_utc(value).isoformat() if value is not None else None


def backoff_delay_seconds(attempt: int, *, rng: Callable[[], float] | None = None) -> float:
    """Jittered exponential backoff: 2,4,8,16... s, cap 300s, equal jitter."""
    step = max(1, int(attempt)) - 1
    exponent = min(step, 30)
    base = min(MAX_BACKOFF_SECONDS, BASE_BACKOFF_SECONDS * (2**exponent))
    random_value = rng() if rng is not None else random.random()
    random_value = min(1.0, max(0.0, float(random_value)))
    delay = base * (0.5 + 0.5 * random_value)
    return min(MAX_BACKOFF_SECONDS, max(0.0, delay))


def _extract_retry_after(retry_after_seconds: float | None, detail: str) -> float | None:
    if retry_after_seconds is not None:
        try:
            value = float(retry_after_seconds)
        except (TypeError, ValueError):
            value = None
        if value is not None and value > 0:
            return value
    match = _RETRY_AFTER_RE.search(detail or "")
    if match:
        try:
            value = float(match.group(1))
            if value > 0:
                return value
        except ValueError:
            return None
    return None


def is_retryable_failure(
    *,
    error_type: str,
    error_code: int | None,
    detail: str,
    retry_after_seconds: float | None = None,
) -> bool:
    if error_code == 429 or retry_after_seconds is not None:
        return True
    lowered_detail = (detail or "").lower()
    if any(marker in lowered_detail for marker in _NON_RETRYABLE_MARKERS):
        return False
    if error_type in _NON_RETRYABLE_ERROR_TYPES:
        return False
    if error_code is not None and 400 <= int(error_code) < 500 and int(error_code) != 429:
        return False
    if error_code is not None and int(error_code) >= 500:
        return True
    lowered_type = (error_type or "").lower()
    if any(marker in lowered_type for marker in ("retryafter", "flood", "timeout", "network")):
        return True
    return True


async def _ensure_bucket_row(
    session: AsyncSession, key: str, now: datetime, spec: BucketSpec
) -> ActionRateBucket:
    await session.execute(
        pg_insert(ActionRateBucket)
        .values(key=key, tokens=spec.capacity, updated_at=now)
        .on_conflict_do_nothing(index_elements=["key"])
    )
    stmt = select(ActionRateBucket).where(ActionRateBucket.key == key).with_for_update()
    bucket = (await session.execute(stmt)).scalar_one()
    return bucket


def _refill_bucket(bucket: ActionRateBucket, spec: BucketSpec, now: datetime) -> float:
    updated = _ensure_utc(bucket.updated_at)
    elapsed = max(0.0, (now - updated).total_seconds())
    tokens = float(bucket.tokens or 0.0) + elapsed * spec.refill_per_second
    tokens = min(spec.capacity, max(0.0, tokens))
    bucket.tokens = tokens
    bucket.updated_at = now
    return tokens


def queue_item(execution: ActionExecution) -> dict[str, Any]:
    attempt = execution.attempt or {}
    return {
        "id": execution.id,
        "org_id": execution.org_id,
        "chat_id": execution.external_chat_id,
        "chat_db_id": execution.chat_id,
        "platform": execution.platform,
        "action": attempt.get("payload"),
        "attempt": attempt,
        "verdict": execution.verdict,
        "created_at": _iso(execution.created_at),
        "idempotency_key": execution.idempotency_key,
        "status": execution.status,
        "attempts": int(execution.attempts or 0),
        "claim_generation": int(execution.claim_generation or 0),
        "max_attempts": int(execution.max_attempts or MAX_ATTEMPTS),
        "next_attempt_at": _iso(execution.next_attempt_at),
        "lease_until": _iso(execution.lease_until),
    }


def dead_item(execution: ActionExecution) -> dict[str, Any]:
    return {
        "id": execution.id,
        "org_id": execution.org_id,
        "chat_id": execution.external_chat_id,
        "chat_db_id": execution.chat_id,
        "platform": execution.platform,
        "message_id": execution.message_id,
        "action_type": execution.action_type,
        "attempts": int(execution.attempts or 0),
        "max_attempts": int(execution.max_attempts or MAX_ATTEMPTS),
        "idempotency_key": execution.idempotency_key,
        "verdict": execution.verdict,
        "attempt": execution.attempt,
        "result": execution.result,
        "diagnostics": execution.diagnostics or {},
        "ok": bool(execution.ok),
        "created_at": _iso(execution.created_at),
        "last_attempt_at": _iso(execution.last_attempt_at),
        "completed_at": _iso(execution.completed_at),
        "dead_at": _iso(execution.dead_at),
        "next_attempt_at": _iso(execution.next_attempt_at),
    }


def _mark_dead(
    execution: ActionExecution,
    *,
    now: datetime,
    dead_reason: str,
    detail: str,
    error_type: str,
    error_code: int | None,
    result: dict[str, Any],
) -> None:
    execution.status = "dead"
    execution.ok = False
    execution.dead_at = now
    execution.completed_at = now
    execution.claimed_at = None
    execution.lease_until = None
    execution.next_attempt_at = now
    result.update(
        {
            "pending": False,
            "ok": False,
            "dead": True,
            "dead_reason": dead_reason,
            "detail": detail,
            "error_type": error_type,
            "error_code": error_code,
            "status": "dead",
            "attempts": int(execution.attempts or 0),
            "max_attempts": int(execution.max_attempts or MAX_ATTEMPTS),
            "next_attempt_at": None,
        }
    )
    execution.result = result
    diagnostics = dict(execution.diagnostics or {})
    diagnostics["dead_reason"] = dead_reason
    diagnostics["dead_at"] = now.isoformat()
    execution.diagnostics = diagnostics


async def recover_expired_leases(
    session: AsyncSession,
    *,
    platform: str | None = None,
    now: datetime | None = None,
) -> list[int]:
    """Вернуть в очередь или в dead действия с истёкшим lease."""
    moment = _ensure_utc(now)
    stmt = (
        select(ActionExecution)
        .where(
            ActionExecution.status == "in_progress",
            ActionExecution.lease_until.is_not(None),
            ActionExecution.lease_until <= moment,
        )
        .order_by(ActionExecution.id.asc())
        .with_for_update(skip_locked=True)
    )
    if platform is not None:
        stmt = stmt.where(ActionExecution.platform == platform)
    rows = list((await session.execute(stmt)).scalars().all())
    recovered: list[int] = []
    for execution in rows:
        result = dict(execution.result or {})
        diagnostics = dict(execution.diagnostics or {})
        history = list(diagnostics.get("history") or [])
        event = {
            "attempt": int(execution.attempts or 0),
            "at": moment.isoformat(),
            "ok": False,
            "error_type": "lease_expired",
            "detail": "lease истёк до получения результата",
            "retryable": True,
        }
        history.append(event)
        diagnostics["history"] = history[-10:]
        diagnostics["last_failure"] = event
        execution.diagnostics = diagnostics
        attempts = int(execution.attempts or 0)
        max_attempts = int(execution.max_attempts or MAX_ATTEMPTS)
        if attempts >= max_attempts:
            result["attempts"] = attempts
            result["max_attempts"] = max_attempts
            _mark_dead(
                execution,
                now=moment,
                dead_reason="lease_expired_max_attempts",
                detail="lease истёк, попытки исчерпаны",
                error_type="lease_expired",
                error_code=None,
                result=result,
            )
        else:
            execution.status = "pending"
            execution.claimed_at = None
            execution.lease_until = None
            execution.next_attempt_at = moment
            result.update(
                {
                    "pending": True,
                    "ok": False,
                    "status": "pending",
                    "detail": "lease истёк, действие возвращено в очередь",
                    "error_type": "lease_expired",
                    "error_code": None,
                    "attempts": attempts,
                    "max_attempts": max_attempts,
                }
            )
            execution.result = result
        recovered.append(execution.id)
    if recovered:
        await session.flush()
    return recovered


async def claim_actions(
    session: AsyncSession,
    *,
    platform: str = "telegram",
    limit: int = 50,
    now: datetime | None = None,
    lease_seconds: float = CLAIM_LEASE_SECONDS,
) -> list[ActionExecution]:
    """Атомарно выдать готовые действия с учётом порядка по чату и token bucket."""
    moment = _ensure_utc(now)
    await recover_expired_leases(session, platform=platform, now=moment)

    # Глобальный bucket-lock сериализует выдачу и защищает от гонок между воркерами.
    global_bucket = await _ensure_bucket_row(session, GLOBAL_BUCKET_KEY, moment, GLOBAL_BUCKET)
    global_tokens = _refill_bucket(global_bucket, GLOBAL_BUCKET, moment)

    max_results = max(1, int(limit))
    candidate_limit = min(500, max(50, max_results * 4))
    current = aliased(ActionExecution)
    previous = aliased(ActionExecution)
    blocked = exists(
        select(previous.id).where(
            previous.chat_id == current.chat_id,
            previous.id < current.id,
            previous.status.in_(("pending", "in_progress")),
        )
    )
    candidate_stmt = (
        select(current)
        .where(
            current.platform == platform,
            current.status == "pending",
            current.next_attempt_at <= moment,
            ~blocked,
        )
        .order_by(current.id.asc())
        .limit(candidate_limit)
        .with_for_update(skip_locked=True)
    )
    candidates = list((await session.execute(candidate_stmt)).scalars().all())

    chat_buckets: dict[int, ActionRateBucket] = {}
    claimed: list[ActionExecution] = []
    for execution in candidates:
        if len(claimed) >= max_results or global_tokens < 1.0:
            break
        chat_bucket = chat_buckets.get(execution.chat_id)
        if chat_bucket is None:
            chat_bucket = await _ensure_bucket_row(
                session, f"chat:{execution.chat_id}", moment, CHAT_BUCKET
            )
            chat_buckets[execution.chat_id] = chat_bucket
        chat_tokens = _refill_bucket(chat_bucket, CHAT_BUCKET, moment)
        if chat_tokens < 1.0:
            continue
        chat_bucket.tokens = chat_tokens - 1.0
        global_tokens -= 1.0
        execution.status = "in_progress"
        execution.claimed_at = moment
        execution.lease_until = moment + timedelta(seconds=lease_seconds)
        execution.attempts = int(execution.attempts or 0) + 1
        execution.claim_generation = int(execution.claim_generation or 0) + 1
        execution.last_attempt_at = moment
        claimed.append(execution)

    if global_tokens >= 0.0:
        global_bucket.tokens = min(GLOBAL_BUCKET.capacity, max(0.0, global_tokens))
        global_bucket.updated_at = moment
    if claimed:
        await session.flush()
    return claimed


async def complete_action_result(
    session: AsyncSession,
    execution_id: int,
    *,
    ok: bool,
    detail: str = "",
    error_type: str = "",
    error_code: int | None = None,
    idempotency_key: str | None = None,
    retry_after_seconds: float | None = None,
    http_status: int | None = None,
    claim_generation: int | None = None,
    now: datetime | None = None,
    rng: Callable[[], float] | None = None,
) -> ActionExecution:
    """Идемпотентно записать результат; неуспех -> backoff/Retry-After или dead."""
    moment = _ensure_utc(now)
    stmt = select(ActionExecution).where(ActionExecution.id == execution_id).with_for_update()
    execution = (await session.execute(stmt)).scalar_one_or_none()
    if execution is None:
        raise OutboxNotFoundError()
    inline = (execution.diagnostics or {}).get("inline_sanction") is True
    if inline and (not idempotency_key or claim_generation is None):
        raise OutboxConflictError("Для подтверждения команды нужен ключ исполнения")
    if idempotency_key is not None and execution.idempotency_key != idempotency_key:
        raise OutboxConflictError("idempotency_key не соответствует действию")
    current_generation = int(execution.claim_generation or 0)
    if claim_generation is not None and int(claim_generation) != current_generation:
        raise OutboxConflictError("Результат относится к устаревшему claim (fencing token)")
    if execution.status in {"completed", "dead"}:
        if inline and execution.ok != ok:
            raise OutboxConflictError("Команда уже завершена с другим результатом")
        return execution
    if execution.status == "pending":
        recorded_generation = (execution.result or {}).get("attempt_recorded")
        if (
            recorded_generation is not None
            and current_generation > 0
            and int(recorded_generation) == current_generation
            and (execution.result or {}).get("status") == "pending"
        ):
            # Повтор результата за уже обработанную попытку (например, ретрай HTTP).
            return execution
        raise OutboxConflictError("Действие не заклеймлено: результат устарел или повторён")

    attempts = max(1, int(execution.attempts or 0))
    max_attempts = int(execution.max_attempts or MAX_ATTEMPTS)
    execution.attempts = attempts
    execution.max_attempts = max_attempts
    execution.last_attempt_at = moment
    result = dict(execution.result or {})
    diagnostics = dict(execution.diagnostics or {})
    detected_retry_after = (
        _extract_retry_after(retry_after_seconds, detail or "") if not ok else None
    )

    base_fields: dict[str, Any] = {
        "ok": bool(ok),
        "detail": detail or "",
        "error_type": error_type or "",
        "error_code": error_code,
        "http_status": http_status,
        "idempotency_key": execution.idempotency_key,
        "attempts": attempts,
        "max_attempts": max_attempts,
    }

    if ok:
        await confirm_incident_strike(session, execution)
        if inline:
            from app.core.events import Action
            from app.models.entities import Chat, Organization
            from app.services.commands import apply_sanction

            chat = await session.scalar(
                select(Chat)
                .join(Organization, Organization.id == Chat.org_id)
                .where(
                    Chat.id == execution.chat_id,
                    Chat.org_id == execution.org_id,
                    Chat.external_id == execution.external_chat_id,
                    Chat.platform == "telegram",
                    Chat.status == "active",
                    Organization.status == "approved",
                    Organization.deleted_at.is_(None),
                    Organization.is_demo.is_(False),
                )
                .with_for_update(of=Chat)
            )
            if chat is None:
                raise OutboxConflictError("Чат команды недоступен")
            attempt = execution.attempt
            await apply_sanction(
                session,
                chat,
                Action.model_validate(attempt["payload"]),
                attempt["reason"],
                attempt.get("username"),
            )
        execution.status = "completed"
        execution.ok = True
        execution.completed_at = moment
        execution.dead_at = None
        execution.claimed_at = None
        execution.lease_until = None
        result.update(
            {
                **base_fields,
                "pending": False,
                "dead": False,
                "status": "completed",
                "attempt_recorded": current_generation,
                "completed_at": moment.isoformat(),
                "next_attempt_at": None,
                "retry_after_seconds": None,
            }
        )
        execution.result = result
        event = {
            "attempt": attempts,
            "at": moment.isoformat(),
            "ok": True,
            "detail": (detail or "")[:500],
            "error_type": error_type or "",
            "error_code": error_code,
            "http_status": http_status,
        }
        history = list(diagnostics.get("history") or [])
        history.append(event)
        diagnostics["history"] = history[-10:]
        diagnostics["last_result"] = event
        diagnostics.pop("dead_reason", None)
        execution.diagnostics = diagnostics
        await session.flush()
        return execution

    retryable = is_retryable_failure(
        error_type=error_type,
        error_code=error_code,
        detail=detail,
        retry_after_seconds=detected_retry_after,
    )
    failure_event: dict[str, Any] = {
        "attempt": attempts,
        "at": moment.isoformat(),
        "ok": False,
        "detail": (detail or "")[:500],
        "error_type": error_type or "",
        "error_code": error_code,
        "http_status": http_status,
        "retryable": retryable,
        "retry_after_seconds": detected_retry_after,
    }
    history = list(diagnostics.get("history") or [])
    history.append(failure_event)
    diagnostics["history"] = history[-10:]
    diagnostics["last_failure"] = failure_event

    if not retryable:
        execution.diagnostics = diagnostics
        _mark_dead(
            execution,
            now=moment,
            dead_reason="non_retryable",
            detail=detail or "ошибка не подлежит повтору",
            error_type=error_type or "",
            error_code=error_code,
            result={**result, **base_fields},
        )
        await session.flush()
        return execution

    if attempts >= max_attempts:
        result.update(base_fields)
        execution.diagnostics = diagnostics
        _mark_dead(
            execution,
            now=moment,
            dead_reason="max_attempts_exhausted",
            detail=detail or "исчерпаны попытки исполнения",
            error_type=error_type or "",
            error_code=error_code,
            result=result,
        )
        await session.flush()
        return execution

    if detected_retry_after is not None:
        delay = max(1.0, detected_retry_after)
        delay_reason = "retry_after"
    else:
        delay = backoff_delay_seconds(attempts, rng=rng)
        delay_reason = "exponential_jitter"
    next_at = moment + timedelta(seconds=delay)
    execution.status = "pending"
    execution.ok = False
    execution.claimed_at = None
    execution.lease_until = None
    execution.completed_at = None
    execution.dead_at = None
    execution.next_attempt_at = next_at
    result.update(
        {
            **base_fields,
            "pending": True,
            "dead": False,
            "status": "pending",
            "attempt_recorded": current_generation,
            "next_attempt_at": next_at.isoformat(),
            "backoff_seconds": delay,
            "backoff_reason": delay_reason,
            "retry_after_seconds": detected_retry_after,
        }
    )
    execution.result = result
    diagnostics["next_attempt_at"] = next_at.isoformat()
    diagnostics["backoff_seconds"] = delay
    diagnostics["backoff_reason"] = delay_reason
    execution.diagnostics = diagnostics
    await session.flush()
    return execution


async def requeue_dead_action(
    session: AsyncSession,
    execution_id: int,
    *,
    org_id: int | None = None,
    now: datetime | None = None,
) -> ActionExecution:
    moment = _ensure_utc(now)
    stmt = select(ActionExecution).where(ActionExecution.id == execution_id)
    if org_id is not None:
        stmt = stmt.where(ActionExecution.org_id == org_id)
    stmt = stmt.with_for_update()
    execution = (await session.execute(stmt)).scalar_one_or_none()
    if execution is None:
        raise OutboxNotFoundError()
    if execution.status != "dead":
        raise OutboxConflictError("В очередь можно вернуть только мёртвое действие (dead)")
    diagnostics = dict(execution.diagnostics or {})
    if diagnostics.get("demo_sample"):
        raise OutboxConflictError("Демонстрационные действия нельзя отправить повторно")
    if diagnostics.get("inline_sanction"):
        raise OutboxConflictError("Повторите команду в Telegram для новой проверки прав")
    diagnostics["requeued_at"] = moment.isoformat()
    diagnostics["previous_dead_reason"] = diagnostics.get("dead_reason")
    diagnostics["requeue_count"] = int(diagnostics.get("requeue_count", 0)) + 1
    execution.status = "pending"
    execution.attempts = 0
    execution.max_attempts = MAX_ATTEMPTS
    execution.next_attempt_at = moment
    execution.claimed_at = None
    execution.lease_until = None
    execution.completed_at = None
    execution.dead_at = None
    execution.ok = False
    execution.diagnostics = diagnostics
    execution.result = {
        **PENDING_RESULT,
        "requeued": True,
        "requeued_at": moment.isoformat(),
        "attempts": 0,
        "max_attempts": MAX_ATTEMPTS,
    }
    await session.flush()
    return execution


async def outbox_summary(
    session: AsyncSession,
    *,
    org_id: int | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    moment = _ensure_utc(now)
    base_filter = [ActionExecution.org_id == org_id] if org_id is not None else []
    count_rows = (
        await session.execute(
            select(ActionExecution.status, func.count())
            .where(*base_filter)
            .group_by(ActionExecution.status)
        )
    ).all()
    counts = {status: 0 for status in OUTBOX_STATUSES}
    for status, count in count_rows:
        counts[str(status)] = int(count)
    active_filter = [
        *base_filter,
        ActionExecution.status.in_(("pending", "in_progress")),
    ]
    oldest = (
        await session.execute(select(func.min(ActionExecution.created_at)).where(*active_filter))
    ).scalar_one()
    deadline_rows = (
        await session.execute(
            select(ActionExecution.platform, ActionExecution.status, func.count())
            .where(*base_filter)
            .group_by(ActionExecution.platform, ActionExecution.status)
        )
    ).all()
    platforms: dict[str, dict[str, Any]] = {}
    for platform, status, count in deadline_rows:
        entry = platforms.setdefault(
            str(platform),
            {
                "pending": 0,
                "in_progress": 0,
                "completed": 0,
                "dead": 0,
                "queue_depth": 0,
                "oldest_age_seconds": None,
                "oldest_created_at": None,
            },
        )
        entry[str(status)] = int(count)
    platform_oldest_rows = (
        await session.execute(
            select(
                ActionExecution.platform,
                func.min(ActionExecution.created_at),
            )
            .where(*active_filter)
            .group_by(ActionExecution.platform)
        )
    ).all()
    for platform, platform_oldest in platform_oldest_rows:
        entry = platforms.setdefault(
            str(platform),
            {
                "pending": 0,
                "in_progress": 0,
                "completed": 0,
                "dead": 0,
                "queue_depth": 0,
                "oldest_age_seconds": None,
                "oldest_created_at": None,
            },
        )
        entry["oldest_created_at"] = _iso(platform_oldest)
        if platform_oldest is not None:
            entry["oldest_age_seconds"] = round(
                max(0.0, (moment - _ensure_utc(platform_oldest)).total_seconds()), 3
            )
    for entry in platforms.values():
        entry["queue_depth"] = int(entry.get("pending", 0)) + int(entry.get("in_progress", 0))
    queue_depth = int(counts.get("pending", 0)) + int(counts.get("in_progress", 0))
    return {
        "now": moment.isoformat(),
        "org_id": org_id,
        "pending": int(counts.get("pending", 0)),
        "in_progress": int(counts.get("in_progress", 0)),
        "completed": int(counts.get("completed", 0)),
        "dead": int(counts.get("dead", 0)),
        "queue_depth": queue_depth,
        "oldest_age_seconds": (
            round(max(0.0, (moment - _ensure_utc(oldest)).total_seconds()), 3)
            if oldest is not None
            else None
        ),
        "oldest_created_at": _iso(oldest),
        "platforms": platforms,
    }


async def list_dead_actions(
    session: AsyncSession,
    *,
    org_id: int | None = None,
    limit: int = 50,
    offset: int = 0,
) -> dict[str, Any]:
    filters = [ActionExecution.status == "dead"]
    if org_id is not None:
        filters.append(ActionExecution.org_id == org_id)
    total = int(
        (
            await session.execute(select(func.count()).select_from(ActionExecution).where(*filters))
        ).scalar_one()
    )
    stmt = (
        select(ActionExecution)
        .where(*filters)
        .order_by(ActionExecution.dead_at.desc().nullslast(), ActionExecution.id.desc())
        .limit(max(1, min(200, int(limit))))
        .offset(max(0, int(offset)))
    )
    rows = list((await session.execute(stmt)).scalars().all())
    return {"items": [dead_item(row) for row in rows], "total": total}
