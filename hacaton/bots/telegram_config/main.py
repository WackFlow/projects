"""Telegram-бот Конфигуратор MVP: вход на сайт, верификация и подключение чатов.

Бот не хранит состояние (БД/FSM/списки в памяти): вся логика и все данные
находятся в движке и доступны через EngineClient.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import weakref
from collections.abc import Awaitable, Callable
from typing import Any

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    CallbackQuery,
    ForceReply,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bots.common.config import BotSettings, get_bot_settings
from bots.common.engine_client import EngineClient, EngineError
from bots.common.logging_config import configure_json_logging, install_request_middleware

logger = logging.getLogger(__name__)

CONFIG_COMMANDS: tuple[str, ...] = (
    "neworg",
    "start",
    "code",
    "link",
    "panel",
    "org",
    "myorgs",
    "chats",
    "status",
)
COMMAND_DESCRIPTIONS: dict[str, str] = {
    "neworg": "Подать заявку на организацию: /neworg <название>",
    "start": "Главное меню",
    "code": "Код для входа в панель",
    "link": "Подключить чат",
    "panel": "Открыть панель",
    "org": "Организации",
    "myorgs": "Мои организации и выбор активной",
    "chats": "Подключённые чаты активной организации",
    "status": "Статус организации и заявки",
}

AUTH_CONFIRM_PREFIX = "authconfirm:"
AUTH_DEEPLINK_PREFIX = "auth_"
ORG_SELECT_PREFIX = "org:select:"
ORG_RENAME_PREFIX = "org:rename:"
RENAME_PROMPT = "Новое название организации #{org_id} (1–100 символов). Ответьте на это сообщение."
SELECT_ORG = "Выберите организацию: /myorgs."
ORG_DECISION_PREFIX = "orgdecision:"
DEFAULT_MODERATOR_USERNAME = "EasyConturMod_bot"
TOKEN_RE = re.compile(r"^[A-Za-z0-9._~-]+$")
_KEEP_MARKUP = object()
ORG_STATUS_LABELS: dict[str, str] = {
    "approved": "подтверждена",
    "pending": "ожидает одобрения суперадмина",
    "rejected": "отклонена",
    "demo": "демо-доступ",
}
BTN_APPLY_ORG = "Подать заявку на организацию"
BTN_LOGIN_CODE = "Код для входа в панель"
BTN_OPEN_PANEL = "Открыть панель"
BTN_CONNECT_CHAT = "Подключить чат"
BTN_ORGANIZATIONS = "Организации"
BTN_STATUS = "Статус"
BTN_SUPERADMIN = "Панель суперадмина"

_DELIVERED_NOTIFICATION_IDS: weakref.WeakKeyDictionary[Any, set[int]] = weakref.WeakKeyDictionary()
_SECRET_BOT_TOKEN_RE = re.compile(r"(?i)(https?://api\.telegram\.org/bot)[^/\s]+")
_SECRET_BOT_TOKEN_INLINE_RE = re.compile(r"(?i)\bbot\d{6,}:[A-Za-z0-9_-]{10,}\b")
_SECRET_QUERY_TOKEN_RE = re.compile(r"(?i)(\b(?:token|auth_token|code)=)[^&\s]+")
_SECRET_BEARER_RE = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+")
_SECRET_AUTH_PREFIX_RE = re.compile(r"(?i)\bauth_[A-Za-z0-9._~-]+")
_SECRET_MAGIC_PATH_RE = re.compile(r"(?i)(/magic/)[A-Za-z0-9._~-]+")

router = Router()


def _tg_id(user: Any) -> int:
    return int(user.id)


def _identity(tg_id: int) -> str:
    digits = str(tg_id)
    suffix = digits[-4:] if len(digits) > 4 else ""
    return f"Привязанный Telegram ID: ***{suffix}"


def _org_label(org: dict[str, Any] | None) -> str:
    if not org:
        return "не выбрана"
    name = str(org.get("name") or "Организация")
    return f"{name} #{org['id']}" if org.get("id") is not None else name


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


def _can_decide_organizations(tg_id: int, settings: BotSettings) -> bool:
    """Локальная проверка актора inline-решения; движок дополнительно проверяет права."""
    return tg_id in _superadmin_ids(settings)


def _status_label(status: Any) -> str | None:
    if status is None:
        return None
    value = str(status).strip().lower()
    if not value:
        return None
    return ORG_STATUS_LABELS.get(value, value)


def _organizations_list(data: dict[str, Any]) -> list[dict[str, Any]]:
    raw = data.get("organizations")
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, dict)]


def _extract_org(data: dict[str, Any]) -> dict[str, Any] | None:
    org = data.get("org")
    if isinstance(org, dict) and org:
        return org
    organizations = _organizations_list(data)
    active_id = data.get("active_org_id")
    if "active_org_id" in data:
        if active_id is None:
            return None
        return next((item for item in organizations if item.get("id") == active_id), None)
    organization = data.get("organization")
    if isinstance(organization, dict) and organization:
        return organization
    return next((item for item in organizations if item.get("is_active")), None)


def _org_status(org: dict[str, Any] | None, data: dict[str, Any] | None = None) -> str | None:
    if org:
        status = org.get("status")
        if status:
            return str(status)
    if data:
        status = data.get("org_status") or data.get("status")
        if isinstance(status, str) and status:
            return status
    return None


def _is_approved_org(org: dict[str, Any] | None) -> bool:
    if org is None:
        return False
    status = org.get("status")
    if status is None:
        return True
    return str(status).strip().lower() == "approved"


def _is_working_org(org: dict[str, Any] | None, data: dict[str, Any] | None = None) -> bool:
    if org is None:
        return False
    status = _org_status(org, data)
    if status is None:
        return True
    return status.strip().lower() == "approved"


def _has_other_approved_membership(
    org: dict[str, Any] | None, organizations: list[dict[str, Any]]
) -> bool:
    current_id = org.get("id") if org else None
    for item in organizations:
        if current_id is not None and item.get("id") == current_id:
            continue
        if _is_approved_org(item):
            return True
    return current_id is None and any(_is_approved_org(item) for item in organizations)


def _event_chat_type(event: Any) -> str | None:
    chat = getattr(event, "chat", None)
    if chat is None:
        message = getattr(event, "message", None)
        if message is not None:
            chat = getattr(message, "chat", None)
    if chat is None:
        return None
    raw = getattr(chat, "type", None)
    if raw is None:
        return None
    return str(raw).strip().lower().split(".")[-1]


def _is_private_event(event: Any) -> bool:
    chat_type = _event_chat_type(event)
    if chat_type is None:
        # Реальный Telegram всегда присылает chat.type; тестовые заглушки без чата
        # считаем личными, чтобы не ломать прямые вызовы обработчиков.
        return True
    return chat_type == "private"


def _sanitize_error(detail: Any, settings: BotSettings | None = None) -> str:
    value = str(detail or "").strip() or "не выполнено"
    if settings is not None:
        for secret in (
            getattr(settings, "telegram_config_bot_token", ""),
            getattr(settings, "telegram_moderator_bot_token", ""),
            getattr(settings, "telegram_support_bot_token", ""),
            getattr(settings, "internal_token", ""),
        ):
            if isinstance(secret, str) and len(secret) >= 6:
                value = value.replace(secret, "***")
    value = _SECRET_BOT_TOKEN_RE.sub(r"\1***", value)
    value = _SECRET_BOT_TOKEN_INLINE_RE.sub("bot***", value)
    value = _SECRET_QUERY_TOKEN_RE.sub(r"\1***", value)
    value = _SECRET_BEARER_RE.sub(r"\1***", value)
    value = _SECRET_AUTH_PREFIX_RE.sub("auth_***", value)
    value = _SECRET_MAGIC_PATH_RE.sub(r"\1***", value)
    return value


def _main_keyboard_for_user(
    tg_id: int, settings: BotSettings, data: dict[str, Any]
) -> InlineKeyboardMarkup:
    org = _extract_org(data)
    organizations = _organizations_list(data)
    working = _is_working_org(org, data)
    rows: list[list[InlineKeyboardButton]] = []
    if not working:
        rows.append([InlineKeyboardButton(text=BTN_APPLY_ORG, callback_data="cfg:neworg")])
    rows.append([InlineKeyboardButton(text=BTN_LOGIN_CODE, callback_data="cfg:code")])
    if working:
        rows.append([InlineKeyboardButton(text=BTN_CONNECT_CHAT, callback_data="cfg:connect")])
    panel_row = [InlineKeyboardButton(text=BTN_OPEN_PANEL, callback_data="cfg:panel")]
    if working or _has_other_approved_membership(org, organizations):
        panel_row.append(InlineKeyboardButton(text=BTN_ORGANIZATIONS, callback_data="cfg:org"))
    rows.append(panel_row)
    rows.append([InlineKeyboardButton(text=BTN_STATUS, callback_data="cfg:status")])
    superadmin_url = _superadmin_url(settings, data)
    if _is_superadmin(tg_id, settings, data) and superadmin_url:
        rows.append(
            [
                InlineKeyboardButton(
                    text=BTN_SUPERADMIN,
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
    edit_text: Callable[..., Awaitable[object]] | None = getattr(message, "edit_text", None)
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
            if "message is not modified" in str(exc).lower():
                return
            logger.info("Не удалось отредактировать сообщение: %s", _sanitize_error(exc))
    answer_kwargs: dict[str, Any] = {}
    if reply_markup is not _KEEP_MARKUP:
        answer_kwargs["reply_markup"] = reply_markup
    if parse_mode is not None:
        answer_kwargs["parse_mode"] = parse_mode
    await message.answer(text, **answer_kwargs)


async def _answer_callback(callback: Any, text: str | None = None, *, alert: bool = False) -> None:
    with contextlib.suppress(Exception):
        if text is not None and alert:
            await callback.answer(text, show_alert=True)
        elif text is not None:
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
    if not _is_private_event(message):
        return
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
        await message.answer(f"Не удалось запустить Конфигуратор: {_sanitize_error(exc, settings)}")
        return
    brand = _brand(settings, data)
    org = _extract_org(data)
    superadmin = _is_superadmin(tg_id, settings, data)
    superadmin_url = _superadmin_url(settings, data)
    working = _is_working_org(org, data)

    lines = [f"Добро пожаловать в {brand}!"]
    if superadmin:
        lines.append("Суперадмин платформы")
    lines.append("")
    lines.append(_identity(tg_id))
    lines.append(f"Организация: {_org_label(org)}")
    if org is None and _organizations_list(data):
        lines.append(SELECT_ORG)
    elif org is None:
        lines.append(
            "Чтобы начать, подайте заявку на организацию командой /neworg <название> "
            "или нажмите кнопку ниже."
        )
    status = _org_status(org, data) if org else None
    if status:
        lines.append(f"Статус: {_status_label(status)}")
        if status.lower() == "pending":
            lines.append("Заявка ожидает решения суперадмина; вы получите уведомление.")
        elif status.lower() == "rejected":
            lines.append("Заявка отклонена. Можно подать новую заявку: /neworg <название>.")
    elif org is not None and data.get("approval_required"):
        lines.append("Статус: ожидает одобрения суперадмина")
    role = data.get("role")
    if org and role:
        lines.append(f"Роль: {role}")
    if superadmin and superadmin_url:
        lines.append(f"Панель суперадмина: {superadmin_url}")
    command_lines = [
        "",
        "Выберите действие в меню ниже или используйте команды:",
        "/neworg <название> — подать заявку на организацию",
        "/code — код для входа в панель",
        "/panel — открыть панель",
        "/org или /myorgs — выбрать организацию",
        "/status — статус заявки",
    ]
    if working:
        command_lines.insert(2, "/link — подключить чат")
        command_lines.insert(3, "/chats — проверить подключение чатов")
    lines.extend(command_lines)
    await message.answer(
        "\n".join(lines),
        reply_markup=_main_keyboard_for_user(tg_id, settings, data),
    )


async def _send_auth_confirmation(message: Any, settings: BotSettings, token: str) -> None:
    if not _is_private_event(message):
        return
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
                    text="Подтвердить вход / верификацию",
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


def _login_actor(message: Any, actor: Any) -> Any:
    # A callback's message was written by the bot, not by the person clicking it.
    user = actor if actor is not None else getattr(message, "from_user", None)
    if (
        _event_chat_type(message) != "private"
        or user is None
        or getattr(user, "is_bot", False)
        or getattr(user, "id", 0) <= 0
        or getattr(message.chat, "id", None) != user.id
    ):
        return None
    return user


async def handle_code(
    message: Any, client: EngineClient, settings: BotSettings, *, actor: Any = None
) -> None:
    user = _login_actor(message, actor)
    if user is None:
        return
    tg_id = _tg_id(user)
    try:
        data = await client.issue_auth_code(tg_id, _username(user), _full_name(user))
    except EngineError as exc:
        await message.answer(f"Не удалось получить код для входа: {_sanitize_error(exc, settings)}")
        return
    code = str(data.get("code") or "").strip()
    if not code:
        await message.answer("Движок не вернул код для входа. Попробуйте позже.")
        return
    brand = _brand(settings, data)
    await message.answer(
        f"Код для входа в панель {brand}: <b>{code}</b>\n\n"
        "Код действует 5 минут, одноразовый; введите его на сайте для входа "
        "или привязки Telegram.",
        parse_mode="HTML",
    )


async def handle_link(
    message: Any, client: EngineClient, settings: BotSettings, *, actor: Any = None
) -> None:
    if not _is_private_event(message):
        return
    user = actor or getattr(message, "from_user", None)
    if user is None:
        return
    tg_id = _tg_id(user)
    try:
        data = await client.config_chat_link_code(tg_id)
    except EngineError as exc:
        await message.answer(
            f"Не удалось создать код для подключения чата: {_sanitize_error(exc, settings)}\n"
            f"{SELECT_ORG} Проверьте статус: /status."
        )
        return
    code = str(data.get("code") or "").strip()
    moderator = _moderator_username(settings, data)
    command_hint = str(data.get("command_hint") or (f"/link {code}" if code else "/link CODE"))
    if code and "/link" in command_hint and code not in command_hint:
        command_hint = f"/link {code}"
    deep_link = data.get("deep_link")
    lines = ["Подключение чата", _identity(tg_id)]
    if code:
        lines.append(f"\nКод: <code>{code}</code>")
    if deep_link:
        lines.append(f"Ссылка для добавления бота: {deep_link}")
    lines.append(
        f"\nДобавьте {moderator} администратором в супергруппу "
        "(права удалять сообщения и ограничивать участников). Затем администратор чата "
        f"должен отправить в этой группе <code>{command_hint}</code>."
    )
    lines.append("Код одноразовый и действует ограниченное время.")
    lines.append("Добавление бота само по себе не подключает чат. Проверьте привязку: /chats.")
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


async def handle_panel(
    message: Any, client: EngineClient, settings: BotSettings, *, actor: Any = None
) -> None:
    user = _login_actor(message, actor)
    if user is None:
        return
    tg_id = _tg_id(user)
    try:
        data = await client.config_magic_link(tg_id)
    except EngineError as exc:
        await message.answer(
            f"Не удалось создать ссылку для входа в панель: {_sanitize_error(exc, settings)}"
        )
        return
    link = _panel_link_from(data)
    if not link:
        await message.answer("Движок не вернул ссылку для входа в панель. Попробуйте позже.")
        return
    await message.answer(
        f"{_identity(tg_id)}\nОдноразовая ссылка для входа в панель (действует 5 минут):\n{link}",
        disable_web_page_preview=True,
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text=BTN_OPEN_PANEL, url=link)]]
        ),
    )


async def handle_chats(message: Any, client: EngineClient, settings: BotSettings) -> None:
    user = getattr(message, "from_user", None)
    if not _is_private_event(message) or user is None:
        return
    tg_id = _tg_id(user)
    try:
        data = await client.config_chats(tg_id)
    except EngineError as exc:
        if exc.status_code == 404:
            await message.answer(f"Нет активной организации. {SELECT_ORG}")
        else:
            await message.answer("Не удалось загрузить чаты. Проверьте доступ: /status.")
        return
    org = _extract_org(data)
    if not org:
        await message.answer(SELECT_ORG)
        return
    chats = data.get("chats") or []
    lines = [_identity(tg_id), f"Организация: {_org_label(org)}", f"Подключено чатов: {len(chats)}"]
    for chat in chats:
        title = chat.get("title") or f"Чат #{chat['id']}"
        line = f"• {title} ({chat['platform']}) — {chat['mode']}"
        if len("\n".join(lines)) + len(line) > 3900:
            lines.append("Полный список: /panel.")
            break
        lines.append(line)
    if not chats:
        lines.append("Подключённых чатов пока нет.")
    if _is_approved_org(org):
        lines.append("Подключить Telegram-чат: /link.")
    lines.append("Сменить организацию: /myorgs.")
    await message.answer("\n".join(lines))


def _format_organizations(data: dict[str, Any], tg_id: int) -> tuple[str, InlineKeyboardMarkup]:
    organizations = _organizations_list(data)
    current_org = _extract_org(data)
    active_id = current_org.get("id") if current_org else None
    current_status = _org_status(current_org, data) if current_org else None
    lines = ["Организации", _identity(tg_id)]
    lines.append(f"Текущая организация: {_org_label(current_org)}")
    if not current_org and organizations:
        lines.append("Выберите организацию кнопкой ниже.")
    if current_status:
        lines.append(f"Статус: {_status_label(current_status)}")
    if not organizations:
        lines.append("Организаций пока нет. Подайте первую заявку.")
    buttons: list[list[InlineKeyboardButton]] = []
    if organizations:
        lines.append("")
        for org in organizations:
            org_id = org.get("id")
            name = _org_label(org)
            is_active = active_id is not None and org_id == active_id
            status_text = _status_label(org.get("status"))
            mark = "• "
            suffix = " — активная" if is_active else ""
            status_suffix = f" ({status_text})" if status_text else ""
            lines.append(f"{mark}{name}{suffix}{status_suffix}")
            if org_id is not None:
                button_text = f"#{org_id} {org.get('name') or 'Организация'}"
                button_text += f"{' (активная)' if is_active else ''}{status_suffix}"
                buttons.append(
                    [
                        InlineKeyboardButton(
                            text=button_text[:60],
                            callback_data=f"{ORG_SELECT_PREFIX}{org_id}",
                        )
                    ]
                )
    lines.append("")
    lines.append("Подать заявку на организацию: /neworg <название>")
    lines.append("Проверить статус: /status")
    buttons.append([InlineKeyboardButton(text=BTN_APPLY_ORG, callback_data="cfg:neworg")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons)


async def _send_organizations(
    message: Any, client: EngineClient, user: Any, settings: BotSettings | None = None
) -> None:
    if not _is_private_event(message):
        return
    tg_id = _tg_id(user)
    try:
        data = await client.config_organizations(tg_id)
    except EngineError as exc:
        await message.answer(f"Не удалось загрузить организации: {_sanitize_error(exc, settings)}")
        return
    text, keyboard = _format_organizations(data, tg_id)
    await message.answer(text, reply_markup=keyboard)


async def handle_org(message: Any, client: EngineClient, settings: BotSettings) -> None:
    if not _is_private_event(message):
        return
    user = getattr(message, "from_user", None)
    if user is None:
        return
    await _send_organizations(message, client, user, settings)


def _format_status(data: dict[str, Any]) -> str:
    organizations = _organizations_list(data)
    org = _extract_org(data)
    if org is None:
        if organizations:
            return f"Статус\nОрганизация: не выбрана\n{SELECT_ORG}"
        return (
            "Статус\n"
            "Организация: не выбрана\n"
            "Организация ещё не создана. Подайте заявку командой /neworg <название>."
        )
    name = _org_label(org)
    status = _org_status(org, data)
    lines = ["Статус", f"Организация: {name}"]
    if status:
        lines.append(f"Статус: {_status_label(status)}")
        normalized = status.lower()
        if normalized == "pending":
            lines.append(
                "Заявка ожидает решения суперадмина. После одобрения вы получите уведомление."
            )
        elif normalized == "approved":
            lines.append("Организация подтверждена. Подключить чат: /link. Проверить: /chats.")
        elif normalized == "rejected":
            lines.append("Заявка отклонена. Можно подать новую заявку: /neworg <название>.")
    role = org.get("role")
    if not role:
        for item in organizations:
            if item.get("id") == org.get("id"):
                role = item.get("role")
                break
    if role:
        lines.append(f"Роль: {role}")
    if len(organizations) > 1:
        lines.append(f"Организаций в аккаунте: {len(organizations)}")
    lines.append("Управление организациями: /org")
    return "\n".join(lines)


async def handle_status(
    message: Any, client: EngineClient, settings: BotSettings, *, actor: Any = None
) -> None:
    if not _is_private_event(message):
        return
    user = actor or getattr(message, "from_user", None)
    if user is None:
        return
    tg_id = _tg_id(user)
    try:
        data = await client.config_organizations(tg_id)
    except EngineError as exc:
        await message.answer(f"Не удалось загрузить статус: {_sanitize_error(exc, settings)}")
        return
    await message.answer(
        f"{_identity(tg_id)}\n{_format_status(data)}\n"
        "Для привязки Telegram к аккаунту панели получите /code и введите его на сайте."
    )


async def handle_neworg(message: Any, client: EngineClient, settings: BotSettings) -> None:
    if not _is_private_event(message):
        return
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
        await message.answer(f"Не удалось создать организацию: {_sanitize_error(exc, settings)}")
        return
    org = data["org"] if isinstance(data.get("org"), dict) else {}
    if not org and isinstance(data.get("organization"), dict):
        org = data["organization"]
    created_name = _org_label({**org, "name": org.get("name") or data.get("name") or name})
    status = _org_status(org or None, data)
    status_text = _status_label(status) or "ожидает одобрения суперадмина"
    lines = [f"Организация «{created_name}» создана.", f"Статус: {status_text}."]
    if status is None or status.lower() == "pending":
        lines.append(
            "Заявка отправлена суперадмину; после решения вы получите уведомление. "
            "Проверить статус: /status."
        )
    else:
        lines.append("Список организаций и переключение: /org")
    await message.answer("\n".join(lines))


def _auth_success_text(data: dict[str, Any]) -> str:
    purpose = str(data.get("purpose") or data.get("kind") or "").lower()
    if "link" in purpose or "bind" in purpose or "verify" in purpose:
        return "Готово: привязка Telegram подтверждена. Вернитесь на сайт."
    if "login" in purpose or "auth" in purpose or "signin" in purpose:
        return "Готово: вход на сайт подтверждён. Вернитесь на сайт."
    return "Готово: вход/привязка Telegram подтверждены. Вернитесь на сайт."


async def _handle_auth_confirm(
    callback: Any, client: EngineClient, token: str, settings: BotSettings | None = None
) -> None:
    if not _is_private_event(callback):
        return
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
            f"Не удалось подтвердить вход / верификацию: {_sanitize_error(exc, settings)}\n"
            "Ссылка могла истечь, уже быть использована или относиться к другому аккаунту. "
            "Запросите новую ссылку на сайте."
        )
        if message is not None:
            await _edit_or_answer(message, text, reply_markup=None)
        return
    text = _auth_success_text(result if isinstance(result, dict) else {})
    if message is not None:
        await _edit_or_answer(message, text, reply_markup=None)


def _org_card(data: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    org = data["org"]
    lines = [f"{_org_label(org)} — активная", f"Статус: {_status_label(org.get('status'))}"]
    if org.get("role"):
        role = {"owner": "владелец", "admin": "администратор", "viewer": "наблюдатель"}
        lines.append(f"Ваша роль: {role.get(org['role'], org['role'])}")
    buttons = []
    if "chats_count" in data:
        lines.extend(["", f"Подключено чатов: {data['chats_count']}"])
        recent = data["recent_chats"]
        for chat in recent:
            title = " ".join((chat.get("title") or f"Чат #{chat['id']}").split())
            lines.append(f"• {title} ({chat['platform']})")
        if data["chats_count"] > len(recent):
            lines.append("Все чаты: /chats")
        if data.get("can_rename"):
            buttons.append(
                [
                    InlineKeyboardButton(
                        text="Переименовать", callback_data=f"{ORG_RENAME_PREFIX}{org['id']}"
                    )
                ]
            )
    elif _is_approved_org(org):
        lines.append("Чаты активной организации: /chats")
    if _is_approved_org(org) and not org.get("is_demo"):
        lines.append("Подключить чат: /link")
        buttons.append([InlineKeyboardButton(text=BTN_OPEN_PANEL, callback_data="cfg:panel")])
    buttons.append([InlineKeyboardButton(text="К списку организаций", callback_data="org:list")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons)


async def _handle_org_select(
    callback: Any,
    client: EngineClient,
    org_id: int,
    settings: BotSettings | None = None,
) -> None:
    if not _is_private_event(callback):
        return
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
                f"Не удалось выбрать организацию: {_sanitize_error(exc, settings)}",
            )
        return
    if message is None:
        return
    text, keyboard = _org_card(result)
    await _edit_or_answer(message, text, reply_markup=keyboard)


async def _rename_reply(message: Any, client: EngineClient, settings: BotSettings) -> bool:
    reply = getattr(message, "reply_to_message", None)
    sender = getattr(message, "from_user", None)
    if not reply or not sender or getattr(sender, "is_bot", False):
        return False
    if not reply.from_user or reply.from_user.id != message.bot.id or message.chat.id != sender.id:
        return False
    prompt = reply.text or ""
    match = re.search(r"#([1-9][0-9]{0,9})", prompt)
    if not match or prompt != RENAME_PROMPT.format(org_id=match[1]):
        return False
    name = message.text.strip()
    if not 1 <= len(name) <= 100 or not name.isprintable() or name.startswith("/"):
        await message.answer("Ответьте на запрос названием в одну строку (1–100 символов).")
        return True
    try:
        result = await client.config_rename_organization(sender.id, int(match[1]), name)
    except EngineError as exc:
        await message.answer(
            f"Не удалось переименовать организацию: {_sanitize_error(exc, settings)}"
        )
        return True
    text, keyboard = _org_card(result)
    await message.answer(f"Название сохранено.\n{text}", reply_markup=keyboard)
    return True


def _callback_message_text(message: Any) -> str:
    for attr in ("text", "caption"):
        value = getattr(message, attr, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _decision_note(original: str, note: str) -> str:
    if not original:
        return note
    if note in original:
        return original
    return f"{original[:3500]}\n\n{note}"


def _decision_result_line(org_id: int, decision: str, data: dict[str, Any]) -> str:
    org = data.get("org") if isinstance(data.get("org"), dict) else None
    if org is None and isinstance(data.get("organization"), dict):
        org = data["organization"]
    org_name = ""
    if org:
        org_name = str(org.get("name") or "")
    if not org_name:
        org_name = str(data.get("org_name") or data.get("name") or "")
    raw_status = str(data.get("status") or data.get("decision_status") or "").lower()
    if raw_status in {"approved", "rejected"}:
        effective = raw_status
    else:
        effective = "approved" if decision == "approve" else "rejected"
    label = "одобрена" if effective == "approved" else "отклонена"
    backend_message = str(data.get("message") or "").strip()
    if backend_message:
        if org_name:
            return f"{backend_message}: «{org_name}» #{org_id}."
        return f"{backend_message}."
    target = f"Организация «{org_name}» #{org_id}" if org_name else f"Заявка организации #{org_id}"
    return f"Решение принято: {target} {label}."


async def _call_org_decision(
    client: EngineClient, org_id: int, telegram_id: int, decision: str
) -> dict[str, Any]:
    method: Callable[[int, int, str], Awaitable[object]] | None = getattr(
        client, "config_organization_decision", None
    )
    if not callable(method):
        method = getattr(client, "decide_organization", None)
    if not callable(method):
        raise EngineError("Движок не поддерживает решение по организациям")
    result = await method(org_id, telegram_id, decision)
    return result if isinstance(result, dict) else {}


async def _handle_org_decision(
    callback: Any,
    client: EngineClient,
    settings: BotSettings,
    org_id: int,
    decision: str,
) -> None:
    if not _is_private_event(callback):
        return
    user = getattr(callback, "from_user", None)
    if user is None:
        await _answer_callback(callback)
        return
    tg_id = _tg_id(user)
    message = getattr(callback, "message", None)
    if not _can_decide_organizations(tg_id, settings):
        await _answer_callback(callback, "Недостаточно прав", alert=True)
        return
    original = _callback_message_text(message)
    try:
        result = await _call_org_decision(client, org_id, tg_id, decision)
    except EngineError as exc:
        detail = _sanitize_error(exc, settings)
        status_code = getattr(exc, "status_code", None)
        if status_code in {400, 403, 404, 409, 410}:
            if status_code == 403:
                note = f"Недостаточно прав для решения заявки: {detail}"
            elif status_code == 409:
                note = detail if "рассмотрена" in detail else f"Заявка уже рассмотрена: {detail}"
            elif status_code == 404:
                note = f"Заявка не найдена: {detail}"
            else:
                note = f"Не удалось применить решение: {detail}"
            if message is not None:
                await _edit_or_answer(
                    message,
                    _decision_note(original, note),
                    reply_markup=None,
                )
            await _answer_callback(
                callback,
                "Заявка уже рассмотрена" if status_code == 409 else "Ошибка",
                alert=status_code not in {409, 410},
            )
            return
        note = f"Не удалось применить решение: {detail}. Попробуйте ещё раз."
        if message is not None:
            await _edit_or_answer(message, _decision_note(original, note))
        await _answer_callback(callback, "Ошибка", alert=True)
        return
    if result.get("ok") is False:
        detail = _sanitize_error(
            result.get("detail") or result.get("error") or "не выполнено", settings
        )
        note = f"Не удалось применить решение: {detail}"
        if message is not None:
            await _edit_or_answer(message, _decision_note(original, note))
        await _answer_callback(callback, "Ошибка", alert=True)
        return
    note = _decision_result_line(org_id, decision, result)
    if message is not None:
        await _edit_or_answer(
            message,
            _decision_note(original, note),
            reply_markup=None,
        )
    await _answer_callback(callback, "Готово")


async def handle_callback(
    callback: CallbackQuery, client: EngineClient, settings: BotSettings
) -> None:
    if not _is_private_event(callback):
        return
    user = getattr(callback, "from_user", None)
    if user is None or getattr(user, "is_bot", False):
        await _answer_callback(callback)
        return
    data = getattr(callback, "data", None) or ""
    message = getattr(callback, "message", None)

    if data.startswith(AUTH_CONFIRM_PREFIX):
        token = data[len(AUTH_CONFIRM_PREFIX) :].strip()
        await _handle_auth_confirm(callback, client, token, settings)
        return

    if data.startswith(ORG_DECISION_PREFIX):
        raw = data[len(ORG_DECISION_PREFIX) :]
        parts = raw.split(":")
        if (
            len(parts) != 2
            or not parts[0].isdigit()
            or int(parts[0]) <= 0
            or parts[1] not in {"approve", "reject"}
        ):
            await _answer_callback(callback, "Некорректное действие", alert=True)
            return
        await _handle_org_decision(callback, client, settings, int(parts[0]), parts[1])
        return

    if data == "org:list" or data.startswith((ORG_SELECT_PREFIX, ORG_RENAME_PREFIX)):
        if message is None or message.chat.id != user.id:
            await _answer_callback(callback)
            return
        if data == "org:list":
            await _answer_callback(callback)
            try:
                result = await client.config_organizations(user.id)
            except EngineError:
                await message.answer("Не удалось загрузить организации. Повторите /myorgs.")
                return
            text, keyboard = _format_organizations(result, user.id)
            await _edit_or_answer(message, text, reply_markup=keyboard)
            return
        raw_id = data.split(":", 2)[2]
        if not re.fullmatch(r"[1-9][0-9]{0,9}", raw_id) or int(raw_id) > 2147483647:
            await _answer_callback(callback, "Некорректная организация")
            return
        if data.startswith(ORG_RENAME_PREFIX):
            await _answer_callback(callback)
            await message.answer(
                RENAME_PROMPT.format(org_id=raw_id),
                reply_markup=ForceReply(input_field_placeholder="Новое название"),
            )
            return
        await _handle_org_select(callback, client, int(raw_id), settings)
        return

    if data == "cfg:code":
        await _answer_callback(callback)
        if message is not None:
            await handle_code(message, client, settings, actor=user)
        return

    if data == "cfg:connect":
        await _answer_callback(callback)
        if message is not None:
            await handle_link(message, client, settings, actor=user)
        return

    if data == "cfg:panel":
        await _answer_callback(callback)
        if message is not None:
            await handle_panel(message, client, settings, actor=user)
        return

    if data == "cfg:org":
        await _answer_callback(callback)
        if message is not None:
            await _send_organizations(message, client, user, settings)
        return

    if data == "cfg:status":
        await _answer_callback(callback)
        if message is not None:
            await handle_status(message, client, settings, actor=user)
        return

    if data == "cfg:neworg":
        await _answer_callback(callback)
        if message is not None:
            await message.answer(
                "Чтобы подать заявку на организацию, отправьте команду:\n"
                "/neworg <название>\n\nНазвание — до 100 символов.\n"
                "Проверить статус заявки: /status"
            )
        return

    await _answer_callback(callback)


async def handle_fallback(message: Any, client: EngineClient, settings: BotSettings) -> None:
    if not _is_private_event(message):
        return
    user = getattr(message, "from_user", None)
    if user is None:
        return
    if await _rename_reply(message, client, settings):
        return
    await message.answer(
        "Команды: /neworg <название>, /start, /code, /panel, /org, /myorgs, /status, /chats"
    )


def _notification_markup(buttons: Any) -> InlineKeyboardMarkup | None:
    if not isinstance(buttons, list):
        return None
    rows: list[list[InlineKeyboardButton]] = []
    for row in buttons:
        if not isinstance(row, list):
            continue
        built: list[InlineKeyboardButton] = []
        for raw in row:
            if not isinstance(raw, dict):
                continue
            text = raw.get("text")
            if not text:
                continue
            callback_data = raw.get("callback_data")
            url = raw.get("url")
            if callback_data:
                encoded = str(callback_data).encode("utf-8")
                if len(encoded) > 64:
                    logger.warning("Пропущена кнопка уведомления: callback_data > 64 байт")
                    continue
                built.append(
                    InlineKeyboardButton(
                        text=str(text)[:64],
                        callback_data=str(callback_data),
                    )
                )
            elif url:
                built.append(InlineKeyboardButton(text=str(text)[:64], url=str(url)))
        if built:
            rows.append(built)
    return InlineKeyboardMarkup(inline_keyboard=rows) if rows else None


async def _report_notification_result(
    client: Any, notification_id: int, *, ok: bool, error: str = ""
) -> None:
    reporter: Callable[..., Awaitable[object]] | None = getattr(client, "notification_result", None)
    if not callable(reporter):
        return
    try:
        await reporter(notification_id, ok=ok, error=error)
    except TypeError:
        await reporter(notification_id, ok, error)


async def deliver_pending_notifications(bot: Bot, client: EngineClient, *, limit: int = 50) -> int:
    """Доставляет pending-уведомления из outbox движка через токен Конфигуратора."""
    fetcher: Callable[..., Awaitable[object]] | None = getattr(
        client, "notifications_pending", None
    )
    if not callable(fetcher):
        return 0
    try:
        data = await fetcher(limit=limit)
    except Exception as exc:
        logger.debug("Не удалось получить очередь уведомлений: %s", _sanitize_error(exc))
        return 0
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return 0
    try:
        sent_ids = _DELIVERED_NOTIFICATION_IDS.setdefault(client, set())
    except TypeError:
        sent_ids = set()
    delivered = 0
    seen_ids: set[int] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        notification_id = item.get("id")
        telegram_id = item.get("telegram_id")
        text = str(item.get("text") or "")
        if not isinstance(notification_id, int) or not isinstance(telegram_id, int) or not text:
            continue
        if notification_id in seen_ids:
            continue
        seen_ids.add(notification_id)
        if notification_id in sent_ids:
            with contextlib.suppress(Exception):
                await _report_notification_result(client, notification_id, ok=True)
            continue
        markup = _notification_markup(item.get("buttons"))
        send_kwargs: dict[str, Any] = {}
        if markup is not None:
            send_kwargs["reply_markup"] = markup
        try:
            await bot.send_message(chat_id=telegram_id, text=text[:4096], **send_kwargs)
        except Exception as exc:
            error = _sanitize_error(exc)[:500]
            logger.info("Не удалось отправить уведомление %s: %s", notification_id, error)
            with contextlib.suppress(Exception):
                await _report_notification_result(client, notification_id, ok=False, error=error)
            continue
        sent_ids.add(notification_id)
        delivered += 1
        with contextlib.suppress(Exception):
            await _report_notification_result(client, notification_id, ok=True)
    return delivered


async def notifications_loop(bot: Bot, client: EngineClient) -> None:
    while True:
        try:
            await deliver_pending_notifications(bot, client)
        except Exception as exc:
            logger.warning("Ошибка цикла доставки уведомлений: %s", _sanitize_error(exc))
        await asyncio.sleep(2.0)


async def setup_commands(bot: Bot) -> None:
    from aiogram.types import BotCommand

    commands = [
        BotCommand(command=name, description=COMMAND_DESCRIPTIONS[name]) for name in CONFIG_COMMANDS
    ]
    try:
        await bot.set_my_commands(commands)
    except Exception as exc:
        logger.info("Не удалось установить меню команд: %s", _sanitize_error(exc))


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


async def _status_handler(message: Message, client: EngineClient, settings: BotSettings) -> None:
    await handle_status(message, client, settings)


async def _neworg_handler(message: Message, client: EngineClient, settings: BotSettings) -> None:
    await handle_neworg(message, client, settings)


async def _callback_handler(
    callback: CallbackQuery, client: EngineClient, settings: BotSettings
) -> None:
    await handle_callback(callback, client, settings)


async def _fallback_handler(message: Message, client: EngineClient, settings: BotSettings) -> None:
    await handle_fallback(message, client, settings)


router.message.register(_start_handler, CommandStart(), F.chat.type == "private")
router.message.register(_code_handler, Command("code"), F.chat.type == "private")
router.message.register(_link_handler, Command("link"), F.chat.type == "private")
router.message.register(_panel_handler, Command("panel"), F.chat.type == "private")
router.message.register(_org_handler, Command("org", "myorgs"), F.chat.type == "private")
router.message.register(handle_chats, Command("chats"), F.chat.type == "private")
router.message.register(_status_handler, Command("status"), F.chat.type == "private")
router.message.register(_neworg_handler, Command("neworg"), F.chat.type == "private")
router.message.register(_fallback_handler, F.text, F.chat.type == "private")
router.callback_query.register(_callback_handler, F.message.chat.type == "private")


def build_dispatcher() -> Dispatcher:
    dispatcher = Dispatcher()
    if getattr(router, "parent_router", None) is not None:
        router._parent_router = None
    dispatcher.include_router(router)
    install_request_middleware(dispatcher)
    return dispatcher


async def run() -> None:
    configure_json_logging()
    settings = get_bot_settings()
    if settings.bots_dry_run:
        logger.info("BOTS_DRY_RUN: запуск Конфигуратора пропущен")
        return
    if not settings.telegram_config_bot_token:
        raise SystemExit("Нет TELEGRAM_CONFIG_BOT_TOKEN в .env")
    bot = Bot(token=settings.telegram_config_bot_token)
    client = EngineClient(settings.engine_base_url, settings.internal_token)
    dispatcher = build_dispatcher()
    notifications_task = asyncio.create_task(notifications_loop(bot, client))
    try:
        await setup_commands(bot)
        await dispatcher.start_polling(bot, client=client, settings=settings)
    finally:
        notifications_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await notifications_task
        await client.close()
        await bot.session.close()


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
