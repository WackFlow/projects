"""Token-configured profiled Max (max.ru) integration service."""

from __future__ import annotations

import base64
import hashlib
import hmac
import math
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import get_settings


@dataclass(slots=True)
class MaxProfile:
    name: str
    require_token: bool = True
    supports_reply: bool = True
    supports_delete: bool = False
    supports_ban: bool = False
    timeout_seconds: float = 5.0


PROFILES: dict[str, MaxProfile] = {
    "moderator": MaxProfile(name="moderator", supports_delete=True),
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
            (api_base_url if api_base_url is not None else settings.max_api_base_url)
            .strip()
            .rstrip("/")
        )
        self.webhook_secret = (
            webhook_secret if webhook_secret is not None else settings.max_webhook_secret
        )
        profile_name = (profile if profile is not None else settings.max_profile).strip().lower()
        self.profile = PROFILES.get(profile_name, PROFILES["readonly"])
        self.enabled = settings.max_enabled if enabled is None else enabled
        self._transport = transport

    @property
    def configured(self) -> bool:
        return bool(self.enabled and self.token)

    @property
    def webhook_secret_configured(self) -> bool:
        return bool(self.webhook_secret.strip())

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
            "webhook_secret_configured": self.webhook_secret_configured,
            "features": {
                "reply": bool(self.configured and self.profile.supports_reply),
                "delete_message": bool(self.configured and self.profile.supports_delete),
                "ban": bool(self.configured and self.profile.supports_ban),
                "webhook_intake": self.configured and self.webhook_secret_configured,
            },
        }

    def verify_webhook_secret(
        self,
        provided: str | None,
        *,
        raw_body: bytes | None = None,
        signature: str | None = None,
    ) -> bool:
        # Empty secret must never open the webhook: fail closed.
        if not self.webhook_secret_configured:
            return False
        if provided and hmac.compare_digest(provided.encode(), self.webhook_secret.encode()):
            return True
        if signature and raw_body is not None:
            candidate = str(signature).strip()
            if candidate.lower().startswith("sha256="):
                candidate = candidate[7:]
            digest = hmac.new(
                self.webhook_secret.encode("utf-8"), raw_body, hashlib.sha256
            ).digest()
            return hmac.compare_digest(
                candidate.lower().encode(), digest.hex().encode()
            ) or hmac.compare_digest(candidate.encode(), base64.b64encode(digest))
        return False

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = f"{self.api_base_url}{path}"
        try:
            async with httpx.AsyncClient(
                timeout=self.profile.timeout_seconds,
                transport=self._transport,
                follow_redirects=False,
            ) as client:
                response = await client.request(
                    method, url, params=params, json=json, headers={"Authorization": self.token}
                )
        except httpx.TimeoutException:
            return {"ok": False, "detail": "Max API: таймаут", "error_type": "timeout"}
        except (httpx.HTTPError, httpx.InvalidURL, UnicodeError):
            return {"ok": False, "detail": "Max API недоступен", "error_type": "unavailable"}
        if response.status_code >= 300:
            retry_after = response.headers.get("Retry-After")
            result: dict[str, Any] = {
                "ok": False,
                "detail": f"Max API: HTTP {response.status_code}",
                "error_type": "http_error",
                "error_code": response.status_code,
            }
            if retry_after:
                try:
                    seconds = float(retry_after)
                    if math.isfinite(seconds) and seconds >= 0:
                        result["retry_after_seconds"] = seconds
                except ValueError:
                    pass
            return result
        if response.content:
            try:
                data = response.json()
            except ValueError:
                return {"ok": False, "error_type": "invalid_response"}
            if (
                not isinstance(data, dict)
                or data.get("success") in (False, "false")
                or data.get("ok") is False
            ):
                return {"ok": False, "error_type": "api_error"}
        return {"ok": True}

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
        if chat_id is None or str(chat_id).strip() == "":
            return {"ok": False, "detail": "не указан chat_id", "error_type": "invalid_target"}
        body = str(text or "").strip()
        if not body:
            return {"ok": False, "detail": "пустой текст", "error_type": "invalid_payload"}
        return await self._request(
            "POST",
            "/messages",
            params={"chat_id": str(chat_id)},
            json={"text": body[:4000]},
        )

    async def delete_message(
        self, chat_id: Any, message_id: Any, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if not self.configured:
            return {
                "ok": False,
                "detail": "Max не настроен: задайте MAX_BOT_TOKEN",
                "error_type": "not_configured",
            }
        if not self.profile.supports_delete:
            return {
                "ok": False,
                "detail": f"Профиль Max {self.profile.name} не поддерживает удаление",
                "error_type": "unsupported",
            }
        if message_id is None or str(message_id).strip() == "":
            return {"ok": False, "detail": "не указан message_id", "error_type": "invalid_target"}
        return await self._request(
            "DELETE",
            "/messages",
            params={"message_id": str(message_id)},
        )

    async def execute_action(self, action: Any, chat_id: str) -> dict[str, Any]:
        data = action if isinstance(action, dict) else action.model_dump()
        action_type = str(data.get("type") or "")
        raw_params = data.get("params")
        params = raw_params if isinstance(raw_params, dict) else {}
        text = str(data.get("text") or "")
        if action_type == "reply":
            return await self.send_message(chat_id, text)
        if action_type == "notify":
            target = params.get("log_chat_id") or chat_id
            return await self.send_message(target, text)
        if action_type == "warn":
            return await self.send_message(chat_id, text)
        if action_type == "delete_message":
            message_id = data.get("message_id") or params.get("message_id")
            return await self.delete_message(chat_id, message_id)
        return {
            "ok": False,
            "detail": f"Max не поддерживает действие {action_type or 'unknown'}",
            "error_type": "unsupported",
        }


def get_max_service() -> MaxService:
    return MaxService()


def _max_chat_external_id(update: dict[str, Any]) -> str | None:
    message = _max_message(update)
    if isinstance(message, dict):
        recipient = message.get("recipient")
        if isinstance(recipient, dict):
            for key in ("chat_id", "dialog_id", "user_id"):
                if recipient.get(key) is not None:
                    return str(recipient[key])
        for key in ("chat_id", "dialog_id"):
            if message.get(key) is not None:
                return str(message[key])
    for key in ("chat_id", "dialog_id", "user_id"):
        if update.get(key) is not None:
            return str(update[key])
    return None


def _max_attachments(message: dict[str, Any]) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    attachments = message.get("attachments") or []
    if not isinstance(attachments, list):
        raise ValueError("attachments")
    for item in attachments:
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


def _max_message(update: dict[str, Any]) -> dict[str, Any] | None:
    message = update.get("message")
    if isinstance(message, dict):
        return message
    raw_object = update.get("object")
    if isinstance(raw_object, dict) and isinstance(raw_object.get("message"), dict):
        return raw_object["message"]
    return None


def max_update_to_event(update: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(update, dict):
        return None
    update_type = str(update.get("update_type") or update.get("type") or "message_created")
    message = _max_message(update)
    if update_type == "message_callback":
        raw_callback = update.get("callback")
        callback = raw_callback if isinstance(raw_callback, dict) else {}
        chat_ext = _max_chat_external_id(update)
        if chat_ext is None:
            return None
        callback_sender: Any = callback.get("user") or update.get("user")
        if not isinstance(callback_sender, dict):
            callback_sender = message.get("sender") if isinstance(message, dict) else {}
        sender_dict: dict[str, Any] = callback_sender if isinstance(callback_sender, dict) else {}
        user_id = sender_dict.get("user_id") or sender_dict.get("id") or update.get("user_id")
        return {
            "type": "callback",
            "platform": "max",
            "bot_id": "max",
            "update_id": str(
                update.get("update_id")
                or callback.get("callback_id")
                or update.get("callback_id")
                or ""
            ),
            "chat": {"platform": "max", "external_id": chat_ext, "title": None},
            "user": {
                "id": str(user_id or "unknown"),
                "username": sender_dict.get("username"),
                "name": sender_dict.get("name") or sender_dict.get("first_name"),
            },
            "callback": {
                "id": str(
                    update.get("callback_id")
                    or (callback or {}).get("callback_id")
                    or update.get("id")
                    or "cb"
                ),
                "data": str(
                    (callback or {}).get("payload")
                    or update.get("payload")
                    or (callback or {}).get("data")
                    or ""
                ),
            },
        }
    if update_type in {"message_created", "message", ""}:
        event_type = "message"
    elif update_type in {"message_edited", "message_edit", "edit"}:
        event_type = "edit"
    elif update_type == "bot_started":
        event_type = "join"
        if message is None:
            message = {"sender": update.get("user")}
    else:
        return None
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
    text = str(body.get("text") or message.get("text") or "")
    caption = str(message.get("caption") or body.get("caption") or "")
    raw_urls = message.get("urls") or body.get("urls") or []
    if not isinstance(raw_urls, list):
        raise ValueError("urls")
    urls = [str(link) for link in raw_urls if isinstance(link, str) and link.strip()]
    attachments = _max_attachments(
        {"attachments": body.get("attachments") or message.get("attachments"), "caption": caption}
    )
    raw_sender_chat = sender.get("chat")
    sender_chat: dict[str, Any] = raw_sender_chat if isinstance(raw_sender_chat, dict) else {}
    recipient = message.get("recipient")
    recipient_dict: dict[str, Any] = recipient if isinstance(recipient, dict) else {}
    chat_title = recipient_dict.get("title") or recipient_dict.get("name")
    mid = body.get("mid") or message.get("mid") or message.get("id") or update.get("message_id")
    if mid is not None and type(mid) not in (str, int):
        raise ValueError("mid")
    detected_link = bool(urls) or any(
        token in (text + " " + caption).lower() for token in ("http://", "https://", "www.")
    )
    update_id = update.get("update_id")
    if update_id is None and mid:
        update_id = mid
        if event_type == "edit":
            stamp = update.get("timestamp") or message.get("timestamp")
            update_id = f"edit:{mid}:{stamp}" if stamp else None
    event: dict[str, Any] = {
        "type": event_type,
        "platform": "max",
        "bot_id": "max",
        "update_id": str(update_id) if update_id is not None else None,
        "chat": {
            "platform": "max",
            "external_id": chat_ext,
            "title": str(chat_title) if chat_title else None,
        },
        "user": {
            "id": str(user_id),
            "username": sender.get("username"),
            "name": sender.get("name") or sender.get("first_name"),
            "is_admin": False,
            "is_bot": bool(sender.get("is_bot", False)),
        },
        "message": {
            "id": str(mid) if mid not in {None, ""} else None,
            "text": text,
            "caption": caption,
            "urls": urls,
            "has_link": detected_link,
            "attachments": attachments,
            "sender_chat": str(sender_chat.get("title")) if sender_chat else None,
            "forward_origin": "max:forward" if message.get("forwarded") else None,
            "is_forwarded": bool(message.get("forwarded")),
        },
    }
    if event_type == "join":
        event["invite_link"] = None
    return event
