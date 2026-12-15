"""Тесты переключателя организаций и подключения Telegram-чата из консоли."""

from __future__ import annotations

from httpx import AsyncClient
from sqlalchemy import select

from app.db import get_session_factory
from app.models.entities import Membership, Organization, User
from tests.conftest import INTERNAL_HEADERS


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

    pending = await client.post(
        "/api/panel/telegram/link-status",
        headers=_auth(token),
        json={"code": code.lower()},
    )
    assert pending.status_code == 200
    assert pending.json() == {"used": False, "expired": False, "chats_count": 0}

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

    demo = await client.post("/api/panel/auth/demo")
    assert demo.status_code == 200
    demo_token = demo.json()["token"]
    demo_code = await client.post("/api/panel/telegram/link-code", headers=_auth(demo_token))
    assert demo_code.status_code == 403
