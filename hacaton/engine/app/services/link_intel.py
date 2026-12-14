"""Безопасная заглушка для внешнего обогащения ссылок.

L1 не открывает чужие ссылки и не делает DNS/HTTP-запросов из внутренней сети.
Любое будущее обогащение должно использовать ``assert_safe_outbound_url`` из
``app.pipeline.links`` и работать только через внешний изолированный резолвер.
"""

from __future__ import annotations

import logging

from app.cache.base import Cache

logger = logging.getLogger(__name__)


async def expand_shorteners(
    urls: tuple[str, ...],
    cache: Cache,
    *,
    timeout: float = 1.5,
    max_links: int = 5,
) -> tuple[str, ...]:
    _ = (urls, cache, timeout, max_links)
    logger.debug("Раскрытие сокращателей отключено: L1 не открывает внешние ссылки")
    return ()


async def domain_age_days(domain: str, cache: Cache, *, timeout: float = 3.0) -> int | None:
    _ = (domain, cache, timeout)
    return None
