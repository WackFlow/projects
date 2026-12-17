"""Telegram-бот Поддержка @EasyConturHelp_bot: обращения, вопросы, апелляции."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bots.common.config import BotSettings, get_bot_settings
from bots.common.engine_client import EngineClient, EngineError
from bots.common.logging_config import configure_json_logging, install_request_middleware

logger = logging.getLogger(__name__)

STATUS_LABELS: dict[str, str] = {
    "open": "открыто",
    "in_progress": "в работе",
    "resolved": "решено",
    "closed": "закрыто",
    "answered": "есть ответ",
}
COMMANDS: tuple[tuple[str, str], ...] = (
    ("start", "Запуск и справка"),
    ("ticket", "Создать обращение: /ticket <текст>"),
    ("appeal", "Апелляция: /appeal <номер инцидента> <пояснение>"),
    ("status", "Мои обращения и ответы"),
    ("close", "Закрыть обращение: /close <номер>"),
    ("help", "Справка"),
)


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


def _status_label(status: Any) -> str:
    raw = str(status or "open")
    return STATUS_LABELS.get(raw, raw)


def _format_tickets(data: dict[str, Any]) -> str:
    tickets = data.get("tickets") or []
    if not tickets:
        return "Обращений пока нет."
    lines = []
    for ticket in tickets[:10]:
        if not isinstance(ticket, dict):
            continue
        status = _status_label(ticket.get("status"))
        line = (
            f"#{ticket.get('id')} [{status}] {ticket.get('subject') or 'Обращение'}: "
            f"{str(ticket.get('text') or '')[:120]}"
        )
        if ticket.get("answer"):
            line += f"\n   Ответ: {ticket.get('answer')}"
        lines.append(line)
    if not lines:
        return "Обращений пока нет."
    return "Ваши обращения:\n" + "\n".join(lines)


def _help_text(settings: BotSettings) -> str:
    return (
        f"🛟 Поддержка {settings.brand_name}.\n"
        "Задайте вопрос или подайте апелляцию на решение модерации.\n"
        "• /ticket <текст> — создать обращение\n"
        "• /appeal <номер инцидента> <пояснение> — апелляция (номер есть в уведомлении)\n"
        "• /status — мои обращения и ответы\n"
        "• /close <номер> — закрыть своё обращение"
    )


async def on_start(message: Message, client: EngineClient, settings: BotSettings) -> None:
    await message.answer(_help_text(settings), reply_markup=_keyboard())


async def on_ticket_text(message: Message, client: EngineClient) -> None:
    if not message.from_user or not message.text:
        return
    tg_id = int(message.from_user.id)
    try:
        data = await client.support_ticket(tg_id, message.from_user.username, message.text)
    except EngineError as exc:
        await message.answer(f"Не удалось создать обращение: {exc}")
        return
    await message.answer(
        f"✅ Обращение #{data.get('ticket_id')} принято (статус: "
        f"{_status_label(data.get('status', 'open'))}). Ответ придёт в этот чат."
    )


async def cmd_ticket(message: Message, client: EngineClient) -> None:
    if not message.from_user:
        return
    tg_id = int(message.from_user.id)
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2 or not parts[1].strip():
        await message.answer("Опишите вопрос одним сообщением: /ticket <текст>")
        return
    try:
        data = await client.support_ticket(tg_id, message.from_user.username, parts[1].strip())
    except EngineError as exc:
        await message.answer(f"Ошибка: {exc}")
        return
    await message.answer(f"✅ Обращение #{data.get('ticket_id')} принято.")


def _number(value: str) -> int | None:
    digits = value.removeprefix("#")
    if not (digits.isascii() and digits.isdecimal() and len(digits) <= 19):
        return None
    number = int(digits)
    return number if 0 < number < 2**63 else None


async def cmd_appeal(message: Message, client: EngineClient) -> None:
    if not message.from_user:
        return
    tg_id = int(message.from_user.id)
    parts = (message.text or "").split(maxsplit=2)
    incident_id = _number(parts[1]) if len(parts) >= 2 else None
    if incident_id is None:
        await message.answer("Использование: /appeal <номер инцидента> <пояснение>")
        return
    text = parts[2].strip() if len(parts) > 2 else ""
    try:
        data = await client.support_appeal(tg_id, message.from_user.username, incident_id, text)
    except EngineError as exc:
        await message.answer(f"Ошибка: {exc}")
        return
    await message.answer(
        f"✅ Апелляция по инциденту #{incident_id} принята (обращение #{data.get('ticket_id')})."
    )


async def _status_text(client: EngineClient, tg_id: int) -> str:
    try:
        data = await client.support_tickets(tg_id)
    except EngineError as exc:
        return f"Ошибка: {exc}"
    return _format_tickets(data)


async def cmd_status(message: Message, client: EngineClient) -> None:
    if not message.from_user:
        return
    tg_id = int(message.from_user.id)
    await message.answer(await _status_text(client, tg_id))


async def cmd_close(message: Message, client: EngineClient) -> None:
    if not message.from_user:
        return
    tg_id = int(message.from_user.id)
    parts = (message.text or "").split()
    ticket_id = _number(parts[1]) if len(parts) == 2 else None
    if ticket_id is None:
        await message.answer("Использование: /close <номер обращения>")
        return
    try:
        await client.support_ticket_status(tg_id, ticket_id, "closed")
    except EngineError as exc:
        await message.answer(f"Не удалось закрыть обращение: {exc}")
        return
    await message.answer(f"Обращение #{ticket_id} закрыто.")


async def on_callback(
    callback: CallbackQuery,
    client: EngineClient,
    settings: BotSettings | None = None,
) -> None:
    if not callback.from_user:
        await callback.answer()
        return
    tg_id = int(callback.from_user.id)
    data = callback.data or ""
    await callback.answer()
    if callback.message is None:
        return
    if data == "sup:ticket":
        await callback.message.answer("Опишите вопрос одним сообщением или: /ticket <текст>")
    elif data == "sup:appeal":
        await callback.message.answer(
            "Отправьте: /appeal <номер инцидента> <пояснение>\n"
            "Номер инцидента указан в уведомлении о наказании."
        )
    elif data == "sup:status":
        await callback.message.answer(await _status_text(client, tg_id))


async def deliver_pending_answers(bot: Bot, client: EngineClient, *, limit: int = 50) -> int:
    fetcher = getattr(client, "support_pending_all", None)
    if fetcher is None:
        return 0
    try:
        data = await fetcher(limit=limit)
    except EngineError:
        return 0
    items = data.get("items") or []
    delivered_by_user: dict[int, list[int]] = {}
    delivered_count = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        tg_id = item.get("telegram_id")
        ticket_id = item.get("ticket_id")
        if not isinstance(tg_id, int) or ticket_id is None:
            continue
        text = (
            f"📨 Ответ по обращению #{ticket_id} ({item.get('subject') or 'Обращение'}):\n"
            f"{item.get('answer')}"
        )
        try:
            await bot.send_message(tg_id, text)
        except Exception as exc:
            logger.info("Не удалось доставить ответ по тикету %s: %s", ticket_id, exc)
            continue
        delivered_by_user.setdefault(tg_id, []).append(int(ticket_id))
        delivered_count += 1
    for tg_id, ticket_ids in delivered_by_user.items():
        with contextlib.suppress(EngineError):
            await client.support_delivered(tg_id, ticket_ids)
    return delivered_count


async def answers_loop(bot: Bot, client: EngineClient) -> None:
    while True:
        await asyncio.sleep(10)
        try:
            await deliver_pending_answers(bot, client)
        except Exception as exc:
            logger.warning("Ошибка цикла доставки ответов поддержки: %s", exc)


def build_router() -> Router:
    support_router = Router()
    support_router.message.filter(F.chat.type == "private")
    support_router.callback_query.filter(F.message.chat.type == "private")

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

    @support_router.message(Command("close"))
    async def close_handler(message: Message, client: EngineClient) -> None:
        await cmd_close(message, client)

    @support_router.callback_query()
    async def callback_handler(
        callback: CallbackQuery, client: EngineClient, settings: BotSettings
    ) -> None:
        await on_callback(callback, client, settings)

    @support_router.message(F.text)
    async def text_handler(message: Message, client: EngineClient) -> None:
        await on_ticket_text(message, client)

    return support_router


def build_dispatcher(client: EngineClient) -> Dispatcher:
    dispatcher = Dispatcher()
    dispatcher.include_router(build_router())
    install_request_middleware(dispatcher)
    return dispatcher


async def setup_commands(bot: Bot) -> None:
    await bot.set_my_commands(
        [BotCommand(command=name, description=description) for name, description in COMMANDS]
    )


async def run() -> None:
    configure_json_logging()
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
        with contextlib.suppress(Exception):
            await setup_commands(bot)
        await dispatcher.start_polling(bot, client=client, settings=settings)
    finally:
        answers_task.cancel()
        await client.close()
        await bot.session.close()


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
