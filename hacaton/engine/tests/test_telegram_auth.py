"""Тесты этапа 5: Telegram deep-link, 6-значные коды, организации, суперадмин."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.config import get_settings
from app.core.security import hash_token
from app.db import get_session_factory
from app.models.entities import AuthToken, Chat, Organization
from tests.conftest import INTERNAL_HEADERS, approve_test_org, complete_onboarding


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _test_password() -> str:
    return "test" + "-pass-" + "12345"


async def _register(
    client: AsyncClient,
    *,
    email: str = "owner@example.com",
    name: str = "Владелец",
    org_name: str = "ООО Тест",
) -> tuple[str, dict[str, Any]]:
    response = await client.post(
        "/api/panel/auth/register",
        json={
            "email": email,
            "password": _test_password(),
            "name": name,
            "org_name": org_name,
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()
    await complete_onboarding(data["user"]["id"], link=False)
    return data["token"], data


async def _internal(client: AsyncClient, path: str, payload: dict[str, Any]) -> Any:
    return await client.post(path, headers=INTERNAL_HEADERS, json=payload)


async def _expire_token(raw_token: str, kind: str) -> None:
    async with get_session_factory()() as session:
        row = (
            await session.execute(
                select(AuthToken).where(
                    AuthToken.token_hash == hash_token(raw_token),
                    AuthToken.kind == kind,
                )
            )
        ).scalar_one()
        row.expires_at = datetime.now(UTC) - timedelta(seconds=10)
        await session.commit()


async def test_panel_link_switches_to_sender_only_once(client: AsyncClient) -> None:
    client.base_url = "https://test"
    for tg_id in (910501, 910502):
        tg = {"telegram_id": tg_id}
        start = await _internal(client, "/internal/config/start", tg)
        org = await _internal(
            client, "/internal/config/organizations/create", {**tg, "name": f"Org {tg_id}"}
        )
        await approve_test_org(org.json()["org"]["id"])
        code = await _internal(client, "/internal/config/chat-link-code", tg)
        group = await _internal(
            client,
            "/internal/link-chat",
            {
                "code": code.json()["code"],
                "external_chat_id": f"-100{tg_id}",
                "title": f"Group {tg_id}",
                "actor_telegram_id": tg_id,
            },
        )
        assert group.status_code == 200
        link = await _internal(client, "/internal/config/magic-link", tg)
        payload = {"token": link.json()["panel_link"].split("token=", 1)[1]}
        login = await client.post("/api/panel/auth/magic", json=payload)
        assert login.status_code == 200
        assert login.json()["user"]["id"] == start.json()["user_id"]
        me = await client.get("/api/panel/me")
        assert me.status_code == 200
        assert me.json()["user"]["telegram_id"] == tg_id
        assert me.json()["chats_count"] == 1
        assert me.json()["recent_chats"] == [
            {"id": group.json()["chat_id"], "title": f"Group {tg_id}", "platform": "telegram"}
        ]
        chats = await client.get("/api/panel/chats")
        assert [chat["id"] for chat in chats.json()["items"]] == [group.json()["chat_id"]]
        orgs = await client.get("/api/panel/organizations")
        assert [o["id"] for o in orgs.json()["organizations"]] == [org.json()["org"]["id"]]
        replay = await client.post("/api/panel/auth/magic", json=payload)
        assert replay.status_code == 401


async def test_config_bot_cannot_use_legacy_session_links_or_codes(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Arrange a historical account before the engine knows the bot's ID.
    tg = {"telegram_id": 910503}
    start = await _internal(client, "/internal/config/start", tg)
    link = await _internal(client, "/internal/config/magic-link", tg)
    issued = await _internal(client, "/internal/auth/code/issue", tg)
    login = await client.post(
        "/api/panel/auth/magic", json={"token": start.json()["panel_link"].split("token=", 1)[1]}
    )
    assert login.status_code == 200
    headers = _auth(login.json()["token"])
    monkeypatch.setattr(get_settings(), "telegram_config_bot_token", "910503:fixture")
    assert (await client.get("/api/panel/organizations", headers=headers)).status_code == 401
    client.cookies.clear()
    for path in (
        "/internal/config/start",
        "/internal/config/magic-link",
        "/internal/config/organizations",
        "/internal/config/chat-link-code",
        "/internal/config/chats",
        "/internal/auth/code/issue",
    ):
        assert (await _internal(client, path, tg)).status_code == 403
    old_link = await client.post(
        "/api/panel/auth/magic", json={"token": link.json()["panel_link"].split("token=", 1)[1]}
    )
    assert old_link.status_code == 401
    code = {"code": issued.json()["code"]}
    assert (await client.post("/api/panel/auth/telegram/code", json=code)).status_code == 403
    account, _ = await _register(client)
    bind = await client.post("/api/panel/auth/telegram/code", headers=_auth(account), json=code)
    assert bind.status_code == 403
    monkeypatch.setattr(get_settings(), "telegram_config_bot_token", "")
    client.cookies.clear()
    assert (await client.get("/api/panel/me", headers=headers)).status_code == 401


@pytest.mark.parametrize("method", ["code", "deeplink"])
async def test_link_preserves_bot_organization_and_syncs_web(
    client: AsyncClient, method: str
) -> None:
    tg = {"telegram_id": 910550}
    assert (await _internal(client, "/internal/config/start", tg)).status_code == 200
    created = await _internal(
        client, "/internal/config/organizations/create", {**tg, "name": "Bot"}
    )
    bot_id = created.json()["org"]["id"]
    token, account = await _register(client)
    headers = _auth(token)
    if method == "code":
        issued = await _internal(client, "/internal/auth/code/issue", tg)
        result = await client.post(
            "/api/panel/auth/telegram/code", headers=headers, json={"code": issued.json()["code"]}
        )
    else:
        start = await client.post(
            "/api/panel/auth/telegram/deeplink/start", headers=headers, json={"purpose": "link"}
        )
        result = await _internal(
            client, "/internal/auth/deeplink/confirm", {**tg, "auth_token": start.json()["token"]}
        )
    assert result.status_code == 200
    async with get_session_factory()() as session:
        org = await session.get(Organization, bot_id)
        assert org and org.owner_user_id == account["user"]["id"] and org.status == "pending"
    web = await client.post("/api/panel/organizations", headers=headers, json={"name": "Web"})
    assert web.status_code == 200
    bot = await _internal(client, "/internal/config/organizations", tg)
    panel = await client.get("/api/panel/organizations", headers=headers)
    assert panel.json()["organizations"] == bot.json()["organizations"]
    assert bot.json()["active_org_id"] == web.json()["org"]["id"]
    assert {bot_id, web.json()["org"]["id"]} <= {
        row["id"] for row in panel.json()["organizations"] if row["role"] == "owner"
    }


async def test_deeplink_login_flow_and_conflicts(client: AsyncClient) -> None:
    start = await client.post("/api/panel/auth/telegram/deeplink/start", json={"purpose": "login"})
    assert start.status_code == 200, start.text
    started = start.json()
    assert started["status"] == "pending"
    assert started["expires_in"] == 300
    raw = started["token"]
    assert len(raw) == 43
    assert started["deep_link"].startswith("https://t.me/")
    assert f"?start=auth_{raw}" in started["deep_link"]

    pending = await client.post("/api/panel/auth/telegram/deeplink/status", json={"token": raw})
    assert pending.status_code == 200
    assert pending.json()["status"] == "pending"

    unknown = await client.post(
        "/api/panel/auth/telegram/deeplink/status", json={"token": "unknown-token"}
    )
    assert unknown.status_code == 404

    bad_confirm = await _internal(
        client,
        "/internal/auth/deeplink/confirm",
        {"auth_token": "bad-token", "telegram_id": 910001},
    )
    assert bad_confirm.status_code == 400

    confirm = await _internal(
        client,
        "/internal/auth/deeplink/confirm",
        {
            "auth_token": f"auth_{raw}",
            "telegram_id": 910001,
            "username": "@deep_user",
            "name": "Deep User",
        },
    )
    assert confirm.status_code == 200, confirm.text
    confirmed = confirm.json()
    assert confirmed["ok"] is True
    assert confirmed["purpose"] == "login"
    assert confirmed["user"]["telegram_id"] == 910001
    assert confirmed["user"]["telegram_username"] == "deep_user"
    assert confirmed["user"]["telegram_verified"] is True

    repeat_confirm = await _internal(
        client,
        "/internal/auth/deeplink/confirm",
        {"auth_token": raw, "telegram_id": 910001},
    )
    assert repeat_confirm.status_code == 409

    status = await client.post("/api/panel/auth/telegram/deeplink/status", json={"token": raw})
    assert status.status_code == 200
    status_data = status.json()
    assert status_data["status"] == "confirmed"
    assert status_data["token"]
    assert status_data["user"]["telegram_id"] == 910001
    assert status_data["user"]["telegram_verified"] is True
    assert status_data["org"] is None

    me = await client.get("/api/panel/me", headers=_auth(status_data["token"]))
    assert me.status_code == 200
    assert me.json()["user"]["telegram_id"] == 910001
    assert me.json()["user"]["telegram_verified"] is True
    assert me.json()["org"] is None
    assert me.json()["role"] == "viewer"

    created_org = await client.post(
        "/api/panel/organizations",
        headers=_auth(status_data["token"]),
        json={"name": "Организация Deep"},
    )
    assert created_org.status_code == 200, created_org.text
    created_data = created_org.json()
    assert created_data["org"]["status"] == "pending"
    assert created_data["active_org_id"] == created_data["org"]["id"]

    consumed = await client.post("/api/panel/auth/telegram/deeplink/status", json={"token": raw})
    assert consumed.status_code == 200
    assert consumed.json() == {"status": "consumed"}

    # Просроченный deep-link
    start2 = await client.post("/api/panel/auth/telegram/deeplink/start", json={"purpose": "login"})
    raw2 = start2.json()["token"]
    await _expire_token(raw2, "tg_auth")
    expired = await client.post("/api/panel/auth/telegram/deeplink/status", json={"token": raw2})
    assert expired.status_code == 200
    assert expired.json()["status"] == "expired"
    expired_confirm = await _internal(
        client,
        "/internal/auth/deeplink/confirm",
        {"auth_token": raw2, "telegram_id": 910002},
    )
    assert expired_confirm.status_code == 410


async def test_deeplink_link_flow_and_conflicts(client: AsyncClient) -> None:
    no_auth = await client.post("/api/panel/auth/telegram/deeplink/start", json={"purpose": "link"})
    assert no_auth.status_code == 401

    invalid_auth = await client.post(
        "/api/panel/auth/telegram/deeplink/start",
        headers=_auth("invalid-session"),
        json={"purpose": "link"},
    )
    assert invalid_auth.status_code == 401

    token, _ = await _register(client, email="link-owner@example.com")
    start = await client.post(
        "/api/panel/auth/telegram/deeplink/start",
        headers=_auth(token),
        json={"purpose": "link"},
    )
    assert start.status_code == 200, start.text
    raw = start.json()["token"]

    confirm = await _internal(
        client,
        "/internal/auth/deeplink/confirm",
        {
            "auth_token": raw,
            "telegram_id": 910010,
            "username": "@linked_user",
            "name": "Linked",
        },
    )
    assert confirm.status_code == 200, confirm.text
    assert confirm.json()["purpose"] == "link"
    assert confirm.json()["user"]["telegram_id"] == 910010

    status = await client.post("/api/panel/auth/telegram/deeplink/status", json={"token": raw})
    assert status.status_code == 200
    status_data = status.json()
    assert status_data["status"] == "confirmed"
    assert status_data["linked"] is True
    assert status_data["user"]["telegram_username"] == "linked_user"
    assert status_data["user"]["telegram_verified"] is True

    me = await client.get("/api/panel/me", headers=_auth(token))
    assert me.status_code == 200
    assert me.json()["user"]["telegram_id"] == 910010
    assert me.json()["user"]["telegram_verified"] is True
    assert me.json()["user"]["telegram_username"] == "linked_user"

    consumed = await client.post("/api/panel/auth/telegram/deeplink/status", json={"token": raw})
    assert consumed.json() == {"status": "consumed"}

    # Telegram уже привязан к другому аккаунту
    token2, _ = await _register(client, email="second-owner@example.com")
    start2 = await client.post(
        "/api/panel/auth/telegram/deeplink/start",
        headers=_auth(token2),
        json={"purpose": "link"},
    )
    raw2 = start2.json()["token"]
    conflict_other = await _internal(
        client,
        "/internal/auth/deeplink/confirm",
        {"auth_token": raw2, "telegram_id": 910010},
    )
    assert conflict_other.status_code == 409

    # К аккаунту уже привязан другой Telegram
    confirm_second = await _internal(
        client,
        "/internal/auth/deeplink/confirm",
        {"auth_token": raw2, "telegram_id": 910011},
    )
    assert confirm_second.status_code == 200, confirm_second.text
    status_second = await client.post(
        "/api/panel/auth/telegram/deeplink/status", json={"token": raw2}
    )
    assert status_second.json()["status"] == "confirmed"

    start3 = await client.post(
        "/api/panel/auth/telegram/deeplink/start",
        headers=_auth(token2),
        json={"purpose": "link"},
    )
    raw3 = start3.json()["token"]
    conflict_target = await _internal(
        client,
        "/internal/auth/deeplink/confirm",
        {"auth_token": raw3, "telegram_id": 910012},
    )
    assert conflict_target.status_code == 409

    panel_link = await client.post("/api/panel/auth/panel-link", headers=_auth(token))
    assert panel_link.status_code == 200
    assert panel_link.json()["expires_in"] == 300


async def test_code_login_link_reissue_expiry_and_rate_limit(client: AsyncClient) -> None:
    issued = await _internal(
        client,
        "/internal/auth/code/issue",
        {"telegram_id": 910020, "username": "codeuser", "name": "Code User"},
    )
    assert issued.status_code == 200, issued.text
    code_data = issued.json()
    code = code_data["code"]
    assert isinstance(code, str)
    assert len(code) == 6 and code.isdigit()
    assert code_data["expires_in"] == 300

    login = await client.post("/api/panel/auth/telegram/code", json={"code": code})
    assert login.status_code == 200, login.text
    login_data = login.json()
    assert login_data["token"]
    assert login_data["user"]["telegram_id"] == 910020
    assert login_data["user"]["telegram_verified"] is True
    assert login_data["org"] is None

    repeat = await client.post("/api/panel/auth/telegram/code", json={"code": code})
    assert repeat.status_code == 401

    # Link по коду с Bearer
    email_token, _ = await _register(client, email="code-link@example.com")
    issued_link = await _internal(
        client,
        "/internal/auth/code/issue",
        {"telegram_id": 910021, "username": "codelink"},
    )
    link_code = issued_link.json()["code"]
    linked = await client.post(
        "/api/panel/auth/telegram/code",
        headers=_auth(email_token),
        json={"code": link_code},
    )
    assert linked.status_code == 200, linked.text
    assert linked.json()["linked"] is True
    assert linked.json()["user"]["telegram_id"] == 910021
    assert linked.json()["user"]["telegram_verified"] is True

    me = await client.get("/api/panel/me", headers=_auth(email_token))
    assert me.json()["user"]["telegram_verified"] is True
    assert me.json()["user"]["telegram_username"] == "codelink"

    link_repeat = await client.post(
        "/api/panel/auth/telegram/code",
        headers=_auth(email_token),
        json={"code": link_code},
    )
    assert link_repeat.status_code == 401

    # Конфликт: telegram уже привязан к другому аккаунту
    other_token, _ = await _register(client, email="code-other@example.com")
    issued_conflict = await _internal(
        client,
        "/internal/auth/code/issue",
        {"telegram_id": 910021},
    )
    conflict = await client.post(
        "/api/panel/auth/telegram/code",
        headers=_auth(other_token),
        json={"code": issued_conflict.json()["code"]},
    )
    assert conflict.status_code == 409

    # Просроченный код
    expired_issue = await _internal(
        client,
        "/internal/auth/code/issue",
        {"telegram_id": 910023},
    )
    expired_code = expired_issue.json()["code"]
    await _expire_token(expired_code, "tg_code")
    expired = await client.post("/api/panel/auth/telegram/code", json={"code": expired_code})
    assert expired.status_code == 401

    # Повторная выдача инвалидирует старый код
    first_issue = await _internal(
        client,
        "/internal/auth/code/issue",
        {"telegram_id": 910024},
    )
    first_code = first_issue.json()["code"]
    second_issue = await _internal(
        client,
        "/internal/auth/code/issue",
        {"telegram_id": 910024},
    )
    second_code = second_issue.json()["code"]
    assert first_code != second_code
    old = await client.post("/api/panel/auth/telegram/code", json={"code": first_code})
    assert old.status_code == 401
    fresh = await client.post("/api/panel/auth/telegram/code", json={"code": second_code})
    assert fresh.status_code == 200

    # Защита от перебора: 5 неудачных попыток, затем 429 даже для верного кода
    rate_issue = await _internal(
        client,
        "/internal/auth/code/issue",
        {"telegram_id": 910030},
    )
    right_code = rate_issue.json()["code"]
    right_num = int(right_code)
    for attempt in range(5):
        wrong = f"{(right_num + attempt + 1) % 1000000:06d}"
        response = await client.post("/api/panel/auth/telegram/code", json={"code": wrong})
        assert response.status_code == 401
    blocked = await client.post("/api/panel/auth/telegram/code", json={"code": right_code})
    assert blocked.status_code == 429


async def test_organizations_create_select_chats_and_foreign(
    client: AsyncClient,
) -> None:
    start = await _internal(
        client,
        "/internal/config/start",
        {"telegram_id": 910040, "username": "orguser", "name": "Org User"},
    )
    assert start.status_code == 200, start.text
    start_data = start.json()
    assert start_data["org"] is None
    assert start_data["active_org_id"] is None
    assert start_data["organizations"] == []
    assert start_data["role"] == "viewer"
    assert start_data["is_superadmin"] is False
    assert start_data["expires_in"] == 300

    cfg_me = await _internal(client, "/internal/config/me", {"telegram_id": 910040})
    assert cfg_me.status_code == 200, cfg_me.text
    assert cfg_me.json()["org"] is None

    magic = await _internal(
        client,
        "/internal/config/magic-link",
        {"telegram_id": 910040},
    )
    assert magic.status_code == 200
    assert magic.json()["expires_in"] == 300

    created_first = await _internal(
        client,
        "/internal/config/organizations/create",
        {"telegram_id": 910040, "name": "Первая организация"},
    )
    assert created_first.status_code == 200, created_first.text
    first_data = created_first.json()
    first_org_id = first_data["org"]["id"]
    assert first_data["org"]["status"] == "pending"
    assert first_data["active_org_id"] == first_org_id
    assert len(first_data["organizations"]) == 1
    assert first_data["organizations"][0]["is_active"] is True
    assert first_data["organizations"][0]["role"] == "owner"

    bad_name = await _internal(
        client,
        "/internal/config/organizations/create",
        {"telegram_id": 910040, "name": "   "},
    )
    assert bad_name.status_code == 400
    long_name = await _internal(
        client,
        "/internal/config/organizations/create",
        {"telegram_id": 910040, "name": "x" * 101},
    )
    assert long_name.status_code == 400

    created = await _internal(
        client,
        "/internal/config/organizations/create",
        {"telegram_id": 910040, "name": "Вторая организация"},
    )
    assert created.status_code == 200, created.text
    created_data = created.json()
    second_org_id = created_data["org"]["id"]
    assert second_org_id != first_org_id
    assert created_data["active_org_id"] == second_org_id
    assert created_data["org"]["name"] == "Вторая организация"
    assert created_data["org"]["status"] == "pending"
    assert len(created_data["organizations"]) == 2
    active_flags = {item["id"]: item["is_active"] for item in created_data["organizations"]}
    assert active_flags[second_org_id] is True
    assert active_flags[first_org_id] is False

    listed = await _internal(client, "/internal/config/organizations", {"telegram_id": 910040})
    assert listed.status_code == 200
    assert listed.json()["active_org_id"] == second_org_id
    assert any(
        item["id"] == second_org_id and item["is_active"] for item in listed.json()["organizations"]
    )

    async with get_session_factory()() as session:
        session.add(
            Chat(
                org_id=second_org_id,
                platform="telegram",
                external_id="-org-second-chat",
                title="Чат второй орг",
            )
        )
        await session.commit()

    chats_second = await _internal(client, "/internal/config/chats", {"telegram_id": 910040})
    assert chats_second.status_code == 200
    assert chats_second.json()["org"]["id"] == second_org_id
    assert any(chat["external_id"] == "-org-second-chat" for chat in chats_second.json()["chats"])

    selected = await _internal(
        client,
        "/internal/config/organizations/select",
        {"telegram_id": 910040, "org_id": first_org_id},
    )
    assert selected.status_code == 200, selected.text
    assert selected.json()["active_org_id"] == first_org_id
    assert selected.json()["org"]["id"] == first_org_id
    flags_after = {item["id"]: item["is_active"] for item in selected.json()["organizations"]}
    assert flags_after[first_org_id] is True
    assert flags_after[second_org_id] is False

    chats_first = await _internal(client, "/internal/config/chats", {"telegram_id": 910040})
    assert chats_first.status_code == 200
    assert chats_first.json()["org"]["id"] == first_org_id
    assert chats_first.json()["chats"] == []

    foreign = await _internal(
        client,
        "/internal/config/start",
        {"telegram_id": 910041, "username": "foreign"},
    )
    assert foreign.status_code == 200
    assert foreign.json()["org"] is None
    foreign_created = await _internal(
        client,
        "/internal/config/organizations/create",
        {"telegram_id": 910041, "name": "Чужая организация"},
    )
    assert foreign_created.status_code == 200
    foreign_org_id = foreign_created.json()["org"]["id"]
    denied = await _internal(
        client,
        "/internal/config/organizations/select",
        {"telegram_id": 910040, "org_id": foreign_org_id},
    )
    assert denied.status_code == 404
    missing = await _internal(
        client,
        "/internal/config/organizations/select",
        {"telegram_id": 910040, "org_id": 999999},
    )
    assert missing.status_code == 404
    unknown_user = await _internal(
        client, "/internal/config/organizations", {"telegram_id": 999998}
    )
    assert unknown_user.status_code == 404


async def test_owner_card_rename_and_stale_selection(client: AsyncClient) -> None:
    tg = {"telegram_id": 910047}
    base = "/internal/config/organizations"
    await _internal(client, "/internal/config/start", tg)
    created = await _internal(client, base + "/create", {**tg, "name": "Первая"})
    org_id = created.json()["org"]["id"]
    choice = {**tg, "org_id": org_id}
    edit = {**choice, "name": " Новая "}
    pending = await _internal(client, base + "/select", choice)
    assert "recent_chats" not in pending.json()
    assert (await _internal(client, base + "/rename", edit)).status_code == 403
    async with get_session_factory()() as session:
        org = await session.get(Organization, org_id)
        assert org is not None
        org.status = "approved"
        for i in range(6):
            session.add(Chat(org_id=org_id, external_id=f"-card-{i}", title=f"Группа {i}"))
        await session.commit()
    card = (await _internal(client, base + "/select", choice)).json()
    assert card["can_rename"] and card["chats_count"] == 6
    assert [c["title"] for c in card["recent_chats"]] == [f"Группа {i}" for i in range(5, 0, -1)]
    for name in ("   ", "x" * 101, "а\nб"):
        bad = await _internal(client, base + "/rename", {**edit, "name": name})
        assert bad.status_code == 400
    renamed = (await _internal(client, base + "/rename", edit)).json()
    assert renamed["org"]["name"] == "Новая"
    assert renamed["recent_chats"] == card["recent_chats"]
    other = {"telegram_id": 910048}
    await _internal(client, "/internal/config/start", other)
    assert (await _internal(client, base + "/rename", {**edit, **other})).status_code == 403
    await _internal(client, base + "/create", {**tg, "name": "Вторая"})
    stale = await _internal(client, base + "/rename", {**edit, "name": "Старый ответ"})
    assert stale.status_code == 403
    result = (await _internal(client, base, tg)).json()
    assert [item["name"] for item in result["organizations"]] == ["Новая", "Вторая"]


async def test_superadmin_from_env(client: AsyncClient, monkeypatch: Any) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "superadmin_telegram_ids", "910050,910051")

    start = await _internal(
        client,
        "/internal/config/start",
        {"telegram_id": 910050, "username": "super_user", "name": "Super"},
    )
    assert start.status_code == 200, start.text
    start_data = start.json()
    assert start_data["is_superadmin"] is True

    magic_token = start_data["panel_link"].split("token=", 1)[1]
    magic = await client.post("/api/panel/auth/magic", json={"token": magic_token})
    assert magic.status_code == 200
    panel_token = magic.json()["token"]
    me = await client.get("/api/panel/me", headers=_auth(panel_token))
    assert me.status_code == 200
    assert me.json()["user"]["is_superadmin"] is True

    cfg_me = await _internal(client, "/internal/config/me", {"telegram_id": 910050})
    assert cfg_me.status_code == 200
    assert cfg_me.json()["is_superadmin"] is True

    foreign = await _internal(
        client,
        "/internal/config/start",
        {"telegram_id": 910052, "username": "regular"},
    )
    assert foreign.json()["is_superadmin"] is False

    email_token, _ = await _register(client, email="super-link@example.com")
    link_start = await client.post(
        "/api/panel/auth/telegram/deeplink/start",
        headers=_auth(email_token),
        json={"purpose": "link"},
    )
    raw = link_start.json()["token"]
    confirm = await _internal(
        client,
        "/internal/auth/deeplink/confirm",
        {"auth_token": raw, "telegram_id": 910051},
    )
    assert confirm.status_code == 200, confirm.text
    assert confirm.json()["user"]["is_superadmin"] is True
    status = await client.post("/api/panel/auth/telegram/deeplink/status", json={"token": raw})
    assert status.json()["user"]["is_superadmin"] is True
    me_linked = await client.get("/api/panel/me", headers=_auth(email_token))
    assert me_linked.json()["user"]["is_superadmin"] is True
