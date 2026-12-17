"""MVP-тесты бота-модератора Этапа 4: команды, /link, события, журнал действий."""

from __future__ import annotations

import asyncio
import copy
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from aiogram import Bot
from aiogram.exceptions import (
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramRetryAfter,
)
from aiogram.methods import DeleteMessage

from bots.common.engine_client import EngineClient, EngineError
from bots.common.telegram import CachedAdminChecker, TelegramExecutor
from bots.telegram_moderator import main as moderator

MODERATOR_BOT_ID = 999
ENGINE_DIR = Path(__file__).resolve().parents[2] / "engine"


def _chat(
    chat_id: int = -1001,
    *,
    title: str = "Тестовый чат",
    chat_type: str = "supergroup",
) -> Any:
    return SimpleNamespace(id=chat_id, title=title, type=chat_type, username=None)


def _user(
    user_id: int = 10,
    *,
    username: str | None = "user",
    full_name: str = "Пользователь",
    is_bot: bool = False,
) -> Any:
    return SimpleNamespace(
        id=user_id,
        username=username,
        first_name=full_name.split()[0] if full_name else None,
        last_name=None,
        full_name=full_name,
        is_bot=is_bot,
    )


def _reply_message(
    message_id: int = 50,
    user_id: int = 501,
    username: str = "victim",
) -> Any:
    return SimpleNamespace(
        message_id=message_id,
        from_user=_user(user_id, username=username, full_name="Жертва"),
    )


def _message(
    *,
    chat: Any | None = None,
    from_user: Any | None = None,
    text: str | None = "",
    caption: str | None = None,
    message_id: int = 77,
    reply_to_message: Any | None = None,
    sender_chat: Any | None = None,
    new_chat_members: list[Any] | None = None,
    left_chat_member: Any | None = None,
) -> Any:
    return SimpleNamespace(
        chat=chat or _chat(),
        from_user=_user() if from_user is None else from_user,
        sender_chat=sender_chat,
        text=text,
        caption=caption,
        message_id=message_id,
        reply_to_message=reply_to_message,
        new_chat_members=new_chat_members,
        left_chat_member=left_chat_member,
        entities=[],
        caption_entities=[],
        forward_origin=None,
        forward_from_chat=None,
        forward_from=None,
        forward_sender_name=None,
    )


def _settings(bot_username: str = "mybot") -> Any:
    return SimpleNamespace(
        telegram_moderator_bot_username=bot_username,
        brand_name="ChatShield",
    )


def _bad_request(method: Any, text: str = "Bad Request: not enough rights") -> Exception:
    return TelegramBadRequest(method=method, message=text)


def _forbidden(method: Any, text: str = "Forbidden: not enough rights") -> Exception:
    return TelegramForbiddenError(method=method, message=text)


class FakeBot:
    def __init__(self) -> None:
        self.id = MODERATOR_BOT_ID
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.admin_ids: set[int] = set()
        self.errors: dict[str, Exception] = {}
        self.commands: list[Any] = []
        self.bot_member = SimpleNamespace(
            status="administrator",
            can_delete_messages=True,
            can_restrict_members=True,
            can_pin_messages=True,
        )
        self.member_overrides: dict[int, Any] = {}

    async def _record(self, name: str, **kwargs: Any) -> Any:
        self.calls.append((name, kwargs))
        error = self.errors.get(name)
        if error is not None:
            raise error
        return SimpleNamespace(message_id=kwargs.get("message_id", 123))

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

    async def set_my_commands(self, commands: list[Any]) -> bool:
        self.calls.append(("set_my_commands", {"commands": list(commands)}))
        self.commands = list(commands)
        return True

    async def get_chat_administrators(self, **kwargs: Any) -> list[Any]:
        self.calls.append(("get_chat_administrators", kwargs))
        return [SimpleNamespace(user=SimpleNamespace(id=uid)) for uid in self.admin_ids]

    async def get_chat_member(self, **kwargs: Any) -> Any:
        self.calls.append(("get_chat_member", kwargs))
        user_id = int(kwargs["user_id"])
        if user_id in self.member_overrides:
            return self.member_overrides[user_id]
        if user_id == self.id:
            return self.bot_member
        if user_id in self.admin_ids:
            return SimpleNamespace(
                status="administrator",
                can_delete_messages=True,
                can_restrict_members=True,
                can_pin_messages=True,
            )
        return SimpleNamespace(status="member")


def _event_response(
    *,
    actions: list[dict[str, Any]] | None = None,
    verdict: str = "allow",
    incident_id: int | None = None,
    **overrides: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "actions": actions or [],
        "verdict": verdict,
        "action": verdict,
        "score": 0,
        "category": None,
        "categories": [],
        "layer": "L0",
        "explanation": "",
        "incident_id": incident_id,
        "requires_manual_review": False,
        "trace": {},
    }
    payload.update(overrides)
    return payload


def _command_response(
    *,
    ok: bool = True,
    text: str | None = "Готово.",
    actions: list[dict[str, Any]] | None = None,
    silent: bool = False,
    error: str | None = None,
    incident_id: int | None = None,
) -> dict[str, Any]:
    return {
        "ok": ok,
        "text": text,
        "actions": actions or [],
        "silent": silent,
        "error": error,
        "incident_id": incident_id,
    }


type Handler = Callable[[dict[str, Any]], dict[str, Any] | Awaitable[dict[str, Any]]]


class FakeEngineClient:
    async def media_plan(self, event: dict[str, Any]) -> str | None:
        return None

    def __init__(
        self,
        *,
        event_handler: Handler | None = None,
        command_handler: Handler | None = None,
        valid_codes: list[str] | None = None,
        org_id: int = 42,
    ) -> None:
        self.events: list[dict[str, Any]] = []
        self.event_responses: list[dict[str, Any]] = []
        self.commands: list[dict[str, Any]] = []
        self.link_calls: list[dict[str, Any]] = []
        self.unlink_calls: list[dict[str, Any]] = []
        self.report_calls: list[list[dict[str, Any]]] = []
        self.event_handler = event_handler
        self.command_handler = command_handler
        self.valid_codes = set(valid_codes or [])
        self.used_codes: list[str] = []
        self.org_id = org_id

    async def send_event(self, event: dict[str, Any]) -> dict[str, Any]:
        self.events.append(copy.deepcopy(event))
        if self.event_handler is not None:
            result = self.event_handler(event)
            if not isinstance(result, dict):
                result = await result
            self.event_responses.append(copy.deepcopy(result))
            return result
        response = _event_response()
        self.event_responses.append(copy.deepcopy(response))
        return response

    async def send_command(self, command: dict[str, Any]) -> dict[str, Any]:
        self.commands.append(copy.deepcopy(command))
        if self.command_handler is not None:
            result = self.command_handler(command)
            if not isinstance(result, dict):
                result = await result
            return result
        return _command_response()

    async def report_action_results(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        self.report_calls.append(copy.deepcopy(items))
        return {"ok": True, "recorded": len(items), "ids": list(range(1, len(items) + 1))}

    async def unlink_chat(self, **kwargs: Any) -> dict[str, Any]:
        self.unlink_calls.append(kwargs)
        return {"ok": True}

    async def link_chat(
        self,
        *,
        code: str,
        platform: str,
        external_chat_id: str,
        title: str | None = None,
        actor_telegram_id: int | None = None,
    ) -> dict[str, Any]:
        self.link_calls.append(
            {
                "code": code,
                "platform": platform,
                "external_chat_id": external_chat_id,
                "title": title,
                "actor_telegram_id": actor_telegram_id,
            }
        )
        if code not in self.valid_codes or code in self.used_codes:
            raise EngineError("Код приглашения недействителен или истёк", 400)
        self.used_codes.append(code)
        return {
            "ok": True,
            "chat_id": 1,
            "org_id": self.org_id,
            "title": title,
            "platform": platform,
            "external_id": external_chat_id,
        }


def _delete_calls(bot: FakeBot) -> list[dict[str, Any]]:
    return [kwargs for name, kwargs in bot.calls if name == "delete_message"]


async def _dispatch_message(
    message: Any,
    *,
    bot: FakeBot,
    client: FakeEngineClient,
    checker: CachedAdminChecker | None = None,
    executor: TelegramExecutor | None = None,
) -> None:
    await moderator.on_message(
        message,
        cast(Bot, bot),
        cast(EngineClient, client),
        _settings(),
        executor or TelegramExecutor(bot),
        checker or CachedAdminChecker(bot),
    )


async def _dispatch_edit(
    message: Any,
    *,
    bot: FakeBot,
    client: FakeEngineClient | EngineClient,
    checker: CachedAdminChecker | None = None,
    executor: TelegramExecutor | None = None,
) -> None:
    await moderator.on_edited_message(
        message,
        cast(Bot, bot),
        cast(EngineClient, client),
        executor or TelegramExecutor(bot),
        checker or CachedAdminChecker(bot),
    )


def test_moderator_commands_cover_full_catalog() -> None:
    required = {
        "link",
        "check",
        "mode",
        "threshold",
        "warn",
        "unwarn",
        "warns",
        "mute",
        "smute",
        "dmute",
        "unmute",
        "ban",
        "sban",
        "dban",
        "unban",
        "kick",
        "skick",
        "dkick",
        "wipe",
        "ro",
        "rooff",
        "wl",
        "diag",
        "report",
        "pin",
        "unpin",
        "stats",
        "rules",
        "raid",
        "raidoff",
    }
    assert required <= set(moderator.MODERATOR_COMMANDS)
    assert len(moderator.MODERATOR_COMMANDS) <= 100
    assert len(set(moderator.MODERATOR_COMMANDS)) == len(moderator.MODERATOR_COMMANDS)


@pytest.mark.asyncio
async def test_setup_commands_sets_full_catalog_in_order() -> None:
    bot = FakeBot()
    await moderator.setup_commands(bot)  # type: ignore[arg-type]
    calls = [c for c in bot.calls if c[0] == "set_my_commands"]
    assert len(calls) == 1
    commands = calls[0][1]["commands"]
    assert [cmd.command for cmd in commands] == list(moderator.MODERATOR_COMMANDS)
    assert len(commands) == len(moderator.MODERATOR_COMMANDS)
    assert all(cmd.description for cmd in commands)


def test_parse_moderator_command_catalog_and_rejections() -> None:
    assert moderator.parse_moderator_command("/link CODE12") is not None
    link = moderator.parse_moderator_command("/link CODE12")
    assert link is not None and link.command == "link" and link.args == ["CODE12"]

    check = moderator.parse_moderator_command("/check что это за ссылка?")
    assert check is not None
    assert check.command == "check"
    assert check.text == "что это за ссылка?"

    mode = moderator.parse_moderator_command("/mode auto")
    assert mode is not None and mode.command == "mode" and mode.args == ["auto"]

    threshold = moderator.parse_moderator_command("/threshold 30 70")
    assert threshold is not None and threshold.command == "threshold"
    assert threshold.args == ["30", "70"]

    warn = moderator.parse_moderator_command("/warn @user причина")
    assert warn is not None
    assert warn.command == "warn"
    assert warn.target_username == "user"
    assert warn.reason == "причина"

    mute = moderator.parse_moderator_command("/mute 123456 2h причина")
    assert mute is not None
    assert mute.command == "mute"
    assert mute.target_user_id == "123456"
    assert mute.duration_minutes == 120
    assert mute.reason == "причина"

    ban = moderator.parse_moderator_command(
        "/ban\nСпам и фишинг",
        reply_user_id="501",
        reply_message_id="50",
    )
    assert ban is not None
    assert ban.command == "ban"
    assert ban.target_user_id == "501"
    assert ban.message_id == "50"
    assert ban.reason == "Спам и фишинг"

    kick = moderator.parse_moderator_command("/kick @user причина")
    assert kick is not None
    assert kick.command == "kick"
    assert kick.target_username == "user"
    assert kick.reason == "причина"

    stats = moderator.parse_moderator_command("/stats")
    assert stats is not None and stats.command == "stats" and stats.args == []

    rules = moderator.parse_moderator_command("/rules Не спамить\nБез оскорблений")
    assert rules is not None
    assert rules.command == "rules"
    assert rules.text == "Не спамить\nБез оскорблений"

    for raw in ("/help", "/pban @user", "/kickall", "/diag", "/raid", "/wl"):
        assert moderator.parse_moderator_command(raw) is not None, raw
    for raw in ("/unknown", "/start CODE12", "help"):
        assert moderator.parse_moderator_command(raw) is None, raw


@pytest.mark.asyncio
async def test_all_commands_except_link_go_to_engine_commands(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 0
    monkeypatch.setattr("bots.common.telegram.monotonic", lambda: now)
    bot = FakeBot()
    bot.admin_ids = {10}
    client = FakeEngineClient(
        command_handler=lambda _cmd: _command_response(text=None, silent=True, actions=[])
    )
    checker = CachedAdminChecker(bot)
    executor = TelegramExecutor(bot)

    cases: list[tuple[Any, str, dict[str, Any]]] = [
        (
            _message(text="/check что это за ссылка?", message_id=101),
            "check",
            {
                "target": {"user_id": None, "username": None, "message_id": None},
                "reason": None,
                "args": ["что", "это", "за", "ссылка?"],
                "meta": {"text": "что это за ссылка?", "reply_message_id": None},
            },
        ),
        (
            _message(text="/mode auto", message_id=102),
            "mode",
            {
                "target": {"user_id": None, "username": None, "message_id": None},
                "reason": None,
                "args": ["auto"],
                "meta": {"text": "", "reply_message_id": None},
            },
        ),
        (
            _message(text="/threshold 30 70", message_id=103),
            "threshold",
            {
                "target": {"user_id": None, "username": None, "message_id": None},
                "reason": None,
                "args": ["30", "70"],
                "meta": {"text": "", "reply_message_id": None},
            },
        ),
        (
            _message(text="/warn @user причина", message_id=104),
            "warn",
            {
                "target": {"user_id": None, "username": "user", "message_id": None},
                "reason": "причина",
                "meta": {"text": "", "reply_message_id": None},
            },
        ),
        (
            _message(text="/mute 123456 2h причина", message_id=105),
            "mute",
            {
                "target": {"user_id": "123456", "username": None, "message_id": None},
                "reason": "причина",
                "meta": {"text": "", "reply_message_id": None, "duration_minutes": 120},
            },
        ),
        (
            _message(
                text="/ban\nСпам и фишинг",
                message_id=106,
                reply_to_message=_reply_message(50, 501, "victim"),
            ),
            "ban",
            {
                "target": {"user_id": "501", "username": None, "message_id": "50"},
                "reason": "Спам и фишинг",
                "meta": {"text": "", "reply_message_id": "50"},
            },
        ),
        (
            _message(text="/kick @user причина", message_id=107),
            "kick",
            {
                "target": {"user_id": None, "username": "user", "message_id": None},
                "reason": "причина",
                "meta": {"text": "", "reply_message_id": None},
            },
        ),
        (
            _message(text="/stats", message_id=108),
            "stats",
            {
                "target": {"user_id": None, "username": None, "message_id": None},
                "reason": None,
                "args": [],
                "meta": {"text": "", "reply_message_id": None},
            },
        ),
        (
            _message(text="/rules Не спамить", message_id=109),
            "rules",
            {
                "target": {"user_id": None, "username": None, "message_id": None},
                "reason": None,
                "meta": {
                    "text": "Не спамить",
                    "reply_message_id": None,
                },
            },
        ),
    ]

    for message, command_name, expected in cases:
        now += 2
        await moderator.on_message(
            message,
            cast(Bot, bot),
            cast(EngineClient, client),
            _settings(),
            executor,
            checker,  # type: ignore[arg-type]
        )
        assert client.commands, command_name
        request = client.commands[-1]
        assert request["command"] == command_name
        assert request["platform"] == "telegram"
        assert request["chat"]["external_id"] == str(message.chat.id)
        assert request["actor"]["id"] == "10"
        assert request["actor"]["is_admin"] is True
        assert request["target"] == expected["target"], command_name
        assert request["reason"] == expected["reason"], command_name
        if "args" in expected:
            assert request["args"] == expected["args"], command_name
        assert request["meta"] == expected["meta"], command_name
    assert len(client.commands) == 9
    assert len(client.link_calls) == 0
    assert client.events == []

    for raw in ("/unknown", "/start"):
        await moderator.on_message(
            _message(text=raw, message_id=200),
            cast(Bot, bot),
            cast(EngineClient, client),
            _settings(),
            executor,
            checker,  # type: ignore[arg-type]
        )
    assert len(client.commands) == 9
    assert len(client.events) == 0
    assert [kw["message_id"] for name, kw in bot.calls if name == "delete_message"] == [
        101,
        102,
        103,
        108,
    ]


@pytest.mark.asyncio
async def test_link_non_admin_denied_and_code_not_spent() -> None:
    bot = FakeBot()
    client = FakeEngineClient(valid_codes=["JOIN42"])
    executor = TelegramExecutor(bot)
    message = _message(
        chat=_chat(-1002, title="Клуб"),
        from_user=_user(10, username="guest", full_name="Гость"),
        text="/link join42",
        message_id=301,
    )
    await moderator.on_message(
        message,
        cast(Bot, bot),
        cast(EngineClient, client),
        _settings(),
        executor,
        CachedAdminChecker(bot),  # type: ignore[arg-type]
    )
    assert client.link_calls == []
    assert client.used_codes == []
    replies = [kw for name, kw in bot.calls if name == "send_message"]
    assert len(replies) == 1
    assert "Недостаточно прав" in replies[0]["text"]
    assert replies[0]["chat_id"] == 10
    assert bot.calls[0][0] == "delete_message"
    member_checks = [kw for name, kw in bot.calls if name == "get_chat_member"]
    assert member_checks and member_checks[-1]["user_id"] == 10


@pytest.mark.asyncio
async def test_link_admin_success_and_reuse_error() -> None:
    bot = FakeBot()
    bot.admin_ids = {10}
    client = FakeEngineClient(valid_codes=["JOIN42"], org_id=77)
    executor = TelegramExecutor(bot)
    checker = CachedAdminChecker(bot)
    message = _message(
        chat=_chat(-1003, title="Клуб"),
        from_user=_user(10, username="admin", full_name="Админ"),
        text="/link join42",
        message_id=302,
    )
    await moderator.on_message(
        message,
        cast(Bot, bot),
        cast(EngineClient, client),
        _settings(),
        executor,
        checker,  # type: ignore[arg-type]
    )
    assert client.link_calls == [
        {
            "code": "JOIN42",
            "platform": "telegram",
            "external_chat_id": "-1003",
            "title": "Клуб",
            "actor_telegram_id": 10,
        }
    ]
    assert client.used_codes == ["JOIN42"]
    replies = [kw for name, kw in bot.calls if name == "send_message"]
    assert len(replies) == 1
    assert "Чат подключён" in replies[0]["text"]
    assert "#77" in replies[0]["text"]
    member_checks = [kw for name, kw in bot.calls if name == "get_chat_member"]
    assert any(kw["user_id"] == 10 for kw in member_checks)

    await moderator.on_message(
        _message(
            chat=_chat(-1004, title="Другой клуб"),
            from_user=_user(10, username="admin", full_name="Админ"),
            text="/link JOIN42",
            message_id=303,
        ),
        cast(Bot, bot),
        cast(EngineClient, client),
        _settings(),
        executor,
        checker,  # type: ignore[arg-type]
    )
    assert len(client.link_calls) == 2
    assert client.used_codes == ["JOIN42"]
    replies = [kw for name, kw in bot.calls if name == "send_message"]
    assert len(replies) == 2
    assert "Не удалось подключить чат" in replies[-1]["text"]
    assert "недействителен" in replies[-1]["text"]


@pytest.mark.asyncio
async def test_link_requires_explicit_slash_command() -> None:
    bot = FakeBot()
    bot.admin_ids = {10}
    client = FakeEngineClient(valid_codes=["START42"], org_id=88)
    executor = TelegramExecutor(bot)
    checker = CachedAdminChecker(bot)
    for index, text in enumerate(
        (
            "/start start42",
            "/start@mybot START42",
            "link START42",
            "/link@otherbot START42",
            "/link START42 extra",
        )
    ):
        await moderator.on_message(
            _message(
                chat=_chat(-1007 - index, title=f"Deep {index}"),
                from_user=_user(10, username="admin", full_name="Админ"),
                text=text,
                message_id=310 + index,
            ),
            cast(Bot, bot),
            cast(EngineClient, client),
            _settings(),
            executor,
            checker,  # type: ignore[arg-type]
        )
    assert client.link_calls == []
    assert client.used_codes == []
    await moderator.on_message(
        _message(chat=_chat(), from_user=_user(), text="/ec_link@mybot START42", message_id=320),
        cast(Bot, bot),
        cast(EngineClient, client),
        _settings(),
        executor,
        checker,
    )
    assert client.used_codes == ["START42"]

    # Сообщение, адресованное другому боту, не расходует код.
    other = FakeEngineClient(valid_codes=["OTHER7"])
    await moderator.on_message(
        _message(
            chat=_chat(-1009, title="Other"),
            from_user=_user(10, username="admin", full_name="Админ"),
            text="/start@otherbot OTHER7",
            message_id=312,
        ),
        cast(Bot, FakeBot()),
        cast(EngineClient, other),
        _settings(),
        TelegramExecutor(FakeBot()),
        CachedAdminChecker(FakeBot()),  # type: ignore[arg-type]
    )
    assert other.link_calls == []
    assert other.used_codes == []


@pytest.mark.asyncio
async def test_link_anonymous_admin_denied() -> None:
    bot = FakeBot()
    chat = _chat(-1005, title="Анонимный чат")
    client = FakeEngineClient(valid_codes=["ANON1"])
    executor = TelegramExecutor(bot)
    message = _message(
        chat=chat,
        from_user=_user(
            1087968824,
            username="GroupAnonymousBot",
            full_name="GroupAnonymousBot",
            is_bot=True,
        ),
        sender_chat=SimpleNamespace(id=chat.id, username="anon_chat", title="Анонимный чат"),
        text="/link anon1",
        message_id=304,
    )
    await moderator.on_message(
        message,
        cast(Bot, bot),
        cast(EngineClient, client),
        _settings(),
        executor,
        CachedAdminChecker(bot),  # type: ignore[arg-type]
    )
    assert not client.link_calls and not client.used_codes


@pytest.mark.asyncio
async def test_forwarded_or_unverified_binding_fails_closed() -> None:
    bot = FakeBot()
    client = FakeEngineClient(valid_codes=["TEST42"])
    for text in ("/unlink", "/link TEST42"):
        message = _message(chat=_chat(), from_user=_user(), text=text, message_id=305)
        message.forward_origin = SimpleNamespace(type="user")
        bot.member_overrides[10] = SimpleNamespace(status="creator")
        await moderator.on_message(
            message,
            cast(Bot, bot),
            cast(EngineClient, client),
            _settings(),
            TelegramExecutor(bot),
            CachedAdminChecker(bot),
        )
        message.forward_origin = None
        bot.member_overrides[10] = None
        await moderator.on_message(
            message,
            cast(Bot, bot),
            cast(EngineClient, client),
            _settings(),
            TelegramExecutor(bot),
            CachedAdminChecker(bot),
        )
    assert not client.link_calls and not client.unlink_calls


@pytest.mark.asyncio
async def test_unlink_requires_live_creator() -> None:
    bot = FakeBot()
    client = FakeEngineClient()
    checker = CachedAdminChecker(bot)
    executor = TelegramExecutor(bot)
    command = "/unlink"
    for index, status in enumerate(
        ("administrator", "member", "creator", "administrator", "creator", "creator")
    ):
        bot.member_overrides[10] = SimpleNamespace(status=status)
        await moderator.on_message(
            _message(chat=_chat(), from_user=_user(), text=command, message_id=305 + index),
            cast(Bot, bot),
            cast(EngineClient, client),
            _settings(),
            executor,
            checker,
        )
        if index < 4:
            assert not client.unlink_calls
        if index == 2:
            warning = bot.calls[-1][1]
            assert warning["chat_id"] == 10
            assert "историю" in warning["text"] and "настройки" in warning["text"]
            command = warning["text"].splitlines()[-1]
    assert len([name for name, _ in bot.calls if name == "get_chat_member"]) == 6
    assert client.unlink_calls == [{"external_chat_id": "-1001", "actor_telegram_id": 10}]


@pytest.mark.asyncio
async def test_bot_added_sends_admin_rights_and_join_events() -> None:
    bot = FakeBot()
    client = FakeEngineClient()
    executor = TelegramExecutor(bot)
    bot_member = _user(MODERATOR_BOT_ID, username="mybot", full_name="Модератор", is_bot=True)
    new_user = _user(11, username="newbie", full_name="Новичок", is_bot=False)
    message = _message(
        chat=_chat(-1006, title="Чат"),
        from_user=_user(10, username="admin", full_name="Админ"),
        text=None,
        caption=None,
        message_id=401,
        new_chat_members=[bot_member, new_user],
    )
    await moderator.on_message(
        message,
        cast(Bot, bot),
        cast(EngineClient, client),
        _settings(),
        executor,
        CachedAdminChecker(bot),  # type: ignore[arg-type]
    )
    member_checks = [kw for name, kw in bot.calls if name == "get_chat_member"]
    assert any(kw["chat_id"] == -1006 and kw["user_id"] == MODERATOR_BOT_ID for kw in member_checks)
    replies = [kw for name, kw in bot.calls if name == "send_message"]
    assert len(replies) == 1
    assert "Проверка прав бота" in replies[0]["text"]
    assert "Всё готово к модерации" in replies[0]["text"]
    assert len(client.events) == 3
    added, join, service = client.events
    assert added["type"] == "bot_added"
    assert service["message"]["attachments"] == [{"kind": "join"}]
    assert join["type"] == "join"
    assert join["platform"] == "telegram"
    assert join["chat"]["external_id"] == "-1006"
    assert join["user"]["id"] == "11"


@pytest.mark.asyncio
async def test_only_message_edit_join_events_and_no_callbacks() -> None:
    bot = FakeBot()
    client = FakeEngineClient()
    executor = TelegramExecutor(bot)
    checker = CachedAdminChecker(bot)

    await _dispatch_message(
        _message(text="обычное сообщение", message_id=501),
        bot=bot,
        client=client,
        checker=checker,
        executor=executor,
    )
    assert client.events[-1]["type"] == "message"

    await _dispatch_edit(
        _message(text="исправленное сообщение", message_id=501),
        bot=bot,
        client=client,
        checker=checker,
        executor=executor,
    )
    assert client.events[-1]["type"] == "edit"

    await _dispatch_message(
        _message(
            text=None,
            caption=None,
            message_id=502,
            new_chat_members=[_user(12, username="joined", full_name="Вошедший")],
        ),
        bot=bot,
        client=client,
        checker=checker,
        executor=executor,
    )
    assert client.events[-2]["type"] == "join"
    assert client.events[-2]["user"]["id"] == "12"
    assert client.events[-1]["message"]["attachments"] == [{"kind": "join"}]

    sent_before = len(client.events)
    await _dispatch_message(
        _message(
            chat=_chat(-1001, chat_type="private"),
            text="приватное сообщение",
            message_id=503,
        ),
        bot=bot,
        client=client,
        checker=checker,
        executor=executor,
    )
    await _dispatch_edit(
        _message(
            chat=_chat(-1001, chat_type="private"),
            text="приватное редактирование",
            message_id=504,
        ),
        bot=bot,
        client=client,
        checker=checker,
        executor=executor,
    )
    assert len(client.events) == sent_before

    assert len(moderator.router.callback_query.handlers) == 1
    assert moderator.router.callback_query.handlers[0].callback is moderator.on_callback_query
    assert len(moderator.router.chat_member.handlers) == 1
    assert moderator.router.chat_member.handlers[0].callback is moderator.on_chat_member
    assert len(moderator.router.chat_join_request.handlers) == 1
    assert moderator.router.chat_join_request.handlers[0].callback is moderator.on_chat_join_request
    assert len(moderator.router.message.handlers) == 1
    assert moderator.router.message.handlers[0].callback is moderator.on_message
    assert len(moderator.router.edited_message.handlers) == 1
    assert moderator.router.edited_message.handlers[0].callback is moderator.on_edited_message


def test_build_dispatcher_includes_router(monkeypatch: pytest.MonkeyPatch) -> None:
    from aiogram import Router

    fresh = Router()
    fresh.message.register(moderator.on_message)
    fresh.edited_message.register(moderator.on_edited_message)
    monkeypatch.setattr(moderator, "router", fresh)
    dispatcher = moderator.build_dispatcher()
    assert dispatcher is not None
    assert dispatcher.sub_routers == [fresh]


@pytest.mark.asyncio
async def test_left_chat_member_only_sent_as_service_message() -> None:
    bot = FakeBot()
    client = FakeEngineClient()
    executor = TelegramExecutor(bot)
    leaver = _user(13, username="gone", full_name="Ушедший")
    message = _message(
        from_user=leaver,
        text=None,
        caption=None,
        message_id=601,
        left_chat_member=leaver,
    )
    await _dispatch_message(
        message,
        bot=bot,
        client=client,
        checker=CachedAdminChecker(bot),
        executor=executor,
    )
    assert len(client.events) == 1
    assert client.events[0]["type"] == "message"
    assert client.events[0]["message"]["attachments"] == [{"kind": "leave"}]


@pytest.mark.asyncio
async def test_edit_dedup_end_to_end_through_real_fastapi_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os
    import sys

    from sqlalchemy import select
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    if str(ENGINE_DIR) not in sys.path:
        sys.path.insert(0, str(ENGINE_DIR))
    os.environ.setdefault("INTERNAL_SERVICE_TOKEN", "dev-internal-token-change-me")
    default_db = "postgresql+asyncpg://postgres@localhost:5432/chat_shield_test"
    test_url = os.environ.get("TEST_DATABASE_URL") or default_db
    test_db_name = test_url.rsplit("/", 1)[-1].split("?", 1)[0]
    if not (test_db_name.endswith("_test") or "_verify" in test_db_name):
        raise RuntimeError(f"Unsafe test database name for verification: {test_db_name!r}")
    os.environ["DATABASE_URL"] = test_url

    from app.cache.base import MemoryCache, set_cache
    from app.config import get_settings
    from app.db import normalize_db_url, set_engine_for_tests
    from app.main import create_app
    from app.models.entities import ActionExecution, Base, Incident

    monkeypatch.setattr(get_settings(), "superadmin_telegram_ids", "555001")
    db_engine = create_async_engine(normalize_db_url(test_url), poolclass=NullPool)
    async with db_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    set_engine_for_tests(db_engine)
    set_cache(MemoryCache())
    application = create_app()
    internal_token = os.environ["INTERNAL_SERVICE_TOKEN"]
    internal_headers = {"X-Internal-Token": internal_token}
    client: EngineClient | None = None
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=application),
            base_url="http://engine.test",
        ) as api:
            started = await api.post(
                "/internal/config/start",
                headers=internal_headers,
                json={"telegram_id": 555001, "username": "owner", "name": "Owner"},
            )
            assert started.status_code == 200, started.text
            created = await api.post(
                "/internal/config/organizations/create",
                headers=internal_headers,
                json={"telegram_id": 555001, "name": "E2E Org"},
            )
            assert created.status_code == 200, created.text
            assert created.json()["org"]["status"] == "approved"
            code_resp = await api.post(
                "/internal/config/chat-link-code",
                headers=internal_headers,
                json={"telegram_id": 555001},
            )
            assert code_resp.status_code == 200, code_resp.text
            code = code_resp.json()["code"]
            linked = await api.post(
                "/internal/link-chat",
                headers=internal_headers,
                json={
                    "code": code,
                    "external_chat_id": "-100777",
                    "title": "E2E чат",
                    "actor_telegram_id": 555001,
                },
            )
            assert linked.status_code == 200, linked.text
            configured = await api.post(
                "/internal/config/chat-settings",
                headers=internal_headers,
                json={
                    "telegram_id": 555001,
                    "external_chat_id": "-100777",
                    "mode": "auto",
                    "review_threshold": 40,
                    "block_threshold": 70,
                },
            )
            assert configured.status_code == 200, configured.text

        client = EngineClient(
            "http://engine.test",
            internal_token,
            transport=httpx.ASGITransport(app=application),
        )
        bot = FakeBot()
        executor = TelegramExecutor(bot)
        checker = CachedAdminChecker(bot)
        chat = _chat(-100777, title="E2E чат")
        author = _user(20, username=None, full_name="Автор")
        factory = async_sessionmaker(db_engine, expire_on_commit=False)

        await _dispatch_edit(
            _message(
                chat=chat,
                from_user=author,
                text="Обычный привет",
                message_id=900,
            ),
            bot=bot,
            client=client,
            checker=checker,
            executor=executor,
        )
        assert _delete_calls(bot) == []

        violation = _message(
            chat=chat,
            from_user=author,
            text="Срочно! Ваш аккаунт Госуслуг заблокирован, подтвердите на gosuslugi-pay.ru",
            message_id=900,
        )
        await _dispatch_edit(
            violation,
            bot=bot,
            client=client,
            checker=checker,
            executor=executor,
        )
        assert len(_delete_calls(bot)) == 1
        async with factory() as session:
            incidents = list((await session.execute(select(Incident))).scalars().all())
            executions = list((await session.execute(select(ActionExecution))).scalars().all())
        assert len(incidents) == 1
        assert incidents[0].message_revision
        assert executions
        executions_first = len(executions)
        assert all(row.incident_id == incidents[0].id for row in executions)

        await _dispatch_edit(
            violation,
            bot=bot,
            client=client,
            checker=checker,
            executor=executor,
        )
        assert len(_delete_calls(bot)) == 1
        async with factory() as session:
            incidents_dup = list((await session.execute(select(Incident))).scalars().all())
            executions_dup = list((await session.execute(select(ActionExecution))).scalars().all())
        assert len(incidents_dup) == 1
        assert len(executions_dup) == executions_first

        new_violation = _message(
            chat=chat,
            from_user=author,
            text="Аккаунт Госуслуг заблокирован! Срочно подтвердите данные на gosuslugi-pay.ru/login",
            message_id=900,
        )
        await _dispatch_edit(
            new_violation,
            bot=bot,
            client=client,
            checker=checker,
            executor=executor,
        )
        assert len(_delete_calls(bot)) == 2
        async with factory() as session:
            incidents_new = list(
                (await session.execute(select(Incident).order_by(Incident.id))).scalars().all()
            )
            executions_new = list((await session.execute(select(ActionExecution))).scalars().all())
        assert len(incidents_new) == 2
        assert all(incident.username is None for incident in incidents_new)
        revisions = {incident.message_revision for incident in incidents_new}
        assert len(revisions) == 2
        assert None not in revisions
        assert len(executions_new) > executions_first
        assert {row.incident_id for row in executions_new} == {
            incident.id for incident in incidents_new
        }
    finally:
        if client is not None:
            await client.close()
        await db_engine.dispose()
        set_cache(None)


@pytest.mark.asyncio
async def test_event_block_journal_items_are_structured() -> None:
    bot = FakeBot()
    actions = [
        {"type": "delete_message", "message_id": "77", "params": {}},
        {"type": "warn", "user_id": "501", "text": "фишинг"},
        {"type": "reply", "text": "Нарушение удалено", "params": {}},
    ]
    client = FakeEngineClient(
        event_handler=lambda _event: _event_response(
            actions=actions,
            verdict="block",
            incident_id=123,
            score=91,
            category="PHISHING",
            categories=["PHISHING"],
            layer="L1",
            explanation="фишинговая ссылка",
            requires_manual_review=False,
        )
    )
    executor = TelegramExecutor(bot)
    message = _message(text="переходи на gosuslugi-pay.ru", message_id=77)
    await _dispatch_message(
        message,
        bot=bot,
        client=client,
        checker=CachedAdminChecker(bot),
        executor=executor,
    )
    action_calls = [c for c in bot.calls if c[0] != "get_chat_administrators"]
    assert action_calls.pop(0) == ("get_chat_member", {"chat_id": -1001, "user_id": bot.id})
    assert [name for name, _ in action_calls] == [
        "delete_message",
        "send_message",
        "send_message",
    ]
    assert action_calls[0][1] == {"chat_id": -1001, "message_id": 77}
    assert action_calls[1][1] == {
        "chat_id": -1001,
        "text": "фишинг",
        "reply_to_message_id": 77,
    }
    assert action_calls[2][1]["chat_id"] == -1001
    assert action_calls[2][1]["text"] == "Нарушение удалено"
    assert action_calls[2][1]["reply_to_message_id"] == 77

    assert len(client.report_calls) == 1
    items = client.report_calls[0]
    assert len(items) == 3
    assert [item["action_type"] for item in items] == [
        "delete_message",
        "warn",
        "reply",
    ]
    for index, item in enumerate(items):
        assert item["platform"] == "telegram"
        assert item["external_chat_id"] == "-1001"
        assert item["incident_id"] == 123
        assert item["message_id"] == "77"
        assert item["verdict"]["source"] == "event"
        assert item["verdict"]["verdict"] == "block"
        assert item["verdict"]["incident_id"] == 123
        assert item["verdict"]["action"] == "block"
        assert item["verdict"]["score"] == 91
        assert item["verdict"]["category"] == "PHISHING"
        assert item["verdict"]["categories"] == ["PHISHING"]
        assert item["verdict"]["layer"] == "L1"
        assert item["verdict"]["explanation"] == "фишинговая ссылка"
        assert item["verdict"]["requires_manual_review"] is False
        assert item["attempt"]["type"] == item["action_type"]
        assert item["attempt"]["payload"]["type"] == item["action_type"]
        assert item["attempt"]["chat_id"] == "-1001"
        assert item["attempt"]["index"] == index
        assert item["attempt"]["attempted"] is True
        assert item["result"]["ok"] is True
        assert item["result"]["error_type"] == ""
        assert item["result"]["error_code"] is None
        assert "detail" in item["result"]


@pytest.mark.asyncio
async def test_warn_executor_sends_telegram_message_and_returns_rights_failure() -> None:
    bot = FakeBot()
    executor = TelegramExecutor(bot)
    ok = await executor.warn(-1001, 501, "⚠️ Предупреждение", {"reply_to_message_id": "77"})
    assert ok is True
    assert bot.calls[-1] == (
        "send_message",
        {"chat_id": -1001, "text": "⚠️ Предупреждение", "reply_to_message_id": 77},
    )

    bot.errors["send_message"] = _forbidden(
        DeleteMessage(chat_id=-1001, message_id=77),
        "Forbidden: not enough rights to send message",
    )
    failed = await executor.warn(-1001, 501, "⚠️ Предупреждение", {})
    assert isinstance(failed, dict)
    assert failed["ok"] is False
    assert failed["error_type"] == "TelegramForbiddenError"
    assert failed["error_code"] == 403
    assert "not enough rights" in failed["detail"]


@pytest.mark.asyncio
async def test_warn_event_success_and_rights_failure_are_journaled() -> None:
    bot = FakeBot()
    client = FakeEngineClient(
        event_handler=lambda _event: _event_response(
            actions=[{"type": "warn", "user_id": "501", "text": "⚠️ Предупреждение"}],
            verdict="block",
            incident_id=401,
        )
    )
    executor = TelegramExecutor(bot)
    checker = CachedAdminChecker(bot)
    await _dispatch_message(
        _message(text="нарушение правил", message_id=77),
        bot=bot,
        client=client,
        checker=checker,
        executor=executor,
    )
    send_calls = [kw for name, kw in bot.calls if name == "send_message"]
    assert send_calls[-1] == {
        "chat_id": -1001,
        "text": "⚠️ Предупреждение",
        "reply_to_message_id": 77,
    }
    assert len(client.report_calls) == 1
    warn_item = client.report_calls[0][0]
    assert warn_item["action_type"] == "warn"
    assert warn_item["verdict"]["verdict"] == "block"
    assert warn_item["attempt"]["type"] == "warn"
    assert warn_item["result"]["ok"] is True
    assert warn_item["result"]["error_type"] == ""

    bot.errors["send_message"] = _forbidden(
        DeleteMessage(chat_id=-1001, message_id=78),
        "Forbidden: not enough rights to send message",
    )
    await _dispatch_message(
        _message(text="ещё одно нарушение", message_id=78),
        bot=bot,
        client=client,
        checker=checker,
        executor=executor,
    )
    assert len(client.report_calls) == 2
    failed_item = client.report_calls[1][0]
    assert failed_item["action_type"] == "warn"
    assert failed_item["result"]["ok"] is False
    assert failed_item["result"]["error_type"] == "TelegramForbiddenError"
    assert failed_item["result"]["error_code"] == 403
    assert "not enough rights" in failed_item["result"]["detail"]


@pytest.mark.asyncio
async def test_warn_flood_retry_after_exhausted_returns_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class FloodBot(FakeBot):
        def __init__(self) -> None:
            super().__init__()
            self.send_attempts = 0

        async def send_message(self, **kwargs: Any) -> Any:
            self.send_attempts += 1
            self.calls.append(("send_message", kwargs))
            raise TelegramRetryAfter(
                method=DeleteMessage(chat_id=kwargs["chat_id"], message_id=1),
                message="Too Many Requests: retry after 0",
                retry_after=0,
            )

    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    bot = FloodBot()
    executor = TelegramExecutor(bot)
    failed = await executor.warn(-1001, 501, "⚠️ Предупреждение", {})
    assert isinstance(failed, dict)
    assert failed["ok"] is False
    assert failed["error_type"] == "TelegramRetryAfter"
    assert failed["error_code"] == 429
    assert bot.send_attempts == 3
    assert sleeps


@pytest.mark.asyncio
async def test_allow_event_does_not_report_actions() -> None:
    bot = FakeBot()
    client = FakeEngineClient(
        event_handler=lambda _event: _event_response(actions=[], verdict="allow")
    )
    await _dispatch_message(
        _message(text="Привет, как дела?", message_id=80),
        bot=bot,
        client=client,
        checker=CachedAdminChecker(bot),
        executor=TelegramExecutor(bot),
    )
    assert client.events
    assert client.report_calls == []
    assert [c for c in bot.calls if c[0] != "get_chat_administrators"] == []


@pytest.mark.asyncio
async def test_telegram_rights_errors_become_journal_failures_and_bot_continues() -> None:
    bot = FakeBot()
    bot.errors["delete_message"] = _bad_request(
        DeleteMessage(chat_id=-1001, message_id=77),
        "Bad Request: not enough rights to delete message",
    )
    bot.errors["restrict_chat_member"] = _forbidden(
        DeleteMessage(chat_id=-1001, message_id=77),
        "Forbidden: not enough rights to restrict members",
    )
    responses = [
        _event_response(
            actions=[
                {"type": "delete_message", "message_id": "77", "params": {}},
                {"type": "mute", "user_id": "501", "duration_minutes": 60, "params": {}},
                {"type": "reply", "text": "Нарушение", "params": {}},
            ],
            verdict="block",
            incident_id=301,
        ),
        _event_response(
            actions=[{"type": "delete_message", "message_id": "78", "params": {}}],
            verdict="block",
            incident_id=302,
        ),
    ]

    async def handler(_event: dict[str, Any]) -> dict[str, Any]:
        return responses.pop(0)

    client = FakeEngineClient(event_handler=handler)
    executor = TelegramExecutor(bot)
    checker = CachedAdminChecker(bot)
    await _dispatch_message(
        _message(text="плохое сообщение", message_id=77),
        bot=bot,
        client=client,
        checker=checker,
        executor=executor,
    )
    assert len(client.report_calls) == 1
    items = client.report_calls[0]
    assert [item["action_type"] for item in items] == ["delete_message", "mute", "reply"]

    delete_item = items[0]
    assert delete_item["result"]["ok"] is False
    assert delete_item["result"]["error_type"] == "TelegramBadRequest"
    assert delete_item["result"]["error_code"] == 400
    assert "not enough rights" in delete_item["result"]["detail"]

    mute_item = items[1]
    assert mute_item["result"]["ok"] is False
    assert mute_item["result"]["error_type"] == "TelegramForbiddenError"
    assert mute_item["result"]["error_code"] == 403
    assert "not enough rights" in mute_item["result"]["detail"]

    reply_item = items[2]
    assert reply_item["result"]["ok"] is True
    assert reply_item["result"]["error_type"] == ""
    assert reply_item["result"]["error_code"] is None

    bot.errors.clear()
    await _dispatch_message(
        _message(text="следующее сообщение", message_id=78),
        bot=bot,
        client=client,
        checker=checker,
        executor=executor,
    )
    assert len(client.events) == 2
    assert len(client.report_calls) == 2
    second_items = client.report_calls[1]
    assert len(second_items) == 1
    assert second_items[0]["action_type"] == "delete_message"
    assert second_items[0]["result"]["ok"] is True
    assert second_items[0]["incident_id"] == 302


@pytest.mark.asyncio
async def test_kick_command_success_journal_and_telegram_calls() -> None:
    bot = FakeBot()
    bot.admin_ids = {10}
    command_response = _command_response(
        text="Пользователь user кикнут.",
        actions=[{"type": "kick", "user_id": "501", "text": "причина"}],
    )
    client = FakeEngineClient(command_handler=lambda _cmd: command_response)
    executor = TelegramExecutor(bot)
    await _dispatch_message(
        _message(
            chat=_chat(-1020, title="Чат"),
            from_user=_user(10, username="admin", full_name="Админ"),
            text="/kick @user причина",
            message_id=801,
        ),
        bot=bot,
        client=client,
        checker=CachedAdminChecker(bot),
        executor=executor,
    )
    assert [name for name, _ in bot.calls] == [
        "get_chat_member",
        "get_chat_member",
        "ban_chat_member",
        "unban_chat_member",
        "send_message",
    ]
    assert [kw["user_id"] for _, kw in bot.calls[:2]] == [10, bot.id]
    assert bot.calls[2][1] == {"chat_id": -1020, "user_id": 501, "revoke_messages": False}
    assert bot.calls[3][1] == {"chat_id": -1020, "user_id": 501, "only_if_banned": True}
    assert len(client.report_calls) == 1
    items = client.report_calls[0]
    kick_item = next(item for item in items if item["action_type"] == "kick")
    assert kick_item["verdict"]["source"] == "command"
    assert kick_item["verdict"]["command"] == "kick"
    assert kick_item["verdict"]["ok"] is True
    assert kick_item["attempt"]["type"] == "kick"
    assert kick_item["attempt"]["attempted"] is True
    assert kick_item["attempt"]["payload"]["type"] == "kick"
    assert kick_item["attempt"]["payload"]["user_id"] == "501"
    assert kick_item["result"]["ok"] is True
    assert kick_item["incident_id"] is None
    reply_item = next(item for item in items if item["action_type"] == "reply")
    assert reply_item["verdict"]["source"] == "command"
    assert reply_item["verdict"]["command"] == "kick"
    assert reply_item["result"]["ok"] is True


@pytest.mark.asyncio
async def test_kick_command_telegram_failure_is_journaled_without_crash() -> None:
    bot = FakeBot()
    bot.admin_ids = {10}
    bot.errors["ban_chat_member"] = _forbidden(
        DeleteMessage(chat_id=-1021, message_id=1),
        "Forbidden: not enough rights to ban member",
    )
    command_response = _command_response(
        text="Пользователь user кикнут.",
        actions=[{"type": "kick", "user_id": "501", "text": "причина"}],
    )
    client = FakeEngineClient(command_handler=lambda _cmd: command_response)
    executor = TelegramExecutor(bot)
    await _dispatch_message(
        _message(
            chat=_chat(-1021, title="Чат"),
            from_user=_user(10, username="admin", full_name="Админ"),
            text="/kick @user причина",
            message_id=802,
        ),
        bot=bot,
        client=client,
        checker=CachedAdminChecker(bot),
        executor=executor,
    )
    assert [name for name, _ in bot.calls].count("ban_chat_member") == 1
    assert [name for name, _ in bot.calls].count("unban_chat_member") == 0
    assert len(client.report_calls) == 1
    items = client.report_calls[0]
    kick_item = next(item for item in items if item["action_type"] == "kick")
    assert kick_item["verdict"]["source"] == "command"
    assert kick_item["verdict"]["command"] == "kick"
    assert kick_item["result"]["ok"] is False
    assert kick_item["result"]["error_type"] == "TelegramForbiddenError"
    assert kick_item["result"]["error_code"] == 403
    assert "not enough rights" in kick_item["result"]["detail"]


@pytest.mark.asyncio
async def test_mute_command_success_and_failure_journal() -> None:
    bot = FakeBot()
    bot.admin_ids = {10}
    command_response = _command_response(
        text="Мут 120 мин. выдан user.",
        actions=[{"type": "mute", "user_id": "123456", "duration_minutes": 120, "params": {}}],
    )
    client = FakeEngineClient(command_handler=lambda _cmd: command_response)
    executor = TelegramExecutor(bot)
    checker = CachedAdminChecker(bot)
    await _dispatch_message(
        _message(
            chat=_chat(-1022, title="Чат"),
            from_user=_user(10, username="admin", full_name="Админ"),
            text="/mute 123456 2h причина",
            message_id=803,
        ),
        bot=bot,
        client=client,
        checker=checker,
        executor=executor,
    )
    restrict_calls = [kw for name, kw in bot.calls if name == "restrict_chat_member"]
    assert len(restrict_calls) == 1
    assert restrict_calls[0]["chat_id"] == -1022
    assert restrict_calls[0]["user_id"] == 123456
    assert client.commands[-1]["target"]["user_id"] == "123456"
    assert client.commands[-1]["meta"]["duration_minutes"] == 120
    items = client.report_calls[-1]
    mute_item = next(item for item in items if item["action_type"] == "mute")
    assert mute_item["verdict"]["source"] == "command"
    assert mute_item["verdict"]["command"] == "mute"
    assert mute_item["attempt"]["type"] == "mute"
    assert mute_item["result"]["ok"] is True

    bot.errors["restrict_chat_member"] = _bad_request(
        DeleteMessage(chat_id=-1022, message_id=803),
        "Bad Request: not enough rights to restrict chat member",
    )
    await _dispatch_message(
        _message(
            chat=_chat(-1022, title="Чат"),
            from_user=_user(10, username="admin", full_name="Админ"),
            text="/mute 123456 2h причина",
            message_id=804,
        ),
        bot=bot,
        client=client,
        checker=checker,
        executor=executor,
    )
    items = client.report_calls[-1]
    mute_item = next(item for item in items if item["action_type"] == "mute")
    assert mute_item["result"]["ok"] is False
    assert mute_item["result"]["error_type"] == "TelegramBadRequest"
    assert "not enough rights" in mute_item["result"]["detail"]


@pytest.mark.asyncio
async def test_telegram_retry_after_retries_and_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class RetryBot(FakeBot):
        def __init__(self) -> None:
            super().__init__()
            self.delete_attempts = 0

        async def delete_message(self, **kwargs: Any) -> Any:
            self.calls.append(("delete_message", kwargs))
            self.delete_attempts += 1
            if self.delete_attempts == 1:
                raise TelegramRetryAfter(
                    method=DeleteMessage(
                        chat_id=kwargs["chat_id"], message_id=kwargs["message_id"]
                    ),
                    message="Too Many Requests: retry after 1",
                    retry_after=1,
                )
            return SimpleNamespace(message_id=kwargs["message_id"])

    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    bot = RetryBot()
    executor = TelegramExecutor(bot)
    result = await executor.delete_message(-100, "5", {})
    assert result == {"ok": True}
    assert bot.delete_attempts == 2
    assert any(delay >= 1.0 for delay in sleeps)


@pytest.mark.asyncio
async def test_engine_client_report_action_results_via_mock_transport() -> None:
    requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(
            {
                "method": request.method,
                "path": request.url.path,
                "token": request.headers.get("X-Internal-Token"),
                "body": json.loads(request.content.decode("utf-8")),
            }
        )
        return httpx.Response(
            200,
            json={"ok": True, "recorded": 1, "ids": [55]},
            request=request,
        )

    client = EngineClient(
        "http://engine.test",
        "secret-token",
        transport=httpx.MockTransport(handler),
    )
    items = [
        {
            "platform": "telegram",
            "external_chat_id": "-1001",
            "incident_id": 123,
            "message_id": "77",
            "action_type": "delete_message",
            "verdict": {"source": "event", "verdict": "block", "incident_id": 123},
            "attempt": {"type": "delete_message", "payload": {}, "attempted": True},
            "result": {"ok": True, "detail": ""},
        }
    ]
    try:
        result = await client.report_action_results(items)
    finally:
        await client.close()
    assert result == {"ok": True, "recorded": 1, "ids": [55]}
    assert len(requests) == 1
    assert requests[0]["method"] == "POST"
    assert requests[0]["path"] == "/internal/action-results"
    assert requests[0]["token"] == "secret-token"
    assert requests[0]["body"] == {"items": items}
