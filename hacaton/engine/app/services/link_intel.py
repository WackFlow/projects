"""Разрешение сокращателей и проверка возраста домена по RDAP (с кешем и таймаутом)."""

from __future__ import annotations

import logging
from urllib.parse import urlsplit

import httpx

from app.cache.base import Cache
from app.pipeline.links import SHORTENER_DOMAINS

logger = logging.getLogger(__name__)


async def expand_shorteners(
    urls: tuple[str, ...],
    cache: Cache,
    *,
    timeout: float = 1.5,
    max_links: int = 5,
) -> tuple[str, ...]:
    expanded: list[str] = []
    for url in urls[:max_links]:
        candidate = url if "://" in url else f"https://{url}"
        try:
            host = (urlsplit(candidate).hostname or "").lower().removeprefix("www.")
        except ValueError:
            continue
        if host not in SHORTENER_DOMAINS:
            continue
        key = f"shortener:{candidate}"
        cached = await cache.get(key)
        if isinstance(cached, str):
            expanded.append(cached)
            continue
        try:
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
                response = await client.head(candidate)
            location = response.headers.get("location")
            if location and location.startswith("http"):
                await cache.set(key, location, 3600)
                expanded.append(location)
        except httpx.HTTPError as exc:
            logger.info("Не удалось раскрыть сокращатель %s: %s", candidate, exc)
    return tuple(expanded)


async def domain_age_days(domain: str, cache: Cache, *, timeout: float = 3.0) -> int | None:
    """Вернуть возраст домена в днях по RDAP или None, если неизвестно."""
    key = f"rdap:{domain}"
    cached = await cache.get(key)
    if isinstance(cached, int):
        return cached
    try:
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            response = await client.get(
                f"https://rdap.org/domain/{domain}",
                headers={"Accept": "application/rdap+json"},
            )
            if response.status_code != 200:
                return None
            data = response.json()
        events = data.get("events", [])
        for event in events:
            if event.get("eventAction") == "registration" and event.get("eventDate"):
                from datetime import UTC, datetime

                raw = str(event["eventDate"]).replace("Z", "+00:00")
                registered = datetime.fromisoformat(raw)
                if registered.tzinfo is None:
                    registered = registered.replace(tzinfo=UTC)
                age = (datetime.now(UTC) - registered).days
                await cache.set(key, age, 86400)
                return age
    except (httpx.HTTPError, ValueError, KeyError) as exc:
        logger.info("RDAP недоступен для %s: %s", domain, exc)
    return None
