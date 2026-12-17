from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.types import ChatPermissions

from bots.telegram_moderator import protection as p


@pytest.mark.asyncio
async def test_dm_button_bound_once(monkeypatch):
    monkeypatch.setattr(p, "private_reply", AsyncMock())
    monkeypatch.setattr(p, "delete_command", AsyncMock())
    chat = Obj(id=-100123)
    reply = Obj(chat=chat, from_user=Obj(id=12, is_bot=False), sender_chat=None, message_id=5)
    msg = MagicMock(
        chat=chat, from_user=Obj(id=11, is_bot=False), sender_chat=None, reply_to_message=reply
    )
    bot, client, execute = AsyncMock(), AsyncMock(), AsyncMock(return_value=True)
    bot.get_chat_administrators.return_value = []
    bot.get_chat_member.return_value = Obj(status="member", user=Obj(is_bot=False))
    bot.send_message.return_value = Obj(message_id=7)
    client.report_member.return_value = {"staff": ["18"], "readonly": False, "binding": 2}
    client.decide_report.return_value = {"ok": True, "actions": [{"type": "mute"}]}
    executor = MagicMock(bot=bot)
    await p.send_report(msg, client, executor)
    data = bot.send_message.await_args.kwargs["reply_markup"].inline_keyboard[0][-1].callback_data
    assert data.endswith(":mute") and len(data) <= 64
    cb = Obj(
        data=data,
        from_user=Obj(id=19),
        message=Obj(chat=Obj(id=18), message_id=7),
        answer=AsyncMock(),
    )
    await p.decide(cb, client, executor, execute)
    client.decide_report.assert_not_awaited()
    cb.from_user.id = 18
    await p.decide(cb, client, executor, execute)
    await p.decide(cb, client, executor, execute)
    execute.assert_awaited_once()
    assert execute.await_args is not None
    assert execute.await_args.kwargs["report_group"] == chat.id
    assert client.decide_report.await_args.args[0]["target"] == 12


@pytest.mark.asyncio
async def test_night_snapshot_before_write_and_restore():
    bot, client = AsyncMock(), AsyncMock()
    original = {"can_send_messages": True, "can_send_photos": False, "can_invite_users": True}
    bot.get_chat.return_value = Obj(permissions=ChatPermissions.model_validate(original))
    client.update_night.return_value = {"ok": True}
    job = {"binding": 1, "group": -2, "op": "lock", "snapshot": {}}
    bot.set_chat_permissions.return_value = False
    await p.apply_night(client, bot, job)
    client.update_night.assert_awaited_once()
    assert client.update_night.await_args.args[0]["complete"] is False
    locked = bot.set_chat_permissions.await_args.args[1]
    assert not locked.can_send_messages and locked.can_invite_users
    bot.get_chat.return_value = Obj(permissions=locked)
    bot.set_chat_permissions.return_value = True
    await p.apply_night(
        client, bot, {**job, "op": "restore", "snapshot": {"permissions": original}}
    )
    assert bot.set_chat_permissions.await_args.args[1].model_dump(exclude_none=True) == original
    assert client.update_night.await_args.args[0]["complete"] is True


@pytest.mark.asyncio
async def test_restart_restores_sending_but_keeps_live_invite_policy():
    bot, client = AsyncMock(), AsyncMock()
    client.update_night.return_value = {"ok": True}
    original = {"can_send_messages": True, "can_invite_users": True}
    job = {"binding": 1, "group": -2, "op": "restore", "snapshot": {"permissions": original}}
    bot.get_chat.return_value = Obj(permissions=ChatPermissions(can_invite_users=False))
    await p.apply_night(client, bot, job)
    restored = bot.set_chat_permissions.await_args.args[1]
    assert restored.can_send_messages and not restored.can_invite_users
    bot.get_chat.return_value = Obj(permissions=restored)
    await p.apply_night(client, bot, job)
    bot.set_chat_permissions.assert_awaited_once()
