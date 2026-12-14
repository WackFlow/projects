"""Обработка событий площадок: preflight, конвейер, решение и действия."""

from __future__ import annotations

import hashlib
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.cache.base import Cache, get_cache
from app.core.events import Action, Event, EventResponse
from app.models.entities import (
    Chat,
    ChatSettings,
    Incident,
    Strike,
    UserActivity,
)
from app.pipeline.base import Category, as_dict
from app.pipeline.normalize import normalize_text
from app.services.analysis_service import AnalysisOutcome, analyze_text
from app.services.stats import bump_daily_stat, create_incident, dispatch_webhooks

CONNECT_HINT = (
    "Этот чат ещё не подключён к платформе. Добавьте бота-конфигуратора, чтобы зарегистрировать "
    "организацию, или подключите чат командой /link <код> из панели."
)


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
        return chat
    chat = Chat(org_id=org_id, platform=platform, external_id=str(external_id), title=title)
    session.add(chat)
    await session.flush()
    chat.settings = ChatSettings(chat_id=chat.id)
    session.add(chat.settings)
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
    chat_id: int,
    user_id: str,
    text: str,
    antiraid: dict[str, Any],
) -> bool:
    if not antiraid.get("enabled", True):
        return False
    normalized = normalize_text(text)
    if len(normalized) < 12:
        return False
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:24]
    key = f"dup:{chat_id}:{digest}"
    entries = await cache.get_list(key)
    updated: list[Any] = [e for e in entries if isinstance(e, dict)]
    if not any(e.get("u") == user_id for e in updated):
        updated.append({"u": user_id, "t": int(time.time())})
    await cache.set(key, updated, 180)
    threshold = int(antiraid.get("duplicate_threshold", 3))
    return len({e.get("u") for e in updated}) >= threshold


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
    brand = await get_brand_name(session)
    chat = await load_chat(session, event.platform, event.chat.external_id)
    if chat is None:
        if org_id_for_ingest is not None:
            chat = await get_or_create_chat(
                session,
                event.platform,
                event.chat.external_id,
                event.chat.title,
                org_id_for_ingest,
            )
        else:
            if event.type in {"message", "command"}:
                return EventResponse(
                    actions=[Action(type="reply", text=CONNECT_HINT)],
                    verdict="allow",
                    action="allow",
                    layer="L0",
                    explanation="Чат не подключён",
                    trace={"L0": {"unknown_chat": True}},
                )
            return EventResponse(layer="L0", trace={"L0": {"unknown_chat": True}})
    settings = ensure_settings(chat)
    if event.chat.title and chat.title != event.chat.title:
        chat.title = event.chat.title

    if event.type == "join":
        return await _handle_join(session, chat, settings, event, cache, brand, started)
    if event.type == "leave":
        if event.user:
            await _update_activity(
                session, chat, event.user.id, event.user.username, is_message=False
            )
        return EventResponse(layer="L0", trace={"L0": {"leave": True}})
    if event.type == "callback":
        return await _handle_callback(session, chat, event, brand)
    if event.type == "command":
        return EventResponse(
            actions=[Action(type="reply", text="Команды обрабатываются через /internal/commands.")],
            layer="L0",
        )
    if event.type not in {"message", "edit"} or event.message is None or event.user is None:
        return EventResponse(layer="L0")

    user = event.user
    message = event.message
    if user.is_bot:
        return EventResponse(layer="L0", trace={"L0": {"skipped": "bot"}})
    if _is_privileged(chat, settings, user.id, user.username, user.is_admin):
        return EventResponse(layer="L0", trace={"L0": {"skipped": "privileged"}})
    immunity_key = f"un:{chat.id}:{user.id}"
    if await cache.get(immunity_key):
        return EventResponse(layer="L0", trace={"L0": {"skipped": "immunity"}})

    message_key = str(message.id or hashlib.sha256(message.text.encode("utf-8")).hexdigest()[:16])
    dedup_key = f"dedup:{chat.id}:{event.type}:{message_key}"
    if await cache.get(dedup_key):
        return EventResponse(layer="L0", trace={"L0": {"skipped": "dedup"}})
    await cache.set(dedup_key, 1, 60)

    if chat.mode == "off":
        if event.type == "message":
            await _update_activity(session, chat, user.id, user.username, is_message=True)
        return EventResponse(layer="L0", trace={"L0": {"skipped": "mode_off"}})

    if event.type == "message":
        rate_key = f"rate:{chat.id}:{user.id}"
        rate = await cache.incr(rate_key, 10)
        if rate > 10:
            actions = [
                Action(type="delete_message", message_id=message.id),
                Action(
                    type="mute",
                    user_id=user.id,
                    duration_minutes=10,
                    text="Флуд: отправка сообщений временно ограничена.",
                ),
                Action(
                    type="notify",
                    text=f"🚨 Флуд от {user.username or user.id}: ограничение 10 минут.",
                ),
            ]
            incident = await create_incident(
                session,
                org_id=chat.org_id,
                chat_id=chat.id,
                platform=chat.platform,
                external_chat_id=chat.external_id,
                message_id=message.id,
                platform_user_id=user.id,
                username=user.username,
                text=message.text,
                verdict="block",
                action_taken="mute",
                category=Category.SPAM.value,
                categories=[Category.SPAM.value],
                score=90,
                findings=[],
                trace={"L0": {"flood": rate}},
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
                },
            )
            return EventResponse(
                actions=actions,
                verdict="block",
                action="block",
                incident_id=incident.id,
                score=90,
                category=Category.SPAM.value,
                categories=[Category.SPAM.value],
                layer="L0",
                explanation="Флуд",
                latency_ms=int((time.perf_counter() - started) * 1000),
            )

        antiraid = settings.antiraid or {}
        if await _check_raid_duplicate(cache, chat.id, user.id, message.text, antiraid):
            actions = [
                Action(type="delete_message", message_id=message.id),
                Action(
                    type="restrict_chat",
                    params={"raid": True, "lockdown": True},
                    text="Обнаружен рейд: новые сообщения временно ограничены.",
                ),
                Action(
                    type="notify",
                    text=f"🚨 Рейд в чате {chat.title or chat.external_id}: одинаковые сообщения.",
                ),
            ]
            incident = await create_incident(
                session,
                org_id=chat.org_id,
                chat_id=chat.id,
                platform=chat.platform,
                external_chat_id=chat.external_id,
                message_id=message.id,
                platform_user_id=user.id,
                username=user.username,
                text=message.text,
                verdict="block",
                action_taken="restrict_chat",
                category=Category.SPAM.value,
                categories=[Category.SPAM.value],
                score=92,
                findings=[],
                trace={"L0": {"raid_duplicate": True}},
                actions=[a.model_dump() for a in actions],
                source="raid",
                status="auto",
            )
            await bump_daily_stat(
                session, chat=chat, messages=1, incidents=1, category=Category.SPAM.value
            )
            return EventResponse(
                actions=actions,
                verdict="block",
                action="block",
                incident_id=incident.id,
                score=92,
                category=Category.SPAM.value,
                categories=[Category.SPAM.value],
                layer="L0",
                explanation="Рейд: одинаковые сообщения",
                latency_ms=int((time.perf_counter() - started) * 1000),
            )

        await _update_activity(session, chat, user.id, user.username, is_message=True)

    context_key = f"chatbuf:{chat.id}"
    context_list = await cache.get_list(context_key)
    context = [str(item.get("text", "")) for item in context_list if isinstance(item, dict)][-5:]
    if event.type == "message":
        await cache.push_bounded(
            context_key,
            {"id": message.id, "u": user.id, "text": message.text[:500]},
            max_len=20,
            ttl_seconds=172800,
        )
        user_buf_key = f"msgs:{chat.id}:{user.id}"
        await cache.push_bounded(
            user_buf_key,
            {"id": message.id, "text": message.text[:500], "ts": int(time.time())},
            max_len=50,
            ttl_seconds=172800,
        )

    outcome = await analyze_text(
        session,
        text=message.text,
        urls=tuple(message.urls),
        review_threshold=settings.review_threshold,
        block_threshold=settings.block_threshold,
        custom_rules_text=settings.custom_rules_text,
        stop_words=list(settings.stop_words or []),
        enabled_categories=set(settings.enabled_categories or []) or None,
        org_id=chat.org_id,
        network_id=chat.network_id,
        cache=cache,
        context=context,
    )

    if outcome.action == "allow":
        if event.type == "message":
            await bump_daily_stat(
                session,
                chat=chat,
                messages=1,
                llm_calls=1 if outcome.llm_used else 0,
                tokens_saved=outcome.tokens_saved,
            )
        return EventResponse(
            verdict="allow",
            action="allow",
            score=outcome.score,
            category=outcome.category,
            categories=outcome.categories,
            layer=outcome.layer,
            explanation=outcome.explanation,
            trace=outcome.trace,
            llm_used=outcome.llm_used,
            tokens_saved=outcome.tokens_saved,
            latency_ms=int((time.perf_counter() - started) * 1000),
        )

    forced_block = outcome.verdict is not None and outcome.verdict.forced
    high_risk = outcome.score >= settings.block_threshold or forced_block
    actions: list[Action] = []
    action_taken = ""
    verdict_label = "review"

    if chat.mode == "review":
        verdict_label = "quarantine" if high_risk else "review"
        if high_risk and message.id:
            actions.append(Action(type="delete_message", message_id=message.id))
        incident = await create_incident(
            session,
            org_id=chat.org_id,
            chat_id=chat.id,
            platform=chat.platform,
            external_chat_id=chat.external_id,
            message_id=message.id,
            platform_user_id=user.id,
            username=user.username,
            text=message.text,
            verdict=verdict_label,
            action_taken="queued_review",
            category=outcome.category,
            categories=outcome.categories,
            score=outcome.score,
            findings=[as_dict(f) for f in outcome.findings],
            trace=outcome.trace,
            actions=[],
            source=event.type,
            status="review",
        )
        notice = _review_notice(incident, outcome, brand)
        notify_action = Action(
            type="notify",
            text=notice,
            params={
                "incident_id": incident.id,
                "review": True,
                "log_chat_id": chat.log_chat_id,
            },
        )
        actions.append(notify_action)
        incident.actions = [a.model_dump() for a in actions]
        action_taken = "queued_review"
    else:
        verdict_label = "block"
        if message.id:
            actions.append(Action(type="delete_message", message_id=message.id))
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

        incident = await create_incident(
            session,
            org_id=chat.org_id,
            chat_id=chat.id,
            platform=chat.platform,
            external_chat_id=chat.external_id,
            message_id=message.id,
            platform_user_id=user.id,
            username=user.username,
            text=message.text,
            verdict=verdict_label,
            action_taken=stage_action,
            category=outcome.category,
            categories=outcome.categories,
            score=outcome.score,
            findings=[as_dict(f) for f in outcome.findings],
            trace=outcome.trace,
            actions=[],
            source=event.type,
            status="auto",
        )
        expires = None
        if stage_action == "mute" and stage.get("minutes"):
            expires = datetime.now(UTC) + timedelta(minutes=int(stage["minutes"]))
        if stage_action != "delete":
            session.add(
                Strike(
                    chat_id=chat.id,
                    platform_user_id=str(user.id),
                    incident_id=incident.id,
                    kind=stage_action,
                    reason=outcome.explanation or "нарушение правил чата",
                    duration_minutes=int(duration) if duration else None,
                    active=True,
                    expires_at=expires,
                )
            )
            activity_stmt = select(UserActivity).where(
                UserActivity.chat_id == chat.id,
                UserActivity.platform_user_id == str(user.id),
            )
            activity = (await session.execute(activity_stmt)).scalar_one_or_none()
            if activity is not None:
                activity.strikes_count += 1
                if stage_action == "warn":
                    activity.warnings_count += 1
        log_target = chat.log_chat_id
        actions.append(
            Action(
                type="notify",
                text=f"✅ Автомодерация: {outcome.explanation or 'нарушение'} "
                f"(категория {outcome.category}, оценка {outcome.score}, действие: {stage_action})",
                params={"incident_id": incident.id, "log_chat_id": log_target},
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
        llm_calls=1 if outcome.llm_used else 0,
        tokens_saved=outcome.tokens_saved,
        category=outcome.category,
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
            "message_id": message.id,
            "user_id": user.id,
            "username": user.username,
        },
    )
    return EventResponse(
        actions=actions,
        verdict=verdict_label,
        action=verdict_label,
        incident_id=incident.id,
        score=outcome.score,
        category=outcome.category,
        categories=outcome.categories,
        layer=outcome.layer,
        explanation=outcome.explanation,
        trace=outcome.trace,
        latency_ms=int((time.perf_counter() - started) * 1000),
        llm_used=outcome.llm_used,
        tokens_saved=outcome.tokens_saved,
    )


async def _handle_join(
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
    await _update_activity(session, chat, event.user.id, event.user.username, is_message=False)
    actions: list[Action] = []
    if settings.lockdown:
        actions.append(
            Action(
                type="ban",
                user_id=event.user.id,
                text="Режим атаки: вход новых участников запрещён.",
            )
        )
        actions.append(
            Action(
                type="notify",
                text=f"🛡️ Режим атаки: {event.user.username or event.user.id} удалён при входе.",
            )
        )
        return EventResponse(
            actions=actions,
            verdict="block",
            action="block",
            layer="L0",
            explanation="Режим атаки (lockdown)",
            latency_ms=int((time.perf_counter() - started) * 1000),
        )
    antiraid = settings.antiraid or {}
    if antiraid.get("enabled", True):
        joins = await cache.incr(f"joins:{chat.id}", 60)
        if joins >= int(antiraid.get("joins_per_minute", 10)):
            actions.append(
                Action(
                    type="restrict_chat",
                    params={"raid": True, "lockdown": True},
                    text=f"🚨 Обнаружен рейд ({joins} входов/мин). Новые участники временно не могут писать.",
                )
            )
            incident = await create_incident(
                session,
                org_id=chat.org_id,
                chat_id=chat.id,
                platform=chat.platform,
                external_chat_id=chat.external_id,
                platform_user_id=event.user.id,
                username=event.user.username,
                text="",
                verdict="block",
                action_taken="restrict_chat",
                category=Category.SPAM.value,
                categories=[Category.SPAM.value],
                score=95,
                findings=[],
                trace={"L0": {"joins_per_minute": joins}},
                actions=[a.model_dump() for a in actions],
                source="raid",
                status="auto",
            )
            await session.flush()
            await dispatch_webhooks(
                session,
                org_id=chat.org_id,
                event="raid",
                payload={"incident_id": incident.id, "joins": joins, "chat_id": chat.external_id},
            )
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
                latency_ms=int((time.perf_counter() - started) * 1000),
            )
    if settings.welcome_text:
        text = settings.welcome_text.replace(
            "{name}", event.user.name or event.user.username or "друг"
        )
        actions.append(Action(type="reply", text=f"{brand}\n{text}" if brand not in text else text))
    return EventResponse(
        actions=actions,
        layer="L0",
        explanation="Приветствие",
        latency_ms=int((time.perf_counter() - started) * 1000),
    )


async def _handle_callback(
    session: AsyncSession,
    chat: Chat,
    event: Event,
    brand: str,
) -> EventResponse:
    if event.callback is None:
        return EventResponse(layer="L0")
    parts = event.callback.data.split(":")
    if len(parts) != 3 or parts[0] != "review":
        return EventResponse(
            layer="L0", actions=[Action(type="answer_callback", text="Кнопка устарела")]
        )
    try:
        incident_id = int(parts[1])
    except ValueError:
        return EventResponse(layer="L0")
    decision = parts[2]
    incident = await session.get(Incident, incident_id)
    if incident is None or incident.org_id != chat.org_id:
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
            session.add(
                Strike(
                    chat_id=chat.id,
                    platform_user_id=incident.platform_user_id,
                    incident_id=incident.id,
                    kind="ban" if decision == "ban" else "warn",
                    reason=incident.category or "нарушение правил чата",
                    active=True,
                )
            )
        actions.append(
            Action(
                type="reply",
                text=f"✅ Инцидент #{incident.id} подтверждён модератором ({brand}).",
            )
        )
    else:
        return EventResponse(layer="L0")
    await session.flush()
    return EventResponse(actions=actions, layer="L0", verdict="allow", action="allow")
