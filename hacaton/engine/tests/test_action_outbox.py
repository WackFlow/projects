"""Тесты Phase 1.2: персистентный outbox действий, порядок, bucket-лимиты, retry/DLQ и API."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.db import get_session_factory
from app.models.entities import ActionExecution, Chat, Organization, User
from app.services.action_outbox import (
    CHAT_BUCKET_CAPACITY,
    GLOBAL_BUCKET_CAPACITY,
    MAX_ATTEMPTS,
    OutboxConflictError,
    backoff_delay_seconds,
    claim_actions,
    complete_action_result,
    requeue_dead_action,
)
from app.services.audience_service import enqueue_action
from tests.conftest import INTERNAL_HEADERS, approve_test_org, provision_groups


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _make_org_chat(slug: str, external_id: str) -> tuple[int, int, int]:
    async with get_session_factory()() as session:
        org = Organization(name=f"Org {slug}", slug=slug, status="approved")
        session.add(org)
        await session.flush()
        chat = Chat(
            org_id=org.id,
            platform="telegram",
            external_id=external_id,
            title=f"Chat {external_id}",
        )
        session.add(chat)
        await session.flush()
        org_id = org.id
        chat_id = chat.id
        await session.commit()
        return org_id, chat_id, org_id


async def _enqueue(
    *,
    org_id: int,
    chat_id: int,
    external_chat_id: str,
    action_type: str = "ban",
    payload: dict[str, Any] | None = None,
) -> int:
    async with get_session_factory()() as session:
        chat = await session.get(Chat, chat_id)
        assert chat is not None
        row = await enqueue_action(
            session,
            org_id=org_id,
            chat=chat,
            action_type=action_type,
            action_payload=payload or {"type": action_type, "user_id": "42", "params": {}},
            chat_external_id=external_chat_id,
            verdict={"source": "test"},
        )
        await session.commit()
        return row.id


async def _row(execution_id: int) -> ActionExecution:
    async with get_session_factory()() as session:
        row = await session.get(ActionExecution, execution_id)
        assert row is not None
        return row


async def _register_org(client: AsyncClient, email: str, org_name: str) -> tuple[str, int, int]:
    response = await client.post(
        "/api/panel/auth/register",
        json={
            "email": email,
            "password": "phase1-pass-12345",
            "name": org_name,
            "org_name": org_name,
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()
    await approve_test_org(data["org"]["id"])
    return data["token"], int(data["org"]["id"]), int(data["user"]["id"])


async def test_ordered_idempotent_claims_and_results(client: AsyncClient) -> None:
    org_id, chat_a, _ = await _make_org_chat("outbox-order", "-91001")
    async with get_session_factory()() as session:
        chat_b = Chat(
            org_id=org_id,
            platform="telegram",
            external_id="-91002",
            title="Chat B",
        )
        session.add(chat_b)
        await session.commit()
        chat_b_id = chat_b.id
    a1 = await _enqueue(org_id=org_id, chat_id=chat_a, external_chat_id="-91001")
    a2 = await _enqueue(org_id=org_id, chat_id=chat_a, external_chat_id="-91001")
    b1 = await _enqueue(org_id=org_id, chat_id=chat_b_id, external_chat_id="-91002")

    t0 = datetime.now(UTC) + timedelta(minutes=5)
    async with get_session_factory()() as session:
        claimed = await claim_actions(session, limit=10, now=t0)
        await session.commit()
    assert [row.id for row in claimed] == [a1, b1]
    assert all(row.status == "in_progress" for row in claimed)
    assert all(row.attempts == 1 for row in claimed)
    assert all(row.idempotency_key for row in claimed)
    assert len({row.idempotency_key for row in claimed}) == 2
    assert all(row.lease_until is not None and row.lease_until > t0 for row in claimed)
    keys = {row.id: row.idempotency_key for row in claimed}

    # Повторный claim не выдаёт уже заклеймленные и не обгоняет очередь чата A.
    async with get_session_factory()() as session:
        assert await claim_actions(session, limit=10, now=t0) == []
        await session.commit()

    async with get_session_factory()() as session:
        done = await complete_action_result(
            session,
            a1,
            ok=True,
            detail="выполнено",
            idempotency_key=keys[a1],
            now=t0,
        )
        await session.commit()
        assert done.status == "completed" and done.ok is True
        assert done.result["pending"] is False
        assert done.result["idempotency_key"] == keys[a1]
        assert done.result["attempts"] == 1
    async with get_session_factory()() as session:
        duplicate = await complete_action_result(
            session,
            a1,
            ok=False,
            detail="дубль",
            idempotency_key=keys[a1],
            now=t0 + timedelta(seconds=1),
        )
        await session.commit()
        assert duplicate.status == "completed" and duplicate.ok is True
        assert duplicate.result["detail"] == "выполнено"
        assert duplicate.attempts == 1
    with pytest.raises(OutboxConflictError):
        async with get_session_factory()() as session:
            await complete_action_result(
                session,
                a1,
                ok=True,
                idempotency_key="wrong-key",
                now=t0,
            )

    # После завершения A1 следующим по чату A выдаётся ровно A2.
    async with get_session_factory()() as session:
        claimed_next = await claim_actions(session, limit=10, now=t0)
        await session.commit()
    assert [row.id for row in claimed_next] == [a2]
    assert claimed_next[0].attempts == 1

    # Неповторяемая ошибка сразу переводит действие в terminal dead.
    a2_key = claimed_next[0].idempotency_key
    async with get_session_factory()() as session:
        dead = await complete_action_result(
            session,
            a2,
            ok=False,
            detail="Bad Request: not enough rights",
            error_type="TelegramBadRequest",
            error_code=400,
            idempotency_key=a2_key,
            now=t0 + timedelta(seconds=2),
        )
        await session.commit()
    assert dead.status == "dead"
    assert dead.dead_at is not None and dead.completed_at is not None
    assert dead.result["dead"] is True
    assert dead.result["dead_reason"] == "non_retryable"
    assert dead.diagnostics["dead_reason"] == "non_retryable"
    assert dead.diagnostics["last_failure"]["error_code"] == 400
    assert dead.diagnostics["history"]
    async with get_session_factory()() as session:
        assert await claim_actions(session, limit=10, now=t0 + timedelta(seconds=5)) == []


async def test_concurrent_claims_are_disjoint(client: AsyncClient) -> None:
    org_id, chat_id, _ = await _make_org_chat("outbox-concurrent", "-91500")
    async with get_session_factory()() as session:
        org = await session.get(Organization, org_id)
        assert org is not None
        chat_ids: list[tuple[int, str]] = []
        for index in range(6):
            external_id = f"-9150{index + 1}"
            chat = Chat(
                org_id=org_id,
                platform="telegram",
                external_id=external_id,
                title=f"Concurrent {index}",
            )
            session.add(chat)
            await session.flush()
            chat_ids.append((chat.id, external_id))
        await session.commit()
    for chat_db_id, external_id in chat_ids:
        await _enqueue(org_id=org_id, chat_id=chat_db_id, external_chat_id=external_id)
    t0 = datetime.now(UTC) + timedelta(minutes=5)

    async def _claim() -> list[int]:
        async with get_session_factory()() as session:
            rows = await claim_actions(session, limit=3, now=t0)
            await session.commit()
            return [row.id for row in rows]

    first, second = await asyncio.gather(_claim(), _claim())
    assert len(first) == 3
    assert len(second) == 3
    assert set(first).isdisjoint(set(second))
    async with get_session_factory()() as session:
        assert await claim_actions(session, limit=10, now=t0) == []
        await session.commit()


async def test_backoff_jitter_retry_after_and_max_attempts_dead(client: AsyncClient) -> None:
    assert backoff_delay_seconds(1, rng=lambda: 0.0) == 1.0
    assert backoff_delay_seconds(1, rng=lambda: 1.0) == 2.0
    assert backoff_delay_seconds(2, rng=lambda: 1.0) == 4.0
    assert backoff_delay_seconds(30, rng=lambda: 1.0) == 300.0
    assert backoff_delay_seconds(30, rng=lambda: 0.0) == 150.0

    org_id, chat_id, _ = await _make_org_chat("outbox-retry", "-92001")
    execution_id = await _enqueue(org_id=org_id, chat_id=chat_id, external_chat_id="-92001")
    t0 = datetime.now(UTC) + timedelta(minutes=5)

    async with get_session_factory()() as session:
        claimed = await claim_actions(session, limit=5, now=t0)
        await session.commit()
    assert [row.id for row in claimed] == [execution_id]
    key = claimed[0].idempotency_key

    # attempt 1: transient timeout -> jittered exponential backoff (rng=0.5 => 1.5s).
    async with get_session_factory()() as session:
        row = await complete_action_result(
            session,
            execution_id,
            ok=False,
            detail="timeout",
            error_type="timeout",
            idempotency_key=key,
            now=t0,
            rng=lambda: 0.5,
        )
        await session.commit()
    assert row.status == "pending" and row.attempts == 1
    assert row.next_attempt_at == t0 + timedelta(seconds=1.5)
    assert row.result["pending"] is True
    assert row.result["backoff_reason"] == "exponential_jitter"
    assert row.result["backoff_seconds"] == pytest.approx(1.5)
    assert row.diagnostics["last_failure"]["retryable"] is True
    async with get_session_factory()() as session:
        assert await claim_actions(session, limit=5, now=t0 + timedelta(seconds=1)) == []

    # attempt 2: Telegram 429 Retry-After has priority over exponential backoff.
    t2 = t0 + timedelta(seconds=1.5)
    async with get_session_factory()() as session:
        claimed = await claim_actions(session, limit=5, now=t2)
        assert [row.id for row in claimed] == [execution_id]
        assert claimed[0].attempts == 2
        row = await complete_action_result(
            session,
            execution_id,
            ok=False,
            detail="Too Many Requests: retry after 7",
            error_type="TelegramRetryAfter",
            error_code=429,
            retry_after_seconds=7.5,
            idempotency_key=key,
            now=t2,
            rng=lambda: 0.0,
        )
        await session.commit()
    assert row.status == "pending"
    assert row.next_attempt_at == t2 + timedelta(seconds=7.5)
    assert row.result["backoff_reason"] == "retry_after"
    assert row.result["retry_after_seconds"] == pytest.approx(7.5)
    assert row.diagnostics["last_failure"]["error_code"] == 429

    current = t2 + timedelta(seconds=7.5)
    for expected_attempt in (3, 4, 5):
        async with get_session_factory()() as session:
            claimed = await claim_actions(session, limit=5, now=current)
            assert [row.id for row in claimed] == [execution_id]
            assert claimed[0].attempts == expected_attempt
            row = await complete_action_result(
                session,
                execution_id,
                ok=False,
                detail="upstream unavailable",
                error_type="unavailable",
                error_code=503,
                idempotency_key=key,
                now=current,
                rng=lambda: 1.0,
            )
            await session.commit()
        if expected_attempt < MAX_ATTEMPTS:
            assert row.status == "pending"
            current = row.next_attempt_at
        else:
            assert row.status == "dead"
            assert row.attempts == MAX_ATTEMPTS
            assert row.result["dead_reason"] == "max_attempts_exhausted"
            assert row.diagnostics["dead_reason"] == "max_attempts_exhausted"
            assert len(row.diagnostics["history"]) == MAX_ATTEMPTS
    stored = await _row(execution_id)
    assert stored.status == "dead"
    assert stored.dead_at is not None
    async with get_session_factory()() as session:
        assert await claim_actions(session, limit=5, now=current + timedelta(hours=1)) == []


async def test_per_chat_20_per_minute_token_bucket(client: AsyncClient) -> None:
    org_id, chat_id, _ = await _make_org_chat("outbox-chat-bucket", "-93001")
    ids = [
        await _enqueue(org_id=org_id, chat_id=chat_id, external_chat_id="-93001")
        for _ in range(int(CHAT_BUCKET_CAPACITY) + 5)
    ]
    t0 = datetime.now(UTC) + timedelta(minutes=5)
    completed = 0
    for index in range(int(CHAT_BUCKET_CAPACITY)):
        async with get_session_factory()() as session:
            claimed = await claim_actions(session, limit=50, now=t0)
            assert len(claimed) == 1, index
            assert claimed[0].id == ids[index]
            await complete_action_result(
                session,
                claimed[0].id,
                ok=True,
                idempotency_key=claimed[0].idempotency_key,
                now=t0,
            )
            await session.commit()
            completed += 1
    assert completed == 20
    async with get_session_factory()() as session:
        assert await claim_actions(session, limit=50, now=t0) == []
        await session.commit()

    # +3 секунды refill = 20/60 * 3 = 1 токен.
    async with get_session_factory()() as session:
        claimed = await claim_actions(session, limit=50, now=t0 + timedelta(seconds=3))
        assert [row.id for row in claimed] == [ids[20]]
        await complete_action_result(
            session,
            claimed[0].id,
            ok=True,
            idempotency_key=claimed[0].idempotency_key,
            now=t0 + timedelta(seconds=3),
        )
        await session.commit()
    async with get_session_factory()() as session:
        assert await claim_actions(session, limit=50, now=t0 + timedelta(seconds=3)) == []
        await session.commit()
    # Ещё +60 секунд -> полный bucket, оставшиеся 4 действия выдаются по одному.
    t3 = t0 + timedelta(seconds=63)
    for expected_id in ids[21:]:
        async with get_session_factory()() as session:
            claimed = await claim_actions(session, limit=50, now=t3)
            assert [row.id for row in claimed] == [expected_id]
            await complete_action_result(
                session,
                claimed[0].id,
                ok=True,
                idempotency_key=claimed[0].idempotency_key,
                now=t3,
            )
            await session.commit()
    async with get_session_factory()() as session:
        assert await claim_actions(session, limit=50, now=t3) == []
        await session.commit()


async def test_global_30_per_second_token_bucket(client: AsyncClient) -> None:
    org_id, _, _ = await _make_org_chat("outbox-global-bucket", "-94000")
    chats: list[tuple[int, str]] = []
    async with get_session_factory()() as session:
        org = await session.get(Organization, org_id)
        assert org is not None
        for index in range(40):
            chat = Chat(
                org_id=org_id,
                platform="telegram",
                external_id=f"-941{index:02d}",
                title=f"Bulk {index}",
            )
            session.add(chat)
            await session.flush()
            chats.append((chat.id, chat.external_id))
        await session.commit()
    ids: list[int] = []
    async with get_session_factory()() as session:
        for chat_id, external_id in chats:
            chat = await session.get(Chat, chat_id)
            assert chat is not None
            row = await enqueue_action(
                session,
                org_id=org_id,
                chat=chat,
                action_type="ban",
                action_payload={"type": "ban", "user_id": "42", "params": {}},
                chat_external_id=external_id,
                verdict={"source": "test"},
            )
            ids.append(row.id)
        await session.commit()

    t0 = datetime.now(UTC) + timedelta(minutes=5)
    async with get_session_factory()() as session:
        first = await claim_actions(session, limit=100, now=t0)
        await session.commit()
    assert len(first) == int(GLOBAL_BUCKET_CAPACITY) == 30
    assert [row.id for row in first] == sorted(row.id for row in first)
    async with get_session_factory()() as session:
        assert await claim_actions(session, limit=100, now=t0) == []
        await session.commit()
    async with get_session_factory()() as session:
        second = await claim_actions(session, limit=100, now=t0 + timedelta(seconds=1))
        await session.commit()
    assert len(second) == 10
    claimed_ids = [row.id for row in first + second]
    assert len(claimed_ids) == len(set(claimed_ids)) == 40
    assert set(claimed_ids) == set(ids)
    async with get_session_factory()() as session:
        assert await claim_actions(session, limit=100, now=t0 + timedelta(seconds=1)) == []
        await session.commit()


async def test_lease_recovery_requeues_and_expires_to_dead(client: AsyncClient) -> None:
    org_id, chat_id, _ = await _make_org_chat("outbox-lease", "-95001")
    first_id = await _enqueue(org_id=org_id, chat_id=chat_id, external_chat_id="-95001")
    second_id = await _enqueue(org_id=org_id, chat_id=chat_id, external_chat_id="-95001")
    t0 = datetime.now(UTC) + timedelta(minutes=5)
    async with get_session_factory()() as session:
        claimed = await claim_actions(session, limit=10, now=t0, lease_seconds=10)
        await session.commit()
    assert [row.id for row in claimed] == [first_id]
    async with get_session_factory()() as session:
        recovered = await claim_actions(
            session, limit=10, now=t0 + timedelta(seconds=11), lease_seconds=10
        )
        await session.commit()
    # Lease истёк -> первое действие возвращено и снова заклеймлено (attempt=2).
    assert [row.id for row in recovered] == [first_id]
    assert recovered[0].attempts == 2
    assert recovered[0].status == "in_progress"
    async with get_session_factory()() as session:
        await complete_action_result(
            session,
            first_id,
            ok=True,
            idempotency_key=recovered[0].idempotency_key,
            now=t0 + timedelta(seconds=12),
        )
        await session.commit()
    async with get_session_factory()() as session:
        claimed = await claim_actions(
            session, limit=10, now=t0 + timedelta(seconds=13), lease_seconds=5
        )
        await session.commit()
    assert [row.id for row in claimed] == [second_id]
    # Имитируем исчерпание попыток на lease.
    async with get_session_factory()() as session:
        row = await session.get(ActionExecution, second_id)
        assert row is not None
        row.attempts = MAX_ATTEMPTS
        await session.commit()
    async with get_session_factory()() as session:
        assert await claim_actions(session, limit=10, now=t0 + timedelta(seconds=30)) == []
        await session.commit()
    dead = await _row(second_id)
    assert dead.status == "dead"
    assert dead.result["dead_reason"] == "lease_expired_max_attempts"
    assert dead.diagnostics["dead_reason"] == "lease_expired_max_attempts"

    # requeue dead сбрасывает attempts и сохраняет idempotency_key.
    key_before = dead.idempotency_key
    async with get_session_factory()() as session:
        requeued = await requeue_dead_action(session, second_id, org_id=org_id)
        await session.commit()
    assert requeued.status == "pending"
    assert requeued.attempts == 0
    assert requeued.idempotency_key == key_before
    assert requeued.result["pending"] is True
    assert requeued.diagnostics["requeue_count"] == 1
    async with get_session_factory()() as session:
        with pytest.raises(OutboxConflictError):
            await requeue_dead_action(session, second_id)


async def test_outbox_api_queue_idempotency_429_and_dead_requeue(
    client: AsyncClient, admin_telegram_id: int
) -> None:
    token, org_id, _user_id = await _register_org(client, "outbox-api@example.com", "Outbox API")
    await provision_groups(org_id, "-96001", "-96002")
    api_key_resp = await client.post(
        "/api/panel/api-keys", headers=_auth(token), json={"name": "k"}
    )
    assert api_key_resp.status_code == 200, api_key_resp.text
    api_key = api_key_resp.json()["api_key"]
    for ext, text, mid in (
        ("-96001", "Доброе утро, друзья!", "setup-1"),
        ("-96002", "Добрый день, коллеги!", "setup-2"),
    ):
        ingest = await client.post(
            "/api/v1/ingest",
            headers={"X-API-Key": api_key},
            json={
                "type": "message",
                "platform": "telegram",
                "chat": {"external_id": ext, "title": f"Chat {ext}"},
                "user": {"id": "1", "username": "setup"},
                "message": {"id": mid, "text": text},
            },
        )
        assert ingest.status_code == 200, ingest.text
    chats = await client.get("/api/panel/chats", headers=_auth(token))
    chat_rows = {row["external_id"]: row for row in chats.json()["items"]}
    chat_a_id = int(chat_rows["-96001"]["id"])
    chat_b_id = int(chat_rows["-96002"]["id"])

    execution_id = await _enqueue(org_id=org_id, chat_id=chat_a_id, external_chat_id="-96001")
    queue = await client.get("/internal/action-queue", headers=INTERNAL_HEADERS)
    assert queue.status_code == 200, queue.text
    items = queue.json()["items"]
    item = next(row for row in items if row["id"] == execution_id)
    assert item["chat_id"] == "-96001"
    assert item["chat_db_id"] == chat_a_id
    assert item["status"] == "in_progress"
    assert item["attempts"] == 1
    assert item["max_attempts"] == MAX_ATTEMPTS
    assert item["idempotency_key"]
    assert item["lease_until"]
    key = item["idempotency_key"]
    claimed_again = await client.get("/internal/action-queue", headers=INTERNAL_HEADERS)
    assert all(row["id"] != execution_id for row in claimed_again.json()["items"])

    result = await client.post(
        f"/internal/action-queue/{execution_id}/result",
        headers=INTERNAL_HEADERS,
        json={
            "ok": False,
            "detail": "Too Many Requests: retry after 4",
            "error_type": "TelegramRetryAfter",
            "error_code": 429,
            "idempotency_key": key,
            "retry_after_seconds": 4,
            "http_status": 429,
        },
    )
    assert result.status_code == 200, result.text
    assert result.json() == {"ok": True, "id": execution_id}
    stored = await _row(execution_id)
    assert stored.status == "pending"
    assert stored.result["backoff_reason"] == "retry_after"
    assert stored.result["pending"] is True
    assert stored.diagnostics["last_failure"]["http_status"] == 429
    first_next = stored.next_attempt_at
    duplicate = await client.post(
        f"/internal/action-queue/{execution_id}/result",
        headers=INTERNAL_HEADERS,
        json={
            "ok": True,
            "detail": "поздний дубль",
            "idempotency_key": key,
        },
    )
    assert duplicate.status_code == 200, duplicate.text
    stored_after = await _row(execution_id)
    assert stored_after.status == "pending"
    assert stored_after.attempts == 1
    assert stored_after.next_attempt_at == first_next
    assert stored_after.result["detail"].startswith("Too Many Requests")
    conflict = await client.post(
        f"/internal/action-queue/{execution_id}/result",
        headers=INTERNAL_HEADERS,
        json={"ok": True, "idempotency_key": "not-the-key"},
    )
    assert conflict.status_code == 409, conflict.text
    # Не даём pending-действию подхватиться следующим GET очереди в этом тесте.
    async with get_session_factory()() as session:
        pending_row = await session.get(ActionExecution, execution_id)
        assert pending_row is not None
        pending_row.next_attempt_at = datetime.now(UTC) + timedelta(hours=1)
        await session.commit()

    # Второе действие в другом чате: доводим до dead неретраибельной ошибкой.
    dead_id = await _enqueue(org_id=org_id, chat_id=chat_b_id, external_chat_id="-96002")
    queued = await client.get("/internal/action-queue", headers=INTERNAL_HEADERS)
    dead_item = next(row for row in queued.json()["items"] if row["id"] == dead_id)
    dead_result = await client.post(
        f"/internal/action-queue/{dead_id}/result",
        headers=INTERNAL_HEADERS,
        json={
            "ok": False,
            "detail": "Forbidden: not enough rights",
            "error_type": "TelegramForbiddenError",
            "error_code": 403,
            "idempotency_key": dead_item["idempotency_key"],
        },
    )
    assert dead_result.status_code == 200, dead_result.text
    assert (await _row(dead_id)).status == "dead"

    # Сводка и dead-инспекция для своей организации.
    async with get_session_factory()() as session:
        pending = await session.get(ActionExecution, execution_id)
        assert pending is not None
        pending.created_at = datetime.now(UTC) - timedelta(seconds=120)
        await session.commit()
    summary = await client.get("/api/panel/outbox/summary", headers=_auth(token))
    assert summary.status_code == 200, summary.text
    payload = summary.json()
    assert payload["queue_depth"] == 1
    assert payload["pending"] == 1
    assert payload["dead"] == 1
    assert payload["oldest_age_seconds"] >= 100
    assert payload["platforms"]["telegram"]["queue_depth"] == 1
    dead_list = await client.get("/api/panel/outbox/dead", headers=_auth(token))
    assert dead_list.status_code == 200, dead_list.text
    dead_payload = dead_list.json()
    assert dead_payload["total"] == 1
    assert dead_payload["items"][0]["id"] == dead_id
    assert dead_payload["items"][0]["diagnostics"]["last_failure"]["error_code"] == 403
    assert dead_payload["items"][0]["idempotency_key"]

    # Вторая организация не видит и не может вернуть чужое dead-действие.
    token_b, _org_b, user_b = await _register_org(client, "outbox-b@example.com", "Outbox B")
    foreign_dead = await client.get("/api/panel/outbox/dead", headers=_auth(token_b))
    assert foreign_dead.status_code == 200
    assert foreign_dead.json()["items"] == []
    foreign_summary = await client.get("/api/panel/outbox/summary", headers=_auth(token_b))
    assert foreign_summary.json()["dead"] == 0
    forbidden_requeue = await client.post(
        f"/api/panel/outbox/{dead_id}/requeue", headers=_auth(token_b)
    )
    assert forbidden_requeue.status_code == 404, forbidden_requeue.text
    assert (await client.post(f"/api/panel/outbox/{dead_id}/requeue")).status_code == 401

    # Viewer не может делать requeue; переводим владельца org B во viewer.
    from app.models.entities import Membership

    dead_b_id = await _enqueue(
        org_id=_org_b,
        chat_id=await _create_chat_for_org(_org_b, "-96003"),
        external_chat_id="-96003",
    )
    b_queue = await client.get("/internal/action-queue", headers=INTERNAL_HEADERS)
    b_item = next(row for row in b_queue.json()["items"] if row["id"] == dead_b_id)
    await client.post(
        f"/internal/action-queue/{dead_b_id}/result",
        headers=INTERNAL_HEADERS,
        json={
            "ok": False,
            "detail": "Bad Request",
            "error_type": "TelegramBadRequest",
            "error_code": 400,
            "idempotency_key": b_item["idempotency_key"],
        },
    )
    async with get_session_factory()() as session:
        membership = (
            await session.execute(select(Membership).where(Membership.user_id == user_b))
        ).scalar_one()
        membership.role = "viewer"
        await session.commit()
    viewer_requeue = await client.post(
        f"/api/panel/outbox/{dead_b_id}/requeue", headers=_auth(token_b)
    )
    assert viewer_requeue.status_code == 403, viewer_requeue.text
    async with get_session_factory()() as session:
        membership = (
            await session.execute(select(Membership).where(Membership.user_id == user_b))
        ).scalar_one()
        membership.role = "owner"
        await session.commit()

    # Владелец A возвращает своё dead-действие в pending.
    requeued = await client.post(f"/api/panel/outbox/{dead_id}/requeue", headers=_auth(token))
    assert requeued.status_code == 200, requeued.text
    body = requeued.json()
    assert body["status"] == "pending"
    assert body["idempotency_key"]
    assert (await _row(dead_id)).status == "pending"
    assert (await _row(dead_id)).attempts == 0
    dead_after = await client.get("/api/panel/outbox/dead", headers=_auth(token))
    assert dead_after.json()["total"] == 0

    # Суперадмин видит глобальную очередь и может вернуть dead другой организации.
    super_token = await _make_superadmin_token(client, admin_telegram_id)
    non_super = await client.get("/api/panel/superadmin/outbox", headers=_auth(token))
    assert non_super.status_code == 403
    super_dead = await client.get("/api/panel/superadmin/outbox", headers=_auth(super_token))
    assert super_dead.status_code == 200, super_dead.text
    super_payload = super_dead.json()
    assert super_payload["dead_total"] >= 1
    assert any(row["id"] == dead_b_id for row in super_payload["dead"])
    super_requeue = await client.post(
        f"/api/panel/superadmin/outbox/{dead_b_id}/requeue",
        headers=_auth(super_token),
    )
    assert super_requeue.status_code == 200, super_requeue.text
    assert super_requeue.json()["status"] == "pending"
    overview = await client.get("/api/panel/superadmin/overview", headers=_auth(super_token))
    assert overview.status_code == 200, overview.text
    assert "outbox" in overview.json()


async def test_claim_generation_fencing_rejects_stale_and_pending_results(
    client: AsyncClient,
) -> None:
    org_id, chat_id, _ = await _make_org_chat("outbox-fencing", "-97001")
    execution_id = await _enqueue(org_id=org_id, chat_id=chat_id, external_chat_id="-97001")
    t0 = datetime.now(UTC) + timedelta(minutes=5)
    async with get_session_factory()() as session:
        claimed = await claim_actions(session, limit=5, now=t0, lease_seconds=10)
        await session.commit()
    assert [row.id for row in claimed] == [execution_id]
    assert claimed[0].claim_generation == 1
    key = claimed[0].idempotency_key

    # Первый claim истёк по lease и действие переиздано с новым fencing token.
    async with get_session_factory()() as session:
        reclaimed = await claim_actions(
            session, limit=5, now=t0 + timedelta(seconds=11), lease_seconds=10
        )
        await session.commit()
    assert [row.id for row in reclaimed] == [execution_id]
    assert reclaimed[0].claim_generation == 2
    assert reclaimed[0].attempts == 2

    with pytest.raises(OutboxConflictError):
        async with get_session_factory()() as session:
            await complete_action_result(
                session,
                execution_id,
                ok=True,
                idempotency_key=key,
                claim_generation=1,
                now=t0 + timedelta(seconds=12),
            )

    async with get_session_factory()() as session:
        done = await complete_action_result(
            session,
            execution_id,
            ok=True,
            idempotency_key=key,
            claim_generation=2,
            now=t0 + timedelta(seconds=12),
        )
        await session.commit()
    assert done.status == "completed"

    # После requeue claim_generation продолжает расти; результат старого claim отвергается.
    org2, chat2, _ = await _make_org_chat("outbox-fencing-2", "-97002")
    dead_id = await _enqueue(org_id=org2, chat_id=chat2, external_chat_id="-97002")
    async with get_session_factory()() as session:
        dead_claim = await claim_actions(session, limit=5, now=t0)
        await session.commit()
    assert [row.id for row in dead_claim] == [dead_id]
    old_key = dead_claim[0].idempotency_key
    async with get_session_factory()() as session:
        dead = await complete_action_result(
            session,
            dead_id,
            ok=False,
            detail="Bad Request",
            error_type="TelegramBadRequest",
            error_code=400,
            idempotency_key=old_key,
            claim_generation=1,
            now=t0,
        )
        await session.commit()
    assert dead.status == "dead"
    async with get_session_factory()() as session:
        requeued = await requeue_dead_action(session, dead_id, org_id=org2)
        await session.commit()
    assert requeued.claim_generation == 1
    assert requeued.status == "pending"
    with pytest.raises(OutboxConflictError):
        async with get_session_factory()() as session:
            await complete_action_result(
                session,
                dead_id,
                ok=True,
                idempotency_key=old_key,
                now=t0 + timedelta(seconds=1),
            )
    async with get_session_factory()() as session:
        fresh = await claim_actions(session, limit=5, now=t0 + timedelta(seconds=1))
        await session.commit()
    assert [row.id for row in fresh] == [dead_id]
    assert fresh[0].claim_generation == 2
    assert fresh[0].attempts == 1
    with pytest.raises(OutboxConflictError):
        async with get_session_factory()() as session:
            await complete_action_result(
                session,
                dead_id,
                ok=True,
                idempotency_key=old_key,
                claim_generation=1,
                now=t0 + timedelta(seconds=2),
            )


async def _create_chat_for_org(org_id: int, external_id: str) -> int:
    async with get_session_factory()() as session:
        chat = Chat(
            org_id=org_id,
            platform="telegram",
            external_id=external_id,
            title=f"Chat {external_id}",
        )
        session.add(chat)
        await session.flush()
        chat_id = chat.id
        await session.commit()
        return chat_id


async def _make_superadmin_token(client: AsyncClient, admin_telegram_id: int) -> str:
    response = await client.post(
        "/api/panel/auth/register",
        json={
            "email": "outbox-super@example.com",
            "password": "phase1-pass-12345",
            "name": "Super",
            "org_name": "Super Outbox",
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()
    user_id = int(data["user"]["id"])
    async with get_session_factory()() as session:
        row = await session.get(User, user_id)
        assert row is not None
        row.telegram_id = admin_telegram_id
        row.email_verified_at = datetime.now(UTC)
        await session.commit()
    return str(data["token"])
