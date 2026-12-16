"""Тесты Этапа 7: VK Callback API, поддержка, суперадминка, BYOK-аналитика."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from httpx import AsyncClient
from sqlalchemy import select

from app.cache.base import MemoryCache
from app.db import get_session_factory
from app.models.entities import (
    ActionExecution,
    AnalyticsMetric,
    AudienceEvent,
    Chat,
    Incident,
    JoinRequest,
    Ticket,
    User,
)
from app.services import analytics_service
from app.services.analytics_service import (
    fetch_tgstat_analytics,
    fetch_vk_analytics,
    is_allowed_analytics_url,
    prepare_external_params,
)
from app.services.analytics_service import http_get_json as real_http_get_json
from app.services.vk_adapter import vk_payload_to_event
from tests.conftest import INTERNAL_HEADERS, approve_test_org, provision_groups

ENGINE_ROOT = Path(__file__).resolve().parents[1]
HACATON_ROOT = ENGINE_ROOT.parent


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(
    client: AsyncClient, *, email: str | None = None, org_name: str = "Stage7 Org"
) -> tuple[str, dict[str, Any]]:
    response = await client.post(
        "/api/panel/auth/register",
        json={
            "email": email or f"stage7-{secrets.token_hex(4)}@example.com",
            "password": "stage7-pass-12345",
            "name": "Stage7",
            "org_name": org_name,
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()
    await approve_test_org(data["org"]["id"])
    return data["token"], data


async def _api_key(client: AsyncClient, token: str) -> str:
    response = await client.post("/api/panel/api-keys", headers=_auth(token), json={"name": "k"})
    assert response.status_code == 200, response.text
    return response.json()["api_key"]


async def _configure_vk(
    client: AsyncClient,
    token: str,
    *,
    group_id: str = "555111",
    group_token: str = "vk-community-secret-token",
    callback_secret: str = "callback-secret-value",
    confirmation_code: str = "confirm-code-xyz",
) -> dict[str, Any]:
    response = await client.put(
        "/api/panel/integrations",
        headers=_auth(token),
        json={
            "vk_group_id": group_id,
            "vk_group_title": "VK Тестовое сообщество",
            "vk_group_token": group_token,
            "vk_callback_secret": callback_secret,
            "vk_confirmation_code": confirmation_code,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


async def test_vk_callback_secret_signature_and_unified_pipeline(client: AsyncClient) -> None:
    token, data = await _register(client, org_name="VK Org")
    org_id = int(data["org"]["id"])
    configured = await _configure_vk(client, token, group_id="555111")
    assert configured["vk"]["connected_chat_id"]
    assert configured["vk"]["token_configured"] is True
    assert configured["vk"]["callback_secret_configured"] is True
    assert configured["vk"]["confirmation_code_configured"] is True
    assert configured["vk"]["callback_url"].endswith("/api/v1/vk/callback")
    assert "vk-community-secret-token" not in json.dumps(configured)
    assert "callback-secret-value" not in json.dumps(configured)
    assert "confirm-code-xyz" not in json.dumps(configured)

    integrations = await client.get("/api/panel/integrations", headers=_auth(token))
    assert integrations.status_code == 200
    assert integrations.json()["vk"]["token_configured"] is True
    assert "vk-community-secret-token" not in integrations.text
    assert "callback-secret-value" not in integrations.text
    assert "confirm-code-xyz" not in integrations.text

    chats = await client.get("/api/panel/chats", headers=_auth(token))
    vk_chats = [item for item in chats.json()["items"] if item["platform"] == "vk"]
    assert any(item["external_id"] == "555111" for item in vk_chats)

    wrong = await client.post(
        "/api/v1/vk/callback",
        json={"type": "confirmation", "group_id": 555111, "secret": "wrong"},
    )
    assert wrong.status_code == 403

    confirmation = await client.post(
        "/api/v1/vk/callback",
        json={"type": "confirmation", "group_id": 555111, "secret": "callback-secret-value"},
    )
    assert confirmation.status_code == 200
    assert confirmation.text == "confirm-code-xyz"

    unknown_group = await client.post(
        "/api/v1/vk/callback",
        json={"type": "confirmation", "group_id": 999999, "secret": "callback-secret-value"},
    )
    assert unknown_group.status_code == 403

    message_payload = {
        "type": "message_new",
        "group_id": 555111,
        "event_id": "e1",
        "v": "5.199",
        "secret": "callback-secret-value",
        "object": {
            "message": {
                "id": 1,
                "conversation_message_id": 10,
                "peer_id": 2000000001,
                "from_id": 777,
                "text": "Срочно переходите на gosuslugi-pay.ru и назовите код из СМС",
                "attachments": [],
            }
        },
    }
    message_response = await client.post("/api/v1/vk/callback", json=message_payload)
    assert message_response.status_code == 200, message_response.text
    assert message_response.text == "ok"

    async with get_session_factory()() as session:
        incident = (
            (
                await session.execute(
                    select(Incident).where(
                        Incident.org_id == org_id,
                        Incident.external_chat_id == "2000000001",
                    )
                )
            )
            .scalars()
            .first()
        )
        assert incident is not None
        assert incident.platform == "vk"
        assert incident.verdict in {"block", "review", "quarantine"}
        chat = (
            await session.execute(
                select(Chat).where(Chat.platform == "vk", Chat.external_id == "2000000001")
            )
        ).scalar_one()
        assert chat.org_id == org_id
        executions = list(
            (
                await session.execute(
                    select(ActionExecution).where(
                        ActionExecution.org_id == org_id,
                        ActionExecution.platform == "vk",
                        ActionExecution.external_chat_id == "2000000001",
                    )
                )
            )
            .scalars()
            .all()
        )
        assert executions
        assert all(row.result.get("pending") is True for row in executions)
        assert any(row.incident_id == incident.id for row in executions)

    raw_edit = json.dumps(
        {
            "type": "message_edit",
            "group_id": 555111,
            "v": "5.199",
            "object": {
                "message": {
                    "id": 2,
                    "conversation_message_id": 11,
                    "peer_id": 2000000001,
                    "from_id": 777,
                    "text": "Доброе утро, друзья!",
                    "attachments": [],
                }
            },
        },
        ensure_ascii=False,
    ).encode("utf-8")
    signature = hmac.new(b"callback-secret-value", raw_edit, hashlib.sha256).hexdigest()
    signed = await client.post(
        "/api/v1/vk/callback",
        content=raw_edit,
        headers={
            "Content-Type": "application/json",
            "X-VK-Signature": f"sha256={signature}",
        },
    )
    assert signed.status_code == 200, signed.text
    bad_signature = await client.post(
        "/api/v1/vk/callback",
        content=raw_edit,
        headers={
            "Content-Type": "application/json",
            "X-VK-Signature": "sha256=" + "0" * 64,
        },
    )
    assert bad_signature.status_code == 403

    delete_response = await client.post(
        "/api/v1/vk/callback",
        json={
            "type": "message_delete",
            "group_id": 555111,
            "secret": "callback-secret-value",
            "object": {"peer_id": 2000000001, "message_ids": [11], "from_id": 777},
        },
    )
    assert delete_response.status_code == 200
    assert delete_response.text == "ok"

    join_response = await client.post(
        "/api/v1/vk/callback",
        json={
            "type": "group_join",
            "group_id": 555111,
            "secret": "callback-secret-value",
            "object": {"user_id": 9001, "join_type": "join"},
        },
    )
    assert join_response.status_code == 200
    leave_response = await client.post(
        "/api/v1/vk/callback",
        json={
            "type": "group_leave",
            "group_id": 555111,
            "secret": "callback-secret-value",
            "object": {"user_id": 9001},
        },
    )
    assert leave_response.status_code == 200
    request_response = await client.post(
        "/api/v1/vk/callback",
        json={
            "type": "group_candidate_join",
            "group_id": 555111,
            "secret": "callback-secret-value",
            "object": {"user_id": 9002},
        },
    )
    assert request_response.status_code == 200

    async with get_session_factory()() as session:
        audience = list(
            (await session.execute(select(AudienceEvent).where(AudienceEvent.org_id == org_id)))
            .scalars()
            .all()
        )
        assert any(row.event_type == "join" and row.platform_user_id == "9001" for row in audience)
        assert any(
            row.event_type == "leave" and row.platform_user_id == "9001" and row.status == "left"
            for row in audience
        )
        requests = list(
            (await session.execute(select(JoinRequest).where(JoinRequest.org_id == org_id)))
            .scalars()
            .all()
        )
        assert any(row.platform == "vk" and row.platform_user_id == "9002" for row in requests)

    parsed = vk_payload_to_event(
        {
            "type": "message_new",
            "group_id": 555111,
            "object": {
                "message": {
                    "id": 5,
                    "peer_id": 2000000001,
                    "from_id": 777,
                    "text": "ссылка https://bit.ly/abc",
                    "attachments": [{"type": "link", "link": {"url": "https://bit.ly/abc"}}],
                }
            },
        }
    )
    assert parsed is not None
    assert parsed.platform == "vk"
    assert parsed.message is not None and parsed.message.urls == ["https://bit.ly/abc"]


async def test_support_tickets_statuses_superadmin_and_secrets(
    client: AsyncClient, admin_telegram_id: int
) -> None:
    token_a, data_a = await _register(client, email="sa-a@example.com", org_name="Support A")
    token_b, data_b = await _register(client, email="sa-b@example.com", org_name="Support B")
    org_b_id = int(data_b["org"]["id"])
    key_a = await _api_key(client, token_a)
    await provision_groups(data_a["org"]["id"], "-7001", title="Чат поддержки")
    await _configure_vk(
        client,
        token_b,
        group_id="777222",
        group_token="vk-secret-org-b",
        callback_secret="cb-secret-org-b",
        confirmation_code="confirm-b",
    )
    await client.put(
        "/api/panel/analytics/config",
        headers=_auth(token_b),
        json={"tgstat_api_key": "tgstat-secret-org-b", "tgstat_channel": "@orgb"},
    )

    ingest = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key_a},
        json={
            "type": "message",
            "platform": "telegram",
            "chat": {"external_id": "-7001", "title": "Чат поддержки"},
            "user": {"id": "99", "username": "victim"},
            "message": {"id": "m1", "text": "Переходи на gosuslugi-pay.ru"},
        },
    )
    assert ingest.status_code == 200, ingest.text
    incident_id = int(ingest.json()["incident_id"])

    raw_token = "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef"
    ticket_response = await client.post(
        "/internal/support/ticket",
        headers=INTERNAL_HEADERS,
        json={
            "telegram_id": 1234,
            "username": "victim",
            "text": f"Почему бан? #{incident_id} секрет {raw_token}",
        },
    )
    assert ticket_response.status_code == 200, ticket_response.text
    ticket_id = int(ticket_response.json()["ticket_id"])
    assert ticket_response.json()["status"] == "open"

    async with get_session_factory()() as session:
        stored = await session.get(Ticket, ticket_id)
        assert stored is not None
        assert raw_token not in stored.text
        assert "[REDACTED]" in stored.text

    empty_ticket = await client.post(
        "/internal/support/ticket",
        headers=INTERNAL_HEADERS,
        json={"telegram_id": 1234, "text": "   "},
    )
    assert empty_ticket.status_code == 400

    other_ticket = await client.post(
        "/internal/support/ticket",
        headers=INTERNAL_HEADERS,
        json={"telegram_id": 5555, "text": "Чужое обращение"},
    )
    assert other_ticket.status_code == 200
    other_ticket_id = int(other_ticket.json()["ticket_id"])

    own_list = await client.post(
        "/internal/support/tickets",
        headers=INTERNAL_HEADERS,
        json={"telegram_id": 1234},
    )
    own_ids = [item["id"] for item in own_list.json()["tickets"]]
    assert ticket_id in own_ids
    assert other_ticket_id not in own_ids

    closed_foreign = await client.post(
        "/internal/support/ticket-status",
        headers=INTERNAL_HEADERS,
        json={"telegram_id": 9999, "ticket_id": ticket_id, "status": "closed"},
    )
    assert closed_foreign.status_code == 404
    closed_own = await client.post(
        "/internal/support/ticket-status",
        headers=INTERNAL_HEADERS,
        json={"telegram_id": 1234, "ticket_id": ticket_id, "status": "closed"},
    )
    assert closed_own.status_code == 200
    assert closed_own.json()["status"] == "closed"
    reopen_own = await client.post(
        "/internal/support/ticket-status",
        headers=INTERNAL_HEADERS,
        json={"telegram_id": 1234, "ticket_id": ticket_id, "status": "open"},
    )
    assert reopen_own.status_code == 200

    appeal_ok = await client.post(
        "/internal/support/appeal",
        headers=INTERNAL_HEADERS,
        json={
            "telegram_id": 99,
            "username": "victim",
            "incident_id": incident_id,
            "text": "Я не фишер",
        },
    )
    assert appeal_ok.status_code == 200
    appeal_id = int(appeal_ok.json()["ticket_id"])
    repeat = await client.post(
        "/internal/support/appeal",
        headers=INTERNAL_HEADERS,
        json={"telegram_id": 99, "incident_id": incident_id},
    )
    assert repeat.json() == appeal_ok.json()
    appeal_other = await client.post(
        "/internal/support/appeal",
        headers=INTERNAL_HEADERS,
        json={"telegram_id": 777777, "incident_id": incident_id, "text": "не моё"},
    )
    assert appeal_other.status_code == 404

    reply = await client.post(
        f"/api/panel/tickets/{ticket_id}/reply",
        headers=_auth(token_a),
        json={"answer": "Ваше сообщение похоже на фишинг."},
    )
    assert reply.status_code == 200
    assert reply.json()["status"] == "resolved"
    status_patch = await client.patch(
        f"/api/panel/tickets/{ticket_id}",
        headers=_auth(token_a),
        json={"status": "in_progress"},
    )
    assert status_patch.status_code == 200
    assert status_patch.json()["status"] == "in_progress"

    pending_all = await client.post(
        "/internal/support/pending-all", headers=INTERNAL_HEADERS, params={"limit": 20}
    )
    assert pending_all.status_code == 200
    pending_items = pending_all.json()["items"]
    assert any(
        item["ticket_id"] == ticket_id and item["telegram_id"] == 1234 for item in pending_items
    )

    forbidden_endpoints = [
        client.get("/api/panel/superadmin/overview", headers=_auth(token_a)),
        client.get("/api/panel/superadmin/tickets", headers=_auth(token_a)),
        client.post(
            f"/api/panel/superadmin/tickets/{ticket_id}/reply",
            headers=_auth(token_a),
            json={"answer": "чужой ответ"},
        ),
        client.patch(
            f"/api/panel/superadmin/tickets/{ticket_id}/status",
            headers=_auth(token_a),
            json={"status": "closed"},
        ),
    ]
    for call in forbidden_endpoints:
        response = await call
        assert response.status_code == 403, response.text

    async with get_session_factory()() as session:
        user = await session.get(User, int(data_a["user"]["id"]))
        assert user is not None
        user.telegram_id = admin_telegram_id
        await session.commit()

    overview = await client.get("/api/panel/superadmin/overview", headers=_auth(token_a))
    assert overview.status_code == 200, overview.text
    overview_data = overview.json()
    assert overview_data["organizations"]["total"] >= 2
    assert "restrictions" in overview_data["demo"]
    assert overview_data["chats"]["total"] >= 1
    assert overview_data["tickets"]["total"] >= 2
    assert overview_data["platform_llm"]["configured"] in {True, False}

    tickets_all = await client.get("/api/panel/superadmin/tickets", headers=_auth(token_a))
    assert tickets_all.status_code == 200
    assert any(item["id"] == appeal_id for item in tickets_all.json()["items"])
    filtered = await client.get(
        "/api/panel/superadmin/tickets",
        headers=_auth(token_a),
        params={"status": "resolved"},
    )
    assert filtered.status_code == 200

    super_reply = await client.post(
        f"/api/panel/superadmin/tickets/{appeal_id}/reply",
        headers=_auth(token_a),
        json={"answer": "Апелляция рассмотрена, санкция снята.", "status": "closed"},
    )
    assert super_reply.status_code == 200, super_reply.text
    assert super_reply.json()["ticket"]["status"] == "closed"
    super_status = await client.patch(
        f"/api/panel/superadmin/tickets/{appeal_id}/status",
        headers=_auth(token_a),
        json={"status": "in_progress"},
    )
    assert super_status.status_code == 200
    assert super_status.json()["status"] == "in_progress"

    orgs_response = await client.get("/api/panel/superadmin/organizations", headers=_auth(token_a))
    assert orgs_response.status_code == 200
    orgs_text = orgs_response.text
    assert "vk-secret-org-b" not in orgs_text
    assert "cb-secret-org-b" not in orgs_text
    assert "tgstat-secret-org-b" not in orgs_text
    org_b = next(item for item in orgs_response.json()["items"] if item["id"] == org_b_id)
    assert org_b["vk_connected"] is True
    assert org_b["tgstat_key_configured"] is True

    demo = await client.post("/api/panel/auth/demo")
    assert demo.status_code == 200
    demo_token = demo.json()["token"]
    overview_demo = (
        await client.get("/api/panel/superadmin/overview", headers=_auth(token_a))
    ).json()
    assert overview_demo["demo"]["count"] >= 1
    assert overview_demo["organizations"]["demo"] >= 1
    assert (
        await client.put(
            "/api/panel/analytics/config",
            headers=_auth(demo_token),
            json={"tgstat_api_key": "should-fail"},
        )
    ).status_code == 403
    assert (
        await client.post(
            "/api/panel/analytics/import?format=csv",
            headers=_auth(demo_token),
            content=b"day,views\n2026-01-01,10\n",
        )
    ).status_code in {400, 403}


def test_analytics_allowlist_and_pii_masking() -> None:
    assert is_allowed_analytics_url("https://api.tgstat.ru/channels/stat")
    assert is_allowed_analytics_url("https://api.vk.com/method/stats.get")
    assert not is_allowed_analytics_url("http://api.tgstat.ru/channels/stat")
    assert not is_allowed_analytics_url("https://api.tgstat.ru.evil.com/channels/stat")
    assert not is_allowed_analytics_url("https://evil.example/channels/stat")
    assert not is_allowed_analytics_url("https://user:pass@api.tgstat.ru/channels/stat")
    assert not is_allowed_analytics_url("https://api.tgstat.ru:8443/channels/stat")

    params = prepare_external_params(
        {
            "channelId": "user@example.com +7 999 123-45-67",
            "token": "secret-token",
        }
    )
    assert params["token"] == "secret-token"
    assert "user@example.com" not in str(params["channelId"])
    assert "999" not in str(params["channelId"]) or "[PHONE]" in str(params["channelId"])


@pytest.mark.asyncio
async def test_analytics_cache_errors_fallback_import_export(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    calls: list[str] = []

    async def fake_get_json(
        url: str,
        params: dict[str, Any],
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> dict[str, Any]:
        calls.append(url)
        today = datetime.now(UTC).strftime("%Y-%m-%d")
        if url.endswith("/channels/stat"):
            return {
                "status": "ok",
                "data": {
                    "status": "ok",
                    "response": [
                        {
                            "date": today,
                            "views": 1500,
                            "subscribers": 410,
                            "reach": 1200,
                        }
                    ],
                },
            }
        if url.endswith("/channels/mentions"):
            return {"status": "ok", "data": {"response": {"total": 3, "items": []}}}
        return {"status": "ok", "data": {"response": []}}

    monkeypatch.setattr(analytics_service, "http_get_json", fake_get_json)

    token, data = await _register(client, org_name="Analytics Org")
    org_id = int(data["org"]["id"])
    key = await _api_key(client, token)
    await provision_groups(org_id, "-7201", title="Аналитика")
    ingest = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json={
            "type": "message",
            "platform": "telegram",
            "chat": {"external_id": "-7201", "title": "Аналитика"},
            "user": {"id": "1", "username": "u1"},
            "message": {"id": "m1", "text": "Доброе утро"},
        },
    )
    assert ingest.status_code == 200
    async with get_session_factory()() as session:
        chat = (await session.execute(select(Chat).where(Chat.external_id == "-7201"))).scalar_one()
        now = datetime.now(UTC)
        for index in range(4):
            session.add(
                AudienceEvent(
                    org_id=org_id,
                    chat_id=chat.id,
                    platform="telegram",
                    external_chat_id="-7201",
                    platform_user_id=f"10{index}",
                    event_type="join",
                    status="joined",
                    joined_at=now,
                    expires_at=now.replace(year=now.year + 1),
                    created_at=now,
                )
            )
        session.add(
            Incident(
                org_id=org_id,
                chat_id=chat.id,
                platform="telegram",
                external_chat_id="-7201",
                message_id="raid-1",
                platform_user_id="999",
                verdict="block",
                action_taken="restrict_chat",
                category="SPAM",
                categories=["SPAM"],
                score=92,
                findings=[],
                trace={},
                actions=[],
                source="raid",
                status="auto",
                expires_at=now.replace(year=now.year + 1),
                created_at=now,
            )
        )
        await session.commit()

    config_put = await client.put(
        "/api/panel/analytics/config",
        headers=_auth(token),
        json={
            "tgstat_api_key": "tgstat-secret-value-123",
            "tgstat_channel": "@demo_channel",
        },
    )
    assert config_put.status_code == 200, config_put.text
    config_text = config_put.text
    assert "tgstat-secret-value-123" not in config_text
    assert config_put.json()["tgstat"]["key_configured"] is True
    assert config_put.json()["tgstat"]["key_masked"] == "••••••••"
    config_get = await client.get("/api/panel/analytics/config", headers=_auth(token))
    assert "tgstat-secret-value-123" not in config_get.text

    first = await client.get(
        "/api/panel/analytics/overview", headers=_auth(token), params={"days": 7}
    )
    assert first.status_code == 200, first.text
    first_data = first.json()
    assert first_data["sources"]["tgstat"]["status"] == "ok"
    assert first_data["sources"]["tgstat"]["cached"] is False
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    today_row = next(row for row in first_data["rows"] if row["day"] == today)
    assert today_row["views"] == 1500
    assert today_row["subscribers"] == 410
    assert today_row["mentions"] == 3
    assert today_row["joins"] >= 4
    assert today_row["raids"] >= 1
    assert today in first_data["join_spikes"]
    assert today in first_data["correlation"]["correlated_days"]
    calls_after_first = len(calls)
    assert calls_after_first >= 2

    second = await client.get(
        "/api/panel/analytics/overview", headers=_auth(token), params={"days": 7}
    )
    assert second.status_code == 200
    assert second.json()["sources"]["tgstat"]["cached"] is True
    assert len(calls) == calls_after_first

    async def rate_limited(
        url: str,
        params: dict[str, Any],
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> dict[str, Any]:
        return {"status": "rate_limited"}

    monkeypatch.setattr(analytics_service, "http_get_json", rate_limited)
    limited_cache = MemoryCache()
    limited = await fetch_tgstat_analytics(
        limited_cache,
        org_id=org_id,
        api_key="secret",
        channel="@other_channel",
    )
    assert limited["status"] == "rate_limited"
    assert limited["fallback"] == "manual"

    token_b, data_b = await _register(client, email="fallback@example.com", org_name="Manual A")
    overview_fallback = await client.get(
        "/api/panel/analytics/overview", headers=_auth(token_b), params={"days": 7}
    )
    assert overview_fallback.status_code == 200
    assert overview_fallback.json()["sources"]["tgstat"]["status"] == "not_configured"
    assert overview_fallback.json()["sources"]["fallback"] == "manual_csv"

    csv_body = f"day,views,reach,subscribers,mentions\n{today},900,800,300,2\n"
    imported = await client.post(
        "/api/panel/analytics/import",
        headers=_auth(token_b),
        params={"format": "csv"},
        content=csv_body.encode("utf-8"),
    )
    assert imported.status_code == 200, imported.text
    assert imported.json()["imported"] == 1
    json_body = json.dumps([{"day": today, "views": 950, "subscribers": 305}])
    imported_json = await client.post(
        "/api/panel/analytics/import",
        headers=_auth(token_b),
        params={"format": "json"},
        content=json_body.encode("utf-8"),
    )
    assert imported_json.status_code == 200, imported_json.text
    bad_import = await client.post(
        "/api/panel/analytics/import",
        headers=_auth(token_b),
        params={"format": "csv"},
        content=b"wrong,header\n1,2\n",
    )
    assert bad_import.status_code == 400

    overview_manual = await client.get(
        "/api/panel/analytics/overview", headers=_auth(token_b), params={"days": 7}
    )
    assert overview_manual.status_code == 200
    manual_today = next(row for row in overview_manual.json()["rows"] if row["day"] == today)
    assert manual_today["views"] == 950
    assert manual_today["subscribers"] == 305
    assert manual_today["source"] == "manual"
    assert overview_manual.json()["sources"]["manual"]["rows"] == 1

    export_csv = await client.get(
        "/api/panel/analytics/export",
        headers=_auth(token_b),
        params={"format": "csv", "kind": "analytics", "days": 7},
    )
    assert export_csv.status_code == 200
    assert "day,messages,incidents" in export_csv.text
    assert "950" in export_csv.text
    export_json = await client.get(
        "/api/panel/analytics/export",
        headers=_auth(token_b),
        params={"format": "json", "kind": "events", "days": 7},
    )
    assert export_json.status_code == 200
    assert "items" in export_json.json()

    async with get_session_factory()() as session:
        stored = list(
            (
                await session.execute(
                    select(AnalyticsMetric).where(
                        AnalyticsMetric.org_id == int(data_b["org"]["id"])
                    )
                )
            )
            .scalars()
            .all()
        )
        assert stored

    # VK Stats: кеш, метрики и обработка лимита VK API.
    async def vk_get_json(
        url: str,
        params: dict[str, Any],
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> dict[str, Any]:
        if url.endswith("/stats.get"):
            return {
                "status": "ok",
                "data": {
                    "response": [
                        {
                            "date": today,
                            "views": 400,
                            "visitors": 150,
                            "reach": 380,
                        }
                    ]
                },
            }
        if url.endswith("/groups.getById"):
            return {
                "status": "ok",
                "data": {"response": [{"id": 555111, "members_count": 3210}]},
            }
        return {"status": "ok", "data": {}}

    monkeypatch.setattr(analytics_service, "http_get_json", vk_get_json)
    vk_cache = MemoryCache()
    vk_result = await fetch_vk_analytics(
        vk_cache, org_id=org_id, group_id="555111", token="vk-token-secret"
    )
    assert vk_result["status"] == "ok"
    assert vk_result["members"] == 3210
    assert vk_result["items"][0]["metrics"]["views"] == 400
    vk_cached = await fetch_vk_analytics(
        vk_cache, org_id=org_id, group_id="555111", token="vk-token-secret"
    )
    assert vk_cached["cached"] is True

    async def vk_rate_limit(
        url: str,
        params: dict[str, Any],
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> dict[str, Any]:
        return {"status": "ok", "data": {"error": {"error_code": 6, "error_msg": "Too many"}}}

    monkeypatch.setattr(analytics_service, "http_get_json", vk_rate_limit)
    vk_limited = await fetch_vk_analytics(
        MemoryCache(), org_id=org_id, group_id="555112", token="vk-token-secret"
    )
    assert vk_limited["status"] == "rate_limited"

    async def redirect_transport_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "https://evil.example/"})

    redirect_result = await real_http_get_json(
        "https://api.tgstat.ru/channels/stat",
        {"token": "x", "channelId": "@x"},
        transport=httpx.MockTransport(redirect_transport_handler),
    )
    assert redirect_result["status"] == "redirect_blocked"


def test_stage7_deploy_config_has_support_bot_and_vk_adapter() -> None:
    compose = yaml.safe_load((HACATON_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    services = compose["services"]
    assert "telegram_support" in services
    support = services["telegram_support"]
    assert support["restart"] == "unless-stopped"
    assert support["command"][-1] == "bots.telegram_support.main"
    assert support["depends_on"]["engine"]["condition"] == "service_healthy"
    assert "vk_adapter" in services
    assert services["vk_adapter"]["command"][-1] == "bots.vk.main"
    env_example = (HACATON_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "TELEGRAM_SUPPORT_BOT_TOKEN=" in env_example
    assert "TELEGRAM_SUPPORT_BOT_USERNAME=EasyConturHelp_bot" in env_example
