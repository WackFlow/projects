"""Telegram-бот Конфигуратор: регистрация, подключение чатов, быстрые настройки, алерты."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bots.common.config import BotSettings, get_bot_settings
from bots.common.engine_client import EngineClient, EngineError

logger = logging.getLogger(__name__)
router = Router()

# telegram_id -> последний увиденный id инцидента
ALERTS_STATE: dict[int, int] = {}
ALERTS_INITIALIZED: set[int] = set()


class ConfigStates(StatesGroup):
    rules = State()
    stopword = State()


def _main_keyboard(panel_link: str | None = None) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(text="📋 Мои чаты", callback_data="cfg:chats"),
            InlineKeyboardButton(text="➕ Подключить чат", callback_data="cfg:connect"),
        ],
        [
            InlineKeyboardButton(text="🔔 Инциденты", callback_data="cfg:alerts"),
            InlineKeyboardButton(text="🖥 Открыть панель", callback_data="cfg:panel"),
        ],
    ]
    if panel_link:
        rows.insert(0, [InlineKeyboardButton(text="🖥 Войти в панель", url=panel_link)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _format_chats(data: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    chats = data.get("chats") or []
    if not chats:
        keyboard = InlineKeyboardMarkup(
            inline_keyboard=[
                [InlineKeyboardButton(text="➕ Подключить чат", callback_data="cfg:connect")]
            ]
        )
        return "У вас пока нет подключённых чатов.", keyboard
    lines = ["Ваши чаты:"]
    buttons: list[list[InlineKeyboardButton]] = []
    for index, chat in enumerate(chats, start=1):
        title = chat.get("title") or chat.get("external_id")
        lines.append(
            f"\n{index}. {title} ({chat.get('platform')})\n"
            f"   id: {chat.get('external_id')} | режим: {chat.get('mode')} | "
            f"пороги: {chat.get('review_threshold')}/{chat.get('block_threshold')}\n"
            f"   сегодня: {chat.get('messages_today', 0)} сообщений, "
            f"{chat.get('incidents_today', 0)} инцидентов"
        )
        buttons.append(
            [
                InlineKeyboardButton(
                    text=f"⚙️ {title}"[:40],
                    callback_data=f"cfg:chat:{chat.get('external_id')}",
                )
            ]
        )
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons)


def _format_incidents(data: dict[str, Any]) -> str:
    items = data.get("incidents") or []
    if not items:
        return "Новых инцидентов нет."
    lines = []
    for item in items:
        lines.append(
            f"#{item.get('id')} [{item.get('category') or '—'}] score={item.get('score')} "
            f"{item.get('username') or ''}: {(item.get('text') or '')[:120]}"
        )
    return "Последние инциденты:\n" + "\n".join(lines)


def _telegram_id(user: Any) -> int:
    return int(user.id)


def _ensure_alerts_user(tg_id: int) -> None:
    if tg_id not in ALERTS_STATE:
        ALERTS_STATE[tg_id] = 0


async def _consume_alerts(
    client: EngineClient, tg_id: int, *, notify: bool = True
) -> list[dict[str, Any]]:
    data = await client.config_incidents(tg_id, after_id=ALERTS_STATE.get(tg_id, 0), limit=20)
    items = data.get("incidents") or []
    if tg_id not in ALERTS_INITIALIZED:
        if items:
            ALERTS_STATE[tg_id] = max(int(i.get("id", 0)) for i in items)
        ALERTS_INITIALIZED.add(tg_id)
        if notify:
            return items
        return []
    new_items = [i for i in items if int(i.get("id", 0)) > ALERTS_STATE.get(tg_id, 0)]
    if new_items:
        ALERTS_STATE[tg_id] = max(int(i.get("id", 0)) for i in new_items)
    return new_items


async def cmd_start(message: Message, client: EngineClient, settings: BotSettings) -> None:
    assert message.from_user is not None
    try:
        data = await client.config_start(
            _telegram_id(message.from_user),
            message.from_user.username,
            message.from_user.full_name,
        )
    except EngineError as exc:
        await message.answer(f"Движок недоступен: {exc}")
        return
    _ensure_alerts_user(_telegram_id(message.from_user))
    org = data.get("org", {})
    status = org.get("status", "approved")
    status_text = {
        "approved": "подтверждена",
        "pending": "ожидает одобрения суперадмина",
        "rejected": "отклонена",
    }.get(status, status)
    text = (
        f"👋 {settings.brand_name} — настройка защиты чатов.\n\n"
        f"Организация: {org.get('name')}\nСтатус: {status_text}\n\n"
        "Подключите чат кнопкой ниже: я выдам код и ссылку для добавления бота-модератора. "
        "Панель управления откроется по одноразовой ссылке."
    )
    await message.answer(text, reply_markup=_main_keyboard(data.get("panel_link")))


async def cmd_connect(message: Message, client: EngineClient, settings: BotSettings) -> None:
    assert message.from_user is not None
    try:
        data = await client.config_chat_link_code(_telegram_id(message.from_user))
    except EngineError as exc:
        await message.answer(f"Ошибка: {exc}")
        return
    deep_link = data.get("deep_link")
    text = (
        "Подключение чата:\n"
        f"1) Нажмите кнопку «Добавить в группу» или добавьте бота-модератора в чат.\n"
        f"2) Отправьте в чате команду: {data.get('command_hint')}\n"
        f"3) Код действует 24 часа.\n\n"
        "Важно: в @BotFather отключите Privacy Mode (/setprivacy → Disable) и выдайте боту "
        "права администратора (удаление сообщений и ограничение участников)."
    )
    buttons: list[list[InlineKeyboardButton]] = []
    if deep_link:
        buttons.append([InlineKeyboardButton(text="➕ Добавить в группу", url=deep_link)])
    await message.answer(
        text, reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons) if buttons else None
    )


async def cmd_chats(message: Message, client: EngineClient) -> None:
    assert message.from_user is not None
    try:
        data = await client.config_chats(_telegram_id(message.from_user))
    except EngineError as exc:
        await message.answer(f"Ошибка: {exc}")
        return
    text, keyboard = _format_chats(data)
    await message.answer(text, reply_markup=keyboard)


async def cmd_panel(message: Message, client: EngineClient) -> None:
    assert message.from_user is not None
    try:
        data = await client.config_magic_link(_telegram_id(message.from_user))
    except EngineError as exc:
        await message.answer(f"Ошибка: {exc}")
        return
    link = data.get("panel_link")
    await message.answer(
        f"Одноразовая ссылка для входа в панель (действует 15 минут):\n{link}",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="🖥 Открыть панель", url=link)]]
        )
        if link
        else None,
    )


async def cmd_alerts(message: Message, client: EngineClient) -> None:
    assert message.from_user is not None
    tg_id = _telegram_id(message.from_user)
    _ensure_alerts_user(tg_id)
    try:
        data = await client.config_incidents(tg_id, after_id=0, limit=10)
    except EngineError as exc:
        await message.answer(f"Ошибка: {exc}")
        return
    await message.answer(_format_incidents(data))


async def cmd_mode(message: Message, client: EngineClient) -> None:
    assert message.from_user is not None
    parts = (message.text or "").split()
    if len(parts) < 3:
        await message.answer("Использование: /mode <chat_id> <off|review|auto>")
        return
    chat_ext, mode = parts[1], parts[2].lower()
    try:
        await client.config_chat_settings(_telegram_id(message.from_user), chat_ext, mode=mode)
    except EngineError as exc:
        await message.answer(f"Ошибка: {exc}")
        return
    await message.answer(f"Режим чата {chat_ext} изменён на {mode}.")


async def cmd_threshold(message: Message, client: EngineClient) -> None:
    assert message.from_user is not None
    parts = (message.text or "").split()
    if len(parts) < 4 or not parts[2].isdigit() or not parts[3].isdigit():
        await message.answer("Использование: /threshold <chat_id> <review> <block>")
        return
    chat_ext, review, block = parts[1], int(parts[2]), int(parts[3])
    try:
        await client.config_chat_settings(
            _telegram_id(message.from_user),
            chat_ext,
            review_threshold=review,
            block_threshold=block,
        )
    except EngineError as exc:
        await message.answer(f"Ошибка: {exc}")
        return
    await message.answer(f"Пороги чата {chat_ext}: review={review}, block={block}.")


async def cmd_rules(message: Message, client: EngineClient) -> None:
    assert message.from_user is not None
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 3:
        await message.answer("Использование: /rules <chat_id> <текст правил>")
        return
    chat_ext, rules_text = parts[1], parts[2]
    try:
        await client.config_chat_settings(
            _telegram_id(message.from_user), chat_ext, custom_rules_text=rules_text
        )
    except EngineError as exc:
        await message.answer(f"Ошибка: {exc}")
        return
    await message.answer(f"Текстовые правила чата {chat_ext} сохранены.")


async def cmd_stopword(message: Message, client: EngineClient) -> None:
    assert message.from_user is not None
    parts = (message.text or "").split(maxsplit=2)
    if len(parts) < 3:
        await message.answer("Использование: /stopword <chat_id> <слово>")
        return
    chat_ext, word = parts[1], parts[2].strip().lower()
    tg_id = _telegram_id(message.from_user)
    try:
        data = await client.config_chats(tg_id)
        chats = {str(c.get("external_id")): c for c in data.get("chats", [])}
        chat = chats.get(chat_ext)
        if chat is None:
            await message.answer("Чат не найден.")
            return
        words = list(chat.get("stop_words") or [])
        if word not in words:
            words.append(word)
        await client.config_chat_settings(tg_id, chat_ext, stop_words=words)
    except EngineError as exc:
        await message.answer(f"Ошибка: {exc}")
        return
    await message.answer(f"Стоп-слово «{word}» добавлено в чат {chat_ext}.")


async def cmd_help(message: Message) -> None:
    await message.answer(
        "Команды Конфигуратора:\n"
        "/chats — список чатов и инциденты\n"
        "/link или кнопка «Подключить чат» — код и ссылка\n"
        "/panel — одноразовая ссылка в панель\n"
        "/alerts — последние инциденты\n"
        "/mode <chat_id> <off|review|auto>\n"
        "/threshold <chat_id> <review> <block>\n"
        "/rules <chat_id> <текст>\n"
        "/stopword <chat_id> <слово>\n"
        "/status — статус организации"
    )


async def cmd_status(message: Message, client: EngineClient) -> None:
    assert message.from_user is not None
    try:
        data = await client.config_me(_telegram_id(message.from_user))
    except EngineError as exc:
        await message.answer(f"Ошибка: {exc}")
        return
    org = data.get("org", {})
    await message.answer(
        f"Организация: {org.get('name')}\nСтатус: {org.get('status')}\n"
        f"Чатов: {data.get('chats_count', 0)}\nРоль: {data.get('role')}"
    )


async def on_callback(
    callback: CallbackQuery,
    client: EngineClient,
    settings: BotSettings,
    state: FSMContext,
) -> None:
    assert callback.from_user is not None
    data = callback.data or ""
    tg_id = _telegram_id(callback.from_user)
    message = callback.message
    if message is None:
        await callback.answer()
        return
    await callback.answer()
    if data == "cfg:chats":
        try:
            chats = await client.config_chats(tg_id)
        except EngineError as exc:
            await message.answer(f"Ошибка: {exc}")
            return
        text, keyboard = _format_chats(chats)
        await message.answer(text, reply_markup=keyboard)
        return
    if data == "cfg:connect":
        link_data = await client.config_chat_link_code(tg_id)
        deep_link = link_data.get("deep_link")
        keyboard = (
            InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="➕ Добавить в группу", url=deep_link)]]
            )
            if deep_link
            else None
        )
        await message.answer(
            f"1) Добавьте бота-модератора в чат или нажмите кнопку.\n"
            f"2) В чате отправьте: {link_data.get('command_hint')}\n"
            "3) В @BotFather отключите Privacy Mode и выдайте права администратора.",
            reply_markup=keyboard,
        )
        return
    if data == "cfg:panel":
        link_data = await client.config_magic_link(tg_id)
        link = link_data.get("panel_link")
        await message.answer(
            f"Одноразовая ссылка (15 минут):\n{link}",
            reply_markup=InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="🖥 Открыть панель", url=link)]]
            )
            if link
            else None,
        )
        return
    if data == "cfg:alerts":
        result = await client.config_incidents(tg_id, after_id=0, limit=10)
        await message.answer(_format_incidents(result))
        return
    if data.startswith("cfg:chat:"):
        chat_ext = data.split(":", 2)[2]
        try:
            chats = await client.config_chats(tg_id)
        except EngineError as exc:
            await message.answer(f"Ошибка: {exc}")
            return
        found = next(
            (c for c in chats.get("chats", []) if str(c.get("external_id")) == chat_ext), None
        )
        if found is None:
            await message.answer("Чат не найден.")
            return
        buttons = [
            [
                InlineKeyboardButton(text="off", callback_data=f"cfg:mode:{chat_ext}:off"),
                InlineKeyboardButton(text="review", callback_data=f"cfg:mode:{chat_ext}:review"),
                InlineKeyboardButton(text="auto", callback_data=f"cfg:mode:{chat_ext}:auto"),
            ],
            [
                InlineKeyboardButton(text="40/70", callback_data=f"cfg:thr:{chat_ext}:40:70"),
                InlineKeyboardButton(text="30/60", callback_data=f"cfg:thr:{chat_ext}:30:60"),
                InlineKeyboardButton(text="50/80", callback_data=f"cfg:thr:{chat_ext}:50:80"),
            ],
            [
                InlineKeyboardButton(
                    text="📝 Правила текстом", callback_data=f"cfg:rules:{chat_ext}"
                ),
                InlineKeyboardButton(text="🚫 Стоп-слово", callback_data=f"cfg:stop:{chat_ext}"),
            ],
        ]
        await message.answer(
            f"Чат: {found.get('title') or chat_ext}\n"
            f"Режим: {found.get('mode')}\nПороги: {found.get('review_threshold')}/"
            f"{found.get('block_threshold')}\n"
            f"Правила: {found.get('custom_rules_text') or '—'}\n"
            f"Стоп-слова: {', '.join(found.get('stop_words') or []) or '—'}",
            reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        )
        return
    if data.startswith("cfg:mode:"):
        _, _, chat_ext, mode = data.split(":", 3)
        try:
            await client.config_chat_settings(tg_id, chat_ext, mode=mode)
        except EngineError as exc:
            await message.answer(f"Ошибка: {exc}")
            return
        await message.answer(f"Режим чата {chat_ext}: {mode}")
        return
    if data.startswith("cfg:thr:"):
        _, _, chat_ext, review, block = data.split(":", 4)
        try:
            await client.config_chat_settings(
                tg_id, chat_ext, review_threshold=int(review), block_threshold=int(block)
            )
        except EngineError as exc:
            await message.answer(f"Ошибка: {exc}")
            return
        await message.answer(f"Пороги чата {chat_ext}: {review}/{block}")
        return
    if data.startswith("cfg:rules:"):
        chat_ext = data.split(":", 2)[2]
        await state.set_state(ConfigStates.rules)
        await state.update_data(chat_ext=chat_ext)
        await message.answer("Пришлите текст правил чата одним сообщением.")
        return
    if data.startswith("cfg:stop:"):
        chat_ext = data.split(":", 2)[2]
        await state.set_state(ConfigStates.stopword)
        await state.update_data(chat_ext=chat_ext)
        await message.answer("Пришлите стоп-слово или фразу.")
        return
    _ = settings


async def on_state_message(
    message: Message,
    client: EngineClient,
    state: FSMContext,
) -> None:
    assert message.from_user is not None
    tg_id = _telegram_id(message.from_user)
    data = await state.get_data()
    chat_ext = data.get("chat_ext")
    current_state = await state.get_state()
    if not chat_ext:
        await state.clear()
        return
    text = (message.text or "").strip()
    if not text:
        await message.answer("Нужен обычный текст.")
        return
    try:
        if current_state == ConfigStates.rules.state:
            await client.config_chat_settings(tg_id, chat_ext, custom_rules_text=text)
            await message.answer("✅ Текстовые правила чата сохранены.")
        elif current_state == ConfigStates.stopword.state:
            chats = await client.config_chats(tg_id)
            found = next(
                (c for c in chats.get("chats", []) if str(c.get("external_id")) == chat_ext), None
            )
            words = list((found or {}).get("stop_words") or [])
            word = text.lower()
            if word not in words:
                words.append(word)
            await client.config_chat_settings(tg_id, chat_ext, stop_words=words)
            await message.answer(f"✅ Стоп-слово «{word}» добавлено.")
    except EngineError as exc:
        await message.answer(f"Ошибка: {exc}")
    await state.clear()


async def alerts_loop(bot: Bot, client: EngineClient) -> None:
    while True:
        await asyncio.sleep(10)
        for tg_id in list(ALERTS_STATE.keys()):
            try:
                items = await _consume_alerts(client, tg_id, notify=True)
            except EngineError:
                continue
            for item in items:
                text = (
                    f"⚠️ Инцидент #{item.get('id')} в чате {item.get('chat_id')}\n"
                    f"Категория: {item.get('category')} | Оценка: {item.get('score')}\n"
                    f"Пользователь: {item.get('username') or '—'}\n"
                    f"Текст: {(item.get('text') or '')[:200]}"
                )
                try:
                    await bot.send_message(tg_id, text)
                except Exception as exc:
                    logger.info("Не удалось отправить алерт %s: %s", tg_id, exc)


def build_router() -> Router:
    bot_router = Router()

    @bot_router.message(CommandStart())
    async def start_handler(message: Message, client: EngineClient, settings: BotSettings) -> None:
        await cmd_start(message, client, settings)

    @bot_router.message(Command("link", "connect"))
    async def connect_handler(
        message: Message, client: EngineClient, settings: BotSettings
    ) -> None:
        await cmd_connect(message, client, settings)

    @bot_router.message(Command("chats"))
    async def chats_handler(message: Message, client: EngineClient) -> None:
        await cmd_chats(message, client)

    @bot_router.message(Command("panel"))
    async def panel_handler(message: Message, client: EngineClient) -> None:
        await cmd_panel(message, client)

    @bot_router.message(Command("alerts"))
    async def alerts_handler(message: Message, client: EngineClient) -> None:
        await cmd_alerts(message, client)

    @bot_router.message(Command("mode"))
    async def mode_handler(message: Message, client: EngineClient) -> None:
        await cmd_mode(message, client)

    @bot_router.message(Command("threshold"))
    async def threshold_handler(message: Message, client: EngineClient) -> None:
        await cmd_threshold(message, client)

    @bot_router.message(Command("rules"))
    async def rules_handler(message: Message, client: EngineClient) -> None:
        await cmd_rules(message, client)

    @bot_router.message(Command("stopword"))
    async def stopword_handler(message: Message, client: EngineClient) -> None:
        await cmd_stopword(message, client)

    @bot_router.message(Command("status"))
    async def status_handler(message: Message, client: EngineClient) -> None:
        await cmd_status(message, client)

    @bot_router.message(Command("help"))
    async def help_handler(message: Message) -> None:
        await cmd_help(message)

    @bot_router.callback_query()
    async def callback_handler(
        callback: CallbackQuery, client: EngineClient, settings: BotSettings, state: FSMContext
    ) -> None:
        await on_callback(callback, client, settings, state)

    @bot_router.message(F.text)
    async def state_message_handler(
        message: Message, client: EngineClient, state: FSMContext
    ) -> None:
        if await state.get_state() is not None:
            await on_state_message(message, client, state)
        else:
            await message.answer("Меню: /start. Справка: /help.")

    return bot_router


def build_dispatcher() -> Dispatcher:
    dispatcher = Dispatcher()
    dispatcher.include_router(build_router())
    return dispatcher


async def run() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    settings = get_bot_settings()
    if not settings.telegram_config_bot_token:
        if settings.bots_dry_run:
            logger.info("BOTS_DRY_RUN: токен Конфигуратора не задан, запуск пропущен")
            return
        raise SystemExit("Нет TELEGRAM_CONFIG_BOT_TOKEN в .env")
    bot = Bot(token=settings.telegram_config_bot_token)
    client = EngineClient(settings.engine_base_url, settings.internal_token)
    dispatcher = build_dispatcher()
    alerts_task = asyncio.create_task(alerts_loop(bot, client))
    try:
        await dispatcher.start_polling(bot, client=client, settings=settings)
    finally:
        alerts_task.cancel()
        await client.close()
        await bot.session.close()


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
