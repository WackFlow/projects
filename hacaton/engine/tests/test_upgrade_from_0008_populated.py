"""Exercise the PostgreSQL upgrade path without using the shared client/create_all fixture."""

import os
import re
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from httpx import ASGITransport, AsyncClient
from sqlalchemy import Connection, Engine, create_engine, make_url, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app import db
from app.main import create_app
from app.services.auth_service import create_session

LEGACY = "0008_onboarding"
TABLES = (
    "organizations",
    "users",
    "memberships",
    "chats",
    "chat_settings",
    "policy_versions",
    "incidents",
    "action_executions",
    "webhooks",
    "webhook_deliveries",
    "api_keys",
)


@pytest.fixture
def isolated_db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    base = make_url(db.normalize_db_url(os.environ["TEST_DATABASE_URL"]))
    name = f"upgrade_0008_{uuid4().hex}_verify"
    if (
        os.environ.get("HACATON_VERIFICATION") != "1"
        or base.drivername != "postgresql+asyncpg"
        or base.host not in {"localhost", "127.0.0.1", "::1"}
        or base.query
        or not (base.database or "").endswith("_verify")
        or not re.fullmatch(r"upgrade_0008_[0-9a-f]{32}_verify", name)
        or name == base.database
    ):
        raise RuntimeError("Expected a local PostgreSQL verification database")
    # Pin all three drivers to loopback, including libpq's host-address override.
    host = "::1" if base.host == "::1" else "127.0.0.1"
    monkeypatch.setenv("PGHOSTADDR", host)
    url = base.set(host=host, database=name)
    for key in ("DATABASE_URL", "TEST_DATABASE_URL"):
        monkeypatch.setenv(key, url.render_as_string(hide_password=False))
    sync_url = url.set(drivername="postgresql+psycopg")
    admin = create_engine(
        sync_url.set(database="postgres"), isolation_level="AUTOCOMMIT", poolclass=NullPool
    )
    with admin.connect() as conn:
        conn.exec_driver_sql(f'CREATE DATABASE "{name}" TEMPLATE template0')
        try:
            yield create_engine(sync_url, poolclass=NullPool)
        finally:
            conn.exec_driver_sql(f'DROP DATABASE "{name}"')


def _seed(conn: Connection) -> None:
    # Use only historical SQL columns and let PostgreSQL advance the real sequences.
    conn.exec_driver_sql(
        """
        INSERT INTO organizations (name, slug, status, llm_enabled, created_at, updated_at)
        VALUES ('Alpha', 'alpha', 'approved', false, now(), now()),
               ('Beta', 'beta', 'pending', false, now(), now());
        INSERT INTO users (email, name, active_org_id, is_superadmin, created_at)
        SELECT slug || '@example.invalid', name, id, false, now() FROM organizations ORDER BY id;
        UPDATE organizations SET owner_user_id = users.id FROM users
        WHERE users.active_org_id = organizations.id;
        INSERT INTO memberships (org_id, user_id, role, created_at)
        SELECT active_org_id, id, 'owner', now() FROM users;
        INSERT INTO chats (org_id, platform, external_id, title, mode,
                           status, policy_version, created_at, updated_at)
        VALUES (1, 'telegram', '-100010', 'Alpha TG', 'review', 'active', 2, now(), now()),
               (2, 'vk', '2000000010', 'Beta VK', 'review', 'active', 2, now(), now());
        INSERT INTO chat_settings (chat_id, review_threshold, block_threshold, enabled_categories,
            custom_rules_text, welcome_text, rules_text, stop_words, punishment_matrix,
            link_policy, antiraid, admins, whitelist, lockdown, updated_at)
        SELECT id, 42, 78, '["SPAM"]', 'Custom ' || title, 'Welcome', 'No spam', '["sample"]',
               '[{"strike":1,"action":"warn"}]', '{"allow_invites":false}', '{}', '[]', '[]',
               false, now() FROM chats;
        INSERT INTO policy_versions (org_id, chat_id, version, config, created_by_user_id, created_at)
        SELECT org_id, id, 2, '{"review_threshold":42}', org_id, now() FROM chats;
        INSERT INTO incidents (org_id, chat_id, platform, external_chat_id, message_id, text,
            verdict, action_taken, category, categories, score, findings, trace, actions,
            source, status, created_at)
        SELECT org_id, id, platform, external_id, '101', 'Synthetic ' || title, 'review', 'warn',
               'SPAM', '["SPAM"]', 55, '[]', '{"L1":{"score":55}}', '[{"type":"warn"}]',
               'new', 'pending', now() FROM chats ORDER BY id;
        INSERT INTO action_executions (org_id, chat_id, incident_id, platform, external_chat_id,
            message_id, action_type, verdict, attempt, result, ok, created_at)
        SELECT org_id, chat_id, id, platform, external_chat_id, message_id, 'warn',
               '{"verdict":"review"}', '{"type":"warn"}', json_build_object('pending', id = 1),
               id = 2, now() FROM incidents ORDER BY id;
        INSERT INTO webhooks (org_id, name, url, events, enabled, created_at)
        SELECT id, name, 'https://sink.invalid/' || slug, '["incident"]', false, now()
        FROM organizations;
        INSERT INTO webhook_deliveries (webhook_id, org_id, event, target_host, status, attempts,
            payload, next_attempt_at, created_at, expires_at)
        SELECT id, org_id, 'incident', 'sink.invalid', 'pending', 1,
               json_build_object('incident_id', org_id), now(), now(), now() + interval '1 day'
        FROM webhooks;
        INSERT INTO api_keys (org_id, name, key_prefix, key_hash, scopes, created_at)
        SELECT id, 'Fixture ' || slug, 'synthetic', repeat(id::text, 64), '["check"]', now()
        FROM organizations;
        """
    )


type Snapshot = dict[str, list[dict[str, object]]]


def _snapshot(conn: Connection) -> Snapshot:
    result: Snapshot = {}
    for table in TABLES:
        key = "chat_id" if table == "chat_settings" else "id"
        query = f"SELECT to_jsonb(t) FROM {table} t ORDER BY t.{key}"
        result[table] = list(conn.exec_driver_sql(query).scalars())
    return result


def _check_head(conn: Connection, head: str, legacy: Snapshot) -> None:
    assert conn.scalar(text("SELECT version_num FROM alembic_version")) == head
    current = _snapshot(conn)
    for table, rows in legacy.items():
        for before, after in zip(rows, current[table], strict=True):
            assert {key: after[key] for key in before} == before, table
    assert conn.exec_driver_sql(
        "SELECT status, idempotency_key, completed_at IS NOT NULL, attempts "
        "FROM action_executions ORDER BY id"
    ).all() == [("pending", "legacy-1", False, 0), ("completed", "legacy-2", True, 0)]
    assert all(row["shadow_mode"] is False for row in current["chats"])
    assert all(row["schema_version"] == "1.0" for row in current["webhooks"])
    assert all(row["per_minute_limit"] is None for row in current["api_keys"])


async def test_upgrade_from_0008_populated(
    isolated_db: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parents[1] / "migrations"))
    head = ScriptDirectory.from_config(config).get_current_head()
    assert head is not None
    # 0001 creates live metadata. Only walking back from head removes later schema additions.
    command.upgrade(config, "head")
    command.downgrade(config, LEGACY)
    with isolated_db.begin() as conn:
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == LEGACY
        assert conn.scalar(text("SELECT to_regclass('ingress_receipts')")) is None
        _seed(conn)
        legacy = _snapshot(conn)
        assert all(len(rows) == 2 for rows in legacy.values())
        assert "status" not in legacy["action_executions"][0]
        assert "shadow_mode" not in legacy["chats"][0]
        assert "schema_version" not in legacy["webhooks"][0]

    command.upgrade(config, "head")
    with isolated_db.connect() as conn:
        _check_head(conn, head, legacy)
    command.downgrade(config, LEGACY)
    with isolated_db.connect() as conn:
        assert _snapshot(conn) == legacy
    command.upgrade(config, "head")
    with isolated_db.connect() as conn:
        _check_head(conn, head, legacy)

    engine = create_async_engine(os.environ["DATABASE_URL"], poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db, "_engine", engine)
    monkeypatch.setattr(db, "_session_factory", factory)
    async with factory.begin() as session:
        token = await create_session(session, 1)
    async with AsyncClient(
        transport=ASGITransport(app=create_app()),
        base_url="http://test",
        headers={"Authorization": f"Bearer {token}"},
    ) as client:
        assert (await client.get("/api/panel/chats")).status_code == 403
        async with factory.begin() as session:
            await session.execute(text("UPDATE users SET email_verified_at = now() WHERE id = 1"))
        assert (await client.get("/api/panel/chats")).status_code == 403
        async with factory.begin() as session:
            await session.execute(text("UPDATE users SET telegram_id = 910000003 WHERE id = 1"))
        chats = await client.get("/api/panel/chats")
        assert chats.status_code == 200
        assert [row["title"] for row in chats.json()["items"]] == ["Alpha TG"]
        incidents = await client.get("/api/panel/incidents")
        assert incidents.status_code == 200
        assert [row["id"] for row in incidents.json()["items"]] == [1]
        updated = await client.patch(
            "/api/panel/incidents/1", json={"status": "approved", "action": "warn"}
        )
        assert updated.status_code == 200
    with isolated_db.connect() as conn:
        assert conn.exec_driver_sql("SELECT status FROM incidents ORDER BY id").scalars().all() == [
            "approved",
            "pending",
        ]
