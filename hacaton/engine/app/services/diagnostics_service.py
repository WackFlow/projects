"""Онлайн-диагностика прав бота и privacy-диагностика для организации."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.entities import Chat, ChatSettings, Organization

REQUIRED_BOT_PERMISSIONS: dict[str, str] = {
    "can_delete_messages": "удаление сообщений",
    "can_restrict_members": "ограничение участников",
    "can_ban_users": "блокировка участников (через restrict/ban)",
    "can_pin_messages": "закрепление сообщений",
    "can_invite_users": "управление приглашениями",
}


def _privacy_diagnostics() -> dict[str, Any]:
    settings = get_settings()
    return {
        "raw_message_storage": False,
        "context_storage": "ephemeral_masked",
        "context_ttl_seconds": int(settings.context_cache_ttl_seconds),
        "volatile_context_cache": bool(settings.context_redis_url),
        "sensitive_encryption_enabled": bool(settings.encrypt_sensitive_data),
        "incident_retention_days": 30,
        "webhook_delivery_retention_days": 14,
        "audit_retention_days": int(settings.audit_retention_days),
        "pii_masking_before_external_calls": True,
        "llm_opt_in": True,
        "dsr_available": True,
    }


async def chat_diagnostics(session: AsyncSession, chat: Chat) -> dict[str, Any]:
    reported = dict(chat.bot_permissions or {})
    permissions = []
    missing = []
    for name, label in REQUIRED_BOT_PERMISSIONS.items():
        value = reported.get(name)
        status = "unknown" if value is None else bool(value)
        permissions.append({"permission": name, "title": label, "granted": status})
        if status is not True:
            missing.append(name)
    return {
        "chat_id": chat.id,
        "platform": chat.platform,
        "external_id": chat.external_id,
        "chat_status": chat.status,
        "reported_at": reported.get("reported_at"),
        "permissions": permissions,
        "missing_permissions": missing,
        "healthy": not missing,
        "privacy": _privacy_diagnostics(),
    }


async def org_diagnostics(session: AsyncSession, org: Organization) -> dict[str, Any]:
    chats = list(
        (await session.execute(select(Chat).where(Chat.org_id == org.id).order_by(Chat.id)))
        .scalars()
        .all()
    )
    items = []
    for chat in chats:
        item = await chat_diagnostics(session, chat)
        items.append(item)
    settings_count = len(
        (
            await session.execute(
                select(ChatSettings.chat_id)
                .join(Chat, Chat.id == ChatSettings.chat_id)
                .where(Chat.org_id == org.id)
            )
        )
        .scalars()
        .all()
    )
    return {
        "org_id": org.id,
        "chats": items,
        "settings_configured": settings_count,
        "privacy": _privacy_diagnostics(),
        "summary": {
            "chats_total": len(items),
            "healthy": sum(1 for item in items if item["healthy"]),
            "with_missing_permissions": sum(1 for item in items if item["missing_permissions"]),
        },
    }
