"""Обработка команд модерации: наказания, чистка, списки, статистика, сетка."""

from __future__ import annotations

import re
import secrets
from datetime import UTC, datetime, timedelta
from html import escape

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache.base import Cache, get_cache
from app.core.events import Action, CommandRequest, CommandResult
from app.models.entities import (
    ActionExecution,
    BlacklistEntry,
    Chat,
    ChatSettings,
    Incident,
    Organization,
    Strike,
    UserActivity,
)
from app.services import chat_staff
from app.services.analysis_service import analyze_text
from app.services.event_service import CONNECT_HINT, ensure_settings, load_chat
from app.services.policy_service import bump_policy_version
from app.services.settings import get_brand_name
from app.services.stats import audit, dispatch_webhooks


async def _bump_policy(session: AsyncSession, chat: Chat, settings: ChatSettings) -> None:
    await bump_policy_version(session, chat, settings, created_by_user_id=None)


PUBLIC_COMMANDS = {
    "ping",
    "id",
    "chat",
    "help",
    "start",
    "rules",
    "report",
    "check",
    "me",
    "mode",
    "stats",
}

HELP_TEXT = """Команды модерации (префиксы / ! .; работают русские синонимы):
Наказания: warn/пред/варн, unwarn/анварн, warns, mute/мут, dmute, smute, unmute/размут, mute_media, mute_inline, mute_invite, mute_polls, ban/бан, pban, dban, sban, unban/разбан, kick/кик, dkick, skick, banlist, warnlist. Цель — ответом, @username или id. Время: 60s, 1m, 1h, 1d. Причина — следующей строкой. d* удаляет триггерное сообщение, s* работает тихо.
Анти-рейд: kickall, kickalloff, kickallnew, kick_active, ro [срок], rooff, raid, raidoff, unmuteall, unbanall, autokick.
Чистка: dm, wipe, purge, purge_user, kick_deleted.
Списки и права: wl/whitelist/белыйсписок, addwl, delwl, un, botaddadmin, botdeladmin, reload_admins, filter_stop_word, diag.
Чат: rules, welcome, pin, unpin, msg, on, off, report/жалоба, «созыв модерации».
Журнал и статистика: lastlog, setlog, dellog, testlog, status, statusmsg, me, stats/стата, topmsg.
Сетка: gban, gunban, gmute, gunmute, gkick, gmsg, gpin.
Служебные: ping, id, chat, help, check/проверка, mode, threshold, diag/диаг."""

TELEGRAM_HELP = """
Telegram: /staff, /rank [ID или @username] helper|moderator|senior|remove (или ответом), /dryrun on|off|status, /del ответом.
Админ Telegram: /botaddadmin ID или @username, либо ответом на сообщение."""

STOP_WORDS_HELP = "Использование: filter_stop_word add <слово> | del <слово> | list"

MAX_MINUTES = 365 * 1440
MUTES = {"mute", "smute", "dmute", "mute_media", "mute_inline", "mute_invite", "mute_polls"}
COUNT_DEFAULTS = {"topmsg": 10, "lastlog": 5, "purge": 50, "purge_user": 50, "wipe": 20}


def parse_duration_minutes(text: str) -> int | None:
    if not re.fullmatch(r"[1-9][0-9]{0,7}[smhd]", text):
        return None
    seconds = int(text[:-1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[text[-1]]
    return (seconds + 59) // 60 if seconds <= MAX_MINUTES * 60 else None


async def _resolve_target(session: AsyncSession, chat: Chat, req: CommandRequest) -> str | None:
    if req.target.user_id:
        return str(req.target.user_id)
    if req.target.username:
        username = req.target.username.lstrip("@").lower()
        stmt = (
            select(UserActivity.platform_user_id)
            .where(
                UserActivity.chat_id == chat.id,
                func.lower(UserActivity.username) == username,
            )
            .limit(2)
        )
        ids = (await session.scalars(stmt)).all()
        return ids[0] if len(ids) == 1 else None
    return None


async def _ensure_activity(
    session: AsyncSession, chat: Chat, user_id: str, username: str | None = None
) -> UserActivity:
    stmt = select(UserActivity).where(
        UserActivity.chat_id == chat.id,
        UserActivity.platform_user_id == str(user_id),
    )
    activity = (await session.execute(stmt)).scalar_one_or_none()
    if activity is None:
        now = datetime.now(UTC)
        activity = UserActivity(
            chat_id=chat.id,
            platform_user_id=str(user_id),
            username=username,
            first_seen=now,
            last_seen=now,
        )
        session.add(activity)
        await session.flush()
    return activity


def _is_admin(req: CommandRequest, settings: ChatSettings) -> bool:
    if req.actor.is_admin:
        return True
    if req.actor.id in (settings.admins or []):
        return True
    return bool(
        req.actor.username
        and req.actor.username.lower() in {a.lower() for a in (settings.admins or [])}
    )


def _reason(req: CommandRequest, default: str = "нарушение правил чата") -> str:
    if req.reason:
        return req.reason.strip()
    if req.meta.get("reason"):
        return str(req.meta["reason"]).strip()
    return default


def _duration_from(req: CommandRequest) -> int | None:
    if "duration_minutes" in req.meta:
        value = req.meta["duration_minutes"]
        if type(value) is int and 1 <= value <= MAX_MINUTES and not req.args:
            return value
        return None
    return parse_duration_minutes(req.args[0]) if len(req.args) == 1 else None


def _short(text: str) -> str:
    # Telegram counts UTF-16 units, not Python code points.
    encoded = text.encode("utf-16-le", "replace")
    return text if len(encoded) <= 8190 else encoded[:8188].decode("utf-16-le", "ignore") + "…"


def _error(text: str) -> CommandResult:
    return CommandResult(text=text, error=text, ok=False, silent=False)


async def _plan_sanction(
    session: AsyncSession, chat: Chat, req: CommandRequest, action: Action, reason: str
) -> None:
    if chat.platform != "telegram":
        await apply_sanction(session, chat, action, reason, req.target.username)
        return
    # Already claimed by the requesting adapter. Never retry a manual command via polling.
    now = datetime.now(UTC)
    row = ActionExecution(
        org_id=chat.org_id,
        chat_id=chat.id,
        platform=chat.platform,
        external_chat_id=chat.external_id,
        action_type=action.type,
        verdict={"source": "command", "command": req.command, "actor_id": req.actor.id},
        attempt={"payload": action.model_dump(), "reason": reason, "username": req.target.username},
        diagnostics={"inline_sanction": True},
        status="in_progress",
        claimed_at=now,
        lease_until=now + timedelta(minutes=5),
        attempts=1,
        max_attempts=1,
        claim_generation=1,
    )
    session.add(row)
    await session.flush()
    action.params["execution_id"] = row.id
    action.params["idempotency_key"] = row.idempotency_key


async def apply_sanction(
    session: AsyncSession, chat: Chat, action: Action, reason: str, username: str | None
) -> None:
    user_id = str(action.user_id)
    if action.type in {"unmute", "unban"}:
        stmt = select(Strike).where(
            Strike.chat_id == chat.id,
            Strike.platform_user_id == user_id,
            Strike.kind == action.type[2:],
            Strike.active.is_(True),
        )
        for strike in (await session.execute(stmt)).scalars().all():
            strike.active = False
    elif action.type in {"mute", "ban"}:
        minutes = action.duration_minutes
        session.add(
            Strike(
                chat_id=chat.id,
                platform_user_id=user_id,
                kind=action.type,
                reason=reason,
                duration_minutes=minutes,
                active=True,
                expires_at=datetime.now(UTC) + timedelta(minutes=minutes) if minutes else None,
            )
        )
        activity = await _ensure_activity(session, chat, user_id, username)
        activity.strikes_count += 1
    await session.flush()


async def handle_command(
    session: AsyncSession,
    req: CommandRequest,
    *,
    cache: Cache | None = None,
) -> CommandResult:
    cache = cache or get_cache()
    if await cache.incr(f"commands:{req.platform}:{req.actor.id}", 10) > 35:
        return CommandResult(ok=False, silent=True, error="Слишком много команд.")
    brand = await get_brand_name(session)
    chat = await load_chat(session, req.platform, req.chat.external_id)
    if chat is None:
        if req.platform == "telegram":
            if req.raw_text and not req.raw_text.lstrip().startswith(("/", "!", ".")):
                return CommandResult(ok=False, silent=True)
            return _error(CONNECT_HINT)
        return _error("Чат не подключён к платформе.")
    org = await session.get(Organization, chat.org_id)
    if (
        org is None
        or org.status != "approved"
        or org.is_demo
        or org.deleted_at is not None
        or chat.status != "active"
    ):
        return _error("Нужен активный чат одобренной организации.")
    settings = ensure_settings(chat)
    cmd = req.command.lower().strip().lstrip("/!.")
    aliases = {
        "пред": "warn",
        "предупреждение": "warn",
        "варн": "warn",
        "снятьпред": "unwarn",
        "анварн": "unwarn",
        "преды": "warns",
        "мут": "mute",
        "размут": "unmute",
        "бан": "ban",
        "разбан": "unban",
        "кик": "kick",
        "удалить": "dm",
        "очистка": "purge",
        "правила": "rules",
        "приветствие": "welcome",
        "статистика": "stats",
        "стата": "stats",
        "списокбанов": "banlist",
        "списокпредов": "warnlist",
        "вызвать": "report",
        "созыв": "report",
        "жалоба": "report",
        "помощь": "help",
        "ид": "id",
        "чат": "chat",
        "статус": "status",
        "проверить": "check",
        "проверка": "check",
        "тихо": "help",
        "тишина": "ro",
        "рейд": "raid",
        "диаг": "diag",
        "whitelist": "wl",
        "белыйсписок": "wl",
        "закреп": "pin",
        "откреп": "unpin",
    }
    cmd = aliases.get(cmd, cmd)
    telegram = chat.platform == "telegram"
    if cmd in {"staff", "rank", "dryrun", "del"} and not telegram:
        return _error("Команда доступна только в Telegram.")

    async def denied(text: str) -> CommandResult:
        result = _error(text)
        result.dry_run = bool(chat.shadow_mode or org.shadow_mode)
        if telegram and not req.actor.is_admin:
            result.silent = await cache.incr(f"cmd-denied:{chat.id}:{req.actor.id}", 30) > 1
        return result

    if cmd == "rank" and (not req.actor.is_admin or req.actor.is_bot):
        return await denied("Недостаточно прав: ранги назначает администратор Telegram.")
    if telegram and cmd == "botaddadmin":
        if not req.actor.is_admin or req.actor.is_bot:
            return await denied("Назначать админов бота может только администратор Telegram.")
        # Telegram resolves handles against live membership; never grant by a reusable name.
        if (
            not re.fullmatch(r"[1-9][0-9]{0,15}", req.target.user_id or "")
            or req.target.user_id == req.actor.id
            or req.args
            or (
                req.target.username and not re.fullmatch(r"[A-Za-z0-9_]{1,32}", req.target.username)
            )
        ):
            return _error("Укажите /botaddadmin ID или @username либо ответьте на сообщение.")

    delegated_rank = None
    settings_change = telegram and (
        (cmd == "mode" and bool(req.args))
        or (cmd == "rules" and bool(req.args or req.meta.get("text")))
    )
    if (cmd not in PUBLIC_COMMANDS or settings_change) and not _is_admin(req, settings):
        if telegram:
            delegated_rank = await chat_staff.get_rank(session, chat, req.actor.id)
        if not chat_staff.allows(delegated_rank, cmd):
            return await denied("Недостаточно прав для этой команды.")

    result = await _execute_command(session, req, cache, chat, settings, org, cmd, brand)
    result.dry_run = bool(chat.shadow_mode or org.shadow_mode)
    if result.text:
        result.text = _short(result.text)
    for action in result.actions:
        if action.text:
            action.text = _short(action.text)
    if result.ok and delegated_rank and cmd not in {"staff", "diag", "dryrun"}:
        await audit(
            session,
            org_id=chat.org_id,
            actor_user_id=None,
            actor_type="bot",
            action=f"chat.{cmd}",
            details={
                "chat_id": chat.id,
                "actor_id": req.actor.id,
                "rank": delegated_rank,
                "user_id": next((a.user_id for a in result.actions if a.user_id), None),
                "message_id": req.target.message_id,
            },
        )
    return result


async def _execute_command(
    session: AsyncSession,
    req: CommandRequest,
    cache: Cache,
    chat: Chat,
    settings: ChatSettings,
    org: Organization,
    cmd: str,
    brand: str,
) -> CommandResult:
    count = COUNT_DEFAULTS.get(cmd, 0)
    if count and req.args:
        maximum = 50 if cmd in {"topmsg", "lastlog"} else 100
        if len(req.args) != 1 or not re.fullmatch(r"[1-9][0-9]*", req.args[0]):
            return _error(f"Укажите целое число от 1 до {maximum}.")
        count = maximum if len(req.args[0]) > 3 else min(maximum, int(req.args[0]))
    duration = None
    required_duration = MUTES | {"gmute", "dm", "kickallnew", "kick_newbies"}
    if cmd in required_duration | {"ro", "unmuteall", "unbanall"}:
        duration = _duration_from(req)
        if duration is None and (
            cmd in required_duration or req.args or "duration_minutes" in req.meta
        ):
            return _error(
                "Неверный формат времени: целое число и s, m, h или d без пробелов (1s–365d, округление вверх до минуты). Пример: 15m."
            )
    if cmd == "staff":
        staff = await chat_staff.list_staff(session, chat)
        lines = [f"{row['user_id']}: {row['rank']}" for row in staff[:100]]
        if len(staff) > 100:
            lines.append(f"Ещё: {len(staff) - 100}")
        return CommandResult(text="Команда чата:\n" + ("\n".join(lines) or "Ранги не назначены."))
    if cmd == "rank":
        usage = "Использование: /rank [ID или @username] helper|moderator|senior|remove или ответом на сообщение."
        if len(req.args) != 2:
            return _error(usage)
        user_id, value = req.args
        rank = None if value.lower() == "remove" else value.lower()
        try:
            await chat_staff.set_rank(
                session,
                chat,
                user_id,
                rank,
                actor_id=req.actor.id,
                creator=req.meta.get("telegram_creator") is True,
            )
        except PermissionError:
            return _error("Нельзя менять свой ранг или назначать и менять равные и старшие ранги.")
        except ValueError:
            return _error(usage)
        await audit(
            session,
            org_id=chat.org_id,
            actor_user_id=None,
            actor_type="bot",
            action="chat.rank",
            details={
                "chat_id": chat.id,
                "actor_id": req.actor.id,
                "user_id": user_id,
                "rank": rank,
            },
        )
        return CommandResult(text=f"Ранг {user_id}: {rank or 'снят'}.")
    if cmd == "dryrun":
        mode = req.args[0].lower() if req.args else "status"
        if len(req.args) > 1 or mode not in {"on", "off", "status"}:
            return _error("Использование: /dryrun on|off|status")
        if mode != "status" and chat.shadow_mode != (mode == "on"):
            chat.shadow_mode = mode == "on"
            await session.flush()
            await _bump_policy(session, chat, settings)
            await audit(
                session,
                org_id=chat.org_id,
                actor_user_id=None,
                actor_type="bot",
                action="chat.dryrun",
                details={
                    "chat_id": chat.id,
                    "actor_id": req.actor.id,
                    "shadow_mode": chat.shadow_mode,
                },
            )
        return CommandResult(
            text=f"Dry-run: {'on' if chat.shadow_mode or org.shadow_mode else 'off'} "
            f"(чат: {'on' if chat.shadow_mode else 'off'}, организация: {'on' if org.shadow_mode else 'off'})."
        )
    if cmd == "del":
        if not req.target.message_id:
            return _error("Использование: /del ответом на сообщение.")
        return CommandResult(
            actions=[Action(type="delete_message", message_id=req.target.message_id)]
        )

    if cmd == "ping":
        return CommandResult(text=f"pong 🛡️ {brand}")
    if cmd in {"start", "help"}:
        intro = f"{brand}: защита чатов. " if cmd == "start" else ""
        return CommandResult(
            text=intro + HELP_TEXT + (TELEGRAM_HELP if chat.platform == "telegram" else "")
        )
    if cmd == "id":
        return CommandResult(
            text=f"chat_id: {chat.external_id}\nplatform: {chat.platform}\nваш id: {req.actor.id}"
        )
    if cmd == "chat":
        return CommandResult(
            text=f"Чат: {chat.title or chat.external_id}\nid: {chat.external_id}\n"
            f"платформа: {chat.platform}\nрежим: {chat.mode}\n"
            f"пороги: review={settings.review_threshold}, block={settings.block_threshold}\n"
            f"режим атаки: {'вкл' if settings.lockdown else 'выкл'}"
        )
    if cmd == "me":
        activity = await _ensure_activity(session, chat, req.actor.id, req.actor.username)
        return CommandResult(
            text=f"{req.actor.name or req.actor.username or req.actor.id}\n"
            f"id: {req.actor.id}\nсообщений: {activity.messages_count}\n"
            f"предупреждений: {activity.warnings_count}\nстрайков: {activity.strikes_count}"
        )
    if cmd == "mode":
        if not req.args:
            return CommandResult(text=f"Режим чата: {chat.mode} (off / review / auto)")
        if not _is_admin(req, settings):
            return _error("Недостаточно прав: изменять режим могут только администраторы чата.")
        value = req.args[0].lower()
        if value in {"off", "выкл", "выключить"}:
            chat.mode = "off"
        elif value in {"review", "ревью", "проверка"}:
            chat.mode = "review"
        elif value in {"auto", "авто", "on", "вкл"}:
            chat.mode = "auto"
        else:
            return _error("Режим должен быть off, review или auto.")
        await session.flush()
        await _bump_policy(session, chat, settings)
        await audit(
            session,
            org_id=chat.org_id,
            actor_user_id=None,
            action="chat.mode",
            details={"chat_id": chat.id, "mode": chat.mode},
            actor_type="bot",
        )
        return CommandResult(text=f"Режим чата изменён на {chat.mode}.")
    if cmd == "on":
        chat.mode = "auto"
        await session.flush()
        await _bump_policy(session, chat, settings)
        return CommandResult(text="Модерация включена в режиме auto.")
    if cmd == "off":
        chat.mode = "off"
        await session.flush()
        await _bump_policy(session, chat, settings)
        return CommandResult(text="Модерация выключена.")
    if cmd == "threshold":
        if len(req.args) == 1 and req.args[0].isdigit():
            return CommandResult(
                text=f"Пороги: review={settings.review_threshold}, block={settings.block_threshold}"
            )
        if len(req.args) >= 2 and req.args[0].isdigit() and req.args[1].isdigit():
            review, block = int(req.args[0]), int(req.args[1])
            if not 0 <= review <= block <= 100:
                return _error("Нужно 0 <= review <= block <= 100.")
            settings.review_threshold = review
            settings.block_threshold = block
            await session.flush()
            await _bump_policy(session, chat, settings)
            return CommandResult(text=f"Пороги обновлены: review={review}, block={block}.")
        return CommandResult(
            text=f"Текущие пороги: review={settings.review_threshold}, block={settings.block_threshold}. "
            "Использование: threshold <review> <block>"
        )
    if cmd == "check":
        text = str(req.meta.get("text") or " ".join(req.args)).strip()
        if not text:
            return _error("Что проверить? Использование: check <текст>")
        outcome = await analyze_text(
            session,
            user_id=req.actor.id,
            text=text,
            review_threshold=settings.review_threshold,
            block_threshold=settings.block_threshold,
            soft_preset=(settings.advanced or {}).get("moderation_preset") == "soft",
            custom_rules_text=settings.custom_rules_text,
            stop_words=list(settings.stop_words or []),
            enabled_categories=set(settings.enabled_categories or []) or None,
            org_id=chat.org_id,
            network_id=chat.network_id,
            cache=cache,
            context=[],
        )
        return CommandResult(
            text=f"Проверка без действия: {outcome.action} ({outcome.score})\n"
            f"категория: {outcome.category or '—'}\n{outcome.explanation or 'нарушений не найдено'}"
        )
    if cmd == "rules":
        text = str(req.meta.get("text") or " ".join(req.args)).strip()
        if text:
            if not _is_admin(req, settings):
                return _error(
                    "Недостаточно прав: изменять правила могут только администраторы чата."
                )
            settings.rules_text = text
            await session.flush()
            await _bump_policy(session, chat, settings)
            return CommandResult(text="Правила чата сохранены.")
        return CommandResult(text=settings.rules_text or "Правила чата не заданы.")
    if cmd == "welcome":
        text = str(req.meta.get("text") or " ".join(req.args)).strip()
        if text:
            settings.welcome_text = text
            await session.flush()
            await _bump_policy(session, chat, settings)
            return CommandResult(text="Приветствие сохранено.")
        return CommandResult(text=settings.welcome_text or "Приветствие не задано.")
    if cmd == "report":
        text = str(req.meta.get("text") or " ".join(req.args)).strip() or "Жалоба на нарушение"
        log_id = chat.log_chat_id
        actions = [
            Action(
                type="notify",
                text=f"📣 Жалоба/созыв модерации от {req.actor.username or req.actor.id}: {text}",
                params={"log_chat_id": log_id, "mention_admins": True},
            )
        ]
        return CommandResult(
            text="Жалоба отправлена модераторам." if not req.quiet else None,
            actions=actions,
            silent=req.quiet,
        )
    if cmd == "reason":
        cache_key = f"reason:{chat.id}:{req.actor.id}"
        await cache.set(cache_key, " ".join(req.args), 3600)
        return CommandResult(text="Причина сохранена для следующей команды.")
    if cmd == "status":
        return CommandResult(
            text=f"Статус чата {chat.title or chat.external_id}: режим {chat.mode}, "
            f"пороги {settings.review_threshold}/{settings.block_threshold}, "
            f"категории: {', '.join(settings.enabled_categories or []) or 'все'}, "
            f"стоп-слов: {len(settings.stop_words or [])}, "
            f"админов бота: {len(settings.admins or [])}, "
            f"белый список: {len(settings.whitelist or [])}, "
            f"режим атаки: {'вкл' if settings.lockdown else 'выкл'}"
        )
    if cmd == "statusmsg":
        text = " ".join(req.args)
        await cache.set(f"statusmsg:{chat.id}", text or "OK", 86400)
        return CommandResult(text=f"Статусное сообщение сохранено: {text or 'OK'}")
    if cmd == "msg":
        text = str(req.meta.get("text") or " ".join(req.args)).strip()
        if not text:
            return _error("Использование: msg <текст>")
        return CommandResult(actions=[Action(type="reply", text=text)], silent=req.quiet)
    if cmd in {"pin", "unpin"}:
        msg_id = req.target.message_id or req.meta.get("reply_message_id")
        if not msg_id:
            return _error(f"Использование: {cmd} ответом на сообщение.")
        return CommandResult(
            actions=[Action(type=cmd, message_id=str(msg_id))],
            text=f"Сообщение {msg_id} {'закреплено' if cmd == 'pin' else 'откреплено'}.",
            silent=req.quiet,
        )
    if cmd == "lastlog":
        stmt = (
            select(Incident)
            .where(Incident.chat_id == chat.id)
            .order_by(Incident.id.desc())
            .limit(count)
        )
        rows = list((await session.execute(stmt)).scalars().all())
        if not rows:
            return CommandResult(text="Инцидентов пока нет.")
        lines = [
            f"#{row.id} [{row.created_at:%d.%m %H:%M}] {row.category or '—'} "
            f"score={row.score} {row.verdict} by {row.username or row.platform_user_id}: "
            f"{row.text[:80]}"
            for row in rows
        ]
        return CommandResult(text="Последние инциденты:\n" + "\n".join(lines))
    if cmd == "setlog":
        if len(req.args) != 1 or (
            chat.platform == "telegram" and not re.fullmatch(r"-?[1-9][0-9]{0,15}", req.args[0])
        ):
            return _error("Использование: setlog <chat_id>")
        if req.args[0] == chat.external_id:
            return _error(
                "Укажите другой чат журнала. Карточки в этой группе включаются в Правилах."
            )
        chat.log_chat_id = req.args[0]
        await session.flush()
        await _bump_policy(session, chat, settings)
        return CommandResult(text=f"Журнал модерации будет отправляться в чат {req.args[0]}.")
    if cmd == "dellog":
        chat.log_chat_id = None
        await session.flush()
        await _bump_policy(session, chat, settings)
        return CommandResult(text="Журнал модерации отключён.")
    if cmd == "testlog":
        return CommandResult(
            text="Тестовое сообщение отправлено в журнал."
            if chat.log_chat_id
            else "Журнал не настроен: сначала выполните setlog <chat_id>.",
            actions=[
                Action(
                    type="notify",
                    text="🧪 Тестовое сообщение журнала модерации.",
                    params={"log_chat_id": chat.log_chat_id},
                )
            ]
            if (chat.log_chat_id)
            else [],
        )
    if cmd == "stats":
        from app.models.entities import ChatDailyStat
        from app.services.stats import today_str

        stmt = select(ChatDailyStat).where(
            ChatDailyStat.chat_id == chat.id, ChatDailyStat.day == today_str()
        )
        stat = (await session.execute(stmt)).scalar_one_or_none()
        if stat is None:
            return CommandResult(text="Сегодня ещё не было обработанных сообщений.")
        cats = ", ".join(f"{k}: {v}" for k, v in (stat.categories or {}).items()) or "—"
        return CommandResult(
            text=f"Статистика за сегодня:\nсообщений: {stat.messages_total}\n"
            f"инцидентов: {stat.incidents_total}\nLLM-вызовов: {stat.llm_calls}\n"
            f"сэкономлено токенов: {stat.tokens_saved}\nкатегории: {cats}"
        )
    if cmd == "topmsg":
        stmt = (
            select(UserActivity)
            .where(UserActivity.chat_id == chat.id)
            .order_by(UserActivity.messages_count.desc())
            .limit(count)
        )
        rows = list((await session.execute(stmt)).scalars().all())
        if not rows:
            return CommandResult(text="Нет данных об активности.")
        lines = [
            f"{row.username or row.platform_user_id}: {row.messages_count} сообщений"
            for row in rows
        ]
        return CommandResult(text="Топ по сообщениям:\n" + "\n".join(lines))

    if cmd == "diag":
        return CommandResult(
            text="Диагностика прав бота в чате.",
            actions=[Action(type="bot_diag")],
        )
    if cmd == "ro":
        settings.lockdown = True
        settings.ro_until = datetime.now(UTC) + timedelta(minutes=duration) if duration else None
        await session.flush()
        await _bump_policy(session, chat, settings)
        await audit(
            session,
            org_id=chat.org_id,
            actor_user_id=None,
            actor_type="bot",
            action="chat.ro",
            details={"chat_id": chat.id, "minutes": duration},
        )
        text = (
            f"Чат переведён в режим «только чтение» на {duration} мин."
            if duration
            else "Чат переведён в режим «только чтение»."
        )
        return CommandResult(
            text=text,
            actions=[Action(type="restrict_chat", params={"readonly": True, "minutes": duration})],
        )
    if cmd == "rooff":
        settings.lockdown = False
        settings.ro_until = None
        await session.flush()
        await _bump_policy(session, chat, settings)
        scoped = cache.scope(org_id=chat.org_id, chat_id=chat.id)
        await scoped.delete("antiraid:active")
        await audit(
            session,
            org_id=chat.org_id,
            actor_user_id=None,
            actor_type="bot",
            action="chat.rooff",
            details={"chat_id": chat.id},
        )
        return CommandResult(
            text="Режим «только чтение» снят.",
            actions=[Action(type="unrestrict_chat", params={"readonly": False})],
        )
    if cmd == "raid":
        settings.lockdown = True
        settings.ro_until = None
        await session.flush()
        await _bump_policy(session, chat, settings)
        antiraid = settings.antiraid or {}
        ttl = int(antiraid.get("protection_ttl_seconds", 600) or 600)
        scoped = cache.scope(org_id=chat.org_id, chat_id=chat.id)
        await scoped.set("antiraid:active", True, ttl)
        await audit(
            session,
            org_id=chat.org_id,
            actor_user_id=None,
            actor_type="bot",
            action="chat.raid",
            details={"chat_id": chat.id, "ttl_seconds": ttl},
        )
        await dispatch_webhooks(
            session,
            org_id=chat.org_id,
            event="antiraid",
            payload={
                "chat_id": chat.external_id,
                "type": "manual_raid",
                "verdict": "block",
                "source": "command",
            },
            network_id=chat.network_id,
        )
        return CommandResult(
            text="Анти-рейд включён.",
            actions=[Action(type="restrict_chat", params={"raid": True, "lockdown": True})],
        )
    if cmd == "raidoff":
        settings.lockdown = False
        settings.ro_until = None
        await session.flush()
        await _bump_policy(session, chat, settings)
        scoped = cache.scope(org_id=chat.org_id, chat_id=chat.id)
        await scoped.delete("antiraid:active")
        await audit(
            session,
            org_id=chat.org_id,
            actor_user_id=None,
            actor_type="bot",
            action="chat.raidoff",
            details={"chat_id": chat.id},
        )
        return CommandResult(
            text="Анти-рейд выключен.",
            actions=[
                Action(
                    type="unrestrict_chat",
                    params={"readonly": False, "raid": False, "lockdown": False},
                )
            ],
        )
    if cmd == "wl":
        removal_words = {"del", "remove", "удалить"}
        helper_words = removal_words | {"add", "добавить"}
        args = list(req.args or [])
        remove = any(arg.lower() in removal_words for arg in args)
        cleaned = [arg for arg in args if arg.lower() not in helper_words]
        value: str | None = None
        if req.target.user_id:
            value = str(req.target.user_id)
        elif req.target.username:
            value = req.target.username.lstrip("@")
        elif cleaned:
            value = cleaned[0].lstrip("@")
        values = list(settings.whitelist or [])
        if not value:
            listed = ", ".join(str(v) for v in values) or "—"
            return CommandResult(text=f"Белый список: {listed}")
        if remove:
            values = [v for v in values if str(v).lower() != value.lower()]
            action_label = "removed"
        else:
            if not any(str(v).lower() == value.lower() for v in values):
                values.append(value)
            action_label = "added"
        settings.whitelist = values
        await session.flush()
        await _bump_policy(session, chat, settings)
        await audit(
            session,
            org_id=chat.org_id,
            actor_user_id=None,
            actor_type="bot",
            action="chat.whitelist",
            details={"chat_id": chat.id, "action": action_label, "value": value},
        )
        return CommandResult(
            text=f"Белый список обновлён: {value} {'добавлен' if action_label == 'added' else 'удалён'}."
        )

    target_id = await _resolve_target(session, chat, req)
    if req.target.username and target_id is None:
        username = req.target.username.lstrip("@")
        return _error(
            f"Пользователь @{username} не найден в чате: "
            "используйте ответ на сообщение или числовой id."
        )
    reason = _reason(req)
    if (
        cmd
        in {
            "warn",
            "unwarn",
            "warns",
            "mute",
            "dmute",
            "smute",
            "unmute",
            "mute_media",
            "mute_inline",
            "mute_invite",
            "mute_polls",
            "ban",
            "pban",
            "dban",
            "sban",
            "unban",
            "kick",
            "dkick",
            "skick",
            "addwl",
            "delwl",
            "un",
            "botaddadmin",
            "botdeladmin",
            "dm",
            "purge_user",
            "wipe",
            "gban",
            "gunban",
            "gmute",
            "gunmute",
            "gkick",
        }
        and not target_id
    ):
        return _error("Укажите цель: ответом на сообщение, @username или id.")
    if cmd == "warn":
        # Serialize warnings and removals, including a user's first warning.
        await session.scalar(select(Chat.id).where(Chat.id == chat.id).with_for_update())
        session.add(
            Strike(
                chat_id=chat.id,
                platform_user_id=str(target_id),
                kind="warn",
                reason=reason,
                active=True,
            )
        )
        activity = await _ensure_activity(session, chat, str(target_id), req.target.username)
        activity.strikes_count += 1
        await session.flush()
        active = (
            await session.scalar(
                select(func.count(Strike.id)).where(
                    Strike.chat_id == chat.id,
                    Strike.platform_user_id == str(target_id),
                    Strike.kind == "warn",
                    Strike.active.is_(True),
                )
            )
            or 0
        )
        activity.warnings_count = active
        policy = settings.advanced or {}
        threshold = policy.get("warn_threshold", 0)
        kind = policy.get("warn_action", "mute")
        minutes = policy.get("warn_minutes", 60)
        actions = []
        notice = f"⚠️ {escape(str(req.target.username or target_id)[:64])}: предупреждение №{active}. {escape(reason[:550])}"
        if (
            chat.platform == "telegram"
            and not (chat.shadow_mode or org.shadow_mode)
            and type(threshold) is int
            and 1 <= threshold <= 100
            and active == threshold
            and (
                kind == "ban"
                or (kind == "mute" and type(minutes) is int and 1 <= minutes <= MAX_MINUTES)
            )
        ):
            sanction = Action(
                type=kind,
                user_id=str(target_id),
                duration_minutes=minutes if kind == "mute" else None,
            )
            await _plan_sanction(session, chat, req, sanction, f"Порог предупреждений: {active}")
            actions.append(sanction)
            notice += "\nПорог достигнут: " + (
                "бан." if kind == "ban" else f"мут на {minutes} мин."
            )
        if not req.quiet:
            actions.append(
                Action(
                    type="warn", user_id=str(target_id), text=notice, params={"escaped_html": True}
                )
            )
        return CommandResult(actions=actions, silent=req.quiet)
    if cmd == "unwarn":
        await session.scalar(select(Chat.id).where(Chat.id == chat.id).with_for_update())
        stmt = (
            select(Strike)
            .where(
                Strike.chat_id == chat.id,
                Strike.platform_user_id == str(target_id),
                Strike.kind == "warn",
                Strike.active.is_(True),
            )
            .order_by(Strike.id.desc())
            .limit(1)
        )
        strike = (await session.execute(stmt)).scalar_one_or_none()
        if strike is None:
            return _error("У пользователя нет активных предупреждений.")
        strike.active = False
        activity = await _ensure_activity(session, chat, str(target_id), req.target.username)
        activity.warnings_count = max(0, activity.warnings_count - 1)
        await session.flush()
        return CommandResult(
            text=f"Предупреждение снято с {req.target.username or target_id}.",
            actions=[Action(type="unwarn", user_id=str(target_id))],
        )
    if cmd == "warns":
        stmt = select(Strike).where(
            Strike.chat_id == chat.id,
            Strike.platform_user_id == str(target_id),
            Strike.kind == "warn",
            Strike.active.is_(True),
        )
        rows = list((await session.execute(stmt)).scalars().all())
        return CommandResult(
            text=f"Активных предупреждений: {len(rows)}\n"
            + "\n".join(f"#{r.id}: {r.reason}" for r in rows)
        )
    if cmd == "warnlist":
        stmt = (
            select(Strike)
            .where(Strike.chat_id == chat.id, Strike.kind == "warn", Strike.active.is_(True))
            .order_by(Strike.id.desc())
            .limit(30)
        )
        rows = list((await session.execute(stmt)).scalars().all())
        if not rows:
            return CommandResult(text="Предупреждений нет.")
        lines = [f"{r.platform_user_id}: {r.reason[:60]}" for r in rows]
        return CommandResult(text="Предупреждения:\n" + "\n".join(lines))
    if cmd in MUTES:
        minutes = duration
        mode = {
            "mute_media": "media",
            "mute_inline": "inline",
            "mute_invite": "invite",
            "mute_polls": "polls",
        }.get(cmd)
        silent = bool(req.quiet or cmd == "smute")
        action = Action(
            type="mute",
            user_id=str(target_id),
            duration_minutes=minutes,
            params={"mode": mode} if mode else {},
        )
        actions = [action]
        if cmd == "dmute" and req.target.message_id:
            actions.insert(0, Action(type="delete_message", message_id=req.target.message_id))
        if not silent:
            actions.append(
                Action(
                    type="reply",
                    text=f"🔇 {escape(str(req.target.username or target_id)[:64])} ограничен на {minutes} мин.: {escape(reason[:550])}",
                    params={"escaped_html": True},
                )
            )
        await _plan_sanction(session, chat, req, action, reason)
        return CommandResult(
            actions=actions,
            silent=silent,
        )
    if cmd == "unmute":
        action = Action(type="unmute", user_id=str(target_id))
        await _plan_sanction(session, chat, req, action, reason)
        return CommandResult(
            text=f"Ограничения сняты с {req.target.username or target_id}.",
            actions=[action],
        )
    if cmd in {"ban", "pban", "dban", "sban"}:
        silent = bool(req.quiet or cmd == "sban")
        actions = []
        if cmd in {"pban", "dban"} and req.target.message_id:
            actions.append(Action(type="delete_message", message_id=req.target.message_id))
        actions.append(
            Action(
                type="ban",
                user_id=str(target_id),
                text=reason,
                delete_last_minutes=2880 if cmd == "pban" else None,
                params={"purge_hours": 48} if cmd == "pban" else {},
            )
        )
        await _plan_sanction(session, chat, req, actions[-1], reason)
        if not silent:
            actions.append(
                Action(
                    type="reply", text=f"🚫 {req.target.username or target_id} забанен: {reason}"
                )
            )
        return CommandResult(
            text=f"Бан выдан {req.target.username or target_id}.",
            actions=actions,
            silent=silent,
        )
    if cmd == "unban":
        action = Action(type="unban", user_id=str(target_id))
        await _plan_sanction(session, chat, req, action, reason)
        return CommandResult(
            text=f"Пользователь {req.target.username or target_id} разбанен.",
            actions=[action],
        )
    if cmd in {"kick", "dkick", "skick"}:
        silent = bool(req.quiet or cmd == "skick")
        kick_actions: list[Action] = []
        if cmd == "dkick" and req.target.message_id:
            kick_actions.append(Action(type="delete_message", message_id=req.target.message_id))
        kick_actions.append(Action(type="kick", user_id=str(target_id), text=reason))
        return CommandResult(
            text=f"Пользователь {req.target.username or target_id} кикнут.",
            actions=kick_actions,
            silent=silent,
        )
    if cmd == "banlist":
        stmt = (
            select(Strike)
            .where(Strike.chat_id == chat.id, Strike.kind == "ban", Strike.active.is_(True))
            .order_by(Strike.id.desc())
            .limit(30)
        )
        rows = list((await session.execute(stmt)).scalars().all())
        if not rows:
            return CommandResult(text="Бан-лист пуст.")
        return CommandResult(
            text="Бан-лист:\n" + "\n".join(f"{r.platform_user_id}: {r.reason[:60]}" for r in rows)
        )
    if cmd in {"addwl", "delwl"}:
        value = req.target.user_id or (req.target.username or "").lstrip("@") or str(target_id)
        values = list(settings.whitelist or [])
        if cmd == "addwl":
            if value not in values:
                values.append(value)
        else:
            values = [v for v in values if v != value]
        settings.whitelist = values
        await session.flush()
        await _bump_policy(session, chat, settings)
        return CommandResult(
            text=f"{'Добавлен в' if cmd == 'addwl' else 'Удалён из'} белый список: {value}."
        )
    if cmd == "un":
        await cache.set(f"un:{chat.id}:{target_id}", 1, 300)
        return CommandResult(
            text=f"Иммунитет на 5 минут для {req.target.username or target_id}.",
            actions=[Action(type="unmute", user_id=str(target_id))],
        )
    if cmd in {"botaddadmin", "botdeladmin"}:
        value = str(req.target.user_id or (req.target.username or "").lstrip("@") or target_id)
        admins = list(settings.admins or [])
        if cmd == "botaddadmin" and value not in admins:
            admins.append(value)
        elif cmd == "botdeladmin":
            admins = [a for a in admins if a != value]
        settings.admins = admins
        await session.flush()
        await _bump_policy(session, chat, settings)
        if cmd == "botaddadmin" and chat.platform == "telegram":
            name = f"@{req.target.username} " if req.target.username else ""
            return CommandResult(text=f"Администратор бота: {name}(ID: {value}).")
        return CommandResult(text=f"Список админов бота обновлён ({len(admins)}).")
    if cmd == "reload_admins":
        return CommandResult(
            text="Запрошено обновление списка администраторов.",
            actions=[Action(type="reload_admins")],
        )
    if cmd == "filter_stop_word":
        words = list(settings.stop_words or [])
        if not req.args:
            return CommandResult(text=STOP_WORDS_HELP)
        action = req.args[0].lower()
        if action in {"list", "список"}:
            return CommandResult(text="Стоп-слова: " + (", ".join(words) or "—"))
        if action in {"add", "добавить"} and len(req.args) >= 2:
            word = " ".join(req.args[1:]).lower()
            if word not in words:
                words.append(word)
            settings.stop_words = words
            await session.flush()
            await _bump_policy(session, chat, settings)
            return CommandResult(text=f"Стоп-слово добавлено: {word}")
        if action in {"del", "remove", "удалить"} and len(req.args) >= 2:
            word = " ".join(req.args[1:]).lower()
            words = [w for w in words if w != word]
            settings.stop_words = words
            await session.flush()
            await _bump_policy(session, chat, settings)
            return CommandResult(text=f"Стоп-слово удалено: {word}")
        return CommandResult(text=STOP_WORDS_HELP)
    if cmd == "dm":
        minutes = duration
        actions = [
            Action(type="delete_user_messages", user_id=str(target_id), params={"minutes": minutes})
        ]
        if req.target.message_id:
            actions.append(Action(type="delete_message", message_id=req.target.message_id))
        return CommandResult(
            text=f"Удаление сообщений {req.target.username or target_id}.", actions=actions
        )
    if cmd == "purge":
        return CommandResult(
            text=f"Удаление последних {count} сообщений.",
            actions=[Action(type="delete_range", params={"count": count})],
        )
    if cmd == "purge_user":
        return CommandResult(
            text=f"Удаление до {count} сообщений пользователя {req.target.username or target_id}.",
            actions=[
                Action(type="delete_range", params={"user_id": str(target_id), "count": count})
            ],
        )
    if cmd == "wipe":
        token = secrets.token_urlsafe(18)
        scoped = cache.scope(org_id=chat.org_id, chat_id=chat.id)
        await scoped.set(
            f"confirm:wipe:{token}",
            {
                "requester_id": str(req.actor.id),
                "target_id": str(target_id),
                "count": count,
                "message_id": req.target.message_id,
                "chat_external_id": chat.external_id,
            },
            90,
        )
        return CommandResult(
            text=(
                f"Подтвердите удаление последних {count} сообщений "
                f"пользователя {req.target.username or target_id}."
            ),
            actions=[],
            requires_confirmation=True,
            confirmation_token=token,
        )
    if cmd == "kick_deleted":
        return CommandResult(
            text="Запущена чистка удалённых аккаунтов; площадка может ограничивать массовые проверки.",
            actions=[Action(type="kick_deleted")],
        )
    if cmd == "kickall":
        settings.lockdown = True
        await session.flush()
        await _bump_policy(session, chat, settings)
        return CommandResult(
            text="🚨 Режим атаки включён: новые участники не смогут войти, подозрительные будут удаляться.",
            actions=[Action(type="restrict_chat", params={"lockdown": True})],
        )
    if cmd == "kickalloff":
        settings.lockdown = False
        await session.flush()
        await _bump_policy(session, chat, settings)
        return CommandResult(
            text="Режим атаки выключен.",
            actions=[Action(type="unrestrict_chat", params={"lockdown": False})],
        )
    if cmd in {"kickallnew", "kick_newbies"}:
        minutes = duration
        return CommandResult(
            text=f"Кик новичков за последние {minutes} мин.",
            actions=[Action(type="kick_new", params={"minutes": minutes})],
        )
    if cmd == "kick_active":
        days = int(req.args[0]) if req.args and req.args[0].isdigit() else 7
        return CommandResult(
            text=f"Кик активных за последние {days} дн.",
            actions=[Action(type="kick_active", params={"days": days})],
        )
    if cmd == "ro":
        return CommandResult(
            text="Чат переведён в режим «только чтение».",
            actions=[Action(type="restrict_chat", params={"readonly": True})],
        )
    if cmd == "rooff":
        return CommandResult(
            text="Режим «только чтение» снят.",
            actions=[Action(type="unrestrict_chat", params={"readonly": False})],
        )
    if cmd in {"unmuteall", "unbanall"}:
        kind = "mute" if cmd == "unmuteall" else "ban"
        minutes = duration
        stmt = select(Strike).where(
            Strike.chat_id == chat.id, Strike.kind == kind, Strike.active.is_(True)
        )
        if minutes:
            stmt = stmt.where(Strike.created_at >= datetime.now(UTC) - timedelta(minutes=minutes))
        rows = list((await session.execute(stmt)).scalars().all())
        user_ids = sorted({r.platform_user_id for r in rows})
        for row in rows:
            row.active = False
        await session.flush()
        action_type = "unmute" if kind == "mute" else "unban"
        actions = [Action(type=action_type, user_id=uid) for uid in user_ids[:100]]
        return CommandResult(
            text=f"Снято ограничений ({action_type}): {len(actions)}.",
            actions=actions,
        )
    if cmd == "autokick":
        if not req.args or req.args[0].lower() in {"off", "выкл"}:
            data = dict(settings.antiraid or {})
            data.pop("autokick_days", None)
            settings.antiraid = data
            await session.flush()
            await _bump_policy(session, chat, settings)
            return CommandResult(text="Автокик выключен.")
        days = int(req.args[0]) if req.args[0].isdigit() else 30
        data = dict(settings.antiraid or {})
        data["autokick_days"] = days
        settings.antiraid = data
        await session.flush()
        await _bump_policy(session, chat, settings)
        return CommandResult(text=f"Автокик неактивных настроен на {days} дн.")

    if cmd in {"gban", "gunban", "gmute", "gunmute", "gkick"}:
        from app.services.identity_service import resolve_identity_aliases

        scope_name = "network" if chat.network_id is not None else "org"
        target_stmt = select(Chat).where(Chat.org_id == chat.org_id)
        if chat.network_id is not None:
            target_stmt = target_stmt.where(Chat.network_id == chat.network_id)
        org_chats = list((await session.execute(target_stmt)).scalars().all())
        other_ids = [c.external_id for c in org_chats if c.id != chat.id]
        aliases = await resolve_identity_aliases(
            session, chat.org_id, chat.platform, str(target_id or "")
        )
        actions: list[Action] = []
        if cmd == "gban":
            entry_stmt = select(BlacklistEntry).where(
                BlacklistEntry.scope == scope_name,
                BlacklistEntry.org_id == chat.org_id,
                BlacklistEntry.kind == "user",
                BlacklistEntry.value.in_(aliases),
            )
            if chat.network_id is not None:
                entry_stmt = entry_stmt.where(BlacklistEntry.network_id == chat.network_id)
            existing_entry = (await session.execute(entry_stmt)).scalars().first()
            if existing_entry is None:
                for alias in sorted(aliases):
                    session.add(
                        BlacklistEntry(
                            scope=scope_name,
                            org_id=chat.org_id,
                            network_id=chat.network_id,
                            kind="user",
                            value=alias,
                            reason=reason,
                        )
                    )
            else:
                existing_entry.reason = reason
            actions.append(
                Action(
                    type="ban",
                    user_id=str(target_id),
                    text=reason,
                    params={"target_chat_ids": other_ids, "network_id": chat.network_id},
                )
            )
        elif cmd == "gunban":
            entry_stmt = select(BlacklistEntry).where(
                BlacklistEntry.scope == scope_name,
                BlacklistEntry.org_id == chat.org_id,
                BlacklistEntry.kind == "user",
                BlacklistEntry.value.in_(aliases),
            )
            if chat.network_id is not None:
                entry_stmt = entry_stmt.where(BlacklistEntry.network_id == chat.network_id)
            for entry in (await session.execute(entry_stmt)).scalars().all():
                await session.delete(entry)
            actions.append(
                Action(
                    type="unban",
                    user_id=str(target_id),
                    params={"target_chat_ids": other_ids, "network_id": chat.network_id},
                )
            )
        elif cmd == "gmute":
            minutes = duration
            actions.append(
                Action(
                    type="mute",
                    user_id=str(target_id),
                    duration_minutes=minutes,
                    text=reason,
                    params={"target_chat_ids": other_ids, "global": True},
                )
            )
        elif cmd == "gunmute":
            actions.append(
                Action(type="unmute", user_id=str(target_id), params={"target_chat_ids": other_ids})
            )
        else:
            actions.append(
                Action(
                    type="kick",
                    user_id=str(target_id),
                    text=reason,
                    params={"target_chat_ids": other_ids},
                )
            )
        await session.flush()
        scope_label = "сетке" if scope_name == "network" else "организации"
        return CommandResult(
            text=(
                f"Глобальное действие {cmd} для {req.target.username or target_id}: "
                f"чатов в {scope_label} {len(org_chats)}."
            ),
            actions=actions,
            silent=req.quiet,
        )
    if cmd in {"gmsg", "gpin"}:
        text = str(req.meta.get("text") or " ".join(req.args)).strip()
        target_stmt = select(Chat).where(Chat.org_id == chat.org_id)
        if chat.network_id is not None:
            target_stmt = target_stmt.where(Chat.network_id == chat.network_id)
        org_chats = list((await session.execute(target_stmt)).scalars().all())
        other_ids = [c.external_id for c in org_chats if c.id != chat.id]
        action_type = "reply" if cmd == "gmsg" else "pin"
        if cmd == "gmsg" and not text:
            return _error("Использование: gmsg <текст>")
        return CommandResult(
            text=f"Рассылка {cmd} по {len(org_chats)} чатам.",
            actions=[
                Action(
                    type=action_type,
                    text=text,
                    params={"target_chat_ids": other_ids, "global": True},
                )
            ],
        )
    return _error(f"Неизвестная команда: {cmd}")
