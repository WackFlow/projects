"""Chat-local permissions. Callers authorize the actor, audit and commit."""

import re

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Chat, ChatRank, Organization

_HELPER = frozenset({"warn", "diag", "staff"})
_MODERATOR = _HELPER | {"mute", "unmute", "del"}
_COMMANDS = {
    "helper": _HELPER,
    "moderator": _MODERATOR,
    "senior": _MODERATOR | {"ban", "unban", "kick", "dryrun"},
}
_LEVEL = {"helper": 1, "moderator": 2, "senior": 3}


def allows(rank: str | None, command: str) -> bool:
    return command in _COMMANDS.get(rank or "", frozenset())


def _active_chat(chat: Chat, *, sandbox: bool = False):
    return (
        select(Chat.id)
        .join(Organization, Organization.id == Chat.org_id)
        .where(
            Chat.id == chat.id,
            Chat.org_id == chat.org_id,
            Chat.status == "active",
            Organization.status == ("demo" if sandbox else "approved"),
            Organization.deleted_at.is_(None),
            Organization.is_demo.is_(sandbox),
        )
    )


async def list_staff(
    db: AsyncSession, chat: Chat, *, sandbox: bool = False
) -> list[dict[str, str]]:
    rows = await db.execute(
        select(ChatRank.platform_user_id, ChatRank.rank)
        .where(ChatRank.chat_id.in_(_active_chat(chat, sandbox=sandbox)))
        .order_by(ChatRank.platform_user_id)
    )
    return [{"user_id": user_id, "rank": rank} for user_id, rank in rows]


async def get_rank(db: AsyncSession, chat: Chat, user_id: str) -> str | None:
    return await db.scalar(
        select(ChatRank.rank).where(
            ChatRank.chat_id.in_(_active_chat(chat)), ChatRank.platform_user_id == user_id
        )
    )


async def set_rank(
    db: AsyncSession,
    chat: Chat,
    user_id: str,
    rank: str | None,
    *,
    sandbox: bool = False,
    actor_id: str | None = None,
    creator: bool = False,
) -> None:
    if not re.fullmatch(r"[1-9][0-9]{0,19}", user_id):
        raise ValueError("Некорректный ID пользователя")
    if rank is not None and rank not in _COMMANDS:
        raise ValueError("Неизвестный ранг")
    if await db.scalar(_active_chat(chat, sandbox=sandbox).with_for_update(of=Chat)) is None:
        raise ValueError("Чат недоступен")
    if actor_id is not None:
        if actor_id == user_id or not re.fullmatch(r"[1-9][0-9]{0,19}", actor_id):
            raise PermissionError
        # Native admins without a delegated rank outrank senior. A local rank caps
        # an admin's authority; neither peers nor higher ranks can be edited.
        actor_rank = None if creator else await get_rank(db, chat, actor_id)
        current = await get_rank(db, chat, user_id)
        ceiling = 4 if actor_rank is None else _LEVEL.get(actor_rank, 0)
        if (current and _LEVEL.get(current, 4) >= ceiling) or (rank and _LEVEL[rank] >= ceiling):
            raise PermissionError
    if rank is None:
        await db.execute(
            delete(ChatRank).where(
                ChatRank.chat_id == chat.id, ChatRank.platform_user_id == user_id
            )
        )
        return
    stmt = insert(ChatRank).values(chat_id=chat.id, platform_user_id=user_id, rank=rank)
    await db.execute(
        stmt.on_conflict_do_update(
            index_elements=[ChatRank.chat_id, ChatRank.platform_user_id], set_={"rank": rank}
        )
    )
