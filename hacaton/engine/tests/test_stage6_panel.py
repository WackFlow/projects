"""Тесты Этапа 6: панель заявок/аудитории, массовые подтверждения, экспорт, action queue."""

from __future__ import annotations

import csv
import io
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from httpx import AsyncClient
from sqlalchemy import select

from app.db import get_session_factory
from app.models.entities import (
    ActionExecution,
    AudienceEvent,
    Chat,
    ChatSettings,
    JoinRequest,
)
from tests.conftest import INTERNAL_HEADERS, approve_test_org, provision_groups


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(
    client: AsyncClient, *, email: str | None = None, org_name: str = "Stage6 Panel"
) -> tuple[str, dict[str, Any]]:
    response = await client.post(
        "/api/panel/auth/register",
        json={
            "email": email or f"panel-{secrets.token_hex(4)}@example.com",
            "password": "panel-pass-12345",
            "name": "Panel",
            "org_name": org_name,
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()
    await approve_test_org(data["org"]["id"])
    return data["token"], data


async def _setup_chat(client: AsyncClient, chat_ext: str) -> tuple[str, str, int, int]:
    token, data = await _register(client)
    await provision_groups(data["org"]["id"], chat_ext, title="Чат Панели")
    key_response = await client.post(
        "/api/panel/api-keys", headers=_auth(token), json={"name": "k"}
    )
    assert key_response.status_code == 200, key_response.text
    api_key = key_response.json()["api_key"]
    setup = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": api_key},
        json={
            "type": "message",
            "platform": "telegram",
            "chat": {"external_id": chat_ext, "title": "Чат Панели"},
            "user": {"id": "1", "username": "setup"},
            "message": {"id": "setup-1", "text": "Доброе утро, друзья!"},
        },
    )
    assert setup.status_code == 200, setup.text
    chats = await client.get("/api/panel/chats", headers=_auth(token))
    chat = next(item for item in chats.json()["items"] if item["external_id"] == chat_ext)
    return token, api_key, int(chat["id"]), int(data["org"]["id"])


async def _patch_chat(
    client: AsyncClient, token: str, chat_id: int, settings: dict[str, Any]
) -> dict[str, Any]:
    response = await client.patch(
        f"/api/panel/chats/{chat_id}", headers=_auth(token), json={"settings": settings}
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _event(
    client: AsyncClient, payload: dict[str, Any], *, api_key: str | None = None
) -> dict[str, Any]:
    if api_key is not None:
        response = await client.post("/api/v1/ingest", headers={"X-API-Key": api_key}, json=payload)
    else:
        response = await client.post("/internal/events", headers=INTERNAL_HEADERS, json=payload)
    assert response.status_code == 200, response.text
    return response.json()


async def _join_request(
    client: AsyncClient,
    chat_ext: str,
    user_id: str,
    *,
    username: str | None = None,
    name: str | None = None,
    is_premium: bool = False,
    invite_link: str | None = None,
    via_folder: bool = False,
) -> dict[str, Any]:
    user: dict[str, Any] = {"id": user_id, "is_premium": is_premium}
    if username is not None:
        user["username"] = username
    if name is not None:
        user["name"] = name
    payload: dict[str, Any] = {
        "type": "chat_join_request",
        "platform": "telegram",
        "chat": {"external_id": chat_ext},
        "user": user,
    }
    if invite_link is not None:
        payload["invite_link"] = invite_link
    if via_folder:
        payload["via_chat_folder_invite_link"] = True
    return await _event(client, payload)


async def _join(
    client: AsyncClient,
    chat_ext: str,
    user_id: str,
    *,
    username: str | None = None,
    name: str | None = None,
    is_premium: bool = False,
    invite_link: str | None = None,
    via_folder: bool = False,
) -> dict[str, Any]:
    user: dict[str, Any] = {"id": user_id, "is_premium": is_premium}
    if username is not None:
        user["username"] = username
    if name is not None:
        user["name"] = name
    payload: dict[str, Any] = {
        "type": "join",
        "platform": "telegram",
        "chat": {"external_id": chat_ext},
        "user": user,
    }
    if invite_link is not None:
        payload["invite_link"] = invite_link
    if via_folder:
        payload["via_chat_folder_invite_link"] = True
    return await _event(client, payload)


async def test_panel_requests_single_bulk_and_org_isolation(client: AsyncClient) -> None:
    ext = "-62001"
    token, _api_key, chat_id, _org_id = await _setup_chat(client, ext)
    await _patch_chat(client, token, chat_id, {"join_requests": {"mode": "manual"}})

    r1 = await _join_request(
        client,
        ext,
        "600",
        username="clean1",
        name="CleanOne",
        is_premium=True,
        invite_link="https://t.me/+linkA",
    )
    r2 = await _join_request(client, ext, "8000000006", invite_link="https://t.me/+linkA")
    r3 = await _join_request(
        client,
        ext,
        "601",
        username="clean2",
        name="CleanTwo",
        is_premium=True,
        invite_link="https://t.me/+linkB",
    )
    id1 = int(r1["trace"]["L0"]["request_id"])
    id2 = int(r2["trace"]["L0"]["request_id"])
    id3 = int(r3["trace"]["L0"]["request_id"])

    listed = await client.get(
        "/api/panel/requests", headers=_auth(token), params={"chat_id": chat_id}
    )
    assert listed.status_code == 200, listed.text
    data = listed.json()
    assert data["total"] == 3
    assert data["settings"]["mode"] == "manual"
    assert data["settings"]["delay_minutes"] == 5
    assert data["settings"]["medium_threshold"] == 40
    assert data["settings"]["high_threshold"] == 70
    item = next(row for row in data["items"] if row["id"] == id1)
    assert item["external_chat_id"] == ext
    assert item["user_id"] == "600"
    assert item["username"] == "clean1"
    assert item["invite_link"] == "https://t.me/+linkA"
    assert item["status"] == "pending"
    assert item["mode"] == "manual"
    assert isinstance(item["risk_factors"], list)
    assert item["created_at"] and item["expires_at"]

    approved = await client.post(f"/api/panel/requests/{id1}/approve", headers=_auth(token))
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"
    approved_exec = approved.json()["execution_id"]

    rejected = await client.post(f"/api/panel/requests/{id2}/reject", headers=_auth(token))
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] == "rejected"

    # org isolation
    token_b, _ = await _register(client, email="other-panel@example.com", org_name="Other")
    foreign_list = await client.get(
        "/api/panel/requests", headers=_auth(token_b), params={"chat_id": chat_id}
    )
    assert foreign_list.status_code == 404
    foreign_approve = await client.post(
        f"/api/panel/requests/{id3}/approve", headers=_auth(token_b)
    )
    assert foreign_approve.status_code == 404
    own_list = await client.get("/api/panel/requests", headers=_auth(token_b))
    assert own_list.status_code == 200 and own_list.json()["total"] == 0

    # bulk reject_selected требует подтверждения.
    preview = await client.post(
        "/api/panel/requests/bulk-preview",
        headers=_auth(token),
        json={"action": "reject_selected", "chat_id": chat_id, "request_ids": [id3]},
    )
    assert preview.status_code == 200, preview.text
    preview_data = preview.json()
    assert preview_data["count"] == 1
    assert preview_data["expires_in"] == 120
    assert preview_data["preview"][0]["id"] == id3
    bulk_token = preview_data["confirmation_token"]

    no_token = await client.post(
        "/api/panel/requests/bulk",
        headers=_auth(token),
        json={"action": "reject_selected", "chat_id": chat_id, "request_ids": [id3]},
    )
    assert no_token.status_code == 400
    assert "Требуется подтверждение" in no_token.json()["detail"]
    async with get_session_factory()() as session:
        assert (await session.get_one(JoinRequest, id3)).status == "pending"

    bad_token = await client.post(
        "/api/panel/requests/bulk",
        headers=_auth(token),
        json={
            "action": "reject_selected",
            "chat_id": chat_id,
            "request_ids": [id3],
            "confirmation_token": "wrong-token",
        },
    )
    assert bad_token.status_code == 400

    applied = await client.post(
        "/api/panel/requests/bulk",
        headers=_auth(token),
        json={
            "action": "reject_selected",
            "chat_id": chat_id,
            "request_ids": [id3],
            "confirmation_token": bulk_token,
        },
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["ok"] is True
    assert applied.json()["processed"] == 1
    reject_exec = applied.json()["execution_ids"][0]
    async with get_session_factory()() as session:
        assert (await session.get_one(JoinRequest, id3)).status == "rejected"
        for execution_id, action_type, user_id in (
            (approved_exec, "approve_join_request", "600"),
            (reject_exec, "decline_join_request", "601"),
        ):
            row = await session.get(ActionExecution, execution_id)
            assert row is not None
            assert row.ok is False
            assert row.result["pending"] is True
            assert row.attempt["payload"]["type"] == action_type
            assert row.attempt["payload"]["user_id"] == user_id

    reuse = await client.post(
        "/api/panel/requests/bulk",
        headers=_auth(token),
        json={
            "action": "reject_selected",
            "chat_id": chat_id,
            "request_ids": [id3],
            "confirmation_token": bulk_token,
        },
    )
    assert reuse.status_code == 400

    # approve_clean: только risk < medium_threshold.
    r4 = await _join_request(
        client,
        ext,
        "602",
        username="clean4",
        name="CleanFour",
        is_premium=True,
        invite_link="https://t.me/+linkC",
    )
    r5 = await _join_request(client, ext, "8000000007", invite_link="https://t.me/+linkC")
    id4 = int(r4["trace"]["L0"]["request_id"])
    id5 = int(r5["trace"]["L0"]["request_id"])
    clean_preview = await client.post(
        "/api/panel/requests/bulk-preview",
        headers=_auth(token),
        json={"action": "approve_clean", "chat_id": chat_id},
    )
    assert clean_preview.status_code == 200, clean_preview.text
    clean_data = clean_preview.json()
    assert clean_data["count"] == 1
    assert clean_data["preview"][0]["id"] == id4
    assert id5 not in [item["id"] for item in clean_data["preview"]]
    clean_apply = await client.post(
        "/api/panel/requests/bulk",
        headers=_auth(token),
        json={
            "action": "approve_clean",
            "chat_id": chat_id,
            "confirmation_token": clean_data["confirmation_token"],
        },
    )
    assert clean_apply.status_code == 200, clean_apply.text
    assert clean_apply.json()["processed"] == 1
    async with get_session_factory()() as session:
        assert (await session.get_one(JoinRequest, id4)).status == "approved"
        assert (await session.get_one(JoinRequest, id5)).status == "pending"

    # reject_by_link.
    id6 = int(
        (
            await _join_request(
                client,
                ext,
                "603",
                username="clean6",
                name="CleanSix",
                is_premium=True,
                invite_link="https://t.me/+linkD",
            )
        )["trace"]["L0"]["request_id"]
    )
    link_preview = await client.post(
        "/api/panel/requests/bulk-preview",
        headers=_auth(token),
        json={"action": "reject_by_link", "chat_id": chat_id, "invite_link": "https://t.me/+linkD"},
    )
    assert link_preview.status_code == 200, link_preview.text
    assert link_preview.json()["count"] == 1
    link_token = link_preview.json()["confirmation_token"]
    wrong_action = await client.post(
        "/api/panel/requests/bulk",
        headers=_auth(token),
        json={
            "action": "approve_clean",
            "chat_id": chat_id,
            "confirmation_token": link_token,
        },
    )
    assert wrong_action.status_code == 400
    link_apply = await client.post(
        "/api/panel/requests/bulk",
        headers=_auth(token),
        json={
            "action": "reject_by_link",
            "chat_id": chat_id,
            "invite_link": "https://t.me/+linkD",
            "confirmation_token": link_token,
        },
    )
    assert link_apply.status_code == 200, link_apply.text
    assert link_apply.json()["processed"] == 1
    async with get_session_factory()() as session:
        assert (await session.get_one(JoinRequest, id6)).status == "rejected"


async def test_panel_audience_rollback_export_and_demo(client: AsyncClient) -> None:
    ext = "-62002"
    token, api_key, chat_id, org_id = await _setup_chat(client, ext)
    await _join(
        client,
        ext,
        "700",
        username="wave1",
        name="WaveOne",
        is_premium=True,
        invite_link="https://t.me/+wave",
    )
    await _join(
        client,
        ext,
        "701",
        username="wave2",
        name="WaveTwo",
        is_premium=True,
        invite_link="https://t.me/+wave",
    )
    await _join(client, ext, "8000000008", invite_link="https://t.me/+other")

    audience = await client.get(
        "/api/panel/audience",
        headers=_auth(token),
        params={"chat_id": chat_id, "days": 7},
    )
    assert audience.status_code == 200, audience.text
    data = audience.json()
    assert data["total"] >= 3
    assert "Telegram Bot API" in data["note"]
    sample = next(item for item in data["items"] if item["user_id"] == "700")
    assert sample["chat_id"] == chat_id
    assert sample["external_chat_id"] == ext
    assert sample["invite_link"] == "https://t.me/+wave"
    assert sample["event_type"] == "join"
    assert sample["joined_at"]
    wave_agg = next(
        item for item in data["invite_links"] if item["invite_link"] == "https://t.me/+wave"
    )
    assert wave_agg["joins"] == 2
    assert wave_agg["suspicious"] == 0
    assert wave_agg["last_join_at"]
    other_agg = next(
        item for item in data["invite_links"] if item["invite_link"] == "https://t.me/+other"
    )
    assert other_agg["suspicious"] >= 1
    assert data["antiraid"]["active"] is False
    assert data["antiraid"]["lockdown"] is False
    assert data["antiraid"]["ro_until"] is None
    assert data["antiraid"]["threshold"] >= 1
    assert "joins_last_minute" in data["antiraid"]

    # rollback: preview + token + apply.
    preview = await client.post(
        "/api/panel/audience/rollback-preview",
        headers=_auth(token),
        json={"chat_id": chat_id, "invite_link": "https://t.me/+wave", "window_minutes": 15},
    )
    assert preview.status_code == 200, preview.text
    preview_data = preview.json()
    assert preview_data["count"] == 2
    assert preview_data["window_minutes"] == 15
    assert preview_data["invite_link"] == "https://t.me/+wave"
    assert len(preview_data["preview"]) == 2
    assert preview_data["preview"][0]["user_id"] in {"700", "701"}
    rollback_token = preview_data["confirmation_token"]

    no_token = await client.post(
        "/api/panel/audience/rollback",
        headers=_auth(token),
        json={"chat_id": chat_id, "invite_link": "https://t.me/+wave", "window_minutes": 15},
    )
    assert no_token.status_code == 400
    assert "Требуется подтверждение" in no_token.json()["detail"]
    mismatch = await client.post(
        "/api/panel/audience/rollback",
        headers=_auth(token),
        json={
            "chat_id": chat_id,
            "invite_link": "https://t.me/+different",
            "window_minutes": 15,
            "confirmation_token": rollback_token,
        },
    )
    assert mismatch.status_code == 400
    applied = await client.post(
        "/api/panel/audience/rollback",
        headers=_auth(token),
        json={
            "chat_id": chat_id,
            "invite_link": "https://t.me/+wave",
            "window_minutes": 15,
            "confirmation_token": rollback_token,
        },
    )
    assert applied.status_code == 200, applied.text
    applied_data = applied.json()
    assert applied_data["ok"] is True
    assert applied_data["rolled_back"] == 2
    assert applied_data["executions"] == 2
    assert len(applied_data["execution_ids"]) == 2
    async with get_session_factory()() as session:
        events = list(
            (
                await session.execute(
                    select(AudienceEvent).where(AudienceEvent.invite_link == "https://t.me/+wave")
                )
            )
            .scalars()
            .all()
        )
        assert len(events) == 2
        assert all(row.rolled_back_at is not None for row in events)
        assert all(row.status == "rolled_back" for row in events)
        for execution_id in applied_data["execution_ids"]:
            execution = await session.get(ActionExecution, execution_id)
            assert execution is not None
            assert execution.action_type == "kick"
            assert execution.attempt["payload"]["type"] == "kick"
            assert execution.verdict["source"] == "rollback_wave"
            assert execution.attempt["source"] == "rollback_wave"
            assert execution.attempt["event_ids"]
    reuse = await client.post(
        "/api/panel/audience/rollback",
        headers=_auth(token),
        json={
            "chat_id": chat_id,
            "invite_link": "https://t.me/+wave",
            "window_minutes": 15,
            "confirmation_token": rollback_token,
        },
    )
    assert reuse.status_code == 400

    after = await client.get(
        "/api/panel/audience", headers=_auth(token), params={"chat_id": chat_id}
    )
    rolled = [item for item in after.json()["items"] if item["user_id"] in {"700", "701"}]
    assert all(item["rolled_back_at"] for item in rolled)

    # Экспорт CSV/JSON.
    csv_resp = await client.get(
        "/api/panel/audience/export",
        headers=_auth(token),
        params={"format": "csv", "kind": "audience", "chat_id": chat_id, "days": 7},
    )
    assert csv_resp.status_code == 200, csv_resp.text
    assert csv_resp.headers["content-type"].startswith("text/csv")
    assert "charset=utf-8" in csv_resp.headers["content-type"]
    assert "attachment" in csv_resp.headers["content-disposition"]
    reader = csv.DictReader(io.StringIO(csv_resp.text))
    assert reader.fieldnames == [
        "joined_at",
        "chat",
        "user_id",
        "username",
        "invite_link",
        "event_type",
        "risk_score",
        "status",
        "rolled_back_at",
    ]
    csv_rows = list(reader)
    assert len(csv_rows) >= 3
    assert any(row["user_id"] == "700" for row in csv_rows)

    bad = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": api_key},
        json={
            "type": "message",
            "platform": "telegram",
            "chat": {"external_id": ext},
            "user": {"id": "999", "username": "bad"},
            "message": {"id": "bad-1", "text": "Служба безопасности банка: сообщите код из СМС"},
        },
    )
    assert bad.status_code == 200, bad.text
    incidents_json = await client.get(
        "/api/panel/audience/export",
        headers=_auth(token),
        params={"format": "json", "kind": "incidents", "chat_id": chat_id, "days": 7},
    )
    assert incidents_json.status_code == 200, incidents_json.text
    payload = incidents_json.json()
    assert payload["note"] == (
        "Telegram Bot API не отдаёт исторических подписчиков до подключения бота — "
        "доступны только события после подключения."
    )
    assert payload["items"]
    incident_row = payload["items"][0]
    assert set(incident_row) >= {
        "created_at",
        "id",
        "chat",
        "user_id",
        "username",
        "category",
        "verdict",
        "score",
        "action_taken",
        "status",
    }

    # Изоляция организаций и демо.
    token_b, _ = await _register(client, email="other-audience@example.com", org_name="Other A")
    foreign = await client.get(
        "/api/panel/audience/export",
        headers=_auth(token_b),
        params={"format": "json", "kind": "audience", "chat_id": chat_id},
    )
    assert foreign.status_code == 404
    demo = await client.post("/api/panel/auth/demo")
    assert demo.status_code == 200
    demo_token = demo.json()["token"]
    demo_forbidden = await client.post(
        "/api/panel/requests/bulk-preview",
        headers=_auth(demo_token),
        json={"action": "approve_clean"},
    )
    assert demo_forbidden.status_code == 403
    demo_rollback = await client.post(
        "/api/panel/audience/rollback-preview",
        headers=_auth(demo_token),
        json={"chat_id": chat_id},
    )
    assert demo_rollback.status_code == 403
    demo_export = await client.get(
        "/api/panel/audience/export",
        headers=_auth(demo_token),
        params={"format": "json", "kind": "audience"},
    )
    assert demo_export.status_code == 200


async def test_panel_chat_settings_lols_and_policy_snapshot(client: AsyncClient) -> None:
    ext = "-62003"
    token, _api_key, chat_id, _org_id = await _setup_chat(client, ext)
    chat_resp = await client.get(f"/api/panel/chats/{chat_id}", headers=_auth(token))
    assert chat_resp.status_code == 200
    assert chat_resp.json()["mode"] == "review"
    settings = chat_resp.json()["settings"]
    assert settings["content_filters"]["forwards"] is False
    assert settings["face_control"]["enabled"] is False
    assert settings["face_control"]["captcha_enabled"] is False
    assert settings["face_control"]["block_folder_invites"] is False
    assert settings["face_control"]["medium_threshold"] == 40
    assert settings["face_control"]["high_threshold"] == 70
    assert settings["face_control"]["captcha_timeout_seconds"] == 120
    assert settings["face_control"]["external_providers"] == ["cas"]
    assert settings["antiraid"]["enabled"] is False
    assert settings["join_requests"] == {"mode": "auto", "delay_minutes": 5}
    assert settings["lols_api_key_configured"] is False
    assert settings["ro_until"] is None
    assert "lols_api_key_enc" not in settings
    assert "lols_api_key" not in settings

    secret_key = "lols-secret-stage6-value"
    patch = await client.patch(
        f"/api/panel/chats/{chat_id}",
        headers=_auth(token),
        json={
            "settings": {
                "content_filters": {"forwards": True, "sticker_packs": ["Pack1"]},
                "face_control": {
                    "medium_threshold": 45,
                    "high_threshold": 80,
                    "captcha_timeout_seconds": 90,
                    "external_check_enabled": True,
                    "external_providers": ["cas", "lols"],
                    "lols_api_key": "must-not-be-stored-in-json",
                },
                "join_requests": {"mode": "delayed", "delay_minutes": 10},
                "lols_api_key": secret_key,
            }
        },
    )
    assert patch.status_code == 200, patch.text
    assert secret_key not in patch.text
    body = patch.json()
    st = body["settings"]
    assert st["content_filters"]["forwards"] is True
    assert st["content_filters"]["channel_posts"] is False
    assert st["content_filters"]["sticker_packs"] == ["Pack1"]
    assert st["face_control"]["medium_threshold"] == 45
    assert st["face_control"]["high_threshold"] == 80
    assert st["face_control"]["captcha_timeout_seconds"] == 90
    assert "lols_api_key" not in st["face_control"]
    assert st["join_requests"] == {"mode": "delayed", "delay_minutes": 10}
    assert st["lols_api_key_configured"] is True
    assert "lols_api_key_enc" not in st

    async with get_session_factory()() as session:
        chat_row = await session.get(Chat, chat_id)
        assert chat_row is not None
        st_row = await session.get(ChatSettings, chat_id)
        assert st_row is not None
        assert st_row.lols_api_key_enc
        assert st_row.lols_api_key_enc != secret_key

    policies = await client.get(f"/api/panel/chats/{chat_id}/policies", headers=_auth(token))
    assert policies.status_code == 200
    latest = policies.json()["items"][0]["config"]
    for key in (
        "content_filters",
        "face_control",
        "join_requests",
        "lols_api_key_configured",
        "ro_until",
    ):
        assert key in latest
    assert latest["lols_api_key_configured"] is True
    assert secret_key not in str(latest)
    assert "must-not-be-stored-in-json" not in str(latest)

    cleared = await client.patch(
        f"/api/panel/chats/{chat_id}",
        headers=_auth(token),
        json={"settings": {"lols_api_key": ""}},
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["settings"]["lols_api_key_configured"] is False

    # Валидация.
    invalid_payloads = [
        {"face_control": {"medium_threshold": 90, "high_threshold": 80}},
        {"face_control": {"captcha_timeout_seconds": 5}},
        {"join_requests": {"mode": "unknown"}},
        {"join_requests": {"delay_minutes": -1}},
        {"content_filters": {"forwards": "yes"}},
        {"content_filters": {"sticker_packs": "not-a-list"}},
    ]
    for invalid in invalid_payloads:
        response = await client.patch(
            f"/api/panel/chats/{chat_id}", headers=_auth(token), json={"settings": invalid}
        )
        assert response.status_code == 400, (invalid, response.text)


async def test_action_queue_result_and_maintenance_ro_lift(client: AsyncClient) -> None:
    ext = "-62004"
    token, _api_key, chat_id, _org_id = await _setup_chat(client, ext)
    await _patch_chat(client, token, chat_id, {"join_requests": {"mode": "manual"}})
    created = await _join_request(
        client,
        ext,
        "800",
        username="queueuser",
        name="QueueUser",
        is_premium=True,
    )
    request_id = int(created["trace"]["L0"]["request_id"])
    approved = await client.post(f"/api/panel/requests/{request_id}/approve", headers=_auth(token))
    assert approved.status_code == 200, approved.text
    execution_id = approved.json()["execution_id"]

    queue = await client.get("/internal/action-queue", headers=INTERNAL_HEADERS)
    assert queue.status_code == 200, queue.text
    items = queue.json()["items"]
    item = next(row for row in items if row["id"] == execution_id)
    assert item["chat_id"] == ext
    assert item["chat_db_id"] == chat_id
    assert item["platform"] == "telegram"
    assert item["action"]["type"] == "approve_join_request"
    assert item["action"]["user_id"] == "800"
    assert item["attempt"]["payload"]["type"] == "approve_join_request"
    assert item["verdict"]["source"] == "panel_request"
    assert item["created_at"]
    assert [row["id"] for row in items] == sorted(row["id"] for row in items)

    result = await client.post(
        f"/internal/action-queue/{execution_id}/result",
        headers=INTERNAL_HEADERS,
        json={"ok": True, "detail": "выполнено", "error_type": "", "error_code": None},
    )
    assert result.status_code == 200, result.text
    assert result.json() == {"ok": True, "id": execution_id}
    queue_after = await client.get("/internal/action-queue", headers=INTERNAL_HEADERS)
    assert all(row["id"] != execution_id for row in queue_after.json()["items"])
    async with get_session_factory()() as session:
        row = await session.get(ActionExecution, execution_id)
        assert row is not None
        assert row.ok is True
        assert row.result["pending"] is False
        assert row.result["ok"] is True
        assert row.result["detail"] == "выполнено"
    missing = await client.post(
        "/internal/action-queue/999999/result",
        headers=INTERNAL_HEADERS,
        json={"ok": False},
    )
    assert missing.status_code == 404

    # /ro auto-lift через maintenance.
    async with get_session_factory()() as session:
        st = await session.get(ChatSettings, chat_id)
        assert st is not None
        st.lockdown = True
        st.ro_until = datetime.now(UTC) - timedelta(minutes=1)
        await session.commit()
        chat_row = await session.get(Chat, chat_id)
        assert chat_row is not None
        policy_before = chat_row.policy_version
    maintenance = await client.post("/internal/maintenance/run", headers=INTERNAL_HEADERS)
    assert maintenance.status_code == 200, maintenance.text
    counts = maintenance.json()
    assert counts["ro_lifted"] == 1
    for key in (
        "captcha_expired",
        "delayed_released",
        "delayed_pending",
        "join_requests_expired",
        "ro_lifted",
        "audience_events_purged",
        "join_requests_purged",
        "captcha_challenges_purged",
    ):
        assert key in counts
    async with get_session_factory()() as session:
        st = await session.get(ChatSettings, chat_id)
        assert st is not None
        assert st.lockdown is False
        assert st.ro_until is None
        chat_row = await session.get(Chat, chat_id)
        assert chat_row is not None
        assert chat_row.policy_version > policy_before
    queue_after_lift = await client.get("/internal/action-queue", headers=INTERNAL_HEADERS)
    unrestrict = [
        row
        for row in queue_after_lift.json()["items"]
        if row["action"]["type"] == "unrestrict_chat"
    ]
    assert any(row["action"]["params"].get("readonly") is False for row in unrestrict)
