"""Internal Telegram media preflight and moderation through the ASGI adapter."""

from typing import Any
from unittest.mock import ANY, AsyncMock

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.db import get_session_factory
from app.models.entities import ActionExecution, Chat, ChatSettings, Organization, UserActivity
from app.services import antivirus, media_ai
from tests.conftest import INTERNAL_HEADERS

GROUP = "-10081234"
AUTHOR = "7812"


@pytest.fixture
async def media_chat(client: AsyncClient) -> int:
    async with get_session_factory().begin() as db:
        org = Organization(
            name="Media",
            slug="media",
            status="approved",
            llm_enabled=True,
            byok_key_enc="sentinel",
            byok_vision_model="test-vision",
            byok_stt_model="test-stt",
        )
        db.add(org)
        await db.flush()
        chat = Chat(
            org_id=org.id,
            external_id=GROUP,
            mode="auto",
            settings=ChatSettings(
                advanced={
                    "vision_enabled": True,
                    "stt_enabled": True,
                    "stickers_enabled": True,
                    "trust_threshold": 1,
                    "delete_types": ["inline_bot", "video"],
                }
            ),
        )
        db.add(chat)
        await db.flush()
        return chat.id


def _event(number: int, *kinds: str, **message: Any) -> dict[str, Any]:
    return {
        "type": "message",
        "update_id": number,
        "platform": "telegram",
        "chat": {"platform": "telegram", "external_id": GROUP},
        "user": {"id": AUTHOR},
        "message": {
            "id": str(number),
            "attachments": [{"kind": kind} for kind in kinds],
            **message,
        },
    }


async def _post(client: AsyncClient, route: str, event: dict[str, Any]) -> dict[str, Any]:
    response = await client.post(f"/internal/{route}", headers=INTERNAL_HEADERS, json=event)
    assert response.status_code == 200, response.text
    return response.json()


async def test_media_plan(client: AsyncClient, media_chat: int) -> None:
    for event, expected in [
        (_event(1, "document"), "hash"),
        (_event(2, "photo"), "vision"),
        (_event(3, "document", "animation"), "vision"),
        (_event(4, "voice"), "stt"),
        (_event(5, "video_note"), "stt"),
        (_event(6, "sticker", sticker_pack="Cats"), "stickers"),
        (_event(7, text="Hello"), None),
        (_event(8, "photo", inline_bot=True), None),
    ]:
        assert await _post(client, "media-plan", event) == {"plan": expected}, event


@pytest.mark.parametrize("shadow", [False, True])
async def test_malware(
    client: AsyncClient, media_chat: int, monkeypatch: pytest.MonkeyPatch, shadow: bool
) -> None:
    async with get_session_factory().begin() as db:
        chat = await db.get(Chat, media_chat)
        assert chat is not None
        chat.shadow_mode = shadow
        chat.log_chat_id = "-200222"

    scan = AsyncMock(return_value="malwarebazaar")
    monkeypatch.setattr(antivirus, "scan_hash", scan)
    event = _event(11, "document")
    assert await _post(client, "media-plan", event) == {"plan": "hash"}
    digest = "ab" * 32
    event["media"] = {"kind": "hash", "data": digest}
    result = await _post(client, "events", event)
    scan.assert_awaited_once_with(ANY, ANY, digest)
    assert result["layer"] == "L0"
    assert result["trace"]["L0"]["filter"] == "malware"
    assert result["dry_run"] is shadow
    if shadow:
        assert result["actions"] == []
        async with get_session_factory()() as db:
            assert await db.scalar(select(ActionExecution.id)) is None
    else:
        actions = result["actions"]
        assert sorted(a["type"] for a in actions) == ["delete_message", "notify"]
        assert (
            next(a for a in actions if a["type"] == "notify")["params"]["log_chat_id"] == "-200222"
        )
        assert next(a for a in actions if a["type"] == "delete_message")["message_id"] == "11"


async def test_only_allowed_new_text_builds_trust(client: AsyncClient, media_chat: int) -> None:
    photo = _event(20, "photo")
    assert await _post(client, "media-plan", photo) == {"plan": "vision"}
    original = _event(21, text="Доброе утро всем участникам")
    assert (await _post(client, "events", original))["verdict"] == "allow"
    assert await _post(client, "media-plan", photo) == {"plan": None}
    assert await _post(client, "media-plan", _event(22, "document")) == {"plan": "hash"}

    edit = _event(23, id="21", text="Добрый вечер всем участникам")
    edit["type"] = "edit"
    assert (await _post(client, "events", edit))["verdict"] == "allow"
    assert (await _post(client, "events", _event(24, "photo")))["verdict"] == "allow"
    denied = await _post(client, "events", _event(25, inline_bot=True, text="Новости дня"))
    assert any(a["type"] == "delete_message" for a in denied["actions"])
    async with get_session_factory()() as db:
        query = select(UserActivity.clean_messages).filter_by(
            chat_id=media_chat, platform_user_id=AUTHOR
        )
        assert await db.scalar(query) == 1


@pytest.mark.parametrize("flagged", [False, True])
async def test_sticker_pack_cache(
    client: AsyncClient, media_chat: int, monkeypatch: pytest.MonkeyPatch, flagged: bool
) -> None:
    inspect = AsyncMock(return_value=(flagged, ""))
    monkeypatch.setattr(media_ai, "inspect_image", inspect)
    first = _event(31, "sticker", sticker_pack="Cats")
    assert await _post(client, "media-plan", first) == {"plan": "stickers"}
    first["media"] = {"kind": "stickers", "data": "Y2F0"}
    miss = await _post(client, "events", first)
    second = _event(32, "sticker", sticker_pack="cats")
    assert await _post(client, "media-plan", second) == {"plan": None}
    hit = await _post(client, "events", second)
    inspect.assert_awaited_once_with(ANY, ANY, b"cat", stickers=True)
    for result, cache in [(miss, "miss"), (hit, "hit")]:
        if flagged:
            assert result["trace"]["L0"]["filter"] == "sticker_pack"
            assert result["trace"]["L0"]["cache"] == cache
            assert any(a["type"] == "delete_message" for a in result["actions"])
        else:
            assert result["verdict"] == "allow"
            assert result["actions"] == []


async def test_advanced_attachment_deletion(client: AsyncClient, media_chat: int) -> None:
    result = await _post(client, "events", _event(41, "video"))
    assert result["layer"] == "L0"
    assert any(a["type"] == "delete_message" and a["message_id"] == "41" for a in result["actions"])
