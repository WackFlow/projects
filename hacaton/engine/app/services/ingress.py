"""Admission and durable redelivery receipts owned by the caller's transaction."""

import hashlib
import json
from datetime import timedelta

from fastapi import HTTPException
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.events import Event, EventResponse
from app.models.entities import Chat, IngressReceipt

RECEIPT_TTL = timedelta(days=1)
ADMISSION_SLOTS = 12


def _digest(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()


async def lock_chat(session: AsyncSession, event: Event) -> None:
    await lock_binding(session, event.platform, event.chat.external_id)


async def lock_binding(session: AsyncSession, platform: str, external_id: str) -> None:
    """Use PG lock admission order even when the chat does not exist yet."""
    key = int.from_bytes(
        bytes.fromhex(_digest("ingress", platform, external_id))[:8],
        "big",
        signed=True,
    )
    original = await session.scalar(text("SELECT current_setting('lock_timeout')"))
    await session.execute(text("SET LOCAL lock_timeout = '5s'"))
    try:
        await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) != "55P03":
            raise
        await session.rollback()
        raise HTTPException(503, "Chat intake busy", headers={"Retry-After": "1"}) from exc
    await session.execute(
        text("SELECT set_config('lock_timeout', :previous, true)"), {"previous": original}
    )


def receipt_keys(chat: Chat, event: Event) -> list[str]:
    prefix = (chat.org_id, event.platform)
    keys: list[str] = []
    if event.update_id is not None:
        keys.append(
            _digest(*prefix, "update", str(event.bot_id or "default"), str(event.update_id))
        )
    if event.message and event.type in {"edit", "message"} and (event.type == "edit" or not keys):
        message = event.message
        revision = _digest(message.model_dump(mode="json"))
        message_id = message.id or _digest(revision, event.user.id if event.user else None)
        keys.append(_digest(*prefix, chat.external_id, f"#{event.type}:{message_id}", revision))
    if not keys and event.callback:
        keys.append(_digest(*prefix, chat.external_id, "callback", event.callback.id))
    return keys


async def claim(session: AsyncSession, chat: Chat, keys: list[str]) -> EventResponse | None:
    # The savepoint rolls back a partially claimed pair (delivery ID + edit revision).
    savepoint = await session.begin_nested()
    for key in keys:
        await session.execute(
            delete(IngressReceipt).where(
                IngressReceipt.key == key, IngressReceipt.expires_at <= func.now()
            )
        )
        claimed = await session.scalar(
            insert(IngressReceipt)
            .values(key=key, chat_id=chat.id, expires_at=func.now() + RECEIPT_TTL, result={})
            .on_conflict_do_nothing(index_elements=[IngressReceipt.key])
            .returning(IngressReceipt.key)
        )
        if claimed is None:
            result = await session.scalar(
                select(IngressReceipt.result).where(
                    IngressReceipt.key == key, IngressReceipt.chat_id == chat.id
                )
            )
            await savepoint.rollback()
            replay = EventResponse(**(result or {}), trace={"L0": {"duplicate": True}})
            if replay.dry_run:
                replay.trace["dry_run"] = True
            return replay
    await savepoint.commit()
    # Two-int advisory keys use a separate namespace from the chat lock above.
    slot = await session.scalar(
        text(
            "SELECT n FROM generate_series(1, :slots) n WHERE pg_try_advisory_xact_lock(1162037582, n) LIMIT 1"
        ),
        {"slots": ADMISSION_SLOTS},
    )
    if slot is None:
        # Unmark ALL receipts and provisional chat state before returning a retriable rejection.
        await session.rollback()
        raise HTTPException(503, "Event intake busy", headers={"Retry-After": "1"})
    return None


async def finish(session: AsyncSession, keys: list[str], result: EventResponse) -> None:
    if keys:
        # No message content, traces, action payloads or usernames in durable receipts.
        summary = result.model_dump(
            include={
                "verdict",
                "action",
                "score",
                "category",
                "categories",
                "incident_id",
                "dry_run",
            }
        )
        await session.execute(
            update(IngressReceipt).where(IngressReceipt.key.in_(keys)).values(result=summary)
        )
