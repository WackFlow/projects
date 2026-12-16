"""Аутентификация: email/пароль, одноразовые ссылки, Telegram Login, сессии."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.auth_policy import validate_password_strength
from app.core.security import hash_password, hash_token, new_token, verify_password
from app.models.entities import (
    AuthSession,
    AuthToken,
    Membership,
    Organization,
    TelegramNotification,
    User,
)
from app.services.demo_data import provision_demo

NOTIFICATION_MAX_ATTEMPTS = 3


def slugify(value: str) -> str:
    lowered = value.lower().strip()
    slug = re.sub(r"[^a-z0-9а-яё]+", "-", lowered).strip("-")
    if not re.search(r"[a-z0-9]", slug):
        slug = "org-" + hashlib.sha256(value.encode("utf-8")).hexdigest()[:8]
    return slug[:80]


async def _unique_slug(session: AsyncSession, base: str) -> str:
    slug = slugify(base)
    candidate = slug
    counter = 1
    while (
        await session.execute(select(Organization).where(Organization.slug == candidate))
    ).scalar_one_or_none() is not None:
        counter += 1
        candidate = f"{slug}-{counter}"
    return candidate


def is_superadmin_telegram(telegram_id: int | None) -> bool:
    if telegram_id is None:
        return False
    return int(telegram_id) in get_settings().superadmin_ids


def user_is_superadmin(user: User | None) -> bool:
    """Права суперадмина определяются текущим allowlist, а не кешем в БД."""
    if user is None:
        return False
    return is_superadmin_telegram(user.telegram_id)


def organization_public_payload(org: Organization) -> dict[str, Any]:
    return {
        "id": org.id,
        "name": org.name,
        "slug": org.slug,
        "status": org.status,
        "is_demo": bool(org.is_demo),
    }


def profile_payload(user: User) -> dict[str, Any]:
    return {
        "id": user.id,
        "email": user.email,
        "name": user.name,
        "telegram_id": user.telegram_id,
        "telegram_username": user.telegram_username,
        "telegram_verified": user.telegram_id is not None,
        "is_superadmin": user_is_superadmin(user),
    }


async def create_session(
    session: AsyncSession,
    user_id: int,
    days: int | None = None,
    *,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> str:
    ttl_days = int(days if days is not None else get_settings().session_ttl_days)
    token = new_token("sess_")
    now = datetime.now(UTC)
    session.add(
        AuthSession(
            token_hash=hash_token(token),
            user_id=user_id,
            expires_at=now + timedelta(days=ttl_days),
            ip_address=ip_address,
            user_agent=user_agent,
            last_seen_at=now,
        )
    )
    await session.flush()
    return token


async def get_session_by_token(session: AsyncSession, token: str) -> AuthSession | None:
    stmt = select(AuthSession).where(AuthSession.token_hash == hash_token(token))
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_user_by_session(session: AsyncSession, token: str) -> User | None:
    auth = await get_session_by_token(session, token)
    if auth is None or auth.revoked_at is not None:
        return None
    now = datetime.now(UTC)
    if auth.expires_at <= now:
        return None
    ttl = timedelta(days=max(1, int(get_settings().session_ttl_days)))
    # Sliding expiry: продлеваем сессию при активности, но не чаще раза в минуту.
    if (
        auth.last_seen_at is None
        or (now - auth.last_seen_at).total_seconds() >= 60
        or auth.expires_at - now < ttl / 2
    ):
        auth.last_seen_at = now
        auth.expires_at = now + ttl
        await session.flush()
        await session.commit()
    return await session.get(User, auth.user_id)


async def revoke_session_row(session: AsyncSession, row: AuthSession) -> None:
    if row.revoked_at is None:
        row.revoked_at = datetime.now(UTC)
    await session.flush()


async def revoke_all_user_sessions(
    session: AsyncSession, user_id: int, *, exclude_session_id: int | None = None
) -> int:
    rows = list(
        (
            await session.execute(
                select(AuthSession).where(
                    AuthSession.user_id == user_id,
                    AuthSession.revoked_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    now = datetime.now(UTC)
    count = 0
    for row in rows:
        if exclude_session_id is not None and row.id == exclude_session_id:
            continue
        row.revoked_at = now
        count += 1
    await session.flush()
    return count


async def create_organization(
    session: AsyncSession,
    user: User,
    name: str,
    *,
    source: str = "web",
    auto_approved: bool = False,
) -> Organization:
    """Явно создать организацию: pending, кроме суперадминов/verified-domain/invite."""
    from app.services.plan_service import apply_plan_fields, get_plans_config

    status = "approved" if (user_is_superadmin(user) or auto_approved) else "pending"
    org = Organization(
        name=name.strip() or f"Организация {user.name or user.id}",
        slug=await _unique_slug(session, name or f"org-{user.id}"),
        status=status,
        owner_user_id=user.id,
        plan="trial",
    )
    plans = await get_plans_config(session)
    apply_plan_fields(org, "trial", plans["trial"])
    duration = int(plans["trial"].get("duration_days", 0) or 0)
    org.trial_ends_at = datetime.now(UTC) + timedelta(days=duration) if duration > 0 else None
    session.add(org)
    await session.flush()
    session.add(Membership(org_id=org.id, user_id=user.id, role="owner"))
    await session.flush()
    if status == "pending":
        await enqueue_org_pending_notifications(session, org, user, source=source)
    return org


async def create_demo_session(
    session: AsyncSession,
    *,
    ip_address: str | None = None,
    user_agent: str | None = None,
) -> tuple[User, Organization, str]:
    """Создать изолированную демо-организацию, отдельного пользователя и сессию."""
    slug = await _unique_slug(session, new_token("demo-")[:16])
    user = User(email=None, password_hash=None, name="Демо-пользователь")
    session.add(user)
    await session.flush()
    org = Organization(
        name="Демо-организация",
        slug=slug,
        status="demo",
        owner_user_id=user.id,
        is_demo=True,
        incident_retention_days=1,
        llm_enabled=False,
        llm_daily_token_limit=0,
    )
    session.add(org)
    await session.flush()
    session.add(Membership(org_id=org.id, user_id=user.id, role="owner"))
    await session.flush()
    user.active_org_id = org.id
    await provision_demo(session, org)
    token = await create_session(session, user.id, ip_address=ip_address, user_agent=user_agent)
    return user, org, token


async def register_email(
    session: AsyncSession,
    *,
    email: str,
    password: str,
    name: str,
    org_name: str,
    ip_address: str | None = None,
    user_agent: str | None = None,
    invite_code: str | None = None,
) -> tuple[User, Organization, str] | None:
    from app.services.invitation_service import (
        InvitationError,
        find_invitation,
        is_verified_email_domain,
        mark_invitation_accepted,
    )

    email = email.strip().lower()
    # Only accept a single plain mailbox, never display names, lists or controls.
    if not re.fullmatch(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+", email):
        return None
    validate_password_strength(password, email=email)
    existing = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if existing is not None:
        return None
    invitation = None
    if invite_code and invite_code.strip():
        invitation = await find_invitation(session, invite_code, lock=True)
        if invitation is None:
            raise InvitationError("Приглашение недействительно или истекло")
        if invitation.kind == "member":
            if invitation.email and invitation.email != email:
                raise InvitationError("Приглашение выдано на другой email")
        elif invitation.kind != "org_approval":
            raise InvitationError("Неподдерживаемый тип приглашения")
    user = User(
        email=email, password_hash=hash_password(password), name=name.strip() or email[:200]
    )
    session.add(user)
    await session.flush()
    org: Organization
    if invitation is not None and invitation.kind == "member" and invitation.org_id is not None:
        invited_org = await session.get(Organization, invitation.org_id)
        if invited_org is None or invited_org.deleted_at is not None:
            raise InvitationError("Организация приглашения не найдена")
        org = invited_org
        membership = (
            await session.execute(
                select(Membership).where(Membership.org_id == org.id, Membership.user_id == user.id)
            )
        ).scalar_one_or_none()
        if membership is None:
            session.add(Membership(org_id=org.id, user_id=user.id, role=invitation.role))
        else:
            membership.role = invitation.role
        await mark_invitation_accepted(session, invitation, user_id=user.id)
    else:
        auto_approved = invitation is not None and invitation.kind == "org_approval"
        if not auto_approved:
            auto_approved = await is_verified_email_domain(session, email)
        org = await create_organization(session, user, org_name, auto_approved=auto_approved)
        if invitation is not None:
            await mark_invitation_accepted(session, invitation, user_id=user.id)
    user.active_org_id = org.id
    token = await create_session(session, user.id, ip_address=ip_address, user_agent=user_agent)
    return user, org, token


async def authenticate_email(session: AsyncSession, email: str, password: str) -> User | None:
    normalized = email.strip().lower()
    user = (
        await session.execute(select(User).where(User.email == normalized))
    ).scalar_one_or_none()
    if user is None or not user.password_hash or not verify_password(password, user.password_hash):
        return None
    user.is_superadmin = user_is_superadmin(user)
    return user


async def login_email(session: AsyncSession, email: str, password: str) -> tuple[User, str] | None:
    user = await authenticate_email(session, email, password)
    if user is None:
        return None
    token = await create_session(session, user.id)
    return user, token


async def issue_token(
    session: AsyncSession,
    *,
    kind: str,
    user_id: int | None = None,
    org_id: int | None = None,
    payload: dict[str, Any] | None = None,
    ttl_seconds: int = 600,
    prefix: str = "",
    short: bool = False,
) -> str:
    if short:
        raw = new_token(prefix).upper()[:8]
        while (
            await session.execute(select(AuthToken).where(AuthToken.token_hash == hash_token(raw)))
        ).scalar_one_or_none() is not None:
            raw = new_token(prefix).upper()[:8]
    else:
        raw = new_token(prefix)
    session.add(
        AuthToken(
            token_hash=hash_token(raw),
            kind=kind,
            user_id=user_id,
            org_id=org_id,
            payload=payload or {},
            expires_at=datetime.now(UTC) + timedelta(seconds=ttl_seconds),
        )
    )
    await session.flush()
    return raw


async def consume_token(session: AsyncSession, raw: str, kind: str) -> AuthToken | None:
    stmt = (
        select(AuthToken)
        .where(
            AuthToken.token_hash == hash_token(raw.strip()),
            AuthToken.kind == kind,
        )
        .with_for_update()
    )
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None or row.used_at is not None or row.expires_at <= datetime.now(UTC):
        return None
    row.used_at = datetime.now(UTC)
    await session.flush()
    return row


async def ensure_telegram_user(
    session: AsyncSession,
    *,
    telegram_id: int,
    username: str | None,
    name: str | None,
    org_name: str | None = None,
) -> tuple[User, Organization | None, Membership | None]:
    """Найти/создать пользователя Telegram. Организация автоматически не создаётся."""
    _ = org_name
    user = (
        await session.execute(select(User).where(User.telegram_id == telegram_id))
    ).scalar_one_or_none()
    normalized_username = username.lstrip("@") if username else None
    if user is None:
        user = User(
            telegram_id=telegram_id,
            telegram_username=normalized_username,
            name=name or normalized_username or f"Telegram {telegram_id}",
        )
        session.add(user)
        await session.flush()
    else:
        if normalized_username:
            user.telegram_username = normalized_username
        if name:
            user.name = name
    user.is_superadmin = is_superadmin_telegram(telegram_id)
    org, _role = await user_primary_org(session, user)
    membership: Membership | None = None
    if org is not None:
        membership = (
            await session.execute(
                select(Membership).where(Membership.user_id == user.id, Membership.org_id == org.id)
            )
        ).scalar_one_or_none()
        if user.active_org_id is None:
            user.active_org_id = org.id
    return user, org, membership


async def user_organizations(session: AsyncSession, user: User) -> dict[str, Any]:
    from app.services.panel_access import PanelAccess

    rows = (
        await session.execute(
            select(Membership, Organization)
            .join(Organization, Organization.id == Membership.org_id)
            .where(Membership.user_id == user.id, Organization.deleted_at.is_(None))
            .order_by(Membership.id.asc())
        )
    ).all()
    primary = next((org for _, org in rows if org.id == user.active_org_id), None)
    if primary is None and rows:
        primary = rows[0][1]
    return {
        "active_org_id": primary.id if primary else None,
        "org": organization_public_payload(primary) if primary else None,
        "organizations": [
            {
                "id": org.id,
                "name": org.name,
                "slug": org.slug,
                "status": org.status,
                **PanelAccess(user, org, membership.role).capabilities(),
                "is_demo": bool(org.is_demo),
                "plan": org.plan,
                "shadow_mode": bool(org.shadow_mode),
                "is_active": org is primary,
            }
            for membership, org in rows
        ],
    }


async def user_primary_org(session: AsyncSession, user: User) -> tuple[Organization | None, str]:
    if user.active_org_id is not None:
        active = (
            await session.execute(
                select(Membership).where(
                    Membership.user_id == user.id,
                    Membership.org_id == user.active_org_id,
                )
            )
        ).scalar_one_or_none()
        if active is not None:
            org = await session.get(Organization, active.org_id)
            if org is not None and org.deleted_at is None:
                return org, active.role
    rows = list(
        (
            await session.execute(
                select(Membership)
                .join(Organization, Organization.id == Membership.org_id)
                .where(Membership.user_id == user.id, Organization.deleted_at.is_(None))
                .order_by(Membership.id.asc())
            )
        )
        .scalars()
        .all()
    )
    for membership in rows:
        org = await session.get(Organization, membership.org_id)
        if org is not None:
            return org, membership.role
    return None, "viewer"


def _owner_label(user: User | None) -> str:
    if user is None:
        return "неизвестно"
    parts: list[str] = []
    if user.name:
        parts.append(user.name.strip())
    if user.telegram_username:
        parts.append(f"@{user.telegram_username}")
    if user.telegram_id is not None:
        parts.append(f"telegram_user_id: {user.telegram_id}")
    if user.email:
        parts.append(user.email)
    if not parts:
        parts.append(f"пользователь #{user.id}")
    return ", ".join(part for part in parts if part)


def _source_label(source: str) -> str:
    return {"web": "веб-панель", "bot": "Telegram-бот"}.get(source, source)


async def enqueue_org_pending_notifications(
    session: AsyncSession,
    org: Organization,
    actor: User | None,
    *,
    source: str = "web",
) -> list[TelegramNotification]:
    """Поставить в очередь уведомления всем текущим суперадминам из allowlist."""
    admin_ids = sorted(get_settings().superadmin_ids)
    if not admin_ids:
        return []
    owner = actor
    if owner is None and org.owner_user_id is not None:
        owner = await session.get(User, org.owner_user_id)
    text = "\n".join(
        [
            f"Новая заявка на организацию «{org.name}»",
            f"Инициатор: {_owner_label(owner)}",
            f"Источник: {_source_label(source)}",
            f"ID заявки: #{org.id}",
        ]
    )
    buttons = [
        [
            {
                "text": "Одобрить",
                "callback_data": f"orgdecision:{org.id}:approve",
            },
            {
                "text": "Отклонить",
                "callback_data": f"orgdecision:{org.id}:reject",
            },
        ]
    ]
    admin_users = (
        (await session.execute(select(User).where(User.telegram_id.in_(admin_ids)))).scalars().all()
    )
    users_by_telegram = {
        int(item.telegram_id): item.id for item in admin_users if item.telegram_id is not None
    }
    rows: list[TelegramNotification] = []
    for telegram_id in admin_ids:
        row = TelegramNotification(
            telegram_id=telegram_id,
            user_id=users_by_telegram.get(telegram_id),
            org_id=org.id,
            kind="org_pending",
            text=text,
            buttons=buttons,
            status="pending",
        )
        session.add(row)
        rows.append(row)
    await session.flush()
    return rows


async def enqueue_org_decision_notification(
    session: AsyncSession,
    org: Organization,
    decision: str,
    *,
    source: str = "web",
) -> TelegramNotification | None:
    _ = source
    owner = await session.get(User, org.owner_user_id) if org.owner_user_id else None
    if owner is None or owner.telegram_id is None:
        return None
    if decision == "approve":
        kind = "org_approved"
        text = f"Организация «{org.name}» одобрена. Теперь можно привязать чат через /link и войти в панель через /panel."
    else:
        kind = "org_rejected"
        text = (
            f"Заявка на организацию «{org.name}» отклонена.\n"
            "Вы можете создать новую заявку в панели или через бота."
        )
    row = TelegramNotification(
        telegram_id=int(owner.telegram_id),
        user_id=owner.id,
        org_id=org.id,
        kind=kind,
        text=text,
        buttons=[],
        status="pending",
    )
    session.add(row)
    await session.flush()
    return row


async def decide_organization(
    session: AsyncSession,
    *,
    org_id: int,
    decision: str,
    actor_user: User | None = None,
    actor_type: str = "user",
    source: str = "web",
) -> dict[str, Any]:
    """Общее атомарное решение только для pending-заявок (web и бот)."""
    if decision not in {"approve", "reject"}:
        raise HTTPException(status_code=400, detail="decision: approve или reject")
    org = (
        await session.execute(
            select(Organization).where(Organization.id == org_id).with_for_update()
        )
    ).scalar_one_or_none()
    if org is None:
        raise HTTPException(status_code=404, detail="Организация не найдена")
    if org.status != "pending":
        raise HTTPException(status_code=409, detail="Заявка уже рассмотрена")
    new_status = "approved" if decision == "approve" else "rejected"
    org.status = new_status
    await session.flush()
    await enqueue_org_decision_notification(session, org, decision, source=source)
    from app.services.stats import audit

    await audit(
        session,
        org_id=org.id,
        actor_user_id=actor_user.id if actor_user is not None else None,
        actor_type=actor_type,
        action="superadmin.org_decision",
        details={"decision": decision, "status": new_status, "source": source},
    )
    await session.flush()
    return {
        "ok": True,
        "id": org.id,
        "org_id": org.id,
        "status": new_status,
        "decision": decision,
        "org": organization_public_payload(org),
        "message": "Организация одобрена" if decision == "approve" else "Организация отклонена",
    }


async def list_pending_notifications(
    session: AsyncSession, limit: int = 50
) -> list[TelegramNotification]:
    """Вернуть только доставляемые уведомления; устаревшие админские отменить."""
    rows = list(
        (
            await session.execute(
                select(TelegramNotification)
                .where(TelegramNotification.status == "pending")
                .order_by(TelegramNotification.id.asc())
                .limit(max(limit * 3, 200))
            )
        )
        .scalars()
        .all()
    )
    allowed_admins = get_settings().superadmin_ids
    deliverable: list[TelegramNotification] = []
    for row in rows:
        if row.kind == "org_pending":
            if int(row.telegram_id) not in allowed_admins:
                row.status = "cancelled"
                row.error = "telegram_id removed from superadmin allowlist"
                continue
            org = await session.get(Organization, row.org_id) if row.org_id is not None else None
            if org is None or org.status != "pending":
                row.status = "cancelled"
                row.error = "organization is no longer pending"
                continue
        deliverable.append(row)
        if len(deliverable) >= limit:
            break
    if deliverable or len(rows) > len(deliverable):
        await session.flush()
    return deliverable


def notification_to_dict(row: TelegramNotification) -> dict[str, Any]:
    return {
        "id": row.id,
        "kind": row.kind,
        "telegram_id": int(row.telegram_id),
        "user_id": row.user_id,
        "org_id": row.org_id,
        "text": row.text,
        "buttons": row.buttons or [],
        "attempts": int(row.attempts or 0),
        "created_at": row.created_at.isoformat(),
    }


async def complete_notification(
    session: AsyncSession,
    notification_id: int,
    *,
    ok: bool,
    error: str = "",
) -> dict[str, Any] | None:
    row = (
        await session.execute(
            select(TelegramNotification)
            .where(TelegramNotification.id == notification_id)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    if row.status == "pending" or (row.status == "failed" and ok):
        if ok:
            row.status = "sent"
            row.sent_at = datetime.now(UTC)
            row.error = ""
        else:
            row.attempts = int(row.attempts or 0) + 1
            row.error = (error or "telegram delivery failed")[:500]
            row.status = "failed" if row.attempts >= NOTIFICATION_MAX_ATTEMPTS else "pending"
        await session.flush()
    return {
        "ok": True,
        "id": row.id,
        "status": row.status,
        "attempts": int(row.attempts or 0),
    }


def verify_telegram_login(data: dict[str, Any], bot_token: str) -> bool:
    if not bot_token:
        return False
    received_hash = str(data.get("hash", ""))
    if not received_hash:
        return False
    pairs = sorted(
        f"{key}={value}" for key, value in data.items() if key != "hash" and value is not None
    )
    check_string = "\n".join(pairs)
    secret_key = hashlib.sha256(bot_token.encode("utf-8")).digest()
    computed = hmac.new(secret_key, check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(computed, received_hash):
        return False
    auth_date = int(data.get("auth_date", 0))
    return auth_date > 0 and (datetime.now(UTC).timestamp() - auth_date) < 86400


def panel_magic_link(base_url: str, raw_token: str) -> str:
    return f"{base_url.rstrip('/')}/login?token={raw_token}"


def _unused_json() -> None:
    _ = json
