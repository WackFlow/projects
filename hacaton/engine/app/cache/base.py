"""Интерфейс кеша: in-memory для локального запуска и Redis для сервера."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Protocol

from app.config import get_settings


class Cache(Protocol):
    async def get(self, key: str) -> Any | None: ...
    async def set(self, key: str, value: Any, ttl_seconds: int = 3600) -> None: ...
    async def delete(self, key: str) -> None: ...
    async def incr(self, key: str, ttl_seconds: int = 60) -> int: ...
    async def push_bounded(self, key: str, item: Any, max_len: int, ttl_seconds: int) -> None: ...
    async def get_list(self, key: str) -> list[Any]: ...
    async def close(self) -> None: ...


class MemoryCache:
    def __init__(self) -> None:
        self._values: dict[str, tuple[Any, float]] = {}
        self._lock = asyncio.Lock()

    def _purge(self, key: str) -> None:
        entry = self._values.get(key)
        if entry is not None and entry[1] <= time.monotonic():
            self._values.pop(key, None)

    async def get(self, key: str) -> Any | None:
        self._purge(key)
        entry = self._values.get(key)
        return None if entry is None else entry[0]

    async def set(self, key: str, value: Any, ttl_seconds: int = 3600) -> None:
        self._values[key] = (value, time.monotonic() + ttl_seconds)

    async def delete(self, key: str) -> None:
        self._values.pop(key, None)

    async def incr(self, key: str, ttl_seconds: int = 60) -> int:
        async with self._lock:
            self._purge(key)
            entry = self._values.get(key)
            if entry is None:
                value = 1
                expires = time.monotonic() + ttl_seconds
            else:
                value = int(entry[0]) + 1
                expires = entry[1]
            self._values[key] = (value, expires)
            return value

    async def push_bounded(self, key: str, item: Any, max_len: int, ttl_seconds: int) -> None:
        async with self._lock:
            self._purge(key)
            entry = self._values.get(key)
            items: list[Any] = list(entry[0]) if entry is not None else []
            items.append(item)
            if len(items) > max_len:
                items = items[-max_len:]
            expires = time.monotonic() + ttl_seconds
            self._values[key] = (items, expires)

    async def get_list(self, key: str) -> list[Any]:
        self._purge(key)
        entry = self._values.get(key)
        return list(entry[0]) if entry is not None else []

    async def clear(self) -> None:
        self._values.clear()

    async def close(self) -> None:
        self._values.clear()


class RedisCache:
    def __init__(self, url: str) -> None:
        from redis.asyncio import Redis

        self._client: Any = Redis.from_url(url, decode_responses=True)

    async def get(self, key: str) -> Any | None:
        raw = await self._client.get(key)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw

    async def set(self, key: str, value: Any, ttl_seconds: int = 3600) -> None:
        await self._client.set(key, json.dumps(value, ensure_ascii=False), ex=ttl_seconds)

    async def delete(self, key: str) -> None:
        await self._client.delete(key)

    async def incr(self, key: str, ttl_seconds: int = 60) -> int:
        value = int(await self._client.incr(key))
        if value == 1:
            await self._client.expire(key, ttl_seconds)
        return value

    async def push_bounded(self, key: str, item: Any, max_len: int, ttl_seconds: int) -> None:
        await self._client.rpush(key, json.dumps(item, ensure_ascii=False))
        await self._client.ltrim(key, -max_len, -1)
        await self._client.expire(key, ttl_seconds)

    async def get_list(self, key: str) -> list[Any]:
        raw_items = await self._client.lrange(key, 0, -1)
        result: list[Any] = []
        for raw in raw_items:
            try:
                result.append(json.loads(raw))
            except json.JSONDecodeError:
                result.append(raw)
        return result

    async def close(self) -> None:
        await self._client.aclose()


_cache: Cache | None = None


def get_cache() -> Cache:
    global _cache
    if _cache is None:
        settings = get_settings()
        _cache = RedisCache(settings.redis_url) if settings.redis_url else MemoryCache()
    return _cache


def set_cache(cache: Cache | None) -> None:
    global _cache
    _cache = cache
