from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from bots.common.config import get_bot_settings
from bots.common.engine_client import EngineClient, EngineError
from bots.max import main as bot


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAX_ENABLED", "true")
    monkeypatch.setenv("MAX_PROFILE", "moderator")
    monkeypatch.setenv("BOTS_DRY_RUN", "false")
    monkeypatch.setenv("MAX_API_BASE_URL", " https://max.invalid/api/ ")
    monkeypatch.setenv("MAX_API_BASE", "https://legacy.invalid/")


def test_base_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    assert get_bot_settings().max_api_base_url == "https://max.invalid/api"
    monkeypatch.setenv("MAX_API_BASE_URL", " ")
    assert bot.MaxAdapter("test").base_url == "https://legacy.invalid"
    monkeypatch.delenv("MAX_API_BASE")
    assert get_bot_settings().max_api_base_url == "https://platform-api2.max.ru"


@pytest.mark.asyncio
@pytest.mark.parametrize("setting,value", [("MAX_ENABLED", "false"), ("BOTS_DRY_RUN", "true")])
async def test_offline_start(monkeypatch: pytest.MonkeyPatch, setting: str, value: str) -> None:
    monkeypatch.setenv(setting, value)
    monkeypatch.setenv("MAX_BOT_TOKEN", "test")
    factory = Mock()
    monkeypatch.setattr(bot, "EngineClient", factory)
    await bot.main_async()
    factory.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "profile,sends,deletes",
    [
        ("moderator", True, True),
        (" Notify ", True, False),
        ("readonly", False, False),
        ("other", False, False),
    ],
)
async def test_profiles_and_journal(profile: str, sends: bool, deletes: bool) -> None:
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"success": True})

    adapter = bot.MaxAdapter("test", profile=profile, transport=httpx.MockTransport(handle))
    client = AsyncMock(spec=EngineClient)
    response = {
        "incident_id": "5",
        "verdict": "block",
        "actions": [
            None,
            {"type": "reply", "params": 1},
            {"type": "reply", "text": "a" * 4100, "params": {"reply_to_message_id": "m"}},
            {"type": "notify", "text": "log", "params": {"log_chat_id": 9}},
            {"type": "warn", "text": "warn"},
            {"type": "delete_message", "params": {"message_id": "target"}},
            {"type": "ban"},
        ],
    }
    await bot.execute_and_report_actions(client, adapter, response, chat_id="7", message_id="m")
    items = client.report_action_results.await_args.args[0]
    assert [item["result"]["ok"] for item in items] == [sends, sends, sends, deletes, False]
    assert items[-1]["result"]["error_type"] == "unsupported"
    assert items[-2]["message_id"] == "target"
    assert items[0]["platform"] == "max" and items[0]["external_chat_id"] == "7"
    assert items[0]["incident_id"] == 5 and items[0]["verdict"]["verdict"] == "block"
    assert len(requests) == 3 * sends + deletes
    for request in requests:
        assert request.headers["Authorization"] == "test"
        assert request.url.path == "/api/messages" and "access_token" not in request.url.params
    if sends:
        assert json.loads(requests[0].content) == {
            "text": "a" * 4000,
            "link": {"type": "reply", "mid": "m"},
        }
        assert requests[1].url.params["chat_id"] == "9"
    if deletes:
        assert requests[-1].method == "DELETE" and requests[-1].url.params["message_id"] == "target"


@pytest.mark.asyncio
async def test_failure_metadata_and_redaction(caplog: pytest.LogCaptureFixture) -> None:
    replies = iter(
        [
            httpx.Response(429, headers={"Retry-After": "2"}, text="private-body"),
            httpx.Response(200, json={"success": False}),
            httpx.Response(200, text="not json"),
            httpx.Response(302),
        ]
    )

    def handle(request: httpx.Request) -> httpx.Response:
        return next(replies)

    adapter = bot.MaxAdapter("test", transport=httpx.MockTransport(handle))
    client = AsyncMock(spec=EngineClient)
    client.report_action_results.side_effect = EngineError("private-body")
    results = await bot.execute_and_report_actions(
        client, adapter, {"actions": [{"type": "reply", "text": "x"}] * 4}, chat_id="c"
    )
    assert [r.error_type for r in results] == [
        "http_error",
        "api_error",
        "invalid_response",
        "http_error",
    ]
    assert results[0].error_code == 429 and results[0].retry_after_seconds == 2
    assert "private-body" not in caplog.text + str(client.report_action_results.await_args)


@pytest.mark.asyncio
async def test_poll_recovery_and_dry_run(monkeypatch: pytest.MonkeyPatch) -> None:
    sleep = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep)
    message = {
        "sender": {"user_id": 1},
        "recipient": {"chat_id": 7},
        "body": {"mid": "m", "text": "https://example.org"},
    }
    updates = [
        None,
        {"message": {"sender": 2}},
        {"type": "unknown", "message": message},
        {"message": message},
        {"type": "message_edited", "update_id": 33, "object": {"message": message}},
    ]
    responses = iter(
        [
            httpx.Response(503),
            httpx.Response(200, json={"updates": 1, "marker": 8}),
            httpx.Response(200, json={"updates": updates, "marker": 3}),
        ]
    )
    requests: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        response = next(responses, None)
        if response is None:
            raise asyncio.CancelledError
        return response

    client = AsyncMock(spec=EngineClient)
    client.send_event_for_org.side_effect = [
        EngineError("overload", 503),
        {"dry_run": True, "actions": [{"type": "reply", "text": "no"}]},
        {"actions": []},
    ]
    transport = httpx.MockTransport(handle)
    async with httpx.AsyncClient(transport=transport) as http:
        with pytest.raises(asyncio.CancelledError):
            await bot.long_poll_one(
                {"org_id": 4}, client, bot.MaxAdapter("test", transport=transport), http
            )
    assert sleep.await_count == 3
    assert [r.url.params.get("marker") for r in requests] == [None, None, None, "3"]
    assert all(
        r.url.path == "/api/updates" and r.headers["Authorization"] == "test" for r in requests
    )
    client.ensure_chat.assert_awaited_once()
    client.report_action_results.assert_not_awaited()
    calls = client.send_event_for_org.await_args_list
    assert calls[0] == calls[1] and calls[0].args[0]["message"]["has_link"]
    assert calls[2].args[0]["type"] == "edit" and calls[2].args[0]["update_id"] == "33"
