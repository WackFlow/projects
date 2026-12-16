"""Тесты API: health, check, регистрация, ингест событий, панель, команды, суперадмин."""

from __future__ import annotations

from typing import Any

from httpx import AsyncClient

from tests.conftest import INTERNAL_HEADERS, approve_test_org, complete_onboarding, provision_groups


def _test_password() -> str:
    return "test" + "-pass-" + "12345"


async def _register(client: AsyncClient, *, approved: bool = True) -> tuple[str, dict[str, Any]]:
    response = await client.post(
        "/api/panel/auth/register",
        json={
            "email": "owner@example.com",
            "password": _test_password(),
            "name": "Владелец",
            "org_name": "ООО Тест",
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()
    if approved:
        await approve_test_org(data["org"]["id"])
    return data["token"], data


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_health_and_public_check(client: AsyncClient) -> None:
    health = await client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    phishing = await client.post(
        "/api/v1/check",
        json={
            "text": "Срочно! Ваш аккаунт Госуслуг заблокирован, подтвердите данные на gosuslugi-pay.ru"
        },
    )
    assert phishing.status_code == 200
    phish_data = phishing.json()
    assert phish_data["verdict"] == "block"
    assert phish_data["category"] == "PHISHING"
    assert any(f["rule_id"] == "link_brand_lookalike" for f in phish_data["findings"])
    assert phish_data["llm_used"] is False
    assert phish_data["tokens_saved"] > 0
    assert "L1" in phish_data["layers"]

    clean = await client.post(
        "/api/v1/check", json={"text": "Привет! Как прошёл экзамен по матану?"}
    )
    assert clean.status_code == 200
    assert clean.json()["verdict"] == "allow"
    assert clean.json()["findings"] == []

    warning = await client.post(
        "/api/v1/check",
        json={
            "text": "Осторожно: мошенники пишут с просьбой сообщить код из СМС, никому не отправляйте код"
        },
    )
    assert warning.status_code == 200
    assert warning.json()["verdict"] == "allow"


async def test_panel_register_login_and_me(client: AsyncClient) -> None:
    token, data = await _register(client, approved=False)
    assert data["org"]["status"] == "pending"
    me = await client.get("/api/panel/me", headers=_auth(token))
    assert me.status_code == 200
    assert me.json()["role"] == "owner"
    assert me.json()["user"]["email"] == "owner@example.com"

    login = await client.post(
        "/api/panel/auth/login",
        json={"email": "owner@example.com", "password": _test_password()},
    )
    assert login.status_code == 200
    assert login.json()["token"]

    bad = await client.post(
        "/api/panel/auth/login", json={"email": "owner@example.com", "password": "wrongpassword"}
    )
    assert bad.status_code == 401


async def test_api_key_ingest_incident_and_stats(client: AsyncClient) -> None:
    token, data = await _register(client)
    await provision_groups(data["org"]["id"], "-1001", title="Тестовый чат")
    created = await client.post("/api/panel/api-keys", headers=_auth(token), json={"name": "Сайт"})
    assert created.status_code == 200
    api_key = created.json()["api_key"]

    event = {
        "type": "message",
        "platform": "telegram",
        "chat": {"external_id": "-1001", "title": "Тестовый чат"},
        "user": {"id": "42", "username": "spammer", "name": "Спамер"},
        "message": {"id": "100", "text": "Служба безопасности банка: сообщите код из СМС"},
    }
    ingest = await client.post("/api/v1/ingest", json=event, headers={"X-API-Key": api_key})
    assert ingest.status_code == 200, ingest.text
    data = ingest.json()
    assert data["verdict"] in {"review", "quarantine"}
    assert data["actions"]
    assert data["incident_id"]

    chats = await client.get("/api/panel/chats", headers=_auth(token))
    assert chats.status_code == 200
    assert len(chats.json()["items"]) == 1
    chat = chats.json()["items"][0]
    assert chat["mode"] == "review"

    incidents = await client.get("/api/panel/incidents", headers=_auth(token))
    assert incidents.status_code == 200
    assert incidents.json()["total"] == 1
    incident = incidents.json()["items"][0]
    assert incident["category"] == "PHISHING"
    assert incident["trace"]["L1"]["score"] >= 70

    approve = await client.patch(
        f"/api/panel/incidents/{incident['id']}",
        headers=_auth(token),
        json={"status": "approved", "action": "warn"},
    )
    assert approve.status_code == 200
    assert approve.json()["action_taken"] == "warn"

    stats = await client.get("/api/panel/stats", headers=_auth(token))
    assert stats.status_code == 200
    assert stats.json()["messages_total"] >= 1
    assert stats.json()["incidents_total"] >= 1
    assert stats.json()["tokens_saved"] > 0


async def test_chat_settings_and_stop_words_and_modes(client: AsyncClient) -> None:
    token, data = await _register(client)
    await provision_groups(data["org"]["id"], "-1002", title="Чат 2")
    created = await client.post("/api/panel/api-keys", headers=_auth(token), json={"name": "k"})
    api_key = created.json()["api_key"]
    event = {
        "type": "message",
        "platform": "telegram",
        "chat": {"external_id": "-1002", "title": "Чат 2"},
        "user": {"id": "1", "username": "u1"},
        "message": {"id": "1", "text": "нормальное сообщение про футбол"},
    }
    first = await client.post("/api/v1/ingest", json=event, headers={"X-API-Key": api_key})
    assert first.status_code == 200
    chats = await client.get("/api/panel/chats", headers=_auth(token))
    chat_id = chats.json()["items"][0]["id"]

    patch = await client.patch(
        f"/api/panel/chats/{chat_id}",
        headers=_auth(token),
        json={
            "mode": "auto",
            "settings": {
                "review_threshold": 35,
                "block_threshold": 65,
                "stop_words": ["футбол"],
                "custom_rules_text": "Не обсуждать футбол",
            },
        },
    )
    assert patch.status_code == 200, patch.text
    assert patch.json()["mode"] == "auto"
    assert patch.json()["settings"]["stop_words"] == ["футбол"]

    second = await client.post(
        "/api/v1/ingest",
        json={**event, "message": {"id": "2", "text": "кто смотрел вчерашний футбол?"}},
        headers={"X-API-Key": api_key},
    )
    assert second.status_code == 200
    assert second.json()["verdict"] == "block"
    assert second.json()["category"] == "RULES"
    assert any(a["type"] in {"warn", "mute", "ban", "kick"} for a in second.json()["actions"])

    # Режим off отключает модерацию
    off = await client.patch(
        f"/api/panel/chats/{chat_id}", headers=_auth(token), json={"mode": "off"}
    )
    assert off.status_code == 200
    third = await client.post(
        "/api/v1/ingest",
        json={**event, "message": {"id": "3", "text": "футбол футбол"}},
        headers={"X-API-Key": api_key},
    )
    assert third.json()["verdict"] == "allow"


async def test_llm_settings_encryption_and_webhook(client: AsyncClient) -> None:
    token, _ = await _register(client)
    put = await client.put(
        "/api/panel/llm",
        headers=_auth(token),
        json={
            "provider": "nanogpt",
            "model": "deepseek/test",
            "api_key": "test" + "-llm-" + "placeholder",
        },
    )
    assert put.status_code == 200
    effective = put.json()["effective"]
    assert effective["api_key_configured"] is True
    assert "secret-key" not in str(effective)
    assert effective["model"] == "deepseek/test"

    webhook_secret = "test-webhook-secret-value"
    webhook = await client.post(
        "/api/panel/webhooks",
        headers=_auth(token),
        json={
            "url": "https://93.184.216.34/hook",
            "secret": webhook_secret,
            "events": ["incident"],
        },
    )
    assert webhook.status_code == 200, webhook.text
    assert "secret" not in webhook.json()
    assert webhook.json()["secret_configured"] is True
    assert webhook_secret not in webhook.text
    hooks = await client.get("/api/panel/webhooks", headers=_auth(token))
    assert len(hooks.json()["items"]) == 1
    assert webhook_secret not in hooks.text
    hook_id = hooks.json()["items"][0]["id"]
    deleted = await client.delete(f"/api/panel/webhooks/{hook_id}", headers=_auth(token))
    assert deleted.status_code == 200

    privacy = await client.get("/api/panel/privacy", headers=_auth(token))
    assert privacy.status_code == 200
    assert privacy.json()["items"]


async def test_config_bot_link_and_moderator_commands(client: AsyncClient) -> None:
    start = await client.post(
        "/internal/config/start",
        headers=INTERNAL_HEADERS,
        json={"telegram_id": 777, "username": "owner", "name": "Владелец"},
    )
    assert start.status_code == 200, start.text
    start_data = start.json()
    assert start_data["org"] is None
    created = await client.post(
        "/internal/config/organizations/create",
        headers=INTERNAL_HEADERS,
        json={"telegram_id": 777, "name": "Тестовая организация"},
    )
    assert created.status_code == 200
    org_id = created.json()["org"]["id"]
    await approve_test_org(org_id)
    assert "/login?token=" in start_data["panel_link"]

    magic_token = start_data["panel_link"].split("token=", 1)[1]
    magic = await client.post("/api/panel/auth/magic", json={"token": magic_token})
    assert magic.status_code == 200
    panel_token = magic.json()["token"]
    assert (await client.get("/api/panel/me", headers=_auth(panel_token))).status_code == 200

    link_code = await client.post(
        "/internal/config/chat-link-code", headers=INTERNAL_HEADERS, json={"telegram_id": 777}
    )
    assert link_code.status_code == 200
    code = link_code.json()["code"]
    linked = await client.post(
        "/internal/link-chat",
        headers=INTERNAL_HEADERS,
        json={
            "code": code,
            "external_chat_id": "-100999",
            "title": "Клуб",
            "actor_telegram_id": 42,
        },
    )
    assert linked.status_code == 200, linked.text
    assert linked.json()["org_id"] == org_id

    base = {
        "platform": "telegram",
        "chat": {"external_id": "-100999", "title": "Клуб"},
        "actor": {"id": "777", "username": "owner", "is_admin": True},
    }
    warn = await client.post(
        "/internal/commands",
        headers=INTERNAL_HEADERS,
        json={**base, "command": "warn", "target": {"user_id": "501"}, "reason": "флуд"},
    )
    assert warn.status_code == 200, warn.text
    assert warn.json()["ok"] is True
    assert any(a["type"] == "warn" for a in warn.json()["actions"])

    mute = await client.post(
        "/internal/commands",
        headers=INTERNAL_HEADERS,
        json={**base, "command": "мут", "args": ["2", "дня"], "target": {"user_id": "501"}},
    )
    assert mute.status_code == 200
    assert mute.json()["actions"][0]["type"] == "mute"
    assert mute.json()["actions"][0]["duration_minutes"] == 2880

    pban = await client.post(
        "/internal/commands",
        headers=INTERNAL_HEADERS,
        json={**base, "command": "pban", "target": {"user_id": "501", "message_id": "77"}},
    )
    assert pban.status_code == 200
    types = [a["type"] for a in pban.json()["actions"]]
    assert "ban" in types and "delete_message" in types
    ban_action = next(a for a in pban.json()["actions"] if a["type"] == "ban")
    assert ban_action["delete_last_minutes"] == 2880

    no_target = await client.post(
        "/internal/commands", headers=INTERNAL_HEADERS, json={**base, "command": "ban"}
    )
    assert no_target.json()["ok"] is False

    non_admin = await client.post(
        "/internal/commands",
        headers=INTERNAL_HEADERS,
        json={
            **base,
            "actor": {"id": "10", "username": "user"},
            "command": "ban",
            "target": {"user_id": "501"},
        },
    )
    assert non_admin.json()["ok"] is False

    stop = await client.post(
        "/internal/commands",
        headers=INTERNAL_HEADERS,
        json={**base, "command": "filter_stop_word", "args": ["add", "политика"]},
    )
    assert stop.status_code == 200 and stop.json()["ok"] is True
    stop_list = await client.post(
        "/internal/commands",
        headers=INTERNAL_HEADERS,
        json={**base, "command": "filter_stop_word", "args": ["list"]},
    )
    assert "политика" in stop_list.json()["text"]

    mode = await client.post(
        "/internal/commands",
        headers=INTERNAL_HEADERS,
        json={**base, "command": "mode", "args": ["auto"]},
    )
    assert "auto" in mode.json()["text"]

    kickall = await client.post(
        "/internal/commands", headers=INTERNAL_HEADERS, json={**base, "command": "kickall"}
    )
    assert any(a["type"] == "restrict_chat" for a in kickall.json()["actions"])
    join = await client.post(
        "/internal/events",
        headers=INTERNAL_HEADERS,
        json={
            "type": "join",
            "platform": "telegram",
            "chat": {"external_id": "-100999"},
            "user": {"id": "888", "username": "newbie"},
        },
    )
    assert join.status_code == 200
    assert any(a["type"] == "ban" for a in join.json()["actions"])
    kickoff = await client.post(
        "/internal/commands", headers=INTERNAL_HEADERS, json={**base, "command": "kickalloff"}
    )
    assert kickoff.json()["ok"] is True

    checks = await client.post(
        "/internal/commands",
        headers=INTERNAL_HEADERS,
        json={**base, "command": "check", "meta": {"text": "переходи на gosuslugi-pay.ru"}},
    )
    assert "block" in checks.json()["text"]


async def test_support_tickets_and_panel_reply(client: AsyncClient) -> None:
    token, data = await _register(client)
    await provision_groups(data["org"]["id"], "-1003", title="Чат 3")
    created = await client.post("/api/panel/api-keys", headers=_auth(token), json={"name": "k"})
    api_key = created.json()["api_key"]
    event = {
        "type": "message",
        "platform": "telegram",
        "chat": {"external_id": "-1003", "title": "Чат 3"},
        "user": {"id": "99", "username": "victim"},
        "message": {"id": "1", "text": "Ваш банк заблокирован, назовите код из СМС"},
    }
    ingest = await client.post("/api/v1/ingest", json=event, headers={"X-API-Key": api_key})
    incident_id = ingest.json()["incident_id"]
    assert incident_id

    ticket = await client.post(
        "/internal/support/ticket",
        headers=INTERNAL_HEADERS,
        json={"telegram_id": 1234, "username": "victim", "text": f"Почему бан? #{incident_id}"},
    )
    assert ticket.status_code == 200
    ticket_id = ticket.json()["ticket_id"]

    ticket_list = await client.get("/api/panel/tickets", headers=_auth(token))
    assert any(t["id"] == ticket_id for t in ticket_list.json()["items"])

    reply = await client.post(
        f"/api/panel/tickets/{ticket_id}/reply",
        headers=_auth(token),
        json={"answer": "Ваше сообщение было похоже на фишинг, приносим извинения."},
    )
    assert reply.status_code == 200

    pending = await client.post(
        "/internal/support/pending", headers=INTERNAL_HEADERS, json={"telegram_id": 1234}
    )
    assert pending.json()["tickets"][0]["answer"].startswith("Ваше сообщение")
    delivered = await client.post(
        "/internal/support/delivered",
        headers=INTERNAL_HEADERS,
        json={"telegram_id": 1234, "ticket_ids": [ticket_id]},
    )
    assert delivered.json()["ok"] is True
    pending2 = await client.post(
        "/internal/support/pending", headers=INTERNAL_HEADERS, json={"telegram_id": 1234}
    )
    assert pending2.json()["tickets"] == []

    appeal = await client.post(
        "/internal/support/appeal",
        headers=INTERNAL_HEADERS,
        json={
            "telegram_id": 99,
            "username": "victim",
            "incident_id": incident_id,
            "text": "Я не фишер",
        },
    )
    assert appeal.status_code == 200
    assert appeal.json()["incident_id"] == incident_id


async def test_superadmin_approval_and_blacklist(
    client: AsyncClient, admin_telegram_id: int
) -> None:
    token, _ = await _register(client)
    # Сделать первого пользователя суперадмином
    from sqlalchemy import select

    from app.db import get_session_factory
    from app.models.entities import User

    async with get_session_factory()() as session:
        user = (await session.execute(select(User))).scalars().first()
        assert user is not None
        user.telegram_id = admin_telegram_id
        await session.commit()

    settings = await client.put(
        "/api/panel/superadmin/settings",
        headers=_auth(token),
        json={"approval_required": True, "brand_name": "ChatShield"},
    )
    assert settings.status_code == 200

    reg2 = await client.post(
        "/api/panel/auth/register",
        json={
            "email": "second@example.com",
            "password": _test_password(),
            "name": "Второй",
            "org_name": "Новая орг",
        },
    )
    assert reg2.status_code == 200
    assert reg2.json()["org"]["status"] == "pending"
    await complete_onboarding(reg2.json()["user"]["id"])

    requests = await client.get("/api/panel/superadmin/requests", headers=_auth(token))
    assert requests.status_code == 200
    pending = requests.json()["items"]
    assert len(pending) == 1
    org_id = pending[0]["id"]
    decision = await client.post(
        f"/api/panel/superadmin/organizations/{org_id}/decision",
        headers=_auth(token),
        json={"decision": "approve"},
    )
    assert decision.status_code == 200
    assert decision.json()["status"] == "approved"

    blacklist = await client.post(
        "/api/panel/superadmin/blacklist",
        headers=_auth(token),
        json={"kind": "domain", "value": "evil-example.com", "reason": "фишинг"},
    )
    assert blacklist.status_code == 200
    check = await client.post("/api/v1/check", json={"text": "заходи на evil-example.com"})
    assert check.json()["verdict"] in {"review", "block"}

    forbidden = await client.get(
        "/api/panel/superadmin/settings",
        headers=_auth(reg2.json()["token"]),
    )
    assert forbidden.status_code == 403
