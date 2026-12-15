"""Тесты кеша Stage 3: паритет MemoryCache/RedisCache, TTL, scope и close."""

from __future__ import annotations

import os
from typing import Any

import pytest

from app.cache import base as cache_base
from app.cache.base import MemoryCache, RedisCache
from app.cache.keys import cache_scope


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _FakeAsyncRedis:
    """Минимальный in-memory fake redis.asyncio для проверки RedisCache."""

    def __init__(self, clock: _Clock) -> None:
        self.clock = clock
        self.values: dict[str, str] = {}
        self.lists: dict[str, list[str]] = {}
        self.expires: dict[str, float] = {}
        self.closed = False

    def _purge(self, key: str) -> None:
        expires = self.expires.get(key)
        if expires is not None and expires <= self.clock.monotonic():
            self.values.pop(key, None)
            self.lists.pop(key, None)
            self.expires.pop(key, None)

    async def get(self, key: str) -> str | None:
        self._purge(key)
        return self.values.get(key)

    async def set(self, key: str, value: Any, ex: int | float | None = None) -> bool:
        self.values[key] = str(value)
        self.lists.pop(key, None)
        if ex is not None and ex > 0:
            self.expires[key] = self.clock.monotonic() + ex
        else:
            self.expires.pop(key, None)
        return True

    async def delete(self, key: str) -> int:
        existed = key in self.values or key in self.lists
        self.values.pop(key, None)
        self.lists.pop(key, None)
        self.expires.pop(key, None)
        return int(existed)

    async def incr(self, key: str) -> int:
        self._purge(key)
        current = int(self.values.get(key, "0")) + 1
        self.values[key] = str(current)
        return current

    async def expire(self, key: str, ttl: int | float) -> bool:
        self._purge(key)
        if key not in self.values and key not in self.lists:
            return False
        self.expires[key] = self.clock.monotonic() + ttl
        return True

    async def rpush(self, key: str, *values: str) -> int:
        self._purge(key)
        bucket = self.lists.setdefault(key, [])
        bucket.extend(str(value) for value in values)
        return len(bucket)

    async def ltrim(self, key: str, start: int, stop: int) -> bool:
        self._purge(key)
        bucket = self.lists.get(key)
        if bucket is None:
            return True
        if stop == -1:
            self.lists[key] = bucket[start:]
        else:
            self.lists[key] = bucket[start : stop + 1]
        return True

    async def lrange(self, key: str, start: int, stop: int) -> list[str]:
        self._purge(key)
        bucket = self.lists.get(key)
        if bucket is None:
            return []
        if stop == -1:
            return list(bucket[start:])
        return list(bucket[start : stop + 1])

    async def aclose(self) -> None:
        self.closed = True


def _make_caches(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[_Clock, MemoryCache, RedisCache, _FakeAsyncRedis]:
    clock = _Clock()
    monkeypatch.setattr(cache_base, "time", clock)
    memory = MemoryCache()
    fake = _FakeAsyncRedis(clock)
    redis = RedisCache(client=fake)
    return clock, memory, redis, fake


async def test_memory_and_redis_cache_ttl_json_incr_push_and_close(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock, memory, redis, fake = _make_caches(monkeypatch)
    caches = (memory, redis)
    for cache in caches:
        await cache.set("json", {"a": [1, 2]}, 10)
        first = await cache.get("json")
        assert isinstance(first, dict)
        assert first == {"a": [1, 2]}
        first["a"].append(3)
        assert await cache.get("json") == {"a": [1, 2]}

        await cache.set("short", {"v": 1}, 5)
        await cache.set("deleted", "v", 10)
        await cache.delete("deleted")
        assert await cache.get("deleted") is None
        await cache.set("zero", "v", 10)
        await cache.set("zero", "v2", 0)
        assert await cache.get("zero") is None

        assert await cache.incr("counter", 10) == 1
        assert await cache.incr("counter", 10) == 2
        for index in range(5):
            await cache.push_bounded("lst", {"i": index}, max_len=3, ttl_seconds=20)
        assert await cache.get_list("lst") == [{"i": 2}, {"i": 3}, {"i": 4}]
        await cache.push_bounded("lst_zero", {"i": 1}, max_len=0, ttl_seconds=20)
        assert await cache.get_list("lst_zero") == []
        await cache.set("pb_ttl", "v", 10)
        await cache.push_bounded("pb_ttl", {"i": 1}, max_len=5, ttl_seconds=0)
        assert await cache.get_list("pb_ttl") == []
        assert await cache.get("pb_ttl") is None
        assert await cache.incr("zero_incr", 0) == 1
        assert await cache.get("zero_incr") is None

    clock.advance(5.1)
    for cache in caches:
        assert await cache.get("short") is None
        assert await cache.get("json") == {"a": [1, 2]}

    clock.advance(0.9)
    for cache in caches:
        assert await cache.incr("counter", 100) == 3
        assert await cache.get("counter") == 3
    clock.advance(5.1)
    for cache in caches:
        assert await cache.get("counter") is None

    await memory.set("after_close", "v", 10)
    await memory.close()
    assert await memory.get("after_close") is None
    await redis.close()
    assert fake.closed is True


async def test_cache_scope_isolation_and_nested_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clock, memory, redis, fake = _make_caches(monkeypatch)
    assert cache_scope(org_id=1, chat_id=10) == "org:1:chat:10"
    assert cache_scope() == "org:platform:chat:-"

    for cache in (memory, redis):
        first = cache.scope(org_id=1, chat_id=10)
        second = cache.scope(org_id=2, chat_id=10)
        third = cache.scope(org_id=1, chat_id=11)
        await first.set("key", "v1", 60)
        assert await first.get("key") == "v1"
        assert await second.get("key") is None
        assert await third.get("key") is None
        await second.set("key", "v2", 60)
        assert await first.get("key") == "v1"
        assert await second.get("key") == "v2"
        nested = first.scope(org_id=2, chat_id=20)
        await nested.set("key", "nested", 60)
        assert await nested.get("key") == "nested"
        assert await first.get("key") == "v1"
        assert await cache.scope(org_id=1, chat_id=10).get("key") == "v1"
        await first.delete("key")
        assert await first.get("key") is None
        assert await second.get("key") == "v2"

    assert any("org:1:chat:10:org:2:chat:20:key" in key for key in memory._values)
    assert any("org:1:chat:10:org:2:chat:20:key" in key for key in fake.values)


@pytest.mark.skipif(not os.getenv("REDIS_URL"), reason="REDIS_URL не задан")
async def test_real_redis_cache_optional() -> None:
    cache = RedisCache(url=os.environ["REDIS_URL"])
    try:
        await cache.set("stage3:test:key", {"ok": True}, 5)
        assert await cache.get("stage3:test:key") == {"ok": True}
    finally:
        await cache.delete("stage3:test:key")
        await cache.close()
