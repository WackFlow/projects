"""Telegram-бот Модератор: тонкий адаптер событий и команд к движку."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from aiogram import Bot, Dispatcher, F, Router
from aiogram.types import Message

from bots.common.actions import ActionResult, execute_actions
from bots.common.commands import ParsedCommand, parse_command, to_command_request
from bots.common.config import BotSettings, get_bot_settings
from bots.common.engine_client import EngineClient, EngineError
from bots.common.telegram import (
    CachedAdminChecker,
    TelegramExecutor,
    admin_rights_report,
    is_chat_admin,
    join_events_from_message,
    message_to_event,
)

logger = logging.getLogger(__name__)

MODERATOR_COMMANDS: tuple[str, ...] = (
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

COMMAND_DESCRIPTIONS: dict[str, str] = {
    "link": "Подключить чат по коду",
    "check": "Проверить текст без действия",
    "mode": "Режим модерации",
    "threshold": "Пороги review/block",
    "warn": "Предупреждение",
    "mute": "Мут",
    "ban": "Бан",
    "kick": "Кик",
    "stats": "Статистика чата",
    "rules": "Правила чата",
}

LINK_RE = re.compile(r"^/(?:start|link)(?:@\w+)?\s+([A-Za-z0-9_-]{4,32})\s*$")

router = Router()


def parse_moderator_command(
    raw_text: str,
    *,
    reply_user_id: str | int | None = None,
    reply_message_id: str | int | None = None,
    bot_username: str | None = None,
    mentions: list[str] | None = None,
) -> ParsedCommand | None:
    """Парсит команду, оставляя только 10 канонических команд Этапа 4."""
    if not raw_text or not raw_text.strip():
        return None
    parsed = parse_command(
        raw_text,
        reply_user_id=str(reply_user_id) if reply_user_id is not None else None,
        reply_message_id=str(reply_message_id) if reply_message_id is not None else None,
        bot_username=bot_username,
        mentions=mentions,
    )
    if parsed is None or parsed.command not in MODERATOR_COMMANDS:
        return None
    return parsed


def _is_slash_command(text: str) -> bool:
    return text.lstrip().startswith("/")


def _action_to_dict(action: Any) -> dict[str, Any]:
    if isinstance(action, dict):
        return dict(action)
    model_dump = getattr(action, "model_dump", None)
    if callable(model_dump):
        return dict(model_dump())
    return dict(action)


def _reply_action(text: str, reply_to: Any) -> dict[str, Any]:
    return {
        "type": "reply",
        "text": text,
        "params": {"reply_to_message_id": str(reply_to) if reply_to else None},
    }


def _attach_reply_target(actions: list[Any], message_id: Any) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for raw in actions:
        copy = _action_to_dict(raw)
        if copy.get("type") in {"reply", "warn"}:
            params = dict(copy.get("params") or {})
            params.setdefault("reply_to_message_id", str(message_id) if message_id else None)
            copy["params"] = params
        result.append(copy)
    return result


def _extract_reply_target(message: Message) -> tuple[str | None, str | None]:
    reply = getattr(message, "reply_to_message", None)
    if reply is None:
        return None, None
    reply_message_id = str(reply.message_id) if getattr(reply, "message_id", None) else None
    reply_from = getattr(reply, "from_user", None)
    reply_user_id = str(reply_from.id) if reply_from is not None else None
    return reply_user_id, reply_message_id


def _is_anonymous_admin(message: Message) -> bool:
    sender_chat = getattr(message, "sender_chat", None)
    chat = getattr(message, "chat", None)
    if sender_chat is None or chat is None:
        return False
    sender_chat_id = getattr(sender_chat, "id", None)
    chat_id = getattr(chat, "id", None)
    if sender_chat_id is None or chat_id is None:
        return False
    return str(sender_chat_id) == str(chat_id)


async def _is_fresh_chat_admin(message: Message, bot: Bot, chat_id: Any) -> bool:
    if _is_anonymous_admin(message):
        return True
    from_user = getattr(message, "from_user", None)
    if from_user is None:
        return False
    return await is_chat_admin(bot, chat_id, from_user.id)


async def _send_reply(
    executor: TelegramExecutor,
    chat_id: Any,
    text: str,
    message_id: Any = None,
) -> None:
    try:
        await executor.reply(
            chat_id=chat_id,
            text=text,
            reply_to_message_id=message_id,
            params={},
        )
    except Exception as exc:
        logger.warning("Не удалось отправить ответ в чат %s: %s", chat_id, exc)


def _link_code_from_parsed(parsed: ParsedCommand) -> str:
    if parsed.text.strip():
        return parsed.text.strip()
    if parsed.args:
        return str(parsed.args[0]).strip()
    if parsed.target_user_id:
        return str(parsed.target_user_id).strip()
    return ""


def _coerce_incident_id(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _event_message_id(event: dict[str, Any], message: Message | None) -> str | None:
    if message is not None and getattr(message, "message_id", None) is not None:
        return str(message.message_id)
    payload = event.get("message")
    if isinstance(payload, dict) and payload.get("id") is not None:
        return str(payload["id"])
    return None


def _event_verdict(response: dict[str, Any], incident_id: int | None) -> dict[str, Any]:
    return {
        "source": "event",
        "verdict": response.get("verdict"),
        "action": response.get("action"),
        "score": response.get("score"),
        "category": response.get("category"),
        "categories": list(response.get("categories") or []),
        "layer": response.get("layer"),
        "explanation": response.get("explanation"),
        "incident_id": incident_id,
        "requires_manual_review": bool(response.get("requires_manual_review", False)),
    }


def _command_verdict(command: str, response: dict[str, Any]) -> dict[str, Any]:
    return {
        "source": "command",
        "command": command,
        "ok": bool(response.get("ok", True)),
        "error": response.get("error"),
        "text": response.get("text"),
    }


def _journal_items(
    *,
    chat_id: Any,
    incident_id: int | None,
    message_id: Any,
    actions: list[dict[str, Any]],
    results: list[ActionResult],
    verdict: dict[str, Any],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for index, action in enumerate(actions):
        action_dict = _action_to_dict(action)
        action_type = str(action_dict.get("type", ""))
        if index < len(results):
            result = results[index]
        else:
            result = ActionResult(action_type, False, "результат не получен")
        items.append(
            {
                "platform": "telegram",
                "external_chat_id": str(chat_id),
                "incident_id": incident_id,
                "message_id": str(message_id) if message_id is not None else None,
                "action_type": action_type,
                "verdict": dict(verdict),
                "attempt": {
                    "type": action_type,
                    "payload": action_dict,
                    "chat_id": str(chat_id),
                    "index": index,
                    "attempted": True,
                },
                "result": {
                    "ok": bool(result.ok),
                    "detail": result.detail,
                    "error_type": result.error_type,
                    "error_code": result.error_code,
                },
            }
        )
    return items


async def _report_action_results(client: EngineClient, items: list[dict[str, Any]]) -> None:
    if not items:
        return
    report = getattr(client, "report_action_results", None)
    if report is None:
        return
    try:
        await report(items)
    except EngineError as exc:
        logger.warning("Не удалось отправить журнал действий: %s", exc)
    except Exception as exc:
        logger.warning("Ошибка отправки журнала действий: %s", exc)


async def _handle_link_code(
    message: Message,
    code: str,
    bot: Bot,
    client: EngineClient,
    executor: TelegramExecutor,
    chat_id: int,
    title: str | None,
) -> None:
    if not await _is_fresh_chat_admin(message, bot, chat_id):
        await _send_reply(
            executor,
            chat_id,
            "Недостаточно прав: подключить чат может только администратор",
            message.message_id,
        )
        return
    clean_code = (code or "").strip()
    if not clean_code:
        await _send_reply(
            executor, chat_id, "Использование: /link <код из панели>", message.message_id
        )
        return
    try:
        result = await client.link_chat(
            code=clean_code.upper(),
            platform="telegram",
            external_chat_id=str(chat_id),
            title=title,
            actor_telegram_id=message.from_user.id if message.from_user else None,
        )
    except EngineError as exc:
        await _send_reply(
            executor, chat_id, f"Не удалось подключить чат: {exc}", message.message_id
        )
        return
    text = (
        f"✅ Чат подключён к платформе (организация #{result.get('org_id')}).\n"
        "Проверьте, что бот — администратор с правами удалять сообщения и ограничивать участников."
    )
    await _send_reply(executor, chat_id, text, message.message_id)


async def _handle_event(
    event: dict[str, Any],
    message: Message | None,
    client: EngineClient,
    executor: TelegramExecutor,
) -> None:
    try:
        response = await client.send_event(event)
    except EngineError as exc:
        logger.warning("Движок недоступен при обработке события: %s", exc)
        return
    raw_actions = response.get("actions") or []
    if not raw_actions:
        return
    chat_payload = event.get("chat") or {}
    chat_id = str(chat_payload.get("external_id") or (message.chat.id if message else ""))
    message_id = _event_message_id(event, message)
    reply_target = message.message_id if message is not None else message_id
    actions = _attach_reply_target(raw_actions, reply_target)
    incident_id = _coerce_incident_id(response.get("incident_id"))
    results = await execute_actions(actions, executor, chat_id=chat_id)
    verdict = _event_verdict(response, incident_id)
    items = _journal_items(
        chat_id=chat_id,
        incident_id=incident_id,
        message_id=message_id,
        actions=actions,
        results=results,
        verdict=verdict,
    )
    await _report_action_results(client, items)


async def _handle_command(
    parsed: ParsedCommand,
    message: Message,
    client: EngineClient,
    executor: TelegramExecutor,
    is_admin: bool,
) -> None:
    chat = message.chat
    chat_id = chat.id
    from_user = message.from_user
    sender_chat = getattr(message, "sender_chat", None)
    actor_id = (
        str(from_user.id)
        if from_user is not None
        else (str(sender_chat.id) if sender_chat is not None else "0")
    )
    actor_username = (
        getattr(from_user, "username", None)
        if from_user is not None
        else getattr(sender_chat, "username", None)
    )
    actor_name = (
        getattr(from_user, "full_name", None)
        if from_user is not None
        else getattr(sender_chat, "title", None)
    )
    request = to_command_request(
        platform="telegram",
        chat_id=str(chat_id),
        chat_title=chat.title,
        actor_id=actor_id,
        actor_username=actor_username,
        actor_name=actor_name,
        actor_is_admin=is_admin,
        parsed=parsed,
    )
    try:
        response = await client.send_command(request)
    except EngineError as exc:
        await _send_reply(executor, chat_id, f"Ошибка: {exc}", message.message_id)
        return
    raw_actions = response.get("actions") or []
    actions = _attach_reply_target(raw_actions, message.message_id)
    result_text = response.get("text")
    if result_text and not response.get("silent"):
        actions.append(_reply_action(str(result_text), message.message_id))
    if not actions:
        return
    results = await execute_actions(actions, executor, chat_id=str(chat_id))
    incident_id = _coerce_incident_id(response.get("incident_id"))
    verdict = _command_verdict(parsed.command, response)
    items = _journal_items(
        chat_id=chat_id,
        incident_id=incident_id,
        message_id=str(message.message_id) if message.message_id is not None else None,
        actions=actions,
        results=results,
        verdict=verdict,
    )
    await _report_action_results(client, items)


async def on_new_chat_members(
    message: Message,
    bot: Bot,
    client: EngineClient,
    settings: BotSettings,
    executor: TelegramExecutor,
    checker: CachedAdminChecker,
) -> None:
    chat = message.chat
    chat_id = chat.id
    members = message.new_chat_members or []
    bot_added = any(getattr(member, "id", None) == bot.id for member in members)
    if bot_added:
        try:
            report = await admin_rights_report(bot, chat_id)
        except Exception as exc:
            logger.warning("Не удалось проверить права бота в чате %s: %s", chat_id, exc)
            report = f"Не удалось проверить права бота: {exc}"
        await _send_reply(executor, chat_id, report, message.message_id)
    text = message.text or ""
    if text:
        match = LINK_RE.match(text.strip())
        if match:
            await _handle_link_code(
                message, match.group(1), bot, client, executor, chat_id, chat.title
            )
    for event in join_events_from_message(message):
        await _handle_event(event, None, client, executor)


async def on_message(
    message: Message,
    bot: Bot,
    client: EngineClient,
    settings: BotSettings,
    executor: TelegramExecutor,
    checker: CachedAdminChecker,
) -> None:
    if message.chat.type == "private":
        return
    if message.new_chat_members:
        await on_new_chat_members(message, bot, client, settings, executor, checker)
        return
    if getattr(message, "left_chat_member", None) is not None:
        return
    chat = message.chat
    chat_id = chat.id
    text = message.text or message.caption or ""
    is_admin = False
    if message.from_user:
        is_admin = await checker.is_admin(chat_id, message.from_user.id)
    if _is_anonymous_admin(message):
        is_admin = True
    if text:
        reply_user_id, reply_message_id = _extract_reply_target(message)
        parsed = parse_moderator_command(
            text,
            reply_user_id=reply_user_id,
            reply_message_id=reply_message_id,
            bot_username=settings.telegram_moderator_bot_username or None,
        )
        if parsed is None:
            if _is_slash_command(text):
                return
        else:
            if parsed.without_prefix and not is_admin:
                parsed = None
            if parsed is not None:
                if parsed.command == "link":
                    await _handle_link_code(
                        message,
                        _link_code_from_parsed(parsed),
                        bot,
                        client,
                        executor,
                        chat_id,
                        chat.title,
                    )
                    return
                if parsed.command not in {"check", "stats"}:
                    is_admin = await _is_fresh_chat_admin(message, bot, chat_id)
                await _handle_command(parsed, message, client, executor, is_admin)
                return
    if message.text is None and message.caption is None:
        return
    event = message_to_event(message, is_admin=is_admin)
    if event is None:
        return
    await _handle_event(event, message, client, executor)


async def on_edited_message(
    message: Message,
    bot: Bot,
    client: EngineClient,
    executor: TelegramExecutor,
    checker: CachedAdminChecker,
) -> None:
    if message.chat.type == "private":
        return
    is_admin = False
    if message.from_user:
        is_admin = await checker.is_admin(message.chat.id, message.from_user.id)
    if _is_anonymous_admin(message):
        is_admin = True
    event = message_to_event(message, event_type="edit", is_admin=is_admin)
    if event is None:
        return
    await _handle_event(event, message, client, executor)


router.message(F.chat.type != "private")(on_message)
router.edited_message(F.chat.type != "private")(on_edited_message)


async def setup_commands(bot: Bot) -> None:
    from aiogram.types import BotCommand

    commands = [
        BotCommand(command=name, description=COMMAND_DESCRIPTIONS[name])
        for name in MODERATOR_COMMANDS
    ]
    try:
        await bot.set_my_commands(commands)
    except Exception as exc:
        logger.info("Не удалось установить меню команд: %s", exc)


def build_dispatcher() -> Dispatcher:
    dispatcher = Dispatcher()
    if getattr(router, "parent_router", None) is not None:
        router._parent_router = None
    dispatcher.include_router(router)
    return dispatcher


async def run() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    settings = get_bot_settings()
    if not settings.telegram_moderator_bot_token:
        if settings.bots_dry_run:
            logging.getLogger(__name__).info(
                "BOTS_DRY_RUN: токен Модератора не задан, запуск пропущен"
            )
            return
        raise SystemExit("Нет TELEGRAM_MODERATOR_BOT_TOKEN в .env")
    bot = Bot(token=settings.telegram_moderator_bot_token)
    dispatcher = build_dispatcher()
    client = EngineClient(settings.engine_base_url, settings.internal_token)
    executor = TelegramExecutor(bot, settings.brand_name)
    checker = CachedAdminChecker(bot)
    try:
        await setup_commands(bot)
        await dispatcher.start_polling(
            bot,
            client=client,
            settings=settings,
            executor=executor,
            checker=checker,
        )
    finally:
        await client.close()
        await bot.session.close()


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
