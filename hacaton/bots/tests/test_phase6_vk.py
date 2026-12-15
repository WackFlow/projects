"""Phase 6: multi-community VK config parsing, reconnect backoff, adapter metadata."""

from __future__ import annotations

import sys
from pathlib import Path

ENGINE_ROOT = Path(__file__).resolve().parents[2] / "engine"
if str(ENGINE_ROOT) not in sys.path:
    sys.path.insert(0, str(ENGINE_ROOT))

from app.services.vk_adapter import vk_payload_to_event  # noqa: E402

from bots.common.config import parse_vk_groups  # noqa: E402
from bots.vk.main import VK_RECONNECT_MAX_SECONDS, reconnect_delay  # noqa: E402


def test_parse_vk_groups_multiple_and_dedup() -> None:
    configs = parse_vk_groups("111:token-a, 222:token-b;111:duplicate, bad, 333=token-c")
    assert [(item["group_id"], item["token"]) for item in configs] == [
        ("111", "token-a"),
        ("222", "token-b"),
        ("333", "token-c"),
    ]
    assert parse_vk_groups("") == []
    assert parse_vk_groups(None) == []


def test_vk_reconnect_delay_exponential_and_capped() -> None:
    assert reconnect_delay(0) == 2.0
    assert reconnect_delay(1) == 4.0
    assert reconnect_delay(2) == 8.0
    assert reconnect_delay(20) == VK_RECONNECT_MAX_SECONDS
    assert reconnect_delay(0, base=0.05) == 0.1


def test_vk_event_adapter_preserves_link_and_forward_metadata() -> None:
    event = vk_payload_to_event(
        {
            "type": "message_new",
            "group_id": 555,
            "event_id": "e1",
            "object": {
                "message": {
                    "id": 10,
                    "conversation_message_id": 11,
                    "peer_id": 2000000001,
                    "from_id": 777,
                    "text": "Смотри https://example.com",
                    "attachments": [
                        {
                            "type": "link",
                            "link": {"url": "https://example.com", "title": "Example"},
                        }
                    ],
                    "fwd_messages": [{"text": "spam"}],
                }
            },
        },
        default_group_id="555",
    )
    assert event is not None
    assert event.platform == "vk"
    assert event.message is not None
    assert event.message.has_link is True
    assert event.message.urls
    assert event.message.is_forwarded is True
    assert event.message.forward_origin is not None or event.message.forwarded_from
