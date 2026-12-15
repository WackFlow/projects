"""Интерфейс кеша: in-memory для локального запуска и Redis для сервера."""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import time
from typing import Any, Protocol

from app.cache.keys import ScopedCache, cache_scope
from app.config import get_settings
from app.core.circuit_breaker import CircuitBreaker

logger = logging.getLogger(__name__)

REDIS_BREAKER_FAILURE_THRESHOLD = 5
REDIS_BREAKER_RECOVERY_SECONDS = 30.0


class Cache(Protocol):
    async def get(self, key: str) -> Any | None: ...
    async def set(self, key: str, value: Any, ttl_seconds: int = 3600) -> None: ...
    async def delete(self, key: str) -> None: ...
    async def incr(self, key: str, ttl_seconds: int = 60) -> int: ...
    async def push_bounded(self, key: str, item: Any, max_len: int, ttl_seconds: int) -> None: ...
    async def get_list(self, key: str) -> list[Any]: ...
    def scope(self, *, org_id: int | None = None, chat_id: int | None = None) -> Cache: ...
    async def close(self) -> None: ...
    async def health(self) -> bool: ...


class MemoryCache:
    """Кеш в памяти процесса с JSON-сериализацией, как у Redis."""

    def __init__(self) -> None:
        self._values: dict[str, tuple[str, float]] = {}
        self._lock = asyncio.Lock()

    def _purge(self, key: str) -> None:
        entry = self._values.get(key)
        if entry is not None and entry[1] <= time.monotonic():
            self._values.pop(key, None)

    async def get(self, key: str) -> Any | None:
        self._purge(key)
        entry = self._values.get(key)
        return None if entry is None else json.loads(entry[0])

    async def set(self, key: str, value: Any, ttl_seconds: int = 3600) -> None:
        if ttl_seconds <= 0:
            self._values.pop(key, None)
            return
        encoded = json.dumps(value, ensure_ascii=False)
        self._values[key] = (encoded, time.monotonic() + ttl_seconds)

    async def delete(self, key: str) -> None:
        self._values.pop(key, None)

    async def incr(self, key: str, ttl_seconds: int = 60) -> int:
        async with self._lock:
            self._purge(key)
            entry = self._values.get(key)
            value = 1 if entry is None else int(json.loads(entry[0])) + 1
            if ttl_seconds <= 0:
                self._values.pop(key, None)
                return value
            expires = time.monotonic() + ttl_seconds if entry is None else entry[1]
            self._values[key] = (json.dumps(value, ensure_ascii=False), expires)
            return value

    async def push_bounded(self, key: str, item: Any, max_len: int, ttl_seconds: int) -> None:
        async with self._lock:
            if max_len <= 0 or ttl_seconds <= 0:
                self._values.pop(key, None)
                return
            self._purge(key)
            entry = self._values.get(key)
            items: list[Any] = []
            if entry is not None:
                decoded = json.loads(entry[0])
                if isinstance(decoded, list):
                    items = decoded
            items.append(item)
            if len(items) > max_len:
                items = items[-max_len:]
            encoded = json.dumps(items, ensure_ascii=False)
            self._values[key] = (encoded, time.monotonic() + ttl_seconds)

    async def get_list(self, key: str) -> list[Any]:
        self._purge(key)
        entry = self._values.get(key)
        if entry is None:
            return []
        decoded = json.loads(entry[0])
        return decoded if isinstance(decoded, list) else []

    def scope(self, *, org_id: int | None = None, chat_id: int | None = None) -> Cache:
        return ScopedCache(self, cache_scope(org_id=org_id, chat_id=chat_id))

    async def clear(self) -> None:
        self._values.clear()

    async def close(self) -> None:
        self._values.clear()

    async def health(self) -> bool:
        return True


class RedisCache:
    """Кеш в Redis с circuit breaker и безопасным memory-fallback."""

    def __init__(
        self,
        url: str = "",
        client: Any | None = None,
        *,
        breaker: CircuitBreaker | None = None,
        fallback: MemoryCache | None = None,
    ) -> None:
        if client is None:
            from redis.asyncio import Redis

            client = Redis.from_url(url, decode_responses=True)
        self._client: Any = client
        self._breaker = breaker or CircuitBreaker(
            "redis",
            failure_threshold=REDIS_BREAKER_FAILURE_THRESHOLD,
            recovery_timeout=REDIS_BREAKER_RECOVERY_SECONDS,
        )
        self._fallback = fallback or MemoryCache()

    @property
    def breaker(self) -> CircuitBreaker:
        return self._breaker

    @property
    def fallback(self) -> MemoryCache:
        return self._fallback

    async def _run_primary(
        self,
        primary: Any,
        fallback: Any,
    ) -> Any:
        if not self._breaker.allow_request():
            return await fallback()
        try:
            result = await primary()
        except asyncio.CancelledError:
            self._breaker.record_failure()
            raise
        except Exception as exc:
            self._breaker.record_failure()
            logger.warning(
                "Redis cache недоступен (%s), используется memory fallback",
                type(exc).__name__,
            )
            return await fallback()
        self._breaker.record_success()
        return result

    async def get(self, key: str) -> Any | None:
        async def primary() -> Any | None:
            raw = await self._client.get(key)
            if raw is None:
                return None
            try:
                return json.loads(raw)
            except json.JSONDecodeError:
                return raw

        async def fallback() -> Any | None:
            return await self._fallback.get(key)

        return await self._run_primary(primary, fallback)

    async def set(self, key: str, value: Any, ttl_seconds: int = 3600) -> None:
        async def primary() -> None:
            if ttl_seconds <= 0:
                await self._client.delete(key)
                return
            await self._client.set(key, json.dumps(value, ensure_ascii=False), ex=ttl_seconds)

        async def fallback() -> None:
            await self._fallback.set(key, value, ttl_seconds)

        await self._run_primary(primary, fallback)

    async def delete(self, key: str) -> None:
        async def primary() -> None:
            await self._client.delete(key)

        async def fallback() -> None:
            await self._fallback.delete(key)

        await self._run_primary(primary, fallback)

    async def incr(self, key: str, ttl_seconds: int = 60) -> int:
        async def primary() -> int:
            value = int(await self._client.incr(key))
            if ttl_seconds <= 0:
                await self._client.delete(key)
                return value
            if value == 1:
                await self._client.expire(key, ttl_seconds)
            return value

        async def fallback() -> int:
            return await self._fallback.incr(key, ttl_seconds)

        return int(await self._run_primary(primary, fallback))

    async def push_bounded(self, key: str, item: Any, max_len: int, ttl_seconds: int) -> None:
        async def primary() -> None:
            if max_len <= 0 or ttl_seconds <= 0:
                await self._client.delete(key)
                return
            payload = json.dumps(item, ensure_ascii=False)
            await self._client.rpush(key, payload)
            await self._client.ltrim(key, -max_len, -1)
            await self._client.expire(key, ttl_seconds)

        async def fallback() -> None:
            await self._fallback.push_bounded(key, item, max_len, ttl_seconds)

        await self._run_primary(primary, fallback)

    async def get_list(self, key: str) -> list[Any]:
        async def primary() -> list[Any]:
            raw_items = await self._client.lrange(key, 0, -1)
            result: list[Any] = []
            for raw in raw_items:
                try:
                    result.append(json.loads(raw))
                except json.JSONDecodeError:
                    result.append(raw)
            return result

        async def fallback() -> list[Any]:
            return await self._fallback.get_list(key)

        return list(await self._run_primary(primary, fallback))

    def scope(self, *, org_id: int | None = None, chat_id: int | None = None) -> Cache:
        return ScopedCache(self, cache_scope(org_id=org_id, chat_id=chat_id))

    async def close(self) -> None:
        close_method = getattr(self._client, "aclose", None) or getattr(self._client, "close", None)
        if close_method is not None:
            try:
                result = close_method()
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:
                logger.warning("Не удалось закрыть Redis-клиент (%s)", type(exc).__name__)
        await self._fallback.close()

    async def health(self) -> bool:
        ping = getattr(self._client, "ping", None)
        if ping is None:
            return True
        try:
            result = await asyncio.wait_for(ping(), timeout=2.0)
            return bool(result)
        except Exception:
            return False


_cache: Cache | None = None
_context_cache: Cache | None = None


def get_cache() -> Cache:
    global _cache
    if _cache is None:
        settings = get_settings()
        _cache = RedisCache(settings.redis_url) if settings.redis_url else MemoryCache()
    return _cache


def set_cache(cache: Cache | None) -> None:
    global _cache
    _cache = cache


def get_context_cache() -> Cache:
    """Эфемерный кеш контекста (отдельный Redis без AOF/save или MemoryCache)."""
    global _context_cache
    if _context_cache is None:
        settings = get_settings()
        _context_cache = (
            RedisCache(settings.context_redis_url) if settings.context_redis_url else MemoryCache()
        )
    return _context_cache


def set_context_cache(cache: Cache | None) -> None:
    global _context_cache
    _context_cache = cache
