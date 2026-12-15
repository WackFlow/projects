"""Поведенческие сигналы: скорость join→ссылка, форвард-бласты, FP-rate правил."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache.base import Cache
from app.config import get_settings
from app.models.entities import Incident, IncidentAppeal
from app.pipeline.base import Category, Finding, Severity
from app.pipeline.normalize import normalize_text


async def record_join_timestamp(
    cache: Cache,
    *,
    org_id: int,
    chat_id: int,
    platform_user_id: str,
    now: datetime | None = None,
) -> None:
    moment = now or datetime.now(UTC)
    scoped = cache.scope(org_id=org_id, chat_id=chat_id)
    await scoped.set(f"joined_at:{platform_user_id}", moment.timestamp(), 3600)


async def join_to_first_link_finding(
    cache: Cache,
    *,
    org_id: int,
    chat_id: int,
    platform_user_id: str,
    has_link: bool,
    now: datetime | None = None,
) -> tuple[Finding | None, float | None]:
    if not has_link:
        return None, None
    moment = now or datetime.now(UTC)
    scoped = cache.scope(org_id=org_id, chat_id=chat_id)
    raw = await scoped.get(f"joined_at:{platform_user_id}")
    if raw is None:
        return None, None
    try:
        joined = float(raw)
    except (TypeError, ValueError):
        return None, None
    elapsed = max(0.0, moment.timestamp() - joined)
    limit = max(1, int(get_settings().quick_link_seconds))
    if elapsed > limit:
        return None, elapsed
    finding = Finding(
        rule_id="behavior.join_to_first_link",
        title="Ссылка сразу после вступления",
        category=Category.SPAM,
        severity=Severity.HIGH,
        score=78,
        detector="behavior",
        explain=(
            f"Пользователь отправил ссылку через {int(elapsed)} с после вступления "
            f"(порог {limit} с)"
        ),
        evidence=f"elapsed_seconds={int(elapsed)}",
    )
    return finding, elapsed


async def forward_blast_finding(
    cache: Cache,
    *,
    org_id: int,
    chat_id: int,
    forward_origin: str | None,
    text: str,
    now: datetime | None = None,
) -> tuple[Finding | None, int]:
    origin = (forward_origin or "").strip()
    if not origin:
        return None, 0
    settings = get_settings()
    moment = now or datetime.now(UTC)
    timestamp = moment.timestamp()
    window = max(30, int(settings.blast_window_seconds))
    threshold = max(2, int(settings.blast_chat_threshold))
    origin_hash = hashlib.sha256(normalize_text(origin).encode("utf-8")).hexdigest()[:20]
    text_hash = hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()[:16]
    scoped = cache.scope(org_id=org_id)
    key = f"blast:{origin_hash}:{text_hash}"
    entries = await scoped.get_list(key)
    recent: list[dict[str, object]] = []
    chats: set[int] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        try:
            entry_ts = float(entry.get("ts") or 0)
            entry_chat = int(entry.get("c") or 0)
        except (TypeError, ValueError):
            continue
        if timestamp - entry_ts > window:
            continue
        recent.append(entry)
        chats.add(entry_chat)
    if chat_id not in chats:
        recent.append({"c": chat_id, "ts": timestamp})
        chats.add(chat_id)
        await scoped.push_bounded(
            key, {"c": chat_id, "ts": timestamp}, max_len=500, ttl_seconds=window
        )
    distinct = len(chats)
    if distinct < threshold:
        return None, distinct
    finding = Finding(
        rule_id="behavior.multichat_forward_blast",
        title="Массовая пересылка из канала по чатам",
        category=Category.SPAM,
        severity=Severity.HIGH,
        score=80,
        detector="behavior",
        explain=(f"Одинаковый форвард «{origin[:80]}» замечен в {distinct} чатах за {window} с"),
        evidence=f"chats={distinct} origin={origin[:80]}",
    )
    return finding, distinct


async def rule_fp_report(
    session: AsyncSession, org_id: int, *, limit: int = 1000
) -> dict[str, object]:
    incidents = list(
        (
            await session.execute(
                select(Incident)
                .where(Incident.org_id == org_id)
                .order_by(Incident.id.desc())
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )
    feedback = list(
        (
            await session.execute(
                select(IncidentAppeal).where(
                    IncidentAppeal.org_id == org_id,
                    IncidentAppeal.kind == "feedback",
                )
            )
        )
        .scalars()
        .all()
    )
    fp_incidents = {row.incident_id for row in feedback if row.label == "false_positive"}
    total_feedback = sum(1 for row in feedback if row.label in {"false_positive", "true_positive"})
    rule_stats: dict[str, dict[str, int]] = {}
    for incident in incidents:
        findings = incident.findings if isinstance(incident.findings, list) else []
        rule_ids = {
            str(item.get("rule_id"))
            for item in findings
            if isinstance(item, dict) and item.get("rule_id")
        }
        if not rule_ids:
            rule_ids = {str(incident.reason_code or "unknown")}
        for rule_id in rule_ids:
            entry = rule_stats.setdefault(rule_id, {"incidents": 0, "false_positives": 0})
            entry["incidents"] += 1
            if incident.id in fp_incidents:
                entry["false_positives"] += 1
    items = [
        {
            "rule_id": rule_id,
            "incidents": stats["incidents"],
            "false_positives": stats["false_positives"],
            "fp_rate": round(stats["false_positives"] / stats["incidents"], 4)
            if stats["incidents"]
            else 0.0,
        }
        for rule_id, stats in rule_stats.items()
    ]
    items.sort(key=lambda item: (-int(item["incidents"]), str(item["rule_id"])))
    return {
        "org_id": org_id,
        "feedback_total": total_feedback,
        "false_positives_total": len(fp_incidents),
        "items": items[:100],
    }
