"""Структурированные JSON-логи, X-Request-ID и контекст HTTP-запросов."""

from __future__ import annotations

import contextvars
import json
import logging
import re
import time
import uuid
from typing import Any

request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "request_id", default=None
)

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_CHECK_LATENCY_PATHS = frozenset({"/api/v1/check", "/api/v1/ingest", "/api/panel/playground/check"})
_http_logger = logging.getLogger("app.http")
_json_handler_marker = "_easycontur_json_handler"
_json_logging_configured = False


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


class JsonFormatter(logging.Formatter):
    """Единый JSON-формат логов движка без тел запросов и секретов."""

    extra_fields = (
        "event",
        "method",
        "path",
        "status_code",
        "duration_ms",
        "platform",
        "update_type",
        "group_id",
        "chat_id",
        "action_id",
        "attempt",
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


def _attach_json_handler(target: logging.Logger, level: int, *, replace: bool) -> None:
    if any(getattr(handler, _json_handler_marker, False) for handler in target.handlers):
        target.setLevel(level)
        return
    if replace:
        for handler in list(target.handlers):
            target.removeHandler(handler)
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    setattr(handler, _json_handler_marker, True)
    target.addHandler(handler)
    target.setLevel(level)


def configure_json_logging(*, level: int = logging.INFO) -> None:
    global _json_logging_configured
    root = logging.getLogger()
    if not _json_logging_configured:
        _attach_json_handler(root, level, replace=False)
        _json_logging_configured = True
    else:
        root.setLevel(level)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.propagate = False
        _attach_json_handler(uvicorn_logger, level, replace=True)


def _header(scope: dict[str, Any], name: bytes) -> str | None:
    for key, value in scope.get("headers") or []:
        if key.lower() == name:
            try:
                return value.decode("latin-1")
            except UnicodeDecodeError:
                return None
    return None


class RequestContextMiddleware:
    """Чистый ASGI middleware: X-Request-ID, JSON access log и latency метрики."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        from app.services.metrics_service import record_check_latency

        request_id = sanitize_request_id(_header(scope, b"x-request-id"))
        method = str(scope.get("method") or "GET")
        path = str(scope.get("path") or "")
        token = set_request_id(request_id)
        started = time.perf_counter()
        status_code = 500
        request_header = request_id.encode("latin-1", errors="replace")

        async def send_with_request_id(message: dict[str, Any]) -> None:
            nonlocal status_code
            if message.get("type") == "http.response.start":
                status_code = int(message.get("status") or 500)
                headers = [
                    (key, value)
                    for key, value in (message.get("headers") or [])
                    if key.lower() != b"x-request-id"
                ]
                headers.append((b"x-request-id", request_header))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        finally:
            duration = time.perf_counter() - started
            if path in _CHECK_LATENCY_PATHS:
                record_check_latency(path, duration)
            _http_logger.info(
                "http_request",
                extra={
                    "event": "http_request",
                    "method": method,
                    "path": path,
                    "status_code": status_code,
                    "duration_ms": round(duration * 1000, 3),
                },
            )
            reset_request_id(token)
