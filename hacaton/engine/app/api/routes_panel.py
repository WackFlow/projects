"""API веб-панели: авторизация, чаты, инциденты, статистика, ключи, LLM, аудит, суперадминка."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast
from urllib.parse import urlsplit

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.deps import (
    AuthContext,
    get_auth_context,
    get_onboarding_context,
    onboarding_complete,
    optional_auth_context,
    rate_limit,
    require_approved,
    require_chat_access,
    require_editor,
    require_full_org,
    require_org,
    require_policy,
    require_policy_editor,
    require_superadmin,
)
from app.api.routes_public import run_policy_check
from app.cache.base import get_cache
from app.config import get_settings
from app.core.auth_policy import (
    PasswordPolicyError,
    client_metadata,
    generate_totp_secret,
    totp_matched_counter,
    totp_provisioning_uri,
)
from app.core.events import CheckRequest, CheckResponse
from app.core.llm_security import validate_llm_base_url
from app.core.pagination import CursorError, decode_cursor_int, encode_cursor
from app.core.security import (
    decrypt_secret,
    encrypt_secret,
    hash_password,
    hash_token,
    verify_password,
)
from app.core.session_security import (
    clear_auth_cookies,
    extract_session_token,
    issue_auth_cookies,
)
from app.db import get_db
from app.models.entities import (
    DEFAULT_FACE_CONTROL,
    DEFAULT_JOIN_REQUESTS,
    ActionExecution,
    ApiKey,
    AudienceEvent,
    AuditLog,
    AuthOtp,
    AuthSession,
    AuthToken,
    BlacklistEntry,
    Chat,
    ChatDailyStat,
    ChatRank,
    ChatSettings,
    Incident,
    IncidentAppeal,
    Invitation,
    JoinRequest,
    Membership,
    Network,
    Organization,
    PlatformIdentity,
    PolicyVersion,
    Strike,
    Ticket,
    User,
    UserActivity,
    Webhook,
    WebhookDelivery,
)
from app.pipeline.base import as_dict
from app.pipeline.links import UnsafeUrlError
from app.services import analytics_service, chat_staff, dashboard, email_otp, panel_access
from app.services.action_outbox import outbox_summary
from app.services.analysis_service import analyze_text
from app.services.analyst import AnalystQuestion, chat_analyst
from app.services.analytics_service import (
    analytics_export_rows,
    events_export_rows,
    parse_analytics_import,
    store_manual_metrics,
)
from app.services.audience_service import (
    EXPORT_FIELDS,
    EXPORT_NOTE,
    ConfirmationError,
    enqueue_action,
    export_rows,
    rollback_apply,
    rollback_preview,
)
from app.services.auth_service import (
    authenticate_email,
    consume_token,
    create_demo_session,
    create_organization,
    create_session,
    decide_organization,
    get_session_by_token,
    issue_token,
    panel_magic_link,
    register_email,
    revoke_all_user_sessions,
    revoke_session_row,
    user_is_superadmin,
)
from app.services.behavior_service import rule_fp_report
from app.services.capabilities_service import capabilities_payload
from app.services.chat_binding import telegram_group, unlink_group
from app.services.chat_validation import (
    validate_content_filters as _validate_content_filters,
)
from app.services.chat_validation import (
    validate_face_control as _validate_face_control,
)
from app.services.chat_validation import (
    validate_join_requests as _validate_join_requests,
)
from app.services.diagnostics_service import chat_diagnostics, org_diagnostics
from app.services.digest_service import build_org_digest, latest_digest
from app.services.dsr_service import (
    export_org_data,
    export_platform_user_data,
    purge_org_data,
    purge_platform_user_data,
)
from app.services.event_service import (
    ensure_settings,
    get_or_create_chat,
    load_chat,
)
from app.services.identity_service import (
    IdentityError,
    identity_payload,
    link_identity,
    unlink_identity,
)
from app.services.invitation_service import (
    InvitationError,
    accept_member_invitation,
    create_invitation,
    invitation_dict,
)
from app.services.llm_budget import get_budget_state, utc_day
from app.services.llm_budget import get_spend as get_spend_row
from app.services.llm_presets import llm_presets
from app.services.max_service import MaxService
from app.services.plan_service import (
    get_plans_config,
    normalize_plan,
    org_usage_summary,
    set_org_plan,
)
from app.services.policy_service import (
    apply_policy_config,
    bump_policy_version,
    create_initial_policy_version,
    export_policy_document,
    import_policy_document,
    list_policy_versions,
    portable_policy,
    rollback_policy_version,
    validate_advanced,
)
from app.services.quota_service import enforce_webhook_quota
from app.services.settings import (
    get_brand_name,
    get_llm_config,
    get_setting,
    set_setting,
)
from app.services.stats import (
    audit,
    delete_incident_records,
    dispatch_webhooks,
    reveal_audit_details,
    reveal_sensitive_text,
)
from app.services.support_service import (
    TICKET_STATUSES,
    normalize_ticket_status,
    ticket_to_dict,
)
from app.services.telegram_auth import (
    org_public_payload,
    start_tg_deeplink,
    tg_deeplink_status,
    verify_tg_code,
)
from app.services.trainer_service import check_answer as trainer_check_answer
from app.services.trainer_service import list_scenarios as trainer_list_scenarios
from app.services.webhook_service import (
    ALLOWED_WEBHOOK_EVENTS,
    WebhookUrlError,
    requeue_delivery,
    validate_webhook_url,
)

router = APIRouter(prefix="/api/panel")


# ---------------- Auth ----------------


class RegisterRequest(BaseModel):
    email: str = Field(max_length=255)
    password: str = Field(min_length=8, max_length=200)
    name: str = Field(default="", max_length=200)
    org_name: str = Field(default="", max_length=100)
    invite_code: str | None = Field(default=None, max_length=200)


class LoginRequest(BaseModel):
    email: str
    password: str
    totp_code: str | None = None


class MagicRequest(BaseModel):
    token: str


class TelegramLoginRequest(BaseModel):
    data: dict[str, Any]


def _login_fail_keys(request: Request, email: str) -> tuple[str, str]:
    ip = client_metadata(request)[0] or "unknown"
    email_hash = hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()[:24]
    return f"login:fail:ip:{ip}", f"login:fail:acct:{email_hash}"


async def _login_throttled(cache: Any, keys: tuple[str, str]) -> bool:
    limit = max(1, int(get_settings().login_max_attempts))
    for key in keys:
        try:
            attempts = int(await cache.get(key) or 0)
        except (TypeError, ValueError):
            attempts = 0
        if attempts >= limit:
            return True
    return False


async def _record_login_failure(cache: Any, keys: tuple[str, str]) -> None:
    window = max(60, int(get_settings().login_lockout_seconds))
    for key in keys:
        await cache.incr(key, window)


async def _complete_login_response(
    response: Response,
    token: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    csrf_token = issue_auth_cookies(response, token)
    return {**payload, "token": token, "csrf_token": csrf_token}


@router.post("/auth/register")
async def auth_register(
    payload: RegisterRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    ip_address, user_agent = client_metadata(request)
    try:
        result = await register_email(
            session,
            email=payload.email,
            password=payload.password,
            name=payload.name,
            org_name=payload.org_name.strip()
            or f"Организация {payload.name or payload.email}"[:100],
            ip_address=ip_address,
            user_agent=user_agent,
            invite_code=payload.invite_code,
        )
    except (PasswordPolicyError, InvitationError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if result is None:
        raise HTTPException(status_code=400, detail="Некорректные данные или email уже занят")
    user, org, token = result
    await audit(session, org_id=org.id, actor_user_id=user.id, action="auth.register")
    await session.commit()
    return await _complete_login_response(
        response,
        token,
        {
            "user": {"id": user.id, "email": user.email, "name": user.name},
            "org": {
                "id": org.id,
                "name": org.name,
                "slug": org.slug,
                "status": org.status,
                "is_demo": bool(org.is_demo),
            },
        },
    )


@router.post("/auth/demo")
async def auth_demo(
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    settings = get_settings()
    cache = get_cache()
    ip_address, user_agent = client_metadata(request)
    client_ip = ip_address or "unknown"
    day = datetime.now(UTC).strftime("%Y-%m-%d")
    minute = datetime.now(UTC).strftime("%Y%m%d%H%M")
    daily_limit = int(settings.demo_per_ip_daily_limit or 0)
    minute_limit = int(settings.demo_per_ip_minute_limit or 0)
    if daily_limit > 0:
        daily_count = await cache.incr(f"demo:create:ip:{client_ip}:{day}", 90000)
        if daily_count > daily_limit:
            raise HTTPException(
                status_code=429,
                detail="Лимит создания демо-организаций с этого IP на сегодня исчерпан",
                headers={"Retry-After": "3600"},
            )
    if minute_limit > 0:
        minute_count = await cache.incr(f"demo:create:ip:{client_ip}:{minute}", 120)
        if minute_count > minute_limit:
            raise HTTPException(
                status_code=429,
                detail="Слишком частое создание демо-организаций",
                headers={"Retry-After": "60"},
            )
    user, org, token = await create_demo_session(
        session, ip_address=ip_address, user_agent=user_agent
    )
    await audit(session, org_id=org.id, actor_user_id=user.id, action="auth.demo")
    await session.commit()
    return await _complete_login_response(
        response,
        token,
        {
            "user": {"id": user.id, "name": user.name, "email": None},
            "org": {
                "id": org.id,
                "name": org.name,
                "slug": org.slug,
                "status": org.status,
                "is_demo": True,
            },
        },
    )


@router.post("/auth/login")
async def auth_login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    cache = get_cache()
    fail_keys = _login_fail_keys(request, payload.email)
    if await _login_throttled(cache, fail_keys):
        raise HTTPException(
            status_code=429,
            detail="Слишком много попыток входа, попробуйте позже",
            headers={"Retry-After": str(max(60, int(get_settings().login_lockout_seconds)))},
        )
    user = await authenticate_email(session, payload.email, payload.password)
    if user is None:
        await _record_login_failure(cache, fail_keys)
        raise HTTPException(status_code=401, detail="Неверный email или пароль")
    if (
        bool(get_settings().require_superadmin_totp)
        and user_is_superadmin(user)
        and not bool(user.totp_enabled)
    ):
        raise HTTPException(
            status_code=403,
            detail="Суперадмину необходимо включить двухфакторную аутентификацию",
        )
    if bool(user.totp_enabled):
        code = (payload.totp_code or "").strip()
        secret = decrypt_secret(user.totp_secret_enc or "")
        matched_counter = totp_matched_counter(secret, code) if code else None
        if matched_counter is None:
            await _record_login_failure(cache, fail_keys)
            raise HTTPException(
                status_code=401,
                detail="Требуется корректный код двухфакторной аутентификации",
                headers={"X-2FA-Required": "totp"},
            )
        if user.totp_last_used_at is not None:
            last_counter = int(user.totp_last_used_at.timestamp() // 30)
            if matched_counter <= last_counter:
                await _record_login_failure(cache, fail_keys)
                raise HTTPException(status_code=401, detail="Код 2FA уже использован")
        user.totp_last_used_at = datetime.fromtimestamp(matched_counter * 30 + 1, UTC)
    ip_address, user_agent = client_metadata(request)
    token = await create_session(session, user.id, ip_address=ip_address, user_agent=user_agent)
    await cache.delete(fail_keys[1])
    await audit(
        session,
        org_id=user.active_org_id,
        actor_user_id=user.id,
        action="auth.login",
        details={"two_factor": bool(user.totp_enabled)},
    )
    await session.commit()
    return await _complete_login_response(
        response,
        token,
        {"user": {"id": user.id, "email": user.email, "name": user.name}},
    )


@router.post("/auth/magic")
async def auth_magic(
    payload: MagicRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    row = await consume_token(session, payload.token, "magic_login")
    if row is None or row.user_id is None:
        raise HTTPException(status_code=401, detail="Ссылка недействительна или истекла")
    user = await session.get(User, row.user_id)
    if user is None:
        raise HTTPException(status_code=401, detail="Пользователь не найден")
    ip_address, user_agent = client_metadata(request)
    token = await create_session(session, user.id, ip_address=ip_address, user_agent=user_agent)
    await session.commit()
    return await _complete_login_response(
        response,
        token,
        {
            "user": {
                "id": user.id,
                "name": user.name,
                "email": user.email,
                "telegram_id": user.telegram_id,
            },
        },
    )


@router.post("/auth/telegram")
async def auth_telegram(payload: TelegramLoginRequest) -> dict[str, Any]:
    _ = payload
    raise HTTPException(
        status_code=410,
        detail="Legacy Telegram Login Widget отключён; используйте Telegram deep-link",
    )


class TelegramDeeplinkStartRequest(BaseModel):
    purpose: str = "login"


class TelegramDeeplinkStatusRequest(BaseModel):
    token: str


class TelegramCodeVerifyRequest(BaseModel):
    code: str
    totp_code: str | None = None


@router.post("/auth/telegram/deeplink/start")
async def auth_telegram_deeplink_start(
    payload: TelegramDeeplinkStartRequest,
    ctx: AuthContext | None = Depends(optional_auth_context),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if payload.purpose not in {"login", "link"}:
        raise HTTPException(status_code=400, detail="purpose: login или link")
    if payload.purpose == "link" and ctx is None:
        raise HTTPException(status_code=401, detail="Нужна авторизация")
    try:
        raw_token, deep_link, expires_in = await start_tg_deeplink(
            session,
            purpose=cast(Any, payload.purpose),
            target_user_id=ctx.user.id if payload.purpose == "link" and ctx is not None else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await session.commit()
    return {
        "token": raw_token,
        "deep_link": deep_link,
        "expires_in": expires_in,
        "status": "pending",
    }


@router.post("/auth/telegram/deeplink/status")
async def auth_telegram_deeplink_status(
    payload: TelegramDeeplinkStatusRequest,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    result = await tg_deeplink_status(session, payload.token)
    if result is None:
        raise HTTPException(status_code=404, detail="Токен не найден")
    if result.get("status") == "confirmed":
        await session.commit()
    return result


@router.post("/auth/telegram/code")
async def auth_telegram_code(
    request: Request,
    response: Response,
    payload: TelegramCodeVerifyRequest,
    ctx: AuthContext | None = Depends(optional_auth_context),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    cache = get_cache()
    client = client_metadata(request)[0] or "unknown"
    fail_key = f"tgcode:fail:{client}"
    attempts_raw = await cache.get(fail_key)
    try:
        attempts = int(attempts_raw or 0)
    except (TypeError, ValueError):
        attempts = 0
    if attempts >= 5:
        raise HTTPException(status_code=429, detail="Слишком много попыток, попробуйте позже")
    try:
        result = await verify_tg_code(
            session,
            code=payload.code,
            link_user_id=ctx.user.id if ctx is not None else None,
        )
    except HTTPException as exc:
        if exc.status_code == 401:
            await cache.incr(fail_key, 600)
        raise
    await cache.delete(fail_key)
    if result["mode"] == "login":
        org = result.get("org") or {}
        user = await session.get(User, result["user"]["id"])
        if user is not None and bool(user.totp_enabled):
            code = (payload.totp_code or "").strip()
            secret = decrypt_secret(user.totp_secret_enc or "")
            matched_counter = totp_matched_counter(secret, code) if code else None
            if matched_counter is None:
                await cache.incr(fail_key, 600)
                raise HTTPException(
                    status_code=401,
                    detail="Требуется корректный код двухфакторной аутентификации",
                    headers={"X-2FA-Required": "totp"},
                )
            if user.totp_last_used_at is not None and matched_counter <= int(
                user.totp_last_used_at.timestamp() // 30
            ):
                raise HTTPException(status_code=401, detail="Код 2FA уже использован")
            user.totp_last_used_at = datetime.fromtimestamp(matched_counter * 30 + 1, UTC)
        await audit(
            session,
            org_id=org.get("id"),
            actor_user_id=result["user"]["id"],
            action="auth.tg_code_login",
            details={"mode": "login"},
        )
        await session.commit()
        token = str(result["token"])
        return await _complete_login_response(
            response,
            token,
            {"user": result["user"], "org": result["org"]},
        )
    await audit(
        session,
        org_id=ctx.org.id if ctx is not None and ctx.org is not None else None,
        actor_user_id=result["user"]["id"],
        action="auth.tg_code_link",
        details={"mode": "link"},
    )
    await session.commit()
    return {"linked": True, "user": result["user"]}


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
        ttl_seconds=300,
    )
    await session.commit()
    return {
        "panel_link": panel_magic_link(get_settings().public_link_base, token),
        "expires_in": 300,
    }


@router.post("/auth/logout")
async def auth_logout(
    request: Request,
    response: Response,
    ctx: AuthContext = Depends(get_onboarding_context),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    token, _source = extract_session_token(request)
    if token:
        row = await get_session_by_token(session, token)
        if row is not None and row.user_id == ctx.user.id:
            await revoke_session_row(session, row)
            await audit(
                session,
                org_id=ctx.org.id if ctx.org else None,
                actor_user_id=ctx.user.id,
                action="auth.logout",
                details={"session_id": row.id},
            )
            await session.commit()
    clear_auth_cookies(response)
    return {"ok": True}


@router.get("/auth/sessions")
async def list_auth_sessions(
    request: Request,
    ctx: AuthContext = Depends(get_auth_context),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    token, _source = extract_session_token(request)
    current = await get_session_by_token(session, token) if token else None
    rows = list(
        (
            await session.execute(
                select(AuthSession)
                .where(
                    AuthSession.user_id == ctx.user.id,
                    AuthSession.revoked_at.is_(None),
                    AuthSession.expires_at > datetime.now(UTC),
                )
                .order_by(AuthSession.id.desc())
            )
        )
        .scalars()
        .all()
    )
    return {
        "items": [
            {
                "id": row.id,
                "ip_address": row.ip_address,
                "user_agent": row.user_agent,
                "created_at": row.created_at.isoformat(),
                "last_seen_at": row.last_seen_at.isoformat() if row.last_seen_at else None,
                "expires_at": row.expires_at.isoformat(),
                "revoked": row.revoked_at is not None,
                "current": bool(current is not None and row.id == current.id),
            }
            for row in rows
        ]
    }


@router.delete("/auth/sessions/{session_id}")
async def revoke_auth_session(
    session_id: int,
    ctx: AuthContext = Depends(get_auth_context),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    row = await session.get(AuthSession, session_id)
    if row is None or row.user_id != ctx.user.id:
        raise HTTPException(status_code=404, detail="Сессия не найдена")
    await revoke_session_row(session, row)
    await audit(
        session,
        org_id=ctx.org.id if ctx.org else None,
        actor_user_id=ctx.user.id,
        action="auth.session_revoke",
        details={"session_id": row.id},
    )
    await session.commit()
    return {"ok": True, "id": row.id}


@router.post("/auth/sessions/revoke-all")
async def revoke_all_auth_sessions(
    request: Request,
    ctx: AuthContext = Depends(get_auth_context),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    token, _source = extract_session_token(request)
    current = await get_session_by_token(session, token) if token else None
    revoked = await revoke_all_user_sessions(
        session, ctx.user.id, exclude_session_id=current.id if current else None
    )
    await audit(
        session,
        org_id=ctx.org.id if ctx.org else None,
        actor_user_id=ctx.user.id,
        action="auth.sessions_revoke_all",
        details={"revoked": revoked, "kept_session_id": current.id if current else None},
    )
    await session.commit()
    return {"ok": True, "revoked": revoked}


class TotpCodeRequest(BaseModel):
    code: str


@router.post("/auth/2fa/setup")
async def auth_2fa_setup(
    ctx: AuthContext = Depends(get_auth_context),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    user = await session.get(User, ctx.user.id)
    if user is None:
        raise HTTPException(status_code=404, detail="Пользователь не найден")
    secret = generate_totp_secret()
    user.totp_secret_enc = encrypt_secret(secret)
    user.totp_enabled = False
    user.totp_last_used_at = None
    await audit(
        session,
        org_id=ctx.org.id if ctx.org else None,
        actor_user_id=user.id,
        action="auth.2fa_setup",
    )
    await session.commit()
    account = user.email or f"user-{user.id}"
    return {
        "secret": secret,
        "otpauth_uri": totp_provisioning_uri(secret, account, get_settings().brand_name),
    }


@router.post("/auth/2fa/enable")
async def auth_2fa_enable(
    payload: TotpCodeRequest,
    ctx: AuthContext = Depends(get_auth_context),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    user = await session.get(User, ctx.user.id)
    if user is None or not user.totp_secret_enc:
        raise HTTPException(status_code=400, detail="Сначала выполните настройку 2FA")
    secret = decrypt_secret(user.totp_secret_enc)
    matched_counter = totp_matched_counter(secret, payload.code)
    if matched_counter is None:
        raise HTTPException(status_code=400, detail="Неверный код 2FA")
    user.totp_enabled = True
    user.totp_last_used_at = datetime.fromtimestamp(matched_counter * 30 + 1, UTC)
    await audit(
        session,
        org_id=ctx.org.id if ctx.org else None,
        actor_user_id=user.id,
        action="auth.2fa_enable",
    )
    await session.commit()
    return {"ok": True, "enabled": True}


@router.post("/auth/2fa/disable")
async def auth_2fa_disable(
    payload: TotpCodeRequest,
    ctx: AuthContext = Depends(get_auth_context),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    user = await session.get(User, ctx.user.id)
    if user is None or not user.totp_enabled:
        return {"ok": True, "enabled": False}
    secret = decrypt_secret(user.totp_secret_enc or "")
    if totp_matched_counter(secret, payload.code) is None:
        raise HTTPException(status_code=400, detail="Неверный код 2FA")
    user.totp_enabled = False
    user.totp_secret_enc = None
    user.totp_last_used_at = None
    await audit(
        session,
        org_id=ctx.org.id if ctx.org else None,
        actor_user_id=user.id,
        action="auth.2fa_disable",
    )
    await session.commit()
    return {"ok": True, "enabled": False}


@router.post("/auth/email/verify/request")
async def auth_email_verify_request(
    request: Request,
    ctx: AuthContext = Depends(get_onboarding_context),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if not ctx.user.email:
        raise HTTPException(status_code=400, detail="У аккаунта нет email")
    email_otp.require_smtp()
    await email_otp.throttle(request, ctx.user.email, "verify", sending=True)
    if not await email_otp.issue(session, ctx.user.email, "verify", ctx.user.id):
        raise HTTPException(400, "Невозможно подтвердить email")
    await audit(
        session,
        org_id=ctx.org.id if ctx.org else None,
        actor_user_id=ctx.user.id,
        action="auth.email_verify_request",
    )
    await session.commit()
    return {"sent": True}


class VerifyEmailRequest(BaseModel):
    code: str = Field(pattern=r"^[0-9]{6}$")


@router.post("/auth/email/verify")
async def auth_email_verify(
    request: Request,
    payload: VerifyEmailRequest,
    ctx: AuthContext = Depends(get_onboarding_context),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if not ctx.user.email:
        raise HTTPException(400, "У аккаунта нет email")
    await email_otp.throttle(request, ctx.user.email, "verify", sending=False)
    user = await email_otp.consume(session, ctx.user.email, "verify", payload.code, ctx.user.id)
    user.email_verified_at = datetime.now(UTC)
    await audit(
        session,
        org_id=ctx.org.id if ctx.org else None,
        actor_user_id=user.id,
        action="auth.email_verified",
    )
    await session.commit()
    return {"ok": True, "verified": True, "email": user.email}


class PasswordResetRequest(BaseModel):
    email: str = Field(max_length=255)


@router.post("/auth/password/reset/request")
async def auth_password_reset_request(
    payload: PasswordResetRequest,
    request: Request,
    background: BackgroundTasks,
) -> dict[str, Any]:
    email = payload.email.strip().lower()
    email_otp.require_smtp()
    await email_otp.throttle(request, email, "reset", sending=True)
    background.add_task(email_otp.send_recovery, email)
    return {"ok": True}


class PasswordResetConfirm(PasswordResetRequest):
    code: str = Field(pattern=r"^[0-9]{6}$")
    new_password: str = Field(min_length=8, max_length=200)


@router.post("/auth/password/reset")
async def auth_password_reset(
    request: Request,
    payload: PasswordResetConfirm,
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    email = payload.email.strip().lower()
    await email_otp.throttle(request, email, "reset", sending=False)
    try:
        from app.core.auth_policy import validate_password_strength

        validate_password_strength(payload.new_password, email=email)
    except PasswordPolicyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    user = await email_otp.consume(session, email, "reset", payload.code)
    user.password_hash = hash_password(payload.new_password)
    await session.execute(update(AuthOtp).where(AuthOtp.user_id == user.id).values(digest=None))
    await session.execute(
        update(AuthToken)
        .where(
            AuthToken.user_id == user.id,
            AuthToken.kind.in_(("magic_login", "tg_auth", "tg_code")),
            AuthToken.used_at.is_(None),
        )
        .values(used_at=datetime.now(UTC))
    )
    await revoke_all_user_sessions(session, user.id)
    await audit(session, org_id=None, actor_user_id=user.id, action="auth.password_reset")
    await session.commit()
    return {"ok": True}


class PasswordChangeRequest(BaseModel):
    current_password: str
    new_password: str = Field(min_length=8, max_length=200)


@router.post("/auth/password/change")
async def auth_password_change(
    request: Request,
    payload: PasswordChangeRequest,
    ctx: AuthContext = Depends(get_auth_context),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    user = await session.get(User, ctx.user.id, with_for_update=True, populate_existing=True)
    if user is None or not user.password_hash:
        raise HTTPException(status_code=400, detail="Пароль не задан")
    if not verify_password(payload.current_password, user.password_hash):
        raise HTTPException(status_code=400, detail="Текущий пароль неверен")
    try:
        from app.core.auth_policy import validate_password_strength

        validate_password_strength(payload.new_password, email=user.email)
    except PasswordPolicyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    token, _source = extract_session_token(request)
    current = await get_session_by_token(session, token) if token else None
    user.password_hash = hash_password(payload.new_password)
    await session.execute(update(AuthOtp).where(AuthOtp.user_id == user.id).values(digest=None))
    revoked = await revoke_all_user_sessions(
        session, user.id, exclude_session_id=current.id if current else None
    )
    await audit(
        session,
        org_id=ctx.org.id if ctx.org else None,
        actor_user_id=user.id,
        action="auth.password_change",
        details={"revoked_sessions": revoked},
    )
    await session.commit()
    return {"ok": True, "revoked_sessions": revoked}


class SelectOrganizationRequest(BaseModel):
    org_id: int


class TelegramLinkStatusRequest(BaseModel):
    code: str


async def _panel_organizations_payload(session: AsyncSession, user: User) -> dict[str, Any]:
    choices = await panel_access.panel_organizations(session, user)
    active = panel_access.selected(user, choices)
    return {
        "active_org_id": active.org.id if active.org else None,
        "organizations": [
            {
                "id": ctx.org.id,
                "name": ctx.org.name,
                "slug": ctx.org.slug,
                "status": ctx.org.status,
                "is_demo": bool(ctx.org.is_demo),
                "is_active": ctx is active,
                **ctx.capabilities(),
                **(
                    {}
                    if ctx.scoped
                    else {"plan": ctx.org.plan, "shadow_mode": bool(ctx.org.shadow_mode)}
                ),
            }
            for ctx in choices.values()
            if ctx.org is not None
        ],
    }


@router.get("/organizations")
async def panel_organizations(
    ctx: AuthContext = Depends(get_auth_context),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    return await _panel_organizations_payload(session, ctx.user)


class CreateOrganizationRequest(BaseModel):
    name: str


@router.post("/organizations")
async def panel_create_organization(
    payload: CreateOrganizationRequest,
    ctx: AuthContext = Depends(get_auth_context),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    name = (payload.name or "").strip()
    if not 1 <= len(name) <= 100:
        raise HTTPException(status_code=400, detail="Название организации: 1..100 символов")
    if ctx.org is not None and ctx.org.is_demo:
        raise HTTPException(
            status_code=403, detail="Демо-организация не может создавать организации"
        )
    org = await create_organization(session, ctx.user, name, source="web")
    ctx.user.active_org_id = org.id
    await session.flush()
    await audit(
        session,
        org_id=org.id,
        actor_user_id=ctx.user.id,
        action="panel.org_create",
        details={"org_id": org.id, "status": org.status},
    )
    result = await _panel_organizations_payload(session, ctx.user)
    await session.commit()
    return {**result, "org": org_public_payload(org)}


@router.post("/organizations/select")
async def panel_select_organization(
    payload: SelectOrganizationRequest,
    ctx: AuthContext = Depends(get_auth_context),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    choice = (await panel_access.panel_organizations(session, ctx.user)).get(payload.org_id)
    org = choice.org if choice else None
    if org is None:
        raise HTTPException(status_code=404, detail="Организация не найдена")
    ctx.user.active_org_id = org.id
    await session.flush()
    await audit(
        session,
        org_id=org.id,
        actor_user_id=ctx.user.id,
        action="panel.org_select",
        details={"org_id": org.id},
    )
    result = await _panel_organizations_payload(session, ctx.user)
    await session.commit()
    return result


def _require_org_owner(ctx: AuthContext) -> None:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    if not ctx.owner and not user_is_superadmin(ctx.user):
        raise HTTPException(status_code=403, detail="Требуется роль владельца организации")


def _require_org_admin(ctx: AuthContext) -> None:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    if not ctx.full_access and ctx.role != "admin" and not user_is_superadmin(ctx.user):
        raise HTTPException(status_code=403, detail="Требуется роль владельца или администратора")


class OrganizationPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    incident_retention_days: int | None = Field(default=None, ge=1, le=365)
    shadow_mode: bool | None = None
    digest_enabled: bool | None = None


@router.patch("/organization")
async def panel_patch_organization(
    payload: OrganizationPatch,
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _require_org_admin(ctx)
    assert ctx.org is not None
    org = await session.get(Organization, ctx.org.id)
    if org is None or org.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Организация не найдена")
    changed: list[str] = []
    if payload.name is not None:
        org.name = payload.name.strip()
        changed.append("name")
    if payload.incident_retention_days is not None:
        org.incident_retention_days = payload.incident_retention_days
        changed.append("incident_retention_days")
    if payload.shadow_mode is not None:
        org.shadow_mode = bool(payload.shadow_mode)
        changed.append("shadow_mode")
    if payload.digest_enabled is not None:
        org.digest_enabled = bool(payload.digest_enabled)
        changed.append("digest_enabled")
    await audit(
        session,
        org_id=org.id,
        actor_user_id=ctx.user.id,
        action="panel.org_patch",
        details={"changed": changed},
    )
    await session.commit()
    return org_public_payload(org) | {
        "plan": org.plan,
        "shadow_mode": bool(org.shadow_mode),
        "digest_enabled": bool(org.digest_enabled),
    }


class OrganizationDeleteRequest(BaseModel):
    confirmation: str = ""


@router.delete("/organization")
async def panel_delete_organization(
    payload: OrganizationDeleteRequest,
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _require_org_owner(ctx)
    assert ctx.org is not None
    if ctx.org.is_demo:
        raise HTTPException(status_code=403, detail="Демо-организация не удаляется вручную")
    if payload.confirmation.strip().upper() != ctx.org.name.strip().upper():
        raise HTTPException(
            status_code=400, detail="Подтвердите удаление: укажите название организации"
        )
    org = await session.get(Organization, ctx.org.id)
    if org is None:
        raise HTTPException(status_code=404, detail="Организация не найдена")
    org.deleted_at = datetime.now(UTC)
    webhooks = list(
        (await session.execute(select(Webhook).where(Webhook.org_id == org.id))).scalars().all()
    )
    for hook in webhooks:
        hook.enabled = False
    keys = list(
        (await session.execute(select(ApiKey).where(ApiKey.org_id == org.id))).scalars().all()
    )
    now = datetime.now(UTC)
    for key in keys:
        key.revoked_at = now
    if ctx.user.active_org_id == org.id:
        ctx.user.active_org_id = None
    await audit(
        session,
        org_id=None,
        actor_user_id=ctx.user.id,
        action="panel.org_delete",
        details={"org_id": org.id, "name": org.name},
    )
    await session.commit()
    return {"ok": True, "deleted_org_id": org.id}


class TransferOwnerRequest(BaseModel):
    user_id: int | None = None
    email: str | None = None


@router.post("/organization/transfer-owner")
async def panel_transfer_owner(
    payload: TransferOwnerRequest,
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _require_org_owner(ctx)
    assert ctx.org is not None
    org = await session.get(Organization, ctx.org.id)
    if org is None:
        raise HTTPException(status_code=404, detail="Организация не найдена")
    target: User | None = None
    membership: Membership | None = None
    if payload.user_id is not None:
        membership = (
            await session.execute(
                select(Membership).where(
                    Membership.org_id == org.id, Membership.user_id == payload.user_id
                )
            )
        ).scalar_one_or_none()
        target = await session.get(User, payload.user_id)
    elif payload.email:
        target = (
            await session.execute(select(User).where(User.email == payload.email.strip().lower()))
        ).scalar_one_or_none()
        if target is not None:
            membership = (
                await session.execute(
                    select(Membership).where(
                        Membership.org_id == org.id, Membership.user_id == target.id
                    )
                )
            ).scalar_one_or_none()
    if target is None or membership is None:
        raise HTTPException(status_code=404, detail="Участник организации не найден")
    current_membership = (
        await session.execute(
            select(Membership).where(Membership.org_id == org.id, Membership.user_id == ctx.user.id)
        )
    ).scalar_one_or_none()
    if current_membership is not None and current_membership.user_id != target.id:
        current_membership.role = "admin"
    membership.role = "owner"
    if org.owner_user_id != target.id:
        await session.execute(
            update(ChatRank)
            .where(ChatRank.chat_id.in_(select(Chat.id).where(Chat.org_id == org.id)))
            .values(panel_owner_id=None, panel_rank=None)
        )
    org.owner_user_id = target.id
    await audit(
        session,
        org_id=org.id,
        actor_user_id=ctx.user.id,
        action="panel.org_transfer_owner",
        details={"from_user_id": ctx.user.id, "to_user_id": target.id},
    )
    await session.commit()
    return {"ok": True, "owner_user_id": target.id, "owner_email": target.email}


@router.get("/organization/members")
async def panel_list_members(
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    rows = list(
        (
            await session.execute(
                select(Membership, User)
                .join(User, User.id == Membership.user_id)
                .where(Membership.org_id == ctx.org.id)
                .order_by(Membership.id)
            )
        ).all()
    )
    return {
        "items": [
            {
                "user_id": user.id,
                "email": user.email,
                "name": user.name,
                "telegram_id": user.telegram_id,
                "role": membership.role,
                "is_owner": user.id == ctx.org.owner_user_id,
            }
            for membership, user in rows
        ]
    }


class MemberRolePatch(BaseModel):
    role: str = Field(pattern="^(owner|admin|viewer)$")


@router.patch("/organization/members/{user_id}")
async def panel_update_member_role(
    user_id: int,
    payload: MemberRolePatch,
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if not ctx.full_access or payload.role == "owner":
        _require_org_owner(ctx)
    assert ctx.org is not None
    row = (
        await session.execute(
            select(Membership).where(Membership.org_id == ctx.org.id, Membership.user_id == user_id)
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Участник не найден")
    if row.role == "owner" and payload.role != "owner":
        _require_org_owner(ctx)
        owners = int(
            (
                await session.execute(
                    select(func.count())
                    .select_from(Membership)
                    .where(Membership.org_id == ctx.org.id, Membership.role == "owner")
                )
            ).scalar_one()
        )
        if owners <= 1:
            raise HTTPException(status_code=409, detail="Нельзя снять последнего владельца")
    row.role = payload.role
    if payload.role == "owner":
        org = await session.get(Organization, ctx.org.id)
        if org is not None:
            if org.owner_user_id != user_id:
                await session.execute(
                    update(ChatRank)
                    .where(ChatRank.chat_id.in_(select(Chat.id).where(Chat.org_id == org.id)))
                    .values(panel_owner_id=None, panel_rank=None)
                )
            org.owner_user_id = user_id
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="panel.member_role_update",
        details={"user_id": user_id, "role": payload.role},
    )
    await session.commit()
    return {"ok": True, "user_id": user_id, "role": row.role}


@router.delete("/organization/members/{user_id}")
async def panel_remove_member(
    user_id: int,
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _require_org_admin(ctx)
    assert ctx.org is not None
    row = (
        await session.execute(
            select(Membership).where(Membership.org_id == ctx.org.id, Membership.user_id == user_id)
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Участник не найден")
    if row.role == "owner":
        raise HTTPException(status_code=409, detail="Сначала передайте владение организацией")
    target = await session.get(User, user_id)
    if target is not None and target.active_org_id == ctx.org.id:
        target.active_org_id = None
    await session.delete(row)
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="panel.member_remove",
        details={"user_id": user_id},
    )
    await session.commit()
    return {"ok": True}


class InvitationCreateRequest(BaseModel):
    email: str | None = Field(default=None, max_length=320)
    role: str = Field(default="viewer", pattern="^(owner|admin|viewer)$")
    note: str = Field(default="", max_length=300)
    ttl_days: int | None = Field(default=None, ge=1, le=90)


@router.post("/invitations")
async def panel_create_invitation(
    payload: InvitationCreateRequest,
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _require_org_admin(ctx)
    if payload.role == "owner":
        _require_org_owner(ctx)
    assert ctx.org is not None
    row, raw = await create_invitation(
        session,
        kind="member",
        org_id=ctx.org.id,
        email=payload.email,
        role=payload.role,
        created_by_user_id=ctx.user.id,
        ttl_days=payload.ttl_days,
        note=payload.note,
    )
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="invitation.create",
        details={"invitation_id": row.id, "role": row.role, "kind": row.kind},
    )
    await session.commit()
    data = invitation_dict(row, include_token=raw)
    data["accept_url"] = f"{get_settings().public_link_base.rstrip('/')}/invite?token={raw}"
    return data


@router.get("/invitations")
async def panel_list_invitations(
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    rows = list(
        (
            await session.execute(
                select(Invitation)
                .where(Invitation.org_id == ctx.org.id, Invitation.kind == "member")
                .order_by(Invitation.id.desc())
                .limit(200)
            )
        )
        .scalars()
        .all()
    )
    now = datetime.now(UTC)
    return {
        "items": [
            invitation_dict(row)
            | {
                "expired": row.expires_at <= now,
                "active": row.accepted_at is None
                and row.revoked_at is None
                and row.expires_at > now,
            }
            for row in rows
        ]
    }


@router.delete("/invitations/{invitation_id}")
async def panel_revoke_invitation(
    invitation_id: int,
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _require_org_admin(ctx)
    assert ctx.org is not None
    row = await session.get(Invitation, invitation_id)
    if row is None or row.org_id != ctx.org.id:
        raise HTTPException(status_code=404, detail="Приглашение не найдено")
    row.revoked_at = datetime.now(UTC)
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="invitation.revoke",
        details={"invitation_id": row.id},
    )
    await session.commit()
    return {"ok": True}


class InvitationAcceptRequest(BaseModel):
    token: str = Field(min_length=4, max_length=256)


@router.post("/invitations/accept")
async def panel_accept_invitation(
    payload: InvitationAcceptRequest,
    ctx: AuthContext = Depends(get_auth_context),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    try:
        org = await accept_member_invitation(session, payload.token, ctx.user)
    except InvitationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await audit(
        session,
        org_id=org.id,
        actor_user_id=ctx.user.id,
        action="invitation.accept",
    )
    await session.commit()
    return {"ok": True, "org": org_public_payload(org), "org_id": org.id}


async def _onboarding_payload(session: AsyncSession, ctx: AuthContext) -> dict[str, Any]:
    assert ctx.org is not None
    org = ctx.org
    chats_count = int(
        (
            await session.execute(
                select(func.count()).select_from(Chat).where(Chat.org_id == org.id)
            )
        ).scalar_one()
    )
    messages_total = int(
        (
            await session.execute(
                select(func.coalesce(func.sum(ChatDailyStat.messages_total), 0)).where(
                    ChatDailyStat.org_id == org.id
                )
            )
        ).scalar_one()
    )
    policy_versions = int(
        (
            await session.execute(
                select(func.count())
                .select_from(PolicyVersion)
                .where(PolicyVersion.org_id == org.id)
            )
        ).scalar_one()
    )
    llm_cfg = await get_llm_config(session, org.id)
    steps = [
        {
            "key": "email_verified",
            "title": "Подтвердите email",
            "done": ctx.user.email is None or ctx.user.email_verified_at is not None,
        },
        {
            "key": "telegram",
            "title": "Привяжите Telegram",
            "done": org.is_demo or (ctx.user.telegram_id or 0) > 0,
        },
        {
            "key": "approved",
            "title": "Одобрение организации",
            "done": org.status == "approved" or org.is_demo,
        },
        {
            "key": "chat",
            "title": "Подключите чат",
            "done": chats_count > 0,
        },
        {
            "key": "policy",
            "title": "Настройте правила и пороги",
            "done": chats_count > 0 and (policy_versions > chats_count or chats_count > 0),
        },
        {
            "key": "test_event",
            "title": "Получите первое событие",
            "done": messages_total > 0,
        },
        {
            "key": "llm",
            "title": "Настройте LLM (опционально)",
            "done": bool(llm_cfg.enabled and llm_cfg.api_key),
        },
    ]
    done_count = sum(1 for step in steps if step["done"])
    next_step = next((step for step in steps if not step["done"]), None)
    return {
        "org_id": org.id,
        "steps": steps,
        "completed": done_count,
        "total": len(steps),
        "percent": round(done_count * 100 / len(steps)),
        "next_step": next_step,
    }


@router.get("/onboarding")
@router.get("/onboarding/progress")
async def panel_onboarding(
    ctx: AuthContext = Depends(get_onboarding_context),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if not onboarding_complete(ctx):
        steps = [
            {
                "key": "email_verified",
                "title": "Подтвердите email",
                "done": ctx.user.email is None or ctx.user.email_verified_at is not None,
            },
            {
                "key": "telegram",
                "title": "Привяжите Telegram",
                "done": (ctx.user.telegram_id or 0) > 0,
            },
        ]
        completed = sum(1 for step in steps if step["done"])
        return {
            "org_id": ctx.org.id if ctx.org else None,
            "steps": steps,
            "completed": completed,
            "total": 2,
            "percent": completed * 50,
            "next_step": next(step for step in steps if not step["done"]),
        }
    if ctx.org is None or ctx.scoped or (not ctx.org.is_demo and ctx.org.status != "approved"):
        raise HTTPException(403, "Нужна одобренная организация")
    return await _onboarding_payload(session, ctx)


@router.get("/diagnostics/bot")
async def panel_bot_diagnostics(
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    org = await session.get(Organization, ctx.org.id)
    if org is None:
        raise HTTPException(status_code=404, detail="Организация не найдена")
    return await org_diagnostics(session, org)


@router.get("/chats/{chat_id}/diagnostics")
async def panel_chat_diagnostics(
    chat_id: int,
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    chat = await _owned_chat(session, ctx, chat_id)
    return await chat_diagnostics(session, chat)


@router.get("/chats/{chat_id}/analyst")
async def panel_chat_analyst(
    chat_id: int,
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _require_org_admin(ctx)
    chat = await _owned_chat(session, ctx, chat_id)
    assert ctx.org is not None
    return await chat_analyst(session, ctx.org, chat.id)


@router.post("/chats/{chat_id}/analyst")
async def panel_ask_analyst(
    chat_id: int,
    payload: AnalystQuestion,
    request: Request,
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _require_org_admin(ctx)
    chat = await _owned_chat(session, ctx, chat_id)
    assert ctx.org is not None
    await rate_limit(request, 10, identity=f"analyst:{ctx.org.id}:{ctx.user.id}")
    return await chat_analyst(session, ctx.org, chat.id, payload.question)


@router.get("/usage")
async def panel_usage(
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    org = await session.get(Organization, ctx.org.id)
    if org is None:
        raise HTTPException(status_code=404, detail="Организация не найдена")
    data = await org_usage_summary(session, org)
    data["plans"] = await get_plans_config(session)
    return data


class PlanUpdateRequest(BaseModel):
    plan: str
    org_id: int | None = None


@router.put("/billing/plan")
async def panel_set_plan(
    payload: PlanUpdateRequest,
    ctx: AuthContext = Depends(get_auth_context),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    is_super = user_is_superadmin(ctx.user)
    if not is_super:
        require_approved(ctx.org)
        if not ctx.full_access:
            raise HTTPException(403, "Требуется владелец или ранг 5")
    org: Organization | None = None
    if payload.org_id is not None:
        if not is_super and (ctx.org is None or ctx.org.id != payload.org_id):
            raise HTTPException(status_code=403, detail="Недостаточно прав")
        org = await session.get(Organization, payload.org_id)
    elif ctx.org is not None:
        org = await session.get(Organization, ctx.org.id)
    else:
        raise HTTPException(status_code=403, detail="Нет организации")
    if org is None or org.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Организация не найдена")
    try:
        key = normalize_plan(payload.plan)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if key != "trial" and not is_super and org.plan != "trial":
        raise HTTPException(
            status_code=403,
            detail="Смена тарифа доступна суперадмину; Trial активируется владельцем",
        )
    result = await set_org_plan(session, org, key)
    await audit(
        session,
        org_id=org.id,
        actor_user_id=ctx.user.id,
        action="billing.plan_update",
        details={"plan": key, "limits": result["limits"]},
    )
    await session.commit()
    summary = await org_usage_summary(session, org)
    return {"plan": key, "limits": result["limits"], "usage": summary}


@router.get("/digests/latest")
async def panel_digest_latest(
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    row = await latest_digest(session, ctx.org.id)
    if row is None:
        return {"digest": None}
    return {
        "digest": {
            "id": row.id,
            "period_start": row.period_start.isoformat(),
            "period_end": row.period_end.isoformat(),
            "payload": row.payload,
            "created_at": row.created_at.isoformat(),
        }
    }


@router.post("/digests/generate")
async def panel_digest_generate(
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    org = await session.get(Organization, ctx.org.id)
    if org is None:
        raise HTTPException(status_code=404, detail="Организация не найдена")
    run = await build_org_digest(session, org)
    await audit(
        session,
        org_id=org.id,
        actor_user_id=ctx.user.id,
        action="digest.generate",
        details={"digest_id": run.id},
    )
    await session.commit()
    return {
        "digest": {
            "id": run.id,
            "period_start": run.period_start.isoformat(),
            "period_end": run.period_end.isoformat(),
            "payload": run.payload,
            "created_at": run.created_at.isoformat(),
        }
    }


@router.get("/digests")
async def panel_digests_list(
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    from app.models.entities import DigestRun

    rows = list(
        (
            await session.execute(
                select(DigestRun)
                .where(DigestRun.org_id == ctx.org.id)
                .order_by(DigestRun.id.desc())
                .limit(50)
            )
        )
        .scalars()
        .all()
    )
    return {
        "items": [
            {
                "id": row.id,
                "period_start": row.period_start.isoformat(),
                "period_end": row.period_end.isoformat(),
                "payload": row.payload,
                "created_at": row.created_at.isoformat(),
            }
            for row in rows
        ]
    }


@router.get("/trainer/scenarios")
async def panel_trainer_scenarios(
    ctx: AuthContext = Depends(require_org),
) -> dict[str, Any]:
    _ = ctx
    return {"items": trainer_list_scenarios()}


class TrainerAnswerRequest(BaseModel):
    scenario_id: str = Field(max_length=64)
    answer: str = Field(pattern="^(safe|malicious)$")


@router.post("/trainer/answer")
async def panel_trainer_answer(
    payload: TrainerAnswerRequest,
    ctx: AuthContext = Depends(require_org),
) -> dict[str, Any]:
    _ = ctx
    try:
        return trainer_check_answer(payload.scenario_id, payload.answer)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="Сценарий не найден") from exc


@router.get("/chats/{chat_id}/policies/export")
async def panel_export_policy(
    chat_id: int,
    ctx: AuthContext = Depends(require_policy),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    chat = await _owned_chat(session, ctx, chat_id)
    document = export_policy_document(chat, ensure_settings(chat))
    document["config"] = _policy_view(ctx, document["config"])
    return document


@router.post("/chats/{chat_id}/policies/import")
async def panel_import_policy(
    chat_id: int,
    document: dict[str, Any],
    ctx: AuthContext = Depends(require_policy_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    chat = await _owned_chat(session, ctx, chat_id, lock=True)
    config = document.get("config")
    if (
        ctx.scoped
        and isinstance(config, dict)
        and config.keys() & {"admins", "lols_api_key", "clear_lols_api_key"}
    ):
        raise HTTPException(403, "Нельзя менять администраторов или ключи")
    st = ensure_settings(chat)
    try:
        version = await import_policy_document(
            session,
            chat,
            st,
            document,
            created_by_user_id=ctx.user.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await audit(
        session,
        org_id=ctx.org.id if ctx.org else chat.org_id,
        actor_user_id=ctx.user.id,
        action="policy.import",
        details={
            "chat_id": chat.id,
            "version": version.version if version else chat.policy_version,
        },
    )
    await session.commit()
    return {
        "ok": True,
        "policy_version": chat.policy_version,
        "version_id": version.id if version else None,
        "config": _policy_view(ctx, export_policy_document(chat, st)["config"]),
    }


class PolicyRollbackRequest(BaseModel):
    version_id: int | None = None
    version: int | None = None


@router.post("/chats/{chat_id}/policies/rollback")
async def panel_rollback_policy(
    chat_id: int,
    payload: PolicyRollbackRequest,
    ctx: AuthContext = Depends(require_policy_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    chat = await _owned_chat(session, ctx, chat_id, lock=True)
    st = ensure_settings(chat)
    try:
        new_version = await rollback_policy_version(
            session,
            chat,
            st,
            version_id=payload.version_id,
            target_version=payload.version,
            preserve_admins=ctx.scoped,
            created_by_user_id=ctx.user.id,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await audit(
        session,
        org_id=ctx.org.id if ctx.org else chat.org_id,
        actor_user_id=ctx.user.id,
        action="policy.rollback",
        details={
            "chat_id": chat.id,
            "target_version_id": payload.version_id,
            "target_version": payload.version,
            "new_version": new_version.version,
        },
    )
    await session.commit()
    return {
        "ok": True,
        "policy_version": chat.policy_version,
        "version_id": new_version.id,
        "config": _policy_view(ctx, export_policy_document(chat, st)["config"]),
    }


@router.post("/superadmin/invites")
async def superadmin_create_invite(
    payload: InvitationCreateRequest,
    ctx: AuthContext = Depends(require_superadmin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    row, raw = await create_invitation(
        session,
        kind="org_approval",
        created_by_user_id=ctx.user.id,
        ttl_days=payload.ttl_days,
        note=payload.note,
    )
    await audit(
        session,
        org_id=None,
        actor_user_id=ctx.user.id,
        action="superadmin.invite_create",
        details={"invitation_id": row.id, "kind": "org_approval"},
    )
    await session.commit()
    data = invitation_dict(row, include_token=raw)
    data["accept_url"] = f"{get_settings().public_link_base.rstrip('/')}/register?invite={raw}"
    return data


@router.get("/superadmin/metrics")
async def superadmin_metrics(
    ctx: AuthContext = Depends(require_superadmin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _ = ctx
    from app.services.metrics_service import snapshot as metrics_snapshot

    return await metrics_snapshot(session)


@router.get("/superadmin/invites")
async def superadmin_list_invites(
    ctx: AuthContext = Depends(require_superadmin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _ = ctx
    rows = list(
        (
            await session.execute(
                select(Invitation)
                .where(Invitation.kind.in_(("org_approval", "member")))
                .order_by(Invitation.id.desc())
                .limit(300)
            )
        )
        .scalars()
        .all()
    )
    now = datetime.now(UTC)
    return {
        "items": [
            invitation_dict(row)
            | {
                "expired": row.expires_at <= now,
                "active": row.accepted_at is None
                and row.revoked_at is None
                and row.expires_at > now,
            }
            for row in rows
        ]
    }


@router.delete("/superadmin/invites/{invitation_id}")
async def superadmin_revoke_invite(
    invitation_id: int,
    ctx: AuthContext = Depends(require_superadmin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    row = await session.get(Invitation, invitation_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Приглашение не найдено")
    row.revoked_at = datetime.now(UTC)
    await audit(
        session,
        org_id=None,
        actor_user_id=ctx.user.id,
        action="superadmin.invite_revoke",
        details={"invitation_id": row.id},
    )
    await session.commit()
    return {"ok": True}


@router.post("/telegram/link-code")
async def panel_telegram_link_code(
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    if ctx.org.is_demo:
        raise HTTPException(status_code=403, detail="Демо-организация не может подключать чаты")
    settings = get_settings()
    bot_username = settings.telegram_moderator_bot_username.lstrip("@")
    code = await issue_token(
        session, kind="chat_link", org_id=ctx.org.id, ttl_seconds=900, short=True
    )
    deep_link = f"https://t.me/{bot_username}?startgroup=true" if bot_username else None
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="panel.chat_link_code",
        details={"expires_in": 900},
    )
    await session.commit()
    return {
        "code": code,
        "expires_in": 900,
        "deep_link": deep_link,
        "command_hint": f"/link {code}",
        "moderator_bot_username": bot_username or None,
    }


@router.post("/telegram/link-status")
async def panel_telegram_link_status(
    payload: TelegramLinkStatusRequest,
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    code = payload.code.strip().upper()
    if not code:
        raise HTTPException(status_code=400, detail="Укажите код привязки")
    token = (
        await session.execute(
            select(AuthToken).where(
                AuthToken.token_hash == hash_token(code),
                AuthToken.kind == "chat_link",
                AuthToken.org_id == ctx.org.id,
            )
        )
    ).scalar_one_or_none()
    if token is None:
        raise HTTPException(status_code=404, detail="Код привязки не найден")
    used = token.used_at is not None
    expired = token.expires_at <= datetime.now(UTC)
    chats_count = int(
        (
            await session.execute(
                select(func.count()).select_from(Chat).where(Chat.org_id == ctx.org.id)
            )
        ).scalar_one()
    )
    return {
        "used": used,
        "expired": expired and not used,
        "conflict": not used and not expired and bool((token.payload or {}).get("conflict")),
        "chats_count": chats_count,
    }


@router.get("/me")
async def me(
    ctx: AuthContext = Depends(get_onboarding_context), session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    chats_count = 0
    recent_chats: list[dict[str, Any]] = []
    complete = onboarding_complete(ctx)
    if complete and ctx.scoped:
        chats_count = len(ctx.ranks)
    elif complete and ctx.org is not None and ctx.owner and ctx.org.status == "approved":
        rows = await session.execute(
            select(Chat.id, Chat.platform, Chat.title, func.count().over())
            .where(Chat.org_id == ctx.org.id)
            .order_by(Chat.id.desc())
            .limit(5)
        )
        for chat_id, platform, title, total in rows:
            chats_count = int(total)
            recent_chats.append({"id": chat_id, "platform": platform, "title": title})
    elif complete and ctx.org is not None:
        chats_count = int(
            (
                await session.execute(
                    select(func.count()).select_from(Chat).where(Chat.org_id == ctx.org.id)
                )
            ).scalar_one()
        )
    return {
        "onboarding_complete": complete,
        "user": {
            "id": ctx.user.id,
            "email": ctx.user.email,
            "name": ctx.user.name,
            "telegram_id": ctx.user.telegram_id,
            "telegram_username": ctx.user.telegram_username,
            "telegram_verified": (ctx.user.telegram_id or 0) > 0,
            "email_verified": ctx.user.email_verified_at is not None,
            "is_superadmin": user_is_superadmin(ctx.user),
            "totp_enabled": bool(ctx.user.totp_enabled),
        },
        "org": (
            {
                "id": ctx.org.id,
                "name": ctx.org.name,
                "slug": ctx.org.slug,
                "status": ctx.org.status,
                "is_demo": bool(ctx.org.is_demo),
            }
            if ctx.org
            else None
        ),
        **ctx.capabilities(),
        "brand": await get_brand_name(session),
        "chats_count": chats_count,
        "recent_chats": recent_chats,
        "public_url": get_settings().public_link_base,
    }


async def _owned_chat(
    session: AsyncSession, ctx: AuthContext, chat_id: int, *, lock: bool = False
) -> Chat:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    stmt = (
        select(Chat)
        .options(selectinload(Chat.settings))
        .where(Chat.id == chat_id, Chat.org_id == ctx.org.id)
    )
    if lock:
        stmt = stmt.with_for_update()
    chat = (await session.execute(stmt)).scalar_one_or_none()
    if chat is None or chat.org_id != ctx.org.id or (ctx.scoped and chat.id not in ctx.ranks):
        raise HTTPException(status_code=404, detail="Чат не найден")
    ensure_settings(chat)
    return chat


def _policy_view(ctx: AuthContext, config: dict[str, Any]) -> dict[str, Any]:
    if not ctx.scoped:
        return config
    return {k: v for k, v in config.items() if k not in {"admins", "lols_api_key_configured"}}


def _chat_dict(chat: Chat, ctx: AuthContext) -> dict[str, Any]:
    st = ensure_settings(chat)
    data: dict[str, Any] = {
        "panel_rank": ctx.chat_rank(chat.id),
        "id": chat.id,
        "platform": chat.platform,
        "external_id": chat.external_id,
        "title": chat.title,
        "mode": chat.mode,
        "shadow_mode": bool(chat.shadow_mode),
        "status": chat.status,
        "network_id": chat.network_id,
        "log_chat_id": chat.log_chat_id,
        "policy_version": chat.policy_version,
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
            "content_filters": st.content_filters,
            "face_control": st.face_control,
            "join_requests": st.join_requests,
            "advanced": validate_advanced(st.advanced or {}),
            "lols_api_key_configured": bool(st.lols_api_key_enc),
            "ro_until": st.ro_until.isoformat() if st.ro_until else None,
        },
    }
    if ctx.scoped:
        data.pop("network_id")
        data.pop("log_chat_id")
        data["settings"] = (
            _policy_view(ctx, data["settings"]) if ctx.chat_rank(chat.id) >= 3 else {}
        )
    return data


@router.get("/chats")
async def list_chats(
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    cursor: str | None = Query(default=None),
    ctx: AuthContext = Depends(require_chat_access),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    try:
        cursor_id = decode_cursor_int(cursor)
    except CursorError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    filters = [Chat.org_id == ctx.org.id]
    if ctx.scoped:
        filters.append(Chat.id.in_(ctx.ranks.keys()))
    total = int(
        (await session.execute(select(func.count()).select_from(Chat).where(*filters))).scalar_one()
    )
    stmt = select(Chat).options(selectinload(Chat.settings)).where(*filters)
    if cursor_id is not None:
        stmt = stmt.where(Chat.id > cursor_id)
    elif offset:
        stmt = stmt.offset(offset)
    rows = list((await session.execute(stmt.order_by(Chat.id).limit(limit + 1))).scalars().all())
    has_more = len(rows) > limit
    chats = rows[:limit]
    next_cursor = encode_cursor({"id": chats[-1].id}) if has_more and chats else None
    return {
        "items": [_chat_dict(chat, ctx) for chat in chats],
        "total": total,
        "next_cursor": next_cursor,
        "has_more": has_more,
    }


@router.post("/chats/{chat_id}/unlink")
async def panel_unlink_chat(
    chat_id: int, ctx: AuthContext = Depends(require_org), session: AsyncSession = Depends(get_db)
) -> dict[str, bool]:
    if (
        ctx.org is None
        or ctx.org.is_demo
        or ctx.role != "owner"
        or ctx.org.owner_user_id != ctx.user.id
    ):
        raise HTTPException(403, "Требуется владелец организации")
    chat = await _owned_chat(session, ctx, chat_id)
    if not telegram_group(chat.platform, chat.external_id):
        raise HTTPException(400, "Можно отключить только группу Telegram")
    await unlink_group(
        session, chat.external_id, expected_chat_id=chat.id, actor_user_id=ctx.user.id
    )
    await session.commit()
    return {"ok": True}


@router.get("/chats/{chat_id}")
async def get_chat(
    chat_id: int,
    ctx: AuthContext = Depends(require_chat_access),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    chat = await _owned_chat(session, ctx, chat_id)
    return _chat_dict(chat, ctx)


def _sandbox_chat(ctx: AuthContext, chat: Chat) -> bool:
    return bool(
        ctx.org
        and ctx.org.is_demo
        and ctx.org.status == "demo"
        and ctx.org.owner_user_id == ctx.user.id
        and ctx.role == "owner"
        and chat.org_id == ctx.org.id
        and chat.external_id.startswith(f"demo-{ctx.org.id}-")
    )


async def _staff_chat(
    chat_id: int,
    ctx: AuthContext = Depends(require_policy),
    session: AsyncSession = Depends(get_db),
) -> Chat:
    if ctx.org is None or ctx.role not in {"owner", "admin", "chat_moderator"}:
        raise HTTPException(
            status_code=403, detail="Требуется владелец или администратор организации"
        )
    chat = await session.scalar(
        select(Chat).where(Chat.id == chat_id, Chat.org_id == ctx.org.id, Chat.status == "active")
    )
    if chat is None:
        raise HTTPException(status_code=404, detail="Активный чат не найден")
    if ctx.org.is_demo and not _sandbox_chat(ctx, chat):
        raise HTTPException(status_code=403, detail="Недоступно вне песочницы")
    return chat


@router.get("/chats/{chat_id}/staff")
async def panel_chat_staff(
    chat: Chat = Depends(_staff_chat),
    session: AsyncSession = Depends(get_db),
    ctx: AuthContext = Depends(require_chat_access),
) -> dict[str, Any]:
    assert ctx.org is not None
    rows = await session.scalars(
        select(ChatRank).where(ChatRank.chat_id == chat.id).order_by(ChatRank.platform_user_id)
    )
    return {
        "items": [
            {
                "user_id": row.platform_user_id,
                "rank": row.rank,
                "panel_access": bool(
                    row.panel_owner_id
                    and row.panel_owner_id == ctx.org.owner_user_id
                    and row.panel_rank == row.rank
                ),
            }
            for row in rows
        ]
    }


class PanelGrant(BaseModel):
    enabled: bool = Field(strict=True)
    expected_rank: str | None = Field(default=None, max_length=20)


@router.put("/chats/{chat_id}/staff/{user_id}/panel-access")
async def panel_grant_access(
    user_id: str,
    payload: PanelGrant,
    chat: Chat = Depends(_staff_chat),
    ctx: AuthContext = Depends(require_full_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, bool]:
    if not ctx.owner or str(ctx.user.telegram_id) == user_id:
        raise HTTPException(403, "Только владелец может предоставить доступ другому пользователю")
    if (
        chat.platform != "telegram"
        or not user_id.isascii()
        or not user_id.isdecimal()
        or user_id.startswith("0")
        or len(user_id) > 19
        or int(user_id) >= 2**63
    ):
        raise HTTPException(422, "Нужен корректный Telegram ID в Telegram-чате")
    row = await session.get(ChatRank, (chat.id, user_id), with_for_update=True)
    if row is None:
        raise HTTPException(404, "Сначала назначьте ранг")
    if payload.enabled and payload.expected_rank is not None and payload.expected_rank != row.rank:
        raise HTTPException(409, "Ранг изменился. Обновите список сотрудников")
    row.panel_owner_id = ctx.user.id if payload.enabled else None
    row.panel_rank = row.rank if payload.enabled else None
    await audit(
        session,
        org_id=chat.org_id,
        actor_user_id=ctx.user.id,
        action="chat.panel.grant" if payload.enabled else "chat.panel.revoke",
        details={"chat_id": chat.id, "user_id": user_id, "rank": row.rank},
    )
    await session.commit()
    return {"ok": True}


class StaffRank(BaseModel):
    rank: str = Field(pattern="^(helper|moderator|senior|admin|director)$")


async def _change_staff(
    session: AsyncSession, ctx: AuthContext, chat: Chat, user_id: str, rank: str | None
) -> dict[str, bool]:
    if chat.platform == "telegram" and not ctx.owner and ctx.org is not None:
        owner_id = await session.scalar(
            select(User.telegram_id).where(User.id == ctx.org.owner_user_id)
        )
        if owner_id and str(owner_id) == user_id:
            raise HTTPException(403, "Нельзя менять ранг владельца")
    try:
        ceiling = 6 if ctx.owner else (ctx.chat_rank(chat.id) or 4)
        await chat_staff.set_rank(
            session,
            chat,
            user_id,
            rank,
            sandbox=_sandbox_chat(ctx, chat),
            actor_id=str(ctx.user.telegram_id) if chat.platform == "telegram" else None,
            panel_ceiling=ceiling,
        )
    except PermissionError as exc:
        raise HTTPException(403, "Можно управлять только младшими рангами") from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await audit(
        session,
        org_id=chat.org_id,
        actor_user_id=ctx.user.id,
        action="chat.staff.remove" if rank is None else "chat.staff.set",
        details={"chat_id": chat.id, "user_id": user_id, "rank": rank},
    )
    await session.commit()
    return {"ok": True}


@router.put("/chats/{chat_id}/staff/{user_id}")
async def panel_set_staff(
    user_id: str,
    payload: StaffRank,
    chat: Chat = Depends(_staff_chat),
    ctx: AuthContext = Depends(require_chat_access),
    session: AsyncSession = Depends(get_db),
) -> dict[str, bool]:
    return await _change_staff(session, ctx, chat, user_id, payload.rank)


@router.delete("/chats/{chat_id}/staff/{user_id}")
async def panel_remove_staff(
    user_id: str,
    chat: Chat = Depends(_staff_chat),
    ctx: AuthContext = Depends(require_chat_access),
    session: AsyncSession = Depends(get_db),
) -> dict[str, bool]:
    return await _change_staff(session, ctx, chat, user_id, None)


@router.post("/chats/{chat_id}/copy-to-org")
async def copy_policy_to_org(
    chat_id: int,
    ctx: AuthContext = Depends(require_full_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, int]:
    if not ctx.owner or ctx.org is None:
        raise HTTPException(403, "Копировать политику может только владелец организации")
    # Lock in a stable order even when two different sources are requested.
    stmt = (
        select(Chat)
        .options(selectinload(Chat.settings))
        .where(Chat.org_id == ctx.org.id, Chat.status == "active")
        .order_by(Chat.id)
        .with_for_update()
    )
    chats = (await session.scalars(stmt)).all()
    source = next((chat for chat in chats if chat.id == chat_id), None)
    if source is None:
        raise HTTPException(404, "Активный чат не найден")
    if source.settings is None:
        raise HTTPException(409, "В исходном чате нет настроек")
    values = portable_policy(source, source.settings)
    copied = 0
    for chat in chats:
        if chat.id == source.id:
            continue
        settings = ensure_settings(chat)
        apply_policy_config(chat, settings, values)
        await bump_policy_version(session, chat, settings, created_by_user_id=ctx.user.id)
        copied += 1
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="chat.policy.copy_to_org",
        details={"chat_id": source.id, "version": source.policy_version, "copied": copied},
    )
    await session.commit()
    return {"copied": copied}


class ChatPatch(BaseModel):
    title: str | None = None
    mode: str | None = None
    shadow_mode: bool | None = None
    log_chat_id: str | None = None
    network_id: int | None = None
    settings: dict[str, Any] = Field(default_factory=dict)
    lols_api_key: str | None = None
    clear_lols_api_key: bool | None = None


@router.patch("/chats/{chat_id}")
async def patch_chat(
    chat_id: int,
    payload: ChatPatch,
    ctx: AuthContext = Depends(require_policy_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    chat = await _owned_chat(session, ctx, chat_id, lock=True)
    if ctx.scoped and (
        payload.model_fields_set - {"mode", "shadow_mode", "settings"}
        or payload.settings.keys() & {"admins", "lols_api_key", "clear_lols_api_key"}
    ):
        raise HTTPException(403, "Разрешено изменять только правила чата")
    if (
        ctx.org is not None
        and ctx.org.is_demo
        and not (
            _sandbox_chat(ctx, chat)
            and payload.model_fields_set == {"shadow_mode"}
            and payload.shadow_mode is not None
        )
    ):
        raise HTTPException(status_code=403, detail="Демо-организация не может изменять чаты")
    st = ensure_settings(chat)
    if payload.title is not None:
        chat.title = payload.title[:300]
    policy_changed = False
    if payload.mode is not None:
        if payload.mode not in {"off", "review", "auto"}:
            raise HTTPException(status_code=400, detail="Режим: off, review или auto")
        chat.mode = payload.mode
        policy_changed = True
    if payload.shadow_mode is not None:
        chat.shadow_mode = bool(payload.shadow_mode)
    if payload.log_chat_id is not None:
        chat.log_chat_id = payload.log_chat_id or None
    if payload.network_id is not None:
        chat.network_id = payload.network_id or None
    if payload.lols_api_key is not None:
        key_value = payload.lols_api_key.strip()
        st.lols_api_key_enc = encrypt_secret(key_value) if key_value else ""
        policy_changed = True
    if payload.clear_lols_api_key:
        st.lols_api_key_enc = ""
        policy_changed = True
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
        "content_filters",
        "face_control",
        "join_requests",
        "advanced",
    }
    for key, value in payload.settings.items():
        if key == "lols_api_key":
            if isinstance(value, str):
                key_value = value.strip()
                st.lols_api_key_enc = encrypt_secret(key_value) if key_value else ""
                policy_changed = True
            continue
        if key == "clear_lols_api_key":
            if value:
                st.lols_api_key_enc = ""
                policy_changed = True
            continue
        if key not in allowed:
            continue
        if key in {"review_threshold", "block_threshold"} and (
            not isinstance(value, int) or not 0 <= value <= 100
        ):
            raise HTTPException(status_code=400, detail=f"{key}: нужно число 0..100")
        if key == "custom_rules_text" and isinstance(value, str) and len(value) > 4000:
            raise HTTPException(status_code=400, detail="Слишком длинные правила")
        if key == "content_filters":
            value = _validate_content_filters(value, dict(st.content_filters or {}))
        elif key == "face_control":
            value = _validate_face_control(value, dict(st.face_control or {}))
        elif key == "join_requests":
            value = _validate_join_requests(value, dict(st.join_requests or {}))
        elif key == "advanced":
            try:
                value = validate_advanced(value, st.advanced)
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
        setattr(st, key, value)
        policy_changed = True
    if st.review_threshold > st.block_threshold:
        raise HTTPException(
            status_code=400, detail="review_threshold не может быть больше block_threshold"
        )
    if policy_changed:
        await bump_policy_version(session, chat, st, created_by_user_id=ctx.user.id)
    audit_fields = sorted(key for key in payload.settings if key not in {"lols_api_key"})
    await audit(
        session,
        org_id=ctx.org.id if ctx.org else None,
        actor_user_id=ctx.user.id,
        action="chat.update",
        details={"chat_id": chat.id, "fields": audit_fields},
    )
    await session.commit()
    return _chat_dict(chat, ctx)


# ---------------- Заявки на вход, аудитория, массовые операции ----------------


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


@router.get("/requests")
async def list_panel_requests(
    chat_id: int | None = None,
    status: str | None = None,
    risk_min: int | None = None,
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    selected_chat: Chat | None = None
    if chat_id is not None:
        selected_chat = await _owned_chat(session, ctx, chat_id)
    filters = [JoinRequest.org_id == ctx.org.id]
    if chat_id is not None:
        filters.append(JoinRequest.chat_id == chat_id)
    if status:
        filters.append(JoinRequest.status == status)
    if risk_min is not None:
        filters.append(JoinRequest.risk_score >= risk_min)
    total = int(
        (
            await session.execute(select(func.count()).select_from(JoinRequest).where(*filters))
        ).scalar_one()
    )
    rows = list(
        (
            await session.execute(
                select(JoinRequest, Chat)
                .join(Chat, Chat.id == JoinRequest.chat_id)
                .where(*filters)
                .order_by(JoinRequest.id.desc())
                .limit(limit)
                .offset(offset)
            )
        ).all()
    )
    items = [
        {
            "id": request.id,
            "chat_id": request.chat_id,
            "external_chat_id": chat.external_id,
            "platform": request.platform,
            "user_id": request.platform_user_id,
            "username": request.username,
            "invite_link": request.invite_link,
            "risk_score": request.risk_score,
            "risk_factors": request.risk_factors,
            "status": request.status,
            "mode": request.mode,
            "created_at": _iso(request.created_at),
            "available_at": _iso(request.available_at),
            "decided_at": _iso(request.decided_at),
            "expires_at": _iso(request.expires_at),
        }
        for request, chat in rows
    ]
    payload: dict[str, Any] = {"items": items, "total": total}
    if selected_chat is not None:
        st = ensure_settings(selected_chat)
        join_cfg = {**DEFAULT_JOIN_REQUESTS, **(st.join_requests or {})}
        fc = {**DEFAULT_FACE_CONTROL, **(st.face_control or {})}
        payload["settings"] = {
            "mode": join_cfg.get("mode", "auto"),
            "delay_minutes": join_cfg.get("delay_minutes", 5),
            "medium_threshold": fc.get("medium_threshold", 40),
            "high_threshold": fc.get("high_threshold", 70),
        }
    return payload


async def _org_join_request(
    session: AsyncSession, ctx: AuthContext, request_id: int
) -> JoinRequest:
    assert ctx.org is not None
    request = await session.get(JoinRequest, request_id)
    if request is None or request.org_id != ctx.org.id:
        raise HTTPException(status_code=404, detail="Заявка не найдена")
    return request


async def _decide_request(
    session: AsyncSession,
    ctx: AuthContext,
    request_id: int,
    *,
    approve: bool,
) -> dict[str, Any]:
    assert ctx.org is not None
    if ctx.org.is_demo:
        raise HTTPException(status_code=403, detail="Демо-организация не может обрабатывать заявки")
    request = await _org_join_request(session, ctx, request_id)
    chat = await session.get(Chat, request.chat_id)
    if chat is None or chat.org_id != ctx.org.id:
        raise HTTPException(status_code=404, detail="Чат не найден")
    now = datetime.now(UTC)
    request.status = "approved" if approve else "rejected"
    request.decided_at = now
    action_type = "approve_join_request" if approve else "decline_join_request"
    execution = await enqueue_action(
        session,
        org_id=ctx.org.id,
        chat=chat,
        action_type=action_type,
        action_payload={
            "type": action_type,
            "user_id": request.platform_user_id,
            "params": {"request_id": request.id},
        },
        chat_external_id=chat.external_id,
        verdict={
            "source": "panel_request",
            "request_id": request.id,
            "actor_user_id": ctx.user.id,
            "risk_score": request.risk_score,
        },
        attempt_extra={"request_id": request.id},
    )
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="join_request.approve" if approve else "join_request.reject",
        details={"request_id": request.id, "execution_id": execution.id},
    )
    await dispatch_webhooks(
        session,
        org_id=ctx.org.id,
        event="join_request",
        payload={
            "request_id": request.id,
            "chat_id": chat.external_id,
            "user_id": request.platform_user_id,
            "status": request.status,
            "decision": "approved" if approve else "rejected",
            "risk_score": request.risk_score,
            "source": "panel",
        },
        network_id=chat.network_id,
    )
    await session.commit()
    return {
        "ok": True,
        "id": request.id,
        "status": request.status,
        "execution_id": execution.id,
    }


@router.post("/requests/{request_id}/approve")
async def approve_panel_request(
    request_id: int,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    return await _decide_request(session, ctx, request_id, approve=True)


@router.post("/requests/{request_id}/reject")
async def reject_panel_request(
    request_id: int,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    return await _decide_request(session, ctx, request_id, approve=False)


class BulkRequestsPreview(BaseModel):
    action: str
    chat_id: int | None = None
    request_ids: list[int] = Field(default_factory=list)
    invite_link: str | None = None


class BulkRequestsApply(BaseModel):
    action: str
    chat_id: int | None = None
    request_ids: list[int] = Field(default_factory=list)
    invite_link: str | None = None
    confirmation_token: str = ""


async def _bulk_select_requests(
    session: AsyncSession,
    *,
    org_id: int,
    action: str,
    chat_id: int | None,
    request_ids: list[int],
    invite_link: str | None,
    medium_threshold: int,
) -> list[JoinRequest]:
    filters = [
        JoinRequest.org_id == org_id,
        JoinRequest.status.in_(("pending", "delayed")),
    ]
    if chat_id is not None:
        filters.append(JoinRequest.chat_id == chat_id)
    if action == "approve_clean":
        filters.append(JoinRequest.risk_score < medium_threshold)
    elif action == "reject_selected":
        if not request_ids:
            return []
        filters.append(JoinRequest.id.in_(request_ids))
    elif action == "reject_by_link":
        if not invite_link:
            return []
        filters.append(JoinRequest.invite_link == invite_link)
    else:
        raise HTTPException(status_code=400, detail="Неизвестное массовое действие")
    return list((await session.execute(select(JoinRequest).where(*filters))).scalars().all())


@router.post("/requests/bulk-preview")
async def preview_bulk_requests(
    payload: BulkRequestsPreview,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    if ctx.org.is_demo:
        raise HTTPException(
            status_code=403, detail="Демо-организация не может массово менять заявки"
        )
    if payload.action not in {"approve_clean", "reject_selected", "reject_by_link"}:
        raise HTTPException(status_code=400, detail="Неизвестное массовое действие")
    selected_chat: Chat | None = None
    if payload.chat_id is not None:
        selected_chat = await _owned_chat(session, ctx, payload.chat_id)
    threshold = 40
    if selected_chat is not None:
        st = ensure_settings(selected_chat)
        fc = {**DEFAULT_FACE_CONTROL, **(st.face_control or {})}
        threshold = int(fc.get("medium_threshold", 40) or 40)
    rows = await _bulk_select_requests(
        session,
        org_id=ctx.org.id,
        action=payload.action,
        chat_id=payload.chat_id,
        request_ids=list(payload.request_ids),
        invite_link=payload.invite_link,
        medium_threshold=threshold,
    )
    ids = [row.id for row in rows]
    token = secrets.token_urlsafe(24)
    cache = get_cache()
    scoped = cache.scope(org_id=ctx.org.id)
    await scoped.set(
        f"bulk_confirm:{token}",
        {
            "action": payload.action,
            "ids": ids,
            "chat_id": payload.chat_id,
            "actor_id": ctx.user.id,
            "org_id": ctx.org.id,
        },
        120,
    )
    return {
        "confirmation_token": token,
        "expires_in": 120,
        "action": payload.action,
        "count": len(ids),
        "preview": [
            {
                "id": row.id,
                "user_id": row.platform_user_id,
                "username": row.username,
                "risk_score": row.risk_score,
                "invite_link": row.invite_link,
                "status": row.status,
            }
            for row in rows
        ],
    }


@router.post("/requests/bulk")
async def apply_bulk_requests(
    payload: BulkRequestsApply,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    if ctx.org.is_demo:
        raise HTTPException(
            status_code=403, detail="Демо-организация не может массово менять заявки"
        )
    if payload.action not in {"approve_clean", "reject_selected", "reject_by_link"}:
        raise HTTPException(status_code=400, detail="Неизвестное массовое действие")
    token = (payload.confirmation_token or "").strip()
    cache = get_cache()
    scoped = cache.scope(org_id=ctx.org.id)
    token_data = await scoped.get(f"bulk_confirm:{token}") if token else None
    if not isinstance(token_data, dict):
        raise HTTPException(status_code=400, detail="Требуется подтверждение массового действия")
    mismatch = (
        token_data.get("action") != payload.action
        or int(token_data.get("org_id") or 0) != ctx.org.id
        or int(token_data.get("actor_id") or 0) != ctx.user.id
    )
    if not mismatch:
        token_chat = token_data.get("chat_id")
        if payload.chat_id is not None and token_chat is not None and payload.chat_id != token_chat:
            mismatch = True
        if payload.chat_id is not None and token_chat is None:
            mismatch = True
    if not mismatch and payload.request_ids:
        token_ids = {int(item) for item in (token_data.get("ids") or [])}
        if {int(item) for item in payload.request_ids} != token_ids:
            mismatch = True
    if mismatch:
        raise HTTPException(status_code=400, detail="Требуется подтверждение массового действия")
    await scoped.delete(f"bulk_confirm:{token}")
    token_ids = [int(item) for item in (token_data.get("ids") or [])]
    token_chat = token_data.get("chat_id")
    threshold = 40
    if token_chat is not None:
        st_row = await session.get(ChatSettings, int(token_chat))
        if st_row is not None:
            fc = {**DEFAULT_FACE_CONTROL, **(st_row.face_control or {})}
            threshold = int(fc.get("medium_threshold", 40) or 40)
    if not token_ids:
        rows: list[JoinRequest] = []
    else:
        filters = [
            JoinRequest.org_id == ctx.org.id,
            JoinRequest.id.in_(token_ids),
            JoinRequest.status.in_(("pending", "delayed")),
        ]
        if token_chat is not None:
            filters.append(JoinRequest.chat_id == int(token_chat))
        if payload.action == "approve_clean":
            filters.append(JoinRequest.risk_score < threshold)
        if payload.action == "reject_by_link" and payload.invite_link:
            filters.append(JoinRequest.invite_link == payload.invite_link)
        rows = list((await session.execute(select(JoinRequest).where(*filters))).scalars().all())
    approve = payload.action == "approve_clean"
    now = datetime.now(UTC)
    execution_ids: list[int] = []
    for request in rows:
        request.status = "approved" if approve else "rejected"
        request.decided_at = now
        chat = await session.get(Chat, request.chat_id)
        if chat is None or chat.org_id != ctx.org.id:
            continue
        action_type = "approve_join_request" if approve else "decline_join_request"
        execution = await enqueue_action(
            session,
            org_id=ctx.org.id,
            chat=chat,
            action_type=action_type,
            action_payload={
                "type": action_type,
                "user_id": request.platform_user_id,
                "params": {"request_id": request.id},
            },
            chat_external_id=chat.external_id,
            verdict={
                "source": "panel_bulk_request",
                "action": payload.action,
                "request_id": request.id,
                "actor_user_id": ctx.user.id,
                "risk_score": request.risk_score,
            },
            attempt_extra={"request_id": request.id, "source": "panel_bulk_request"},
        )
        execution_ids.append(execution.id)
        await dispatch_webhooks(
            session,
            org_id=ctx.org.id,
            event="join_request",
            payload={
                "request_id": request.id,
                "chat_id": chat.external_id,
                "user_id": request.platform_user_id,
                "status": request.status,
                "decision": "approved" if approve else "rejected",
                "risk_score": request.risk_score,
                "source": "panel_bulk",
                "action": payload.action,
            },
            network_id=chat.network_id,
        )
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="join_request.bulk",
        details={
            "action": payload.action,
            "processed": len(rows),
            "execution_ids": execution_ids,
        },
    )
    await session.flush()
    await session.commit()
    return {"ok": True, "processed": len(rows), "execution_ids": execution_ids}


@router.get("/audience")
async def list_panel_audience(
    chat_id: int | None = None,
    days: int = Query(default=7, ge=1, le=90),
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    selected_chat: Chat | None = None
    if chat_id is not None:
        selected_chat = await _owned_chat(session, ctx, chat_id)
    since = datetime.now(UTC) - timedelta(days=days)
    filters = [AudienceEvent.org_id == ctx.org.id, AudienceEvent.joined_at >= since]
    if chat_id is not None:
        filters.append(AudienceEvent.chat_id == chat_id)
    total = int(
        (
            await session.execute(select(func.count()).select_from(AudienceEvent).where(*filters))
        ).scalar_one()
    )
    rows = list(
        (
            await session.execute(
                select(AudienceEvent)
                .where(*filters)
                .order_by(AudienceEvent.joined_at.desc(), AudienceEvent.id.desc())
                .limit(limit)
                .offset(offset)
            )
        )
        .scalars()
        .all()
    )
    threshold = 40
    if selected_chat is not None:
        st = ensure_settings(selected_chat)
        fc = {**DEFAULT_FACE_CONTROL, **(st.face_control or {})}
        threshold = int(fc.get("medium_threshold", 40) or 40)
    link_filters = [
        AudienceEvent.org_id == ctx.org.id,
        AudienceEvent.joined_at >= since,
        AudienceEvent.invite_link.is_not(None),
    ]
    if chat_id is not None:
        link_filters.append(AudienceEvent.chat_id == chat_id)
    link_rows = list(
        (await session.execute(select(AudienceEvent).where(*link_filters))).scalars().all()
    )
    links: dict[str, dict[str, Any]] = {}
    for row in link_rows:
        link = row.invite_link or ""
        entry = links.setdefault(
            link,
            {"invite_link": link, "joins": 0, "suspicious": 0, "last_join_at": None},
        )
        entry["joins"] += 1
        if row.risk_score >= threshold or row.via_chat_folder_invite_link:
            entry["suspicious"] += 1
        if entry["last_join_at"] is None or (
            row.joined_at and row.joined_at > entry["last_join_at"]
        ):
            entry["last_join_at"] = row.joined_at
    invite_links = sorted(
        (
            {
                **entry,
                "last_join_at": _iso(entry["last_join_at"]),
            }
            for entry in links.values()
        ),
        key=lambda item: item.get("last_join_at") or "",
        reverse=True,
    )
    antiraid_payload: dict[str, Any] | None = None
    if selected_chat is not None:
        st = ensure_settings(selected_chat)
        antiraid_cfg = st.antiraid or {}
        scoped = get_cache().scope(org_id=selected_chat.org_id, chat_id=selected_chat.id)
        active = bool(await scoped.get("antiraid:active"))
        joins_raw = await scoped.get("joins")
        try:
            joins_last_minute = int(joins_raw or 0)
        except (TypeError, ValueError):
            joins_last_minute = 0
        antiraid_payload = {
            "active": active,
            "lockdown": bool(st.lockdown),
            "ro_until": _iso(st.ro_until),
            "joins_last_minute": joins_last_minute,
            "threshold": int(antiraid_cfg.get("joins_per_minute", 10) or 10),
        }
    return {
        "items": [
            {
                "id": row.id,
                "chat_id": row.chat_id,
                "external_chat_id": row.external_chat_id,
                "user_id": row.platform_user_id,
                "username": row.username,
                "invite_link": row.invite_link,
                "via_chat_folder_invite_link": bool(row.via_chat_folder_invite_link),
                "risk_score": row.risk_score,
                "risk_factors": row.risk_factors,
                "event_type": row.event_type,
                "status": row.status,
                "joined_at": _iso(row.joined_at),
                "rolled_back_at": _iso(row.rolled_back_at),
            }
            for row in rows
        ],
        "total": total,
        "invite_links": invite_links,
        "antiraid": antiraid_payload,
        "note": EXPORT_NOTE,
    }


class RollbackPreviewRequest(BaseModel):
    chat_id: int
    invite_link: str | None = None
    window_minutes: int = Field(default=15, ge=1, le=1440)


class RollbackApplyRequest(BaseModel):
    chat_id: int
    invite_link: str | None = None
    window_minutes: int | None = Field(default=None, ge=1, le=1440)
    confirmation_token: str = ""


@router.post("/audience/rollback-preview")
async def preview_audience_rollback(
    payload: RollbackPreviewRequest,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    if ctx.org.is_demo:
        raise HTTPException(status_code=403, detail="Демо-организация не может откатывать волну")
    chat = await _owned_chat(session, ctx, payload.chat_id)
    result = await rollback_preview(
        session,
        get_cache(),
        org_id=ctx.org.id,
        chat=chat,
        window_minutes=payload.window_minutes,
        invite_link=payload.invite_link,
        actor_id=ctx.user.id,
    )
    return result


@router.post("/audience/rollback")
async def apply_audience_rollback(
    payload: RollbackApplyRequest,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    if ctx.org.is_demo:
        raise HTTPException(status_code=403, detail="Демо-организация не может откатывать волну")
    chat = await _owned_chat(session, ctx, payload.chat_id)
    try:
        result = await rollback_apply(
            session,
            get_cache(),
            org_id=ctx.org.id,
            chat=chat,
            confirmation_token=payload.confirmation_token,
            actor_id=ctx.user.id,
            window_minutes=payload.window_minutes,
            invite_link=payload.invite_link,
        )
    except ConfirmationError as exc:
        raise HTTPException(status_code=400, detail="Требуется подтверждение") from exc
    await session.commit()
    return result


@router.get("/audience/export")
async def export_audience(
    format: str = Query(default="csv"),
    kind: str = Query(default="audience"),
    chat_id: int | None = None,
    days: int = Query(default=7, ge=1, le=90),
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> Any:
    assert ctx.org is not None
    if format not in {"csv", "json"}:
        raise HTTPException(status_code=400, detail="format: csv или json")
    if kind not in {"audience", "incidents"}:
        raise HTTPException(status_code=400, detail="kind: audience или incidents")
    if chat_id is not None:
        await _owned_chat(session, ctx, chat_id)
    rows = await export_rows(
        session,
        org_id=ctx.org.id,
        kind=kind,
        chat_id=chat_id,
        days=days,
    )
    if format == "json":
        return {"note": EXPORT_NOTE, "items": rows}
    fields = EXPORT_FIELDS[kind]
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{kind}.csv"',
        },
    )


@router.get("/chats/{chat_id}/policies")
async def get_chat_policies(
    chat_id: int,
    ctx: AuthContext = Depends(require_policy),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    chat = await _owned_chat(session, ctx, chat_id)
    versions = await list_policy_versions(session, chat.id)
    return {
        "items": [
            {
                "id": item.id,
                "version": item.version,
                "config": _policy_view(ctx, item.config),
                "created_at": item.created_at.isoformat(),
                "created_by_user_id": item.created_by_user_id,
            }
            for item in versions
            if item.org_id == chat.org_id
        ]
    }


@router.post("/chats/{chat_id}/link-code")
async def create_chat_link_code(
    chat_id: int,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    if ctx.org.is_demo:
        raise HTTPException(status_code=403, detail="Демо-организация не может подключать чаты")
    await _owned_chat(session, ctx, chat_id)
    from app.services.auth_service import issue_token

    code = await issue_token(
        session, kind="chat_link", org_id=ctx.org.id, ttl_seconds=86400, short=True
    )
    settings = get_settings()
    bot_username = settings.telegram_moderator_bot_username.lstrip("@")
    deep_link = f"https://t.me/{bot_username}?startgroup=true" if bot_username else None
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
    cursor: str | None = Query(default=None),
    ctx: AuthContext = Depends(require_chat_access),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    try:
        cursor_id = decode_cursor_int(cursor)
    except CursorError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    filters = [Incident.org_id == ctx.org.id]
    if ctx.scoped:
        filters.append(Incident.chat_id.in_(ctx.ranks.keys()))
    if chat_id is not None:
        filters.append(Incident.chat_id == chat_id)
    if status:
        filters.append(Incident.status == status)
    if category:
        filters.append(Incident.category == category)
    total = int(
        (
            await session.execute(select(func.count()).select_from(Incident).where(*filters))
        ).scalar_one()
    )
    stmt = select(Incident).where(*filters)
    if cursor_id is not None:
        stmt = stmt.where(Incident.id < cursor_id)
    elif offset:
        stmt = stmt.offset(offset)
    fetched = list(
        (await session.execute(stmt.order_by(Incident.id.desc()).limit(limit + 1))).scalars().all()
    )
    has_more = len(fetched) > limit
    rows = fetched[:limit]
    next_cursor = encode_cursor({"id": rows[-1].id}) if has_more and rows else None

    def item(row: Incident) -> dict[str, Any]:
        return {
            "id": row.id,
            "chat_id": row.external_chat_id,
            "platform": row.platform,
            "message_id": row.message_id,
            "user_id": row.platform_user_id,
            "username": row.username,
            "text": reveal_sensitive_text(row.text),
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
            "reason_code": row.reason_code,
            "dry_run": bool(row.dry_run),
            "simhash": row.simhash,
            "cluster_id": row.cluster_id,
            "llm_provider": row.llm_provider,
            "llm_model": row.llm_model,
            "llm_tier": row.llm_tier,
            "llm_prompt_version": row.llm_prompt_version,
            "llm_prompt_tokens": int(row.llm_prompt_tokens or 0),
            "llm_completion_tokens": int(row.llm_completion_tokens or 0),
            "llm_cost_micros": int(row.llm_cost_micros or 0),
            "meta_json": row.meta_json or {},
            "message_revision": row.message_revision,
            "expires_at": row.expires_at.isoformat() if row.expires_at else None,
            "created_at": row.created_at.isoformat(),
        }

    return {
        "items": [item(r) for r in rows],
        "total": total,
        "next_cursor": next_cursor,
        "has_more": has_more,
    }


@router.get("/incidents/{incident_id}/executions")
async def list_incident_executions(
    incident_id: int,
    ctx: AuthContext = Depends(require_chat_access),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    incident = await session.get(Incident, incident_id)
    if (
        incident is None
        or incident.org_id != ctx.org.id
        or (ctx.scoped and incident.chat_id not in ctx.ranks)
    ):
        raise HTTPException(status_code=404, detail="Инцидент не найден")
    rows = list(
        (
            await session.execute(
                select(ActionExecution)
                .where(
                    ActionExecution.org_id == ctx.org.id,
                    ActionExecution.incident_id == incident_id,
                    ActionExecution.chat_id == incident.chat_id,
                )
                .order_by(ActionExecution.id.asc())
            )
        )
        .scalars()
        .all()
    )
    return {
        "incident_id": incident_id,
        "items": [
            {
                "id": row.id,
                "chat_id": row.chat_id,
                "platform": row.platform,
                "external_chat_id": row.external_chat_id,
                "message_id": row.message_id,
                "action_type": row.action_type,
                "verdict": row.verdict,
                "attempt": row.attempt,
                "result": row.result,
                "ok": row.ok,
                "created_at": row.created_at.isoformat(),
            }
            for row in rows
        ],
    }


@router.delete("/incidents/{incident_id}")
async def delete_incident(
    incident_id: int,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    incident = await session.get(Incident, incident_id)
    if incident is None or incident.org_id != ctx.org.id:
        raise HTTPException(status_code=404, detail="Инцидент не найден")
    await delete_incident_records(session, Incident.id == incident_id)
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="incident.delete",
        details={"incident_id": incident_id},
    )
    await session.commit()
    return {"ok": True, "id": incident_id}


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
        pending = incident.platform == "telegram" and payload.action == "ban"
        strike = Strike(
            chat_id=incident.chat_id,
            platform_user_id=incident.platform_user_id,
            incident_id=incident.id,
            kind=payload.action,
            reason=incident.category or "подтверждено модератором",
            active=not pending,
        )
        session.add(strike)
        if pending:
            chat = await _owned_chat(session, ctx, incident.chat_id)
            await session.flush()
            execution = await enqueue_action(
                session,
                org_id=ctx.org.id,
                chat=chat,
                action_type="ban",
                action_payload={
                    "type": "ban",
                    "user_id": incident.platform_user_id,
                    "params": {"pending_strike_id": strike.id},
                },
                chat_external_id=chat.external_id,
                verdict={"source": "panel_incident"},
            )
            execution.incident_id = incident.id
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


@router.get("/analytics/dashboard")
async def analytics_dashboard(
    window: Literal["24h", "7d", "14d", "30d"] = "7d",
    chat_id: int | None = Query(default=None, ge=1, le=2_147_483_647),
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    result = await dashboard.build_dashboard(session, ctx.org.id, window, chat_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Чат не найден")
    return result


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
    llm_cached_calls = llm_skipped_calls = llm_limit_skips = llm_failed_calls = 0
    llm_prompt_tokens = llm_completion_tokens = llm_cost_micros = 0
    llm_deflected_calls = clusters_total = 0
    for row in rows:
        messages += row.messages_total
        incidents += row.incidents_total
        llm_calls += row.llm_calls
        tokens_saved += row.tokens_saved
        llm_cached_calls += row.llm_cached_calls
        llm_skipped_calls += row.llm_skipped_calls
        llm_limit_skips += row.llm_limit_skips
        llm_failed_calls += row.llm_failed_calls
        llm_prompt_tokens += row.llm_prompt_tokens
        llm_completion_tokens += row.llm_completion_tokens
        llm_cost_micros += row.llm_cost_micros
        llm_deflected_calls += int(row.llm_deflected_calls or 0)
        clusters_total += int(row.clusters_total or 0)
        for cat, value in (row.categories or {}).items():
            categories[cat] = categories.get(cat, 0) + int(value)
        day = by_day.setdefault(
            row.day,
            {
                "messages": 0,
                "incidents": 0,
                "llm_calls": 0,
                "tokens_saved": 0,
                "llm_cached_calls": 0,
                "llm_skipped_calls": 0,
                "llm_limit_skips": 0,
                "llm_failed_calls": 0,
                "llm_prompt_tokens": 0,
                "llm_completion_tokens": 0,
                "llm_cost_micros": 0,
                "llm_deflected_calls": 0,
                "clusters": 0,
            },
        )
        day["messages"] += row.messages_total
        day["incidents"] += row.incidents_total
        day["llm_calls"] += row.llm_calls
        day["tokens_saved"] += row.tokens_saved
        day["llm_cached_calls"] += row.llm_cached_calls
        day["llm_skipped_calls"] += row.llm_skipped_calls
        day["llm_limit_skips"] += row.llm_limit_skips
        day["llm_failed_calls"] += row.llm_failed_calls
        day["llm_prompt_tokens"] += row.llm_prompt_tokens
        day["llm_completion_tokens"] += row.llm_completion_tokens
        day["llm_cost_micros"] += row.llm_cost_micros
        day["llm_deflected_calls"] += int(row.llm_deflected_calls or 0)
        day["clusters"] += int(row.clusters_total or 0)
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
        "llm_cached_calls": llm_cached_calls,
        "llm_skipped_calls": llm_skipped_calls,
        "llm_limit_skips": llm_limit_skips,
        "llm_failed_calls": llm_failed_calls,
        "llm_prompt_tokens": llm_prompt_tokens,
        "llm_completion_tokens": llm_completion_tokens,
        "llm_cost_micros": llm_cost_micros,
        "llm_deflected_calls": llm_deflected_calls,
        "clusters_total": clusters_total,
        "tokens_saved": tokens_saved,
        "categories": categories,
        "by_day": by_day,
        "top_violators": top_violators,
        "top_active": top_active,
    }


# ---------------- API keys ----------------


class ApiKeyCreate(BaseModel):
    name: str = ""
    scopes: list[str] | None = None
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)
    per_minute_limit: int | None = Field(default=None, ge=1, le=100000)


class ApiKeyRotate(BaseModel):
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)
    per_minute_limit: int | None = Field(default=None, ge=1, le=100000)


@router.get("/api-keys")
async def list_api_keys(
    ctx: AuthContext = Depends(require_full_org), session: AsyncSession = Depends(get_db)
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
                "expired": bool(row.expires_at is not None and row.expires_at <= datetime.now(UTC)),
                "expires_at": row.expires_at.isoformat() if row.expires_at else None,
                "per_minute_limit": row.per_minute_limit,
                "rotated_from_id": row.rotated_from_id,
                "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
                "created_at": row.created_at.isoformat(),
            }
            for row in rows
        ]
    }


@router.post("/api-keys")
async def create_api_key(
    payload: ApiKeyCreate,
    ctx: AuthContext = Depends(require_full_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    if ctx.org.is_demo:
        raise HTTPException(status_code=403, detail="Демо-организация не может создавать API-ключи")
    scopes = ["check", "ingest"]
    if payload.scopes is not None:
        allowed_scopes = {"check", "ingest", "*"}
        if any(scope not in allowed_scopes for scope in payload.scopes):
            raise HTTPException(status_code=400, detail="scope: check, ingest или *")
        scopes = list(payload.scopes)
    raw = "cs_" + secrets.token_urlsafe(24)
    expires_days = payload.expires_in_days
    if expires_days is None and int(get_settings().api_key_default_expiry_days or 0) > 0:
        expires_days = int(get_settings().api_key_default_expiry_days)
    expires_at = (
        datetime.now(UTC) + timedelta(days=expires_days) if expires_days is not None else None
    )
    row = ApiKey(
        org_id=ctx.org.id,
        name=payload.name[:200] or "Ключ",
        key_prefix=raw[:10],
        key_hash=hash_token(raw),
        scopes=scopes,
        expires_at=expires_at,
        per_minute_limit=payload.per_minute_limit,
    )
    session.add(row)
    await session.flush()
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="api_key.create",
        details={
            "api_key_id": row.id,
            "prefix": row.key_prefix,
            "scopes": scopes,
            "expires_at": row.expires_at.isoformat() if row.expires_at else None,
            "per_minute_limit": row.per_minute_limit,
        },
    )
    await session.commit()
    return {
        "id": row.id,
        "name": row.name,
        "api_key": raw,
        "prefix": row.key_prefix,
        "scopes": row.scopes,
        "expires_at": row.expires_at.isoformat() if row.expires_at else None,
        "per_minute_limit": row.per_minute_limit,
    }


@router.delete("/api-keys/{key_id}")
async def revoke_api_key(
    key_id: int,
    ctx: AuthContext = Depends(require_full_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    if ctx.org.is_demo:
        raise HTTPException(status_code=403, detail="Демо-организация не может отзывать API-ключи")
    row = await session.get(ApiKey, key_id)
    if row is None or row.org_id != ctx.org.id:
        raise HTTPException(status_code=404, detail="Ключ не найден")
    row.revoked_at = datetime.now(UTC)
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="api_key.revoke",
        details={"api_key_id": row.id, "prefix": row.key_prefix, "name": row.name},
    )
    await session.commit()
    return {"ok": True}


@router.post("/api-keys/{key_id}/rotate")
async def rotate_api_key(
    key_id: int,
    payload: ApiKeyRotate,
    ctx: AuthContext = Depends(require_full_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    if ctx.org.is_demo:
        raise HTTPException(
            status_code=403, detail="Демо-организация не может ротировать API-ключи"
        )
    old = await session.get(ApiKey, key_id)
    if old is None or old.org_id != ctx.org.id:
        raise HTTPException(status_code=404, detail="Ключ не найден")
    if old.revoked_at is not None:
        raise HTTPException(status_code=409, detail="Ключ уже отозван")
    now = datetime.now(UTC)
    raw = "cs_" + secrets.token_urlsafe(24)
    expires_days = payload.expires_in_days
    if expires_days is None and old.expires_at is not None:
        expires_days = max(1, int((old.expires_at - now).total_seconds() // 86400) or 1)
    expires_at = now + timedelta(days=expires_days) if expires_days is not None else None
    new_row = ApiKey(
        org_id=ctx.org.id,
        name=old.name,
        key_prefix=raw[:10],
        key_hash=hash_token(raw),
        scopes=list(old.scopes or []),
        expires_at=expires_at,
        per_minute_limit=(
            payload.per_minute_limit
            if payload.per_minute_limit is not None
            else old.per_minute_limit
        ),
        rotated_from_id=old.id,
    )
    session.add(new_row)
    old.revoked_at = now
    await session.flush()
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="api_key.rotate",
        details={
            "old_api_key_id": old.id,
            "new_api_key_id": new_row.id,
            "old_prefix": old.key_prefix,
            "new_prefix": new_row.key_prefix,
        },
    )
    await session.commit()
    return {
        "id": new_row.id,
        "name": new_row.name,
        "api_key": raw,
        "prefix": new_row.key_prefix,
        "scopes": new_row.scopes,
        "expires_at": new_row.expires_at.isoformat() if new_row.expires_at else None,
        "per_minute_limit": new_row.per_minute_limit,
        "rotated_from_id": old.id,
    }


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
    daily_token_limit: int | None = Field(default=None, ge=0, le=1000000000)
    daily_usd_limit_micros: int | None = Field(default=None, ge=0)
    input_cost_per_million_micros: int | None = Field(default=None, ge=0)
    output_cost_per_million_micros: int | None = Field(default=None, ge=0)
    prompt_version: str | None = Field(default=None, max_length=80)
    strong_provider: str | None = None
    strong_base_url: str | None = None
    strong_model: str | None = None
    strong_api_key: str | None = None
    strong_input_cost_per_million_micros: int | None = Field(default=None, ge=0)
    strong_output_cost_per_million_micros: int | None = Field(default=None, ge=0)
    reset: bool = False


async def _effective_llm_dict(session: AsyncSession, org_id: int | None) -> dict[str, Any]:
    cfg = await get_llm_config(session, org_id)
    budget = await get_budget_state(
        session,
        org_id,
        org_limit_micros=cfg.daily_usd_limit_micros,
    )
    return {
        "provider": cfg.provider,
        "base_url": cfg.base_url,
        "model": cfg.model,
        "api_key_configured": bool(cfg.api_key),
        "api_key_masked": "••••••••" if cfg.api_key else "",
        "is_byok": cfg.is_byok,
        "max_tokens": cfg.max_tokens,
        "timeout_seconds": cfg.timeout_seconds,
        "enabled": cfg.enabled,
        "daily_limit": cfg.daily_limit,
        "daily_token_limit": cfg.daily_token_limit,
        "daily_usd_limit_micros": cfg.daily_usd_limit_micros,
        "input_cost_per_million_micros": cfg.input_cost_per_million_micros,
        "output_cost_per_million_micros": cfg.output_cost_per_million_micros,
        "prompt_version": cfg.prompt_version,
        "strong_provider": cfg.strong_provider,
        "strong_base_url": cfg.strong_base_url,
        "strong_model": cfg.strong_model,
        "strong_api_key_configured": bool(cfg.strong_api_key),
        "strong_input_cost_per_million_micros": cfg.strong_input_cost_per_million_micros,
        "strong_output_cost_per_million_micros": cfg.strong_output_cost_per_million_micros,
        "budget": {
            "day": budget.day,
            "org_spend_usd": budget.org_usd,
            "global_spend_usd": budget.global_usd,
            "org_limit_micros": budget.org_limit_micros,
            "global_limit_micros": budget.global_limit_micros,
            "exceeded": budget.exceeded,
            "reason": budget.reason,
        },
    }


@router.get("/llm")
async def get_llm_panel(
    ctx: AuthContext = Depends(require_org), session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    assert ctx.org is not None
    if ctx.org.is_demo:
        return {"effective": {"enabled": False}, "has_org_override": False}
    await require_full_org(ctx)
    org = await session.get(Organization, ctx.org.id)
    assert org is not None
    return {
        "effective": await _effective_llm_dict(session, org.id),
        "has_org_override": bool(
            org.llm_base_url
            or org.llm_model
            or org.llm_api_key_enc
            or org.llm_provider
            or org.llm_daily_limit is not None
            or (org.llm_daily_token_limit or 0) > 0
            or org.llm_max_tokens is not None
            or org.llm_timeout_seconds is not None
            or org.byok_key_enc
        ),
    }


@router.put("/llm")
async def put_llm_panel(
    payload: LLMSettingsPayload,
    ctx: AuthContext = Depends(require_full_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    org = await session.get(Organization, ctx.org.id, with_for_update=True, populate_existing=True)
    assert org is not None
    require_approved(org)
    if org.byok_provider or org.byok_key_enc:
        raise HTTPException(409, "Измените или удалите подключение в разделе «Свой ключ ИИ»")
    if org.is_demo:
        raise HTTPException(
            status_code=403, detail="Демо-организация не может изменять настройки LLM"
        )
    before = await _effective_llm_dict(session, org.id)
    before_public = {
        key: before.get(key)
        for key in (
            "provider",
            "base_url",
            "model",
            "prompt_version",
            "strong_provider",
            "strong_model",
            "strong_base_url",
            "daily_limit",
            "daily_token_limit",
            "daily_usd_limit_micros",
            "input_cost_per_million_micros",
            "output_cost_per_million_micros",
            "enabled",
        )
    }
    if payload.reset:
        org.llm_provider = None
        org.llm_base_url = None
        org.llm_model = None
        org.llm_api_key_enc = None
        org.llm_strong_provider = None
        org.llm_strong_base_url = None
        org.llm_strong_model = None
        org.llm_strong_api_key_enc = None
        org.llm_strong_input_cost_per_million_micros = 0
        org.llm_strong_output_cost_per_million_micros = 0
        org.llm_prompt_version = None
        org.llm_daily_limit = None
        org.llm_daily_token_limit = 0
        org.llm_daily_usd_limit_micros = 0
        org.llm_max_tokens = None
        org.llm_timeout_seconds = None
        org.llm_enabled = False
    else:
        if payload.provider is not None:
            org.llm_provider = payload.provider.strip() or None
        if payload.base_url is not None:
            candidate_url = payload.base_url.strip()
            if candidate_url:
                try:
                    validate_llm_base_url(candidate_url, resolve_dns=True)
                except UnsafeUrlError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
            org.llm_base_url = candidate_url or None
        if payload.model is not None:
            org.llm_model = payload.model.strip() or None
        if payload.api_key and payload.api_key.strip():
            org.llm_api_key_enc = encrypt_secret(payload.api_key.strip())
        if payload.strong_provider is not None:
            org.llm_strong_provider = payload.strong_provider.strip() or None
        if payload.strong_base_url is not None:
            strong_url = payload.strong_base_url.strip()
            if strong_url:
                try:
                    validate_llm_base_url(strong_url, resolve_dns=True)
                except UnsafeUrlError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
            org.llm_strong_base_url = strong_url or None
        if payload.strong_model is not None:
            org.llm_strong_model = payload.strong_model.strip() or None
        if payload.strong_api_key and payload.strong_api_key.strip():
            org.llm_strong_api_key_enc = encrypt_secret(payload.strong_api_key.strip())
        if payload.strong_input_cost_per_million_micros is not None:
            org.llm_strong_input_cost_per_million_micros = (
                payload.strong_input_cost_per_million_micros
            )
        if payload.strong_output_cost_per_million_micros is not None:
            org.llm_strong_output_cost_per_million_micros = (
                payload.strong_output_cost_per_million_micros
            )
        if payload.prompt_version is not None:
            org.llm_prompt_version = payload.prompt_version.strip() or None
        if payload.daily_limit is not None:
            org.llm_daily_limit = payload.daily_limit
        if payload.daily_token_limit is not None:
            org.llm_daily_token_limit = payload.daily_token_limit
        if payload.daily_usd_limit_micros is not None:
            org.llm_daily_usd_limit_micros = payload.daily_usd_limit_micros
        if payload.max_tokens is not None:
            org.llm_max_tokens = payload.max_tokens
        if payload.timeout_seconds is not None:
            org.llm_timeout_seconds = payload.timeout_seconds
        if payload.enabled is not None:
            org.llm_enabled = payload.enabled
    after = await _effective_llm_dict(session, org.id)
    after_public = {key: after.get(key) for key in before_public}
    changed = {
        key: after_public[key]
        for key in after_public
        if after_public[key] != before_public.get(key)
    }
    await audit(
        session,
        org_id=org.id,
        actor_user_id=ctx.user.id,
        action="llm.update",
        details={
            "reset": payload.reset,
            "model": payload.model,
            "prompt_version": after_public.get("prompt_version"),
            "changed": sorted(changed.keys()),
            "before": before_public,
            "after": after_public,
        },
    )
    await session.commit()
    return {"effective": await _effective_llm_dict(session, org.id)}


def _spend_dict(row: Any) -> dict[str, Any]:
    if row is None:
        return {
            "platform_cost_micros": 0,
            "byok_cost_micros": 0,
            "total_cost_micros": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "requests": 0,
        }
    return {
        "platform_cost_micros": int(row.platform_cost_micros or 0),
        "byok_cost_micros": int(row.byok_cost_micros or 0),
        "total_cost_micros": int(row.total_cost_micros or 0),
        "prompt_tokens": int(row.prompt_tokens or 0),
        "completion_tokens": int(row.completion_tokens or 0),
        "requests": int(row.requests or 0),
    }


@router.get("/llm/presets")
async def get_llm_presets(
    ctx: AuthContext = Depends(require_org),
) -> dict[str, Any]:
    _ = ctx
    return {"items": llm_presets()}


@router.get("/llm/spend")
async def get_llm_spend(
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    cfg = await get_llm_config(session, ctx.org.id)
    budget = await get_budget_state(
        session, ctx.org.id, org_limit_micros=cfg.daily_usd_limit_micros
    )
    org_row = await get_spend_row(session, scope_type="org", scope_id=ctx.org.id)
    global_row = await get_spend_row(session, scope_type="global", scope_id=0)
    return {
        "day": utc_day(),
        "budget": {
            "org_spend_micros": budget.org_spend_micros,
            "global_spend_micros": budget.global_spend_micros,
            "org_limit_micros": budget.org_limit_micros,
            "global_limit_micros": budget.global_limit_micros,
            "exceeded": budget.exceeded,
            "reason": budget.reason,
        },
        "org": _spend_dict(org_row),
        "global": _spend_dict(global_row),
    }


# ---------------- Playground ----------------


class PlaygroundCheckRequest(BaseModel):
    text: str = Field(min_length=0, max_length=8000)
    urls: list[str] = Field(default_factory=list, max_length=20)
    chat_id: str | int | None = None
    platform: str = "telegram"
    use_llm: bool = True
    review_threshold: int | None = Field(default=None, ge=0, le=100)
    block_threshold: int | None = Field(default=None, ge=0, le=100)
    rules_text: str = Field(default="", max_length=4000)
    stop_words: list[str] = Field(default_factory=list, max_length=100)
    dedup_id: str | None = Field(default=None, max_length=180)
    deadline_ms: int | None = Field(default=None, ge=1, le=120000)


async def _find_org_chat(
    session: AsyncSession, org_id: int, raw_chat_id: str | int, platform: str
) -> Chat | None:
    chats = list(
        (
            await session.execute(
                select(Chat)
                .options(selectinload(Chat.settings))
                .where(Chat.org_id == org_id)
                .order_by(Chat.id)
            )
        )
        .scalars()
        .all()
    )
    target = str(raw_chat_id)
    for chat in chats:
        if chat.platform == platform and chat.external_id == target:
            return chat
    for chat in chats:
        if str(chat.id) == target:
            return chat
    return None


@router.post("/playground/check", response_model=CheckResponse)
async def playground_check(
    payload: PlaygroundCheckRequest,
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> CheckResponse:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    review_threshold = payload.review_threshold if payload.review_threshold is not None else 40
    block_threshold = payload.block_threshold if payload.block_threshold is not None else 70
    if review_threshold > block_threshold:
        raise HTTPException(
            status_code=400, detail="review_threshold не может быть больше block_threshold"
        )
    chat: Chat | None = None
    if payload.chat_id is not None:
        chat = await _find_org_chat(session, ctx.org.id, payload.chat_id, payload.platform)
        if chat is None:
            raise HTTPException(status_code=404, detail="Чат не найден")
    req = CheckRequest(
        text=payload.text,
        urls=payload.urls,
        chat_id=chat.external_id if chat is not None else None,
        platform=payload.platform,
        rules_text=payload.rules_text,
        stop_words=payload.stop_words,
        review_threshold=review_threshold,
        block_threshold=block_threshold,
        use_llm=payload.use_llm,
        dedup_id=payload.dedup_id,
        deadline_ms=payload.deadline_ms,
    )
    cache = get_cache()
    if chat is not None:
        st = chat.settings or ensure_settings(chat)
        response = await run_policy_check(
            session,
            req,
            org_id=ctx.org.id,
            review_threshold=st.review_threshold,
            block_threshold=st.block_threshold,
            custom_rules_text=st.custom_rules_text,
            rules_text=st.rules_text or "",
            stop_words=list(st.stop_words or []) + list(payload.stop_words or []),
            enabled_categories=set(st.enabled_categories or []) or None,
            link_policy=dict(st.link_policy or {}),
            chat_id=chat.id,
            policy_version=chat.policy_version,
            cache=cache,
        )
    else:
        response = await run_policy_check(session, req, org_id=ctx.org.id, cache=cache)
    await session.commit()
    return response


class PolicySimulationRequest(BaseModel):
    texts: list[str] = Field(min_length=1, max_length=200)
    chat_id: str | int | None = None
    platform: str = "telegram"
    policy_version_id: int | None = None
    review_threshold: int | None = Field(default=None, ge=0, le=100)
    block_threshold: int | None = Field(default=None, ge=0, le=100)
    rules_text: str = Field(default="", max_length=4000)
    stop_words: list[str] = Field(default_factory=list, max_length=100)


@router.post("/playground/simulate")
async def playground_simulate(
    payload: PolicySimulationRequest,
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    review_threshold = payload.review_threshold if payload.review_threshold is not None else 40
    block_threshold = payload.block_threshold if payload.block_threshold is not None else 70
    custom_rules_text = ""
    rules_text = payload.rules_text
    stop_words = list(payload.stop_words)
    chat: Chat | None = None
    policy_version_id = payload.policy_version_id
    soft_preset = False
    if payload.chat_id is not None:
        chat = await _find_org_chat(session, ctx.org.id, payload.chat_id, payload.platform)
        if chat is None:
            raise HTTPException(status_code=404, detail="Чат не найден")
        st = chat.settings or ensure_settings(chat)
        review_threshold = (
            payload.review_threshold
            if payload.review_threshold is not None
            else st.review_threshold
        )
        block_threshold = (
            payload.block_threshold if payload.block_threshold is not None else st.block_threshold
        )
        custom_rules_text = st.custom_rules_text or ""
        soft_preset = (st.advanced or {}).get("moderation_preset") == "soft"
        rules_text = rules_text or (st.rules_text or "")
        stop_words = stop_words or list(st.stop_words or [])
    if policy_version_id is not None:
        version = await session.get(PolicyVersion, policy_version_id)
        if version is None or version.org_id != ctx.org.id:
            raise HTTPException(status_code=404, detail="Версия политики не найдена")
        if payload.chat_id is not None and chat is not None and version.chat_id != chat.id:
            raise HTTPException(status_code=400, detail="Версия политики относится к другому чату")
        cfg = dict(version.config or {})
        soft_preset = (cfg.get("advanced") or {}).get("moderation_preset") == "soft"
        review_threshold = int(cfg.get("review_threshold", review_threshold))
        block_threshold = int(cfg.get("block_threshold", block_threshold))
        if "custom_rules_text" in cfg:
            custom_rules_text = str(cfg.get("custom_rules_text") or "")
        if "rules_text" in cfg:
            rules_text = str(cfg.get("rules_text") or "")
        if isinstance(cfg.get("stop_words"), list):
            stop_words = [str(item) for item in cfg.get("stop_words") or []]
    if review_threshold > block_threshold:
        raise HTTPException(
            status_code=400, detail="review_threshold не может быть больше block_threshold"
        )
    results: list[dict[str, Any]] = []
    for text in payload.texts:
        outcome = await analyze_text(
            session,
            text=text,
            review_threshold=review_threshold,
            block_threshold=block_threshold,
            soft_preset=soft_preset,
            custom_rules_text=custom_rules_text,
            rules_text=rules_text,
            stop_words=stop_words,
            org_id=ctx.org.id,
            use_llm=False,
            cache=get_cache(),
            chat_id=chat.id if chat else None,
            policy_version=policy_version_id
            if policy_version_id is not None
            else (chat.policy_version if chat else None),
        )
        results.append(
            {
                "action": outcome.action,
                "verdict": outcome.action,
                "score": outcome.score,
                "category": outcome.category,
                "categories": outcome.categories,
                "reason_code": outcome.reason_code,
                "explanation": outcome.explanation,
                "findings": [as_dict(f) for f in outcome.findings],
                "layer": outcome.layer,
            }
        )
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="playground.policy_simulate",
        details={
            "samples": len(payload.texts),
            "policy_version_id": policy_version_id,
            "review_threshold": review_threshold,
            "block_threshold": block_threshold,
        },
    )
    await session.commit()
    return {
        "policy_version_id": policy_version_id,
        "review_threshold": review_threshold,
        "block_threshold": block_threshold,
        "results": results,
    }


class AppealCreate(BaseModel):
    reason: str = Field(default="", max_length=2000)


class AppealFeedback(BaseModel):
    label: str = Field(pattern="^(false_positive|true_positive|needs_review)$")
    reason: str = Field(default="", max_length=2000)


class AppealUpdate(BaseModel):
    status: str = Field(pattern="^(open|resolved|rejected)$")


@router.post("/incidents/{incident_id}/appeal")
async def create_incident_appeal(
    incident_id: int,
    payload: AppealCreate,
    ctx: AuthContext = Depends(require_chat_access),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    incident = await session.get(Incident, incident_id)
    if (
        incident is None
        or incident.org_id != ctx.org.id
        or (ctx.scoped and incident.chat_id not in ctx.ranks)
    ):
        raise HTTPException(status_code=404, detail="Инцидент не найден")
    now = datetime.now(UTC)
    sla_hours = max(1, int(get_settings().appeal_sla_hours))
    appeal = IncidentAppeal(
        org_id=ctx.org.id,
        incident_id=incident.id,
        kind="appeal",
        reason=payload.reason.strip(),
        status="open",
        sla_due_at=now + timedelta(hours=sla_hours),
        created_by_user_id=ctx.user.id,
    )
    session.add(appeal)
    incident.status = "appealed"
    await session.flush()
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="incident.appeal",
        details={"incident_id": incident.id, "appeal_id": appeal.id},
    )
    await session.commit()
    return {
        "id": appeal.id,
        "incident_id": incident.id,
        "status": appeal.status,
        "sla_due_at": appeal.sla_due_at.isoformat() if appeal.sla_due_at else None,
        "overdue": False,
    }


@router.post("/incidents/{incident_id}/feedback")
async def incident_feedback(
    incident_id: int,
    payload: AppealFeedback,
    ctx: AuthContext = Depends(require_chat_access),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    incident = await session.get(Incident, incident_id)
    if (
        incident is None
        or incident.org_id != ctx.org.id
        or (ctx.scoped and incident.chat_id not in ctx.ranks)
    ):
        raise HTTPException(status_code=404, detail="Инцидент не найден")
    appeal = IncidentAppeal(
        org_id=ctx.org.id,
        incident_id=incident.id,
        kind="feedback",
        label=payload.label,
        reason=payload.reason.strip(),
        status="resolved" if payload.label != "needs_review" else "open",
        resolved_at=datetime.now(UTC) if payload.label != "needs_review" else None,
        created_by_user_id=ctx.user.id,
    )
    session.add(appeal)
    await session.flush()
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="incident.feedback",
        details={"incident_id": incident.id, "label": payload.label, "feedback_id": appeal.id},
    )
    await session.commit()
    return {
        "id": appeal.id,
        "incident_id": incident.id,
        "label": appeal.label,
        "status": appeal.status,
    }


def _appeal_filters(ctx: AuthContext):
    assert ctx.org is not None
    filters = [IncidentAppeal.org_id == ctx.org.id]
    if ctx.scoped:
        filters.append(
            IncidentAppeal.incident_id.in_(
                select(Incident.id).where(
                    Incident.org_id == ctx.org.id, Incident.chat_id.in_(ctx.ranks.keys())
                )
            )
        )
    return filters


@router.get("/appeals")
async def list_appeals(
    kind: str | None = Query(default=None, pattern="^(appeal|feedback)$"),
    status: str | None = Query(default=None, pattern="^(open|resolved|rejected)$"),
    overdue: bool = False,
    limit: int = Query(default=200, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: AuthContext = Depends(require_chat_access),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    now = datetime.now(UTC)
    filters = _appeal_filters(ctx)
    if kind:
        filters.append(IncidentAppeal.kind == kind)
    if status:
        filters.append(IncidentAppeal.status == status)
    if overdue:
        filters.extend([IncidentAppeal.status == "open", IncidentAppeal.sla_due_at <= now])
    total = await session.scalar(select(func.count()).select_from(IncidentAppeal).where(*filters))
    # Retention can remove the incident independently. Keep the appeal history visible.
    stmt = (
        select(IncidentAppeal, Incident)
        .outerjoin(
            Incident,
            (Incident.id == IncidentAppeal.incident_id)
            & (Incident.org_id == IncidentAppeal.org_id),
        )
        .where(*filters)
    )
    if status == "open" or overdue:
        stmt = stmt.order_by(IncidentAppeal.sla_due_at.asc().nulls_last())
    rows = await session.execute(
        stmt.order_by(IncidentAppeal.id.desc()).offset(offset).limit(limit)
    )
    return {
        "total": total,
        "can_resolve": ctx.role != "viewer" or user_is_superadmin(ctx.user),
        "items": [
            {
                "id": row.id,
                "incident_id": row.incident_id,
                "kind": row.kind,
                "label": row.label,
                "reason": row.reason,
                "status": row.status,
                "sla_due_at": row.sla_due_at.isoformat() if row.sla_due_at else None,
                "resolved_at": row.resolved_at.isoformat() if row.resolved_at else None,
                "overdue": bool(
                    row.status == "open" and row.sla_due_at is not None and row.sla_due_at <= now
                ),
                "created_at": row.created_at.isoformat(),
                "incident": {
                    "id": incident.id,
                    "status": incident.status,
                    "chat_id": incident.external_chat_id,
                    "platform": incident.platform,
                    "user_id": incident.platform_user_id,
                    "username": incident.username,
                    "text": reveal_sensitive_text(incident.text),
                    "category": incident.category,
                    "verdict": incident.verdict,
                    "dry_run": incident.dry_run,
                    "trace": incident.trace,
                }
                if incident is not None
                else None,
            }
            for row, incident in rows
        ],
    }


@router.patch("/appeals/{appeal_id}")
async def update_appeal(
    appeal_id: int,
    payload: AppealUpdate,
    ctx: AuthContext = Depends(require_chat_access),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    await require_editor(ctx)
    row = await session.scalar(
        select(IncidentAppeal)
        .where(IncidentAppeal.id == appeal_id, *_appeal_filters(ctx))
        .with_for_update()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Обращение не найдено")
    incident = None
    if row.kind == "appeal":
        if row.status != "open" and payload.status != "open":
            raise HTTPException(status_code=409, detail="Апелляция уже рассмотрена")
        incident = await session.scalar(
            select(Incident)
            .where(Incident.id == row.incident_id, Incident.org_id == ctx.org.id)
            .with_for_update()
        )
        if incident is None:
            raise HTTPException(status_code=404, detail="Инцидент не найден")
        incident.status, row.label = {
            "resolved": ("approved", "false_positive"),
            "rejected": ("rejected", "true_positive"),
            "open": ("appealed", None),
        }[payload.status]
    row.status = payload.status
    resolved_at = datetime.now(UTC) if payload.status in {"resolved", "rejected"} else None
    row.resolved_at = resolved_at
    await session.flush()
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="appeal.update",
        details={
            "appeal_id": row.id,
            "incident_id": row.incident_id,
            "status": row.status,
            "label": row.label,
        },
    )
    await session.commit()
    return {
        "id": row.id,
        "status": row.status,
        "incident_id": row.incident_id,
        "incident_status": incident.status if incident is not None else None,
        "label": row.label,
        "resolved_at": resolved_at.isoformat() if resolved_at else None,
    }


# ---------------- Webhooks, audit, tickets, privacy ----------------


class WebhookCreate(BaseModel):
    name: str = Field(default="", max_length=200)
    url: str = Field(min_length=1, max_length=500)
    secret: str = Field(min_length=8, max_length=200)
    secret_secondary: str | None = Field(default=None, min_length=8, max_length=200)
    events: list[str] = Field(default_factory=lambda: ["incident"])
    network_id: int | None = None
    enabled: bool = True
    preset: str = Field(default="generic", pattern="^(generic|slack|discord)$")
    schema_version: str = Field(default="1.0", pattern=r"^1\.0$")


class WebhookPatch(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    url: str | None = Field(default=None, min_length=1, max_length=500)
    secret: str | None = Field(default=None, min_length=8, max_length=200)
    secret_secondary: str | None = Field(default=None, min_length=8, max_length=200)
    events: list[str] | None = None
    network_id: int | None = None
    enabled: bool | None = None
    preset: str | None = Field(default=None, pattern="^(generic|slack|discord)$")
    schema_version: str | None = Field(default=None, pattern=r"^1\.0$")


def _normalize_webhook_events(events: list[str]) -> list[str]:
    if not events:
        raise HTTPException(status_code=400, detail="events: выберите хотя бы одно событие")
    result: list[str] = []
    for raw in events:
        event = str(raw).strip().lower()
        if event != "all" and event not in ALLOWED_WEBHOOK_EVENTS:
            allowed = ", ".join(sorted(ALLOWED_WEBHOOK_EVENTS))
            raise HTTPException(status_code=400, detail=f"events: допустимо {allowed} или all")
        if event not in result:
            result.append(event)
    return result


async def _validate_webhook_network(
    session: AsyncSession, ctx: AuthContext, network_id: int | None
) -> int | None:
    if network_id is None:
        return None
    assert ctx.org is not None
    grid = await session.get(Network, network_id)
    if grid is None or grid.org_id != ctx.org.id:
        raise HTTPException(status_code=404, detail="Сетка чатов не найдена")
    return network_id


def _webhook_dict(row: Webhook, grid_name: str | None = None) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "url": row.url,
        "network_id": row.network_id,
        "network_name": grid_name,
        "events": list(row.events or []),
        "enabled": bool(row.enabled),
        "secret_configured": bool(row.secret_enc),
        "secret_secondary_configured": bool(row.secret_secondary_enc),
        "secret_masked": "••••••••" if row.secret_enc else "",
        "preset": row.preset or "generic",
        "schema_version": row.schema_version or "1.0",
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def _delivery_dict(row: WebhookDelivery) -> dict[str, Any]:
    return {
        "id": row.id,
        "webhook_id": row.webhook_id,
        "event": row.event,
        "target_host": row.target_host,
        "status": row.status,
        "attempts": row.attempts,
        "max_attempts": row.max_attempts,
        "http_status": row.http_status,
        "error": row.error,
        "next_attempt_at": _iso(row.next_attempt_at),
        "last_attempt_at": _iso(row.last_attempt_at),
        "delivered_at": _iso(row.delivered_at),
        "created_at": _iso(row.created_at),
        "expires_at": _iso(row.expires_at),
    }


async def _owned_webhook(session: AsyncSession, ctx: AuthContext, webhook_id: int) -> Webhook:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    row = await session.get(Webhook, webhook_id)
    if row is None or row.org_id != ctx.org.id:
        raise HTTPException(status_code=404, detail="Вебхук не найден")
    return row


@router.get("/webhooks")
async def list_webhooks(
    ctx: AuthContext = Depends(require_org), session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    assert ctx.org is not None
    rows = list(
        (
            await session.execute(
                select(Webhook).where(Webhook.org_id == ctx.org.id).order_by(Webhook.id.desc())
            )
        )
        .scalars()
        .all()
    )
    grids = list(
        (await session.execute(select(Network).where(Network.org_id == ctx.org.id))).scalars().all()
    )
    grid_names = {grid.id: grid.name for grid in grids}
    counts_rows = (
        await session.execute(
            select(WebhookDelivery.webhook_id, WebhookDelivery.status, func.count())
            .where(WebhookDelivery.org_id == ctx.org.id)
            .group_by(WebhookDelivery.webhook_id, WebhookDelivery.status)
        )
    ).all()
    totals: dict[int, dict[str, int]] = {}
    for webhook_id, status, count in counts_rows:
        entry = totals.setdefault(int(webhook_id), {"total": 0, "failed": 0})
        entry["total"] += int(count)
        if status == "failed":
            entry["failed"] += int(count)
    items = []
    for row in rows:
        item = _webhook_dict(row, grid_names.get(row.network_id) if row.network_id else None)
        stats = totals.get(row.id, {"total": 0, "failed": 0})
        item["deliveries_total"] = stats["total"]
        item["deliveries_failed"] = stats["failed"]
        items.append(item)
    return {"items": items, "allowed_events": sorted(ALLOWED_WEBHOOK_EVENTS)}


@router.post("/webhooks")
async def create_webhook(
    payload: WebhookCreate,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    if ctx.org.is_demo:
        raise HTTPException(status_code=403, detail="Демо-организация не может создавать вебхуки")
    await enforce_webhook_quota(session, ctx.org)
    events = _normalize_webhook_events(payload.events)
    network_id = await _validate_webhook_network(session, ctx, payload.network_id)
    try:
        url = validate_webhook_url(payload.url, resolve_dns=True)
    except WebhookUrlError as exc:
        raise HTTPException(status_code=400, detail=f"URL вебхука отклонён: {exc}") from exc
    secret = payload.secret.strip()
    if len(secret) < 8:
        raise HTTPException(status_code=400, detail="Секрет вебхука: минимум 8 символов")
    secondary_secret = (payload.secret_secondary or "").strip()
    if secondary_secret and len(secondary_secret) < 8:
        raise HTTPException(status_code=400, detail="Вторичный секрет: минимум 8 символов")
    row = Webhook(
        org_id=ctx.org.id,
        network_id=network_id,
        name=payload.name.strip()[:200],
        url=url,
        secret_enc=encrypt_secret(secret),
        secret_secondary_enc=encrypt_secret(secondary_secret) if secondary_secret else "",
        events=events,
        enabled=bool(payload.enabled),
        preset=payload.preset,
        schema_version=payload.schema_version,
    )
    session.add(row)
    await session.flush()
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="webhook.create",
        details={
            "webhook_id": row.id,
            "network_id": row.network_id,
            "events": events,
            "secret_configured": True,
        },
    )
    await session.commit()
    grid_name = None
    if row.network_id is not None:
        grid = await session.get(Network, row.network_id)
        grid_name = grid.name if grid is not None else None
    result = _webhook_dict(row, grid_name)
    result["deliveries_total"] = 0
    result["deliveries_failed"] = 0
    return result


@router.patch("/webhooks/{webhook_id}")
async def patch_webhook(
    webhook_id: int,
    payload: WebhookPatch,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    if ctx.org.is_demo:
        raise HTTPException(status_code=403, detail="Демо-организация не может менять вебхуки")
    row = await _owned_webhook(session, ctx, webhook_id)
    fields = payload.model_fields_set
    if "name" in fields and payload.name is not None:
        row.name = payload.name.strip()[:200]
    if "url" in fields and payload.url is not None:
        try:
            row.url = validate_webhook_url(payload.url, resolve_dns=True)
        except WebhookUrlError as exc:
            raise HTTPException(status_code=400, detail=f"URL вебхука отклонён: {exc}") from exc
    if payload.secret is not None:
        secret = payload.secret.strip()
        if len(secret) < 8:
            raise HTTPException(status_code=400, detail="Секрет вебхука: минимум 8 символов")
        if row.secret_enc:
            row.secret_secondary_enc = row.secret_enc
        row.secret_enc = encrypt_secret(secret)
    if payload.secret_secondary is not None:
        secondary = payload.secret_secondary.strip()
        if secondary and len(secondary) < 8:
            raise HTTPException(status_code=400, detail="Вторичный секрет: минимум 8 символов")
        row.secret_secondary_enc = encrypt_secret(secondary) if secondary else ""
    if payload.events is not None:
        row.events = _normalize_webhook_events(payload.events)
    if "network_id" in fields:
        row.network_id = await _validate_webhook_network(session, ctx, payload.network_id)
    if payload.enabled is not None:
        row.enabled = bool(payload.enabled)
    if payload.preset is not None:
        row.preset = payload.preset
    if payload.schema_version is not None:
        row.schema_version = payload.schema_version
    await session.flush()
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="webhook.update",
        details={
            "webhook_id": row.id,
            "fields": sorted(fields),
            "network_id": row.network_id,
            "events": list(row.events or []),
            "enabled": bool(row.enabled),
        },
    )
    await session.commit()
    grid_name = None
    if row.network_id is not None:
        grid = await session.get(Network, row.network_id)
        grid_name = grid.name if grid is not None else None
    return _webhook_dict(row, grid_name)


@router.delete("/webhooks/{webhook_id}")
async def delete_webhook(
    webhook_id: int,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    if ctx.org.is_demo:
        raise HTTPException(status_code=403, detail="Демо-организация не может удалять вебхуки")
    row = await _owned_webhook(session, ctx, webhook_id)
    await session.delete(row)
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="webhook.delete",
        details={"webhook_id": webhook_id},
    )
    await session.commit()
    return {"ok": True}


@router.post("/webhooks/deliveries/{delivery_id}/requeue")
async def requeue_webhook_delivery(
    delivery_id: int,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    if ctx.org.is_demo:
        raise HTTPException(status_code=403, detail="Демо-организация не может менять доставки")
    delivery = await requeue_delivery(session, org_id=ctx.org.id, delivery_id=delivery_id)
    if delivery is None:
        raise HTTPException(status_code=404, detail="Доставка не найдена")
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="webhook.delivery_requeue",
        details={"delivery_id": delivery.id, "webhook_id": delivery.webhook_id},
    )
    await session.commit()
    return _delivery_dict(delivery)


@router.get("/webhooks/deliveries")
async def list_all_webhook_deliveries(
    webhook_id: int | None = None,
    status: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    filters = [WebhookDelivery.org_id == ctx.org.id]
    if webhook_id is not None:
        filters.append(WebhookDelivery.webhook_id == webhook_id)
    if status:
        if status not in {"pending", "delivered", "failed"}:
            raise HTTPException(status_code=400, detail="status: pending, delivered или failed")
        filters.append(WebhookDelivery.status == status)
    rows = list(
        (
            await session.execute(
                select(WebhookDelivery)
                .where(*filters)
                .order_by(WebhookDelivery.id.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return {"items": [_delivery_dict(row) for row in rows]}


@router.get("/webhooks/{webhook_id}/deliveries")
async def list_webhook_deliveries(
    webhook_id: int,
    limit: int = Query(default=100, ge=1, le=500),
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    await _owned_webhook(session, ctx, webhook_id)
    rows = list(
        (
            await session.execute(
                select(WebhookDelivery)
                .where(
                    WebhookDelivery.org_id == ctx.org.id,
                    WebhookDelivery.webhook_id == webhook_id,
                )
                .order_by(WebhookDelivery.id.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    return {"webhook_id": webhook_id, "items": [_delivery_dict(row) for row in rows]}


def _cef_escape(value: Any) -> str:
    text = str(value if value is not None else "")
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("\n", "\\n").replace("\r", "\\r")


@router.get("/audit/export")
async def export_audit(
    format: str = Query(default="json"),
    limit: int = Query(default=500, ge=1, le=2000),
    action: str | None = Query(default=None),
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> Any:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    fmt = format.strip().lower()
    if fmt not in {"json", "cef"}:
        raise HTTPException(status_code=400, detail="format: json или cef")
    stmt = select(AuditLog).where(AuditLog.org_id == ctx.org.id)
    if action:
        stmt = stmt.where(AuditLog.action == action)
    rows = list(
        (await session.execute(stmt.order_by(AuditLog.id.desc()).limit(limit))).scalars().all()
    )
    if fmt == "json":
        payload = {
            "schema_version": "1.0",
            "exported_at": datetime.now(UTC).isoformat(),
            "org_id": ctx.org.id,
            "items": [
                {
                    "id": row.id,
                    "actor_type": row.actor_type,
                    "actor_user_id": row.actor_user_id,
                    "action": row.action,
                    "details": reveal_audit_details(row.details),
                    "created_at": row.created_at.isoformat() if row.created_at else None,
                }
                for row in rows
            ],
        }
        return Response(
            content=json.dumps(payload, ensure_ascii=False, indent=2),
            media_type="application/json",
            headers={"Content-Disposition": 'attachment; filename="audit-export.json"'},
        )
    lines: list[str] = []
    for row in rows:
        created_ms = int(row.created_at.timestamp() * 1000) if row.created_at else 0
        details = json.dumps(
            reveal_audit_details(row.details), ensure_ascii=False, separators=(",", ":")
        )
        lines.append(
            "CEF:0|EasyContur|Panel|1.0|{action}|{action}|{sev}|org={org} act={actor} "
            "cs1Label=details cs1={details} rt={rt}".format(
                action=_cef_escape(row.action),
                sev=5,
                org=ctx.org.id,
                actor=_cef_escape(row.actor_user_id or row.actor_type),
                details=_cef_escape(details),
                rt=created_ms,
            )
        )
    return Response(
        content="\n".join(lines) + ("\n" if lines else ""),
        media_type="text/plain; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="audit-export.cef"'},
    )


@router.get("/stats/rule-fp")
async def panel_rule_fp(
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    return await rule_fp_report(session, ctx.org.id)


@router.get("/integrations/capabilities")
async def panel_capabilities(
    ctx: AuthContext = Depends(require_org),
) -> dict[str, Any]:
    _ = ctx
    return capabilities_payload()


class IdentityLinkRequest(BaseModel):
    platform: str
    platform_user_id: str = Field(min_length=1, max_length=120)
    identity_key: str | None = Field(default=None, max_length=80)
    username: str | None = Field(default=None, max_length=120)


@router.get("/identities")
async def panel_list_identities(
    platform: str | None = Query(default=None),
    platform_user_id: str | None = Query(default=None),
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    stmt = select(PlatformIdentity).where(PlatformIdentity.org_id == ctx.org.id)
    if platform:
        stmt = stmt.where(PlatformIdentity.platform == platform.strip().lower())
    if platform_user_id:
        stmt = stmt.where(PlatformIdentity.platform_user_id == platform_user_id.strip())
    rows = list(
        (await session.execute(stmt.order_by(PlatformIdentity.identity_key, PlatformIdentity.id)))
        .scalars()
        .all()
    )
    groups: dict[str, list[dict[str, object]]] = {}
    for row in rows:
        groups.setdefault(row.identity_key, []).append(identity_payload(row))
    return {
        "items": [identity_payload(row) for row in rows],
        "groups": [{"identity_key": key, "identities": value} for key, value in groups.items()],
    }


@router.post("/identities")
async def panel_link_identity(
    payload: IdentityLinkRequest,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    try:
        row = await link_identity(
            session,
            org_id=ctx.org.id,
            platform=payload.platform,
            platform_user_id=payload.platform_user_id,
            identity_key=payload.identity_key,
            username=payload.username,
            created_by_user_id=ctx.user.id,
        )
    except IdentityError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="identity.link",
        details={
            "identity_key": row.identity_key,
            "platform": row.platform,
            "platform_user_id": row.platform_user_id,
        },
    )
    await session.commit()
    return identity_payload(row)


@router.get("/identities/{identity_key}/strikes")
async def panel_identity_strikes(
    identity_key: str,
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    links = list(
        (
            await session.execute(
                select(PlatformIdentity).where(
                    PlatformIdentity.org_id == ctx.org.id,
                    PlatformIdentity.identity_key == identity_key,
                )
            )
        )
        .scalars()
        .all()
    )
    if not links:
        raise HTTPException(status_code=404, detail="Связь аккаунтов не найдена")
    aliases = {row.platform_user_id for row in links}
    chat_ids = list(
        (await session.execute(select(Chat.id).where(Chat.org_id == ctx.org.id))).scalars().all()
    )
    rows = []
    if chat_ids:
        rows = list(
            (
                await session.execute(
                    select(Strike)
                    .where(Strike.chat_id.in_(chat_ids), Strike.platform_user_id.in_(aliases))
                    .order_by(Strike.id.desc())
                    .limit(200)
                )
            )
            .scalars()
            .all()
        )
    return {
        "identity_key": identity_key,
        "platform_user_ids": sorted(aliases),
        "items": [
            {
                "id": row.id,
                "chat_id": row.chat_id,
                "platform_user_id": row.platform_user_id,
                "incident_id": row.incident_id,
                "kind": row.kind,
                "reason": row.reason,
                "active": bool(row.active),
                "created_at": row.created_at.isoformat() if row.created_at else None,
            }
            for row in rows
        ],
    }


@router.delete("/identities/{link_id}")
async def panel_unlink_identity(
    link_id: int,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    deleted = await unlink_identity(session, ctx.org.id, link_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Связь аккаунтов не найдена")
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="identity.unlink",
        details={"link_id": link_id},
    )
    await session.commit()
    return {"ok": True}


@router.get("/audit")
async def list_audit(
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    cursor: str | None = Query(default=None),
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    try:
        cursor_id = decode_cursor_int(cursor)
    except CursorError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    total = int(
        (
            await session.execute(
                select(func.count()).select_from(AuditLog).where(AuditLog.org_id == ctx.org.id)
            )
        ).scalar_one()
    )
    stmt = select(AuditLog).where(AuditLog.org_id == ctx.org.id)
    if cursor_id is not None:
        stmt = stmt.where(AuditLog.id < cursor_id)
    elif offset:
        stmt = stmt.offset(offset)
    fetched = list(
        (await session.execute(stmt.order_by(AuditLog.id.desc()).limit(limit + 1))).scalars().all()
    )
    has_more = len(fetched) > limit
    rows = fetched[:limit]
    next_cursor = encode_cursor({"id": rows[-1].id}) if has_more and rows else None
    return {
        "items": [
            {
                "id": row.id,
                "actor_type": row.actor_type,
                "actor_user_id": row.actor_user_id,
                "action": row.action,
                "details": reveal_audit_details(row.details),
                "created_at": row.created_at.isoformat(),
            }
            for row in rows
        ],
        "total": total,
        "next_cursor": next_cursor,
        "has_more": has_more,
    }


@router.get("/tickets")
async def list_tickets(
    status: str | None = Query(default=None),
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    stmt = select(Ticket).where(Ticket.org_id == ctx.org.id)
    if status:
        normalized = normalize_ticket_status(status)
        if normalized is None:
            raise HTTPException(status_code=400, detail="Некорректный статус тикета")
        if normalized == "resolved":
            stmt = stmt.where(Ticket.status.in_(("resolved", "answered")))
        else:
            stmt = stmt.where(Ticket.status == normalized)
    rows = list((await session.execute(stmt.order_by(Ticket.id.desc()).limit(100))).scalars().all())
    return {"items": [ticket_to_dict(row) for row in rows]}


class TicketReply(BaseModel):
    answer: str = Field(min_length=1, max_length=4000)
    status: str | None = None


class TicketStatusUpdate(BaseModel):
    status: str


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
    next_status = normalize_ticket_status(payload.status) if payload.status else "resolved"
    if next_status is None:
        raise HTTPException(status_code=400, detail="Некорректный статус тикета")
    ticket.answer = payload.answer
    ticket.status = next_status
    ticket.answered_at = datetime.now(UTC)
    ticket.answer_delivered = False
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="ticket.reply",
        details={"ticket_id": ticket.id, "status": ticket.status},
    )
    await session.commit()
    return {"ok": True, "id": ticket.id, "status": ticket.status}


@router.patch("/tickets/{ticket_id}")
async def update_ticket_status(
    ticket_id: int,
    payload: TicketStatusUpdate,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    ticket = await session.get(Ticket, ticket_id)
    if ticket is None or ticket.org_id != ctx.org.id:
        raise HTTPException(status_code=404, detail="Тикет не найден")
    normalized = normalize_ticket_status(payload.status)
    if normalized is None:
        raise HTTPException(status_code=400, detail="Некорректный статус тикета")
    ticket.status = normalized
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="ticket.status",
        details={"ticket_id": ticket.id, "status": ticket.status},
    )
    await session.commit()
    return {"ok": True, "id": ticket.id, "status": ticket.status}


@router.get("/privacy")
async def privacy_info(ctx: AuthContext = Depends(get_auth_context)) -> dict[str, Any]:
    return {
        "title": "Что и зачем мы храним",
        "items": [
            "Текст всех сообщений не хранится: только маскированный контекст (≤300 символов, structural hash) в эфемерном кеше с TTL 30 минут (CONTEXT_CACHE_TTL_SECONDS=1800) без персистентного Redis.",
            "Инциденты хранятся с текстом и контекстом для апелляций и аудита; при включённом ENCRYPT_SENSITIVE_DATA фрагменты шифруются Fernet.",
            "Агрегаты и статистика обезличены либо привязаны к счётчикам активности участников.",
            "Перед отправкой в LLM и внешние API телефоны, карты и email маскируются.",
            "Секреты (API-ключи LLM/TGStat, токены VK) шифруются в БД и не возвращаются наружу; пароли хранятся как scrypt-хеши.",
            "Обращения в поддержку хранятся с редакцией секретов и очищаются после закрытия по TTL.",
        ],
    }


def _require_dsr_admin(ctx: AuthContext) -> None:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    if ctx.role != "owner" and not user_is_superadmin(ctx.user):
        raise HTTPException(
            status_code=403, detail="DSR доступны только владельцу организации или суперадмину"
        )


@router.get("/privacy/export")
async def privacy_export_org(
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _require_dsr_admin(ctx)
    assert ctx.org is not None
    bundle = await export_org_data(session, ctx.org.id)
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="privacy.dsr_export_org",
        details={
            "counts": {key: len(value) for key, value in bundle.items() if isinstance(value, list)}
        },
    )
    await session.commit()
    return bundle


class PrivacyPurgeRequest(BaseModel):
    confirmation: str = ""


@router.post("/privacy/purge")
async def privacy_purge_org(
    payload: PrivacyPurgeRequest,
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _require_dsr_admin(ctx)
    assert ctx.org is not None
    if payload.confirmation != "PURGE":
        raise HTTPException(status_code=400, detail="Для удаления укажите confirmation=PURGE")
    counts = await purge_org_data(session, ctx.org.id)
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="privacy.dsr_purge_org",
        details={"counts": counts},
    )
    await session.commit()
    return {"ok": True, "org_id": ctx.org.id, "counts": counts}


@router.get("/privacy/users/{platform_user_id}/export")
async def privacy_export_user(
    platform_user_id: str,
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _require_dsr_admin(ctx)
    assert ctx.org is not None
    bundle = await export_platform_user_data(session, ctx.org.id, platform_user_id)
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="privacy.dsr_export_user",
        details={"platform_user_id": platform_user_id},
    )
    await session.commit()
    return bundle


@router.post("/privacy/users/{platform_user_id}/purge")
async def privacy_purge_user(
    platform_user_id: str,
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    _require_dsr_admin(ctx)
    assert ctx.org is not None
    if ctx.org.is_demo:
        raise HTTPException(status_code=403, detail="Демо-организация не может выполнять DSR purge")
    counts = await purge_platform_user_data(session, ctx.org.id, platform_user_id)
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="privacy.dsr_purge_user",
        details={"platform_user_id": platform_user_id, "counts": counts},
    )
    await session.commit()
    return {
        "ok": True,
        "org_id": ctx.org.id,
        "platform_user_id": platform_user_id,
        "counts": counts,
    }


class IntegrationsPayload(BaseModel):
    vk_group_id: str | None = None
    vk_group_title: str | None = Field(default=None, max_length=200)
    vk_group_token: str | None = Field(default=None, max_length=1000, repr=False)
    clear_vk_token: bool = False
    vk_callback_secret: str | None = Field(default=None, max_length=200, repr=False)
    clear_vk_callback_secret: bool = False
    vk_confirmation_code: str | None = Field(default=None, max_length=200, repr=False)
    clear_vk_confirmation_code: bool = False
    max_bot_token: str | None = Field(default=None, max_length=1000, repr=False)
    clear_max_token: bool = False
    virustotal_api_key: str | None = Field(
        default=None, pattern=r"^([a-fA-F0-9]{64})?$", repr=False
    )


def _integration_base(url: str) -> str:
    parts = urlsplit(url.strip())
    clean = parts._replace(netloc=parts.netloc.rsplit("@", 1)[-1], query="", fragment="")
    return clean.geturl().rstrip("/")


def _max_integration_dict(org: Organization) -> dict[str, Any]:
    service = MaxService(token="")
    base = _integration_base(get_settings().public_link_base)
    return {
        "token_configured": bool(org.max_bot_token_enc),
        "webhook_url": f"{base}/api/v1/max/webhook?org_id={org.id}",
        "webhook_secret_configured": service.webhook_secret_configured,
        "api_base_url": _integration_base(service.api_base_url),
        "profile": service.profile.name,
    }


async def _vk_integration_dict(session: AsyncSession, org: Organization) -> dict[str, Any]:
    rows = await session.execute(
        select(Chat.external_id, Chat.id)
        .where(Chat.org_id == org.id, Chat.platform == "vk")
        .order_by(Chat.external_id)
    )
    chats = {peer: chat_id for peer, chat_id in rows}
    connected_chat_id = chats.pop(org.vk_group_id, None) if org.vk_group_id else None
    base = _integration_base(get_settings().public_link_base)
    return {
        "group_id": org.vk_group_id,
        "token_configured": bool(org.vk_group_token_enc),
        "callback_secret_configured": bool(org.vk_callback_secret_enc),
        "confirmation_code_configured": bool(org.vk_confirmation_code_enc),
        "callback_url": f"{base}/api/v1/vk/callback",
        "connected_chat_id": connected_chat_id,
        "linked_peer_ids": list(chats),
        "webhook_connected": bool(connected_chat_id and org.vk_group_token_enc),
    }


@router.get("/integrations")
async def get_integrations(
    ctx: AuthContext = Depends(require_org), session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    assert ctx.org is not None
    org = await session.get(Organization, ctx.org.id)
    assert org is not None
    return {
        "vk": await _vk_integration_dict(session, org),
        "max": _max_integration_dict(org),
        "virustotal": {"key_configured": ctx.full_access and bool(org.virustotal_api_key_enc)},
        "notes": {
            "vk": "Бот сообщества видит беседы, только если его добавили. Доступны удаление сообщений, ответы и исключение участников; мута и ограничений в VK нет.",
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
    if ctx.org.is_demo:
        raise HTTPException(status_code=403, detail="Демо-организация не может изменять интеграции")
    org = await session.get(Organization, ctx.org.id)
    assert org is not None
    if payload.virustotal_api_key is not None:
        await require_full_org(ctx)
        org.virustotal_api_key_enc = encrypt_secret(payload.virustotal_api_key) or None
    if payload.vk_group_id is not None:
        group_id = payload.vk_group_id.strip()
        if group_id and (not group_id.isdigit() or len(group_id) > 30):
            raise HTTPException(status_code=400, detail="group_id должен быть числовым")
        org.vk_group_id = group_id or None
    if payload.clear_vk_token:
        org.vk_group_token_enc = None
    elif payload.vk_group_token and payload.vk_group_token.strip():
        org.vk_group_token_enc = encrypt_secret(payload.vk_group_token.strip())
    if payload.clear_vk_callback_secret:
        org.vk_callback_secret_enc = ""
    elif payload.vk_callback_secret and payload.vk_callback_secret.strip():
        org.vk_callback_secret_enc = encrypt_secret(payload.vk_callback_secret.strip())
    if payload.clear_vk_confirmation_code:
        org.vk_confirmation_code_enc = ""
    elif payload.vk_confirmation_code and payload.vk_confirmation_code.strip():
        org.vk_confirmation_code_enc = encrypt_secret(payload.vk_confirmation_code.strip())
    if payload.clear_max_token:
        org.max_bot_token_enc = None
    elif payload.max_bot_token and payload.max_bot_token.strip():
        org.max_bot_token_enc = encrypt_secret(payload.max_bot_token.strip())
    connected_chat_id: int | None = None
    update_group = any(
        (payload.vk_group_id is not None, payload.vk_group_title, payload.vk_group_token)
    )
    if update_group and org.vk_group_id and org.vk_group_token_enc:
        existing = await load_chat(session, "vk", str(org.vk_group_id))
        if existing is not None and existing.org_id != org.id:
            raise HTTPException(
                status_code=409, detail="VK-сообщество уже подключено к другой организации"
            )
        group_id = str(org.vk_group_id)
        chat_title = (
            payload.vk_group_title.strip()
            if payload.vk_group_title and payload.vk_group_title.strip()
            else f"VK сообщество {group_id}"
        )
        chat = await get_or_create_chat(session, "vk", group_id, chat_title, org.id)
        if payload.vk_group_title and payload.vk_group_title.strip():
            chat.title = payload.vk_group_title.strip()
        chat.status = "active"
        chat_settings = ensure_settings(chat)
        await create_initial_policy_version(session, chat, chat_settings, ctx.user.id)
        connected_chat_id = chat.id
    await audit(
        session,
        org_id=org.id,
        actor_user_id=ctx.user.id,
        action="integrations.update",
        details={
            "vk_group_id": org.vk_group_id,
            "vk_token_configured": bool(org.vk_group_token_enc),
            "vk_callback_secret_configured": bool(org.vk_callback_secret_enc),
            "vk_confirmation_code_configured": bool(org.vk_confirmation_code_enc),
            "max_token_configured": bool(org.max_bot_token_enc),
            "virustotal_key_configured": bool(org.virustotal_api_key_enc),
        },
    )
    await session.commit()
    vk_data = await _vk_integration_dict(session, org)
    if connected_chat_id is not None:
        vk_data["connected_chat_id"] = connected_chat_id
    return {
        "ok": True,
        "vk": vk_data,
        "max": _max_integration_dict(org),
        "virustotal": {"key_configured": ctx.full_access and bool(org.virustotal_api_key_enc)},
    }


# ---------------- Analytics (BYOK) ----------------


class AnalyticsConfigPayload(BaseModel):
    tgstat_api_key: str | None = Field(default=None, max_length=500)
    clear_tgstat_api_key: bool = False
    tgstat_channel: str | None = Field(default=None, max_length=120)
    tgstat_enabled: bool | None = None
    vk_stats_enabled: bool | None = None


def _analytics_config_dict(org: Organization) -> dict[str, Any]:
    settings_data = dict(org.analytics_settings or {})
    return {
        "tgstat": {
            "key_configured": bool(org.tgstat_api_key_enc),
            "key_masked": "••••••••" if org.tgstat_api_key_enc else "",
            "channel": settings_data.get("tgstat_channel") or None,
            "enabled": bool(settings_data.get("tgstat_enabled", True)),
        },
        "vk_stats": {
            "group_id": org.vk_group_id,
            "token_configured": bool(org.vk_group_token_enc),
            "enabled": bool(settings_data.get("vk_stats_enabled", True)),
            "available": bool(org.vk_group_id and org.vk_group_token_enc),
        },
        "manual_fallback": True,
        "allowed_hosts": sorted(analytics_service.ALLOWED_ANALYTICS_HOSTS),
        "timeout_seconds": analytics_service.ANALYTICS_TIMEOUT_SECONDS,
        "cache_ttl_seconds": analytics_service.ANALYTICS_CACHE_TTL_SECONDS,
        "key_editable": True,
    }


@router.get("/analytics/config")
async def get_analytics_config(
    ctx: AuthContext = Depends(require_org), session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    assert ctx.org is not None
    org = await session.get(Organization, ctx.org.id)
    assert org is not None
    return _analytics_config_dict(org)


@router.put("/analytics/config")
async def put_analytics_config(
    payload: AnalyticsConfigPayload,
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    if ctx.org.is_demo:
        raise HTTPException(status_code=403, detail="Демо-организация не может менять аналитику")
    org = await session.get(Organization, ctx.org.id)
    assert org is not None
    settings_data = dict(org.analytics_settings or {})
    if payload.clear_tgstat_api_key:
        org.tgstat_api_key_enc = ""
    elif payload.tgstat_api_key and payload.tgstat_api_key.strip():
        org.tgstat_api_key_enc = encrypt_secret(payload.tgstat_api_key.strip())
    if payload.tgstat_channel is not None:
        channel = payload.tgstat_channel.strip()
        if channel and not analytics_service.TGSTAT_CHANNEL_RE.match(channel):
            raise HTTPException(
                status_code=400, detail="Некорректный канал TGStat (например, @channel)"
            )
        if channel:
            settings_data["tgstat_channel"] = channel
        else:
            settings_data.pop("tgstat_channel", None)
    if payload.tgstat_enabled is not None:
        settings_data["tgstat_enabled"] = bool(payload.tgstat_enabled)
    if payload.vk_stats_enabled is not None:
        settings_data["vk_stats_enabled"] = bool(payload.vk_stats_enabled)
    org.analytics_settings = settings_data
    await audit(
        session,
        org_id=org.id,
        actor_user_id=ctx.user.id,
        action="analytics.config_update",
        details={
            "tgstat_key_configured": bool(org.tgstat_api_key_enc),
            "tgstat_channel": settings_data.get("tgstat_channel"),
            "tgstat_enabled": bool(settings_data.get("tgstat_enabled", True)),
            "vk_stats_enabled": bool(settings_data.get("vk_stats_enabled", True)),
        },
    )
    await session.commit()
    return _analytics_config_dict(org)


@router.get("/analytics/overview")
async def analytics_overview(
    days: int = Query(default=7, ge=1, le=90),
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    assert ctx.org is not None
    org = await session.get(Organization, ctx.org.id)
    assert org is not None
    return await analytics_service.get_analytics_overview(session, get_cache(), org, days=days)


@router.post("/analytics/import")
async def analytics_import(
    request: Request,
    format: str = Query(default="csv"),
    ctx: AuthContext = Depends(require_editor),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if ctx.org is None:
        raise HTTPException(status_code=403, detail="Нет организации")
    if ctx.org.is_demo:
        raise HTTPException(
            status_code=403, detail="Демо-организация не может импортировать данные"
        )
    fmt = format.lower().strip()
    if fmt not in {"csv", "json"}:
        raise HTTPException(status_code=400, detail="format: csv или json")
    raw_bytes = await request.body()
    if len(raw_bytes) > 512_000:
        raise HTTPException(status_code=413, detail="Слишком большой файл")
    raw = raw_bytes.decode("utf-8", errors="replace")
    try:
        rows = parse_analytics_import(raw, fmt)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    imported = await store_manual_metrics(session, org_id=ctx.org.id, rows=rows)
    await audit(
        session,
        org_id=ctx.org.id,
        actor_user_id=ctx.user.id,
        action="analytics.import",
        details={"format": fmt, "rows": imported},
    )
    await session.commit()
    return {
        "ok": True,
        "imported": imported,
        "days": sorted({row["day"] for row in rows}),
        "source": "manual",
    }


@router.get("/analytics/export")
async def analytics_export(
    format: str = Query(default="csv"),
    kind: str = Query(default="analytics"),
    days: int = Query(default=7, ge=1, le=180),
    ctx: AuthContext = Depends(require_org),
    session: AsyncSession = Depends(get_db),
) -> Response:
    assert ctx.org is not None
    fmt = format.lower().strip()
    if fmt not in {"csv", "json"}:
        raise HTTPException(status_code=400, detail="format: csv или json")
    org = await session.get(Organization, ctx.org.id)
    assert org is not None
    if kind == "analytics":
        rows: list[dict[str, Any]] = await analytics_export_rows(
            session, get_cache(), org, days=min(days, 90)
        )
        fields = [
            "day",
            "messages",
            "incidents",
            "joins",
            "leaves",
            "join_requests",
            "blocked",
            "raids",
            "views",
            "reach",
            "subscribers",
            "mentions",
            "source",
        ]
        note = "Экспорт аналитики: внутренние метрики, ручной импорт и внешние источники."
    elif kind == "events":
        rows = await events_export_rows(session, org_id=org.id, days=days)
        fields = [
            "timestamp",
            "kind",
            "chat",
            "user_id",
            "username",
            "event_type",
            "status",
            "risk_score",
            "category",
            "verdict",
        ]
        note = "Экспорт событий аудитории и инцидентов за период."
    else:
        raise HTTPException(status_code=400, detail="kind: analytics или events")
    if fmt == "json":
        return Response(
            content=json.dumps({"note": note, "items": rows}, ensure_ascii=False),
            media_type="application/json; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{kind}.json"'},
        )
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({key: ("" if row.get(key) is None else row.get(key)) for key in fields})
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{kind}.csv"'},
    )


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
                "is_demo": bool(org.is_demo),
                "owner_user_id": org.owner_user_id,
                "chats_count": chats_count,
                "members_count": members_count,
                "llm_enabled": bool(org.llm_enabled and (org.byok_key_enc or org.llm_api_key_enc)),
                "llm_daily_token_limit": int(org.llm_daily_token_limit or 0),
                "incident_retention_days": int(org.incident_retention_days or 30),
                "llm_key_configured": bool(org.byok_key_enc or org.llm_api_key_enc),
                "byok_configured": bool(org.byok_key_enc),
                "vk_connected": bool(org.vk_group_id and org.vk_group_token_enc),
                "vk_callback_configured": bool(org.vk_group_id and org.vk_callback_secret_enc),
                "tgstat_key_configured": bool(org.tgstat_api_key_enc),
                "created_at": org.created_at.isoformat(),
            }
        )
    return {"items": items}


@router.get("/superadmin/overview")
async def superadmin_overview(
    ctx: AuthContext = Depends(require_superadmin), session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    total_orgs = int(
        (await session.execute(select(func.count()).select_from(Organization))).scalar_one()
    )
    org_status_rows = (
        await session.execute(
            select(Organization.status, func.count()).group_by(Organization.status)
        )
    ).all()
    orgs_by_status = {str(status): int(count) for status, count in org_status_rows}
    demo_orgs_count = int(
        (
            await session.execute(
                select(func.count()).select_from(Organization).where(Organization.is_demo.is_(True))
            )
        ).scalar_one()
    )
    total_users = int((await session.execute(select(func.count()).select_from(User))).scalar_one())
    chats_by_platform_rows = (
        await session.execute(select(Chat.platform, func.count()).group_by(Chat.platform))
    ).all()
    chats_by_platform = {str(platform): int(count) for platform, count in chats_by_platform_rows}
    total_chats = sum(chats_by_platform.values())
    ticket_rows = (
        await session.execute(select(Ticket.status, func.count()).group_by(Ticket.status))
    ).all()
    tickets_by_status = {status: 0 for status in TICKET_STATUSES}
    tickets_total = 0
    for raw_status, count in ticket_rows:
        normalized = normalize_ticket_status(str(raw_status)) or str(raw_status)
        tickets_by_status[normalized] = tickets_by_status.get(normalized, 0) + int(count)
        tickets_total += int(count)
    operational_orgs = select(Organization.id).where(Organization.is_demo.is_(False))
    incident_count = (
        select(func.count()).select_from(Incident).where(Incident.org_id.in_(operational_orgs))
    )
    incidents_total = int((await session.execute(incident_count)).scalar_one())
    since_day = (datetime.now(UTC) - timedelta(days=7)).strftime("%Y-%m-%d")
    since_dt = datetime.now(UTC) - timedelta(days=7)
    stats_7d = (
        await session.execute(
            select(
                func.coalesce(func.sum(ChatDailyStat.messages_total), 0),
                func.coalesce(func.sum(ChatDailyStat.incidents_total), 0),
                func.coalesce(func.sum(ChatDailyStat.llm_calls), 0),
                func.coalesce(func.sum(ChatDailyStat.llm_cost_micros), 0),
                func.coalesce(func.sum(ChatDailyStat.tokens_saved), 0),
            ).where(ChatDailyStat.day >= since_day, ChatDailyStat.org_id.in_(operational_orgs))
        )
    ).one()
    incidents_7d = int(
        (await session.execute(incident_count.where(Incident.created_at >= since_dt))).scalar_one()
    )
    audience_rows = (
        await session.execute(
            select(AudienceEvent.event_type, func.count())
            .where(AudienceEvent.joined_at >= since_dt, AudienceEvent.org_id.in_(operational_orgs))
            .group_by(AudienceEvent.event_type)
        )
    ).all()
    audience_7d = {str(event_type): int(count) for event_type, count in audience_rows}
    demo_orgs = list(
        (
            await session.execute(
                select(Organization)
                .where(Organization.is_demo.is_(True))
                .order_by(Organization.id.desc())
                .limit(50)
            )
        )
        .scalars()
        .all()
    )
    platform_llm = await _effective_llm_dict(session, None)
    outbox = await outbox_summary(session)
    return {
        "outbox": outbox,
        "organizations": {
            "total": total_orgs,
            "by_status": orgs_by_status,
            "demo": demo_orgs_count,
        },
        "users_total": total_users,
        "chats": {"total": total_chats, "by_platform": chats_by_platform},
        "tickets": {
            "total": tickets_total,
            "by_status": tickets_by_status,
            "unanswered": int(tickets_by_status.get("open", 0))
            + int(tickets_by_status.get("in_progress", 0)),
        },
        "incidents": {"total": incidents_total, "last_7d": incidents_7d},
        "last_7d": {
            "messages": int(stats_7d[0] or 0),
            "incidents": int(stats_7d[1] or 0),
            "llm_calls": int(stats_7d[2] or 0),
            "llm_cost_micros": int(stats_7d[3] or 0),
            "tokens_saved": int(stats_7d[4] or 0),
            "audience_events": audience_7d,
        },
        "demo": {
            "count": demo_orgs_count,
            "restrictions": {
                "is_demo": True,
                "no_real_chats": True,
                "no_integrations": True,
                "no_api_keys": True,
                "llm_limited": True,
                "default_incident_retention_days": 1,
                "note": "Демо-организации изолированы: без подключения реальных чатов, API-ключей, интеграций и внешних вызовов сверх лимитов.",
            },
            "items": [
                {
                    "id": org.id,
                    "name": org.name,
                    "slug": org.slug,
                    "status": org.status,
                    "llm_enabled": bool(
                        org.llm_enabled and (org.byok_key_enc or org.llm_api_key_enc)
                    ),
                    "incident_retention_days": int(org.incident_retention_days or 1),
                    "llm_daily_token_limit": int(org.llm_daily_token_limit or 0),
                    "created_at": org.created_at.isoformat(),
                }
                for org in demo_orgs
            ],
        },
        "platform_llm": {
            "configured": bool(platform_llm.get("api_key_configured")),
            "model": platform_llm.get("model"),
            "enabled": bool(platform_llm.get("enabled", True)),
        },
    }


@router.get("/superadmin/tickets")
async def superadmin_tickets(
    status: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=500),
    ctx: AuthContext = Depends(require_superadmin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    stmt = select(Ticket)
    if status:
        normalized = normalize_ticket_status(status)
        if normalized is None:
            raise HTTPException(status_code=400, detail="Некорректный статус тикета")
        if normalized == "resolved":
            stmt = stmt.where(Ticket.status.in_(("resolved", "answered")))
        else:
            stmt = stmt.where(Ticket.status == normalized)
    rows = list(
        (await session.execute(stmt.order_by(Ticket.id.desc()).limit(limit))).scalars().all()
    )
    org_ids = {row.org_id for row in rows if row.org_id is not None}
    org_names: dict[int, str] = {}
    if org_ids:
        org_rows = (
            await session.execute(
                select(Organization.id, Organization.name).where(Organization.id.in_(org_ids))
            )
        ).all()
        org_names = {int(org_id): str(name) for org_id, name in org_rows}
    return {
        "items": [
            ticket_to_dict(
                row,
                org_name=org_names.get(row.org_id) if row.org_id is not None else None,
            )
            for row in rows
        ]
    }


@router.post("/superadmin/tickets/{ticket_id}/reply")
async def superadmin_ticket_reply(
    ticket_id: int,
    payload: TicketReply,
    ctx: AuthContext = Depends(require_superadmin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    ticket = await session.get(Ticket, ticket_id)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Тикет не найден")
    next_status = normalize_ticket_status(payload.status) if payload.status else "resolved"
    if next_status is None:
        raise HTTPException(status_code=400, detail="Некорректный статус тикета")
    ticket.answer = payload.answer[:4000]
    ticket.status = next_status
    ticket.answered_at = datetime.now(UTC)
    ticket.answer_delivered = False
    await audit(
        session,
        org_id=ticket.org_id,
        actor_user_id=ctx.user.id,
        action="superadmin.ticket_reply",
        details={"ticket_id": ticket.id, "status": ticket.status},
    )
    await session.commit()
    org_name = None
    if ticket.org_id is not None:
        org = await session.get(Organization, ticket.org_id)
        org_name = org.name if org is not None else None
    return {"ok": True, "ticket": ticket_to_dict(ticket, org_name=org_name)}


@router.patch("/superadmin/tickets/{ticket_id}/status")
async def superadmin_ticket_status(
    ticket_id: int,
    payload: TicketStatusUpdate,
    ctx: AuthContext = Depends(require_superadmin),
    session: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    ticket = await session.get(Ticket, ticket_id)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Тикет не найден")
    normalized = normalize_ticket_status(payload.status)
    if normalized is None:
        raise HTTPException(status_code=400, detail="Некорректный статус тикета")
    ticket.status = normalized
    await audit(
        session,
        org_id=ticket.org_id,
        actor_user_id=ctx.user.id,
        action="superadmin.ticket_status",
        details={"ticket_id": ticket.id, "status": ticket.status},
    )
    await session.commit()
    return {"ok": True, "id": ticket.id, "status": ticket.status}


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
    result = await decide_organization(
        session,
        org_id=org_id,
        decision=payload.decision,
        actor_user=ctx.user,
        actor_type="user",
        source="web",
    )
    await session.commit()
    return result


@router.get("/superadmin/settings")
async def superadmin_settings(
    ctx: AuthContext = Depends(require_superadmin), session: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    return {
        "approval_required": True,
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
    before = await _effective_llm_dict(session, None)
    if payload.reset:
        data: dict[str, Any] = {}
    else:
        data = await get_setting(session, "llm", {})
        if payload.provider is not None:
            data["provider"] = payload.provider
        if payload.base_url is not None:
            candidate_url = payload.base_url.strip()
            if candidate_url:
                try:
                    validate_llm_base_url(candidate_url, resolve_dns=True)
                except UnsafeUrlError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
            data["base_url"] = candidate_url
        if payload.model is not None:
            data["model"] = payload.model
        if payload.api_key and payload.api_key.strip():
            data["api_key_enc"] = encrypt_secret(payload.api_key.strip())
        if payload.max_tokens is not None:
            data["max_tokens"] = payload.max_tokens
        if payload.timeout_seconds is not None:
            data["timeout_seconds"] = payload.timeout_seconds
        if payload.enabled is not None:
            data["enabled"] = payload.enabled
        if payload.daily_limit is not None:
            data["daily_limit"] = payload.daily_limit
        if payload.daily_token_limit is not None:
            data["daily_token_limit"] = payload.daily_token_limit
        if payload.input_cost_per_million_micros is not None:
            data["input_cost_per_million_micros"] = payload.input_cost_per_million_micros
        if payload.output_cost_per_million_micros is not None:
            data["output_cost_per_million_micros"] = payload.output_cost_per_million_micros
        if payload.daily_usd_limit_micros is not None:
            data["daily_usd_limit_micros"] = payload.daily_usd_limit_micros
        if payload.prompt_version is not None:
            data["prompt_version"] = payload.prompt_version.strip()
        if payload.strong_provider is not None:
            data["strong_provider"] = payload.strong_provider
        if payload.strong_base_url is not None:
            strong_url = payload.strong_base_url.strip()
            if strong_url:
                try:
                    validate_llm_base_url(strong_url, resolve_dns=True)
                except UnsafeUrlError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
            data["strong_base_url"] = strong_url
        if payload.strong_model is not None:
            data["strong_model"] = payload.strong_model
        if payload.strong_api_key and payload.strong_api_key.strip():
            data["strong_api_key_enc"] = encrypt_secret(payload.strong_api_key.strip())
        if payload.strong_input_cost_per_million_micros is not None:
            data["strong_input_cost_per_million_micros"] = (
                payload.strong_input_cost_per_million_micros
            )
        if payload.strong_output_cost_per_million_micros is not None:
            data["strong_output_cost_per_million_micros"] = (
                payload.strong_output_cost_per_million_micros
            )
    await set_setting(session, "llm", data)
    after = await _effective_llm_dict(session, None)
    audit_fields = (
        "provider",
        "base_url",
        "model",
        "prompt_version",
        "strong_provider",
        "strong_model",
        "strong_base_url",
        "daily_limit",
        "daily_token_limit",
        "daily_usd_limit_micros",
        "input_cost_per_million_micros",
        "output_cost_per_million_micros",
        "enabled",
    )
    await audit(
        session,
        org_id=None,
        actor_user_id=ctx.user.id,
        action="superadmin.llm_update",
        details={
            "model": payload.model,
            "reset": payload.reset,
            "prompt_version": after.get("prompt_version"),
            "before": {key: before.get(key) for key in audit_fields},
            "after": {key: after.get(key) for key in audit_fields},
        },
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
    scope = payload.scope or "platform"
    if scope not in {"platform", "org"}:
        raise HTTPException(status_code=400, detail="scope: platform или org")
    if scope == "platform" and payload.org_id is not None:
        raise HTTPException(status_code=400, detail="platform scope не должен содержать org_id")
    if scope == "org":
        if payload.org_id is None:
            raise HTTPException(status_code=400, detail="org scope требует org_id")
        org = await session.get(Organization, payload.org_id)
        if org is None:
            raise HTTPException(status_code=404, detail="Организация не найдена")
    row = BlacklistEntry(
        scope=scope,
        org_id=payload.org_id if scope == "org" else None,
        kind=payload.kind,
        value=payload.value.strip().lower(),
        reason=payload.reason,
    )
    session.add(row)
    await session.flush()
    await audit(
        session,
        org_id=row.org_id,
        actor_user_id=ctx.user.id,
        action="superadmin.blacklist_add",
        details={"id": row.id, "value": row.value, "scope": scope, "org_id": row.org_id},
    )
    await session.commit()
    return {
        "id": row.id,
        "kind": row.kind,
        "value": row.value,
        "scope": row.scope,
        "org_id": row.org_id,
    }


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
