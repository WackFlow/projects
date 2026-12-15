"""Поддержка: статусы тикетов, редакция секретов и очистка старых обращений."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import Ticket

TICKET_STATUSES: tuple[str, ...] = ("open", "in_progress", "resolved", "closed")
USER_TICKET_STATUSES: frozenset[str] = frozenset({"open", "closed"})
STATUS_ALIASES: dict[str, str] = {
    "answered": "resolved",
    "new": "open",
    "pending": "open",
    "in-progress": "in_progress",
    "done": "resolved",
}

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{25,}\b"),
    re.compile(r"\bcs_[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}"),
    re.compile(r"(?i)\b(?:api[_-]?key|token|secret|password)\s*[=:]\s*\S{8,}"),
)


def normalize_ticket_status(value: str | None) -> str | None:
    if not value:
        return None
    raw = str(value).strip().lower()
    raw = STATUS_ALIASES.get(raw, raw)
    if raw in TICKET_STATUSES:
        return raw
    return None


def redact_support_text(text: str, *, limit: int = 4000) -> str:
    cleaned = str(text or "")
    for pattern in _SECRET_PATTERNS:
        cleaned = pattern.sub("[REDACTED]", cleaned)
    return cleaned.strip()[:limit]


def ticket_to_dict(ticket: Ticket, *, org_name: str | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": ticket.id,
        "org_id": ticket.org_id,
        "chat_id": ticket.chat_id,
        "incident_id": ticket.incident_id,
        "platform": ticket.platform,
        "platform_user_id": ticket.platform_user_id,
        "username": ticket.username,
        "subject": ticket.subject,
        "text": ticket.text,
        "status": normalize_ticket_status(ticket.status) or ticket.status,
        "answer": ticket.answer,
        "answer_delivered": bool(ticket.answer_delivered),
        "created_at": ticket.created_at.isoformat(),
        "answered_at": ticket.answered_at.isoformat() if ticket.answered_at else None,
    }
    if org_name is not None:
        data["org_name"] = org_name
    return data


async def purge_old_tickets(session: AsyncSession, *, days: int = 90) -> int:
    cutoff = datetime.now(UTC) - timedelta(days=days)
    stmt = delete(Ticket).where(
        Ticket.status.in_(("resolved", "closed", "answered")),
        or_(
            Ticket.answered_at.is_not(None) & (Ticket.answered_at < cutoff),
            Ticket.answered_at.is_(None) & (Ticket.created_at < cutoff),
        ),
    )
    result = await session.execute(stmt)
    await session.flush()
    rowcount = getattr(result, "rowcount", 0)
    return int(rowcount) if isinstance(rowcount, int) and rowcount > 0 else 0


async def list_user_tickets(
    session: AsyncSession, *, telegram_id: int, limit: int = 20
) -> list[Ticket]:
    stmt = (
        select(Ticket)
        .where(Ticket.platform_user_id == str(telegram_id))
        .order_by(Ticket.id.desc())
        .limit(min(limit, 50))
    )
    return list((await session.execute(stmt)).scalars().all())
