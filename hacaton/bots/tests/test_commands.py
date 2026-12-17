"""Тесты парсера команд модерации."""

from __future__ import annotations

from bots.common.commands import (
    known_commands,
    parse_command,
    parse_duration_minutes,
    to_command_request,
)


def test_parse_prefixes_and_aliases() -> None:
    for prefix in ("/", "!", "."):
        parsed = parse_command(f"{prefix}ban @spammer 2d флуд")
        assert parsed is not None
        assert parsed.command == "ban"
        assert parsed.target_username == "spammer"
        assert parsed.duration_minutes == 2880
        assert parsed.reason == "флуд"

    mute = parse_command(".мут @user 1h")
    assert mute is not None
    assert mute.command == "mute"
    assert mute.duration_minutes == 60

    pred = parse_command("/пред @user грубит")
    assert pred is not None
    assert pred.command == "warn"
    assert pred.reason == "грубит"

    assert parse_command("!разбан 123456") is not None
    assert parse_command("!разбан 123456").command == "unban"  # type: ignore[union-attr]


def test_parse_reply_target_and_reason_lines() -> None:
    parsed = parse_command(
        "/pban\nСпам и фишинг",
        reply_user_id="501",
        reply_message_id="77",
    )
    assert parsed is not None
    assert parsed.command == "pban"
    assert parsed.target_user_id == "501"
    assert parsed.message_id == "77"
    assert parsed.reason == "Спам и фишинг"

    no_target = parse_command("/ban")
    assert no_target is not None
    assert no_target.target_user_id is None


def test_parse_quiet_and_numeric_target() -> None:
    parsed = parse_command("/warn 123456 тихо спам")
    assert parsed is not None
    assert parsed.command == "warn"
    assert parsed.quiet is True
    assert parsed.target_user_id == "123456"
    assert parsed.reason == "спам"


def test_parse_text_commands_preserve_newlines() -> None:
    rules = parse_command("/rules Не спамить\nБез оскорблений")
    assert rules is not None
    assert rules.command == "rules"
    assert rules.text == "Не спамить\nБез оскорблений"

    msg = parse_command("/msg Привет\nМир")
    assert msg is not None
    assert msg.text == "Привет\nМир"

    check = parse_command("/check что это за ссылка?")
    assert check is not None
    assert check.command == "check"
    assert check.text == "что это за ссылка?"

    report = parse_command("/report спам в чате")
    assert report is not None
    assert report.command == "report"
    assert report.text == "спам в чате"


def test_parse_service_commands_and_misc() -> None:
    purge = parse_command("/purge 50")
    assert purge is not None
    assert purge.command == "purge"
    assert purge.args == ["50"]
    assert purge.duration_minutes is None

    threshold = parse_command("/threshold 40 70")
    assert threshold is not None
    assert threshold.args == ["40", "70"]

    stop = parse_command("/filter_stop_word add реклама")
    assert stop is not None
    assert stop.command == "filter_stop_word"
    assert stop.args == ["add", "реклама"]

    mode = parse_command("/mode auto")
    assert mode is not None
    assert mode.args == ["auto"]

    no_prefix = parse_command("мут @user 1d")
    assert no_prefix is not None
    assert no_prefix.without_prefix is True
    assert no_prefix.command == "mute"
    assert no_prefix.duration_minutes == 1440


def test_parse_bot_username_and_unknowns() -> None:
    parsed = parse_command("/ban@mybot @user", bot_username="mybot")
    assert parsed is not None
    other = parse_command("/ban@otherbot @user", bot_username="mybot")
    assert other is None
    assert parse_command("/unknown") is None
    assert parse_command("привет как дела") is None
    assert parse_command("help") is None
    assert parse_command("") is None


def test_duration_parser() -> None:
    assert parse_duration_minutes("1m") == 1
    assert parse_duration_minutes("30m") == 30
    assert parse_duration_minutes("2h") == 120
    assert parse_duration_minutes("1d") == 1440
    assert parse_duration_minutes("3d") == 4320
    assert parse_duration_minutes("1s") == 1
    assert parse_duration_minutes("61s") == 2
    assert parse_duration_minutes("365d") == 525600
    for token in (
        "1w",
        "2 дня",
        "0m",
        "-1m",
        "1/100m",
        "0.001m",
        "'1 / 100'm",
        "2 h",
        "2h!",
        "366d",
    ):
        assert parse_duration_minutes(token) is None
        parsed = parse_command(f"/mute @user {token} 10m")
        assert parsed and parsed.duration_minutes is None and parsed.args == [*token.split(), "10m"]
    assert parse_duration_minutes("мусор") is None


def test_to_command_request() -> None:
    parsed = parse_command("/mute @user 2h спам")
    assert parsed is not None
    payload = to_command_request(
        platform="telegram",
        chat_id="-100",
        chat_title="Чат",
        actor_id="1",
        actor_username="admin",
        actor_name="Админ",
        actor_is_admin=True,
        parsed=parsed,
    )
    assert payload["command"] == "mute"
    assert payload["chat"]["external_id"] == "-100"
    assert payload["actor"]["is_admin"] is True
    assert payload["target"]["username"] == "user"
    assert payload["meta"]["duration_minutes"] == 120
    assert payload["reason"] == "спам"


def test_all_required_commands_known() -> None:
    commands = known_commands()
    required = {
        "warn",
        "unwarn",
        "warns",
        "mute",
        "smute",
        "dmute",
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
        "wl",
        "diag",
        "raid",
        "raidoff",
        "reason",
        "banlist",
        "warnlist",
        "kickall",
        "kickalloff",
        "kickallnew",
        "kick_active",
        "kick_deleted",
        "ro",
        "rooff",
        "unmuteall",
        "unbanall",
        "autokick",
        "dm",
        "purge",
        "purge_user",
        "addwl",
        "delwl",
        "un",
        "botaddadmin",
        "botdeladmin",
        "reload_admins",
        "filter_stop_word",
        "rules",
        "welcome",
        "pin",
        "unpin",
        "msg",
        "on",
        "off",
        "report",
        "lastlog",
        "setlog",
        "dellog",
        "testlog",
        "status",
        "statusmsg",
        "me",
        "stats",
        "topmsg",
        "gban",
        "gunban",
        "gmute",
        "gunmute",
        "gkick",
        "gmsg",
        "gpin",
        "ping",
        "id",
        "chat",
        "help",
        "check",
        "mode",
        "threshold",
    }
    assert required <= commands
