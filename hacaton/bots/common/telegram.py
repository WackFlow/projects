"""Telegram-маппинг событий и исполнитель действий (aiogram 3)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import secrets
from collections import OrderedDict
from dataclasses import dataclass
from datetime import timedelta
from time import monotonic
from typing import Any

from bots.common.intake import attach_delivery_ids

logger = logging.getLogger(__name__)

_TEXT_LINK_RE = re.compile(r"(?i)(?:https?://|t\.me/|www\.)")


@dataclass(slots=True)
class CallOutcome:
    """Структурированный результат вызова Telegram Bot API."""

    ok: bool
    result: Any = None
    error_type: str = ""
    error_code: int | None = None
    detail: str = ""
    retry_after: float | None = None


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
        "is_premium": bool(getattr(user, "is_premium", False)),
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


def extract_attachments(message: Any) -> list[dict[str, Any]]:
    attachments: list[dict[str, Any]] = []
    document = getattr(message, "document", None)
    if document is not None and not getattr(message, "animation", None):
        attachments.append(
            {
                "file_name": getattr(document, "file_name", None) or "",
                "mime_type": getattr(document, "mime_type", None) or "",
                "file_size": getattr(document, "file_size", None),
                "caption": getattr(message, "caption", None) or "",
                "kind": "document",
            }
        )
    for kind in ("video", "audio", "voice", "animation", "video_note"):
        media = getattr(message, kind, None)
        if media is not None:
            attachments.append(
                {
                    "file_name": getattr(media, "file_name", None) or "",
                    "mime_type": getattr(media, "mime_type", None) or "",
                    "file_size": getattr(media, "file_size", None),
                    "caption": getattr(message, "caption", None) or "",
                    "kind": kind,
                }
            )
    photos = getattr(message, "photo", None)
    if photos:
        last = photos[-1] if isinstance(photos, (list, tuple)) else photos
        attachments.append(
            {
                "file_name": "",
                "mime_type": "image/jpeg",
                "file_size": getattr(last, "file_size", None),
                "caption": getattr(message, "caption", None) or "",
                "kind": "photo",
            }
        )
    for kind in ("sticker", "contact", "location", "poll", "game"):
        if getattr(message, kind, None) is not None:
            attachments.append({"kind": kind})
    if getattr(message, "new_chat_members", None):
        attachments.append({"kind": "join"})
    if getattr(message, "left_chat_member", None):
        attachments.append({"kind": "leave"})
    return attachments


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
    bot_id: str | int | None = None,
    update_id: str | int | None = None,
) -> dict[str, Any] | None:
    chat = getattr(message, "chat", None)
    from_user = getattr(message, "from_user", None)
    sender_chat = getattr(message, "sender_chat", None)
    if chat is None:
        return None
    if from_user is None or (sender_chat is not None and getattr(from_user, "is_bot", False)):
        if sender_chat is None:
            return None
        user = {
            "id": str(sender_chat.id),
            "username": getattr(sender_chat, "username", None),
            "name": getattr(sender_chat, "title", None),
            "is_admin": is_admin,
            "is_bot": author_is_bot,
            "is_premium": bool(getattr(sender_chat, "is_premium", False)),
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
    urls = extract_urls(message)
    is_automatic_forward = bool(getattr(message, "is_automatic_forward", False))
    sender_chat_type = str(getattr(sender_chat, "type", "") or "") if sender_chat else ""
    sticker = getattr(message, "sticker", None)
    sticker_pack = getattr(sticker, "set_name", None) if sticker is not None else None
    forward_origin = getattr(message, "forward_origin", None)
    forward_origin_kind = (
        str(getattr(forward_origin, "type", None) or "forward")
        if forward_origin is not None
        else ("legacy_forward" if _forwarded_from(message) else None)
    )
    topic_id = getattr(message, "message_thread_id", None)
    forum_topic = getattr(message, "forum_topic_created", None)
    topic_name = getattr(forum_topic, "name", None) if forum_topic is not None else None
    sender_chat_name = (
        str(
            getattr(sender_chat, "username", None)
            or getattr(sender_chat, "title", None)
            or sender_chat_type
        )
        if sender_chat is not None
        else None
    )
    return attach_delivery_ids(
        {
            "type": event_type,
            "platform": "telegram",
            "chat": chat_to_dict(chat),
            "user": user,
            "message": {
                "id": str(getattr(message, "message_id", "")),
                "text": text,
                "urls": urls,
                "reply_to_id": reply_to_id,
                "is_forwarded": _forwarded_from(message) is not None,
                "forwarded_from": _forwarded_from(message),
                "author_id": str(reply_author) if reply_author else None,
                "is_channel_post": bool(sender_chat_type == "channel" or is_automatic_forward),
                "is_automatic_forward": is_automatic_forward,
                "sticker_pack": sticker_pack,
                "inline_bot": bool(getattr(message, "via_bot", None)),
                "game": bool(getattr(message, "game", None)),
                "custom_emoji": any(
                    getattr(entity, "type", None) == "custom_emoji"
                    for entity in (
                        getattr(message, "entities", None)
                        or getattr(message, "caption_entities", None)
                        or []
                    )
                ),
                "has_link": bool(urls) or bool(_TEXT_LINK_RE.search(text)),
                "caption": getattr(message, "caption", None) or "",
                "attachments": extract_attachments(message),
                "sender_chat": sender_chat_name,
                "topic_id": str(topic_id) if topic_id is not None else None,
                "topic_name": topic_name,
                "forward_origin": (
                    f"{forward_origin_kind}:{_forwarded_from(message)}"
                    if forward_origin_kind and _forwarded_from(message)
                    else forward_origin_kind
                ),
            },
        },
        bot_id=bot_id,
        update_id=update_id,
    )


def join_events_from_message(
    message: Any,
    *,
    bot_id: str | int | None = None,
    update_id: str | int | None = None,
) -> list[dict[str, Any]]:
    chat = getattr(message, "chat", None)
    if chat is None:
        return []
    events: list[dict[str, Any]] = []
    for member in getattr(message, "new_chat_members", None) or []:
        if bool(getattr(member, "is_bot", False)):
            continue
        event = attach_delivery_ids(
            {
                "type": "join",
                "platform": "telegram",
                "chat": chat_to_dict(chat),
                "user": user_to_dict(member) or {"id": str(member.id)},
                "invite_link": None,
                "via_chat_folder_invite_link": False,
            },
            bot_id=bot_id,
            update_id=update_id,
        )
        if event is not None:
            events.append(event)
    return events


def leave_event_from_message(
    message: Any,
    *,
    bot_id: str | int | None = None,
    update_id: str | int | None = None,
) -> dict[str, Any] | None:
    chat = getattr(message, "chat", None)
    left = getattr(message, "left_chat_member", None)
    if chat is None or left is None:
        return None
    if bool(getattr(left, "is_bot", False)):
        return None
    user = user_to_dict(left)
    if user is None:
        return None
    return attach_delivery_ids(
        {"type": "leave", "platform": "telegram", "chat": chat_to_dict(chat), "user": user},
        bot_id=bot_id,
        update_id=update_id,
    )


def callback_to_event(
    callback_query: Any,
    *,
    is_admin: bool = False,
    bot_id: str | int | None = None,
    update_id: str | int | None = None,
) -> dict[str, Any] | None:
    message = getattr(callback_query, "message", None)
    chat = getattr(message, "chat", None) if message is not None else None
    from_user = getattr(callback_query, "from_user", None)
    if chat is None or from_user is None:
        return None
    user = user_to_dict(from_user, is_admin=is_admin)
    if user is None:
        return None
    event: dict[str, Any] = {
        "type": "callback",
        "platform": "telegram",
        "chat": chat_to_dict(chat),
        "user": user,
        "callback": {
            "id": str(callback_query.id),
            "data": str(getattr(callback_query, "data", "") or ""),
        },
    }
    message_id = getattr(message, "message_id", None) if message is not None else None
    if message_id is not None:
        event["message"] = {"id": str(message_id)}
    return attach_delivery_ids(event, bot_id=bot_id, update_id=update_id)


def _bounded_text(text: str) -> str:
    encoded = text.encode("utf-16-le", "replace")
    return text if len(encoded) <= 8190 else encoded[:8188].decode("utf-16-le", "ignore") + "…"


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


DELETE_ACTIONS = {"delete_message", "delete_user_messages", "delete_range"}
RESTRICT_ACTIONS = {"mute", "unmute", "ban", "unban", "kick"}


class TelegramExecutor:
    """Исполняет Action через Telegram Bot API с повторами при flood control."""

    async def can_execute(self, chat_id: int, actions: list[dict[str, Any]]) -> bool:
        rights: dict[int, set[str]] = {}
        for action in actions:
            kind = action["type"]
            if kind not in DELETE_ACTIONS | RESTRICT_ACTIONS:
                continue
            flag = "can_delete_messages" if kind in DELETE_ACTIONS else "can_restrict_members"
            params = action.get("params") or {}
            for target in [params.get("chat_id", chat_id), *(params.get("target_chat_ids") or [])]:
                rights.setdefault(int(target), set()).add(flag)
        for target_id, required in rights.items():
            try:
                member = await self.bot.get_chat_member(chat_id=target_id, user_id=self.bot.id)
                status = getattr(member.status, "value", member.status)
            except Exception:
                return False
            if status != "creator" and (
                status != "administrator"
                or not all(getattr(member, f, False) is True for f in required)
            ):
                return False
        return True

    def __init__(self, bot: Any, brand: str = "ChatShield") -> None:
        self.bot = bot
        self.brand = brand
        self._lock = asyncio.Lock()
        self._last_call = 0.0
        self._command_windows: OrderedDict[int, tuple[float, int]] = OrderedDict()
        self._senders: OrderedDict[tuple[int, str], tuple[float, int]] = OrderedDict()
        self._unlink: OrderedDict[int, tuple[int, str, float]] = OrderedDict()

    def request_unlink(self, group: int, owner: int) -> str:
        code = secrets.token_hex(4)
        self._unlink[group] = (owner, code, monotonic() + 120)
        self._unlink.move_to_end(group)
        if len(self._unlink) > 1024:
            self._unlink.popitem(last=False)
        return code

    def confirm_unlink(self, group: int, owner: int, code: str) -> bool:
        pending = self._unlink.get(group)
        if not pending or pending[:2] != (owner, code):
            return False
        del self._unlink[group]
        return monotonic() < pending[2]

    def allow_command(self, user_id: int) -> bool:
        now = monotonic()
        start, count = self._command_windows.pop(user_id, (now, 0))
        if now - start >= 10:
            start, count = now, 0
        self._command_windows[user_id] = (start, count + 1)
        if len(self._command_windows) > 8192:
            self._command_windows.popitem(last=False)
        return count < 8

    def remember_sender(self, chat_id: int, username: str, user_id: int) -> None:
        key = (chat_id, username.lower())
        self._senders[key] = (monotonic(), user_id)
        self._senders.move_to_end(key)
        if len(self._senders) > 8192:
            self._senders.popitem(last=False)

    def recent_sender(self, chat_id: int, username: str) -> int | None:
        entry = self._senders.get((chat_id, username.lower()))
        return entry[1] if entry and monotonic() - entry[0] < 3600 else None

    async def _throttle(self) -> None:
        async with self._lock:
            loop_time = asyncio.get_running_loop().time()
            delta = loop_time - self._last_call
            if delta < 0.05:
                await asyncio.sleep(0.05 - delta)
            self._last_call = asyncio.get_running_loop().time()

    @staticmethod
    def _failure(
        detail: str,
        error_type: str = "",
        error_code: int | None = None,
        retry_after: float | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": False,
            "detail": detail,
            "error_type": error_type,
            "error_code": error_code,
        }
        if retry_after is not None:
            payload["retry_after_seconds"] = retry_after
        return payload

    @staticmethod
    def _outcome_failure(outcome: CallOutcome, fallback: str = "") -> dict[str, Any]:
        return TelegramExecutor._failure(
            outcome.detail or fallback or "не выполнено",
            outcome.error_type,
            outcome.error_code,
            outcome.retry_after,
        )

    @staticmethod
    def _error_detail(exc: Exception) -> str:
        message = getattr(exc, "message", None)
        if message:
            return str(message)
        return str(exc)

    @staticmethod
    def _error_code(exc: Exception) -> int | None:
        from aiogram.exceptions import (
            TelegramBadRequest,
            TelegramForbiddenError,
            TelegramRetryAfter,
        )

        raw = getattr(exc, "code", None)
        if raw is None:
            raw = getattr(exc, "error_code", None)
        if raw is None:
            if isinstance(exc, TelegramRetryAfter):
                raw = 429
            elif isinstance(exc, TelegramForbiddenError):
                raw = 403
            elif isinstance(exc, TelegramBadRequest):
                raw = 400
        if raw is None:
            return None
        try:
            return int(raw)
        except (TypeError, ValueError):
            return None

    async def _call_outcome(self, factory: Any, *, retries: int = 3) -> CallOutcome:
        from aiogram.exceptions import (
            TelegramBadRequest,
            TelegramForbiddenError,
            TelegramRetryAfter,
        )

        attempts = max(1, int(retries))
        last = CallOutcome(ok=False, detail="не выполнено")
        for attempt in range(attempts):
            await self._throttle()
            try:
                result = await factory()
                if result is False or result is None:
                    return CallOutcome(ok=False, detail="Telegram не подтвердил действие")
                return CallOutcome(ok=True, result=result)
            except TelegramRetryAfter as exc:
                retry_after = getattr(exc, "retry_after", 1)
                if retry_after is None:
                    retry_after = 1
                wait = min(float(retry_after) + 0.5, 30.0)
                logger.warning("Telegram flood limit, ждём %.1f с", wait)
                last = CallOutcome(
                    ok=False,
                    error_type=type(exc).__name__,
                    error_code=self._error_code(exc),
                    detail=self._error_detail(exc),
                    retry_after=float(retry_after),
                )
                if attempt < attempts - 1:
                    await asyncio.sleep(wait)
            except (TelegramBadRequest, TelegramForbiddenError) as exc:
                logger.info("Telegram отклонил действие: %s", exc)
                return CallOutcome(
                    ok=False,
                    error_type=type(exc).__name__,
                    error_code=self._error_code(exc),
                    detail=self._error_detail(exc),
                )
            except Exception as exc:
                logger.warning("Ошибка Telegram API: %s", exc)
                last = CallOutcome(
                    ok=False,
                    error_type=type(exc).__name__,
                    error_code=self._error_code(exc),
                    detail=self._error_detail(exc),
                )
                if attempt < attempts - 1:
                    await asyncio.sleep(0.4 * (attempt + 1))
        logger.warning("Действие не выполнено после повторов: %s", last.detail)
        return last

    async def _call(self, factory: Any, *, retries: int = 3) -> Any:
        """Совместимая обёртка: возвращает result или None при ошибке."""
        outcome = await self._call_outcome(factory, retries=retries)
        return outcome.result if outcome.ok else None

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
            return self._failure("нет message_id")
        failure: CallOutcome | None = None
        for target in self._chats(chat_id, params):
            outcome = await self._call_outcome(
                lambda t=target: self.bot.delete_message(
                    chat_id=_tg_id(t), message_id=int(message_id)
                )
            )
            if not outcome.ok and failure is None:
                failure = outcome
        if failure is not None:
            return self._outcome_failure(failure)
        return {"ok": True}

    async def delete_user_messages(
        self, chat_id: Any, user_id: Any, params: dict[str, Any]
    ) -> dict[str, Any]:
        reply_id = params.get("reply_message_id")
        if reply_id:
            return await self.delete_message(chat_id, reply_id, params)
        return self._failure("Telegram Bot API не позволяет удалять историю без id сообщений")

    async def delete_range(self, chat_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        ids = (params.get("message_ids") or [])[:100]
        failure: CallOutcome | None = None
        failure_detail = ""
        for msg_id in ids:
            result = await self.delete_message(chat_id, msg_id, params)
            if isinstance(result, dict) and result.get("ok") is False and failure is None:
                failure_detail = str(result.get("detail", ""))
                failure = CallOutcome(
                    ok=False,
                    error_type=str(result.get("error_type", "")),
                    error_code=result.get("error_code"),
                    detail=failure_detail,
                )
        if failure is not None:
            return self._outcome_failure(failure)
        if ids:
            return {"ok": True}
        return self._failure("нет списка id для массового удаления")

    async def warn(
        self, chat_id: Any, user_id: Any, text: str, params: dict[str, Any]
    ) -> bool | dict[str, Any]:
        if not chat_id:
            return self._failure("нет chat_id для предупреждения")
        warning_text = (text or "").strip() or "⚠️ Предупреждение"
        reply_id = params.get("reply_to_message_id") or params.get("reply_message_id")
        failure: CallOutcome | None = None
        for target in self._chats(chat_id, params):
            kwargs: dict[str, Any] = {
                "chat_id": _tg_id(target),
                "text": _bounded_text(warning_text),
            }
            if params.get("escaped_html"):
                kwargs["parse_mode"] = "HTML"
            if reply_id:
                with contextlib.suppress(TypeError, ValueError):
                    kwargs["reply_to_message_id"] = int(reply_id)
            outcome = await self._call_outcome(lambda kw=kwargs: self.bot.send_message(**kw))
            if not outcome.ok and failure is None:
                failure = outcome
        if failure is not None:
            return self._outcome_failure(failure)
        return True

    async def mute(
        self,
        chat_id: Any,
        user_id: Any,
        duration_minutes: int,
        params: dict[str, Any],
    ) -> bool | dict[str, Any]:
        if not user_id:
            return self._failure("нет user_id")
        permissions = build_mute_permissions(params.get("mode"))
        until = maybe_duration(duration_minutes)
        failure: CallOutcome | None = None
        for target in self._chats(chat_id, params):
            outcome = await self._call_outcome(
                lambda t=target: self.bot.restrict_chat_member(
                    chat_id=_tg_id(t),
                    user_id=_tg_id(user_id),
                    permissions=permissions,
                    use_independent_chat_permissions=True,
                    until_date=until,
                )
            )
            if not outcome.ok and failure is None:
                failure = outcome
        if failure is not None:
            return self._outcome_failure(failure)
        return True

    async def unmute(
        self, chat_id: Any, user_id: Any, params: dict[str, Any]
    ) -> bool | dict[str, Any]:
        if not user_id:
            return self._failure("нет user_id")
        permissions = build_full_permissions()
        failure: CallOutcome | None = None
        for target in self._chats(chat_id, params):
            outcome = await self._call_outcome(
                lambda t=target: self.bot.restrict_chat_member(
                    chat_id=_tg_id(t),
                    user_id=_tg_id(user_id),
                    permissions=permissions,
                )
            )
            if not outcome.ok and failure is None:
                failure = outcome
        if failure is not None:
            return self._outcome_failure(failure)
        return True

    async def ban(
        self,
        chat_id: Any,
        user_id: Any,
        delete_last_minutes: int | None,
        text: str,
        params: dict[str, Any],
    ) -> bool | dict[str, Any]:
        if not user_id:
            return self._failure("нет user_id")
        revoke = bool(delete_last_minutes)
        failure: CallOutcome | None = None
        for target in self._chats(chat_id, params):
            outcome = await self._call_outcome(
                lambda t=target: self.bot.ban_chat_member(
                    chat_id=_tg_id(t),
                    user_id=_tg_id(user_id),
                    revoke_messages=revoke,
                )
            )
            if not outcome.ok and failure is None:
                failure = outcome
        if failure is not None:
            return self._outcome_failure(failure)
        return True

    async def unban(
        self, chat_id: Any, user_id: Any, params: dict[str, Any]
    ) -> bool | dict[str, Any]:
        if not user_id:
            return self._failure("нет user_id")
        failure: CallOutcome | None = None
        for target in self._chats(chat_id, params):
            outcome = await self._call_outcome(
                lambda t=target: self.bot.unban_chat_member(
                    chat_id=_tg_id(t), user_id=_tg_id(user_id), only_if_banned=True
                )
            )
            if not outcome.ok and failure is None:
                failure = outcome
        if failure is not None:
            return self._outcome_failure(failure)
        return True

    async def kick(
        self, chat_id: Any, user_id: Any, text: str, params: dict[str, Any]
    ) -> bool | dict[str, Any]:
        if not user_id:
            return self._failure("нет user_id")
        failure: CallOutcome | None = None
        for target in self._chats(chat_id, params):
            banned = await self._call_outcome(
                lambda t=target: self.bot.ban_chat_member(
                    chat_id=_tg_id(t), user_id=_tg_id(user_id), revoke_messages=False
                )
            )
            if not banned.ok:
                if failure is None:
                    failure = banned
                continue
            unbanned = await self._call_outcome(
                lambda t=target: self.bot.unban_chat_member(
                    chat_id=_tg_id(t), user_id=_tg_id(user_id), only_if_banned=True
                )
            )
            if not unbanned.ok and failure is None:
                failure = unbanned
        if failure is not None:
            return self._outcome_failure(failure)
        return True

    async def reply(
        self,
        chat_id: Any,
        text: str,
        reply_to_message_id: Any,
        params: dict[str, Any],
    ) -> bool | dict[str, Any]:
        if not text:
            return self._failure("пустой текст")
        reply_id = reply_to_message_id or params.get("reply_message_id")
        failure: CallOutcome | None = None
        for target in self._chats(chat_id, params):
            kwargs: dict[str, Any] = {"chat_id": _tg_id(target), "text": _bounded_text(text)}
            if params.get("escaped_html"):
                kwargs["parse_mode"] = "HTML"
            if reply_id:
                with contextlib.suppress(TypeError, ValueError):
                    kwargs["reply_to_message_id"] = int(reply_id)
            if params.get("reply_markup") is not None:
                kwargs["reply_markup"] = params["reply_markup"]
            if params.get("allow_sending_without_reply"):
                kwargs["allow_sending_without_reply"] = True
            outcome = await self._call_outcome(lambda kw=kwargs: self.bot.send_message(**kw))
            if not outcome.ok and failure is None:
                failure = outcome
        if failure is not None:
            return self._outcome_failure(failure)
        return True

    async def notify(
        self, chat_id: Any, text: str, params: dict[str, Any]
    ) -> bool | dict[str, Any]:
        target = params.get("log_chat_id") or chat_id
        if not target:
            return self._failure("нет чата для уведомления")
        failure: CallOutcome | None = None
        for chat in self._chats(target, params):
            kwargs: dict[str, Any] = {"chat_id": _tg_id(chat), "text": _bounded_text(text or "")}
            if params.get("reply_markup") is not None:
                kwargs["reply_markup"] = params["reply_markup"]
            elif params.get("review") and params.get("incident_id"):
                kwargs["reply_markup"] = build_review_keyboard(params["incident_id"])
            outcome = await self._call_outcome(lambda kw=kwargs: self.bot.send_message(**kw))
            if not outcome.ok and failure is None:
                failure = outcome
        if failure is not None:
            return self._outcome_failure(failure)
        return True

    async def restrict_chat(self, chat_id: Any, params: dict[str, Any]) -> bool | dict[str, Any]:
        from aiogram.types import ChatPermissions

        readonly = ChatPermissions(can_send_messages=False)
        failure: CallOutcome | None = None
        for target in self._chats(chat_id, params):
            outcome = await self._call_outcome(
                lambda t=target: self.bot.set_chat_permissions(
                    chat_id=_tg_id(t), permissions=readonly
                )
            )
            if not outcome.ok and failure is None:
                failure = outcome
        if failure is not None:
            return self._outcome_failure(failure)
        return True

    async def unrestrict_chat(self, chat_id: Any, params: dict[str, Any]) -> bool | dict[str, Any]:
        full = build_full_permissions()
        failure: CallOutcome | None = None
        for target in self._chats(chat_id, params):
            outcome = await self._call_outcome(
                lambda t=target: self.bot.set_chat_permissions(chat_id=_tg_id(t), permissions=full)
            )
            if not outcome.ok and failure is None:
                failure = outcome
        if failure is not None:
            return self._outcome_failure(failure)
        return True

    async def pin(
        self,
        chat_id: Any,
        message_id: Any,
        text: str = "",
        params: dict[str, Any] | None = None,
    ) -> bool | dict[str, Any]:
        params = params or {}
        if not message_id:
            return self._failure("нет message_id")
        failure: CallOutcome | None = None
        for target in self._chats(chat_id, params):
            outcome = await self._call_outcome(
                lambda t=target: self.bot.pin_chat_message(
                    chat_id=_tg_id(t), message_id=int(message_id), disable_notification=False
                )
            )
            if not outcome.ok and failure is None:
                failure = outcome
        if failure is not None:
            return self._outcome_failure(failure)
        return True

    async def unpin(
        self, chat_id: Any, message_id: Any, params: dict[str, Any]
    ) -> bool | dict[str, Any]:
        failure: CallOutcome | None = None
        for target in self._chats(chat_id, params):
            kwargs: dict[str, Any] = {"chat_id": _tg_id(target)}
            if message_id:
                kwargs["message_id"] = int(message_id)
            outcome = await self._call_outcome(lambda kw=kwargs: self.bot.unpin_chat_message(**kw))
            if not outcome.ok and failure is None:
                failure = outcome
        if failure is not None:
            return self._outcome_failure(failure)
        return True

    async def answer_callback(
        self, chat_id: Any, callback_id: Any, text: str, params: dict[str, Any]
    ) -> bool | dict[str, Any]:
        if not callback_id:
            return True
        outcome = await self._call_outcome(
            lambda: self.bot.answer_callback_query(
                callback_query_id=str(callback_id), text=(text or "")[:200]
            )
        )
        if not outcome.ok:
            return self._outcome_failure(outcome)
        return True

    async def approve_join_request(
        self, chat_id: Any, user_id: Any, params: dict[str, Any]
    ) -> bool | dict[str, Any]:
        if not user_id:
            return self._failure("нет user_id")
        outcome = await self._call_outcome(
            lambda: self.bot.approve_chat_join_request(
                chat_id=_tg_id(chat_id), user_id=_tg_id(user_id)
            )
        )
        if not outcome.ok:
            return self._outcome_failure(outcome)
        return True

    async def decline_join_request(
        self, chat_id: Any, user_id: Any, params: dict[str, Any]
    ) -> bool | dict[str, Any]:
        if not user_id:
            return self._failure("нет user_id")
        outcome = await self._call_outcome(
            lambda: self.bot.decline_chat_join_request(
                chat_id=_tg_id(chat_id), user_id=_tg_id(user_id)
            )
        )
        if not outcome.ok:
            return self._outcome_failure(outcome)
        return True

    async def bot_diag(self, chat_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        text = await diagnose_bot_rights(self.bot, chat_id)
        if text.startswith("Не удалось проверить права бота"):
            return self._failure(text)
        return {"ok": True, "detail": text}

    async def reload_admins(self, chat_id: Any, params: dict[str, Any]) -> dict[str, Any]:
        outcome = await self._call_outcome(
            lambda: self.bot.get_chat_administrators(chat_id=_tg_id(chat_id))
        )
        if not outcome.ok:
            return self._outcome_failure(outcome, "не удалось получить админов")
        admins = outcome.result
        if not admins:
            return self._failure("не удалось получить админов")
        return {"ok": True, "detail": f"админов: {len(admins)}"}

    async def kick_new(self, chat_id: Any, params: dict[str, Any], **_: Any) -> dict[str, Any]:
        return self._failure("Telegram Bot API не даёт список новых участников")

    async def kick_active(self, chat_id: Any, params: dict[str, Any], **_: Any) -> dict[str, Any]:
        return self._failure("Telegram Bot API не даёт список активных участников")

    async def kick_deleted(self, chat_id: Any, params: dict[str, Any], **_: Any) -> dict[str, Any]:
        return self._failure("Telegram Bot API не проверяет удалённые аккаунты списком")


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
    try:
        member = await bot.get_chat_member(chat_id=_tg_id(chat_id), user_id=_tg_id(user_id))
    except Exception as exc:
        logger.info("Не удалось проверить админа чата %s: %s", chat_id, exc)
        return False
    status = str(getattr(member, "status", ""))
    return status in {
        "administrator",
        "creator",
        "ChatMemberStatus.ADMINISTRATOR",
        "ChatMemberStatus.CREATOR",
    }


async def diagnose_bot_rights(bot: Any, chat_id: Any) -> str:
    if bot is None:
        return "Не удалось проверить права бота: бот недоступен"
    try:
        member = await bot.get_chat_member(chat_id=_tg_id(chat_id), user_id=_tg_id(bot.id))
    except Exception as exc:
        return f"Не удалось проверить права бота: {exc}"
    raw_status = str(getattr(member, "status", "unknown") or "unknown")
    normalized = raw_status.lower().split(".")[-1]
    is_creator = normalized == "creator"
    is_admin = is_creator or normalized == "administrator"
    rights = (
        ("can_delete_messages", "удаление сообщений"),
        ("can_restrict_members", "ограничение участников"),
        ("can_pin_messages", "закрепление сообщений"),
        ("can_invite_users", "приглашение участников"),
        ("can_manage_chat", "управление чатом"),
    )
    values: dict[str, bool] = {}
    for key, _label in rights:
        if is_creator:
            values[key] = True
        elif is_admin:
            values[key] = bool(getattr(member, key, False))
        else:
            values[key] = False
    if is_creator:
        status_label = f"создатель ({raw_status})"
    elif is_admin:
        status_label = f"администратор ({raw_status})"
    else:
        status_label = f"не администратор ({raw_status})"
    lines = ["Проверка прав бота:", f"статус: {status_label}"]
    for key, label in rights:
        lines.append(f"{label} ({key}): {'да' if values[key] else 'нет'}")
    missing = [key for key, _label in rights if not values[key]]
    if missing:
        lines.append(f"Не хватает прав: {', '.join(missing)}")
    else:
        lines.append("Не хватает прав: нет")
    if not is_admin:
        lines.append(
            "Выдайте боту права администратора и отключите Privacy Mode в @BotFather (/setprivacy)."
        )
    elif missing:
        lines.append(f"Выдайте боту недостающие права: {', '.join(missing)}.")
    else:
        lines.append("Всё готово к модерации.")
    return "\n".join(lines)


async def admin_rights_report(bot: Any, chat_id: Any) -> str:
    try:
        member = await bot.get_chat_member(chat_id=_tg_id(chat_id), user_id=bot.id)
    except Exception as exc:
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
