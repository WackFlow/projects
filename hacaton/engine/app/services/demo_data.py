"""Synthetic history only. No ingress, provider, queue or notification calls."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from typing import NamedTuple

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import (
    ActionExecution,
    AudienceEvent,
    AuditLog,
    Chat,
    ChatDailyStat,
    ChatRank,
    ChatSettings,
    Incident,
    IncidentAppeal,
    Organization,
    PolicyVersion,
    Webhook,
    WebhookDelivery,
)
from app.pipeline.base import CATEGORY_LABELS, Category, Finding, as_dict, score_to_severity
from app.services.policy_service import policy_snapshot
from app.services.simhash import simhash64
from app.services.stats import protect_sensitive_text, record_hour


class Room(NamedTuple):
    title: str
    platform: str
    mode: str
    shadow: bool
    volume: int
    rules: str


ROOMS = (
    Room(
        "Соседи • Северная набережная",
        "telegram",
        "auto",
        False,
        1320,
        "Без рекламы и сбора денег в личке.",
    ),
    Room(
        "Барахолка • Вторая жизнь",
        "vk",
        "auto",
        False,
        820,
        "Одна публикация в сутки. Без предоплаты.",
    ),
    Room(
        "Код по пятницам",
        "telegram",
        "review",
        False,
        420,
        "Обсуждаем код, а не авторов. Вакансии по пятницам.",
    ),
    Room(
        "Лекторий • Первый курс",
        "max",
        "auto",
        True,
        260,
        "Только материалы курса, без приглашений в другие группы.",
    ),
    Room(
        "Беговой клуб • На старте",
        "telegram",
        "auto",
        False,
        185,
        "Без оскорблений и продажи слотов.",
    ),
)


class Case(NamedTuple):
    room: int
    category: Category
    action: str
    score: int
    rule: str
    text: str
    reason: str
    appeal: tuple[str, str] | None = None
    failure: str = ""


# Most recent first. Each appeal belongs to the message it contests.
CASES = (
    Case(
        0,
        Category.PHISHING,
        "ban",
        98,
        "credentials",
        "Для перерасчёта ЖКХ подтвердите код из СМС на pay.invalid",
        "Запрос одноразового кода на стороннем сайте.",
    ),
    Case(
        3,
        Category.SPAM,
        "delete",
        82,
        "invite",
        "Заходите в чат с ответами: study.invalid/join",
        "Приглашение в стороннюю группу.",
    ),
    Case(
        2,
        Category.RECRUITMENT,
        "queued_review",
        58,
        "job",
        "Ищу помощника на вечер, оплата за каждую регистрацию",
        "Непрозрачные условия подработки.",
    ),
    Case(
        4,
        Category.TOXICITY,
        "warn",
        77,
        "insult",
        "Ты бездарь, бросай тренировки!",
        "Личное оскорбление участника.",
        ("open", "Это цитата из разбора травли. Проверьте предыдущее сообщение."),
    ),
    Case(
        1,
        Category.SCAM,
        "mute",
        91,
        "deposit",
        "Бронь велосипеда только после перевода половины суммы",
        "Предоплата до осмотра товара.",
        ("open", "Покупатель сам попросил отложить велосипед. Я не отправлял реквизиты."),
    ),
    Case(
        0,
        Category.SPAM,
        "delete",
        85,
        "repeat",
        "Скидка на натяжные потолки, пишите в личку!",
        "Повтор рекламы в нескольких ветках.",
        failure="Нет прав на удаление сообщения",
    ),
    Case(
        4,
        Category.RULES,
        "delete",
        75,
        "slot",
        "Передам слот на полумарафон бесплатно",
        "Упоминание передачи стартового номера.",
        ("resolved", "Передаю бесплатно через организатора. Запрещена только продажа."),
    ),
    Case(
        3,
        Category.SCAM,
        "mute",
        89,
        "grant",
        "Оформлю стипендию за комиссию, гарантия 100%",
        "Обещание выплаты за взнос.",
    ),
    Case(
        1,
        Category.SPAM,
        "mute",
        88,
        "repeat",
        "Куплю ваши телефоны! Срочный выкуп!",
        "Повтор одного объявления каждые пять минут.",
        ("rejected", "Поднимал объявление, потому что его не было видно в ленте."),
    ),
    Case(
        0,
        Category.RECRUITMENT,
        "kick",
        94,
        "transfer",
        "Нужны люди для приёма платежей на свою карту, процент сразу",
        "Набор посредников для переводов.",
    ),
    Case(
        2,
        Category.TOXICITY,
        "queued_review",
        49,
        "tone",
        "С такой архитектурой вам лучше не писать сервисы",
        "Возможен переход на личности.",
    ),
    Case(
        4,
        Category.SPAM,
        "mute",
        81,
        "repeat",
        "Оптовые скидки на кроссовки, каталог в профиле",
        "Серия одинаковых объявлений.",
        failure="Истекло время ожидания платформы",
    ),
    Case(
        1,
        Category.PHISHING,
        "ban",
        96,
        "delivery",
        "Я оплатил доставку, введите данные карты на parcel.invalid",
        "Подмена страницы сервиса доставки.",
    ),
    Case(
        0,
        Category.SCAM,
        "delete",
        90,
        "charity",
        "Срочно собираем на ремонт лифта переводом на личную карту",
        "Несогласованный сбор от имени дома.",
    ),
)


def _incident(chat: Chat, case: Case, index: int, at: datetime, expiry: datetime) -> Incident:
    verdict = "review" if case.action == "queued_review" else "block"
    rule = f"demo.{case.rule}"
    finding = as_dict(
        Finding(
            rule,
            CATEGORY_LABELS[case.category],
            case.category,
            score_to_severity(case.score),
            case.score,
            "demo",
            case.reason,
            case.text[:48],
        )
    )
    user_id = f"demo-{chat.id}-member-{index}"
    message_id = f"sample-{index}"
    actions = (
        []
        if verdict == "review"
        else [{"type": case.action, "message_id": message_id, "user_id": user_id}]
    )
    categories = [case.category.value]
    fingerprint = f"{simhash64(case.text):016x}"
    cluster = f"demo-{chat.id}-{fingerprint}"
    decision = {
        "verdict": verdict,
        "score": case.score,
        "categories": categories,
        "reason_code": rule,
        "action": case.action,
        "suppressed": chat.shadow_mode,
        "suppressed_actions": actions if chat.shadow_mode else [],
    }
    trace = {
        "L0": {
            "normalized_empty": False,
            "normal": True,
            "rate": 1 + index % 4,
            "simhash_matched": case.rule == "repeat",
        },
        "L1": {
            "findings": [finding],
            "score": case.score,
            "action": verdict,
            "tfidf": case.score / 100,
        },
        "L2": {
            "called": False,
            "used": True,
            "status": "cached",
            "cached": True,
            "verdict": verdict,
            "risk_score": case.score,
            "category": case.category.value,
            "explanation": case.reason,
        }
        if verdict == "review"
        else {
            "called": False,
            "used": False,
            "status": "not_needed",
            "explanation": "Достаточно локальных правил.",
        },
        "decision": decision,
        "dry_run": chat.shadow_mode,
        "simhash": fingerprint,
        "cluster_id": cluster,
    }
    return Incident(
        org_id=chat.org_id,
        chat_id=chat.id,
        platform=chat.platform,
        external_chat_id=chat.external_id,
        message_id=message_id,
        message_revision="1",
        platform_user_id=user_id,
        username=f"participant_{index + 1}",
        text=protect_sensitive_text(case.text),
        verdict=verdict,
        category=case.category.value,
        categories=categories,
        score=case.score,
        reason_code=rule,
        findings=[finding],
        trace=trace,
        dry_run=chat.shadow_mode,
        action_taken="" if chat.shadow_mode else case.action,
        actions=[] if chat.shadow_mode else actions,
        status="review" if verdict == "review" else "auto",
        source="raid" if case.rule == "repeat" and case.room == 1 else "message",
        simhash=fingerprint,
        cluster_id=cluster,
        created_at=at,
        expires_at=expiry,
    )


def _appeal(incident: Incident, status: str, reason: str) -> IncidentAppeal:
    created = incident.created_at + timedelta(minutes=7)
    resolved = created + timedelta(minutes=23) if status != "open" else None
    incident.status = {"open": "appealed", "resolved": "approved", "rejected": "rejected"}[status]
    return IncidentAppeal(
        org_id=incident.org_id,
        incident_id=incident.id,
        status=status,
        label={"resolved": "false_positive", "rejected": "true_positive"}.get(status),
        reason=reason,
        created_at=created,
        updated_at=resolved or created,
        resolved_at=resolved,
        sla_due_at=created + timedelta(hours=24),
    )


def _dead_letter(chat: Chat, incident: Incident, error: str) -> ActionExecution:
    failed = incident.created_at + timedelta(minutes=5)
    return ActionExecution(
        org_id=chat.org_id,
        chat_id=chat.id,
        incident_id=incident.id,
        platform=chat.platform,
        external_chat_id=chat.external_id,
        message_id=incident.message_id,
        action_type=incident.action_taken,
        attempt=incident.actions[0],
        verdict=incident.trace["decision"],
        status="dead",
        attempts=5,
        max_attempts=5,
        ok=False,
        diagnostics={
            "demo_sample": True,
            "dead_reason": "max_attempts_exhausted",
            "last_error": error,
        },
        result={"status": "dead", "dead": True, "ok": False, "error": error},
        created_at=incident.created_at,
        dead_at=failed,
        next_attempt_at=failed,
        last_attempt_at=failed,
    )


async def provision_demo(session: AsyncSession, org: Organization) -> None:
    """Populate only the just-created demo tenant, in the login transaction."""
    if not org.is_demo or org.status != "demo":
        raise ValueError("Demo organization required")
    now = org.created_at
    expiry = now + timedelta(days=1)
    start = now - timedelta(days=14)
    chats = [
        Chat(
            org_id=org.id,
            external_id=f"demo-{org.id}-{index}",
            platform=room.platform,
            title=room.title,
            mode=room.mode,
            shadow_mode=room.shadow,
            created_at=start,
            settings=ChatSettings(
                rules_text=room.rules,
                welcome_text=f"Добро пожаловать! {room.rules}",
                review_threshold=35 + index * 2,
                block_threshold=70 + index,
            ),
        )
        for index, room in enumerate(ROOMS)
    ]
    hook = Webhook(
        org_id=org.id,
        name="Журнал модерации • пример",
        enabled=False,
        url="https://events.invalid/moderation",
        created_at=start,
    )
    session.add_all([*chats, hook])
    await session.flush()

    history: list[tuple[Case, Incident]] = []
    daily: dict[tuple[int, str], list[Incident]] = defaultdict(list)
    # Keep ID order chronological for the incident cursor. Older days vary in intensity.
    morning = now.replace(hour=8, minute=0, second=0, microsecond=0)
    samples = [
        (morning - timedelta(days=day) + timedelta(hours=2 * i), CASES[(day * 3 + i) % len(CASES)])
        for day in range(13, 0, -1)
        for i in range(1 + day % 4)
    ]
    samples.extend(
        (now - timedelta(minutes=3 + i * 27), case) for i, case in reversed(list(enumerate(CASES)))
    )
    for index, (at, case) in enumerate(samples):
        chat = chats[case.room]
        incident = _incident(chat, case, index, at, expiry)
        history.append((case, incident))
        daily[chat.id, incident.created_at.date().isoformat()].append(incident)
        session.add(incident)
    await session.flush()

    for room, chat in zip(ROOMS, chats, strict=True):
        assert chat.settings is not None
        session.add(
            PolicyVersion(
                org_id=org.id,
                chat_id=chat.id,
                version=1,
                config=policy_snapshot(chat, chat.settings),
                created_at=start,
            )
        )
        for n, rank in enumerate(("helper", "moderator", "senior")):
            session.add(
                ChatRank(chat_id=chat.id, platform_user_id=f"98{chat.id:08d}{n}", rank=rank)
            )
        for day in range(13, -1, -1):
            at = now - timedelta(days=day)
            date = at.date().isoformat()
            rows = daily[chat.id, date]
            volume = room.volume * (72 + (day * 19 + room.volume) % 53) // 100
            cached = sum(row.verdict == "review" for row in rows)
            stat = ChatDailyStat(
                chat_id=chat.id,
                org_id=org.id,
                day=date,
                messages_total=volume,
                incidents_total=len(rows),
                categories=dict(Counter(row.category for row in rows)),
                llm_cached_calls=cached,
                llm_calls=0,
                tokens_saved=0,
                clusters_total=len({row.cluster_id for row in rows}),
            )
            hours = range(24 if day else now.hour + 1)
            weights = [3 + (h * 7 + day) % 5 + (8 if 8 <= h <= 21 else 0) for h in hours]
            remaining = volume - len(rows)
            weight = sum(weights)
            for h, share in enumerate(weights):
                batch = [row for row in rows if row.created_at.hour == h]
                clean = remaining * share // weight
                remaining -= clean
                weight -= share
                calls = clean // 16
                messages = clean + len(batch)
                saved = (messages - calls) * 64
                stat.tokens_saved += saved
                stat.llm_calls += calls
                record_hour(
                    stat,
                    h,
                    messages=messages,
                    incidents=len(batch),
                    tokens_saved=saved,
                    l0=clean // 3,
                    cache=sum(row.verdict == "review" for row in batch),
                    l2=calls,
                    categories=Counter(row.category for row in batch if row.category),
                )
            stat.llm_skipped_calls = volume - cached - stat.llm_calls
            session.add(stat)
            if day % 3 == 1:
                session.add(
                    AudienceEvent(
                        org_id=org.id,
                        chat_id=chat.id,
                        platform=chat.platform,
                        external_chat_id=chat.external_id,
                        platform_user_id=f"demo-{chat.id}-join-{day}",
                        username=f"newcomer_{day}",
                        risk_score=day * 5,
                        joined_at=at,
                        created_at=at,
                        expires_at=expiry,
                    )
                )

    for case, incident in history[-len(CASES) :]:
        if case.appeal:
            appeal = _appeal(incident, *case.appeal)
            session.add(appeal)
            session.add(
                AuditLog(
                    org_id=org.id,
                    actor_type="system",
                    action="incident.appeal",
                    details={"incident_id": incident.id},
                    created_at=appeal.created_at,
                )
            )
        if case.failure:
            session.add(_dead_letter(chats[case.room], incident, case.failure))
        if not incident.dry_run:
            delivered = incident.created_at + timedelta(seconds=2)
            session.add(
                WebhookDelivery(
                    org_id=org.id,
                    webhook_id=hook.id,
                    target_host="events.invalid",
                    status="delivered",
                    attempts=1,
                    http_status=204,
                    created_at=incident.created_at,
                    last_attempt_at=delivered,
                    delivered_at=delivered,
                    next_attempt_at=delivered,
                    idempotency_key=f"sample-{org.id}-{incident.id}",
                    expires_at=expiry,
                )
            )
    await session.flush()
