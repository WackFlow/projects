"""Phase 7.1: live/ready, Prometheus/JSON metrics, request-id logs, watchdog."""

from __future__ import annotations

import json
import logging
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text

from app.config import get_settings
from app.core.logging_config import JsonFormatter, reset_request_id, set_request_id
from app.db import get_session_factory
from app.models.entities import (
    ActionExecution,
    CaptchaChallenge,
    PolicyVersion,
    User,
    Webhook,
    WebhookDelivery,
)
from app.services.auth_service import create_session
from app.services.event_service import get_or_create_chat
from app.services.maintenance_service import try_advisory_xact_lock
from app.services.metrics_service import reset_metrics
from app.services.readiness_service import migration_head
from app.services.watchdog_service import LOCK_WATCHDOG, run_watchdog_cycle

PASSWORD = secrets.token_urlsafe(18) + "Aa1!"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client: AsyncClient, email: str, org_name: str) -> tuple[str, int]:
    response = await client.post(
        "/api/panel/auth/register",
        json={"email": email, "password": PASSWORD, "name": org_name, "org_name": org_name},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    from tests.conftest import complete_onboarding

    await complete_onboarding(data["user"]["id"])
    return str(data["token"]), int(data["org"]["id"])


async def test_live_ready_migration_head_and_redis_outage(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = await client.get("/live", headers={"X-Request-ID": "trace-live-001"})
    assert live.status_code == 200
    assert live.json() == {"status": "ok"}
    assert live.headers["x-request-id"] == "trace-live-001"

    factory = get_session_factory()
    async with factory() as session:
        await session.execute(text("DROP TABLE IF EXISTS alembic_version"))
        await session.commit()

    not_ready = await client.get("/ready")
    assert not_ready.status_code == 503
    body = not_ready.json()
    assert body["ready"] is False
    assert body["checks"]["database"]["ok"] is True
    assert body["checks"]["migrations"]["ok"] is False
    assert body["checks"]["redis"]["mode"] == "memory"

    head = migration_head()
    assert head and head == "0023_trust"
    async with factory() as session:
        await session.execute(
            text(
                "CREATE TABLE IF NOT EXISTS alembic_version "
                "(version_num VARCHAR(64) NOT NULL PRIMARY KEY)"
            )
        )
        await session.execute(text("DELETE FROM alembic_version"))
        await session.execute(
            text("INSERT INTO alembic_version (version_num) VALUES (:head)"), {"head": head}
        )
        await session.commit()

    ready = await client.get("/ready")
    assert ready.status_code == 200, ready.text
    ready_body = ready.json()
    assert ready_body["ready"] is True
    assert ready_body["checks"]["migrations"]["current"] == head

    # Redis configured, but unavailable: readiness must fail fast and not claim ready.
    class _DownRedis:
        async def ping(self) -> bool:
            raise ConnectionError("redis down")

    monkeypatch.setattr(get_settings(), "redis_url", "redis://127.0.0.1:6399/0")
    import app.cache.base as cache_base
    from app.cache.base import RedisCache

    down_cache = RedisCache(client=_DownRedis())
    monkeypatch.setattr(cache_base, "get_cache", lambda: down_cache)
    from app.services import readiness_service

    monkeypatch.setattr(readiness_service, "get_cache", lambda: down_cache)
    failed = await client.get("/ready")
    assert failed.status_code == 503
    failed_body = failed.json()
    assert failed_body["ready"] is False
    assert failed_body["checks"]["redis"]["ok"] is False
    assert failed_body["checks"]["redis"]["mode"] == "redis"
    await down_cache.close()


async def test_metrics_prometheus_superadmin_json_and_token_protection(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    reset_metrics()
    settings = get_settings()
    monkeypatch.setattr(settings, "metrics_token", "")
    check = await client.post(
        "/api/v1/check",
        json={"text": "Срочно! Ваш аккаунт Госуслуг заблокирован, подтвердите на gosuslugi-pay.ru"},
    )
    assert check.status_code == 200, check.text
    clean = await client.post(
        "/api/v1/check",
        json={"text": "Привет, как прошёл экзамен по математике?"},
    )
    assert clean.status_code == 200, clean.text

    metrics = await client.get("/metrics")
    assert metrics.status_code == 200
    text_body = metrics.text
    for metric in (
        "easycontur_actions_depth",
        "easycontur_actions_oldest_seconds",
        "easycontur_actions_dead",
        "easycontur_webhook_deliveries",
        "easycontur_layer_total",
        "easycontur_campaigns_clusters_today",
        "easycontur_cache_hits_total",
        "easycontur_daily_llm_tokens",
        "easycontur_daily_llm_cost_usd",
        "easycontur_check_latency_seconds_bucket",
        "easycontur_check_latency_seconds_sum",
        "easycontur_check_latency_seconds_count",
    ):
        assert metric in text_body, metric
    assert 'path="/api/v1/check"' in text_body
    assert 'easycontur_check_latency_seconds_count{path="/api/v1/check"} 2' in text_body

    metrics_token = secrets.token_urlsafe(24)
    monkeypatch.setattr(settings, "metrics_token", metrics_token)
    denied = await client.get("/metrics")
    assert denied.status_code == 401
    wrong = await client.get("/metrics", headers={"X-Metrics-Token": "wrong"})
    assert wrong.status_code == 401
    allowed = await client.get("/metrics", headers={"X-Metrics-Token": metrics_token})
    assert allowed.status_code == 200
    bearer = await client.get("/metrics", headers=_auth(metrics_token))
    assert bearer.status_code == 200

    monkeypatch.setattr(settings, "superadmin_telegram_ids", "900001")
    factory = get_session_factory()
    async with factory() as session:
        admin = User(
            email="metrics-admin@example.com",
            email_verified_at=datetime.now(UTC),
            password_hash=None,
            name="Metrics Admin",
            telegram_id=900001,
        )
        session.add(admin)
        await session.flush()
        admin_token = await create_session(session, admin.id)
        await session.commit()
    superadmin_json = await client.get("/api/panel/superadmin/metrics", headers=_auth(admin_token))
    assert superadmin_json.status_code == 200, superadmin_json.text
    data = superadmin_json.json()
    assert set(data) >= {
        "actions",
        "webhooks",
        "layers",
        "campaigns",
        "cache",
        "llm_daily",
        "check_latency",
    }
    assert data["check_latency"]["/api/v1/check"]["count"] == 2
    assert any(row["layer"] == "L1" for row in data["layers"]["counters"])

    user_token, _org_id = await _register(client, "metrics-user@example.com", "Metrics User")
    forbidden = await client.get("/api/panel/superadmin/metrics", headers=_auth(user_token))
    assert forbidden.status_code == 403


async def test_structured_json_log_includes_request_id_and_extra() -> None:
    record = logging.LogRecord(
        "app.http",
        logging.INFO,
        __file__,
        1,
        "http_request",
        (),
        None,
    )
    record.event = "http_request"
    record.method = "GET"
    record.path = "/ready"
    record.status_code = 200
    record.duration_ms = 1.5
    token = set_request_id("trace-json-123")
    try:
        payload = json.loads(JsonFormatter().format(record))
    finally:
        reset_request_id(token)
    assert payload["request_id"] == "trace-json-123"
    assert payload["event"] == "http_request"
    assert payload["path"] == "/ready"
    assert payload["status_code"] == 200
    assert payload["duration_ms"] == 1.5
    assert payload["level"] == "INFO"

    plain_record = logging.LogRecord("test", logging.INFO, __file__, 1, "plain", (), None)
    assert json.loads(JsonFormatter().format(plain_record))["message"] == "plain"


async def test_watchdog_recovers_stale_actions_deliveries_captcha_and_policy_drift(
    client: AsyncClient,
) -> None:
    _ = client
    factory = get_session_factory()
    moment = datetime.now(UTC)
    async with factory() as session:
        org = await _make_org(session, "wd-org")
        chat = await get_or_create_chat(session, "telegram", "-77001", "WD Chat", org.id)
        assert chat.settings is not None
        chat.policy_version = 7
        webhook = Webhook(
            org_id=org.id,
            name="wd hook",
            url="https://93.184.216.34/wd",
            events=["incident"],
        )
        session.add(webhook)
        await session.flush()
        stale_action = ActionExecution(
            org_id=org.id,
            chat_id=chat.id,
            platform="telegram",
            external_chat_id="-77001",
            action_type="notify",
            idempotency_key="wd-stale-action",
            status="pending",
            attempts=0,
            max_attempts=5,
            next_attempt_at=moment - timedelta(hours=1),
            result={},
            attempt={},
            verdict={},
            diagnostics={},
        )
        expired_lease = ActionExecution(
            org_id=org.id,
            chat_id=chat.id,
            platform="telegram",
            external_chat_id="-77001",
            action_type="notify",
            idempotency_key="wd-expired-lease",
            status="in_progress",
            attempts=1,
            max_attempts=5,
            next_attempt_at=moment - timedelta(hours=1),
            claimed_at=moment - timedelta(minutes=10),
            lease_until=moment - timedelta(minutes=5),
            result={},
            attempt={},
            verdict={},
            diagnostics={},
        )
        stale_delivery = WebhookDelivery(
            webhook_id=webhook.id,
            org_id=org.id,
            event="incident",
            target_host="93.184.216.34",
            status="pending",
            next_attempt_at=moment - timedelta(hours=1),
            expires_at=moment + timedelta(days=1),
            payload={},
            payload_archive={},
        )
        expired_captcha = CaptchaChallenge(
            org_id=org.id,
            chat_id=chat.id,
            platform="telegram",
            platform_user_id="42",
            token_hash="wd-expired-captcha",
            expires_at=moment - timedelta(minutes=1),
        )
        session.add_all([stale_action, expired_lease, stale_delivery, expired_captcha])
        await session.commit()

        result = await run_watchdog_cycle(session, now=moment)
        assert result is not None
        assert expired_lease.id in result["actions_recovered"]
        assert result["actions_stale_pending"] == 1
        assert stale_action.id in result["actions_stale_ids"]
        assert stale_delivery.id in result["deliveries_stale_requeued"]
        assert result["captcha_deleted"] == 1
        assert chat.id in result["policy_drift_chats"]
        assert chat.id in result["policy_repaired_chats"]
        await session.commit()

        refreshed_chat = await session.get(type(chat), chat.id)
        assert refreshed_chat is not None
        latest_version = await session.scalar(
            select(PolicyVersion.version)
            .where(PolicyVersion.chat_id == chat.id)
            .order_by(PolicyVersion.version.desc())
            .limit(1)
        )
        assert latest_version == refreshed_chat.policy_version
        assert await session.get(CaptchaChallenge, expired_captcha.id) is None

        second = await run_watchdog_cycle(session, now=moment + timedelta(seconds=1))
        assert second is not None
        assert second["actions_stale_pending"] == 0
        assert second["deliveries_stale_requeued"] == []
        assert second["policy_drift_chats"] == []
        await session.rollback()


async def test_watchdog_advisory_lock_excludes_second_worker(client: AsyncClient) -> None:
    _ = client
    factory = get_session_factory()
    async with factory() as holder, factory() as worker:
        assert await try_advisory_xact_lock(holder, LOCK_WATCHDOG) is True
        assert await run_watchdog_cycle(worker) is None
        await holder.rollback()


async def _make_org(session: Any, slug: str) -> Any:
    from app.models.entities import Organization

    org = Organization(name=slug, slug=slug, status="approved")
    session.add(org)
    await session.flush()
    return org
