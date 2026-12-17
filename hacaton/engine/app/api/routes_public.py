"""Публичные и служебные эндпоинты: health, check, ingest, internal events/commands."""

from __future__ import annotations

import hmac
import json
import time
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    optional_api_key,
    rate_limit,
    require_api_key,
    require_approved,
    require_internal,
)
from app.cache.base import Cache, get_cache
from app.config import get_settings
from app.core.events import (
    CheckRequest,
    CheckResponse,
    CommandRequest,
    CommandResult,
    Event,
    EventResponse,
)
from app.core.security import decrypt_secret, hash_token
from app.db import get_db
from app.models.entities import ActionExecution, Organization
from app.pipeline.base import as_dict
from app.services.analysis_service import AnalysisOutcome, analyze_text, check_request
from app.services.audience_service import enqueue_action
from app.services.capabilities_service import capabilities_payload
from app.services.chat_binding import migrate_group, telegram_group, unlink_group
from app.services.commands import handle_command
from app.services.event_service import (
    ChatOwnershipError,
    DemoIngestError,
    ensure_settings,
    get_or_create_chat,
    handle_event,
    load_chat,
)
from app.services.ingress import lock_binding
from app.services.max_service import get_max_service, max_update_to_event
from app.services.media_policy import AdapterEvent, media_plan
from app.services.metrics_service import render_prometheus
from app.services.metrics_service import snapshot as metrics_snapshot
from app.services.readiness_service import check_readiness
from app.services.settings import get_brand_name, is_approval_required
from app.services.vk_adapter import verify_vk_secret, vk_payload_to_event

router = APIRouter()


def _outcome_to_response(outcome: AnalysisOutcome) -> CheckResponse:
    return CheckResponse(
        verdict=outcome.action,
        action=outcome.action,
        score=outcome.score,
        category=outcome.category,
        categories=outcome.categories,
        explanation=outcome.explanation,
        findings=[as_dict(f) for f in outcome.findings],
        trace=outcome.trace,
        layers=outcome.layers,
        llm_used=outcome.llm_used,
        tokens_saved=outcome.tokens_saved,
        latency_ms=outcome.latency_ms,
        requires_manual_review=outcome.requires_manual_review,
        llm_called=outcome.llm_called,
        llm_cached=outcome.llm_cached,
        llm_skipped=outcome.llm_skipped,
        llm_failed=outcome.llm_failed,
        llm_failure_reason=outcome.llm_failure_reason,
        prompt_tokens=outcome.prompt_tokens,
        completion_tokens=outcome.completion_tokens,
        cost_micros=outcome.cost_micros,
        reason_code=outcome.reason_code,
        llm_tier=outcome.llm_tier,
        llm_provider=outcome.llm_provider,
        llm_model=outcome.llm_model,
        llm_prompt_version=outcome.llm_prompt_version,
        llm_deflected=outcome.llm_deflected,
    )


async def run_policy_check(
    session: AsyncSession,
    req: CheckRequest,
    *,
    org_id: int | None = None,
    review_threshold: int | None = None,
    block_threshold: int | None = None,
    soft_preset: bool = False,
    custom_rules_text: str | None = None,
    rules_text: str | None = None,
    stop_words: list[str] | None = None,
    enabled_categories: set[str] | None = None,
    link_policy: dict[str, Any] | None = None,
    chat_id: int | None = None,
    policy_version: int | None = None,
    context: list[str] | None = None,
    cache: Cache | None = None,
) -> CheckResponse:
    if enabled_categories is None:
        return await check_request(
            session,
            req,
            org_id=org_id,
            review_threshold=review_threshold,
            block_threshold=block_threshold,
            soft_preset=soft_preset,
            custom_rules_text=custom_rules_text,
            rules_text=rules_text,
            stop_words=stop_words,
            link_policy=link_policy,
            chat_id=chat_id,
            policy_version=policy_version,
            context=context,
            cache=cache,
        )
    deadline_at = (
        time.perf_counter() + max(0.001, req.deadline_ms / 1000.0)
        if req.deadline_ms is not None
        else None
    )
    outcome = await analyze_text(
        session,
        text=req.text,
        urls=tuple(req.urls),
        review_threshold=review_threshold if review_threshold is not None else req.review_threshold,
        block_threshold=block_threshold if block_threshold is not None else req.block_threshold,
        soft_preset=soft_preset,
        custom_rules_text=custom_rules_text if custom_rules_text is not None else req.rules_text,
        rules_text=rules_text or "",
        stop_words=stop_words if stop_words is not None else req.stop_words,
        enabled_categories=enabled_categories,
        link_policy=link_policy,
        org_id=org_id,
        use_llm=req.use_llm,
        cache=cache,
        chat_id=chat_id,
        policy_version=policy_version,
        context=context,
        dedup_id=req.dedup_id,
        deadline_at=deadline_at,
    )
    return _outcome_to_response(outcome)


class HealthResponse(BaseModel):
    status: str = "ok"
    brand: str
    version: str = "1.0.0"
    database: str = "ok"


@router.get("/live")
async def live() -> dict[str, Any]:
    return {"status": "ok"}


@router.get("/ready")
async def ready(session: AsyncSession = Depends(get_db)) -> Response:
    payload = await check_readiness(session)
    return JSONResponse(
        content=payload,
        status_code=200 if payload["ready"] else 503,
    )


def _metrics_authorized(request: Request) -> bool:
    token = get_settings().metrics_token
    if not token:
        return True
    provided = request.headers.get("X-Metrics-Token") or ""
    authorization = request.headers.get("Authorization", "")
    if authorization.lower().startswith("bearer "):
        provided = authorization[7:].strip()
    return hmac.compare_digest(provided, token)


@router.get("/metrics")
async def metrics(
    request: Request,
    session: AsyncSession = Depends(get_db),
) -> Response:
    if not _metrics_authorized(request):
        raise HTTPException(status_code=401, detail="Неверный METRICS_TOKEN")
    data = await metrics_snapshot(session)
    return Response(
        content=render_prometheus(data),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )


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
    cache = get_cache()
    response: CheckResponse
    if org_id is not None:
        raw_key = request.headers.get("X-API-Key")
        identity = f"key:{hash_token(raw_key)}" if raw_key else None
        _ = identity
    else:
        await rate_limit(request, settings.rate_limit_anonymous_per_minute)
        from app.core.auth_policy import client_metadata

        client_ip = client_metadata(request)[0] or "unknown"
        day = datetime.now(UTC).strftime("%Y-%m-%d")
        per_ip = int(settings.anonymous_check_per_ip_daily_limit or 0)
        global_limit = int(settings.anonymous_check_global_daily_limit or 0)
        if per_ip > 0:
            ip_count = await cache.incr(f"anon:check:ip:{client_ip}:{day}", 90000)
            if ip_count > per_ip:
                raise HTTPException(
                    status_code=429,
                    detail="Дневной лимит анонимных проверок с этого IP исчерпан",
                    headers={"Retry-After": "3600"},
                )
        if global_limit > 0:
            global_count = await cache.incr(f"anon:check:global:{day}", 90000)
            if global_count > global_limit:
                raise HTTPException(
                    status_code=429,
                    detail="Общий дневной лимит анонимных проверок исчерпан",
                    headers={"Retry-After": "3600"},
                )
        # Анонимные проверки — строго детерминированные, без вызовов LLM.
        payload = payload.model_copy(update={"use_llm": False})
    if org_id is not None:
        # Переопределения берём только из чата, принадлежащего организации ключа.
        chat_override = None
        if payload.chat_id:
            chat = await load_chat(session, payload.platform, payload.chat_id)
            if chat is not None and chat.org_id == org_id:
                chat_override = chat
        if chat_override is not None:
            st = chat_override.settings or ensure_settings(chat_override)
            response = await run_policy_check(
                session,
                payload,
                org_id=org_id,
                review_threshold=st.review_threshold,
                block_threshold=st.block_threshold,
                soft_preset=(st.advanced or {}).get("moderation_preset") == "soft",
                custom_rules_text=st.custom_rules_text,
                rules_text=st.rules_text or "",
                stop_words=list(st.stop_words or []) + list(payload.stop_words or []),
                enabled_categories=set(st.enabled_categories or []) or None,
                link_policy=dict(st.link_policy or {}),
                chat_id=chat_override.id,
                policy_version=chat_override.policy_version,
                cache=cache,
            )
        else:
            response = await run_policy_check(session, payload, org_id=org_id, cache=cache)
        await session.commit()
        return response
    return await run_policy_check(session, payload, cache=cache)


@router.post("/api/v1/ingest", response_model=EventResponse)
async def api_ingest(
    event: Event,
    org_id: int = Depends(require_api_key),
    session: AsyncSession = Depends(get_db),
) -> EventResponse:
    try:
        response = await handle_event(session, event, org_id_for_ingest=org_id)
    except DemoIngestError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=403,
            detail=str(exc) or "Приём событий для демо-организации запрещён",
        ) from exc
    except ChatOwnershipError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail=str(exc) or "Чат принадлежит другой организации",
        ) from exc
    await session.commit()
    return response


@router.post("/internal/media-plan", dependencies=[Depends(require_internal)])
async def internal_media_plan(
    event: Event, session: AsyncSession = Depends(get_db)
) -> dict[str, str | None]:
    if (
        event.platform != "telegram"
        or event.type not in {"message", "edit"}
        or not event.user
        or not event.message
    ):
        return {"plan": None}
    chat = await load_chat(session, event.platform, event.chat.external_id)
    if not chat:
        return {"plan": None}
    org = await session.get(Organization, chat.org_id)
    if not org or org.deleted_at or org.is_demo or org.status != "approved":
        return {"plan": None}
    if event.message.text == "/" and not event.message.attachments:
        enabled = (chat.settings.advanced or {}).get("delete_types", []) if chat.settings else []
        return {
            "plan": "command"
            if chat.status == "active" and chat.mode != "off" and "command" in enabled
            else None
        }
    scoped = get_cache().scope(org_id=org.id, chat_id=chat.id)
    plan = await media_plan(session, chat, org, event.user, event.message, scoped)
    return {"plan": None if plan == "blocked" else plan}


@router.post(
    "/internal/events", response_model=EventResponse, dependencies=[Depends(require_internal)]
)
async def internal_events(
    event: AdapterEvent,
    session: AsyncSession = Depends(get_db),
) -> EventResponse:
    existing_chat = await load_chat(session, event.platform, event.chat.external_id)
    if existing_chat is not None:
        existing_org = await session.get(Organization, existing_chat.org_id)
        require_approved(existing_org)
    try:
        response = await handle_event(session, event)
    except DemoIngestError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=403,
            detail=str(exc) or "Приём событий для демо-организации запрещён",
        ) from exc
    except ChatOwnershipError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail=str(exc) or "Чат принадлежит другой организации",
        ) from exc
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
    org = await session.get(Organization, org_id) if org_id else None
    if org is None:
        raise HTTPException(status_code=404, detail="Организация не найдена")
    require_approved(org)
    try:
        response = await handle_event(session, event, org_id_for_ingest=org.id)
    except DemoIngestError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=403,
            detail=str(exc) or "Приём событий для демо-организации запрещён",
        ) from exc
    except ChatOwnershipError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=409,
            detail=str(exc) or "Чат принадлежит другой организации",
        ) from exc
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
    org = await session.get(Organization, payload.org_id)
    if org is None:
        raise HTTPException(status_code=404, detail="Организация не найдена")
    require_approved(org)
    await lock_binding(session, payload.platform, payload.external_chat_id)
    existing_chat = await load_chat(session, payload.platform, payload.external_chat_id)
    if existing_chat is None and telegram_group(payload.platform, payload.external_chat_id):
        raise HTTPException(409, "Сначала подключите группу командой /link")
    if existing_chat is not None and existing_chat.org_id != org.id:
        raise HTTPException(status_code=409, detail="Чат уже подключён к другой организации")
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


class MigrateChatRequest(BaseModel):
    external_chat_id: str = Field(pattern=r"^-[1-9][0-9]{0,18}$")
    migrate_to_chat_id: str = Field(pattern=r"^-[1-9][0-9]{0,18}$")


@router.post("/internal/migrate-chat", dependencies=[Depends(require_internal)])
async def internal_migrate_chat(
    payload: MigrateChatRequest, session: AsyncSession = Depends(get_db)
) -> dict[str, bool]:
    migrated = await migrate_group(session, payload.external_chat_id, payload.migrate_to_chat_id)
    await session.commit()
    return {"migrated": migrated}


class UnlinkChatRequest(BaseModel):
    external_chat_id: str = Field(pattern=r"^-[1-9][0-9]{0,18}$")
    actor_telegram_id: int = Field(gt=0)


@router.post("/internal/unlink-chat", dependencies=[Depends(require_internal)])
async def internal_unlink_chat(
    payload: UnlinkChatRequest, session: AsyncSession = Depends(get_db)
) -> dict[str, bool]:
    # Only the trusted moderator adapter can attest to live Telegram creator status.
    await unlink_group(
        session, payload.external_chat_id, actor_telegram_id=payload.actor_telegram_id
    )
    await session.commit()
    return {"ok": True}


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
    stmt = (
        select(AuthToken)
        .where(AuthToken.token_hash == hash_token(code), AuthToken.kind == "chat_link")
        .with_for_update()
    )
    token = (await session.execute(stmt)).scalar_one_or_none()
    if token is None or token.used_at is not None or token.expires_at <= datetime.now(UTC):
        raise HTTPException(status_code=400, detail="Код приглашения недействителен или истёк")
    org_id = token.org_id
    if org_id is None:
        raise HTTPException(status_code=400, detail="Код не привязан к организации")
    org = await session.get(Organization, org_id)
    if org is None:
        raise HTTPException(status_code=400, detail="Организация не найдена")
    require_approved(org)
    if not telegram_group(payload.platform, payload.external_chat_id) or not (
        payload.actor_telegram_id and payload.actor_telegram_id > 0
    ):
        raise HTTPException(400, "Нужна группа Telegram и её администратор")
    await lock_binding(session, payload.platform, payload.external_chat_id)
    existing = await load_chat(session, payload.platform, payload.external_chat_id)
    if existing is not None and existing.org_id != org_id:
        # Report the attempt to the issuing org without identifying the other tenant.
        token.payload = {**(token.payload or {}), "conflict": True}
        await session.commit()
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


@router.post("/api/v1/vk/callback")
async def vk_callback(
    request: Request,
    secret: str | None = Query(default=None),
    session: AsyncSession = Depends(get_db),
) -> PlainTextResponse:
    raw_body = await request.body()
    if len(raw_body) > 256_000:
        raise HTTPException(status_code=413, detail="Слишком большой запрос")
    try:
        payload = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Некорректный JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Ожидается объект события")
    group_id = payload.get("group_id")
    if group_id is None:
        raise HTTPException(status_code=400, detail="Не указан group_id")
    org = (
        await session.execute(select(Organization).where(Organization.vk_group_id == str(group_id)))
    ).scalar_one_or_none()
    if org is None:
        raise HTTPException(status_code=403, detail="VK-сообщество не подключено")
    if org.status != "approved" or org.is_demo:
        raise HTTPException(status_code=403, detail="VK-сообщество недоступно")
    stored_secret = decrypt_secret(org.vk_callback_secret_enc or "")
    if not stored_secret:
        raise HTTPException(status_code=403, detail="Callback-секрет не настроен")
    body_secret = payload.get("secret") if isinstance(payload.get("secret"), str) else None
    header_secret = request.headers.get("X-VK-Secret") or request.headers.get("X-Callback-Secret")
    signature = request.headers.get("X-VK-Signature") or request.headers.get("X-Signature")
    if not verify_vk_secret(
        secret=stored_secret,
        body_secret=body_secret,
        header_secret=header_secret,
        signature=signature,
        raw_body=raw_body,
    ):
        raise HTTPException(status_code=403, detail="Неверный секрет или подпись")
    event_type = str(payload.get("type") or "")
    if event_type == "confirmation":
        code = decrypt_secret(org.vk_confirmation_code_enc or "")
        if not code:
            raise HTTPException(status_code=409, detail="Код подтверждения не настроен")
        return PlainTextResponse(code)
    event = vk_payload_to_event(payload, default_group_id=str(group_id))
    if event is None:
        return PlainTextResponse("ok")
    try:
        response = await handle_event(session, event, org_id_for_ingest=org.id)
    except DemoIngestError as exc:
        await session.rollback()
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ChatOwnershipError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    chat = await load_chat(session, event.platform, event.chat.external_id)
    if chat is not None and response.actions and not response.dry_run:
        verdict = {
            "source": "vk_callback",
            "verdict": response.verdict,
            "action": response.action,
            "score": response.score,
            "category": response.category,
            "categories": list(response.categories or []),
            "layer": response.layer,
            "explanation": response.explanation,
            "incident_id": response.incident_id,
            "requires_manual_review": bool(response.requires_manual_review),
        }
        event_message_id = event.message.id if event.message else None
        for index, action in enumerate(response.actions):
            action_payload = action.model_dump()
            row = await enqueue_action(
                session,
                org_id=chat.org_id,
                chat=chat,
                action_type=action.type,
                action_payload=action_payload,
                chat_external_id=chat.external_id,
                verdict=verdict,
                attempt_extra={
                    "index": index,
                    "attempted": False,
                    "source": "vk_callback",
                },
            )
            row.incident_id = response.incident_id
            if event_message_id is not None:
                row.message_id = str(event_message_id)
    await session.commit()
    return PlainTextResponse("ok")


@router.get("/api/v1/capabilities")
async def public_capabilities() -> dict[str, Any]:
    return capabilities_payload()


@router.post("/api/v1/max/webhook")
async def max_webhook(
    request: Request,
    org_id: int | None = Query(default=None),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    max_service = get_max_service()
    if not max_service.enabled or not max_service.webhook_secret_configured:
        raise HTTPException(status_code=503, detail="Вебхук Max не настроен")
    raw_body = bytearray()
    async for chunk in request.stream():
        if len(raw_body) + len(chunk) > 256_000:
            raise HTTPException(status_code=413, detail="Слишком большой запрос")
        raw_body.extend(chunk)
    if not max_service.verify_webhook_secret(
        request.headers.get("X-Max-Bot-Api-Secret") or request.headers.get("X-Max-Secret"),
        raw_body=bytes(raw_body),
        signature=request.headers.get("X-Max-Signature"),
    ):
        raise HTTPException(status_code=403, detail="Неверный секрет Max webhook")
    try:
        payload = json.loads(raw_body)
    except (ValueError, RecursionError) as exc:
        raise HTTPException(status_code=400, detail="Некорректный JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Ожидается объект события")
    target_org_id = org_id
    if target_org_id is None:
        raw_org = payload.get("org_id")
        if isinstance(raw_org, int) and not isinstance(raw_org, bool):
            target_org_id = raw_org
    if target_org_id is None or not 0 < target_org_id <= 2_147_483_647:
        raise HTTPException(status_code=400, detail="Укажите org_id для Max webhook")
    org = await session.get(Organization, target_org_id)
    if org is None or org.status != "approved" or org.is_demo or org.deleted_at is not None:
        raise HTTPException(status_code=403, detail="Организация Max недоступна")
    if org.max_bot_token_enc:
        max_service = max_service.for_organization(decrypt_secret(org.max_bot_token_enc))
    if not max_service.configured:
        raise HTTPException(status_code=503, detail="Проверьте настройки Max организации")
    try:
        event_data = max_update_to_event(payload)
        if event_data is None:
            return {"ok": True, "ignored": True}
        event = Event.model_validate(event_data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Некорректное событие Max") from exc
    try:
        response = await handle_event(session, event, org_id_for_ingest=org.id)
    except DemoIngestError as exc:
        await session.rollback()
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ChatOwnershipError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    results: list[dict[str, Any]] = []
    if response.actions and not response.dry_run:
        chat = await load_chat(session, "max", event.chat.external_id)
        if chat is None or chat.org_id != org.id:
            await session.rollback()
            raise HTTPException(status_code=409, detail="Чат Max недоступен")
        for action in response.actions:
            result = await max_service.execute_action(action, chat.external_id)
            results.append({"type": action.type, **result})
            now = datetime.now(UTC)
            session.add(
                ActionExecution(
                    org_id=org.id,
                    chat_id=chat.id,
                    platform="max",
                    external_chat_id=chat.external_id,
                    incident_id=response.incident_id,
                    message_id=action.message_id,
                    action_type=action.type,
                    verdict={"verdict": response.verdict, "action": response.action},
                    attempt={"payload": action.model_dump(mode="json")},
                    result=result,
                    ok=result.get("ok") is True,
                    status="completed",
                    attempts=1,
                    max_attempts=1,
                    next_attempt_at=now,
                    completed_at=now,
                    last_attempt_at=now,
                    diagnostics={"recorded_inline": True},
                )
            )
    await session.commit()
    return {
        "ok": True,
        "verdict": response.verdict,
        "action": response.action,
        "incident_id": response.incident_id,
        "dry_run": response.dry_run,
        "action_results": results,
        "sent_replies": sum(r["type"] == "reply" and r["ok"] for r in results),
        "max_profile": max_service.profile.name,
    }
