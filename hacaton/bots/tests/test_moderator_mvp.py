"""MVP-тесты бота-модератора Этапа 4: команды, /link, события, журнал действий."""

from __future__ import annotations

import asyncio
import copy
import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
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
        user_id = int(kwargs.get("user_id"))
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


class FakeEngineClient:
    def __init__(
        self,
        *,
        event_handler: Any = None,
        command_handler: Any = None,
        valid_codes: list[str] | None = None,
        org_id: int = 42,
    ) -> None:
        self.events: list[dict[str, Any]] = []
        self.event_responses: list[dict[str, Any]] = []
        self.commands: list[dict[str, Any]] = []
        self.link_calls: list[dict[str, Any]] = []
        self.report_calls: list[list[dict[str, Any]]] = []
        self.event_handler = event_handler
        self.command_handler = command_handler
        self.valid_codes = set(valid_codes or [])
        self.used_codes: list[str] = []
        self.org_id = org_id

    async def send_event(self, event: dict[str, Any]) -> dict[str, Any]:
        self.events.append(copy.deepcopy(event))
        if callable(self.event_handler):
            result = self.event_handler(event)
            if asyncio.iscoroutine(result):
                result = await result
            self.event_responses.append(copy.deepcopy(result))
            return result
        response = _event_response()
        self.event_responses.append(copy.deepcopy(response))
        return response

    async def send_command(self, command: dict[str, Any]) -> dict[str, Any]:
        self.commands.append(copy.deepcopy(command))
        if callable(self.command_handler):
            result = self.command_handler(command)
            if asyncio.iscoroutine(result):
                result = await result
            return result
        return _command_response()

    async def report_action_results(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        self.report_calls.append(copy.deepcopy(items))
        return {"ok": True, "recorded": len(items), "ids": list(range(1, len(items) + 1))}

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


class DedupEngineClient(FakeEngineClient):
    """Дедупликация событий по (chat, message_id, text)."""

    def __init__(self) -> None:
        super().__init__()
        self.seen: dict[tuple[str, str, str], int | None] = {}
        self.incident_counter = 0

    async def send_event(self, event: dict[str, Any]) -> dict[str, Any]:
        self.events.append(copy.deepcopy(event))
        chat = str((event.get("chat") or {}).get("external_id") or "")
        message = event.get("message") or {}
        message_id = str(message.get("id") or "")
        text = str(message.get("text") or "").strip()
        key = (chat, message_id, text)
        if key in self.seen:
            response = _event_response(
                actions=[],
                verdict="block",
                incident_id=self.seen[key],
                layer="L0",
                trace={"L0": {"duplicate": True}},
            )
            self.event_responses.append(copy.deepcopy(response))
            return response
        bad = "фишинг" in text.lower()
        if not bad:
            self.seen[key] = None
            response = _event_response(actions=[], verdict="allow")
            self.event_responses.append(copy.deepcopy(response))
            return response
        self.incident_counter += 1
        incident_id = self.incident_counter
        self.seen[key] = incident_id
        user = event.get("user") or {}
        actions = [
            {"type": "delete_message", "message_id": message_id, "params": {}},
            {"type": "warn", "user_id": str(user.get("id") or ""), "text": "фишинг"},
            {
                "type": "reply",
                "text": "Сообщение удалено: фишинг",
                "params": {"reply_to_message_id": message_id},
            },
        ]
        response = _event_response(
            actions=actions,
            verdict="block",
            incident_id=incident_id,
            score=95,
            category="PHISHING",
            categories=["PHISHING"],
            layer="L1",
            explanation="фишинг-ссылка",
        )
        self.event_responses.append(copy.deepcopy(response))
        return response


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
        bot,
        client,
        _settings(),
        executor or TelegramExecutor(bot),
        checker or CachedAdminChecker(bot),
    )


async def _dispatch_edit(
    message: Any,
    *,
    bot: FakeBot,
    client: FakeEngineClient,
    checker: CachedAdminChecker | None = None,
    executor: TelegramExecutor | None = None,
) -> None:
    await moderator.on_edited_message(
        message,
        bot,
        client,
        executor or TelegramExecutor(bot),
        checker or CachedAdminChecker(bot),
    )


def test_moderator_commands_are_exactly_ten() -> None:
    assert moderator.MODERATOR_COMMANDS == (
        "link",
        "check",
        "mode",
        "threshold",
        "warn",
        "mute",
        "ban",
        "kick",
        "stats",
        "rules",
    )
    assert len(moderator.MODERATOR_COMMANDS) == 10


@pytest.mark.asyncio
async def test_setup_commands_sets_exact_ten_in_order() -> None:
    bot = FakeBot()
    await moderator.setup_commands(bot)  # type: ignore[arg-type]
    calls = [c for c in bot.calls if c[0] == "set_my_commands"]
    assert len(calls) == 1
    commands = calls[0][1]["commands"]
    assert [cmd.command for cmd in commands] == [
        "link",
        "check",
        "mode",
        "threshold",
        "warn",
        "mute",
        "ban",
        "kick",
        "stats",
        "rules",
    ]
    assert len(commands) == 10
    assert all(cmd.description for cmd in commands)


def test_parse_moderator_command_ten_commands_and_rejections() -> None:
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

    for raw in ("/help", "/pban @user", "/kickall", "/diag", "/start CODE12", "help"):
        assert moderator.parse_moderator_command(raw) is None, raw


@pytest.mark.asyncio
async def test_all_commands_except_link_go_to_engine_commands() -> None:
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
        await moderator.on_message(
            message,
            bot,
            client,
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

    for raw in ("/help", "/pban 501 флуд", "/kickall", "/diag"):
        await moderator.on_message(
            _message(text=raw, message_id=200),
            bot,
            client,
            _settings(),
            executor,
            checker,  # type: ignore[arg-type]
        )
    assert len(client.commands) == 9
    assert len(client.events) == 0
    assert [c[0] for c in bot.calls if c[0] == "delete_message"] == []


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
        bot,
        client,
        _settings(),
        executor,
        CachedAdminChecker(bot),  # type: ignore[arg-type]
    )
    assert client.link_calls == []
    assert client.used_codes == []
    replies = [kw for name, kw in bot.calls if name == "send_message"]
    assert len(replies) == 1
    assert "Недостаточно прав" in replies[0]["text"]
    assert replies[0]["reply_to_message_id"] == 301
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
        bot,
        client,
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
        bot,
        client,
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
async def test_link_anonymous_admin_allowed() -> None:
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
        bot,
        client,
        _settings(),
        executor,
        CachedAdminChecker(bot),  # type: ignore[arg-type]
    )
    assert len(client.link_calls) == 1
    assert client.link_calls[0]["code"] == "ANON1"
    assert client.link_calls[0]["external_chat_id"] == "-1005"
    assert client.link_calls[0]["actor_telegram_id"] == 1087968824
    assert client.used_codes == ["ANON1"]
    replies = [kw for name, kw in bot.calls if name == "send_message"]
    assert replies and "Чат подключён" in replies[-1]["text"]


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
        bot,
        client,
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
    assert len(client.events) == 1
    join = client.events[0]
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
    assert client.events[-1]["type"] == "join"
    assert client.events[-1]["user"]["id"] == "12"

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

    assert moderator.router.callback_query.handlers == []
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
async def test_left_chat_member_is_not_sent_as_event() -> None:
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
    assert client.events == []


@pytest.mark.asyncio
async def test_edit_dedup_actions_and_journal_once_per_revision() -> None:
    bot = FakeBot()
    client = DedupEngineClient()
    executor = TelegramExecutor(bot)
    checker = CachedAdminChecker(bot)
    chat = _chat(-1010, title="Чат дедупликации")
    author = _user(20, username="writer", full_name="Автор")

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
    assert client.events[-1]["type"] == "edit"
    assert client.incident_counter == 0
    assert [name for name, _ in bot.calls if name == "delete_message"] == []
    assert client.report_calls == []

    violation = _message(
        chat=chat,
        from_user=author,
        text="Это фишинг, срочно переходите по ссылке",
        message_id=900,
    )
    await _dispatch_edit(
        violation,
        bot=bot,
        client=client,
        checker=checker,
        executor=executor,
    )
    assert client.incident_counter == 1
    deletes = [kw for name, kw in bot.calls if name == "delete_message"]
    assert len(deletes) == 1
    assert deletes[0] == {"chat_id": -1010, "message_id": 900}
    assert len(client.report_calls) == 1
    assert len(client.report_calls[0]) == 3
    assert {item["incident_id"] for item in client.report_calls[0]} == {1}

    await _dispatch_edit(
        violation,
        bot=bot,
        client=client,
        checker=checker,
        executor=executor,
    )
    assert client.event_responses[-1]["trace"]["L0"]["duplicate"] is True
    assert client.event_responses[-1]["actions"] == []
    assert client.incident_counter == 1
    assert len([name for name, _ in bot.calls if name == "delete_message"]) == 1
    assert len(client.report_calls) == 1

    await _dispatch_edit(
        _message(
            chat=chat,
            from_user=author,
            text="Ещё один фишинг в новой редакции",
            message_id=900,
        ),
        bot=bot,
        client=client,
        checker=checker,
        executor=executor,
    )
    assert client.incident_counter == 2
    assert len([name for name, _ in bot.calls if name == "delete_message"]) == 2
    assert len(client.report_calls) == 2
    assert {item["incident_id"] for item in client.report_calls[1]} == {2}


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
    assert [name for name, _ in action_calls] == ["delete_message", "send_message"]
    assert action_calls[0][1] == {"chat_id": -1001, "message_id": 77}
    assert action_calls[1][1]["chat_id"] == -1001
    assert action_calls[1][1]["reply_to_message_id"] == 77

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
        "get_chat_administrators",
        "get_chat_member",
        "ban_chat_member",
        "unban_chat_member",
        "send_message",
    ]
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
