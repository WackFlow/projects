"""Тесты Этапа 7: VK-адаптер и бот поддержки @EasyConturHelp_bot на фейковых апдейтах."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from urllib.parse import parse_qs

import httpx
import pytest

from bots.common.actions import execute_actions
from bots.common.engine_client import EngineClient, EngineError, process_action_queue
from bots.telegram_support import main as support_main
from bots.vk import main as vk_main
from bots.vk.main import (
    VkAdapter,
    dispatch_update,
    is_allowed_vk_long_poll_url,
    vk_update_to_event,
)


def _settings(**overrides: Any) -> Any:
    values = {
        "brand_name": "EasyContur",
        "engine_base_url": "http://engine.test",
        "internal_token": "internal-token",
        "public_url": "https://easycontur.cloud-ip.cc",
        "telegram_support_bot_token": "",
        "telegram_support_bot_username": "EasyConturHelp_bot",
        "bots_dry_run": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


class FakeTelegramUser:
    def __init__(self, user_id: int, username: str | None = "user") -> None:
        self.id = user_id
        self.username = username


class FakeMessage:
    def __init__(self, user_id: int, text: str = "", username: str | None = "user") -> None:
        self.from_user = FakeTelegramUser(user_id, username)
        self.text = text
        self.answers: list[tuple[str, dict[str, Any]]] = []

    async def answer(self, text: str, **kwargs: Any) -> None:
        self.answers.append((text, kwargs))

    @property
    def last_text(self) -> str:
        return self.answers[-1][0] if self.answers else ""


class FakeCallback:
    def __init__(self, user_id: int, data: str, message: FakeMessage | None = None) -> None:
        self.from_user = FakeTelegramUser(user_id)
        self.data = data
        self.message = message or FakeMessage(0, "")
        self.answered = False

    async def answer(self, *args: Any, **kwargs: Any) -> None:
        self.answered = True


class FakeSupportClient:
    def __init__(self) -> None:
        self.tickets: list[dict[str, Any]] = []
        self.created: list[dict[str, Any]] = []
        self.appeals: list[dict[str, Any]] = []
        self.status_calls: list[tuple[int, int, str]] = []
        self.pending_items: list[dict[str, Any]] = []
        self.delivered: list[tuple[int, list[int]]] = []
        self.error: Exception | None = None

    async def support_ticket(
        self, telegram_id: int, username: str | None, text: str, incident_id: int | None = None
    ) -> dict[str, Any]:
        if self.error:
            raise self.error
        self.created.append(
            {
                "telegram_id": telegram_id,
                "username": username,
                "text": text,
                "incident": incident_id,
            }
        )
        ticket_id = len(self.created)
        self.tickets.append(
            {
                "id": ticket_id,
                "platform_user_id": str(telegram_id),
                "subject": "Обращение",
                "status": "open",
                "text": text,
                "answer": None,
            }
        )
        return {"ticket_id": ticket_id, "status": "open"}

    async def support_appeal(
        self, telegram_id: int, username: str | None, incident_id: int, text: str = ""
    ) -> dict[str, Any]:
        if self.error:
            raise self.error
        self.appeals.append(
            {
                "telegram_id": telegram_id,
                "username": username,
                "incident_id": incident_id,
                "text": text,
            }
        )
        return {"ticket_id": 77, "status": "open", "incident_id": incident_id}

    async def support_tickets(self, telegram_id: int) -> dict[str, Any]:
        if self.error:
            raise self.error
        return {
            "tickets": [
                ticket
                for ticket in self.tickets
                if ticket.get("platform_user_id") == str(telegram_id)
            ]
        }

    async def support_ticket_status(
        self, telegram_id: int, ticket_id: int, status: str
    ) -> dict[str, Any]:
        if self.error:
            raise self.error
        self.status_calls.append((telegram_id, ticket_id, status))
        return {"ok": True, "ticket_id": ticket_id, "status": status}

    async def support_pending_all(self, limit: int = 50) -> dict[str, Any]:
        return {"items": self.pending_items[:limit]}

    async def support_delivered(self, telegram_id: int, ticket_ids: list[int]) -> dict[str, Any]:
        self.delivered.append((telegram_id, ticket_ids))
        return {"ok": True}


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []
        self.commands: list[Any] = []

    async def send_message(self, chat_id: int, text: str, **kwargs: Any) -> Any:
        self.sent.append((chat_id, text))
        return SimpleNamespace(message_id=1)

    async def set_my_commands(self, commands: list[Any]) -> None:
        self.commands = commands


@pytest.mark.asyncio
async def test_support_bot_handlers_use_fake_updates_and_isolate_users(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = FakeSupportClient()
    settings = _settings()
    start_message = FakeMessage(101, "/start", "alice")
    await support_main.on_start(start_message, client, settings)  # type: ignore[arg-type]
    assert start_message.answers
    assert "EasyContur" in start_message.last_text
    assert "/appeal" in start_message.last_text

    text_message = FakeMessage(101, "Не могу войти в панель", "alice")
    await support_main.on_ticket_text(text_message, client)  # type: ignore[arg-type]
    assert client.created[-1]["telegram_id"] == 101
    assert "Обращение #1 принято" in text_message.last_text

    empty_ticket = FakeMessage(101, "/ticket", "alice")
    await support_main.cmd_ticket(empty_ticket, client)  # type: ignore[arg-type]
    assert "Опишите вопрос" in empty_ticket.last_text
    ticket_message = FakeMessage(101, "/ticket Вопрос по правилам", "alice")
    await support_main.cmd_ticket(ticket_message, client)  # type: ignore[arg-type]
    assert client.created[-1]["text"] == "Вопрос по правилам"

    bad_appeal = FakeMessage(101, "/appeal abc", "alice")
    await support_main.cmd_appeal(bad_appeal, client)  # type: ignore[arg-type]
    assert "Использование" in bad_appeal.last_text
    appeal = FakeMessage(101, "/appeal #42 Я не нарушал правила", "alice")
    await support_main.cmd_appeal(appeal, client)  # type: ignore[arg-type]
    assert client.appeals[-1]["incident_id"] == 42
    assert "#42" in appeal.last_text

    await client.support_ticket(555, "bob", "Чужой вопрос")
    status_message = FakeMessage(101, "/status", "alice")
    await support_main.cmd_status(status_message, client)  # type: ignore[arg-type]
    assert "Ваши обращения" in status_message.last_text
    assert "Чужой вопрос" not in status_message.last_text

    close_message = FakeMessage(101, "/close #1", "alice")
    await support_main.cmd_close(close_message, client)  # type: ignore[arg-type]
    assert client.status_calls[-1] == (101, 1, "closed")
    assert "закрыто" in close_message.last_text
    client.error = EngineError("Тикет не найден", 404)
    close_missing = FakeMessage(101, "/close 999", "alice")
    await support_main.cmd_close(close_missing, client)  # type: ignore[arg-type]
    assert "Не удалось закрыть" in close_missing.last_text
    client.error = None

    callback = FakeCallback(101, "sup:status")
    await support_main.on_callback(callback, client, settings)  # type: ignore[arg-type]
    assert callback.answered
    assert "Ваши обращения" in callback.message.last_text
    ticket_callback = FakeCallback(101, "sup:ticket")
    await support_main.on_callback(ticket_callback, client, settings)  # type: ignore[arg-type]
    assert "Опишите вопрос" in ticket_callback.message.last_text
    appeal_callback = FakeCallback(101, "sup:appeal")
    await support_main.on_callback(appeal_callback, client, settings)  # type: ignore[arg-type]
    assert "/appeal" in appeal_callback.message.last_text

    formatted = support_main._format_tickets(
        {
            "tickets": [
                {"id": 1, "subject": "A", "status": "open", "text": "x"},
                {"id": 2, "subject": "B", "status": "in_progress", "text": "y"},
                {"id": 3, "subject": "C", "status": "resolved", "text": "z", "answer": "ok"},
                {"id": 4, "subject": "D", "status": "closed", "text": "w"},
            ]
        }
    )
    assert "открыто" in formatted
    assert "в работе" in formatted
    assert "решено" in formatted
    assert "закрыто" in formatted
    assert "Ответ: ok" in formatted

    bot = FakeBot()
    await support_main.setup_commands(bot)  # type: ignore[arg-type]
    names = [command.command for command in bot.commands]
    assert names == ["start", "ticket", "appeal", "status", "close", "help"]
    assert support_main.build_dispatcher(client) is not None  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_support_bot_delivers_answers_without_user_registry() -> None:
    client = FakeSupportClient()
    client.pending_items = [
        {
            "telegram_id": 101,
            "ticket_id": 5,
            "subject": "Вопрос",
            "answer": "Ответ первому",
            "status": "resolved",
        },
        {
            "telegram_id": 202,
            "ticket_id": 6,
            "subject": "Апелляция",
            "answer": "Ответ второму",
            "status": "resolved",
        },
        {
            "telegram_id": None,
            "ticket_id": 7,
            "subject": "Без id",
            "answer": "Игнор",
            "status": "resolved",
        },
    ]
    bot = FakeBot()
    delivered = await support_main.deliver_pending_answers(bot, client)  # type: ignore[arg-type]
    assert delivered == 2
    sent = dict(bot.sent)
    assert "Ответ первому" in sent[101]
    assert "Ответ второму" in sent[202]
    assert len(bot.sent) == 2
    assert (101, [5]) in client.delivered
    assert (202, [6]) in client.delivered
    assert not hasattr(support_main, "KNOWN_USERS")


@pytest.mark.asyncio
async def test_support_bot_run_dry_run_and_missing_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_bot(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Bot не должен создаваться")

    monkeypatch.setattr(support_main, "Bot", fail_bot)
    settings = _settings(telegram_support_bot_token="", bots_dry_run=True)
    monkeypatch.setattr(support_main, "get_bot_settings", lambda: settings)
    await support_main.run()

    settings.bots_dry_run = False
    monkeypatch.setattr(support_main, "get_bot_settings", lambda: settings)
    with pytest.raises(SystemExit, match="TELEGRAM_SUPPORT_BOT_TOKEN"):
        await support_main.run()


@pytest.mark.asyncio
async def test_engine_client_stage7_methods_and_vk_queue() -> None:
    requests: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        requests.append(
            {
                "method": request.method,
                "path": request.url.path,
                "query": str(request.url.query.decode("utf-8")),
                "body": body,
            }
        )
        if request.url.path == "/internal/support/pending-all":
            return httpx.Response(200, json={"items": []})
        return httpx.Response(200, json={"ok": True})

    client = EngineClient(
        "http://engine.test",
        "internal-secret",
        transport=httpx.MockTransport(handler),
    )
    try:
        await client.support_pending_all()
        await client.support_ticket_status(101, 5, "closed")
        queue = await client.get_action_queue(limit=5, platform="vk")
        assert queue == []
    finally:
        await client.close()
    assert requests[0]["method"] == "GET"
    assert requests[0]["path"] == "/internal/support/pending-all"
    assert "limit=50" in requests[0]["query"]
    assert requests[1]["path"] == "/internal/support/ticket-status"
    assert requests[1]["body"] == {"telegram_id": 101, "ticket_id": 5, "status": "closed"}
    assert requests[2]["path"] == "/internal/action-queue"
    assert "platform=vk" in requests[2]["query"]
    assert "limit=5" in requests[2]["query"]


def test_vk_update_mapping_and_long_poll_allowlist() -> None:
    new_event = vk_update_to_event(
        {
            "type": "message_new",
            "object": {
                "message": {
                    "id": 10,
                    "conversation_message_id": 20,
                    "peer_id": 2000000001,
                    "from_id": 42,
                    "text": "привет",
                    "attachments": [{"type": "link", "link": {"url": "https://bit.ly/a"}}],
                }
            },
        }
    )
    assert new_event is not None
    assert new_event["type"] == "message"
    assert new_event["platform"] == "vk"
    assert new_event["message"]["urls"] == ["https://bit.ly/a"]
    edit_event = vk_update_to_event(
        {
            "type": "message_edit",
            "object": {
                "message": {
                    "id": 10,
                    "peer_id": 2000000001,
                    "from_id": 42,
                    "text": "исправлено",
                }
            },
        }
    )
    assert edit_event is not None and edit_event["type"] == "edit"
    delete_event = vk_update_to_event(
        {
            "type": "message_delete",
            "object": {"peer_id": 2000000001, "message_ids": [30], "from_id": 42},
        },
        group_id=555,
    )
    assert delete_event is not None and delete_event["type"] == "delete"
    assert delete_event["message"]["id"] == "30"
    join_event = vk_update_to_event(
        {"type": "group_join", "object": {"user_id": 9001, "link": "https://vk.com/x"}},
        group_id="555111",
    )
    assert join_event is not None
    assert join_event["type"] == "join"
    assert join_event["chat"]["external_id"] == "555111"
    assert join_event["invite_link"] == "https://vk.com/x"
    leave_event = vk_update_to_event(
        {"type": "group_leave", "object": {"user_id": 9002}}, group_id="555111"
    )
    assert leave_event is not None and leave_event["type"] == "leave"
    request_event = vk_update_to_event(
        {"type": "group_candidate_join", "object": {"user_id": 9003}},
        group_id="555111",
    )
    assert request_event is not None and request_event["type"] == "chat_join_request"

    assert is_allowed_vk_long_poll_url("https://lp.vk.com/wh123")
    assert is_allowed_vk_long_poll_url("https://im.vk.com/poll")
    assert not is_allowed_vk_long_poll_url("http://lp.vk.com/wh123")
    assert not is_allowed_vk_long_poll_url("https://evil.example/wh")
    assert not is_allowed_vk_long_poll_url("https://user:pass@lp.vk.com/wh")


def test_vk_merge_routes_engine_wins() -> None:
    settings = _settings(
        vk_groups="1:local,2:local,bad:ignored", vk_group_id="2", vk_group_token="fallback"
    )
    assert vk_main.merge_vk_configs(
        settings,
        [
            {"group_id": "001", "org_id": 7, "token": "engine"},
            {"group_id": 3, "org_id": "bad", "token": "ignored"},
        ],
    ) == [
        {"group_id": "1", "org_id": 7, "token": "engine"},
        {"group_id": "2", "org_id": None, "token": "local"},
    ]


@pytest.mark.asyncio
async def test_vk_configured_dry_run_never_connects(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _settings(vk_groups="1:local", bots_dry_run=True)
    monkeypatch.setattr(vk_main, "get_bot_settings", lambda: settings)
    monkeypatch.setattr(vk_main, "configure_json_logging", lambda: None)
    monkeypatch.setattr(vk_main, "EngineClient", lambda *_: pytest.fail("unexpected connection"))
    await vk_main.main_async()


@pytest.mark.parametrize("bad", [False, True, 0, -1, 1.2, "²", "--7", [], {}, "9" * 5000])
@pytest.mark.asyncio
async def test_vk_invalid_targets_never_sent(bad: Any) -> None:
    for field in ("peer_id", "from_id", "conversation_message_id"):
        message = {"peer_id": 2000000001, "from_id": 2, field: bad}
        assert vk_update_to_event({"type": "message_new", "object": message}) is None
    adapter = VkAdapter(
        "", transport=httpx.MockTransport(lambda _: pytest.fail("unexpected VK call"))
    )
    assert not (await adapter.delete_message(2000000001, bad))["ok"]
    assert not (await adapter.kick(2000000001, bad))["ok"]
    assert not (await adapter.reply(bad, "text"))["ok"]


@pytest.mark.asyncio
async def test_vk_global_delete_and_exact_conversation_confirmation() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        form = parse_qs(request.content.decode())
        if "message_ids" in form:
            assert form["message_ids"] == ["12"] and "cmids" not in form
            return httpx.Response(200, json={"response": {"12": 1}})
        assert form["cmids"] == ["42"]
        return httpx.Response(
            200,
            json={
                "response": [
                    {"peer_id": 2000000001, "conversation_message_id": 42, "response": 1},
                ]
            },
        )

    adapter = VkAdapter("", transport=httpx.MockTransport(handler))
    event = vk_main.vk_message_to_event({"peer_id": 2000000001, "from_id": 2, "id": 12})
    assert event and event["message"]["id"] == "global:12"
    assert (await adapter.delete_message(2000000001, event["message"]["id"]))["ok"]
    assert (await adapter.delete_message(2000000001, 42))["ok"]
    assert not (await adapter.delete_message(2000000002, 42))["ok"]


@pytest.mark.asyncio
async def test_vk_warn_retry_random_ids_and_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    ids: list[int] = []
    sleep = AsyncMock()
    monkeypatch.setattr(vk_main.asyncio, "sleep", sleep)

    def handler(request: httpx.Request) -> httpx.Response:
        form = parse_qs(request.content.decode())
        assert request.url.path.endswith("/messages.send")
        ids.append(int(form["random_id"][0]))
        if len(ids) == 1:
            assert "[id42|" in form["message"][0] and "rules" in form["message"][0]
            return httpx.Response(200, json={"error": {"error_code": 6}})
        if len(ids) == 3:
            return httpx.Response(429, headers={"Retry-After": "12"})
        return httpx.Response(200, json={"response": 10})

    adapter = VkAdapter("", transport=httpx.MockTransport(handler))
    results = await execute_actions(
        [
            {"type": "warn", "user_id": 42, "text": "rules"},
            {"type": "mute", "user_id": 42, "duration_minutes": 1},
            {"type": "reply", "text": "reply"},
        ],
        adapter,
        chat_id="2000000001",
    )
    assert results[0].ok and results[1].error_type == "unsupported"
    assert results[2].error_code == 429 and results[2].retry_after_seconds == 12
    assert len(ids) == 3 and ids[0] == ids[1] != ids[2] and all(ids)
    sleep.assert_awaited_once_with(1)


@pytest.mark.asyncio
async def test_vk_delete_checks_requested_message_result() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"response": {"12": 1, "13": 0}})

    adapter = VkAdapter("", transport=httpx.MockTransport(handler))
    assert (await adapter.delete_message(1, 12))["ok"]
    assert not (await adapter.delete_message(1, 13))["ok"]
    assert not (await adapter.delete_message(1, 14))["ok"]


@pytest.mark.parametrize("value", ["²", "0", "##1", "9999999999999999999"])
def test_support_rejects_invalid_numbers(value: str) -> None:
    assert support_main._number(value) is None


@pytest.mark.asyncio
async def test_vk_adapter_actions_honest_results_and_no_token_leak() -> None:
    captured: list[tuple[str, dict[str, list[str]]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        data = parse_qs(request.content.decode("utf-8"))
        captured.append((request.url.path, data))
        if request.url.path.endswith("/messages.delete"):
            return httpx.Response(200, json={"response": 1})
        if request.url.path.endswith("/messages.removeChatUser"):
            return httpx.Response(200, json={"error": {"error_code": 15, "error_msg": "Denied"}})
        return httpx.Response(200, json={"response": 1})

    adapter = VkAdapter("vk-secret-token-value", transport=httpx.MockTransport(handler))
    deleted = await adapter.delete_message("2000000001", "42")
    assert deleted["ok"] is True
    assert captured[-1][0].endswith("/messages.delete")
    assert captured[-1][1]["cmids"] == ["42"]
    assert "message_ids" not in captured[-1][1]
    assert captured[-1][1]["delete_for_everyone"] == ["1"]
    assert captured[-1][1]["peer_id"] == ["2000000001"]
    assert "vk-secret-token-value" not in json.dumps(deleted)

    denied = await adapter.kick("2000000001", "77")
    assert denied["ok"] is False
    assert denied["error_type"] == "vk_api_error"
    assert denied["error_code"] == 15
    assert "vk-secret-token-value" not in json.dumps(denied)
    assert captured[-1][1]["chat_id"] == ["1"]
    assert captured[-1][1]["member_id"] == ["77"]
    assert "user_id" not in captured[-1][1]

    not_chat = await adapter.kick("12345", "77")
    assert not_chat["ok"] is False
    assert not_chat["error_type"] == "unsupported"

    results = await execute_actions(
        [{"type": "mute", "user_id": "77", "duration_minutes": 10}],
        adapter,
        chat_id="2000000001",
    )
    assert results[0].ok is False
    assert "не поддерживает" in results[0].detail


class FakeVkExecutor:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def delete_message(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("delete_message", kwargs))
        return {"ok": True}

    async def ban(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("ban", kwargs))
        return {"ok": False, "detail": "VK: исключение доступно только в беседах"}

    async def reply(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("reply", kwargs))
        return {"ok": True}


class FakeVkClient:
    def __init__(self, response: dict[str, Any] | None = None, error: bool = False) -> None:
        self.response = response or {}
        self.error = error
        self.ensure_calls: list[dict[str, Any]] = []
        self.event_calls: list[tuple[dict[str, Any], int]] = []
        self.reported: list[list[dict[str, Any]]] = []

    async def ensure_chat(self, **kwargs: Any) -> dict[str, Any]:
        self.ensure_calls.append(kwargs)
        return {"chat_id": 1}

    async def send_event_for_org(self, event: dict[str, Any], org_id: int) -> dict[str, Any]:
        if self.error:
            raise EngineError("Чат уже подключён к другой организации", 409)
        self.event_calls.append((event, org_id))
        return self.response

    async def report_action_results(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        self.reported.append(items)
        return {"ok": True}


@pytest.mark.asyncio
@pytest.mark.parametrize("dry_run", [False, True])
async def test_vk_peer_link_and_engine_id_reply(dry_run: bool) -> None:
    client = FakeVkClient(
        {"actions": [{"type": "reply", "text": "peer_id: 2000000001"}], "dry_run": dry_run}
    )
    executor = FakeVkExecutor()
    update = {
        "type": "message_new",
        "event_id": "e1",
        "object": {
            "peer_id": 2000000001,
            "from_id": 2,
            "conversation_message_id": 3,
            "text": "/id",
        },
    }
    await dispatch_update(update, group_id=123, org_id=7, client=client, executor=executor)
    assert client.ensure_calls == [
        {"org_id": 7, "platform": "vk", "external_chat_id": "2000000001"}
    ]
    event, org = client.event_calls[0]
    assert org == 7 and event["message"]["text"] == "/id" and event["update_id"] == "e1"
    if dry_run:
        assert not executor.calls and not client.reported
    else:
        assert executor.calls[0][1]["chat_id"] == "2000000001"
        assert executor.calls[0][1]["text"] == "peer_id: 2000000001"
        assert client.reported[0][0]["result"]["ok"]


@pytest.mark.asyncio
async def test_vk_dispatch_update_reports_action_execution() -> None:
    client = FakeVkClient(
        {
            "actions": [
                {"type": "delete_message", "message_id": "10"},
                {"type": "ban", "user_id": "42"},
                {"type": "reply", "text": "Нарушение правил"},
            ],
            "verdict": "block",
            "action": "block",
            "score": 90,
            "category": "PHISHING",
            "categories": ["PHISHING"],
            "layer": "L1",
            "explanation": "Фишинг",
            "incident_id": 123,
        }
    )
    executor = FakeVkExecutor()
    ensured: set[str] = set()
    update = {
        "type": "message_new",
        "object": {
            "message": {
                "id": 10,
                "conversation_message_id": 10,
                "peer_id": 2000000001,
                "from_id": 42,
                "text": "переходи gosuslugi-pay.ru",
                "attachments": [],
            }
        },
    }
    response = await dispatch_update(
        update,
        group_id="555111",
        org_id=7,
        client=client,
        executor=executor,
        ensured=ensured,
    )
    assert response is not None
    assert client.ensure_calls == [
        {"org_id": 7, "platform": "vk", "external_chat_id": "2000000001"}
    ]
    assert "2000000001" in ensured
    event, org_id = client.event_calls[-1]
    assert org_id == 7
    assert event["platform"] == "vk"
    assert len(executor.calls) == 3
    assert client.reported
    items = client.reported[-1]
    assert len(items) == 3
    assert all(item["platform"] == "vk" for item in items)
    assert all(item["incident_id"] == 123 for item in items)
    assert items[0]["action_type"] == "delete_message"
    assert items[0]["result"]["ok"] is True
    assert items[1]["action_type"] == "ban"
    assert items[1]["result"]["ok"] is False
    assert items[2]["result"]["ok"] is True

    failing = FakeVkClient(error=True)
    result = await dispatch_update(
        update,
        group_id="555111",
        org_id=7,
        client=failing,
        executor=executor,
        ensured=set(),
    )
    assert result is None
    assert not failing.reported

    join_client = FakeVkClient({"actions": [], "verdict": "allow"})
    join_result = await dispatch_update(
        {"type": "group_join", "object": {"user_id": 9001}},
        group_id="555111",
        org_id=7,
        client=join_client,
        executor=executor,
        ensured=set(),
    )
    assert join_result is not None
    assert join_client.ensure_calls[-1]["external_chat_id"] == "555111"
    assert join_client.event_calls[-1][0]["type"] == "join"


@pytest.mark.asyncio
async def test_vk_action_queue_uses_org_resolver() -> None:
    class QueueClient:
        def __init__(self) -> None:
            self.completed: list[dict[str, Any]] = []

        async def get_action_queue(
            self, limit: int = 20, *, platform: str = "telegram"
        ) -> list[dict[str, Any]]:
            assert platform == "vk"
            return [
                {
                    "id": 1,
                    "org_id": 7,
                    "chat_id": "2000000001",
                    "action": {"type": "reply", "text": "текст"},
                },
                {
                    "id": 2,
                    "org_id": 999,
                    "chat_id": "2000000001",
                    "action": {"type": "reply", "text": "текст"},
                },
            ]

        async def complete_action_queue_item(
            self,
            execution_id: int,
            *,
            ok: bool,
            detail: str = "",
            error_type: str = "",
            error_code: int | None = None,
        ) -> dict[str, Any]:
            self.completed.append(
                {
                    "id": execution_id,
                    "ok": ok,
                    "detail": detail,
                    "error_type": error_type,
                    "error_code": error_code,
                }
            )
            return {"ok": True}

    executor = FakeVkExecutor()
    client = QueueClient()

    def resolver(org_id: Any) -> FakeVkExecutor | None:
        return executor if org_id == 7 else None

    processed = await process_action_queue(
        client,
        None,
        platform="vk",
        resolve_executor=resolver,
    )
    assert processed == 2
    assert executor.calls[0][0] == "reply"
    assert client.completed[0]["id"] == 1
    assert client.completed[0]["ok"] is True
    assert client.completed[1]["id"] == 2
    assert client.completed[1]["ok"] is False
    assert client.completed[1]["error_type"] == "not_configured"
    assert vk_main.VK_API == "https://api.vk.com/method"
