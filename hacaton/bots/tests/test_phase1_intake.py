"""Синтетические тесты Phase 1.1: bot_id/update_id и 503-доставка в адаптерах."""

from __future__ import annotations

import asyncio
import copy
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from aiogram import Bot

from bots.common.engine_client import EngineError
from bots.common.intake import retry_engine_call
from bots.common.telegram import CachedAdminChecker, TelegramExecutor
from bots.telegram_moderator import main as moderator
from bots.vk.main import dispatch_update, vk_update_to_event
from bots.vk.main import long_poll_one as vk_long_poll_one

BOT_ID = 999


def _chat(chat_id: int = -1001) -> Any:
    return SimpleNamespace(id=chat_id, title="Чат", type="supergroup", username=None)


def _user(user_id: int = 10, *, username: str | None = "user", is_bot: bool = False) -> Any:
    return SimpleNamespace(
        id=user_id,
        username=username,
        first_name="Имя",
        last_name=None,
        full_name="Имя",
        is_bot=is_bot,
        is_premium=False,
    )


def _message(
    *,
    chat: Any | None = None,
    from_user: Any | None = None,
    text: str | None = "привет",
    message_id: int = 77,
    new_chat_members: list[Any] | None = None,
) -> Any:
    return SimpleNamespace(
        chat=chat or _chat(),
        from_user=_user() if from_user is None else from_user,
        sender_chat=None,
        text=text,
        caption=None,
        message_id=message_id,
        reply_to_message=None,
        new_chat_members=new_chat_members,
        left_chat_member=None,
        entities=[],
        caption_entities=[],
        sticker=None,
        is_automatic_forward=False,
        forward_origin=None,
        forward_from_chat=None,
        forward_from=None,
        forward_sender_name=None,
    )


def _settings() -> Any:
    return SimpleNamespace(telegram_moderator_bot_username="mybot", brand_name="EasyContur")


class FakeBot:
    async def get_chat_member(self, **kwargs: Any) -> Any:
        return SimpleNamespace(status="administrator" if kwargs["user_id"] == 10 else "member")

    def __init__(self) -> None:
        self.id = BOT_ID

    async def get_chat_administrators(self, **kwargs: Any) -> list[Any]:
        return []


class FakeEngine:
    def __init__(
        self,
        *,
        failures: int = 0,
        error: Exception | None = None,
        response: dict[str, Any] | None = None,
    ) -> None:
        self.events: list[dict[str, Any]] = []
        self.attempts = 0
        self.failures = failures
        self.error = error
        self.response = response or {"actions": [], "verdict": "allow"}

    async def send_event(self, event: dict[str, Any]) -> dict[str, Any]:
        self.attempts += 1
        self.events.append(copy.deepcopy(event))
        if self.error is not None:
            raise self.error
        if self.attempts <= self.failures:
            raise EngineError("overload", 503)
        return self.response


async def _no_sleep(_delay: float) -> None:
    return None


@pytest.fixture
def sleep_spy(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    return sleeps


@pytest.mark.asyncio
async def test_telegram_message_propagates_bot_and_update_ids(sleep_spy: list[float]) -> None:
    bot = FakeBot()
    client = FakeEngine()
    await moderator.on_message(
        _message(),
        cast(Bot, bot),
        client,  # type: ignore[arg-type]
        _settings(),
        TelegramExecutor(bot),  # type: ignore[arg-type]
        CachedAdminChecker(bot),  # type: ignore[arg-type]
        event_update=SimpleNamespace(update_id=4242),
    )
    assert len(client.events) == 1
    event = client.events[0]
    assert event["bot_id"] == BOT_ID
    assert event["update_id"] == 4242


@pytest.mark.asyncio
async def test_telegram_edit_callback_member_and_request_propagate_ids(
    sleep_spy: list[float],
) -> None:
    bot = FakeBot()
    client = FakeEngine()
    executor = TelegramExecutor(bot)  # type: ignore[arg-type]
    checker = CachedAdminChecker(bot)  # type: ignore[arg-type]

    await moderator.on_edited_message(
        _message(text="исправлено"),
        cast(Bot, bot),
        client,  # type: ignore[arg-type]
        executor,
        checker,
        event_update=SimpleNamespace(update_id=5001),
    )
    assert client.events[-1]["type"] == "edit"
    assert client.events[-1]["bot_id"] == BOT_ID
    assert client.events[-1]["update_id"] == 5001

    callback = SimpleNamespace(
        id="cb1",
        data="review:1:approve",
        from_user=_user(10),
        message=SimpleNamespace(chat=_chat(), message_id=55),
    )
    await moderator.on_callback_query(
        callback,
        client,  # type: ignore[arg-type]
        executor,
        checker,
        event_update=SimpleNamespace(update_id=5002),
    )
    assert client.events[-1]["type"] == "callback"
    assert client.events[-1]["bot_id"] == BOT_ID
    assert client.events[-1]["update_id"] == 5002

    member_update = SimpleNamespace(
        chat=_chat(),
        old_chat_member=SimpleNamespace(status="left"),
        new_chat_member=SimpleNamespace(status="member", user=_user(11)),
        invite_link=None,
        via_chat_folder_invite_link=False,
    )
    await moderator.on_chat_member(
        member_update,
        client,  # type: ignore[arg-type]
        executor,
        checker,
        event_update=SimpleNamespace(update_id=5003),
    )
    assert client.events[-1]["type"] == "chat_member"
    assert client.events[-1]["bot_id"] == BOT_ID
    assert client.events[-1]["update_id"] == 5003

    request_update = SimpleNamespace(
        chat=_chat(),
        from_user=_user(12),
        invite_link=None,
        via_chat_folder_invite_link=False,
    )
    await moderator.on_chat_join_request(
        request_update,
        client,  # type: ignore[arg-type]
        executor,
        event_update=SimpleNamespace(update_id=5004),
    )
    assert client.events[-1]["type"] == "chat_join_request"
    assert client.events[-1]["bot_id"] == BOT_ID
    assert client.events[-1]["update_id"] == 5004


@pytest.mark.asyncio
async def test_telegram_multi_member_join_fanout_has_stable_subevent_ids(
    sleep_spy: list[float],
) -> None:
    bot = FakeBot()
    client = FakeEngine(response={"actions": [], "dry_run": True})
    message = _message(
        from_user=_user(50),
        text=None,
        message_id=80,
        new_chat_members=[
            _user(11, username="a"),
            _user(12, username="b"),
            _user(BOT_ID, is_bot=True),
        ],
    )
    await moderator.on_message(
        message,
        cast(Bot, bot),
        client,  # type: ignore[arg-type]
        _settings(),
        TelegramExecutor(bot),  # type: ignore[arg-type]
        CachedAdminChecker(bot),  # type: ignore[arg-type]
        event_update=SimpleNamespace(update_id=6001),
    )
    assert len(client.events) == 4
    assert client.events[0]["type"] == "bot_added"
    ids = [event["update_id"] for event in client.events]
    assert len(set(ids)) == 4
    assert ids == ["6001:bot_added", "6001:join:11", "6001:join:12", "6001:service:join"]
    assert all(event["bot_id"] == BOT_ID for event in client.events)

    await moderator.on_message(
        message,
        cast(Bot, bot),
        client,  # type: ignore[arg-type]
        _settings(),
        TelegramExecutor(bot),  # type: ignore[arg-type]
        CachedAdminChecker(bot),  # type: ignore[arg-type]
        event_update=SimpleNamespace(update_id=6001),
    )
    assert [event["update_id"] for event in client.events[4:]] == ids


@pytest.mark.asyncio
async def test_telegram_production_503_retry_exceeds_five_with_capped_delay(
    sleep_spy: list[float], caplog: pytest.LogCaptureFixture
) -> None:
    bot = FakeBot()
    client = FakeEngine(failures=7, error=None)
    # 7 последовательных 503 > прежнего лимита 5, затем успех.
    original_send = client.send_event

    async def send_with_error(event: dict[str, Any]) -> dict[str, Any]:
        if client.attempts < 7:
            client.attempts += 1
            client.events.append(copy.deepcopy(event))
            raise EngineError("secret-503-upstream-body", 503)
        return await original_send(event)

    client.send_event = send_with_error  # type: ignore[method-assign]
    await moderator.on_message(
        _message(),
        cast(Bot, bot),
        client,  # type: ignore[arg-type]
        _settings(),
        TelegramExecutor(bot),  # type: ignore[arg-type]
        CachedAdminChecker(bot),  # type: ignore[arg-type]
        event_update=SimpleNamespace(update_id=7001),
    )
    assert client.attempts == 8
    assert client.events[-1]["update_id"] == 7001
    assert len(sleep_spy) == 7
    assert sleep_spy == [0.05, 0.1, 0.2, 0.4, 0.8, 1.0, 1.0]
    assert max(sleep_spy) <= 1.0
    assert "secret-503-upstream-body" not in caplog.text


@pytest.mark.asyncio
async def test_telegram_503_retry_cancellation_graceful(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot = FakeBot()
    client = FakeEngine(error=EngineError("secret-503-body", 503))
    entered = asyncio.Event()

    async def blocking_sleep(_delay: float) -> None:
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(asyncio, "sleep", blocking_sleep)
    task = asyncio.create_task(
        moderator.on_message(
            _message(),
            cast(Bot, bot),
            client,  # type: ignore[arg-type]
            _settings(),
            TelegramExecutor(bot),  # type: ignore[arg-type]
            CachedAdminChecker(bot),  # type: ignore[arg-type]
            event_update=SimpleNamespace(update_id=7002),
        )
    )
    await asyncio.wait_for(entered.wait(), timeout=2.0)
    assert client.attempts == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert task.cancelled()
    assert client.attempts == 1


@pytest.mark.asyncio
async def test_retry_engine_call_keeps_finite_option_for_tests(
    sleep_spy: list[float], caplog: pytest.LogCaptureFixture
) -> None:
    calls = 0

    async def call() -> str:
        nonlocal calls
        calls += 1
        raise EngineError("secret-finite-body", 503)

    with pytest.raises(EngineError):
        await retry_engine_call(call, max_attempts=3, base_delay=0.01, max_delay=0.02)
    assert calls == 3
    assert sleep_spy == [0.01, 0.02]
    assert "secret-finite-body" not in caplog.text


@pytest.mark.asyncio
async def test_telegram_sequential_polling_does_not_advance_offset_during_retry() -> None:
    from aiogram import Dispatcher
    from aiogram.methods import GetUpdates

    offset_calls: list[int | None] = []
    order: list[int] = []
    first_blocked = asyncio.Event()
    release_first = asyncio.Event()

    class FakePollingBot:
        id = BOT_ID
        session = SimpleNamespace(timeout=0)

        async def me(self) -> Any:
            return SimpleNamespace(username="bot", id=BOT_ID, full_name="Bot")

        async def __call__(self, method: Any, **kwargs: Any) -> Any:
            if isinstance(method, GetUpdates):
                offset_calls.append(method.offset)
                if len(offset_calls) == 1:
                    return [SimpleNamespace(update_id=10), SimpleNamespace(update_id=11)]
                await asyncio.Event().wait()
            return True

    dispatcher = Dispatcher()

    async def fake_feed_update(bot: Any, update: Any, **kwargs: Any) -> Any:
        order.append(int(update.update_id))
        if int(update.update_id) == 10:
            first_blocked.set()
            await release_first.wait()
        return True

    dispatcher.feed_update = fake_feed_update  # type: ignore[method-assign]
    bot = FakePollingBot()
    task = asyncio.create_task(
        dispatcher._polling(
            bot,  # type: ignore[arg-type]
            polling_timeout=0,
            handle_as_tasks=False,
        )
    )
    try:
        await asyncio.wait_for(first_blocked.wait(), timeout=2.0)
        await asyncio.sleep(0)
        assert order == [10]
        assert len(offset_calls) == 1
        release_first.set()
        for _ in range(100):
            if len(order) == 2 and len(offset_calls) >= 2:
                break
            await asyncio.sleep(0)
        assert order == [10, 11]
        assert offset_calls[1] == 12
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_moderator_run_uses_sequential_polling(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    async def _async_noop(args: Any = None) -> None:
        return None

    class RunBot:
        id = BOT_ID
        session = SimpleNamespace(close=_async_noop)

        async def set_my_commands(self, commands: Any) -> None:
            return None

    class RunDispatcher:
        async def start_polling(self, bot: Any, **kwargs: Any) -> None:
            captured.update(kwargs)

    class RunClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def get_action_queue(self, *args: Any, **kwargs: Any) -> list[Any]:
            return []

        async def close(self) -> None:
            return None

    monkeypatch.setattr(
        moderator,
        "get_bot_settings",
        lambda: SimpleNamespace(
            telegram_moderator_bot_token="123456:TESTTOKEN",
            bots_dry_run=False,
            engine_base_url="http://engine.test",
            internal_token="internal-token",
            brand_name="EasyContur",
        ),
    )
    monkeypatch.setattr(moderator, "Bot", lambda token: RunBot())
    monkeypatch.setattr(moderator, "build_dispatcher", lambda: RunDispatcher())
    monkeypatch.setattr(moderator, "EngineClient", RunClient)
    monkeypatch.setattr(moderator, "TelegramExecutor", lambda bot, brand: object())
    monkeypatch.setattr(moderator, "CachedAdminChecker", lambda bot: object())
    await moderator.run()
    assert captured["handle_as_tasks"] is False


@pytest.mark.asyncio
async def test_non_503_error_not_retried(sleep_spy: list[float]) -> None:
    calls = 0

    async def call() -> str:
        nonlocal calls
        calls += 1
        raise EngineError("bad request", 400)

    with pytest.raises(EngineError):
        await retry_engine_call(call)
    assert calls == 1
    assert sleep_spy == []


@pytest.mark.asyncio
async def test_retry_engine_call_graceful_cancellation() -> None:
    calls = 0

    async def call() -> str:
        nonlocal calls
        calls += 1
        raise EngineError("overload", 503)

    task = asyncio.create_task(
        retry_engine_call(call, max_attempts=None, base_delay=10.0, max_delay=10.0)
    )
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert calls == 1


def test_vk_update_mapping_carries_stable_ids_for_callback_and_polling_shapes() -> None:
    callback_like = {
        "type": "message_new",
        "group_id": 555111,
        "event_id": 77,
        "object": {
            "message": {
                "id": 10,
                "conversation_message_id": 20,
                "peer_id": 2000000001,
                "from_id": 42,
                "text": "привет",
            }
        },
    }
    polling_like = {
        "type": "message_new",
        "event_id": "77",
        "object": {
            "message": {
                "id": 10,
                "conversation_message_id": 20,
                "peer_id": 2000000001,
                "from_id": 42,
                "text": "привет",
            }
        },
    }
    callback_event = vk_update_to_event(callback_like)
    polling_event = vk_update_to_event(polling_like, group_id=555111)
    assert callback_event is not None and polling_event is not None
    assert callback_event["bot_id"] == "555111"
    assert callback_event["update_id"] == "77"
    assert polling_event["bot_id"] == callback_event["bot_id"]
    assert polling_event["update_id"] == callback_event["update_id"]

    join_event = vk_update_to_event(
        {"type": "group_join", "group_id": 555111, "event_id": "e-9", "object": {"user_id": 9001}}
    )
    assert join_event is not None
    assert join_event["bot_id"] == "555111"
    assert join_event["update_id"] == "e-9"


class FakeVkClient:
    def __init__(self, *, failures: int = 0, error: Exception | None = None) -> None:
        self.failures = failures
        self.error = error
        self.attempts = 0
        self.event_calls: list[tuple[dict[str, Any], int]] = []

    async def ensure_chat(self, **kwargs: Any) -> dict[str, Any]:
        return {"chat_id": 1}

    async def send_event_for_org(self, event: dict[str, Any], org_id: int) -> dict[str, Any]:
        self.attempts += 1
        self.event_calls.append((event, org_id))
        if self.error is not None:
            raise self.error
        if self.attempts <= self.failures:
            raise EngineError("overload", 503)
        return {"actions": [], "verdict": "allow"}

    async def report_action_results(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return {"ok": True}


class FakeVkExecutor:
    async def reply(
        self, chat_id: Any, text: str, reply_to_message_id: Any = None, params: Any = None
    ) -> dict[str, Any]:
        return {"ok": True}

    async def delete_message(
        self, chat_id: Any, message_id: Any, params: Any = None
    ) -> dict[str, Any]:
        return {"ok": True}


@pytest.mark.asyncio
async def test_vk_dispatch_503_retries_and_does_not_swallow(
    sleep_spy: list[float],
) -> None:
    update = {
        "type": "message_new",
        "group_id": 555111,
        "event_id": "ev-1",
        "object": {
            "message": {
                "id": 10,
                "conversation_message_id": 10,
                "peer_id": 2000000001,
                "from_id": 42,
                "text": "текст",
            }
        },
    }
    client = FakeVkClient(failures=2)
    response = await dispatch_update(
        update,
        group_id="555111",
        org_id=7,
        client=client,
        executor=FakeVkExecutor(),
        ensured=set(),
    )
    assert response is not None
    assert client.attempts == 3
    event, _ = client.event_calls[-1]
    assert event["bot_id"] == "555111"
    assert event["update_id"] == "ev-1"

    always_failing = FakeVkClient(error=EngineError("overload", 503))
    with pytest.raises(EngineError):
        await dispatch_update(
            update,
            group_id="555111",
            org_id=7,
            client=always_failing,
            executor=FakeVkExecutor(),
            ensured=set(),
        )
    assert always_failing.attempts == 5


def test_engine_vk_mapper_carries_payload_ids() -> None:
    engine_dir = Path(__file__).resolve().parents[2] / "engine"
    if str(engine_dir) not in sys.path:
        sys.path.insert(0, str(engine_dir))
    from app.services.vk_adapter import vk_payload_to_event

    callback_event = vk_payload_to_event(
        {
            "type": "message_new",
            "group_id": 555111,
            "event_id": 77,
            "object": {
                "message": {
                    "id": 1,
                    "conversation_message_id": 10,
                    "peer_id": 2000000001,
                    "from_id": 42,
                    "text": "привет",
                }
            },
        }
    )
    assert callback_event is not None
    assert callback_event.bot_id == "555111"
    assert callback_event.update_id == "77"

    polling_event = vk_payload_to_event(
        {
            "type": "message_new",
            "event_id": "77",
            "object": {
                "message": {
                    "id": 1,
                    "conversation_message_id": 10,
                    "peer_id": 2000000001,
                    "from_id": 42,
                    "text": "привет",
                }
            },
        },
        default_group_id="555111",
    )
    assert polling_event is not None
    assert polling_event.bot_id == callback_event.bot_id
    assert polling_event.update_id == callback_event.update_id


class FakeVkHttpResponse:
    def __init__(self, data: dict[str, Any]) -> None:
        self.data = data

    def json(self) -> dict[str, Any]:
        return self.data


class FakeVkHttpClient:
    def __init__(self, poll_error: bool = False) -> None:
        self.poll_error = poll_error
        self.poll_params: list[dict[str, Any]] = []
        self.server_calls = 0

    async def post(self, url: str, *, data: dict[str, Any], **kwargs: Any) -> FakeVkHttpResponse:
        assert url.endswith("groups.getLongPollServer") and data["access_token"]
        self.server_calls += 1
        return FakeVkHttpResponse(
            {"response": {"key": "k", "ts": 10, "server": "https://lp.vk.com/wh1"}}
        )

    async def get(
        self, url: str, *, params: dict[str, Any] | None = None, **kwargs: Any
    ) -> FakeVkHttpResponse:
        assert params is not None
        self.poll_params.append(dict(params))
        if len(self.poll_params) == 1:
            return FakeVkHttpResponse(
                {
                    "ts": 20,
                    "updates": [
                        {
                            "type": "message_new",
                            "event_id": "ev-1",
                            "object": {
                                "message": {
                                    "id": 1,
                                    "conversation_message_id": 1,
                                    "peer_id": 2000000001,
                                    "from_id": 42,
                                    "text": "текст",
                                }
                            },
                        }
                    ],
                }
            )
        raise asyncio.CancelledError


@pytest.mark.asyncio
async def test_vk_long_poll_preserves_ts_and_cancels_on_503(
    sleep_spy: list[float],
) -> None:
    http_client = FakeVkHttpClient()
    client = FakeVkClient(error=EngineError("overload", 503))
    with pytest.raises(asyncio.CancelledError):
        await vk_long_poll_one(
            {"group_id": "555111", "token": "token", "org_id": 7},
            client,  # type: ignore[arg-type]
            FakeVkExecutor(),  # type: ignore[arg-type]
            http_client,  # type: ignore[arg-type]
        )
    assert len(http_client.poll_params) == 2
    assert http_client.poll_params[1]["ts"] == 10
    assert client.attempts == 5
