import secrets
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.core.events import Event
from app.core.security import encrypt_secret
from app.db import get_session_factory
from app.models.entities import ActionExecution, Incident, Organization
from app.services.event_service import ChatOwnershipError, handle_event, load_chat
from app.services.max_service import max_update_to_event
from app.services.vk_adapter import vk_payload_to_event

PEER = 2000000042


def _event(platform: str, mid: int, text: str = "", caption: str = "") -> Event:
    if platform == "vk":
        event = vk_payload_to_event(
            {
                "type": "message_new",
                "object": {
                    "message": {
                        "peer_id": PEER,
                        "from_id": 45,
                        "conversation_message_id": mid,
                        "text": text,
                        "attachments": [{"type": "photo", "photo": {"text": caption}}]
                        if caption
                        else [],
                    }
                },
            }
        )
        assert event is not None
        return event
    return Event.model_validate(
        max_update_to_event(
            {
                "update_type": "message_created",
                "message": {
                    "body": {"mid": str(mid), "text": text, "caption": caption},
                    "recipient": {"chat_id": PEER},
                    "sender": {"user_id": 45},
                },
            }
        )
    )


@pytest.mark.parametrize("kind", ["message_new", "message_edit"])
def test_vk_message_mapping(kind: str) -> None:
    raw: dict[str, Any] = {
        "id": 123,
        "peer_id": PEER,
        "from_id": 45,
        "caption": "заголовок",
        "reply_message": {"id": 900, "conversation_message_id": 8},
        "attachments": [
            {"type": "doc", "doc": {"title": "sample.exe", "size": 17, "type": 1}},
            {"url": {"href": "https://example.org"}},
            {"link": {"url": "https://example.org"}},
        ],
    }
    payload = {"type": kind, "group_id": 77, "event_id": "x", "object": {"message": raw}}
    event = vk_payload_to_event(payload)
    assert event and event.message
    assert (event.bot_id, event.update_id) == ("77", "x")
    message = event.message
    assert (message.id, message.reply_to_id) == ("global:123", "8")
    assert message.has_link and message.urls == ["https://example.org"]
    assert message.caption == "заголовок"
    assert message.attachments[0] == {
        "kind": "doc",
        "file_name": "sample.exe",
        "file_size": 17,
        "mime_type": "",
        "caption": "",
    }
    raw["conversation_message_id"] = 7
    event = vk_payload_to_event(payload)
    assert event and event.message and event.message.id == "7"


@pytest.mark.parametrize("platform", ["vk", "max"])
async def test_id_link_and_caption_moderation(client: AsyncClient, platform: str) -> None:
    async with get_session_factory().begin() as session:
        org = Organization(name="Moderator", slug="moderator", status="approved")
        other = Organization(name="Other", slug="other", status="approved")
        session.add_all([org, other])
        await session.flush()
        command = _event(platform, 1, "/id")
        unknown = await handle_event(session, command)
        assert unknown.trace["L0"]["unknown_chat"]
        assert await load_chat(session, platform, str(PEER)) is None
        result = await handle_event(session, command, org_id_for_ingest=org.id)
        chat = await load_chat(session, platform, str(PEER))
        assert chat and chat.org_id == org.id and chat.settings
        assert result.actions[0].type == "reply"
        assert (result.actions[0].text or "").splitlines()[:4] == [
            f"platform: {platform}",
            f"peer_id: {PEER}",
            f"chat_id: {chat.id}",
            "user_id: 45",
        ]
        with pytest.raises(ChatOwnershipError):
            await handle_event(session, command, org_id_for_ingest=other.id)
        chat.mode = "auto"
        chat.settings.stop_words = ["кодовоеслово"]
        chat.settings.punishment_matrix = [{"strike": 1, "action": "delete"}]
        first = await handle_event(session, _event(platform, 2, "кодовое"))
        assert first.action == "allow"
        second = _event(platform, 3, caption="слово")
        split = await handle_event(session, second)
        assert second.message and second.message.text == ""
        assert split.trace["split"] == {"form": "glued", "message_ids": ["2", "3"]}
        assert [a.message_id for a in split.actions if a.type == "delete_message"] == ["2", "3"]
        mixed = _event(platform, 4, "/id", "кодовоеслово")
        assert mixed.message
        mixed.message.caption = "кодовоеслово"
        blocked = await handle_event(session, mixed)
        assert blocked.incident_id and blocked.layer == "L1"
        incident = await session.get(Incident, blocked.incident_id)
        assert incident and incident.text == "/id\nкодовоеслово"


async def test_vk_shadow_callback_does_not_queue_replies(client: AsyncClient) -> None:
    key = secrets.token_hex(16)
    async with get_session_factory().begin() as session:
        session.add(
            Organization(
                name="Shadow",
                slug="shadow",
                status="approved",
                shadow_mode=True,
                vk_group_id="77",
                vk_callback_secret_enc=encrypt_secret(key),
            )
        )
    response = await client.post(
        "/api/v1/vk/callback",
        json={
            "type": "message_new",
            "group_id": 77,
            "secret": key,
            "object": {
                "message": {
                    "peer_id": PEER,
                    "from_id": 45,
                    "conversation_message_id": 1,
                    "text": "/id",
                }
            },
        },
    )
    assert response.status_code == 200 and response.text == "ok"
    async with get_session_factory()() as session:
        assert await load_chat(session, "vk", str(PEER)) is not None
        assert await session.scalar(select(ActionExecution.id)) is None
