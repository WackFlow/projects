"""Внутренние эндпоинты ботов Конфигуратора и Поддержки."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import require_approved, require_internal
from app.api.routes_protection import router as protection_router
from app.cache.base import get_cache
from app.config import get_settings
from app.db import get_db
from app.models.entities import (
    ActionExecution,
    Chat,
    ChatDailyStat,
    Incident,
    IncidentAppeal,
    Membership,
    Organization,
    Ticket,
    User,
)
from app.services.action_outbox import (
    OutboxConflictError,
    OutboxNotFoundError,
    claim_actions,
    complete_action_result,
    confirm_incident_strike,
    queue_item,
)
from app.services.audience_service import run_maintenance
from app.services.auth_service import (
    complete_notification,
    create_organization,
    decide_organization,
    ensure_telegram_user,
    is_platform_bot,
    is_superadmin_telegram,
    issue_token,
    list_pending_notifications,
    notification_to_dict,
    panel_magic_link,
    user_is_superadmin,
    user_organizations,
    user_primary_org,
)
from app.services.event_service import ensure_settings, load_chat
from app.services.policy_service import bump_policy_version
from app.services.settings import get_brand_name, is_approval_required
from app.services.stats import audit, today_str
from app.services.support_service import (
    USER_TICKET_STATUSES,
    list_user_tickets,
    normalize_ticket_status,
    redact_support_text,
    ticket_to_dict,
)
from app.services.telegram_auth import (
    confirm_tg_deeplink,
    issue_tg_code,
    org_public_payload,
)

router = APIRouter(prefix="/internal", dependencies=[Depends(require_internal)])
router.include_router(protection_router)


class TgUserRequest(BaseModel):
    telegram_id: int
    username: str | None = None
    name: str | None = None


class ChatSettingsUpdate(BaseModel):
    telegram_id: int
    platform: str = "telegram"
    external_chat_id: str
    mode: str | None = None
    review_threshold: int | None = Field(default=None, ge=0, le=100)
    block_threshold: int | None = Field(default=None, ge=0, le=100)
    custom_rules_text: str | None = None
    stop_words: list[str] | None = None
    response_language: str | None = None


async def _find_tg_user(session: AsyncSession, telegram_id: int) -> User:
    if telegram_id <= 0 or is_platform_bot(telegram_id):
        raise HTTPException(403, "Недопустимый аккаунт Telegram")
    user = (
        await session.execute(select(User).where(User.telegram_id == telegram_id))
    ).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="Пользователь не зарегистрирован")
    return user


@router.post("/config/start")
async def config_start(
    payload: TgUserRequest, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    user, _org, _membership = await ensure_telegram_user(
        session,
        telegram_id=payload.telegram_id,
        username=payload.username,
        name=payload.name,
    )
    org, role = await user_primary_org(session, user)
    token = await issue_token(
        session,
        kind="magic_login",
        user_id=user.id,
        org_id=org.id if org is not None else None,
        ttl_seconds=300,
    )
    settings = get_settings()
    orgs_payload = await user_organizations(session, user)
    brand = await get_brand_name(session)
    approval_required = await is_approval_required(session)
    await session.commit()
    return {
        "user_id": user.id,
        "org": org_public_payload(org) if org is not None else None,
        "role": role,
        "brand": brand,
        "approval_required": approval_required,
        "is_superadmin": user_is_superadmin(user),
        "organizations": orgs_payload["organizations"],
        "active_org_id": orgs_payload["active_org_id"],
        "panel_link": panel_magic_link(settings.public_link_base, token),
        "panel_url": settings.public_link_base,
        "expires_in": 300,
    }


@router.post("/config/me")
async def config_me(
    payload: TgUserRequest, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    user = (
        await session.execute(select(User).where(User.telegram_id == payload.telegram_id))
    ).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="Пользователь не зарегистрирован")
    org, role = await user_primary_org(session, user)
    chats_count = 0
    if org is not None:
        chats_count = int(
            (
                await session.execute(
                    select(func.count()).select_from(Chat).where(Chat.org_id == org.id)
                )
            ).scalar_one()
        )
    return {
        "user_id": user.id,
        "org": org_public_payload(org) if org is not None else None,
        "role": role,
        "chats_count": chats_count,
        "brand": await get_brand_name(session),
        "approval_required": await is_approval_required(session),
        "is_superadmin": user_is_superadmin(user),
        "active_org_id": org.id if org is not None else None,
    }


@router.post("/config/magic-link")
async def config_magic_link(
    payload: TgUserRequest, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    user = await _find_tg_user(session, payload.telegram_id)
    org, _ = await user_primary_org(session, user)
    token = await issue_token(
        session,
        kind="magic_login",
        user_id=user.id,
        org_id=org.id if org else None,
        ttl_seconds=300,
    )
    await session.commit()
    return {
        "panel_link": panel_magic_link(get_settings().public_link_base, token),
        "expires_in": 300,
    }


class ConfirmDeeplinkRequest(BaseModel):
    auth_token: str
    telegram_id: int
    username: str | None = None
    name: str | None = None


@router.post("/auth/deeplink/confirm")
async def auth_conf_deeplink(
    payload: ConfirmDeeplinkRequest, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    result = await confirm_tg_deeplink(
        session,
        auth_token=payload.auth_token,
        telegram_id=payload.telegram_id,
        username=payload.username,
        name=payload.name,
    )
    user_id = result["user"]["id"]
    user = await session.get(User, user_id)
    org, _role = await user_primary_org(session, user) if user is not None else (None, "viewer")
    await audit(
        session,
        org_id=org.id if org is not None else None,
        actor_user_id=user_id,
        actor_type="telegram_config_bot",
        action="auth.tg_deeplink_confirm",
        details={"purpose": result["purpose"]},
    )
    await session.commit()
    return result


@router.post("/auth/code/issue")
async def auth_code_issue(
    payload: TgUserRequest, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    code, expires_in = await issue_tg_code(
        session,
        telegram_id=payload.telegram_id,
        username=payload.username,
        name=payload.name,
    )
    await session.commit()
    return {"code": code, "expires_in": expires_in}


class OrgTelegramRequest(BaseModel):
    telegram_id: int


class OrgCreateRequest(BaseModel):
    telegram_id: int
    name: str


class OrgSelectRequest(BaseModel):
    telegram_id: int
    org_id: int


class OrgRenameRequest(OrgSelectRequest):
    name: str


@router.post("/config/organizations")
async def config_organizations(
    payload: OrgTelegramRequest, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    user = await _find_tg_user(session, payload.telegram_id)
    return await user_organizations(session, user)


@router.post("/config/organizations/create")
async def config_organizations_create(
    payload: OrgCreateRequest, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    name = payload.name.strip()
    if not 1 <= len(name) <= 100:
        raise HTTPException(status_code=400, detail="Название организации: 1..100 символов")
    user = await _find_tg_user(session, payload.telegram_id)
    org = await create_organization(session, user, name, source="bot")
    user.active_org_id = org.id
    await session.flush()
    await audit(
        session,
        org_id=org.id,
        actor_user_id=user.id,
        actor_type="telegram_config_bot",
        action="config.org_create",
        details={"org_id": org.id, "status": org.status},
    )
    result = await user_organizations(session, user)
    await session.commit()
    return {**result, "org": org_public_payload(org)}


async def _org_card(session: AsyncSession, user: User, org: Organization) -> dict[str, Any]:
    result = await user_organizations(session, user)
    selected = next((item for item in result["organizations"] if item["id"] == org.id), None)
    if not selected:
        raise HTTPException(status_code=404, detail="Организация не найдена")
    result["org"] = {**org_public_payload(org), "role": selected["role"]}
    if org.status == "approved" and not org.is_demo and selected["full_access"]:
        rows = (
            await session.execute(
                select(Chat.id, Chat.title, Chat.platform, func.count().over().label("total"))
                .where(Chat.org_id == org.id)
                .order_by(Chat.id.desc())
                .limit(5)
            )
        ).all()
        result["chats_count"] = rows[0].total if rows else 0
        result["recent_chats"] = [
            {"id": row.id, "title": row.title, "platform": row.platform} for row in rows
        ]
        result["can_rename"] = True
    return result


@router.post("/config/organizations/select")
async def config_organizations_select(
    payload: OrgSelectRequest, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    user = await _find_tg_user(session, payload.telegram_id)
    org = await session.scalar(
        select(Organization)
        .join(Membership, Membership.org_id == Organization.id)
        .where(
            Membership.user_id == user.id,
            Organization.id == payload.org_id,
            Organization.deleted_at.is_(None),
        )
    )
    if org is None:
        raise HTTPException(status_code=404, detail="Организация не найдена")
    if user.active_org_id != org.id:
        user.active_org_id = org.id
        await audit(
            session,
            org_id=org.id,
            actor_user_id=user.id,
            actor_type="telegram_config_bot",
            action="config.org_select",
            details={"org_id": org.id},
        )
    result = await _org_card(session, user, org)
    await session.commit()
    return result


@router.post("/config/organizations/rename")
async def config_organizations_rename(
    payload: OrgRenameRequest, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    name = payload.name.strip()
    if not 1 <= len(name) <= 100 or not name.isprintable():
        raise HTTPException(400, "Название: от 1 до 100 символов в одну строку")
    user = await _find_tg_user(session, payload.telegram_id)
    org = await session.scalar(
        select(Organization)
        .join(Membership, Membership.org_id == Organization.id)
        .join(User, User.id == Membership.user_id)
        .where(
            User.id == user.id,
            Organization.id == payload.org_id,
            User.active_org_id == Organization.id,
            Membership.role == "owner",
            Organization.owner_user_id == user.id,
        )
        .with_for_update()
    )
    if org is None:
        raise HTTPException(403, "Выберите свою организацию заново: /myorgs")
    require_approved(org)
    if org.name != name:
        org.name = name
        await audit(
            session,
            org_id=org.id,
            actor_user_id=user.id,
            actor_type="telegram_config_bot",
            action="config.org_rename",
            details={"org_id": org.id},
        )
    result = await _org_card(session, user, org)
    await session.commit()
    return result


class OrgDecisionRequest(BaseModel):
    telegram_id: int
    decision: str


@router.post("/config/organizations/{org_id}/decision")
async def config_organization_decision(
    org_id: int,
    payload: OrgDecisionRequest,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if not is_superadmin_telegram(payload.telegram_id):
        raise HTTPException(status_code=403, detail="Только для суперадмина")
    actor = (
        await session.execute(select(User).where(User.telegram_id == payload.telegram_id))
    ).scalar_one_or_none()
    result = await decide_organization(
        session,
        org_id=org_id,
        decision=payload.decision,
        actor_user=actor,
        actor_type="telegram_config_bot",
        source="bot",
    )
    await session.commit()
    return result


class NotificationResultRequest(BaseModel):
    ok: bool
    error: str = ""


@router.get("/notifications/pending")
async def notifications_pending(
    limit: int = Query(default=50, ge=1, le=200),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    rows = await list_pending_notifications(session, limit=limit)
    await session.commit()
    return {"items": [notification_to_dict(row) for row in rows]}


@router.post("/notifications/{notification_id}/result")
async def notification_result(
    notification_id: int,
    payload: NotificationResultRequest,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    result = await complete_notification(
        session,
        notification_id,
        ok=payload.ok,
        error=payload.error,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="Уведомление не найдено")
    await session.commit()
    return result


class ChatLinkCodeRequest(BaseModel):
    telegram_id: int


@router.post("/config/chat-link-code")
async def config_chat_link_code(
    payload: ChatLinkCodeRequest, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    user = await _find_tg_user(session, payload.telegram_id)
    org, _ = await user_primary_org(session, user)
    if org is None:
        raise HTTPException(status_code=404, detail="Нет организации")
    require_approved(org)
    code = await issue_token(
        session, kind="chat_link", org_id=org.id, ttl_seconds=86400, prefix="", short=True
    )
    settings = get_settings()
    bot_username = settings.telegram_moderator_bot_username.lstrip("@")
    deep_link = f"https://t.me/{bot_username}?startgroup=true" if bot_username else None
    await session.commit()
    return {
        "code": code,
        "expires_in": 86400,
        "deep_link": deep_link,
        "command_hint": f"/link {code}",
        "moderator_bot_username": bot_username or None,
    }


@router.post("/config/chats")
async def config_chats(
    payload: TgUserRequest, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    user = await _find_tg_user(session, payload.telegram_id)
    org, _ = await user_primary_org(session, user)
    if org is None:
        raise HTTPException(status_code=404, detail="Нет организации")
    chats = await session.execute(
        select(Chat, ChatDailyStat)
        .outerjoin(
            ChatDailyStat,
            (ChatDailyStat.chat_id == Chat.id)
            & (ChatDailyStat.org_id == org.id)
            & (ChatDailyStat.day == today_str()),
        )
        .options(selectinload(Chat.settings))
        .where(Chat.org_id == org.id)
        .order_by(Chat.id)
    )
    result = []
    for chat, stat in chats:
        st = ensure_settings(chat)
        result.append(
            {
                "id": chat.id,
                "platform": chat.platform,
                "external_id": chat.external_id,
                "title": chat.title,
                "mode": chat.mode,
                "review_threshold": st.review_threshold,
                "block_threshold": st.block_threshold,
                "lockdown": st.lockdown,
                "custom_rules_text": st.custom_rules_text,
                "stop_words": st.stop_words or [],
                "incidents_today": stat.incidents_total if stat else 0,
                "messages_today": stat.messages_total if stat else 0,
            }
        )
    return {"org": {"id": org.id, "name": org.name, "status": org.status}, "chats": result}


@router.post("/config/chat-settings")
async def config_chat_settings(
    payload: ChatSettingsUpdate, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    user = (
        await session.execute(select(User).where(User.telegram_id == payload.telegram_id))
    ).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="Пользователь не зарегистрирован")
    org, _ = await user_primary_org(session, user)
    if org is None:
        raise HTTPException(status_code=404, detail="Нет организации")
    chat = await load_chat(session, payload.platform, payload.external_chat_id)
    if chat is None or chat.org_id != org.id:
        raise HTTPException(status_code=404, detail="Чат не найден")
    st = ensure_settings(chat)
    if payload.mode is not None:
        if payload.mode not in {"off", "review", "auto"}:
            raise HTTPException(status_code=400, detail="Режим: off, review или auto")
        chat.mode = payload.mode
    if payload.review_threshold is not None:
        st.review_threshold = payload.review_threshold
    if payload.block_threshold is not None:
        st.block_threshold = payload.block_threshold
    if st.review_threshold > st.block_threshold:
        raise HTTPException(
            status_code=400, detail="review_threshold не может быть больше block_threshold"
        )
    if payload.custom_rules_text is not None:
        st.custom_rules_text = payload.custom_rules_text[:4000]
    if payload.stop_words is not None:
        st.stop_words = [w.strip().lower() for w in payload.stop_words if w.strip()][:200]
    await bump_policy_version(session, chat, st, created_by_user_id=None)
    await audit(
        session,
        org_id=org.id,
        actor_user_id=user.id,
        actor_type="telegram_config_bot",
        action="chat.settings_update",
        details={"chat_id": chat.id},
    )
    await session.commit()
    return {
        "ok": True,
        "mode": chat.mode,
        "review_threshold": st.review_threshold,
        "block_threshold": st.block_threshold,
        "policy_version": chat.policy_version,
    }


class ConfigIncidentsRequest(BaseModel):
    telegram_id: int
    after_id: int = 0
    limit: int = Field(default=10, ge=1, le=50)


@router.post("/config/incidents")
async def config_incidents(
    payload: ConfigIncidentsRequest, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    user = (
        await session.execute(select(User).where(User.telegram_id == payload.telegram_id))
    ).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=404, detail="Пользователь не зарегистрирован")
    org, _ = await user_primary_org(session, user)
    if org is None:
        raise HTTPException(status_code=404, detail="Нет организации")
    stmt = (
        select(Incident)
        .where(Incident.org_id == org.id, Incident.id > payload.after_id)
        .order_by(Incident.id.asc())
        .limit(payload.limit)
    )
    rows = list((await session.execute(stmt)).scalars().all())
    return {
        "incidents": [
            {
                "id": row.id,
                "chat_id": row.external_chat_id,
                "category": row.category,
                "score": row.score,
                "severity": row.verdict,
                "status": row.status,
                "username": row.username,
                "text": row.text[:200],
                "created_at": row.created_at.isoformat(),
            }
            for row in rows
        ]
    }


class ActionExecutionItem(BaseModel):
    platform: str = "telegram"
    external_chat_id: str
    incident_id: int | None = None
    message_id: str | None = None
    action_type: str = Field(min_length=1, max_length=40)
    verdict: dict[str, Any] = Field(default_factory=dict)
    attempt: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] = Field(default_factory=dict)


class ActionResultsBatch(BaseModel):
    items: list[ActionExecutionItem] = Field(default_factory=list, max_length=50)


@router.post("/action-results")
async def record_action_results(
    payload: ActionResultsBatch, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    if not payload.items:
        return {"ok": True, "recorded": 0, "ids": []}
    ids: list[int] = []
    for item in payload.items:
        chat = await load_chat(session, item.platform, item.external_chat_id)
        if chat is None:
            await session.rollback()
            raise HTTPException(
                status_code=404,
                detail=f"Чат {item.platform}:{item.external_chat_id} не найден",
            )
        if item.incident_id is not None:
            incident = await session.get(Incident, item.incident_id)
            if incident is None or incident.chat_id != chat.id:
                await session.rollback()
                raise HTTPException(status_code=404, detail="Инцидент не найден")
        now = datetime.now(UTC)
        row = ActionExecution(
            org_id=chat.org_id,
            chat_id=chat.id,
            incident_id=item.incident_id,
            platform=item.platform,
            external_chat_id=item.external_chat_id,
            message_id=item.message_id,
            action_type=item.action_type,
            verdict=item.verdict,
            attempt=item.attempt,
            result=item.result,
            ok=item.result.get("ok") is True,
            status="completed",
            attempts=1,
            max_attempts=1,
            next_attempt_at=now,
            completed_at=now,
            last_attempt_at=now,
            diagnostics={"recorded_inline": True},
        )
        if row.ok:
            await confirm_incident_strike(session, row)
        session.add(row)
        await session.flush()
        ids.append(row.id)
    await session.commit()
    return {"ok": True, "recorded": len(ids), "ids": ids}


class ActionQueueResult(BaseModel):
    ok: bool
    detail: str = ""
    error_type: str = ""
    error_code: int | None = None
    idempotency_key: str | None = None
    retry_after_seconds: float | None = None
    http_status: int | None = None
    claim_generation: int | None = None


@router.get("/action-queue")
async def action_queue(
    platform: str = Query(default="telegram"),
    limit: int = Query(default=50, ge=1, le=200),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    claimed = await claim_actions(session, platform=platform, limit=limit)
    await session.commit()
    return {"items": [queue_item(execution) for execution in claimed]}


@router.post("/action-queue/{execution_id}/result")
async def action_queue_result(
    execution_id: int,
    payload: ActionQueueResult,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    try:
        execution = await complete_action_result(
            session,
            execution_id,
            ok=payload.ok,
            detail=payload.detail,
            error_type=payload.error_type,
            error_code=payload.error_code,
            idempotency_key=payload.idempotency_key,
            retry_after_seconds=payload.retry_after_seconds,
            http_status=payload.http_status,
            claim_generation=payload.claim_generation,
        )
    except OutboxNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OutboxConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await session.commit()
    return {"ok": True, "id": execution.id}


@router.post("/maintenance/run")
async def maintenance_run(session: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    counts = await run_maintenance(session, get_cache())
    await session.commit()
    return counts


@router.get("/adapters/{platform}")
async def adapter_configs(platform: str, session: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    from app.core.security import decrypt_secret

    orgs = list((await session.execute(select(Organization))).scalars().all())
    items: list[dict[str, Any]] = []
    for org in orgs:
        if org.is_demo or org.status != "approved":
            continue
        if platform == "vk":
            group = (org.vk_group_id or "").strip()
            if org.deleted_at is not None or not (
                len(group) <= 10
                and group.isascii()
                and group.isdecimal()
                and 0 < int(group) <= 2_147_483_647
            ):
                continue
            token = decrypt_secret(org.vk_group_token_enc or "")
            if token:
                items.append({"org_id": org.id, "group_id": str(int(group)), "token": token})
        elif platform == "max":
            token = decrypt_secret(org.max_bot_token_enc or "")
            if token:
                items.append({"org_id": org.id, "token": token})
    return {"items": items}


# ---------------- Support ----------------


class SupportTicketRequest(BaseModel):
    telegram_id: int
    username: str | None = None
    text: str = ""
    incident_id: int | None = None


@router.post("/support/ticket")
async def support_ticket(
    payload: SupportTicketRequest, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    user = (
        await session.execute(select(User).where(User.telegram_id == payload.telegram_id))
    ).scalar_one_or_none()
    org: Organization | None = None
    if user is not None:
        org, _ = await user_primary_org(session, user)
    text = redact_support_text(payload.text)
    if not text:
        raise HTTPException(status_code=400, detail="Текст обращения не должен быть пустым")
    incident_id = payload.incident_id
    if incident_id is None:
        import re

        match = re.search(r"#(\d+)", text)
        if match:
            incident_id = int(match.group(1))
    incident = await session.get(Incident, incident_id) if incident_id else None
    if incident is not None and org is not None and incident.org_id != org.id:
        incident = None
    ticket_org_id = org.id if org else (incident.org_id if incident else None)
    ticket = Ticket(
        org_id=ticket_org_id,
        chat_id=incident.chat_id if incident else None,
        incident_id=incident.id if incident else None,
        platform="telegram",
        platform_user_id=str(payload.telegram_id),
        username=(payload.username or "")[:120] or None,
        subject=f"Обращение #{incident.id}" if incident else "Обращение",
        text=text,
        status="open",
    )
    session.add(ticket)
    await session.flush()
    await audit(
        session,
        org_id=org.id if org else None,
        actor_user_id=user.id if user else None,
        actor_type="support_bot",
        action="support.ticket_created",
        details={"ticket_id": ticket.id, "incident_id": incident.id if incident else None},
    )
    await session.commit()
    return {"ticket_id": ticket.id, "status": ticket.status}


class SupportAppealRequest(BaseModel):
    telegram_id: int
    username: str | None = None
    incident_id: int
    text: str = ""


@router.post("/support/appeal")
async def support_appeal(
    payload: SupportAppealRequest, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    incident = await session.scalar(
        select(Incident)
        .join(Organization, Organization.id == Incident.org_id)
        .where(
            Incident.id == payload.incident_id,
            Incident.platform == "telegram",
            Incident.platform_user_id == str(payload.telegram_id),
            Organization.is_demo.is_(False),
            Organization.status == "approved",
            Organization.deleted_at.is_(None),
        )
        .with_for_update(of=Incident)
    )
    if incident is None:
        raise HTTPException(status_code=404, detail="Инцидент не найден")
    user = (
        await session.execute(select(User).where(User.telegram_id == payload.telegram_id))
    ).scalar_one_or_none()
    subject = f"Апелляция на решение #{incident.id}"
    existing = await session.scalar(
        select(Ticket).where(
            Ticket.org_id == incident.org_id,
            Ticket.incident_id == incident.id,
            Ticket.platform == "telegram",
            Ticket.platform_user_id == str(payload.telegram_id),
            Ticket.subject == subject,
        )
    )
    if existing:
        return {"ticket_id": existing.id, "status": existing.status, "incident_id": incident.id}
    ticket = Ticket(
        org_id=incident.org_id,
        chat_id=incident.chat_id,
        incident_id=incident.id,
        platform="telegram",
        platform_user_id=str(payload.telegram_id),
        username=(payload.username or "")[:120] or None,
        subject=subject,
        text=redact_support_text(payload.text) or "Апелляция",
        status="open",
    )
    session.add(ticket)
    session.add(
        IncidentAppeal(
            org_id=incident.org_id,
            incident_id=incident.id,
            reason=ticket.text,
            created_by_user_id=user.id if user else None,
            sla_due_at=datetime.now(UTC) + timedelta(hours=24),
        )
    )
    await session.flush()
    await audit(
        session,
        org_id=incident.org_id,
        actor_user_id=user.id if user else None,
        actor_type="support_bot",
        action="support.appeal_created",
        details={"ticket_id": ticket.id, "incident_id": incident.id},
    )
    await session.commit()
    return {"ticket_id": ticket.id, "status": ticket.status, "incident_id": incident.id}


@router.post("/support/tickets")
async def support_tickets(
    payload: TgUserRequest, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    rows = await list_user_tickets(session, telegram_id=payload.telegram_id, limit=20)
    return {"tickets": [ticket_to_dict(row) for row in rows]}


@router.post("/support/pending")
async def support_pending(
    payload: TgUserRequest, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    stmt = (
        select(Ticket)
        .where(
            Ticket.platform_user_id == str(payload.telegram_id),
            Ticket.status.in_(("resolved", "in_progress", "answered")),
            Ticket.answer.is_not(None),
            Ticket.answer_delivered.is_(False),
        )
        .order_by(Ticket.id.asc())
        .limit(10)
    )
    rows = list((await session.execute(stmt)).scalars().all())
    return {
        "tickets": [{"id": row.id, "subject": row.subject, "answer": row.answer} for row in rows]
    }


@router.post("/support/pending-all")
async def support_pending_all(
    limit: int = Query(default=50, ge=1, le=200),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    stmt = (
        select(Ticket)
        .where(
            Ticket.platform_user_id.is_not(None),
            Ticket.status.in_(("resolved", "in_progress", "answered")),
            Ticket.answer.is_not(None),
            Ticket.answer_delivered.is_(False),
        )
        .order_by(Ticket.id.asc())
        .limit(limit)
    )
    rows = list((await session.execute(stmt)).scalars().all())
    return {
        "items": [
            {
                "telegram_id": int(row.platform_user_id)
                if row.platform_user_id and row.platform_user_id.lstrip("-").isdigit()
                else None,
                "ticket_id": row.id,
                "subject": row.subject,
                "answer": row.answer,
                "status": normalize_ticket_status(row.status) or row.status,
            }
            for row in rows
        ]
    }


class BotPermissionsReport(BaseModel):
    chat_id: int
    permissions: dict[str, Any] = Field(default_factory=dict)


@router.post("/chats/{chat_id}/permissions")
async def report_chat_permissions(
    chat_id: int,
    payload: dict[str, Any],
    _: None = Depends(require_internal),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    chat = await session.get(Chat, chat_id)
    if chat is None:
        raise HTTPException(status_code=404, detail="Чат не найден")
    allowed = {
        "can_delete_messages",
        "can_restrict_members",
        "can_ban_users",
        "can_pin_messages",
        "can_invite_users",
        "can_manage_topics",
        "is_admin",
    }
    data: dict[str, Any] = {key: bool(value) for key, value in payload.items() if key in allowed}
    data["reported_at"] = datetime.now(UTC).isoformat()
    chat.bot_permissions = data
    await session.commit()
    return {"ok": True, "chat_id": chat.id, "bot_permissions": data}


class SupportTicketStatusRequest(BaseModel):
    telegram_id: int
    ticket_id: int
    status: str


@router.post("/support/ticket-status")
async def support_ticket_status(
    payload: SupportTicketStatusRequest, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    ticket = await session.get(Ticket, payload.ticket_id)
    if ticket is None or ticket.platform_user_id != str(payload.telegram_id):
        raise HTTPException(status_code=404, detail="Тикет не найден")
    normalized = normalize_ticket_status(payload.status)
    if normalized is None or normalized not in USER_TICKET_STATUSES:
        raise HTTPException(status_code=400, detail="Пользователь может открыть или закрыть тикет")
    ticket.status = normalized
    await session.flush()
    await session.commit()
    return {"ok": True, "ticket_id": ticket.id, "status": normalized}


class SupportDeliveredRequest(BaseModel):
    telegram_id: int
    ticket_ids: list[int]


@router.post("/support/delivered")
async def support_delivered(
    payload: SupportDeliveredRequest, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    for ticket_id in payload.ticket_ids:
        ticket = await session.get(Ticket, ticket_id)
        if ticket is not None and ticket.platform_user_id == str(payload.telegram_id):
            ticket.answer_delivered = True
    await session.commit()
    return {"ok": True}
