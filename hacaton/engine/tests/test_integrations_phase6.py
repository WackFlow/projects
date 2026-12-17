"""Phase 6: capabilities/Max, webhook schema+dual HMAC+breaker+requeue, SIEM, anti-spam."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.api import routes_public
from app.config import get_settings
from app.core.circuit_breaker import reset_circuit_breakers
from app.core.events import Action, EventResponse
from app.db import get_session_factory
from app.models.entities import (
    ActionExecution,
    BlacklistEntry,
    Webhook,
    WebhookDelivery,
)
from app.services import webhook_service
from app.services.capabilities_service import capabilities_payload
from app.services.max_service import MaxService, max_update_to_event
from tests.conftest import INTERNAL_HEADERS, approve_test_org, provision_groups

PASSWORD = "hard-pass-98765"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _event(
    chat_ext: str, mid: str, text: str, *, user_id: str = "501", **extra: Any
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "type": "message",
        "platform": "telegram",
        "chat": {"external_id": chat_ext, "title": "P6 chat"},
        "user": {"id": user_id, "username": "p6user"},
        "message": {"id": mid, "text": text},
    }
    payload.update(extra)
    return payload


async def _register(client: AsyncClient, email: str, org_name: str) -> tuple[str, int]:
    response = await client.post(
        "/api/panel/auth/register",
        json={"email": email, "password": PASSWORD, "name": org_name, "org_name": org_name},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    org_id = int(data["org"]["id"])
    await approve_test_org(org_id)
    return str(data["token"]), org_id


async def _api_key(client: AsyncClient, token: str) -> str:
    response = await client.post("/api/panel/api-keys", headers=_auth(token), json={"name": "p6"})
    assert response.status_code == 200, response.text
    return str(response.json()["api_key"])


async def _ensure_chat(
    client: AsyncClient, org_id: int, external_id: str, platform: str = "telegram"
) -> int:
    if platform == "telegram":
        await provision_groups(org_id, external_id)
    response = await client.post(
        "/internal/chats/ensure",
        headers=INTERNAL_HEADERS,
        json={
            "org_id": org_id,
            "platform": platform,
            "external_chat_id": external_id,
            "title": f"Chat {external_id}",
        },
    )
    assert response.status_code == 200, response.text
    return int(response.json()["chat_id"])


def test_capabilities_matrix_and_max_service_mapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "max_bot_token", "")
    payload = capabilities_payload()
    platforms = {item["platform"]: item for item in payload["platforms"]}
    assert set(platforms) == {"telegram", "vk", "max"}
    assert platforms["telegram"]["features"]["mute"] is True
    assert platforms["vk"]["features"]["mute"] is False
    assert platforms["vk"]["features"]["ban"] == "kick_only"
    assert platforms["max"]["configured"] is False
    assert platforms["max"]["features"]["message_moderation"] is False
    assert any(row["feature"] == "captcha" for row in payload["badge_table"])

    monkeypatch.setattr(get_settings(), "max_bot_token", "max-test-token")
    configured = capabilities_payload()
    max_row = next(item for item in configured["platforms"] if item["platform"] == "max")
    assert max_row["configured"] is True
    assert max_row["features"]["message_moderation"] is True
    service = MaxService()
    assert service.configured is True
    assert service.describe()["profile"] == "moderator"

    event = max_update_to_event(
        {
            "update_type": "message_created",
            "update_id": "u1",
            "message": {
                "mid": "m1",
                "body": {"text": "Привет"},
                "sender": {"user_id": 777, "username": "maxuser"},
                "recipient": {"chat_id": 555},
                "attachments": [
                    {
                        "type": "file",
                        "payload": {
                            "filename": "invoice.exe",
                            "mime_type": "application/x-msdownload",
                            "size": 100,
                        },
                    }
                ],
            },
        }
    )
    assert event is not None
    assert event["platform"] == "max"
    assert event["chat"]["external_id"] == "555"
    assert event["user"]["id"] == "777"
    assert event["message"]["attachments"][0]["file_name"] == "invoice.exe"
    assert event["message"]["attachments"][0]["mime_type"] == "application/x-msdownload"


async def test_max_panel_configuration_is_tenant_scoped(
    client: AsyncClient, monkeypatch: Any
) -> None:
    token, org_id = await _register(client, "max-panel@example.com", "Max panel")
    tenant = "test-" + str(org_id)
    saved = await client.put(
        "/api/panel/integrations", headers=_auth(token), json={"max_bot_token": tenant}
    )
    assert saved.status_code == 200
    assert saved.json()["max"]["token_configured"] is True
    assert tenant not in saved.text
    service = MaxService(token="", enabled=True, webhook_secret="fixture")
    monkeypatch.setattr(routes_public, "get_max_service", lambda: service)
    selected: list[bool] = []
    original = MaxService.for_organization

    def select_tenant(self: MaxService, value: str) -> MaxService:
        selected.append(value == tenant)
        return original(self, value)

    monkeypatch.setattr(MaxService, "for_organization", select_tenant)
    response = await client.post(
        "/api/v1/max/webhook",
        params={"org_id": org_id},
        headers={"X-Max-Secret": "fixture"},
        json={},
    )
    assert response.status_code == 200
    assert selected == [True]
    assert service.token != tenant


async def test_max_webhook_auth_before_parse(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = MaxService(token="fixture", enabled=True, webhook_secret="")
    monkeypatch.setattr(routes_public, "get_max_service", lambda: service)
    url = "/api/v1/max/webhook"
    assert (await client.post(url, content=b"bad")).status_code == 503
    service.webhook_secret = "fixture"
    assert (await client.post(url, content=b"bad")).status_code == 403
    assert (await client.post(url, content=b"x" * 256001)).status_code == 413
    digest = hmac.digest(b"fixture", b"bad", "sha256")
    encoded = base64.b64encode(digest).decode()
    for signature in (encoded, "sha256=" + digest.hex()):
        headers = {"X-Max-Signature": signature}
        assert (await client.post(url, content=b"bad", headers=headers)).status_code == 400
        assert (await client.post(url, content=b"bad!", headers=headers)).status_code == 403
    assert not service.verify_webhook_secret(None, raw_body=b"bad", signature=encoded.swapcase())


@pytest.mark.parametrize("dry_run", [False, True])
async def test_max_webhook_execution(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, dry_run: bool
) -> None:
    _, org_id = await _register(client, "max-exec@example.com", "Max execution")
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(429, headers={"Retry-After": "3"})

    service = MaxService(
        token="fixture",
        enabled=True,
        webhook_secret="fixture",
        profile="moderator",
        transport=httpx.MockTransport(handler),
    )
    monkeypatch.setattr(routes_public, "get_max_service", lambda: service)
    original = routes_public.handle_event

    async def moderate(*args: Any, **kwargs: Any) -> EventResponse:
        response = await original(*args, **kwargs)
        response.dry_run = dry_run
        response.actions = [Action(type="delete_message", message_id="mid-1")]
        return response

    monkeypatch.setattr(routes_public, "handle_event", moderate)
    url = f"/api/v1/max/webhook?org_id={org_id}"
    headers = {"X-Max-Bot-Api-Secret": "fixture"}
    message = {
        "sender": {"user_id": 44},
        "recipient": {"chat_id": 1234},
        "body": {"mid": "mid-1", "text": "Hello"},
    }
    invalid = await client.post(
        url, headers=headers, json={"message": {**message, "attachments": 123}}
    )
    assert invalid.status_code == 400
    response = await client.post(url, headers=headers, json={"message": message})
    assert response.status_code == 200, response.text
    assert response.json()["dry_run"] is dry_run
    async with get_session_factory()() as session:
        rows = (
            await session.scalars(select(ActionExecution).where(ActionExecution.org_id == org_id))
        ).all()
    if dry_run:
        assert not requests and not rows and not response.json()["action_results"]
    else:
        assert len(requests) == len(rows) == 1
        assert requests[0].method == "DELETE"
        assert dict(requests[0].url.params) == {"message_id": "mid-1"}
        assert requests[0].headers["Authorization"] == "fixture"
        assert not rows[0].ok and rows[0].result["retry_after_seconds"] == 3
        assert response.json()["action_results"][0]["error_code"] == 429


async def test_max_webhook_route_secret_and_reply(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    token, org_id = await _register(client, "maxhook@example.com", "Max Hook Org")
    settings = get_settings()
    monkeypatch.setattr(settings, "max_bot_token", "max-test-token")
    monkeypatch.setattr(settings, "max_webhook_secret", "max-secret-123")

    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append({"url": str(request.url), "content": request.content})
        return httpx.Response(200, json={"ok": True})

    service = MaxService(
        token="max-test-token",
        webhook_secret="max-secret-123",
        transport=httpx.MockTransport(handler),
    )
    monkeypatch.setattr(routes_public, "get_max_service", lambda: service)
    payload = {
        "update_type": "message_created",
        "update_id": "max-u1",
        "message": {
            "mid": "max-m1",
            "body": {"text": "Привет, это Max"},
            "sender": {"user_id": 778, "username": "max_user"},
            "recipient": {"chat_id": 999},
        },
    }
    denied = await client.post(
        "/api/v1/max/webhook",
        params={"org_id": org_id},
        headers={"X-Max-Bot-Api-Secret": "wrong"},
        json=payload,
    )
    assert denied.status_code == 403
    missing_org = await client.post(
        "/api/v1/max/webhook",
        headers={"X-Max-Bot-Api-Secret": "max-secret-123"},
        json={**payload, "message": {**payload["message"], "recipient": {"chat_id": 888}}},
    )
    assert missing_org.status_code == 400
    ok = await client.post(
        "/api/v1/max/webhook",
        params={"org_id": org_id},
        headers={"X-Max-Bot-Api-Secret": "max-secret-123"},
        json=payload,
    )
    assert ok.status_code == 200, ok.text
    data = ok.json()
    assert data["ok"] is True
    assert data["max_profile"] == "moderator"
    assert data["sent_replies"] >= 0
    send_result = await service.send_message(999, "Проверка ответа Max")
    assert send_result["ok"] is True
    assert calls and calls[0]["url"].startswith("https://platform-api2.max.ru/messages")
    caps = await client.get("/api/panel/integrations/capabilities", headers=_auth(token))
    assert caps.status_code == 200
    max_caps = next(item for item in caps.json()["platforms"] if item["platform"] == "max")
    assert max_caps["configured"] is True


async def test_webhook_versioned_dual_hmac_presets_rotation_breaker_requeue(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    reset_circuit_breakers()
    token, org_id = await _register(client, "wh6@example.com", "Webhook 6 Org")
    key = await _api_key(client, token)
    chat_id = await _ensure_chat(client, org_id, "-6100")
    patch = await client.patch(
        f"/api/panel/chats/{chat_id}",
        headers=_auth(token),
        json={"mode": "auto"},
    )
    assert patch.status_code == 200
    created = await client.post(
        "/api/panel/webhooks",
        headers=_auth(token),
        json={
            "name": "SIEM",
            "url": "https://93.184.216.34/wh6",
            "secret": "primary-secret-111",
            "secret_secondary": "secondary-secret-222",
            "events": ["incident"],
            "preset": "slack",
        },
    )
    assert created.status_code == 200, created.text
    hook_id = int(created.json()["id"])
    assert created.json()["preset"] == "slack"
    assert created.json()["secret_secondary_configured"] is True
    assert created.json()["schema_version"] == "1.0"

    phishing = "Срочно! Ваш аккаунт Госуслуг заблокирован, подтвердите данные на gosuslugi-pay.ru"
    incident = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json=_event("-6100", "wh6-1", phishing),
    )
    assert incident.status_code == 200, incident.text

    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(
            {
                "headers": dict(request.headers),
                "body": request.content,
                "json": json.loads(request.content.decode("utf-8")),
            }
        )
        return httpx.Response(204)

    factory = get_session_factory()
    async with factory() as session, session.begin():
        result = await webhook_service.process_pending_deliveries(
            session,
            now=datetime.now(UTC) + timedelta(seconds=1),
            transport=httpx.MockTransport(handler),
        )
    assert result["delivered"] >= 1
    item = captured[0]
    headers = item["headers"]
    body = item["body"]
    timestamp = headers[webhook_service.WEBHOOK_TIMESTAMP_HEADER.lower()]
    expected_primary = hmac.new(
        b"primary-secret-111", timestamp.encode() + b"." + body, hashlib.sha256
    ).hexdigest()
    expected_secondary = hmac.new(
        b"secondary-secret-222", timestamp.encode() + b"." + body, hashlib.sha256
    ).hexdigest()
    assert headers[webhook_service.WEBHOOK_SIGNATURE_HEADER.lower()] == f"sha256={expected_primary}"
    assert (
        headers[webhook_service.WEBHOOK_SECONDARY_SIGNATURE_HEADER.lower()]
        == f"sha256={expected_secondary}"
    )
    assert headers[webhook_service.WEBHOOK_SCHEMA_HEADER.lower()] == "1.0"
    assert headers[webhook_service.WEBHOOK_IDEMPOTENCY_HEADER.lower()]
    assert headers["idempotency-key"] == headers[webhook_service.WEBHOOK_IDEMPOTENCY_HEADER.lower()]
    payload = item["json"]
    assert payload["schema_version"] == "1.0"
    assert payload["event"] == "incident"
    assert payload["data"]["verdict"] == "block"
    assert "text" in payload and "[EasyContur]" in payload["text"]

    # Rotating primary secret preserves old primary as secondary for dual verification.
    patched = await client.patch(
        f"/api/panel/webhooks/{hook_id}",
        headers=_auth(token),
        json={"secret": "new-primary-333"},
    )
    assert patched.status_code == 200, patched.text
    async with factory() as session:
        row = await session.get(Webhook, hook_id)
        assert row is not None
        from app.core.security import decrypt_secret

        assert decrypt_secret(row.secret_enc) == "new-primary-333"
        assert decrypt_secret(row.secret_secondary_enc) == "primary-secret-111"

    # Breaker opens after threshold and skips HTTP while rescheduling delivery.
    monkeypatch.setattr(get_settings(), "webhook_breaker_failure_threshold", 2)
    reset_circuit_breakers()
    async with factory() as session:
        delivery = (
            (
                await session.execute(
                    select(WebhookDelivery).where(WebhookDelivery.webhook_id == hook_id)
                )
            )
            .scalars()
            .first()
        )
        assert delivery is not None
        delivery.status = "pending"
        delivery.attempts = 0
        delivery.payload = {"verdict": "block", "chat_id": "-6100"}
        delivery.next_attempt_at = datetime.now(UTC)
        await session.commit()
        delivery_id = delivery.id

    fail_calls = 0

    def failing(request: httpx.Request) -> httpx.Response:
        nonlocal fail_calls
        fail_calls += 1
        return httpx.Response(503)

    now = datetime.now(UTC) + timedelta(seconds=5)
    for step in range(3):
        async with factory() as session, session.begin():
            await webhook_service.process_pending_deliveries(
                session, now=now, transport=httpx.MockTransport(failing)
            )
        async with factory() as session:
            row = await session.get(WebhookDelivery, delivery_id)
            assert row is not None
            if step < 2:
                now = row.next_attempt_at + timedelta(seconds=1)
    assert fail_calls == 2
    async with factory() as session:
        row = await session.get(WebhookDelivery, delivery_id)
        assert row is not None
        # After 2 failures the breaker is open; the next attempt skips the network.
        assert row.attempts == 2
        assert row.error == "circuit_open"

    reset_circuit_breakers()
    # Console requeue failed delivery restores archived payload.
    async with factory() as session:
        row = await session.get(WebhookDelivery, delivery_id)
        assert row is not None
        row.status = "failed"
        row.payload = {}
        row.payload_archive = {"verdict": "block", "chat_id": "-6100"}
        await session.commit()
    requeued = await client.post(
        f"/api/panel/webhooks/deliveries/{delivery_id}/requeue",
        headers=_auth(token),
    )
    assert requeued.status_code == 200, requeued.text
    assert requeued.json()["status"] == "pending"
    assert requeued.json()["attempts"] == 0
    async with factory() as session:
        row = await session.get(WebhookDelivery, delivery_id)
        assert row is not None
        assert row.payload and row.payload["verdict"] == "block"


async def test_siem_audit_export_json_and_cef(client: AsyncClient) -> None:
    token, _org_id = await _register(client, "siem@example.com", "SIEM Org")
    response = await client.post(
        "/api/panel/api-keys", headers=_auth(token), json={"name": "siem-key"}
    )
    assert response.status_code == 200
    exported_json = await client.get("/api/panel/audit/export?format=json", headers=_auth(token))
    assert exported_json.status_code == 200, exported_json.text
    payload = exported_json.json()
    assert payload["schema_version"] == "1.0"
    actions = {item["action"] for item in payload["items"]}
    assert "api_key.create" in actions
    cef = await client.get("/api/panel/audit/export?format=cef", headers=_auth(token))
    assert cef.status_code == 200
    lines = [line for line in cef.text.splitlines() if line.strip()]
    assert lines
    assert lines[0].startswith("CEF:0|EasyContur|Panel|1.0|")
    assert "cs1Label=details" in lines[0]
    bad = await client.get("/api/panel/audit/export?format=xml", headers=_auth(token))
    assert bad.status_code == 400


async def test_identity_links_cross_platform_gban_and_strikes(
    client: AsyncClient,
) -> None:
    token, org_id = await _register(client, "identity@example.com", "Identity Org")
    key = await _api_key(client, token)
    await _ensure_chat(client, org_id, "-6200", "telegram")
    await _ensure_chat(client, org_id, "-6300", "vk")
    link1 = await client.post(
        "/api/panel/identities",
        headers=_auth(token),
        json={"platform": "telegram", "platform_user_id": "111", "identity_key": "person-1"},
    )
    assert link1.status_code == 200, link1.text
    link2 = await client.post(
        "/api/panel/identities",
        headers=_auth(token),
        json={"platform": "vk", "platform_user_id": "222", "identity_key": "person-1"},
    )
    assert link2.status_code == 200, link2.text
    listed = await client.get("/api/panel/identities", headers=_auth(token))
    assert listed.status_code == 200
    assert listed.json()["groups"][0]["identity_key"] == "person-1"
    assert {item["platform_user_id"] for item in listed.json()["groups"][0]["identities"]} == {
        "111",
        "222",
    }
    gban = await client.post(
        "/internal/commands",
        headers=INTERNAL_HEADERS,
        json={
            "platform": "telegram",
            "chat": {"external_id": "-6200", "title": "TG chat"},
            "actor": {"id": "1", "username": "admin", "is_admin": True},
            "target": {"user_id": "111", "username": "tg111"},
            "command": "gban",
            "reason": "мошенник",
        },
    )
    assert gban.status_code == 200, gban.text
    cross = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json={
            "type": "message",
            "platform": "vk",
            "chat": {"external_id": "-6300", "title": "VK chat"},
            "user": {"id": "222", "username": "vk222"},
            "message": {"id": "vk-1", "text": "Привет всем"},
        },
    )
    assert cross.status_code == 200, cross.text
    data = cross.json()
    assert data["verdict"] == "block"
    assert data["trace"]["L0"]["global_ban"] is True
    assert any(action["type"] == "ban" for action in data["actions"])
    async with get_session_factory()() as session:
        entries = list(
            (
                await session.execute(
                    select(BlacklistEntry).where(
                        BlacklistEntry.org_id == org_id,
                        BlacklistEntry.value.in_({"111", "222"}),
                    )
                )
            )
            .scalars()
            .all()
        )
        assert {entry.value for entry in entries} >= {"111", "222"}
    warn = await client.post(
        "/internal/commands",
        headers=INTERNAL_HEADERS,
        json={
            "platform": "telegram",
            "chat": {"external_id": "-6200", "title": "TG chat"},
            "actor": {"id": "1", "username": "admin", "is_admin": True},
            "target": {"user_id": "111", "username": "tg111"},
            "command": "warn",
            "reason": "предупреждение",
        },
    )
    assert warn.status_code == 200, warn.text
    strikes = await client.get("/api/panel/identities/person-1/strikes", headers=_auth(token))
    assert strikes.status_code == 200, strikes.text
    assert strikes.json()["platform_user_ids"] == ["111", "222"]
    assert any(item["platform_user_id"] == "111" for item in strikes.json()["items"])
    unlinked = await client.delete(
        f"/api/panel/identities/{link2.json()['id']}", headers=_auth(token)
    )
    assert unlinked.status_code == 200


async def test_behavior_join_velocity_forward_blast_and_rule_fp(
    client: AsyncClient,
) -> None:
    token, org_id = await _register(client, "behavior@example.com", "Behavior Org")
    key = await _api_key(client, token)
    for ext in ("-6401", "-6402", "-6403"):
        await _ensure_chat(client, org_id, ext)
    join = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json={
            "type": "join",
            "platform": "telegram",
            "chat": {"external_id": "-6401", "title": "Join chat"},
            "user": {"id": "9001", "username": "newbie"},
        },
    )
    assert join.status_code == 200, join.text
    link = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json={
            "type": "message",
            "platform": "telegram",
            "chat": {"external_id": "-6401", "title": "Join chat"},
            "user": {"id": "9001", "username": "newbie"},
            "message": {
                "id": "quick-link",
                "text": "Вступай сюда https://example.com/join",
                "urls": ["https://example.com/join"],
            },
        },
    )
    assert link.status_code == 200, link.text
    link_data = link.json()
    assert link_data["trace"]["L0"]["behavior"]["join_to_first_link_seconds"] >= 0
    finding_ids = {
        item.get("rule_id")
        for item in link_data["trace"]["L1"]["findings"]
        if isinstance(item, dict)
    }
    assert "behavior.join_to_first_link" in finding_ids
    assert link_data["verdict"] in {"block", "quarantine", "review"}

    blast_responses = []
    for index, ext in enumerate(("-6401", "-6402", "-6403")):
        resp = await client.post(
            "/api/v1/ingest",
            headers={"X-API-Key": key},
            json={
                "type": "message",
                "platform": "telegram",
                "chat": {"external_id": ext, "title": f"Blast {ext}"},
                "user": {"id": f"88{index}", "username": f"fwd{index}"},
                "message": {
                    "id": f"blast-{index}",
                    "text": "Купите дешёвые подписчики в нашем канале",
                    "forwarded_from": "channel:spam_ads",
                },
            },
        )
        assert resp.status_code == 200, resp.text
        blast_responses.append(resp.json())
    third = blast_responses[2]
    assert third["trace"]["L0"]["behavior"]["forward_blast_chats"] >= 3
    blast_findings = {
        item.get("rule_id") for item in third["trace"]["L1"]["findings"] if isinstance(item, dict)
    }
    assert "behavior.multichat_forward_blast" in blast_findings
    incident_id = third["incident_id"]
    assert incident_id

    feedback = await client.post(
        f"/api/panel/incidents/{incident_id}/feedback",
        headers=_auth(token),
        json={"label": "false_positive", "reason": "ручная проверка"},
    )
    assert feedback.status_code == 200, feedback.text
    report = await client.get("/api/panel/stats/rule-fp", headers=_auth(token))
    assert report.status_code == 200, report.text
    data = report.json()
    assert data["false_positives_total"] >= 1
    blast_rule = next(
        (item for item in data["items"] if item["rule_id"] == "behavior.multichat_forward_blast"),
        None,
    )
    assert blast_rule is not None
    assert blast_rule["false_positives"] >= 1
    assert blast_rule["fp_rate"] > 0
    _ = org_id
