"""VK Callback API: преобразование событий, проверка secret/подписи."""

from __future__ import annotations

import hashlib
import hmac
from typing import Any, Literal

from app.core.events import ChatInfo, Event, MessageInfo, UserInfo


def extract_vk_urls(attachments: Any) -> list[str]:
    urls: list[str] = []
    if not isinstance(attachments, list):
        return urls
    for item in attachments[:20]:
        if not isinstance(item, dict):
            continue
        for key in ("link", "url"):
            candidate = item.get(key)
            if isinstance(candidate, dict):
                candidate = candidate.get("url") or candidate.get("href")
            if isinstance(candidate, str) and (url := candidate.strip()) and url not in urls:
                urls.append(url)
    return urls


def extract_vk_attachments(attachments: Any) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    if not isinstance(attachments, list):
        return result
    for item in attachments[:20]:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("type") or "attachment")
        payload = item.get(kind)
        data: dict[str, Any] = payload if isinstance(payload, dict) else item
        file_name = data.get("title") or data.get("filename") or data.get("name") or ""
        mime_type = data.get("mime_type") or ""
        size = data.get("size")
        if not file_name and kind in {"doc", "audio", "video"}:
            file_name = str(kind)
        if kind == "photo":
            file_name = file_name or "photo.jpg"
            mime_type = mime_type or "image/jpeg"
        result.append(
            {
                "file_name": str(file_name)[:200] if file_name else "",
                "mime_type": str(mime_type)[:120] if isinstance(mime_type, str) else "",
                "file_size": size if type(size) is int and size >= 0 else None,
                "caption": str(data.get("text") or data.get("caption") or "")[:500],
                "kind": kind[:40],
            }
        )
    return result


def _message_id(message: dict[str, Any]) -> str | None:
    # VK deletes by peer-scoped cmids or global message_ids, never interchangeably.
    for key, prefix in (("conversation_message_id", ""), ("id", "global:")):
        value = str(message.get(key))
        if len(value) <= 10 and value.isascii() and value.isdecimal() and 0 < int(value) < 2**31:
            return f"{prefix}{int(value)}"
    return None


def _message_event(
    message: dict[str, Any], event_type: Literal["message", "edit"] = "message"
) -> Event | None:
    peer_id = message.get("peer_id")
    from_id = message.get("from_id")
    if peer_id is None:
        return None
    text = str(message.get("text") or "")
    caption = str(message.get("caption") or "")
    urls = extract_vk_urls(message.get("attachments"))
    reply = message.get("reply_message")
    attachments = extract_vk_attachments(message.get("attachments"))
    content = " ".join([text, caption, *(item["caption"] for item in attachments)]).lower()
    user: UserInfo | None = None
    if from_id is not None:
        try:
            if int(from_id) > 0:
                user = UserInfo(id=str(from_id))
        except (TypeError, ValueError):
            user = None
    return Event(
        type=event_type,
        platform="vk",
        chat=ChatInfo(platform="vk", external_id=str(peer_id)),
        user=user,
        message=MessageInfo(
            id=_message_id(message),
            text=text,
            caption=caption,
            urls=urls,
            has_link=bool(urls) or any(t in content for t in ("http://", "https://", "www.")),
            reply_to_id=_message_id(reply) if isinstance(reply, dict) else None,
            attachments=attachments,
            is_forwarded=bool(message.get("fwd_messages") or message.get("is_forwarded")),
            forwarded_from=(
                f"vk:forward:{str(message.get('fwd_messages'))[:80]}"
                if message.get("fwd_messages")
                else None
            ),
        ),
    )


def _group_chat(group_id: Any) -> ChatInfo:
    return ChatInfo(platform="vk", external_id=str(group_id))


def _extract_request_user_id(obj: dict[str, Any]) -> Any:
    if obj.get("user_id") is not None:
        return obj.get("user_id")
    candidate = obj.get("candidate")
    if isinstance(candidate, dict):
        return candidate.get("user_id")
    return None


def _vk_delivery_ids(payload: dict[str, Any], group_id: Any) -> tuple[str | None, str | None]:
    """Стабильные bot_id/update_id из payload VK callback/long poll (строки)."""
    bot_id = str(group_id) if group_id is not None else None
    raw_update_id = payload.get("event_id")
    if raw_update_id is None:
        raw_update_id = payload.get("update_id")
    update_id = str(raw_update_id) if raw_update_id is not None else None
    return bot_id, update_id


def _with_delivery_ids(
    event: Event | None, *, bot_id: str | None, update_id: str | None
) -> Event | None:
    if event is None:
        return None
    updates: dict[str, Any] = {}
    if bot_id is not None:
        updates["bot_id"] = bot_id
    if update_id is not None:
        updates["update_id"] = update_id
    if not updates:
        return event
    fields = getattr(type(event), "model_fields", {})
    accepted = {key: value for key, value in updates.items() if key in fields}
    return event.model_copy(update=accepted) if accepted else event


def vk_payload_to_event(
    payload: dict[str, Any], *, default_group_id: str | None = None
) -> Event | None:
    event_type = str(payload.get("type") or "")
    raw_object = payload.get("object")
    obj: dict[str, Any] = raw_object if isinstance(raw_object, dict) else {}
    group_id = payload.get("group_id") or default_group_id
    bot_id, update_id = _vk_delivery_ids(payload, group_id)
    if event_type == "message_new":
        raw_message = obj.get("message")
        message: dict[str, Any] = raw_message if isinstance(raw_message, dict) else obj
        return _with_delivery_ids(
            _message_event(message, "message"), bot_id=bot_id, update_id=update_id
        )
    if event_type == "message_edit":
        raw_message = obj.get("message")
        message = raw_message if isinstance(raw_message, dict) else obj
        return _with_delivery_ids(
            _message_event(message, "edit"), bot_id=bot_id, update_id=update_id
        )
    if event_type in {"message_delete", "message_deny"}:
        raw_message = obj.get("message")
        message = raw_message if isinstance(raw_message, dict) else obj
        peer_id = message.get("peer_id") or obj.get("peer_id") or group_id
        message_id = message.get("conversation_message_id") or message.get("id")
        message_ids = obj.get("message_ids") or message.get("message_ids")
        if message_id is None and isinstance(message_ids, list) and message_ids:
            message_id = message_ids[0]
        if message_id is None or peer_id is None:
            return None
        from_id = message.get("from_id") or obj.get("from_id")
        user: UserInfo | None = None
        if from_id is not None:
            try:
                if int(from_id) > 0:
                    user = UserInfo(id=str(from_id))
            except (TypeError, ValueError):
                user = None
        return _with_delivery_ids(
            Event(
                type="delete",
                platform="vk",
                chat=_group_chat(peer_id),
                user=user,
                message=MessageInfo(id=str(message_id), text=""),
            ),
            bot_id=bot_id,
            update_id=update_id,
        )
    if event_type == "group_join":
        user_id = obj.get("user_id")
        if user_id is None or group_id is None:
            return None
        link = obj.get("link")
        return _with_delivery_ids(
            Event(
                type="join",
                platform="vk",
                chat=_group_chat(group_id),
                user=UserInfo(id=str(user_id)),
                invite_link=str(link) if isinstance(link, str) and link else None,
            ),
            bot_id=bot_id,
            update_id=update_id,
        )
    if event_type == "group_leave":
        user_id = obj.get("user_id")
        if user_id is None or group_id is None:
            return None
        return _with_delivery_ids(
            Event(
                type="leave",
                platform="vk",
                chat=_group_chat(group_id),
                user=UserInfo(id=str(user_id)),
            ),
            bot_id=bot_id,
            update_id=update_id,
        )
    if event_type in {
        "group_join_request",
        "group_candidate_join",
        "group_candidate_join_request",
        "group_join_request_new",
    }:
        user_id = _extract_request_user_id(obj)
        if user_id is None or group_id is None:
            return None
        return _with_delivery_ids(
            Event(
                type="chat_join_request",
                platform="vk",
                chat=_group_chat(group_id),
                user=UserInfo(id=str(user_id)),
            ),
            bot_id=bot_id,
            update_id=update_id,
        )
    return None


def verify_vk_secret(
    *,
    secret: str,
    body_secret: str | None,
    header_secret: str | None,
    signature: str | None,
    raw_body: bytes,
) -> bool:
    if not secret:
        return False
    for candidate in (body_secret, header_secret):
        if candidate and hmac.compare_digest(str(candidate), secret):
            return True
    if signature:
        sig = str(signature).strip()
        if sig.lower().startswith("sha256="):
            sig = sig[7:]
        expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        if hmac.compare_digest(sig.lower(), expected):
            return True
    return False
