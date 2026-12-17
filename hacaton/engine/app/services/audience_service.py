"""Сервис аудитории, заявок на вход, капчи, очереди действий и maintenance."""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache.base import Cache
from app.core.events import Action, Event
from app.core.security import new_token
from app.models.entities import (
    DEFAULT_FACE_CONTROL,
    ActionExecution,
    AudienceEvent,
    CaptchaChallenge,
    Chat,
    ChatSettings,
    Incident,
    JoinRequest,
    Organization,
    new_idempotency_key,
)
from app.services.face_control import RiskAssessment
from app.services.policy_service import bump_policy_version
from app.services.stats import audit, dispatch_webhooks
from app.services.support_service import purge_old_tickets

AUDIENCE_TTL_DAYS = 7
JOIN_REQUEST_TTL_HOURS = 48
CAPTCHA_TTL_SECONDS_DEFAULT = 120
BULK_CONFIRM_TTL_SECONDS = 120
ROLLBACK_WINDOW_MIN_DEFAULT = 15
ROLLBACK_WINDOW_MAX = 1440
PENDING_RESULT = {
    "ok": False,
    "pending": True,
    "detail": "ожидает исполнения Telegram-ботом",
}
EXPORT_NOTE = (
    "Telegram Bot API не отдаёт исторических подписчиков до подключения бота — "
    "доступны только события после подключения."
)


def _utc(moment: datetime | None = None) -> datetime:
    value = moment or datetime.now(UTC)
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value


def _user_fields(user: Any) -> tuple[str, str | None]:
    if isinstance(user, dict):
        return str(user.get("id", "")), user.get("username")
    return str(getattr(user, "id", "")), getattr(user, "username", None)


@dataclass(slots=True)
class JoinRequestDecision:
    request: JoinRequest
    actions: list[Action] = field(default_factory=list)
    audience_event: AudienceEvent | None = None

    @property
    def status(self) -> str:
        return self.request.status

    @property
    def mode(self) -> str:
        return self.request.mode

    def __getattr__(self, item: str) -> Any:
        return getattr(self.request, item)


async def record_audience_event(
    session: AsyncSession,
    chat: Chat,
    user: Any,
    event_type: str = "join",
    *,
    invite_link: str | None = None,
    via_folder: bool = False,
    risk_score: int = 0,
    risk_factors: list[str] | None = None,
    status: str = "joined",
    now: datetime | None = None,
) -> AudienceEvent:
    moment = _utc(now)
    user_id, username = _user_fields(user)
    row = AudienceEvent(
        org_id=chat.org_id,
        chat_id=chat.id,
        platform=chat.platform,
        external_chat_id=chat.external_id,
        platform_user_id=user_id,
        username=username,
        invite_link=invite_link,
        via_chat_folder_invite_link=bool(via_folder),
        risk_score=int(risk_score or 0),
        risk_factors=list(risk_factors or []),
        event_type=event_type,
        status=status,
        joined_at=moment,
        expires_at=moment + timedelta(days=AUDIENCE_TTL_DAYS),
        created_at=moment,
    )
    session.add(row)
    await session.flush()
    return row


async def enqueue_action(
    session: AsyncSession,
    *,
    org_id: int,
    chat: Chat,
    action_type: str,
    action_payload: dict[str, Any],
    chat_external_id: str,
    verdict: dict[str, Any],
    attempt_extra: dict[str, Any] | None = None,
) -> ActionExecution:
    attempt: dict[str, Any] = {
        "type": action_type,
        "payload": action_payload,
        "chat_id": chat_external_id,
    }
    if attempt_extra:
        attempt.update(attempt_extra)
    moment = _utc()
    row = ActionExecution(
        org_id=org_id,
        chat_id=chat.id,
        incident_id=None,
        platform=chat.platform,
        external_chat_id=chat_external_id,
        message_id=action_payload.get("message_id") if isinstance(action_payload, dict) else None,
        action_type=action_type,
        verdict=dict(verdict or {}),
        attempt=attempt,
        result=dict(PENDING_RESULT),
        ok=False,
        idempotency_key=new_idempotency_key(),
        status="pending",
        attempts=0,
        max_attempts=5,
        next_attempt_at=moment,
        diagnostics={},
    )
    session.add(row)
    await session.flush()
    return row


async def create_join_request(
    session: AsyncSession,
    chat: Chat,
    settings: ChatSettings,
    event: Event,
    risk: RiskAssessment,
    cache: Cache | None = None,
) -> JoinRequestDecision:
    moment = _utc()
    user = event.user
    if user is None:
        raise ValueError("join request без пользователя")
    fc = {**DEFAULT_FACE_CONTROL, **(settings.face_control or {})}
    try:
        medium_threshold = int(fc.get("medium_threshold", 40))
    except (TypeError, ValueError):
        medium_threshold = 40
    join_cfg = dict(settings.join_requests or {})
    mode = str(join_cfg.get("mode", "auto") or "auto")
    auto_check = (
        chat.platform == "telegram" and (settings.advanced or {}).get("join_check_enabled") is True
    )
    if auto_check:
        mode = "auto"
    try:
        delay_minutes = int(join_cfg.get("delay_minutes", 5) or 0)
    except (TypeError, ValueError):
        delay_minutes = 5

    status = "pending"
    actions: list[Action] = []
    available_at: datetime | None = None
    decided_at: datetime | None = None

    folder_blocked = (
        bool(fc.get("enabled", False))
        and bool(event.via_chat_folder_invite_link)
        and bool(fc.get("block_folder_invites", False))
    )
    if folder_blocked or (auto_check and (risk.band == "high" or risk.external_flagged)):
        status = "rejected"
        decided_at = moment
        actions.append(
            Action(
                type="decline_join_request",
                user_id=str(user.id),
                params={
                    "invite_link": event.invite_link,
                    "via_folder": bool(event.via_chat_folder_invite_link),
                },
            )
        )
    elif mode == "manual" or (auto_check and risk.band != "low"):
        status = "pending"
    elif mode == "delayed" and delay_minutes > 0:
        status = "delayed"
        available_at = moment + timedelta(minutes=delay_minutes)
    elif mode == "delayed":
        if risk.score < medium_threshold:
            status = "approved"
            decided_at = moment
            actions.append(Action(type="approve_join_request", user_id=str(user.id)))
        else:
            status = "pending"
    else:
        if risk.score < medium_threshold:
            status = "approved"
            decided_at = moment
            actions.append(Action(type="approve_join_request", user_id=str(user.id)))
        else:
            status = "pending"

    request = JoinRequest(
        org_id=chat.org_id,
        chat_id=chat.id,
        platform=chat.platform,
        platform_user_id=str(user.id),
        username=user.username,
        invite_link=event.invite_link,
        risk_score=int(risk.score),
        risk_factors=list(risk.factors),
        status=status,
        mode=mode,
        created_at=moment,
        available_at=available_at,
        decided_at=decided_at,
        expires_at=moment + timedelta(hours=JOIN_REQUEST_TTL_HOURS),
    )
    session.add(request)
    await session.flush()
    audience_event = await record_audience_event(
        session,
        chat,
        user,
        "join_request",
        invite_link=event.invite_link,
        via_folder=event.via_chat_folder_invite_link,
        risk_score=risk.score,
        risk_factors=risk.factors,
        status=status,
        now=moment,
    )
    if status in {"approved", "rejected"}:
        await dispatch_webhooks(
            session,
            org_id=chat.org_id,
            event="join_request",
            payload={
                "request_id": request.id,
                "chat_id": chat.external_id,
                "user_id": str(user.id),
                "status": status,
                "decision": status,
                "risk_score": int(risk.score),
                "source": "auto",
            },
            network_id=chat.network_id,
        )
    return JoinRequestDecision(request=request, actions=actions, audience_event=audience_event)


async def release_delayed_join_requests(
    session: AsyncSession, cache: Cache | None = None, now: datetime | None = None
) -> dict[str, int]:
    moment = _utc(now)
    stmt = select(JoinRequest).where(
        JoinRequest.status == "delayed",
        JoinRequest.available_at.is_not(None),
        JoinRequest.available_at <= moment,
        JoinRequest.expires_at > moment,
    )
    delayed_rows = list((await session.execute(stmt)).scalars().all())
    released = 0
    to_pending = 0
    for request in delayed_rows:
        settings = await session.get(ChatSettings, request.chat_id)
        fc = {**DEFAULT_FACE_CONTROL, **((settings.face_control if settings else None) or {})}
        try:
            medium_threshold = int(fc.get("medium_threshold", 40))
        except (TypeError, ValueError):
            medium_threshold = 40
        if int(request.risk_score) < medium_threshold:
            request.status = "approved"
            request.decided_at = moment
            chat = await session.get(Chat, request.chat_id)
            if chat is not None:
                await enqueue_action(
                    session,
                    org_id=request.org_id,
                    chat=chat,
                    action_type="approve_join_request",
                    action_payload={
                        "type": "approve_join_request",
                        "user_id": request.platform_user_id,
                        "params": {"request_id": request.id},
                    },
                    chat_external_id=chat.external_id,
                    verdict={
                        "source": "join_request_delayed",
                        "request_id": request.id,
                        "risk_score": request.risk_score,
                    },
                    attempt_extra={"request_id": request.id},
                )
                await dispatch_webhooks(
                    session,
                    org_id=request.org_id,
                    event="join_request",
                    payload={
                        "request_id": request.id,
                        "chat_id": chat.external_id,
                        "user_id": request.platform_user_id,
                        "status": "approved",
                        "decision": "approved",
                        "risk_score": request.risk_score,
                        "source": "delayed_release",
                    },
                    network_id=chat.network_id,
                )
            released += 1
        else:
            request.status = "pending"
            to_pending += 1

    expire_stmt = select(JoinRequest).where(
        JoinRequest.status.in_(("pending", "delayed")),
        JoinRequest.expires_at <= moment,
    )
    expired_rows = list((await session.execute(expire_stmt)).scalars().all())
    for request in expired_rows:
        request.status = "expired"
        request.decided_at = moment
    await session.flush()
    return {
        "released": released,
        "pending": to_pending,
        "expired": len(expired_rows),
    }


async def expire_captcha_challenges(
    session: AsyncSession, cache: Cache | None = None, now: datetime | None = None
) -> int:
    moment = _utc(now)
    stmt = (
        select(CaptchaChallenge)
        .where(CaptchaChallenge.status == "pending", CaptchaChallenge.expires_at <= moment)
        .with_for_update()
    )
    rows = list((await session.execute(stmt)).scalars().all())
    for challenge in rows:
        challenge.status = "expired"
        challenge.resolved_at = moment
        chat = await session.get(Chat, challenge.chat_id)
        org = await session.get(Organization, challenge.org_id)
        if (
            chat
            and chat.org_id == challenge.org_id
            and chat.status == "active"
            and not chat.shadow_mode
            and chat.mode != "off"
            and org
            and not org.is_demo
            and not org.shadow_mode
            and org.status == "approved"
            and not org.deleted_at
        ):
            await enqueue_action(
                session,
                org_id=challenge.org_id,
                chat=chat,
                action_type="kick",
                action_payload={
                    "type": "kick",
                    "user_id": challenge.platform_user_id,
                    "text": "Проверка не пройдена",
                    "params": {},
                },
                chat_external_id=chat.external_id,
                verdict={
                    "source": "captcha_expired",
                    "challenge_id": challenge.id,
                    "risk_score": challenge.risk_score,
                },
                attempt_extra={"challenge_id": challenge.id, "source": "captcha_expired"},
            )
            session.add(
                AudienceEvent(
                    org_id=challenge.org_id,
                    chat_id=challenge.chat_id,
                    platform=challenge.platform,
                    external_chat_id=chat.external_id,
                    platform_user_id=challenge.platform_user_id,
                    username=challenge.username,
                    invite_link=None,
                    via_chat_folder_invite_link=False,
                    risk_score=challenge.risk_score,
                    risk_factors=["captcha_expired"],
                    event_type="captcha",
                    status="captcha_failed",
                    joined_at=moment,
                    expires_at=moment + timedelta(days=AUDIENCE_TTL_DAYS),
                    created_at=moment,
                )
            )
    await session.flush()
    return len(rows)


async def purge_expired_metadata(
    session: AsyncSession, now: datetime | None = None
) -> dict[str, int]:
    moment = _utc(now)
    counts: dict[str, int] = {}
    for key, model in (
        ("audience_events", AudienceEvent),
        ("join_requests", JoinRequest),
        ("captcha_challenges", CaptchaChallenge),
    ):
        result = await session.execute(delete(model).where(model.expires_at <= moment))
        rowcount = getattr(result, "rowcount", 0)
        counts[key] = int(rowcount) if isinstance(rowcount, int) and rowcount > 0 else 0
    await session.flush()
    return counts


async def run_maintenance(
    session: AsyncSession, cache: Cache, now: datetime | None = None
) -> dict[str, int]:
    moment = _utc(now)
    captcha_expired = await expire_captcha_challenges(session, cache, now=moment)
    delayed = await release_delayed_join_requests(session, cache, now=moment)

    ro_lifted = 0
    settings_stmt = select(ChatSettings).where(
        ChatSettings.lockdown.is_(True),
        ChatSettings.ro_until.is_not(None),
        ChatSettings.ro_until <= moment,
    )
    for settings in (await session.execute(settings_stmt)).scalars().all():
        chat = await session.get(Chat, settings.chat_id)
        settings.lockdown = False
        settings.ro_until = None
        if chat is not None:
            await bump_policy_version(session, chat, settings, created_by_user_id=None)
            await enqueue_action(
                session,
                org_id=chat.org_id,
                chat=chat,
                action_type="unrestrict_chat",
                action_payload={"type": "unrestrict_chat", "params": {"readonly": False}},
                chat_external_id=chat.external_id,
                verdict={"source": "ro_auto_expire", "minutes_elapsed": True},
                attempt_extra={"source": "ro_auto_expire"},
            )
            ro_lifted += 1

    purged = await purge_expired_metadata(session, now=moment)
    tickets_purged = await purge_old_tickets(session)
    await session.flush()
    return {
        "captcha_expired": captcha_expired,
        "captchas_expired": captcha_expired,
        "delayed_released": delayed["released"],
        "released": delayed["released"],
        "delayed_pending": delayed["pending"],
        "join_requests_expired": delayed["expired"],
        "expired": delayed["expired"],
        "ro_lifted": ro_lifted,
        "audience_events_purged": purged["audience_events"],
        "purged_audience_events": purged["audience_events"],
        "join_requests_purged": purged["join_requests"],
        "purged_join_requests": purged["join_requests"],
        "captcha_challenges_purged": purged["captcha_challenges"],
        "purged_captcha_challenges": purged["captcha_challenges"],
        "tickets_purged": tickets_purged,
    }


class ConfirmationError(ValueError):
    """Одноразовый confirmation token отсутствует/неверен/несовпадает."""


async def rollback_preview(
    session: AsyncSession,
    cache: Cache,
    *,
    org_id: int,
    chat: Chat,
    window_minutes: int = ROLLBACK_WINDOW_MIN_DEFAULT,
    invite_link: str | None = None,
    actor_id: int | None = None,
    limit: int = 500,
    now: datetime | None = None,
) -> dict[str, Any]:
    moment = _utc(now)
    window = max(1, min(ROLLBACK_WINDOW_MAX, int(window_minutes or ROLLBACK_WINDOW_MIN_DEFAULT)))
    since = moment - timedelta(minutes=window)
    stmt = select(AudienceEvent).where(
        AudienceEvent.org_id == org_id,
        AudienceEvent.chat_id == chat.id,
        AudienceEvent.event_type.in_(("join", "chat_member")),
        AudienceEvent.rolled_back_at.is_(None),
        AudienceEvent.joined_at >= since,
    )
    if invite_link:
        stmt = stmt.where(AudienceEvent.invite_link == invite_link)
    rows = list(
        (await session.execute(stmt.order_by(AudienceEvent.joined_at.asc()).limit(limit)))
        .scalars()
        .all()
    )
    event_ids = [row.id for row in rows]
    token = secrets.token_urlsafe(24)
    scoped = cache.scope(org_id=org_id)
    await scoped.set(
        f"bulk_confirm:{token}",
        {
            "action": "rollback_wave",
            "org_id": org_id,
            "chat_id": chat.id,
            "actor_id": actor_id,
            "invite_link": invite_link,
            "window_minutes": window,
            "event_ids": event_ids,
        },
        BULK_CONFIRM_TTL_SECONDS,
    )
    return {
        "confirmation_token": token,
        "expires_in": BULK_CONFIRM_TTL_SECONDS,
        "count": len(event_ids),
        "window_minutes": window,
        "invite_link": invite_link,
        "preview": [
            {
                "id": row.id,
                "user_id": row.platform_user_id,
                "username": row.username,
                "invite_link": row.invite_link,
                "joined_at": row.joined_at.isoformat() if row.joined_at else None,
                "risk_score": row.risk_score,
                "event_type": row.event_type,
            }
            for row in rows
        ],
        "note": EXPORT_NOTE,
    }


async def rollback_apply(
    session: AsyncSession,
    cache: Cache,
    *,
    org_id: int,
    chat: Chat,
    confirmation_token: str,
    actor_id: int | None = None,
    window_minutes: int | None = None,
    invite_link: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    token = (confirmation_token or "").strip()
    if not token:
        raise ConfirmationError("Требуется подтверждение")
    scoped = cache.scope(org_id=org_id)
    key = f"bulk_confirm:{token}"
    payload = await scoped.get(key)
    if not isinstance(payload, dict):
        raise ConfirmationError("Требуется подтверждение")
    if payload.get("action") != "rollback_wave":
        raise ConfirmationError("Требуется подтверждение")
    if int(payload.get("org_id") or 0) != org_id:
        raise ConfirmationError("Требуется подтверждение")
    if int(payload.get("chat_id") or 0) != chat.id:
        raise ConfirmationError("Требуется подтверждение")
    actor_raw = payload.get("actor_id")
    if actor_raw is not None and actor_id is not None and int(str(actor_raw)) != int(actor_id):
        raise ConfirmationError("Требуется подтверждение")
    token_invite = payload.get("invite_link")
    if invite_link is not None and (invite_link or None) != (token_invite or None):
        raise ConfirmationError("Требуется подтверждение")
    token_window = int(payload.get("window_minutes") or ROLLBACK_WINDOW_MIN_DEFAULT)
    if window_minutes is not None and int(window_minutes) != token_window:
        raise ConfirmationError("Требуется подтверждение")
    event_ids = [int(item) for item in (payload.get("event_ids") or [])]
    await scoped.delete(key)
    if not event_ids:
        return {
            "ok": True,
            "rolled_back": 0,
            "executions": 0,
            "execution_ids": [],
            "users": 0,
        }
    moment = _utc(now)
    stmt = select(AudienceEvent).where(
        AudienceEvent.org_id == org_id,
        AudienceEvent.chat_id == chat.id,
        AudienceEvent.id.in_(event_ids),
        AudienceEvent.rolled_back_at.is_(None),
        AudienceEvent.event_type.in_(("join", "chat_member")),
    )
    if token_invite:
        stmt = stmt.where(AudienceEvent.invite_link == token_invite)
    rows = list((await session.execute(stmt.order_by(AudienceEvent.id.asc()))).scalars().all())
    groups: dict[str, list[int]] = {}
    for row in rows:
        row.rolled_back_at = moment
        row.status = "rolled_back"
        groups.setdefault(row.platform_user_id, []).append(row.id)
    execution_ids: list[int] = []
    for user_id, ids in groups.items():
        execution = await enqueue_action(
            session,
            org_id=org_id,
            chat=chat,
            action_type="kick",
            action_payload={
                "type": "kick",
                "user_id": user_id,
                "text": "Откат волны накрутки",
                "params": {},
            },
            chat_external_id=chat.external_id,
            verdict={
                "source": "rollback_wave",
                "invite_link": token_invite,
                "window_minutes": token_window,
                "actor_user_id": actor_id,
            },
            attempt_extra={"source": "rollback_wave", "event_ids": ids},
        )
        execution_ids.append(execution.id)
    await session.flush()
    await audit(
        session,
        org_id=org_id,
        actor_user_id=actor_id,
        action="audience.rollback",
        details={
            "chat_id": chat.id,
            "invite_link": token_invite,
            "window_minutes": token_window,
            "rolled_back": len(rows),
            "executions": execution_ids,
        },
    )
    return {
        "ok": True,
        "rolled_back": len(rows),
        "executions": len(execution_ids),
        "execution_ids": execution_ids,
        "users": len(groups),
    }


EXPORT_FIELDS: dict[str, list[str]] = {
    "audience": [
        "joined_at",
        "chat",
        "user_id",
        "username",
        "invite_link",
        "event_type",
        "risk_score",
        "status",
        "rolled_back_at",
    ],
    "incidents": [
        "created_at",
        "id",
        "chat",
        "user_id",
        "username",
        "category",
        "verdict",
        "score",
        "action_taken",
        "status",
    ],
}


async def export_rows(
    session: AsyncSession,
    *,
    org_id: int,
    kind: str,
    chat_id: int | None = None,
    days: int = 7,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    moment = _utc(now)
    since = moment - timedelta(days=max(1, int(days or 7)))
    if kind == "audience":
        stmt = select(AudienceEvent).where(
            AudienceEvent.org_id == org_id,
            AudienceEvent.joined_at >= since,
        )
        if chat_id is not None:
            stmt = stmt.where(AudienceEvent.chat_id == chat_id)
        rows = list(
            (await session.execute(stmt.order_by(AudienceEvent.joined_at.desc()))).scalars().all()
        )
        return [
            {
                "joined_at": row.joined_at.isoformat() if row.joined_at else None,
                "chat": row.external_chat_id,
                "user_id": row.platform_user_id,
                "username": row.username or "",
                "invite_link": row.invite_link or "",
                "event_type": row.event_type,
                "risk_score": row.risk_score,
                "status": row.status,
                "rolled_back_at": row.rolled_back_at.isoformat() if row.rolled_back_at else "",
            }
            for row in rows
        ]
    if kind == "incidents":
        stmt = select(Incident).where(
            Incident.org_id == org_id,
            Incident.created_at >= since,
        )
        if chat_id is not None:
            stmt = stmt.where(Incident.chat_id == chat_id)
        rows = list(
            (await session.execute(stmt.order_by(Incident.created_at.desc()))).scalars().all()
        )
        return [
            {
                "created_at": row.created_at.isoformat() if row.created_at else None,
                "id": row.id,
                "chat": row.external_chat_id,
                "user_id": row.platform_user_id or "",
                "username": row.username or "",
                "category": row.category or "",
                "verdict": row.verdict or "",
                "score": row.score,
                "action_taken": row.action_taken or "",
                "status": row.status or "",
            }
            for row in rows
        ]
    raise ValueError("kind: audience или incidents")


def new_confirmation_token() -> str:
    return new_token("")
