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


@pytest.mark.parametrize("command", ["mute", "ban", "unmute", "unban"])
@pytest.mark.parametrize("success", [False, True])
async def test_strike_only_after_confirmed_action(context, command, success) -> None:
    db, chat = context
    active = Strike(active=True)
    activity = UserActivity(strikes_count=0)
    result = await commands.handle_command(db, request(command), cache=MemoryCache())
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
