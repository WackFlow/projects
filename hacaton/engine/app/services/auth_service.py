"""Аутентификация: email/пароль, одноразовые ссылки, Telegram Login, сессии."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.security import hash_password, hash_token, new_token, verify_password
from app.models.entities import AuthSession, AuthToken, Membership, Organization, User
from app.services.settings import is_approval_required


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


def profile_payload(user: User) -> dict[str, Any]:
    return {
        "id": user.id,
        "email": user.email,
        "name": user.name,
        "telegram_id": user.telegram_id,
        "telegram_username": user.telegram_username,
        "telegram_verified": user.telegram_id is not None,
        "is_superadmin": bool(user.is_superadmin),
    }


async def create_session(session: AsyncSession, user_id: int, days: int = 30) -> str:
    token = new_token("sess_")
    session.add(
        AuthSession(
            token_hash=hash_token(token),
            user_id=user_id,
            expires_at=datetime.now(UTC) + timedelta(days=days),
        )
    )
    await session.flush()
    return token


async def get_user_by_session(session: AsyncSession, token: str) -> User | None:
    stmt = select(AuthSession).where(AuthSession.token_hash == hash_token(token))
    auth = (await session.execute(stmt)).scalar_one_or_none()
    if auth is None or auth.expires_at <= datetime.now(UTC):
        return None
    return await session.get(User, auth.user_id)


async def create_organization(session: AsyncSession, user: User, name: str) -> Organization:
    approval = await is_approval_required(session)
    org = Organization(
        name=name.strip() or f"Организация {user.name or user.id}",
        slug=await _unique_slug(session, name or f"org-{user.id}"),
        status="pending" if approval else "approved",
        owner_user_id=user.id,
    )
    session.add(org)
    await session.flush()
    session.add(Membership(org_id=org.id, user_id=user.id, role="owner"))
    await session.flush()
    return org


async def create_demo_session(
    session: AsyncSession,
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
    token = await create_session(session, user.id)
    return user, org, token


async def register_email(
    session: AsyncSession,
    *,
    email: str,
    password: str,
    name: str,
    org_name: str,
) -> tuple[User, Organization, str] | None:
    email = email.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(password) < 8:
        return None
    existing = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if existing is not None:
        return None
    user = User(email=email, password_hash=hash_password(password), name=name.strip() or email)
    session.add(user)
    await session.flush()
    org = await create_organization(session, user, org_name)
    user.active_org_id = org.id
    token = await create_session(session, user.id)
    return user, org, token


async def login_email(session: AsyncSession, email: str, password: str) -> tuple[User, str] | None:
    email = email.strip().lower()
    user = (await session.execute(select(User).where(User.email == email))).scalar_one_or_none()
    if user is None or not user.password_hash or not verify_password(password, user.password_hash):
        return None
    if user.telegram_id is not None and is_superadmin_telegram(user.telegram_id):
        user.is_superadmin = True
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
) -> tuple[User, Organization, Membership]:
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
    if is_superadmin_telegram(telegram_id):
        user.is_superadmin = True
    membership = (
        (await session.execute(select(Membership).where(Membership.user_id == user.id)))
        .scalars()
        .first()
    )
    if membership is None:
        org = await create_organization(
            session, user, org_name or f"Организация {name or username or telegram_id}"
        )
        user.active_org_id = org.id
        membership = (
            await session.execute(
                select(Membership).where(Membership.user_id == user.id, Membership.org_id == org.id)
            )
        ).scalar_one()
    else:
        org = await session.get(Organization, membership.org_id)
        assert org is not None
        if user.active_org_id is None:
            user.active_org_id = org.id
    return user, org, membership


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
            if org is not None:
                return org, active.role
    stmt = select(Membership).where(Membership.user_id == user.id).order_by(Membership.id.asc())
    membership = (await session.execute(stmt)).scalars().first()
    if membership is None:
        return None, "viewer"
    return await session.get(Organization, membership.org_id), membership.role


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
    _ = get_settings
