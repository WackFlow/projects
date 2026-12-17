"""Тесты Этапа 6: полный каталог команд, события, callback'и, /diag и очередь действий."""

from __future__ import annotations

import copy
import json
from collections.abc import Awaitable, Callable
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest
from aiogram import Bot

from bots.common.engine_client import EngineClient, EngineError, process_action_queue
from bots.common.telegram import (
    CachedAdminChecker,
    TelegramExecutor,
    diagnose_bot_rights,
    join_events_from_message,
    message_to_event,
)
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
    is_premium: bool = False,
) -> Any:
    return SimpleNamespace(
        id=user_id,
        username=username,
        first_name=full_name.split()[0] if full_name else None,
        last_name=None,
        full_name=full_name,
        is_bot=is_bot,
        is_premium=is_premium,
    )


def _settings(bot_username: str = "mybot") -> Any:
    return SimpleNamespace(
        telegram_moderator_bot_username=bot_username,
        brand_name="ChatShield",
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
    entities: list[Any] | None = None,
    sticker: Any | None = None,
    is_automatic_forward: bool = False,
    forward_origin: Any | None = None,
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
        left_chat_member=None,
        entities=entities or [],
        caption_entities=[],
        sticker=sticker,
        is_automatic_forward=is_automatic_forward,
        forward_origin=forward_origin,
        forward_from_chat=None,
        forward_from=None,
        forward_sender_name=None,
    )


def _reply_message(message_id: int = 50, user_id: int = 501) -> Any:
    return SimpleNamespace(
        message_id=message_id,
        from_user=_user(user_id, username="victim", full_name="Жертва"),
    )


def _event_response(
    *,
    actions: list[dict[str, Any]] | None = None,
    verdict: str = "allow",
    incident_id: int | None = None,
) -> dict[str, Any]:
    return {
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


def _command_response(
    *,
    ok: bool = True,
    text: str | None = "Готово.",
    actions: list[dict[str, Any]] | None = None,
    silent: bool = False,
    error: str | None = None,
    incident_id: int | None = None,
    requires_confirmation: bool = False,
    confirmation_token: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ok": ok,
        "text": text,
        "actions": actions or [],
        "silent": silent,
        "error": error,
        "incident_id": incident_id,
    }
    if requires_confirmation:
        payload["requires_confirmation"] = True
        payload["confirmation_token"] = confirmation_token
    return payload


class FakeBot:
    def __init__(self) -> None:
        self.id = MODERATOR_BOT_ID
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.admin_ids: set[int] = set()
        self.errors: dict[str, Exception] = {}
        self.bot_member = SimpleNamespace(
            status="administrator",
            can_delete_messages=True,
            can_restrict_members=True,
            can_pin_messages=True,
            can_invite_users=True,
            can_manage_chat=True,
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

    async def answer_callback_query(self, **kwargs: Any) -> Any:
        return await self._record("answer_callback_query", **kwargs)

    async def approve_chat_join_request(self, **kwargs: Any) -> Any:
        return await self._record("approve_chat_join_request", **kwargs)

    async def decline_chat_join_request(self, **kwargs: Any) -> Any:
        return await self._record("decline_chat_join_request", **kwargs)

    async def set_my_commands(self, commands: list[Any]) -> bool:
        self.calls.append(("set_my_commands", {"commands": list(commands)}))
        return True

    async def get_chat_administrators(self, **kwargs: Any) -> list[Any]:
        self.calls.append(("get_chat_administrators", kwargs))
        return [SimpleNamespace(user=SimpleNamespace(id=uid)) for uid in self.admin_ids]

    async def get_chat_member(self, **kwargs: Any) -> Any:
        self.calls.append(("get_chat_member", kwargs))
        error = self.errors.get("get_chat_member")
        if error is not None:
            raise error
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


type Handler = Callable[[dict[str, Any]], dict[str, Any] | Awaitable[dict[str, Any]]]


class FakeEngine:
    def __init__(
        self,
        *,
        event_handler: Handler | None = None,
        command_handler: Handler | None = None,
        queue_items: list[dict[str, Any]] | None = None,
    ) -> None:
        self.events: list[dict[str, Any]] = []
        self.commands: list[dict[str, Any]] = []
        self.report_calls: list[list[dict[str, Any]]] = []
        self.event_handler = event_handler
        self.command_handler = command_handler
        self.event_error: Exception | None = None
        self.queue_items = list(queue_items or [])
        self.completed: list[dict[str, Any]] = []
        self.fail_complete_ids: set[int] = set()
        self.queue_limits: list[int] = []

    async def send_event(self, event: dict[str, Any]) -> dict[str, Any]:
        self.events.append(copy.deepcopy(event))
        if self.event_error is not None:
            raise self.event_error
        if self.event_handler is not None:
            result = self.event_handler(event)
            if not isinstance(result, dict):
                result = await result
            return result
        return _event_response()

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
        return {"ok": True}

    async def get_action_queue(self, limit: int = 20) -> list[dict[str, Any]]:
        self.queue_limits.append(limit)
        return copy.deepcopy(self.queue_items)

    async def complete_action_queue_item(
        self,
        execution_id: int,
        *,
        ok: bool,
        detail: str = "",
        error_type: str = "",
        error_code: int | None = None,
        idempotency_key: str | None = None,
        claim_generation: int | None = None,
    ) -> dict[str, Any]:
        if execution_id in self.fail_complete_ids:
            raise EngineError("queue complete failed", 500)
        self.completed.append(
            {
                "id": execution_id,
                "ok": ok,
                "detail": detail,
                "error_type": error_type,
                "error_code": error_code,
            }
        )
        return {"ok": True}


async def _dispatch_message(
    message: Any,
    *,
    bot: FakeBot,
    client: FakeEngine,
    executor: TelegramExecutor | None = None,
) -> None:
    await moderator.on_message(
        message,
        cast(Bot, bot),
        cast(EngineClient, client),
        _settings(),
        executor or TelegramExecutor(bot),
        CachedAdminChecker(bot),  # type: ignore[arg-type]
    )


def _buttons(markup: Any) -> list[Any]:
    if markup is None:
        return []
    if isinstance(markup, dict):
        rows = markup.get("inline_keyboard") or []
    else:
        rows = getattr(markup, "inline_keyboard", []) or []
    result: list[Any] = []
    for row in rows:
        if isinstance(row, list):
            for button in row:
                if isinstance(button, dict) or hasattr(button, "callback_data"):
                    result.append(button)
            continue
        if isinstance(row, dict) or hasattr(row, "callback_data"):
            result.append(row)
    return result


def _button_field(button: Any, field: str) -> Any:
    if isinstance(button, dict):
        return button.get(field)
    return getattr(button, field, None)


class _Callback:
    def __init__(
        self,
        data: str,
        *,
        chat: Any | None = None,
        message_id: int = 777,
        user: Any | None = None,
        callback_id: str = "cb1",
        include_message: bool = True,
    ) -> None:
        self.id = callback_id
        self.data = data
        self.from_user = user or _user(10, username="admin", full_name="Админ")
        message = (
            SimpleNamespace(chat=chat if chat is not None else _chat(), message_id=message_id)
            if include_message
            else None
        )
        self.message = message
        self.answers: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    async def answer(self, *args: Any, **kwargs: Any) -> bool:
        self.answers.append((args, kwargs))
        return True


REQUIRED_COMMANDS = (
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
)


def test_stage6_parser_catalog_prefixes_case_and_aliases() -> None:
    for prefix in ("/", "!", "."):
        for command in REQUIRED_COMMANDS:
            parsed = moderator.parse_moderator_command(f"{prefix}{command}")
            assert parsed is not None, f"{prefix}{command}"
            assert parsed.command == command
    warn = moderator.parse_moderator_command("/WARN @user спам")
    assert warn is not None and warn.command == "warn"
    mute = moderator.parse_moderator_command("!MUTE @user 10m спам")
    assert mute is not None and mute.command == "mute"
    sban = moderator.parse_moderator_command(".SBAN @user 7d")
    assert sban is not None and sban.command == "sban"

    aliases = {
        "!мут": "mute",
        "!бан": "ban",
        "!размут": "unmute",
        "!разбан": "unban",
        "!варн": "warn",
        "!анварн": "unwarn",
        "!кик": "kick",
        "!проверка": "check",
        "!тишина": "ro",
        "!рейд": "raid",
        "!диаг": "diag",
        "!жалоба": "report",
        "!стата": "stats",
        "!whitelist @user": "wl",
        "!белыйсписок @user": "wl",
    }
    for raw, expected in aliases.items():
        parsed = moderator.parse_moderator_command(raw)
        assert parsed is not None, raw
        assert parsed.command == expected, raw

    assert moderator.parse_moderator_command("/unknown") is None


def test_stage6_parser_d_s_durations_targets_and_wipe_args() -> None:
    parsed = moderator.parse_moderator_command("/smute @user 10m спам")
    assert parsed is not None
    assert parsed.command == "smute"
    assert parsed.target_username == "user"
    assert parsed.duration_minutes == 10
    assert parsed.reason == "спам"

    parsed = moderator.parse_moderator_command("/dban 123456 2h фишинг")
    assert parsed is not None
    assert parsed.target_user_id == "123456"
    assert parsed.duration_minutes == 120
    assert parsed.reason == "фишинг"

    parsed = moderator.parse_moderator_command("/skick 501 7d причина")
    assert parsed is not None
    assert parsed.target_user_id == "501"
    assert parsed.duration_minutes == 10080
    assert parsed.reason == "причина"

    parsed = moderator.parse_moderator_command(
        "/dkick",
        reply_user_id="501",
        reply_message_id="50",
    )
    assert parsed is not None
    assert parsed.target_user_id == "501"
    assert parsed.message_id == "50"

    parsed = moderator.parse_moderator_command("/wipe @user 50")
    assert parsed is not None
    assert parsed.command == "wipe"
    assert parsed.target_username == "user"
    assert parsed.args == ["50"]
    assert parsed.reason is None

    parsed = moderator.parse_moderator_command("/dban 10m спам", reply_user_id="501")
    assert parsed is not None
    assert parsed.target_user_id == "501"
    assert parsed.duration_minutes == 10
    assert parsed.reason == "спам"


@pytest.mark.asyncio
async def test_stage6_commands_go_to_engine_with_targets_args_meta() -> None:
    bot = FakeBot()
    bot.admin_ids = {10}
    client = FakeEngine(
        command_handler=lambda _cmd: _command_response(text=None, silent=True, actions=[])
    )
    cases = [
        (
            _message(text="/smute 123456 10m флуд", message_id=101),
            "smute",
            {"user_id": "123456", "username": None, "message_id": None},
            "флуд",
            [],
            {"text": "", "reply_message_id": None, "duration_minutes": 10},
        ),
        (
            _message(text="/dban @user 2h спам", message_id=102),
            "dban",
            {"user_id": None, "username": "user", "message_id": None},
            "спам",
            ["спам"],
            {"text": "", "reply_message_id": None, "duration_minutes": 120},
        ),
        (
            _message(
                text="!sban 7d фишинг",
                message_id=103,
                reply_to_message=_reply_message(50, 501),
            ),
            "sban",
            {"user_id": "501", "username": None, "message_id": "50"},
            "фишинг",
            ["фишинг"],
            {"text": "", "reply_message_id": "50", "duration_minutes": 10080},
        ),
        (
            _message(text="/wipe @user 50", message_id=104),
            "wipe",
            {"user_id": None, "username": "user", "message_id": None},
            None,
            ["50"],
            {"text": "", "reply_message_id": None},
        ),
    ]
    for message, command_name, target, reason, args, meta in cases:
        await _dispatch_message(message, bot=bot, client=client)
        request = client.commands[-1]
        assert request["command"] == command_name
        assert request["platform"] == "telegram"
        assert request["chat"]["external_id"] == "-1001"
        assert request["actor"]["id"] == "10"
        assert request["actor"]["is_admin"] is True
        assert request["target"] == target
        assert request["reason"] == reason
        assert request["args"] == args
        assert request["meta"] == meta
    assert len(client.commands) == len(cases)


@pytest.mark.asyncio
async def test_stage6_wipe_confirmation_and_callback_execution() -> None:
    bot = FakeBot()
    bot.admin_ids = {10}
    token = "tok_123"
    client = FakeEngine(
        command_handler=lambda _cmd: _command_response(
            text="Подтвердите удаление 50 сообщений",
            actions=[],
            silent=False,
            requires_confirmation=True,
            confirmation_token=token,
        )
    )
    await _dispatch_message(
        _message(
            chat=_chat(-1010),
            from_user=_user(10, username="admin", full_name="Админ"),
            text="/wipe @user 50",
            message_id=901,
        ),
        bot=bot,
        client=client,
    )
    assert [name for name, _ in bot.calls].count("delete_message") == 0
    assert client.report_calls == []
    replies = [kw for name, kw in bot.calls if name == "send_message"]
    assert len(replies) == 1
    assert replies[0]["reply_to_message_id"] == 901
    assert "Подтвердите" in replies[0]["text"]
    buttons = _buttons(replies[0]["reply_markup"])
    assert [_button_field(button, "callback_data") for button in buttons] == [
        f"confirm:wipe:{token}:yes",
        f"confirm:wipe:{token}:no",
    ]
    assert "Подтвердить" in (_button_field(buttons[0], "text") or "")

    client.event_handler = lambda _event: _event_response(
        actions=[
            {"type": "answer_callback", "text": "Подтверждено", "params": {}},
            {"type": "delete_range", "params": {"message_ids": ["71", "72", "73"]}},
            {
                "type": "reply",
                "text": "Удалено 3 сообщения",
                "params": {"reply_to_message_id": "901"},
            },
        ],
        incident_id=55,
    )
    callback = _Callback(
        f"confirm:wipe:{token}:yes",
        chat=_chat(-1010),
        message_id=901,
        user=_user(10, username="admin", full_name="Админ"),
        callback_id="cb-confirm",
    )
    await moderator.on_callback_query(
        callback,
        client,  # type: ignore[arg-type]
        TelegramExecutor(bot),
        CachedAdminChecker(bot),  # type: ignore[arg-type]
    )
    event = client.events[-1]
    assert event["type"] == "callback"
    assert event["callback"] == {"id": "cb-confirm", "data": f"confirm:wipe:{token}:yes"}
    assert event["user"]["id"] == "10"
    delete_calls = [kw for name, kw in bot.calls if name == "delete_message"]
    assert [kw["message_id"] for kw in delete_calls] == [71, 72, 73]
    answer_calls = [kw for name, kw in bot.calls if name == "answer_callback_query"]
    assert answer_calls[-1]["callback_query_id"] == "cb-confirm"
    assert answer_calls[-1]["text"] == "Подтверждено"
    assert [item["action_type"] for item in client.report_calls[-1]] == [
        "answer_callback",
        "delete_range",
        "reply",
    ]
    assert client.report_calls[-1][0]["incident_id"] == 55

    before_events = len(client.events)
    await moderator.on_callback_query(
        callback,
        client,  # type: ignore[arg-type]
        TelegramExecutor(bot),
        CachedAdminChecker(bot),  # type: ignore[arg-type]
    )
    assert len(client.events) == before_events + 1

    client.event_error = EngineError("движок недоступен", 500)
    fail_callback = _Callback(
        f"confirm:wipe:{token}:no",
        chat=_chat(-1010),
        callback_id="cb-fail",
    )
    await moderator.on_callback_query(
        fail_callback,
        client,  # type: ignore[arg-type]
        TelegramExecutor(bot),
        CachedAdminChecker(bot),  # type: ignore[arg-type]
    )
    assert fail_callback.answers
    assert fail_callback.answers[-1][0] == ("Ошибка",)
    assert fail_callback.answers[-1][1].get("show_alert") is False


@pytest.mark.asyncio
async def test_stage6_diag_reports_rights_and_missing_permissions() -> None:
    bot = FakeBot()
    bot.admin_ids = {10}
    bot.bot_member = SimpleNamespace(
        status="administrator",
        can_delete_messages=True,
        can_restrict_members=False,
        can_pin_messages=True,
        can_invite_users=False,
        can_manage_chat=True,
    )
    client = FakeEngine(
        command_handler=lambda _cmd: _command_response(
            text=None, silent=True, actions=[{"type": "bot_diag", "params": {}}]
        )
    )
    await _dispatch_message(
        _message(
            from_user=_user(10, username="admin", full_name="Админ"),
            text="/diag",
            message_id=301,
        ),
        bot=bot,
        client=client,
    )
    checks = [kw for name, kw in bot.calls if name == "get_chat_member"]
    assert any(kw["user_id"] == MODERATOR_BOT_ID for kw in checks)
    replies = [kw for name, kw in bot.calls if name == "send_message"]
    assert replies
    report = replies[-1]["text"]
    assert "Проверка прав бота" in report
    assert "can_delete_messages" in report
    assert "can_invite_users" in report
    assert "Не хватает прав" in report
    assert "can_restrict_members" in report.split("Не хватает прав", 1)[1]
    assert "can_invite_users" in report.split("Не хватает прав", 1)[1]
    bot_diag_items = [
        item for items in client.report_calls for item in items if item["action_type"] == "bot_diag"
    ]
    assert bot_diag_items and bot_diag_items[-1]["result"]["ok"] is True


@pytest.mark.asyncio
async def test_stage6_diag_creator_and_engine_denied_and_api_error() -> None:
    bot = FakeBot()
    bot.admin_ids = {10}
    bot.bot_member = SimpleNamespace(status="creator")
    client = FakeEngine(
        command_handler=lambda _cmd: _command_response(
            text=None, silent=True, actions=[{"type": "bot_diag", "params": {}}]
        )
    )
    await _dispatch_message(
        _message(from_user=_user(10, username="admin"), text="/diag", message_id=302),
        bot=bot,
        client=client,
    )
    report = [kw for name, kw in bot.calls if name == "send_message"][-1]["text"]
    assert "создатель" in report
    assert "Не хватает прав: нет" in report
    assert "Всё готово к модерации" in report

    denied_bot = FakeBot()
    denied_client = FakeEngine(
        command_handler=lambda _cmd: _command_response(
            ok=False,
            text="Недостаточно прав для диагностики.",
            actions=[],
        )
    )
    await _dispatch_message(
        _message(from_user=_user(10, username="guest"), text="/diag", message_id=303),
        bot=denied_bot,
        client=denied_client,
    )
    assert not any(
        kw.get("user_id") == MODERATOR_BOT_ID
        for name, kw in denied_bot.calls
        if name == "get_chat_member"
    )
    denied_replies = [kw for name, kw in denied_bot.calls if name == "send_message"]
    assert denied_replies and "Недостаточно прав" in denied_replies[-1]["text"]

    error_bot = FakeBot()
    error_bot.admin_ids = {10}
    error_bot.errors["get_chat_member"] = RuntimeError("telegram down")
    error_text = await diagnose_bot_rights(error_bot, -1001)
    assert error_text.startswith("Не удалось проверить права бота:")
    error_client = FakeEngine(
        command_handler=lambda _cmd: _command_response(
            text=None, silent=True, actions=[{"type": "bot_diag", "params": {}}]
        )
    )
    await _dispatch_message(
        _message(from_user=_user(10, username="admin"), text="/diag", message_id=304),
        bot=error_bot,
        client=error_client,
    )
    error_replies = [kw for name, kw in error_bot.calls if name == "send_message"]
    assert error_replies and "Не удалось проверить права бота" in error_replies[-1]["text"]


def test_stage6_message_to_event_new_fields_and_join_events() -> None:
    entity = SimpleNamespace(type="text_link", url="https://example.com/x", offset=0, length=4)
    message = _message(
        chat=_chat(-1001),
        from_user=_user(20, is_premium=True),
        text="ссылка t.me/chan",
        message_id=401,
        entities=[entity],
        sticker=SimpleNamespace(set_name="pack_name"),
        is_automatic_forward=True,
        forward_origin=SimpleNamespace(sender_user=SimpleNamespace(username="origin")),
    )
    event = message_to_event(message)
    assert event is not None
    info = event["message"]
    assert event["user"]["is_premium"] is True
    assert info["is_channel_post"] is True
    assert info["is_automatic_forward"] is True
    assert info["sticker_pack"] == "pack_name"
    assert info["has_link"] is True
    assert info["urls"] == ["https://example.com/x"]
    assert info["is_forwarded"] is True
    assert info["forwarded_from"] == "origin"

    plain = _message(text="обычный текст", message_id=402)
    plain_event = message_to_event(plain)
    assert plain_event is not None
    assert plain_event["message"]["has_link"] is False
    assert plain_event["message"]["is_channel_post"] is False
    assert plain_event["message"]["sticker_pack"] is None
    assert plain_event["user"]["is_premium"] is False

    channel_message = SimpleNamespace(
        chat=_chat(-1002),
        from_user=None,
        sender_chat=SimpleNamespace(id=-1002, type="channel", title="Канал", username=None),
        text="пост www.example.com",
        caption=None,
        message_id=403,
        entities=[],
        caption_entities=[],
        sticker=None,
        is_automatic_forward=False,
        forward_origin=None,
        forward_from_chat=None,
        forward_from=None,
        forward_sender_name=None,
    )
    channel_event = message_to_event(channel_message)
    assert channel_event is not None
    assert channel_event["message"]["is_channel_post"] is True
    assert channel_event["message"]["has_link"] is True
    assert channel_event["user"]["id"] == "-1002"

    join_message = SimpleNamespace(
        chat=_chat(-1001),
        new_chat_members=[
            _user(11, username="joined", is_premium=True),
            _user(999, username="bot", is_bot=True),
        ],
    )
    joins = join_events_from_message(join_message)
    assert len(joins) == 1
    assert joins[0]["type"] == "join"
    assert joins[0]["invite_link"] is None
    assert joins[0]["via_chat_folder_invite_link"] is False
    assert joins[0]["user"]["is_premium"] is True


@pytest.mark.asyncio
async def test_stage6_chat_member_and_join_request_events() -> None:
    bot = FakeBot()
    client = FakeEngine()
    executor = TelegramExecutor(bot)
    checker = CachedAdminChecker(bot)

    joined = SimpleNamespace(
        chat=_chat(-1001),
        old_chat_member=SimpleNamespace(status="left"),
        new_chat_member=SimpleNamespace(status="member", user=_user(11, is_premium=True)),
        invite_link=SimpleNamespace(invite_link="https://t.me/+invite"),
        via_chat_folder_invite_link=True,
    )
    await moderator.on_chat_member(joined, client, executor, checker)  # type: ignore[arg-type]
    event = client.events[-1]
    assert event["type"] == "chat_member"
    assert event["chat"]["external_id"] == "-1001"
    assert event["user"]["id"] == "11"
    assert event["user"]["is_premium"] is True
    assert event["member_status"] == "member"
    for previous, current in [
        ("administrator", SimpleNamespace(status="member", user=_user(12))),
        ("left", SimpleNamespace(status="restricted", is_member=False, user=_user(12))),
    ]:
        transition = SimpleNamespace(
            chat=_chat(-1001),
            old_chat_member=SimpleNamespace(status=previous),
            new_chat_member=current,
        )
        await moderator.on_chat_member(transition, client, executor, checker)  # type: ignore[arg-type]
        assert client.events[-1] is event
    assert event["invite_link"] == "https://t.me/+invite"
    assert event["via_chat_folder_invite_link"] is True

    restricted = SimpleNamespace(
        chat=_chat(-1001),
        old_chat_member=None,
        new_chat_member=SimpleNamespace(
            status="restricted",
            user=_user(12, is_premium=False),
            invite_link="https://t.me/+member-link",
        ),
        invite_link=None,
        via_chat_folder_invite_link=False,
    )
    await moderator.on_chat_member(restricted, client, executor, checker)  # type: ignore[arg-type]
    event = client.events[-1]
    assert event["member_status"] == "restricted"
    assert event["invite_link"] == "https://t.me/+member-link"
    assert event["via_chat_folder_invite_link"] is False

    count_before = len(client.events)
    for old_status, new_status in (
        ("member", "left"),
        ("member", "kicked"),
        ("member", "restricted"),
    ):
        update = SimpleNamespace(
            chat=_chat(-1001),
            old_chat_member=SimpleNamespace(status=old_status),
            new_chat_member=SimpleNamespace(status=new_status, user=_user(13)),
            invite_link=None,
            via_chat_folder_invite_link=False,
        )
        await moderator.on_chat_member(update, client, executor, checker)  # type: ignore[arg-type]
    assert len(client.events) == count_before

    request = SimpleNamespace(
        chat=_chat(-1001),
        from_user=_user(21, username="requester", is_premium=True),
        invite_link=SimpleNamespace(invite_link="https://t.me/+request"),
        via_chat_folder_invite_link=True,
    )
    await moderator.on_chat_join_request(request, client, executor)  # type: ignore[arg-type]
    event = client.events[-1]
    assert event["type"] == "chat_join_request"
    assert event["chat"]["external_id"] == "-1001"
    assert event["user"]["id"] == "21"
    assert event["user"]["is_premium"] is True
    assert event["invite_link"] == "https://t.me/+request"
    assert event["via_chat_folder_invite_link"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "text",
    [
        "/staff",
        "/rank 42 helper",
        "/rank 123456789 moderator",
        "/rank 42 senior",
        "/rank 42 remove",
        "/dryrun status",
        "/dryrun on",
        "/dryrun off",
        "/del",
        "/diag",
    ],
)
async def test_delegated_commands_reach_engine_without_native_privileges(text: str) -> None:
    bot = FakeBot()
    bot.admin_ids.add(10)  # stale cache must not authorize the command
    bot.member_overrides[10] = SimpleNamespace(status="member")
    client = FakeEngine(
        command_handler=lambda _: {
            "ok": False,
            "text": "Нет прав",
            "actions": [{"type": "ban", "user_id": "501"}],
            "requires_confirmation": True,
        }
    )
    message = _message(text=text, from_user=_user(10), reply_to_message=_reply_message())
    await _dispatch_message(message, bot=bot, client=client)
    if text.startswith("/rank"):
        assert not client.commands and not client.events
        assert [name for name, _ in bot.calls] == ["delete_message", "get_chat_member"]
        assert bot.calls[-1][1]["user_id"] == 10
        return
    (request,) = client.commands
    command, *args = text[1:].split()
    assert request["command"] == command
    assert request["args"] == args
    assert request["actor"]["id"] == "10"
    assert request["actor"]["is_admin"] is False
    assert request["target"]["message_id"] == "50"
    assert not client.events
    assert [item["action_type"] for item in client.report_calls[0]] == ["reply"]
    assert bot.calls[-1][1]["text"] == "Нет прав"
    assert "reply_markup" not in bot.calls[-1][1]


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["mute", "unmute", "ban", "del"])
@pytest.mark.parametrize("allowed", [False, True])
async def test_live_rights_before_command_execution(command: str, allowed: bool) -> None:
    bot = FakeBot()
    bot.admin_ids.add(10)
    deleting = command == "del"
    bot.bot_member.can_delete_messages = allowed if deleting else True
    bot.bot_member.can_restrict_members = True if deleting else allowed
    action = {
        "type": "delete_message" if deleting else command,
        "message_id": "50",
        "user_id": "42",
        "duration_minutes": 60,
        "params": {} if deleting else {"execution_id": 34, "idempotency_key": "act-34"},
    }
    method = {"del": "delete_message", "ban": "ban_chat_member"}.get(
        command, "restrict_chat_member"
    )

    class Client(FakeEngine):
        async def complete_action_queue_item(
            self, execution_id: int, **kwargs: Any
        ) -> dict[str, Any]:
            assert execution_id == 34 and kwargs["idempotency_key"] == "act-34"
            assert kwargs["claim_generation"] == 1
            assert any(n == method for n, _ in bot.calls) is allowed
            assert not any(n == "send_message" for n, _ in bot.calls)
            return await super().complete_action_queue_item(execution_id, **kwargs)

    client = Client(command_handler=lambda _: {"ok": True, "actions": [action], "text": "done"})
    msg = _message(text=f"/{command}", from_user=_user(10), reply_to_message=_reply_message())
    await _dispatch_message(msg, bot=bot, client=client)
    assert [kw["user_id"] for n, kw in bot.calls if n == "get_chat_member"] == [10, bot.id]
    assert any(n == method for n, _ in bot.calls) is allowed
    if not deleting:
        assert client.completed[0]["ok"] is allowed
    texts = [kw["text"] for n, kw in bot.calls if n == "send_message"]
    if allowed:
        assert texts == ["done"]
    else:
        assert len(texts) == 1 and "администратором Telegram" in texts[0]


@pytest.mark.asyncio
async def test_telegram_false_result_suppresses_success() -> None:
    class RejectBot(FakeBot):
        async def ban_chat_member(self, **kwargs: Any) -> bool:
            return False

    bot = RejectBot()
    bot.admin_ids.add(10)
    action = {
        "type": "ban",
        "user_id": "42",
        "params": {"execution_id": 12, "idempotency_key": "act-12"},
    }
    client = FakeEngine(
        command_handler=lambda _: {
            "ok": True,
            "actions": [action, {"type": "reply", "text": "done"}],
            "text": "done",
        }
    )
    msg = _message(text="/ban", from_user=_user(10), reply_to_message=_reply_message())
    await _dispatch_message(msg, bot=bot, client=client)
    assert not client.completed[0]["ok"]
    assert all(kw.get("text") != "done" for _, kw in bot.calls)
    assert "администратором Telegram" in bot.calls[-1][1]["text"]


@pytest.mark.asyncio
async def test_denial_cooldown_deletes_without_reply() -> None:
    bot = FakeBot()
    client = FakeEngine(command_handler=lambda _: {"ok": False, "silent": True, "text": "denied"})
    await _dispatch_message(
        _message(text="/ban 123456", from_user=_user(10)), bot=bot, client=client
    )
    assert [n for n, _ in bot.calls] == ["get_chat_member", "delete_message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["administrator", "creator"])
async def test_rank_requires_live_superiority(status: str) -> None:
    bot = FakeBot()
    bot.member_overrides[10] = SimpleNamespace(status=status)
    bot.member_overrides[42] = SimpleNamespace(status="administrator")
    client = FakeEngine()
    message = _message(text="/rank 42 helper", from_user=_user(10))
    await _dispatch_message(message, bot=bot, client=client)
    if status == "creator":
        assert client.commands[0]["meta"]["telegram_creator"] is True
    else:
        assert not client.commands
    bot.errors["get_chat_member"] = RuntimeError("offline")
    client.commands.clear()
    await _dispatch_message(message, bot=bot, client=client)
    assert not client.commands


def test_command_window_and_sender_expiry(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 0
    monkeypatch.setattr("bots.common.telegram.monotonic", lambda: now)
    executor = TelegramExecutor(FakeBot())
    executor.remember_sender(-1, "Example", 20)
    assert executor.recent_sender(-1, "example") == 20
    assert executor.recent_sender(-2, "example") is None
    assert all(executor.allow_command(10) for _ in range(8))
    assert not executor.allow_command(10) and executor.allow_command(11)
    now = 10
    assert executor.allow_command(10)
    now = 3600
    assert executor.recent_sender(-1, "example") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("arg", ["42", "@Example", ""])
async def test_botaddadmin_verified_target(arg: str) -> None:
    bot = FakeBot()
    bot.admin_ids.add(10)
    bot.member_overrides[42] = SimpleNamespace(status="member", user=_user(42, username="example"))
    executor = TelegramExecutor(bot)
    message = _message(
        text=f"/botaddadmin@mybot {arg}",
        reply_to_message=None if arg else _reply_message(50, 42),
    )
    executor.remember_sender(message.chat.id, "example", 42)
    client = FakeEngine(command_handler=lambda _: {"ok": True, "text": "Администратор бота: ID 42"})
    await _dispatch_message(message, bot=bot, client=client, executor=executor)
    request = client.commands[0]
    assert request["actor"]["is_admin"] is True
    assert request["target"]["user_id"] == "42"
    assert request["args"] == []
    assert bot.calls[-1][1]["chat_id"] == 10 and "42" in bot.calls[-1][1]["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize("arg", ["", "0", "-42", "@bad!", "42 43", "42\n43", "42;", "@unknown"])
async def test_botaddadmin_invalid_target(arg: str) -> None:
    bot = FakeBot()
    bot.admin_ids.add(10)
    client = FakeEngine()
    await _dispatch_message(_message(text=f"/botaddadmin {arg}"), bot=bot, client=client)
    assert not client.commands
    assert bot.calls[-1][1]["chat_id"] == 10
    assert "ID" in bot.calls[-1][1]["text"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["member", "anonymous", "bot", "error", "renamed", "owner", "mixed"]
)
async def test_botaddadmin_denials(case: str) -> None:
    bot = FakeBot()
    client = FakeEngine()
    executor = TelegramExecutor(bot)
    message = _message(text="/botaddadmin @Example", from_user=_user(10, is_bot=case == "bot"))
    executor.remember_sender(message.chat.id, "example", 42)
    if case != "member":
        bot.admin_ids.add(10)
    if case == "anonymous":
        message.sender_chat = message.chat
    if case == "error":
        bot.errors["get_chat_member"] = RuntimeError("offline")
    if case == "mixed":
        message.reply_to_message = _reply_message(50, 43)
    bot.member_overrides[42] = SimpleNamespace(
        status="creator" if case == "owner" else "member",
        user=_user(42, username="other" if case == "renamed" else "example"),
    )
    await _dispatch_message(message, bot=bot, client=client, executor=executor)
    assert not client.commands


@pytest.mark.asyncio
async def test_rank_reply_and_verified_recent_sender() -> None:
    bot = FakeBot()
    bot.admin_ids.add(10)
    client = FakeEngine()
    executor = TelegramExecutor(bot)
    message = _message(text="/rank helper", reply_to_message=_reply_message(50, 42))
    await _dispatch_message(message, bot=bot, client=client, executor=executor)
    assert client.commands[-1]["args"] == ["42", "helper"]
    message.text = "/rank @Example moderator"
    await _dispatch_message(message, bot=bot, client=client, executor=executor)
    assert len(client.commands) == 1 and "числовой ID" in bot.calls[-1][1]["text"]
    executor.remember_sender(message.chat.id, "example", 43)
    bot.member_overrides[43] = SimpleNamespace(status="member", user=_user(43, username="other"))
    await _dispatch_message(message, bot=bot, client=client, executor=executor)
    assert len(client.commands) == 1
    bot.member_overrides[43].user.username = "example"
    await _dispatch_message(message, bot=bot, client=client, executor=executor)
    assert client.commands[-1]["args"] == ["43", "moderator"]


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["warn", "mute"])
async def test_single_public_notice(command: str) -> None:
    bot = FakeBot()
    bot.admin_ids.add(10)
    actions = [
        {
            "type": "warn" if command == "warn" else "reply",
            "text": "&lt;reason&gt;",
            "params": {"escaped_html": True},
        }
    ]
    if command == "mute":
        actions.insert(0, {"type": "mute", "user_id": "42", "duration_minutes": 10})
    client = FakeEngine(
        command_handler=lambda _: {"ok": True, "actions": actions, "text": "<reason>"}
    )
    await _dispatch_message(_message(text=f"/{command} 42 10m"), bot=bot, client=client)
    sent = [data for method, data in bot.calls if method == "send_message"]
    assert (
        len(sent) == 1 and sent[0]["text"] == "&lt;reason&gt;" and sent[0]["parse_mode"] == "HTML"
    )


@pytest.mark.asyncio
async def test_delegated_delete_and_native_rank() -> None:
    bot = FakeBot()
    client = FakeEngine(
        command_handler=lambda _: {
            "ok": True,
            "actions": [{"type": "delete_message", "message_id": "50"}],
        }
    )
    message = _message(text="/del", from_user=_user(10), reply_to_message=_reply_message())
    await _dispatch_message(message, bot=bot, client=client)
    assert client.commands[0]["actor"]["is_admin"] is False
    assert bot.calls[-1][0] == "delete_message"
    bot.admin_ids.add(10)
    client.command_handler = None
    message.text = "/rank@mybot 42 senior"
    await _dispatch_message(message, bot=bot, client=client)
    assert client.commands[-1]["actor"]["is_admin"] is True
    assert client.commands[-1]["args"] == ["42", "senior"]
    assert client.commands[-1]["target"]["user_id"] is None


@pytest.mark.asyncio
async def test_alert_buttons_appeal_and_admin_recheck() -> None:
    class AppealEngine(FakeEngine):
        async def support_appeal(
            self, telegram_id: int, username: str, incident_id: int
        ) -> dict[str, int]:
            assert (telegram_id, username, incident_id) == (10, "author", 42)
            return {"ticket_id": 123}

    bot = FakeBot()
    client = AppealEngine(
        event_handler=lambda _: _event_response(
            incident_id=42,
            verdict="review",
            actions=[
                {"type": "notify", "text": "Review", "params": {"review": True, "incident_id": 42}},
            ],
        )
    )
    await _dispatch_message(_message(text="test", from_user=_user(10)), bot=bot, client=client)
    buttons = _buttons(bot.calls[-1][1]["reply_markup"])
    assert [_button_field(b, "callback_data") for b in buttons] == [
        "review:42:approve",
        "review:42:reject",
        "review:42:ban",
        "appeal:42",
    ]
    executor = TelegramExecutor(bot)
    checker = CachedAdminChecker(bot)
    for data in ("review:42:ban", "confirm:wipe:token:yes", "appeal:42", "appeal:bad"):
        callback = _Callback(data, user=_user(10, username="author"))
        await moderator.on_callback_query(callback, cast(EngineClient, client), executor, checker)
        assert callback.answers[-1][1]["show_alert"] is True
        assert ("#123" in callback.answers[-1][0][0]) == (data == "appeal:42")
    assert len(client.events) == 1


@pytest.mark.asyncio
async def test_stage6_captcha_review_and_chatless_callbacks() -> None:
    bot = FakeBot()
    client = FakeEngine(
        event_handler=lambda event: _event_response(
            actions=[
                {"type": "answer_callback", "text": "Пропущено", "params": {}},
                {"type": "delete_message", "message_id": "55", "params": {}},
                {"type": "reply", "text": "Проверка пройдена", "params": {}},
            ],
            incident_id=77,
        )
    )
    executor = TelegramExecutor(bot)
    checker = CachedAdminChecker(bot)
    callback = _Callback(
        "captcha:abc",
        chat=_chat(-1001),
        message_id=55,
        user=_user(10, username="user"),
        callback_id="cb-captcha",
    )
    await moderator.on_callback_query(callback, client, executor, checker)  # type: ignore[arg-type]
    event = client.events[-1]
    assert event["type"] == "callback"
    assert event["callback"] == {"id": "cb-captcha", "data": "captcha:abc"}
    assert any(
        name == "send_message" and kwargs.get("allow_sending_without_reply")
        for name, kwargs in bot.calls
    )
    assert event["user"]["id"] == "10"
    assert event["message"]["id"] == "55"
    delete_calls = [kw for name, kw in bot.calls if name == "delete_message"]
    assert any(kw["chat_id"] == -1001 and kw["message_id"] == 55 for kw in delete_calls)
    assert any(name == "answer_callback_query" for name, _ in bot.calls)
    assert any(name == "send_message" for name, _ in bot.calls)
    assert [item["action_type"] for item in client.report_calls[-1]] == [
        "answer_callback",
        "delete_message",
        "reply",
    ]
    assert client.report_calls[-1][0]["incident_id"] == 77

    client.event_handler = lambda _event: _event_response(
        actions=[
            {"type": "answer_callback", "text": "Подтверждено", "params": {}},
            {"type": "reply", "text": "Инцидент подтверждён", "params": {}},
        ]
    )
    bot.admin_ids.add(10)
    review = _Callback(
        "review:42:approve",
        chat=_chat(-1001),
        callback_id="cb-review",
    )
    await moderator.on_callback_query(review, client, executor, checker)  # type: ignore[arg-type]
    assert client.events[-1]["callback"]["data"] == "review:42:approve"
    assert any(
        kw.get("callback_query_id") == "cb-review"
        for name, kw in bot.calls
        if name == "answer_callback_query"
    )

    no_chat = _Callback(
        "captcha:abc",
        user=_user(10),
        callback_id="cb-nochat",
        include_message=False,
    )
    events_before = len(client.events)
    await moderator.on_callback_query(no_chat, client, executor, checker)  # type: ignore[arg-type]
    assert len(client.events) == events_before
    assert no_chat.answers

    no_chat_error = _Callback(
        "captcha:abc",
        user=_user(10),
        callback_id="cb-nochat-error",
        include_message=False,
    )
    client.event_error = EngineError("boom", 500)
    await moderator.on_callback_query(no_chat_error, client, executor, checker)  # type: ignore[arg-type]
    assert no_chat_error.answers


@pytest.mark.asyncio
async def test_stage6_process_action_queue_executes_and_completes() -> None:
    bot = FakeBot()
    executor = TelegramExecutor(bot)
    client = FakeEngine(
        queue_items=[
            {
                "id": 1,
                "chat_id": -1001,
                "action": {"type": "kick", "user_id": "501", "params": {}},
            },
            {
                "id": 2,
                "chat_id": -1002,
                "action": {"type": "approve_join_request", "user_id": "777", "params": {}},
            },
            {
                "id": 3,
                "chat_id": -1003,
                "action": {"type": "decline_join_request", "user_id": "778", "params": {}},
            },
        ]
    )
    processed = await process_action_queue(client, executor, limit=5)  # type: ignore[arg-type]
    assert processed == 3
    assert client.queue_limits == [5]
    ban_calls = [
        (kw.get("chat_id"), kw.get("user_id"))
        for name, kw in bot.calls
        if name == "ban_chat_member"
    ]
    assert ban_calls == [(-1001, 501)]
    assert any(name == "unban_chat_member" and kw.get("user_id") == 501 for name, kw in bot.calls)
    assert any(
        name == "approve_chat_join_request"
        and kw.get("chat_id") == -1002
        and kw.get("user_id") == 777
        for name, kw in bot.calls
    )
    assert any(
        name == "decline_chat_join_request"
        and kw.get("chat_id") == -1003
        and kw.get("user_id") == 778
        for name, kw in bot.calls
    )
    assert [item["id"] for item in client.completed] == [1, 2, 3]
    assert all(item["ok"] is True for item in client.completed)
    assert all(item["detail"] == "" for item in client.completed)
    assert all(item["error_type"] == "" for item in client.completed)


@pytest.mark.asyncio
async def test_stage6_action_queue_errors_do_not_stop_other_items() -> None:
    bot = FakeBot()
    executor = TelegramExecutor(bot)
    client = FakeEngine(
        queue_items=[
            {
                "id": 1,
                "chat_id": -1001,
                "action": {"type": "approve_join_request", "user_id": None, "params": {}},
            },
            {
                "id": 2,
                "chat_id": -1002,
                "action": {"type": "decline_join_request", "user_id": "888", "params": {}},
            },
        ]
    )
    processed = await process_action_queue(client, executor)  # type: ignore[arg-type]
    assert processed == 2
    assert client.completed[0]["id"] == 1
    assert client.completed[0]["ok"] is False
    assert "user_id" in client.completed[0]["detail"]
    assert client.completed[1]["id"] == 2
    assert client.completed[1]["ok"] is True

    client2 = FakeEngine(
        queue_items=[
            {
                "id": 10,
                "chat_id": -1001,
                "action": {"type": "decline_join_request", "user_id": "900", "params": {}},
            },
            {
                "id": 11,
                "chat_id": -1001,
                "action": {"type": "decline_join_request", "user_id": "901", "params": {}},
            },
        ]
    )
    client2.fail_complete_ids.add(10)
    processed2 = await process_action_queue(client2, executor)  # type: ignore[arg-type]
    assert processed2 == 1
    assert [item["id"] for item in client2.completed] == [11]


@pytest.mark.asyncio
async def test_stage6_engine_client_action_queue_http_contract() -> None:
    requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = None
        if request.content:
            body = json.loads(request.content.decode("utf-8"))
        requests.append(
            {
                "method": request.method,
                "path": request.url.path,
                "query": dict(request.url.params),
                "token": request.headers.get("X-Internal-Token"),
                "body": body,
            }
        )
        if request.method == "GET":
            return httpx.Response(
                200,
                json={"items": [{"id": 7, "chat_id": "-1001", "action": {"type": "ban"}}]},
                request=request,
            )
        return httpx.Response(200, json={"ok": True}, request=request)

    client = EngineClient(
        "http://engine.test",
        "internal-secret",
        transport=httpx.MockTransport(handler),
    )
    try:
        items = await client.get_action_queue(limit=7)
        result = await client.complete_action_queue_item(
            15,
            ok=False,
            detail="прав нет",
            error_type="TelegramForbiddenError",
            error_code=403,
        )
    finally:
        await client.close()
    assert items == [{"id": 7, "chat_id": "-1001", "action": {"type": "ban"}}]
    assert result == {"ok": True}
    assert requests[0]["method"] == "GET"
    assert requests[0]["path"] == "/internal/action-queue"
    assert requests[0]["query"] == {"platform": "telegram", "limit": "7"}
    assert requests[0]["token"] == "internal-secret"
    assert requests[1]["method"] == "POST"
    assert requests[1]["path"] == "/internal/action-queue/15/result"
    assert requests[1]["token"] == "internal-secret"
    assert requests[1]["body"] == {
        "ok": False,
        "detail": "прав нет",
        "error_type": "TelegramForbiddenError",
        "error_code": 403,
    }


def test_stage6_allowed_updates_and_worker_not_started_on_import() -> None:
    assert set(moderator.ALLOWED_UPDATES) >= {
        "message",
        "edited_message",
        "callback_query",
        "chat_member",
        "chat_join_request",
        "my_chat_member",
    }
    assert moderator.build_dispatcher() is not None
