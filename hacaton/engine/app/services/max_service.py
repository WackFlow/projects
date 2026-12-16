"""Token-configured profiled Max (max.ru) integration service."""

from __future__ import annotations

import hmac
import logging
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class MaxProfile:
    name: str
    require_token: bool = True
    supports_reply: bool = True
    supports_delete: bool = False
    supports_ban: bool = False
    timeout_seconds: float = 5.0


PROFILES: dict[str, MaxProfile] = {
    "moderator": MaxProfile(name="moderator"),
    "notify": MaxProfile(name="notify", supports_reply=True, supports_delete=False),
    "readonly": MaxProfile(
        name="readonly", supports_reply=False, supports_delete=False, supports_ban=False
    ),
}


class MaxService:
    def __init__(
        self,
        *,
        token: str | None = None,
        api_base_url: str | None = None,
        webhook_secret: str | None = None,
        profile: str | None = None,
        enabled: bool | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        settings = get_settings()
        self.token = (token if token is not None else settings.max_bot_token).strip()
        self.api_base_url = (
            api_base_url if api_base_url is not None else settings.max_api_base_url
        ).rstrip("/")
        self.webhook_secret = (
            webhook_secret if webhook_secret is not None else settings.max_webhook_secret
        )
        profile_name = (profile if profile is not None else settings.max_profile).strip().lower()
        self.profile = PROFILES.get(profile_name, PROFILES["moderator"])
        self.enabled = settings.max_enabled if enabled is None else enabled
        self._transport = transport

    @property
    def configured(self) -> bool:
        return bool(self.enabled and self.token)

    def for_organization(self, token: str) -> MaxService:
        return MaxService(
            token=token,
            api_base_url=self.api_base_url,
            webhook_secret=self.webhook_secret,
            profile=self.profile.name,
            enabled=self.enabled,
            transport=self._transport,
        )

    def describe(self) -> dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "configured": self.configured,
            "profile": self.profile.name,
            "api_base_url": self.api_base_url,
            "features": {
                "reply": bool(self.configured and self.profile.supports_reply),
                "delete_message": bool(self.configured and self.profile.supports_delete),
                "ban": bool(self.configured and self.profile.supports_ban),
                "webhook_intake": True,
            },
        }

    def verify_webhook_secret(self, provided: str | None) -> bool:
        if not self.webhook_secret:
            return bool(self.configured)
        if not provided:
            return False
        return hmac.compare_digest(provided, self.webhook_secret)

    async def send_message(self, chat_id: Any, text: str) -> dict[str, Any]:
        if not self.configured:
            return {
                "ok": False,
                "detail": "Max не настроен: задайте MAX_BOT_TOKEN",
                "error_type": "not_configured",
            }
        if not self.profile.supports_reply:
            return {
                "ok": False,
                "detail": f"Профиль Max {self.profile.name} не поддерживает ответы",
                "error_type": "unsupported",
            }
        url = f"{self.api_base_url}/messages"
        try:
            async with httpx.AsyncClient(
                timeout=self.profile.timeout_seconds,
                transport=self._transport,
                follow_redirects=False,
            ) as client:
                response = await client.post(
                    url,
                    params={"access_token": self.token, "chat_id": str(chat_id)},
                    json={"text": text[:4000]},
                )
                if response.status_code >= 300:
                    return {
                        "ok": False,
                        "detail": f"Max API: HTTP {response.status_code}",
                        "error_type": "http_error",
                        "error_code": response.status_code,
                    }
                return {"ok": True}
        except httpx.TimeoutException:
            return {"ok": False, "detail": "Max API: таймаут", "error_type": "timeout"}
        except httpx.HTTPError:
            return {"ok": False, "detail": "Max API недоступен", "error_type": "unavailable"}


def get_max_service() -> MaxService:
    return MaxService()


def _max_chat_external_id(update: dict[str, Any]) -> str | None:
    message = update.get("message")
    if isinstance(message, dict):
        recipient = message.get("recipient")
        if isinstance(recipient, dict):
            chat_id = recipient.get("chat_id") or recipient.get("user_id")
            if chat_id is not None:
                return str(chat_id)
        if message.get("chat_id") is not None:
            return str(message["chat_id"])
    for key in ("chat_id", "dialog_id", "user_id"):
        if update.get(key) is not None:
            return str(update[key])
    return None


def _max_attachments(message: dict[str, Any]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for item in message.get("attachments") or []:
        if not isinstance(item, dict):
            continue
        raw_payload = item.get("payload")
        payload: dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else item
        file_name = payload.get("filename") or payload.get("file_name") or ""
        mime_type = payload.get("mime_type") or payload.get("content_type") or ""
        if not file_name and item.get("type"):
            file_name = str(item.get("type"))
            if item.get("type") == "file":
                mime_type = mime_type or "application/octet-stream"
        result.append(
            {
                "file_name": file_name,
                "mime_type": mime_type,
                "file_size": payload.get("size") or payload.get("file_size"),
                "caption": message.get("caption") or "",
                "kind": str(item.get("type") or "attachment"),
            }
        )
    return result


def max_update_to_event(update: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(update, dict):
        return None
    update_type = str(update.get("update_type") or update.get("type") or "message_created")
    message = update.get("message")
    if update_type == "message_callback":
        callback = update.get("callback")
        chat_ext = _max_chat_external_id(update)
        if chat_ext is None:
            return None
        callback_sender: Any = update.get("user")
        user_id = (
            callback_sender.get("user_id") or callback_sender.get("id")
            if isinstance(callback_sender, dict)
            else None
        )
        return {
            "type": "callback",
            "platform": "max",
            "bot_id": "max",
            "update_id": str(update.get("update_id") or update.get("callback_id") or ""),
            "chat": {"platform": "max", "external_id": chat_ext, "title": None},
            "user": {
                "id": str(user_id or update.get("user_id") or "unknown"),
                "username": None,
                "name": None,
            },
            "callback": {
                "id": str(update.get("callback_id") or update.get("id") or "cb"),
                "data": str((callback or {}).get("payload") or ""),
                "message_id": None,
            },
        }
    if not isinstance(message, dict):
        return None
    raw_sender = message.get("sender")
    sender: dict[str, Any] = raw_sender if isinstance(raw_sender, dict) else {}
    user_id = sender.get("user_id") or sender.get("id") or update.get("user_id")
    if user_id is None:
        return None
    chat_ext = _max_chat_external_id(update)
    if chat_ext is None:
        return None
    raw_body = message.get("body")
    body: dict[str, Any] = raw_body if isinstance(raw_body, dict) else {}
    text = str(body.get("text") or "") if body else str(message.get("text") or "")
    attachments = _max_attachments(message)
    raw_sender_chat = sender.get("chat")
    sender_chat: dict[str, Any] = raw_sender_chat if isinstance(raw_sender_chat, dict) else {}
    event_type = "message" if update_type in {"message_created", "message"} else update_type
    return {
        "type": event_type,
        "platform": "max",
        "bot_id": "max",
        "update_id": str(update.get("update_id") or message.get("mid") or ""),
        "chat": {"platform": "max", "external_id": chat_ext, "title": None},
        "user": {
            "id": str(user_id),
            "username": sender.get("username"),
            "name": sender.get("name") or sender.get("first_name"),
            "is_admin": False,
        },
        "message": {
            "id": str(message.get("mid") or message.get("id") or ""),
            "text": text,
            "urls": [str(link) for link in message.get("urls") or [] if isinstance(link, str)],
            "caption": str(message.get("caption") or ""),
            "attachments": attachments,
            "sender_chat": str(sender_chat.get("title")) if sender_chat else None,
            "forward_origin": "max:forward" if message.get("forwarded") else None,
            "is_forwarded": bool(message.get("forwarded")),
        },
    }
