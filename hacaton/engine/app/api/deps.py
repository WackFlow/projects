"""Зависимости FastAPI: сессии БД, API-ключи, внутренний токен, пользователь панели."""

from __future__ import annotations

import hmac
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.security import hash_token
from app.db import get_db
from app.models.entities import ApiKey, Organization, User
from app.services.auth_service import get_user_by_session, user_primary_org


async def require_internal(
    x_internal_token: str | None = Header(default=None, alias="X-Internal-Token"),
) -> None:
    expected = get_settings().internal_service_token
    if not x_internal_token or not hmac.compare_digest(x_internal_token, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Неверный внутренний токен"
        )


async def optional_api_key(
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    session: AsyncSession = Depends(get_db),
) -> int | None:
    if not x_api_key:
        return None
    key_hash = hash_token(x_api_key)
    stmt = select(ApiKey).where(ApiKey.key_hash == key_hash, ApiKey.revoked_at.is_(None))
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Неверный API-ключ")
    row.last_used_at = datetime.now(UTC)
    await session.flush()
    return row.org_id


async def require_api_key(org_id: int | None = Depends(optional_api_key)) -> int:
    if org_id is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Нужен заголовок X-API-Key"
        )
    return org_id


@dataclass(slots=True)
class AuthContext:
    user: User
    org: Organization | None
    role: str


async def get_auth_context(
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> AuthContext:
    header = request.headers.get("Authorization", "")
    if not header.lower().startswith("bearer "):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Нужна авторизация")
    token = header[7:].strip()
    user = await get_user_by_session(session, token)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Сессия недействительна"
        )
    org, role = await user_primary_org(session, user)
    return AuthContext(user=user, org=org, role=role)


async def require_editor(ctx: AuthContext = Depends(get_auth_context)) -> AuthContext:
    if ctx.role == "viewer" and not ctx.user.is_superadmin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Недостаточно прав")
    return ctx


async def require_org(ctx: AuthContext = Depends(get_auth_context)) -> AuthContext:
    if ctx.org is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Нет организации")
    return ctx


async def require_superadmin(ctx: AuthContext = Depends(get_auth_context)) -> AuthContext:
    if not ctx.user.is_superadmin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Только для суперадмина")
    return ctx


async def rate_limit(request: Request, limit: int) -> None:
    from app.cache.base import get_cache

    cache = get_cache()
    client = request.client.host if request.client else "unknown"
    key = f"ratelimit:{client}:{datetime.now(UTC).strftime('%Y%m%d%H%M')}"
    count = await cache.incr(key, 120)
    if count > limit:
        raise HTTPException(status_code=429, detail="Слишком много запросов, попробуйте позже")
