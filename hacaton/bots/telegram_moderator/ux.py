"""Private Telegram command responses; group moderation actions stay in the group."""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message

from bots.common.actions import ActionResult, execute_actions
from bots.common.telegram import TelegramExecutor

HELP_TEXT = (
    "EasyContur · Команды группы\n\n"
    "Участникам: /rules · /me · /report (ответом на сообщение)\n"
    "Проверка: /check текст · /ping · /id\n"
    "Состояние: /status · /diag · /stats · /lastlog\n"
    "Команда чата: /staff · /rank helper (ответом) · /warns\n"
    "Назначить админа бота: /botaddadmin ID или @username, либо ответом (админ Telegram)\n"
    "Модерация: /warn · /mute 15m (ответом, 1s–365d) · /ban · /unmute · /unban · /del\n"
    "Настройки: /mode · /threshold · /dryrun · /raid\n"
    "Привязка: /link КОД (админ) · /unlink (владелец, удалит историю и настройки)\n\n"
    "Отправляйте команды в группе. Служебные ответы приходят сюда."
)

PRIVATE_COMMANDS = frozenset(
    [
        "help",
        "check",
        "mode",
        "threshold",
        "warns",
        "warnlist",
        "wl",
        "addwl",
        "delwl",
        "diag",
        "staff",
        "rank",
        "dryrun",
        "report",
        "stats",
        "ping",
        "id",
        "chat",
        "status",
        "lastlog",
        "me",
        "autokick",
        "filter_stop_word",
        "setlog",
        "dellog",
        "testlog",
        "banlist",
        "reason",
        "botaddadmin",
        "botdeladmin",
        "reload_admins",
        "welcome",
        "on",
        "off",
        "topmsg",
        "statusmsg",
    ]
)

_expiry_tasks: set[asyncio.Task[None]] = set()


async def delete_command(message: Message, executor: TelegramExecutor) -> None:
    if message.chat.type in {"group", "supergroup"}:
        with contextlib.suppress(Exception):
            await executor.delete_message(message.chat.id, message.message_id, {})


async def _expire(bot: Any, chat_id: int, message_id: int) -> None:
    await asyncio.sleep(15)
    with contextlib.suppress(Exception):
        await bot.delete_message(chat_id=chat_id, message_id=message_id)


async def _invite_to_dm(message: Message, bot: Any) -> None:
    markup = None
    with contextlib.suppress(Exception):
        username = (await bot.me()).username
        if username:
            button = InlineKeyboardButton(
                text="Открыть личный чат", url=f"https://t.me/{username}?start=ec_help"
            )
            markup = InlineKeyboardMarkup(inline_keyboard=[[button]])
    with contextlib.suppress(Exception):
        notice = await bot.send_message(
            chat_id=message.chat.id,
            text="Нажмите «Старт» в личном чате и повторите команду в группе.",
            reply_markup=markup,
        )
        task = asyncio.create_task(_expire(bot, message.chat.id, notice.message_id))
        _expiry_tasks.add(task)
        task.add_done_callback(_expiry_tasks.discard)


async def private_reply(
    message: Message,
    executor: TelegramExecutor,
    text: str,
    *,
    delete: bool = True,
    prompt: bool = True,
) -> bool:
    if delete:
        await delete_command(message, executor)
    user = message.from_user
    if user and not user.is_bot and not getattr(message, "sender_chat", None):
        with contextlib.suppress(Exception):
            result = await executor.reply(
                chat_id=user.id, text=text, reply_to_message_id=None, params={}
            )
            if result is True or (isinstance(result, dict) and result.get("ok") is True):
                return True
    if prompt and message.chat.type in {"group", "supergroup"}:
        await _invite_to_dm(message, executor.bot)
    return False


async def private_actions(
    actions: list[dict[str, Any]],
    message: Message,
    executor: TelegramExecutor,
    *,
    prompt: bool = True,
) -> list[ActionResult]:
    """Keep action/report order; never inherit group targets or reply IDs in a DM."""
    results: list[ActionResult] = []
    failed = False
    for action in actions:
        if action.get("type") != "reply":
            results.extend(await execute_actions([action], executor, chat_id=str(message.chat.id)))
            continue
        if not failed:
            failed = not await private_reply(
                message, executor, action["text"], delete=False, prompt=prompt
            )
        results.append(ActionResult("reply", not failed, "ЛС недоступны" if failed else ""))
    return results
