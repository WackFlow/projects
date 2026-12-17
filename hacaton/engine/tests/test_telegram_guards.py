"""Offline command and acknowledgement tests; no database or Telegram connection."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache.base import MemoryCache
from app.core.events import ChatInfo, CommandRequest, CommandTarget, UserInfo
from app.models.entities import (
    ActionExecution,
    Chat,
    ChatSettings,
    Organization,
    Strike,
    UserActivity,
)
from app.services import commands
from app.services.action_outbox import OutboxConflictError, complete_action_result

pytestmark = pytest.mark.asyncio


@pytest.fixture
def context(monkeypatch: pytest.MonkeyPatch):
    db = MagicMock(spec=AsyncSession)
    db.execute.return_value = MagicMock()
    db.get.return_value = Organization(id=2, status="approved", is_demo=False)
    chat = Chat(id=1, org_id=2, platform="telegram", external_id="-42", status="active")
    chat.settings = ChatSettings(admins=[])
    monkeypatch.setattr(commands, "get_brand_name", AsyncMock(return_value="test"))
    monkeypatch.setattr(commands, "load_chat", AsyncMock(return_value=chat))
    monkeypatch.setattr(commands, "audit", AsyncMock())
    return db, chat


def request(command: str, *args: str, admin: bool = True) -> CommandRequest:
    return CommandRequest(
        chat=ChatInfo(external_id="-42"),
        actor=UserInfo(id="10", is_admin=admin),
        command=command,
        args=list(args),
        target=CommandTarget(user_id="20"),
    )


@pytest.mark.parametrize("staff", [None, "senior"])
async def test_no_rank_bootstrap_or_local_override(context, staff) -> None:
    db, chat = context
    chat.settings.admins = ["10"] if staff else []
    db.scalar.return_value = staff
    req = request("/rank", "20", "helper", admin=False)
    cache = MemoryCache()
    first = await commands.handle_command(db, req, cache=cache)
    again = await commands.handle_command(db, req, cache=cache)
    assert not first.ok and not first.silent and not again.ok and again.silent
    db.execute.assert_not_called()
    db.add.assert_not_called()


@pytest.mark.parametrize(
    "args",
    [("20;", "helper"), ("20", "helper' OR 1=1"), ("20", "senior", "--"), ("10", "remove")],
)
async def test_invalid_rank_never_writes(context, args) -> None:
    db, _ = context
    result = await commands.handle_command(db, request("rank", *args), cache=MemoryCache())
    assert not result.ok
    db.execute.assert_not_called()


@pytest.mark.parametrize(
    "actor,current,rank,allowed",
    [
        (None, None, "senior", True),
        ("helper", None, "helper", False),
        ("moderator", None, "senior", False),
        ("moderator", "moderator", "remove", False),
        ("moderator", "senior", "helper", False),
        ("senior", None, "moderator", True),
    ],
)
async def test_rank_hierarchy(context, actor, current, rank, allowed) -> None:
    db, _ = context
    db.scalar.side_effect = [1, actor, current]
    result = await commands.handle_command(db, request("rank", "20", rank), cache=MemoryCache())
    assert result.ok is allowed
    assert db.execute.await_count == int(allowed)


@pytest.mark.parametrize(
    "token", ["", "0m", "-1m", "0.001m", "1/100m", "'1 / 100'm", "2 h", "2h!", "366d", "junk 1h"]
)
async def test_bad_duration_never_schedules(context, token) -> None:
    db, _ = context
    for cmd in commands.MUTES | {"gmute"}:
        req = request(cmd, *token.split())
        result = await commands.handle_command(db, req, cache=MemoryCache())
        assert not result.ok and "формат времени" in (result.error or "") and not result.actions
    db.add.assert_not_called()


@pytest.mark.parametrize("value", [True, 0, -1, 0.1, "5", 525601])
async def test_duration_metadata_must_be_bounded_integer(context, value) -> None:
    db, _ = context
    req = request("mute")
    req.meta["duration_minutes"] = value
    result = await commands.handle_command(db, req, cache=MemoryCache())
    assert not result.ok and not result.actions


async def test_mute_one_escaped_reply(context) -> None:
    db, _ = context
    req = request("mute", "61s")
    req.reason = "<spam> & bad"
    result = await commands.handle_command(db, req, cache=MemoryCache())
    mute, reply = result.actions
    assert mute.duration_minutes == 2 and not result.text
    assert reply.type == "reply" and reply.params["escaped_html"]
    assert (reply.text or "").count("&lt;spam&gt; &amp; bad") == 1


@pytest.mark.parametrize(
    "kind,threshold,active,shadow,planned",
    [
        ("mute", 2, 2, False, True),
        ("ban", 2, 2, False, True),
        ("mute", 0, 1, False, False),
        ("ban", 2, 3, False, False),
        ("mute", 2, 1, False, False),
        ("ban", 2, 2, True, False),
        ("kick", 2, 2, False, False),
    ],
)
async def test_warn_threshold_plans_only_on_crossing(
    context, kind, threshold, active, shadow, planned
) -> None:
    db, chat = context
    chat.shadow_mode = shadow
    chat.settings.advanced = {"warn_threshold": threshold, "warn_action": kind, "warn_minutes": 17}
    db.scalar.side_effect = [chat.id, active]
    activity = UserActivity(strikes_count=0)
    db.execute.return_value.scalar_one_or_none.return_value = activity
    req = request("warn")
    req.reason = "<bad>&"
    result = await commands.handle_command(db, req, cache=MemoryCache())
    assert result.ok and not result.text and activity.warnings_count == active
    assert [a.type for a in result.actions] == ([kind, "warn"] if planned else ["warn"])
    notice = result.actions[-1]
    assert notice.params["escaped_html"] and (notice.text or "").count("&lt;bad&gt;&amp;") == 1
    rows = [call.args[0] for call in db.add.call_args_list]
    assert [r.kind for r in rows if isinstance(r, Strike)] == ["warn"]
    assert len(rows) == 1 + int(planned)
    if planned:
        assert isinstance(rows[1], ActionExecution) and rows[1].status == "in_progress"
        assert result.actions[0].duration_minutes == (17 if kind == "mute" else None)


async def test_caps_and_utf16_output(context) -> None:
    db, _ = context
    for cmd in ("lastlog", "topmsg"):
        db.execute.return_value.scalars.return_value.all.return_value = []
        result = await commands.handle_command(db, request(cmd, "999999"), cache=MemoryCache())
        assert result.ok and "LIMIT 50" in str(
            db.execute.call_args.args[0].compile(compile_kwargs={"literal_binds": True})
        )
    purge = await commands.handle_command(db, request("purge", "999999"), cache=MemoryCache())
    assert purge.actions[0].params["count"] == 100
    db.execute.return_value.scalars.return_value.all.return_value = [
        UserActivity(username="\U00010000" * 3000)
    ]
    result = await commands.handle_command(db, request("topmsg"), cache=MemoryCache())
    assert result.text and result.text.endswith("…") and len(result.text.encode("utf-16-le")) < 8192


async def test_engine_command_rate_limit_by_actor(context) -> None:
    db, _ = context
    cache = MemoryCache()
    req = request("ping")
    for _ in range(35):
        assert (await commands.handle_command(db, req, cache=cache)).ok
    blocked = await commands.handle_command(db, req, cache=cache)
    assert not blocked.ok and blocked.silent
    req.actor.id = "11"
    assert (await commands.handle_command(db, req, cache=cache)).ok


@pytest.mark.parametrize("command", ["mute", "ban", "unmute", "unban"])
@pytest.mark.parametrize("success", [False, True])
async def test_strike_only_after_confirmed_action(context, command, success) -> None:
    db, chat = context
    active = Strike(active=True)
    activity = UserActivity(strikes_count=0)
    req = request(command, "1h") if command == "mute" else request(command)
    result = await commands.handle_command(db, req, cache=MemoryCache())
    assert result.ok
    (execution,) = db.add.call_args.args
    assert isinstance(execution, ActionExecution) and execution.status == "in_progress"
    db.execute.assert_not_called()
    execution.idempotency_key = "act-test"
    execution.ok = False
    db.scalar.return_value = chat
    locked = MagicMock()
    locked.scalar_one_or_none.return_value = execution
    query = MagicMock()
    query.scalar_one_or_none.return_value = activity
    query.scalars.return_value.all.return_value = [active]
    db.execute.side_effect = [locked, locked, query, locked] if success else [locked] * 3
    with pytest.raises(OutboxConflictError):
        await complete_action_result(db, 1, ok=True)
    for _ in range(2):
        await complete_action_result(
            db, 1, ok=success, idempotency_key="act-test", claim_generation=1
        )
    assert execution.status == ("completed" if success else "dead")
    created = success and command in {"mute", "ban"}
    assert activity.strikes_count == int(created)
    assert db.add.call_count == 1 + int(created)
    assert active.active is (not success or created)
    if created:
        strike = db.add.call_args.args[0]
        assert strike.kind == command and strike.active and strike.platform_user_id == "20"
