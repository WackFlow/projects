"""Парсер команд модерации: префиксы / ! ., русские синонимы, время, цель, причина, «тихо»."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

COMMAND_ALIASES: dict[str, str] = {
    "staff": "staff",
    "rank": "rank",
    "dryrun": "dryrun",
    "del": "del",
    "warn": "warn",
    "пред": "warn",
    "предупреждение": "warn",
    "варн": "warn",
    "unwarn": "unwarn",
    "снятьпред": "unwarn",
    "анварн": "unwarn",
    "warns": "warns",
    "преды": "warns",
    "mute": "mute",
    "мут": "mute",
    "dmute": "dmute",
    "smute": "smute",
    "unmute": "unmute",
    "размут": "unmute",
    "mute_media": "mute_media",
    "mute_inline": "mute_inline",
    "mute_invite": "mute_invite",
    "mute_polls": "mute_polls",
    "ban": "ban",
    "бан": "ban",
    "pban": "pban",
    "sban": "sban",
    "dban": "dban",
    "unban": "unban",
    "разбан": "unban",
    "kick": "kick",
    "кик": "kick",
    "skick": "skick",
    "dkick": "dkick",
    "wipe": "wipe",
    "banlist": "banlist",
    "банлист": "banlist",
    "warnlist": "warnlist",
    "варнлист": "warnlist",
    "reason": "reason",
    "причина": "reason",
    "kickall": "kickall",
    "kickalloff": "kickalloff",
    "kickallnew": "kickallnew",
    "kick_newbies": "kickallnew",
    "kick_active": "kick_active",
    "kick_deleted": "kick_deleted",
    "unmuteall": "unmuteall",
    "unbanall": "unbanall",
    "autokick": "autokick",
    "dm": "dm",
    "purge": "purge",
    "очистка": "purge",
    "purge_user": "purge_user",
    "addwl": "addwl",
    "delwl": "delwl",
    "wl": "wl",
    "whitelist": "wl",
    "белыйсписок": "wl",
    "un": "un",
    "botaddadmin": "botaddadmin",
    "botdeladmin": "botdeladmin",
    "reload_admins": "reload_admins",
    "filter_stop_word": "filter_stop_word",
    "стопслово": "filter_stop_word",
    "rules": "rules",
    "правила": "rules",
    "welcome": "welcome",
    "приветствие": "welcome",
    "pin": "pin",
    "закрепить": "pin",
    "unpin": "unpin",
    "открепить": "unpin",
    "msg": "msg",
    "сообщение": "msg",
    "on": "on",
    "вкл": "on",
    "off": "off",
    "выкл": "off",
    "report": "report",
    "репорт": "report",
    "жалоба": "report",
    "созыв": "report",
    "lastlog": "lastlog",
    "setlog": "setlog",
    "dellog": "dellog",
    "testlog": "testlog",
    "status": "status",
    "статус": "status",
    "statusmsg": "statusmsg",
    "me": "me",
    "stats": "stats",
    "статистика": "stats",
    "стата": "stats",
    "topmsg": "topmsg",
    "gban": "gban",
    "gunban": "gunban",
    "gmute": "gmute",
    "gunmute": "gunmute",
    "gkick": "gkick",
    "gmsg": "gmsg",
    "gpin": "gpin",
    "ping": "ping",
    "id": "id",
    "ид": "id",
    "chat": "chat",
    "чат": "chat",
    "help": "help",
    "ec_help": "help",
    "помощь": "help",
    "start": "start",
    "check": "check",
    "проверить": "check",
    "проверка": "check",
    "mode": "mode",
    "режим": "mode",
    "threshold": "threshold",
    "порог": "threshold",
    "ro": "ro",
    "тишина": "ro",
    "rooff": "rooff",
    "link": "link",
    "diag": "diag",
    "диаг": "diag",
    "raid": "raid",
    "рейд": "raid",
    "raidoff": "raidoff",
}

TEXT_COMMANDS = {"rules", "welcome", "msg", "gmsg", "check", "report", "statusmsg", "reason"}
PUNISH_COMMANDS = {
    "warn",
    "unwarn",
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
    "sban",
    "dban",
    "unban",
    "kick",
    "skick",
    "dkick",
    "wipe",
    "addwl",
    "delwl",
    "botaddadmin",
    "botdeladmin",
    "gban",
    "gunban",
    "gmute",
    "gunmute",
    "gkick",
    "un",
    "dm",
}
TARGET_COMMANDS = PUNISH_COMMANDS | {"warns", "purge_user"}
QUIET_WORDS = {"тихо", "quiet", "-тихо", "тихонько"}
DURATION_UNITS = {
    "s": 0,
    "sec": 0,
    "сек": 0,
    "секунда": 0,
    "секунды": 0,
    "секунд": 0,
    "m": 1,
    "min": 1,
    "мин": 1,
    "минута": 1,
    "минуты": 1,
    "минут": 1,
    "м": 1,
    "h": 60,
    "hour": 60,
    "hourly": 60,
    "ч": 60,
    "час": 60,
    "часа": 60,
    "часов": 60,
    "d": 1440,
    "day": 1440,
    "д": 1440,
    "день": 1440,
    "дня": 1440,
    "дней": 1440,
    "дн": 1440,
    "w": 10080,
    "week": 10080,
    "нед": 10080,
    "неделя": 10080,
    "недели": 10080,
    "недель": 10080,
    "месяц": 43200,
    "месяца": 43200,
    "месяцев": 43200,
}
DURATION_TOKEN_RE = re.compile(
    r"^(\d+)\s*(s|sec|сек|секунд\w*|m|min|мин\w*|м|h|hour|ч|час\w*|d|day|д|дн\w*|день|дня|дней|w|week|нед\w*|недел\w*|месяц\w*)$",
    re.IGNORECASE,
)


def parse_duration_minutes(text: str) -> int | None:
    text = text.strip().lower()
    match = DURATION_TOKEN_RE.match(text)
    if match:
        amount = int(match.group(1))
        unit = match.group(2).lower()
        factor = DURATION_UNITS.get(unit)
        if factor is None:
            for key, value in DURATION_UNITS.items():
                if unit.startswith(key) and len(key) >= 2:
                    factor = value
                    break
        if factor is None:
            factor = 1
        if factor == 0:
            return max(1, amount // 60)
        return amount * factor
    number_match = re.match(r"^(\d+)$", text)
    if number_match and text in DURATION_UNITS:
        return int(text) * DURATION_UNITS[text]
    return None


@dataclass(slots=True)
class ParsedCommand:
    command: str
    args: list[str] = field(default_factory=list)
    quiet: bool = False
    target_user_id: str | None = None
    target_username: str | None = None
    message_id: str | None = None
    duration_minutes: int | None = None
    reason: str | None = None
    text: str = ""
    raw_text: str = ""
    without_prefix: bool = False
    mentions: list[str] = field(default_factory=list)


def parse_command(
    raw_text: str,
    *,
    reply_user_id: str | None = None,
    reply_message_id: str | None = None,
    bot_username: str | None = None,
    mentions: list[str] | None = None,
) -> ParsedCommand | None:
    if not raw_text or not raw_text.strip():
        return None
    raw = raw_text.strip()
    lines = raw.splitlines()
    first_line = lines[0].strip()
    rest_lines = "\n".join(lines[1:]).strip()
    if not first_line:
        return None

    prefix_match = re.match(r"^([/!.])", first_line)
    without_prefix = prefix_match is None
    body = first_line[1:].strip() if prefix_match else first_line
    if not body:
        return None
    parts = body.split()
    if not parts:
        return None
    head = parts[0]
    if "@" in head:
        name_part, mentioned_bot = head.split("@", 1)
        if bot_username and mentioned_bot.lower() != bot_username.lstrip("@").lower():
            return None
        head = name_part
    command_raw = head.lower().strip()
    if command_raw not in COMMAND_ALIASES:
        return None
    command = COMMAND_ALIASES[command_raw]
    if command in {"staff", "rank", "dryrun", "del"}:
        # Preserve positional arguments verbatim for engine validation, even in replies.
        if without_prefix:
            return None
        return ParsedCommand(
            command=command,
            args=[*parts[1:], *rest_lines.split()],
            message_id=reply_message_id,
            target_user_id=reply_user_id if command == "del" else None,
            raw_text=raw_text,
        )
    if without_prefix and command in {"me", "on", "off", "un", "id", "chat", "help", "start"}:
        # Короткие слова без префикса слишком часто встречаются в обычной речи
        return None
    if (
        without_prefix
        and len(parts) == 1
        and command
        not in {
            "пинг",
            "ping",
            "status",
            "stats",
            "me",
            "help",
            "rules",
            "welcome",
            "on",
            "off",
            "kickall",
            "kickalloff",
        }
    ):
        return None

    tail_first = body[len(parts[0]) :].strip()
    full_rest = tail_first + ("\n" + rest_lines if rest_lines else "")
    full_rest = full_rest.strip()

    quiet = False
    tokens = tail_first.split() if tail_first else []
    filtered_tokens: list[str] = []
    for token in tokens:
        if token.lower() in QUIET_WORDS:
            quiet = True
        else:
            filtered_tokens.append(token)
    if rest_lines:
        lower_rest = rest_lines.lower().strip()
        if lower_rest in QUIET_WORDS:
            quiet = True
            rest_lines = ""

    parsed = ParsedCommand(
        command=command,
        quiet=quiet,
        raw_text=raw_text,
        without_prefix=without_prefix,
        mentions=list(mentions or []),
    )
    if reply_user_id:
        parsed.target_user_id = str(reply_user_id)
    if reply_message_id:
        parsed.message_id = str(reply_message_id)

    if command in TEXT_COMMANDS:
        text_value = full_rest
        if quiet and text_value.lower() in QUIET_WORDS:
            text_value = ""
        parsed.text = text_value
        parsed.args = filtered_tokens
        parsed.reason = rest_lines or None
        return parsed

    args: list[str] = []
    index = 0
    duration_tokens_skipped = 0
    while index < len(filtered_tokens):
        token = filtered_tokens[index]
        lower = token.lower()
        if command in {
            "purge",
            "purge_user",
            "threshold",
            "kick_active",
            "autokick",
            "mode",
            "unmuteall",
            "unbanall",
            "kickallnew",
        }:
            # этим командам нужны числовые/временные аргументы, не цель
            args.append(token)
            index += 1
            continue
        if lower in QUIET_WORDS:
            parsed.quiet = True
            index += 1
            continue
        if token.startswith("@") and len(token) > 1:
            if parsed.target_username is None and parsed.target_user_id is None:
                parsed.target_username = token[1:]
            else:
                args.append(token)
            index += 1
            continue
        if token.isdigit() and len(token) >= 5 and parsed.target_user_id is None:
            parsed.target_user_id = token
            index += 1
            continue
        if (
            token.isdigit()
            and len(token) < 5
            and command in PUNISH_COMMANDS
            and parsed.target_user_id is None
            and parsed.target_username is None
        ):
            parsed.target_user_id = token
            index += 1
            continue
        if command in {"purge_user", "dm"} and token.startswith("-"):
            parsed.args.append(token)
            index += 1
            continue
        # Длительность
        if token.isdigit() and index + 1 < len(filtered_tokens):
            next_lower = filtered_tokens[index + 1].lower()
            if next_lower in DURATION_UNITS:
                factor = DURATION_UNITS[next_lower]
                amount = int(token)
                parsed.duration_minutes = max(1, amount // 60) if factor == 0 else amount * factor
                index += 2
                duration_tokens_skipped += 1
                continue
        duration = parse_duration_minutes(lower)
        if (
            duration is not None
            and not token.isdigit()
            and command not in {"id", "ping", "check", "rules", "welcome"}
        ):
            parsed.duration_minutes = duration
            index += 1
            duration_tokens_skipped += 1
            continue
        args.append(token)
        index += 1

    if parsed.reason is None and rest_lines:
        parsed.reason = rest_lines
    if (
        parsed.reason is None
        and command in PUNISH_COMMANDS
        and args
        and (parsed.target_user_id or parsed.target_username)
        and not (command == "wipe" and all(arg.isdigit() for arg in args))
    ):
        parsed.reason = " ".join(args)
    parsed.args = args
    _ = duration_tokens_skipped
    return parsed


def to_command_request(
    *,
    platform: str,
    chat_id: str,
    chat_title: str | None,
    actor_id: str,
    actor_username: str | None,
    actor_name: str | None,
    actor_is_admin: bool,
    parsed: ParsedCommand,
) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "text": parsed.text,
        "reply_message_id": parsed.message_id,
    }
    if parsed.duration_minutes is not None:
        meta["duration_minutes"] = parsed.duration_minutes
    return {
        "platform": platform,
        "chat": {"external_id": str(chat_id), "title": chat_title, "platform": platform},
        "actor": {
            "id": str(actor_id),
            "username": actor_username,
            "name": actor_name,
            "is_admin": actor_is_admin,
        },
        "command": parsed.command,
        "args": parsed.args,
        "target": {
            "user_id": parsed.target_user_id,
            "username": parsed.target_username,
            "message_id": parsed.message_id,
        },
        "reason": parsed.reason,
        "quiet": parsed.quiet,
        "raw_text": parsed.raw_text,
        "meta": meta,
    }


def known_commands() -> set[str]:
    return set(COMMAND_ALIASES.values())
