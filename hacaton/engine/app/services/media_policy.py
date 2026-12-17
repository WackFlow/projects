"""Telegram media is ephemeral and accepted only from the internal adapter."""

import base64
import hashlib
import re
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cache.base import Cache
from app.core.events import Event, MessageInfo, UserInfo
from app.models.entities import Chat, Organization, Strike, UserActivity
from app.services import antivirus, media_ai


class MediaPayload(BaseModel):
    kind: Literal["hash", "stt", "vision", "stickers"]
    data: str = Field(max_length=2796204, repr=False, exclude=True)


class AdapterEvent(Event):
    media: MediaPayload | None = Field(default=None, exclude=True, repr=False)


def deletion_rule(message: MessageInfo, policy: dict[str, Any]) -> str | None:
    selected = set(policy.get("delete_types", []))
    if not selected:
        return None
    signals = {
        "channel": message.is_channel_post or bool(message.sender_chat),
        "forward": message.is_forwarded or bool(message.forward_origin),
        "inline_bot": message.inline_bot,
        "command": not message.attachments and message.text.lstrip().startswith("/"),
        "custom_emoji": message.custom_emoji,
        "game": message.game,
        "sticker": bool(message.sticker_pack),
        "link": bool(
            message.urls
            or message.has_link
            or re.search(r"(?i)\b(?:https?://|www\.|t\.me/)", message.text)
        ),
    }
    for item in message.attachments:
        signals[str(item.get("kind"))] = True
    return next((name for name, present in signals.items() if present and name in selected), None)


def trust_score(
    activity: UserActivity | None, *, sanctioned: bool, privileged: bool = False
) -> int:
    if privileged:
        return 100
    if not activity or sanctioned or activity.warnings_count or activity.strikes_count:
        return 0
    days = max(0, (datetime.now(UTC) - activity.first_seen).days)
    # Neither tenure alone nor a burst from a new account reaches the default threshold.
    return (
        min(days * 3, 45)
        + min(activity.clean_messages, 45)
        + (10 if days and activity.clean_messages else 0)
    )


def pack_key(name: str) -> str:
    return "pack:" + hashlib.sha256(name.casefold().encode()).hexdigest()


async def media_plan(
    session: AsyncSession,
    chat: Chat,
    org: Organization,
    user: UserInfo,
    message: MessageInfo,
    cache: Cache,
) -> str | None:
    from app.services.event_service import _is_privileged

    settings = chat.settings
    if (
        chat.platform != "telegram"
        or not settings
        or chat.status != "active"
        or chat.mode == "off"
        or org.status != "approved"
        or org.is_demo
        or org.id != chat.org_id
        or user.is_bot
    ):
        return None
    policy = settings.advanced or {}
    kinds = {str(item.get("kind")) for item in message.attachments}
    if _is_privileged(chat, settings, user.id, user.username, user.is_admin):
        return None
    if "document" in kinds and "animation" not in kinds:
        return "hash"
    if org.llm_enabled is False or not org.byok_key_enc:
        return None
    if message.sticker_pack and policy.get("stickers_enabled"):
        cached = await cache.get(pack_key(message.sticker_pack))
        if cached is not None:
            return "blocked" if cached == "blocked" else None
        kind = "stickers"
    elif kinds & {"voice", "video_note"}:
        kind = "stt"
    elif kinds & {"photo", "animation"}:
        kind = "vision"
    else:
        return None
    if (
        not policy.get(f"{kind}_enabled")
        or not (org.byok_stt_model if kind == "stt" else org.byok_vision_model)
        or deletion_rule(message, policy)
    ):
        return None
    activity = await session.scalar(
        select(UserActivity).filter_by(chat_id=chat.id, platform_user_id=user.id)
    )
    sanctioned = await session.scalar(
        select(Strike.id).filter_by(chat_id=chat.id, platform_user_id=user.id, active=True).limit(1)
    )
    score = trust_score(activity, sanctioned=sanctioned is not None)
    return kind if score < policy.get("trust_threshold", 50) else None


async def inspect_media(
    session: AsyncSession, chat: Chat, org: Organization, event: AdapterEvent, cache: Cache
) -> dict[str, str] | None:
    user, message, payload = event.user, event.message, event.media
    if not message or not user or (not payload and not message.sticker_pack):
        return None
    scoped = cache.scope(org_id=org.id, chat_id=chat.id)
    kind = await media_plan(session, chat, org, user, message, scoped)
    if kind == "blocked":
        return {"filter": "sticker_pack", "cache": "hit"}
    if not payload or payload.kind != kind:
        return None
    budget = cache.scope(org_id=org.id)
    if (
        await budget.incr(f"media:user:{user.id}", 60) > 5
        or await budget.incr("media:org", 60) > 60
    ):
        return None
    if kind == "hash":
        if re.fullmatch("[0-9a-f]{64}", payload.data):
            provider = await antivirus.scan_hash(session, org, payload.data)
            if provider:
                return {"filter": "malware", "provider": provider, "sha256": payload.data}
        return None
    try:
        data = base64.b64decode(payload.data, validate=True)
    except ValueError:
        return None
    if not data or len(data) > (2097152 if kind == "stt" else 524288):
        return None
    if kind == "stt":
        video = any(a.get("kind") == "video_note" for a in message.attachments)
        text = await media_ai.transcribe(session, org, data, video=video)
    else:
        result = await media_ai.inspect_image(session, org, data, stickers=kind == "stickers")
        if result is None:
            return None
        flagged, text = result
        if kind == "stickers" and message.sticker_pack and chat.settings:
            days = (chat.settings.advanced or {}).get("sticker_ttl_days", 7)
            await scoped.set(
                pack_key(message.sticker_pack), "blocked" if flagged else "safe", days * 86400
            )
            return {"filter": "sticker_pack", "cache": "miss"} if flagged else None
        if flagged:
            return {"filter": "vision"}
    if text:
        message.text = (message.text[:4095] + "\n" + text[:4096]).strip()
    return None
