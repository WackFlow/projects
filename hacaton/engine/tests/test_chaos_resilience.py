"""Phase 7.3 chaos: Redis outage, LLM timeout, Telegram 429, replica contention."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.cache.base import MemoryCache, RedisCache
from app.core.circuit_breaker import CircuitBreaker, CircuitState, reset_circuit_breakers
from app.core.events import ChatInfo, Event, EventResponse, MessageInfo, UserInfo
from app.db import get_session_factory
from app.models.entities import (
    ActionExecution,
    Chat,
    Incident,
    IngressReceipt,
    Organization,
    PolicyVersion,
)
from app.services import analysis_service
from app.services.action_outbox import (
    OutboxConflictError,
    claim_actions,
    complete_action_result,
    requeue_dead_action,
)
from app.services.audience_service import enqueue_action
from app.services.auth_service import issue_token
from app.services.event_service import get_or_create_chat, handle_event, load_chat
from app.services.llm_client import JudgeAttempt, judge_message_detailed
from app.services.readiness_service import check_readiness
from app.services.settings import LLMConfig
from tests.conftest import INTERNAL_HEADERS, TEST_DB, approve_test_org


class _FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _FlakyRedis:
    def __init__(self) -> None:
        self.fail = True
        self.values: dict[str, str] = {}
        self.lists: dict[str, list[str]] = {}
        self.pings = 0

    def _check(self) -> None:
        if self.fail:
            raise ConnectionError("redis replica down")

    async def ping(self) -> bool:
        self.pings += 1
        self._check()
        return True

    async def get(self, key: str) -> str | None:
        self._check()
        return self.values.get(key)

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        _ = ex
        self._check()
        self.values[key] = value
        return True

    async def delete(self, key: str) -> int:
        self._check()
        removed = int(key in self.values)
        self.values.pop(key, None)
        self.lists.pop(key, None)
        return removed

    async def incr(self, key: str) -> int:
        self._check()
        value = int(self.values.get(key, "0")) + 1
        self.values[key] = str(value)
        return value

    async def expire(self, key: str, ttl: int) -> bool:
        _ = (key, ttl)
        return True

    async def rpush(self, key: str, *values: str) -> int:
        self._check()
        self.lists.setdefault(key, []).extend(values)
        return len(self.lists[key])

    async def ltrim(self, key: str, start: int, stop: int) -> bool:
        self._check()
        items = self.lists.get(key, [])
        self.lists[key] = items[start:] if stop == -1 else items[start : stop + 1]
        return True

    async def lrange(self, key: str, start: int, stop: int) -> list[str]:
        self._check()
        return list(self.lists.get(key, []))


@pytest.fixture(autouse=True)
def _reset_breakers() -> Any:
    reset_circuit_breakers()
    yield
    reset_circuit_breakers()


async def test_redis_outage_falls_back_and_recovers_after_half_open() -> None:
    clock = _FakeClock()
    client = _FlakyRedis()
    breaker = CircuitBreaker("chaos-redis", failure_threshold=2, recovery_timeout=10.0, clock=clock)
    cache = RedisCache(client=client, breaker=breaker)

    assert await cache.health() is False
    assert client.pings == 1
    assert await cache.get("missing") is None
    assert await cache.get("missing") is None
    assert breaker.state is CircuitState.OPEN

    # Пока Redis лежит, breaker открыт, но операции продолжают работать через memory fallback.
    await cache.set("fallback-key", {"ok": True}, 60)
    assert await cache.get("fallback-key") == {"ok": True}
    assert await cache.incr("fallback-counter", 30) == 1
    assert await cache.get("fallback-counter") == 1
    assert breaker.state is CircuitState.OPEN

    client.fail = False
    assert await cache.health() is True
    clock.now += 10.1
    await cache.set("recovered-key", "redis-value", 60)
    assert breaker.state is CircuitState.CLOSED
    assert await cache.get("recovered-key") == "redis-value"
    await cache.close()


async def test_llm_timeout_is_contained_and_falls_back_to_manual_review(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _ = client
    calls = 0

    async def timeout_post(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        _ = (args, kwargs)
        raise httpx.ReadTimeout("llm timeout")

    monkeypatch.setattr(httpx.AsyncClient, "post", timeout_post)
    config = LLMConfig(
        provider="nanogpt",
        base_url="https://93.184.216.34/v1",
        model="timeout-model",
        api_key="test-key",
        max_tokens=100,
        timeout_seconds=0.5,
        enabled=True,
        daily_limit=100,
    )
    cache = MemoryCache()
    for _ in range(5):
        attempt = await judge_message_detailed(
            text="проверка таймаута",
            rules_text="",
            context=[],
            config=config,
            cache=cache,
            org_id=1,
        )
        assert attempt.status == "timeout"
        assert attempt.called is True
        assert attempt.error == "timeout"
    opened = await judge_message_detailed(
        text="проверка таймаута",
        rules_text="",
        context=[],
        config=config,
        cache=cache,
        org_id=1,
    )
    assert opened.status == "circuit_open"
    assert opened.called is False
    assert calls == 5

    async def timeout_judge(**kwargs: Any) -> JudgeAttempt:
        _ = kwargs
        return JudgeAttempt(status="timeout", called=True, error="timeout")

    monkeypatch.setattr(analysis_service, "judge_message_detailed", timeout_judge)
    monkeypatch.setattr(analysis_service, "get_llm_config", AsyncMock(return_value=config))
    factory = get_session_factory()
    async with factory() as session:
        org = Organization(
            name="Chaos timeout", slug="chaos-timeout", status="approved", llm_enabled=True
        )
        session.add(org)
        await session.flush()
        outcome = await analysis_service.analyze_text(
            session,
            text="Привет, проверка таймаута LLM",
            rules_text="правило",
            use_llm=True,
            org_id=org.id,
        )
    assert outcome.llm_status == "timeout"
    assert outcome.llm_failed is True
    assert outcome.requires_manual_review is True
    assert outcome.action == "review"
    await session.close()


async def test_telegram_429_honors_retry_after_instead_of_dead_letter(
    client: AsyncClient,
) -> None:
    _ = client
    factory = get_session_factory()
    base_time = datetime.now(UTC) + timedelta(minutes=5)
    async with factory() as session:
        org = Organization(name="Chaos 429", slug="chaos-429", status="approved")
        session.add(org)
        await session.flush()
        chat = Chat(
            org_id=org.id,
            platform="telegram",
            external_id="-429001",
            title="Chaos 429 chat",
        )
        session.add(chat)
        await session.flush()
        row = await enqueue_action(
            session,
            org_id=org.id,
            chat=chat,
            action_type="reply",
            action_payload={"type": "reply", "text": "hi"},
            chat_external_id=chat.external_id,
            verdict={"source": "chaos"},
        )
        await session.commit()
        execution_id = row.id

    async with factory() as session:
        claimed = await claim_actions(session, limit=10, now=base_time)
        assert [item.id for item in claimed] == [execution_id]
        execution = claimed[0]
        key = execution.idempotency_key
        generation = execution.claim_generation
        await session.commit()

    completed_at = base_time + timedelta(seconds=1)
    async with factory() as session:
        result = await complete_action_result(
            session,
            execution_id,
            ok=False,
            detail="Too Many Requests: retry after 17",
            error_type="TelegramRetryAfter",
            error_code=429,
            http_status=429,
            idempotency_key=key,
            retry_after_seconds=17,
            claim_generation=generation,
            now=completed_at,
        )
        await session.commit()
        assert result.status == "pending"
        assert result.attempts == 1
        assert result.dead_at is None
        assert result.next_attempt_at == completed_at + timedelta(seconds=17)
        assert result.result["backoff_reason"] == "retry_after"
        assert result.result["retry_after_seconds"] == 17.0
        assert result.diagnostics["last_failure"]["error_code"] == 429

    # До истечения Retry-After действие не выдаётся, после — снова доступно.
    async with factory() as session:
        too_early = await claim_actions(session, limit=10, now=completed_at + timedelta(seconds=5))
        assert execution_id not in [item.id for item in too_early]
        await session.commit()
    async with factory() as session:
        ready = await claim_actions(session, limit=10, now=completed_at + timedelta(seconds=18))
        assert execution_id in [item.id for item in ready]
        assert next(item for item in ready if item.id == execution_id).attempts == 2
        await session.rollback()


async def test_replica_contention_deduplicates_ingress_and_claims_actions_once(
    client: AsyncClient,
) -> None:
    _ = client
    factory = get_session_factory()
    async with factory() as session:
        org = Organization(name="Chaos Replica", slug="chaos-replica", status="approved")
        session.add(org)
        await session.flush()
        chat = Chat(
            org_id=org.id,
            platform="telegram",
            external_id="-990001",
            title="Replica chat",
        )
        session.add(chat)
        await session.flush()
        org_id, chat_id = org.id, chat.id
        await session.commit()

    event = Event(
        type="message",
        platform="telegram",
        update_id="chaos-replica-update-1",
        chat=ChatInfo(platform="telegram", external_id="-990001", title="Replica chat"),
        user=UserInfo(id="555", username="replica_user"),
        message=MessageInfo(
            id="replica-msg-1",
            text=("Срочно! Ваш аккаунт Госуслуг заблокирован, подтвердите на gosuslugi-pay.ru"),
            urls=["https://gosuslugi-pay.ru/login"],
            has_link=True,
        ),
    )

    async def ingest_worker() -> Any:
        async with factory() as session:
            response = await handle_event(session, event)
            await session.commit()
            return response

    first, second = await asyncio.gather(ingest_worker(), ingest_worker())
    incident_ids = {first.incident_id, second.incident_id}
    assert len(incident_ids) == 1 and None not in incident_ids
    assert first.verdict == second.verdict
    assert first.verdict in {"block", "quarantine", "review"}
    duplicate_flags = [
        bool((response.trace.get("L0") or {}).get("duplicate")) for response in (first, second)
    ]
    assert sorted(duplicate_flags) == [False, True]
    async with factory() as session:
        incident_count = await session.scalar(
            select(func.count())
            .select_from(Incident)
            .where(Incident.chat_id == chat_id, Incident.message_id == "replica-msg-1")
        )
        assert incident_count == 1

    async with factory() as session:
        chat_row = await session.get(Chat, chat_id)
        assert chat_row is not None
        claim_chats = [chat_row]
        for index in range(1, 4):
            extra_chat = Chat(
                org_id=org_id,
                platform="telegram",
                external_id=f"-99000{index + 1}",
                title=f"Replica chat {index}",
            )
            session.add(extra_chat)
            await session.flush()
            claim_chats.append(extra_chat)
        for index, action_chat in enumerate(claim_chats):
            await enqueue_action(
                session,
                org_id=org_id,
                chat=action_chat,
                action_type="notify",
                action_payload={"type": "notify", "text": f"replica-{index}"},
                chat_external_id=action_chat.external_id,
                verdict={"source": "chaos"},
            )
        await session.commit()

    claim_time = datetime.now(UTC) + timedelta(minutes=6)

    async def claim_worker() -> list[int]:
        async with factory() as session:
            claimed = await claim_actions(session, limit=10, now=claim_time)
            ids = [item.id for item in claimed]
            await session.commit()
            return ids

    left, right = await asyncio.gather(claim_worker(), claim_worker())
    assert set(left).isdisjoint(set(right))
    assert len(set(left) | set(right)) == 4
    async with factory() as session:
        rows = list((await session.execute(select(ActionExecution))).scalars().all())
        assert all(row.status == "in_progress" for row in rows)
        assert all(row.attempts == 1 for row in rows)


@pytest.fixture
async def local_chat(client: AsyncClient) -> Chat:
    async with get_session_factory().begin() as session:
        org = Organization(name="Local", slug="local", status="approved")
        session.add(org)
        await session.flush()
        return await get_or_create_chat(session, "telegram", "-71101", "Local", org.id)


async def test_same_message_edit_burst_deduplicates_per_revision(local_chat: Chat) -> None:
    async def edit(update: int, revision: int) -> EventResponse:
        event = Event(
            type="edit",
            platform="telegram",
            update_id=str(update),
            chat=ChatInfo(platform="telegram", external_id=local_chat.external_id),
            user=UserInfo(id="71201"),
            message=MessageInfo(id="88", text=f"Meeting room {revision}"),
        )
        async with get_session_factory().begin() as session:
            return await handle_event(session, event)

    async with asyncio.timeout(10):
        results = await asyncio.gather(edit(1, 1), edit(2, 2), edit(3, 1), edit(4, 2))
        for original, replay in zip(results[:2], results[2:], strict=True):
            assert original.verdict == replay.verdict == "allow"
            assert (
                sum(bool(r.trace.get("L0", {}).get("duplicate")) for r in (original, replay)) == 1
            )
        async with get_session_factory()() as session:
            # Each accepted revision owns one update receipt and one content receipt.
            assert await session.scalar(select(func.count()).select_from(IngressReceipt)) == 4


async def test_link_and_policy_update_preserve_both_changes(client: AsyncClient) -> None:
    registered = await client.post(
        "/api/panel/auth/register",
        json={
            "email": "local@example.com",
            "password": "synthetic-pass-123",
            "name": "Local",
            "org_name": "Local team",
        },
    )
    assert registered.status_code == 200
    org_id = registered.json()["org"]["id"]
    await approve_test_org(org_id)
    async with get_session_factory().begin() as session:
        chat = await get_or_create_chat(session, "telegram", "-71102", "Initial", org_id)
        code = await issue_token(session, kind="chat_link", org_id=org_id, short=True)
        version = chat.policy_version

    async with asyncio.timeout(10):
        linked, patched = await asyncio.gather(
            client.post(
                "/internal/link-chat",
                headers=INTERNAL_HEADERS,
                json={
                    "code": code,
                    "external_chat_id": chat.external_id,
                    "title": "Linked",
                    "actor_telegram_id": 10,
                },
            ),
            client.patch(
                f"/api/panel/chats/{chat.id}",
                headers={"Authorization": f"Bearer {registered.json()['token']}"},
                json={"settings": {"rules_text": "Local meeting rules"}},
            ),
        )
        assert linked.status_code == patched.status_code == 200
        assert linked.json()["chat_id"] == chat.id
        async with get_session_factory()() as session:
            saved = await load_chat(session, "telegram", chat.external_id)
            assert saved and saved.org_id == org_id and saved.title == "Linked"
            assert saved.settings and saved.settings.rules_text == "Local meeting rules"
            assert saved.policy_version == version + 1
            versions = await session.scalars(
                select(PolicyVersion.version)
                .where(PolicyVersion.chat_id == chat.id)
                .order_by(PolicyVersion.version)
            )
            assert versions.all() == [version, version + 1]


async def test_concurrent_dead_letter_requeue_has_one_effect(local_chat: Chat) -> None:
    factory = get_session_factory()
    now = datetime.now(UTC)
    async with factory.begin() as session:
        row = await enqueue_action(
            session,
            org_id=local_chat.org_id,
            chat=local_chat,
            action_type="reply",
            action_payload={"type": "reply", "text": "Local"},
            chat_external_id=local_chat.external_id,
            verdict={"source": "local"},
        )
        row.status, row.dead_at, row.attempts = "dead", now, row.max_attempts
        row.diagnostics = {"dead_reason": "attempts_exhausted"}

    async def retry() -> str:
        async with factory.begin() as session:
            try:
                return (
                    await requeue_dead_action(session, row.id, org_id=local_chat.org_id, now=now)
                ).status
            except OutboxConflictError:
                return "conflict"

    async with asyncio.timeout(10):
        assert sorted(await asyncio.gather(retry(), retry())) == ["conflict", "pending"]
        async with factory.begin() as session:
            saved = (await session.scalars(select(ActionExecution))).one()
            assert saved.dead_at is None and saved.attempts == 0
            assert saved.diagnostics["requeue_count"] == 1
            assert saved.diagnostics["previous_dead_reason"] == "attempts_exhausted"
            claimed = await claim_actions(session, limit=2, now=now)
            assert [(a.id, a.idempotency_key) for a in claimed] == [(row.id, row.idempotency_key)]
            assert not await claim_actions(session, limit=2, now=now)


async def test_fake_judge_recovers_without_caching_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    async def fake_post(_client: AsyncClient, url: str, **kwargs: Any) -> httpx.Response:
        nonlocal calls
        calls += 1
        request = httpx.Request("POST", url)
        if calls == 1:
            return httpx.Response(200, request=request, content=b"{")
        if calls == 3:
            raise httpx.ReadTimeout("synthetic timeout")
        content = json.dumps(
            {"verdict": "allow", "risk_score": 1, "category": "RULES", "explanation": "ok"}
        )
        if calls == 2:
            content = "{"
        return httpx.Response(
            200, request=request, json={"choices": [{"message": {"content": content}}]}
        )

    monkeypatch.setattr(AsyncClient, "post", fake_post)
    config = LLMConfig(
        provider="nanogpt",
        base_url="https://93.184.216.34/v1",
        model="fake",
        api_key="synthetic",
        max_tokens=100,
        timeout_seconds=0.5,
        enabled=True,
        daily_limit=10,
    )
    cache = MemoryCache()

    async def judge() -> JudgeAttempt:
        return await judge_message_detailed(
            text="Local meeting", rules_text="", context=[], config=config, cache=cache, org_id=1
        )

    async with asyncio.timeout(10):
        for status in ("invalid_json", "invalid_json", "timeout"):
            failed = await judge()
            assert failed.called and failed.status == status and failed.decision is None
        recovered = await judge()
        assert (
            recovered.status == "ok"
            and recovered.decision
            and recovered.decision.verdict == "allow"
        )
        cached = await judge()
        assert cached.cached and not cached.called and cached.decision == recovered.decision
        assert calls == 4


async def test_private_pool_and_cancelled_query_recover(client: AsyncClient) -> None:
    engine = create_async_engine(TEST_DB, pool_size=1, max_overflow=0, pool_timeout=0.05)
    try:
        async with asyncio.timeout(10):
            async with engine.connect(), AsyncSession(engine) as probe:
                unavailable = await check_readiness(probe)
                assert not unavailable["ready"]
                assert unavailable["checks"]["database"]["error"] == "TimeoutError"
            async with AsyncSession(engine) as session:
                await session.execute(text("SET LOCAL statement_timeout = '25ms'"))
                with pytest.raises(DBAPIError) as cancelled:
                    await session.execute(text("SELECT pg_sleep(0.2)"))
                assert getattr(cancelled.value.orig, "sqlstate", None) == "57014"
                await session.rollback()
            async with AsyncSession(engine) as probe:
                recovered = await check_readiness(probe)
                assert recovered["checks"]["database"]["ok"] is True
    finally:
        await engine.dispose()
