"""API веб-панели: авторизация, чаты, инциденты, статистика, ключи, LLM, аудит, суперадминка."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import (
    AuthContext,
    get_auth_context,
    require_editor,
    require_org,
    require_superadmin,
)
from app.config import get_settings
from app.core.security import encrypt_secret, hash_token, new_token
from app.db import get_db
from app.models.entities import (
    ApiKey,
    AuditLog,
    BlacklistEntry,
    Chat,
    ChatDailyStat,
    Incident,
    Membership,
    Organization,
    Strike,
    Ticket,
    User,
    UserActivity,
    Webhook,
)
from app.services.auth_service import (
    consume_token,
    create_session,
    ensure_telegram_user,
    login_email,
    panel_magic_link,
    register_email,
    verify_telegram_login,
)
from app.services.event_service import ensure_settings
from app.services.settings import (
    get_brand_name,
    get_llm_config,
    get_setting,
    set_setting,
)
from app.services.stats import audit

router = APIRouter(prefix="/api/panel")


# ---------------- Auth ----------------


class RegisterRequest(BaseModel):
    email: str
    password: str = Field(min_length=8, max_length=200)
    name: str = ""
    org_name: str = ""


class LoginRequest(BaseModel):
    email: str
    password: str


class MagicRequest(BaseModel):
    token: str


class TelegramLoginRequest(BaseModel):
    data: dict[str, Any]


@router.post("/auth/register")
async def auth_register(
    payload: RegisterRequest, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    result = await register_email(
        session,
        email=payload.email,
        password=payload.password,
        name=payload.name,
        org_name=payload.org_name or f"Организация {payload.name or payload.email}",
    )
    if result is None:
        raise HTTPException(status_code=400, detail="Некорректные данные или email уже занят")
    user, org, token = result
    await audit(session, org_id=org.id, actor_user_id=user.id, action="auth.register")
    await session.commit()
    return {
        "token": token,
        "user": {"id": user.id, "email": user.email, "name": user.name},
        "org": {"id": org.id, "name": org.name, "slug": org.slug, "status": org.status},
    }


@router.post("/auth/login")
async def auth_login(
    payload: LoginRequest, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    result = await login_email(session, payload.email, payload.password)
    if result is None:
        raise HTTPException(status_code=401, detail="Неверный email или пароль")
    user, token = result
    await session.commit()
    return {"token": token, "user": {"id": user.id, "email": user.email, "name": user.name}}


@router.post("/auth/magic")
async def auth_magic(
    payload: MagicRequest, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    row = await consume_token(session, payload.token, "magic_login")
    if row is None or row.user_id is None:
        raise HTTPException(status_code=401, detail="Ссылка недействительна или истекла")
    user = await session.get(User, row.user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="Пользователь не найден")
    token = await create_session(session, user.id)
    await session.commit()
    return {
        "token": token,
        "user": {
            "id": user.id,
            "name": user.name,
            "email": user.email,
            "telegram_id": user.telegram_id,
        },
    }


@router.post("/auth/telegram")
async def auth_telegram(
    payload: TelegramLoginRequest, session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    settings = get_settings()
    if not verify_telegram_login(payload.data, settings.telegram_config_bot_token):
        raise HTTPException(status_code=401, detail="Подпись Telegram Login неверна")
    tg_id = int(payload.data["id"])
    user, org, _ = await ensure_telegram_user(
        session,
        telegram_id=tg_id,
        username=payload.data.get("username"),
        name=" ".join(
            part for part in [payload.data.get("first_name"), payload.data.get("last_name")] if part
        )
        or None,
    )
    token = await create_session(session, user.id)
    await session.commit()
    return {
        "token": token,
        "user": {"id": user.id, "name": user.name, "telegram_id": user.telegram_id},
        "org": {"id": org.id, "name": org.name, "status": org.status},
    }


@router.post("/auth/panel-link")
async def auth_panel_link(
    ctx: AuthContext = Depends(get_auth_context), session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    from app.services.auth_service import issue_token

    token = await issue_token(
        session,
        kind="magic_login",
        user_id=ctx.user.id,
        org_id=ctx.org.id if ctx.org else None,
        ttl_seconds=900,
    )
    await session.commit()
    return {"panel_link": panel_magic_link(get_settings().public_url, token), "expires_in": 900}


@router.get("/me")
async def me(
    ctx: AuthContext = Depends(get_auth_context), session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    chats_count = 0
    if ctx.org is not None:
        chats_count = int(
            (
                await session.execute(
                    select(func.count()).select_from(Chat).where(Chat.org_id == ctx.org.id)
                )
            ).scalar_one()
        )
    return {
        "user": {
            "id": ctx.user.id,
            "email": ctx.user.email,
            "name": ctx.user.name,
            "telegram_id": ctx.user.telegram_id,
            "is_superadmin": ctx.user.is_superadmin,
        },
        "org": (
            {"id": ctx.org.id, "name": ctx.org.name, "slug": ctx.org.slug, "status": ctx.org.status}
            if ctx.org
            else None
        ),
        "role": ctx.role,
        "brand": await get_brand_name(session),
        "chats_count": chats_count,
        "public_url": get_settings().public_url,
    }


async def _owned_chat(session: AsyncSession, ctx: AuthContext, chat_id: int) -> Chat:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    stmt = select(Chat).options(selectinload(Chat.settings)).where(Chat.id == chat_id)
    chat = (await session.execute(stmt)).scalar_one_or_none()
    if chat is None or chat.org_id != ctx.org.id:
        raise HTTPException(status_code=404, detail="Чат не найден")
    ensure_settings(chat)
    return chat


def _chat_dict(chat: Chat) -> dict[str, Any]:
    st = ensure_settings(chat)
    return {
        "id": chat.id,
        "platform": chat.platform,
        "external_id": chat.external_id,
        "title": chat.title,
        "mode": chat.mode,
        "status": chat.status,
        "network_id": chat.network_id,
        "log_chat_id": chat.log_chat_id,
        "created_at": chat.created_at.isoformat(),
        "settings": {
            "review_threshold": st.review_threshold,
            "block_threshold": st.block_threshold,
            "enabled_categories": st.enabled_categories,
            "custom_rules_text": st.custom_rules_text,
            "rules_text": st.rules_text,
            "welcome_text": st.welcome_text,
            "stop_words": st.stop_words,
            "punishment_matrix": st.punishment_matrix,
            "link_policy": st.link_policy,
            "antiraid": st.antiraid,
            "admins": st.admins,
            "whitelist": st.whitelist,
            "lockdown": st.lockdown,
        },
    }


@router.get("/chats")
async def list_chats(
    ctx: AuthContext = Depends(require_org), session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    assert ctx.org is not None
    chats = list(
        (
            await session.execute(
                select(Chat)
                .options(selectinload(Chat.settings))
                .where(Chat.org_id == ctx.org.id)
                .order_by(Chat.id)
            )
        )
        .scalars()
        .all()
    )
    return {"items": [_chat_dict(chat) for chat in chats]}


@router.get("/chats/{chat_id}")
async def get_chat(
    chat_id: int, ctx: AuthContext = Depends(require_org), session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    chat = await _owned_chat(session, ctx, chat_id)
    return _chat_dict(chat)


class ChatPatch(BaseModel):
    title: str | None = None
    mode: str | None = None
    log_chat_id: str | None = None
    network_id: int | None = None
    settings: dict[str, Any] = Field(default_factory=dict)


@router.patch("/chats/{chat_id}")
async def patch_chat(
    chat_id: int,
    payload: ChatPatch,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    chat = await _owned_chat(session, ctx, chat_id)
    st = ensure_settings(chat)
    if payload.title is not None:
        chat.title = payload.title[:300]
    if payload.mode is not None:
        if payload.mode not in {"off", "review", "auto"}:
            raise HTTPException(status_code=400, detail="Режим: off, review или auto")
        chat.mode = payload.mode
    if payload.log_chat_id is not None:
        chat.log_chat_id = payload.log_chat_id or None
    if payload.network_id is not None:
        chat.network_id = payload.network_id or None
    allowed = {
        "review_threshold",
        "block_threshold",
        "enabled_categories",
        "custom_rules_text",
        "rules_text",
        "welcome_text",
        "stop_words",
        "punishment_matrix",
        "link_policy",
        "antiraid",
        "admins",
        "whitelist",
        "lockdown",
    }
    for key, value in payload.settings.items():
        if key not in allowed:
            continue
        if key in {"review_threshold", "block_threshold"} and (
            not isinstance(value, int) or not 0 <= value <= 100
        ):
            raise HTTPException(status_code=400, detail=f"{key}: нужно число 0..100")
        if key == "custom_rules_text" and isinstance(value, str) and len(value) > 4000:
            raise HTTPException(status_code=400, detail="Слишком длинные правила")
        setattr(st, key, value)
    if st.review_threshold > st.block_threshold:
        raise HTTPException(
            status_code=400, detail="review_threshold не может быть больше block_threshold"
        )
    await audit(
        session,
        org_id=ctx.org.id if ctx.org else None,
        actor_user_id=ctx.user.id,
        action="chat.update",
        details={"chat_id": chat.id, "fields": sorted(payload.settings.keys())},
    )
    await session.commit()
    return _chat_dict(chat)


@router.post("/chats/{chat_id}/link-code")
async def create_chat_link_code(
    chat_id: int,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    await _owned_chat(session, ctx, chat_id)
    from app.services.auth_service import issue_token

    assert ctx.org is not None
    code = await issue_token(
        session, kind="chat_link", org_id=ctx.org.id, ttl_seconds=86400, short=True
    )
    settings = get_settings()
    bot_username = settings.telegram_moderator_bot_username.lstrip("@")
    deep_link = f"https://t.me/{bot_username}?startgroup={code}" if bot_username else None
    await session.commit()
    return {
        "code": code,
        "deep_link": deep_link,
        "command_hint": f"/link {code}",
        "expires_in": 86400,
    }


@router.get("/incidents")
async def list_incidents_panel(
    chat_id: int | None = None,
    status: str | None = None,
    category: str | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    stmt = select(Incident).where(Incident.org_id == ctx.org.id)
    count_stmt = select(func.count()).select_from(Incident).where(Incident.org_id == ctx.org.id)
    if chat_id is not None:
        stmt = stmt.where(Incident.chat_id == chat_id)
        count_stmt = count_stmt.where(Incident.chat_id == chat_id)
    if status:
        stmt = stmt.where(Incident.status == status)
        count_stmt = count_stmt.where(Incident.status == status)
    if category:
        stmt = stmt.where(Incident.category == category)
        count_stmt = count_stmt.where(Incident.category == category)
    total = int((await session.execute(count_stmt)).scalar_one())
    rows = list(
        (await session.execute(stmt.order_by(Incident.id.desc()).limit(limit).offset(offset)))
        .scalars()
        .all()
    )

    def item(row: Incident) -> dict[str, Any]:
        return {
            "id": row.id,
            "chat_id": row.external_chat_id,
            "platform": row.platform,
            "message_id": row.message_id,
            "user_id": row.platform_user_id,
            "username": row.username,
            "text": row.text,
            "verdict": row.verdict,
            "action_taken": row.action_taken,
            "category": row.category,
            "categories": row.categories,
            "score": row.score,
            "findings": row.findings,
            "trace": row.trace,
            "actions": row.actions,
            "source": row.source,
            "status": row.status,
            "created_at": row.created_at.isoformat(),
        }

    return {"items": [item(r) for r in rows], "total": total}


class IncidentPatch(BaseModel):
    status: str
    action: str | None = None


@router.patch("/incidents/{incident_id}")
async def patch_incident(
    incident_id: int,
    payload: IncidentPatch,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    incident = await session.get(Incident, incident_id)
    if incident is None or incident.org_id != ctx.org.id:
        raise HTTPException(status_code=404, detail="Инцидент не найден")
    if payload.status not in {"open", "review", "approved", "rejected", "auto"}:
        raise HTTPException(status_code=400, detail="Недопустимый статус")
    incident.status = payload.status
    if (
        payload.status == "approved"
        and payload.action in {"warn", "ban"}
        and incident.platform_user_id
        and incident.chat_id
    ):
        incident.action_taken = payload.action
        session.add(
            Strike(
                chat_id=incident.chat_id,
                platform_user_id=incident.platform_user_id,
                incident_id=incident.id,
                kind=payload.action,
                reason=incident.category or "подтверждено модератором",
                active=True,
            )
        )
    if payload.status == "rejected":
        incident.action_taken = "rejected"
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="incident.update",
        details={"incident_id": incident.id, "status": payload.status, "action": payload.action},
    )
    await session.commit()
    return {
        "ok": True,
        "id": incident.id,
        "status": incident.status,
        "action_taken": incident.action_taken,
    }


@router.get("/stats")
async def panel_stats(
    days: int = Query(default=7, ge=1, le=90),
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    since = (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%d")
    stmt = select(ChatDailyStat).where(
        ChatDailyStat.org_id == ctx.org.id, ChatDailyStat.day >= since
    )
    rows = list((await session.execute(stmt)).scalars().all())
    categories: dict[str, int] = {}
    by_day: dict[str, dict[str, int]] = {}
    messages = incidents = llm_calls = tokens_saved = 0
    for row in rows:
        messages += row.messages_total
        incidents += row.incidents_total
        llm_calls += row.llm_calls
        tokens_saved += row.tokens_saved
        for cat, value in (row.categories or {}).items():
            categories[cat] = categories.get(cat, 0) + int(value)
        day = by_day.setdefault(row.day, {"messages": 0, "incidents": 0, "tokens_saved": 0})
        day["messages"] += row.messages_total
        day["incidents"] += row.incidents_total
        day["tokens_saved"] += row.tokens_saved
    total_incidents = int(
        (
            await session.execute(
                select(func.count()).select_from(Incident).where(Incident.org_id == ctx.org.id)
            )
        ).scalar_one()
    )
    violators_rows = list(
        (
            await session.execute(
                select(Incident)
                .where(Incident.org_id == ctx.org.id, Incident.verdict != "allow")
                .order_by(Incident.id.desc())
                .limit(500)
            )
        )
        .scalars()
        .all()
    )
    violator_counts: dict[str, dict[str, Any]] = {}
    for row in violators_rows:
        key = row.platform_user_id or "unknown"
        entry = violator_counts.setdefault(
            key, {"user_id": key, "username": row.username, "incidents": 0}
        )
        entry["incidents"] += 1
        if row.username:
            entry["username"] = row.username
    top_violators = sorted(violator_counts.values(), key=lambda x: x["incidents"], reverse=True)[
        :10
    ]
    activity_rows = list(
        (
            await session.execute(
                select(UserActivity)
                .join(Chat, Chat.id == UserActivity.chat_id)
                .where(Chat.org_id == ctx.org.id)
                .order_by(UserActivity.messages_count.desc())
                .limit(10)
            )
        )
        .scalars()
        .all()
    )
    top_active = [
        {
            "user_id": row.platform_user_id,
            "username": row.username,
            "messages": row.messages_count,
            "first_seen": row.first_seen.isoformat(),
            "last_seen": row.last_seen.isoformat(),
        }
        for row in activity_rows
    ]
    return {
        "days": days,
        "messages_total": messages,
        "incidents_total": incidents,
        "all_time_incidents": total_incidents,
        "llm_calls": llm_calls,
        "tokens_saved": tokens_saved,
        "categories": categories,
        "by_day": by_day,
        "top_violators": top_violators,
        "top_active": top_active,
    }


# ---------------- API keys ----------------


class ApiKeyCreate(BaseModel):
    name: str = ""


@router.get("/api-keys")
async def list_api_keys(
    ctx: AuthContext = Depends(require_org), session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    assert ctx.org is not None
    rows = list(
        (
            await session.execute(
                select(ApiKey).where(ApiKey.org_id == ctx.org.id).order_by(ApiKey.id.desc())
            )
        )
        .scalars()
        .all()
    )
    return {
        "items": [
            {
                "id": row.id,
                "name": row.name,
                "prefix": row.key_prefix,
                "scopes": row.scopes,
                "revoked": row.revoked_at is not None,
                "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
                "created_at": row.created_at.isoformat(),
            }
            for row in rows
        ]
    }


@router.post("/api-keys")
async def create_api_key(
    payload: ApiKeyCreate,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    raw = "cs_" + secrets.token_urlsafe(24)
    row = ApiKey(
        org_id=ctx.org.id,
        name=payload.name[:200] or "Ключ",
        key_prefix=raw[:10],
        key_hash=hash_token(raw),
    )
    session.add(row)
    await session.flush()
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="api_key.create",
        details={"api_key_id": row.id, "prefix": row.key_prefix},
    )
    await session.commit()
    return {"id": row.id, "name": row.name, "api_key": raw, "prefix": row.key_prefix}


@router.delete("/api-keys/{key_id}")
async def revoke_api_key(
    key_id: int,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    row = await session.get(ApiKey, key_id)
    if row is None or row.org_id != ctx.org.id:
        raise HTTPException(status_code=404, detail="Ключ не найден")
    row.revoked_at = datetime.now(UTC)
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="api_key.revoke",
        details={"api_key_id": row.id},
    )
    await session.commit()
    return {"ok": True}


# ---------------- LLM settings ----------------


class LLMSettingsPayload(BaseModel):
    provider: str | None = None
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    max_tokens: int | None = Field(default=None, ge=50, le=4000)
    timeout_seconds: float | None = Field(default=None, ge=1, le=120)
    enabled: bool | None = None
    daily_limit: int | None = Field(default=None, ge=0, le=1000000)
    reset: bool = False


async def _effective_llm_dict(session: AsyncSession, org_id: int | None) -> dict[str, Any]:
    cfg = await get_llm_config(session, org_id)
    return {
        "provider": cfg.provider,
        "base_url": cfg.base_url,
        "model": cfg.model,
        "api_key_configured": bool(cfg.api_key),
        "api_key_masked": ("•" * 8 + cfg.api_key[-4:])
        if len(cfg.api_key) > 4
        else ("•" * len(cfg.api_key)),
        "max_tokens": cfg.max_tokens,
        "timeout_seconds": cfg.timeout_seconds,
        "enabled": cfg.enabled,
        "daily_limit": cfg.daily_limit,
    }


@router.get("/llm")
async def get_llm_panel(
    ctx: AuthContext = Depends(require_org), session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    assert ctx.org is not None
    org = await session.get(Organization, ctx.org.id)
    assert org is not None
    return {
        "effective": await _effective_llm_dict(session, org.id),
        "has_org_override": bool(
            org.llm_base_url or org.llm_model or org.llm_api_key_enc or org.llm_provider
        ),
    }


@router.put("/llm")
async def put_llm_panel(
    payload: LLMSettingsPayload,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    org = await session.get(Organization, ctx.org.id)
    assert org is not None
    if payload.reset:
        org.llm_provider = None
        org.llm_base_url = None
        org.llm_model = None
        org.llm_api_key_enc = None
        org.llm_daily_limit = None
        org.llm_enabled = True
    else:
        if payload.provider is not None:
            org.llm_provider = payload.provider.strip() or None
        if payload.base_url is not None:
            org.llm_base_url = payload.base_url.strip() or None
        if payload.model is not None:
            org.llm_model = payload.model.strip() or None
        if payload.api_key:
            org.llm_api_key_enc = encrypt_secret(payload.api_key.strip())
        if payload.daily_limit is not None:
            org.llm_daily_limit = payload.daily_limit
        if payload.enabled is not None:
            org.llm_enabled = payload.enabled
    await audit(
        session,
        org_id=org.id,
        actor_user_id=ctx.user.id,
        action="llm.update",
        details={"reset": payload.reset, "model": payload.model},
    )
    await session.commit()
    return {"effective": await _effective_llm_dict(session, org.id)}


# ---------------- Webhooks, audit, tickets, privacy ----------------


class WebhookCreate(BaseModel):
    url: str
    secret: str = ""
    events: list[str] = Field(default_factory=lambda: ["incident"])


@router.get("/webhooks")
async def list_webhooks(
    ctx: AuthContext = Depends(require_org), session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    assert ctx.org is not None
    rows = list(
        (await session.execute(select(Webhook).where(Webhook.org_id == ctx.org.id))).scalars().all()
    )
    return {
        "items": [
            {
                "id": row.id,
                "url": row.url,
                "events": row.events,
                "enabled": row.enabled,
                "created_at": row.created_at.isoformat(),
            }
            for row in rows
        ]
    }


@router.post("/webhooks")
async def create_webhook(
    payload: WebhookCreate,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    if not payload.url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="URL должен начинаться с http:// или https://")
    secret = payload.secret or new_token("whsec_")
    row = Webhook(org_id=ctx.org.id, url=payload.url, secret=secret, events=payload.events)
    session.add(row)
    await session.flush()
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="webhook.create",
        details={"webhook_id": row.id},
    )
    await session.commit()
    return {"id": row.id, "url": row.url, "secret": secret, "events": row.events}


@router.delete("/webhooks/{webhook_id}")
async def delete_webhook(
    webhook_id: int,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    row = await session.get(Webhook, webhook_id)
    if row is None or row.org_id != ctx.org.id:
        raise HTTPException(status_code=404, detail="Вебхук не найден")
    await session.delete(row)
    await session.commit()
    return {"ok": True}


@router.get("/audit")
async def list_audit(
    limit: int = Query(default=100, ge=1, le=500),
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    rows = list(
        (
            await session.execute(
                select(AuditLog)
                .where(AuditLog.org_id == ctx.org.id)
                .order_by(AuditLog.id.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return {
        "items": [
            {
                "id": row.id,
                "actor_type": row.actor_type,
                "actor_user_id": row.actor_user_id,
                "action": row.action,
                "details": row.details,
                "created_at": row.created_at.isoformat(),
            }
            for row in rows
        ]
    }


@router.get("/tickets")
async def list_tickets(
    ctx: AuthContext = Depends(require_org), session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    assert ctx.org is not None
    rows = list(
        (
            await session.execute(
                select(Ticket)
                .where(Ticket.org_id == ctx.org.id)
                .order_by(Ticket.id.desc())
                .limit(100)
            )
        )
        .scalars()
        .all()
    )
    return {
        "items": [
            {
                "id": row.id,
                "subject": row.subject,
                "text": row.text,
                "status": row.status,
                "answer": row.answer,
                "incident_id": row.incident_id,
                "username": row.username,
                "platform_user_id": row.platform_user_id,
                "created_at": row.created_at.isoformat(),
            }
            for row in rows
        ]
    }


class TicketReply(BaseModel):
    answer: str = Field(min_length=1, max_length=4000)


@router.post("/tickets/{ticket_id}/reply")
async def reply_ticket(
    ticket_id: int,
    payload: TicketReply,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    ticket = await session.get(Ticket, ticket_id)
    if ticket is None or ticket.org_id != ctx.org.id:
        raise HTTPException(status_code=404, detail="Тикет не найден")
    ticket.answer = payload.answer
    ticket.status = "answered"
    ticket.answered_at = datetime.now(UTC)
    ticket.answer_delivered = False
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="ticket.reply",
        details={"ticket_id": ticket.id},
    )
    await session.commit()
    return {"ok": True, "id": ticket.id, "status": ticket.status}


@router.get("/privacy")
async def privacy_info(ctx: AuthContext = Depends(get_auth_context)) -> dict[str, Any]:
    return {
        "title": "Что и зачем мы храним",
        "items": [
            "Текст всех сообщений не хранится: только последние сообщения в оперативном кеше с TTL 48 часов для контекста LLM, purge и анти-рейда.",
            "Инциденты хранятся с текстом и контекстом для апелляций и аудита.",
            "Агрегаты и статистика обезличены либо привязаны к счётчикам активности участников.",
            "Перед отправкой в LLM телефоны, банковские карты и email маскируются.",
            "Секреты (API-ключи LLM, токены) шифруются в БД; пароли хранятся как scrypt-хеши.",
        ],
    }


class IntegrationsPayload(BaseModel):
    vk_group_id: str | None = None
    vk_group_token: str | None = None
    max_bot_token: str | None = None


@router.get("/integrations")
async def get_integrations(
    ctx: AuthContext = Depends(require_org), session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    assert ctx.org is not None
    org = await session.get(Organization, ctx.org.id)
    assert org is not None
    return {
        "vk": {
            "group_id": org.vk_group_id,
            "token_configured": bool(org.vk_group_token_enc),
        },
        "max": {"token_configured": bool(org.max_bot_token_enc)},
        "notes": {
            "vk": "Бот сообщества видит беседы, только если его добавили. Доступны удаление сообщений и исключение участников; мута в VK нет.",
            "max": "Доступны ответы и удаление сообщений через Bot API; часть действий модерации может быть недоступна и отображается честно.",
        },
    }


@router.put("/integrations")
async def put_integrations(
    payload: IntegrationsPayload,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    org = await session.get(Organization, ctx.org.id)
    assert org is not None
    if payload.vk_group_id is not None:
        org.vk_group_id = payload.vk_group_id.strip() or None
    if payload.vk_group_token:
        org.vk_group_token_enc = encrypt_secret(payload.vk_group_token.strip())
    if payload.max_bot_token:
        org.max_bot_token_enc = encrypt_secret(payload.max_bot_token.strip())
    await audit(session, org_id=org.id, actor_user_id=ctx.user.id, action="integrations.update")
    await session.commit()
    return {
        "ok": True,
        "vk": {"group_id": org.vk_group_id, "token_configured": bool(org.vk_group_token_enc)},
        "max": {"token_configured": bool(org.max_bot_token_enc)},
    }


# ---------------- Superadmin ----------------


@router.get("/superadmin/organizations")
async def superadmin_orgs(
    ctx: AuthContext = Depends(require_superadmin), session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    orgs = list(
        (await session.execute(select(Organization).order_by(Organization.id))).scalars().all()
    )
    items = []
    for org in orgs:
        chats_count = int(
            (
                await session.execute(
                    select(func.count()).select_from(Chat).where(Chat.org_id == org.id)
                )
            ).scalar_one()
        )
        members_count = int(
            (
                await session.execute(
                    select(func.count()).select_from(Membership).where(Membership.org_id == org.id)
                )
            ).scalar_one()
        )
        items.append(
            {
                "id": org.id,
                "name": org.name,
                "slug": org.slug,
                "status": org.status,
                "owner_user_id": org.owner_user_id,
                "chats_count": chats_count,
                "members_count": members_count,
                "created_at": org.created_at.isoformat(),
            }
        )
    return {"items": items}


@router.get("/superadmin/requests")
async def superadmin_requests(
    ctx: AuthContext = Depends(require_superadmin), session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    orgs = list(
        (
            await session.execute(
                select(Organization)
                .where(Organization.status == "pending")
                .order_by(Organization.id)
            )
        )
        .scalars()
        .all()
    )
    return {
        "items": [
            {
                "id": org.id,
                "name": org.name,
                "slug": org.slug,
                "owner_user_id": org.owner_user_id,
                "created_at": org.created_at.isoformat(),
            }
            for org in orgs
        ]
    }


class OrgDecision(BaseModel):
    decision: str


@router.post("/superadmin/organizations/{org_id}/decision")
async def superadmin_org_decision(
    org_id: int,
    payload: OrgDecision,
    ctx: AuthContext = Depends(require_superadmin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    org = await session.get(Organization, org_id)
    if org is None:
        raise HTTPException(status_code=404, detail="Организация не найдена")
    if payload.decision not in {"approve", "reject"}:
        raise HTTPException(status_code=400, detail="decision: approve или reject")
    org.status = "approved" if payload.decision == "approve" else "rejected"
    await audit(
        session,
        org_id=org.id,
        actor_user_id=ctx.user.id,
        action="superadmin.org_decision",
        details={"decision": payload.decision},
    )
    await session.commit()
    return {"ok": True, "id": org.id, "status": org.status}


@router.get("/superadmin/settings")
async def superadmin_settings(
    ctx: AuthContext = Depends(require_superadmin), session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    platform = await get_setting(session, "platform", {})
    return {
        "approval_required": bool(platform.get("approval_required", False)),
        "brand_name": await get_brand_name(session),
        "llm": await _effective_llm_dict(session, None),
    }


class PlatformSettingsPayload(BaseModel):
    approval_required: bool | None = None
    brand_name: str | None = None


@router.put("/superadmin/settings")
async def put_superadmin_settings(
    payload: PlatformSettingsPayload,
    ctx: AuthContext = Depends(require_superadmin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    data = await get_setting(session, "platform", {})
    if payload.approval_required is not None:
        data["approval_required"] = payload.approval_required
    if payload.brand_name:
        data["brand_name"] = payload.brand_name[:100]
    await set_setting(session, "platform", data)
    await audit(
        session,
        org_id=None,
        actor_user_id=ctx.user.id,
        action="superadmin.settings_update",
        details=data,
    )
    await session.commit()
    return {"ok": True}


@router.put("/superadmin/llm")
async def put_superadmin_llm(
    payload: LLMSettingsPayload,
    ctx: AuthContext = Depends(require_superadmin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    data = await get_setting(session, "llm", {})
    if payload.provider is not None:
        data["provider"] = payload.provider
    if payload.base_url is not None:
        data["base_url"] = payload.base_url
    if payload.model is not None:
        data["model"] = payload.model
    if payload.api_key:
        data["api_key_enc"] = encrypt_secret(payload.api_key)
    if payload.max_tokens is not None:
        data["max_tokens"] = payload.max_tokens
    if payload.timeout_seconds is not None:
        data["timeout_seconds"] = payload.timeout_seconds
    if payload.enabled is not None:
        data["enabled"] = payload.enabled
    if payload.daily_limit is not None:
        data["daily_limit"] = payload.daily_limit
    await set_setting(session, "llm", data)
    await audit(
        session,
        org_id=None,
        actor_user_id=ctx.user.id,
        action="superadmin.llm_update",
        details={"model": payload.model},
    )
    await session.commit()
    return {"effective": await _effective_llm_dict(session, None)}


class BlacklistPayload(BaseModel):
    kind: str = "domain"
    value: str
    reason: str = ""
    scope: str = "platform"
    org_id: int | None = None


@router.get("/superadmin/blacklist")
async def superadmin_blacklist(
    ctx: AuthContext = Depends(require_superadmin), session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    rows = list(
        (
            await session.execute(
                select(BlacklistEntry).order_by(BlacklistEntry.id.desc()).limit(500)
            )
        )
        .scalars()
        .all()
    )
    return {
        "items": [
            {
                "id": row.id,
                "scope": row.scope,
                "org_id": row.org_id,
                "kind": row.kind,
                "value": row.value,
                "reason": row.reason,
                "created_at": row.created_at.isoformat(),
            }
            for row in rows
        ]
    }


@router.post("/superadmin/blacklist")
async def add_blacklist(
    payload: BlacklistPayload,
    ctx: AuthContext = Depends(require_superadmin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if payload.kind not in {"domain", "channel", "invite", "user"}:
        raise HTTPException(status_code=400, detail="kind: domain, channel, invite или user")
    row = BlacklistEntry(
        scope="platform",
        org_id=payload.org_id,
        kind=payload.kind,
        value=payload.value.strip().lower(),
        reason=payload.reason,
    )
    session.add(row)
    await session.flush()
    await audit(
        session,
        org_id=None,
        actor_user_id=ctx.user.id,
        action="superadmin.blacklist_add",
        details={"id": row.id, "value": row.value},
    )
    await session.commit()
    return {"id": row.id, "kind": row.kind, "value": row.value}


@router.delete("/superadmin/blacklist/{entry_id}")
async def delete_blacklist(
    entry_id: int,
    ctx: AuthContext = Depends(require_superadmin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    row = await session.get(BlacklistEntry, entry_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Запись не найдена")
    await session.delete(row)
    await session.commit()
    return {"ok": True}
