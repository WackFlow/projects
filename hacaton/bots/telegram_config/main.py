"""Telegram-бот Конфигуратор MVP: вход на сайт, верификация и подключение чатов.

Бот не хранит состояние (БД/FSM/списки в памяти): вся логика и все данные
находятся в движке и доступны через EngineClient.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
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

CONFIG_COMMANDS: tuple[str, ...] = ("start", "code", "link", "panel", "org", "neworg")
COMMAND_DESCRIPTIONS: dict[str, str] = {
    "start": "Главное меню",
    "code": "Получить код для входа на сайт",
    "link": "Подключить чат",
    "panel": "Открыть панель управления",
    "org": "Организации",
    "neworg": "Создать организацию: /neworg <название>",
}

AUTH_CONFIRM_PREFIX = "authconfirm:"
AUTH_DEEPLINK_PREFIX = "auth_"
DEFAULT_MODERATOR_USERNAME = "EasyConturMod_bot"
TOKEN_RE = re.compile(r"^[A-Za-z0-9._~-]+$")
_KEEP_MARKUP = object()

router = Router()


def _tg_id(user: Any) -> int:
    return int(user.id)


def _username(user: Any) -> str | None:
    username = getattr(user, "username", None)
    return str(username) if username else None


def _full_name(user: Any) -> str | None:
    full_name = getattr(user, "full_name", None)
    if full_name:
        return str(full_name)
    first = getattr(user, "first_name", None) or ""
    last = getattr(user, "last_name", None) or ""
    combined = f"{first} {last}".strip()
    return combined or None


def _brand(settings: BotSettings, data: dict[str, Any] | None = None) -> str:
    if data:
        brand = data.get("brand")
        if brand:
            return str(brand)
    return str(getattr(settings, "brand_name", "EasyContur") or "EasyContur")


def _moderator_username(settings: BotSettings, data: dict[str, Any]) -> str:
    raw = (
        data.get("moderator_bot_username")
        or getattr(settings, "telegram_moderator_bot_username", "")
        or DEFAULT_MODERATOR_USERNAME
    )
    username = str(raw).strip().lstrip("@")
    return f"@{username or DEFAULT_MODERATOR_USERNAME}"


def _superadmin_ids(settings: BotSettings) -> tuple[int, ...]:
    ids = getattr(settings, "superadmin_ids", ()) or ()
    result: list[int] = []
    for value in ids:
        try:
            result.append(int(value))
        except (TypeError, ValueError):
            continue
    return tuple(result)


def _is_superadmin(tg_id: int, settings: BotSettings, data: dict[str, Any] | None = None) -> bool:
    if data and bool(data.get("is_superadmin")):
        return True
    return tg_id in _superadmin_ids(settings)


def _panel_base(settings: BotSettings, data: dict[str, Any] | None = None) -> str:
    if data:
        panel_url = data.get("panel_url")
        if panel_url:
            return str(panel_url).rstrip("/")
    return str(getattr(settings, "public_url", "") or "").rstrip("/")


def _superadmin_url(settings: BotSettings, data: dict[str, Any]) -> str | None:
    base = _panel_base(settings, data)
    if not base:
        return None
    return f"{base}/superadmin"


def _main_keyboard_for_user(
    tg_id: int, settings: BotSettings, data: dict[str, Any]
) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text="🔐 Получить код для входа на сайт", callback_data="cfg:code")],
        [InlineKeyboardButton(text="➕ Подключить чат", callback_data="cfg:connect")],
        [
            InlineKeyboardButton(text="🖥 Войти в панель", callback_data="cfg:panel"),
            InlineKeyboardButton(text="🏢 Организации", callback_data="cfg:org"),
        ],
    ]
    superadmin_url = _superadmin_url(settings, data)
    if _is_superadmin(tg_id, settings, data) and superadmin_url:
        rows.append(
            [
                InlineKeyboardButton(
                    text="👑 Панель суперадмина",
                    url=superadmin_url,
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def _edit_or_answer(
    message: Any,
    text: str,
    *,
    reply_markup: Any = _KEEP_MARKUP,
    parse_mode: str | None = None,
) -> None:
    edit_text = getattr(message, "edit_text", None)
    if callable(edit_text):
        kwargs: dict[str, Any] = {}
        if reply_markup is not _KEEP_MARKUP:
            kwargs["reply_markup"] = reply_markup
        if parse_mode is not None:
            kwargs["parse_mode"] = parse_mode
        try:
            await edit_text(text, **kwargs)
            return
        except Exception as exc:
            logger.info("Не удалось отредактировать сообщение: %s", exc)
    answer_kwargs: dict[str, Any] = {}
    if reply_markup is not _KEEP_MARKUP:
        answer_kwargs["reply_markup"] = reply_markup
    if parse_mode is not None:
        answer_kwargs["parse_mode"] = parse_mode
    await message.answer(text, **answer_kwargs)


async def _answer_callback(callback: Any, text: str | None = None) -> None:
    with contextlib.suppress(Exception):
        if text is not None:
            await callback.answer(text)
        else:
            await callback.answer()


def _start_payload(message: Any) -> str:
    text = (getattr(message, "text", None) or "").strip()
    if not text:
        return ""
    parts = text.split(maxsplit=1)
    if len(parts) < 2:
        return ""
    return parts[1].strip()


async def handle_start(message: Any, client: EngineClient, settings: BotSettings) -> None:
    user = getattr(message, "from_user", None)
    if user is None:
        return
    tg_id = _tg_id(user)
    username = _username(user)
    name = _full_name(user)
    payload = _start_payload(message)
    if payload.startswith(AUTH_DEEPLINK_PREFIX):
        token = payload[len(AUTH_DEEPLINK_PREFIX) :].strip()
        await _send_auth_confirmation(message, settings, token)
        return
    try:
        data = await client.config_start(tg_id, username, name)
    except EngineError as exc:
        await message.answer(f"Не удалось запустить Конфигуратор: {exc}")
        return
    brand = _brand(settings, data)
    org = data.get("org") if isinstance(data.get("org"), dict) else {}
    org_name = org.get("name") if org else None
    if not org_name and not org:
        organizations = data.get("organizations")
        active_id = data.get("active_org_id")
        if isinstance(organizations, list) and organizations:
            for item in organizations:
                if isinstance(item, dict) and item.get("id") == active_id:
                    org_name = item.get("name")
                    break
            if not org_name:
                active_orgs = [
                    item.get("name")
                    for item in organizations
                    if isinstance(item, dict) and item.get("is_active")
                ]
                if active_orgs:
                    org_name = active_orgs[0]
    superadmin = _is_superadmin(tg_id, settings, data)
    superadmin_url = _superadmin_url(settings, data)

    lines = [f"👋 Добро пожаловать в {brand}!"]
    if superadmin:
        lines.append("👑 Суперадмин платформы")
    lines.append("")
    lines.append(f"Организация: {org_name or 'не выбрана'}")
    status = org.get("status") if org else None
    if status:
        status_text = {
            "approved": "подтверждена",
            "pending": "ожидает одобрения суперадмина",
            "rejected": "отклонена",
        }.get(str(status), str(status))
        lines.append(f"Статус: {status_text}")
    elif data.get("approval_required"):
        lines.append("Статус: ожидает одобрения суперадмина")
    role = data.get("role")
    if role:
        lines.append(f"Роль: {role}")
    if superadmin and superadmin_url:
        lines.append(f"Панель суперадмина: {superadmin_url}")
    lines.extend(
        [
            "",
            "Выберите действие в меню ниже или используйте команды:",
            "/code — код для входа на сайт",
            "/link — подключить чат",
            "/panel — открыть панель",
            "/org — организации",
        ]
    )
    await message.answer(
        "\n".join(lines),
        reply_markup=_main_keyboard_for_user(tg_id, settings, data),
    )


async def _send_auth_confirmation(message: Any, settings: BotSettings, token: str) -> None:
    brand = _brand(settings)
    if not token or len(token) > 52 or not TOKEN_RE.match(token):
        await message.answer(
            f"Ссылка подтверждения для {brand} некорректна или устарела.\n"
            "Вернитесь на сайт и запросите новую ссылку."
        )
        return
    callback_data = f"{AUTH_CONFIRM_PREFIX}{token}"
    if len(callback_data.encode("utf-8")) > 64:
        await message.answer("Ссылка подтверждения слишком длинная. Запросите новую на сайте.")
        return
    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Подтвердить вход / верификацию",
                    callback_data=callback_data,
                )
            ]
        ]
    )
    await message.answer(
        f"Подтвердите вход / верификацию на сайте {brand}.\n\n"
        "Нажмите кнопку ниже, чтобы подтвердить, что это вы.",
        reply_markup=keyboard,
    )


async def handle_code(message: Any, client: EngineClient, settings: BotSettings) -> None:
    user = getattr(message, "from_user", None)
    if user is None:
        return
    tg_id = _tg_id(user)
    try:
        data = await client.issue_auth_code(tg_id, _username(user), _full_name(user))
    except EngineError as exc:
        await message.answer(f"Не удалось получить код для входа: {exc}")
        return
    code = str(data.get("code") or "").strip()
    if not code:
        await message.answer("Движок не вернул код для входа. Попробуйте позже.")
        return
    brand = _brand(settings, data)
    await message.answer(
        f"🔐 Код для входа на сайт {brand}: <b>{code}</b>\n\n"
        "Код действует 5 минут, одноразовый; введите его на сайте для входа "
        "или привязки Telegram.",
        parse_mode="HTML",
    )


async def handle_link(message: Any, client: EngineClient, settings: BotSettings) -> None:
    user = getattr(message, "from_user", None)
    if user is None:
        return
    tg_id = _tg_id(user)
    try:
        data = await client.config_chat_link_code(tg_id)
    except EngineError as exc:
        await message.answer(f"Не удалось создать код для подключения чата: {exc}")
        return
    code = str(data.get("code") or "").strip()
    moderator = _moderator_username(settings, data)
    command_hint = str(data.get("command_hint") or (f"/link {code}" if code else "/link CODE"))
    if code and "/link" in command_hint and code not in command_hint:
        command_hint = f"/link {code}"
    deep_link = data.get("deep_link")
    lines = ["🔗 Подключение чата"]
    if code:
        lines.append(f"\nКод: <code>{code}</code>")
    if deep_link:
        lines.append(f"Ссылка для добавления бота: {deep_link}")
    lines.append(
        f"\nДобавьте {moderator} администратором в супергруппу "
        "(права удалять сообщения и ограничивать участников), затем администратор чата "
        f"отправит {command_hint}."
    )
    lines.append("Код одноразовый и действует ограниченное время.")
    buttons: list[list[InlineKeyboardButton]] = []
    if deep_link:
        buttons.append(
            [
                InlineKeyboardButton(
                    text=f"Добавить {moderator} в чат",
                    url=str(deep_link),
                )
            ]
        )
    await message.answer(
        "\n".join(lines),
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons) if buttons else None,
    )


def _panel_link_from(data: dict[str, Any]) -> str:
    for key in ("panel_link", "panel_url", "magic_link", "url", "link"):
        value = data.get(key)
        if value:
            return str(value)
    return ""


async def handle_panel(message: Any, client: EngineClient, settings: BotSettings) -> None:
    user = getattr(message, "from_user", None)
    if user is None:
        return
    tg_id = _tg_id(user)
    try:
        data = await client.config_magic_link(tg_id)
    except EngineError as exc:
        await message.answer(f"Не удалось создать ссылку для входа в панель: {exc}")
        return
    link = _panel_link_from(data)
    if not link:
        await message.answer("Движок не вернул ссылку для входа в панель. Попробуйте позже.")
        return
    await message.answer(
        f"🖥 Одноразовая ссылка для входа в панель (действует 5 минут):\n{link}",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="🖥 Открыть панель", url=link)]]
        ),
    )


def _format_organizations(data: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    organizations = [item for item in (data.get("organizations") or []) if isinstance(item, dict)]
    active_id = data.get("active_org_id")
    current_org = data.get("org") if isinstance(data.get("org"), dict) else None
    if active_id is None and current_org is not None:
        active_id = current_org.get("id")
    if active_id is None:
        for org in organizations:
            if org.get("is_active"):
                active_id = org.get("id")
                break
    current_name = current_org.get("name") if current_org else None
    if not current_name and active_id is not None:
        for org in organizations:
            if org.get("id") == active_id:
                current_name = org.get("name")
                break

    lines = ["🏢 Организации"]
    lines.append(f"Текущая организация: {current_name or 'не выбрана'}")
    buttons: list[list[InlineKeyboardButton]] = []
    if organizations:
        lines.append("")
        for org in organizations:
            org_id = org.get("id")
            name = org.get("name") or f"Организация #{org_id}"
            is_active = bool(
                org.get("is_active") or (active_id is not None and org_id == active_id)
            )
            mark = "✅ " if is_active else "• "
            suffix = " — активная" if is_active else ""
            lines.append(f"{mark}{name}{suffix}")
            if org_id is not None:
                buttons.append(
                    [
                        InlineKeyboardButton(
                            text=f"{'✅ ' if is_active else ''}{name}"[:60],
                            callback_data=f"org:select:{org_id}",
                        )
                    ]
                )
    else:
        lines.append("Организаций пока нет.")
    lines.append("")
    lines.append("Создать организацию: /neworg <название>")
    buttons.append(
        [InlineKeyboardButton(text="➕ Создать организацию", callback_data="cfg:neworg")]
    )
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons)


async def _send_organizations(message: Any, client: EngineClient, user: Any) -> None:
    tg_id = _tg_id(user)
    try:
        data = await client.config_organizations(tg_id)
    except EngineError as exc:
        await message.answer(f"Не удалось загрузить организации: {exc}")
        return
    text, keyboard = _format_organizations(data)
    await message.answer(text, reply_markup=keyboard)


async def handle_org(message: Any, client: EngineClient, settings: BotSettings) -> None:
    user = getattr(message, "from_user", None)
    if user is None:
        return
    await _send_organizations(message, client, user)


async def handle_neworg(message: Any, client: EngineClient, settings: BotSettings) -> None:
    user = getattr(message, "from_user", None)
    if user is None:
        return
    text = (getattr(message, "text", None) or "").strip()
    parts = text.split(maxsplit=1)
    name = parts[1].strip() if len(parts) > 1 else ""
    if not name:
        await message.answer("Использование: /neworg <название организации>")
        return
    if len(name) > 100:
        await message.answer("Название организации слишком длинное: максимум 100 символов.")
        return
    tg_id = _tg_id(user)
    try:
        data = await client.config_create_organization(tg_id, name)
    except EngineError as exc:
        await message.answer(f"Не удалось создать организацию: {exc}")
        return
    org = data.get("org") if isinstance(data.get("org"), dict) else {}
    if not org and isinstance(data.get("organization"), dict):
        org = data["organization"]
    created_name = org.get("name") or data.get("name") or name
    await message.answer(
        f"✅ Организация «{created_name}» создана.\nСписок организаций и переключение: /org"
    )


def _auth_success_text(data: dict[str, Any]) -> str:
    purpose = str(data.get("purpose") or data.get("kind") or "").lower()
    if "link" in purpose or "bind" in purpose or "verify" in purpose:
        return "Готово: привязка Telegram подтверждена. Вернитесь на сайт."
    if "login" in purpose or "auth" in purpose or "signin" in purpose:
        return "Готово: вход на сайт подтверждён. Вернитесь на сайт."
    return "Готово: вход/привязка Telegram подтверждены. Вернитесь на сайт."


async def _handle_auth_confirm(callback: Any, client: EngineClient, token: str) -> None:
    await _answer_callback(callback)
    user = callback.from_user
    tg_id = _tg_id(user)
    username = _username(user)
    name = _full_name(user)
    message = getattr(callback, "message", None)
    if not token:
        if message is not None:
            await _edit_or_answer(
                message,
                "Ссылка подтверждения некорректна или устарела. "
                "Вернитесь на сайт и запросите новую.",
                reply_markup=None,
            )
        return
    try:
        result = await client.confirm_auth_deeplink(token, tg_id, username, name)
    except EngineError as exc:
        text = (
            f"Не удалось подтвердить вход / верификацию: {exc}\n"
            "Ссылка могла истечь, уже быть использована или относиться к другому аккаунту. "
            "Запросите новую ссылку на сайте."
        )
        if message is not None:
            await _edit_or_answer(message, text, reply_markup=None)
        return
    text = _auth_success_text(result if isinstance(result, dict) else {})
    if message is not None:
        await _edit_or_answer(message, text, reply_markup=None)


async def _handle_org_select(callback: Any, client: EngineClient, org_id: int) -> None:
    await _answer_callback(callback)
    user = callback.from_user
    tg_id = _tg_id(user)
    message = getattr(callback, "message", None)
    try:
        result = await client.config_select_organization(tg_id, org_id)
    except EngineError as exc:
        if message is not None:
            await _edit_or_answer(
                message,
                f"Не удалось выбрать организацию: {exc}",
            )
        return
    if message is None:
        return
    try:
        updated = await client.config_organizations(tg_id)
    except EngineError:
        org = result.get("org") if isinstance(result.get("org"), dict) else {}
        selected_name = org.get("name") or result.get("name") or f"#{org_id}"
        await _edit_or_answer(
            message,
            f"✅ Организация «{selected_name}» выбрана.",
            reply_markup=None,
        )
        return
    text, keyboard = _format_organizations(updated)
    await _edit_or_answer(message, text, reply_markup=keyboard)


async def handle_callback(
    callback: CallbackQuery, client: EngineClient, settings: BotSettings
) -> None:
    user = getattr(callback, "from_user", None)
    if user is None:
        await _answer_callback(callback)
        return
    data = getattr(callback, "data", None) or ""
    message = getattr(callback, "message", None)

    if data.startswith(AUTH_CONFIRM_PREFIX):
        token = data[len(AUTH_CONFIRM_PREFIX) :].strip()
        await _handle_auth_confirm(callback, client, token)
        return

    if data.startswith("org:select:"):
        raw_id = data[len("org:select:") :].strip()
        try:
            org_id = int(raw_id)
        except ValueError:
            await _answer_callback(callback, "Некорректная организация")
            return
        await _handle_org_select(callback, client, org_id)
        return

    if data == "cfg:code":
        await _answer_callback(callback)
        if message is not None:
            await handle_code(message, client, settings)
        return

    if data == "cfg:connect":
        await _answer_callback(callback)
        if message is not None:
            await handle_link(message, client, settings)
        return

    if data == "cfg:panel":
        await _answer_callback(callback)
        if message is not None:
            await handle_panel(message, client, settings)
        return

    if data == "cfg:org":
        await _answer_callback(callback)
        if message is not None:
            await _send_organizations(message, client, user)
        return

    if data == "cfg:neworg":
        await _answer_callback(callback)
        if message is not None:
            await message.answer(
                "Чтобы создать организацию, отправьте команду:\n"
                "/neworg <название>\n\nНазвание — до 100 символов."
            )
        return

    await _answer_callback(callback)


async def handle_fallback(message: Any, client: EngineClient, settings: BotSettings) -> None:
    user = getattr(message, "from_user", None)
    if user is None:
        return
    await message.answer(
        "Главное меню: /start\nКоманды: /code, /link, /panel, /org, /neworg <название>"
    )


async def setup_commands(bot: Bot) -> None:
    from aiogram.types import BotCommand

    commands = [
        BotCommand(command=name, description=COMMAND_DESCRIPTIONS[name]) for name in CONFIG_COMMANDS
    ]
    try:
        await bot.set_my_commands(commands)
    except Exception as exc:
        logger.info("Не удалось установить меню команд: %s", exc)


async def _start_handler(message: Message, client: EngineClient, settings: BotSettings) -> None:
    await handle_start(message, client, settings)


async def _code_handler(message: Message, client: EngineClient, settings: BotSettings) -> None:
    await handle_code(message, client, settings)


async def _link_handler(message: Message, client: EngineClient, settings: BotSettings) -> None:
    await handle_link(message, client, settings)


async def _panel_handler(message: Message, client: EngineClient, settings: BotSettings) -> None:
    await handle_panel(message, client, settings)


async def _org_handler(message: Message, client: EngineClient, settings: BotSettings) -> None:
    await handle_org(message, client, settings)


async def _neworg_handler(message: Message, client: EngineClient, settings: BotSettings) -> None:
    await handle_neworg(message, client, settings)


async def _callback_handler(
    callback: CallbackQuery, client: EngineClient, settings: BotSettings
) -> None:
    await handle_callback(callback, client, settings)


async def _fallback_handler(message: Message, client: EngineClient, settings: BotSettings) -> None:
    await handle_fallback(message, client, settings)


router.message.register(_start_handler, CommandStart())
router.message.register(_code_handler, Command("code"))
router.message.register(_link_handler, Command("link"))
router.message.register(_panel_handler, Command("panel"))
router.message.register(_org_handler, Command("org"))
router.message.register(_neworg_handler, Command("neworg"))
router.message.register(_fallback_handler, F.text)
router.callback_query.register(_callback_handler)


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
    if settings.bots_dry_run:
        logger.info("BOTS_DRY_RUN: запуск Конфигуратора пропущен")
        return
    if not settings.telegram_config_bot_token:
        raise SystemExit("Нет TELEGRAM_CONFIG_BOT_TOKEN в .env")
    bot = Bot(token=settings.telegram_config_bot_token)
    client = EngineClient(settings.engine_base_url, settings.internal_token)
    dispatcher = build_dispatcher()
    try:
        await setup_commands(bot)
        await dispatcher.start_polling(bot, client=client, settings=settings)
    finally:
        await client.close()
        await bot.session.close()


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
