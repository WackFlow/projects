"""Telegram-бот Поддержка: вопросы, тикеты, апелляции на бан."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bots.common.config import BotSettings, get_bot_settings
from bots.common.engine_client import EngineClient, EngineError

logger = logging.getLogger(__name__)

KNOWN_USERS: set[int] = set()
WAITING_TICKET: set[int] = set()


def _keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="⚖️ Апелляция", callback_data="sup:appeal"),
                InlineKeyboardButton(text="📝 Вопрос", callback_data="sup:ticket"),
            ],
            [InlineKeyboardButton(text="📂 Мои обращения", callback_data="sup:status")],
        ]
    )


def _format_tickets(data: dict[str, Any]) -> str:
    tickets = data.get("tickets") or []
    if not tickets:
        return "Обращений пока нет."
    lines = []
    for ticket in tickets[:10]:
        status_map = {"open": "в работе", "answered": "есть ответ", "closed": "закрыто"}
        status = status_map.get(str(ticket.get("status")), str(ticket.get("status")))
        line = f"#{ticket.get('id')} [{status}] {ticket.get('subject')}: {ticket.get('text', '')[:120]}"
        if ticket.get("answer"):
            line += f"\n   Ответ: {ticket.get('answer')}"
        lines.append(line)
    return "Ваши обращения:\n" + "\n".join(lines)


async def on_start(message: Message, client: EngineClient, settings: BotSettings) -> None:
    if message.from_user:
        KNOWN_USERS.add(int(message.from_user.id))
    await message.answer(
        f"🛟 Поддержка {settings.brand_name}.\n"
        "Задайте вопрос или подайте апелляцию на решение модерации.\n"
        "• /ticket <текст> — создать обращение\n"
        "• /appeal <номер инцидента> <пояснение> — апелляция (номер есть в уведомлении или у модератора)\n"
        "• /status — мои обращения и ответы",
        reply_markup=_keyboard(),
    )


async def on_ticket_text(message: Message, client: EngineClient) -> None:
    if not message.from_user or not message.text:
        return
    tg_id = int(message.from_user.id)
    KNOWN_USERS.add(tg_id)
    WAITING_TICKET.discard(tg_id)
    try:
        data = await client.support_ticket(tg_id, message.from_user.username, message.text)
    except EngineError as exc:
        await message.answer(f"Не удалось создать обращение: {exc}")
        return
    await message.answer(f"✅ Обращение #{data.get('ticket_id')} принято. Ответ придёт в этот чат.")


async def cmd_ticket(message: Message, client: EngineClient) -> None:
    if not message.from_user:
        return
    tg_id = int(message.from_user.id)
    KNOWN_USERS.add(tg_id)
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        WAITING_TICKET.add(tg_id)
        await message.answer("Опишите вопрос одним сообщением.")
        return
    try:
        data = await client.support_ticket(tg_id, message.from_user.username, parts[1].strip())
    except EngineError as exc:
        await message.answer(f"Ошибка: {exc}")
        return
    await message.answer(f"✅ Обращение #{data.get('ticket_id')} принято.")


async def cmd_appeal(message: Message, client: EngineClient) -> None:
    if not message.from_user:
        return
    tg_id = int(message.from_user.id)
    KNOWN_USERS.add(tg_id)
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 2 or not parts[1].lstrip("#").isdigit():
        await message.answer("Использование: /appeal <номер инцидента> <пояснение>")
        return
    incident_id = int(parts[1].lstrip("#"))
    text = parts[2].strip() if len(parts) > 2 else ""
    try:
        data = await client.support_appeal(tg_id, message.from_user.username, incident_id, text)
    except EngineError as exc:
        await message.answer(f"Ошибка: {exc}")
        return
    await message.answer(
        f"✅ Апелляция по инциденту #{incident_id} принята (обращение #{data.get('ticket_id')})."
    )


async def cmd_status(message: Message, client: EngineClient) -> None:
    if not message.from_user:
        return
    tg_id = int(message.from_user.id)
    KNOWN_USERS.add(tg_id)
    try:
        data = await client.support_tickets(tg_id)
    except EngineError as exc:
        await message.answer(f"Ошибка: {exc}")
        return
    await message.answer(_format_tickets(data))


async def on_callback(callback: CallbackQuery) -> None:
    if not callback.from_user:
        await callback.answer()
        return
    tg_id = int(callback.from_user.id)
    KNOWN_USERS.add(tg_id)
    data = callback.data or ""
    await callback.answer()
    if callback.message is None:
        return
    if data == "sup:ticket":
        WAITING_TICKET.add(tg_id)
        await callback.message.answer("Опишите вопрос одним сообщением.")
    elif data == "sup:appeal":
        await callback.message.answer(
            "Отправьте: /appeal <номер инцидента> <пояснение>\n"
            "Номер инцидента указан в уведомлении о наказании."
        )
    elif data == "sup:status":
        await cmd_status(callback.message, _CURRENT_CLIENT[0])


_CURRENT_CLIENT: list[EngineClient] = []


async def answers_loop(bot: Bot, client: EngineClient) -> None:
    while True:
        await asyncio.sleep(10)
        for tg_id in list(KNOWN_USERS):
            try:
                data = await client.support_pending(tg_id)
            except EngineError:
                continue
            delivered: list[int] = []
            for ticket in data.get("tickets") or []:
                text = (
                    f"📨 Ответ по обращению #{ticket.get('id')} ({ticket.get('subject')}):\n"
                    f"{ticket.get('answer')}"
                )
                try:
                    await bot.send_message(tg_id, text)
                    delivered.append(int(ticket.get("id")))
                except Exception as exc:
                    logger.info("Не удалось доставить ответ %s: %s", tg_id, exc)
            if delivered:
                import contextlib

                with contextlib.suppress(EngineError):
                    await client.support_delivered(tg_id, delivered)


def build_router() -> Router:
    support_router = Router()

    @support_router.message(CommandStart())
    async def start_handler(message: Message, client: EngineClient, settings: BotSettings) -> None:
        await on_start(message, client, settings)

    @support_router.message(Command("help"))
    async def help_handler(message: Message, client: EngineClient, settings: BotSettings) -> None:
        await on_start(message, client, settings)

    @support_router.message(Command("ticket"))
    async def ticket_handler(message: Message, client: EngineClient) -> None:
        await cmd_ticket(message, client)

    @support_router.message(Command("appeal"))
    async def appeal_handler(message: Message, client: EngineClient) -> None:
        await cmd_appeal(message, client)

    @support_router.message(Command("status"))
    async def status_handler(message: Message, client: EngineClient) -> None:
        await cmd_status(message, client)

    @support_router.callback_query()
    async def callback_handler(callback: CallbackQuery) -> None:
        await on_callback(callback)

    @support_router.message(F.text)
    async def text_handler(message: Message, client: EngineClient) -> None:
        if message.from_user and int(message.from_user.id) in WAITING_TICKET:
            await on_ticket_text(message, client)
        else:
            await on_ticket_text(message, client)

    return support_router


def build_dispatcher(client: EngineClient) -> Dispatcher:
    _CURRENT_CLIENT[:] = [client]
    dispatcher = Dispatcher()
    dispatcher.include_router(build_router())
    return dispatcher


async def run() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    settings = get_bot_settings()
    if not settings.telegram_support_bot_token:
        if settings.bots_dry_run:
            logger.info("BOTS_DRY_RUN: токен Поддержки не задан, запуск пропущен")
            return
        raise SystemExit("Нет TELEGRAM_SUPPORT_BOT_TOKEN в .env")
    bot = Bot(token=settings.telegram_support_bot_token)
    client = EngineClient(settings.engine_base_url, settings.internal_token)
    dispatcher = build_dispatcher(client)
    answers_task = asyncio.create_task(answers_loop(bot, client))
    try:
        await dispatcher.start_polling(bot, client=client, settings=settings)
    finally:
        answers_task.cancel()
        await client.close()
        await bot.session.close()


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
