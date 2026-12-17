"""Mounted under the authenticated internal bot router only."""

from datetime import UTC, datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache.base import get_cache
from app.core.events import ChatInfo, CommandRequest, CommandResult, CommandTarget, UserInfo
from app.db import get_db
from app.models.entities import Chat, ChatRank, ChatSettings, Organization
from app.services.chat_staff import LEVEL
from app.services.commands import handle_command
from app.services.stats import audit

router = APIRouter(prefix="/protection")


def _groups():
    return (
        select(Chat, ChatSettings, Organization.shadow_mode)
        .join(ChatSettings, ChatSettings.chat_id == Chat.id)
        .join(Organization, Organization.id == Chat.org_id)
        .where(
            Chat.platform == "telegram",
            Chat.external_id.like("-%"),
            Chat.status == "active",
            Organization.status == "approved",
            Organization.deleted_at.is_(None),
            Organization.is_demo.is_(False),
        )
    )


class Report(BaseModel):
    group: int = Field(lt=0)
    reporter: int = Field(gt=0)
    target: int = Field(gt=0)
    message: int = Field(gt=0)


class Decision(Report):
    binding: int = Field(gt=0)
    actor: int = Field(gt=0)
    # Live rights attested by the internal Telegram adapter for this operation.
    native_admin: bool
    command: Literal["del", "mute", "dismiss"]


@router.post("/report")
async def report(req: Report, db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    row = (await db.execute(_groups().where(Chat.external_id == str(req.group)))).one_or_none()
    if not row or req.reporter == req.target:
        raise HTTPException(403)
    chat, settings, shadow = row
    cache = get_cache().scope(org_id=chat.org_id, chat_id=chat.id)
    if await cache.incr(f"report:{req.reporter}", 60) > 2 or await cache.incr("reports", 60) > 10:
        raise HTTPException(429)
    staff = await db.scalars(
        select(ChatRank.platform_user_id).where(ChatRank.chat_id == chat.id).limit(50)
    )
    return {
        "binding": chat.id,
        "staff": list(staff),
        "readonly": bool(chat.shadow_mode or shadow or chat.mode == "off"),
    }


@router.post("/decision")
async def decision(req: Decision, db: AsyncSession = Depends(get_db)) -> CommandResult:
    stmt = _groups().where(Chat.id == req.binding, Chat.external_id == str(req.group))
    row = (await db.execute(stmt.with_for_update(of=Chat))).one_or_none()
    if not row or req.actor == req.target:
        raise HTTPException(403)
    chat, settings, shadow = row
    ranks = dict(
        (
            await db.execute(
                select(ChatRank.platform_user_id, ChatRank.rank).where(
                    ChatRank.chat_id == chat.id,
                    ChatRank.platform_user_id.in_([str(req.actor), str(req.target)]),
                )
            )
        )
        .tuples()
        .all()
    )
    level = LEVEL.get(ranks.get(str(req.actor), ""), 0)
    if not req.native_admin and level < (1 if req.command == "dismiss" else 2):
        raise HTTPException(403)
    result = CommandResult(silent=True)
    if req.command != "dismiss":
        if (
            chat.shadow_mode
            or shadow
            or chat.mode == "off"
            or str(req.target) in ranks
            or str(req.target) in (settings.admins or [])
        ):
            raise HTTPException(403)
        result = await handle_command(
            db,
            CommandRequest(
                chat=ChatInfo(external_id=str(req.group)),
                actor=UserInfo(id=str(req.actor), is_admin=req.native_admin),
                target=CommandTarget(user_id=str(req.target), message_id=str(req.message)),
                command=req.command,
                args=["60m"] if req.command == "mute" else [],
                quiet=True,
                reason="Жалоба участника",
            ),
        )
    await audit(
        db,
        org_id=chat.org_id,
        actor_user_id=None,
        actor_type="bot",
        action="report.decision",
        details=req.model_dump(),
    )
    await db.commit()
    return result


def is_night(policy: dict[str, Any], now: datetime) -> bool:
    if policy.get("night_enabled") is not True:
        return False
    start, end = policy.get("night_start", 23), policy.get("night_end", 7)
    offset = policy.get("utc_offset", 0)
    if not all(type(v) is int for v in (start, end, offset)):
        return False
    if not (0 <= start < 24 and 0 <= end < 24 and -12 <= offset <= 14):
        return False
    hour = (now.astimezone(UTC).hour + offset) % 24
    return (hour - start) % 24 < (end - start) % 24


def _transition(chat: Chat, settings: ChatSettings, shadow: bool, now: datetime) -> str | None:
    state = settings.night_snapshot or {}
    if settings.lockdown or (settings.ro_until and settings.ro_until > now):
        return None
    if not (shadow or chat.shadow_mode or chat.mode == "off") and is_night(
        settings.advanced or {}, now
    ):
        return None if state.get("locked") else "lock"
    return "restore" if state else None


@router.get("/night")
async def night(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    now = datetime.now(UTC)
    jobs = []
    for chat, settings, shadow in await db.execute(_groups()):
        transition = _transition(chat, settings, shadow, now)
        if transition and chat.external_id[1:].isdigit():
            jobs.append(
                {
                    "binding": chat.id,
                    "group": int(chat.external_id),
                    "op": transition,
                    "snapshot": settings.night_snapshot or {},
                }
            )
    return {"items": jobs}


class NightUpdate(BaseModel):
    binding: int = Field(gt=0)
    group: int = Field(lt=0)
    op: Literal["lock", "restore"]
    permissions: dict[str, bool] = Field(min_length=1, max_length=64)
    complete: bool


@router.post("/night")
async def night_update(req: NightUpdate, db: AsyncSession = Depends(get_db)) -> dict[str, bool]:
    stmt = _groups().where(Chat.id == req.binding, Chat.external_id == str(req.group))
    row = (await db.execute(stmt.with_for_update())).one_or_none()
    if not row:
        raise HTTPException(404)
    chat, settings, shadow = row
    state = settings.night_snapshot or {}
    if _transition(chat, settings, shadow, datetime.now(UTC)) != req.op:
        raise HTTPException(409)
    if state and state["permissions"] != req.permissions:
        raise HTTPException(409)
    if req.op == "lock":
        if req.complete and not state:
            raise HTTPException(409)
        settings.night_snapshot = {"permissions": req.permissions, "locked": req.complete}
    elif req.complete:
        settings.night_snapshot = {}
    await db.commit()
    return {"ok": True}
