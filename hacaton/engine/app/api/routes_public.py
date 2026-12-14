"""Публичные и служебные эндпоинты: health, check, ingest, internal events/commands."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import optional_api_key, rate_limit, require_api_key, require_internal
from app.cache.base import get_cache
from app.config import get_settings
from app.core.events import (
    CheckRequest,
    CheckResponse,
    CommandRequest,
    CommandResult,
    Event,
    EventResponse,
)
from app.db import get_db
from app.services.analysis_service import check_request
from app.services.commands import handle_command
from app.services.event_service import get_or_create_chat, handle_event, load_chat
from app.services.settings import get_brand_name, is_approval_required

router = APIRouter()


class HealthResponse(BaseModel):
    status: str = "ok"
    brand: str
    version: str = "1.0.0"
    database: str = "ok"


@router.get("/health", response_model=HealthResponse)
async def health(session: AsyncSession = Depends(get_db)) -> HealthResponse:
    database = "ok"
    brand = get_settings().brand_name
    try:
        await session.execute(select(1))
        brand = await get_brand_name(session)
    except Exception:
        database = "error"
    return HealthResponse(
        status="ok" if database == "ok" else "degraded", brand=brand, database=database
    )


@router.get("/api/public/config")
async def public_config(session: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    settings = get_settings()
    return {
        "brand_name": await get_brand_name(session),
        "moderator_bot_username": settings.telegram_moderator_bot_username,
        "config_bot_username": settings.telegram_config_bot_username,
        "support_bot_username": settings.telegram_support_bot_username,
        "approval_required": await is_approval_required(session),
    }


@router.post("/api/v1/check", response_model=CheckResponse)
async def api_check(
    payload: CheckRequest,
    request: Request,
    org_id: int | None = Depends(optional_api_key),
    session: AsyncSession = Depends(get_db),
) -> CheckResponse:
    settings = get_settings()
    limit = (
        settings.rate_limit_api_key_per_minute
        if org_id is not None
        else settings.rate_limit_anonymous_per_minute
    )
    await rate_limit(request, limit)
    cache = get_cache()
    if org_id is not None:
        # Проверяем, есть ли переопределения чата по external id
        if payload.chat_id:
            chat = await load_chat(session, payload.platform, payload.chat_id)
            if chat is not None and chat.org_id == org_id:
                st = chat.settings
                if st is not None:
                    return await check_request(
                        session,
                        payload,
                        org_id=org_id,
                        review_threshold=st.review_threshold,
                        block_threshold=st.block_threshold,
                        custom_rules_text=st.custom_rules_text,
                        stop_words=list(st.stop_words or []) + payload.stop_words,
                        cache=cache,
                    )
        return await check_request(session, payload, org_id=org_id, cache=cache)
    return await check_request(session, payload, cache=cache)


@router.post("/api/v1/ingest", response_model=EventResponse)
async def api_ingest(
    event: Event,
    org_id: int = Depends(require_api_key),
    session: AsyncSession = Depends(get_db),
) -> EventResponse:
    response = await handle_event(session, event, org_id_for_ingest=org_id)
    await session.commit()
    return response


@router.post(
    "/internal/events", response_model=EventResponse, dependencies=[Depends(require_internal)]
)
async def internal_events(
    event: Event,
    session: AsyncSession = Depends(get_db),
) -> EventResponse:
    response = await handle_event(session, event)
    await session.commit()
    return response


@router.post(
    "/internal/events-for-org",
    response_model=EventResponse,
    dependencies=[Depends(require_internal)],
)
async def internal_events_for_org(
    event: Event,
    session: AsyncSession = Depends(get_db),
    org_id: int = Query(default=0, ge=0),
) -> EventResponse:
    response = await handle_event(session, event, org_id_for_ingest=org_id or None)
    await session.commit()
    return response


@router.post(
    "/internal/commands", response_model=CommandResult, dependencies=[Depends(require_internal)]
)
async def internal_commands(
    req: CommandRequest,
    session: AsyncSession = Depends(get_db),
) -> CommandResult:
    result = await handle_command(session, req)
    await session.commit()
    return result


class EnsureChatRequest(BaseModel):
    org_id: int
    platform: str
    external_chat_id: str
    title: str | None = None


@router.post("/internal/chats/ensure", dependencies=[Depends(require_internal)])
async def internal_ensure_chat(
    payload: EnsureChatRequest, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    from app.models.entities import Organization

    org = await session.get(Organization, payload.org_id)
    if org is None:
        raise HTTPException(status_code=404, detail="Организация не найдена")
    chat = await get_or_create_chat(
        session, payload.platform, payload.external_chat_id, payload.title, org.id
    )
    await session.commit()
    return {
        "chat_id": chat.id,
        "org_id": chat.org_id,
        "platform": chat.platform,
        "external_id": chat.external_id,
        "title": chat.title,
    }


class LinkChatRequest(BaseModel):
    code: str
    platform: str = "telegram"
    external_chat_id: str
    title: str | None = None
    actor_telegram_id: int | None = None


@router.post("/internal/link-chat", dependencies=[Depends(require_internal)])
async def internal_link_chat(
    payload: LinkChatRequest,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    from datetime import UTC, datetime

    from app.core.security import hash_token
    from app.models.entities import AuthToken

    code = payload.code.strip().upper()
    stmt = select(AuthToken).where(
        AuthToken.token_hash == hash_token(code), AuthToken.kind == "chat_link"
    )
    token = (await session.execute(stmt)).scalar_one_or_none()
    if token is None or token.used_at is not None or token.expires_at <= datetime.now(UTC):
        raise HTTPException(status_code=400, detail="Код приглашения недействителен или истёк")
    org_id = token.org_id
    if org_id is None:
        raise HTTPException(status_code=400, detail="Код не привязан к организации")
    existing = await load_chat(session, payload.platform, payload.external_chat_id)
    if existing is not None and existing.org_id != org_id:
        raise HTTPException(status_code=409, detail="Чат уже подключён к другой организации")
    if existing is None:
        chat = await get_or_create_chat(
            session, payload.platform, payload.external_chat_id, payload.title, org_id
        )
    else:
        chat = existing
        if payload.title:
            chat.title = payload.title
        chat.status = "active"
    token.used_at = datetime.now(UTC)
    await session.commit()
    return {
        "ok": True,
        "chat_id": chat.id,
        "org_id": chat.org_id,
        "title": chat.title,
        "platform": chat.platform,
        "external_id": chat.external_id,
    }
