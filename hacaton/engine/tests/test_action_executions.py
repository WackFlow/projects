"""Тесты Stage 4: журнал action_executions, изоляция организаций и админ-команды."""

from __future__ import annotations

from typing import Any

from httpx import AsyncClient

from app.db import get_session_factory
from app.models.entities import Strike
from tests.conftest import INTERNAL_HEADERS, approve_test_org, provision_groups


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register_org(
    client: AsyncClient, *, email: str, org_name: str
) -> tuple[str, dict[str, Any]]:
    response = await client.post(
        "/api/panel/auth/register",
        json={
            "email": email,
            "password": "test" + "-pass-" + "12345",
            "name": org_name,
            "org_name": org_name,
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()
    await approve_test_org(data["org"]["id"])
    return data["token"], data


async def _create_key(client: AsyncClient, token: str, name: str = "k") -> str:
    response = await client.post("/api/panel/api-keys", headers=_auth(token), json={"name": name})
    assert response.status_code == 200, response.text
    return response.json()["api_key"]


def _event(
    text: str,
    *,
    mid: str,
    chat_ext: str,
    etype: str = "message",
    user_id: str = "u1",
    username: str = "user1",
) -> dict[str, Any]:
    return {
        "type": etype,
        "platform": "telegram",
        "chat": {"external_id": chat_ext, "title": "Тестовый чат"},
        "user": {"id": user_id, "username": username},
        "message": {"id": mid, "text": text},
    }


async def _bootstrap_chat(
    client: AsyncClient,
    *,
    email: str,
    org_name: str,
    chat_ext: str,
    need_incident: bool = False,
) -> tuple[str, dict[str, Any], str, dict[str, Any], int | None]:
    token, data = await _register_org(client, email=email, org_name=org_name)
    await provision_groups(data["org"]["id"], chat_ext, title="Тестовый чат")
    api_key = await _create_key(client, token)
    benign = await client.post(
        "/api/v1/ingest",
        headers={"X-API-Key": api_key},
        json=_event("Доброе утро, друзья!", mid="setup-1", chat_ext=chat_ext),
    )
    assert benign.status_code == 200, benign.text
    chats = await client.get("/api/panel/chats", headers=_auth(token))
    assert chats.status_code == 200, chats.text
    chat = next(item for item in chats.json()["items"] if item["external_id"] == chat_ext)
    incident_id: int | None = None
    if need_incident:
        bad = await client.post(
            "/api/v1/ingest",
            headers={"X-API-Key": api_key},
            json=_event(
                "Служба безопасности банка: сообщите код из СМС",
                mid="violation-1",
                chat_ext=chat_ext,
                user_id="u-bad",
                username="baduser",
            ),
        )
        assert bad.status_code == 200, bad.text
        payload = bad.json()
        assert payload["incident_id"]
        incident_id = int(payload["incident_id"])
    return token, data, api_key, chat, incident_id


def _execution_item(
    *,
    external_chat_id: str,
    incident_id: int | None,
    action_type: str,
    ok: bool,
    index: int = 0,
    message_id: str = "violation-1",
) -> dict[str, Any]:
    if ok:
        detail = ""
        error_type = ""
        error_code = None
    else:
        detail = "Bad Request: not enough rights"
        error_type = "TelegramBadRequest"
        error_code = 400
    return {
        "platform": "telegram",
        "external_chat_id": external_chat_id,
        "incident_id": incident_id,
        "message_id": message_id,
        "action_type": action_type,
        "verdict": {
            "source": "event",
            "verdict": "block",
            "action": "delete",
            "score": 91,
            "category": "PHISHING",
            "categories": ["PHISHING"],
            "layer": "L1",
            "explanation": "фишинговая ссылка",
            "incident_id": incident_id,
            "requires_manual_review": False,
        },
        "attempt": {
            "type": action_type,
            "payload": {
                "type": action_type,
                "message_id": message_id,
                "user_id": "u-bad",
            },
            "chat_id": external_chat_id,
            "index": index,
            "attempted": True,
        },
        "result": {
            "ok": ok,
            "detail": detail,
            "error_type": error_type,
            "error_code": error_code,
        },
    }


async def test_incident_strike_needs_success_and_cannot_replay(client: AsyncClient) -> None:
    _, _, _, chat, incident_id = await _bootstrap_chat(
        client,
        email="pending@example.com",
        org_name="Pending",
        chat_ext="-8100",
        need_incident=True,
    )
    assert incident_id is not None
    async with get_session_factory().begin() as session:
        strike = Strike(
            chat_id=chat["id"],
            incident_id=incident_id,
            platform_user_id="u-bad",
            kind="ban",
            active=False,
        )
        session.add(strike)
        await session.flush()
        strike_id = strike.id
    for ok, expected in [(False, False), (True, True), (True, False)]:
        item = _execution_item(
            external_chat_id="-8100", incident_id=incident_id, action_type="ban", ok=ok
        )
        item["attempt"]["payload"]["params"] = {"pending_strike_id": strike_id}
        result = await client.post(
            "/internal/action-results", headers=INTERNAL_HEADERS, json={"items": [item]}
        )
        assert result.status_code == 200
        async with get_session_factory().begin() as session:
            row = await session.get(Strike, strike_id)
            assert row and row.active is expected
            row.active = False


async def test_action_results_record_and_list_executions(client: AsyncClient) -> None:
    token, _data, _api_key, chat, incident_id = await _bootstrap_chat(
        client,
        email="exec@example.com",
        org_name="Exec Org",
        chat_ext="-8001",
        need_incident=True,
    )
    assert incident_id is not None
    chat_ext = "-8001"
    items = [
        _execution_item(
            external_chat_id=chat_ext,
            incident_id=incident_id,
            action_type="delete_message",
            ok=True,
            index=0,
        ),
        _execution_item(
            external_chat_id=chat_ext,
            incident_id=incident_id,
            action_type="mute",
            ok=False,
            index=1,
        ),
    ]
    response = await client.post(
        "/internal/action-results",
        headers=INTERNAL_HEADERS,
        json={"items": items},
    )
    assert response.status_code == 200, response.text
    recorded = response.json()
    assert recorded["ok"] is True
    assert recorded["recorded"] == 2
    assert len(recorded["ids"]) == 2

    listed = await client.get(
        f"/api/panel/incidents/{incident_id}/executions", headers=_auth(token)
    )
    assert listed.status_code == 200, listed.text
    payload = listed.json()
    assert payload["incident_id"] == incident_id
    executions = payload["items"]
    assert len(executions) == 2
    assert [item["action_type"] for item in executions] == ["delete_message", "mute"]

    first = executions[0]
    assert first["id"] == recorded["ids"][0]
    assert first["chat_id"] == int(chat["id"])
    assert first["platform"] == "telegram"
    assert first["external_chat_id"] == chat_ext
    assert first["message_id"] == "violation-1"
    assert first["verdict"] == items[0]["verdict"]
    assert first["attempt"] == items[0]["attempt"]
    assert first["result"] == items[0]["result"]
    assert first["verdict"]["source"] == "event"
    assert first["verdict"]["verdict"] == "block"
    assert first["verdict"]["incident_id"] == incident_id
    assert first["attempt"]["type"] == "delete_message"
    assert first["attempt"]["attempted"] is True
    assert first["result"]["ok"] is True
    assert first["ok"] is True
    assert first["created_at"]

    second = executions[1]
    assert second["action_type"] == "mute"
    assert second["result"]["ok"] is False
    assert second["result"]["error_type"] == "TelegramBadRequest"
    assert second["result"]["error_code"] == 400
    assert "not enough rights" in second["result"]["detail"]
    assert second["ok"] is False

    empty = await client.post(
        "/internal/action-results",
        headers=INTERNAL_HEADERS,
        json={"items": []},
    )
    assert empty.status_code == 200
    assert empty.json() == {"ok": True, "recorded": 0, "ids": []}


async def test_action_results_and_executions_404_and_org_isolation(client: AsyncClient) -> None:
    token_a, _data_a, _key_a, _chat_a, incident_a = await _bootstrap_chat(
        client,
        email="orga-exec@example.com",
        org_name="Org A Exec",
        chat_ext="-8011",
        need_incident=True,
    )
    token_b, _data_b, _key_b, _chat_b, incident_b = await _bootstrap_chat(
        client,
        email="orgb-exec@example.com",
        org_name="Org B Exec",
        chat_ext="-8012",
        need_incident=True,
    )
    assert incident_a is not None and incident_b is not None

    missing_chat = await client.post(
        "/internal/action-results",
        headers=INTERNAL_HEADERS,
        json={
            "items": [
                _execution_item(
                    external_chat_id="-no-such-chat",
                    incident_id=None,
                    action_type="delete_message",
                    ok=True,
                )
            ]
        },
    )
    assert missing_chat.status_code == 404, missing_chat.text

    foreign_incident = await client.post(
        "/internal/action-results",
        headers=INTERNAL_HEADERS,
        json={
            "items": [
                _execution_item(
                    external_chat_id="-8011",
                    incident_id=incident_b,
                    action_type="delete_message",
                    ok=True,
                )
            ]
        },
    )
    assert foreign_incident.status_code == 404, foreign_incident.text

    missing_incident = await client.post(
        "/internal/action-results",
        headers=INTERNAL_HEADERS,
        json={
            "items": [
                _execution_item(
                    external_chat_id="-8011",
                    incident_id=999999,
                    action_type="delete_message",
                    ok=True,
                )
            ]
        },
    )
    assert missing_incident.status_code == 404, missing_incident.text

    partial = await client.post(
        "/internal/action-results",
        headers=INTERNAL_HEADERS,
        json={
            "items": [
                _execution_item(
                    external_chat_id="-8011",
                    incident_id=incident_a,
                    action_type="delete_message",
                    ok=True,
                ),
                _execution_item(
                    external_chat_id="-8011",
                    incident_id=incident_b,
                    action_type="warn",
                    ok=True,
                    index=1,
                ),
            ]
        },
    )
    assert partial.status_code == 404, partial.text

    list_a = await client.get(
        f"/api/panel/incidents/{incident_a}/executions", headers=_auth(token_a)
    )
    assert list_a.status_code == 200
    assert list_a.json()["items"] == []
    assert (
        await client.get(f"/api/panel/incidents/{incident_a}/executions", headers=_auth(token_b))
    ).status_code == 404
    assert (
        await client.get(f"/api/panel/incidents/{incident_b}/executions", headers=_auth(token_a))
    ).status_code == 404
    assert (
        await client.get("/api/panel/incidents/999999/executions", headers=_auth(token_a))
    ).status_code == 404

    valid_b = await client.post(
        "/internal/action-results",
        headers=INTERNAL_HEADERS,
        json={
            "items": [
                _execution_item(
                    external_chat_id="-8012",
                    incident_id=incident_b,
                    action_type="delete_message",
                    ok=True,
                )
            ]
        },
    )
    assert valid_b.status_code == 200, valid_b.text
    assert valid_b.json()["recorded"] == 1
    assert (
        await client.get(f"/api/panel/incidents/{incident_b}/executions", headers=_auth(token_b))
    ).json()["items"][0]["action_type"] == "delete_message"


async def test_commands_require_admin_for_mode_and_rules_and_resolve_username(
    client: AsyncClient,
) -> None:
    token, _data, _api_key, chat, _incident = await _bootstrap_chat(
        client,
        email="cmds@example.com",
        org_name="Cmds Org",
        chat_ext="-8021",
    )
    chat_id = int(chat["id"])
    base: dict[str, Any] = {
        "platform": "telegram",
        "chat": {"external_id": "-8021", "title": "Тестовый чат"},
        "actor": {"id": "777", "username": "guest", "name": "Гость", "is_admin": False},
    }
    before = await client.get("/api/panel/chats", headers=_auth(token))
    before_chat = next(item for item in before.json()["items"] if item["id"] == chat_id)
    mode_before = before_chat["mode"]

    non_admin_mode = await client.post(
        "/internal/commands",
        headers=INTERNAL_HEADERS,
        json={**base, "command": "mode", "args": ["auto"]},
    )
    assert non_admin_mode.status_code == 200, non_admin_mode.text
    mode_payload = non_admin_mode.json()
    assert mode_payload["ok"] is False
    assert "Недостаточно прав" in str(mode_payload["error"] or mode_payload["text"])

    non_admin_rules = await client.post(
        "/internal/commands",
        headers=INTERNAL_HEADERS,
        json={**base, "command": "rules", "meta": {"text": "Не шуметь"}},
    )
    assert non_admin_rules.status_code == 200, non_admin_rules.text
    rules_payload = non_admin_rules.json()
    assert rules_payload["ok"] is False
    assert "Недостаточно прав" in str(rules_payload["error"] or rules_payload["text"])

    after_non_admin = await client.get("/api/panel/chats", headers=_auth(token))
    after_chat = next(item for item in after_non_admin.json()["items"] if item["id"] == chat_id)
    assert after_chat["mode"] == mode_before

    admin = {**base, "actor": {"id": "777", "username": "owner", "is_admin": True}}
    admin_mode = await client.post(
        "/internal/commands",
        headers=INTERNAL_HEADERS,
        json={**admin, "command": "mode", "args": ["auto"]},
    )
    assert admin_mode.status_code == 200, admin_mode.text
    assert admin_mode.json()["ok"] is True
    assert "auto" in admin_mode.json()["text"]

    admin_rules = await client.post(
        "/internal/commands",
        headers=INTERNAL_HEADERS,
        json={**admin, "command": "rules", "meta": {"text": "Не шуметь"}},
    )
    assert admin_rules.status_code == 200, admin_rules.text
    assert admin_rules.json()["ok"] is True

    unknown_username = await client.post(
        "/internal/commands",
        headers=INTERNAL_HEADERS,
        json={
            **admin,
            "command": "warn",
            "target": {"username": "ghost_user"},
            "reason": "флуд",
        },
    )
    assert unknown_username.status_code == 200, unknown_username.text
    unknown_payload = unknown_username.json()
    assert unknown_payload["ok"] is False
    message = str(unknown_payload["error"] or unknown_payload["text"])
    assert "@ghost_user" in message
    assert "не найден" in message
    assert unknown_payload["actions"] == []

    known_username = await client.post(
        "/internal/commands",
        headers=INTERNAL_HEADERS,
        json={
            **admin,
            "command": "warn",
            "target": {"username": "user1"},
            "reason": "флуд",
        },
    )
    assert known_username.status_code == 200, known_username.text
    assert known_username.json()["ok"] is True
    assert any(action["type"] == "warn" for action in known_username.json()["actions"])
