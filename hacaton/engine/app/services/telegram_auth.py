"""Telegram-авторизация без Login Widget: deep-link и 6-значные коды."""

from __future__ import annotations

import re
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.security import hash_token, new_token
from app.models.entities import AuthSession, AuthToken, Membership, Organization, User
from app.services.auth_service import (
    create_session,
    ensure_telegram_user,
    is_platform_bot,
    is_superadmin_telegram,
    profile_payload,
    user_primary_org,
)
from app.services.auth_service import organization_public_payload as org_public_payload

TG_AUTH_TTL_SECONDS = 300
TG_CODE_TTL_SECONDS = 300


def _now() -> datetime:
    return datetime.now(UTC)


def _expired(expires_at: datetime) -> bool:
    moment = expires_at if expires_at.tzinfo is not None else expires_at.replace(tzinfo=UTC)
    return moment <= _now()


def _normalize_username(username: str | None) -> str | None:
    if username is None:
        return None
    value = username.strip().lstrip("@")
    return value or None


async def _is_placeholder_telegram_user(session: AsyncSession, user: User) -> bool:
    if user.email is not None or user.password_hash is not None or user.totp_enabled:
        return False
    has_session = (
        await session.execute(select(AuthSession.id).where(AuthSession.user_id == user.id).limit(1))
    ).scalar_one_or_none()
    if has_session is not None:
        return False
    other_token = (
        await session.execute(
            select(AuthToken.id)
            .where(AuthToken.user_id == user.id, AuthToken.kind.not_in(("tg_code", "magic_login")))
            .limit(1)
        )
    ).scalar_one_or_none()
    return other_token is None


async def _link_telegram(
    session: AsyncSession, target_id: int, telegram_id: int, username: str | None
) -> User:
    target = await session.get(User, target_id, with_for_update=True, populate_existing=True)
    if target is None:
        raise HTTPException(status_code=401, detail="Сессия недействительна")
    if (
        telegram_id <= 0
        or is_platform_bot(telegram_id)
        or (not target.email and target.telegram_id is None)
    ):
        raise HTTPException(403, "Невозможно привязать Telegram")
    if target.email and target.email_verified_at is None:
        raise HTTPException(403, "Сначала подтвердите email")
    if target.telegram_id not in (None, telegram_id):
        raise HTTPException(status_code=409, detail="К аккаунту уже привязан другой Telegram")
    other = await session.scalar(
        select(User).where(User.telegram_id == telegram_id, User.id != target.id).with_for_update()
    )
    if other is not None:
        if not await _is_placeholder_telegram_user(session, other):
            raise HTTPException(status_code=409, detail="Telegram уже привязан к другому аккаунту")
        # /start issues a magic link even if no browser session was ever opened.
        await session.execute(
            update(AuthToken)
            .where(AuthToken.user_id == other.id, AuthToken.used_at.is_(None))
            .values(used_at=_now())
        )
        memberships = (
            await session.scalars(
                select(Membership).where(Membership.user_id == other.id).with_for_update()
            )
        ).all()
        for membership in memberships:
            existing = await session.scalar(
                select(Membership).where(
                    Membership.user_id == target.id, Membership.org_id == membership.org_id
                )
            )
            if existing is None:
                membership.user_id = target.id
            else:
                if membership.role == "owner":
                    existing.role = "owner"
                await session.delete(membership)
        await session.execute(
            update(Organization)
            .where(Organization.owner_user_id == other.id)
            .values(owner_user_id=target.id)
        )
        if target.active_org_id is None:
            target.active_org_id = other.active_org_id
        other.active_org_id = None
        other.is_superadmin = False
        other.telegram_id = None
        other.telegram_username = None
        await session.flush()
    target.telegram_id = telegram_id
    if username is not None:
        target.telegram_username = username
    target.is_superadmin = is_superadmin_telegram(telegram_id)
    return target


def _normalize_auth_token(raw: str) -> str:
    token = (raw or "").strip()
    if token.startswith("auth_"):
        token = token[len("auth_") :]
    return token


async def start_tg_deeplink(
    session: AsyncSession,
    *,
    purpose: Literal["login", "link"],
    target_user_id: int | None = None,
) -> tuple[str, str, int]:
    if purpose not in {"login", "link"}:
        raise ValueError("purpose: login или link")
    if purpose == "link" and target_user_id is None:
        raise ValueError("Для привязки нужен target_user_id")
    raw = new_token("")
    session.add(
        AuthToken(
            token_hash=hash_token(raw),
            kind="tg_auth",
            user_id=target_user_id if purpose == "link" else None,
            payload={
                "purpose": purpose,
                "target_user_id": target_user_id if purpose == "link" else None,
                "confirmed": False,
            },
            expires_at=_now() + timedelta(seconds=TG_AUTH_TTL_SECONDS),
        )
    )
    await session.flush()
    username = get_settings().telegram_config_bot_username.lstrip("@")
    deep_link = f"https://t.me/{username}?start=auth_{raw}"
    return raw, deep_link, TG_AUTH_TTL_SECONDS


async def confirm_tg_deeplink(
    session: AsyncSession,
    *,
    auth_token: str,
    telegram_id: int,
    username: str | None,
    name: str | None,
) -> dict[str, Any]:
    if telegram_id <= 0:
        raise HTTPException(400, "Некорректный Telegram ID")
    token = _normalize_auth_token(auth_token)
    stmt = (
        select(AuthToken)
        .where(
            AuthToken.token_hash == hash_token(token),
            AuthToken.kind == "tg_auth",
        )
        .with_for_update()
    )
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=400, detail="Ссылка недействительна или истекла")
    if row.used_at is not None or _expired(row.expires_at):
        raise HTTPException(status_code=410, detail="Ссылка недействительна или истекла")
    payload = dict(row.payload or {})
    if payload.get("confirmed") is True:
        raise HTTPException(status_code=409, detail="Уже подтверждено")

    normalized_username = _normalize_username(username)
    purpose = str(payload.get("purpose") or "login")
    if purpose == "link":
        target_user_id = payload.get("target_user_id")
        if target_user_id is None:
            raise HTTPException(status_code=400, detail="Не указан аккаунт для привязки")
        target = await _link_telegram(
            session, int(target_user_id), telegram_id, normalized_username
        )
        row.user_id = target.id
        payload["confirmed"] = True
        payload["telegram_id"] = telegram_id
        payload["username"] = normalized_username
        payload["name"] = name
        row.payload = payload
        await session.flush()
        return {"ok": True, "purpose": "link", "user": profile_payload(target)}

    user, org, _membership = await ensure_telegram_user(
        session,
        telegram_id=telegram_id,
        username=normalized_username,
        name=name,
    )
    row.user_id = user.id
    payload["confirmed"] = True
    payload["telegram_id"] = telegram_id
    payload["username"] = normalized_username
    payload["name"] = name
    row.payload = payload
    await session.flush()
    return {
        "ok": True,
        "purpose": "login",
        "user": profile_payload(user),
        "org": org_public_payload(org) if org is not None else None,
    }


async def tg_deeplink_status(session: AsyncSession, raw_token: str) -> dict[str, Any] | None:
    token = _normalize_auth_token(raw_token)
    stmt = (
        select(AuthToken)
        .where(
            AuthToken.token_hash == hash_token(token),
            AuthToken.kind == "tg_auth",
        )
        .with_for_update()
    )
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        return None
    if row.used_at is not None:
        return {"status": "consumed"}
    if _expired(row.expires_at):
        return {"status": "expired"}
    payload = dict(row.payload or {})
    if payload.get("confirmed") is not True:
        return {"status": "pending"}
    purpose = str(payload.get("purpose") or "login")
    if purpose == "link":
        user = await session.get(User, row.user_id) if row.user_id is not None else None
        if user is None:
            return {"status": "expired"}
        row.used_at = _now()
        await session.flush()
        return {
            "status": "confirmed",
            "linked": True,
            "user": profile_payload(user),
        }
    user = await session.get(User, row.user_id) if row.user_id is not None else None
    if user is None:
        return {"status": "expired"}
    session_token = await create_session(session, user.id)
    row.used_at = _now()
    await session.flush()
    org, _role = await user_primary_org(session, user)
    return {
        "status": "confirmed",
        "token": session_token,
        "user": profile_payload(user),
        "org": org_public_payload(org) if org is not None else None,
    }


async def issue_tg_code(
    session: AsyncSession,
    *,
    telegram_id: int,
    username: str | None = None,
    name: str | None = None,
) -> tuple[str, int]:
    normalized_username = _normalize_username(username)
    if telegram_id <= 0:
        raise HTTPException(400, "Некорректный Telegram ID")
    user, _org, _membership = await ensure_telegram_user(
        session,
        telegram_id=telegram_id,
        username=normalized_username,
        name=name,
    )
    now = _now()
    active_stmt = (
        select(AuthToken)
        .where(
            AuthToken.kind == "tg_code",
            AuthToken.used_at.is_(None),
            AuthToken.expires_at > now,
        )
        .with_for_update()
    )
    active_rows = list((await session.execute(active_stmt)).scalars().all())
    for row in active_rows:
        row_payload = row.payload or {}
        if row_payload.get("telegram_id") == telegram_id:
            row.used_at = now

    code = ""
    for _ in range(200):
        candidate = str(secrets.randbelow(900000) + 100000)
        existing = (
            await session.execute(
                select(AuthToken).where(AuthToken.token_hash == hash_token(candidate))
            )
        ).scalar_one_or_none()
        if existing is None:
            code = candidate
            break
    if not code:
        raise HTTPException(status_code=500, detail="Не удалось сгенерировать код")

    session.add(
        AuthToken(
            token_hash=hash_token(code),
            kind="tg_code",
            user_id=user.id,
            payload={
                "telegram_id": telegram_id,
                "username": normalized_username,
                "name": name,
            },
            expires_at=now + timedelta(seconds=TG_CODE_TTL_SECONDS),
        )
    )
    await session.flush()
    return code, TG_CODE_TTL_SECONDS


async def verify_tg_code(
    session: AsyncSession,
    *,
    code: str,
    link_user_id: int | None = None,
) -> dict[str, Any]:
    normalized = str(code or "").strip()
    if not re.fullmatch(r"[0-9]{6}", normalized):
        raise HTTPException(status_code=400, detail="Код должен состоять из 6 цифр")
    stmt = (
        select(AuthToken)
        .where(
            AuthToken.token_hash == hash_token(normalized),
            AuthToken.kind == "tg_code",
        )
        .with_for_update()
    )
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None or row.used_at is not None or _expired(row.expires_at):
        raise HTTPException(status_code=401, detail="Код недействителен или истёк")
    payload = dict(row.payload or {})
    telegram_id = payload.get("telegram_id")
    if telegram_id is None:
        raise HTTPException(status_code=401, detail="Код недействителен или истёк")
    telegram_id = int(telegram_id)
    username = _normalize_username(payload.get("username"))
    name = payload.get("name")

    if link_user_id is not None:
        target = await _link_telegram(session, link_user_id, telegram_id, username)
        row.user_id = target.id
        row.used_at = _now()
        await session.flush()
        return {"mode": "link", "user": profile_payload(target)}

    user, org, _membership = await ensure_telegram_user(
        session,
        telegram_id=telegram_id,
        username=username,
        name=name,
    )
    row.user_id = user.id
    row.used_at = _now()
    session_token = await create_session(session, user.id)
    await session.flush()
    return {
        "mode": "login",
        "token": session_token,
        "user": profile_payload(user),
        "org": org_public_payload(org) if org is not None else None,
    }
