from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from aiogram.dispatcher.event.bases import UNHANDLED
from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import DeleteMessage, SendMessage
from aiogram.types import CallbackQuery, Message

from bots.common.engine_client import EngineError
from bots.common.telegram import TelegramExecutor
from bots.telegram_moderator import main, ux
from bots.telegram_support.main import build_router

pytestmark = pytest.mark.asyncio


async def dispatch(text: str, bot: Any, client: Any, *, private: bool = False) -> None:
    message: Any = SimpleNamespace(
        text=text,
        message_id=77,
        chat=SimpleNamespace(
            id=42 if private else -1001, type="private" if private else "supergroup", title="Test"
        ),
        from_user=SimpleNamespace(id=42, is_bot=False),
        new_chat_members=[],
    )
    settings: Any = SimpleNamespace(telegram_moderator_bot_username="testbot")
    await main.on_message(message, bot, client, settings, TelegramExecutor(bot), AsyncMock())


@pytest.mark.parametrize("command", ["/help", "/ec_help@TestBot", "!помощь"])
async def test_group_help_is_local_compact_and_private(command: str) -> None:
    bot, client = AsyncMock(), AsyncMock()
    await dispatch(command, bot, client)
    bot.delete_message.assert_awaited_once_with(chat_id=-1001, message_id=77)
    bot.send_message.assert_awaited_once_with(chat_id=42, text=ux.HELP_TEXT)
    assert len(ux.HELP_TEXT) < 700
    assert "/botaddadmin ID или @username, либо ответом" in ux.HELP_TEXT
    assert all(x in ux.HELP_TEXT for x in ("Участникам:", "Модерация:", "/link", "/staff"))
    assert not client.mock_calls


async def test_private_deep_link_is_help_only() -> None:
    bot, client = AsyncMock(), AsyncMock()
    await dispatch("/start ec_help", bot, client, private=True)
    await dispatch("/status", bot, client, private=True)
    await dispatch("/help@anotherbot", bot, client)
    bot.send_message.assert_awaited_once_with(chat_id=42, text=ux.HELP_TEXT)
    bot.delete_message.assert_not_awaited()
    assert not client.mock_calls


@pytest.mark.parametrize("command", ["/staff", "/status", "/diag", "/lastlog"])
async def test_denial_private_even_without_delete_permission(command: str) -> None:
    bot, client = AsyncMock(), AsyncMock()
    bot.delete_message.side_effect = TelegramForbiddenError(
        method=DeleteMessage(chat_id=-1001, message_id=77), message="no permission"
    )
    bot.get_chat_member.return_value = SimpleNamespace(status="administrator")

    async def denied(request: Any) -> dict[str, Any]:
        bot.delete_message.assert_awaited_once_with(chat_id=-1001, message_id=77)
        assert request["chat"]["external_id"] == "-1001"
        return {"ok": False, "error": "denied"}

    client.send_command.side_effect = denied
    await dispatch(command, bot, client)
    bot.send_message.assert_awaited_once_with(chat_id=42, text="denied")


async def test_blocked_dm_shows_only_deep_link_then_expires(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot, client = AsyncMock(), AsyncMock()
    bot.me.return_value = SimpleNamespace(username="testbot")
    bot.get_chat_member.return_value = SimpleNamespace(status="administrator")
    bot.send_message.side_effect = [
        TelegramForbiddenError(method=SendMessage(chat_id=42, text="private"), message="blocked"),
        SimpleNamespace(message_id=98),
    ]
    client.send_command.return_value = {
        "ok": True,
        "actions": [{"type": "reply", "text": "private", "params": {"target_chat_ids": [-7]}}],
        "text": "private result",
    }
    sleep = AsyncMock()
    monkeypatch.setattr(
        ux, "asyncio", SimpleNamespace(sleep=sleep, create_task=asyncio.create_task)
    )
    await dispatch("/staff", bot, client)
    first, notice = bot.send_message.await_args_list
    assert first.kwargs == {"chat_id": 42, "text": "private"}
    assert notice.kwargs["chat_id"] == -1001
    assert "private" not in str(notice.kwargs)
    button = notice.kwargs["reply_markup"].inline_keyboard[0][0]
    assert button.url == "https://t.me/testbot?start=ec_help"
    await asyncio.gather(*ux._expiry_tasks)
    sleep.assert_awaited_once_with(15)
    bot.delete_message.assert_awaited_with(chat_id=-1001, message_id=98)


@pytest.mark.parametrize(
    ("command", "flags"),
    [("/welcome", {}), ("/staff", {"dry_run": True}), ("/staff", {"silent": True})],
)
async def test_quiet_commands_never_prompt_group(command: str, flags: dict[str, bool]) -> None:
    bot, client = AsyncMock(), AsyncMock()
    bot.get_chat_member.return_value = SimpleNamespace(status="administrator")
    bot.send_message.side_effect = TelegramForbiddenError(
        method=SendMessage(chat_id=42, text="private"), message="blocked"
    )
    client.send_command.return_value = {
        "ok": True,
        "actions": [{"type": "reply", "text": "private"}],
        **flags,
    }
    await dispatch(command, bot, client)
    bot.send_message.assert_awaited_once_with(chat_id=42, text="private")
    bot.me.assert_not_awaited()


async def test_support_ignores_group_messages_and_callbacks() -> None:
    router = build_router()
    message = Message.model_validate(
        {"message_id": 1, "date": 1, "chat": {"id": -1, "type": "group"}, "text": "/status"}
    )
    assert await router.propagate_event("message", message) is UNHANDLED
    callback = CallbackQuery.model_validate(
        {
            "id": "1",
            "chat_instance": "group",
            "from": {"id": 42, "is_bot": False, "first_name": "Test"},
            "message": message,
            "data": "status",
        }
    )
    assert await router.propagate_event("callback_query", callback) is UNHANDLED


async def test_link_conflict_warns_before_rebinding() -> None:
    bot, client = AsyncMock(), AsyncMock()
    bot.get_chat_member.return_value = SimpleNamespace(status="creator")
    client.link_chat.side_effect = EngineError("conflict", 409)
    await dispatch("/link TEST42", bot, client)
    text = bot.send_message.await_args.kwargs["text"]
    assert "уже привязан" in text and "/unlink" in text and "удалятся" in text
    client.unlink_chat.assert_not_awaited()


async def test_no_username_still_expires_generic_dm_notice(monkeypatch: pytest.MonkeyPatch) -> None:
    bot = AsyncMock()
    bot.me.side_effect = TimeoutError
    bot.send_message.side_effect = [
        TelegramForbiddenError(method=SendMessage(chat_id=42, text="private"), message="blocked"),
        SimpleNamespace(message_id=99),
    ]
    monkeypatch.setattr(
        ux, "asyncio", SimpleNamespace(sleep=AsyncMock(), create_task=asyncio.create_task)
    )
    await dispatch("/help", bot, AsyncMock())
    assert bot.send_message.await_args.kwargs["reply_markup"] is None
    await asyncio.gather(*ux._expiry_tasks)
    bot.delete_message.assert_awaited_with(chat_id=-1001, message_id=99)


async def test_admin_demotion_warns_only_on_transition() -> None:
    executor = AsyncMock()
    update = SimpleNamespace(
        chat=SimpleNamespace(type="supergroup", id=-5),
        old_chat_member=SimpleNamespace(status="administrator"),
        new_chat_member=SimpleNamespace(status="member"),
    )
    await main.on_bot_membership(update, executor, AsyncMock())
    update.old_chat_member = update.new_chat_member
    await main.on_bot_membership(update, executor, AsyncMock())
    executor.reply.assert_awaited_once()
    assert "/diag" in executor.reply.await_args.kwargs["text"]


async def test_sandbox_media_restriction_uses_independent_permissions() -> None:
    bot = AsyncMock()
    await TelegramExecutor(bot).mute(-1, 42, 10, {"mode": "media"})
    kwargs = bot.restrict_chat_member.await_args.kwargs
    assert kwargs["use_independent_chat_permissions"]
    assert kwargs["permissions"].can_send_messages and not kwargs["permissions"].can_send_photos
