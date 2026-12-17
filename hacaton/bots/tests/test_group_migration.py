from unittest.mock import AsyncMock

import pytest
from aiogram.types import Message

from bots.common.engine_client import EngineError
from bots.telegram_moderator.main import on_message

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("conflict", [False, True])
async def test_group_migration_consumes_service_message(conflict: bool) -> None:
    message = Message.model_validate(
        {
            "message_id": 1,
            "date": 1700000000,
            "chat": {"id": -42, "type": "group"},
            "migrate_to_chat_id": -1001234567890,
        }
    )
    client = AsyncMock()
    if conflict:
        client.migrate_chat.side_effect = EngineError("occupied", 409)
    checker = AsyncMock()
    await on_message(message, AsyncMock(), client, AsyncMock(), AsyncMock(), checker)
    client.migrate_chat.assert_awaited_once_with(
        external_chat_id="-42", migrate_to_chat_id="-1001234567890"
    )
    assert len(client.mock_calls) == 1
    checker.is_admin.assert_not_awaited()


@pytest.mark.parametrize("kind", ["private", "supergroup", "channel"])
async def test_only_basic_group_can_migrate(kind: str) -> None:
    message = Message.model_validate(
        {
            "message_id": 1,
            "date": 1700000000,
            "chat": {"id": -42, "type": kind},
            "migrate_to_chat_id": -1001234567890,
        }
    )
    client = AsyncMock()
    await on_message(message, AsyncMock(), client, AsyncMock(), AsyncMock(), AsyncMock())
    client.migrate_chat.assert_not_awaited()
