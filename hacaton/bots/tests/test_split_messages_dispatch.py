from unittest.mock import AsyncMock

import pytest

from bots.common.actions import execute_actions
from bots.telegram_moderator import main as telegram
from bots.vk import main as vk


@pytest.mark.parametrize("adapter", [telegram, vk])
async def test_delete_targets_and_journal_survive_partial_failure(adapter):
    executor = AsyncMock()
    executor.delete_message.side_effect = [False, True, True]
    actions = [{"type": "delete_message", "message_id": str(i)} for i in range(1, 4)]
    results = await execute_actions(actions, executor, chat_id="-7")
    assert [c.kwargs["message_id"] for c in executor.delete_message.await_args_list] == [
        "1",
        "2",
        "3",
    ]
    items = adapter._journal_items(
        chat_id="-7", incident_id=77, message_id="3", actions=actions, results=results, verdict={}
    )
    assert [item["message_id"] for item in items] == ["1", "2", "3"]
    assert [item["result"]["ok"] for item in items] == [False, True, True]
    assert all(item["incident_id"] == 77 for item in items)
