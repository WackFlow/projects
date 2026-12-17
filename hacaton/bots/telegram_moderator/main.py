"""Telegram-бот Модератор: тонкий адаптер событий и команд к движку."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from aiogram import Bot, Dispatcher, F, Router
from aiogram.types import Message

from bots.common.actions import ActionResult, execute_actions
from bots.common.commands import ParsedCommand, parse_command, to_command_request
from bots.common.config import BotSettings, get_bot_settings
from bots.common.engine_client import EngineClient, EngineError, process_action_queue
from bots.common.intake import is_retryable_engine_error, send_event_with_retry
from bots.common.logging_config import configure_json_logging, install_request_middleware
from bots.common.telegram import (
    DELETE_ACTIONS,
    RESTRICT_ACTIONS,
    CachedAdminChecker,
    TelegramExecutor,
    admin_rights_report,
    build_review_keyboard,
    callback_to_event,
    chat_to_dict,
    diagnose_bot_rights,
    is_chat_admin,
    join_events_from_message,
    message_to_event,
    user_to_dict,
)
from bots.telegram_moderator import protection
from bots.telegram_moderator.media import prepare_media
from bots.telegram_moderator.ux import (
    HELP_TEXT,
    PRIVATE_COMMANDS,
    delete_command,
    private_actions,
    private_reply,
)

logger = logging.getLogger(__name__)

# Production delivery on 503 retries forever (cancellable); tests may set a finite limit.
EVENT_DELIVERY_MAX_ATTEMPTS: int | None = None

MODERATOR_COMMANDS: tuple[str, ...] = (
    "help",
    "rules",
    "report",
    "status",
    "diag",
    "staff",
    "link",
    "ec_link",
    "unlink",
    "check",
    "mode",
    "threshold",
    "warn",
    "unwarn",
    "warns",
    "warnlist",
    "mute",
    "smute",
    "dmute",
    "unmute",
    "mute_media",
    "mute_inline",
    "mute_invite",
    "mute_polls",
    "ban",
    "sban",
    "dban",
    "unban",
    "pban",
    "kick",
    "skick",
    "dkick",
    "wipe",
    "ro",
    "rooff",
    "wl",
    "addwl",
    "delwl",
    "un",
    "rank",
    "dryrun",
    "del",
    "pin",
    "unpin",
    "stats",
    "raid",
    "raidoff",
    "ping",
    "id",
    "chat",
    "lastlog",
    "me",
    "kickall",
    "kickalloff",
    "kickallnew",
    "kick_new",
    "kick_active",
    "kick_deleted",
    "autokick",
    "filter_stop_word",
    "setlog",
    "dellog",
    "testlog",
    "banlist",
    "reason",
    "dm",
    "purge",
    "purge_user",
    "botaddadmin",
    "botdeladmin",
    "reload_admins",
    "welcome",
    "msg",
    "on",
    "off",
    "topmsg",
    "statusmsg",
    "gban",
    "gunban",
    "gmute",
    "gunmute",
    "gkick",
    "gmsg",
    "gpin",
)

COMMAND_DESCRIPTIONS: dict[str, str] = {
    "link": "Подключить чат по коду",
    "ec_link": "Подключить чат по коду EasyContur",
    "unlink": "Удалить привязку, историю и настройки (владелец)",
    "check": "Проверить текст без действия",
    "mode": "Режим модерации",
    "threshold": "Пороги review/block",
    "warn": "Предупреждение",
    "unwarn": "Снять предупреждение",
    "warns": "Предупреждения пользователя",
    "warnlist": "Список предупреждений",
    "mute": "Мут",
    "smute": "Умный мут",
    "dmute": "Мут с удалением сообщений",
    "unmute": "Размут",
    "mute_media": "Запрет медиа",
    "mute_inline": "Запрет инлайна",
    "mute_invite": "Запрет приглашений",
    "mute_polls": "Запрет опросов",
    "ban": "Бан",
    "sban": "Умный бан",
    "dban": "Бан с удалением сообщений",
    "unban": "Разбан",
    "pban": "Бан и очистка",
    "kick": "Кик",
    "skick": "Умный кик",
    "dkick": "Кик с удалением сообщений",
    "wipe": "Массовое удаление сообщений",
    "ro": "Режим только чтения",
    "rooff": "Выключить режим только чтения",
    "wl": "Белый список",
    "addwl": "Добавить в белый список",
    "delwl": "Удалить из белого списка",
    "un": "Снять наказания",
    "diag": "Проверить права бота в группе · в ЛС",
    "staff": "Список модераторов · в ЛС",
    "rank": "Ранг: ответом, ID или @username + helper|moderator|senior|remove",
    "dryrun": "Тестовый режим: on|off|status",
    "del": "Удалить сообщение в ответе",
    "report": "Пожаловаться ответом на сообщение",
    "pin": "Закрепить сообщение",
    "unpin": "Открепить сообщение",
    "stats": "Статистика чата",
    "rules": "Правила чата",
    "raid": "Анти-рейд",
    "raidoff": "Выключить анти-рейд",
    "help": "Команды по категориям · в ЛС",
    "ping": "Проверка связи",
    "id": "Показать идентификаторы",
    "chat": "Информация о чате",
    "status": "Статус модерации · в ЛС",
    "lastlog": "Последние события журнала",
    "me": "Моя статистика",
    "kickall": "Массовый кик",
    "kickalloff": "Остановить массовый кик",
    "kickallnew": "Кик новых участников",
    "kick_new": "Кик новых участников",
    "kick_active": "Кик активных участников",
    "kick_deleted": "Кик удалённых аккаунтов",
    "autokick": "Автокик неактивных",
    "filter_stop_word": "Стоп-слова",
    "setlog": "Настроить журнал",
    "dellog": "Отключить журнал",
    "testlog": "Проверить журнал",
    "banlist": "Список банов",
    "reason": "Причина наказания",
    "dm": "Удалить сообщение",
    "purge": "Очистка сообщений",
    "purge_user": "Очистка сообщений пользователя",
    "botaddadmin": "Добавить админа бота",
    "botdeladmin": "Удалить админа бота",
    "reload_admins": "Обновить список админов",
    "welcome": "Приветствие",
    "msg": "Отправить сообщение",
    "on": "Включить",
    "off": "Выключить",
    "topmsg": "Топ авторов",
    "statusmsg": "Текст статуса",
    "gban": "Глобальный бан",
    "gunban": "Снять глобальный бан",
    "gmute": "Глобальный мут",
    "gunmute": "Снять глобальный мут",
    "gkick": "Глобальный кик",
    "gmsg": "Глобальное сообщение",
    "gpin": "Глобальный пин",
}

LINK_RE = re.compile(r"/(link|ec_link|unlink)(?:@(\w+))?(?:\s+(.*))?", re.I | re.S)


router = Router()


def parse_moderator_command(
    raw_text: str,
    *,
    reply_user_id: str | int | None = None,
    reply_message_id: str | int | None = None,
    bot_username: str | None = None,
    mentions: list[str] | None = None,
) -> ParsedCommand | None:
    """Парсит команду, оставляя только разрешённые канонические команды каталога."""
    if not raw_text or not raw_text.strip():
        return None
    parsed = parse_command(
        raw_text,
        reply_user_id=str(reply_user_id) if reply_user_id is not None else None,
        reply_message_id=str(reply_message_id) if reply_message_id is not None else None,
        bot_username=bot_username,
        mentions=mentions,
    )
    if parsed is None or parsed.command not in MODERATOR_COMMANDS:
        return None
    return parsed


def _is_slash_command(text: str) -> bool:
    return text.lstrip().startswith("/")


def _action_to_dict(action: Any) -> dict[str, Any]:
    if isinstance(action, dict):
        return dict(action)
    model_dump: Callable[[], Mapping[str, object]] | None = getattr(action, "model_dump", None)
    if callable(model_dump):
        return dict(model_dump())
    return dict(action)


def _reply_action(text: str, reply_to: Any) -> dict[str, Any]:
    return {
        "type": "reply",
        "text": text,
        "params": {"reply_to_message_id": str(reply_to) if reply_to else None},
    }


def _confirmation_markup(command: str, token: str) -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [
                {
                    "text": "✅ Подтвердить",
                    "callback_data": f"confirm:{command}:{token}:yes",
                },
                {
                    "text": "Отмена",
                    "callback_data": f"confirm:{command}:{token}:no",
                },
            ]
        ]
    }


def _attach_reply_target(actions: list[Any], message_id: Any) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for raw in actions:
        copy = _action_to_dict(raw)
        if copy.get("type") in {"reply", "warn"}:
            params = dict(copy.get("params") or {})
            params.setdefault("reply_to_message_id", str(message_id) if message_id else None)
            copy["params"] = params
        result.append(copy)
    return result


def _extract_reply_target(message: Message) -> tuple[str | None, str | None]:
    reply = getattr(message, "reply_to_message", None)
    if reply is None:
        return None, None
    reply_message_id = str(reply.message_id) if getattr(reply, "message_id", None) else None
    reply_from = getattr(reply, "from_user", None)
    reply_user_id = str(reply_from.id) if reply_from is not None else None
    return reply_user_id, reply_message_id


def _is_anonymous_admin(message: Message) -> bool:
    sender_chat = getattr(message, "sender_chat", None)
    chat = getattr(message, "chat", None)
    if sender_chat is None or chat is None:
        return False
    sender_chat_id = getattr(sender_chat, "id", None)
    chat_id = getattr(chat, "id", None)
    if sender_chat_id is None or chat_id is None:
        return False
    return str(sender_chat_id) == str(chat_id)


async def _is_fresh_chat_admin(message: Message, bot: Bot, chat_id: Any) -> bool:
    if _is_anonymous_admin(message):
        return True
    if getattr(message, "sender_chat", None) is not None:
        return False
    from_user = getattr(message, "from_user", None)
    if from_user is None:
        return False
    return await is_chat_admin(bot, chat_id, from_user.id)


async def _send_reply(
    executor: TelegramExecutor,
    chat_id: Any,
    text: str,
    message_id: Any = None,
) -> None:
    try:
        await executor.reply(
            chat_id=chat_id,
            text=text,
            reply_to_message_id=message_id,
            params={},
        )
    except Exception as exc:
        logger.warning("Не удалось отправить ответ в чат %s: %s", chat_id, exc)


def _coerce_incident_id(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _delivery_ids(
    *,
    bot: Any = None,
    executor: Any = None,
    source: Any = None,
    event_update: Any = None,
) -> tuple[str | int | None, str | int | None]:
    """Извлечь стабильные bot_id/update_id из реального Telegram-апдейта."""
    bot_id: str | int | None = None
    for candidate in (bot, getattr(executor, "bot", None), getattr(source, "bot", None)):
        if candidate is not None:
            value = getattr(candidate, "id", None)
            if value is not None:
                bot_id = value
                break
    update_id: str | int | None = None
    for candidate in (event_update, source):
        if candidate is not None:
            value = getattr(candidate, "update_id", None)
            if value is not None:
                update_id = value
                break
    return bot_id, update_id


def _event_message_id(event: dict[str, Any], message: Message | None) -> str | None:
    if message is not None and getattr(message, "message_id", None) is not None:
        return str(message.message_id)
    payload = event.get("message")
    if isinstance(payload, dict) and payload.get("id") is not None:
        return str(payload["id"])
    return None


def _event_verdict(response: dict[str, Any], incident_id: int | None) -> dict[str, Any]:
    return {
        "source": "event",
        "verdict": response.get("verdict"),
        "action": response.get("action"),
        "score": response.get("score"),
        "category": response.get("category"),
        "categories": list(response.get("categories") or []),
        "layer": response.get("layer"),
        "explanation": response.get("explanation"),
        "incident_id": incident_id,
        "requires_manual_review": bool(response.get("requires_manual_review", False)),
    }


def _command_verdict(command: str, response: dict[str, Any]) -> dict[str, Any]:
    return {
        "source": "command",
        "command": command,
        "ok": bool(response.get("ok", True)),
        "error": response.get("error"),
        "text": response.get("text"),
    }


def _journal_items(
    *,
    chat_id: Any,
    incident_id: int | None,
    message_id: Any,
    actions: list[dict[str, Any]],
    results: list[ActionResult],
    verdict: dict[str, Any],
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for index, action in enumerate(actions):
        action_dict = _action_to_dict(action)
        action_type = str(action_dict.get("type", ""))
        if index < len(results):
            result = results[index]
        else:
            result = ActionResult(action_type, False, "результат не получен")
        target = action_dict.get("message_id") or message_id
        items.append(
            {
                "platform": "telegram",
                "external_chat_id": str(chat_id),
                "incident_id": incident_id,
                "message_id": str(target) if target is not None else None,
                "action_type": action_type,
                "verdict": dict(verdict),
                "attempt": {
                    "type": action_type,
                    "payload": action_dict,
                    "chat_id": str(chat_id),
                    "index": index,
                    "attempted": True,
                },
                "result": {
                    "ok": bool(result.ok),
                    "detail": result.detail,
                    "error_type": result.error_type,
                    "error_code": result.error_code,
                },
            }
        )
    return items


async def _report_action_results(client: EngineClient, items: list[dict[str, Any]]) -> None:
    if not items:
        return
    report = getattr(client, "report_action_results", None)
    if report is None:
        return
    try:
        await report(items)
    except EngineError as exc:
        logger.warning("Не удалось отправить журнал действий: %s", exc)
    except Exception as exc:
        logger.warning("Ошибка отправки журнала действий: %s", exc)


async def _handle_binding(
    message: Message,
    command: str,
    argument: str,
    bot: Bot,
    client: EngineClient,
    executor: TelegramExecutor,
) -> None:
    chat_id = message.chat.id
    actor = message.from_user
    if message.chat.type not in {"group", "supergroup"}:
        return
    await delete_command(message, executor)
    if (
        not actor
        or actor.is_bot
        or getattr(message, "sender_chat", None) is not None
        or getattr(message, "forward_origin", None) is not None
        or getattr(message, "via_bot", None) is not None
    ):
        return
    try:
        member = await bot.get_chat_member(chat_id=chat_id, user_id=actor.id)
        status = _normalize_member_status(member.status)
    except Exception:
        await private_reply(message, executor, "Не удалось проверить права в группе.", delete=False)
        return
    try:
        if command == "unlink":
            if status != "creator":
                text = "Отключить чат может только владелец группы."
            elif not argument:
                code = executor.request_unlink(chat_id, actor.id)
                warning = (
                    f"Внимание! Отключение группы {message.chat.title} ({chat_id}) безвозвратно "
                    "удалит историю модерации и настройки чата в сервисе. "
                    "Для подтверждения в течение 2 минут отправьте в этой группе:\n"
                    f"/unlink {code}"
                )
                if not await private_reply(message, executor, warning, delete=False):
                    executor.confirm_unlink(chat_id, actor.id, code)
                return
            elif not executor.confirm_unlink(chat_id, actor.id, argument):
                text = "Подтверждение неверно или истекло. Начните заново: /unlink"
            else:
                await client.unlink_chat(external_chat_id=str(chat_id), actor_telegram_id=actor.id)
                text = "Чат отключён. Для нового подключения используйте /link с новым кодом."
        elif status not in {"creator", "administrator"}:
            text = "Недостаточно прав: подключить чат может только администратор."
        elif not re.fullmatch(r"[A-Za-z0-9_-]{4,32}", argument):
            text = "Использование: /link <код из панели>"
        else:
            result = await client.link_chat(
                code=argument.upper(),
                platform="telegram",
                external_chat_id=str(chat_id),
                title=message.chat.title,
                actor_telegram_id=actor.id,
            )
            text = (
                f"Чат подключён к платформе (организация #{result.get('org_id')}).\n"
                "Проверьте права бота на удаление сообщений и ограничение участников."
            )
    except EngineError as exc:
        verb = "отключить" if command == "unlink" else "подключить"
        reason = {
            400: "Код приглашения недействителен или истёк.",
            403: "Организация недоступна.",
            404: "Чат не подключён.",
            409: (
                "Не удалось подтвердить отключение. Проверьте привязку в панели."
                if command == "unlink"
                else "Чат уже привязан. Для смены организации владелец должен подтвердить "
                "отключение через /unlink или в панели. История модерации и настройки удалятся."
            ),
            429: "Достигнут лимит. Проверьте настройки в панели.",
        }.get(exc.status_code or 0, "Повторите попытку позже.")
        text = f"Не удалось {verb} чат: {reason}"
    await private_reply(message, executor, text, delete=False)


def _incident_buttons(actions: list[dict[str, Any]], incident_id: int, chat_id: str) -> None:
    # A log chat's admins cannot authorize moderation in the source chat.
    for action in actions:
        if action.get("type") != "notify":
            continue
        params = dict(action.get("params") or {})
        if str(params.get("log_chat_id") or chat_id) != chat_id:
            params.pop("review", None)
        action["params"] = params

    for kind in ("reply", "notify"):
        for action in actions:
            if action.get("type") != kind:
                continue
            params = action["params"]
            if params.get("reply_markup") or str(params.get("log_chat_id") or chat_id) != chat_id:
                continue
            rows = []
            if params.get("review"):
                keyboard = build_review_keyboard(incident_id)
                rows = keyboard.model_dump(exclude_none=True)["inline_keyboard"]
            rows.append([{"text": "Обжаловать", "callback_data": f"appeal:{incident_id}"}])
            params["reply_markup"] = {"inline_keyboard": rows}
            if kind == "reply":
                params["allow_sending_without_reply"] = True
            return


async def _handle_event(
    event: dict[str, Any],
    message: Message | None,
    client: EngineClient,
    executor: TelegramExecutor,
    *,
    callback_id: str | None = None,
    raise_on_error: bool = False,
) -> None:
    try:
        response = await send_event_with_retry(
            client.send_event,
            event,
            max_attempts=EVENT_DELIVERY_MAX_ATTEMPTS,
        )
    except EngineError as exc:
        logger.warning("Движок недоступен при обработке события: статус %s", exc.status_code)
        if raise_on_error or is_retryable_engine_error(exc):
            raise
        return
    if response.get("dry_run") or (
        event.get("type") != "command"
        and (response.get("trace") or {}).get("L0", {}).get("unknown_chat")
    ):
        return
    raw_actions = response.get("actions") or []
    if not raw_actions:
        return
    chat_payload = event.get("chat") or {}
    chat_id = str(chat_payload.get("external_id") or (message.chat.id if message else ""))
    message_id = _event_message_id(event, message)
    reply_target = message.message_id if message is not None else message_id
    actions = _attach_reply_target(raw_actions, reply_target)
    if any(a.get("type") == "delete_message" for a in actions):
        for action in actions:
            if action.get("type") == "reply":
                action["params"].setdefault("allow_sending_without_reply", True)
    incident_id = _coerce_incident_id(response.get("incident_id"))
    if incident_id and incident_id > 0 and event.get("type") in {"message", "edit"}:
        _incident_buttons(actions, incident_id, chat_id)
    if any(a["type"] in DELETE_ACTIONS | RESTRICT_ACTIONS for a in actions):
        allowed = await executor.can_execute(int(chat_id), actions)
        results = []
        failed = not allowed
        for action in actions:
            kind = action["type"]
            if not allowed and kind in DELETE_ACTIONS | RESTRICT_ACTIONS:
                results.append(ActionResult(kind, False, _PROMOTE, "MissingBotRights"))
                continue
            if failed and kind in {"reply", "answer_callback", "notify"}:
                params = dict(action.get("params") or {})
                params.pop("reply_markup", None)
                params.pop("review", None)
                action = {**action, "text": _PROMOTE, "params": params}
            result = (
                await execute_actions([action], executor, chat_id=chat_id, callback_id=callback_id)
            )[0]
            results.append(result)
            if kind in DELETE_ACTIONS | RESTRICT_ACTIONS and not result.ok:
                failed = True
    else:
        results = await execute_actions(actions, executor, chat_id=chat_id, callback_id=callback_id)
    verdict = _event_verdict(response, incident_id)
    items = _journal_items(
        chat_id=chat_id,
        incident_id=incident_id,
        message_id=message_id,
        actions=actions,
        results=results,
        verdict=verdict,
    )
    await _report_action_results(client, items)


_PROMOTE = (
    "Telegram не подтвердил действие. Владельцу группы: назначьте бота администратором "
    "Telegram с правами ограничивать участников и удалять сообщения. "
    "Проверьте права бота через /diag."
)


async def _execute_moderation(
    message: Message,
    client: EngineClient,
    executor: TelegramExecutor,
    command: str,
    response: dict[str, Any],
    actions: list[dict[str, Any]],
    *,
    report_group: int | None = None,
) -> bool:
    chat_id = report_group or message.chat.id
    operations = [a for a in actions if a["type"] not in {"reply", "warn"}]
    allowed = await executor.can_execute(chat_id, operations)
    if allowed:
        results = await execute_actions(operations, executor, chat_id=str(chat_id))
    else:
        results = [ActionResult(a["type"], False, _PROMOTE, "MissingBotRights") for a in operations]
    failed = not all(r.ok for r in results)
    unsynced = False
    journal = _journal_items(
        chat_id=chat_id,
        incident_id=None,
        message_id=message.message_id if report_group is None else None,
        actions=operations,
        results=results,
        verdict=_command_verdict(command, {**response, "ok": not failed, "text": None}),
    )
    inline = []
    for item, result in zip(journal, results, strict=True):
        params = item["attempt"]["payload"].get("params") or {}
        if not params.get("execution_id"):
            item["attempt"]["attempted"] = allowed
            inline.append(item)
            continue
        try:
            ack = await client.complete_action_queue_item(
                params["execution_id"],
                ok=result.ok,
                detail=result.detail,
                error_type=result.error_type,
                error_code=result.error_code,
                idempotency_key=params["idempotency_key"],
                claim_generation=1,
            )
            if ack.get("ok") is not True:
                unsynced = True
        except EngineError:
            unsynced = True
    if failed or unsynced:
        text = _PROMOTE if failed else "Telegram выполнил действие."
        if failed and any(r.ok for r in results):
            text = "Команда выполнена частично. " + text
        if unsynced:
            text += " Не удалось подтвердить запись результата в журнале. Проверьте состояние в Telegram."
        if report_group is None:
            await private_reply(
                message,
                executor,
                text,
                delete=False,
                prompt=not (response.get("silent") or response.get("dry_run")),
            )
    elif not response.get("silent"):
        replies = [a for a in actions if a["type"] in {"reply", "warn"}][:1]
        if replies:
            sent = await execute_actions(replies, executor, chat_id=str(chat_id))
            inline.extend(
                _journal_items(
                    chat_id=chat_id,
                    incident_id=None,
                    message_id=message.message_id,
                    actions=replies,
                    results=sent,
                    verdict=_command_verdict(command, response),
                )
            )
    await _report_action_results(client, inline)
    return bool(operations) and not failed and not unsynced


async def _prepare_admin_grant(
    parsed: ParsedCommand, message: Message, bot: Bot, executor: TelegramExecutor
) -> bool:
    usage = "Укажите /botaddadmin ID или /botaddadmin @username либо ответьте на сообщение пользователя."
    hint = "Не удалось подтвердить участника. Ответьте на его сообщение или укажите числовой ID."
    chat_id = message.chat.id
    reply = message.reply_to_message
    # Do not let the generic parser silently prefer a reply over an explicit target.
    tokens = parsed.raw_text.strip().lstrip("/!.").split()[1:]
    handle = None
    if reply is not None:
        author = getattr(reply, "from_user", None)
        if tokens or not author or author.is_bot or getattr(reply, "sender_chat", None):
            await private_reply(message, executor, usage, delete=False)
            return False
        target = author.id
    elif len(tokens) == 1 and re.fullmatch(r"[1-9][0-9]{0,15}", tokens[0]):
        target = int(tokens[0])
    elif len(tokens) == 1 and re.fullmatch(r"@[A-Za-z0-9_]{1,32}", tokens[0]):
        handle = tokens[0][1:].lower()
        target = executor.recent_sender(chat_id, handle)
    else:
        await private_reply(message, executor, usage, delete=False)
        return False
    if not target or not message.from_user or target == message.from_user.id:
        await private_reply(message, executor, hint, delete=False)
        return False
    try:
        peer = await bot.get_chat_member(chat_id=chat_id, user_id=target)
    except Exception:
        await private_reply(message, executor, hint, delete=False)
        return False
    user = getattr(peer, "user", None)
    if (
        _normalize_member_status(peer.status) not in {"member", "administrator"}
        or not user
        or user.id != target
        or user.is_bot
        or (handle and (user.username or "").lower() != handle)
    ):
        await private_reply(message, executor, hint, delete=False)
        return False
    parsed.target_user_id = str(target)
    parsed.target_username = handle
    parsed.args = []
    return True


async def _handle_command(
    parsed: ParsedCommand,
    message: Message,
    client: EngineClient,
    executor: TelegramExecutor,
    is_admin: bool,
    *,
    creator: bool = False,
) -> None:
    chat = message.chat
    chat_id = chat.id
    from_user = message.from_user
    sender_chat = getattr(message, "sender_chat", None)
    actor_id = (
        str(from_user.id)
        if from_user is not None
        else (str(sender_chat.id) if sender_chat is not None else "0")
    )
    actor_username = (
        getattr(from_user, "username", None)
        if from_user is not None
        else getattr(sender_chat, "username", None)
    )
    actor_name = (
        getattr(from_user, "full_name", None)
        if from_user is not None
        else getattr(sender_chat, "title", None)
    )
    request = to_command_request(
        platform="telegram",
        chat_id=str(chat_id),
        chat_title=chat.title,
        actor_id=actor_id,
        actor_username=actor_username,
        actor_name=actor_name,
        actor_is_admin=is_admin,
        parsed=parsed,
    )
    if parsed.command in {"rank", "botaddadmin"}:
        if not is_admin or sender_chat is not None or not from_user or from_user.is_bot:
            return
        if parsed.command == "rank":
            request["meta"]["telegram_creator"] = creator
    try:
        response = await client.send_command(request)
    except EngineError as exc:
        if parsed.command in PRIVATE_COMMANDS:
            await private_reply(message, executor, f"Ошибка: {exc}", delete=False, prompt=False)
        else:
            await _send_reply(executor, chat_id, f"Ошибка: {exc}", message.message_id)
        return
    prompt = not (
        parsed.quiet
        or parsed.command == "welcome"
        or response.get("dry_run")
        or response.get("silent")
    )
    if response.get("ok") is not True or response.get("error"):
        if response.get("silent"):
            if parsed.command not in PRIVATE_COMMANDS:
                await delete_command(message, executor)
            return
        response = {
            **response,
            "ok": False,
            "actions": [],
            "text": response.get("text") or response.get("error") or "Команда отклонена.",
        }
    elif response.get("requires_confirmation"):
        if parsed.command in PRIVATE_COMMANDS:
            # Confirmation callbacks require group context. Never publish private content.
            await private_reply(
                message,
                executor,
                "Не удалось подтвердить команду в ЛС.",
                delete=False,
                prompt=prompt,
            )
            return
        token = str(response.get("confirmation_token") or "")
        text = str(response.get("text") or "Подтвердите действие.")
        await executor.reply(
            chat_id=chat_id,
            text=text,
            reply_to_message_id=message.message_id,
            params={"reply_markup": _confirmation_markup(parsed.command, token)},
        )
        return
    message_id_value = str(message.message_id) if message.message_id is not None else None
    if parsed.command == "diag":
        if not bool(response.get("ok", True)):
            diag_error = str(
                response.get("text")
                or response.get("error")
                or "Недостаточно прав для диагностики."
            )
            actions = _attach_reply_target(
                [_reply_action(diag_error, message.message_id)], message.message_id
            )
            results = await private_actions(actions, message, executor, prompt=prompt)
            verdict = _command_verdict(parsed.command, response)
            items = _journal_items(
                chat_id=chat_id,
                incident_id=_coerce_incident_id(response.get("incident_id")),
                message_id=message_id_value,
                actions=actions,
                results=results,
                verdict=verdict,
            )
            await _report_action_results(client, items)
            return
        raw_actions = [_action_to_dict(item) for item in response.get("actions") or []]
        other_actions = [item for item in raw_actions if item.get("type") != "bot_diag"]
        report_text = await diagnose_bot_rights(getattr(executor, "bot", None), chat_id)
        diag_ok = not report_text.startswith("Не удалось проверить права бота")
        prepared_other = _attach_reply_target(other_actions, message.message_id)
        prepared_other.append(_reply_action(report_text, None))
        actions = [{"type": "bot_diag", "params": {}}, *prepared_other]
        other_results = await private_actions(prepared_other, message, executor, prompt=prompt)
        results = [ActionResult("bot_diag", diag_ok, report_text), *other_results]
        verdict = _command_verdict(parsed.command, response)
        items = _journal_items(
            chat_id=chat_id,
            incident_id=_coerce_incident_id(response.get("incident_id")),
            message_id=message_id_value,
            actions=actions,
            results=results,
            verdict=verdict,
        )
        await _report_action_results(client, items)
        return
    raw_actions = response.get("actions") or []
    actions = _attach_reply_target(raw_actions, message.message_id)
    result_text = response.get("text")
    if parsed.command == "purge":
        for action in actions:
            if action["type"] == "delete_range":
                params = action.setdefault("params", {})
                count = params.get("count")
                if type(count) is int and 1 <= count <= 100:
                    params["message_ids"] = list(
                        range(max(1, message.message_id - count), message.message_id)
                    )
    if (
        result_text
        and not response.get("silent")
        and not any(a["type"] in {"warn", "reply"} for a in actions)
    ):
        actions.append(_reply_action(str(result_text), message.message_id))
    if not actions:
        return
    if any(a["type"] in RESTRICT_ACTIONS | DELETE_ACTIONS for a in actions):
        await _execute_moderation(message, client, executor, parsed.command, response, actions)
        return
    if parsed.command in PRIVATE_COMMANDS:
        results = await private_actions(actions, message, executor, prompt=prompt)
    else:
        results = await execute_actions(actions, executor, chat_id=str(chat_id))
    incident_id = _coerce_incident_id(response.get("incident_id"))
    verdict = _command_verdict(parsed.command, response)
    items = _journal_items(
        chat_id=chat_id,
        incident_id=incident_id,
        message_id=message_id_value,
        actions=actions,
        results=results,
        verdict=verdict,
    )
    await _report_action_results(client, items)


async def _bot_added(
    chat: Any,
    client: EngineClient,
    executor: TelegramExecutor,
    bot_id: str | int | None,
    update_id: str | int | None,
) -> None:
    if chat.type not in {"group", "supergroup"}:
        return
    event = {"type": "bot_added", "platform": "telegram", "chat": chat_to_dict(chat)}
    if bot_id is not None:
        event["bot_id"] = bot_id
    if update_id is not None:
        event["update_id"] = f"{update_id}:bot_added"
    try:
        response = await send_event_with_retry(
            client.send_event, event, max_attempts=EVENT_DELIVERY_MAX_ATTEMPTS
        )
    except EngineError as exc:
        logger.warning("Ошибка проверки привязки чата: статус %s", exc.status_code)
        if is_retryable_engine_error(exc):
            raise
        return
    if response.get("dry_run") or (response.get("trace") or {}).get("L0", {}).get("duplicate"):
        return
    hints = [a["text"] for a in response.get("actions", []) if a.get("type") == "reply"]
    if hints:
        await _send_reply(executor, chat.id, hints[0])
        return
    try:
        report = await admin_rights_report(executor.bot, chat.id)
    except Exception:
        logger.warning("Не удалось проверить права бота в чате %s", chat.id)
        return
    await _send_reply(executor, chat.id, report)


async def on_new_chat_members(
    message: Message,
    bot: Bot,
    client: EngineClient,
    settings: BotSettings,
    executor: TelegramExecutor,
    checker: CachedAdminChecker,
    *,
    event_update: Any = None,
) -> None:
    chat = message.chat
    members = message.new_chat_members or []
    bot_id, update_id = _delivery_ids(bot=bot, source=message, event_update=event_update)
    bot_added = any(getattr(member, "id", None) == bot.id for member in members)
    if bot_added:
        await _bot_added(chat, client, executor, bot_id, update_id)
    join_events = join_events_from_message(message, bot_id=bot_id, update_id=update_id)
    if len(join_events) > 1 and update_id is not None:
        # Один Telegram-апдейт с несколькими участниками — истинный fanout:
        # детерминированно различаем под-события, сохраняя реальный update_id как префикс.
        for index, join_event in enumerate(join_events):
            member = join_event.get("user") or {}
            discriminator = member.get("id")
            if discriminator is None:
                discriminator = index
            join_event["update_id"] = f"{update_id}:join:{discriminator}"
    for event in join_events:
        await _handle_event(event, None, client, executor)


async def _deliver_message(
    event: dict[str, Any],
    message: Message,
    bot: Bot,
    client: EngineClient,
    executor: TelegramExecutor,
) -> None:
    payload = event["message"]
    kinds = {item["kind"] for item in payload["attachments"]}
    if not payload["text"] and not kinds:
        return
    plans = {
        "hash": {"document"},
        "vision": {"photo", "animation"},
        "stt": {"voice", "video_note"},
        "stickers": {"sticker"},
    }
    if any(kinds & supported for supported in plans.values()):
        try:
            async with asyncio.timeout(2):
                plan = await client.media_plan(event)
        except (EngineError, TimeoutError, ValueError):
            plan = None
        if plan in plans and kinds & plans[plan]:
            data = await prepare_media(message, bot, plan)
            if data:
                event = {**event, "media": {"kind": plan, "data": data}}
    await _handle_event(event, message, client, executor)


async def on_message(
    message: Message,
    bot: Bot,
    client: EngineClient,
    settings: BotSettings,
    executor: TelegramExecutor,
    checker: CachedAdminChecker,
    *,
    event_update: Any = None,
) -> None:
    new_id = getattr(message, "migrate_to_chat_id", None)
    if new_id is not None:
        if message.chat.type == "group" and message.chat.id < 0 and new_id < 0:
            try:
                await client.migrate_chat(
                    external_chat_id=str(message.chat.id), migrate_to_chat_id=str(new_id)
                )
            except EngineError as exc:
                logger.warning("Не удалось перенести привязку группы: статус %s", exc.status_code)
        return
    if message.chat.type == "private":
        parsed_dm = parse_command(
            message.text or "", bot_username=settings.telegram_moderator_bot_username or None
        )
        if (
            parsed_dm
            and parsed_dm.command in {"help", "start"}
            and message.from_user
            and executor.allow_command(message.from_user.id)
        ):
            await private_reply(message, executor, HELP_TEXT)
        return
    if message.new_chat_members:
        await on_new_chat_members(
            message,
            bot,
            client,
            settings,
            executor,
            checker,
            event_update=event_update,
        )
    chat = message.chat
    chat_id = chat.id
    # Captions are untrusted moderation text, never commands (including aliases).
    text = message.text or ""
    sender = message.from_user
    if sender and getattr(sender, "username", None) and not getattr(message, "sender_chat", None):
        executor.remember_sender(chat_id, str(sender.username), sender.id)
    binding = LINK_RE.fullmatch((message.text or "").strip())
    if binding:
        command, target, argument = binding.groups()
        username = (settings.telegram_moderator_bot_username or "").lstrip("@")
        if (
            (not target or target.lower() == username.lower())
            and sender
            and executor.allow_command(sender.id)
        ):
            await _handle_binding(message, command.lower(), argument or "", bot, client, executor)
        return
    is_admin = False
    if message.from_user and not _is_slash_command(text):
        is_admin = await checker.is_admin(chat_id, message.from_user.id)
    if _is_anonymous_admin(message):
        is_admin = True
    if text:
        reply_user_id, reply_message_id = _extract_reply_target(message)
        parsed = parse_moderator_command(
            text,
            reply_user_id=reply_user_id,
            reply_message_id=reply_message_id,
            bot_username=settings.telegram_moderator_bot_username or None,
        )
        if parsed is None:
            if _is_slash_command(text):
                if not sender or is_admin or not executor.allow_command(sender.id):
                    return
                if await checker.is_admin(chat_id, sender.id):
                    return
                bot_id, update_id = _delivery_ids(
                    bot=bot, source=message, event_update=event_update
                )
                event = message_to_event(
                    message, is_admin=False, bot_id=bot_id, update_id=update_id
                )
                if not event:
                    return
                # Never forward another bot's command arguments to the moderation engine.
                event["message"] = {"id": str(message.message_id), "text": "/", "attachments": []}
                try:
                    if await client.media_plan(event) == "command":
                        await _handle_event(event, message, client, executor)
                except (EngineError, TimeoutError, ValueError):
                    return
                return
        else:
            if parsed.without_prefix and not is_admin:
                parsed = None
            if parsed is not None:
                if parsed.command in {"link", "ec_link", "unlink"}:
                    return
                if not _is_anonymous_admin(message) and (
                    message.from_user is None or getattr(message, "sender_chat", None) is not None
                ):
                    return
                if sender and not executor.allow_command(sender.id):
                    return
                if parsed.command == "help":
                    await private_reply(message, executor, HELP_TEXT, prompt=not parsed.quiet)
                    return
                if parsed.command == "report":
                    await protection.send_report(message, client, executor)
                    return
                if parsed.command in PRIVATE_COMMANDS:
                    await delete_command(message, executor)
                if parsed.command in {"rank", "botaddadmin"}:
                    actor = message.from_user
                    if not actor or actor.is_bot or getattr(message, "sender_chat", None):
                        return
                    try:
                        member = await bot.get_chat_member(chat_id=chat_id, user_id=actor.id)
                    except Exception:
                        return
                    status = _normalize_member_status(member.status)
                    if status not in {"administrator", "creator"}:
                        return
                    if parsed.command == "botaddadmin":
                        if await _prepare_admin_grant(parsed, message, bot, executor):
                            await _handle_command(parsed, message, client, executor, True)
                        return
                    handle = None
                    hint = "Не удалось найти участника в этом чате. Ответьте на его сообщение командой /rank helper или укажите числовой ID."
                    if len(parsed.args) == 2 and parsed.args[0].startswith("@"):
                        handle = parsed.args[0][1:].lower()
                        cached = executor.recent_sender(chat_id, handle)
                        if cached is None:
                            await private_reply(message, executor, hint, delete=False)
                            return
                        parsed.args[0] = str(cached)
                    if len(parsed.args) == 2 and re.fullmatch(r"[1-9][0-9]{0,19}", parsed.args[0]):
                        target = int(parsed.args[0])
                        try:
                            peer = await bot.get_chat_member(chat_id=chat_id, user_id=target)
                        except Exception:
                            await private_reply(message, executor, hint, delete=False)
                            return
                        peer_status = _normalize_member_status(peer.status)
                        live_name = getattr(getattr(peer, "user", None), "username", None)
                        if handle and (live_name or "").lower() != handle:
                            await private_reply(message, executor, hint, delete=False)
                            return
                        if (
                            target == actor.id
                            or peer_status == "creator"
                            or (status != "creator" and peer_status == "administrator")
                        ):
                            await private_reply(
                                message,
                                executor,
                                "Нельзя менять свой или старший ранг.",
                                delete=False,
                            )
                            return
                    await _handle_command(
                        parsed, message, client, executor, True, creator=status == "creator"
                    )
                    return
                is_admin = await _is_fresh_chat_admin(message, bot, chat_id)
                await _handle_command(parsed, message, client, executor, is_admin)
                return
    bot_id, update_id = _delivery_ids(bot=bot, source=message, event_update=event_update)
    if message.new_chat_members and update_id is not None:
        update_id = f"{update_id}:service:join"
    event = message_to_event(
        message,
        is_admin=is_admin,
        bot_id=bot_id,
        update_id=update_id,
    )
    if event is None:
        return
    await _deliver_message(event, message, bot, client, executor)


async def on_edited_message(
    message: Message,
    bot: Bot,
    client: EngineClient,
    executor: TelegramExecutor,
    checker: CachedAdminChecker,
    *,
    event_update: Any = None,
) -> None:
    if message.chat.type == "private":
        return
    is_admin = False
    if message.from_user:
        is_admin = await checker.is_admin(message.chat.id, message.from_user.id)
    if _is_anonymous_admin(message):
        is_admin = True
    bot_id, update_id = _delivery_ids(bot=bot, source=message, event_update=event_update)
    event = message_to_event(
        message,
        event_type="edit",
        is_admin=is_admin,
        bot_id=bot_id,
        update_id=update_id,
    )
    if event is None:
        return
    await _deliver_message(event, message, bot, client, executor)


_JOINED_MEMBER_STATUSES = {"member", "restricted"}


def _normalize_member_status(value: Any) -> str:
    return str(value or "").lower().split(".")[-1]


def _invite_link_from_update(update: Any, fallback_member: Any = None) -> str | None:
    invite = getattr(update, "invite_link", None)
    if invite is not None:
        value = getattr(invite, "invite_link", invite)
        if value:
            return str(value)
    if fallback_member is not None:
        value = getattr(fallback_member, "invite_link", None)
        if value:
            return str(value)
    return None


async def on_chat_member(
    update: Any,
    client: EngineClient,
    executor: TelegramExecutor,
    checker: CachedAdminChecker,
    *,
    bot: Any = None,
    event_update: Any = None,
) -> None:
    chat = getattr(update, "chat", None)
    new_member = getattr(update, "new_chat_member", None)
    if chat is None or new_member is None:
        return
    new_status = _normalize_member_status(getattr(new_member, "status", ""))
    if new_status not in _JOINED_MEMBER_STATUSES or (
        new_status == "restricted" and not getattr(new_member, "is_member", True)
    ):
        return
    old_member = getattr(update, "old_chat_member", None)
    if old_member is not None:
        old_status = _normalize_member_status(getattr(old_member, "status", ""))
        if old_status in {"administrator", "creator", "member"} or (
            old_status == "restricted" and getattr(old_member, "is_member", True)
        ):
            return
    member_user = getattr(new_member, "user", None)
    if member_user is None or getattr(member_user, "is_bot", False):
        return
    user = user_to_dict(member_user)
    if user is None:
        return
    bot_id, update_id = _delivery_ids(
        bot=bot, executor=executor, source=update, event_update=event_update
    )
    event: dict[str, Any] = {
        "type": "chat_member",
        "platform": "telegram",
        "chat": chat_to_dict(chat),
        "user": user,
        "member_status": new_status,
        "invite_link": _invite_link_from_update(update, new_member),
        "via_chat_folder_invite_link": bool(getattr(update, "via_chat_folder_invite_link", False)),
    }
    if bot_id is not None:
        event["bot_id"] = bot_id
    if update_id is not None:
        event["update_id"] = update_id
    await _handle_event(event, None, client, executor)


async def on_bot_membership(
    update: Any, executor: TelegramExecutor, client: EngineClient, *, event_update: Any = None
) -> None:
    if update.chat.type not in {"group", "supergroup"}:
        return
    old, new = update.old_chat_member, update.new_chat_member
    status = _normalize_member_status(new.status)
    previous = _normalize_member_status(old.status)
    if previous in {"left", "kicked"} or (previous == "restricted" and not old.is_member):
        if status in {"member", "administrator"} or (status == "restricted" and new.is_member):
            bot_id, update_id = _delivery_ids(
                executor=executor, source=update, event_update=event_update
            )
            await _bot_added(update.chat, client, executor, bot_id, update_id)
        return
    if previous != "administrator" or status not in {
        "member",
        "restricted",
        "administrator",
    }:
        return
    required = ("can_delete_messages", "can_restrict_members")
    if status != "administrator" or any(
        getattr(old, key, False) and not getattr(new, key, False) for key in required
    ):
        await executor.reply(
            chat_id=update.chat.id,
            text="Бот потерял права модерации. Назначьте его администратором с правами "
            "удалять сообщения и ограничивать участников. Проверка: /diag.",
            reply_to_message_id=None,
            params={},
        )


async def on_chat_join_request(
    update: Any,
    client: EngineClient,
    executor: TelegramExecutor,
    *,
    bot: Any = None,
    event_update: Any = None,
) -> None:
    chat = getattr(update, "chat", None)
    from_user = getattr(update, "from_user", None)
    if chat is None or from_user is None:
        return
    user = user_to_dict(from_user)
    if user is None:
        return
    bot_id, update_id = _delivery_ids(
        bot=bot, executor=executor, source=update, event_update=event_update
    )
    event: dict[str, Any] = {
        "type": "chat_join_request",
        "platform": "telegram",
        "chat": chat_to_dict(chat),
        "user": user,
        "invite_link": _invite_link_from_update(update),
        "via_chat_folder_invite_link": bool(getattr(update, "via_chat_folder_invite_link", False)),
    }
    if bot_id is not None:
        event["bot_id"] = bot_id
    if update_id is not None:
        event["update_id"] = update_id
    await _handle_event(event, None, client, executor)


async def on_callback_query(
    callback: Any,
    client: EngineClient,
    executor: TelegramExecutor,
    checker: CachedAdminChecker,
    *,
    bot: Any = None,
    event_update: Any = None,
) -> None:
    message = getattr(callback, "message", None)
    chat = getattr(message, "chat", None) if message is not None else None
    from_user = getattr(callback, "from_user", None)
    is_admin = False
    data = getattr(callback, "data", None) or ""
    if data.startswith("report:"):
        await protection.decide(callback, client, executor, _execute_moderation)
        return
    if data.startswith("appeal:"):
        match = re.fullmatch(r"appeal:([1-9][0-9]{0,18})", data)
        notice = "Апелляция недоступна."
        if match and chat is not None and from_user is not None:
            try:
                ticket = await client.support_appeal(
                    telegram_id=from_user.id,
                    username=getattr(from_user, "username", None),
                    incident_id=int(match[1]),
                )
                if ticket.get("ticket_id"):
                    notice = f"Апелляция принята: #{ticket['ticket_id']}"
            except EngineError:
                notice = "Не удалось подать апелляцию."
        with contextlib.suppress(Exception):
            await callback.answer(notice, show_alert=True)
        return
    if data.startswith(("review:", "confirm:")):
        if chat is not None and from_user is not None:
            is_admin = await is_chat_admin(bot or executor.bot, chat.id, from_user.id)
        if not is_admin:
            with contextlib.suppress(Exception):
                await callback.answer("Недостаточно прав.", show_alert=True)
            return
    bot_id, update_id = _delivery_ids(
        bot=bot, executor=executor, source=callback, event_update=event_update
    )
    event = callback_to_event(
        callback,
        is_admin=is_admin,
        bot_id=bot_id,
        update_id=update_id,
    )
    if event is None:
        answer: Callable[..., Awaitable[object]] | None = getattr(callback, "answer", None)
        if callable(answer):
            with contextlib.suppress(Exception):
                await answer()
        return
    callback_id = getattr(callback, "id", None)
    try:
        await _handle_event(
            event,
            None,
            client,
            executor,
            callback_id=str(callback_id) if callback_id is not None else None,
            raise_on_error=True,
        )
    except EngineError as exc:
        logger.warning("Ошибка обработки callback: %s", exc)
        answer = getattr(callback, "answer", None)
        if callable(answer):
            with contextlib.suppress(Exception):
                await answer("Ошибка", show_alert=False)


router.message()(on_message)
router.edited_message(F.chat.type != "private")(on_edited_message)
router.chat_member()(on_chat_member)
router.my_chat_member()(on_bot_membership)
router.chat_join_request()(on_chat_join_request)
router.callback_query()(on_callback_query)


async def setup_commands(bot: Bot) -> None:
    from aiogram.types import BotCommand

    commands = [
        BotCommand(command=name, description=COMMAND_DESCRIPTIONS[name])
        for name in MODERATOR_COMMANDS
    ]
    try:
        await bot.set_my_commands(commands)
    except Exception as exc:
        logger.info("Не удалось установить меню команд: %s", exc)


def build_dispatcher() -> Dispatcher:
    dispatcher = Dispatcher()
    if getattr(router, "parent_router", None) is not None:
        router._parent_router = None
    dispatcher.include_router(router)
    install_request_middleware(dispatcher)
    return dispatcher


ALLOWED_UPDATES: list[str] = [
    "message",
    "edited_message",
    "callback_query",
    "chat_member",
    "chat_join_request",
    "my_chat_member",
]


async def _action_queue_worker(
    client: EngineClient,
    executor: TelegramExecutor,
    interval: float = 3.0,
) -> None:
    while True:
        try:
            await process_action_queue(client, executor)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Ошибка фоновой обработки очереди действий: %s", exc)
        await asyncio.sleep(interval)


async def run() -> None:
    configure_json_logging()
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
    worker_task: asyncio.Task[None] | None = None
    night_task = asyncio.create_task(protection.night_worker(client, bot))
    try:
        await setup_commands(bot)
        worker_task = asyncio.create_task(_action_queue_worker(client, executor))
        await dispatcher.start_polling(
            bot,
            allowed_updates=ALLOWED_UPDATES,
            handle_as_tasks=False,
            client=client,
            settings=settings,
            executor=executor,
            checker=checker,
        )
    finally:
        night_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await night_task
        if worker_task is not None:
            worker_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await worker_task
        await client.close()
        await bot.session.close()


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
