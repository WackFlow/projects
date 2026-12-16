"""Зависимости FastAPI: сессии БД, API-ключи, внутренний токен, пользователь панели."""

from __future__ import annotations

import hmac
from datetime import UTC, datetime

from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.security import hash_token
from app.core.session_security import (
    MUTATING_METHODS,
    extract_session_token,
    validate_cookie_mutation,
    validate_request_origin,
)
from app.db import get_db, set_tenant_context
from app.models.entities import ApiKey, Organization
from app.services.auth_service import get_user_by_session, is_superadmin_telegram
from app.services.panel_access import PanelAccess as AuthContext
from app.services.panel_access import panel_organizations, selected


async def require_internal(
    x_internal_token: str | None = Header(default=None, alias="X-Internal-Token"),
) -> None:
    expected = get_settings().internal_service_token
    if not x_internal_token or not hmac.compare_digest(x_internal_token, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Неверный внутренний токен"
        )


def _api_key_has_scope(scopes: list[str] | None, required: str) -> bool:
    values = {"check", "ingest"} if scopes is None else {str(item) for item in scopes}
    return "*" in values or required in values


async def _lookup_api_key(session: AsyncSession, raw_key: str) -> ApiKey | None:
    now = datetime.now(UTC)
    stmt = select(ApiKey).where(
        ApiKey.key_hash == hash_token(raw_key),
        ApiKey.revoked_at.is_(None),
    )
    row = (await session.execute(stmt)).scalar_one_or_none()
    if row is not None:
        if row.expires_at is not None and row.expires_at <= now:
            return None
        require_approved(await session.get(Organization, row.org_id))
    return row


async def _enforce_api_key_request(request: Request, row: ApiKey) -> None:
    from app.cache.base import get_cache

    now = datetime.now(UTC)
    limit = int(row.per_minute_limit or 0)
    if limit <= 0:
        limit = int(get_settings().rate_limit_api_key_per_minute)
    if limit > 0:
        bucket = now.strftime("%Y%m%d%H%M")
        cache = get_cache()
        count = await cache.incr(f"ratelimit:apikey:{row.id}:{bucket}", 120)
        if count > limit:
            raise HTTPException(
                status_code=429,
                detail="Слишком много запросов по API-ключу",
                headers={"Retry-After": "60"},
            )
    row.last_used_at = now


def require_approved(org: Organization | None) -> None:
    if org is None or org.is_demo or org.status != "approved" or org.deleted_at is not None:
        raise HTTPException(status_code=403, detail="Нужна одобренная организация")


async def optional_api_key(
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    session: AsyncSession = Depends(get_db),
) -> int | None:
    """Проверить X-API-Key для /api/v1/check (scope check или *)."""
    if not x_api_key:
        return None
    row = await _lookup_api_key(session, x_api_key)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Неверный или отозванный API-ключ"
        )
    if not _api_key_has_scope(row.scopes, "check"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Недостаточно прав API-ключа"
        )
    await _enforce_api_key_request(request, row)
    await session.flush()
    await set_tenant_context(session, row.org_id)
    return row.org_id


async def require_api_key(
    request: Request,
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    session: AsyncSession = Depends(get_db),
) -> int:
    """Проверить X-API-Key для /api/v1/ingest (scope ingest или *)."""
    if not x_api_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Нужен заголовок X-API-Key"
        )
    row = await _lookup_api_key(session, x_api_key)
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Неверный или отозванный API-ключ"
        )
    if not _api_key_has_scope(row.scopes, "ingest"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Недостаточно прав API-ключа"
        )
    await _enforce_api_key_request(request, row)
    await session.flush()
    await set_tenant_context(session, row.org_id)
    return row.org_id


def onboarding_complete(ctx: AuthContext) -> bool:
    if ctx.org and ctx.org.is_demo and ctx.org.owner_user_id == ctx.user.id and not ctx.user.email:
        return True
    return (ctx.user.telegram_id or 0) > 0 and (
        ctx.user.email is None or ctx.user.email_verified_at is not None
    )


async def get_onboarding_context(
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> AuthContext:
    token, source = extract_session_token(request)
    if not token or source is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Нужна авторизация")
    if source == "cookie":
        validate_cookie_mutation(request)
    elif request.method.upper() in MUTATING_METHODS:
        validate_request_origin(request, required=False)
    user = await get_user_by_session(session, token)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Сессия недействительна"
        )
    ctx = selected(user, await panel_organizations(session, user))
    await set_tenant_context(session, ctx.org.id if ctx.org else None)
    return ctx


async def get_auth_context(ctx: AuthContext = Depends(get_onboarding_context)) -> AuthContext:
    if not onboarding_complete(ctx):
        raise HTTPException(status_code=403, detail="Подтвердите email и привяжите Telegram")
    return ctx


async def optional_auth_context(
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> AuthContext | None:
    token, source = extract_session_token(request)
    if not token or source is None:
        return None
    if source == "cookie":
        validate_cookie_mutation(request)
    elif request.method.upper() in MUTATING_METHODS:
        validate_request_origin(request, required=False)
    user = await get_user_by_session(session, token)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Сессия недействительна"
        )
    ctx = selected(user, await panel_organizations(session, user))
    await set_tenant_context(session, ctx.org.id if ctx.org else None)
    return ctx


async def require_chat_access(ctx: AuthContext = Depends(get_auth_context)) -> AuthContext:
    if ctx.org is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Нет организации")
    if not ctx.org.is_demo:
        require_approved(ctx.org)
    return ctx


async def require_org(ctx: AuthContext = Depends(require_chat_access)) -> AuthContext:
    if ctx.scoped:
        raise HTTPException(403, "Доступ ограничен назначенными чатами")
    return ctx


async def require_full_org(ctx: AuthContext = Depends(require_org)) -> AuthContext:
    require_approved(ctx.org)
    if not ctx.full_access:
        raise HTTPException(403, "Требуется владелец или ранг 5")
    return ctx


async def require_policy(
    chat_id: int, ctx: AuthContext = Depends(require_chat_access)
) -> AuthContext:
    if ctx.scoped and ctx.chat_rank(chat_id) < 3:
        raise HTTPException(403, "Требуется ранг 3 или выше в этом чате")
    return ctx


async def require_policy_editor(ctx: AuthContext = Depends(require_policy)) -> AuthContext:
    return await require_editor(ctx)


async def require_editor(ctx: AuthContext = Depends(require_org)) -> AuthContext:
    if ctx.role == "viewer" and not is_superadmin_telegram(ctx.user.telegram_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Недостаточно прав")
    return ctx


async def require_superadmin(ctx: AuthContext = Depends(get_auth_context)) -> AuthContext:
    if not is_superadmin_telegram(ctx.user.telegram_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Только для суперадмина")
    return ctx


async def rate_limit(request: Request, limit: int, *, identity: str | None = None) -> None:
    from app.cache.base import get_cache

    cache = get_cache()
    client = identity or (request.client.host if request.client else "unknown")
    key = f"ratelimit:{client}:{datetime.now(UTC).strftime('%Y%m%d%H%M')}"
    count = await cache.incr(key, 120)
    if count > limit:
        raise HTTPException(status_code=429, detail="Слишком много запросов, попробуйте позже")
