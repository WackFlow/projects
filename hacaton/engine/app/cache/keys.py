"""Ключи и изолированные области видимости кеша."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.cache.base import Cache


def cache_scope(*, org_id: int | None = None, chat_id: int | None = None) -> str:
    """Построить префикс изоляции по организации и чату."""
    return f"org:{org_id or 'platform'}:chat:{chat_id or '-'}"


class ScopedCache:
    """Обёртка над Cache, добавляющая префикс изоляции ко всем ключам."""

    def __init__(self, cache: Cache, prefix: str) -> None:
        self._cache = cache
        self._prefix = prefix

    def _key(self, key: str) -> str:
        return f"{self._prefix}:{key}" if self._prefix else key

    async def get(self, key: str) -> Any | None:
        return await self._cache.get(self._key(key))

    async def set(self, key: str, value: Any, ttl_seconds: int = 3600) -> None:
        await self._cache.set(self._key(key), value, ttl_seconds)

    async def delete(self, key: str) -> None:
        await self._cache.delete(self._key(key))

    async def incr(self, key: str, ttl_seconds: int = 60) -> int:
        return await self._cache.incr(self._key(key), ttl_seconds)

    async def push_bounded(self, key: str, item: Any, max_len: int, ttl_seconds: int) -> None:
        await self._cache.push_bounded(self._key(key), item, max_len, ttl_seconds)

    async def get_list(self, key: str) -> list[Any]:
        return await self._cache.get_list(self._key(key))

    def scope(self, *, org_id: int | None = None, chat_id: int | None = None) -> Cache:
        new_prefix = cache_scope(org_id=org_id, chat_id=chat_id)
        combined = f"{self._prefix}:{new_prefix}" if self._prefix else new_prefix
        return ScopedCache(self._cache, combined)

    async def close(self) -> None:
        await self._cache.close()

    async def health(self) -> bool:
        return await self._cache.health()
