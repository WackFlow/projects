"""Тесты действий, Telegram-маппинга и исполнителя."""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from bots.common.actions import execute_actions
from bots.common.telegram import (
    CachedAdminChecker,
    TelegramExecutor,
    build_mute_permissions,
    callback_to_event,
    extract_urls,
    join_events_from_message,
    leave_event_from_message,
    message_to_event,
)
from bots.max.main import max_update_to_event
from bots.vk.main import extract_vk_urls, vk_message_to_event


class FakeAdapter:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def delete_message(self, **kwargs: Any) -> bool:
        self.calls.append(("delete_message", kwargs))
        return True

    async def mute(self, **kwargs: Any) -> bool:
        self.calls.append(("mute", kwargs))
        return True

    async def ban(self, **kwargs: Any) -> bool:
        self.calls.append(("ban", kwargs))
        return True

    async def reply(self, **kwargs: Any) -> bool:
        self.calls.append(("reply", kwargs))
        return True

    async def notify(self, **kwargs: Any) -> bool:
        self.calls.append(("notify", kwargs))
        return True

    async def restrict_chat(self, **kwargs: Any) -> bool:
        self.calls.append(("restrict_chat", kwargs))
        return True


@pytest.mark.asyncio
async def test_execute_actions_dispatch() -> None:
    adapter = FakeAdapter()
    actions = [
        {"type": "delete_message", "message_id": "10"},
        {"type": "mute", "user_id": "42", "duration_minutes": 60, "params": {"mode": "media"}},
        {
            "type": "ban",
            "user_id": "42",
            "delete_last_minutes": 2880,
            "text": "фишинг",
            "params": {"purge_hours": 48},
        },
        {"type": "reply", "text": "Предупреждение", "params": {"reply_to_message_id": "10"}},
        {"type": "notify", "text": "Инцидент", "params": {"log_chat_id": "-100"}},
        {"type": "restrict_chat", "params": {"lockdown": True}},
        {"type": "unknown_action", "params": {}},
        {"type": "kick_new", "params": {"minutes": 30}},
    ]
    results = await execute_actions(actions, adapter, chat_id="-500")
    assert adapter.calls[0][0] == "delete_message"
    assert adapter.calls[0][1]["message_id"] == "10"
    assert adapter.calls[1][1]["duration_minutes"] == 60
    assert adapter.calls[2][1]["delete_last_minutes"] == 2880
    assert adapter.calls[4][1]["chat_id"] == "-100"
    assert adapter.calls[5][1]["params"]["lockdown"] is True
    unsupported = [r for r in results if not r.ok]
    assert {r.action_type for r in unsupported} >= {"unknown_action", "kick_new"}


class FakeBot:
    def __init__(self) -> None:
        self.id = 999
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def _record(self, name: str, **kwargs: Any) -> Any:
        self.calls.append((name, kwargs))
        return SimpleNamespace(message_id=123)

    async def delete_message(self, **kwargs: Any) -> Any:
        return await self._record("delete_message", **kwargs)

    async def restrict_chat_member(self, **kwargs: Any) -> Any:
        return await self._record("restrict_chat_member", **kwargs)

    async def ban_chat_member(self, **kwargs: Any) -> Any:
        return await self._record("ban_chat_member", **kwargs)

    async def unban_chat_member(self, **kwargs: Any) -> Any:
        return await self._record("unban_chat_member", **kwargs)

    async def send_message(self, **kwargs: Any) -> Any:
        return await self._record("send_message", **kwargs)

    async def set_chat_permissions(self, **kwargs: Any) -> Any:
        return await self._record("set_chat_permissions", **kwargs)

    async def pin_chat_message(self, **kwargs: Any) -> Any:
        return await self._record("pin_chat_message", **kwargs)

    async def unpin_chat_message(self, **kwargs: Any) -> Any:
        return await self._record("unpin_chat_message", **kwargs)

    async def answer_callback_query(self, **kwargs: Any) -> Any:
        return await self._record("answer_callback_query", **kwargs)

    async def get_chat_administrators(self, **kwargs: Any) -> list[Any]:
        self.calls.append(("get_chat_administrators", kwargs))
        return [
            SimpleNamespace(user=SimpleNamespace(id=1)),
            SimpleNamespace(user=SimpleNamespace(id=2)),
        ]

    async def get_chat_member(self, **kwargs: Any) -> Any:
        self.calls.append(("get_chat_member", kwargs))
        return SimpleNamespace(
            status="administrator",
            can_delete_messages=True,
            can_restrict_members=True,
            can_pin_messages=True,
        )


@pytest.mark.asyncio
async def test_telegram_executor_actions() -> None:
    bot = FakeBot()
    executor = TelegramExecutor(bot, "ChatShield")
    await executor.delete_message("-100", "5", {})
    assert bot.calls[-1] == ("delete_message", {"chat_id": -100, "message_id": 5})

    ok = await executor.mute("-100", "42", 60, {"mode": "media"})
    assert ok is True
    assert bot.calls[-1][0] == "restrict_chat_member"
    permissions = bot.calls[-1][1]["permissions"]
    assert permissions.can_send_messages is True
    assert permissions.can_send_photos is False
    assert bot.calls[-1][1]["until_date"] == timedelta(minutes=60)

    await executor.ban("-100", "42", 2880, "phish", {})
    assert bot.calls[-1] == (
        "ban_chat_member",
        {"chat_id": -100, "user_id": 42, "revoke_messages": True},
    )

    await executor.kick("-100", "42", "kick", {})
    assert [c[0] for c in bot.calls[-2:]] == ["ban_chat_member", "unban_chat_member"]

    await executor.notify(
        "-100",
        "Инцидент",
        {"review": True, "incident_id": 7, "log_chat_id": "-200"},
    )
    assert bot.calls[-1][0] == "send_message"
    assert bot.calls[-1][1]["chat_id"] == -200
    assert bot.calls[-1][1]["reply_markup"] is not None

    await executor.answer_callback("-100", "cb1", "Готово", {})
    assert bot.calls[-1][0] == "answer_callback_query"
    assert bot.calls[-1][1]["callback_query_id"] == "cb1"

    await executor.ban("-100", "42", None, "global", {"target_chat_ids": ["-300"]})
    assert [c[1]["chat_id"] for c in bot.calls[-2:]] == [-100, -300]

    checker = CachedAdminChecker(bot)
    assert await checker.is_admin("-100", 1) is True
    assert await checker.is_admin("-100", 99) is False
    admin_calls = [c for c in bot.calls if c[0] == "get_chat_administrators"]
    assert len(admin_calls) == 1  # кеш


def test_mute_permissions_variants() -> None:
    default = build_mute_permissions(None)
    assert default.can_send_messages is False
    media = build_mute_permissions("media")
    assert media.can_send_messages is True and media.can_send_photos is False
    polls = build_mute_permissions("polls")
    assert polls.can_send_polls is False and polls.can_send_messages is True
    invite = build_mute_permissions("invite")
    assert invite.can_invite_users is False


def _fake_tg_message() -> Any:
    reply = SimpleNamespace(
        message_id=50,
        from_user=SimpleNamespace(id=7, username="victim", first_name="Вася", is_bot=False),
    )
    entity = SimpleNamespace(type="text_link", url="https://gosuslugi-pay.ru", offset=0, length=5)
    return SimpleNamespace(
        chat=SimpleNamespace(id=-1001, title="Чат", type="supergroup"),
        from_user=SimpleNamespace(
            id=10,
            username="user",
            first_name="Петя",
            last_name="Иванов",
            is_bot=False,
            full_name="Петя Иванов",
        ),
        text="кликни тут",
        caption=None,
        entities=[entity],
        message_id=100,
        reply_to_message=reply,
        forward_origin=None,
        forward_from_chat=None,
        forward_from=None,
        forward_sender_name=None,
    )


def test_telegram_mapping() -> None:
    message = _fake_tg_message()
    assert extract_urls(message) == ["https://gosuslugi-pay.ru"]
    event = message_to_event(message)
    assert event is not None
    assert event["type"] == "message"
    assert event["platform"] == "telegram"
    assert event["chat"] == {"platform": "telegram", "external_id": "-1001", "title": "Чат"}
    assert event["user"]["id"] == "10"
    assert event["user"]["name"] == "Петя Иванов"
    assert event["message"]["id"] == "100"
    assert event["message"]["urls"] == ["https://gosuslugi-pay.ru"]
    assert event["message"]["reply_to_id"] == "50"
    assert event["message"]["author_id"] == "7"

    edited = message_to_event(message, event_type="edit")
    assert edited is not None and edited["type"] == "edit"

    bot_event = message_to_event(
        SimpleNamespace(
            chat=message.chat,
            from_user=SimpleNamespace(id=999, is_bot=True),
            text="бот",
            message_id=101,
        )
    )
    assert bot_event is None

    join_message = SimpleNamespace(
        chat=message.chat,
        new_chat_members=[
            SimpleNamespace(id=11, username="new", first_name="Новичок", is_bot=False),
            SimpleNamespace(id=999, is_bot=True),
        ],
    )
    joins = join_events_from_message(join_message)
    assert len(joins) == 1 and joins[0]["type"] == "join" and joins[0]["user"]["id"] == "11"

    leave_message = SimpleNamespace(
        chat=message.chat,
        left_chat_member=SimpleNamespace(id=12, username="gone", first_name="Ушёл", is_bot=False),
    )
    leave = leave_event_from_message(leave_message)
    assert leave is not None and leave["type"] == "leave"

    callback = callback_to_event(
        SimpleNamespace(
            id="cb1",
            data="review:5:approve",
            from_user=SimpleNamespace(id=1, username="admin", first_name="Админ", is_bot=False),
            message=SimpleNamespace(chat=message.chat),
        ),
        is_admin=True,
    )
    assert callback is not None
    assert callback["type"] == "callback"
    assert callback["callback"] == {"id": "cb1", "data": "review:5:approve"}
    assert callback["user"]["is_admin"] is True


def test_vk_and_max_mapping() -> None:
    vk_event = vk_message_to_event(
        {
            "id": 5,
            "conversation_message_id": 12,
            "peer_id": 2000000001,
            "from_id": 42,
            "text": "переходи bit.ly/abc",
            "attachments": [{"type": "link", "link": {"url": "https://bit.ly/abc"}}],
        }
    )
    assert vk_event is not None
    assert vk_event["platform"] == "vk"
    assert vk_event["chat"]["external_id"] == "2000000001"
    assert vk_event["message"]["urls"] == ["https://bit.ly/abc"]
    assert extract_vk_urls([{"url": "https://x.ru"}, {"link": {"url": "https://y.ru"}}]) == [
        "https://x.ru",
        "https://y.ru",
    ]

    max_event = max_update_to_event(
        {
            "update_type": "message_created",
            "message": {
                "sender": {"user_id": 7, "name": "Иван", "username": "ivan"},
                "recipient": {"chat_id": 55, "title": "Max чат"},
                "body": {"mid": "m-1", "text": "привет"},
            },
        }
    )
    assert max_event is not None
    assert max_event["platform"] == "max"
    assert max_event["chat"]["external_id"] == "55"
    assert max_event["user"]["id"] == "7"
    assert max_event["message"]["text"] == "привет"
    assert max_event["message"]["id"] == "m-1"


def test_bot_modules_import() -> None:
    import bots.max.main
    import bots.telegram_config.main as config_main
    import bots.telegram_moderator.main as moderator_main
    import bots.telegram_support.main as support_main
    import bots.vk.main

    assert moderator_main.build_dispatcher() is not None
    assert config_main.build_dispatcher() is not None
    from bots.common.engine_client import EngineClient

    assert support_main.build_dispatcher(EngineClient("http://localhost:1", "t")) is not None
    assert bots.max.main.MAX_API_BASE.startswith("http")
    assert bots.vk.main.VK_API.startswith("https")
