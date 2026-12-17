"""Тесты Этапа 6: face control, события вступлений/заявок, фильтры контента, команды."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.cache.base import MemoryCache
from app.db import get_session_factory
from app.models.entities import (
    AudienceEvent,
    CaptchaChallenge,
    Chat,
    JoinRequest,
)
from app.services.audience_service import release_delayed_join_requests
from app.services.face_control import (
    ALLOWED_REPUTATION_HOSTS,
    assess_join_risk,
    check_external_reputation,
    estimate_account_age_days,
)
from tests.conftest import INTERNAL_HEADERS, approve_test_org, provision_groups


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(
    client: AsyncClient, email: str = "stage6@example.com"
) -> tuple[str, dict[str, Any]]:
    response = await client.post(
        "/api/panel/auth/register",
        json={
            "email": email,
            "password": "stage6-pass-12345",
            "name": "Stage6",
            "org_name": "Stage 6 Org",
        },
    )
    assert response.status_code == 200, response.text
    data = response.json()
    await approve_test_org(data["org"]["id"])
    return data["token"], data


async def _setup_chat(client: AsyncClient, chat_ext: str = "-61001") -> tuple[str, str, int]:
    token, data = await _register(client, email=f"s6-{secrets.token_hex(4)}@example.com")
    await provision_groups(data["org"]["id"], chat_ext, title="Чат Stage6")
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
            "chat": {"external_id": chat_ext, "title": "Чат Stage6"},
            "user": {"id": "1", "username": "setup"},
            "message": {"id": "setup-1", "text": "Привет всем, доброе утро!"},
        },
    )
    assert setup.status_code == 200, setup.text
    chats = await client.get("/api/panel/chats", headers=_auth(token))
    chat = next(item for item in chats.json()["items"] if item["external_id"] == chat_ext)
    return token, api_key, int(chat["id"])


async def _patch_chat(
    client: AsyncClient,
    token: str,
    chat_id: int,
    *,
    settings: dict[str, Any] | None = None,
    **extra: Any,
) -> dict[str, Any]:
    response = await client.patch(
        f"/api/panel/chats/{chat_id}",
        headers=_auth(token),
        json={"settings": settings or {}, **extra},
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


def _join_event(
    chat_ext: str,
    user_id: str,
    *,
    event_type: str = "join",
    username: str | None = None,
    name: str | None = None,
    is_premium: bool = False,
    invite_link: str | None = None,
    via_folder: bool = False,
    member_status: str | None = None,
) -> dict[str, Any]:
    user: dict[str, Any] = {"id": user_id, "is_premium": is_premium}
    if username is not None:
        user["username"] = username
    if name is not None:
        user["name"] = name
    payload: dict[str, Any] = {
        "type": event_type,
        "platform": "telegram",
        "chat": {"external_id": chat_ext},
        "user": user,
    }
    if invite_link is not None:
        payload["invite_link"] = invite_link
    if via_folder:
        payload["via_chat_folder_invite_link"] = True
    if member_status is not None:
        payload["member_status"] = member_status
    return payload


async def _cmd(
    client: AsyncClient,
    chat_ext: str,
    command: str,
    *,
    actor_id: str = "admin-1",
    target: dict[str, Any] | None = None,
    args: list[str] | None = None,
    meta: dict[str, Any] | None = None,
    quiet: bool = False,
    reason: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "platform": "telegram",
        "chat": {"external_id": chat_ext},
        "actor": {"id": actor_id, "username": "admin", "is_admin": True},
        "command": command,
        "args": args or [],
        "target": target or {},
        "quiet": quiet,
    }
    if meta is not None:
        payload["meta"] = meta
    if reason is not None:
        payload["reason"] = reason
    response = await client.post("/internal/commands", headers=INTERNAL_HEADERS, json=payload)
    assert response.status_code == 200, response.text
    return response.json()


async def _message_event(
    chat_ext: str,
    user_id: str,
    msg_id: str,
    text: str,
    *,
    message_extra: dict[str, Any] | None = None,
    user_extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    message = {"id": msg_id, "text": text, **(message_extra or {})}
    user = {"id": user_id, "username": f"u{user_id}", **(user_extra or {})}
    return {
        "type": "message",
        "platform": "telegram",
        "chat": {"external_id": chat_ext},
        "user": user,
        "message": message,
    }


def test_face_control_unit_helpers() -> None:
    old_age = estimate_account_age_days("100", now=datetime(2026, 12, 15, tzinfo=UTC))
    new_age = estimate_account_age_days("8000000000", now=datetime(2026, 12, 15, tzinfo=UTC))
    assert old_age > new_age >= 0
    assert isinstance(old_age, int)
    from app.services.face_control import name_pattern_score, risk_band

    assert name_pattern_score("admin123") >= 40
    assert name_pattern_score(None) > 0
    assert risk_band(10, {"medium_threshold": 40, "high_threshold": 70}) == "low"
    assert risk_band(50, {"medium_threshold": 40, "high_threshold": 70}) == "medium"
    assert risk_band(80, {"medium_threshold": 40, "high_threshold": 70}) == "high"
    assessment = assess_join_risk(
        {"id": "8000000000", "username": None, "name": None, "is_premium": False},
        face_control={"medium_threshold": 40, "high_threshold": 70},
        now=datetime(2026, 12, 15, tzinfo=UTC),
    )
    assert assessment.band == "medium"
    assert "no_username" in assessment.factors
    assert {"api.cas.chat", "api.lols.bot"} == ALLOWED_REPUTATION_HOSTS


async def test_external_reputation_allowlist_cache_and_fail_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache = MemoryCache()
    scoped = cache.scope(org_id=1, chat_id=2)
    calls: list[tuple[str, dict[str, str]]] = []

    class FakeResponse:
        def __init__(self, status: int, payload: Any) -> None:
            self.status_code = status
            self._payload = payload

        def json(self) -> Any:
            if isinstance(self._payload, Exception):
                raise self._payload
            return self._payload

    async def fake_get(self: Any, url: str, headers: dict[str, str] | None = None) -> Any:
        calls.append((url, headers or {}))
        return FakeResponse(200, {"offender": True})

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)
    result = await check_external_reputation(scoped, "12345", ["cas"])
    assert result.checked is True and result.flagged is True
    assert result["flagged"] is True
    assert len(calls) == 1
    assert calls[0][0].startswith("https://api.cas.chat/v1/check/12345")
    assert await scoped.get("extrep:cas:12345") == {"flagged": True}
    second = await check_external_reputation(scoped, "12345", ["cas"])
    assert second.checked is True and second.flagged is True
    assert len(calls) == 1

    # Чужой провайдер/URL отклоняется без HTTP.
    unknown = await check_external_reputation(scoped, "12345", ["evil.example"])
    assert unknown.checked is False and unknown.flagged is False
    assert len(calls) == 1

    # Lols только с BYOK-ключом; ключ не попадает в результат.
    async def fake_lols(self: Any, url: str, headers: dict[str, str] | None = None) -> Any:
        calls.append((url, headers or {}))
        return FakeResponse(200, {"result": {"blacklisted": True}})

    monkeypatch.setattr(httpx.AsyncClient, "get", fake_lols)
    lols = await check_external_reputation(
        scoped, "777", ["lols"], lols_api_key="super-secret-lols-key"
    )
    assert lols.checked is True and lols.flagged is True
    assert len(calls) == 2
    assert calls[1][0].startswith("https://api.lols.bot/blacklist/?id=777")
    headers = calls[1][1]
    assert headers["Authorization"] == "Bearer super-secret-lols-key"
    assert headers["X-API-Key"] == "super-secret-lols-key"
    assert "super-secret-lols-key" not in str(lols)

    no_key = await check_external_reputation(scoped, "778", ["lols"])
    assert no_key.checked is False and no_key.flagged is False
    assert len(calls) == 2

    # Fail-open: timeout/500/битый JSON.
    for failure in (
        TimeoutError("timeout"),
        FakeResponse(500, {}),
        FakeResponse(200, ValueError("bad json")),
    ):
        cache_fail = MemoryCache()
        scoped_fail = cache_fail.scope(org_id=9, chat_id=9)

        async def failing_get(
            self: Any, url: str, headers: dict[str, str] | None = None, _f: Any = failure
        ) -> Any:
            if isinstance(_f, Exception):
                raise _f
            return _f

        monkeypatch.setattr(httpx.AsyncClient, "get", failing_get)
        failed = await check_external_reputation(scoped_fail, "555", ["cas"])
        assert failed.checked is False and failed.flagged is False


async def test_join_low_medium_captcha_duplicate_and_chat_member(client: AsyncClient) -> None:
    token, _api_key, chat_id = await _setup_chat(client, "-61001")
    await _patch_chat(
        client,
        token,
        chat_id,
        settings={
            "welcome_text": "Добро пожаловать, {name}",
            "face_control": {
                "enabled": True,
                "captcha_enabled": True,
                "block_folder_invites": True,
            },
        },
    )

    low_event = _join_event(
        "-61001",
        "100",
        username="olduser",
        name="OldUser",
        is_premium=True,
        invite_link="https://t.me/+low",
    )
    low = await _event(client, low_event)
    assert low["trace"]["L0"]["risk_band"] == "low"
    assert any(action["type"] == "reply" for action in low["actions"])
    assert not any(action["type"] in {"kick", "mute", "ban"} for action in low["actions"])

    duplicate = await _event(client, low_event)
    assert duplicate["actions"] == []
    assert duplicate["trace"]["L0"]["duplicate_join"] is True

    medium_event = _join_event("-61001", "8000000000")
    medium = await _event(client, medium_event)
    assert medium["trace"]["L0"]["captcha_required"] is True
    types = [action["type"] for action in medium["actions"]]
    assert "mute" in types and "reply" in types
    reply = next(action for action in medium["actions"] if action["type"] == "reply")
    button = reply["params"]["reply_markup"]["inline_keyboard"][0][0]
    assert button["callback_data"].startswith("captcha:")
    raw_token = button["callback_data"].split(":", 1)[1]

    async with get_session_factory()() as session:
        challenge = (
            await session.execute(
                select(CaptchaChallenge).where(CaptchaChallenge.platform_user_id == "8000000000")
            )
        ).scalar_one()
        assert challenge.status == "pending"
        assert challenge.token_hash != raw_token

    # Кнопка не для другого пользователя.
    wrong = await _event(
        client,
        {
            "type": "callback",
            "platform": "telegram",
            "chat": {"external_id": "-61001"},
            "user": {"id": "999999"},
            "callback": {"id": "cb1", "data": f"captcha:{raw_token}"},
        },
    )
    assert any(
        a["type"] == "answer_callback" and "не для вас" in (a["text"] or "")
        for a in wrong["actions"]
    )

    passed = await _event(
        client,
        {
            "type": "callback",
            "platform": "telegram",
            "chat": {"external_id": "-61001"},
            "user": {"id": "8000000000"},
            "callback": {"id": "cb2", "data": f"captcha:{raw_token}"},
        },
    )
    assert any(a["type"] == "unmute" for a in passed["actions"])
    assert any(
        a["type"] == "answer_callback" and "пройдена" in (a["text"] or "")
        for a in passed["actions"]
    )
    repeat = await _event(
        client,
        {
            "type": "callback",
            "platform": "telegram",
            "chat": {"external_id": "-61001"},
            "user": {"id": "8000000000"},
            "callback": {"id": "cb3", "data": f"captcha:{raw_token}"},
        },
    )
    assert any(
        a["type"] == "answer_callback" and "уже обработана" in (a["text"] or "")
        for a in repeat["actions"]
    )

    # Истёкшая капча.
    expired_event = _join_event("-61001", "8000000001")
    expired_join = await _event(client, expired_event)
    expired_reply = next(a for a in expired_join["actions"] if a["type"] == "reply")
    expired_raw = expired_reply["params"]["reply_markup"]["inline_keyboard"][0][0][
        "callback_data"
    ].split(":", 1)[1]
    async with get_session_factory()() as session:
        row = (
            await session.execute(
                select(CaptchaChallenge).where(CaptchaChallenge.platform_user_id == "8000000001")
            )
        ).scalar_one()
        row.expires_at = datetime.now(UTC) - timedelta(seconds=5)
        await session.commit()
    expired_cb = await _event(
        client,
        {
            "type": "callback",
            "platform": "telegram",
            "chat": {"external_id": "-61001"},
            "user": {"id": "8000000001"},
            "callback": {"id": "cb4", "data": f"captcha:{expired_raw}"},
        },
    )
    assert any(a["type"] == "kick" for a in expired_cb["actions"])
    assert any(
        a["type"] == "answer_callback" and "истекло" in (a["text"] or "")
        for a in expired_cb["actions"]
    )

    # Maintenance: истёкшая pending-капча -> expired + pending ActionExecution kick.
    await _event(client, _join_event("-61001", "8000000002"))
    async with get_session_factory()() as session:
        row = (
            await session.execute(
                select(CaptchaChallenge).where(CaptchaChallenge.platform_user_id == "8000000002")
            )
        ).scalar_one()
        row.expires_at = datetime.now(UTC) - timedelta(seconds=5)
        await session.commit()
    maintenance = await client.post("/internal/maintenance/run", headers=INTERNAL_HEADERS)
    assert maintenance.status_code == 200, maintenance.text
    assert maintenance.json()["captcha_expired"] >= 1
    queue = await client.get("/internal/action-queue", headers=INTERNAL_HEADERS)
    assert queue.status_code == 200, queue.text
    kicks = [item for item in queue.json()["items"] if item["action"]["type"] == "kick"]
    assert any(item["action"]["user_id"] == "8000000002" for item in kicks)

    # chat_member со статусом member обрабатывается как join, left — пропускается.
    member = await _event(
        client,
        _join_event(
            "-61001",
            "101",
            event_type="chat_member",
            username="memberuser",
            name="Member",
            is_premium=True,
            member_status="member",
        ),
    )
    assert member["trace"]["L0"].get("duplicate_join") is not True
    skipped = await _event(
        client,
        _join_event("-61001", "102", event_type="chat_member", member_status="left"),
    )
    assert skipped["actions"] == []
    assert skipped["trace"]["L0"]["skipped"] == "chat_member_status"


async def test_join_folder_invite_high_risk_and_external_fail_open(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    token, _api_key, chat_id = await _setup_chat(client, "-61002")
    await _patch_chat(
        client,
        token,
        chat_id,
        settings={
            "face_control": {
                "enabled": True,
                "captcha_enabled": True,
                "block_folder_invites": True,
            }
        },
    )
    folder = await _event(
        client,
        _join_event(
            "-61002",
            "110",
            username="old",
            name="Old",
            is_premium=True,
            via_folder=True,
            invite_link="https://t.me/+folder",
        ),
    )
    assert any(a["type"] == "kick" for a in folder["actions"])
    assert folder["verdict"] == "block"
    assert folder["incident_id"]
    async with get_session_factory()() as session:
        row = (
            await session.execute(
                select(AudienceEvent).where(AudienceEvent.platform_user_id == "110")
            )
        ).scalar_one()
        assert row.via_chat_folder_invite_link is True
        assert row.risk_score >= 100

    # Внешняя проверка включена и падает по таймауту — fail-open, вход не блокируется.
    await _patch_chat(
        client,
        token,
        chat_id,
        settings={
            "face_control": {
                "external_check_enabled": True,
                "external_providers": ["cas"],
                "block_folder_invites": False,
            }
        },
    )

    async def raising_get(self: Any, url: str, headers: dict[str, str] | None = None) -> Any:
        raise httpx.TimeoutException("timeout")

    monkeypatch.setattr(httpx.AsyncClient, "get", raising_get)
    ok = await _event(
        client,
        _join_event(
            "-61002",
            "111",
            username="fine",
            name="Fine",
            is_premium=True,
        ),
    )
    assert not any(a["type"] in {"kick", "mute", "ban"} for a in ok["actions"])
    assert ok["trace"]["L0"]["external_checked"] is False
    assert ok["trace"]["L0"]["external_flagged"] is False

    # Флаг репутации +100 -> high risk.
    async def flagged_get(self: Any, url: str, headers: dict[str, str] | None = None) -> Any:
        class Resp:
            status_code = 200

            def json(self) -> Any:
                return {"offender": True}

        return Resp()

    monkeypatch.setattr(httpx.AsyncClient, "get", flagged_get)
    flagged = await _event(
        client,
        _join_event(
            "-61002",
            "112",
            username="flagged",
            name="Flagged",
            is_premium=True,
        ),
    )
    assert any(a["type"] == "kick" for a in flagged["actions"])
    assert flagged["trace"]["L0"]["external_flagged"] is True


async def test_antiraid_threshold_and_active_flag(client: AsyncClient) -> None:
    token, _api_key, chat_id = await _setup_chat(client, "-61003")
    await _patch_chat(
        client,
        token,
        chat_id,
        settings={
            "antiraid": {
                "enabled": True,
                "joins_per_minute": 2,
                "duplicate_threshold": 3,
                "action": "restrict",
                "protection_ttl_seconds": 120,
            }
        },
    )
    first = await _event(
        client,
        _join_event("-61003", "200", username="u200", name="UserOne", is_premium=True),
    )
    assert not any(a["type"] == "restrict_chat" for a in first["actions"])
    second = await _event(
        client,
        _join_event("-61003", "201", username="u201", name="UserTwo", is_premium=True),
    )
    assert any(a["type"] == "restrict_chat" for a in second["actions"])
    assert second["incident_id"]
    third = await _event(
        client,
        _join_event("-61003", "202", username="u202", name="UserThree", is_premium=True),
    )
    assert any(a["type"] == "kick" for a in third["actions"])
    assert third["trace"]["L0"]["antiraid_active"] is True


async def test_join_requests_modes_release_and_folder_decline(client: AsyncClient) -> None:
    token, _api_key, chat_id = await _setup_chat(client, "-61004")
    await _patch_chat(
        client,
        token,
        chat_id,
        settings={
            "face_control": {
                "enabled": True,
                "block_folder_invites": True,
            }
        },
    )
    # auto + clean -> approved + approve action.
    clean = await _event(
        client,
        {
            **_join_event(
                "-61004",
                "300",
                event_type="chat_join_request",
                username="cleanuser",
                name="CleanUser",
                is_premium=True,
                invite_link="https://t.me/+clean",
            )
        },
    )
    assert clean["verdict"] == "allow"
    assert [a["type"] for a in clean["actions"]] == ["approve_join_request"]
    assert clean["trace"]["L0"]["status"] == "approved"
    request_id = clean["trace"]["L0"]["request_id"]

    # suspicious -> pending, без действий.
    suspicious = await _event(
        client,
        _join_event("-61004", "8000000003", event_type="chat_join_request"),
    )
    assert suspicious["verdict"] == "review"
    assert suspicious["actions"] == []
    assert suspicious["trace"]["L0"]["status"] == "pending"

    # manual -> все pending.
    await _patch_chat(client, token, chat_id, settings={"join_requests": {"mode": "manual"}})
    manual = await _event(
        client,
        _join_event(
            "-61004",
            "301",
            event_type="chat_join_request",
            username="manualuser",
            name="ManualUser",
            is_premium=True,
        ),
    )
    assert manual["trace"]["L0"]["status"] == "pending"
    assert manual["trace"]["L0"]["mode"] == "manual"

    # delayed -> delayed, затем release после available_at.
    await _patch_chat(
        client, token, chat_id, settings={"join_requests": {"mode": "delayed", "delay_minutes": 5}}
    )
    delayed = await _event(
        client,
        _join_event(
            "-61004",
            "302",
            event_type="chat_join_request",
            username="delayeduser",
            name="DelayedUser",
            is_premium=True,
        ),
    )
    assert delayed["trace"]["L0"]["status"] == "delayed"
    async with get_session_factory()() as session:
        req = await session.get(JoinRequest, int(delayed["trace"]["L0"]["request_id"]))
        assert req is not None and req.available_at is not None
        req.available_at = datetime.now(UTC) - timedelta(minutes=1)
        await session.commit()
    maintenance = await client.post("/internal/maintenance/run", headers=INTERNAL_HEADERS)
    assert maintenance.json()["delayed_released"] >= 1
    async with get_session_factory()() as session:
        req = await session.get(JoinRequest, int(delayed["trace"]["L0"]["request_id"]))
        assert req is not None and req.status == "approved"
    queue = await client.get("/internal/action-queue", headers=INTERNAL_HEADERS)
    assert any(
        item["action"]["type"] == "approve_join_request" and item["action"]["user_id"] == "302"
        for item in queue.json()["items"]
    )

    # folder invite -> decline независимо от режима.
    await _patch_chat(client, token, chat_id, settings={"join_requests": {"mode": "auto"}})
    folder = await _event(
        client,
        _join_event(
            "-61004",
            "303",
            event_type="chat_join_request",
            username="folderuser",
            name="FolderUser",
            is_premium=True,
            via_folder=True,
        ),
    )
    assert folder["trace"]["L0"]["status"] == "rejected"
    assert [a["type"] for a in folder["actions"]] == ["decline_join_request"]

    # В новых таблицах нет текста/полного имени.
    async with get_session_factory()() as session:
        join_row = await session.get(JoinRequest, request_id)
        assert join_row is not None
        assert not hasattr(join_row, "text")
        assert not hasattr(join_row, "name")
        audience_rows = list((await session.execute(select(AudienceEvent))).scalars().all())
        assert audience_rows
        assert all(not hasattr(row, "text") for row in audience_rows)
        assert all(not hasattr(row, "name") for row in audience_rows)
        assert all(row.expires_at > row.created_at for row in audience_rows)
        request = await session.get(JoinRequest, request_id)
        assert request is not None
        assert request.expires_at - request.created_at == timedelta(hours=48)

    # Прямой вызов сервиса release (проверка счётчиков).
    cache = MemoryCache()
    async with get_session_factory()() as session:
        counts = await release_delayed_join_requests(session, cache)
        assert set(counts) == {"released", "pending", "expired"}


async def test_content_filters_auto_unpin_night_and_readonly(client: AsyncClient) -> None:
    token, api_key, chat_id = await _setup_chat(client, "-61005")
    await _patch_chat(
        client,
        token,
        chat_id,
        settings={
            "content_filters": {
                "forwards": True,
                "channel_posts": True,
                "stickers": True,
                "sticker_packs": ["BadPack"],
                "links": True,
                "auto_unpin_channel_comments": True,
            }
        },
    )
    forwards = await _event(
        client,
        await _message_event(
            "-61005",
            "400",
            "m-fwd",
            "пересланное сообщение",
            message_extra={"is_forwarded": True},
        ),
    )
    assert forwards["verdict"] == "block"
    assert any(a["type"] == "delete_message" for a in forwards["actions"])
    assert forwards["trace"]["L0"]["content_filter"] == "forwards"
    assert forwards["category"] == "SPAM" and forwards["score"] == 85

    channel_post = await _event(
        client,
        await _message_event(
            "-61005",
            "401",
            "m-chan",
            "пост канала",
            message_extra={"is_channel_post": True},
        ),
    )
    assert channel_post["trace"]["L0"]["content_filter"] == "channel_posts"

    sticker = await _event(
        client,
        await _message_event(
            "-61005",
            "402",
            "m-stick",
            "",
            message_extra={"sticker_pack": "SomePack"},
        ),
    )
    assert sticker["trace"]["L0"]["content_filter"] == "stickers"

    link = await _event(
        client,
        await _message_event(
            "-61005",
            "403",
            "m-link",
            "смотри example.com",
            message_extra={"urls": ["https://example.com"]},
        ),
    )
    assert link["trace"]["L0"]["content_filter"] == "links"

    auto_unpin = await _event(
        client,
        await _message_event(
            "-61005",
            "404",
            "m-auto",
            "комментарий канала",
            message_extra={"is_automatic_forward": True, "is_channel_post": True},
        ),
    )
    assert auto_unpin["verdict"] == "allow"
    assert any(a["type"] == "unpin" and a["message_id"] == "m-auto" for a in auto_unpin["actions"])
    assert auto_unpin["trace"]["L0"]["content_filter"] == "auto_unpin"

    # Проверка инцидента фильтра.
    async with get_session_factory()() as session:
        from app.models.entities import Incident

        rows = list((await session.execute(select(Incident))).scalars().all())
        content_incidents = [row for row in rows if row.source == "content_filter"]
        assert content_incidents
        assert all(row.action_taken == "delete" for row in content_incidents)

    # Фильтры выключены — сообщение проходит в L1 как обычно.
    await _patch_chat(
        client,
        token,
        chat_id,
        settings={"content_filters": {"forwards": False, "links": False}},
    )
    normal = await _event(
        client,
        await _message_event(
            "-61005",
            "405",
            "m-normal",
            "обычное сообщение про футбол",
            message_extra={"is_forwarded": True},
        ),
    )
    assert normal["verdict"] == "allow"
    assert normal["trace"]["L0"].get("normal") is True

    # Ночной режим.
    await _patch_chat(
        client,
        token,
        chat_id,
        settings={
            "antiraid": {
                "enabled": True,
                "joins_per_minute": 10,
                "duplicate_threshold": 3,
                "action": "restrict",
                "night_mode": {
                    "enabled": True,
                    "start": "00:00",
                    "end": "23:59",
                    "restrict_new": True,
                },
            }
        },
    )
    night_msg = await _event(
        client,
        await _message_event("-61005", "406", "m-night", "ночное сообщение"),
    )
    assert night_msg["verdict"] == "block"
    assert any(a["type"] == "delete_message" for a in night_msg["actions"])
    assert night_msg["trace"]["L0"]["night_mode"] is True
    night_join = await _event(
        client,
        _join_event("-61005", "407", username="nightuser", name="NightUser", is_premium=True),
    )
    assert any(a["type"] == "kick" for a in night_join["actions"])
    night_req = await _event(
        client,
        _join_event(
            "-61005",
            "408",
            event_type="chat_join_request",
            username="nightreq",
            name="NightReq",
            is_premium=True,
        ),
    )
    assert any(a["type"] == "decline_join_request" for a in night_req["actions"])

    # /ro [срок] и режим тишины для сообщений.
    ro = await _cmd(client, "-61005", "тишина", args=["10m"])
    assert ro["ok"] is True
    assert any(a["type"] == "restrict_chat" and a["params"].get("readonly") for a in ro["actions"])
    ro_msg = await _event(
        client,
        await _message_event("-61005", "409", "m-ro", "сообщение в тишине"),
    )
    assert ro_msg["verdict"] == "block"
    assert ro_msg["trace"]["L0"]["readonly"] is True
    ro_join = await _event(
        client,
        _join_event("-61005", "410", username="rouser", name="RoUser", is_premium=True),
    )
    assert any(a["type"] == "ban" for a in ro_join["actions"])
    rooff = await _cmd(client, "-61005", "rooff")
    assert any(a["type"] == "unrestrict_chat" for a in rooff["actions"])


async def test_commands_catalog_aliases_ds_variants_and_wipe(client: AsyncClient) -> None:
    token, _api_key, chat_id = await _setup_chat(client, "-61006")
    base_target = {"user_id": "501"}

    # Русские синонимы и префиксы.
    assert (await _cmd(client, "-61006", "!мут", target=base_target, args=["10m"]))["actions"][0][
        "duration_minutes"
    ] == 10
    assert (await _cmd(client, "-61006", "/мут", target=base_target, args=["2h"]))["actions"][0][
        "duration_minutes"
    ] == 120
    assert (await _cmd(client, "-61006", ".мут", target=base_target, args=["7d"]))["actions"][0][
        "duration_minutes"
    ] == 10080
    assert (await _cmd(client, "-61006", "варн", target=base_target))["actions"][0][
        "type"
    ] == "warn"
    unwarn = await _cmd(client, "-61006", "!анварн", target=base_target)
    assert unwarn["ok"] is True and any(a["type"] == "unwarn" for a in unwarn["actions"])
    unmute = await _cmd(client, "-61006", "!размут", target=base_target)
    assert any(a["type"] == "unmute" for a in unmute["actions"])
    ban = await _cmd(client, "-61006", "!бан", target=base_target)
    assert any(a["type"] == "ban" for a in ban["actions"])
    unban = await _cmd(client, "-61006", "!разбан", target=base_target)
    assert any(a["type"] == "unban" for a in unban["actions"])
    kick = await _cmd(client, "-61006", "!кик", target=base_target)
    assert any(a["type"] == "kick" for a in kick["actions"])
    check = await _cmd(client, "-61006", "!проверка", meta={"text": "переходи на gosuslugi-pay.ru"})
    assert "block" in check["text"]
    stats = await _cmd(client, "-61006", "!стата")
    assert stats["ok"] is True
    report = await _cmd(client, "-61006", "!жалоба", args=["спам"])
    assert report["ok"] is True and any(a["type"] == "notify" for a in report["actions"])
    diag = await _cmd(client, "-61006", "!диаг")
    assert any(a["type"] == "bot_diag" for a in diag["actions"])

    # d/s варианты.
    dmute = await _cmd(
        client,
        "-61006",
        "dmute",
        args=["1h"],
        target={"user_id": "501", "message_id": "m-501"},
    )
    assert dmute["actions"][0]["type"] == "delete_message"
    mute_action = next(a for a in dmute["actions"] if a["type"] == "mute")
    assert mute_action["duration_minutes"] == 60
    assert mute_action.get("params", {}).get("mode") != "all_day"

    smute = await _cmd(client, "-61006", "smute", args=["1h"], target={"user_id": "501"})
    assert smute["silent"] is True
    assert [a["type"] for a in smute["actions"]] == ["mute"]
    assert smute["actions"][0]["duration_minutes"] == 60

    dban = await _cmd(client, "-61006", "dban", target={"user_id": "502", "message_id": "m-502"})
    types = [a["type"] for a in dban["actions"]]
    assert "delete_message" in types and "ban" in types
    sban = await _cmd(client, "-61006", "sban", target={"user_id": "502"})
    assert sban["silent"] is True
    assert [a["type"] for a in sban["actions"]] == ["ban"]

    dkick = await _cmd(client, "-61006", "dkick", target={"user_id": "503", "message_id": "m-503"})
    types = [a["type"] for a in dkick["actions"]]
    assert "delete_message" in types and "kick" in types
    skick = await _cmd(client, "-61006", "skick", target={"user_id": "503"})
    assert skick["silent"] is True
    assert [a["type"] for a in skick["actions"]] == ["kick"]

    # /wl, /pin,/unpin, /raid, /diag.
    wl_list = await _cmd(client, "-61006", "wl")
    assert "Белый список" in wl_list["text"]
    wl_add = await _cmd(client, "-61006", "whitelist", target={"user_id": "777"})
    assert "777" in wl_add["text"]
    wl_list2 = await _cmd(client, "-61006", "!белыйсписок")
    assert "777" in wl_list2["text"]
    wl_remove = await _cmd(client, "-61006", "wl", args=["del", "777"])
    assert "удалён" in wl_remove["text"]
    pin = await _cmd(client, "-61006", "pin", target={"message_id": "m-pin"})
    assert pin["actions"][0]["type"] == "pin"
    unpin = await _cmd(client, "-61006", "unpin", target={"message_id": "m-pin"})
    assert unpin["actions"][0]["type"] == "unpin"
    raid = await _cmd(client, "-61006", "!рейд")
    assert "Анти-рейд включён" in raid["text"]
    assert any(a["type"] == "restrict_chat" for a in raid["actions"])
    raidoff = await _cmd(client, "-61006", "raidoff")
    assert any(a["type"] == "unrestrict_chat" for a in raidoff["actions"])

    # /wipe: подтверждение через callback.
    wipe = await _cmd(client, "-61006", "wipe", target={"user_id": "601"}, args=["5"])
    assert wipe["requires_confirmation"] is True
    assert wipe["confirmation_token"]
    assert wipe["actions"] == []
    token_wipe = wipe["confirmation_token"]
    from app.cache.base import get_cache

    cache = get_cache()
    async with get_session_factory()() as session:
        chat_row = await session.get(Chat, chat_id)
        assert chat_row is not None
        org_id = chat_row.org_id
    scoped = cache.scope(org_id=org_id, chat_id=chat_id)
    for idx in range(3):
        await scoped.push_bounded(
            "msgs:601", {"id": f"m{idx}", "text": "x", "ts": idx}, max_len=50, ttl_seconds=3600
        )
    wrong_cb = await _event(
        client,
        {
            "type": "callback",
            "platform": "telegram",
            "chat": {"external_id": "-61006"},
            "user": {"id": "not-owner"},
            "callback": {"id": "w1", "data": f"confirm:wipe:{token_wipe}:yes"},
        },
    )
    assert any(
        a["type"] == "answer_callback" and "не для вас" in (a["text"] or "")
        for a in wrong_cb["actions"]
    )
    save_cb = await _event(
        client,
        {
            "type": "callback",
            "platform": "telegram",
            "chat": {"external_id": "-61006"},
            "user": {"id": "admin-1", "is_admin": True},
            "callback": {"id": "w2", "data": f"confirm:wipe:{token_wipe}:yes"},
        },
    )
    delete_range = next(a for a in save_cb["actions"] if a["type"] == "delete_range")
    assert delete_range["params"]["message_ids"] == ["m0", "m1", "m2"]
    assert delete_range["params"]["confirmed"] is True
    reuse_cb = await _event(
        client,
        {
            "type": "callback",
            "platform": "telegram",
            "chat": {"external_id": "-61006"},
            "user": {"id": "admin-1", "is_admin": True},
            "callback": {"id": "w3", "data": f"confirm:wipe:{token_wipe}:yes"},
        },
    )
    assert any(
        a["type"] == "answer_callback" and "устарело" in (a["text"] or "")
        for a in reuse_cb["actions"]
    )
    expired_cb = await _event(
        client,
        {
            "type": "callback",
            "platform": "telegram",
            "chat": {"external_id": "-61006"},
            "user": {"id": "admin-1", "is_admin": True},
            "callback": {"id": "w4", "data": f"confirm:wipe:{secrets.token_urlsafe(8)}:yes"},
        },
    )
    assert any(
        a["type"] == "answer_callback" and "устарело" in (a["text"] or "")
        for a in expired_cb["actions"]
    )


async def test_new_chat_defaults_nonaggressive_and_opt_in(client: AsyncClient) -> None:
    token, api_key, chat_id = await _setup_chat(client, "-61010")
    detail = await client.get(f"/api/panel/chats/{chat_id}", headers=_auth(token))
    assert detail.status_code == 200, detail.text
    chat = detail.json()
    assert chat["mode"] == "review"
    settings = chat["settings"]
    assert settings["face_control"]["enabled"] is False
    assert settings["face_control"]["captcha_enabled"] is False
    assert settings["face_control"]["block_folder_invites"] is False
    assert settings["antiraid"]["enabled"] is False

    # Новый чат не кикает/не каптит рискованные и folder-вступления по умолчанию.
    risky_join = await _event(
        client,
        _join_event(
            "-61010",
            "8000000010",
            name="admin123",
            via_folder=True,
            invite_link="https://t.me/+defaults",
        ),
    )
    assert risky_join["verdict"] != "block"
    assert not any(a["type"] in {"kick", "mute", "ban"} for a in risky_join["actions"])
    assert risky_join["trace"]["L0"].get("captcha_required") is not True
    assert risky_join["trace"]["L0"]["face_control"] is False

    # Флуд и одинаковые сообщения не наказываются, пока анти-рейд выключен.
    for index in range(12):
        flood = await _event(
            client,
            await _message_event(
                "-61010",
                "700",
                f"flood-{index}",
                f"Обычное сообщение номер {index} без нарушений",
            ),
        )
        assert flood["verdict"] == "allow"
        assert not any(
            a["type"] in {"mute", "restrict_chat", "ban", "kick"} for a in flood["actions"]
        )
    for index in range(3):
        duplicate = await _event(
            client,
            await _message_event(
                "-61010",
                f"dup-{index}",
                f"dup-{index}",
                "Сегодня хорошая погода, давайте встретимся в парке после работы",
            ),
        )
        assert duplicate["verdict"] == "allow"
        assert not any(
            a["type"] in {"restrict_chat", "mute", "ban", "kick"} for a in duplicate["actions"]
        )

    # Folder-заявка не отклоняется по умолчанию (face control выключен).
    folder_request = await _event(
        client,
        _join_event(
            "-61010",
            "8000000011",
            event_type="chat_join_request",
            username="old",
            name="Old",
            is_premium=True,
            via_folder=True,
            invite_link="https://t.me/+defaults-req",
        ),
    )
    assert folder_request["verdict"] in {"allow", "review"}
    assert not any(a["type"] == "decline_join_request" for a in folder_request["actions"])

    # Явный opt-in возвращает агрессивное поведение.
    await _patch_chat(
        client,
        token,
        chat_id,
        settings={
            "face_control": {
                "enabled": True,
                "captcha_enabled": True,
                "block_folder_invites": True,
            },
            "antiraid": {
                "enabled": True,
                "messages_per_10s": 2,
                "joins_per_minute": 10,
                "duplicate_threshold": 3,
                "action": "restrict",
            },
        },
    )
    opt_in_join = await _event(
        client,
        _join_event(
            "-61010",
            "8000000012",
            username="old2",
            name="Old2",
            is_premium=True,
            via_folder=True,
            invite_link="https://t.me/+optin",
        ),
    )
    assert any(a["type"] == "kick" for a in opt_in_join["actions"])
    flood_actions = []
    for index in range(3):
        flood_actions.append(
            await _event(
                client,
                await _message_event(
                    "-61010",
                    "701",
                    f"opt-flood-{index}",
                    f"Сообщение участника для проверки лимита {index}",
                ),
            )
        )
    assert any(a["type"] == "mute" for a in flood_actions[-1]["actions"])
