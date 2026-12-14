"""Telegram-маппинг событий и исполнитель действий (aiogram 3)."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any

logger = logging.getLogger(__name__)


def _tg_id(value: Any) -> int | str:
    if isinstance(value, int):
        return value
    text = str(value)
    try:
        return int(text)
    except ValueError:
        return text


def _full_name(user: Any) -> str | None:
    if user is None:
        return None
    full_name = getattr(user, "full_name", None)
    if full_name:
        return str(full_name)
    parts = [getattr(user, "first_name", None), getattr(user, "last_name", None)]
    joined = " ".join(str(p) for p in parts if p)
    return joined or getattr(user, "username", None)


def user_to_dict(user: Any, *, is_admin: bool = False) -> dict[str, Any] | None:
    if user is None:
        return None
    return {
        "id": str(user.id),
        "username": getattr(user, "username", None),
        "name": _full_name(user),
        "is_admin": bool(is_admin),
        "is_bot": bool(getattr(user, "is_bot", False)),
    }


def chat_to_dict(chat: Any) -> dict[str, Any]:
    title = getattr(chat, "title", None) or getattr(chat, "username", None) or _full_name(chat)
    return {"platform": "telegram", "external_id": str(chat.id), "title": title}


def extract_urls(message: Any) -> list[str]:
    text = getattr(message, "text", None) or getattr(message, "caption", None) or ""
    urls: list[str] = []
    for entity in (
        getattr(message, "entities", None) or getattr(message, "caption_entities", None) or []
    ):
        entity_type = getattr(entity, "type", None)
        url = getattr(entity, "url", None)
        if entity_type == "text_link" and url:
            urls.append(str(url))
        elif entity_type == "url" and text:
            offset = int(getattr(entity, "offset", 0))
            length = int(getattr(entity, "length", 0))
            fragment = text[offset : offset + length].strip()
            if fragment:
                urls.append(fragment)
    return urls


def _forwarded_from(message: Any) -> str | None:
    origin = getattr(message, "forward_origin", None)
    if origin is not None:
        sender_user = getattr(origin, "sender_user", None)
        sender_chat = getattr(origin, "sender_chat", None)
        chat = getattr(origin, "chat", None)
        for candidate in (sender_user, sender_chat, chat):
            username = getattr(candidate, "username", None)
            if username:
                return str(username)
            title = getattr(candidate, "title", None)
            if title:
                return str(title)
        sender_name = getattr(origin, "sender_user_name", None)
        if sender_name:
            return str(sender_name)
    forward_chat = getattr(message, "forward_from_chat", None)
    if forward_chat is not None:
        return str(
            getattr(forward_chat, "username", None) or getattr(forward_chat, "title", "") or ""
        )
    forward_user = getattr(message, "forward_from", None)
    if forward_user is not None:
        return str(getattr(forward_user, "username", None) or _full_name(forward_user) or "")
    sender_name = getattr(message, "forward_sender_name", None)
    return str(sender_name) if sender_name else None


def message_to_event(
    message: Any,
    *,
    event_type: str = "message",
    is_admin: bool = False,
    author_is_bot: bool = False,
) -> dict[str, Any] | None:
    chat = getattr(message, "chat", None)
    from_user = getattr(message, "from_user", None)
    if chat is None:
        return None
    if from_user is None:
        sender_chat = getattr(message, "sender_chat", None)
        if sender_chat is None:
            return None
        user = {
            "id": str(sender_chat.id),
            "username": getattr(sender_chat, "username", None),
            "name": getattr(sender_chat, "title", None),
            "is_admin": is_admin,
            "is_bot": author_is_bot,
        }
    else:
        if bool(getattr(from_user, "is_bot", False)) and not author_is_bot:
            return None
        user = user_to_dict(from_user, is_admin=is_admin)
        if user is None:
            return None
    reply = getattr(message, "reply_to_message", None)
    reply_to_id = str(reply.message_id) if reply is not None else None
    reply_author = (
        reply.from_user.id if reply is not None and getattr(reply, "from_user", None) else None
    )
    text = getattr(message, "text", None) or getattr(message, "caption", None) or ""
    return {
        "type": event_type,
        "platform": "telegram",
        "chat": chat_to_dict(chat),
        "user": user,
        "message": {
            "id": str(getattr(message, "message_id", "")),
            "text": text,
            "urls": extract_urls(message),
            "reply_to_id": reply_to_id,
            "is_forwarded": _forwarded_from(message) is not None,
            "forwarded_from": _forwarded_from(message),
            "author_id": str(reply_author) if reply_author else None,
        },
    }


def join_events_from_message(message: Any) -> list[dict[str, Any]]:
    chat = getattr(message, "chat", None)
    if chat is None:
        return []
    events: list[dict[str, Any]] = []
    for member in getattr(message, "new_chat_members", None) or []:
        if bool(getattr(member, "is_bot", False)):
            continue
        events.append(
            {
                "type": "join",
                "platform": "telegram",
                "chat": chat_to_dict(chat),
                "user": user_to_dict(member) or {"id": str(member.id)},
            }
        )
    return events


def leave_event_from_message(message: Any) -> dict[str, Any] | None:
    chat = getattr(message, "chat", None)
    left = getattr(message, "left_chat_member", None)
    if chat is None or left is None:
        return None
    if bool(getattr(left, "is_bot", False)):
        return None
    user = user_to_dict(left)
    if user is None:
        return None
    return {"type": "leave", "platform": "telegram", "chat": chat_to_dict(chat), "user": user}


def callback_to_event(callback_query: Any, *, is_admin: bool = False) -> dict[str, Any] | None:
    message = getattr(callback_query, "message", None)
    chat = getattr(message, "chat", None) if message is not None else None
    from_user = getattr(callback_query, "from_user", None)
    if chat is None or from_user is None:
        return None
    user = user_to_dict(from_user, is_admin=is_admin)
    if user is None:
        return None
    return {
        "type": "callback",
        "platform": "telegram",
        "chat": chat_to_dict(chat),
        "user": user,
        "callback": {
            "id": str(callback_query.id),
            "data": str(getattr(callback_query, "data", "") or ""),
        },
    }


def maybe_duration(minutes: int | None) -> timedelta | None:
    if not minutes:
        return None
    return timedelta(minutes=int(minutes))


def build_mute_permissions(mode: str | None) -> Any:
    from aiogram.types import ChatPermissions

    fields = set(ChatPermissions.model_fields.keys())

    def permissions(**kwargs: bool) -> ChatPermissions:
        filtered = {k: v for k, v in kwargs.items() if k in fields}
        return ChatPermissions(**filtered)

    if not mode or mode in {"all", "all_day", "default"}:
        return permissions(can_send_messages=False)
    base: dict[str, bool] = {
        "can_send_messages": True,
        "can_send_audios": True,
        "can_send_documents": True,
        "can_send_photos": True,
        "can_send_videos": True,
        "can_send_video_notes": True,
        "can_send_voice_notes": True,
        "can_send_polls": True,
        "can_send_other_messages": True,
        "can_add_web_page_previews": True,
        "can_invite_users": True,
    }
    if mode == "media":
        base.update(
            {
                "can_send_audios": False,
                "can_send_documents": False,
                "can_send_photos": False,
                "can_send_videos": False,
                "can_send_video_notes": False,
                "can_send_voice_notes": False,
            }
        )
    elif mode == "inline":
        base.update({"can_send_other_messages": False, "can_add_web_page_previews": False})
    elif mode == "invite":
        base["can_invite_users"] = False
    elif mode == "polls":
        base["can_send_polls"] = False
    else:
        return permissions(can_send_messages=False)
    return permissions(**base)


def build_full_permissions() -> Any:
    from aiogram.types import ChatPermissions

    values = {name: True for name in ChatPermissions.model_fields}
    return ChatPermissions(**values)


def build_review_keyboard(incident_id: int | str) -> Any:
    from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Подтвердить", callback_data=f"review:{incident_id}:approve"
                ),
                InlineKeyboardButton(
                    text="↩️ Отклонить", callback_data=f"review:{incident_id}:reject"
                ),
                InlineKeyboardButton(text="🚫 Бан", callback_data=f"review:{incident_id}:ban"),
            ]
        ]
    )


class TelegramExecutor:
    """Исполняет Action через Telegram Bot API с повторами при flood control."""

    def __init__(self, bot: Any, brand: str = "ChatShield") -> None:
        self.bot = bot
        self.brand = brand
        self._lock = asyncio.Lock()
        self._last_call = 0.0

    async def _throttle(self) -> None:
        async with self._lock:
            loop_time = asyncio.get_running_loop().time()
            delta = loop_time - self._last_call
            if delta < 0.05:
                await asyncio.sleep(0.05 - delta)
            self._last_call = asyncio.get_running_loop().time()

    async def _call(self, factory: Any, *, retries: int = 3) -> Any:
        from aiogram.exceptions import (
            TelegramBadRequest,
            TelegramForbiddenError,
            TelegramRetryAfter,
        )

        last_exc: Exception | None = None
        for attempt in range(retries):
            await self._throttle()
            try:
                return await factory()
            except TelegramRetryAfter as exc:
                wait = float(getattr(exc, "retry_after", 1)) + 0.5
                logger.warning("Telegram flood limit, ждём %.1f с", wait)
                await asyncio.sleep(min(wait, 30.0))
                last_exc = exc
            except (TelegramBadRequest, TelegramForbiddenError) as exc:
                logger.info("Telegram отклонил действие: %s", exc)
                return None
            except Exception as exc:
                last_exc = exc
                if attempt == retries - 1:
                    logger.warning("Ошибка Telegram API: %s", exc)
                    return None
                await asyncio.sleep(0.4 * (attempt + 1))
        if last_exc:
            logger.warning("Действие не выполнено после повторов: %s", last_exc)
        return None

    def _chats(self, chat_id: Any, params: dict[str, Any]) -> list[Any]:
        targets: list[Any] = [chat_id]
        for extra in params.get("target_chat_ids") or []:
            if extra and str(extra) != str(chat_id):
                targets.append(extra)
        return targets

    async def delete_message(
        self, chat_id: Any, message_id: Any, params: dict[str, Any]
    ) -> dict[str, Any]:
        if not message_id or not chat_id:
            return {"ok": False, "detail": "нет message_id"}
        for target in self._chats(chat_id, params):
            await self._call(
                lambda t=target: self.bot.delete_message(
                    chat_id=_tg_id(t), message_id=int(message_id)
                )
            )
        return {"ok": True}

    async def delete_user_messages(
        self, chat_id: Any, user_id: Any, params: dict[str, Any]
    ) -> dict[str, Any]:
        reply_id = params.get("reply_message_id")
        if reply_id:
            await self.delete_message(chat_id, reply_id, params)
            return {"ok": True}
        return {
            "ok": False,
            "detail": "Telegram Bot API не позволяет удалять историю без id сообщений",
        }

    async def delete_range(self, chat_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        ids = params.get("message_ids") or []
        for msg_id in ids:
            await self.delete_message(chat_id, msg_id, params)
        if ids:
            return {"ok": True}
        return {"ok": False, "detail": "нет списка id для массового удаления"}

    async def warn(self, chat_id: Any, user_id: Any, text: str, params: dict[str, Any]) -> bool:
        return True

    async def mute(
        self,
        chat_id: Any,
        user_id: Any,
        duration_minutes: int,
        params: dict[str, Any],
    ) -> bool:
        if not user_id:
            return False
        permissions = build_mute_permissions(params.get("mode"))
        until = maybe_duration(duration_minutes)
        ok = False
        for target in self._chats(chat_id, params):
            result = await self._call(
                lambda t=target: self.bot.restrict_chat_member(
                    chat_id=_tg_id(t),
                    user_id=_tg_id(user_id),
                    permissions=permissions,
                    until_date=until,
                )
            )
            ok = ok or result is not None
        return ok

    async def unmute(self, chat_id: Any, user_id: Any, params: dict[str, Any]) -> bool:
        if not user_id:
            return False
        permissions = build_full_permissions()
        ok = False
        for target in self._chats(chat_id, params):
            result = await self._call(
                lambda t=target: self.bot.restrict_chat_member(
                    chat_id=_tg_id(t),
                    user_id=_tg_id(user_id),
                    permissions=permissions,
                )
            )
            ok = ok or result is not None
        return ok

    async def ban(
        self,
        chat_id: Any,
        user_id: Any,
        delete_last_minutes: int | None,
        text: str,
        params: dict[str, Any],
    ) -> bool:
        if not user_id:
            return False
        revoke = bool(delete_last_minutes)
        ok = False
        for target in self._chats(chat_id, params):
            result = await self._call(
                lambda t=target: self.bot.ban_chat_member(
                    chat_id=_tg_id(t),
                    user_id=_tg_id(user_id),
                    revoke_messages=revoke,
                )
            )
            ok = ok or result is not None
        return ok

    async def unban(self, chat_id: Any, user_id: Any, params: dict[str, Any]) -> bool:
        if not user_id:
            return False
        ok = False
        for target in self._chats(chat_id, params):
            result = await self._call(
                lambda t=target: self.bot.unban_chat_member(
                    chat_id=_tg_id(t), user_id=_tg_id(user_id), only_if_banned=True
                )
            )
            ok = ok or result is not None
        return ok

    async def kick(self, chat_id: Any, user_id: Any, text: str, params: dict[str, Any]) -> bool:
        if not user_id:
            return False
        ok = False
        for target in self._chats(chat_id, params):
            banned = await self._call(
                lambda t=target: self.bot.ban_chat_member(
                    chat_id=_tg_id(t), user_id=_tg_id(user_id), revoke_messages=False
                )
            )
            if banned is not None:
                await self._call(
                    lambda t=target: self.bot.unban_chat_member(
                        chat_id=_tg_id(t), user_id=_tg_id(user_id), only_if_banned=True
                    )
                )
                ok = True
        return ok

    async def reply(
        self,
        chat_id: Any,
        text: str,
        reply_to_message_id: Any,
        params: dict[str, Any],
    ) -> bool:
        if not text:
            return False
        ok = False
        reply_id = reply_to_message_id or params.get("reply_message_id")
        for target in self._chats(chat_id, params):
            kwargs: dict[str, Any] = {"chat_id": _tg_id(target), "text": text[:4096]}
            if reply_id:
                import contextlib

                with contextlib.suppress(TypeError, ValueError):
                    kwargs["reply_to_message_id"] = int(reply_id)
            result = await self._call(lambda kw=kwargs: self.bot.send_message(**kw))
            ok = ok or result is not None
        return ok

    async def notify(self, chat_id: Any, text: str, params: dict[str, Any]) -> bool:
        target = params.get("log_chat_id") or chat_id
        if not target:
            return False
        ok = False
        for chat in self._chats(target, params):
            kwargs: dict[str, Any] = {"chat_id": _tg_id(chat), "text": (text or "")[:4096]}
            if params.get("review") and params.get("incident_id"):
                kwargs["reply_markup"] = build_review_keyboard(params["incident_id"])
            result = await self._call(lambda kw=kwargs: self.bot.send_message(**kw))
            ok = ok or result is not None
        return ok

    async def restrict_chat(self, chat_id: Any, params: dict[str, Any]) -> bool:
        from aiogram.types import ChatPermissions

        readonly = ChatPermissions(can_send_messages=False)
        ok = False
        for target in self._chats(chat_id, params):
            result = await self._call(
                lambda t=target: self.bot.set_chat_permissions(
                    chat_id=_tg_id(t), permissions=readonly
                )
            )
            ok = ok or result is not None
        return ok

    async def unrestrict_chat(self, chat_id: Any, params: dict[str, Any]) -> bool:
        full = build_full_permissions()
        ok = False
        for target in self._chats(chat_id, params):
            result = await self._call(
                lambda t=target: self.bot.set_chat_permissions(chat_id=_tg_id(t), permissions=full)
            )
            ok = ok or result is not None
        return ok

    async def pin(
        self,
        chat_id: Any,
        message_id: Any,
        text: str = "",
        params: dict[str, Any] | None = None,
    ) -> bool:
        params = params or {}
        if not message_id:
            return False
        ok = False
        for target in self._chats(chat_id, params):
            result = await self._call(
                lambda t=target: self.bot.pin_chat_message(
                    chat_id=_tg_id(t), message_id=int(message_id), disable_notification=False
                )
            )
            ok = ok or result is not None
        return ok

    async def unpin(self, chat_id: Any, message_id: Any, params: dict[str, Any]) -> bool:
        ok = False
        for target in self._chats(chat_id, params):
            kwargs: dict[str, Any] = {"chat_id": _tg_id(target)}
            if message_id:
                kwargs["message_id"] = int(message_id)
            result = await self._call(lambda kw=kwargs: self.bot.unpin_chat_message(**kw))
            ok = ok or result is not None
        return ok

    async def answer_callback(
        self, chat_id: Any, callback_id: Any, text: str, params: dict[str, Any]
    ) -> bool:
        if not callback_id:
            return True
        result = await self._call(
            lambda: self.bot.answer_callback_query(
                callback_query_id=str(callback_id), text=(text or "")[:200]
            )
        )
        return result is not None or True

    async def reload_admins(self, chat_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        admins = await self._call(lambda: self.bot.get_chat_administrators(chat_id=_tg_id(chat_id)))
        if not admins:
            return {"ok": False, "detail": "не удалось получить админов"}
        return {"ok": True, "detail": f"админов: {len(admins)}"}

    async def kick_new(self, chat_id: Any, params: dict[str, Any], **_: Any) -> dict[str, Any]:
        return {"ok": False, "detail": "Telegram Bot API не даёт список новых участников"}

    async def kick_active(self, chat_id: Any, params: dict[str, Any], **_: Any) -> dict[str, Any]:
        return {"ok": False, "detail": "Telegram Bot API не даёт список активных участников"}

    async def kick_deleted(self, chat_id: Any, params: dict[str, Any], **_: Any) -> dict[str, Any]:
        return {"ok": False, "detail": "Telegram Bot API не проверяет удалённые аккаунты списком"}


class CachedAdminChecker:
    """Кеширует список администраторов чата, чтобы не звать API на каждое сообщение."""

    def __init__(self, bot: Any, ttl_seconds: float = 60.0) -> None:
        self.bot = bot
        self.ttl_seconds = ttl_seconds
        self._cache: dict[str, tuple[float, set[str]]] = {}
        self._lock = asyncio.Lock()

    async def admins(self, chat_id: Any) -> set[str]:
        key = str(chat_id)
        now = asyncio.get_running_loop().time()
        cached = self._cache.get(key)
        if cached is not None and cached[0] > now:
            return cached[1]
        async with self._lock:
            cached = self._cache.get(key)
            now = asyncio.get_running_loop().time()
            if cached is not None and cached[0] > now:
                return cached[1]
            admins: set[str] = set()
            try:
                members = await self.bot.get_chat_administrators(chat_id=_tg_id(chat_id))
                for member in members or []:
                    user = getattr(member, "user", None)
                    if user is not None:
                        admins.add(str(user.id))
            except Exception as exc:
                logger.info("Не удалось получить админов чата %s: %s", chat_id, exc)
                self._cache[key] = (now + 10.0, admins)
                return admins
            self._cache[key] = (now + self.ttl_seconds, admins)
            return admins

    async def is_admin(self, chat_id: Any, user_id: Any) -> bool:
        return str(user_id) in await self.admins(chat_id)


async def is_chat_admin(bot: Any, chat_id: Any, user_id: Any) -> bool:
    from aiogram.exceptions import TelegramAPIError

    try:
        member = await bot.get_chat_member(chat_id=_tg_id(chat_id), user_id=_tg_id(user_id))
    except TelegramAPIError:
        return False
    status = str(getattr(member, "status", ""))
    return (
        status
        in {
            "administrator",
            "creator",
            "ChatMemberStatus.ADMINISTRATOR",
            "ChatMemberStatus.CREATOR",
        }
        or status.endswith("ADMINISTRATOR")
        or status.endswith("CREATOR")
    )


async def admin_rights_report(bot: Any, chat_id: Any) -> str:
    from aiogram.exceptions import TelegramAPIError

    try:
        member = await bot.get_chat_member(chat_id=_tg_id(chat_id), user_id=bot.id)
    except TelegramAPIError as exc:
        return f"Не удалось проверить права бота: {exc}"
    status = str(getattr(member, "status", "unknown"))
    can_delete = getattr(member, "can_delete_messages", False)
    can_restrict = getattr(member, "can_restrict_members", False)
    can_pin = getattr(member, "can_pin_messages", False)
    is_admin = (
        status in {"administrator", "creator"}
        or status.endswith("ADMINISTRATOR")
        or status.endswith("CREATOR")
    )
    lines = [
        "Проверка прав бота:",
        f"статус: {'администратор' if is_admin else 'не администратор'}",
        f"удаление сообщений: {'да' if can_delete else 'нет'}",
        f"ограничение участников: {'да' if can_restrict else 'нет'}",
        f"закрепление: {'да' if can_pin else 'нет'}",
    ]
    if not is_admin:
        lines.append(
            "Выдайте боту права администратора и отключите Privacy Mode в @BotFather (/setprivacy)."
        )
    elif not (can_delete and can_restrict):
        lines.append("Не хватает прав на удаление сообщений или ограничение участников.")
    else:
        lines.append("Всё готово к модерации.")
    return "\n".join(lines)
