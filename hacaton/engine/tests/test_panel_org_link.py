"""Тесты переключателя организаций и подключения Telegram-чата из консоли."""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.core.security import hash_token
from app.db import get_session_factory
from app.models.entities import ApiKey, Chat, ChatRank, ChatSettings, Membership, Organization, User
from app.services.auth_service import issue_token
from tests.conftest import INTERNAL_HEADERS, approve_test_org, complete_onboarding


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client: AsyncClient) -> str:
    response = await client.post(
        "/api/panel/auth/register",
        json={
            "email": "console@example.com",
            "password": "console-pass-12345",
            "name": "Консоль",
            "org_name": "Первая организация",
        },
    )
    assert response.status_code == 200, response.text
    await approve_test_org(response.json()["org"]["id"])
    return str(response.json()["token"])


async def test_panel_organizations_switch_and_link_code_status(client: AsyncClient) -> None:
    token = await _register(client)
    me = await client.get("/api/panel/me", headers=_auth(token))
    assert me.status_code == 200
    user_id = me.json()["user"]["id"]
    first_org_id = me.json()["org"]["id"]

    async with get_session_factory()() as session:
        user = await session.get(User, user_id)
        assert user is not None
        second = Organization(
            name="Вторая организация",
            slug="second-console-org",
            status="approved",
            owner_user_id=user.id,
        )
        session.add(second)
        await session.flush()
        session.add(Membership(org_id=second.id, user_id=user.id, role="owner"))
        await session.commit()
        second_org_id = second.id

    listed = await client.get("/api/panel/organizations", headers=_auth(token))
    assert listed.status_code == 200
    data = listed.json()
    assert data["active_org_id"] == first_org_id
    assert {item["id"] for item in data["organizations"]} == {first_org_id, second_org_id}

    selected = await client.post(
        "/api/panel/organizations/select",
        headers=_auth(token),
        json={"org_id": second_org_id},
    )
    assert selected.status_code == 200, selected.text
    assert selected.json()["active_org_id"] == second_org_id
    assert {item["id"]: item["is_active"] for item in selected.json()["organizations"]} == {
        first_org_id: False,
        second_org_id: True,
    }
    me_after = await client.get("/api/panel/me", headers=_auth(token))
    assert me_after.json()["org"]["id"] == second_org_id

    foreign = await client.post(
        "/api/panel/organizations/select",
        headers=_auth(token),
        json={"org_id": 999999},
    )
    assert foreign.status_code == 404

    code_response = await client.post("/api/panel/telegram/link-code", headers=_auth(token))
    assert code_response.status_code == 200, code_response.text
    code_data = code_response.json()
    code = code_data["code"]
    assert code_data["command_hint"] == f"/link {code}"
    assert code_data["expires_in"] == 900
    assert code_data["deep_link"].startswith("https://t.me/")
    assert code not in code_data["deep_link"]

    pending = await client.post(
        "/api/panel/telegram/link-status",
        headers=_auth(token),
        json={"code": code.lower()},
    )
    assert pending.status_code == 200
    assert pending.json() == {"used": False, "expired": False, "conflict": False, "chats_count": 0}

    linked = await client.post(
        "/internal/link-chat",
        headers=INTERNAL_HEADERS,
        json={
            "code": code,
            "external_chat_id": "-100999888",
            "title": "Подключённый чат",
            "actor_telegram_id": 555001,
        },
    )
    assert linked.status_code == 200, linked.text

    used = await client.post(
        "/api/panel/telegram/link-status",
        headers=_auth(token),
        json={"code": code},
    )
    assert used.status_code == 200
    assert used.json()["used"] is True
    assert used.json()["chats_count"] == 1

    chats = await client.get("/api/panel/chats", headers=_auth(token))
    assert any(chat["external_id"] == "-100999888" for chat in chats.json()["items"])
    profile = (await client.get("/api/panel/me", headers=_auth(token))).json()
    bot = await client.post(
        "/internal/config/chats",
        headers=INTERNAL_HEADERS,
        json={"telegram_id": profile["user"]["telegram_id"]},
    )
    assert profile["org"]["id"] == bot.json()["org"]["id"] == second_org_id
    assert profile["chats_count"] == len(bot.json()["chats"]) == 1
    assert profile["recent_chats"] == [
        {"id": bot.json()["chats"][0]["id"], "title": "Подключённый чат", "platform": "telegram"}
    ]
    async with get_session_factory()() as session:
        rows = list((await session.execute(select(Membership))).scalars().all())
        assert len(rows) == 2

    await client.post(
        "/api/panel/organizations/select",
        headers=_auth(token),
        json={"org_id": first_org_id},
    )
    foreign_code = await client.post(
        "/api/panel/telegram/link-status",
        headers=_auth(token),
        json={"code": code},
    )
    assert foreign_code.status_code == 404
    switched = (await client.get("/api/panel/me", headers=_auth(token))).json()
    assert switched["org"]["id"] == first_org_id
    assert switched["chats_count"] == 0 and switched["recent_chats"] == []

    old_id = linked.json()["chat_id"]
    external_id = linked.json()["external_id"]
    unlink = f"/api/panel/chats/{old_id}/unlink"
    assert (await client.post(unlink, headers=_auth(token))).status_code == 404
    async with get_session_factory().begin() as session:
        session.add(ChatRank(chat_id=old_id, platform_user_id="999", rank="senior"))
        old_settings = await session.get(ChatSettings, old_id)
        assert old_settings is not None
        old_settings.rules_text = "Private rules"
    fresh = await client.post("/api/panel/telegram/link-code", headers=_auth(token))
    body = {"external_chat_id": external_id, "actor_telegram_id": 555001}
    relink = {**body, "code": fresh.json()["code"]}
    conflict = await client.post("/internal/link-chat", headers=INTERNAL_HEADERS, json=relink)
    assert conflict.status_code == 409
    status_path = "/api/panel/telegram/link-status"
    lookup = {"code": relink["code"]}
    state = await client.post(status_path, headers=_auth(token), json=lookup)
    assert state.json() == {"used": False, "expired": False, "conflict": True, "chats_count": 0}
    denied = await client.post("/internal/unlink-chat", json=body)
    assert denied.status_code in {401, 403}
    detached = await client.post("/internal/unlink-chat", headers=INTERNAL_HEADERS, json=body)
    assert detached.status_code == 200, detached.text
    rebound = await client.post("/internal/link-chat", headers=INTERNAL_HEADERS, json=relink)
    assert rebound.status_code == 200, rebound.text
    state = await client.post(status_path, headers=_auth(token), json=lookup)
    assert state.json() == {"used": True, "expired": False, "conflict": False, "chats_count": 1}
    new_id = rebound.json()["chat_id"]
    assert new_id != old_id and rebound.json()["org_id"] == first_org_id
    async with get_session_factory()() as session:
        assert await session.get(Chat, old_id) is None
        assert await session.get(ChatRank, (old_id, "999")) is None
        settings = await session.get(ChatSettings, new_id)
        assert settings is not None and settings.rules_text != "Private rules"
    path = f"/api/panel/chats/{new_id}/unlink"
    assert (await client.post(path, headers=_auth(token))).json() == {"ok": True}
    assert (await client.post(path, headers=_auth(token))).status_code == 404
    assert (await client.get("/api/panel/chats", headers=_auth(token))).json()["total"] == 0

    demo = await client.post("/api/panel/auth/demo")
    assert demo.status_code == 200
    demo_token = demo.json()["token"]
    demo_code = await client.post("/api/panel/telegram/link-code", headers=_auth(demo_token))
    assert demo_code.status_code == 403


async def test_no_implicit_telegram_group_binding(client: AsyncClient) -> None:
    headers = _auth(await _register(client))
    me = (await client.get("/api/panel/me", headers=headers)).json()
    org_id = me["org"]["id"]
    key = await client.post("/api/panel/api-keys", headers=headers, json={"name": "ingest"})
    event = {
        "type": "message",
        "chat": {"external_id": "-1009876"},
        "user": {"id": "44", "is_admin": True},
        "message": {"text": "/start CODE"},
    }
    unbound = await client.post("/internal/events", headers=INTERNAL_HEADERS, json=event)
    assert unbound.json()["trace"]["L0"]["unknown_chat"]
    assert unbound.json()["actions"] == []
    for index, kind in enumerate(
        ("message", "edit", "join", "bot_added", "bot_added", "message", "command")
    ):
        payload = {"type": kind, "chat": event["chat"]}
        if kind != "bot_added":
            payload.update(
                user=event["user"], message={"text": "/status" if kind == "command" else "hello"}
            )
        response = await client.post("/internal/events", headers=INTERNAL_HEADERS, json=payload)
        assert response.status_code == 200, response.text
        data = response.json()
        if index == 3 or kind == "command":
            assert len(data["actions"]) == 1
            assert "/link" in data["actions"][0]["text"]
        else:
            assert data["actions"] == []
    for path, auth, payload in (
        ("/api/v1/ingest", {"X-API-Key": key.json()["api_key"]}, event),
        (f"/internal/events-for-org?org_id={org_id}", INTERNAL_HEADERS, event),
        (
            "/internal/chats/ensure",
            INTERNAL_HEADERS,
            {"org_id": org_id, "platform": "telegram", "external_chat_id": "-1009876"},
        ),
    ):
        response = await client.post(path, headers=auth, json=payload)
        assert response.status_code == 409, response.text
    assert (await client.get("/api/panel/chats", headers=headers)).json()["total"] == 0


@pytest.mark.parametrize("role", ["viewer", "admin"])
async def test_panel_unlink_requires_owner(client: AsyncClient, role: str) -> None:
    headers = _auth(await _register(client))
    async with get_session_factory().begin() as session:
        membership = (await session.execute(select(Membership))).scalar_one()
        membership.role = role
        chat = Chat(org_id=membership.org_id, external_id="-10011", platform="telegram")
        session.add(chat)
        await session.flush()
        chat_id = chat.id
    denied = await client.post(f"/api/panel/chats/{chat_id}/unlink", headers=headers)
    assert denied.status_code == 403
    async with get_session_factory()() as session:
        assert await session.get(Chat, chat_id) is not None


@pytest.mark.parametrize("status", ["pending", "rejected"])
async def test_unapproved_org_has_no_operational_access(client: AsyncClient, status: str) -> None:
    registration = await client.post(
        "/api/panel/auth/register",
        json={
            "email": "waiting@example.com",
            "password": "testing-only",
            "name": "Тест",
            "org_name": "Заявка",
        },
    )
    assert registration.status_code == 200
    data = registration.json()
    await complete_onboarding(data["user"]["id"], link=False)
    assert data["org"]["status"] == "pending"
    headers = _auth(data["token"])
    org_id = data["org"]["id"]
    key = "fixture-org-key"
    async with get_session_factory()() as session:
        org = await session.get(Organization, org_id)
        user = await session.get(User, data["user"]["id"])
        assert org is not None and user is not None
        org.status = status
        user.telegram_id = 551001
        session.add(ApiKey(org_id=org_id, key_hash=hash_token(key), scopes=["*"]))
        code = await issue_token(session, kind="chat_link", org_id=org_id, short=True)
        await session.commit()

    event = {
        "type": "message",
        "chat": {"external_id": "-10099001"},
        "user": {"id": "1"},
        "message": {"id": "1", "text": "Привет"},
    }
    checks = [
        ("POST", "/api/panel/telegram/link-code", headers, {}),
        ("POST", "/api/panel/chats/1/link-code", headers, {}),
        ("POST", "/internal/config/chat-link-code", INTERNAL_HEADERS, {"telegram_id": 551001}),
        (
            "POST",
            "/internal/link-chat",
            INTERNAL_HEADERS,
            {"code": code, "external_chat_id": "-100991"},
        ),
        (
            "POST",
            "/internal/chats/ensure",
            INTERNAL_HEADERS,
            {"platform": "vk", "org_id": org_id, "external_chat_id": "190001"},
        ),
        ("PUT", "/api/panel/integrations", headers, {"vk_group_id": "190001"}),
        ("POST", "/api/panel/api-keys", headers, {"name": "blocked"}),
        ("POST", "/api/v1/check", {"X-API-Key": key}, {"text": "Привет"}),
        ("POST", "/api/v1/ingest", {"X-API-Key": key}, event),
        ("POST", f"/internal/events-for-org?org_id={org_id}", INTERNAL_HEADERS, event),
    ]
    for method, path, auth, body in checks:
        response = await client.request(method, path, headers=auth, json=body)
        assert response.status_code == 403, (path, response.text)
    async with get_session_factory()() as session:
        assert (await session.scalars(select(Chat))).first() is None
