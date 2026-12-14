"""Telegram-бот Модератор: события чатов, команды, исполнение действий."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

from aiogram import Bot, Dispatcher, F, Router
from aiogram.types import CallbackQuery, Message

from bots.common.actions import execute_actions
from bots.common.commands import parse_command, to_command_request
from bots.common.config import BotSettings, get_bot_settings
from bots.common.engine_client import EngineClient, EngineError
from bots.common.telegram import (
    CachedAdminChecker,
    TelegramExecutor,
    admin_rights_report,
    callback_to_event,
    join_events_from_message,
    leave_event_from_message,
    message_to_event,
)

logger = logging.getLogger(__name__)

LINK_RE = re.compile(r"^/(?:start|link)(?:@\w+)?\s+([A-Za-z0-9_-]{4,32})\s*$")

router = Router()


def _reply_action(text: str, reply_to: Any) -> dict[str, Any]:
    return {
        "type": "reply",
        "text": text,
        "params": {"reply_to_message_id": str(reply_to) if reply_to else None},
    }


def _attach_reply_target(actions: list[dict[str, Any]], message_id: Any) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for action in actions:
        copy = dict(action)
        if copy.get("type") == "reply":
            params = dict(copy.get("params") or {})
            params.setdefault("reply_to_message_id", str(message_id) if message_id else None)
            copy["params"] = params
        result.append(copy)
    return result


async def _handle_link_code(
    message: Message,
    code: str,
    client: EngineClient,
    executor: TelegramExecutor,
    chat_id: int,
    title: str | None,
) -> None:
    try:
        result = await client.link_chat(
            code=code.strip().upper(),
            platform="telegram",
            external_chat_id=str(chat_id),
            title=title,
            actor_telegram_id=message.from_user.id if message.from_user else None,
        )
    except EngineError as exc:
        await execute_actions(
            [_reply_action(f"Не удалось подключить чат: {exc}", message.message_id)],
            executor,
            chat_id=chat_id,
        )
        return
    text = (
        f"✅ Чат подключён к платформе (организация #{result.get('org_id')}).\n"
        "Проверьте, что бот — администратор с правами удалять сообщения и ограничивать участников."
    )
    await execute_actions([_reply_action(text, message.message_id)], executor, chat_id=chat_id)


async def on_new_chat_members(
    message: Message,
    bot: Bot,
    client: EngineClient,
    settings: BotSettings,
    executor: TelegramExecutor,
    checker: CachedAdminChecker,
) -> None:
    chat = message.chat
    members = message.new_chat_members or []
    bot_added = any(member.id == bot.id for member in members)
    if bot_added:
        report = await admin_rights_report(bot, chat.id)
        await execute_actions(
            [_reply_action(report, message.message_id)], executor, chat_id=chat.id
        )
        match = LINK_RE.match((message.text or "").strip()) if message.text else None
        if match:
            await _handle_link_code(message, match.group(1), client, executor, chat.id, chat.title)
    for event in join_events_from_message(message):
        await _handle_event(event, message, client, executor)
    if not bot_added and message.text:
        match = LINK_RE.match(message.text.strip())
        if match:
            await _handle_link_code(message, match.group(1), client, executor, chat.id, chat.title)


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
    actions = _attach_reply_target(
        response.get("actions") or [], message.message_id if message else None
    )
    if actions:
        await execute_actions(actions, executor, chat_id=str(event["chat"]["external_id"]))


async def on_message(
    message: Message,
    bot: Bot,
    client: EngineClient,
    settings: BotSettings,
    executor: TelegramExecutor,
    checker: CachedAdminChecker,
) -> None:
    if message.chat.type == "private":
        await execute_actions(
            [
                _reply_action(
                    "Я модерирую группы. Добавьте меня в чат или откройте бота-конфигуратора для подключения.",
                    message.message_id,
                )
            ],
            executor,
            chat_id=message.chat.id,
        )
        return
    if message.new_chat_members:
        await on_new_chat_members(message, bot, client, settings, executor, checker)
        return
    if message.left_chat_member:
        event = leave_event_from_message(message)
        if event:
            await _handle_event(event, message, client, executor)
        return
    text = message.text or message.caption or ""
    is_admin = False
    if message.from_user:
        is_admin = await checker.is_admin(message.chat.id, message.from_user.id)
    if text:
        link_match = LINK_RE.match(text.strip())
        if link_match:
            await _handle_link_code(
                message, link_match.group(1), client, executor, message.chat.id, message.chat.title
            )
            return
        reply = getattr(message, "reply_to_message", None)
        reply_user_id = None
        reply_message_id = None
        if reply is not None:
            reply_message_id = reply.message_id
            if reply.from_user:
                reply_user_id = reply.from_user.id
        parsed = parse_command(
            text,
            reply_user_id=str(reply_user_id) if reply_user_id else None,
            reply_message_id=str(reply_message_id) if reply_message_id else None,
            bot_username=settings.telegram_moderator_bot_username or None,
        )
        if parsed is not None:
            if parsed.without_prefix and not is_admin:
                parsed = None
            if parsed is not None:
                if parsed.command == "diag":
                    report = await admin_rights_report(bot, message.chat.id)
                    await execute_actions(
                        [_reply_action(report, message.message_id)],
                        executor,
                        chat_id=message.chat.id,
                    )
                    return
                if parsed.command == "link":
                    code = parsed.text.strip() or (parsed.args[0] if parsed.args else "")
                    if not code:
                        await execute_actions(
                            [
                                _reply_action(
                                    "Использование: /link <код из панели>", message.message_id
                                )
                            ],
                            executor,
                            chat_id=message.chat.id,
                        )
                    else:
                        await _handle_link_code(
                            message, code, client, executor, message.chat.id, message.chat.title
                        )
                    return
                request = to_command_request(
                    platform="telegram",
                    chat_id=str(message.chat.id),
                    chat_title=message.chat.title,
                    actor_id=str(message.from_user.id) if message.from_user else "0",
                    actor_username=message.from_user.username if message.from_user else None,
                    actor_name=message.from_user.full_name if message.from_user else None,
                    actor_is_admin=is_admin,
                    parsed=parsed,
                )
                try:
                    result = await client.send_command(request)
                except EngineError as exc:
                    await execute_actions(
                        [_reply_action(f"Ошибка: {exc}", message.message_id)],
                        executor,
                        chat_id=message.chat.id,
                    )
                    return
                actions = _attach_reply_target(result.get("actions") or [], message.message_id)
                result_text = result.get("text")
                if result_text and not result.get("silent"):
                    actions.append(_reply_action(str(result_text), message.message_id))
                if actions:
                    await execute_actions(actions, executor, chat_id=message.chat.id)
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
    is_admin = False
    if message.from_user:
        is_admin = await checker.is_admin(message.chat.id, message.from_user.id)
    event = message_to_event(message, event_type="edit", is_admin=is_admin)
    if event is None:
        return
    await _handle_event(event, message, client, executor)


async def on_callback(
    callback: CallbackQuery,
    bot: Bot,
    client: EngineClient,
    executor: TelegramExecutor,
    checker: CachedAdminChecker,
) -> None:
    is_admin = False
    if callback.from_user and callback.message is not None:
        chat = callback.message.chat
        if getattr(chat, "id", None) is not None:
            is_admin = await checker.is_admin(chat.id, callback.from_user.id)
    event = callback_to_event(callback, is_admin=is_admin)
    if event is None:
        await callback.answer()
        return
    try:
        response = await client.send_event(event)
    except EngineError as exc:
        logger.warning("Движок недоступен при callback: %s", exc)
        await callback.answer("Движок временно недоступен", show_alert=False)
        return
    actions = response.get("actions") or []
    if not any(a.get("type") == "answer_callback" for a in actions):
        actions = [*actions, {"type": "answer_callback", "text": ""}]
    await execute_actions(
        actions,
        executor,
        chat_id=str(event["chat"]["external_id"]),
        callback_id=str(callback.id),
    )


router.message(F.chat.type != "private")(on_message)
router.edited_message(F.chat.type != "private")(on_edited_message)
router.callback_query()(on_callback)


async def setup_commands(bot: Bot) -> None:
    from aiogram.types import BotCommand

    commands = [
        BotCommand(command="help", description="Справка по командам"),
        BotCommand(command="status", description="Статус чата"),
        BotCommand(command="check", description="Проверить текст без действия"),
        BotCommand(command="mode", description="Режим модерации"),
        BotCommand(command="warn", description="Предупреждение"),
        BotCommand(command="mute", description="Мут"),
        BotCommand(command="ban", description="Бан"),
        BotCommand(command="kick", description="Кик"),
        BotCommand(command="rules", description="Правила чата"),
        BotCommand(command="report", description="Жалоба модераторам"),
        BotCommand(command="id", description="Показать id"),
        BotCommand(command="ping", description="Проверка связи"),
    ]
    try:
        await bot.set_my_commands(commands)
    except Exception as exc:
        logger.info("Не удалось установить меню команд: %s", exc)


def build_dispatcher() -> Dispatcher:
    dispatcher = Dispatcher()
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
