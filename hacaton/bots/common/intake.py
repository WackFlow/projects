"""Общий контур приёма событий адаптерами: идентификаторы доставки и ретраи 503."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from bots.common.engine_client import EngineError

logger = logging.getLogger(__name__)


RETRYABLE_ENGINE_STATUS_CODES = frozenset({503})
DEFAULT_RETRY_ATTEMPTS = 5
DEFAULT_RETRY_BASE_DELAY = 0.05
DEFAULT_RETRY_MAX_DELAY = 1.0


def is_retryable_engine_error(exc: BaseException) -> bool:
    """Транзиентная перегрузка движка (503), при которой доставку нужно повторить."""
    return isinstance(exc, EngineError) and exc.status_code in RETRYABLE_ENGINE_STATUS_CODES


def attach_delivery_ids(
    event: dict[str, Any] | None,
    *,
    bot_id: str | int | None = None,
    update_id: str | int | None = None,
) -> dict[str, Any] | None:
    """Добавить стабильные bot_id/update_id в Event-словарь, не затирая отсутствующие поля."""
    if event is None:
        return None
    if bot_id is not None:
        event["bot_id"] = bot_id
    if update_id is not None:
        event["update_id"] = update_id
    return event


async def retry_engine_call[T](
    call: Callable[[], Awaitable[T]],
    *,
    max_attempts: int | None = DEFAULT_RETRY_ATTEMPTS,
    base_delay: float = DEFAULT_RETRY_BASE_DELAY,
    max_delay: float = DEFAULT_RETRY_MAX_DELAY,
) -> T:
    """Повторить вызов движка только при 503; отмена и прочие ошибки пробрасываются.

    max_attempts=None означает бесконечные повторы с ограниченной задержкой.
    """
    limit = None if max_attempts is None else max(1, int(max_attempts))
    delay = max(0.0, min(float(base_delay), float(max_delay)))
    attempt = 0
    while True:
        attempt += 1
        try:
            return await call()
        except EngineError as exc:
            retryable = is_retryable_engine_error(exc)
            exhausted = limit is not None and attempt >= limit
            if not retryable or exhausted:
                if retryable:
                    logger.warning("Движок недоступен (503), попытки исчерпаны")
                raise
            if limit is None:
                logger.warning(
                    "Движок недоступен (503), повтор %s (без лимита) через %.2f с",
                    attempt + 1,
                    delay,
                )
            else:
                logger.warning(
                    "Движок недоступен (503), повтор %s/%s через %.2f с",
                    attempt + 1,
                    limit,
                    delay,
                )
            await asyncio.sleep(delay)
            delay = min(max_delay, delay * 2)


async def send_event_with_retry(
    send: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]],
    event: dict[str, Any],
    **retry_options: Any,
) -> dict[str, Any]:
    return await retry_engine_call(lambda: send(event), **retry_options)
