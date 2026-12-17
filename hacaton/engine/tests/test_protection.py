from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException

from app.api import routes_protection as api
from app.cache.base import MemoryCache
from app.core.events import CallbackInfo, ChatInfo, Event, UserInfo
from app.models.entities import Chat, ChatSettings
from app.services import audience_service as audience
from app.services import event_service as events
from app.services.face_control import RiskAssessment


def test_night_restore_and_bounds():
    now = datetime(2026, 1, 1, 20, tzinfo=UTC)
    policy = {"night_enabled": True, "utc_offset": 3}
    chat = Chat(mode="auto")
    settings = ChatSettings(advanced=policy)
    assert api._transition(chat, settings, False, now) == "lock"
    assert not api.is_night(policy, now.replace(hour=4))
    assert not api.is_night({**policy, "night_start": True}, now)
    settings.night_snapshot = {"locked": True}
    assert api._transition(chat, settings, False, now) is None
    assert api._transition(chat, settings, False, now.replace(hour=4)) == "restore"
    settings.lockdown = True
    assert api._transition(chat, settings, False, now.replace(hour=4)) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "rank,target,shadow,allowed",
    [
        ("helper", False, False, False),
        ("moderator", True, False, False),
        ("moderator", False, True, False),
        ("moderator", False, False, True),
    ],
)
async def test_report_authority(monkeypatch, rank, target, shadow, allowed):
    db = AsyncMock()
    row, staff = MagicMock(), MagicMock()
    row.one_or_none.return_value = (Chat(id=4, org_id=5), ChatSettings(), shadow)
    staff.tuples.return_value.all.return_value = [("2", rank)] + (
        [("3", "helper")] if target else []
    )
    db.execute.side_effect = [row, staff]
    run = AsyncMock(return_value=api.CommandResult())
    monkeypatch.setattr(api, "handle_command", run)
    monkeypatch.setattr(api, "audit", AsyncMock())
    req = api.Decision(
        binding=4,
        group=-5,
        actor=2,
        target=3,
        reporter=1,
        message=17,
        native_admin=False,
        command="mute",
    )
    if allowed:
        await api.decision(req, db)
        assert run.await_args is not None
        assert run.await_args.args[1].args == ["60m"]
    else:
        with pytest.raises(HTTPException) as exc:
            await api.decision(req, db)
        assert exc.value.status_code == 403
        run.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "band,expected", [("low", "approved"), ("medium", "pending"), ("high", "rejected")]
)
async def test_join_check(monkeypatch, band, expected):
    monkeypatch.setattr(audience, "dispatch_webhooks", AsyncMock())
    monkeypatch.setattr(audience, "record_audience_event", AsyncMock())
    db = MagicMock(flush=AsyncMock())
    event = Event(type="chat_join_request", chat=ChatInfo(external_id="-7"), user=UserInfo(id="2"))
    result = await audience.create_join_request(
        db,
        Chat(id=7, org_id=1, platform="telegram"),
        ChatSettings(advanced={"join_check_enabled": True}, join_requests={"mode": "manual"}),
        event,
        RiskAssessment(score=0, band=band),
    )
    assert result.request.status == expected
    assert bool(result.actions) == (expected != "pending")


@pytest.mark.asyncio
async def test_newbie_button_sandbox_and_identity(monkeypatch):
    for name in ("_global_ban_scope", "_update_activity", "record_join_timestamp"):
        monkeypatch.setattr(events, name, AsyncMock(return_value=None))
    monkeypatch.setattr(events, "record_audience_event", AsyncMock(return_value=MagicMock()))
    db = MagicMock(flush=AsyncMock(), execute=AsyncMock())
    cache = MemoryCache()
    event = Event(type="join", chat=ChatInfo(external_id="-7"), user=UserInfo(id="2"))
    chat = Chat(id=7, org_id=1, platform="telegram")
    settings = ChatSettings(
        advanced={"captcha_enabled": True, "sandbox_minutes": 10}, face_control={"enabled": False}
    )
    res = await events._handle_join(db, chat, settings, event, cache, "", 0, False)
    assert [a.type for a in res.actions] == ["mute", "reply"]
    assert await cache.scope(org_id=1, chat_id=7).get("sandbox:2")
    data = res.actions[1].params["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
    challenge = db.add.call_args.args[0]
    row = MagicMock()
    row.scalar_one_or_none.return_value = challenge
    db.execute.return_value = row
    event.callback = CallbackInfo(id="1", data=data)
    event.user = UserInfo(id="3")
    denied = await events._handle_callback(db, chat, event, "", cache)
    assert challenge.status == "pending" and len(denied.actions) == 1
    event.user = UserInfo(id="2")
    passed = await events._handle_callback(db, chat, event, "", cache)
    assert challenge.status == "passed" and passed.actions[1].type == "unmute"
