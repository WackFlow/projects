from httpx import AsyncClient
from sqlalchemy import select

from app.db import get_session_factory
from app.models import AuditLog, Chat, Membership, Organization, User
from app.services.auth_service import create_session
from app.services.chat_staff import allows, get_rank, list_staff, set_rank
from app.services.stats import reveal_audit_details


def test_rank_permissions() -> None:
    helper = {"warn", "diag", "staff"}
    moderator = helper | {"mute", "unmute", "del"}
    senior = moderator | {"ban", "unban", "kick", "dryrun"}
    commands = senior | {"rank", "wipe", "unknown"}
    for rank, expected in (
        (None, set()),
        ("admin", set()),
        ("helper", helper),
        ("moderator", moderator),
        ("senior", senior),
    ):
        assert {cmd for cmd in commands if allows(rank, cmd)} == expected


async def _tenant(role: str, status: str = "approved") -> tuple[dict[str, str], Chat, int]:
    async with get_session_factory()() as db:
        user = User(name=role)
        org = Organization(name=role, slug=role, status=status, is_demo=status == "demo")
        db.add_all([user, org])
        await db.flush()
        user.telegram_id = 100000 + user.id
        if role == "owner":
            org.owner_user_id = user.id
        chat = Chat(org_id=org.id, external_id=role)
        db.add_all([chat, Membership(org_id=org.id, user_id=user.id, role=role)])
        token = await create_session(db, user.id)
        await db.commit()
        return {"Authorization": f"Bearer {token}"}, chat, user.id


async def test_staff_lifecycle_and_audit(client: AsyncClient) -> None:
    headers, chat, actor = await _tenant("admin")
    path = f"/api/panel/chats/{chat.id}/staff"
    url = f"{path}/123"
    for rank in ("helper", "senior"):
        response = await client.put(url, headers=headers, json={"rank": rank})
        assert response.json() == {"ok": True}
    assert (await client.get(path, headers=headers)).json() == {
        "items": [{"user_id": "123", "rank": "senior", "panel_access": False}]
    }
    async with get_session_factory()() as db:
        other = Chat(org_id=chat.org_id, external_id="other")
        db.add(other)
        await db.flush()
        assert await get_rank(db, chat, "123") == "senior"
        assert await get_rank(db, other, "123") is None
        await set_rank(db, other, "123", "helper")
        await db.commit()
    assert (await client.delete(url, headers=headers)).json() == {"ok": True}
    async with get_session_factory()() as db:
        assert await list_staff(db, chat) == []
        assert await get_rank(db, other, "123") == "helper"
        logs = list(await db.scalars(select(AuditLog).order_by(AuditLog.id)))
        assert [log.action for log in logs] == [
            "chat.staff.set",
            "chat.staff.set",
            "chat.staff.remove",
        ]
        for log, rank in zip(logs, ("helper", "senior", None), strict=True):
            assert log.org_id == chat.org_id and log.actor_user_id == actor
            assert reveal_audit_details(log.details) == {
                "chat_id": chat.id,
                "user_id": "123",
                "rank": rank,
            }


async def test_staff_denials(client: AsyncClient) -> None:
    headers, chat, _ = await _tenant("owner")
    path = f"/api/panel/chats/{chat.id}/staff"
    assert (await client.get(path)).status_code == 401
    assert (
        await client.put(f"{path}/123", headers=headers, json={"rank": "owner"})
    ).status_code == 422
    assert (
        await client.put(f"{path}/@name", headers=headers, json={"rank": "helper"})
    ).status_code == 422
    assert (await client.get(path, headers=headers)).json() == {"items": []}
    async with get_session_factory()() as db:
        foreign = Organization(name="foreign", slug="foreign", status="approved")
        db.add(foreign)
        await db.flush()
        outside = Chat(org_id=foreign.id, external_id="outside")
        inactive = Chat(org_id=chat.org_id, external_id="inactive", status="disabled")
        db.add_all([outside, inactive])
        await db.commit()
    viewer, own_chat, _ = await _tenant("viewer")
    demo, demo_chat, _ = await _tenant("admin", "demo")
    for auth, target, code in (
        (headers, outside, 404),
        (headers, inactive, 404),
        (viewer, own_chat, 403),
        (demo, demo_chat, 403),
    ):
        path = f"/api/panel/chats/{target.id}/staff"
        assert (await client.get(path, headers=auth)).status_code == code
        put = await client.put(f"{path}/123", headers=auth, json={"rank": "helper"})
        assert put.status_code == code
        assert (await client.delete(f"{path}/123", headers=auth)).status_code == code
    async with get_session_factory()() as db:
        assert await db.scalar(select(AuditLog.id)) is None
