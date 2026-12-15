"""Тесты Phase 1.2 (боты): idempotency_key/Retry-After в контракте action outbox."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from aiogram.exceptions import TelegramRetryAfter
from aiogram.methods import DeleteMessage

from bots.common.actions import execute_actions
from bots.common.engine_client import EngineClient, process_action_queue
from bots.common.telegram import TelegramExecutor


@pytest.mark.asyncio
async def test_engine_client_queue_result_passes_idempotency_and_retry_after() -> None:
    requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        requests.append({"method": request.method, "path": request.url.path, "body": body})
        return httpx.Response(200, json={"ok": True}, request=request)

    client = EngineClient(
        "http://engine.test",
        "internal-secret",
        transport=httpx.MockTransport(handler),
    )
    try:
        await client.complete_action_queue_item(
            42,
            ok=False,
            detail="Too Many Requests",
            error_type="TelegramRetryAfter",
            error_code=429,
            idempotency_key="act-key-42",
            retry_after_seconds=6.5,
            http_status=429,
            claim_generation=4,
        )
    finally:
        await client.close()
    assert requests[0]["path"] == "/internal/action-queue/42/result"
    assert requests[0]["body"] == {
        "ok": False,
        "detail": "Too Many Requests",
        "error_type": "TelegramRetryAfter",
        "error_code": 429,
        "idempotency_key": "act-key-42",
        "retry_after_seconds": 6.5,
        "http_status": 429,
        "claim_generation": 4,
    }


@pytest.mark.asyncio
async def test_process_action_queue_forwards_key_and_retry_after(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, Any]] = []

    class QueueClient:
        async def get_action_queue(
            self, limit: int = 20, *, platform: str = "telegram"
        ) -> list[dict[str, Any]]:
            assert platform == "telegram"
            assert limit == 5
            return [
                {
                    "id": 7,
                    "chat_id": "-1007",
                    "idempotency_key": "act-outbound-7",
                    "attempts": 1,
                    "claim_generation": 3,
                    "action": {
                        "type": "delete_message",
                        "message_id": "55",
                        "params": {},
                    },
                }
            ]

        async def complete_action_queue_item(
            self,
            execution_id: int,
            *,
            ok: bool,
            detail: str = "",
            error_type: str = "",
            error_code: int | None = None,
            idempotency_key: str | None = None,
            retry_after_seconds: float | None = None,
            http_status: int | None = None,
            claim_generation: int | None = None,
        ) -> dict[str, Any]:
            calls.append(
                {
                    "id": execution_id,
                    "ok": ok,
                    "detail": detail,
                    "error_type": error_type,
                    "error_code": error_code,
                    "idempotency_key": idempotency_key,
                    "retry_after_seconds": retry_after_seconds,
                    "http_status": http_status,
                    "claim_generation": claim_generation,
                }
            )
            return {"ok": True}

    class RetryAfterExecutor:
        async def delete_message(
            self, chat_id: Any, message_id: Any, params: dict[str, Any]
        ) -> dict[str, Any]:
            assert params.get("idempotency_key") == "act-outbound-7"
            return {
                "ok": False,
                "detail": "Too Many Requests: retry after 8",
                "error_type": "TelegramRetryAfter",
                "error_code": 429,
                "retry_after_seconds": 8,
            }

    processed = await process_action_queue(
        QueueClient(),
        RetryAfterExecutor(),
        limit=5,  # type: ignore[arg-type]
    )
    assert processed == 1
    assert calls == [
        {
            "id": 7,
            "ok": False,
            "detail": "Too Many Requests: retry after 8",
            "error_type": "TelegramRetryAfter",
            "error_code": 429,
            "idempotency_key": "act-outbound-7",
            "retry_after_seconds": 8.0,
            "http_status": None,
            "claim_generation": 3,
        }
    ]


@pytest.mark.asyncio
async def test_execute_actions_extracts_retry_after_from_result() -> None:
    class Adapter:
        async def reply(
            self, chat_id: Any, text: str, reply_to_message_id: Any = None, params: Any = None
        ) -> dict[str, Any]:
            assert params.get("idempotency_key") == "act-key"
            return {
                "ok": False,
                "detail": "flood",
                "error_type": "TelegramRetryAfter",
                "error_code": 429,
                "retry_after": 3,
            }

    results = await execute_actions(
        [{"type": "reply", "text": "hi", "params": {}}],
        Adapter(),
        chat_id="1",
        idempotency_key="act-key",
    )
    assert len(results) == 1
    assert results[0].ok is False
    assert results[0].error_code == 429
    assert results[0].retry_after_seconds == 3.0


@pytest.mark.asyncio
async def test_telegram_executor_returns_retry_after_in_failure() -> None:
    class FloodBot:
        async def send_message(self, **kwargs: Any) -> Any:
            raise TelegramRetryAfter(
                method=DeleteMessage(chat_id=kwargs["chat_id"], message_id=1),
                message="Too Many Requests: retry after 2",
                retry_after=2,
            )

    executor = TelegramExecutor(FloodBot())
    outcome = await executor._call_outcome(
        lambda: FloodBot().send_message(chat_id=-1001), retries=1
    )
    assert outcome.ok is False
    assert outcome.error_code == 429
    assert outcome.retry_after == 2.0
    failure = executor._outcome_failure(outcome)
    assert failure["ok"] is False
    assert failure["error_type"] == "TelegramRetryAfter"
    assert failure["error_code"] == 429
    assert failure["retry_after_seconds"] == 2.0
