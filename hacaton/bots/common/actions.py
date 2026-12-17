"""Исполнение списка Action от движка через адаптер площадки."""

from __future__ import annotations

import inspect
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class ActionResult:
    action_type: str
    ok: bool
    detail: str = ""
    error_type: str = ""
    error_code: int | None = None
    retry_after_seconds: float | None = None


METHODS: dict[str, str] = {
    "delete_message": "delete_message",
    "delete_user_messages": "delete_user_messages",
    "delete_range": "delete_range",
    "warn": "warn",
    "mute": "mute",
    "unmute": "unmute",
    "ban": "ban",
    "unban": "unban",
    "kick": "kick",
    "reply": "reply",
    "notify": "notify",
    "restrict_chat": "restrict_chat",
    "unrestrict_chat": "unrestrict_chat",
    "pin": "pin",
    "unpin": "unpin",
    "answer_callback": "answer_callback",
    "reload_admins": "reload_admins",
    "approve_join_request": "approve_join_request",
    "decline_join_request": "decline_join_request",
    "bot_diag": "bot_diag",
    "kick_new": "kick_new",
    "kick_active": "kick_active",
    "kick_deleted": "kick_deleted",
}


async def execute_actions(
    actions: list[dict[str, Any]],
    adapter: Any,
    *,
    chat_id: str | int | None = None,
    callback_id: str | None = None,
    idempotency_key: str | None = None,
) -> list[ActionResult]:
    results: list[ActionResult] = []
    for raw in actions or []:
        action = raw if isinstance(raw, dict) else raw.model_dump()
        action_type = str(action.get("type", ""))
        method_name = METHODS.get(action_type)
        params = dict(action.get("params") or {})
        if callback_id and action_type == "answer_callback":
            params["callback_id"] = callback_id
        if idempotency_key and "idempotency_key" not in params:
            params["idempotency_key"] = idempotency_key
        if not method_name:
            results.append(ActionResult(action_type, False, "неизвестное действие"))
            continue
        method: Callable[..., Awaitable[object]] | None = getattr(adapter, method_name, None)
        if method is None or not callable(method):
            results.append(ActionResult(action_type, False, "площадка не поддерживает действие"))
            continue
        target_chat = params.get("chat_id", chat_id)
        kwargs: dict[str, Any] = {"chat_id": target_chat, "params": params}
        if action_type == "delete_message":
            kwargs["message_id"] = action.get("message_id")
        elif action_type in {"delete_user_messages"}:
            kwargs["user_id"] = action.get("user_id")
        elif action_type == "warn":
            kwargs["user_id"] = action.get("user_id")
            kwargs["text"] = action.get("text") or ""
        elif action_type == "mute":
            kwargs["user_id"] = action.get("user_id")
            minutes = action.get("duration_minutes")
            if type(minutes) is not int or not 1 <= minutes <= 365 * 1440:
                results.append(ActionResult(action_type, False, "Неверная длительность мута"))
                continue
            kwargs["duration_minutes"] = minutes
        elif action_type in {"unmute", "unban"}:
            kwargs["user_id"] = action.get("user_id")
        elif action_type == "ban":
            kwargs["user_id"] = action.get("user_id")
            kwargs["delete_last_minutes"] = action.get("delete_last_minutes")
            kwargs["text"] = action.get("text") or ""
        elif action_type == "kick":
            kwargs["user_id"] = action.get("user_id")
            kwargs["text"] = action.get("text") or ""
        elif action_type == "reply":
            kwargs["text"] = action.get("text") or ""
            kwargs["reply_to_message_id"] = params.get("reply_to_message_id")
        elif action_type == "notify":
            kwargs["text"] = action.get("text") or ""
            kwargs["chat_id"] = params.get("log_chat_id") or target_chat
        elif action_type in {"restrict_chat", "unrestrict_chat"}:
            kwargs.pop("text", None)
        elif action_type in {"pin", "unpin"}:
            kwargs["message_id"] = action.get("message_id") or params.get("reply_message_id")
            if action_type == "pin":
                kwargs["text"] = action.get("text") or ""
        elif action_type == "answer_callback":
            kwargs["text"] = action.get("text") or ""
            kwargs["callback_id"] = params.get("callback_id") or callback_id
        elif action_type in {"approve_join_request", "decline_join_request"}:
            kwargs["user_id"] = action.get("user_id") or params.get("user_id")
        elif action_type in {"kick_new", "kick_active"}:
            kwargs["minutes"] = params.get("minutes")
            kwargs["days"] = params.get("days")
        try:
            signature = inspect.signature(method)
            if any(
                parameter.kind is inspect.Parameter.VAR_KEYWORD
                for parameter in signature.parameters.values()
            ):
                accepted = kwargs
            else:
                accepted = {k: v for k, v in kwargs.items() if k in signature.parameters}
            outcome = await method(**accepted)
            if isinstance(outcome, ActionResult):
                results.append(outcome)
            elif outcome is False or (isinstance(outcome, dict) and outcome.get("ok") is False):
                retry_after: float | None = None
                if isinstance(outcome, dict):
                    detail = str(outcome.get("detail", "") or "не выполнено")
                    error_type = str(outcome.get("error_type", "") or "")
                    raw_code = outcome.get("error_code")
                    error_code: int | None
                    try:
                        error_code = int(raw_code) if raw_code is not None else None
                    except (TypeError, ValueError):
                        error_code = None
                    raw_retry = outcome.get("retry_after_seconds", outcome.get("retry_after"))
                    try:
                        retry_after = float(raw_retry) if raw_retry is not None else None
                    except (TypeError, ValueError):
                        retry_after = None
                else:
                    detail = "не выполнено"
                    error_type = ""
                    error_code = None
                results.append(
                    ActionResult(
                        action_type,
                        False,
                        detail,
                        error_type=error_type,
                        error_code=error_code,
                        retry_after_seconds=retry_after,
                    )
                )
            elif isinstance(outcome, dict) and outcome.get("ok") is True:
                results.append(
                    ActionResult(
                        action_type,
                        True,
                        str(outcome.get("detail", "") or ""),
                    )
                )
            else:
                results.append(ActionResult(action_type, True))
        except Exception as exc:
            logger.warning("Ошибка исполнения действия %s: %s", action_type, exc)
            raw_retry = getattr(exc, "retry_after", None)
            try:
                retry_after = float(raw_retry) if raw_retry is not None else None
            except (TypeError, ValueError):
                retry_after = None
            results.append(
                ActionResult(
                    action_type,
                    False,
                    str(exc),
                    retry_after_seconds=retry_after,
                )
            )
    return results
