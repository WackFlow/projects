"""Структурированные JSON-логи и X-Request-ID для ботов."""

from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import re
import time
import uuid
from collections.abc import Iterator
from typing import Any

from aiogram import Dispatcher
from aiogram.dispatcher.middlewares.base import BaseMiddleware

request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "bot_request_id", default=None
)
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


def new_request_id() -> str:
    return uuid.uuid4().hex


def sanitize_request_id(value: str | None) -> str:
    candidate = (value or "").strip()
    if candidate and _REQUEST_ID_RE.match(candidate):
        return candidate
    return new_request_id()


def set_request_id(value: str | None) -> contextvars.Token[str | None]:
    return request_id_var.set(value)


def reset_request_id(token: contextvars.Token[str | None]) -> None:
    request_id_var.reset(token)


def current_request_id() -> str | None:
    return request_id_var.get()


@contextlib.contextmanager
def request_context(request_id: str | None = None) -> Iterator[str]:
    rid = sanitize_request_id(request_id) if request_id else new_request_id()
    token = set_request_id(rid)
    try:
        yield rid
    finally:
        reset_request_id(token)


class JsonFormatter(logging.Formatter):
    extra_fields = (
        "event",
        "platform",
        "update_type",
        "update_id",
        "status_code",
        "duration_ms",
        "chat_id",
    )

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(record.created)),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": current_request_id() or getattr(record, "request_id", None),
        }
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        for key in self.extra_fields:
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        return json.dumps(payload, ensure_ascii=False, default=str)


class _BotJsonHandler(logging.StreamHandler):
    _easycontur_bot_json = True


def configure_json_logging(*, level: int = logging.INFO) -> None:
    root = logging.getLogger()
    handler = next(
        (item for item in root.handlers if getattr(item, "_easycontur_bot_json", False)),
        None,
    )
    if handler is None:
        for existing in list(root.handlers):
            root.removeHandler(existing)
        handler = _BotJsonHandler()
        handler.setFormatter(JsonFormatter())
        root.addHandler(handler)
    root.setLevel(level)


class BotRequestMiddleware(BaseMiddleware):
    """Выдаёт request_id на Telegram update, логирует и пробрасывает его в движок."""

    async def __call__(
        self,
        handler: Any,
        event: Any,
        data: dict[str, Any],
    ) -> Any:
        started = time.perf_counter()
        rid = new_request_id()
        token = set_request_id(rid)
        update_id = getattr(event, "update_id", None)
        logger = logging.getLogger("bots.update")
        logger.info(
            "telegram_update",
            extra={
                "event": "telegram_update",
                "platform": "telegram",
                "update_type": type(event).__name__,
                "update_id": update_id,
            },
        )
        try:
            return await handler(event, data)
        finally:
            logger.info(
                "telegram_update_done",
                extra={
                    "event": "telegram_update_done",
                    "platform": "telegram",
                    "update_type": type(event).__name__,
                    "update_id": update_id,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                },
            )
            reset_request_id(token)


def install_request_middleware(dispatcher: Dispatcher) -> None:
    dispatcher.update.outer_middleware.register(BotRequestMiddleware())
