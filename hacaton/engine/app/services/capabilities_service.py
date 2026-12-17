"""Честная матрица возможностей платформ и badge-таблица для API/UI."""

from __future__ import annotations

from typing import Any

from app.services.max_service import get_max_service

CAPABILITY_LABELS: dict[str, str] = {
    "message_moderation": "Модерация сообщений",
    "reply": "Ответы в чат",
    "delete_message": "Удаление сообщений",
    "ban": "Бан/исключение",
    "mute": "Мут",
    "unban": "Разбан",
    "captcha": "Капча",
    "join_requests": "Заявки на вход",
    "topics": "Топики/форум",
    "channels": "Каналы",
    "attachment_metadata": "Метаданные вложений",
    "callback_buttons": "Inline-кнопки",
    "webhook_intake": "Входящий webhook",
}

PLATFORM_FEATURES: dict[str, dict[str, bool | str]] = {
    "telegram": {
        "message_moderation": True,
        "reply": True,
        "delete_message": True,
        "ban": True,
        "mute": True,
        "unban": True,
        "captcha": True,
        "join_requests": True,
        "topics": True,
        "channels": True,
        "attachment_metadata": True,
        "callback_buttons": True,
        "webhook_intake": "via_bot_polling",
    },
    "vk": {
        "message_moderation": True,
        "reply": True,
        "delete_message": True,
        "ban": "kick_only",
        "mute": False,
        "unban": False,
        "captcha": False,
        "join_requests": True,
        "topics": False,
        "channels": False,
        "attachment_metadata": "partial",
        "callback_buttons": "callback_api",
        "webhook_intake": True,
    },
    "max": {
        "message_moderation": "token_required",
        "reply": "token_required",
        "delete_message": False,
        "ban": False,
        "mute": False,
        "unban": False,
        "captcha": False,
        "join_requests": False,
        "topics": False,
        "channels": False,
        "attachment_metadata": "partial",
        "callback_buttons": False,
        "webhook_intake": True,
    },
}


def platform_capabilities() -> list[dict[str, Any]]:
    service = get_max_service()
    max_configured = service.configured
    rows: list[dict[str, Any]] = []
    for platform in ("telegram", "vk", "max"):
        features = dict(PLATFORM_FEATURES[platform])
        configured = True if platform in {"telegram", "vk"} else max_configured
        if platform == "max":
            features["message_moderation"] = max_configured
            features.update(service.describe()["features"])
        badges = {
            key: ("yes" if value is True else "no" if value is False else str(value))
            for key, value in features.items()
        }
        rows.append(
            {
                "platform": platform,
                "title": {"telegram": "Telegram", "vk": "VK", "max": "Max"}[platform],
                "configured": configured,
                "profile": service.profile.name if platform == "max" else "default",
                "features": features,
                "badges": badges,
            }
        )
    return rows


def capabilities_payload() -> dict[str, Any]:
    rows = platform_capabilities()
    return {
        "platforms": rows,
        "badge_table": [
            {
                "feature": feature,
                "title": title,
                "badges": {row["platform"]: row["badges"].get(feature, "no") for row in rows},
            }
            for feature, title in CAPABILITY_LABELS.items()
        ],
    }
