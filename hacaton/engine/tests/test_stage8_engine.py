"""Тесты Этапа 8: сетки чатов, gban, HMAC-вебхуки, SSRF, ретраи и витрина Space."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import socket as socket_module
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from pydantic_settings import SettingsConfigDict
from sqlalchemy import select

from app.config import Settings, get_settings
from app.core.security import decrypt_secret, verify_webhook_signature
from app.db import get_session_factory
from app.main import create_app
from app.models.entities import (
    ActionExecution,
    AuditLog,
    BlacklistEntry,
    Webhook,
    WebhookDelivery,
)
from app.services import webhook_service
from app.services.webhook_service import (
    ALLOWED_WEBHOOK_EVENTS,
    WebhookUrlError,
    process_pending_deliveries,
    validate_webhook_url,
)
from tests.conftest import INTERNAL_HEADERS, approve_test_org, provision_groups

TEST_PASSWORD = "test" + "-pass-" + "12345"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(
    client: AsyncClient, *, email: str = "owner8@example.com", org: str = "ООО Сетка"
) -> tuple[str, dict[str, Any]]:
    response = await client.post(
        "/api/panel/auth/register",
        json={"email": email, "password": TEST_PASSWORD, "name": org, "org_name": org},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    await approve_test_org(data["org"]["id"])
    return data["token"], data


async def _create_key(client: AsyncClient, token: str) -> str:
    response = await client.post("/api/panel/api-keys", headers=_auth(token), json={"name": "test"})
    assert response.status_code == 200, response.text
    return response.json()["api_key"]


def _event(
    text: str,
    *,
    mid: str = "1",
    chat_ext: str = "-8001",
    etype: str = "message",
    user_id: str = "u1",
    username: str = "user1",
    platform: str = "telegram",
) -> dict[str, Any]:
    return {
        "type": etype,
        "platform": platform,
        "chat": {"external_id": chat_ext, "title": "Чат этапа 8"},
        "user": {"id": user_id, "username": username},
        "message": {"id": mid, "text": text},
    }


async def _ingest_chat(
    client: AsyncClient, key: str, chat_ext: str, mid: str, text: str = "Доброе утро, друзья!"
) -> dict[str, Any]:
    response = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json=_event(text, mid=mid, chat_ext=chat_ext),
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _chat_map(client: AsyncClient, token: str) -> dict[str, int]:
    response = await client.get("/api/panel/chats", headers=_auth(token))
    assert response.status_code == 200, response.text
    return {item["external_id"]: int(item["id"]) for item in response.json()["items"]}


async def test_chat_grids_crud_mass_policy_and_isolation(client: AsyncClient) -> None:
    token, data = await _register(client)
    org_id = int(data["org"]["id"])
    key = await _create_key(client, token)
    await provision_groups(org_id, "-8101", "-8102")
    await _ingest_chat(client, key, "-8101", "g1")
    await _ingest_chat(client, key, "-8102", "g2")
    vk = await client.post(
        "/internal/chats/ensure",
        headers=INTERNAL_HEADERS,
        json={
            "org_id": org_id,
            "platform": "vk",
            "external_chat_id": "vk-8103",
            "title": "VK сообщество",
        },
    )
    assert vk.status_code == 200, vk.text
    vk_id = int(vk.json()["chat_id"])
    chats = await _chat_map(client, token)
    chat_ids = [chats["-8101"], chats["-8102"], vk_id]

    created = await client.post(
        "/api/panel/grids",
        headers=_auth(token),
        json={"name": "Сетка продаж", "description": "Telegram + VK", "chat_ids": chat_ids},
    )
    assert created.status_code == 200, created.text
    grid = created.json()
    grid_id = int(grid["id"])
    assert grid["name"] == "Сетка продаж"
    assert grid["description"] == "Telegram + VK"
    assert grid["chats_count"] == 3
    assert sorted(chat["platform"] for chat in grid["chats"]) == ["telegram", "telegram", "vk"]

    listed = await client.get("/api/panel/grids", headers=_auth(token))
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["items"]] == [grid_id]

    patched = await client.patch(
        f"/api/panel/chats/{chats['-8101']}",
        headers=_auth(token),
        json={"title": "Первый"},
    )
    assert patched.status_code == 200
    assert patched.json()["network_id"] == grid_id

    applied = await client.post(
        f"/api/panel/grids/{grid_id}/apply-policy",
        headers=_auth(token),
        json={
            "mode": "auto",
            "review_threshold": 35,
            "block_threshold": 60,
            "enabled_categories": ["PHISHING", "SPAM"],
            "custom_rules_text": "Не публикуйте рекламу без согласования",
        },
    )
    assert applied.status_code == 200, applied.text
    result = applied.json()
    assert result["applied"] == 3
    assert result["fields"] == [
        "block_threshold",
        "custom_rules_text",
        "enabled_categories",
        "mode",
        "review_threshold",
    ]
    assert len(result["execution_ids"]) == 3

    chat_detail = await client.get(f"/api/panel/chats/{chats['-8101']}", headers=_auth(token))
    assert chat_detail.status_code == 200
    detail = chat_detail.json()
    assert detail["mode"] == "auto"
    assert detail["settings"]["review_threshold"] == 35
    assert detail["settings"]["block_threshold"] == 60
    assert set(detail["settings"]["enabled_categories"]) == {"PHISHING", "SPAM"}
    assert "рекламу" in detail["settings"]["custom_rules_text"]

    invalid = await client.post(
        f"/api/panel/grids/{grid_id}/apply-policy",
        headers=_auth(token),
        json={"review_threshold": 80, "block_threshold": 50},
    )
    assert invalid.status_code == 400

    factory = get_session_factory()
    async with factory() as session:
        executions = list(
            (
                await session.execute(
                    select(ActionExecution).where(
                        ActionExecution.action_type == "grid_apply_policy"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(executions) == 3
        assert all(item.ok and item.result.get("applied") is True for item in executions)
        audits = list(
            (await session.execute(select(AuditLog).where(AuditLog.action == "grid.apply_policy")))
            .scalars()
            .all()
        )
        assert audits and audits[0].details.get("grid_id") == grid_id

    updated = await client.patch(
        f"/api/panel/grids/{grid_id}",
        headers=_auth(token),
        json={"name": "Сетка продаж 2", "chat_ids": [chats["-8101"], vk_id]},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["name"] == "Сетка продаж 2"
    assert updated.json()["chats_count"] == 2

    detached = await client.get(f"/api/panel/chats/{chats['-8102']}", headers=_auth(token))
    assert detached.json()["network_id"] is None

    deleted = await client.delete(f"/api/panel/grids/{grid_id}", headers=_auth(token))
    assert deleted.status_code == 200
    assert sorted(deleted.json()["detached_chat_ids"]) == sorted([chats["-8101"], vk_id])
    after = await client.get(f"/api/panel/chats/{chats['-8101']}", headers=_auth(token))
    assert after.json()["network_id"] is None

    other_token, _ = await _register(client, email="other8@example.com", org="Другая")
    other_list = await client.get("/api/panel/grids", headers=_auth(other_token))
    assert other_list.json()["items"] == []
    cross = await client.post(
        "/api/panel/grids",
        headers=_auth(other_token),
        json={"name": "Чужая", "chat_ids": [chats["-8101"]]},
    )
    assert cross.status_code == 400
    missing = await client.patch(
        f"/api/panel/grids/{grid_id}",
        headers=_auth(other_token),
        json={"name": "Захват"},
    )
    assert missing.status_code == 404

    demo = await client.post("/api/panel/auth/demo")
    assert demo.status_code == 200, demo.text
    demo_token = demo.json()["token"]
    demo_create = await client.post(
        "/api/panel/grids",
        headers=_auth(demo_token),
        json={"name": "Демо-сетка", "chat_ids": []},
    )
    assert demo_create.status_code == 403


async def test_grid_gban_scope_action_execution_and_command(client: AsyncClient) -> None:
    token, data = await _register(client, email="gban8@example.com")
    await provision_groups(data["org"]["id"], "-8201", "-8202", "-8203")
    key = await _create_key(client, token)
    await _ingest_chat(client, key, "-8201", "b1")
    await _ingest_chat(client, key, "-8202", "b2")
    await _ingest_chat(client, key, "-8203", "b3")
    chats = await _chat_map(client, token)
    created = await client.post(
        "/api/panel/grids",
        headers=_auth(token),
        json={"name": "Сетка банов", "chat_ids": [chats["-8201"], chats["-8202"]]},
    )
    assert created.status_code == 200, created.text
    grid_id = int(created.json()["id"])

    gban = await client.post(
        f"/api/panel/grids/{grid_id}/gban",
        headers=_auth(token),
        json={"user_id": "777", "username": "troll", "reason": "Спам и фишинг"},
    )
    assert gban.status_code == 200, gban.text
    gban_data = gban.json()
    assert gban_data["executions"] == 2
    assert len(gban_data["execution_ids"]) == 2
    assert gban_data["user_id"] == "777"

    factory = get_session_factory()
    async with factory() as session:
        entries = list(
            (
                await session.execute(
                    select(BlacklistEntry).where(
                        BlacklistEntry.kind == "user",
                        BlacklistEntry.value == "777",
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(entries) == 1
        assert entries[0].scope == "network"
        assert entries[0].network_id == grid_id
        executions = list(
            (
                await session.execute(
                    select(ActionExecution).where(ActionExecution.action_type == "ban")
                )
            )
            .scalars()
            .all()
        )
        pending = [item for item in executions if item.result.get("pending") is True]
        assert {item.chat_id for item in pending} == {chats["-8201"], chats["-8202"]}
        audit_rows = list(
            (await session.execute(select(AuditLog).where(AuditLog.action == "grid.gban")))
            .scalars()
            .all()
        )
        assert audit_rows and audit_rows[0].details.get("grid_id") == grid_id

    blocked = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json=_event("Привет, как дела?", mid="ban-msg-1", chat_ext="-8201", user_id="777"),
    )
    assert blocked.status_code == 200, blocked.text
    blocked_data = blocked.json()
    assert blocked_data["verdict"] == "block"
    assert blocked_data["trace"]["L0"]["global_ban"] is True
    assert blocked_data["trace"]["L0"]["scope"] == "network"
    assert any(action["type"] == "ban" for action in blocked_data["actions"])

    outside = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json=_event("Привет, как дела?", mid="ban-msg-2", chat_ext="-8203", user_id="777"),
    )
    assert outside.status_code == 200, outside.text
    assert outside.json()["verdict"] == "allow"

    command = await client.post(
        "/internal/commands",
        headers=INTERNAL_HEADERS,
        json={
            "platform": "telegram",
            "chat": {"external_id": "-8201", "title": "Чат 1"},
            "actor": {"id": "1", "username": "admin", "is_admin": True},
            "command": "gban",
            "target": {"user_id": "888"},
            "reason": "Рейд",
        },
    )
    assert command.status_code == 200, command.text
    command_data = command.json()
    assert command_data["ok"] is True
    actions = command_data["actions"]
    assert actions and actions[0]["type"] == "ban"
    targets = actions[0]["params"]["target_chat_ids"]
    assert "-8202" in targets
    assert "-8203" not in targets
    async with factory() as session:
        entry = (
            await session.execute(
                select(BlacklistEntry).where(
                    BlacklistEntry.kind == "user",
                    BlacklistEntry.value == "888",
                )
            )
        ).scalar_one()
        assert entry.scope == "network"
        assert entry.network_id == grid_id

    gunban = await client.post(
        f"/api/panel/grids/{grid_id}/gunban",
        headers=_auth(token),
        json={"user_id": "777"},
    )
    assert gunban.status_code == 200, gunban.text
    assert gunban.json()["removed_entries"] == 1
    allowed_again = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json=_event("Привет, как дела?", mid="ban-msg-3", chat_ext="-8201", user_id="777"),
    )
    assert allowed_again.json()["verdict"] == "allow"


def test_webhook_url_ssrf_protection_and_allowed_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    assert validate_webhook_url("https://93.184.216.34/hook", resolve_dns=False) == (
        "https://93.184.216.34/hook"
    )
    unsafe_urls = [
        "http://127.0.0.1/hook",
        "https://localhost/hook",
        "http://10.0.0.5/hook",
        "http://172.16.0.10/hook",
        "http://192.168.1.10/hook",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]/hook",
        "http://metadata.google.internal/hook",
        "http://intranet/hook",
        "https://user:pass@93.184.216.34/hook",
        "https://93.184.216.34:8443/hook",
        "ftp://93.184.216.34/hook",
    ]
    for url in unsafe_urls:
        with pytest.raises(WebhookUrlError):
            validate_webhook_url(url, resolve_dns=False)

    allowed = frozenset({"hooks.example.com", "*.trusted.example"})
    assert validate_webhook_url(
        "https://hooks.example.com/event", resolve_dns=False, allowed_hosts=allowed
    )
    assert validate_webhook_url(
        "https://api.trusted.example/event", resolve_dns=False, allowed_hosts=allowed
    )
    with pytest.raises(WebhookUrlError):
        validate_webhook_url(
            "https://evil.example.org/event", resolve_dns=False, allowed_hosts=allowed
        )

    fake_info = [(2, 1, 6, "", ("127.0.0.1", 443))]
    monkeypatch.setattr(
        "app.pipeline.links.socket",
        SimpleNamespace(
            getaddrinfo=lambda *args, **kwargs: fake_info,
            SOCK_STREAM=socket_module.SOCK_STREAM,
        ),
    )
    with pytest.raises(WebhookUrlError):
        validate_webhook_url("https://rebind.example.com/hook", resolve_dns=True)


async def test_webhooks_api_hmac_ssrf_events_and_write_only_secret(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    token, data = await _register(client, email="hook8@example.com", org="ООО Вебхуки")
    key = await _create_key(client, token)
    await provision_groups(data["org"]["id"], "-8301")
    await _ingest_chat(client, key, "-8301", "w1")
    chats = await _chat_map(client, token)
    setup_chat = await client.patch(
        f"/api/panel/chats/{chats['-8301']}",
        headers=_auth(token),
        json={
            "mode": "auto",
            "settings": {"face_control": {"medium_threshold": 100, "high_threshold": 100}},
        },
    )
    assert setup_chat.status_code == 200, setup_chat.text
    secret = "super-secret-hmac-value-123"

    for bad_url in (
        "http://127.0.0.1/hook",
        "http://169.254.169.254/latest/meta-data",
        "http://192.168.1.1/hook",
        "http://localhost/hook",
    ):
        rejected = await client.post(
            "/api/panel/webhooks",
            headers=_auth(token),
            json={"url": bad_url, "secret": secret, "events": ["incident"]},
        )
        assert rejected.status_code == 400, rejected.text

    created = await client.post(
        "/api/panel/webhooks",
        headers=_auth(token),
        json={
            "name": "Основной",
            "url": "https://93.184.216.34/hook",
            "secret": secret,
            "events": ["incident", "antiraid", "join_request"],
        },
    )
    assert created.status_code == 200, created.text
    hook = created.json()
    hook_id = int(hook["id"])
    assert "secret" not in hook
    assert secret not in created.text
    assert hook["secret_configured"] is True
    assert hook["secret_masked"] == "••••••••"
    assert hook["events"] == ["incident", "antiraid", "join_request"]

    listed = await client.get("/api/panel/webhooks", headers=_auth(token))
    assert listed.status_code == 200
    assert secret not in listed.text
    assert listed.json()["items"][0]["secret_configured"] is True

    factory = get_session_factory()
    async with factory() as session:
        row = await session.get(Webhook, hook_id)
        assert row is not None
        assert row.secret_enc and row.secret_enc != secret
        assert decrypt_secret(row.secret_enc) == secret

    grid = await client.post(
        "/api/panel/grids",
        headers=_auth(token),
        json={"name": "Сетка вебхуков", "chat_ids": [chats["-8301"]]},
    )
    assert grid.status_code == 200, grid.text
    grid_id = int(grid.json()["id"])
    grid_hook = await client.post(
        "/api/panel/webhooks",
        headers=_auth(token),
        json={
            "name": "Сетка",
            "url": "https://93.184.216.35/grid-hook",
            "secret": "grid-secret-value-456",
            "events": ["incident"],
            "network_id": grid_id,
        },
    )
    assert grid_hook.status_code == 200, grid_hook.text
    grid_hook_id = int(grid_hook.json()["id"])
    assert grid_hook.json()["network_id"] == grid_id
    assert grid_hook.json()["network_name"] == "Сетка вебхуков"

    incident = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json=_event(
            "Срочно! Ваш аккаунт Госуслуг заблокирован, подтвердите данные на gosuslugi-pay.ru",
            mid="inc8",
            chat_ext="-8301",
        ),
    )
    assert incident.status_code == 200, incident.text

    join_request = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json={
            "type": "chat_join_request",
            "platform": "telegram",
            "chat": {"external_id": "-8301", "title": "Чат этапа 8"},
            "user": {"id": "newbie1", "username": "newbie"},
        },
    )
    assert join_request.status_code == 200, join_request.text
    assert join_request.json()["verdict"] in {"allow", "review", "block"}

    raid = await client.post(
        "/internal/commands",
        headers=INTERNAL_HEADERS,
        json={
            "platform": "telegram",
            "chat": {"external_id": "-8301", "title": "Чат этапа 8"},
            "actor": {"id": "1", "username": "admin", "is_admin": True},
            "command": "raid",
        },
    )
    assert raid.status_code == 200, raid.text

    async with factory() as session:
        deliveries = list(
            (await session.execute(select(WebhookDelivery).order_by(WebhookDelivery.id)))
            .scalars()
            .all()
        )
        events_by_hook: dict[int, set[str]] = {}
        for item in deliveries:
            if item.webhook_id == hook_id:
                events_by_hook.setdefault(hook_id, set()).add(item.event)
            if item.webhook_id == grid_hook_id:
                events_by_hook.setdefault(grid_hook_id, set()).add(item.event)
        assert {"incident", "join_request", "antiraid"} <= events_by_hook.get(hook_id, set())
        assert "join_request" not in events_by_hook.get(grid_hook_id, set())
        assert "antiraid" not in events_by_hook.get(grid_hook_id, set())
        assert all(item.target_host in {"93.184.216.34", "93.184.216.35"} for item in deliveries)
        assert all(item.payload for item in deliveries if item.status == "pending")

    deliveries_api = await client.get(
        f"/api/panel/webhooks/{hook_id}/deliveries", headers=_auth(token)
    )
    assert deliveries_api.status_code == 200
    items = deliveries_api.json()["items"]
    assert items and all("payload" not in item for item in items)
    assert {item["event"] for item in items} >= {"incident", "join_request", "antiraid"}

    patched = await client.patch(
        f"/api/panel/webhooks/{hook_id}",
        headers=_auth(token),
        json={"secret": "rotated-secret-value-789", "enabled": False},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["enabled"] is False
    assert patched.json()["secret_configured"] is True
    assert "rotated-secret-value-789" not in patched.text
    async with factory() as session:
        row = await session.get(Webhook, hook_id)
        assert row is not None
        assert decrypt_secret(row.secret_enc) == "rotated-secret-value-789"

    allowed_settings = SimpleNamespace(allowed_webhook_host_set=frozenset({"allowed.example"}))
    monkeypatch.setattr(webhook_service, "get_settings", lambda: allowed_settings)
    monkeypatch.setattr(
        "app.pipeline.links.socket",
        SimpleNamespace(
            getaddrinfo=lambda *args, **kwargs: [(2, 1, 6, "", ("93.184.216.34", 443))],
            SOCK_STREAM=socket_module.SOCK_STREAM,
        ),
    )
    allowed_hook = await client.post(
        "/api/panel/webhooks",
        headers=_auth(token),
        json={
            "url": "https://hooks.allowed.example/event",
            "secret": "allowed-secret-123",
            "events": ["incident"],
        },
    )
    assert allowed_hook.status_code == 200, allowed_hook.text
    denied_hook = await client.post(
        "/api/panel/webhooks",
        headers=_auth(token),
        json={
            "url": "https://hooks.denied.example/event",
            "secret": "denied-secret-123",
            "events": ["incident"],
        },
    )
    assert denied_hook.status_code == 400, denied_hook.text
    assert {"incident", "antiraid", "join_request"} == ALLOWED_WEBHOOK_EVENTS


async def test_webhook_delivery_hmac_retry_and_failure_log(client: AsyncClient) -> None:
    token, data = await _register(client, email="deliver8@example.com", org="ООО Доставка")
    await provision_groups(data["org"]["id"], "-8401")
    key = await _create_key(client, token)
    await _ingest_chat(client, key, "-8401", "w1")
    chats = await _chat_map(client, token)
    setup_chat = await client.patch(
        f"/api/panel/chats/{chats['-8401']}",
        headers=_auth(token),
        json={"mode": "auto"},
    )
    assert setup_chat.status_code == 200, setup_chat.text
    secret = "delivery-hmac-secret-123"
    created = await client.post(
        "/api/panel/webhooks",
        headers=_auth(token),
        json={
            "name": "Доставка",
            "url": "https://93.184.216.34/deliver",
            "secret": secret,
            "events": ["incident"],
        },
    )
    assert created.status_code == 200, created.text
    hook_id = int(created.json()["id"])

    incident = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json=_event(
            "Срочно! Ваш аккаунт Госуслуг заблокирован, подтвердите данные на gosuslugi-pay.ru",
            mid="inc-deliver",
            chat_ext="-8401",
        ),
    )
    assert incident.status_code == 200, incident.text

    calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.content
        timestamp = request.headers[webhook_service.WEBHOOK_TIMESTAMP_HEADER]
        signature = request.headers[webhook_service.WEBHOOK_SIGNATURE_HEADER]
        expected = hmac.new(
            secret.encode(),
            f"{timestamp}.".encode() + body,
            hashlib.sha256,
        ).hexdigest()
        assert signature == f"sha256={expected}"
        assert verify_webhook_signature(secret, timestamp, body, signature, tolerance_seconds=3600)
        payload = json.loads(body.decode("utf-8"))
        calls.append(
            {
                "body": payload,
                "event": request.headers[webhook_service.WEBHOOK_EVENT_HEADER],
                "delivery": request.headers[webhook_service.WEBHOOK_DELIVERY_HEADER],
            }
        )
        attempt_number = len(calls)
        if attempt_number == 1:
            return httpx.Response(500, text="temporary")
        return httpx.Response(204)

    transport = httpx.MockTransport(handler)
    factory = get_session_factory()
    moment = datetime.now(UTC) + timedelta(seconds=1)
    async with factory() as session:
        async with session.begin():
            first = await process_pending_deliveries(session, now=moment, transport=transport)
        assert first == {"processed": 1, "delivered": 0, "failed": 0}
    async with factory() as session:
        delivery = (
            await session.execute(
                select(WebhookDelivery).where(WebhookDelivery.webhook_id == hook_id)
            )
        ).scalar_one()
        assert delivery.status == "pending"
        assert delivery.attempts == 1
        assert delivery.http_status == 500
        assert delivery.error == "http_500"
        assert delivery.next_attempt_at > moment
        assert delivery.payload
        next_at = delivery.next_attempt_at

    async with factory() as session:
        async with session.begin():
            early = await process_pending_deliveries(
                session, now=moment + timedelta(seconds=1), transport=transport
            )
        assert early == {"processed": 0, "delivered": 0, "failed": 0}

    async with factory() as session:
        async with session.begin():
            second = await process_pending_deliveries(
                session, now=next_at + timedelta(seconds=1), transport=transport
            )
        assert second == {"processed": 1, "delivered": 1, "failed": 0}
    async with factory() as session:
        delivery = (
            await session.execute(
                select(WebhookDelivery).where(WebhookDelivery.webhook_id == hook_id)
            )
        ).scalar_one()
        assert delivery.status == "delivered"
        assert delivery.attempts == 2
        assert delivery.http_status == 204
        assert delivery.error == ""
        assert delivery.payload == {}
        assert delivery.delivered_at is not None
    assert len(calls) == 2
    assert calls[0]["event"] == "incident"
    assert calls[0]["body"]["event"] == "incident"
    assert calls[0]["body"]["data"]["verdict"] == "block"
    assert calls[0]["delivery"] == calls[1]["delivery"]

    log = await client.get(f"/api/panel/webhooks/{hook_id}/deliveries", headers=_auth(token))
    assert log.status_code == 200
    log_item = log.json()["items"][0]
    assert log_item["status"] == "delivered"
    assert log_item["attempts"] == 2
    assert log_item["http_status"] == 204
    assert log_item["event"] == "incident"
    assert log_item["target_host"] == "93.184.216.34"

    second_incident = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": key},
        json=_event(
            "Срочно! Ваш аккаунт Госуслуг заблокирован, подтвердите данные на gosuslugi-pay.ru",
            mid="inc-deliver-2",
            chat_ext="-8401",
        ),
    )
    assert second_incident.status_code == 200

    failing_calls = 0

    def always_fail(request: httpx.Request) -> httpx.Response:
        nonlocal failing_calls
        failing_calls += 1
        return httpx.Response(503, text="down")

    fail_transport = httpx.MockTransport(always_fail)
    now = datetime.now(UTC) + timedelta(seconds=2)
    for _step in range(3):
        async with factory() as session, session.begin():
            await process_pending_deliveries(session, now=now, transport=fail_transport)
        async with factory() as session:
            row = (
                (
                    await session.execute(
                        select(WebhookDelivery)
                        .where(
                            WebhookDelivery.webhook_id == hook_id,
                            WebhookDelivery.status != "delivered",
                        )
                        .order_by(WebhookDelivery.id.desc())
                    )
                )
                .scalars()
                .first()
            )
            assert row is not None
            now = row.next_attempt_at + timedelta(seconds=1)
    assert failing_calls == 3
    async with factory() as session:
        failed_row = (
            await session.execute(
                select(WebhookDelivery).where(
                    WebhookDelivery.webhook_id == hook_id,
                    WebhookDelivery.status == "failed",
                )
            )
        ).scalar_one()
        assert failed_row.attempts == 3
        assert failed_row.max_attempts == 3
        assert failed_row.http_status == 503
        assert failed_row.error == "http_503"
        assert failed_row.payload == {}

    log2 = await client.get(
        f"/api/panel/webhooks/{hook_id}/deliveries?limit=10", headers=_auth(token)
    )
    statuses = {item["status"] for item in log2.json()["items"]}
    assert statuses == {"delivered", "failed"}


def test_space_cors_settings_and_static_bundle_config() -> None:
    class _NoDotenvSettings(Settings):
        model_config = SettingsConfigDict(env_file=None)

    settings = _NoDotenvSettings(
        public_base_url="https://easycontur.cloud-ip.cc/",
        cors_origins="http://localhost:5173",
        space_allowed_origins="https://showcase.space.example,https://*.space.example",
    )
    assert "https://easycontur.cloud-ip.cc" in settings.cors_origin_list
    assert "https://showcase.space.example" in settings.cors_origin_list
    assert "https://*.space.example" not in settings.cors_origin_list
    regex = settings.cors_origin_regex
    assert regex
    assert re.match(regex, "https://demo.space.example")
    assert not re.match(regex, "https://demo.evil.example")

    web_root = Path(__file__).resolve().parents[2] / "web"
    package = json.loads((web_root / "package.json").read_text(encoding="utf-8"))
    assert "build:space" in package["scripts"]
    vite_config = (web_root / "vite.config.ts").read_text(encoding="utf-8")
    assert "VITE_API_BASE_URL" in vite_config
    assert "https://easycontur.cloud-ip.cc" in vite_config
    assert "dist-space" in vite_config
    api_ts = (web_root / "src" / "api.ts").read_text(encoding="utf-8")
    assert "VITE_API_BASE_URL" in api_ts


async def test_space_cors_preflight_through_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://easycontur.cloud-ip.cc/")
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:5173")
    monkeypatch.setenv(
        "SPACE_ALLOWED_ORIGINS",
        "https://showcase.space.example,https://*.space.example,https://*.sea-ailab.ru,http://localhost:*",
    )
    get_settings.cache_clear()
    try:
        application = create_app()
        transport = ASGITransport(app=application)
        async with AsyncClient(transport=transport, base_url="http://test") as http_client:
            for origin in (
                "https://easycontur.cloud-ip.cc",
                "https://showcase.space.example",
                "https://demo.space.example",
                "https://demo.sea-ailab.ru",
                "http://localhost:4173",
            ):
                response = await http_client.options(
                    "/api/public/config",
                    headers={
                        "Origin": origin,
                        "Access-Control-Request-Method": "GET",
                        "Access-Control-Request-Headers": "authorization,content-type,x-csrf-token",
                    },
                )
                assert response.status_code == 200, (origin, response.text)
                assert response.headers.get("access-control-allow-origin") == origin
            evil = await http_client.options(
                "/api/public/config",
                headers={
                    "Origin": "https://evil.example",
                    "Access-Control-Request-Method": "GET",
                },
            )
            assert evil.headers.get("access-control-allow-origin") != "https://evil.example"
    finally:
        get_settings.cache_clear()
