"""Phase 2: partitions, EXPLAIN indexes, cursor pagination, quotas and DB maintenance."""

from __future__ import annotations

import importlib.util
import json
import logging
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text

from app.config import get_settings
from app.db import get_engine, get_session_factory, get_tenant_context, set_tenant_context
from app.models.entities import (
    ActionExecution,
    AudienceEvent,
    AuditLog,
    AuthSession,
    AuthToken,
    Chat,
    Incident,
    IngressReceipt,
    Organization,
    User,
    Webhook,
    WebhookDelivery,
)
from app.services import db_partitions
from app.services.maintenance_service import (
    LOCK_DB_MAINTENANCE,
    run_db_maintenance_cycle,
    try_advisory_xact_lock,
)
from tests.conftest import INTERNAL_HEADERS, TEST_DB, approve_test_org, provision_groups

ENGINE_ROOT = Path(__file__).resolve().parents[1]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client: AsyncClient, email: str, org_name: str) -> tuple[str, int, int]:
    response = await client.post(
        "/api/panel/auth/register",
        json={
            "email": email,
            "password": "phase2-pass-12345",
            "name": org_name,
            "org_name": org_name,
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()
    org_id = int(data["org"]["id"])
    await approve_test_org(org_id)
    return str(data["token"]), org_id, int(data["user"]["id"])


def _event(external_id: str, message_id: str, *, update_id: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "type": "message",
        "platform": "telegram",
        "chat": {"external_id": external_id, "title": f"Chat {external_id}"},
        "user": {"id": "101", "username": "tester"},
        "message": {"id": message_id, "text": "Доброе утро, друзья!"},
    }
    if update_id is not None:
        payload["update_id"] = update_id
    return payload


async def _seed_org_chat(slug: str, external_id: str = "-99001") -> tuple[int, int]:
    async with get_session_factory()() as session:
        org = Organization(name=f"Org {slug}", slug=slug, status="approved")
        session.add(org)
        await session.flush()
        chat = Chat(
            org_id=org.id,
            platform="telegram",
            external_id=external_id,
            title="Seed chat",
        )
        session.add(chat)
        await session.commit()
        return org.id, chat.id


async def test_cursor_pagination_incidents_audit_chats_with_legacy_offsets(
    client: AsyncClient,
) -> None:
    token, org_id, _ = await _register(client, "pagination@example.com", "Pagination")
    async with get_session_factory()() as session:
        chats: list[Chat] = []
        for index in range(5):
            chat = Chat(
                org_id=org_id,
                platform="telegram",
                external_id=f"-8800{index}",
                title=f"Chat {index}",
            )
            session.add(chat)
            chats.append(chat)
        await session.flush()
        incidents: list[Incident] = []
        for index in range(5):
            incident = Incident(
                org_id=org_id,
                chat_id=chats[index].id,
                platform="telegram",
                external_chat_id=chats[index].external_id,
                text=f"incident {index}",
                verdict="block",
                category="PHISHING",
                score=90,
            )
            session.add(incident)
            incidents.append(incident)
        for index in range(5):
            session.add(
                AuditLog(
                    org_id=org_id,
                    actor_type="user",
                    action=f"test.action.{index}",
                    details={"index": index},
                )
            )
        await session.commit()

    # Incidents: keyset pages, no duplicates, legacy offset identical.
    collected: list[int] = []
    cursor: str | None = None
    for _page in range(4):
        params: dict[str, Any] = {"limit": 2}
        if cursor:
            params["cursor"] = cursor
        response = await client.get("/api/panel/incidents", headers=_auth(token), params=params)
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["total"] == 5
        collected.extend(int(item["id"]) for item in payload["items"])
        cursor = payload["next_cursor"]
        if not cursor:
            break
    assert collected == sorted(collected, reverse=True)
    assert len(collected) == len(set(collected)) == 5

    legacy = await client.get(
        "/api/panel/incidents", headers=_auth(token), params={"limit": 2, "offset": 2}
    )
    assert legacy.status_code == 200
    assert [int(item["id"]) for item in legacy.json()["items"]] == collected[2:4]
    assert legacy.json()["total"] == 5

    bad = await client.get(
        "/api/panel/incidents", headers=_auth(token), params={"cursor": "not-a-cursor"}
    )
    assert bad.status_code == 400

    # Audit cursor pagination.
    audit_ids: list[int] = []
    cursor = None
    for _page in range(4):
        params = {"limit": 2}
        if cursor:
            params["cursor"] = cursor
        response = await client.get("/api/panel/audit", headers=_auth(token), params=params)
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["total"] >= 5
        audit_ids.extend(int(item["id"]) for item in payload["items"])
        cursor = payload["next_cursor"]
        if not cursor:
            break
    assert len(audit_ids) == len(set(audit_ids)) >= 5
    audit_offset = await client.get(
        "/api/panel/audit", headers=_auth(token), params={"limit": 2, "offset": 1}
    )
    assert audit_offset.status_code == 200
    assert [int(item["id"]) for item in audit_offset.json()["items"]] == audit_ids[1:3]

    # Chats cursor pagination (ascending ids, legacy full list still default 200).
    chat_ids: list[int] = []
    cursor = None
    for _page in range(4):
        params = {"limit": 2}
        if cursor:
            params["cursor"] = cursor
        response = await client.get("/api/panel/chats", headers=_auth(token), params=params)
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["total"] == 5
        chat_ids.extend(int(item["id"]) for item in payload["items"])
        cursor = payload["next_cursor"]
        if not cursor:
            break
    assert chat_ids == sorted(chat_ids)
    assert len(chat_ids) == len(set(chat_ids)) == 5
    chats_offset = await client.get(
        "/api/panel/chats", headers=_auth(token), params={"limit": 2, "offset": 2}
    )
    assert chats_offset.status_code == 200
    assert [int(item["id"]) for item in chats_offset.json()["items"]] == chat_ids[2:4]


async def test_org_quota_chats_webhooks_and_event_rate(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.api import routes_panel

    token, org_id, _ = await _register(client, "quotas@example.com", "Quotas")

    class _FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[override]
            return datetime(2026, 1, 1, 12, 0, 0, tzinfo=tz or UTC)

    monkeypatch.setattr("app.services.quota_service.datetime", _FixedDateTime)
    async with get_session_factory()() as session:
        org = await session.get(Organization, org_id)
        assert org is not None
        org.max_chats = 1
        org.max_webhooks = 1
        org.max_events_per_minute = 2
        await session.commit()

    await provision_groups(org_id, "-99001")
    first_chat = await client.post(
        "/internal/chats/ensure",
        headers=INTERNAL_HEADERS,
        json={
            "org_id": org_id,
            "platform": "telegram",
            "external_chat_id": "-99001",
            "title": "First",
        },
    )
    assert first_chat.status_code == 200, first_chat.text
    second_chat = await client.post(
        "/internal/chats/ensure",
        headers=INTERNAL_HEADERS,
        json={
            "org_id": org_id,
            "platform": "vk",
            "external_chat_id": "-99002",
            "title": "Second",
        },
    )
    assert second_chat.status_code == 403, second_chat.text

    monkeypatch.setattr(
        routes_panel,
        "validate_webhook_url",
        lambda url, resolve_dns=True: url,
    )
    webhook_payload = {
        "name": "quota-hook",
        "url": "https://93.184.216.34/hook",
        "secret": "super-secret-hmac-value-123",
        "events": ["incident"],
    }
    first_hook = await client.post(
        "/api/panel/webhooks", headers=_auth(token), json=webhook_payload
    )
    assert first_hook.status_code == 200, first_hook.text
    second_hook = await client.post(
        "/api/panel/webhooks", headers=_auth(token), json=webhook_payload
    )
    assert second_hook.status_code == 403, second_hook.text

    api_key_resp = await client.post(
        "/api/panel/api-keys", headers=_auth(token), json={"name": "events"}
    )
    assert api_key_resp.status_code == 200, api_key_resp.text
    api_key = api_key_resp.json()["api_key"]
    for index in range(2):
        ingest = await client.post(
            "/api/v1/ingest",
            headers={"X-API-Key": api_key},
            json=_event("-99001", f"quota-{index}", update_id=f"q-{index}"),
        )
        assert ingest.status_code == 200, ingest.text
    blocked = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": api_key},
        json=_event("-99001", "quota-2", update_id="q-2"),
    )
    assert blocked.status_code == 429, blocked.text
    assert "Retry-After" in blocked.headers


async def test_db_slow_query_logging_redacts_parameters(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _ = client
    monkeypatch.setattr(get_settings(), "db_slow_query_ms", 5)
    secret_value = "slow-query-secret-value"
    caplog.set_level(logging.WARNING, logger="app.db.slow_query")
    async with get_session_factory()() as session:
        await session.execute(text("SELECT pg_sleep(0.03), :secret"), {"secret": secret_value})
        await session.rollback()
    messages = [record.getMessage() for record in caplog.records]
    assert any("db_slow_query" in message for message in messages)
    assert any("pg_sleep" in message for message in messages)
    assert all(secret_value not in message for message in messages)


async def test_db_tenant_context_is_transaction_local(client: AsyncClient) -> None:
    _ = client
    async with get_session_factory()() as session:
        assert await get_tenant_context(session) is None
        await set_tenant_context(session, 4242)
        assert await get_tenant_context(session) == "4242"
        await session.execute(text("SELECT 1"))
        await session.rollback()
    async with get_session_factory()() as session:
        assert await get_tenant_context(session) is None


async def test_partition_lifecycle_backfill_provision_prune_and_rollback(
    client: AsyncClient,
) -> None:
    _ = client
    factory = get_session_factory()
    old_moment = datetime.now(UTC) - timedelta(days=65)
    async with factory() as session:
        org = Organization(name="Partition Org", slug="partition-org", status="approved")
        session.add(org)
        await session.flush()
        chat = Chat(
            org_id=org.id,
            platform="telegram",
            external_id="-77001",
            title="Partition chat",
        )
        session.add(chat)
        await session.flush()
        incident = Incident(
            org_id=org.id,
            chat_id=chat.id,
            platform="telegram",
            external_chat_id="-77001",
            text="old incident",
            verdict="block",
            category="PHISHING",
            score=80,
            created_at=old_moment,
        )
        audit_row = AuditLog(
            org_id=org.id,
            actor_type="user",
            action="partition.seed",
            details={"k": "v"},
            created_at=old_moment,
        )
        action = ActionExecution(
            org_id=org.id,
            chat_id=chat.id,
            platform="telegram",
            external_chat_id="-77001",
            action_type="ban",
            verdict={},
            attempt={},
            result={"ok": True},
            ok=True,
            idempotency_key="partition-seed-key",
            status="completed",
            attempts=1,
            max_attempts=1,
            created_at=old_moment,
        )
        webhook = Webhook(
            org_id=org.id,
            name="partition",
            url="https://93.184.216.34/hook",
            events=["incident"],
        )
        session.add_all([incident, audit_row, action, webhook])
        await session.flush()
        delivery = WebhookDelivery(
            webhook_id=webhook.id,
            org_id=org.id,
            event="incident",
            status="delivered",
            expires_at=datetime.now(UTC) + timedelta(days=5),
            created_at=old_moment,
        )
        audience = AudienceEvent(
            org_id=org.id,
            chat_id=chat.id,
            platform="telegram",
            external_chat_id="-77001",
            platform_user_id="1",
            joined_at=old_moment,
            expires_at=datetime.now(UTC) + timedelta(days=5),
            created_at=old_moment,
        )
        session.add_all([delivery, audience])
        await session.commit()
        incident_id = incident.id
        audit_id = audit_row.id
        action_id = action.id
        delivery_id = delivery.id
        audience_id = audience.id

    def _convert_all(sync_conn: Any) -> None:
        for table in db_partitions.PARTITIONED_TABLES:
            db_partitions.convert_table_to_partitioned(sync_conn, table)

    def _restore_all(sync_conn: Any) -> None:
        for table in reversed(db_partitions.PARTITIONED_TABLES):
            db_partitions.convert_table_to_regular(sync_conn, table)

    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(_convert_all)
    try:
        async with factory() as session:
            assert await session.get(Incident, incident_id) is not None
            assert await session.get(AuditLog, audit_id) is not None
            assert await session.get(ActionExecution, action_id) is not None
            assert await session.get(WebhookDelivery, delivery_id) is not None
            assert await session.get(AudienceEvent, audience_id) is not None
            now = datetime.now(UTC)
            for table in db_partitions.PARTITIONED_TABLES:
                names = await db_partitions.list_partitions_async(session, table)
                assert len(names) >= 5
                old_partition = db_partitions.partition_name(
                    table, db_partitions.month_start(old_moment)
                )
                assert old_partition in names
            created = await db_partitions.provision_partitions_async(
                session,
                "incidents",
                now=datetime(2030, 1, 15, tzinfo=UTC),
                months_back=0,
                months_ahead=1,
            )
            assert "incidents_2030_01" in created
            assert "incidents_2030_02" in created
            main_result = await run_db_maintenance_cycle(
                session, now=now, months_back=1, months_ahead=4
            )
            assert main_result is not None
            assert set(main_result["partitions_created"]) == set(db_partitions.PARTITIONED_TABLES)
            assert all(
                len(main_result["partitions_created"][table]) >= 1
                for table in db_partitions.PARTITIONED_TABLES
            )
            await session.commit()

        async with factory() as session:
            dropped = await db_partitions.prune_partitions_async(
                session,
                "incidents",
                retention_months=1,
                now=datetime(2030, 6, 1, tzinfo=UTC),
            )
            assert "incidents_2030_01" in dropped
            assert "incidents_2030_02" in dropped
            remaining = await db_partitions.list_partitions_async(session, "incidents")
            assert "incidents_2030_01" not in remaining
            await session.commit()
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(_restore_all)

    async with engine.connect() as conn:
        for table in db_partitions.PARTITIONED_TABLES:
            assert await conn.run_sync(db_partitions.table_is_partitioned, table) is False


async def test_db_maintenance_cycle_purges_expired_rows_and_respects_lock(
    client: AsyncClient,
) -> None:
    _ = client
    factory = get_session_factory()
    now = datetime.now(UTC)
    old = now - timedelta(days=400)
    async with factory() as session:
        org = Organization(name="Maint Org", slug="maint-org", status="approved")
        session.add(org)
        await session.flush()
        chat = Chat(
            org_id=org.id,
            platform="telegram",
            external_id="-66001",
            title="Maint chat",
        )
        user = User(name="Maint User")
        session.add_all([chat, user])
        await session.flush()
        session.add_all(
            [
                AuthSession(
                    token_hash="maint-session-hash",
                    user_id=user.id,
                    expires_at=now - timedelta(hours=1),
                ),
                AuthToken(
                    token_hash="maint-token-hash",
                    kind="chat_link",
                    user_id=user.id,
                    org_id=org.id,
                    expires_at=now - timedelta(hours=1),
                ),
                AuditLog(
                    org_id=org.id,
                    actor_type="user",
                    action="old.audit",
                    details={},
                    created_at=old,
                ),
                ActionExecution(
                    org_id=org.id,
                    chat_id=chat.id,
                    platform="telegram",
                    external_chat_id="-66001",
                    action_type="ban",
                    verdict={},
                    attempt={},
                    result={},
                    status="completed",
                    idempotency_key="maint-old-action",
                    created_at=old,
                    completed_at=old,
                ),
                AudienceEvent(
                    org_id=org.id,
                    chat_id=chat.id,
                    platform="telegram",
                    external_chat_id="-66001",
                    platform_user_id="9",
                    joined_at=old,
                    expires_at=now - timedelta(days=1),
                    created_at=old,
                ),
                IngressReceipt(
                    key="maint-expired-receipt",
                    chat_id=chat.id,
                    expires_at=now - timedelta(hours=1),
                    result={},
                ),
            ]
        )
        await session.commit()

    async with factory() as holder:
        assert await try_advisory_xact_lock(holder, LOCK_DB_MAINTENANCE) is True
        async with factory() as blocked:
            assert await run_db_maintenance_cycle(blocked, now=now) is None
        await holder.commit()

    async with factory() as session:
        result = await run_db_maintenance_cycle(session, now=now)
        await session.commit()
    assert result is not None
    rows = result["rows"]
    assert rows["sessions_deleted"] >= 1
    assert rows["tokens_deleted"] >= 1
    assert rows["audit_logs_deleted"] >= 1
    assert rows["action_executions_deleted"] >= 1
    assert rows["audience_events_deleted"] >= 1
    assert rows["ingress_receipts_deleted"] >= 1
    async with factory() as session:
        assert (
            await session.execute(
                select(AuthSession).where(AuthSession.token_hash == "maint-session-hash")
            )
        ).scalar_one_or_none() is None
        assert (
            await session.execute(select(AuditLog).where(AuditLog.action == "old.audit"))
        ).scalar_one_or_none() is None


async def test_explain_uses_phase2_composite_partial_and_brin_indexes(
    client: AsyncClient,
) -> None:
    _ = client
    plans = {
        "ix_incidents_org_created_id": (
            "SELECT id FROM incidents WHERE org_id = 1 ORDER BY created_at DESC, id DESC LIMIT 20"
        ),
        "ix_action_executions_pending_next": (
            "SELECT id FROM action_executions WHERE platform = 'telegram' "
            "AND status = 'pending' AND next_attempt_at <= now() "
            "ORDER BY next_attempt_at, id LIMIT 50"
        ),
        "ix_audit_log_org_id_id": (
            "SELECT id FROM audit_log WHERE org_id = 1 ORDER BY id DESC LIMIT 100"
        ),
        "ix_webhook_deliveries_org_id_id": (
            "SELECT id FROM webhook_deliveries WHERE org_id = 1 ORDER BY id DESC LIMIT 50"
        ),
        "ix_chats_org_id_id": "SELECT id FROM chats WHERE org_id = 1 ORDER BY id",
    }
    brin_names = (
        "ix_incidents_created_at_brin",
        "ix_action_executions_created_at_brin",
        "ix_audit_log_created_at_brin",
        "ix_webhook_deliveries_created_at_brin",
        "ix_audience_events_created_at_brin",
    )
    async with get_session_factory()() as session:
        await session.execute(text("SET LOCAL enable_seqscan = off"))
        for index_name, query in plans.items():
            rows = (await session.execute(text(f"EXPLAIN (COSTS OFF) {query}"))).all()
            plan_text = "\n".join(str(row[0]) for row in rows)
            assert index_name in plan_text, f"{index_name} not used in plan:\n{plan_text}"
        for index_name in brin_names:
            method = (
                await session.execute(
                    text(
                        "SELECT am.amname FROM pg_class c "
                        "JOIN pg_index i ON i.indexrelid = c.oid "
                        "JOIN pg_am am ON am.oid = c.relam "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = current_schema() AND c.relname = :name"
                    ),
                    {"name": index_name},
                )
            ).scalar_one()
            assert method == "brin"
        await session.rollback()


def test_db_maintenance_script_dry_run_and_migration_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = {"HACATON_VERIFICATION": "1", "PYTHONPATH": str(ENGINE_ROOT)}
    completed = subprocess.run(
        [
            sys.executable,
            "scripts/db_maintenance.py",
            "--dry-run",
            "--now",
            "2026-12-15T00:00:00+00:00",
            "--months-back",
            "1",
            "--months-ahead",
            "3",
        ],
        cwd=ENGINE_ROOT,
        env={**__import__("os").environ, **env},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["partitions"]["incidents"] == [
        "incidents_2026_11",
        "incidents_2026_12",
        "incidents_2027_01",
        "incidents_2027_02",
        "incidents_2027_03",
    ]

    script_path = ENGINE_ROOT / "scripts" / "run_migrations.py"
    spec = importlib.util.spec_from_file_location("run_migrations_script", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.migration_lock_key() == module.migration_lock_key()
    assert module.migration_lock_key() != module.migration_lock_key("other")

    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    from app.db import sync_db_url

    sync_url = sync_db_url(TEST_DB)
    calls: list[str] = []

    def fake_upgrade(config: Any, revision: str) -> None:
        _ = config
        calls.append(revision)
        probe = create_engine(sync_url, poolclass=NullPool)
        try:
            with probe.connect() as conn:
                acquired = conn.execute(
                    text("SELECT pg_try_advisory_lock(:key)"),
                    {"key": module.migration_lock_key()},
                ).scalar()
                assert acquired is False
        finally:
            probe.dispose()

    monkeypatch.setenv("DATABASE_URL", TEST_DB)
    monkeypatch.setattr(module.command, "upgrade", fake_upgrade)
    module.run_migrations("head")
    assert calls == ["head"]
    probe = create_engine(sync_url, poolclass=NullPool)
    try:
        with probe.connect() as conn:
            acquired = conn.execute(
                text("SELECT pg_try_advisory_lock(:key)"),
                {"key": module.migration_lock_key()},
            ).scalar()
            assert acquired is True
            conn.execute(
                text("SELECT pg_advisory_unlock(:key)"),
                {"key": module.migration_lock_key()},
            )
            conn.commit()
    finally:
        probe.dispose()

    compose = (ENGINE_ROOT.parent / "docker-compose.yml").read_text(encoding="utf-8")
    dockerfile = (ENGINE_ROOT.parent / "Dockerfile").read_text(encoding="utf-8")
    assert "  migrate:" in compose
    assert "scripts/run_migrations.py" in compose
    ignore = (ENGINE_ROOT.parent / ".dockerignore").read_text(encoding="utf-8").splitlines()
    assert ignore.index("engine/scripts/*") < ignore.index("!engine/scripts/run_migrations.py")
    assert "RUN python scripts/run_migrations.py --help" in dockerfile
    assert "alembic" not in dockerfile.split("CMD", 1)[-1]
