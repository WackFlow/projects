"""Resolve live web permissions without granting membership to bot/config endpoints."""

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Chat, ChatRank, Membership, Organization, User
from app.services.chat_staff import LEVEL


@dataclass(slots=True)
class PanelAccess:
    user: User
    org: Organization | None
    role: str
    ranks: dict[int, int] = field(default_factory=dict)

    @property
    def owner(self) -> bool:
        return bool(self.org and self.role == "owner" and self.org.owner_user_id == self.user.id)

    @property
    def panel_rank(self) -> int:
        return 5 if self.owner else max(self.ranks.values(), default=0)

    @property
    def full_access(self) -> bool:
        return self.panel_rank == 5

    @property
    def scoped(self) -> bool:
        return self.role == "chat_moderator" and not self.full_access

    def chat_rank(self, chat_id: int) -> int:
        return 5 if self.full_access else self.ranks.get(chat_id, 0)

    def capabilities(self) -> dict[str, Any]:
        return {"role": self.role, "panel_rank": self.panel_rank, "full_access": self.full_access}


async def membership_organizations(db: AsyncSession, user: User) -> dict[int, PanelAccess]:
    rows = await db.execute(
        select(Organization, Membership.role)
        .join(Membership, Membership.org_id == Organization.id)
        .where(Membership.user_id == user.id, Organization.deleted_at.is_(None))
        .order_by(Membership.id)
    )
    return {org.id: PanelAccess(user, org, role) for org, role in rows}


async def panel_organizations(db: AsyncSession, user: User) -> dict[int, PanelAccess]:
    result = await membership_organizations(db, user)
    if (
        not user.telegram_id
        or user.telegram_id <= 0
        or any(a.org and a.org.is_demo for a in result.values())
    ):
        return result
    grants = await db.execute(
        select(Organization, Chat.id, ChatRank.rank)
        .select_from(ChatRank)
        .join(Chat, Chat.id == ChatRank.chat_id)
        .join(Organization, Organization.id == Chat.org_id)
        .where(
            ChatRank.platform_user_id == str(user.telegram_id),
            ChatRank.panel_owner_id == Organization.owner_user_id,
            ChatRank.panel_rank == ChatRank.rank,
            ChatRank.rank.in_(LEVEL.keys()),
            Chat.platform == "telegram",
            Chat.status == "active",
            Organization.status == "approved",
            Organization.deleted_at.is_(None),
            Organization.is_demo.is_(False),
        )
        .order_by(Chat.id)
    )
    for org, chat_id, rank in grants:
        access = result.setdefault(org.id, PanelAccess(user, org, "chat_moderator"))
        if not access.owner:
            access.role = "chat_moderator"
            access.ranks[chat_id] = LEVEL[rank]
    return result


def selected(user: User, choices: dict[int, PanelAccess]) -> PanelAccess:
    # Don't silently redirect a mutation to another tenant after a grant is withdrawn.
    empty = PanelAccess(user, None, "viewer")
    if user.active_org_id is not None:
        return choices.get(user.active_org_id, empty)
    return next(iter(choices.values()), empty)
