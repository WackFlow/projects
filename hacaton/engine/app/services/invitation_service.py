"""Приглашения: платформенное auto-approval и участники организации."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.security import hash_token, new_token
from app.models.entities import AuthToken, Invitation, Membership, Organization, User

INVITATION_KINDS = {"org_approval", "member"}
MEMBER_ROLES = {"owner", "admin", "viewer"}


class InvitationError(ValueError):
    pass


async def create_invitation(
    session: AsyncSession,
    *,
    kind: str,
    org_id: int | None = None,
    email: str | None = None,
    role: str = "viewer",
    created_by_user_id: int | None = None,
    ttl_days: int | None = None,
    note: str = "",
) -> tuple[Invitation, str]:
    if kind not in INVITATION_KINDS:
        raise InvitationError("kind: org_approval или member")
    if kind == "member":
        if org_id is None:
            raise InvitationError("Для member-приглашения нужен org_id")
        if role not in MEMBER_ROLES:
            raise InvitationError("role: owner, admin или viewer")
    else:
        org_id = None
    normalized_email = email.strip().lower() if email else None
    raw = new_token("inv_")
    days = int(ttl_days if ttl_days is not None else get_settings().invitation_ttl_days)
    row = Invitation(
        kind=kind,
        org_id=org_id,
        email=normalized_email,
        role=role,
        token_hash=hash_token(raw),
        token_prefix=raw[:12],
        expires_at=datetime.now(UTC) + timedelta(days=max(1, days)),
        created_by_user_id=created_by_user_id,
        note=note[:300],
    )
    session.add(row)
    await session.flush()
    return row, raw


async def find_invitation(
    session: AsyncSession, raw_code: str, *, lock: bool = False
) -> Invitation | None:
    if not raw_code or not raw_code.strip():
        return None
    stmt = select(Invitation).where(Invitation.token_hash == hash_token(raw_code.strip()))
    if lock:
        stmt = stmt.with_for_update()
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None or row.revoked_at is not None or row.accepted_at is not None:
        return None
    if row.expires_at <= datetime.now(UTC):
        return None
    return row


def invitation_dict(row: Invitation, *, include_token: str | None = None) -> dict[str, object]:
    payload: dict[str, object] = {
        "id": row.id,
        "kind": row.kind,
        "org_id": row.org_id,
        "email": row.email,
        "role": row.role,
        "token_prefix": row.token_prefix,
        "expires_at": row.expires_at.isoformat(),
        "accepted_at": row.accepted_at.isoformat() if row.accepted_at else None,
        "revoked_at": row.revoked_at.isoformat() if row.revoked_at else None,
        "note": row.note,
        "created_at": row.created_at.isoformat(),
    }
    if include_token is not None:
        payload["token"] = include_token
    return payload


async def mark_invitation_accepted(
    session: AsyncSession, row: Invitation, *, user_id: int | None
) -> None:
    row.accepted_at = datetime.now(UTC)
    row.accepted_by_user_id = user_id
    await session.flush()


async def is_verified_email_domain(session: AsyncSession, email: str | None) -> bool:
    if not email or "@" not in email:
        return False
    domain = email.rsplit("@", 1)[1].strip().lower()
    if not domain:
        return False
    allowed = set(get_settings().verified_email_domain_list)
    from app.services.settings import get_setting

    approval = await get_setting(session, "approval", {})
    if isinstance(approval, dict):
        for item in approval.get("verified_domains") or []:
            allowed.add(str(item).strip().lower().lstrip("@"))
    if domain in allowed:
        return True
    verified_org_ids = (
        (
            await session.execute(
                select(Organization.id).where(Organization.verified_domain == domain)
            )
        )
        .scalars()
        .all()
    )
    return bool(verified_org_ids)


async def accept_member_invitation(
    session: AsyncSession, raw_code: str, user: User
) -> Organization:
    row = await find_invitation(session, raw_code, lock=True)
    if row is None or row.kind != "member" or row.org_id is None:
        raise InvitationError("Приглашение недействительно или истекло")
    if row.email and (user.email or "").strip().lower() != row.email:
        raise InvitationError("Приглашение выдано на другой email")
    org = await session.get(Organization, row.org_id)
    if org is None or org.deleted_at is not None:
        raise InvitationError("Организация не найдена")
    membership = (
        await session.execute(
            select(Membership).where(Membership.org_id == org.id, Membership.user_id == user.id)
        )
    ).scalar_one_or_none()
    if membership is None:
        session.add(Membership(org_id=org.id, user_id=user.id, role=row.role))
    else:
        membership.role = row.role
    user.active_org_id = org.id
    await mark_invitation_accepted(session, row, user_id=user.id)
    return org


async def consume_email_token(session: AsyncSession, raw: str, kind: str) -> AuthToken | None:
    from app.services.auth_service import consume_token

    return await consume_token(session, raw, kind)
