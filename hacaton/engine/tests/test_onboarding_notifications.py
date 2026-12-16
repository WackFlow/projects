"""Тесты онбординга организаций, решений суперадмина и Telegram-уведомлений."""

from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, datetime
from typing import Any

from httpx import AsyncClient
from sqlalchemy import select

from app.config import get_settings
from app.db import get_session_factory
from app.models.entities import Membership, Organization, TelegramNotification, User
from tests.conftest import INTERNAL_HEADERS, complete_onboarding


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(
    client: AsyncClient,
    *,
    email: str,
    org_name: str = "Организация",
    name: str = "Владелец",
) -> dict[str, Any]:
    response = await client.post(
        "/api/panel/auth/register",
        json={
            "email": email,
            "password": "onboarding-pass-12345",
            "name": name,
            "org_name": org_name,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _internal(client: AsyncClient, path: str, payload: dict[str, Any]) -> Any:
    return await client.post(path, headers=INTERNAL_HEADERS, json=payload)


async def _panel_token_from_panel_link(client: AsyncClient, panel_link: str) -> str:
    raw = panel_link.split("token=", 1)[1]
    magic = await client.post("/api/panel/auth/magic", json={"token": raw})
    assert magic.status_code == 200, magic.text
    return str(magic.json()["token"])


def _sign_telegram_login(data: dict[str, Any], bot_token: str) -> dict[str, Any]:
    pairs = sorted(f"{key}={value}" for key, value in data.items() if value is not None)
    secret_key = hashlib.sha256(bot_token.encode("utf-8")).digest()
    digest = hmac.new(secret_key, "\n".join(pairs).encode("utf-8"), hashlib.sha256).hexdigest()
    return {**data, "hash": digest}


async def test_explicit_create_pending_notifications_and_outbox(
    client: AsyncClient, monkeypatch: Any
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "superadmin_telegram_ids", "920001,920002")

    first = await _register(client, email="web-first@example.com", org_name="Первая веб")
    await complete_onboarding(first["user"]["id"])
    assert first["org"]["status"] == "pending"
    assert first["org"]["is_demo"] is False
    first_org_id = int(first["org"]["id"])
    token = first["token"]

    created = await client.post(
        "/api/panel/organizations",
        headers=_auth(token),
        json={"name": "  Вторая веб  "},
    )
    assert created.status_code == 200, created.text
    data = created.json()
    second_org_id = int(data["org"]["id"])
    assert data["org"]["name"] == "Вторая веб"
    assert data["org"]["status"] == "pending"
    assert data["active_org_id"] == second_org_id
    assert {item["id"]: item["is_active"] for item in data["organizations"]} == {
        first_org_id: False,
        second_org_id: True,
    }
    assert {item["id"]: item["status"] for item in data["organizations"]} == {
        first_org_id: "pending",
        second_org_id: "pending",
    }

    empty_name = await client.post(
        "/api/panel/organizations", headers=_auth(token), json={"name": "   "}
    )
    assert empty_name.status_code == 400
    assert empty_name.json()["detail"] == "Название организации: 1..100 символов"
    long_name = await client.post(
        "/api/panel/organizations", headers=_auth(token), json={"name": "x" * 101}
    )
    assert long_name.status_code == 400

    async with get_session_factory()() as session:
        first_rows = list(
            (
                await session.execute(
                    select(TelegramNotification)
                    .where(TelegramNotification.org_id == first_org_id)
                    .order_by(TelegramNotification.id)
                )
            )
            .scalars()
            .all()
        )
        second_rows = list(
            (
                await session.execute(
                    select(TelegramNotification)
                    .where(TelegramNotification.org_id == second_org_id)
                    .order_by(TelegramNotification.id)
                )
            )
            .scalars()
            .all()
        )
    assert len(first_rows) == 2
    assert len(second_rows) == 2
    assert {int(row.telegram_id) for row in second_rows} == {920001, 920002}
    expected_buttons = [
        [
            {"text": "Одобрить", "callback_data": f"orgdecision:{second_org_id}:approve"},
            {"text": "Отклонить", "callback_data": f"orgdecision:{second_org_id}:reject"},
        ]
    ]
    for row in second_rows:
        assert row.kind == "org_pending"
        assert row.status == "pending"
        assert row.buttons == expected_buttons
        assert "Вторая веб" in row.text
        assert "web-first@example.com" in row.text
        assert "✅" not in row.text

    pending = await client.get("/internal/notifications/pending", headers=INTERNAL_HEADERS)
    assert pending.status_code == 200, pending.text
    items = pending.json()["items"]
    assert len(items) == 4
    item_by_id = {item["id"]: item for item in items}
    first_notification = second_rows[0].id
    second_notification = second_rows[1].id
    assert item_by_id[first_notification]["kind"] == "org_pending"
    assert item_by_id[first_notification]["buttons"] == expected_buttons
    assert item_by_id[first_notification]["telegram_id"] in {920001, 920002}

    failed = await _internal(
        client,
        f"/internal/notifications/{first_notification}/result",
        {"ok": False, "error": "telegram unavailable"},
    )
    assert failed.status_code == 200, failed.text
    assert failed.json()["status"] == "pending"
    assert failed.json()["attempts"] == 1
    failed_again = await _internal(
        client,
        f"/internal/notifications/{first_notification}/result",
        {"ok": False, "error": "telegram unavailable"},
    )
    assert failed_again.json()["status"] == "pending"
    failed_last = await _internal(
        client,
        f"/internal/notifications/{first_notification}/result",
        {"ok": False, "error": "telegram unavailable"},
    )
    assert failed_last.json()["status"] == "failed"
    assert failed_last.json()["attempts"] == 3

    sent = await _internal(
        client,
        f"/internal/notifications/{second_notification}/result",
        {"ok": True, "error": ""},
    )
    assert sent.status_code == 200
    assert sent.json()["status"] == "sent"

    remaining = await client.get("/internal/notifications/pending", headers=INTERNAL_HEADERS)
    remaining_ids = {item["id"] for item in remaining.json()["items"]}
    assert first_notification not in remaining_ids
    assert second_notification not in remaining_ids

    missing = await _internal(
        client, "/internal/notifications/999999/result", {"ok": True, "error": ""}
    )
    assert missing.status_code == 404


async def test_no_auto_org_telegram_auth_start_code_widget(
    client: AsyncClient, monkeypatch: Any
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "superadmin_telegram_ids", "")
    monkeypatch.setattr(settings, "telegram_config_bot_token", "123456:TEST-BOT-TOKEN")

    start = await _internal(
        client,
        "/internal/config/start",
        {"telegram_id": 930001, "username": "nostart", "name": "No Org"},
    )
    assert start.status_code == 200, start.text
    start_data = start.json()
    assert start_data["org"] is None
    assert start_data["active_org_id"] is None
    assert start_data["organizations"] == []
    assert start_data["role"] == "viewer"
    assert start_data["approval_required"] is True
    assert start_data["is_superadmin"] is False
    panel_token = await _panel_token_from_panel_link(client, start_data["panel_link"])
    me = await client.get("/api/panel/me", headers=_auth(panel_token))
    assert me.status_code == 200
    assert me.json()["org"] is None
    assert me.json()["role"] == "viewer"
    assert me.json()["user"]["telegram_id"] == 930001

    cfg_me = await _internal(client, "/internal/config/me", {"telegram_id": 930001})
    assert cfg_me.status_code == 200
    assert cfg_me.json()["org"] is None
    assert cfg_me.json()["chats_count"] == 0

    issued = await _internal(
        client,
        "/internal/auth/code/issue",
        {"telegram_id": 930002, "username": "nocode", "name": "Code No Org"},
    )
    assert issued.status_code == 200
    code_login = await client.post(
        "/api/panel/auth/telegram/code", json={"code": issued.json()["code"]}
    )
    assert code_login.status_code == 200, code_login.text
    assert code_login.json()["org"] is None
    code_me = await client.get("/api/panel/me", headers=_auth(code_login.json()["token"]))
    assert code_me.json()["org"] is None

    deeplink_start = await client.post(
        "/api/panel/auth/telegram/deeplink/start", json={"purpose": "login"}
    )
    raw = deeplink_start.json()["token"]
    confirm = await _internal(
        client,
        "/internal/auth/deeplink/confirm",
        {
            "auth_token": raw,
            "telegram_id": 930003,
            "username": "nodeeplink",
            "name": "Deep No Org",
        },
    )
    assert confirm.status_code == 200, confirm.text
    assert confirm.json()["org"] is None
    deeplink_status = await client.post(
        "/api/panel/auth/telegram/deeplink/status", json={"token": raw}
    )
    assert deeplink_status.status_code == 200
    assert deeplink_status.json()["org"] is None
    assert deeplink_status.json()["token"]

    widget_data = _sign_telegram_login(
        {
            "id": "930004",
            "first_name": "Widget",
            "username": "nowidget",
            "auth_date": str(int(datetime.now(UTC).timestamp())),
        },
        "123456:TEST-BOT-TOKEN",
    )
    widget = await client.post("/api/panel/auth/telegram", json={"data": widget_data})
    assert widget.status_code in {404, 410}, widget.text

    async with get_session_factory()() as session:
        tg_ids = [930001, 930002, 930003, 930004]
        users = list(
            (await session.execute(select(User).where(User.telegram_id.in_(tg_ids))))
            .scalars()
            .all()
        )
        assert len(users) == 3
        assert all(user.telegram_id != 930004 for user in users)
        memberships = list((await session.execute(select(Membership))).scalars().all())
        assert memberships == []
        orgs = list((await session.execute(select(Organization))).scalars().all())
        assert orgs == []


async def test_shared_decision_allowlist_rights_and_bot_notifications(
    client: AsyncClient, monkeypatch: Any
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "superadmin_telegram_ids", "940001")

    admin_start = await _internal(
        client,
        "/internal/config/start",
        {"telegram_id": 940001, "username": "super940", "name": "Super Admin"},
    )
    assert admin_start.status_code == 200
    assert admin_start.json()["is_superadmin"] is True
    admin_token = await _panel_token_from_panel_link(client, admin_start.json()["panel_link"])
    admin_created = await _internal(
        client,
        "/internal/config/organizations/create",
        {"telegram_id": 940001, "name": "Организация суперадмина"},
    )
    assert admin_created.status_code == 200, admin_created.text
    admin_org_id = int(admin_created.json()["org"]["id"])
    assert admin_created.json()["org"]["status"] == "approved"

    already = await _internal(
        client,
        f"/internal/config/organizations/{admin_org_id}/decision",
        {"telegram_id": 940001, "decision": "approve"},
    )
    assert already.status_code == 409
    assert already.json()["detail"] == "Заявка уже рассмотрена"

    await _internal(
        client,
        "/internal/config/start",
        {"telegram_id": 940002, "username": "regular940", "name": "Regular"},
    )
    created = await _internal(
        client,
        "/internal/config/organizations/create",
        {"telegram_id": 940002, "name": "Обычная заявка"},
    )
    assert created.status_code == 200, created.text
    org_id = int(created.json()["org"]["id"])
    assert created.json()["org"]["status"] == "pending"

    queue = await client.get("/internal/notifications/pending", headers=INTERNAL_HEADERS)
    notice = next(item for item in queue.json()["items"] if item["org_id"] == org_id)
    assert "telegram_user_id: 940002" in notice["text"] and "@regular940" in notice["text"]

    non_admin = await _internal(
        client,
        f"/internal/config/organizations/{org_id}/decision",
        {"telegram_id": 940002, "decision": "approve"},
    )
    assert non_admin.status_code == 403
    assert non_admin.json()["detail"] == "Только для суперадмина"

    invalid = await _internal(
        client,
        f"/internal/config/organizations/{org_id}/decision",
        {"telegram_id": 940001, "decision": "maybe"},
    )
    assert invalid.status_code == 400
    assert invalid.json()["detail"] == "decision: approve или reject"

    missing = await _internal(
        client,
        "/internal/config/organizations/999999/decision",
        {"telegram_id": 940001, "decision": "approve"},
    )
    assert missing.status_code == 404
    assert missing.json()["detail"] == "Организация не найдена"

    approved = await _internal(
        client,
        f"/internal/config/organizations/{org_id}/decision",
        {"telegram_id": 940001, "decision": "approve"},
    )
    assert approved.status_code == 200, approved.text
    approved_data = approved.json()
    assert approved_data["ok"] is True
    assert approved_data["id"] == org_id
    assert approved_data["org_id"] == org_id
    assert approved_data["status"] == "approved"
    assert approved_data["decision"] == "approve"
    assert approved_data["org"]["status"] == "approved"
    assert approved_data["message"] == "Организация одобрена"

    repeat = await _internal(
        client,
        f"/internal/config/organizations/{org_id}/decision",
        {"telegram_id": 940001, "decision": "reject"},
    )
    assert repeat.status_code == 409
    assert repeat.json()["detail"] == "Заявка уже рассмотрена"

    async with get_session_factory()() as session:
        org = await session.get(Organization, org_id)
        assert org is not None and org.status == "approved"
        initiator_rows = list(
            (
                await session.execute(
                    select(TelegramNotification)
                    .where(
                        TelegramNotification.org_id == org_id,
                        TelegramNotification.kind == "org_approved",
                    )
                    .order_by(TelegramNotification.id)
                )
            )
            .scalars()
            .all()
        )
    assert len(initiator_rows) == 1
    assert int(initiator_rows[0].telegram_id) == 940002
    assert initiator_rows[0].buttons == []
    assert "одобрена" in initiator_rows[0].text
    assert "/link" in initiator_rows[0].text and "/panel" in initiator_rows[0].text

    await _internal(
        client,
        "/internal/config/start",
        {"telegram_id": 940003, "username": "third940", "name": "Third"},
    )
    third = await _internal(
        client,
        "/internal/config/organizations/create",
        {"telegram_id": 940003, "name": "Третья заявка"},
    )
    third_org_id = int(third.json()["org"]["id"])

    # Allowlist изменён: старый суперадмин теряет права, хотя флаг в БД остался.
    monkeypatch.setattr(settings, "superadmin_telegram_ids", "999999")
    revoked_bot = await _internal(
        client,
        f"/internal/config/organizations/{third_org_id}/decision",
        {"telegram_id": 940001, "decision": "approve"},
    )
    assert revoked_bot.status_code == 403
    revoked_web = await client.post(
        f"/api/panel/superadmin/organizations/{third_org_id}/decision",
        headers=_auth(admin_token),
        json={"decision": "approve"},
    )
    assert revoked_web.status_code == 403
    assert revoked_web.json()["detail"] == "Только для суперадмина"


async def test_web_decision_demo_preserved_statuses_and_allowlist_cancel(
    client: AsyncClient, monkeypatch: Any
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "superadmin_telegram_ids", "950001")

    admin_start = await _internal(
        client,
        "/internal/config/start",
        {"telegram_id": 950001, "username": "super950", "name": "Super Web"},
    )
    admin_token = await _panel_token_from_panel_link(client, admin_start.json()["panel_link"])

    registered = await _register(
        client, email="web-owner@example.com", org_name="Веб заявка", name="Веб Владелец"
    )
    org_id = int(registered["org"]["id"])
    owner_token = registered["token"]
    me = await client.get("/api/panel/me", headers=_auth(owner_token))
    owner_user_id = int(me.json()["user"]["id"])
    await complete_onboarding(owner_user_id, link=False)
    assert me.json()["org"]["status"] == "pending"

    issued = await _internal(
        client, "/internal/auth/code/issue", {"telegram_id": 950101, "username": "webowner"}
    )
    linked = await client.post(
        "/api/panel/auth/telegram/code",
        headers=_auth(owner_token),
        json={"code": issued.json()["code"]},
    )
    assert linked.status_code == 200, linked.text
    assert linked.json()["linked"] is True

    rejected = await client.post(
        f"/api/panel/superadmin/organizations/{org_id}/decision",
        headers=_auth(admin_token),
        json={"decision": "reject"},
    )
    assert rejected.status_code == 200, rejected.text
    rejected_data = rejected.json()
    assert rejected_data["status"] == "rejected"
    assert rejected_data["decision"] == "reject"
    assert rejected_data["org"]["status"] == "rejected"
    assert rejected_data["message"] == "Организация отклонена"

    repeat = await client.post(
        f"/api/panel/superadmin/organizations/{org_id}/decision",
        headers=_auth(admin_token),
        json={"decision": "approve"},
    )
    assert repeat.status_code == 409
    assert repeat.json()["detail"] == "Заявка уже рассмотрена"

    invalid = await client.post(
        f"/api/panel/superadmin/organizations/{org_id}/decision",
        headers=_auth(admin_token),
        json={"decision": "unknown"},
    )
    assert invalid.status_code == 400

    missing = await client.post(
        "/api/panel/superadmin/organizations/999999/decision",
        headers=_auth(admin_token),
        json={"decision": "approve"},
    )
    assert missing.status_code == 404

    async with get_session_factory()() as session:
        rows = list(
            (
                await session.execute(
                    select(TelegramNotification).where(
                        TelegramNotification.org_id == org_id,
                        TelegramNotification.kind == "org_rejected",
                    )
                )
            )
            .scalars()
            .all()
        )
    assert len(rows) == 1
    assert int(rows[0].telegram_id) == 950101
    assert rows[0].buttons == []
    assert "отклонена" in rows[0].text

    # Демо-организация изолирована и не участвует в одобрении.
    demo = await client.post("/api/panel/auth/demo")
    assert demo.status_code == 200
    demo_token = demo.json()["token"]
    demo_org_id = int(demo.json()["org"]["id"])
    assert demo.json()["org"]["status"] == "demo"
    demo_create = await client.post(
        "/api/panel/organizations",
        headers=_auth(demo_token),
        json={"name": "Демо не должна"},
    )
    assert demo_create.status_code == 403
    assert demo_create.json()["detail"] == "Демо-организация не может создавать организации"
    demo_decision = await client.post(
        f"/api/panel/superadmin/organizations/{demo_org_id}/decision",
        headers=_auth(admin_token),
        json={"decision": "approve"},
    )
    assert demo_decision.status_code == 409

    # Существующие approved/rejected статусы сохраняются и не пересматриваются.
    async with get_session_factory()() as session:
        old_approved = Organization(
            name="Старая одобренная",
            slug="old-approved-onboarding",
            status="approved",
            owner_user_id=owner_user_id,
        )
        old_rejected = Organization(
            name="Старая отклонённая",
            slug="old-rejected-onboarding",
            status="rejected",
            owner_user_id=owner_user_id,
        )
        session.add_all([old_approved, old_rejected])
        await session.commit()
        approved_id = old_approved.id
        rejected_id = old_rejected.id

    for old_id in (approved_id, rejected_id):
        stale = await client.post(
            f"/api/panel/superadmin/organizations/{old_id}/decision",
            headers=_auth(admin_token),
            json={"decision": "approve"},
        )
        assert stale.status_code == 409
    async with get_session_factory()() as session:
        assert (await session.get_one(Organization, approved_id)).status == "approved"
        assert (await session.get_one(Organization, rejected_id)).status == "rejected"
        assert (await session.get_one(Organization, demo_org_id)).status == "demo"

    # Уведомление админу отменяется, если allowlist изменился до доставки.
    monkeypatch.setattr(settings, "superadmin_telegram_ids", "950002")
    await _register(client, email="cancel-owner@example.com", org_name="Отмена PII")
    async with get_session_factory()() as session:
        cancel_rows = list(
            (
                await session.execute(
                    select(TelegramNotification).where(
                        TelegramNotification.kind == "org_pending",
                        TelegramNotification.telegram_id == 950001,
                        TelegramNotification.status == "pending",
                    )
                )
            )
            .scalars()
            .all()
        )
    assert cancel_rows
    pending = await client.get("/internal/notifications/pending", headers=INTERNAL_HEADERS)
    assert pending.status_code == 200
    assert all(item["telegram_id"] != 950001 for item in pending.json()["items"])
    async with get_session_factory()() as session:
        updated = await session.get(TelegramNotification, cancel_rows[0].id)
        assert updated is not None
        assert updated.status == "cancelled"
