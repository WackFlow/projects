"""Обработка событий площадок: preflight, конвейер, решение и действия."""

from __future__ import annotations

import hashlib
import math
import re
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.cache.base import Cache, get_cache, get_context_cache
from app.cache.keys import ScopedCache
from app.config import get_settings
from app.core.events import Action, Event, EventResponse
from app.core.security import decrypt_secret, hash_token
from app.db import set_tenant_context
from app.models.entities import (
    DEFAULT_CONTENT_FILTERS,
    DEFAULT_FACE_CONTROL,
    DEFAULT_JOIN_REQUESTS,
    BlacklistEntry,
    CaptchaChallenge,
    Chat,
    ChatSettings,
    Incident,
    JoinRequest,
    Organization,
    Strike,
    UserActivity,
)
from app.pipeline.base import Category, Finding, as_dict
from app.pipeline.links import extract_links
from app.pipeline.metadata import inspect_message_metadata
from app.pipeline.normalize import mask_pii, normalize_text
from app.services import ingress
from app.services.analysis_service import AnalysisOutcome, analyze_text
from app.services.audience_service import (
    create_join_request,
    enqueue_action,
    record_audience_event,
)
from app.services.behavior_service import (
    forward_blast_finding,
    join_to_first_link_finding,
    record_join_timestamp,
)
from app.services.chat_binding import telegram_group
from app.services.face_control import (
    RiskAssessment,
    assess_join_risk,
    check_external_reputation,
)
from app.services.identity_service import resolve_identity_aliases
from app.services.media_policy import AdapterEvent, deletion_rule, inspect_media
from app.services.metrics_service import record_cache_hit
from app.services.policy_service import create_initial_policy_version
from app.services.quota_service import (
    enforce_chat_quota,
    enforce_event_rate_quota,
    enforce_message_quota,
)
from app.services.simhash import assign_simhash_cluster
from app.services.split_messages import SHORT, SplitWindow
from app.services.stats import audit, bump_daily_stat, create_incident, dispatch_webhooks

CONNECT_HINT = (
    "Этот чат ещё не подключён к платформе. Добавьте бота-конфигуратора, чтобы зарегистрировать "
    "организацию, или подключите чат командой /link <код> из панели."
)


def _merge_captions(event: Event) -> Event:
    message = event.message
    if not message or event.platform not in {"vk", "max"}:
        return event
    parts = [message.text.strip()]
    for caption in (message.caption, *(item.get("caption") for item in message.attachments)):
        if isinstance(caption, str) and (value := caption.strip()) and value not in parts:
            parts.append(value)
    if len(parts) == 1:
        return event
    text = "\n".join(filter(None, parts))
    merged = message.model_copy(update={"text": text})
    return event.model_copy(update={"message": merged})


class ChatOwnershipError(Exception):
    """Чат принадлежит другой организации или организация недоступна."""


class DemoIngestError(ChatOwnershipError):
    """Приём событий для демо-организации запрещён."""


def _parse_hhmm(value: Any, default: tuple[int, int]) -> tuple[int, int]:
    try:
        raw = str(value).strip()
        hours_text, minutes_text = raw.split(":", 1)
        hours = int(hours_text)
        minutes = int(minutes_text)
        if 0 <= hours <= 23 and 0 <= minutes <= 59:
            return hours, minutes
    except (TypeError, ValueError):
        pass
    return default


def in_night_window(
    now: datetime | None = None,
    start: str = "23:00",
    end: str = "07:00",
) -> bool:
    """Проверить попадание UTC-времени в ночное окно (включая переход через полночь)."""
    moment = now or datetime.now(UTC)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    current = moment.astimezone(UTC).time()
    start_hm = _parse_hhmm(start, (23, 0))
    end_hm = _parse_hhmm(end, (7, 0))
    start_minutes = start_hm[0] * 60 + start_hm[1]
    end_minutes = end_hm[0] * 60 + end_hm[1]
    current_minutes = current.hour * 60 + current.minute
    if start_minutes == end_minutes:
        return True
    if start_minutes < end_minutes:
        return start_minutes <= current_minutes < end_minutes
    return current_minutes >= start_minutes or current_minutes < end_minutes


def _night_mode_active(
    settings: ChatSettings, now: datetime | None = None
) -> dict[str, Any] | None:
    antiraid = settings.antiraid or {}
    night = antiraid.get("night_mode")
    if not isinstance(night, dict) or not night.get("enabled"):
        return None
    if in_night_window(now, str(night.get("start", "23:00")), str(night.get("end", "07:00"))):
        return night
    return None


async def load_chat(session: AsyncSession, platform: str, external_id: str) -> Chat | None:
    stmt = (
        select(Chat)
        .options(selectinload(Chat.settings))
        .where(Chat.platform == platform, Chat.external_id == str(external_id))
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_or_create_chat(
    session: AsyncSession, platform: str, external_id: str, title: str | None, org_id: int
) -> Chat:
    chat = await load_chat(session, platform, external_id)
    if chat is not None:
        if title and chat.title != title:
            chat.title = title
        settings = ensure_settings(chat)
        await session.flush()
        await create_initial_policy_version(session, chat, settings)
        await session.flush()
        return chat
    org = await session.get(Organization, org_id)
    if org is not None:
        await enforce_chat_quota(session, org)
    chat = Chat(org_id=org_id, platform=platform, external_id=str(external_id), title=title)
    session.add(chat)
    await session.flush()
    chat_settings = ChatSettings(chat_id=chat.id)
    chat.settings = chat_settings
    session.add(chat_settings)
    await session.flush()
    await create_initial_policy_version(session, chat, chat_settings)
    await session.flush()
    return chat


def ensure_settings(chat: Chat) -> ChatSettings:
    if chat.settings is None:
        settings = ChatSettings(chat_id=chat.id)
        chat.settings = settings
    return chat.settings


def _is_privileged(
    chat: Chat, settings: ChatSettings, user_id: str, username: str | None, is_admin: bool
) -> bool:
    if is_admin:
        return True
    if user_id in (settings.admins or []):
        return True
    if user_id in (settings.whitelist or []):
        return True
    return bool(username and username.lower() in {w.lower() for w in (settings.whitelist or [])})


async def _update_activity(
    session: AsyncSession,
    chat: Chat,
    user_id: str,
    username: str | None,
    *,
    is_message: bool,
) -> UserActivity:
    now = datetime.now(UTC)
    stmt = select(UserActivity).where(
        UserActivity.chat_id == chat.id,
        UserActivity.platform_user_id == str(user_id),
    )
    activity = (await session.execute(stmt)).scalar_one_or_none()
    if activity is None:
        activity = UserActivity(
            chat_id=chat.id,
            platform_user_id=str(user_id),
            username=username,
            messages_count=1 if is_message else 0,
            first_seen=now,
            last_seen=now,
        )
        session.add(activity)
    else:
        if is_message:
            activity.messages_count += 1
        activity.username = username or activity.username
        activity.last_seen = now
    await session.flush()
    return activity


def _incident_cards(
    chat: Chat,
    settings: ChatSettings,
    text: str,
    *,
    incident_id: int | None = None,
    review: bool = False,
) -> list[Action]:
    # An empty target falls back to the source group in the adapters. Never emit one.
    targets = []
    log = (chat.log_chat_id or "").strip()
    if (
        log
        and log != chat.external_id
        and (chat.platform != "telegram" or re.fullmatch(r"-?[1-9][0-9]{0,15}", log))
    ):
        targets.append(log)
    if (settings.advanced or {}).get("incident_cards_in_group") is True:
        targets.append(chat.external_id)
    cards = []
    for target in targets:
        params: dict[str, Any] = {"log_chat_id": target}
        if incident_id is not None:
            params["incident_id"] = incident_id
        if review and target == chat.external_id:
            params["review"] = True
        cards.append(Action(type="notify", text=text, params=params))
    return cards


def _review_notice(incident: Incident, outcome: AnalysisOutcome, brand: str) -> str:
    top = outcome.findings[0] if outcome.findings else None
    lines = [
        f"⚠️ Инцидент #{incident.id} — {brand}",
        f"Категория: {outcome.category or 'RULES'} | Оценка: {outcome.score}",
        f"Причина: {outcome.explanation or (top.title if top else 'нарушение')}",
        f"Пользователь: {incident.username or incident.platform_user_id}",
        f"Текст: {incident.text[:300]}",
    ]
    return "\n".join(lines)


def _warning_text(outcome: AnalysisOutcome, stage_action: str) -> str:
    reason = outcome.explanation or "нарушение правил чата"
    if stage_action == "warn":
        return f"⚠️ Предупреждение: {reason}"
    if stage_action == "mute":
        return f"🔇 Вы ограничены в отправке сообщений: {reason}"
    if stage_action == "ban":
        return f"🚫 Вы забанены: {reason}"
    if stage_action == "kick":
        return f"👢 Вы удалены из чата: {reason}"
    return f"Нарушение: {reason}"


async def _count_active_strikes(session: AsyncSession, chat_id: int, user_id: str) -> int:
    now = datetime.now(UTC)
    stmt = (
        select(func.count())
        .select_from(Strike)
        .where(
            Strike.chat_id == chat_id,
            Strike.platform_user_id == str(user_id),
            Strike.active.is_(True),
            (Strike.expires_at.is_(None)) | (Strike.expires_at > now),
        )
    )
    return int((await session.execute(stmt)).scalar_one())


def _pick_stage(matrix: list[dict[str, Any]], strike_number: int) -> dict[str, Any]:
    if not matrix:
        matrix = [
            {"strike": 1, "action": "warn"},
            {"strike": 2, "action": "mute", "minutes": 60},
            {"strike": 3, "action": "ban"},
        ]
    chosen = matrix[-1]
    for stage in sorted(matrix, key=lambda item: int(item.get("strike", 0))):
        if int(stage.get("strike", 0)) <= strike_number:
            chosen = stage
    return chosen


async def _check_raid_duplicate(
    cache: Cache,
    user_id: str,
    text: str,
    antiraid: dict[str, Any],
) -> bool:
    if not antiraid.get("enabled", False):
        return False
    normalized = normalize_text(text)
    if len(normalized) < 12:
        return False
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:24]
    key = f"dup:{digest}"
    # This is a JSON value written with SET, not a Redis list.
    entries = await cache.get(key)
    updated = [e for e in entries if isinstance(e, dict)] if isinstance(entries, list) else []
    if not any(e.get("u") == user_id for e in updated):
        updated.append({"u": user_id, "t": int(time.time())})
    await cache.set(key, updated, 180)
    threshold = int(antiraid.get("duplicate_threshold", 3))
    return len({e.get("u") for e in updated}) >= threshold


def _llm_response_kwargs(outcome: AnalysisOutcome) -> dict[str, Any]:
    return {
        "requires_manual_review": outcome.requires_manual_review,
        "llm_called": outcome.llm_called,
        "llm_cached": outcome.llm_cached,
        "llm_skipped": outcome.llm_skipped,
        "llm_failed": outcome.llm_failed,
        "llm_failure_reason": outcome.llm_failure_reason,
        "prompt_tokens": outcome.prompt_tokens,
        "completion_tokens": outcome.completion_tokens,
        "cost_micros": outcome.cost_micros,
        "llm_used": outcome.llm_used,
        "tokens_saved": outcome.tokens_saved,
        "reason_code": outcome.reason_code,
        "llm_tier": outcome.llm_tier,
        "llm_provider": outcome.llm_provider,
        "llm_model": outcome.llm_model,
        "llm_prompt_version": outcome.llm_prompt_version,
        "llm_deflected": outcome.llm_deflected,
    }


def _stat_kwargs(outcome: AnalysisOutcome) -> dict[str, Any]:
    return {
        "layer": outcome.layer,
        "llm_calls": 1 if outcome.llm_called else 0,
        "llm_cached_calls": 1 if outcome.llm_cached else 0,
        "llm_skipped_calls": 1 if outcome.llm_skipped else 0,
        "llm_limit_skips": 1 if outcome.llm_status.startswith("limit_") else 0,
        "llm_failed_calls": 1 if outcome.llm_failed else 0,
        "llm_prompt_tokens": outcome.prompt_tokens,
        "llm_completion_tokens": outcome.completion_tokens,
        "llm_cost_micros": outcome.cost_micros,
        "llm_deflected_calls": 1 if outcome.llm_deflected else 0,
        "tokens_saved": outcome.tokens_saved,
    }


def _llm_incident_kwargs(outcome: AnalysisOutcome) -> dict[str, Any]:
    return {
        "reason_code": outcome.reason_code,
        "llm_provider": outcome.llm_provider,
        "llm_model": outcome.llm_model,
        "llm_tier": outcome.llm_tier,
        "llm_prompt_version": outcome.llm_prompt_version,
        "llm_prompt_tokens": outcome.prompt_tokens,
        "llm_completion_tokens": outcome.completion_tokens,
        "llm_cost_micros": outcome.cost_micros,
    }


def _duplicate_from_incident(incident: Incident, started: float) -> EventResponse:
    trace = dict(incident.trace or {})
    l0 = dict(trace.get("L0") or {})
    l0["duplicate"] = True
    trace["L0"] = l0
    return EventResponse(
        actions=[],
        verdict=incident.verdict,
        action=incident.verdict,
        dry_run=incident.dry_run,
        incident_id=incident.id,
        score=incident.score,
        category=incident.category,
        categories=list(incident.categories or []),
        layer="L0",
        explanation="Сообщение уже обработано (повторная доставка)",
        trace=trace,
        latency_ms=int((time.perf_counter() - started) * 1000),
    )


async def _find_existing_incident(
    session: AsyncSession,
    *,
    chat_id: int | None,
    platform: str,
    message_id: str | None,
    message_revision: str | None,
) -> Incident | None:
    if not chat_id or not message_id or not message_revision:
        return None
    stmt = select(Incident).where(
        Incident.chat_id == chat_id,
        Incident.platform == platform,
        Incident.message_id == message_id,
        Incident.message_revision == message_revision,
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def _create_incident_once(
    session: AsyncSession,
    *,
    message_revision: str | None,
    **kwargs: Any,
) -> tuple[Incident, bool]:
    existing = await _find_existing_incident(
        session,
        chat_id=kwargs.get("chat_id"),
        platform=str(kwargs.get("platform", "telegram")),
        message_id=kwargs.get("message_id"),
        message_revision=message_revision,
    )
    if existing is not None:
        return existing, True
    kwargs["message_revision"] = message_revision
    try:
        async with session.begin_nested():
            incident = await create_incident(session, **kwargs)
        return incident, False
    except IntegrityError:
        existing = await _find_existing_incident(
            session,
            chat_id=kwargs.get("chat_id"),
            platform=str(kwargs.get("platform", "telegram")),
            message_id=kwargs.get("message_id"),
            message_revision=message_revision,
        )
        if existing is not None:
            return existing, True
        raise


async def _l0_message_filter(
    session: AsyncSession,
    *,
    media_result: dict[str, str] | None,
    shadow_mode: bool,
    chat: Chat,
    settings: ChatSettings,
    event: Event,
    message: Any,
    user: Any,
    message_id: str,
    revision: str,
    started: float,
    split: dict[str, Any] | None = None,
) -> EventResponse | None:
    filters = {**DEFAULT_CONTENT_FILTERS, **(settings.content_filters or {})}
    now = datetime.now(UTC)

    async def block(
        *,
        filter_name: str,
        explanation: str,
        source: str,
        score: int,
        trace_l0: dict[str, Any],
        short_text: str,
        action_taken: str = "delete",
    ) -> EventResponse:
        actions: list[Action] = []
        if action_taken == "delete" and message.id is not None:
            targets = split["message_ids"] if split else [str(message.id)]
            actions.extend(Action(type="delete_message", message_id=mid) for mid in targets)
        elif action_taken == "delete" and message_id:
            actions.append(Action(type="delete_message", message_id=message_id))
        if short_text:
            actions.append(Action(type="reply", text=short_text))
        if filter_name == "malware":
            actions.extend(
                _incident_cards(
                    chat, settings, "Обнаружен вредоносный файл. Проверьте журнал инцидентов."
                )
            )
        if shadow_mode:
            actions.clear()
            action_taken = ""
        trace = {"L0": trace_l0}
        if split:
            trace["split"] = split
        incident, duplicate = await _create_incident_once(
            session,
            message_revision=revision,
            org_id=chat.org_id,
            chat_id=chat.id,
            platform=chat.platform,
            external_chat_id=chat.external_id,
            message_id=message_id,
            platform_user_id=user.id,
            username=user.username,
            text=message.text if hasattr(message, "text") else "",
            verdict="block",
            action_taken=action_taken,
            category=Category.SPAM.value,
            categories=[Category.SPAM.value],
            score=score,
            findings=[{"filter": filter_name}],
            dry_run=shadow_mode,
            trace=trace,
            actions=[a.model_dump() for a in actions],
            source=source,
            status="auto",
        )
        if duplicate:
            return _duplicate_from_incident(incident, started)
        if not shadow_mode:
            await bump_daily_stat(
                session,
                chat=chat,
                messages=1 if event.type == "message" else 0,
                incidents=1,
                category=Category.SPAM.value,
            )
            await dispatch_webhooks(
                session,
                org_id=chat.org_id,
                event="incident",
                payload={
                    "incident_id": incident.id,
                    "chat_id": chat.external_id,
                    "verdict": "block",
                    "category": Category.SPAM.value,
                    "score": score,
                    "action_taken": action_taken,
                    "source": source,
                },
                network_id=chat.network_id,
            )
        response = EventResponse(
            actions=actions,
            dry_run=shadow_mode,
            verdict="block",
            action="block",
            incident_id=incident.id,
            score=score,
            category=Category.SPAM.value,
            categories=[Category.SPAM.value],
            layer="L0",
            explanation=explanation,
            trace=trace,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
        return response

    if media_result:
        return await block(
            filter_name=media_result["filter"],
            explanation="Нарушение при проверке вложения",
            source="content_filter",
            score=100,
            trace_l0=media_result,
            short_text="",
        )
    rule = deletion_rule(message, settings.advanced or {})
    if rule:
        return await block(
            filter_name=rule,
            explanation="Тип сообщения запрещён правилами чата",
            source="content_filter",
            score=100,
            trace_l0={"filter": rule},
            short_text="",
        )

    # Автооткрепление комментариев канала.
    if message.is_automatic_forward and filters.get("auto_unpin_channel_comments"):
        actions = [Action(type="unpin", message_id=str(message.id) if message.id else None)]
        response = EventResponse(
            actions=actions,
            verdict="allow",
            action="allow",
            layer="L0",
            explanation="Автооткрепление комментария канала",
            trace={"L0": {"content_filter": "auto_unpin"}},
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
        return response

    content_filter_name: str | None = None
    if filters.get("forwards") and message.is_forwarded:
        content_filter_name = "forwards"
    elif filters.get("channel_posts") and message.is_channel_post:
        content_filter_name = "channel_posts"
    elif message.sticker_pack is not None and (
        filters.get("stickers") or message.sticker_pack in (filters.get("sticker_packs") or [])
    ):
        content_filter_name = "stickers"
    elif filters.get("links") and (message.urls or message.has_link):
        content_filter_name = "links"
    if content_filter_name:
        return await block(
            filter_name=content_filter_name,
            explanation=f"Фильтр контента: {content_filter_name}",
            source="content_filter",
            score=85,
            trace_l0={"content_filter": content_filter_name},
            short_text=f"Сообщение удалено: запрещённый контент ({content_filter_name}).",
        )

    ro_active = bool(settings.lockdown) or (
        settings.ro_until is not None and settings.ro_until > now
    )
    if ro_active:
        return await block(
            filter_name="readonly",
            explanation="Режим тишины (/ro)",
            source="readonly",
            score=80,
            trace_l0={"readonly": True, "lockdown": bool(settings.lockdown)},
            short_text="Режим тишины: отправка сообщений временно ограничена.",
        )

    night = _night_mode_active(settings, now)
    if night:
        return await block(
            filter_name="night_mode",
            explanation="Ночной режим",
            source="night_mode",
            score=80,
            trace_l0={
                "night_mode": True,
                "night_start": night.get("start", "23:00"),
                "night_end": night.get("end", "07:00"),
            },
            short_text="Ночной режим: отправка сообщений временно ограничена.",
        )
    return None


async def _global_ban_scope(session: AsyncSession, chat: Chat, user_id: str | int) -> str | None:
    """Вернуть scope глобального бана (сетка/организация/платформа) или None."""
    aliases = await resolve_identity_aliases(session, chat.org_id, chat.platform, user_id)
    values = set(aliases) | {f"{chat.platform}:{alias}" for alias in aliases}
    rows = list(
        (
            await session.execute(
                select(BlacklistEntry).where(
                    BlacklistEntry.kind == "user",
                    BlacklistEntry.value.in_(values),
                    BlacklistEntry.scope.in_(("network", "org", "platform")),
                )
            )
        )
        .scalars()
        .all()
    )
    for row in rows:
        if (
            row.scope == "network"
            and chat.network_id is not None
            and row.network_id == chat.network_id
        ):
            return "network"
        if row.scope == "org" and row.org_id == chat.org_id:
            return "org"
        if row.scope == "platform" and (row.org_id is None or row.org_id == chat.org_id):
            return "platform"
    return None


async def handle_event(
    session: AsyncSession,
    event: Event,
    *,
    org_id_for_ingest: int | None = None,
    cache: Cache | None = None,
) -> EventResponse:
    from app.services.settings import get_brand_name

    started = time.perf_counter()
    cache = cache or get_cache()
    org: Organization | None = None
    if org_id_for_ingest is not None:
        org = await session.get(Organization, org_id_for_ingest)
        if org is None:
            raise ChatOwnershipError("Организация не найдена")
        if org.is_demo:
            raise DemoIngestError("Приём событий для демо-организации запрещён")
    await ingress.lock_chat(session, event)
    chat = await load_chat(session, event.platform, event.chat.external_id)
    if chat is not None and org_id_for_ingest is not None and chat.org_id != org_id_for_ingest:
        raise ChatOwnershipError("Чат уже подключён к другой организации")
    if event.type == "bot_added":
        # Telegram sends both a service message and my_chat_member for the same join.
        if org_id_for_ingest is not None or not telegram_group(
            event.platform, event.chat.external_id
        ):
            return EventResponse(layer="L0")
        if await cache.incr(f"tg:bot-added:{event.chat.external_id}", 86400) != 1:
            return EventResponse(layer="L0", trace={"L0": {"duplicate": True}})
        if chat is None:
            return EventResponse(layer="L0", actions=[Action(type="reply", text=CONNECT_HINT)])
        owner = await session.get(Organization, chat.org_id)
        return EventResponse(
            layer="L0", dry_run=bool(chat.shadow_mode or (owner and owner.shadow_mode))
        )
    if chat is None:
        if org_id_for_ingest is not None:
            if telegram_group(event.platform, event.chat.external_id):
                raise ChatOwnershipError("Сначала подключите группу командой /link")
            chat = await get_or_create_chat(
                session,
                event.platform,
                event.chat.external_id,
                event.chat.title,
                org_id_for_ingest,
            )
        else:
            if event.type == "command" or (
                event.type == "message" and event.platform != "telegram"
            ):
                return EventResponse(
                    actions=[Action(type="reply", text=CONNECT_HINT)],
                    verdict="allow",
                    action="allow",
                    layer="L0",
                    explanation="Чат не подключён",
                    trace={"L0": {"unknown_chat": True}},
                )
            return EventResponse(layer="L0", trace={"L0": {"unknown_chat": True}})
    if org is None:
        org = await session.get(Organization, chat.org_id)
    if org is not None:
        await enforce_event_rate_quota(session, org)
        if event.type == "message":
            await enforce_message_quota(session, org)
    await set_tenant_context(session, chat.org_id)
    keys = ingress.receipt_keys(chat, event)
    duplicate = await ingress.claim(session, chat, keys)
    if duplicate is not None:
        return duplicate
    brand = await get_brand_name(session)
    shadow_mode = bool(chat.shadow_mode or (org is not None and org.shadow_mode))
    pending: list[SplitWindow] = []
    result = await _process_event(session, event, chat, cache, brand, started, shadow_mode, pending)
    await ingress.finish(session, keys, result)
    # Do not consume the previous fragments if analysis or receipt recording failed.
    for window in pending:
        if result.trace.get("split") or result.incident_id is not None:
            await window.clear()
        elif result.action == "allow":
            await window.save()
    return result


async def _process_event(
    session: AsyncSession,
    event: Event,
    chat: Chat,
    cache: Cache,
    brand: str,
    started: float,
    shadow_mode: bool,
    split_windows: list[SplitWindow] | None = None,
) -> EventResponse:
    settings = ensure_settings(chat)
    if event.chat.title and chat.title != event.chat.title:
        chat.title = event.chat.title
    await session.flush()
    await create_initial_policy_version(session, chat, settings)

    if event.type in {"join", "chat_member", "chat_join_request"} or (
        event.type == "callback" and event.callback and event.callback.data.startswith("captcha:")
    ):
        owner = await session.get(Organization, chat.org_id)
        if (
            not owner
            or owner.status != "approved"
            or owner.deleted_at
            or owner.is_demo
            or chat.status != "active"
            or chat.mode == "off"
            or (shadow_mode and event.type in {"callback", "chat_join_request"})
        ):
            return EventResponse(layer="L0", dry_run=shadow_mode)
    if event.type in {"join", "chat_member"}:
        if event.type == "chat_member" and event.member_status not in {
            None,
            "member",
            "restricted",
        }:
            return EventResponse(
                layer="L0",
                trace={"L0": {"skipped": "chat_member_status", "status": event.member_status}},
            )
        joined = await _handle_join(
            session, chat, settings, event, cache, brand, started, shadow_mode
        )
        if shadow_mode:
            joined.actions = []
            joined.dry_run = True
            joined.trace["dry_run"] = True
        return joined
    if event.type == "chat_join_request":
        return await _handle_join_request(session, chat, settings, event, cache, brand, started)
    if event.type == "leave":
        if event.user:
            await record_audience_event(
                session,
                chat,
                event.user,
                "leave",
                status="left",
            )
            await _update_activity(
                session, chat, event.user.id, event.user.username, is_message=False
            )
        return EventResponse(layer="L0", trace={"L0": {"leave": True}})
    if event.type == "delete":
        return EventResponse(
            layer="L0",
            trace={
                "L0": {
                    "deleted": True,
                    "message_id": event.message.id if event.message else None,
                }
            },
        )
    if event.type == "callback":
        org = await session.get(Organization, chat.org_id)
        if (
            event.callback
            and event.callback.data.startswith(("review:", "confirm:"))
            and (
                shadow_mode
                or not event.user
                or not event.user.is_admin
                or not org
                or org.is_demo
                or org.status != "approved"
                or chat.status != "active"
            )
        ):
            return EventResponse(
                layer="L0",
                actions=[
                    Action(
                        type="answer_callback", text="Эта кнопка не для вас или действие недоступно"
                    )
                ],
            )
        return await _handle_callback(session, chat, event, brand, cache=cache)
    if event.type == "command":
        return EventResponse(
            actions=[Action(type="reply", text="Команды обрабатываются через /internal/commands.")],
            layer="L0",
        )
    event = _merge_captions(event)
    if event.type not in {"message", "edit"} or event.message is None or event.user is None:
        return EventResponse(layer="L0")

    user = event.user
    message = event.message
    if user.is_bot:
        return EventResponse(layer="L0", trace={"L0": {"skipped": "bot", "bot": True}})
    ban_scope = await _global_ban_scope(session, chat, user.id)
    if ban_scope is not None:
        banned_actions: list[Action] = []
        if event.type == "message" and message.id is not None:
            banned_actions.append(Action(type="delete_message", message_id=str(message.id)))
        banned_actions.append(
            Action(
                type="ban",
                user_id=user.id,
                text="Глобальный бан: пользователь заблокирован в рамках сетки/организации.",
            )
        )
        return EventResponse(
            actions=[] if shadow_mode else banned_actions,
            dry_run=shadow_mode,
            verdict="block",
            action="block",
            layer="L0",
            score=100,
            explanation="Глобальный бан",
            trace={"L0": {"global_ban": True, "scope": ban_scope}},
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
    if (
        event.type == "message"
        and event.platform in {"vk", "max"}
        and not (message.attachments or message.urls or message.has_link or message.is_forwarded)
        and re.fullmatch(
            r"[/!.](?:id|peerid|chatid|ид)(?:@[a-z0-9_]+)?", message.text.strip().lower()
        )
    ):
        reply = Action(
            type="reply",
            text=(
                f"platform: {event.platform}\n"
                f"peer_id: {chat.external_id}\n"
                f"chat_id: {chat.id}\n"
                f"user_id: {user.id}\n"
                "Чат привязан к организации."
            ),
        )
        return EventResponse(
            actions=[reply], dry_run=shadow_mode, layer="L0", trace={"L0": {"command": "id"}}
        )
    if _is_privileged(chat, settings, user.id, user.username, user.is_admin):
        return EventResponse(
            layer="L0",
            trace={"L0": {"skipped": "privileged", "privileged": True}},
        )
    immunity_key = f"un:{chat.id}:{user.id}"
    if await cache.get(immunity_key):
        record_cache_hit("immunity")
        return EventResponse(
            layer="L0",
            trace={"L0": {"skipped": "immunity", "immunity": True}},
        )

    if chat.mode == "off":
        if event.type == "message":
            await _update_activity(session, chat, user.id, user.username, is_message=True)
        return EventResponse(
            layer="L0",
            trace={"L0": {"skipped": "mode_off", "mode_off": True}},
        )

    scoped = cache.scope(org_id=chat.org_id, chat_id=chat.id)
    if (
        not shadow_mode
        and chat.platform == "telegram"
        and (settings.advanced or {}).get("sandbox_minutes")
        and message.id
        and (
            message.attachments
            or message.urls
            or message.has_link
            or message.is_forwarded
            or message.sticker_pack
            or message.inline_bot
        )
        and await scoped.get(f"sandbox:{user.id}")
    ):
        return EventResponse(
            layer="L0",
            verdict="block",
            action="block",
            trace={"L0": {"sandbox": True}},
            explanation="Для новичков временно доступен только текст без ссылок",
            actions=[Action(type="delete_message", message_id=str(message.id))],
        )
    media_result = None
    if isinstance(event, AdapterEvent) and (event.media or message.sticker_pack):
        owner = await session.get(Organization, chat.org_id)
        if owner and not owner.deleted_at:
            media_result = await inspect_media(session, chat, owner, event, cache)
    revision = hashlib.sha256(normalize_text(message.text).encode("utf-8")).hexdigest()[:32]
    message_id = (
        str(message.id)
        if message.id
        else f"hash:{hashlib.sha256(message.text.encode('utf-8')).hexdigest()[:16]}:{user.id}"
    )
    filtered = await _l0_message_filter(
        session,
        media_result=media_result,
        shadow_mode=shadow_mode,
        chat=chat,
        settings=settings,
        event=event,
        message=message,
        user=user,
        message_id=message_id,
        revision=revision,
        started=started,
    )
    if filtered is not None:
        if shadow_mode:
            filtered.actions.clear()
            filtered.dry_run = True
        return filtered
    if not message.text.strip() and message.attachments:
        if event.type == "message":
            await _update_activity(session, chat, user.id, user.username, is_message=True)
            await bump_daily_stat(session, chat=chat, messages=1)
        return EventResponse(layer="L0", dry_run=shadow_mode)

    rate_count: int | None = None
    accepted_activity = None
    if event.type == "message":
        antiraid = settings.antiraid or {}
        antiraid_enabled = bool(antiraid.get("enabled", False))
        threshold = int(antiraid.get("messages_per_10s", 10) or 10)
        raid_cache = ScopedCache(scoped, "shadow") if shadow_mode else scoped
        rate = await raid_cache.incr(f"rate:{user.id}", 10) if antiraid_enabled else 0
        rate_count = rate if antiraid_enabled else None
        if antiraid_enabled and rate > threshold:
            trace: dict[str, Any] = {"L0": {"rate": rate, "flood": True, "threshold": threshold}}
            actions = [
                Action(type="delete_message", message_id=message.id),
                Action(
                    type="mute",
                    user_id=user.id,
                    duration_minutes=10,
                    text="Флуд: отправка сообщений временно ограничена.",
                ),
                *_incident_cards(
                    chat, settings, f"Флуд от {user.username or user.id}: ограничение 10 минут."
                ),
            ]
            if shadow_mode:
                actions = []
                trace["dry_run"] = True
            incident = await create_incident(
                session,
                org_id=chat.org_id,
                chat_id=chat.id,
                platform=chat.platform,
                external_chat_id=chat.external_id,
                message_id=message_id,
                message_revision=None,
                platform_user_id=user.id,
                username=user.username,
                text=message.text,
                verdict="block",
                action_taken="" if shadow_mode else "mute",
                dry_run=shadow_mode,
                category=Category.SPAM.value,
                categories=[Category.SPAM.value],
                score=90,
                findings=[],
                trace=trace,
                actions=[a.model_dump() for a in actions],
                source=event.type,
                status="auto",
            )
            await bump_daily_stat(
                session, chat=chat, messages=1, incidents=1, category=Category.SPAM.value
            )
            await dispatch_webhooks(
                session,
                org_id=chat.org_id,
                event="incident",
                payload={
                    "incident_id": incident.id,
                    "category": Category.SPAM.value,
                    "verdict": "block",
                    "dry_run": shadow_mode,
                },
                network_id=chat.network_id,
            )
            response = EventResponse(
                actions=actions,
                dry_run=shadow_mode,
                verdict="block",
                action="block",
                incident_id=incident.id,
                score=90,
                category=Category.SPAM.value,
                categories=[Category.SPAM.value],
                layer="L0",
                explanation="Флуд",
                trace=trace,
                latency_ms=int((time.perf_counter() - started) * 1000),
            )
            return response

        if antiraid_enabled and await _check_raid_duplicate(
            raid_cache, user.id, message.text, antiraid
        ):
            trace = {"L0": {"raid_duplicate": True}}
            actions = [
                Action(type="delete_message", message_id=message.id),
                Action(
                    type="restrict_chat",
                    params={"raid": True, "lockdown": True},
                    text="Обнаружен рейд: новые сообщения временно ограничены.",
                ),
                *_incident_cards(
                    chat,
                    settings,
                    f"Рейд в чате {chat.title or chat.external_id}: одинаковые сообщения.",
                ),
            ]
            if shadow_mode:
                actions = []
                trace["dry_run"] = True
            incident, duplicate = await _create_incident_once(
                session,
                message_revision=revision,
                org_id=chat.org_id,
                chat_id=chat.id,
                platform=chat.platform,
                external_chat_id=chat.external_id,
                message_id=message_id,
                platform_user_id=user.id,
                username=user.username,
                text=message.text,
                verdict="block",
                action_taken="" if shadow_mode else "restrict_chat",
                dry_run=shadow_mode,
                category=Category.SPAM.value,
                categories=[Category.SPAM.value],
                score=92,
                findings=[],
                trace=trace,
                actions=[a.model_dump() for a in actions],
                source="raid",
                status="auto",
            )
            if duplicate:
                return _duplicate_from_incident(incident, started)
            await bump_daily_stat(
                session, chat=chat, messages=1, incidents=1, category=Category.SPAM.value
            )
            await dispatch_webhooks(
                session,
                org_id=chat.org_id,
                event="antiraid",
                payload={
                    "incident_id": incident.id,
                    "chat_id": chat.external_id,
                    "verdict": "block",
                    "type": "duplicate_messages",
                    "dry_run": shadow_mode,
                    "score": 92,
                },
                network_id=chat.network_id,
            )
            response = EventResponse(
                actions=actions,
                dry_run=shadow_mode,
                verdict="block",
                action="block",
                incident_id=incident.id,
                score=92,
                category=Category.SPAM.value,
                categories=[Category.SPAM.value],
                layer="L0",
                explanation="Рейд: одинаковые сообщения",
                trace=trace,
                latency_ms=int((time.perf_counter() - started) * 1000),
            )
            return response

        accepted_activity = await _update_activity(
            session, chat, user.id, user.username, is_message=True
        )

    context_scoped = get_context_cache().scope(org_id=chat.org_id, chat_id=chat.id)
    context_list = await context_scoped.get_list("chatbuf")
    if context_list:
        record_cache_hit("context")
    context = [str(item.get("text", "")) for item in context_list if isinstance(item, dict)][-5:]
    if event.type == "message":
        ctx_ttl = max(60, int(get_settings().context_cache_ttl_seconds))
        masked_text = mask_pii(message.text)[:300]
        structural_hash = hashlib.sha256(normalize_text(message.text).encode("utf-8")).hexdigest()[
            :16
        ]
        user_hash = hashlib.sha256(f"{chat.org_id}:{chat.id}:{user.id}".encode()).hexdigest()[:16]
        await context_scoped.push_bounded(
            "chatbuf",
            {
                "id": message.id,
                "u": user_hash,
                "text": masked_text,
                "h": structural_hash,
            },
            max_len=20,
            ttl_seconds=ctx_ttl,
        )
        await context_scoped.push_bounded(
            f"msgs:{user.id}",
            {"id": message.id, "text": masked_text, "ts": int(time.time())},
            max_len=50,
            ttl_seconds=ctx_ttl,
        )

    window = None
    if (
        split_windows is not None
        and event.type == "message"
        and message.id
        and user.id
        and 0 < len(message.text.strip()) <= SHORT
    ):
        window = await SplitWindow.load(
            context_scoped,
            sender_hash=f"{chat.policy_version}:{user_hash}",
            shadow=shadow_mode,
            message_id=message.id,
            text=message.text,
        )
        split_windows.append(window)
        # Prefer the literal reconstructed URL over the detector's space repair.
        for suffix in window.suffixes():
            linked = next(
                (
                    (form, combined)
                    for form, combined in reversed(suffix.forms().items())
                    if extract_links(combined).urls
                ),
                None,
            )
            if linked is None:
                continue
            form, combined = linked
            reconstructed = message.model_copy(update={"text": combined, "has_link": True})
            filtered = await _l0_message_filter(
                session,
                media_result=None,
                shadow_mode=shadow_mode,
                chat=chat,
                settings=settings,
                event=event,
                message=reconstructed,
                user=user,
                message_id=message_id,
                revision=revision,
                started=started,
                split={"message_ids": suffix.ids, "form": form},
            )
            if filtered is not None:
                return filtered
            break

    metadata = inspect_message_metadata(event)
    behavior_findings: list[Finding] = list(metadata.findings)
    behavior_summary: dict[str, Any] = {}
    has_link_signal = bool(message.urls or message.has_link)
    join_finding, join_elapsed = await join_to_first_link_finding(
        cache,
        org_id=chat.org_id,
        chat_id=chat.id,
        platform_user_id=str(user.id),
        has_link=has_link_signal,
    )
    if join_finding is not None:
        behavior_findings.append(join_finding)
        behavior_summary["join_to_first_link_seconds"] = int(join_elapsed or 0)
    elif join_elapsed is not None:
        behavior_summary["seconds_since_join"] = int(join_elapsed)
    forward_origin = message.forward_origin or message.forwarded_from
    blast_finding, blast_chats = await forward_blast_finding(
        cache,
        org_id=chat.org_id,
        chat_id=chat.id,
        forward_origin=forward_origin,
        text=message.text,
    )
    if blast_finding is not None:
        behavior_findings.append(blast_finding)
    if blast_chats > 1:
        behavior_summary["forward_blast_chats"] = blast_chats
    metadata_summary = (
        {**metadata.summary, "behavior": behavior_summary} if behavior_summary else metadata.summary
    )
    simhash_result = await assign_simhash_cluster(
        cache,
        text=message.text,
        org_id=chat.org_id,
        network_id=chat.network_id,
    )
    analysis_options: dict[str, Any] = dict(
        user_id=user.id,
        deadline_at=started + max(0.05, float(get_settings().check_deadline_seconds)),
        review_threshold=settings.review_threshold,
        block_threshold=settings.block_threshold,
        soft_preset=(settings.advanced or {}).get("moderation_preset") == "soft",
        custom_rules_text=settings.custom_rules_text,
        rules_text=settings.rules_text or "",
        stop_words=list(settings.stop_words or []),
        enabled_categories=set(settings.enabled_categories or []) or None,
        link_policy=dict(settings.link_policy or {}),
        org_id=chat.org_id,
        network_id=chat.network_id,
        cache=cache,
        context=context,
        chat_id=chat.id,
        policy_version=chat.policy_version,
    )
    outcome = await analyze_text(
        session,
        **analysis_options,
        text=message.text,
        urls=tuple(message.urls),
        metadata_findings=behavior_findings,
        metadata_summary=metadata_summary,
        dedup_id=(
            f"event:{event.platform}:{event.update_id}" if event.update_id is not None else None
        ),
    )
    targets = [message.id] if message.id else []
    if window and outcome.action == "allow" and not outcome.trace.get("quiet_log"):
        # Never attribute a standalone violation or a failed judge to earlier messages.
        for form, combined in window.forms().items():
            candidate = await analyze_text(
                session,
                **analysis_options,
                text=combined,
                dedup_id=window.dedup_id(form),
            )
            if (
                candidate.action == "block"
                and not candidate.requires_manual_review
                and (outcome.action != "block" or candidate.score > outcome.score)
            ):
                outcome = candidate
                targets = window.ids
                # Exclude unrelated earlier replies without additional provider calls.
                if candidate.layer == "L1":
                    for suffix in window.suffixes()[:-1]:
                        shorter = suffix.forms()[form]
                        local = await analyze_text(
                            session, **analysis_options, text=shorter, use_llm=False
                        )
                        if local.action == "block":
                            outcome, targets, combined = local, suffix.ids, shorter
                            break
                message = message.model_copy(update={"text": combined})
                outcome.trace["split"] = {"message_ids": targets, "form": form}
    trace = dict(outcome.trace or {})
    l0_trace = dict(trace.get("L0") or {})
    l0_trace["normal"] = True
    if rate_count is not None:
        l0_trace["rate"] = rate_count
    if simhash_result is not None:
        if simhash_result.matched:
            record_cache_hit("simhash")
        trace["simhash"] = simhash_result.simhash
        trace["cluster_id"] = simhash_result.cluster_id
        l0_trace["simhash_matched"] = simhash_result.matched
        l0_trace["cluster_size"] = simhash_result.cluster_size
    if metadata.summary:
        l0_trace["metadata"] = metadata.summary
    if behavior_summary:
        l0_trace["behavior"] = behavior_summary
    trace["L0"] = l0_trace
    cluster_new = 1 if simhash_result is not None and not simhash_result.matched else 0

    if trace.get("quiet_log") is True:
        # Panel journal only, even when group notifications are enabled.
        if shadow_mode:
            trace["dry_run"] = True
        incident, duplicate = await _create_incident_once(
            session,
            message_revision=revision,
            org_id=chat.org_id,
            chat_id=chat.id,
            platform=chat.platform,
            external_chat_id=chat.external_id,
            message_id=message_id,
            platform_user_id=user.id,
            username=user.username,
            text=message.text,
            verdict="allow",
            action_taken="quiet_log",
            category=outcome.category,
            categories=outcome.categories,
            score=outcome.score,
            findings=[as_dict(f) for f in outcome.findings],
            trace=trace,
            actions=[],
            source=event.type,
            status="auto",
            dry_run=shadow_mode,
            simhash=simhash_result.simhash if simhash_result else None,
            cluster_id=simhash_result.cluster_id if simhash_result else None,
            **_llm_incident_kwargs(outcome),
        )
        if duplicate:
            return _duplicate_from_incident(incident, started)
        await bump_daily_stat(
            session,
            chat=chat,
            messages=int(event.type == "message"),
            incidents=1,
            category=outcome.category,
            clusters=cluster_new,
            **_stat_kwargs(outcome),
        )
        return EventResponse(
            verdict="allow",
            action="allow",
            incident_id=incident.id,
            dry_run=shadow_mode,
            score=outcome.score,
            category=outcome.category,
            categories=outcome.categories,
            layer=outcome.layer,
            explanation=outcome.explanation,
            trace=trace,
            latency_ms=int((time.perf_counter() - started) * 1000),
            **_llm_response_kwargs(outcome),
        )

    if shadow_mode:
        trace["dry_run"] = True
        sim_kwargs = {
            "simhash": simhash_result.simhash if simhash_result is not None else None,
            "cluster_id": simhash_result.cluster_id if simhash_result is not None else None,
        }
        if outcome.action != "allow":
            incident, duplicate = await _create_incident_once(
                session,
                message_revision=revision,
                org_id=chat.org_id,
                chat_id=chat.id,
                platform=chat.platform,
                external_chat_id=chat.external_id,
                message_id=message_id,
                platform_user_id=user.id,
                username=user.username,
                text=message.text,
                verdict=outcome.action,
                category=outcome.category,
                categories=outcome.categories,
                score=outcome.score,
                findings=[as_dict(f) for f in outcome.findings],
                trace=trace,
                actions=[],
                source=event.type,
                status="auto",
                dry_run=True,
                meta_json={"metadata": metadata.summary} if metadata.summary else {},
                **sim_kwargs,
                **_llm_incident_kwargs(outcome),
            )
            if duplicate:
                return _duplicate_from_incident(incident, started)
            await bump_daily_stat(
                session,
                chat=chat,
                messages=1 if event.type == "message" else 0,
                incidents=1,
                category=outcome.category,
                clusters=cluster_new,
                **_stat_kwargs(outcome),
            )
            await dispatch_webhooks(
                session,
                org_id=chat.org_id,
                event="incident",
                payload={
                    "incident_id": incident.id,
                    "chat_id": chat.external_id,
                    "platform": chat.platform,
                    "verdict": outcome.action,
                    "category": outcome.category,
                    "score": outcome.score,
                    "dry_run": True,
                },
            )
            return EventResponse(
                verdict=outcome.action,
                action=outcome.action,
                score=outcome.score,
                category=outcome.category,
                categories=outcome.categories,
                layer=outcome.layer,
                explanation=f"[DRY-RUN] {outcome.explanation}",
                trace=trace,
                incident_id=incident.id,
                latency_ms=int((time.perf_counter() - started) * 1000),
                dry_run=True,
                **sim_kwargs,
                **_llm_response_kwargs(outcome),
            )
        await bump_daily_stat(
            session,
            chat=chat,
            messages=1 if event.type == "message" else 0,
            clusters=cluster_new,
            **_stat_kwargs(outcome),
        )
        return EventResponse(
            verdict="allow",
            action="allow",
            score=outcome.score,
            category=outcome.category,
            categories=outcome.categories,
            layer=outcome.layer,
            explanation=f"[DRY-RUN] {outcome.explanation}",
            trace=trace,
            latency_ms=int((time.perf_counter() - started) * 1000),
            dry_run=True,
            **sim_kwargs,
            **_llm_response_kwargs(outcome),
        )

    if outcome.requires_manual_review:
        actions: list[Action] = []
        incident, duplicate = await _create_incident_once(
            session,
            message_revision=revision,
            org_id=chat.org_id,
            chat_id=chat.id,
            platform=chat.platform,
            external_chat_id=chat.external_id,
            message_id=message_id,
            platform_user_id=user.id,
            username=user.username,
            text=message.text,
            verdict="review",
            action_taken="queued_review",
            category=outcome.category,
            categories=outcome.categories,
            score=outcome.score,
            findings=[as_dict(f) for f in outcome.findings],
            trace=trace,
            actions=[],
            source=event.type,
            status="review",
            simhash=simhash_result.simhash if simhash_result is not None else None,
            cluster_id=simhash_result.cluster_id if simhash_result is not None else None,
            meta_json={"metadata": metadata.summary} if metadata.summary else {},
            **_llm_incident_kwargs(outcome),
        )
        if duplicate:
            return _duplicate_from_incident(incident, started)
        notice = _review_notice(incident, outcome, brand)
        actions.extend(
            _incident_cards(chat, settings, notice, incident_id=incident.id, review=True)
        )
        incident.actions = [a.model_dump() for a in actions]
        await session.flush()
        await bump_daily_stat(
            session,
            chat=chat,
            messages=1 if event.type == "message" else 0,
            incidents=1,
            category=outcome.category,
            clusters=cluster_new,
            **_stat_kwargs(outcome),
        )
        await dispatch_webhooks(
            session,
            org_id=chat.org_id,
            event="incident",
            payload={
                "incident_id": incident.id,
                "chat_id": chat.external_id,
                "platform": chat.platform,
                "verdict": "review",
                "category": outcome.category,
                "categories": outcome.categories,
                "score": outcome.score,
                "action_taken": "queued_review",
                "message_id": message_id,
                "user_id": user.id,
                "username": user.username,
            },
            network_id=chat.network_id,
        )
        response = EventResponse(
            actions=actions,
            verdict="review",
            action="review",
            incident_id=incident.id,
            score=outcome.score,
            category=outcome.category,
            categories=outcome.categories,
            layer=outcome.layer,
            explanation=outcome.explanation,
            trace=trace,
            latency_ms=int((time.perf_counter() - started) * 1000),
            cluster_id=simhash_result.cluster_id if simhash_result is not None else None,
            simhash=simhash_result.simhash if simhash_result is not None else None,
            **_llm_response_kwargs(outcome),
        )
        return response

    if outcome.action == "allow":
        if accepted_activity is not None and message.text.strip():
            accepted_activity.clean_messages += 1
        if event.type == "message":
            await bump_daily_stat(
                session,
                chat=chat,
                messages=1,
                clusters=cluster_new,
                **_stat_kwargs(outcome),
            )
        response = EventResponse(
            verdict="allow",
            action="allow",
            score=outcome.score,
            category=outcome.category,
            categories=outcome.categories,
            layer=outcome.layer,
            explanation=outcome.explanation,
            trace=trace,
            latency_ms=int((time.perf_counter() - started) * 1000),
            cluster_id=simhash_result.cluster_id if simhash_result is not None else None,
            simhash=simhash_result.simhash if simhash_result is not None else None,
            **_llm_response_kwargs(outcome),
        )
        return response

    forced_block = outcome.verdict is not None and outcome.verdict.forced
    high_risk = outcome.score >= settings.block_threshold or forced_block
    soft_sensitive = False
    if trace.get("moderation_preset") == "soft":
        high_risk = outcome.action == "block"
        soft_sensitive = any(f.sensitive for f in outcome.findings)
    actions = []
    action_taken = ""
    verdict_label = "review"

    if chat.mode == "review" or soft_sensitive:
        verdict_label = "quarantine" if high_risk else "review"
        if high_risk:
            actions.extend(Action(type="delete_message", message_id=mid) for mid in targets)
        incident, duplicate = await _create_incident_once(
            session,
            message_revision=revision,
            org_id=chat.org_id,
            chat_id=chat.id,
            platform=chat.platform,
            external_chat_id=chat.external_id,
            message_id=message_id,
            platform_user_id=user.id,
            username=user.username,
            text=message.text,
            verdict=verdict_label,
            action_taken="queued_review",
            category=outcome.category,
            categories=outcome.categories,
            score=outcome.score,
            findings=[as_dict(f) for f in outcome.findings],
            trace=trace,
            actions=[],
            source=event.type,
            status="review",
            simhash=simhash_result.simhash if simhash_result is not None else None,
            cluster_id=simhash_result.cluster_id if simhash_result is not None else None,
            meta_json={"metadata": metadata.summary} if metadata.summary else {},
            **_llm_incident_kwargs(outcome),
        )
        if duplicate:
            return _duplicate_from_incident(incident, started)
        notice = _review_notice(incident, outcome, brand)
        actions.extend(
            _incident_cards(chat, settings, notice, incident_id=incident.id, review=True)
        )
        incident.actions = [a.model_dump() for a in actions]
        action_taken = "queued_review"
    else:
        verdict_label = "block"
        actions.extend(Action(type="delete_message", message_id=mid) for mid in targets)
        previous = await _count_active_strikes(session, chat.id, user.id)
        strike_number = previous + 1
        stage = _pick_stage(list(settings.punishment_matrix or []), strike_number)
        stage_action = str(stage.get("action", "warn"))
        duration = stage.get("minutes")
        if stage_action == "warn":
            actions.append(
                Action(
                    type="warn",
                    user_id=user.id,
                    text=f"⚠️ Предупреждение ({strike_number}/3): {outcome.explanation or 'нарушение правил чата'}",
                )
            )
            actions.append(
                Action(
                    type="reply",
                    text=f"⚠️ {user.name or user.username or 'Пользователь'}, предупреждение: "
                    f"{outcome.explanation or 'нарушение правил чата'}",
                    params={"user_id": user.id},
                )
            )
        elif stage_action == "mute":
            minutes = int(duration or 60)
            actions.append(Action(type="mute", user_id=user.id, duration_minutes=minutes))
            actions.append(
                Action(
                    type="reply",
                    text=f"🔇 Пользователь {user.username or user.id} ограничен на {minutes} мин.: "
                    f"{outcome.explanation or 'нарушение правил чата'}",
                )
            )
        elif stage_action == "ban":
            actions.append(
                Action(
                    type="ban", user_id=user.id, text=outcome.explanation or "нарушение правил чата"
                )
            )
            actions.append(
                Action(
                    type="reply",
                    text=f"🚫 Пользователь {user.username or user.id} забанен: "
                    f"{outcome.explanation or 'нарушение правил чата'}",
                )
            )
        elif stage_action == "kick":
            actions.append(
                Action(
                    type="kick",
                    user_id=user.id,
                    text=outcome.explanation or "нарушение правил чата",
                )
            )
        else:
            stage_action = "delete"

        incident, duplicate = await _create_incident_once(
            session,
            message_revision=revision,
            org_id=chat.org_id,
            chat_id=chat.id,
            platform=chat.platform,
            external_chat_id=chat.external_id,
            message_id=message_id,
            platform_user_id=user.id,
            username=user.username,
            text=message.text,
            verdict=verdict_label,
            action_taken=stage_action,
            category=outcome.category,
            categories=outcome.categories,
            score=outcome.score,
            findings=[as_dict(f) for f in outcome.findings],
            trace=trace,
            actions=[],
            source=event.type,
            status="auto",
            simhash=simhash_result.simhash if simhash_result is not None else None,
            cluster_id=simhash_result.cluster_id if simhash_result is not None else None,
            meta_json={"metadata": metadata.summary} if metadata.summary else {},
            **_llm_incident_kwargs(outcome),
        )
        if duplicate:
            return _duplicate_from_incident(incident, started)
        expires = None
        if stage_action == "mute" and stage.get("minutes"):
            expires = datetime.now(UTC) + timedelta(minutes=int(stage["minutes"]))
        if stage_action != "delete":
            pending = chat.platform == "telegram" and stage_action in {"mute", "ban", "kick"}
            strike = Strike(
                chat_id=chat.id,
                platform_user_id=str(user.id),
                incident_id=incident.id,
                kind=stage_action,
                reason=outcome.explanation or "нарушение правил чата",
                duration_minutes=int(duration) if duration else None,
                active=not pending,
                expires_at=expires,
            )
            session.add(strike)
            if pending:
                await session.flush()
                for action in actions:
                    if action.type == stage_action:
                        action.params["pending_strike_id"] = strike.id
            activity_stmt = select(UserActivity).where(
                UserActivity.chat_id == chat.id,
                UserActivity.platform_user_id == str(user.id),
            )
            activity = (await session.execute(activity_stmt)).scalar_one_or_none()
            if activity is not None and not pending:
                activity.strikes_count += 1
                if stage_action == "warn":
                    activity.warnings_count += 1
        actions.extend(
            _incident_cards(
                chat,
                settings,
                text=f"Автомодерация: {outcome.explanation or 'нарушение'} "
                f"(категория {outcome.category}, оценка {outcome.score}, действие: {stage_action})",
                incident_id=incident.id,
            )
        )
        incident.actions = [a.model_dump() for a in actions]
        action_taken = stage_action
        await session.flush()

    await bump_daily_stat(
        session,
        chat=chat,
        messages=1 if event.type == "message" else 0,
        incidents=1,
        category=outcome.category,
        clusters=cluster_new,
        **_stat_kwargs(outcome),
    )
    await dispatch_webhooks(
        session,
        org_id=chat.org_id,
        event="incident",
        payload={
            "incident_id": incident.id,
            "chat_id": chat.external_id,
            "platform": chat.platform,
            "verdict": verdict_label,
            "category": outcome.category,
            "categories": outcome.categories,
            "score": outcome.score,
            "action_taken": action_taken,
            "message_id": message_id,
            "user_id": user.id,
            "username": user.username,
        },
        network_id=chat.network_id,
    )
    response = EventResponse(
        actions=actions,
        verdict=verdict_label,
        action=verdict_label,
        incident_id=incident.id,
        score=outcome.score,
        category=outcome.category,
        categories=outcome.categories,
        layer=outcome.layer,
        explanation=outcome.explanation,
        trace=trace,
        latency_ms=int((time.perf_counter() - started) * 1000),
        cluster_id=simhash_result.cluster_id if simhash_result is not None else None,
        simhash=simhash_result.simhash if simhash_result is not None else None,
        **_llm_response_kwargs(outcome),
    )
    return response


async def _external_reputation_for_join(
    settings: ChatSettings, scoped: Cache, user_id: str
) -> tuple[dict[str, Any], bool, bool]:
    fc = {**DEFAULT_FACE_CONTROL, **(settings.face_control or {})}
    checked = False
    flagged = False
    if fc.get("external_check_enabled"):
        providers = fc.get("external_providers") or ["cas"]
        lols_key = decrypt_secret(settings.lols_api_key_enc) if settings.lols_api_key_enc else None
        result = await check_external_reputation(
            scoped, user_id, list(providers), lols_api_key=lols_key or None
        )
        checked = bool(result.get("checked"))
        flagged = bool(result.get("flagged"))
    return fc, checked, flagged


def _risk_trace(risk: RiskAssessment) -> dict[str, Any]:
    return {
        "risk_score": risk.score,
        "risk_band": risk.band,
        "risk_factors": list(risk.factors),
        "account_age_days": risk.age_days,
        "external_checked": risk.external_checked,
        "external_flagged": risk.external_flagged,
    }


async def _handle_join(
    session: AsyncSession,
    chat: Chat,
    settings: ChatSettings,
    event: Event,
    cache: Cache,
    brand: str,
    started: float,
    shadow_mode: bool,
) -> EventResponse:
    if event.user is None:
        return EventResponse(layer="L0")
    ban_scope = await _global_ban_scope(session, chat, event.user.id)
    if ban_scope is not None:
        return EventResponse(
            actions=[
                Action(
                    type="ban",
                    user_id=event.user.id,
                    text="Глобальный бан: вход заблокирован в рамках сетки/организации.",
                ),
                Action(
                    type="notify",
                    text=f"⛔ Глобальный бан ({ban_scope}): {event.user.username or event.user.id}.",
                ),
            ],
            verdict="block",
            action="block",
            layer="L0",
            score=100,
            explanation="Глобальный бан",
            trace={"L0": {"global_ban": True, "scope": ban_scope}},
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
    scoped = cache.scope(org_id=chat.org_id, chat_id=chat.id)
    if shadow_mode:
        scoped = ScopedCache(scoped, "shadow")
    join_seen_key = f"join_seen:{event.user.id}"
    if await scoped.get(join_seen_key):
        return EventResponse(
            layer="L0",
            trace={"L0": {"duplicate_join": True}},
        )
    await scoped.set(join_seen_key, True, 60)
    now = datetime.now(UTC)
    await record_join_timestamp(
        cache,
        org_id=chat.org_id,
        chat_id=chat.id,
        platform_user_id=str(event.user.id),
        now=now,
    )

    await _update_activity(session, chat, event.user.id, event.user.username, is_message=False)
    fc, external_checked, external_flagged = await _external_reputation_for_join(
        settings, scoped, str(event.user.id)
    )
    risk = assess_join_risk(
        event.user,
        face_control=fc,
        via_chat_folder_invite_link=event.via_chat_folder_invite_link,
        external_checked=external_checked,
        external_flagged=external_flagged,
        now=now,
    )
    audience_event = await record_audience_event(
        session,
        chat,
        event.user,
        event.type,
        invite_link=event.invite_link,
        via_folder=event.via_chat_folder_invite_link,
        risk_score=risk.score,
        risk_factors=risk.factors,
        status="joined",
        now=now,
    )

    if settings.lockdown:
        actions = [
            Action(
                type="ban",
                user_id=event.user.id,
                text="Режим атаки: вход новых участников запрещён.",
            ),
            Action(
                type="notify",
                text=f"🛡️ Режим атаки: {event.user.username or event.user.id} удалён при входе.",
            ),
        ]
        if not shadow_mode:
            audience_event.status = "blocked"
        await session.flush()
        return EventResponse(
            actions=actions,
            verdict="block",
            action="block",
            layer="L0",
            explanation="Режим атаки (lockdown)",
            trace={"L0": {"lockdown": True, **_risk_trace(risk)}},
            latency_ms=int((time.perf_counter() - started) * 1000),
        )

    night = _night_mode_active(settings, now)
    if night and bool(night.get("restrict_new", True)):
        actions = [
            Action(
                type="kick",
                user_id=event.user.id,
                text="Ночной режим: вход новых участников ограничен.",
            ),
            Action(
                type="notify",
                text=f"🌙 Ночной режим: {event.user.username or event.user.id} удалён при входе.",
            ),
        ]
        if not shadow_mode:
            audience_event.status = "blocked"
        await session.flush()
        return EventResponse(
            actions=actions,
            verdict="block",
            action="block",
            layer="L0",
            explanation="Ночной режим: вход ограничен",
            trace={
                "L0": {
                    "night_mode": True,
                    "restrict_new": True,
                    **_risk_trace(risk),
                }
            },
            latency_ms=int((time.perf_counter() - started) * 1000),
        )

    if await scoped.get("antiraid:active"):
        actions = [
            Action(
                type="kick",
                user_id=event.user.id,
                text="Анти-рейд: вход новых участников временно ограничен.",
            ),
            Action(
                type="notify",
                text=f"🚨 Анти-рейд активен: {event.user.username or event.user.id} удалён при входе.",
            ),
        ]
        if not shadow_mode:
            audience_event.status = "blocked"
        await session.flush()
        return EventResponse(
            actions=actions,
            verdict="block",
            action="block",
            layer="L0",
            explanation="Анти-рейд активен",
            trace={"L0": {"antiraid": True, "antiraid_active": True, **_risk_trace(risk)}},
            latency_ms=int((time.perf_counter() - started) * 1000),
        )

    antiraid = settings.antiraid or {}
    if antiraid.get("enabled", False):
        joins = await scoped.incr("joins", 60)
        threshold = int(antiraid.get("joins_per_minute", 10) or 10)
        if joins >= threshold:
            protection_ttl = int(antiraid.get("protection_ttl_seconds", 300) or 300)
            await scoped.set("antiraid:active", True, protection_ttl)
            actions = [
                Action(
                    type="restrict_chat",
                    params={"raid": True, "lockdown": True},
                    text=f"🚨 Обнаружен рейд ({joins} входов/мин). Новые участники временно не могут писать.",
                ),
                *_incident_cards(
                    chat,
                    settings,
                    f"Рейд в чате {chat.title or chat.external_id}: {joins} входов за минуту.",
                ),
            ]
            trace: dict[str, Any] = {
                "L0": {
                    "joins_per_minute": joins,
                    "antiraid": True,
                    "threshold": threshold,
                    **_risk_trace(risk),
                }
            }
            if shadow_mode:
                actions = []
                trace["dry_run"] = True
            incident = await create_incident(
                session,
                org_id=chat.org_id,
                chat_id=chat.id,
                platform=chat.platform,
                external_chat_id=chat.external_id,
                message_id=None,
                message_revision=None,
                platform_user_id=event.user.id,
                username=event.user.username,
                text="",
                verdict="block",
                action_taken="" if shadow_mode else "restrict_chat",
                dry_run=shadow_mode,
                category=Category.SPAM.value,
                categories=[Category.SPAM.value],
                score=95,
                findings=[],
                trace=trace,
                actions=[a.model_dump() for a in actions],
                source="raid",
                status="auto",
            )
            await session.flush()
            await dispatch_webhooks(
                session,
                org_id=chat.org_id,
                event="antiraid",
                payload={
                    "incident_id": incident.id,
                    "joins": joins,
                    "chat_id": chat.external_id,
                    "verdict": "block",
                    "type": "join_flood",
                    "dry_run": shadow_mode,
                },
                network_id=chat.network_id,
            )
            if not shadow_mode:
                audience_event.status = "raid"
            await session.flush()
            return EventResponse(
                actions=actions,
                verdict="block",
                action="block",
                incident_id=incident.id,
                score=95,
                category=Category.SPAM.value,
                categories=[Category.SPAM.value],
                layer="L0",
                explanation="Рейд: всплеск вступлений",
                trace=trace,
                latency_ms=int((time.perf_counter() - started) * 1000),
            )

    advanced = settings.advanced or {}
    newbie = (
        chat.platform == "telegram"
        and not event.user.is_bot
        and not _is_privileged(
            chat, settings, event.user.id, event.user.username, event.user.is_admin
        )
    )
    minutes = advanced.get("sandbox_minutes", 0)
    if newbie and not shadow_mode and type(minutes) is int and 0 < minutes <= 10080:
        await scoped.set(f"sandbox:{event.user.id}", True, minutes * 60)
    button = newbie and advanced.get("captcha_enabled") is True
    if fc.get("enabled", False) or button:
        folder_blocked = bool(event.via_chat_folder_invite_link) and bool(
            fc.get("block_folder_invites", False)
        )
        if fc.get("enabled", False) and (risk.band == "high" or folder_blocked):
            actions = [
                Action(
                    type="kick",
                    user_id=event.user.id,
                    text="Face control: высокий риск входа.",
                ),
                Action(
                    type="notify",
                    text=f"🛡️ Face control: {event.user.username or event.user.id} "
                    f"отклонён при входе (риск {risk.score}).",
                ),
            ]
            trace = {"L0": {"face_control": True, "blocked": True, **_risk_trace(risk)}}
            if shadow_mode:
                actions = []
                trace["dry_run"] = True
            incident = await create_incident(
                session,
                org_id=chat.org_id,
                chat_id=chat.id,
                platform=chat.platform,
                external_chat_id=chat.external_id,
                message_id=None,
                message_revision=None,
                platform_user_id=event.user.id,
                username=event.user.username,
                text="",
                verdict="block",
                action_taken="" if shadow_mode else "kick",
                dry_run=shadow_mode,
                category=Category.SPAM.value,
                categories=[Category.SPAM.value],
                score=risk.score,
                findings=[{"filter": "face_control", "factors": risk.factors}],
                trace=trace,
                actions=[a.model_dump() for a in actions],
                source="face_control",
                status="auto",
            )
            await session.flush()
            await dispatch_webhooks(
                session,
                org_id=chat.org_id,
                event="incident",
                payload={
                    "incident_id": incident.id,
                    "chat_id": chat.external_id,
                    "verdict": "block",
                    "source": "face_control",
                    "dry_run": shadow_mode,
                    "risk_score": risk.score,
                },
                network_id=chat.network_id,
            )
            if not shadow_mode:
                audience_event.status = "blocked"
            await session.flush()
            return EventResponse(
                actions=actions,
                verdict="block",
                action="block",
                incident_id=incident.id,
                score=risk.score,
                category=Category.SPAM.value,
                categories=[Category.SPAM.value],
                layer="L0",
                explanation="Face control: высокий риск входа",
                trace=trace,
                latency_ms=int((time.perf_counter() - started) * 1000),
            )
        if button or (risk.band == "medium" and fc.get("captcha_enabled", False)):
            if shadow_mode:
                return EventResponse(
                    layer="L0",
                    score=risk.score,
                    trace={"L0": {"captcha_required": True, **_risk_trace(risk)}},
                )
            try:
                timeout = max(1, int(fc.get("captcha_timeout_seconds", 120) or 120))
            except (TypeError, ValueError):
                timeout = 120
            raw_token = secrets.token_urlsafe(24)
            challenge = CaptchaChallenge(
                org_id=chat.org_id,
                chat_id=chat.id,
                platform=chat.platform,
                platform_user_id=str(event.user.id),
                username=event.user.username,
                token_hash=hash_token(raw_token),
                risk_score=risk.score,
                status="pending",
                expires_at=now + timedelta(seconds=timeout),
                created_at=now,
            )
            session.add(challenge)
            await session.flush()
            minutes = max(1, math.ceil(timeout / 60))
            actions = [
                Action(
                    type="mute",
                    user_id=event.user.id,
                    duration_minutes=minutes,
                    params={"mode": "all", "captcha": True},
                ),
                Action(
                    type="reply",
                    text="Подтвердите, что вы человек: нажмите кнопку ниже.",
                    params={
                        "reply_markup": {
                            "inline_keyboard": [
                                [
                                    {
                                        "text": "✅ Подтвердить",
                                        "callback_data": f"captcha:{raw_token}",
                                    }
                                ]
                            ]
                        },
                        "captcha": True,
                    },
                ),
            ]
            audience_event.status = "captcha"
            await session.flush()
            trace = {
                "L0": {
                    "captcha_required": True,
                    "challenge_id": challenge.id,
                    **_risk_trace(risk),
                }
            }
            return EventResponse(
                actions=actions,
                verdict="allow",
                action="allow",
                layer="L0",
                explanation="Требуется подтверждение captcha",
                score=risk.score,
                trace=trace,
                latency_ms=int((time.perf_counter() - started) * 1000),
            )

    actions: list[Action] = []
    if settings.welcome_text:
        text = settings.welcome_text.replace(
            "{name}", event.user.name or event.user.username or "друг"
        )
        actions.append(Action(type="reply", text=f"{brand}\n{text}" if brand not in text else text))
    return EventResponse(
        actions=actions,
        layer="L0",
        explanation="Приветствие",
        trace={
            "L0": {
                "face_control": bool(fc.get("enabled", False)),
                **_risk_trace(risk),
            }
        },
        latency_ms=int((time.perf_counter() - started) * 1000),
    )


async def _handle_join_request(
    session: AsyncSession,
    chat: Chat,
    settings: ChatSettings,
    event: Event,
    cache: Cache,
    brand: str,
    started: float,
) -> EventResponse:
    if event.user is None:
        return EventResponse(layer="L0")
    scoped = cache.scope(org_id=chat.org_id, chat_id=chat.id)
    now = datetime.now(UTC)
    ban_scope = await _global_ban_scope(session, chat, event.user.id)
    if ban_scope is not None:
        join_cfg = {**DEFAULT_JOIN_REQUESTS, **(settings.join_requests or {})}
        mode = str(join_cfg.get("mode", "auto") or "auto")
        request = JoinRequest(
            org_id=chat.org_id,
            chat_id=chat.id,
            platform=chat.platform,
            platform_user_id=str(event.user.id),
            username=event.user.username,
            invite_link=event.invite_link,
            risk_score=100,
            risk_factors=["global_ban"],
            status="rejected",
            mode=mode,
            created_at=now,
            decided_at=now,
            expires_at=now + timedelta(hours=48),
        )
        session.add(request)
        await session.flush()
        await record_audience_event(
            session,
            chat,
            event.user,
            "join_request",
            invite_link=event.invite_link,
            via_folder=event.via_chat_folder_invite_link,
            risk_score=100,
            risk_factors=["global_ban"],
            status="rejected",
            now=now,
        )
        await dispatch_webhooks(
            session,
            org_id=chat.org_id,
            event="join_request",
            payload={
                "request_id": request.id,
                "chat_id": chat.external_id,
                "user_id": str(event.user.id),
                "status": "rejected",
                "decision": "rejected",
                "risk_score": 100,
                "source": "global_ban",
            },
            network_id=chat.network_id,
        )
        return EventResponse(
            actions=[
                Action(
                    type="decline_join_request",
                    user_id=str(event.user.id),
                    params={"invite_link": event.invite_link, "global_ban": True},
                )
            ],
            verdict="block",
            action="block",
            layer="L0",
            score=100,
            explanation="Глобальный бан: заявка отклонена",
            trace={
                "L0": {
                    "global_ban": True,
                    "scope": ban_scope,
                    "join_request": True,
                    "request_id": request.id,
                    "status": "rejected",
                }
            },
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
    fc, external_checked, external_flagged = await _external_reputation_for_join(
        settings, scoped, str(event.user.id)
    )
    risk = assess_join_risk(
        event.user,
        face_control=fc,
        via_chat_folder_invite_link=event.via_chat_folder_invite_link,
        external_checked=external_checked,
        external_flagged=external_flagged,
        now=now,
    )
    night = _night_mode_active(settings, now)
    if night and bool(night.get("restrict_new", True)):
        join_cfg = {**DEFAULT_JOIN_REQUESTS, **(settings.join_requests or {})}
        mode = str(join_cfg.get("mode", "auto") or "auto")
        request = JoinRequest(
            org_id=chat.org_id,
            chat_id=chat.id,
            platform=chat.platform,
            platform_user_id=str(event.user.id),
            username=event.user.username,
            invite_link=event.invite_link,
            risk_score=risk.score,
            risk_factors=risk.factors,
            status="rejected",
            mode=mode,
            created_at=now,
            decided_at=now,
            expires_at=now + timedelta(hours=48),
        )
        session.add(request)
        await session.flush()
        await record_audience_event(
            session,
            chat,
            event.user,
            "join_request",
            invite_link=event.invite_link,
            via_folder=event.via_chat_folder_invite_link,
            risk_score=risk.score,
            risk_factors=risk.factors,
            status="rejected",
            now=now,
        )
        await dispatch_webhooks(
            session,
            org_id=chat.org_id,
            event="join_request",
            payload={
                "request_id": request.id,
                "chat_id": chat.external_id,
                "user_id": str(event.user.id),
                "status": "rejected",
                "decision": "rejected",
                "risk_score": risk.score,
                "source": "night_mode",
            },
            network_id=chat.network_id,
        )
        actions = [
            Action(
                type="decline_join_request",
                user_id=str(event.user.id),
                params={"invite_link": event.invite_link, "night_mode": True},
            )
        ]
        return EventResponse(
            actions=actions,
            verdict="block",
            action="block",
            layer="L0",
            score=risk.score,
            explanation="Ночной режим: заявка отклонена",
            trace={
                "L0": {
                    "night_mode": True,
                    "join_request": True,
                    "request_id": request.id,
                    "status": request.status,
                    "mode": mode,
                    **_risk_trace(risk),
                }
            },
            latency_ms=int((time.perf_counter() - started) * 1000),
        )

    decision = await create_join_request(session, chat, settings, event, risk, cache)
    request = decision.request
    status = request.status
    if status == "rejected":
        verdict = "block"
    elif status in {"pending", "delayed"}:
        verdict = "review"
    else:
        verdict = "allow"
    trace = {
        "L0": {
            "join_request": True,
            "request_id": request.id,
            "status": status,
            "mode": request.mode,
            **_risk_trace(risk),
        }
    }
    return EventResponse(
        actions=decision.actions,
        verdict=verdict,
        action=verdict,
        layer="L0",
        score=risk.score,
        explanation=f"Заявка на вход: {status}",
        trace=trace,
        latency_ms=int((time.perf_counter() - started) * 1000),
    )


async def _handle_callback(
    session: AsyncSession,
    chat: Chat,
    event: Event,
    brand: str,
    cache: Cache | None = None,
) -> EventResponse:
    if event.callback is None:
        return EventResponse(layer="L0")
    cache = cache or get_cache()
    data = event.callback.data
    parts = data.split(":")

    if parts and parts[0] == "captcha":
        raw_token = data.split(":", 1)[1] if ":" in data else ""
        stmt = (
            select(CaptchaChallenge)
            .where(
                CaptchaChallenge.token_hash == hash_token(raw_token),
                CaptchaChallenge.org_id == chat.org_id,
                CaptchaChallenge.chat_id == chat.id,
            )
            .with_for_update()
        )
        challenge = (await session.execute(stmt)).scalar_one_or_none()
        if challenge is None:
            return EventResponse(
                layer="L0",
                actions=[Action(type="answer_callback", text="Проверка не найдена")],
            )
        if challenge.status != "pending":
            return EventResponse(
                layer="L0",
                actions=[Action(type="answer_callback", text="Проверка уже обработана")],
            )
        if event.user is None or str(event.user.id) != str(challenge.platform_user_id):
            return EventResponse(
                layer="L0",
                actions=[Action(type="answer_callback", text="Кнопка не для вас")],
            )
        now = datetime.now(UTC)
        user_ref = {"id": challenge.platform_user_id, "username": challenge.username}
        if challenge.expires_at <= now:
            challenge.status = "expired"
            challenge.resolved_at = now
            await record_audience_event(
                session,
                chat,
                user_ref,
                "captcha",
                risk_score=challenge.risk_score,
                risk_factors=["captcha_expired"],
                status="captcha_failed",
                now=now,
            )
            await session.flush()
            return EventResponse(
                layer="L0",
                verdict="block",
                action="block",
                actions=[
                    Action(type="answer_callback", text="Время истекло"),
                    Action(
                        type="kick",
                        user_id=str(challenge.platform_user_id),
                        text="Проверка не пройдена",
                    ),
                ],
            )
        challenge.status = "passed"
        challenge.resolved_at = now
        await record_audience_event(
            session,
            chat,
            user_ref,
            "captcha",
            risk_score=challenge.risk_score,
            risk_factors=["captcha_passed"],
            status="captcha_passed",
            now=now,
        )
        await session.flush()
        return EventResponse(
            layer="L0",
            verdict="allow",
            action="allow",
            actions=[
                Action(type="answer_callback", text="Проверка пройдена"),
                Action(type="unmute", user_id=str(challenge.platform_user_id)),
                Action(type="reply", text="✅ Проверка пройдена"),
            ],
        )

    if len(parts) == 4 and parts[0] == "confirm" and parts[1] == "wipe":
        token = parts[2]
        decision = parts[3]
        scoped = cache.scope(org_id=chat.org_id, chat_id=chat.id)
        org_scoped = cache.scope(org_id=chat.org_id)
        payload = await scoped.get(f"confirm:wipe:{token}")
        used_scoped = scoped
        if not isinstance(payload, dict):
            payload = await org_scoped.get(f"confirm:wipe:{token}")
            used_scoped = org_scoped
        if not isinstance(payload, dict):
            return EventResponse(
                layer="L0",
                actions=[Action(type="answer_callback", text="Подтверждение устарело")],
            )
        if event.user is None or str(event.user.id) != str(payload.get("requester_id")):
            return EventResponse(
                layer="L0",
                actions=[Action(type="answer_callback", text="Кнопка не для вас")],
            )
        await used_scoped.delete(f"confirm:wipe:{token}")
        await scoped.delete(f"confirm:wipe:{token}")
        await org_scoped.delete(f"confirm:wipe:{token}")
        if decision == "no":
            return EventResponse(
                layer="L0",
                actions=[
                    Action(type="answer_callback", text="Отменено"),
                    Action(type="reply", text="Действие отменено"),
                ],
            )
        if decision != "yes":
            return EventResponse(
                layer="L0",
                actions=[Action(type="answer_callback", text="Подтверждение устарело")],
            )
        target_id = str(payload.get("target_id"))
        try:
            count = int(payload.get("count", 20))
        except (TypeError, ValueError):
            count = 20
        count = max(1, min(100, count))
        raw_msgs = (
            await get_context_cache()
            .scope(org_id=chat.org_id, chat_id=chat.id)
            .get_list(f"msgs:{target_id}")
        )
        if not raw_msgs:
            raw_msgs = await org_scoped.get_list(f"msgs:{target_id}")
        if not raw_msgs:
            raw_msgs = await scoped.get_list(f"msgs:{target_id}")
        ids: list[Any] = []
        for item in raw_msgs[-count:]:
            if isinstance(item, dict) and item.get("id") is not None:
                ids.append(item["id"])
        if not ids:
            return EventResponse(
                layer="L0",
                actions=[
                    Action(type="answer_callback", text="Нет доступных сообщений в кэше"),
                    Action(type="reply", text="Нет доступных сообщений в кэше"),
                ],
            )
        delete_params = {
            "message_ids": ids,
            "user_id": target_id,
            "count": len(ids),
            "confirmed": True,
        }
        actions = [
            Action(type="answer_callback", text="Подтверждено"),
            Action(type="delete_range", params=delete_params),
            Action(type="reply", text=f"Удалено сообщений: {len(ids)}"),
        ]
        await enqueue_action(
            session,
            org_id=chat.org_id,
            chat=chat,
            action_type="delete_range",
            action_payload={
                "type": "delete_range",
                "user_id": target_id,
                "params": delete_params,
            },
            chat_external_id=chat.external_id,
            verdict={
                "source": "wipe_confirmed",
                "target_user_id": target_id,
                "requester_id": payload.get("requester_id"),
            },
            attempt_extra={"source": "wipe_confirmed"},
        )
        await audit(
            session,
            org_id=chat.org_id,
            actor_user_id=None,
            actor_type="bot",
            action="command.wipe_confirmed",
            details={
                "chat_id": chat.id,
                "target_id": target_id,
                "count": len(ids),
                "requester_id": payload.get("requester_id"),
            },
        )
        await session.flush()
        return EventResponse(actions=actions, layer="L0", verdict="allow", action="allow")

    if len(parts) != 3 or parts[0] != "review":
        return EventResponse(
            layer="L0", actions=[Action(type="answer_callback", text="Кнопка устарела")]
        )
    try:
        incident_id = int(parts[1])
    except ValueError:
        return EventResponse(layer="L0")
    decision = parts[2]
    incident = await session.scalar(
        select(Incident)
        .where(
            Incident.id == incident_id,
            Incident.chat_id == chat.id,
            Incident.org_id == chat.org_id,
            Incident.status == "review",
            Incident.dry_run.is_(False),
        )
        .with_for_update()
    )
    if incident is None:
        return EventResponse(
            layer="L0", actions=[Action(type="answer_callback", text="Инцидент не найден")]
        )
    actions: list[Action] = []
    if decision == "reject":
        incident.status = "rejected"
        actions.append(Action(type="answer_callback", text="Отклонено"))
        actions.append(
            Action(type="reply", text=f"↩️ Инцидент #{incident.id} отклонён модератором.")
        )
    elif decision in {"approve", "ban"}:
        incident.status = "approved"
        if decision == "ban" and incident.platform_user_id:
            actions.append(Action(type="ban", user_id=incident.platform_user_id))
            incident.action_taken = "ban"
            actions.append(Action(type="answer_callback", text="Забанен"))
        elif incident.platform_user_id:
            actions.append(
                Action(type="warn", user_id=incident.platform_user_id, text=incident.category or "")
            )
            incident.action_taken = "warn"
            actions.append(Action(type="answer_callback", text="Подтверждено"))
        if incident.platform_user_id:
            pending = chat.platform == "telegram" and decision == "ban"
            strike = Strike(
                chat_id=chat.id,
                platform_user_id=incident.platform_user_id,
                incident_id=incident.id,
                kind="ban" if decision == "ban" else "warn",
                reason=incident.category or "нарушение правил чата",
                active=not pending,
            )
            session.add(strike)
            if pending:
                await session.flush()
                actions[0].params["pending_strike_id"] = strike.id
        actions.append(
            Action(
                type="reply",
                text=f"✅ Инцидент #{incident.id} подтверждён модератором ({brand}).",
            )
        )
    else:
        return EventResponse(layer="L0")
    await session.flush()
    return EventResponse(
        actions=actions, layer="L0", verdict="allow", action="allow", incident_id=incident.id
    )
