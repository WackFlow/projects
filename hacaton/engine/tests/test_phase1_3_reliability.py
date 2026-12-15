"""Phase 1.3: PG-locked maintenance loops and bounded external circuit breakers."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import text, update

from app.cache.base import MemoryCache, RedisCache
from app.core.circuit_breaker import (
    CircuitBreaker,
    CircuitBreakerRegistry,
    CircuitState,
    reset_circuit_breakers,
)
from app.db import get_session_factory
from app.models.entities import (
    Membership,
    Organization,
    TelegramNotification,
    User,
)
from app.services import analytics_service
from app.services.analytics_service import fetch_tgstat_analytics, fetch_vk_analytics
from app.services.auth_service import create_demo_session
from app.services.face_control import check_external_reputation
from app.services.llm_client import judge_message, judge_message_detailed, llm_breaker_key
from app.services.maintenance_service import (
    LOCK_AUDIENCE_MAINTENANCE,
    LOCK_DEMO_CLEANUP,
    LOCK_RETENTION_PURGE,
    LOCK_WEBHOOK_DISPATCH,
    advisory_lock_key,
    purge_expired_ingress_receipts,
    run_demo_cleanup_cycle,
    run_maintenance_cycle,
    run_retention_cycle,
    run_webhook_cycle,
    try_advisory_xact_lock,
)
from app.services.settings import LLMConfig


@pytest.fixture(autouse=True)
def _reset_breakers() -> Any:
    reset_circuit_breakers()
    yield
    reset_circuit_breakers()


class _FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_circuit_breaker_bounded_half_open_and_registry_lru() -> None:
    clock = _FakeClock()
    breaker = CircuitBreaker(
        "unit",
        failure_threshold=2,
        recovery_timeout=10.0,
        half_open_max_calls=1,
        clock=clock,
    )
    assert breaker.allow_request() is True
    assert breaker.record_failure() is CircuitState.CLOSED
    assert breaker.record_failure() is CircuitState.OPEN
    assert breaker.allow_request() is False
    assert breaker.retry_after_seconds() == pytest.approx(10.0)

    clock.now += 10.1
    assert breaker.state is CircuitState.HALF_OPEN
    assert breaker.allow_request() is True
    assert breaker.allow_request() is False
    assert breaker.record_failure() is CircuitState.OPEN
    assert breaker.allow_request() is False

    clock.now += 10.1
    assert breaker.allow_request() is True
    breaker.record_success()
    assert breaker.state is CircuitState.CLOSED
    assert breaker.failures == 0

    registry = CircuitBreakerRegistry(max_size=3)
    for name in ("a", "b", "c"):
        registry.get(name)
    registry.get("a")
    registry.get("d")
    assert len(registry) == 3
    assert set(registry.snapshots()) == {"a", "c", "d"}
    assert advisory_lock_key("x") == advisory_lock_key("x")
    assert advisory_lock_key("x") != advisory_lock_key("y")


class _ToggleRedis:
    def __init__(self) -> None:
        self.fail = True
        self.calls = 0
        self.values: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        self.calls += 1
        if self.fail:
            raise ConnectionError("redis down")
        return self.values.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.calls += 1
        if self.fail:
            raise ConnectionError("redis down")
        self.values[key] = value
        return True

    async def delete(self, key: str) -> int:
        self.calls += 1
        if self.fail:
            raise ConnectionError("redis down")
        return int(self.values.pop(key, None) is not None)

    async def incr(self, key: str) -> int:
        self.calls += 1
        if self.fail:
            raise ConnectionError("redis down")
        value = int(self.values.get(key, "0")) + 1
        self.values[key] = str(value)
        return value

    async def expire(self, key: str, ttl: int) -> bool:
        return True

    async def rpush(self, key: str, *values: str) -> int:
        self.calls += 1
        if self.fail:
            raise ConnectionError("redis down")
        return len(values)

    async def ltrim(self, key: str, start: int, stop: int) -> bool:
        return True

    async def lrange(self, key: str, start: int, stop: int) -> list[str]:
        self.calls += 1
        if self.fail:
            raise ConnectionError("redis down")
        return []

    async def aclose(self) -> None:
        return None


async def test_redis_breaker_uses_memory_fallback_and_recovers() -> None:
    clock = _FakeClock()
    client = _ToggleRedis()
    breaker = CircuitBreaker(
        "redis-test",
        failure_threshold=2,
        recovery_timeout=10.0,
        clock=clock,
    )
    cache = RedisCache(client=client, breaker=breaker)

    assert await cache.get("missing") is None
    assert await cache.get("missing") is None
    assert breaker.state is CircuitState.OPEN
    calls_at_open = client.calls

    await cache.set("k", {"v": 1}, 60)
    assert await cache.get("k") == {"v": 1}
    assert await cache.incr("counter", 30) == 1
    assert await cache.get("counter") == 1
    assert client.calls == calls_at_open

    client.fail = False
    clock.now += 10.1
    await cache.set("recovered", "ok", 60)
    assert breaker.state is CircuitState.CLOSED
    assert await cache.get("recovered") == "ok"
    assert client.calls > calls_at_open


async def test_llm_breaker_opens_and_falls_back_to_manual_review(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    async def failing_post(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(httpx.AsyncClient, "post", failing_post)
    config = LLMConfig(
        provider="nanogpt",
        base_url="https://llm-breaker.example.invalid/v1",
        model="deepseek/test",
        api_key="test-key",
        max_tokens=100,
        timeout_seconds=1,
        enabled=True,
        daily_limit=100,
    )
    cache = MemoryCache()
    for _ in range(5):
        attempt = await judge_message_detailed(
            text="проверка",
            rules_text="",
            context=[],
            config=config,
            cache=cache,
            org_id=1,
        )
        assert attempt.status == "http_error"
    assert calls == 5

    opened = await judge_message_detailed(
        text="проверка",
        rules_text="",
        context=[],
        config=config,
        cache=cache,
        org_id=1,
    )
    assert opened.status == "circuit_open"
    assert opened.called is False
    assert calls == 5
    assert llm_breaker_key(config).startswith("llm:")
    assert (
        await judge_message(
            text="проверка",
            rules_text="",
            context=[],
            config=config,
            cache=cache,
            org_id=1,
        )
        is None
    )
    assert calls == 5


async def test_tgstat_and_vk_breakers_open_with_manual_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    async def failing_get_json(
        url: str,
        params: dict[str, Any],
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> dict[str, Any]:
        calls.append(url)
        return {"status": "timeout"}

    monkeypatch.setattr(analytics_service, "http_get_json", failing_get_json)
    cache = MemoryCache()
    for _ in range(5):
        result = await fetch_tgstat_analytics(
            cache,
            org_id=1,
            api_key="secret",
            channel="@breaker_channel",
        )
        assert result["status"] == "timeout"
        assert result["fallback"] == "manual"
    assert len(calls) == 5
    opened = await fetch_tgstat_analytics(
        cache,
        org_id=1,
        api_key="secret",
        channel="@breaker_channel",
    )
    assert opened["status"] == "circuit_open"
    assert opened["fallback"] == "manual"
    assert len(calls) == 5

    scoped = cache.scope(org_id=1)
    await scoped.set(
        "analytics:tgstat:@cached_channel",
        {"source": "tgstat", "status": "ok", "items": [], "fallback": "manual"},
        900,
    )
    cached = await fetch_tgstat_analytics(
        cache,
        org_id=1,
        api_key="secret",
        channel="@cached_channel",
    )
    assert cached["cached"] is True

    for _ in range(5):
        vk = await fetch_vk_analytics(
            cache,
            org_id=1,
            group_id="123456",
            token="vk-secret",
        )
        assert vk["status"] == "timeout"
        assert vk["fallback"] == "manual"
    assert len(calls) == 10
    vk_opened = await fetch_vk_analytics(
        cache,
        org_id=1,
        group_id="123456",
        token="vk-secret",
    )
    assert vk_opened["status"] == "circuit_open"
    assert vk_opened["fallback"] == "manual"
    assert len(calls) == 10


async def test_cas_and_lols_breakers_fail_open(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    async def failing_get(self: Any, url: str, headers: dict[str, str] | None = None) -> Any:
        nonlocal calls
        calls += 1
        raise httpx.TimeoutException("timeout")

    monkeypatch.setattr(httpx.AsyncClient, "get", failing_get)
    cache = MemoryCache()
    for index in range(5):
        result = await check_external_reputation(
            cache.scope(org_id=1, chat_id=1),
            str(1000 + index),
            ["cas"],
        )
        assert result.checked is False and result.flagged is False
    opened = await check_external_reputation(
        cache.scope(org_id=1, chat_id=1),
        "2000",
        ["cas"],
    )
    assert opened.checked is False and opened.flagged is False
    assert opened["providers"]["cas"].get("circuit_open") is True
    assert calls == 5

    for index in range(5):
        lols = await check_external_reputation(
            cache.scope(org_id=1, chat_id=1),
            str(3000 + index),
            ["lols"],
            lols_api_key="test-lols-key",
        )
        assert lols.checked is False and lols.flagged is False
    lols_opened = await check_external_reputation(
        cache.scope(org_id=1, chat_id=1),
        "4000",
        ["lols"],
        lols_api_key="test-lols-key",
    )
    assert lols_opened["providers"]["lols"].get("circuit_open") is True
    assert calls == 10


async def test_pg_advisory_locks_exclude_multiple_workers(client: AsyncClient) -> None:
    _ = client
    factory = get_session_factory()
    locks = (
        LOCK_WEBHOOK_DISPATCH,
        LOCK_AUDIENCE_MAINTENANCE,
        LOCK_RETENTION_PURGE,
        LOCK_DEMO_CLEANUP,
    )
    async with factory() as holder:
        for name in locks:
            assert await try_advisory_xact_lock(holder, name) is True
        async with factory() as worker:
            assert await run_webhook_cycle(worker) is None
            assert await run_maintenance_cycle(worker, MemoryCache()) is None
            assert await run_retention_cycle(worker) is None
            assert await run_demo_cleanup_cycle(worker) is None
        await holder.rollback()

    async with factory() as fresh:
        for name in locks:
            assert await try_advisory_xact_lock(fresh, name) is True
        await fresh.rollback()

    lock_name = f"concurrent-{uuid4().hex}"
    acquired = asyncio.Event()
    release = asyncio.Event()

    async def first_worker() -> bool:
        async with factory() as session:
            held = await try_advisory_xact_lock(session, lock_name)
            acquired.set()
            await release.wait()
            await session.rollback()
            return held

    async def second_worker() -> bool:
        await acquired.wait()
        async with factory() as session:
            held = await try_advisory_xact_lock(session, lock_name)
            await session.rollback()
            return held

    first_task = asyncio.create_task(first_worker())
    await acquired.wait()
    second_result = await second_worker()
    release.set()
    assert await first_task is True
    assert second_result is False


async def test_retention_cycle_cleans_expired_ingress_receipts(client: AsyncClient) -> None:
    _ = client
    factory = get_session_factory()
    now = datetime.now(UTC)
    async with factory() as session:
        await session.execute(
            text(
                "CREATE TEMP TABLE ingress_receipts ("
                "id serial primary key, expires_at timestamptz not null) ON COMMIT PRESERVE ROWS"
            )
        )
        await session.execute(
            text("INSERT INTO ingress_receipts (expires_at) VALUES (:old), (:new)"),
            {
                "old": now - timedelta(minutes=5),
                "new": now + timedelta(hours=1),
            },
        )
        deleted = await purge_expired_ingress_receipts(session, now=now)
        assert deleted == 1
        remaining = (
            await session.execute(text("SELECT count(*) FROM ingress_receipts"))
        ).scalar_one()
        assert remaining == 1
        result = await run_retention_cycle(session, now=now)
        assert result is not None
        assert result["ingress_receipts_deleted"] == 0
        await session.rollback()


async def test_demo_cleanup_removes_only_expired_demo_organizations(client: AsyncClient) -> None:
    _ = client
    factory = get_session_factory()
    now = datetime.now(UTC)
    async with factory() as session:
        _, old_org, _ = await create_demo_session(session)
        _, fresh_org, _ = await create_demo_session(session)
        regular = Organization(
            name="Regular Org",
            slug=f"regular-{uuid4().hex[:8]}",
            status="approved",
            is_demo=False,
        )
        session.add(regular)
        await session.flush()
        await session.execute(
            update(Organization)
            .where(Organization.id == old_org.id)
            .values(created_at=now - timedelta(hours=48))
        )
        old_org_id = old_org.id
        fresh_org_id = fresh_org.id
        old_owner_id = old_org.owner_user_id
        regular_id = regular.id
        await session.commit()

    async with factory() as session:
        deleted = await run_demo_cleanup_cycle(session, now=now)
        await session.commit()
    assert deleted == 1

    async with factory() as session:
        assert await session.get(Organization, old_org_id) is None
        assert await session.get(User, old_owner_id) is None
        assert await session.get(Organization, fresh_org_id) is not None
        assert await session.get(Organization, regular_id) is not None


async def test_demo_cleanup_preserves_real_accounts_and_external_notifications(
    client: AsyncClient,
) -> None:
    _ = client
    factory = get_session_factory()
    now = datetime.now(UTC)
    async with factory() as session:
        real_user = User(name="Real Telegram User", telegram_id=9_123_456_789)
        session.add(real_user)
        await session.flush()
        approved = Organization(
            name="Approved Org",
            slug=f"approved-{uuid4().hex[:8]}",
            status="approved",
            owner_user_id=real_user.id,
            is_demo=False,
        )
        old_demo = Organization(
            name="Expired Demo Owned By Real User",
            slug=f"demo-edge-{uuid4().hex[:8]}",
            status="demo",
            owner_user_id=real_user.id,
            is_demo=True,
            created_at=now - timedelta(hours=48),
        )
        session.add_all([approved, old_demo])
        await session.flush()
        session.add(Membership(org_id=approved.id, user_id=real_user.id, role="owner"))
        session.add(Membership(org_id=old_demo.id, user_id=real_user.id, role="owner"))
        outside_notification = TelegramNotification(
            telegram_id=real_user.telegram_id or 0,
            user_id=real_user.id,
            org_id=approved.id,
            kind="org_pending",
            text="keep me",
        )
        demo_notification = TelegramNotification(
            telegram_id=real_user.telegram_id or 0,
            user_id=real_user.id,
            org_id=old_demo.id,
            kind="org_pending",
            text="delete me",
        )
        session.add_all([outside_notification, demo_notification])
        await session.flush()
        real_user_id = real_user.id
        approved_id = approved.id
        old_demo_id = old_demo.id
        outside_notification_id = outside_notification.id
        demo_notification_id = demo_notification.id
        await session.commit()

    async with factory() as session:
        deleted = await run_demo_cleanup_cycle(session, now=now)
        await session.commit()
    assert deleted == 1

    async with factory() as session:
        assert await session.get(Organization, old_demo_id) is None
        assert await session.get(Organization, approved_id) is not None
        real_after = await session.get(User, real_user_id)
        assert real_after is not None
        assert real_after.telegram_id == 9_123_456_789
        assert await session.get(TelegramNotification, outside_notification_id) is not None
        assert await session.get(TelegramNotification, demo_notification_id) is None
