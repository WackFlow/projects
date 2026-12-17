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
TIMED_TARGETS = {
    "mute",
    "smute",
    "dmute",
    "gmute",
    "mute_media",
    "mute_inline",
    "mute_invite",
    "mute_polls",
    "dm",
}


def parse_duration_minutes(text: str) -> int | None:
    if not re.fullmatch(r"[1-9][0-9]{0,7}[smhd]", text):
        return None
    seconds = int(text[:-1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[text[-1]]
    return (seconds + 59) // 60 if seconds <= 365 * 86400 else None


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
        args = [*parts[1:], *rest_lines.split()]
        if command == "rank" and reply_user_id and len(args) == 1:
            args.insert(0, str(reply_user_id))
        return ParsedCommand(
            command=command,
            args=args,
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

    if command in {"topmsg", "lastlog", "purge", "ro", "unmuteall", "unbanall", "kickallnew"}:
        parsed.args = [*filtered_tokens, *rest_lines.split()]
        return parsed

    if command in TIMED_TARGETS | {"purge_user", "wipe", "warn"}:
        if not reply_user_id and filtered_tokens:
            first = filtered_tokens[0]
            if re.fullmatch(r"@[a-zA-Z0-9_]{1,32}", first):
                parsed.target_username = filtered_tokens.pop(0)[1:]
            elif re.fullmatch(r"[1-9][0-9]{0,19}", first):
                parsed.target_user_id = filtered_tokens.pop(0)
        if command in {"purge_user", "wipe"}:
            parsed.args = [*filtered_tokens, *rest_lines.split()]
            return parsed
        if command in TIMED_TARGETS and filtered_tokens:
            # Never search the reason for a valid suffix after a malformed duration.
            parsed.duration_minutes = parse_duration_minutes(filtered_tokens[0])
            if parsed.duration_minutes is None:
                parsed.args = filtered_tokens
                return parsed
            filtered_tokens.pop(0)
        parsed.reason = rest_lines or " ".join(filtered_tokens) or None
        return parsed

    args: list[str] = []
    index = 0
    while index < len(filtered_tokens):
        token = filtered_tokens[index]
        lower = token.lower()
        if command in {
            "purge",
            "purge_user",
            "threshold",
            "setlog",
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
        duration = parse_duration_minutes(token)
        if (
            duration is not None
            and not token.isdigit()
            and command not in {"id", "ping", "check", "rules", "welcome"}
        ):
            parsed.duration_minutes = duration
            index += 1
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
