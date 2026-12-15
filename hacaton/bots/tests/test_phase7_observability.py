"""Phase 7.1 (боты): структурированные JSON-логи и propagation X-Request-ID."""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx
import pytest

from bots.common.engine_client import EngineClient
from bots.common.logging_config import (
    BotRequestMiddleware,
    JsonFormatter,
    configure_json_logging,
    current_request_id,
    request_context,
)


@pytest.mark.asyncio
async def test_engine_client_propagates_request_id_header() -> None:
    captured: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append({key.lower(): value for key, value in request.headers.items()})
        return httpx.Response(200, json={"ok": True}, request=request)

    client = EngineClient(
        "http://engine.test", "internal-secret", transport=httpx.MockTransport(handler)
    )
    try:
        with request_context("trace-bot-123"):
            await client.send_event({"type": "message"})
        assert captured[-1]["x-request-id"] == "trace-bot-123"
        assert captured[-1]["x-internal-token"] == "internal-secret"
        await client.send_event({"type": "message"})
        assert captured[-1]["x-request-id"]
        assert captured[-1]["x-request-id"] != "trace-bot-123"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_telegram_middleware_sets_logs_and_resets_request_id() -> None:
    observed: list[tuple[str | None, str]] = []

    async def handler(event: Any, data: dict[str, Any]) -> str:
        _ = (event, data)
        rid = current_request_id()
        observed.append((rid, str(type(event).__name__)))
        return str(rid)

    class _Update:
        update_id = 777

    middleware = BotRequestMiddleware()
    assert current_request_id() is None
    with request_context("outer-request"):
        first = await middleware(handler, _Update(), {})
        assert current_request_id() == "outer-request"
    assert first
    assert first != "outer-request"
    assert observed == [(first, "_Update")]
    assert current_request_id() is None


def test_bot_json_formatter_and_configure() -> None:
    configure_json_logging()
    configure_json_logging()  # idempotent
    root = logging.getLogger()
    handlers = [h for h in root.handlers if getattr(h, "_easycontur_bot_json", False)]
    assert len(handlers) == 1
    record = logging.LogRecord("bots.test", logging.INFO, __file__, 1, "bot_started", (), None)
    record.event = "bot_started"
    record.platform = "vk"
    record.update_id = "evt-1"
    token_id = "trace-json-bot"
    with request_context(token_id):
        payload = json.loads(JsonFormatter().format(record))
    assert payload["request_id"] == token_id
    assert payload["event"] == "bot_started"
    assert payload["platform"] == "vk"
    assert payload["update_id"] == "evt-1"
    assert payload["level"] == "INFO"
    assert payload["logger"] == "bots.test"
