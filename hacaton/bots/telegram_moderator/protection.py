"""Private report alerts and crash-recoverable group permission transitions."""

import asyncio
import logging
import secrets
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any

from aiogram import Bot
from aiogram.types import ChatPermissions, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bots.common.engine_client import EngineClient, EngineError
from bots.common.telegram import TelegramExecutor
from bots.telegram_moderator.ux import delete_command, private_reply

log = logging.getLogger(__name__)
ADMIN = {"creator", "administrator"}


@dataclass
class Alert:
    payload: dict[str, Any]
    expires: float
    commands: dict[str, str]
    deliveries: dict[int, int] = field(default_factory=dict)
    busy: bool = False


# Single polling process. Restart invalidates buttons rather than accepting stale claims.
_alerts: dict[str, Alert] = {}


async def send_report(message: Message, client: EngineClient, executor: TelegramExecutor) -> None:
    await delete_command(message, executor)
    sender, reply = message.from_user, message.reply_to_message
    group = message.chat.id
    if not sender or sender.is_bot or message.sender_chat or group >= 0:
        return
    if (
        not reply
        or reply.chat.id != group
        or not reply.from_user
        or reply.from_user.is_bot
        or reply.sender_chat
        or reply.from_user.id == sender.id
    ):
        await private_reply(
            message, executor, "Ответьте /report на сообщение участника.", delete=False
        )
        return
    payload: dict[str, Any] = dict(
        group=group, reporter=sender.id, target=reply.from_user.id, message=reply.message_id
    )
    try:
        info = await client.report_member(payload)
    except EngineError as exc:
        if exc.status_code != 429:
            await private_reply(message, executor, "Жалоба недоступна.", delete=False)
        return
    payload["binding"] = info["binding"]
    now = time.monotonic()
    for key in list(_alerts):
        if _alerts[key].expires <= now:
            del _alerts[key]
    if len(_alerts) >= 2048:
        _alerts.pop(next(iter(_alerts)))
    token = secrets.token_urlsafe(18)
    commands = {"dismiss": "Закрыть"}
    if not info["readonly"]:
        commands.update({"del": "Удалить", "mute": "Мут 1 ч"})
    alert = Alert(payload, now + 900, commands)
    _alerts[token] = alert
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=label, callback_data=f"report:{token}:{cmd}")
                for cmd, label in commands.items()
            ]
        ]
    )
    text = f"Жалоба в чате {group}\nУчастник: {reply.from_user.id}\nСообщение: {reply.message_id}"
    if str(group).startswith("-100"):
        text += f"\nhttps://t.me/c/{str(group)[4:]}/{reply.message_id}"
    bot = executor.bot

    async def deliver(uid: int) -> None:
        if uid in {sender.id, payload["target"]} or uid <= 0:
            return
        with suppress(Exception):
            if (await bot.get_chat_member(group, uid)).status not in ADMIN | {"member"}:
                return
            sent = await bot.send_message(uid, text, reply_markup=markup, protect_content=True)
            alert.deliveries[uid] = sent.message_id

    recipients = {
        int(v) for v in info["staff"] if str(v).isascii() and str(v).isdigit() and len(str(v)) <= 19
    }
    with suppress(Exception):
        async with asyncio.timeout(8):
            with suppress(Exception):
                recipients.update(
                    a.user.id for a in await bot.get_chat_administrators(group) if not a.user.is_bot
                )
            ids = sorted(recipients)[:50]
            for i in range(0, len(ids), 5):
                await asyncio.gather(*(deliver(uid) for uid in ids[i : i + 5]))
    if not alert.deliveries:
        _alerts.pop(token, None)
    notice = "Жалоба отправлена модераторам." if alert.deliveries else "Нет доступных модераторов."
    await private_reply(message, executor, notice, delete=False)


async def decide(
    callback: Any,
    client: EngineClient,
    executor: TelegramExecutor,
    execute: Callable[..., Awaitable[bool]],
) -> None:
    notice = "Кнопка недоступна или срок истёк."
    try:
        _, token, command = callback.data.split(":")
        alert = _alerts.get(token)
        actor, msg = callback.from_user.id, callback.message
        if (
            not alert
            or alert.busy
            or alert.expires <= time.monotonic()
            or command not in alert.commands
            or not msg
            or msg.chat.id != actor
            or alert.deliveries.get(actor) != msg.message_id
        ):
            return
        alert.busy = True
        try:
            bot = executor.bot
            group = alert.payload["group"]
            status = (await bot.get_chat_member(group, actor)).status
            if status not in ADMIN | {"member"}:
                return
            if command != "dismiss":
                target = await bot.get_chat_member(group, alert.payload["target"])
                if target.status not in {"member", "restricted"} or target.user.is_bot:
                    return
            result = await client.decide_report(
                {
                    **alert.payload,
                    "actor": actor,
                    "native_admin": status in ADMIN,
                    "command": command,
                }
            )
            if not result.get("ok") or result.get("error"):
                return
            _alerts.pop(token, None)
            notice = "Жалоба закрыта."
            if command != "dismiss":
                notice = "Проверьте права бота и результат в Telegram."
                if await execute(
                    msg, client, executor, command, result, result["actions"], report_group=group
                ):
                    notice = "Действие выполнено."
        finally:
            alert.busy = False
    except Exception:
        notice = "Не удалось подтвердить действие."
    finally:
        with suppress(Exception):
            await callback.answer(notice, show_alert=True)


async def apply_night(client: EngineClient, bot: Bot, job: dict[str, Any]) -> None:
    group = job["group"]
    current = (await bot.get_chat(group)).permissions
    if current is None:
        return
    live = current.model_dump(exclude_none=True, include=set(ChatPermissions.model_fields))
    restoring = job["op"] == "restore"
    original = job["snapshot"].get("permissions", None if restoring else live)
    if not original:
        return
    sending = {
        k
        for k in ChatPermissions.model_fields
        if k.startswith("can_send_") or k == "can_add_web_page_previews"
    }
    locked = {k: False if k in sending else v for k, v in original.items()}
    payload = {k: job[k] for k in ("group", "binding", "op")}
    payload.update(permissions=original, complete=False)
    if not (await client.update_night(payload)).get("ok"):
        return
    # Never overwrite an administrator's later changes during recovery or restore.
    # Unrelated changes (e.g. invite rights) must not strand the chat in read-only mode.
    active = {k for k in sending if live.get(k)}
    source, desired = (locked, original) if restoring else (original, locked)
    dest = {**live, **{k: v for k, v in desired.items() if k in sending}}
    if (
        active == {k for k in sending if source.get(k)}
        and active != {k for k in sending if desired.get(k)}
        and not await bot.set_chat_permissions(
            group, ChatPermissions.model_validate(dest), use_independent_chat_permissions=True
        )
    ):
        return
    await client.update_night({**payload, "complete": True})


async def night_worker(client: EngineClient, bot: Bot) -> None:
    while True:
        try:
            for job in (await client.night_jobs())["items"]:
                try:
                    async with asyncio.timeout(20):
                        await apply_night(client, bot, job)
                except Exception:
                    log.warning("Не удалось изменить ночной режим")
        except Exception:
            log.warning("Расписание ночного режима недоступно")
        await asyncio.sleep(30)
